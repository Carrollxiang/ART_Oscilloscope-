"""
FeedbackWorker — 独立反馈单元

接收 Manager 分发的最新测量值，独立调度 PID 和目标发送，暂停时仍刷新读数。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import math
import time
from collections import deque
from dataclasses import dataclass
from numbers import Real
from typing import Any, Callable, Optional

from scope.model.enums import SlotStatus
from scope.runtime.device_status import DeviceStatus
from scope.runtime.pid_controller import PidConfig, PidController


logger = logging.getLogger(__name__)

# 发送失败后的冷却时间: 冷却期内跳过发送, 避免每帧重复尝试
# 占用 executor 线程 (建连失败最坏 ~18s)。
RETRY_COOLDOWN_S: float = 5.0

# 单帧误差保护告警的最小间隔: 持续超限时按该间隔汇总告警, 避免逐帧刷日志。
GUARD_LOG_INTERVAL_S: float = 5.0


def normalize_setpoint(value) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError("setpoint must be a finite real number")
    try:
        value = float(value)
    except (OverflowError, ValueError) as exc:
        raise ValueError("setpoint must be a finite real number") from exc
    if not math.isfinite(value):
        raise ValueError("setpoint must be a finite real number")
    return value


# ── 目标设备配置 ──────────────────────────────────────────

@dataclass
class Ad9910Target:
    """AD9910 DDS 设备定位"""
    ip: str
    port: int = 3251
    device_id: int = 0       # hex SN, 如 0x0D11
    profile: int = 0         # 寄存器 profile (0x00~0x07)


@dataclass
class RtmqTarget:
    """RTMQ 白盒子设备定位"""
    ip: str
    port: int = 18861
    card_index: int = 0      # RWG 板卡号
    sbg_channel: int = 0     # 边带通道


@dataclass
class DACTarget:
    """DAC 设备定位（B 通道电压反馈, 允许范围 0~5V）"""
    ip: str
    port: int = 18863
    scale: float = 1.0       # PID delta → 电压(V) 缩放系数


TargetConfig = Ad9910Target | RtmqTarget | DACTarget


def target_to_dict(target: Optional[TargetConfig]) -> Optional[dict[str, Any]]:
    """将 TargetConfig 序列化为字典（含 type 字段用于反序列化）。"""
    if target is None:
        return None
    d = dataclasses.asdict(target)
    d["type"] = type(target).__name__  # "Ad9910Target" | "RtmqTarget" | "DACTarget"
    return d


def target_from_dict(d: Optional[dict[str, Any]]) -> Optional[TargetConfig]:
    """从字典反序列化 TargetConfig（不修改输入 dict）。"""
    if d is None:
        return None
    t = d.get("type", None)
    if t == "Ad9910Target":
        return Ad9910Target(
            ip=d["ip"], port=d["port"],
            device_id=d.get("device_id", 0), profile=d.get("profile", 0),
        )
    elif t == "RtmqTarget":
        return RtmqTarget(
            ip=d["ip"], port=d["port"],
            card_index=d.get("card_index", 0), sbg_channel=d.get("sbg_channel", 0),
        )
    elif t == "DACTarget":
        return DACTarget(
            ip=d["ip"], port=d.get("port", 18863), scale=d.get("scale", 1.0),
        )
    else:
        logger.warning("unknown target type: %s", t)
        return None


@dataclass
class FeedbackConfig:
    """反馈 worker 配置"""
    worker_id: str                            # 唯一标识符
    measurement_key: str                      # 订阅的测量项 key, 如 "CH1_vpp"
    pid_config: PidConfig                     # PID 控制器参数
    target: Optional[TargetConfig] = None     # 目标设备配置（v0.7 实现）


class FeedbackWorker:
    """独立反馈 worker — 被动接收，不订阅 EventBus"""

    def __init__(
        self, config: FeedbackConfig, *,
        device_status: Optional[Callable[[], Optional[DeviceStatus]]] = None,
        input_blocked: Optional[Callable[[], bool]] = None,
        measurement_version: Optional[Callable[[], Optional[int]]] = None,
        on_processed: Optional[Callable[[], None]] = None,
        send_lock: Optional[asyncio.Lock] = None,
        pid_revision: int = 0,
    ):
        self._device_status = device_status
        self._input_blocked = input_blocked
        self._measurement_version = measurement_version
        self._input_version = measurement_version() if measurement_version else 0
        self._on_processed = on_processed
        self._send_lock = send_lock
        self._observed_device = device_status() if device_status else None
        self._armed_device: Optional[DeviceStatus] = None
        self._pid_device: Optional[DeviceStatus] = None
        self._accept_after = 0.0
        self._epoch = 0
        self._sending_epoch = -1
        self._sending_version: int | None = None
        self._pending: Optional[float] = None
        self._pending_at = self._sending_at = 0.0
        self._consumer: Optional[asyncio.Task] = None
        self.frames_coalesced = 0
        self._config = config
        self._pid = PidController(config.pid_config)
        self._status = SlotStatus.IDLE
        self._target = config.target
        self._sender: Optional[Any] = None       # Ad9910Sender | RtmqSender | DACSender
        self._sender_error: str = ""
        self._last_value: Optional[float] = None
        self._last_error: Optional[float] = None
        self._frames_processed: int = 0
        self._frames_skipped: int = 0       # 单帧误差保护跳过的帧数
        self._guard_logged_at: float = 0.0   # 上次单帧误差保护告警时间 (monotonic, 0=未告警)
        self._guard_suppressed: int = 0      # 两次告警之间被限流抑制的条数
        self._first_send_logged: bool = False
        self._processing: bool = False          # 上一帧发送未完成时跳过本帧
        self._pid_revision = pid_revision
        self._next_retry_ts: float = 0.0        # 发送失败冷却截止 (monotonic)
        self._stop_reason: str = ""             # 自动暂停原因 (误差趋势变差等)
        self._trend_errors: deque = deque(maxlen=self._config.pid_config.trend_window or 1)

    # ── 属性 ────────────────────────────────────────────────────

    @property
    def worker_id(self) -> str:
        return self._config.worker_id

    @property
    def status(self) -> SlotStatus:
        return self._status

    @property
    def measurement_key(self) -> str:
        return self._config.measurement_key

    @property
    def pid_config(self) -> PidConfig:
        return self._config.pid_config

    @property
    def last_value(self) -> Optional[float]:
        return self._last_value

    @property
    def last_error(self) -> Optional[float]:
        """当前误差 = preset_value - last_value（最近一次 process 计算后的值）"""
        return self._last_error

    @property
    def frames_processed(self) -> int:
        return self._frames_processed

    @property
    def frames_skipped(self) -> int:
        return self._frames_skipped

    @property
    def stop_reason(self) -> str:
        """自动暂停原因 (空串 = 未被自动暂停)"""
        return self._stop_reason

    @property
    def target(self) -> Optional[TargetConfig]:
        return self._target

    def update_pid_config(self, pid_config: PidConfig):
        """运行时更新 PID 参数，重置控制器状态"""
        self._invalidate_pending()
        self._trend_errors = deque(maxlen=pid_config.trend_window or 1)
        self._config.pid_config = pid_config
        self._pid = PidController(pid_config)
        self._pid_revision += 1
        logger.info(f'Worker "{self.worker_id}" PID 参数已更新')

    @property
    def pid_revision(self) -> int:
        return self._pid_revision

    def set_setpoint(self, value: float) -> dict:
        """在运行线程原子更新测量设定值，保持生命周期和 sender。"""
        value = normalize_setpoint(value)
        previous = self.pid_config.preset_value
        changed = value != previous
        if changed:
            self._invalidate_pending()
            config = dataclasses.replace(self.pid_config, preset_value=value)
            self._config.pid_config = config
            self._pid = PidController(config)
            self._trend_errors.clear()
            self._pid_revision += 1
        self._last_error = None if self._last_value is None else value - self._last_value
        return {
            "previous_value": previous, "preset_value": value,
            "max_error_ratio": self.pid_config.max_error_ratio,
            "status": self.status.value, "changed": changed,
        }

    # ── 生命周期 ───────────────────────────────────────────────

    def _invalidate_pending(self):
        self._epoch += 1
        self._pending = None
        self._accept_after = time.perf_counter()

    def _suspend(self, reason: str):
        self._invalidate_pending()
        self._status = SlotStatus.PAUSED
        self._armed_device = None
        self._stop_reason = reason

    def _arm(self, *, require_resume=False) -> bool:
        if self._measurement_version:
            self._input_version = self._measurement_version()
            if self._input_version is None:
                self._suspend("输入无效: 测量项已移除或未生效")
                return False
        if self._target and self._device_status:
            status = self._device_status()
            if not status or not status.output_allowed:
                self._suspend("禁止输出: " + (status.message if status else "等待健康 ART 采集"))
                return False
            if require_resume:
                self._suspend("真实输出待确认，请手动恢复")
                return False
            if self._pid_device is not status:
                self._pid.reset()
                self._pid_device = status
            self._observed_device = self._armed_device = status
        self._invalidate_pending()
        self._status = SlotStatus.RUNNING
        self._stop_reason = ""
        self._trend_errors.clear()
        if self._target and self._sender is None:
            self._sender = self._create_sender()
        return True

    def sync_measurement(self) -> bool:
        """只撤销本输入定义发生变化的任务。删除、重建同名项也不能复用旧许可。"""
        if not self._measurement_version or self._status == SlotStatus.IDLE:
            return False
        version = self._measurement_version()
        if version == self._input_version:
            return False
        initial = self._input_version == 0 and self._last_value is None
        self._input_version = version
        self._last_value = self._last_error = None
        self._pid.reset()
        self._trend_errors.clear()
        if version is None:
            self.report_invalid("测量项已移除或未生效")
        elif not initial and self._target and self._status == SlotStatus.RUNNING:
            self._suspend("测量定义已改变，请检查后手动恢复输出")
        else:
            self._invalidate_pending()
            if self._stop_reason == "输入无效: 测量项已移除或未生效":
                self._stop_reason = "测量项已恢复，请手动恢复"
        return True

    def sync_device(self):
        """即使无新帧也撤销许可；设备重新健康后等待显式恢复。"""
        if not self._device_status or self._status == SlotStatus.IDLE:
            return
        status = self._device_status()
        if status is not self._observed_device:
            self._observed_device = status
            self._last_value = self._last_error = None
            self._pid.reset()
            self._invalidate_pending()
        if not self._target:
            return
        if self._status == SlotStatus.RUNNING and self._armed_device is not status:
            self._suspend("采集状态已改变，请检查设备后手动恢复")
        if not status or not status.output_allowed:
            reason = "禁止输出: " + (status.message if status else "等待健康 ART 采集")
            if self._stop_reason != reason:
                self._suspend(reason)
        elif self._stop_reason.startswith("禁止输出: "):
            self._stop_reason = "采集已恢复，请手动恢复输出"

    def accepts_frame(self, snapshot) -> bool:
        if self._input_version is None:
            return False
        if not self._device_status:
            return True
        status = self._device_status()
        if not status:
            return not self._target
        if status.state not in ("healthy", "simulating"):
            return False
        if getattr(snapshot, "device_generation", 0) != status.generation:
            return False
        if getattr(snapshot, "source", None) != status.source:
            return False
        acquired_at = getattr(snapshot, "acquired_at", None)
        if acquired_at is None or not status.accepts_timestamp(acquired_at, time.perf_counter()):
            return False
        return not self._target or self._status != SlotStatus.RUNNING or (
            self._armed_device is status and snapshot.acquired_at > self._accept_after
        )

    def _can_write(self) -> bool:
        """在实际写调用前再次检查，覆盖建连、等待 executor 和 DAC 读取期间的撤销。"""
        device = self._armed_device
        return (
            self._status == SlotStatus.RUNNING
            and self._sending_epoch == self._epoch
            and self._sending_version is not None
            and (not self._measurement_version or self._sending_version == self._measurement_version())
            and (not self._device_status or (
                device is not None and device is self._device_status()
                and device.accepts_timestamp(self._sending_at, time.perf_counter())
            ))
            and (not self._input_blocked or not self._input_blocked())
        )

    async def start(self, *, require_resume=False):
        self._pid.reset()
        self._sender_error = ""
        self._first_send_logged = False
        self._frames_skipped = 0
        self._guard_logged_at = 0.0
        self._guard_suppressed = 0
        self._arm(require_resume=require_resume)
        logger.info('FeedbackWorker "%s" started (%s)', self.worker_id, self.status.value)

    def deactivate(self):
        """先撤销许可与待处理值，随后才能等待已开始的调用收尾。"""
        self._invalidate_pending()
        self._armed_device = None
        self._status = SlotStatus.IDLE

    async def stop(self):
        self.deactivate()
        task = self._consumer
        if task is not None:
            if not self._processing:
                # 尚在排队等设备锁，未进入发送。正在执行的 RPC 则必须自然结束。
                task.cancel()
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))
            self._consumer = None
        if self._sender:
            await self._sender.close()
            self._sender = None
        logger.info('FeedbackWorker "%s" stopped', self.worker_id)

    async def pause(self):
        if self._status == SlotStatus.RUNNING:
            self._suspend("")
            logger.info('FeedbackWorker "%s" paused', self.worker_id)

    async def resume(self):
        if self._status == SlotStatus.PAUSED:
            if not self._arm():
                raise ValueError(self._stop_reason)
            logger.info('FeedbackWorker "%s" resumed', self.worker_id)

    def report_invalid(self, reason: str):
        """
        输入测量项本帧无效 (比值分母接近 0 / 源测量缺失等)。

        RUNNING → 立即暂停并记录 stop_reason, 等待用户 resume();
        PAUSED  → 仅刷新原因文本; IDLE(已停止) 忽略。
        原因不变时不重复告警, 避免逐帧刷日志。
        """
        if self._status == SlotStatus.IDLE:
            return

        text = f"输入无效: {reason}"
        if self._status == SlotStatus.RUNNING or text != self._stop_reason:
            self._suspend(text)
            logger.warning(
                'FeedbackWorker "%s" 已自动暂停: %s', self.worker_id, text,
            )

    # ── 核心处理 ───────────────────────────────────────────────

    def offer(self, value: float, *, acquired_at: float | None = None):
        """单槽邮箱，只保留最新值。等待慢发送时读数继续刷新。"""
        if self._status == SlotStatus.IDLE:
            return
        if not math.isfinite(value):
            self.report_invalid("测量值不是有限数")
            return
        self._last_value = value
        self._last_error = self.pid_config.preset_value - value
        if self._status != SlotStatus.RUNNING:
            return
        if self._pending is not None:
            self.frames_coalesced += 1
        self._pending = value
        self._pending_at = time.perf_counter() if acquired_at is None else acquired_at
        if self._consumer is None:
            self._consumer = asyncio.create_task(
                self._consume_latest(), name=f"feedback-{self.worker_id}",
            )

    async def _consume_latest(self):
        try:
            while self._pending is not None:
                # 在取得设备锁后才取最新值和计算 PID，避免排队的旧增量被重放。
                if self._send_lock is None:
                    await self._process_pending()
                else:
                    async with self._send_lock:
                        await self._process_pending()
                if self._on_processed:
                    self._on_processed()
                if self._pending is not None:
                    await asyncio.sleep(0)
        except Exception:
            logger.exception('FeedbackWorker "%s" 消费异常', self.worker_id)
            self.report_invalid("反馈处理异常")
            if self._on_processed:
                self._on_processed()
        finally:
            self._consumer = None

    async def _process_pending(self):
        value, self._pending = self._pending, None
        if value is not None and self._status == SlotStatus.RUNNING:
            await self._process_value(value, acquired_at=self._pending_at)

    async def process(self, value: float, *, acquired_at: float | None = None):
        """
        处理单个测量值。

        由 FeedbackManager 调用，传入已提取的测量值。
        先无条件刷新订阅值 (last_value/last_error); 非 RUNNING 状态
        (PAUSED/IDLE) 仅刷新值, 不执行 PID 计算与发送。
        """
        if not math.isfinite(value):
            self.report_invalid("测量值不是有限数")
            return
        await self._process_value(value, acquired_at=acquired_at)

    async def _process_value(self, value: float, *, acquired_at: float | None = None):
        """消费已由 offer/process 检查的有限值；等待后仅复查可变运行状态。"""
        epoch = self._epoch
        self.sync_device()
        if self.sync_measurement() or epoch != self._epoch:
            return
        now = time.perf_counter()
        if acquired_at is None:
            acquired_at = now
        if self._armed_device and not self._armed_device.accepts_timestamp(acquired_at, now):
            return
        self._last_value = value
        self._last_error = self._config.pid_config.preset_value - value

        if self._status != SlotStatus.RUNNING:
            return
        if self._input_blocked and self._input_blocked():
            return
        if self._processing:
            # 上一帧仍在发送中 (网络慢/不可达), 跳过本帧避免并发堆积
            return
        if time.monotonic() < self._next_retry_ts:
            # 发送失败冷却期, 跳过发送 (last_value 仍更新)
            return

        self._processing = True
        self._sending_epoch = self._epoch
        self._sending_at = acquired_at
        self._sending_version = self._input_version
        sent_error = self._last_error
        try:
            pid_cfg = self._config.pid_config

            # ── 功能1: 单帧大幅误差保护 ──
            # 示波器偶发卡顿会产生单帧错误测量值; |error|/|preset| 超过
            # 阈值时跳过该帧不发送, 避免参数大幅跳跃 (preset=0 时跳过保护)。
            # 只保护真正发往目标的参数: 无目标(仅测试) worker 不产生输出,
            # 跳帧没有保护对象, 只应照常计算 PID 并刷新读数。
            if (self._target is not None and pid_cfg.max_error_ratio > 0
                    and abs(pid_cfg.preset_value) > 1e-9):
                ratio = abs(self._last_error) / abs(pid_cfg.preset_value)
                if ratio > pid_cfg.max_error_ratio:
                    self._frames_skipped += 1
                    self._log_error_guard(ratio, pid_cfg.max_error_ratio)
                    return
            self._clear_error_guard_log()

            delta = self._pid.step(value)
            self._frames_processed += 1
            if delta is not None and self._target:
                if not self._can_write():
                    return
                ok = await self._send_to_target(delta)
                if not self._can_write():
                    return
                if ok:
                    # ── 功能2: 误差趋势检测 ──
                    # 每 trend_window 次成功反馈检查: |末误差| > |首误差|
                    # (不降反增) → 暂停 worker, 等待手动恢复。
                    self._check_error_trend(sent_error)
                else:
                    self._next_retry_ts = time.monotonic() + RETRY_COOLDOWN_S
            elif delta is not None:
                logger.debug(
                    f'Worker "{self.worker_id}" computed delta={delta:.6f} '
                    f"(no target configured)"
                )
        except Exception as e:
            if self._sending_epoch == self._epoch:
                self._next_retry_ts = time.monotonic() + RETRY_COOLDOWN_S
            logger.error(f'FeedbackWorker "{self.worker_id}" error: {e}', exc_info=True)
        finally:
            self._sending_epoch = -1
            self._sending_version = None
            self._processing = False

    async def _send_to_target(self, delta: float) -> bool:
        """三类 sender 共用调整接口。旧调用的结果不计入当前运行期。"""
        target = self._target
        if self._sender is None or target is None:
            return False
        try:
            ok = await self._sender.adjust_delta(delta)
        except Exception:
            logger.exception('Worker "%s" 发送异常', self.worker_id)
            return False
        if not self._can_write():
            return False
        name = type(target).__name__.removesuffix("Target").upper()
        if not ok:
            logger.warning('Worker "%s" %s 发送失败 delta=%+.6f', self.worker_id, name, delta)
            return False
        if not self._first_send_logged:
            self._first_send_logged = True
            logger.info('Worker "%s" 首次反馈成功 → %s %s:%d delta=%+.6f',
                        self.worker_id, name, target.ip, target.port, delta)
        else:
            logger.debug('Worker "%s" delta=%+.6f → %s %s:%d',
                         self.worker_id, delta, name, target.ip, target.port)
        return True

    def _log_error_guard(self, ratio: float, limit: float) -> None:
        """单帧误差保护告警: 首次立即打印, 持续超限时按间隔汇总, 不逐帧刷屏。"""
        now = time.monotonic()
        if self._guard_logged_at > 0.0 and now - self._guard_logged_at < GUARD_LOG_INTERVAL_S:
            self._guard_suppressed += 1
            return
        suppressed, self._guard_suppressed = self._guard_suppressed, 0
        self._guard_logged_at = now
        logger.warning(
            'Worker "%s" 单帧误差保护: |误差|/|目标| = %.0f%% > %.0f%%, '
            '跳过该帧 (累计跳过 %d, 上次告警后另有 %d 次%s)',
            self.worker_id, ratio * 100, limit * 100,
            self._frames_skipped, suppressed,
            "已超限但未重复打印" if suppressed else "超限",
        )

    def _clear_error_guard_log(self) -> None:
        """恢复正常计算后复位限流状态; 有被抑制的帧时汇总一条 INFO。"""
        suppressed, self._guard_suppressed = self._guard_suppressed, 0
        self._guard_logged_at = 0.0
        if suppressed:
            logger.info(
                'Worker "%s" 单帧误差保护已恢复: 限流期间另有 %d 帧被跳过, 累计 %d',
                self.worker_id, suppressed, self._frames_skipped,
            )

    def _check_error_trend(self, sent_error):
        """
        误差趋势检测 (功能2): 每 trend_window 次成功反馈检查一次,
        若 |末误差| > |首误差| (误差不降反增) → 暂停 worker 并记录原因。

        暂停后由用户手动恢复 (resume 会清空趋势窗口与原因)。
        """
        pid_cfg = self._config.pid_config
        if pid_cfg.trend_window <= 0:
            return
        self._trend_errors.append(sent_error)
        if len(self._trend_errors) < pid_cfg.trend_window:
            return
        first, last = self._trend_errors[0], self._trend_errors[-1]
        self._trend_errors.clear()
        if abs(last) > abs(first):
            self._stop_reason = (
                f"误差趋势变差: |误差| {abs(first):.4f} → {abs(last):.4f} "
                f"({pid_cfg.trend_window} 次反馈后不降反增)"
            )
            self._suspend(self._stop_reason)
            logger.warning(
                'FeedbackWorker "%s" 已自动暂停: %s',
                self.worker_id, self._stop_reason,
            )

    def _create_sender(self) -> Optional[Any]:
        """
        根据目标配置创建发送器实例。

        使用 lazy import 避免循环依赖。
        失败时记录错误并设置 self._sender_error，返回 None。
        """
        if self._target is None:
            return None

        options = {"write_allowed": self._can_write} if self._device_status else {}
        try:
            if isinstance(self._target, Ad9910Target):
                from scope.io.ad9910_sender import Ad9910Sender  # noqa: F811
                return Ad9910Sender(
                    **options,
                    ip=self._target.ip,
                    port=self._target.port,
                    device_id=self._target.device_id,
                    profile=self._target.profile,
                )

            if isinstance(self._target, RtmqTarget):
                from scope.io.rtmq_sender import RtmqSender
                return RtmqSender(
                    **options,
                    ip=self._target.ip,
                    port=self._target.port,
                    card_index=self._target.card_index,
                    sbg_channel=self._target.sbg_channel,
                )

            if isinstance(self._target, DACTarget):
                from scope.io.dac_sender import DACMapping, DACSender
                return DACSender(
                    **options,
                    ip=self._target.ip,
                    port=self._target.port,
                    mapping=DACMapping(scale=self._target.scale),
                )
        except Exception as e:
            self._sender_error = str(e)
            logger.error(
                'Worker "%s" 创建 sender 失败 (%s): %s',
                self.worker_id,
                type(self._target).__name__,
                e,
            )

        return None
