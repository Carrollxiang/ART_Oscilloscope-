"""真实 loopback RPyC，运行线程与无硬件 worker 的集成验证。"""

import asyncio
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import rpyc

from scope.io.feedback_command_worker import FeedbackCommandWorker
from scope.io.feedback_control import FeedbackControl
from scope.io.feedback_manager import FeedbackManager
from scope.io.feedback_rpyc_server import FeedbackRpycServer
from scope.io.feedback_worker import FeedbackConfig
from scope.runtime import DropStrategy, EventBus, PidConfig


TOKEN = "test-only-feedback-token-never-use-in-production"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("WRITE_TOKEN", "SETPOINT_LIMITS", "CERT", "KEY", "CLIENT_CA"):
        monkeypatch.delenv("SCOPE_RPYC_" + name, raising=False)


@pytest.fixture
def runtime(request):
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    bus = EventBus()
    bus.register_topic("feedback.worker.command", maxsize=32, on_drop=DropStrategy.BLOCK)
    bus.register_topic("feedback.status", maxsize=2)
    manager = FeedbackManager(bus)
    consumer = FeedbackCommandWorker(bus, manager)
    control = FeedbackControl(bus)

    def run(coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout=3)

    async def setup():
        await manager.add_worker(FeedbackConfig("w1", "m1", PidConfig(preset_value=0.8)))
        return asyncio.create_task(consumer.run())

    task = run(setup())
    env = getattr(request, "param", {
        "SCOPE_RPYC_WRITE_TOKEN": TOKEN,
        "SCOPE_RPYC_SETPOINT_LIMITS": json.dumps({"w1": [-4, 10], "missing": [0, 1]}),
    })
    service = FeedbackRpycServer(control, manager, loop, port=0, timeout=1, environ=env)
    assert service.start()
    state = SimpleNamespace(loop=loop, run=run, service=service, manager=manager,
                            control=control, consumer=consumer, task=task)
    try:
        yield state
    finally:
        service.stop()

        async def shutdown():
            consumer.stop()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await manager.stop_all_workers()

        run(shutdown())
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=3)
        loop.close()


def connect(runtime):
    return rpyc.connect("127.0.0.1", runtime.service.port, config={"sync_request_timeout": 3})


def test_list_get_set_and_paused_state(runtime):
    with connect(runtime) as conn:
        workers = conn.root.list_feedback_workers()
        assert workers["ok"] and len(workers["workers"]) == 1
        assert workers["workers"][0]["worker_id"] == "w1"
        runtime.run(runtime.manager.pause_worker("w1"))
        result = conn.root.set_feedback_setpoint("w1", 10.0, TOKEN)
        assert result["ok"] and result["preset_value"] == 10
        assert result["previous_value"] == 0.8
        assert result["status"] == "paused"
        assert result["max_error_ratio"] == 0.3
        worker = conn.root.get_feedback_worker("w1")["worker"]
        assert worker["preset_value"] == 10 and worker["status"] == "paused"
        assert worker["max_error_ratio"] == 0.3
        assert not conn.root.set_feedback_setpoint("w1", 10, TOKEN)["changed"]


@pytest.mark.parametrize("value", [True, None, "2.0", float("inf"), float("nan"), 10**400])
def test_remote_invalid_values(runtime, value):
    with connect(runtime) as conn:
        assert conn.root.set_feedback_setpoint("w1", value, TOKEN)["error"] == "invalid_value"
        assert conn.root.get_feedback_worker("w1")["worker"]["preset_value"] == 0.8


def test_missing_worker_and_narrow_service(runtime):
    with connect(runtime) as conn:
        assert conn.root.get_feedback_worker("missing")["error"] == "worker_not_found"
        assert conn.root.set_feedback_setpoint("missing", 1, TOKEN)["error"] == "worker_not_found"
        assert conn.root.get_feedback_worker(123)["error"] == "invalid_value"
        assert conn.root.get_feedback_worker(None)["error"] == "invalid_value"
        for name in ("_manager", "get_config", "pause_worker", "__dict__"):
            with pytest.raises(AttributeError):
                getattr(conn.root, name)


def test_multiple_hosts_last_applied_wins(runtime):
    def set_value(value):
        with connect(runtime) as conn:
            result = conn.root.set_feedback_setpoint("w1", value, TOKEN)
            return result["ok"], result["preset_value"]

    with ThreadPoolExecutor(max_workers=5) as executor:
        results = list(executor.map(set_value, range(10)))
    assert all(ok for ok, _ in results)
    assert runtime.consumer.metrics["commands_skipped"] == 0
    with connect(runtime) as conn:
        assert conn.root.set_feedback_setpoint("w1", -4, TOKEN)["ok"]
        assert conn.root.get_feedback_worker("w1")["worker"]["preset_value"] == -4


def test_timeout_is_unknown_and_does_not_cancel_command(runtime):
    runtime.consumer.stop()
    runtime.run(asyncio.sleep(0.06))
    runtime.service._timeout = 0.02
    with connect(runtime) as conn:
        result = conn.root.set_feedback_setpoint("w1", 9, TOKEN)
        assert result["error"] == "timeout" and result["outcome"] == "unknown"
        request_id = result["request_id"]
        command = runtime.consumer._queue.get_nowait()
        assert command.request_id == request_id
        assert not command.completion.done()
        runtime.run(runtime.consumer._apply_command(command))
        assert command.completion.result()["ok"]
        assert conn.root.get_feedback_worker("w1")["worker"]["preset_value"] == 9


def test_queue_full_and_shutdown(runtime):
    runtime.consumer.stop()
    runtime.run(asyncio.sleep(0.06))
    for _ in range(32):
        runtime.control.submit("pause", "w1")
    with connect(runtime) as conn:
        assert conn.root.set_feedback_setpoint("w1", 9, TOKEN)["error"] == "queue_full"
    runtime.service.stop()
    assert not runtime.service._thread.is_alive()
    assert runtime.service._set("w1", 3)["error"] == "service_stopping"
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", runtime.service.port), timeout=0.2)


def test_bind_failure_is_reported_without_stopping_runtime(runtime, caplog):
    failed = FeedbackRpycServer(
        runtime.control, runtime.manager, runtime.loop,
        host="127.0.0.1", port=runtime.service.port,
    )
    assert not failed.start()
    assert "启动失败" in caplog.text
    with connect(runtime) as conn:
        assert conn.root.get_feedback_worker("w1")["ok"]


def test_stop_completes_pending_wait_and_prevents_delayed_start(runtime, monkeypatch):
    runtime.consumer.stop()
    runtime.run(asyncio.sleep(0.06))
    submitted = threading.Event()
    original_submit = runtime.control.submit

    def submit(*args, **kwargs):
        command = original_submit(*args, **kwargs)
        submitted.set()
        return command

    monkeypatch.setattr(runtime.control, "submit", submit)
    with ThreadPoolExecutor(max_workers=1) as executor:
        waiting = executor.submit(runtime.service._set, "w1", 5, TOKEN)
        assert submitted.wait(1)
        runtime.service.stop()
        assert waiting.result(timeout=1)["error"] == "service_stopping"
    # 停止早于异步启动回调时，不得重新建立监听。
    assert not runtime.service.start()


def test_default_enabled_and_cli_overrides(tmp_path):
    # 仅构造参数/应用，不启动服务、不加载现场配置或运行反馈。
    from scope.application import ScopeApplication
    from scope.main import build_argument_parser

    args = build_argument_parser().parse_args([])
    assert not args.no_rpyc
    assert args.rpyc_host == "127.0.0.1" and args.rpyc_port == 18864
    assert args.host == "127.0.0.1" and args.port == 8000
    custom = build_argument_parser().parse_args(
        ["--no-rpyc", "--rpyc-host", "127.0.0.1", "--rpyc-port", "19000"]
    )
    assert custom.no_rpyc and custom.rpyc_port == 19000
    app = ScopeApplication(
        mock=True, diagnostic_path=str(tmp_path / "a.jsonl"),
    )
    try:
        assert app._rpyc_server is not None
        assert app._rpyc_server.host == "127.0.0.1" and app._rpyc_server.port == 18864
    finally:
        app.stop()
    disabled = ScopeApplication(
        mock=True, rpyc_enabled=False, diagnostic_path=str(tmp_path / "b.jsonl"),
    )
    try:
        assert disabled._rpyc_server is None
    finally:
        disabled.stop()


def test_application_lifecycle_keeps_rpyc_setpoint_and_backend_status_without_frames(monkeypatch, tmp_path):
    """真实 ScopeApplication + RPyC：无采集帧也能更新后台状态；不依赖 Qt 或保存按钮。"""
    from scope.application import ScopeApplication
    from scope.io.feedback_worker import FeedbackWorker

    monkeypatch.setenv("SCOPE_RPYC_WRITE_TOKEN", TOKEN)
    monkeypatch.setenv("SCOPE_RPYC_SETPOINT_LIMITS", '{"w_local":[0,5]}')
    monkeypatch.setattr(
        FeedbackWorker, "_create_sender",
        lambda self: (_ for _ in ()).throw(AssertionError("没有配置真实输出目标")),
    )
    app = ScopeApplication(
        mock=True, rpyc_host="127.0.0.1", rpyc_port=0,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
    )
    ready = threading.Event()
    original_start = app._rpyc_server.start

    def start_server():
        original_start()
        ready.set()

    monkeypatch.setattr(app._rpyc_server, "start", start_server)
    app.start()
    try:
        assert app.authoritative_state()["device_status"].state == "stopped"
        added = app.feedback_control.submit(
            "add", "w_local",
            config=FeedbackConfig("w_local", "m1", PidConfig(preset_value=1)),
        )
        assert added.completion.result(timeout=3)["ok"]
        assert ready.wait(2)
        with rpyc.connect("127.0.0.1", app._rpyc_server.port) as conn:
            result = conn.root.set_feedback_setpoint("w_local", 5, TOKEN)
            assert result["ok"]
            assert result["preset_value"] == 5 and result["max_error_ratio"] == 0.3
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                snapshot = app.authoritative_state()["feedback_status"]
                if snapshot and snapshot.workers[0].preset_value == 5:
                    break
                time.sleep(0.01)
            else:
                pytest.fail("后台状态未收到远程设定值")
            worker = snapshot.workers[0]
            assert worker.worker_id == "w_local"
            assert worker.max_error_ratio == 0.3
            # 无采集帧、无浏览器连接也保持权威状态；不授予真实输出。
            state = app.authoritative_state()
            assert state["device_status"].output_allowed is False
            assert state["latest_fitted"] is None
            serialized = app._feedback_manager.get_config()
            assert serialized[0]["pid_config"]["preset_value"] == 5
            assert serialized[0]["pid_config"]["max_error_ratio"] == 0.3
    finally:
        app.stop()
    assert not app._async_thread.is_alive()
    assert app._async_loop.is_closed()
    assert not app._rpyc_server._thread.is_alive()


@pytest.mark.parametrize("runtime", [
    {},
    {"SCOPE_RPYC_WRITE_TOKEN": TOKEN},
    {"SCOPE_RPYC_WRITE_TOKEN": "short", "SCOPE_RPYC_SETPOINT_LIMITS": '{"w1":[0,1]}'},
    *[{"SCOPE_RPYC_WRITE_TOKEN": TOKEN, "SCOPE_RPYC_SETPOINT_LIMITS": limits}
      for limits in ('not json', '[]', '{"w1":[1,0]}', '{"w1":[false,1]}',
                     '{"w1":[0,Infinity]}', '{"w1":[0]}')],
], indirect=True)
def test_missing_or_malformed_policy_is_read_only(runtime):
    with connect(runtime) as conn:
        assert conn.root.list_feedback_workers()["ok"]
        assert conn.root.set_feedback_setpoint("w1", 1, TOKEN)["error"] == "read_only"
    assert runtime.consumer.metrics["commands_received"] == 0


def test_token_and_worker_scope_checked_before_enqueue(runtime, caplog):
    import logging

    caplog.set_level(logging.INFO)
    with connect(runtime) as conn:
        assert conn.root.set_feedback_setpoint("w1", 1)["error"] == "unauthorized"
        for token in ("bad-token", 123, True, "令牌", None):
            assert conn.root.set_feedback_setpoint("w1", 1, token)["error"] == "unauthorized"
        assert conn.root.set_feedback_setpoint("w2", 1, TOKEN)["error"] == "forbidden"
        for value in (-4.00001, 11):
            assert conn.root.set_feedback_setpoint("w1", value, TOKEN)["error"] == "out_of_range"
        assert runtime.consumer.metrics["commands_received"] == 0
        assert conn.root.get_feedback_worker("w1")["worker"]["preset_value"] == 0.8
        result = conn.root.set_feedback_setpoint("w1", 10, TOKEN)
        assert result["ok"] and result["max_error_ratio"] == 0.3
        assert result["request_id"] in caplog.text
        assert "previous=0.8 requested=10.0" in caplog.text
    assert "bad-token" not in caplog.text and TOKEN not in caplog.text


@pytest.mark.parametrize("host,env", [
    ("0.0.0.0", {}), ("192.0.2.1", {"SCOPE_RPYC_WRITE_TOKEN": TOKEN}),
    ("127.0.0.1", {"SCOPE_RPYC_CERT": "missing.pem"}),
    ("0.0.0.0", {"SCOPE_RPYC_CERT": "missing.pem", "SCOPE_RPYC_KEY": "missing.key",
                 "SCOPE_RPYC_CLIENT_CA": "missing-ca.pem"}),
])
def test_no_listener_without_required_tls(runtime, host, env, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("must reject before binding")

    monkeypatch.setattr("scope.io.feedback_rpyc_server.ThreadedServer", forbidden)
    server = FeedbackRpycServer(runtime.control, runtime.manager, runtime.loop,
                                host=host, port=0, environ=env)
    assert not server.start()


def test_mutual_tls_on_loopback(runtime, tmp_path):
    """临时 CA 和独立证书仅用于离线双向 TLS 握手，不依赖现场证书。"""
    import ssl

    import trustme

    ca = trustme.CA()
    server_id = ca.issue_cert("127.0.0.1")
    client_id = ca.issue_cert("test-client")
    cert, key = str(tmp_path / "test.pem"), str(tmp_path / "test.key")
    ca_file = str(tmp_path / "test-ca.pem")
    ca.cert_pem.write_to_path(ca_file)
    server_id.cert_chain_pems[0].write_to_path(cert)
    server_id.private_key_pem.write_to_path(key)
    server = FeedbackRpycServer(runtime.control, runtime.manager, runtime.loop, port=0, environ={
        "SCOPE_RPYC_CERT": cert, "SCOPE_RPYC_KEY": key, "SCOPE_RPYC_CLIENT_CA": ca_file,
        "SCOPE_RPYC_WRITE_TOKEN": TOKEN, "SCOPE_RPYC_SETPOINT_LIMITS": '{"w1":[0,5]}',
    })
    assert server.start()
    try:
        ctx = ssl.create_default_context(cafile=ca_file)

        def tls_connect():
            sock = socket.create_connection(("127.0.0.1", server.port), timeout=3)
            tls = ctx.wrap_socket(sock, server_hostname="127.0.0.1")
            return rpyc.connect_stream(rpyc.SocketStream(tls), config={"sync_request_timeout": 3})

        with pytest.raises((OSError, EOFError)):
            with tls_connect() as conn:
                conn.root.list_feedback_workers()
        client_id.configure_cert(ctx)
        with tls_connect() as conn:
            assert conn.root.list_feedback_workers()["ok"]
            assert conn.root.set_feedback_setpoint("w1", 2)["error"] == "unauthorized"
            assert conn.root.set_feedback_setpoint("w1", 2, TOKEN)["ok"]
            server.stop()
            with pytest.raises((EOFError, OSError)):
                conn.root.list_feedback_workers()
    finally:
        server.stop()
