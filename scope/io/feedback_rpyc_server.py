"""示波器进程内的窄 RPyC 控制服务；业务修改仍通过 EventBus。"""

from __future__ import annotations

import asyncio
import logging
import threading
from concurrent.futures import TimeoutError

import rpyc
from rpyc.utils.server import ThreadedServer

from .feedback_control import FeedbackControl
from .feedback_manager import FeedbackManager
from .feedback_worker import normalize_setpoint

logger = logging.getLogger(__name__)
DEFAULT_RPYC_HOST = "0.0.0.0"
DEFAULT_RPYC_PORT = 18864


class FeedbackRpycServer:
    def __init__(
        self, control: FeedbackControl, manager: FeedbackManager,
        loop: asyncio.AbstractEventLoop, host=DEFAULT_RPYC_HOST,
        port=DEFAULT_RPYC_PORT, timeout: float = 3.0,
    ):
        self._control = control
        self._manager = manager
        self._loop = loop
        self.host = host
        self.port = port
        self._timeout = timeout
        self._stopping = threading.Event()
        self._lifecycle_lock = threading.Lock()
        self._server = None
        self._thread = None

    def start(self) -> bool:
        """绑定失败明确记录日志，本地示波器继续运行。"""
        with self._lifecycle_lock:
            if self._stopping.is_set():
                return False
            return self._start()

    def _start(self) -> bool:
        owner = self

        class FeedbackService(rpyc.Service):
            def exposed_list_feedback_workers(self):
                return owner._query()

            def exposed_get_feedback_worker(self, worker_id):
                if not owner._valid_worker_id(worker_id):
                    return {"ok": False, "error": "invalid_value", "message": "invalid worker_id"}
                return owner._query(worker_id)

            def exposed_set_feedback_setpoint(self, worker_id, value):
                return owner._set(worker_id, value)

        try:
            self._server = ThreadedServer(
                FeedbackService, hostname=self.host, port=self.port, auto_register=False,
                protocol_config={
                    "allow_public_attrs": False, "allow_all_attrs": False,
                    "allow_pickle": False, "allow_setattr": False, "allow_delattr": False,
                    "import_custom_exceptions": False,
                },
            )
            # 先完成监听再返回，避免 start/stop 竞争把已关闭的服务再次开启。
            self._server._listen()
            self.port = self._server.port
            self._thread = threading.Thread(
                target=self._serve, name="feedback-rpyc", daemon=True,
            )
            self._thread.start()
            logger.info("反馈 RPyC 服务已开启: %s:%s", self.host, self.port)
            return True
        except OSError:
            logger.exception("反馈 RPyC 服务启动失败: %s:%s", self.host, self.port)
            if self._server is not None:
                self._server.close()
            return False

    def _serve(self):
        # auto_register=False，不启动网络发现；ThreadedServer 仍负责逐连接处理。
        try:
            while self._server.active:
                self._server.accept()
        except (EOFError, OSError):
            if not self._stopping.is_set():
                logger.exception("反馈 RPyC 监听异常结束")
        finally:
            self._server.close()

    @staticmethod
    def _valid_worker_id(worker_id):
        return isinstance(worker_id, str) and bool(worker_id)

    def _query(self, worker_id=None):
        if worker_id is not None and not self._valid_worker_id(worker_id):
            return {"ok": False, "error": "invalid_value", "message": "invalid worker_id"}
        if self._stopping.is_set() or not self._loop.is_running():
            return {"ok": False, "error": "service_stopping"}

        async def snapshot():
            if self._stopping.is_set():
                return {"ok": False, "error": "service_stopping"}
            try:
                data = self._manager.feedback_worker_snapshot(worker_id)
                return {"ok": True, "workers" if worker_id is None else "worker": data}
            except KeyError as exc:
                return {"ok": False, "error": "worker_not_found", "message": str(exc)}

        coroutine = snapshot()
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        except RuntimeError:
            coroutine.close()
            return {"ok": False, "error": "service_stopping"}
        try:
            return future.result(timeout=self._timeout)
        except TimeoutError:
            future.cancel()  # 只取消只读查询，不取消控制命令。
            return {"ok": False, "error": "timeout"}

    def _set(self, worker_id, value):
        try:
            value = normalize_setpoint(value)
            if not self._valid_worker_id(worker_id):
                raise ValueError("invalid worker_id")
        except ValueError:
            return {"ok": False, "error": "invalid_value",
                    "message": "worker_id and finite real setpoint required"}
        if self._stopping.is_set() or not self._loop.is_running():
            return {"ok": False, "error": "service_stopping"}
        command = self._control.submit("set_setpoint", worker_id, setpoint=value)
        try:
            return command.completion.result(timeout=self._timeout)
        except TimeoutError:
            # 未确认，不取消、不自动重试；已入队命令仍可能执行。
            return {"ok": False, "error": "timeout", "outcome": "unknown",
                    "request_id": command.request_id, "worker_id": worker_id}

    def stop(self):
        with self._lifecycle_lock:
            self._stopping.set()
            self._control.close()
            if self._server is not None:
                self._server.close()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
