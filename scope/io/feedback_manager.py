"""
FeedbackManager — 反馈管理器（简化调度器）

职责:
  - 管理共享测量订阅与设备状态订阅
  - 管理 worker 生命周期
  - 并发分发数据给所有 worker
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import math
import threading
import time
import weakref
from typing import Optional

from scope.model.enums import SlotStatus
from scope.runtime import DeviceStatus, EventBus, MeasurementStatus
from scope.runtime import FeedbackStatusSnapshot, FeedbackWorkerStatus
from scope.runtime.pid_controller import PidConfig
from .feedback_worker import (
    Ad9910Target,
    DACTarget,
    FeedbackConfig,
    FeedbackWorker,
    RtmqTarget,
    target_from_dict,
    target_to_dict,
)

logger = logging.getLogger(__name__)

# 反馈状态发布节流: 分发循环每帧触发, 全量快照最多 10Hz 发布,
# 避免高频 feedback.status 快照在 UI 主线程产生不必要的刷新压力。
STATUS_PUBLISH_INTERVAL_S: float = 0.1


class _InvalidInputs:
    """测量线程只锁存订阅中各 tag 的最新原因，状态转换由 asyncio 线程执行。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._keys = set()
        self._handling = set()
        self._pending = {}

    def track(self, keys):
        with self._lock:
            self._keys = set(keys)
            self._pending = {k: v for k, v in self._pending.items() if k in self._keys}

    def observe(self, snapshot):
        with self._lock:
            for key, reason in snapshot.invalid_reasons.items():
                if key in self._keys:
                    self._pending[key] = reason

    def blocked(self, key):
        with self._lock:
            return key in self._pending or key in self._handling

    def take(self):
        with self._lock:
            pending, self._pending = self._pending, {}
            self._handling.update(pending)
            return pending

    def handled(self):
        with self._lock:
            self._handling.clear()


class FeedbackManager:
    """反馈管理器 — 数据分发 + 生命周期管理"""

    def __init__(self, event_bus: Optional[EventBus] = None):
        self._event_bus = event_bus
        self._workers: dict[str, FeedbackWorker] = {}
        # 仅保留已移除任务的最后 pid_revision，供同一 Manager 生命周期内
        # 同名重建继续推进版本；在位任务以自身版本为权威。仅内存态，不跨重启。
        self._removed_pid_revisions: dict[str, int] = {}
        self._queue = None
        self._invalid = _InvalidInputs()
        self._send_locks = weakref.WeakValueDictionary()
        self._dirty = False
        self._retiring: set[asyncio.Task] = set()
        self._device_queue = None
        self._last_device = None
        self._measurement_queue = None
        self._last_measurement = None
        # 设备可能早于 Manager.start 完成启动，构造时就订阅状态。
        self._subscribe_status()
        self._lock = asyncio.Lock()
        self._running = False
        self._dispatch_task = None
        self._last_status_ts: float = 0.0

    # ── 生命周期 ───────────────────────────────────────────────

    def _subscribe_status(self):
        if (self._device_queue is None and self._event_bus
                and "device.status" in self._event_bus.topics):
            self._device_queue = self._event_bus.subscribe("device.status")
        if (self._measurement_queue is None and self._event_bus
                and "measurement.status" in self._event_bus.topics):
            self._measurement_queue = self._event_bus.subscribe("measurement.status")

    def _measurement_status(self) -> Optional[MeasurementStatus]:
        queue = self._measurement_queue
        return queue.snapshot() if queue is not None else None

    def _measurement_version(self, key: str) -> Optional[int]:
        status = self._measurement_status()
        return status.tag_versions.get(key) if status else 0

    def _sync_measurements(self):
        status = self._measurement_status()
        if status is not self._last_measurement:
            self._last_measurement = status
            for worker in self._workers.values():
                worker.sync_measurement()
            self._mark_dirty()
        return status

    def _device_status(self) -> Optional[DeviceStatus]:
        # 独占容量 1 的订阅，读最新值而不出队，executor 可立即看见许可撤销。
        queue = self._device_queue
        return queue.snapshot() if queue is not None else None

    def _send_lock(self, target):
        if target is None:
            return None
        unit = getattr(target, "device_id", getattr(target, "card_index", None))
        key = (type(target), target.ip, target.port, unit)
        if (lock := self._send_locks.get(key)) is None:
            lock = self._send_locks[key] = asyncio.Lock()
        return lock

    def _track_inputs(self):
        self._invalid.track(w.measurement_key for w in self._workers.values())

    def _mark_dirty(self):
        self._dirty = True

    async def start(self):
        """启动管理器（开始分发协程）"""
        if self._running:
            return

        self._running = True
        self._track_inputs()
        if self._event_bus and self._queue is None:
            self._subscribe_status()
            self._queue = self._event_bus.subscribe("frame.fitted", on_publish=self._observe_invalid)
        self._dispatch_task = asyncio.create_task(self._dispatch_loop())
        logger.info("FeedbackManager started")

    async def stop(self):
        """停止管理器"""
        self._running = False
        for worker in self._workers.values():
            worker.deactivate()
        if self._dispatch_task:
            self._dispatch_task.cancel()
            await asyncio.gather(self._dispatch_task, return_exceptions=True)
            self._dispatch_task = None
        if self._event_bus and self._queue is not None:
            self._event_bus.unsubscribe("frame.fitted", self._queue)
            self._queue = None
        if self._device_queue is not None:
            self._event_bus.unsubscribe("device.status", self._device_queue)
            self._device_queue = None
        if self._measurement_queue is not None:
            self._event_bus.unsubscribe("measurement.status", self._measurement_queue)
            self._measurement_queue = None
        await self.stop_all_workers()
        self._invalid.track(())
        logger.info("FeedbackManager stopped")

    # ── Worker 管理 ───────────────────────────────────────────

    def _new_worker(self, config, pid_revision=0):
        return FeedbackWorker(
            config, device_status=self._device_status, on_processed=self._mark_dirty,
            input_blocked=lambda: self._invalid.blocked(config.measurement_key),
            measurement_version=lambda: self._measurement_version(config.measurement_key),
            send_lock=self._send_lock(config.target), pid_revision=pid_revision,
        )

    def _retire(self, worker):
        """立即撤销，后台等待旧 RPC 并释放连接。避免命令队列被一个慢目标拖住。"""
        worker.deactivate()

        async def cleanup():
            try:
                await worker.stop()
            except Exception:
                logger.exception("反馈资源回收失败: %s", worker.worker_id)

        task = asyncio.create_task(cleanup(), name=f"retire-{worker.worker_id}")
        self._retiring.add(task)
        task.add_done_callback(self._retiring.discard)

    async def add_worker(
        self,
        config: FeedbackConfig,
        publish: bool = True,
        *, require_resume: bool = False,
    ) -> str:
        """添加反馈 worker"""
        if config.worker_id in self._workers:
            raise KeyError(f'worker_id "{config.worker_id}" already exists')
        # 直接调用方（非 Web/配置路径）也使用同一套有限数/窗口/目标校验。
        _validated_pid(config.pid_config)
        _validated_target(config.target)

        async with self._lock:
            if config.worker_id in self._workers:
                raise KeyError(f'worker_id "{config.worker_id}" already exists')
            last = self._removed_pid_revisions.get(config.worker_id)
            worker = self._new_worker(config, 0 if last is None else last + 1)
            self._removed_pid_revisions.pop(config.worker_id, None)
            self._workers[config.worker_id] = worker
            self._track_inputs()

        await worker.start(require_resume=require_resume)
        logger.info(f'FeedbackWorker "{config.worker_id}" added (measurement={config.measurement_key})')
        if publish:
            self._publish_status()
        return config.worker_id

    async def remove_worker(self, worker_id: str) -> Optional[FeedbackWorker]:
        """移除反馈 worker"""
        async with self._lock:
            worker = self._workers.pop(worker_id, None)
            if worker is not None:
                self._removed_pid_revisions[worker_id] = worker.pid_revision
            self._track_inputs()

        if worker:
            self._retire(worker)
            logger.info(f'FeedbackWorker "{worker_id}" removed')
            self._publish_status()
        return worker

    async def pause_worker(self, worker_id: str):
        """暂停指定 worker"""
        async with self._lock:
            worker = self._workers.get(worker_id)
        if worker:
            await worker.pause()
            self._publish_status()

    async def resume_worker(self, worker_id: str):
        """恢复指定 worker"""
        async with self._lock:
            worker = self._workers.get(worker_id)
        if worker:
            worker.sync_measurement()
            if worker.measurement_key in self._apply_invalid():
                self._publish_status()
                raise ValueError("刚收到无效测量，请检查后重新恢复")
            try:
                await worker.resume()
            finally:
                self._publish_status()

    async def stop_all_workers(self):
        """停止所有 worker"""
        async with self._lock:
            workers = list(self._workers.values())
        for worker in workers:
            worker.deactivate()
        await asyncio.gather(*(worker.stop() for worker in workers), *self._retiring)

    async def update_worker_pid(
        self, worker_id: str, pid_config: PidConfig, expected_pid_revision=None,
    ):
        """更新指定 worker 的 PID 参数；旧版本或非法值不修改 worker。"""
        pid_config = _validated_pid(pid_config)
        async with self._lock:
            worker = self._workers.get(worker_id)
            if worker is None:
                raise KeyError(f'worker_id "{worker_id}" not found')
            if expected_pid_revision is not None and expected_pid_revision != worker.pid_revision:
                raise ValueError("PID configuration changed; reopen the editor")
            worker.update_pid_config(pid_config)
            self._publish_status()

    async def set_worker_setpoint(self, worker_id: str, value: float) -> dict:
        async with self._lock:
            worker = self._workers.get(worker_id)
            if worker is None:
                raise KeyError(f'worker_id "{worker_id}" not found')
            result = worker.set_setpoint(value)
            self._publish_status()
            return result

    def feedback_worker_snapshot(self, worker_id: Optional[str] = None):
        """仅在运行线程调用，返回无运行对象引用的独立数据。"""
        workers = dataclasses.asdict(self._build_status_snapshot())["workers"]
        if worker_id is None:
            return workers
        for worker in workers:
            if worker["worker_id"] == worker_id:
                return worker
        raise KeyError(f'worker_id "{worker_id}" not found')

    async def update_worker_target(self, worker_id: str, target, expected_pid_revision=None):
        """新目标需重新确认，旧目标的在途发送和连接由原 worker 收尾。

        ``target=None`` 表示显式移除目标；旧版本或非法目标在替换前拒绝，
        不触碰原 worker。目标更新后（含移除目标）worker 保持暂停，等待人工恢复。
        """
        target = _validated_target(target)
        async with self._lock:
            worker = self._workers.get(worker_id)
            if not worker:
                raise KeyError(f'worker_id "{worker_id}" not found')
            if expected_pid_revision is not None and expected_pid_revision != worker.pid_revision:
                raise ValueError("PID configuration changed; reopen the editor")
            config = FeedbackConfig(worker_id, worker.measurement_key, worker.pid_config, target)
            replacement = self._new_worker(config, worker.pid_revision + 1)
            self._retire(worker)
            self._workers[worker_id] = replacement
            await replacement.start(require_resume=True)
            # 目标更新（包括移除目标）后统一暂停等待人工恢复；无目标时
            # ``_arm`` 不会因 require_resume 自行暂停，这里显式暂停。
            if replacement.status == SlotStatus.RUNNING:
                await replacement.pause()
        self._publish_status()

    # ── 配置管理 ───────────────────────────────────────────────

    def get_config(self) -> list[dict]:
        """导出所有 worker 配置（用于保存）"""
        return [
            {
                "worker_id": w.worker_id,
                "measurement_key": w.measurement_key,
                "pid_config": dataclasses.asdict(w.pid_config),
                "target": target_to_dict(w.target),
            }
            for w in self._workers.values()
        ]

    async def load_config(self, config_list: list[dict], *, expected_measurement_revision=None):
        """先验证完整批次，再替换旧任务。恢复真实目标时不会创建发送器。"""
        if not isinstance(config_list, list):
            raise ValueError("反馈配置应为列表")
        async with self._lock:
            status = self._measurement_status()
            if expected_measurement_revision is not None and (
                status is None or status.revision != expected_measurement_revision
            ):
                raise ValueError("测量版本已改变，请核对后重新加载反馈")
            replacements = {}
            for item in config_list:
                config = self._parse_worker_config(item)
                if config.worker_id in replacements:
                    raise ValueError(f"反馈任务编号重复 {config.worker_id}")
                old = self._workers.get(config.worker_id)
                if old is not None:
                    revision = old.pid_revision + 1
                else:
                    last = self._removed_pid_revisions.get(config.worker_id)
                    revision = 0 if last is None else last + 1
                worker = self._new_worker(config, revision)
                await worker.start(require_resume=True)
                replacements[config.worker_id] = worker

            previous, self._workers = self._workers, replacements
            for worker_id in replacements:
                self._removed_pid_revisions.pop(worker_id, None)
            for worker in previous.values():
                if worker.worker_id not in replacements:
                    self._removed_pid_revisions[worker.worker_id] = worker.pid_revision
                self._retire(worker)
            self._track_inputs()
        self._publish_status()

    @staticmethod
    def parse_worker_config(item: dict) -> FeedbackConfig:
        """权威校验单个反馈任务配置（add 与 load_batch 共用同一套规则）。"""
        if not isinstance(item, dict) or not all(
            isinstance(item.get(key), str) and item[key].strip()
            for key in ("worker_id", "measurement_key")
        ):
            raise ValueError("反馈任务或测量标识无效")
        if not isinstance(item.get("pid_config"), dict):
            raise ValueError("缺少有效的 PID 配置")
        try:
            pid = PidConfig(**item["pid_config"])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"PID 配置无效: {exc}") from exc
        pid = _validated_pid(pid)
        raw = item.get("target")
        if raw is not None and not isinstance(raw, dict):
            raise ValueError("反馈目标应为对象")
        target = _validated_target(raw)
        return FeedbackConfig(item["worker_id"], item["measurement_key"], pid, target)

    @staticmethod
    def _parse_worker_config(item: dict) -> FeedbackConfig:
        """兼容旧调用名；规则与 :meth:`parse_worker_config` 相同。"""
        return FeedbackManager.parse_worker_config(item)

    # ── 数据分发 ───────────────────────────────────────────────

    def _observe_invalid(self, snapshot):
        if not getattr(snapshot, "invalid_reasons", None):
            return
        status = self._device_status()
        if status and getattr(snapshot, "device_generation", 0) != status.generation:
            return  # 旧设备计算完成较晚，不能暂停新代次的任务
        specs = self._measurement_status()
        if specs and getattr(snapshot, "measurement_revision", 0) != specs.revision:
            return
        self._invalid.observe(snapshot)

    def _apply_invalid(self):
        pending = self._invalid.take()
        if pending:
            try:
                for worker in self._workers.values():
                    reason = pending.get(worker.measurement_key)
                    if reason:
                        worker.report_invalid(reason)
                self._mark_dirty()
            finally:
                self._invalid.handled()
        return pending

    async def _dispatch_snapshot(self, snapshot):
        """仅分发，任何 worker 的设备调用都不在这里等待。"""
        specs = self._sync_measurements()
        if specs and getattr(snapshot, "measurement_revision", 0) != specs.revision:
            return
        flat = snapshot.as_flat_dict()
        invalid = getattr(snapshot, "invalid_reasons", None) or {}
        for worker in self._workers.values():
            if worker.status == SlotStatus.IDLE or not worker.accepts_frame(snapshot):
                continue
            key = worker.measurement_key
            if reason := invalid.get(key):
                worker.report_invalid(reason)
            elif (value := flat.get(key)) is not None:
                worker.offer(value, acquired_at=getattr(snapshot, "acquired_at", None))
        self._mark_dirty()
        await asyncio.sleep(0)

    async def _dispatch_loop(self):
        if self._queue is None:
            return
        while self._running:
            try:
                status = self._device_status()
                if status is not self._last_device:
                    self._last_device = status
                    for worker in self._workers.values():
                        worker.sync_device()
                    self._mark_dirty()

                self._sync_measurements()
                snapshot = self._queue.get_nowait()
                self._apply_invalid()
                if snapshot is not None:
                    await self._dispatch_snapshot(snapshot)

                # 旧发送完成时即使没有新帧也要把趋势暂停或错误同步给 UI。
                if self._dirty and time.monotonic() - self._last_status_ts >= STATUS_PUBLISH_INTERVAL_S:
                    self._publish_status()
                if snapshot is None:
                    await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("FeedbackManager dispatch error")
                await asyncio.sleep(0.1)

    # ── 状态发布 ───────────────────────────────────────────────

    def _publish_status(self):
        """发布当前 worker 状态快照到 feedback.status topic。"""
        if not self._event_bus:
            return
        self._last_status_ts = time.monotonic()
        self._dirty = False
        snapshot = self._build_status_snapshot()
        self._event_bus.publish("feedback.status", snapshot)

    def _build_status_snapshot(self) -> FeedbackStatusSnapshot:
        """构建当前全部 worker 状态快照。"""
        workers = list(self._workers.values())
        worker_statuses = []
        running_count = 0
        for w in workers:
            if w.status == SlotStatus.RUNNING:
                running_count += 1
            chain_type, target_info = _extract_target_info(w.target)
            worker_statuses.append(FeedbackWorkerStatus(
                worker_id=w.worker_id,
                status=w.status.value,
                measurement_key=w.measurement_key,
                last_value=w.last_value,
                last_error=w.last_error,
                errors_std=w._pid.errors_std,
                errors_count=w._pid.errors_count,
                frames_processed=w.frames_processed,
                preset_value=w.pid_config.preset_value,
                deadband=w.pid_config.deadband,
                kp=w.pid_config.kp,
                ki=w.pid_config.ki,
                kd=w.pid_config.kd,
                output_limit=w.pid_config.output_limit,
                i_limit=w.pid_config.i_limit,
                window_size=w.pid_config.window_size,
                max_error_ratio=w.pid_config.max_error_ratio,
                trend_window=w.pid_config.trend_window,
                chain_type=chain_type,
                target_info=target_info,
                sender_error=w._sender_error,
                stop_reason=w.stop_reason,
                frames_skipped=w.frames_skipped,
                frames_coalesced=w.frames_coalesced,
                pid_revision=w.pid_revision,
            ))
        return FeedbackStatusSnapshot(
            workers=worker_statuses,
            running_count=running_count,
            total_count=len(workers),
        )

    # ── 状态查询 ───────────────────────────────────────────────

    def list_workers(self) -> list[dict]:
        """列出所有 worker 状态（含运行时数据）"""
        return [
            {
                "worker_id": w.worker_id,
                "status": w.status.value,
                "measurement_key": w.measurement_key,
                "preset_value": w.pid_config.preset_value,
                "deadband": w.pid_config.deadband,
                "last_value": w.last_value,
                "last_error": w.last_error,
                "errors_std": w._pid.errors_std,
                "errors_count": w._pid.errors_count,
                "frames_processed": w.frames_processed,
                "kp": w.pid_config.kp,
                "ki": w.pid_config.ki,
                "kd": w.pid_config.kd,
                "output_limit": w.pid_config.output_limit,
                "i_limit": w.pid_config.i_limit,
                "window_size": w.pid_config.window_size,
            }
            for w in self._workers.values()
        ]

    async def describe_workers(self) -> dict:
        """在 Manager 运行线程返回完整编辑数据（GET /api/feedback 权威来源）。

        只读取当前 worker 对象；不依赖旧状态快照、新帧或 Web 草稿。
        """
        workers: list[dict] = []
        running_count = 0
        for worker in self._workers.values():
            if worker.status == SlotStatus.RUNNING:
                running_count += 1
            workers.append({
                "worker_id": worker.worker_id,
                "measurement_key": worker.measurement_key,
                "status": worker.status.value,
                "pid_revision": worker.pid_revision,
                "pid_config": dataclasses.asdict(worker.pid_config),
                "target": target_to_dict(worker.target),
            })
        return {
            "workers": workers,
            "running_count": running_count,
            "total_count": len(workers),
        }

    def get_active_count(self) -> tuple[int, int]:
        """返回 (running_count, total_count)"""
        running = sum(
            1 for w in self._workers.values()
            if w.status == SlotStatus.RUNNING
        )
        return running, len(self._workers)

    def get_worker_target(self, worker_id: str):
        """获取指定 worker 的 target config（UI 编辑用）。"""
        worker = self._workers.get(worker_id)
        return worker.target if worker else None


# ── 辅助函数 ─────────────────────────────────────────────────

def _validated_pid(pid_config) -> PidConfig:
    """PID 参数的统一权威校验：有限数、整型窗口且窗口为正/非负。"""
    if isinstance(pid_config, dict):
        try:
            pid_config = PidConfig(**pid_config)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"PID 配置无效: {exc}") from exc
    if not isinstance(pid_config, PidConfig):
        raise ValueError("缺少有效的 PID 配置")
    if not all(type(v) in (float, int) and math.isfinite(v)
               for v in vars(pid_config).values()):
        raise ValueError("PID 参数必须是有限数")
    if (type(pid_config.window_size) is not int or pid_config.window_size <= 0
            or type(pid_config.trend_window) is not int or pid_config.trend_window < 0):
        raise ValueError("PID 窗口无效")
    return pid_config


def _validated_target(raw):
    """反馈目标的统一权威校验；接受目标对象、原始 dict 或显式 None。"""
    if raw is None:
        return None
    if isinstance(raw, dict):
        try:
            target = target_from_dict(raw)
        except KeyError as exc:
            raise ValueError(f"反馈目标缺少字段 {exc}") from exc
        if target is None:
            raise ValueError("无法识别反馈目标类型")
    elif isinstance(raw, (Ad9910Target, RtmqTarget, DACTarget)):
        target = raw
    else:
        raise ValueError("反馈目标应为对象")
    if (not isinstance(target.ip, str) or not target.ip.strip()
            or type(target.port) is not int or not 1 <= target.port <= 65535):
        raise ValueError("反馈目标地址或端口无效")
    if isinstance(target, DACTarget):
        if type(target.scale) not in (int, float) or not math.isfinite(target.scale):
            raise ValueError("DAC scale 必须是有限数")
    elif any(type(v) is not int for k, v in vars(target).items() if k != "ip"):
        raise ValueError("反馈目标的设备与通道编号必须为整数")
    return target


def _extract_target_info(target) -> tuple[str, str]:
    """从 TargetConfig 提取 (chain_type, target_info)"""
    if target is None:
        return ("none", "")
    if isinstance(target, Ad9910Target):
        return ("ad9910", f"{target.ip}:{target.port}")
    if isinstance(target, RtmqTarget):
        return ("rtmq", f"{target.ip}:{target.port}")
    if isinstance(target, DACTarget):
        return ("dac", f"{target.ip}:{target.port}")
    return ("unknown", "")
