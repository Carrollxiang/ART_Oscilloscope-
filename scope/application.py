"""独立 Python 服务运行时：唯一装配、启停与权威状态读取入口。

本模块不依赖 Qt。Web 层只持有 Control 入口、EventBus 和 :meth:`authoritative_state`
的只读结果；内部 worker 不向 HTTP 暴露。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
from typing import Any, Optional

from scope.hardware import DeviceManager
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
from scope.runtime.config_worker import ConfigWorker

logger = logging.getLogger(__name__)

# 正常退出时后台任务与线程的回收上限。驱动阻塞的极端情况仍由原有线程模型决定，
# 不能通过强杀线程伪造已释放设备。
_ASYNC_JOIN_TIMEOUT_S = 5.0
_LOOP_READY_TIMEOUT_S = 5.0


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
        rpyc_enabled: bool = True,
        rpyc_host: str = DEFAULT_RPYC_HOST,
        rpyc_port: int = DEFAULT_RPYC_PORT,
        diagnostic_path: str = "logs/hardware.jsonl",
    ):
        self.instance_id: str = uuid.uuid4().hex
        self.mock: bool = bool(mock)

        self._lifecycle_lock = threading.RLock()
        self._state_lock = threading.Lock()
        self._started = False
        self._closed = False
        self._running = False

        self.event_bus = create_runtime_bus()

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
            self.event_bus, mock=self.mock, diagnostic_path=diagnostic_path,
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

    # ── 公开属性 ───────────────────────────────────────────────

    @property
    def running(self) -> bool:
        with self._state_lock:
            return self._running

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
        }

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
            except BaseException:
                logger.exception("ScopeApplication 启动失败，回滚已启动资源")
                self._closed = True
                self._stop_locked()
                raise
            logger.info(
                "ScopeApplication 已启动 instance=%s mock=%s",
                self.instance_id, self.mock,
            )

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
