"""采集设备的唯一生命周期所有者。硬件操作由 ConfigWorker 放到后台串行执行。"""

from __future__ import annotations

import asyncio
import logging
import traceback
import uuid
import threading
import time
from copy import deepcopy
from dataclasses import asdict, dataclass

import numpy as np

from scope.model import RawFrame
from scope.runtime.config_change import ConfigChange, ConfigResult
from scope.runtime.device_status import DeviceState as State, DeviceStatus
from scope.runtime.event_bus import EventBus
from .art_device import ArtDevice
from .device import AcquisitionDevice, DeviceHealthEvent
from .device_settings import DeviceSettings
from .simulator import SimulatorDevice
from .stream_watchdog import StreamWatchdog
from .hardware_diagnostics import HardwareJournal

logger = logging.getLogger(__name__)

# stopping 是单向退出。恢复失败交给用户；不切模拟器、不自动重启。
_TRANSITIONS = {
    State.STOPPED: {State.STARTING},
    State.STARTING: {State.RECOVERING, State.HEALTHY, State.SIMULATING, State.ERROR, State.FATAL, State.STOPPING},
    State.HEALTHY: {State.STALLED, State.RECONFIGURING, State.RECOVERING,
                    State.ERROR, State.FATAL, State.STOPPING},
    State.STALLED: {State.HEALTHY, State.RECONFIGURING, State.RECOVERING,
                    State.ERROR, State.FATAL, State.STOPPING},
    State.SIMULATING: {State.RECONFIGURING, State.RECOVERING, State.ERROR, State.FATAL, State.STOPPING},
    State.RECONFIGURING: {State.RECOVERING, State.STARTING, State.ERROR, State.STOPPING},
    State.RECOVERING: {State.STARTING, State.HEALTHY, State.SIMULATING, State.RECONFIGURING, State.STALLED,
                       State.ERROR, State.FATAL, State.STOPPING},
    State.ERROR: {State.ERROR, State.STARTING, State.RECOVERING, State.RECONFIGURING, State.FATAL, State.STOPPING},
    State.FATAL: {State.RECONFIGURING, State.STOPPING},
    State.STOPPING: {State.STOPPED, State.ERROR},
}


@dataclass
class _Session:
    """每次启动分配独立身份，包括恢复相同配置的启动。"""

    device: AcquisitionDevice
    source: str
    stream: StreamWatchdog | None = None
    pending_frame: RawFrame | None = None
    startup_error: str = ""
    awaiting_frame: bool = False


@dataclass
class _Recovery:
    incident_id: str
    reason: str
    settings: DeviceSettings
    details: str = ""
    requested: DeviceSettings | None = None
    attempted: bool = False
    failed: bool = False



class DeviceManager:
    def __init__(self, event_bus: EventBus, *, mock: bool = False,
                 art_factory=None, simulator_factory=None, clock=time.perf_counter,
                 initial_settings: DeviceSettings | None = None,
                 diagnostic_path="logs/hardware.jsonl"):
        self._bus = event_bus
        self._mock = mock
        self._clock = clock
        self._stalls = 0
        self._art_factory = art_factory or ArtDevice
        self._simulator_factory = simulator_factory or SimulatorDevice
        self._operations = threading.Lock()
        # 不在状态锁内调用驱动、等待线程或复制波形。回调和退出可随时撤销许可。
        self._lock = threading.RLock()
        self._stopping = threading.Event()
        self._session: _Session | None = None
        self._unclosed: list[AcquisitionDevice] = []
        # 验收工具从第一会话起就只使用指定设备，绝不能先尝试打开默认设备。
        self._settings = (DeviceSettings.validated(initial_settings.params, initial_settings.config)
                          if initial_settings is not None else DeviceSettings())
        self._journal = HardwareJournal(diagnostic_path)
        self._recovery: _Recovery | None = None
        self._last_failure_details = ""
        self._last_failed_settings = None
        self._last_frame_at = None
        self._last_frame_num = None
        self._status = DeviceStatus(0, "unknown", State.STOPPED.value, "等待启动")

    @property
    def status(self) -> DeviceStatus:
        with self._lock:
            return self._status

    def _transition(self, state: State, message: str, *, source: str | None = None,
                    commit: bool = False) -> DeviceStatus:
        """调用方持状态锁。发布与换代顺序一致，所有非健康状态立即撤销输出许可。"""
        old = self._status
        if state not in _TRANSITIONS[old.state]:
            raise RuntimeError(f"设备状态转换无效 {old.state} -> {state.value}")
        source = source or old.source
        active = None
        stream = self._session.stream if self._session else None
        if state == State.HEALTHY and stream:
            if old.state == State.STALLED or (self._session and self._session.awaiting_frame):
                stream.resume()
            else:
                stream.reset()
        if state in (State.HEALTHY, State.SIMULATING, State.RECOVERING, State.STALLED):
            active = self._settings.summary(source)
        self._status = DeviceStatus(
            old.generation + 1, source, state.value, message,
            old.config_revision + int(commit), active, stream.timeout if active and stream else 0.0,
            self._recovery.incident_id if self._recovery else "",
            int(self._recovery.attempted) if self._recovery else 0,
            bool(self._recovery and self._recovery.failed and state == State.ERROR) or state == State.FATAL,
        )
        self._bus.publish("device.status", self._status)
        return self._status

    def start(self) -> DeviceStatus:
        """硬件启动失败后仅重连一次。显式 mock 永不构造 ART。"""
        with self._operations:
            if self._stopping.is_set() or self.status.state != State.STOPPED:
                return self.status
            if self._mock:
                return self._activate("simulator", self._settings, "模拟采集，禁止真实输出")
            status = self._activate("art", self._settings, "ART 采集正常")
            if status.state == State.ERROR:
                with self._lock:
                    self._begin_recovery(status.message, self._last_failure_details,
                                         requested=self._last_failed_settings)
                self._attempt_recovery()
            self._journal.flush()
            return self.status

    def _record_incident(self, phase, message, details=""):
        recovery = self._recovery
        self._journal.record(
            phase=phase, incident_id=recovery.incident_id if recovery else "",
            attempt=int(recovery.attempted) if recovery else 0,
            message=message, details=details, generation=self._status.generation,
            source=self._status.source, config_revision=self._status.config_revision,
            params=dict(self._settings.params), config=asdict(self._settings.config),
            requested_params=dict(recovery.requested.params) if recovery and recovery.requested else None,
            requested_config=asdict(recovery.requested.config) if recovery and recovery.requested else None,
            last_frame=self._last_frame_num, last_acquired_at=self._last_frame_at,
        )

    def _begin_recovery(self, reason, details="", *, settings=None, stalled=False, requested=None):
        """持状态锁，只记录内存和撤销许可；绝不在回调/监控中调用驱动。"""
        if self._recovery is not None and not self._recovery.failed:
            return
        self._recovery = _Recovery(uuid.uuid4().hex[:12], reason,
                                   settings or self._settings, details, requested)
        self._record_incident("failure", reason, details)
        state = State.STALLED if stalled else State.RECOVERING
        self._transition(state, f"{reason}；准备自动重连一次 [{self._recovery.incident_id}]")

    def _fail_recovery(self, reason, details=""):
        """持状态锁。失败锁存，迟到健康事件和帧都不能解锁。"""
        if self._recovery is None or self._recovery.failed or self._stopping.is_set():
            return
        self._recovery.failed = True
        if self._session:
            self._session.pending_frame = None
        self._record_incident("reconnect_failed", reason, details)
        message = (f"自动重连未恢复采集，请人工处理 [{self._recovery.incident_id}]。"
                   f"首次失败：{self._recovery.reason}。恢复失败：{reason}。"
                   f"日志：{self._journal.path}")
        if self._journal.error:
            message += f"。日志写入失败：{self._journal.error}"
        self._transition(State.ERROR, message)

    def _attempt_recovery(self):
        """已持设备操作锁，只由设备线程执行一次重连。"""
        with self._lock:
            recovery = self._recovery
            if not recovery or recovery.attempted or recovery.failed or self._stopping.is_set():
                return
            recovery.attempted = True
            if self._mock:
                # 显式 mock 永不构造 ART；模拟会话故障只进入人工处理，不能自动切换硬件。
                self._fail_recovery("显式模拟模式禁止构造 ART 设备", "模拟会话故障不自动切换到硬件")
                return
            old, self._session = self._session, None
            if self._status.state == State.STALLED:
                self._transition(State.RECOVERING, "正在自动重连 1/1")
            self._record_incident("reconnect_started", "自动重连 1/1")
        self._journal.flush()
        error = self._release(old.device) if old else ""
        if error or self._unclosed:
            with self._lock:
                self._fail_recovery(error or "旧设备资源未释放，禁止创建新 Task")
            return
        status = self._activate("art", recovery.settings,
                                "重连已启动，等待本会话有效帧；真实反馈需手动放行", awaiting_frame=True)
        if status.state == State.ERROR:
            with self._lock:
                self._fail_recovery(status.message, self._last_failure_details)

    def service_recovery(self):
        """ConfigWorker 每轮调用；执行驱动操作、验证首帧并落盘诊断。"""
        with self._operations:
            if self._stopping.is_set():
                self._journal.flush()
                return
            with self._lock:
                recovery = self._recovery
            if recovery and not recovery.failed:
                self._attempt_recovery()
            # 第一帧只入内存。设备线程核对后恢复状态并发布，回调不切换生命周期。
            with self._lock:
                session = self._session
                recovery = self._recovery
                if recovery and not recovery.failed and session and session.awaiting_frame:
                    frame = session.pending_frame
                    if (frame is not None and self._status.accepts_timestamp(frame.timestamp, self._clock())
                            and not session.stream.expired()):
                        session.pending_frame = None
                        self._transition(State.HEALTHY, "ART 新会话已收到有效帧；真实反馈需手动放行")
                        session.awaiting_frame = False
                        self._record_incident("reconnect_succeeded", "已收到新会话有效帧，真实反馈需手动放行")
                        self._publish_frame(session, frame)
                        self._recovery = None
                    elif session.stream and session.stream.expired():
                        self._fail_recovery("重连后仍未收到有效采集进度")
                failed = self._recovery and self._recovery.failed
                if failed:
                    old, self._session = self._session, None
                else:
                    old = None
            if old:
                error = self._release(old.device)
                if error:
                    with self._lock:
                        self._record_incident("release_failed", error)
            self._journal.flush()

    def execute(self, change: ConfigChange) -> ConfigResult:
        """只由配置工作线程调用，按顺序进行校验、应用或通讯测试。"""
        with self._operations:
            status = self.status
            if self._stopping.is_set():
                return change.result("shutdown", "正在退出，未执行", status)
            if change.action not in ("apply", "test", "retry"):
                return change.result("invalid", "未知设备命令", status)
            if self._mock and change.action != "apply":
                return change.result("mock", "显式模拟模式禁止访问 ART 硬件", status)
            # 服务化入口关闭了自动 start：STOPPED 时只允许显式 apply 首次启动，
            # test/retry 仍需已有会话或故障上下文。
            if status.state == State.STOPPED and change.action != "apply":
                return change.result("unavailable", status.message, status)
            if change.action == "retry" and not status.requires_attention:
                return change.result("invalid", "当前不处于等待人工处理的故障状态", status)
            try:
                settings = (self._settings if change.action == "retry" else
                            DeviceSettings.validated(change.art_params, change.device_config))
            except (TypeError, ValueError, IndexError, KeyError, OverflowError) as exc:
                return change.result("invalid", f"配置无效，未执行。{exc}", self.status)
            # close 失败时保留句柄，下一次显式请求先重试清理，避免两个 Task 抢占同一设备。
            if error := self._retry_releases():
                return change.result("failed", error, self.status)
            if self._stopping.is_set():
                return change.result("shutdown", "正在退出，未执行", self.status)
            if change.action == "test":
                try:
                    return self._test_connection(change, settings)
                finally:
                    self._journal.flush()
            with self._lock:
                if self._recovery:
                    self._record_incident("manual_retry" if change.action == "retry" else "superseded",
                                          "用户显式操作开始新的恢复预算")
                self._recovery = None
            try:
                return self._apply(change, settings)
            finally:
                self._journal.flush()

    def _apply(self, change: ConfigChange, settings: DeviceSettings) -> ConfigResult:
        with self._lock:
            if self._stopping.is_set():
                return change.result("shutdown", "正在退出，未应用", self._status)
            old, self._session = self._session, None
            previous = self._settings
            # 首次显式 apply 尚未启动过采集，_activate 直接从 STOPPED 进入 STARTING。
            if self._status.state != State.STOPPED:
                self._transition(State.RECONFIGURING, "正在重建采集设备")
        if old is not None and (error := self._release(old.device)):
            with self._lock:
                if self._stopping.is_set():
                    return change.result("shutdown", error, self._status)
                if self._mock:
                    self._transition(State.ERROR, f"旧模拟会话无法释放，已停止。{error}")
                    return change.result("failed", self._status.message, self._status)
                self._begin_recovery(error)
                self._fail_recovery("旧设备无法释放，已停止恢复")
                status = self._status
            return change.result("failed", status.message, status)

        status = self._activate(
            "simulator" if self._mock else "art",
            settings,
            "新配置已启动模拟采集" if self._mock else "新配置已启动采集",
            commit=True,
        )
        if self._mock:
            # 显式 mock 只管理模拟器会话；失败后绝不进入 ART 恢复路径。
            if status.state == State.SIMULATING:
                return change.result("applied", status.message, status)
            if self._stopping.is_set():
                return change.result("shutdown", "退出期间已中止重配", status)
            return change.result("failed", status.message, status)
        if status.state == State.HEALTHY:
            return change.result("applied", status.message, status)
        if self._stopping.is_set():
            return change.result("shutdown", "退出期间已中止重配", status)
        with self._lock:
            # 新配置失败后，一次恢复使用最近已生效的配置。
            self._begin_recovery(status.message, self._last_failure_details, settings=previous,
                                 requested=self._last_failed_settings)
        self._attempt_recovery()
        status = self.status
        outcome = "restored" if status.state in (State.RECOVERING, State.HEALTHY) else "failed"
        message = ("新配置未生效，原 ART 配置已重新启动，等待有效帧。" + status.message
                   if outcome == "restored" else status.message)
        return change.result(outcome, message, status)

    def _activate(self, source: str, settings: DeviceSettings, message: str,
                  *, commit: bool = False, awaiting_frame: bool = False) -> DeviceStatus:
        """在 start 返回且绑定仍有效后才公布配置。失败的候选设备必须先释放。"""
        with self._lock:
            if self._stopping.is_set():
                return self._status
            self._transition(State.STARTING, "正在启动采集", source=source)
        device = None
        try:
            if source == "art" and self._mock:
                raise RuntimeError("显式模拟模式禁止构造 ART 设备")
            device = (self._art_factory(**settings.params) if source == "art"
                      else self._simulator_factory())
            session = _Session(device, source, awaiting_frame=awaiting_frame)
            if source == "art":
                session.stream = StreamWatchdog(settings.summary(source), self._clock)
                device.stream_progress = session.stream
            with self._lock:
                self._check_start()
                self._session = session
            device.on_health_event = lambda event: self._on_health(session, event)
            device.set_data_callback(lambda chunk: self._on_frame(session, chunk))
            if not device.open():
                raise RuntimeError("无法打开设备，请检查驱动和连接")
            self._check_start()
            device.configure(deepcopy(settings.config))
            self._check_start()
            device.start_acquisition()
            with self._lock:
                self._check_start()
                self._settings = settings
                state = State.RECOVERING if awaiting_frame else (State.HEALTHY if source == "art" else State.SIMULATING)
                status = self._transition(state, message, commit=commit)
                if not awaiting_frame:
                    self._flush_pending(session)
                return status
        except Exception as exc:
            self._last_failure_details = traceback.format_exc()
            self._last_failed_settings = settings
            with self._lock:
                self._session = None
            error = self._release(device) if device is not None else ""
            label = "ART" if source == "art" else "模拟器"
            message = f"{label} 启动失败，{exc}"
            if error:
                message += f"。{error}"
            logger.warning("%s", message)
            with self._lock:
                if not self._stopping.is_set() and self._status.state != State.ERROR:
                    self._transition(State.ERROR, message)
                return self._status

    def _check_start(self):
        with self._lock:
            if self._stopping.is_set() or self._status.state != State.STARTING:
                raise RuntimeError("已中止设备启动")
            if self._session and self._session.startup_error:
                raise RuntimeError(self._session.startup_error)

    def _release(self, device: AcquisitionDevice) -> str:
        try:
            device.stop_acquisition()
        except Exception:
            logger.exception("停止采集失败，继续关闭设备")
            self._record_incident("stop_failed", "停止采集失败，继续关闭设备", traceback.format_exc())
        try:
            device.close()
        except Exception as exc:
            logger.exception("关闭采集设备失败")
            self._record_incident("release_failed", str(exc), traceback.format_exc())
            self._unclosed.append(device)
            return f"设备未能关闭，已中止切换。{exc}"
        return ""

    def _retry_releases(self) -> str:
        pending, self._unclosed = self._unclosed, []
        return "。".join(filter(None, (self._release(device) for device in pending)))

    def request_stop(self):
        """立即撤销回调和许可，不等待可能阻塞的驱动。"""
        with self._lock:
            if not self._stopping.is_set():
                self._stopping.set()
                if self._status.state != State.STOPPED:
                    self._transition(State.STOPPING, "采集正在退出")

    def close(self):
        self.request_stop()
        with self._operations:
            with self._lock:
                session, self._session = self._session, None
                if self._status.state == State.STOPPED:
                    return
                if self._status.state == State.ERROR:
                    self._transition(State.STOPPING, "再次关闭采集设备")
            error = self._retry_releases()
            if session:
                error = self._release(session.device) or error
            with self._lock:
                if error:
                    self._transition(State.ERROR, error)
                else:
                    self._transition(State.STOPPED, "采集已停止")
            self._journal.flush()

    def _on_health(self, session: _Session, event: DeviceHealthEvent):
        with self._lock:
            if self._session is not session or self._stopping.is_set():
                return
            if self._recovery and self._recovery.failed:
                return
            if self._status.state == State.STARTING:
                if event.state != "healthy":
                    session.startup_error = event.message + ("\n" + event.details if event.details else "")
                return
            if event.state == "healthy":
                return  # 健康心跳不能代替新会话有效帧，也不能清除故障。
            session.pending_frame = None
            if session.awaiting_frame and self._recovery and self._recovery.attempted:
                self._fail_recovery(event.message or event.state, event.details)
            elif self._recovery is None:
                self._begin_recovery(event.message or event.state, event.details)

    def _on_frame(self, session: _Session, chunk):
        acquired_at = self._clock()
        with self._lock:
            if self._session is not session or self._stopping.is_set():
                return
            status = self._status
            if status.state not in (State.STARTING, State.HEALTHY, State.SIMULATING) and not (
                    status.state == State.RECOVERING and session.awaiting_frame):
                return
        try:
            frame = session.device.make_raw_frame(chunk)
            if frame.data.ndim != 2 or not frame.data.size or frame.source != session.source:
                if session.awaiting_frame:
                    with self._lock:
                        if self._session is session:
                            self._fail_recovery("重连首帧结构或来源无效")
                return
            frame.timestamp = acquired_at
            with self._lock:
                if self._session is not session or status is not self._status:
                    return  # 复制期间有切换或故障
                if session.awaiting_frame and not np.all(np.isfinite(frame.data)):
                    self._fail_recovery("重连首帧包含非有限采样值")
                    return
                if status.state == State.STARTING or session.awaiting_frame:
                    session.pending_frame = frame  # 同步首帧只在启动成功后可见
                else:
                    self._publish_frame(session, frame)
        except Exception:
            logger.exception("组装采集帧失败")
            with self._lock:
                if self._session is session and not self._stopping.is_set():
                    if session.awaiting_frame:
                        self._fail_recovery("组装重连帧失败", traceback.format_exc())
                    elif self._recovery is None and session.source == "art":
                        self._begin_recovery("组装采集帧失败", traceback.format_exc())

    def _publish_frame(self, session: _Session, frame: RawFrame):
        stream = session.stream
        if stream:
            if not self._status.accepts_timestamp(frame.timestamp, self._clock()):
                return
            if not stream.frame_received(frame.timestamp):
                # 不让迟到帧跨过断流边界，也不在采集回调中切换状态。
                session.pending_frame = frame
                return
        frame.device_generation = self._status.generation
        self._last_frame_at, self._last_frame_num = frame.timestamp, frame.sequence_num
        self._bus.publish("frame.raw", frame)

    def _flush_pending(self, session: _Session):
        frame, session.pending_frame = session.pending_frame, None
        if frame is not None:
            self._publish_frame(session, frame)

    def check_stream(self):
        """只检查内存进度。断流也进入统一的一次恢复预算。"""
        with self._lock:
            session = self._session
            if not session or not session.stream or self._stopping.is_set():
                return
            if self._status.state == State.HEALTHY and session.stream.expired():
                self._stalls += 1
                session.pending_frame = None
                self._begin_recovery(f"采集静默断流（{session.stream.timeout:g} s）", stalled=True)
            elif session.awaiting_frame and session.stream.expired():
                self._fail_recovery("重连后仍未收到有效采集进度")

    async def monitor_stream(self):
        while not self._stopping.is_set():
            self.check_stream()
            await asyncio.sleep(0.1)

    @property
    def metrics(self) -> dict:
        with self._lock:
            result = {"state": self._status.state, "stalls": self._stalls}
            if self._session and self._session.stream:
                result.update(self._session.stream.metrics())
            return result

    def _test_connection(self, change: ConfigChange, settings: DeviceSettings) -> ConfigResult:
        """已有健康 ART 时等一帧新数据；无会话的故障状态使用隔离探测设备。"""
        status = self.status
        try:
            if self._session and self._session.source == "art":
                self._wait_for_live_frame(status, settings)
                message = "当前 ART 采集收到新帧，未应用面板参数"
            else:
                self._probe_art(settings)
                message = "ART 测试采集收到首帧，未切换当前设备"
            if self.status is not status:
                raise RuntimeError("测试期间设备状态发生变化")
            outcome = "test_passed"
        except Exception as exc:
            outcome, message = "test_failed", f"通讯测试失败，{exc}"
            self._journal.record(
                phase="test_failed", incident_id=uuid.uuid4().hex[:12], attempt=0,
                message=message, details=traceback.format_exc(),
                generation=status.generation, source=status.source,
                request_id=change.request_id, change_id=change.change_id,
                params=dict(settings.params), config=asdict(settings.config),
            )
        if self._stopping.is_set():
            return change.result("shutdown", "退出期间已中止通讯测试", self.status)
        return change.result(outcome, message, self.status)

    def _wait_for_live_frame(self, status: DeviceStatus, settings: DeviceSettings):
        if not status.output_allowed or status.active is None:
            raise RuntimeError("ART 正在恢复或停摆，无法测试")
        if status.active.device_name != settings.params["device_name"]:
            raise RuntimeError("采集中只能测试当前设备，请核对设备名")
        queue = self._bus.subscribe("frame.raw")
        try:
            since = self._clock()
            deadline = time.monotonic() + settings.params["read_timeout"]
            while self.status is status:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("等待新帧超时，请检查触发条件")
                frame = queue.get(timeout=min(remaining, 0.05))
                if (frame is not None and frame.source == "art"
                        and frame.device_generation == status.generation and frame.timestamp >= since):
                    return
            raise RuntimeError("测试期间设备状态发生变化")
        finally:
            self._bus.unsubscribe("frame.raw", queue)

    def _probe_art(self, settings: DeviceSettings):
        """测试会话只通知首帧或终止故障，不进入运行会话、帧总线或反馈。"""
        completed = threading.Event()
        failure = ""

        def on_health(event: DeviceHealthEvent):
            nonlocal failure
            if event.state in ("stopped", "fatal"):
                failure = event.message or event.state
                completed.set()

        def check():
            if self._stopping.is_set() or failure:
                raise RuntimeError(failure or "已中止测试")

        device = self._art_factory(**settings.params)
        try:
            device.on_health_event = on_health
            device.set_data_callback(lambda chunk: completed.set())
            check()
            if not device.open():
                raise RuntimeError("无法打开 ART 设备，请检查驱动和连接")
            check()
            device.configure(deepcopy(settings.config))
            check()
            device.start_acquisition()
            deadline = time.monotonic() + settings.params["read_timeout"]
            while not completed.is_set():
                check()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("测试采集等待首帧超时，请检查触发条件")
                completed.wait(min(remaining, 0.05))
            check()
        finally:
            if error := self._release(device):
                raise RuntimeError(error)
