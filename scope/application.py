"""独立 Python 服务运行时：唯一装配、启停与权威状态读取入口。

本模块不依赖 Qt。Web 层只持有 Control 入口、EventBus 和 :meth:`authoritative_state`
的只读结果；内部 worker 不向 HTTP 暴露。
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
import math
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass, field
from typing import Any, Optional

from scope.config.settings import ConfigError, SettingsStore
from scope.hardware import DeviceConfig, DeviceManager, SimulatorDevice
from scope.hardware.device_settings import DeviceSettings
from scope.history.config import coerce_history_config
from scope.history.recorder import HistoryRecorder, disabled_history_status
from scope.io.feedback_command import FeedbackCommand, command_result_dto
from scope.io.feedback_command_worker import FeedbackCommandWorker
from scope.io.feedback_manager import FeedbackManager
from scope.io.feedback_rpyc_server import (
    DEFAULT_RPYC_HOST,
    DEFAULT_RPYC_PORT,
    FeedbackRpycServer,
)
from scope.runtime import (
    FeedbackStatusSnapshot,
    FittedSnapshot,
    MeasurementConfigWorker,
    MeasurementProcessor,
    RuntimeMetricsSnapshot,
    create_runtime_bus,
)
from scope.runtime.measurement_spec import MeasurementSpec
from scope.runtime.config_worker import ConfigWorker

logger = logging.getLogger(__name__)

# 正常退出时后台任务与线程的回收上限。驱动阻塞的极端情况仍由原有线程模型决定，
# 不能通过强杀线程伪造已释放设备。
_ASYNC_JOIN_TIMEOUT_S = 5.0
_LOOP_READY_TIMEOUT_S = 5.0
_RESTORE_DEFAULT_TIMEOUT_S = 10.0
# 正常退出时等待历史记录器封存尾段/刷盘/回收线程的上限；超时只进入状态/日志。
_HISTORY_STOP_TIMEOUT_S = 5.0

# 配置文档中的 MeasurementSpec 字段；name/channel_name 等展示字段与未知字段忽略。
_MEASUREMENT_SPEC_FIELDS: tuple[str, ...] = (
    "tag", "channel", "start_ms", "end_ms", "feature", "semantic",
    "numerator_tag", "denominator_tag", "plateau_check",
    "plateau_abs_v", "plateau_rel",
)
_DEVICE_CONFIG_FIELDS: tuple[str, ...] = (
    "sample_rate", "channels_enabled", "vertical_ranges",
    "channel_min_vals", "channel_max_vals",
    "trigger_source", "trigger_level", "trigger_slope",
    "record_length", "acquisition_mode",
)
_RESTORE_SOURCES = ("startup", "web")
_MISSING = object()


def device_settings_from_config(config: Any) -> DeviceSettings:
    """从完整配置文档的 ``device`` 段构造并校验 :class:`DeviceSettings`。

    要求文档中显式包含完整的 ``device.params`` 与 ``device.config`` 对象；
    缺失或为空时抛出 ``ValueError``，避免用隐式默认值意外连接硬件。
    """
    if not isinstance(config, Mapping):
        raise ValueError("配置文档必须是对象")
    device = config.get("device")
    if not isinstance(device, Mapping):
        raise ValueError("配置文档缺少 device 段")
    raw_params = device.get("params")
    raw_cfg = device.get("config")
    if not isinstance(raw_params, Mapping) or not raw_params:
        raise ValueError("配置文档缺少有效的 device.params")
    if not isinstance(raw_cfg, Mapping) or not raw_cfg:
        raise ValueError("配置文档缺少有效的 device.config")
    cfg_kwargs = {
        key: copy.deepcopy(raw_cfg[key])
        for key in _DEVICE_CONFIG_FIELDS
        if key in raw_cfg
    }
    try:
        device_cfg = DeviceConfig(**cfg_kwargs)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"device.config 无效: {exc}") from exc
    return DeviceSettings.validated(dict(raw_params), device_cfg)


def measurement_specs_from_config(config: Any) -> list[MeasurementSpec]:
    """从完整配置文档的 ``measurements`` 构造规格；展示/未知字段忽略。

    文档结构/类型已由 ``validate_config_document`` 校验；这里只构造
    :class:`MeasurementSpec`，业务合法性（重复 tag、未知 feature、窗口等）
    仍由 MeasurementControl/MeasurementConfigWorker 裁决整组。
    """
    if not isinstance(config, Mapping):
        raise ValueError("配置文档必须是对象")
    raw = config.get("measurements", [])
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise ValueError("measurements 必须是数组")
    specs: list[MeasurementSpec] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"measurements[{index}] 必须是对象")
        try:
            kwargs = {
                key: item[key] for key in _MEASUREMENT_SPEC_FIELDS if key in item
            }
            specs.append(MeasurementSpec(**kwargs))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"measurements[{index}] 无效: {exc}") from exc
    return specs


def measurement_result_payload(result: Any) -> dict[str, Any]:
    """MeasurementResult（或映射）→ PUT /api/measurements 的结果体（恢复复用）。"""
    if result is None:
        return {
            "ok": False, "request_id": "", "change_id": 0, "action": "",
            "outcome": "", "message": "", "status": None,
        }
    if isinstance(result, Mapping):
        get = result.get
        status_obj = get("status", None)
        ok = bool(get("ok", get("outcome") == "applied"))
        request_id = get("request_id", "")
        change_id = get("change_id", 0)
        action = get("action", "")
        outcome = get("outcome", "")
        message = get("message", "")
    else:
        status_obj = getattr(result, "status", None)
        ok = bool(getattr(result, "ok", False))
        request_id = getattr(result, "request_id", "")
        change_id = getattr(result, "change_id", 0)
        action = getattr(result, "action", "")
        outcome = getattr(result, "outcome", "")
        message = getattr(result, "message", "")
    if isinstance(change_id, bool) or not isinstance(change_id, int):
        change_id = 0
    status_dto: Optional[dict[str, Any]] = None
    if status_obj is not None:
        raw_versions = getattr(status_obj, "tag_versions", {})
        if isinstance(status_obj, Mapping):
            raw_versions = status_obj.get("tag_versions", {})
        try:
            versions = {
                str(tag): int(version) if not isinstance(version, bool) else 0
                for tag, version in dict(raw_versions or {}).items()
            }
        except (TypeError, ValueError):
            versions = {}
        revision = getattr(status_obj, "revision", 0)
        if isinstance(status_obj, Mapping):
            revision = status_obj.get("revision", 0)
        status_dto = {
            "revision": int(revision) if type(revision) is int else 0,
            "tag_versions": versions,
        }
    payload: dict[str, Any] = {
        "ok": ok,
        "request_id": request_id if isinstance(request_id, str) else str(request_id),
        "change_id": int(change_id),
        "action": action if isinstance(action, str) else str(action),
        "outcome": outcome if isinstance(outcome, str) else str(outcome),
        "message": message if isinstance(message, str) else str(message),
        "status": status_dto,
    }
    if payload["outcome"] in ("shutdown", "unavailable"):
        payload["error_code"] = payload["outcome"]
    return payload


@dataclass
class RestoreOperation:
    """一次启动/显式恢复的句柄：轮询/等待原 completion 的稳定入口。

    ``completion`` 是独立 Future；等待超时/客户端取消只结束等待，不会取消
    已经提交的测量或反馈核心命令。
    """

    restore_id: int
    source: str
    completion: Future = field(default_factory=Future, repr=False, compare=False)
    restore_feedback: bool = True
    config: Optional[dict] = None
    config_loader: Any = field(default=None, repr=False, compare=False)
    generation: int = 0
    measurement_command: Any = field(default=None, repr=False, compare=False)
    feedback_command: Any = field(default=None, repr=False, compare=False)
    feedback_configs: Any = None
    specs_count: int = 0
    measurement_result: Optional[dict] = None
    measurement_revision: Optional[int] = None
    delivered_feedback: bool = False
    task: Any = field(default=None, repr=False, compare=False)
    timestamp: float = field(default_factory=time.monotonic)

    def result(self, timeout: Optional[float] = None) -> dict[str, Any]:
        return self.completion.result(timeout=timeout)


async def _await_completion(completion: Any, timeout: float) -> Any:
    """异步等待核心 concurrent Future；超时/取消只结束等待，不取消核心。"""
    wrapped = asyncio.wrap_future(completion)
    return await asyncio.wait_for(asyncio.shield(wrapped), timeout=timeout)


class ScopeApplication:
    """装配设备、测量与反馈运行时，并管理唯一的后台进程生命周期。

    构造只创建服务对象与订阅，不启动任何线程或设备；``start()`` 只启动线程和
    异步消费者，不会自动应用配置、打开 ART/模拟器或放行真实输出。第一次实际采集
    必须由调用者通过 :attr:`config_control` 显式提交 ``apply``。
    """

    def __init__(
        self,
        *,
        mock: bool = False,
        simulator_factory: Callable[[], SimulatorDevice] | None = None,
        rpyc_enabled: bool = True,
        rpyc_host: str = DEFAULT_RPYC_HOST,
        rpyc_port: int = DEFAULT_RPYC_PORT,
        diagnostic_path: str = "logs/hardware.jsonl",
        settings: Any = None,
        restore_config_on_start: bool = False,
        auto_apply_device_on_start: bool = False,
        restore_timeout_s: float = _RESTORE_DEFAULT_TIMEOUT_S,
        history_config: Any = None,
        history_config_error: str = "",
        history_clock: Callable[[], float] | None = None,
        history_wall_clock: Callable[[], float] | None = None,
        history_poll_interval_s: float | None = None,
    ):
        self.instance_id: str = uuid.uuid4().hex
        self.mock: bool = bool(mock)
        if isinstance(restore_timeout_s, bool) or not isinstance(restore_timeout_s, (int, float)):
            raise TypeError("restore_timeout_s 必须是有限正数")
        timeout = float(restore_timeout_s)
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("restore_timeout_s 必须是有限正数")
        self.restore_timeout_s: float = timeout
        self.restore_config_on_start: bool = bool(restore_config_on_start)
        self.auto_apply_device_on_start: bool = bool(auto_apply_device_on_start)
        if settings is not None and not callable(getattr(settings, "load", None)):
            raise TypeError("settings 必须提供 load() 方法")
        # 默认不读取真实用户配置（默认 config/config.json）：只有显式开启启动恢复或自动应用设备
        # 且未注入 settings 时才构造默认 SettingsStore；main 会同时把同一 store 交给 Web 复用。
        if settings is None and (self.restore_config_on_start or self.auto_apply_device_on_start):
            settings = SettingsStore()
        self._settings: Any = settings

        self._lifecycle_lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._started = False
        self._closed = False
        self._running = False

        self.event_bus = create_runtime_bus()

        # 长期历史记录：构造时不启动线程、不建目录；仅显式 history_config 启用。
        # --mock 不构造记录器（即使配置开启）；未配置默认禁用且不读取真实用户目录。
        self._history_recorder: Optional[HistoryRecorder] = None
        self._history_disabled_status: Optional[dict[str, Any]] = None
        self._history_start_error: str = ""
        # 记录器时钟/轮询注入（测试与嵌入调用方）：单调与墙钟必须同源成对提供，
        # 只给一个会让记录器把两个来源相减，写出错误 UTC 或用 clock_jump 误切分段。
        if (history_clock is None) != (history_wall_clock is None):
            raise ValueError("history_clock 与 history_wall_clock 必须同时提供")
        recorder_options: dict[str, Any] = {}
        if history_clock is not None:
            recorder_options["clock"] = history_clock
            recorder_options["wall_clock"] = history_wall_clock
        if history_poll_interval_s is not None:
            recorder_options["poll_interval_s"] = history_poll_interval_s
        self._init_history_config(
            history_config, history_config_error, recorder_options,
        )

        # 测量服务：构造时即订阅 frame.raw，由专用线程消费。
        self._processor = MeasurementProcessor(self.event_bus, specs=[])
        self._measurement_config_worker = MeasurementConfigWorker(
            self.event_bus, self._processor,
        )
        self.measurement_control = self._measurement_config_worker.control

        # 反馈服务：保留 EventBus 命令入口与 RPyC 事实语义；第一阶段不自动恢复 worker。
        self._feedback_manager = FeedbackManager(event_bus=self.event_bus)
        self._feedback_command_worker = FeedbackCommandWorker(
            self.event_bus, self._feedback_manager,
        )
        self.feedback_control = self._feedback_command_worker.control

        self._async_loop = asyncio.new_event_loop()
        self._rpyc_server: Optional[FeedbackRpycServer] = (
            FeedbackRpycServer(
                self.feedback_control,
                self._feedback_manager,
                self._async_loop,
                host=rpyc_host,
                port=rpyc_port,
            )
            if rpyc_enabled
            else None
        )

        # 设备生命周期仍由 DeviceManager 独占。auto_start=False：启动服务不打开设备。
        self.device_manager = DeviceManager(
            self.event_bus, mock=self.mock, simulator_factory=simulator_factory,
            diagnostic_path=diagnostic_path,
        )
        self._config_worker = ConfigWorker(
            self.event_bus, self.device_manager, auto_start=False,
        )
        self.config_control = self._config_worker.control

        # 后台锁存：不依赖浏览器连接或新帧。只在发布线程同步写入引用。
        self._latest_fitted: Optional[FittedSnapshot] = None
        self._feedback_status: Optional[FeedbackStatusSnapshot] = None
        self._fitted_queue = None
        self._feedback_status_queue = None

        self._async_thread: Optional[threading.Thread] = None
        self._loop_ready = threading.Event()
        self._async_failed = threading.Event()

        # 恢复编排：所有启动/显式恢复与手动反馈操作共享 generation/cancel 语义。
        self._restore_lock = threading.RLock()
        self._restore_counter = 0
        self._restore_generation = 0
        self._restore_active: Optional[RestoreOperation] = None
        self._restore_state: dict[str, Any] = self._idle_restore_state()
        # 测试/集成钩子：在“测量已 applied、feedback 尚未提交”的窗口 await 的可调用对象。
        self.restore_before_feedback_hook: Any = None

    # ── 公开属性 ───────────────────────────────────────────────

    @property
    def running(self) -> bool:
        with self._state_lock:
            return self._running

    @property
    def settings(self) -> Any:
        """注入或默认的配置存储（与 Web 共享同一实例时读写一致）。"""
        return self._settings

    # ── 状态投影 ───────────────────────────────────────────────

    def _latch_fitted(self, snapshot: FittedSnapshot) -> None:
        if isinstance(snapshot, FittedSnapshot):
            with self._state_lock:
                self._latest_fitted = snapshot

    def _latch_feedback_status(self, snapshot: FeedbackStatusSnapshot) -> None:
        if isinstance(snapshot, FeedbackStatusSnapshot):
            with self._state_lock:
                self._feedback_status = snapshot

    def authoritative_state(self) -> dict[str, Any]:
        """读取权威对象与后台锁存值，不触发任何 I/O 或设备轮询。"""
        with self._state_lock:
            instance_id = self.instance_id
            mock = self.mock
            running = self._running
            latest_fitted = self._latest_fitted
            feedback_status = self._feedback_status
        measurement_status, measurement_specs = self._processor.state_snapshot()
        return {
            "instance_id": instance_id,
            "mock": mock,
            "running": running,
            "device_status": self.device_manager.status,
            "measurement_status": measurement_status,
            "measurement_specs": measurement_specs,
            "latest_fitted": latest_fitted,
            "feedback_status": feedback_status,
            "restore_status": self.restore_status(),
            "history_status": self.history_status(),
        }

    # ── 长期历史记录 ─────────────────────────────────────────────

    def _init_history_config(
        self, history_config: Any, history_config_error: str,
        recorder_options: Mapping[str, Any] | None = None,
    ) -> None:
        """解析显式历史配置并（仅启用时）构造记录器；任何失败只禁用+记日志。

        ``recorder_options`` 是调用方注入的时钟/轮询参数（默认空：用真实时钟），
        只在构造记录器时透传，不改变配置语义与状态字段。
        """
        error_text = str(history_config_error or "")
        if self.mock:
            # 模拟运行绝不构造记录器/建库；reason 明确为 mock（优先于配置错误）。
            self._history_disabled_status = disabled_history_status(reason="mock")
            return
        if history_config is None:
            status = disabled_history_status(
                reason="config_error" if error_text else "not_configured",
            )
            if error_text:
                status["last_error"] = error_text
            self._history_disabled_status = status
            return
        try:
            config = coerce_history_config(history_config)
        except Exception as exc:
            logger.error("历史记录配置无效，历史记录已禁用: %s", exc)
            status = disabled_history_status(reason="config_error")
            status["last_error"] = str(exc) or type(exc).__name__
            self._history_disabled_status = status
            return
        if config is None:
            self._history_disabled_status = disabled_history_status(
                reason="not_configured",
            )
            return
        if not config.enabled:
            # 配置显式关闭：不构造记录器、不建目录。
            self._history_disabled_status = disabled_history_status(
                reason="disabled", config=config,
            )
            return
        try:
            # 构造不启动线程/不建目录（订阅与线程在 start() 中建立）。
            self._history_recorder = HistoryRecorder(
                self.event_bus, config, **dict(recorder_options or {}),
            )
        except Exception as exc:
            logger.exception("历史记录器构造失败，历史记录已禁用")
            status = disabled_history_status(reason="start_failed", config=config)
            status["last_error"] = f"{type(exc).__name__}: {exc}"
            self._history_disabled_status = status

    def history_status(self) -> dict[str, Any]:
        """长期历史记录状态的安全副本；读取失败只记日志、不向调用方抛出。"""
        recorder = self._history_recorder
        if recorder is not None:
            try:
                status = recorder.status()
            except Exception:
                logger.exception("读取历史记录器状态失败")
                status = None
            if isinstance(status, Mapping):
                return copy.deepcopy(dict(status))
            return disabled_history_status(reason="start_failed")
        if self._history_disabled_status is not None:
            return copy.deepcopy(dict(self._history_disabled_status))
        return disabled_history_status(reason="not_configured")

    def _start_history_recorder(self) -> None:
        """在实时生产者启动前订阅并启动记录器；失败不阻塞实时服务。"""
        recorder = self._history_recorder
        if recorder is None:
            return
        try:
            started = bool(recorder.start())
        except Exception as exc:
            logger.exception("历史记录器启动异常；实时服务继续运行")
            self._history_start_error = f"{type(exc).__name__}: {exc}"
            # 防御：start() 若在部分资源已建立后抛出，回收其可能已启动的写线程。
            try:
                recorder.stop(timeout=1.0)
            except Exception:
                logger.exception("回收启动异常的历史记录器失败")
            self._history_recorder = None
            status = disabled_history_status(
                reason="start_failed", config=recorder.config,
            )
            status["last_error"] = self._history_start_error
            self._history_disabled_status = status
            return
        if not started:
            try:
                status = recorder.status()
            except Exception:
                status = {}
            logger.error(
                "历史记录器未能启动（实时服务继续运行）: reason=%s last_error=%s",
                status.get("reason", ""), status.get("last_error", ""),
            )

    def _stop_history_recorder(self) -> None:
        """实时生产者停止后，有界封存尾段/刷盘并等待记录与写盘线程退出。"""
        recorder = self._history_recorder
        if recorder is None:
            return
        try:
            stopped = bool(recorder.stop(timeout=_HISTORY_STOP_TIMEOUT_S))
        except Exception:
            logger.exception("停止历史记录器异常（不影响实时链路清理）")
            return
        if not stopped:
            try:
                status = recorder.status()
            except Exception:
                status = {}
            logger.error(
                "历史记录器停止未完全确认（实时链路已先行停止）: %s",
                status.get("last_error", ""),
            )

    # ── 生命周期 ───────────────────────────────────────────────

    def start(self) -> None:
        """先建立订阅，再启动线程、异步消费者、RPyC 与设备命令线程。"""
        with self._lifecycle_lock:
            if self._closed:
                raise RuntimeError("ScopeApplication 已停止，不能重新启动")
            if self._started:
                return
            self._started = True
            with self._state_lock:
                self._running = True
            try:
                # 锁存订阅先于任何发布线程；即使没有浏览器连接也持续更新。
                self._fitted_queue = self.event_bus.subscribe(
                    "frame.fitted", on_publish=self._latch_fitted,
                )
                self._feedback_status_queue = self.event_bus.subscribe(
                    "feedback.status", on_publish=self._latch_feedback_status,
                )

                # 记录器在测量处理器与启动恢复之前订阅并启动；失败只进入状态/日志。
                self._start_history_recorder()

                self._processor.start()

                self._async_thread = threading.Thread(
                    target=self._async_worker, name="async-worker", daemon=True,
                )
                self._async_thread.start()
                if (
                    not self._loop_ready.wait(_LOOP_READY_TIMEOUT_S)
                    or self._async_failed.is_set()
                ):
                    raise RuntimeError("后台异步运行时启动失败")

                # 监听线程在事件循环已就绪后启动；绑定失败按原语义只记日志。
                if self._rpyc_server is not None:
                    self._rpyc_server.start()

                # ConfigWorker 保留 legacy 默认自启动；应用层必须显式关闭，
                # 因此设备线程启动后只消费命令和 service_recovery，不打开设备。
                self._config_worker.start()

                # 启动恢复：提交测量/反馈配置（真实目标保持暂停，不自动放行输出）。
                # 默认关闭以隔离单测与真实用户配置（config/config.json）；main 显式开启。
                if self.restore_config_on_start and self._settings is not None:
                    self._begin_startup_restore()

                # 启动自动应用设备配置：默认关闭以隔离单测；main 正式入口显式开启，
                # 经共享 ConfigControl 异步提交 apply 让采集先跑起来（不自动放行真实反馈输出）。
                if self.auto_apply_device_on_start and self._settings is not None:
                    self._begin_startup_device_apply()
            except BaseException:
                logger.exception("ScopeApplication 启动失败，回滚已启动资源")
                self._closed = True
                self._stop_locked()
                raise
            logger.info(
                "ScopeApplication 已启动 instance=%s mock=%s",
                self.instance_id, self.mock,
            )

    def _begin_startup_device_apply(self) -> None:
        """从配置存储读取设备段并经共享 ConfigControl 非阻塞提交 apply。

        配置缺失或校验失败时只记录日志并跳过，不阻塞服务启动。
        """
        try:
            loaded = self._settings.load()
            document = loaded.get("config") if isinstance(loaded, Mapping) else getattr(loaded, "config", None)
            if document is None and isinstance(loaded, Mapping):
                document = loaded
            device_settings = device_settings_from_config(document)
        except Exception as exc:
            logger.warning("启动自动应用设备配置已跳过（配置无效或缺失）: %s", exc)
            return
        try:
            self.config_control.submit(
                device_settings.params, device_settings.config, action="apply",
            )
            logger.info(
                "启动已提交默认设备配置: device=%s channels=%s rate=%s len=%s mode=%s",
                device_settings.params.get("device_name"),
                device_settings.params.get("ai_channels"),
                device_settings.config.sample_rate,
                device_settings.config.record_length,
                device_settings.config.acquisition_mode,
            )
        except Exception:
            logger.exception("启动自动提交设备配置失败（不影响服务继续运行）")

    def stop(self) -> None:
        """阻止新命令、完成队列回执、撤销设备并按依赖回收线程；幂等。"""
        with self._lifecycle_lock:
            if self._closed:
                return
            self._closed = True
            self._stop_locked()
            logger.info(
                "ScopeApplication 已停止 instance=%s mock=%s",
                self.instance_id, self.mock,
            )

    def _stop_locked(self) -> None:
        with self._state_lock:
            self._running = False
        # 退出时先取消尚未完成/尚未投递的恢复，避免 HTTP 等待者悬挂或旧恢复在
        # 关闭过程中继续提交反馈；已投递的核心命令交由各 Control 的退出回执处理。
        try:
            self._abort_restore_for_shutdown()
        except Exception:
            logger.exception("取消未完成的恢复失败")
        # 立即关闭所有命令入口：退出期间提交的任何请求都立刻得到 shutdown/service_stopping
        # 回执，不会在后续清理步骤之间被接受。
        for label, control in (
            ("设备", self.config_control),
            ("测量", self.measurement_control),
            ("反馈", self.feedback_control),
        ):
            try:
                control.close()
            except Exception:
                logger.exception("关闭%s命令入口失败", label)

        # 1. 关闭设备命令入口、立即撤销输出许可，并完成排队回执。
        try:
            self._config_worker.stop()
        except Exception:
            logger.exception("停止设备命令入口失败")

        # 2. 关闭测量命令入口并完成队列回执，避免退出期间继续接收或应用新规格。
        try:
            self._measurement_config_worker.stop()
        except Exception:
            logger.exception("停止测量命令入口失败")

        # 3. 先拒绝网络请求并完成反馈控制回执，再停止异步消费者与循环。
        try:
            if self._rpyc_server is not None:
                self._rpyc_server.stop()
            else:
                self.feedback_control.close()
        except Exception:
            logger.exception("停止反馈 RPyC 服务失败")

        # 4. 停止测量线程。
        try:
            self._processor.stop()
        except Exception:
            logger.exception("停止测量处理线程失败")

        # 5. 停止反馈/监控/指标等异步任务并关闭事件循环线程。
        try:
            self._stop_async_thread()
        except Exception:
            logger.exception("停止后台异步运行时失败")

        # 6. 等待设备线程完成 finally 中的 close（设备释放发生在其线程上）。
        try:
            self._config_worker.join()
        except Exception:
            logger.exception("等待设备线程退出失败")

        # 7. 实时生产者全部停止后，再封存历史尾段并限时回收记录/写盘线程。
        try:
            self._stop_history_recorder()
        except Exception:
            logger.exception("停止历史记录器失败（不影响实时链路清理）")

        self._unsubscribe_latches()

        if self._async_thread is None and not self._async_loop.is_closed():
            self._async_loop.close()

    def _unsubscribe_latches(self) -> None:
        if self._fitted_queue is not None:
            self.event_bus.unsubscribe("frame.fitted", self._fitted_queue)
            self._fitted_queue = None
        if self._feedback_status_queue is not None:
            self.event_bus.unsubscribe("feedback.status", self._feedback_status_queue)
            self._feedback_status_queue = None

    # ── 反馈权威查询 / 手动写入口 ──────────────────────────────

    async def feedback_workers(self) -> dict[str, Any]:
        """GET /api/feedback 的权威来源：在 Manager 运行线程读取当前 worker 对象。"""
        loop = self._async_loop
        thread = self._async_thread
        if loop.is_running() and thread is not None and thread.is_alive():
            scheduled = asyncio.run_coroutine_threadsafe(
                self._feedback_manager.describe_workers(), loop,
            )
            return await asyncio.wrap_future(scheduled)
        # 异步运行时未运行/已退出时没有并发写者，直接读取权威对象。
        return await self._feedback_manager.describe_workers()

    def submit_feedback_command(
        self, action: str, worker_id: str = "", **kwargs: Any,
    ) -> FeedbackCommand:
        """Web/恢复共用的手动反馈写入口。

        “取消尚未投递的旧恢复”与“提交本次反馈命令”在同一把恢复锁内完成，
        保证旧恢复协程不可能在两者之间插入 load_batch。
        """
        with self._restore_lock:
            self._cancel_undelivered_restore_locked(
                message="已开始手动反馈操作，未投递的旧恢复已取消。",
                set_state=True,
            )
            return self.feedback_control.submit(action, worker_id, **kwargs)

    # ── 配置/启动恢复编排 ──────────────────────────────────────

    @staticmethod
    def _idle_restore_state() -> dict[str, Any]:
        return {
            "known": True,
            "restore_id": 0,
            "source": "none",
            "phase": "idle",
            "outcome": "",
            "message": "",
            "measurement_revision": None,
        }

    def restore_status(self) -> dict[str, Any]:
        """当前恢复状态副本（只读投影；不触发 I/O）。"""
        with self._restore_lock:
            return dict(self._restore_state)

    def _is_current_locked(self, op: RestoreOperation) -> bool:
        return (
            self._restore_active is op
            and self._restore_generation == op.generation
            and not op.completion.done()
        )

    def _is_current(self, op: RestoreOperation) -> bool:
        with self._restore_lock:
            return self._is_current_locked(op)

    def _current_measurement_revision(self) -> Optional[int]:
        """取消/超时时记录“当时已生效”的测量版本（仅用于只读说明，不改核心）。"""
        try:
            status, _ = self._processor.state_snapshot()
            revision = getattr(status, "revision", None)
            return revision if type(revision) is int else None
        except Exception:  # pragma: no cover - 防御
            return None

    def _set_restore_state_locked(
        self, op: RestoreOperation, *, phase: str, outcome: str, message: str,
    ) -> None:
        self._restore_state = {
            "known": True,
            "restore_id": op.restore_id,
            "source": op.source,
            "phase": phase,
            "outcome": outcome,
            "message": message,
            "measurement_revision": op.measurement_revision,
        }

    def _update_restore_state(
        self, op: RestoreOperation, *, phase: str, outcome: str, message: str,
    ) -> None:
        with self._restore_lock:
            if self._is_current_locked(op):
                self._set_restore_state_locked(op, phase=phase, outcome=outcome, message=message)

    @staticmethod
    def _restore_payload(
        op: RestoreOperation, *, ok: bool, outcome: str, message: str,
        measurement: Any = None, feedback: Any = None,
        error_code: Optional[str] = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": bool(ok),
            "restore_id": op.restore_id,
            "outcome": outcome,
            "message": message,
            "measurement_revision": op.measurement_revision if type(op.measurement_revision) is int else None,
            "measurement": measurement,
            "feedback": feedback,
        }
        if error_code is not None:
            payload["error_code"] = error_code
        return payload

    @staticmethod
    def _complete_op(op: RestoreOperation, payload: dict[str, Any]) -> None:
        if op.completion.done():
            return
        try:
            op.completion.set_result(payload)
        except InvalidStateError:
            pass

    def _finish_restore(
        self, op: RestoreOperation, *, ok: bool, outcome: str, phase: str,
        message: str, measurement: Any = None, feedback: Any = None,
        measurement_revision: Any = _MISSING, error_code: Optional[str] = None,
    ) -> None:
        """终态：仅当该恢复仍是当前代次时更新状态；自己的等待者总得到回执。"""
        with self._restore_lock:
            if measurement_revision is not _MISSING:
                op.measurement_revision = measurement_revision
            if self._is_current_locked(op) or self._restore_active is op:
                self._restore_active = None
                if self._restore_generation == op.generation:
                    self._set_restore_state_locked(op, phase=phase, outcome=outcome, message=message)
            self._complete_op(op, self._restore_payload(
                op, ok=ok, outcome=outcome, message=message,
                measurement=measurement, feedback=feedback, error_code=error_code,
            ))

    def _cancel_undelivered_restore_locked(
        self, *, message: str, set_state: bool,
    ) -> Optional[RestoreOperation]:
        """取消尚未投递反馈的旧恢复；已投递批次不撤回，按 EventBus 顺序执行。"""
        op = self._restore_active
        if op is None or op.delivered_feedback or op.completion.done():
            return None
        self._restore_generation += 1
        self._restore_active = None
        if op.measurement_revision is None:
            op.measurement_revision = self._current_measurement_revision()
        if set_state:
            self._set_restore_state_locked(op, phase="cancelled", outcome="cancelled", message=message)
        self._complete_op(op, self._restore_payload(
            op, ok=False, outcome="cancelled", message=message,
        ))
        if op.task is not None:
            try:
                op.task.cancel()
            except Exception:  # pragma: no cover - 防御
                logger.exception("取消旧恢复任务失败 restore_id=%s", op.restore_id)
        return op

    def cancel_pending_restore(self, reason: str = "") -> bool:
        """取消尚未投递反馈的当前恢复（例如外部显式取消）。"""
        with self._restore_lock:
            return self._cancel_undelivered_restore_locked(
                message=reason or "恢复已取消；未恢复反馈。",
                set_state=True,
            ) is not None

    def expire_restore(self, restore_id: int, reason: str = "") -> Optional[dict[str, Any]]:
        """HTTP 等待超时：仅取消仍未投递反馈的本次恢复并返回 unknown 回执。

        若反馈批次已投递，则不改核心命令，返回 ``None`` 由调用方按未知处理。
        """
        with self._restore_lock:
            op = self._restore_active
            if op is None or op.restore_id != restore_id or op.delivered_feedback:
                return None
            message = reason or (
                "等待恢复完成回执超时，结果未知；未恢复反馈。请读取当前状态，不要自动重试。"
            )
            self._restore_generation += 1
            self._restore_active = None
            if op.measurement_revision is None:
                op.measurement_revision = self._current_measurement_revision()
            self._set_restore_state_locked(op, phase="failed", outcome="unknown", message=message)
            payload = self._restore_payload(
                op, ok=False, outcome="unknown", message=message, error_code="wait_timeout",
            )
            self._complete_op(op, payload)
            if op.task is not None:
                try:
                    op.task.cancel()
                except Exception:  # pragma: no cover - 防御
                    logger.exception("取消超时恢复任务失败 restore_id=%s", op.restore_id)
            return payload

    def _abort_restore_for_shutdown(self) -> None:
        with self._restore_lock:
            op = self._restore_active
            if op is None:
                return
            self._restore_generation += 1
            self._restore_active = None
            if op.measurement_revision is None:
                op.measurement_revision = self._current_measurement_revision()
            message = "服务正在退出，恢复已取消；已提交的核心命令状态未知，请以重启后的状态为准。"
            self._set_restore_state_locked(op, phase="cancelled", outcome="cancelled", message=message)
            self._complete_op(op, self._restore_payload(
                op, ok=False, outcome="cancelled", message=message,
            ))
            if op.task is not None:
                try:
                    op.task.cancel()
                except Exception:  # pragma: no cover - 防御
                    logger.exception("退出时取消恢复任务失败 restore_id=%s", op.restore_id)

    def start_restore(
        self,
        config: Optional[dict] = None,
        *,
        restore_feedback: bool = True,
        source: str = "web",
    ) -> RestoreOperation:
        """启动一次恢复：先完整测量快照，applied 且取到实际 revision 后才投递反馈批次。

        * 新恢复取消尚未投递反馈的旧恢复；旧恢复完成不得覆盖新状态。
        * 不应用设备配置、不等待新帧、不自动放行真实输出。
        * 返回 :class:`RestoreOperation`；等待其 ``completion`` 时超时/取消不会
          取消已提交的核心命令。
        """
        if source not in _RESTORE_SOURCES:
            raise ValueError("source 必须为 startup 或 web")
        if config is not None and not isinstance(config, dict):
            raise TypeError("config 必须是配置文档对象")
        if source == "startup":
            if self._settings is None or not callable(getattr(self._settings, "load", None)):
                raise RuntimeError("启动恢复缺少配置存储")
        loop = self._async_loop
        with self._restore_lock:
            if self._closed or not self._started or not loop.is_running():
                raise RuntimeError("异步运行时未启动，无法执行恢复")
            self._cancel_undelivered_restore_locked(
                message="新的恢复已开始，未投递的旧恢复已取消。", set_state=False,
            )
            self._restore_counter += 1
            self._restore_generation += 1
            op = RestoreOperation(
                restore_id=self._restore_counter,
                source=source,
                restore_feedback=bool(restore_feedback),
                config=copy.deepcopy(config) if config is not None else None,
                config_loader=(self._settings.load if source == "startup" else None),
                generation=self._restore_generation,
            )
            op.completion.set_running_or_notify_cancel()
            self._restore_active = op
            self._restore_state = {
                "known": True,
                "restore_id": op.restore_id,
                "source": source,
                "phase": "applying_measurements",
                "outcome": "",
                "message": "正在提交并恢复测量规格",
                "measurement_revision": None,
            }
            if source == "web":
                # 显式恢复的配置已在请求边界校验；测量提交在调用者线程（Web 请求
                # 线程）同步完成，不占用异步循环。核心 Future 仍由恢复协程异步等待。
                web_config = op.config if isinstance(op.config, dict) else {}
                if op.restore_feedback:
                    raw_feedback = web_config.get("feedback_workers", _MISSING)
                    if raw_feedback is not _MISSING:
                        if not isinstance(raw_feedback, list):
                            self._finish_restore(
                                op, ok=False, outcome="feedback_failed", phase="failed",
                                message="配置的 feedback_workers 不是数组，未恢复测量或反馈。",
                            )
                            return op
                        op.feedback_configs = copy.deepcopy(raw_feedback)
                try:
                    specs = measurement_specs_from_config(web_config)
                except (TypeError, ValueError, OverflowError) as exc:
                    self._finish_restore(
                        op, ok=False, outcome="measurement_invalid", phase="failed",
                        message=f"测量规格无效，未提交测量或反馈：{exc}",
                    )
                    return op
                op.specs_count = len(specs)
                try:
                    # 在调用者线程提交；若提交本身异常则尚未生效，原状态保持不变。
                    op.measurement_command = self.measurement_control.submit(
                        specs, source=source,
                    )
                except Exception as exc:
                    logger.exception("提交恢复测量规格失败 restore_id=%s", op.restore_id)
                    self._finish_restore(
                        op, ok=False, outcome="measurement_failed", phase="failed",
                        message=f"提交测量规格失败：{exc}；原测量与反馈保持不变。",
                    )
                    return op
                self._restore_state["message"] = f"正在应用 {op.specs_count} 项测量规格"
            try:
                op.task = asyncio.run_coroutine_threadsafe(self._run_restore(op), loop)
            except RuntimeError as exc:
                self._restore_active = None
                self._restore_generation += 1
                self._restore_state = {
                    "known": True, "restore_id": op.restore_id, "source": source,
                    "phase": "failed", "outcome": "unknown",
                    "message": f"无法调度恢复任务：{exc}", "measurement_revision": None,
                }
                payload = self._restore_payload(
                    op, ok=False, outcome="unknown", message=f"无法调度恢复任务：{exc}",
                )
                self._complete_op(op, payload)
                return op
        return op

    def _begin_startup_restore(self) -> None:
        try:
            self.start_restore(None, restore_feedback=True, source="startup")
        except Exception:
            logger.exception("启动恢复未能开始")
            with self._restore_lock:
                if self._restore_active is None and self._restore_state["phase"] == "idle":
                    self._restore_counter += 1
                    self._restore_state = {
                        "known": True, "restore_id": self._restore_counter,
                        "source": "startup", "phase": "failed",
                        "outcome": "config_load_failed",
                        "message": "启动恢复未能开始；服务继续运行，未恢复测量或反馈。",
                        "measurement_revision": None,
                    }

    async def _run_restore(self, op: RestoreOperation) -> None:
        try:
            await self._execute_restore(op)
        except asyncio.CancelledError:
            self._finish_restore(
                op, ok=False, outcome="cancelled", phase="cancelled",
                message="恢复已取消；已提交的核心命令可能仍在后台执行，请以当前状态为准。",
            )
            raise
        except Exception:
            logger.exception("恢复流程异常 restore_id=%s", op.restore_id)
            self._finish_restore(
                op, ok=False, outcome="unknown", phase="failed",
                message="恢复流程异常，结果未知；请读取当前状态，不要自动重试。",
                error_code="restore_failed",
            )

    async def _execute_restore(self, op: RestoreOperation) -> None:
        config: Any = op.config
        if op.config_loader is not None:
            try:
                loaded = await asyncio.to_thread(op.config_loader)
            except ConfigError as exc:
                self._finish_restore(
                    op, ok=False, outcome="config_invalid", phase="failed",
                    message=f"加载启动配置失败，未恢复测量或反馈：{exc}",
                )
                return
            except Exception as exc:
                self._finish_restore(
                    op, ok=False, outcome="config_load_failed", phase="failed",
                    message=f"加载启动配置失败，未恢复测量或反馈：{exc}",
                )
                return
            if not self._is_current(op):
                return
            loaded_config = loaded.get("config") if isinstance(loaded, Mapping) else None
            loaded_source = loaded.get("source") if isinstance(loaded, Mapping) else ""
            if not isinstance(loaded_config, dict):
                self._finish_restore(
                    op, ok=False, outcome="config_invalid", phase="failed",
                    message="加载启动配置结果缺少有效的 config 对象，未恢复测量或反馈。",
                )
                return
            if loaded_source == "missing":
                self._finish_restore(
                    op, ok=True, outcome="applied", phase="applied",
                    message="未找到可恢复的配置，未提交测量或反馈。",
                )
                return
            config = loaded_config
        if config is None:
            config = {}

        change = op.measurement_command
        if change is None:
            # 启动恢复：配置在协程中加载完成；在恢复锁内完成“确认当前 → 提交测量”。
            if op.restore_feedback:
                raw_feedback = config.get("feedback_workers", _MISSING)
                if raw_feedback is not _MISSING:
                    if not isinstance(raw_feedback, list):
                        self._finish_restore(
                            op, ok=False, outcome="feedback_failed", phase="failed",
                            message="配置的 feedback_workers 不是数组，未恢复测量或反馈。",
                        )
                        return
                    op.feedback_configs = raw_feedback
            try:
                specs = measurement_specs_from_config(config)
            except (TypeError, ValueError, OverflowError) as exc:
                self._finish_restore(
                    op, ok=False, outcome="measurement_invalid", phase="failed",
                    message=f"测量规格无效，未提交测量或反馈：{exc}",
                )
                return
            op.specs_count = len(specs)
            # 原子段 1：确认仍是当前恢复 → 提交测量快照。
            with self._restore_lock:
                if not self._is_current_locked(op):
                    return
                try:
                    change = self.measurement_control.submit(specs, source=op.source)
                except Exception as exc:
                    logger.exception("提交恢复测量规格失败 restore_id=%s", op.restore_id)
                    self._finish_restore(
                        op, ok=False, outcome="measurement_failed", phase="failed",
                        message=f"提交测量规格失败：{exc}；原测量与反馈保持不变。",
                    )
                    return
                op.measurement_command = change
                self._update_restore_state(
                    op, phase="applying_measurements", outcome="",
                    message=f"正在应用 {op.specs_count} 项测量规格",
                )
        feedback_configs = op.feedback_configs

        try:
            result = await _await_completion(change.completion, self.restore_timeout_s)
        except asyncio.TimeoutError:
            if self._is_current(op):
                self._finish_restore(
                    op, ok=False, outcome="unknown", phase="failed",
                    message=(
                        "等待测量规格回执超时，结果未知；未提交反馈恢复。"
                        "请读取当前状态，不要自动重试。"
                    ),
                    error_code="wait_timeout",
                )
            return
        if not self._is_current(op):
            return

        measurement_dto = measurement_result_payload(result)
        result_ok = bool(getattr(result, "ok", False)) if not isinstance(result, Mapping) else bool(result.get("ok"))
        result_outcome = (
            getattr(result, "outcome", "") if not isinstance(result, Mapping)
            else result.get("outcome", "")
        )
        result_message = (
            getattr(result, "message", "") if not isinstance(result, Mapping)
            else result.get("message", "")
        )
        if not result_ok:
            self._finish_restore(
                op, ok=False, outcome=f"measurement_{result_outcome or 'failed'}",
                phase="failed",
                message=(
                    f"测量规格未生效，未恢复反馈：{result_message or '测量失败'}；"
                    "原反馈任务保持不变。"
                ),
                measurement=measurement_dto,
            )
            return
        status_obj = getattr(result, "status", None) if not isinstance(result, Mapping) else result.get("status")
        revision = getattr(status_obj, "revision", None) if not isinstance(status_obj, Mapping) else status_obj.get("revision")
        if type(revision) is not int:
            self._finish_restore(
                op, ok=False, outcome="measurement_failed", phase="failed",
                message="测量回执缺少实际生效版本，未恢复反馈；原反馈任务保持不变。",
                measurement=measurement_dto,
            )
            return
        op.measurement_revision = revision
        op.measurement_result = measurement_dto

        if feedback_configs is None:
            if not op.restore_feedback:
                message = f"已恢复 {op.specs_count} 项测量；未请求恢复反馈任务。"
            else:
                message = (
                    f"已恢复 {op.specs_count} 项测量；配置未包含 feedback_workers，"
                    "未更改现有反馈任务。"
                )
            self._finish_restore(
                op, ok=True, outcome="applied", phase="applied", message=message,
                measurement=measurement_dto, measurement_revision=revision,
            )
            return

        # 测试/集成窗口：测量已 applied，但反馈批次尚未投递。此处不持有恢复锁，
        # 新恢复/手动反馈可原子地使本代次失效。
        hook = self.restore_before_feedback_hook
        if hook is not None:
            try:
                pending = hook(op.restore_id, revision)
                if inspect.isawaitable(pending):
                    await pending
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("restore_before_feedback_hook 失败 restore_id=%s", op.restore_id)

        # 原子段 2：确认仍是当前恢复 → 提交反馈 load_batch（使用实际 revision）。
        with self._restore_lock:
            if not self._is_current_locked(op):
                return
            try:
                command = self.feedback_control.submit(
                    "load_batch", op.source,
                    config_list=copy.deepcopy(feedback_configs),
                    expected_measurement_revision=revision,
                )
            except Exception as exc:
                logger.exception("提交恢复反馈批次失败 restore_id=%s", op.restore_id)
                self._finish_restore(
                    op, ok=False, outcome="feedback_failed", phase="failed",
                    message=(
                        f"测量已生效，但提交反馈恢复失败：{exc}；"
                        "原反馈任务保持不变。"
                    ),
                    measurement=measurement_dto, measurement_revision=revision,
                )
                return
            op.feedback_command = command
            op.delivered_feedback = True
            self._update_restore_state(
                op, phase="applying_feedback", outcome="",
                message=f"测量已生效，正在恢复 {len(feedback_configs)} 个反馈任务",
            )

        try:
            fb_result = await _await_completion(command.completion, self.restore_timeout_s)
        except asyncio.TimeoutError:
            self._finish_restore(
                op, ok=False, outcome="unknown", phase="failed",
                message=(
                    "测量已生效，但等待反馈恢复回执超时，结果未知；"
                    "请读取当前反馈状态，不要自动重试。"
                ),
                measurement=measurement_dto, feedback=None,
                measurement_revision=revision, error_code="wait_timeout",
            )
            return

        feedback_dto = command_result_dto(command, fb_result)
        if feedback_dto["ok"]:
            message = (
                f"已恢复 {op.specs_count} 项测量与 {len(feedback_configs)} 个反馈任务；"
                "真实目标保持暂停，需手动恢复输出。"
            )
            self._finish_restore(
                op, ok=True, outcome="applied", phase="applied", message=message,
                measurement=measurement_dto, feedback=feedback_dto,
                measurement_revision=revision,
            )
        else:
            code = feedback_dto.get("error_code") or "execution_failed"
            message = (
                f"测量已生效，但反馈恢复失败（{code}）：{feedback_dto.get('message', '')}；"
                "原反馈任务保持不变。"
            )
            self._finish_restore(
                op, ok=False, outcome="feedback_failed", phase="failed",
                message=message, measurement=measurement_dto, feedback=feedback_dto,
                measurement_revision=revision,
            )

    # ── 后台异步运行时 ─────────────────────────────────────────

    def _async_worker(self) -> None:
        loop = self._async_loop
        asyncio.set_event_loop(loop)
        try:
            loop.create_task(self._feedback_manager.start(), name="feedback-manager")
            loop.create_task(self._measurement_config_worker.run(), name="measurement-config")
            loop.create_task(self._feedback_command_worker.run(), name="feedback-commands")
            loop.create_task(self.device_manager.monitor_stream(), name="device-monitor")
            loop.create_task(self._metrics_publish_task(), name="runtime-metrics")
            # 回调在循环真正运行时执行，start() 等待此事件后再启动 RPyC。
            loop.call_soon(self._loop_ready.set)
            loop.run_forever()
        except BaseException:
            logger.exception("后台异步线程异常退出")
            self._async_failed.set()
            self._loop_ready.set()
        finally:
            self._drain_loop_tasks(loop)
            loop.close()

    @staticmethod
    def _drain_loop_tasks(loop: asyncio.AbstractEventLoop) -> None:
        try:
            pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        except Exception:
            logger.exception("回收后台异步任务失败")

    def _schedule_async_shutdown(self) -> None:
        loop = self._async_loop

        async def shutdown() -> None:
            try:
                self._feedback_command_worker.stop()
                await self._feedback_manager.stop()
            except Exception:
                logger.exception("后台反馈运行时退出异常")
            finally:
                current = asyncio.current_task()
                remaining = [
                    task for task in asyncio.all_tasks()
                    if task is not current and not task.done()
                ]
                for task in remaining:
                    task.cancel()
                if remaining:
                    await asyncio.gather(*remaining, return_exceptions=True)
                loop.stop()

        loop.create_task(shutdown(), name="async-shutdown")

    def _stop_async_thread(self) -> None:
        thread = self._async_thread
        if thread is not None and thread.is_alive():
            try:
                self._async_loop.call_soon_threadsafe(self._schedule_async_shutdown)
            except RuntimeError:
                # 循环已关闭，线程应在退出路径上。
                pass
            thread.join(timeout=_ASYNC_JOIN_TIMEOUT_S)
            if thread.is_alive():
                logger.warning("后台异步线程未在 %.1fs 内退出", _ASYNC_JOIN_TIMEOUT_S)
        elif thread is not None:
            thread.join(timeout=0.0)

    async def _metrics_publish_task(self) -> None:
        """周期发布 runtime.metrics 快照；不依赖 UI 或浏览器连接。"""
        while self.running:
            try:
                snapshot = RuntimeMetricsSnapshot(
                    device=self.device_manager.metrics,
                    measurement_processor=self._processor.metrics,
                    event_bus=self.event_bus.metrics(),
                    config_worker=self._config_worker.metrics,
                    measurement_config_worker=self._measurement_config_worker.metrics,
                    feedback_command_worker=self._feedback_command_worker.metrics,
                )
                self.event_bus.publish("runtime.metrics", snapshot)
            except Exception:
                logger.exception("发布 runtime.metrics 失败")
            await asyncio.sleep(1.0)


__all__ = ["ScopeApplication"]
