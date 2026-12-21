"""示波器进程内的窄 RPyC 控制服务；业务修改仍通过 EventBus。"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import secrets
import ssl
import threading
from concurrent.futures import TimeoutError

import rpyc
from rpyc.utils.authenticators import AuthenticationError
from rpyc.utils.server import ThreadedServer

from .feedback_control import FeedbackControl
from .feedback_manager import FeedbackManager
from .feedback_worker import normalize_setpoint

_ALL_WORKERS = object()

logger = logging.getLogger(__name__)
DEFAULT_RPYC_HOST = "127.0.0.1"
DEFAULT_RPYC_PORT = 18864


def _tls_authenticator(host, env):
    """回环之外强制双向 TLS，证书配置错误时禁止退回明文。"""
    cert, key, ca = (env.get("SCOPE_RPYC_" + name) for name in ("CERT", "KEY", "CLIENT_CA"))
    if not any((cert, key, ca)) and ipaddress.ip_address(host).is_loopback:
        return None
    if not all((cert, key, ca)):
        raise ValueError("非回环监听需要 SCOPE_RPYC_CERT、SCOPE_RPYC_KEY、SCOPE_RPYC_CLIENT_CA")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cafile=ca)
    context.load_cert_chain(cert, key, password=b"")

    def authenticate(sock):
        try:
            # wrap_socket 会转移句柄所有权。保留 ThreadedServer 跟踪的原始
            # socket，确保 stop() 的 shutdown 也会唤醒 TLS 连接和握手线程。
            with sock.dup() as transport:
                transport.settimeout(5)
                wrapped = context.wrap_socket(transport, server_side=True)
            wrapped.settimeout(None)
            return wrapped, wrapped.getpeercert()
        except OSError as exc:
            raise AuthenticationError("客户端 TLS 认证失败") from exc

    return authenticate


def _write_policy(env):
    """每个 worker 的设定值范围均需明确授权，未配置时只读。"""
    token = env.get("SCOPE_RPYC_WRITE_TOKEN", "")
    if not token:
        return "", {}
    if not token.isascii() or not token.isprintable() or " " in token or len(token) < 32:
        raise ValueError("invalid write token")
    limits = json.loads(env.get("SCOPE_RPYC_SETPOINT_LIMITS", "{}"))
    if not isinstance(limits, dict) or not limits:
        raise ValueError("missing write limits")
    ranges = {}
    for worker_id, bounds in limits.items():
        if not worker_id or not isinstance(bounds, list) or len(bounds) != 2:
            raise ValueError("invalid write limits")
        lo, hi = map(normalize_setpoint, bounds)
        if lo > hi:
            raise ValueError("reversed write limits")
        ranges[worker_id] = (lo, hi)
    return token, ranges


class FeedbackRpycServer:
    def __init__(
        self, control: FeedbackControl, manager: FeedbackManager,
        loop: asyncio.AbstractEventLoop, host=DEFAULT_RPYC_HOST,
        port=DEFAULT_RPYC_PORT, timeout: float = 3.0, *, environ=None,
    ):
        self._control = control
        self._manager = manager
        self._loop = loop
        self.host = "127.0.0.1" if host == "localhost" else host
        env = os.environ if environ is None else environ
        self._tls_error = None
        try:
            self._authenticator = _tls_authenticator(self.host, env)
        except (OSError, ValueError) as exc:
            self._tls_error = str(exc)
        try:
            self._write_token, self._limits = _write_policy(env)
        except (ValueError, RecursionError):
            logger.error("RPyC 写令牌或设定值范围配置无效，服务只读")
            self._write_token, self._limits = "", {}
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
        if self._tls_error:
            logger.error("反馈 RPyC 服务启动失败: %s", self._tls_error)
            return False
        owner = self

        class FeedbackService(rpyc.Service):
            def on_connect(self, conn):
                self._peer = conn._config["endpoints"][1]

            def exposed_list_feedback_workers(self):
                return owner._query()

            def exposed_get_feedback_worker(self, worker_id):
                return owner._query(worker_id)

            def exposed_set_feedback_setpoint(self, worker_id, value, token=None):
                return owner._set(worker_id, value, token, self._peer)

        try:
            self._server = ThreadedServer(
                FeedbackService, hostname=self.host, port=self.port, auto_register=False,
                authenticator=self._authenticator,
                protocol_config={
                    "include_local_traceback": False,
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
            logger.info("反馈 RPyC 服务已开启: %s:%s (%s, %s)", self.host, self.port,
                        "双向 TLS" if self._authenticator else "回环",
                        "按范围授权写入" if self._limits else "只读")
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
        return type(worker_id) is str and bool(worker_id)

    def _query(self, worker_id=_ALL_WORKERS):
        if worker_id is _ALL_WORKERS:
            worker_id = None
        elif not self._valid_worker_id(worker_id):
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

    def _set(self, worker_id, value, token=None, peer=None):
        def reject(error):
            logger.warning("RPyC 拒绝写入 peer=%r error=%s", peer, error)
            return {"ok": False, "error": error}

        if self._stopping.is_set() or not self._loop.is_running():
            return reject("service_stopping")
        if not self._write_token:
            return reject("read_only")
        if (type(token) is not str or not token.isascii()
                or not secrets.compare_digest(self._write_token, token)):
            return reject("unauthorized")
        if not self._valid_worker_id(worker_id) or type(value) not in (int, float):
            return reject("invalid_value")
        try:
            value = normalize_setpoint(value)
        except ValueError:
            return reject("invalid_value")
        bounds = self._limits.get(worker_id)
        if bounds is None:
            return reject("forbidden")
        if not bounds[0] <= value <= bounds[1]:
            return reject("out_of_range")
        command = self._control.submit("set_setpoint", worker_id, setpoint=value)

        def audit(future):
            result = future.result()
            logger.info("RPyC 设定值 peer=%r worker=%r request=%s previous=%s requested=%s result=%s",
                        peer, worker_id, command.request_id, result.get("previous_value"),
                        value, result.get("error", "ok"))

        command.completion.add_done_callback(audit)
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
