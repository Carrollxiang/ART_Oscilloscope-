"""运行时集成测试（工作流 B）：ScopeApplication / main / /api/state / 真实 recorder+viewer。

覆盖：显式 ``history_config``（HistoryConfig/映射）启用真实 ``HistoryRecorder`` 与
线程、``authoritative_state().history_status``、``/api/state.history`` 加性 DTO、
默认禁用/显式关闭/非法配置/``--mock`` 的零写入、正式入口读取一次配置并默认开启、
退出后线程回收与已提交数据可经独立查看器读取、历史停止不改变实时清理。

全部使用临时目录/回环与真实已提交 SQLite（不连接 ART/反馈目标、不写
``~/.digital_scope``：main 测试把用户配置目录隔离到 tmp）。只断言公开入口可观察结果；
对主要外部行为（state/库/线程）验证，不绑定私有调用次序。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from scope.application import ScopeApplication
from scope.history import HistoryConfig
from scope.history.query import HistoryReader
from scope.history.viewer import create_history_app
from scope.runtime.device_status import DeviceStatus
from scope.runtime.feedback_status import FeedbackStatusSnapshot, FeedbackWorkerStatus
from scope.runtime.measurement_change import MeasurementStatus
from scope.web import build_state_dto, create_web_app

HISTORY_THREADS = ("history-recorder", "history-writer")
REQUIRED_TOPICS = {
    "frame.raw", "frame.fitted", "config.change", "config.result",
    "measurement.remove", "measurement.result", "measurement.status",
    "measurement.specs.changed", "feedback.worker.command", "feedback.status",
    "runtime.metrics", "device.status",
}
HISTORY_STATUS_FIELDS = (
    "enabled", "reason", "running", "directory", "interval_seconds",
    "flush_interval_seconds", "last_commit_utc", "last_attempt_utc",
    "last_error", "consecutive_failures", "pending_records",
    "pending_since_utc", "unsaved_from_utc", "unsaved_to_utc", "lost_records",
    "lost_from_utc", "lost_to_utc", "records_written", "batches_written",
)
STATE_TOP_KEYS = {
    "ok", "instance_id", "mock", "running", "device", "measurement",
    "latest_fitted", "feedback", "restore", "history",
}


# ── 小工具 ──────────────────────────────────────────────────────────────


def live_thread_names():
    return {thread.name for thread in threading.enumerate()}


def wait_until(predicate, timeout=10.0, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"等待超时（{timeout}s）: {message}")


def wait_history_threads_exit(timeout=8.0):
    def done():
        return not (live_thread_names() & set(HISTORY_THREADS))

    wait_until(done, timeout=timeout, message="history-recorder/history-writer 退出")


def make_app(tmp_path, **kwargs):
    kwargs.setdefault("mock", False)
    kwargs.setdefault("rpyc_enabled", False)
    kwargs.setdefault("diagnostic_path", str(tmp_path / "logs" / "hardware.jsonl"))
    return ScopeApplication(**kwargs)


def history_config_dict(history, **overrides):
    values = {
        "enabled": True,
        "directory": str(history),
        "interval_seconds": 0.2,
        "flush_interval_seconds": 0.25,
    }
    values.update(overrides)
    return values


def make_static(tmp_path, name="dist"):
    static = tmp_path / name
    (static / "assets").mkdir(parents=True, exist_ok=True)
    (static / "history.html").write_text(
        "<!doctype html><html><body>history</body></html>", encoding="utf-8",
    )
    (static / "index.html").write_text(
        "<!doctype html><html><body>live</body></html>", encoding="utf-8",
    )
    (static / "assets" / "history.js").write_text("export const ok = 1;", encoding="utf-8")
    return static


def feedback_snapshot():
    worker = FeedbackWorkerStatus(
        worker_id="w0",
        status="running",
        measurement_key="sig",
        last_value=1.0,
        last_error=0.0,
        errors_std=0.0,
        errors_count=1,
        frames_processed=1,
        preset_value=2.5,
        deadband=0.01,
        kp=0.1,
        ki=0.0,
        kd=0.0,
        output_limit=1.0,
        i_limit=0.5,
        window_size=10,
        stop_reason="",
        chain_type="none",
        target_info="",
    )
    return FeedbackStatusSnapshot(workers=[worker], running_count=1, total_count=1)


def publish_runtime_events(app):
    """发布既有 topic（不新增 topic）：设备健康 + 反馈状态快照。"""
    app.event_bus.publish(
        "device.status",
        DeviceStatus(generation=5, source="art", state="healthy", message=""),
    )
    app.event_bus.publish("feedback.status", feedback_snapshot())


def wait_for_first_commit(app, timeout=10.0):
    def committed():
        status = app.history_status()
        return status if status.get("batches_written", 0) > 0 and status.get("records_written", 0) > 0 else None

    return wait_until(committed, timeout=timeout, message="历史首批提交")


def history_db_path(history, at=None):
    now = time.time() if at is None else at
    return Path(history) / time.strftime("history-%Y%m.db", time.gmtime(now))


# ═══════════════════════════════════════════════════════════════════════
# 1. ScopeApplication 显式 history_config：真实记录、状态、/api/state、退出回收
# ═══════════════════════════════════════════════════════════════════════


def test_application_explicit_history_config_records_and_exposes_state(tmp_path, monkeypatch):
    from scope import web as web_module

    monkeypatch.setattr(web_module, "DEFAULT_STATIC_DIR", make_static(tmp_path, "live-dist"))
    history = tmp_path / "history"
    app = make_app(tmp_path, history_config=history_config_dict(history))
    # 启动前：已配置但未运行；构造不创建目录/线程。
    before = app.history_status()
    assert before["enabled"] is True and before["running"] is False
    assert before["reason"] == ""
    assert before["directory"] == str(history)
    assert before["interval_seconds"] == 0.2
    assert before["flush_interval_seconds"] == 0.25
    for field in HISTORY_STATUS_FIELDS:
        assert field in before, field
    assert not history.exists()
    assert not (set(live_thread_names()) & set(HISTORY_THREADS))

    try:
        app.start()
        names = wait_until(
            lambda: set(HISTORY_THREADS) <= live_thread_names(), timeout=8,
            message="history-recorder/history-writer 启动",
        )
        assert names is True
        # 不新增 EventBus topic：记录器只订阅既有 topic。
        assert set(app.event_bus.topics) == REQUIRED_TOPICS

        running = app.history_status()
        assert running["enabled"] is True and running["running"] is True
        assert isinstance(running.get("session_id"), str) and running["session_id"]
        for field in HISTORY_STATUS_FIELDS:
            assert field in running, field
        # authoritative_state 暴露 JSON 安全的 history_status。
        raw_state = app.authoritative_state()
        assert raw_state["history_status"]["running"] is True
        json.dumps(raw_state["history_status"])

        publish_runtime_events(app)
        committed = wait_for_first_commit(app)
        assert committed["last_commit_utc"], committed
        assert committed["consecutive_failures"] == 0 and committed["last_error"] == ""
        assert committed["lost_records"] == 0
        commit_time = committed["last_commit_utc"]

        # /api/state 加性 history 字段（不改变既有字段）；运行中 running=true。
        dto = build_state_dto(app)
        assert STATE_TOP_KEYS <= set(dto)
        assert dto["history"]["enabled"] is True and dto["history"]["running"] is True
        assert dto["history"]["directory"] == str(history)
        for field in HISTORY_STATUS_FIELDS:
            assert field in dto["history"], field
        json.dumps(dto)
        with TestClient(create_web_app(app)) as client:
            response = client.get("/api/state")
            assert response.status_code == 200, response.text
            state = response.json()
            assert STATE_TOP_KEYS <= set(state)
            assert state["ok"] is True
            assert state["history"]["enabled"] is True
            assert state["history"]["running"] is True
            assert state["history"]["directory"] == str(history)
            assert state["history"]["last_commit_utc"] == commit_time
            assert state["device"]["state"] == "stopped"  # 记录不启动采集/设备
            assert state["restore"]["phase"] in {"idle", "applying_measurements", "applying_feedback", "applied", "failed"}
        # 记录库已在运行中提交（浏览器/查看器关闭不影响记录）。
        assert history.is_dir()
        db_file = history_db_path(history)
        assert db_file.is_file(), sorted(p.name for p in history.iterdir())
    finally:
        app.stop()
    wait_history_threads_exit()
    assert not (set(live_thread_names()) & set(HISTORY_THREADS))

    final = app.history_status()
    assert final["enabled"] is True and final["running"] is False
    assert final["reason"] == "" and final["last_error"] == ""
    assert final["records_written"] >= committed["records_written"]
    assert final["last_commit_utc"] is not None
    json.dumps(final)

    # 幂等 stop：再次调用不抛、不改变状态/线程。
    app.stop()
    assert app.history_status()["running"] is False
    assert not (set(live_thread_names()) & set(HISTORY_THREADS))

    # 退出后经真实只读查询/独立查看器读取真实 recorder 写出的数据。
    reader = HistoryReader(history)
    now = time.time()
    from_raw, to_raw = now - 3600, now + 3600
    from datetime import datetime, timezone

    def iso(epoch):
        return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(
            timespec="milliseconds",
        ).replace("+00:00", "Z")

    series = reader.series(from_raw, to_raw, ["sig"], 50)
    worker_events = [e for e in series["device_events"] if e["state"] == "healthy"]
    assert worker_events, series["device_events"]
    healthy = next(e for e in worker_events if e["generation"] == 5)
    assert healthy["source"] == "art" and healthy["requires_attention"] is False
    assert len(series["feedback"]) >= 1
    feedback = next(f for f in series["feedback"] if f["worker_id"] == "w0")
    assert feedback["measurement_key"] == "sig" and feedback["status"] == "running"
    assert feedback["preset_value"] == 2.5
    assert feedback["valid_to_utc"] is not None  # 退出封存/范围裁剪后非空
    assert feedback["valid_from_utc"] <= feedback["valid_to_utc"]

    static = make_static(tmp_path, "viewer-dist")
    with TestClient(create_history_app(history, static_dir=static)) as client:
        meta = client.get("/api/history/meta").json()
        assert meta["ok"] is True and meta["months"], meta
        assert meta["latest_committed_utc"] == final["last_commit_utc"]
        assert meta["directory"] == str(history)
        response = client.get("/api/history/series", params={
            "from": iso(from_raw), "to": iso(to_raw), "tags": "sig",
        })
        assert response.status_code == 200, response.text
        via_api = response.json()
        assert any(e["generation"] == 5 for e in via_api["device_events"])
        via_feedback = next(f for f in via_api["feedback"] if f["worker_id"] == "w0")
        assert via_feedback["preset_value"] == 2.5
        csv_response = client.get("/api/history/export.csv", params={
            "from": iso(from_raw), "to": iso(to_raw), "tags": "sig",
        })
        assert csv_response.status_code == 200
        assert csv_response.headers["content-type"] == "text/csv; charset=utf-8"
        assert len(csv_response.text.splitlines()) == 1  # 仅表头：本场景无统计点


# ═══════════════════════════════════════════════════════════════════════
# 1b. 记录器时钟注入：提交时间与归属月来自注入墙钟，不依赖真实时间
# ═══════════════════════════════════════════════════════════════════════


class _FakeClock:
    """受控单调 + 墙钟；只由测试推进。"""

    def __init__(self, start_wall):
        self._lock = threading.Lock()
        self._mono = 1000.0
        self._wall = float(start_wall)

    def mono(self):
        with self._lock:
            return self._mono

    def wall(self):
        with self._lock:
            return self._wall

    def advance(self, seconds):
        with self._lock:
            self._mono += float(seconds)
            self._wall += float(seconds)


def test_application_injected_history_clock_drives_commit_without_real_waiting(tmp_path):
    """注入时钟：5 秒区间/1 秒刷盘由受控时钟推进触发，提交落在注入墙钟的月份与时刻。

    真实时钟下本场景不可能在断言时限内成立（interval 5s、flush 1s，且墙钟远早于当前）。
    """
    start_wall = 1_700_000_000.0  # 2023-11-14T22:13:20Z
    clock = _FakeClock(start_wall)
    history = tmp_path / "history"
    app = make_app(
        tmp_path,
        history_config=history_config_dict(
            history, interval_seconds=5.0, flush_interval_seconds=1.0,
        ),
        history_clock=clock.mono, history_wall_clock=clock.wall,
        history_poll_interval_s=0.005,
    )
    try:
        app.start()
        wait_until(
            lambda: set(HISTORY_THREADS) <= live_thread_names(), timeout=8,
            message="history-recorder/history-writer 启动",
        )
        publish_runtime_events(app)
        # 只推进注入时钟：不睡满 5 秒区间，也不等真实 1 秒刷盘周期。
        clock.advance(1.0)
        committed = wait_for_first_commit(app, timeout=5.0)
        stamp = committed["last_commit_utc"]
        assert stamp.startswith("2023-11-14T22:13:2"), stamp
        assert (history / "history-202311.db").is_file()
        assert not (history / time.strftime(
            "history-%Y%m.db", time.gmtime(time.time()),
        )).exists()
    finally:
        app.stop()
    wait_history_threads_exit(timeout=8.0)


def test_application_history_clock_requires_matching_wall_clock(tmp_path):
    """只注入单调时钟：构造期拒绝，不构造记录器（避免两个时钟来源相减出错误 UTC）。"""
    history = tmp_path / "history"
    with pytest.raises(ValueError, match="history_wall_clock"):
        make_app(
            tmp_path, history_config=history_config_dict(history),
            history_clock=lambda: 1000.0,
        )
    assert not history.exists()
    assert not (set(live_thread_names()) & set(HISTORY_THREADS))


# ═══════════════════════════════════════════════════════════════════════
# 2. history_config 变体：HistoryConfig 对象 / 完整文档 / 关闭 / 默认 / 非法
# ═══════════════════════════════════════════════════════════════════════


def test_application_accepts_history_config_object_and_full_document(tmp_path):
    # HistoryConfig 对象（目录规范化）。
    history_a = tmp_path / "history-a"
    config = HistoryConfig(
        enabled=True, directory=str(history_a),
        interval_seconds=0.2, flush_interval_seconds=0.25,
    )
    app = make_app(tmp_path, history_config=config)
    try:
        assert app.history_status()["directory"] == str(history_a)
        app.start()
        wait_until(lambda: app.history_status()["running"] is True)
        assert set(HISTORY_THREADS) <= live_thread_names()
    finally:
        app.stop()
    wait_history_threads_exit()
    assert app.history_status()["running"] is False
    # 启用配置启动时创建历史目录（空目录不伪造数据文件）。
    assert history_a.is_dir()
    assert not (set(live_thread_names()) & set(HISTORY_THREADS))

    # 完整配置文档映射（含 history 段）。
    history_b = tmp_path / "history-b"
    app_b = make_app(tmp_path, history_config={
        "history": history_config_dict(history_b),
        "measurements": [],
        "feedback_workers": [],
    })
    try:
        assert app_b.history_status()["directory"] == str(history_b)
        app_b.start()
        wait_until(lambda: app_b.history_status()["running"] is True)
        assert set(HISTORY_THREADS) <= live_thread_names()
    finally:
        app_b.stop()
    wait_history_threads_exit()
    assert history_b.is_dir()
    assert not (set(live_thread_names()) & set(HISTORY_THREADS))


def test_application_disabled_none_and_invalid_history_config(tmp_path, monkeypatch):
    default_dir = tmp_path / "home-history" / "history"
    monkeypatch.setattr(
        "scope.history.config.default_history_directory", lambda: default_dir,
    )

    # 未传 history_config：默认禁用、不读取/创建用户历史目录、不构造记录器。
    app_none = make_app(tmp_path)
    try:
        status = app_none.history_status()
        assert status["enabled"] is False and status["running"] is False
        assert status["reason"] in {"not_configured", "disabled"}
        assert status["reason"] == "not_configured"
        assert status["directory"] == ""
        for field in HISTORY_STATUS_FIELDS:
            assert field in status, field
        app_none.start()
        assert app_none.authoritative_state()["history_status"]["enabled"] is False
        assert not (set(live_thread_names()) & set(HISTORY_THREADS))
        assert app_none.authoritative_state()["device_status"].state == "stopped"
        # /api/state 对默认禁用同样返回完整 history 形状。
        dto = build_state_dto(app_none)
        assert dto["history"]["enabled"] is False
        assert dto["history"]["reason"] == "not_configured"
        for field in HISTORY_STATUS_FIELDS:
            assert field in dto["history"], field
    finally:
        app_none.stop()
    assert not default_dir.exists()

    # 显式 disabled：不构造记录器、不建目录；状态保留目录/周期配置。
    history_disabled = tmp_path / "disabled-history"
    app_disabled = make_app(tmp_path, history_config={
        "enabled": False, "directory": str(history_disabled),
        "interval_seconds": 1.5, "flush_interval_seconds": 20,
    })
    try:
        status = app_disabled.history_status()
        assert status["enabled"] is False and status["running"] is False
        assert status["reason"] == "disabled"
        assert status["directory"] == str(history_disabled)
        assert status["interval_seconds"] == 1.5
        assert status["flush_interval_seconds"] == 20.0
        app_disabled.start()
        assert not (set(live_thread_names()) & set(HISTORY_THREADS))
        assert build_state_dto(app_disabled)["history"]["reason"] == "disabled"
    finally:
        app_disabled.stop()
    assert not history_disabled.exists()
    wait_history_threads_exit()

    # 非法配置：应用不抛出、服务可启动；reason=config_error，不建目录/线程。
    history_invalid = tmp_path / "invalid-history"
    app_invalid = make_app(tmp_path, history_config={
        "enabled": "yes", "directory": str(history_invalid),
    })
    try:
        status = app_invalid.history_status()
        assert status["enabled"] is False and status["running"] is False
        assert status["reason"] == "config_error"
        assert status["last_error"]
        app_invalid.start()
        assert app_invalid.running is True
        assert not (set(live_thread_names()) & set(HISTORY_THREADS))
        assert build_state_dto(app_invalid)["history"]["reason"] == "config_error"
    finally:
        app_invalid.stop()
    assert not history_invalid.exists()

    # main 读取配置失败时的禁用原因：config_error + 原始错误信息可见。
    app_error = make_app(
        tmp_path, history_config=None, history_config_error="history config broken",
    )
    try:
        status = app_error.history_status()
        assert status["enabled"] is False and status["reason"] == "config_error"
        assert status["last_error"] == "history config broken"
        app_error.start()
        assert app_error.running is True
        assert not (set(live_thread_names()) & set(HISTORY_THREADS))
    finally:
        app_error.stop()
    wait_history_threads_exit()


# ═══════════════════════════════════════════════════════════════════════
# 3. --mock：即使配置开启也零写入、不构造记录器、reason=mock
# ═══════════════════════════════════════════════════════════════════════


def test_mock_mode_never_creates_history_or_recorder(tmp_path, monkeypatch):
    from scope import web as web_module

    monkeypatch.setattr(web_module, "DEFAULT_STATIC_DIR", make_static(tmp_path, "live-mock-dist"))
    history = tmp_path / "mock-history"
    app = make_app(
        tmp_path, mock=True,
        history_config=history_config_dict(history, interval_seconds=0.1, flush_interval_seconds=0.1),
    )
    try:
        before = app.history_status()
        assert before["enabled"] is False and before["running"] is False
        assert before["reason"] == "mock"
        assert before["directory"] == ""
        app.start()
        # 运行中发布模拟来源/设备/测量/反馈事件：接收方不得建库或记录。
        app.event_bus.publish(
            "device.status",
            DeviceStatus(generation=1, source="sim", state="simulating", message=""),
        )
        app.event_bus.publish("measurement.status", MeasurementStatus(revision=1, tag_versions={}))
        app.event_bus.publish("feedback.status", feedback_snapshot())
        time.sleep(0.5)
        assert not history.exists(), "模拟模式不得创建历史目录/库"
        assert not (set(live_thread_names()) & set(HISTORY_THREADS))
        status = app.history_status()
        assert status["enabled"] is False and status["running"] is False
        assert status["reason"] == "mock"
        assert app.authoritative_state()["history_status"]["reason"] == "mock"
        dto = build_state_dto(app)
        assert dto["history"]["enabled"] is False
        assert dto["history"]["reason"] == "mock"
        for field in HISTORY_STATUS_FIELDS:
            assert field in dto["history"], field
        with TestClient(create_web_app(app)) as client:
            state = client.get("/api/state").json()
            assert state["mock"] is True
            assert state["history"]["enabled"] is False
            assert state["history"]["reason"] == "mock"
    finally:
        app.stop()
    wait_history_threads_exit()
    assert not history.exists()

    # 即使 history 配置本身非法，mock 仍明确为 mock（不因历史配置阻塞模拟服务）。
    app_bad = make_app(tmp_path, mock=True, history_config={"enabled": "not-bool"})
    try:
        app_bad.start()
        assert app_bad.running is True
        assert app_bad.history_status()["reason"] == "mock"
        assert not (set(live_thread_names()) & set(HISTORY_THREADS))
    finally:
        app_bad.stop()
    wait_history_threads_exit()


# ═══════════════════════════════════════════════════════════════════════
# 4. 正式入口 scope.main：读取一次配置、默认开启、mock 零写入、配置失败不阻塞
# ═══════════════════════════════════════════════════════════════════════


def _patch_main_environment(monkeypatch, tmp_path, document):
    """隔离用户配置目录/静态资源，并捕获真实 ScopeApplication 与 uvicorn.run。"""
    from scope import main as main_module
    from scope.config.settings import ConfigManager
    from scope import web as web_module

    home = tmp_path / "home"
    config_dir = home / ".digital_scope"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.json").write_text(
        json.dumps(document, ensure_ascii=False) + "\n", encoding="utf-8",
    )
    monkeypatch.setattr(ConfigManager, "_default_dir", config_dir)
    static = make_static(tmp_path, "main-dist")
    monkeypatch.setattr(web_module, "DEFAULT_STATIC_DIR", static)

    created = []
    real_cls = main_module.ScopeApplication

    class CapturingApplication(real_cls):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(main_module, "ScopeApplication", CapturingApplication)

    observed = {}
    scenario = {}

    def fake_run(web_app, **kwargs):
        app = created[0]
        observed["running"] = app.running
        observed["custom_driver"] = kwargs.get("host"), kwargs.get("port")
        scenario["body"](app, observed)

    monkeypatch.setattr("uvicorn.run", fake_run)
    return home, config_dir, created, observed, scenario


def test_main_default_enabled_records_to_configured_temporary_directory(tmp_path, monkeypatch):
    history = tmp_path / "main-history"
    document = {
        "history": history_config_dict(history),
        "measurements": [],
        "feedback_workers": [],
    }
    home, config_dir, created, observed, scenario = _patch_main_environment(
        monkeypatch, tmp_path, document,
    )

    def body(app, observed):
        assert app.running is True
        published = app.history_status()
        assert published["enabled"] is True and published["running"] is True
        assert published["directory"] == str(history)
        assert set(HISTORY_THREADS) <= live_thread_names()
        state = build_state_dto(app)
        assert state["history"]["enabled"] is True and state["history"]["running"] is True
        assert state["history"]["directory"] == str(history)
        publish_runtime_events(app)
        committed = wait_for_first_commit(app)
        observed["commit"] = committed
        observed["session_id"] = committed.get("session_id")

    scenario["body"] = body
    from scope import main as main_module

    code = main_module.main(["--no-rpyc", "--port", "0"])
    assert code == 0
    wait_history_threads_exit()
    assert len(created) == 1
    app = created[0]
    assert observed["running"] is True
    assert app.running is False
    final = app.history_status()
    assert final["enabled"] is True and final["running"] is False
    assert final["last_error"] == ""
    assert final["records_written"] >= 1
    assert final["last_commit_utc"] == observed["commit"]["last_commit_utc"]
    assert not (set(live_thread_names()) & set(HISTORY_THREADS))
    # 已写入配置的临时历史目录，未触碰隔离用户目录下的缺省 history。
    assert history.is_dir()
    assert (history_db_path(history)).is_file()
    assert not (config_dir / "history").exists()
    assert sorted(p.name for p in config_dir.iterdir()) == ["config.json"]
    # 真实写出的数据可经独立查看器读取。
    now = time.time()
    from datetime import datetime, timezone

    def iso(epoch):
        return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat(
            timespec="milliseconds",
        ).replace("+00:00", "Z")

    with TestClient(create_history_app(history, static_dir=make_static(tmp_path, "v-dist"))) as client:
        meta = client.get("/api/history/meta").json()
        assert meta["months"], meta
        assert meta["latest_committed_utc"] == final["last_commit_utc"]
        series = client.get("/api/history/series", params={
            "from": iso(now - 3600), "to": iso(now + 3600), "tags": "sig",
        }).json()
        assert any(e["generation"] == 5 for e in series["device_events"])
        assert any(f["worker_id"] == "w0" for f in series["feedback"])


def test_main_mock_ignores_enabled_history_config_and_writes_nothing(tmp_path, monkeypatch):
    history = tmp_path / "main-mock-history"
    document = {
        "history": history_config_dict(history),
        "measurements": [],
        "feedback_workers": [],
    }
    home, config_dir, created, observed, scenario = _patch_main_environment(
        monkeypatch, tmp_path, document,
    )

    def body(app, observed):
        assert app.running is True
        assert app.mock is True
        status = app.history_status()
        assert status["enabled"] is False and status["running"] is False
        assert status["reason"] == "mock"
        assert not (set(HISTORY_THREADS) & live_thread_names())
        app.event_bus.publish(
            "device.status",
            DeviceStatus(generation=1, source="sim", state="simulating", message=""),
        )
        app.event_bus.publish("measurement.status", MeasurementStatus(revision=1, tag_versions={}))
        app.event_bus.publish("feedback.status", feedback_snapshot())
        time.sleep(0.5)
        observed["history"] = app.history_status()
        observed["state"] = build_state_dto(app)["history"]

    scenario["body"] = body
    from scope import main as main_module

    code = main_module.main(["--mock", "--no-rpyc", "--port", "0"])
    assert code == 0
    wait_history_threads_exit()
    assert len(created) == 1
    assert observed["running"] is True
    assert observed["history"]["reason"] == "mock"
    assert observed["history"]["enabled"] is False
    assert observed["state"]["reason"] == "mock"
    assert not history.exists(), "--mock 不得创建历史目录/库"
    assert not (config_dir / "history").exists()
    assert not (set(live_thread_names()) & set(HISTORY_THREADS))


def test_main_history_disabled_config_and_invalid_config_do_not_block_service(tmp_path, monkeypatch):
    # 1) enabled=false：服务正常运行；历史目录不创建；state.history reason=disabled。
    history_disabled = tmp_path / "main-disabled-history"
    document = {
        "history": {"enabled": False, "directory": str(history_disabled)},
        "measurements": [],
        "feedback_workers": [],
    }
    home, config_dir, created, observed, scenario = _patch_main_environment(
        monkeypatch, tmp_path, document,
    )

    def body_disabled(app, observed):
        assert app.running is True
        status = app.history_status()
        assert status["enabled"] is False and status["running"] is False
        assert status["reason"] == "disabled"
        assert status["directory"] == str(history_disabled)
        assert not (set(HISTORY_THREADS) & live_thread_names())
        observed["state"] = build_state_dto(app)["history"]

    scenario["body"] = body_disabled
    from scope import main as main_module

    assert main_module.main(["--no-rpyc", "--port", "0"]) == 0
    wait_history_threads_exit()
    assert observed["state"]["reason"] == "disabled"
    assert not history_disabled.exists()

    # 2) 非法 history 配置：不阻塞服务；历史禁用 reason=config_error；既有启动恢复按原规则
    #    报告 config_invalid；不建目录/记录线程。
    history_bad = tmp_path / "main-bad-history"
    document_bad = {
        "history": {"enabled": True, "directory": str(history_bad), "interval_seconds": 0},
        "measurements": [],
        "feedback_workers": [],
    }
    home2, config_dir2, created2, observed2, scenario2 = _patch_main_environment(
        monkeypatch, tmp_path / "bad", document_bad,
    )

    def body_bad(app, observed):
        assert app.running is True
        status = app.history_status()
        assert status["enabled"] is False and status["running"] is False
        assert status["reason"] == "config_error"
        assert status["last_error"], "配置读取失败原因应可见"
        assert not (set(HISTORY_THREADS) & live_thread_names())
        state = build_state_dto(app)
        assert state["history"]["reason"] == "config_error"
        # 既有启动恢复仍按原规则报告失败（异步），不因历史原因被吞掉/阻塞。
        def restore_terminal():
            status = app.authoritative_state()["restore_status"]
            return status if status.get("phase") in {"failed", "cancelled"} else None

        restore = wait_until(restore_terminal, timeout=8, message="启动恢复 config_invalid 终态")
        assert restore["outcome"] == "config_invalid"
        observed["state"] = state["history"]
        observed["restore"] = restore

    scenario2["body"] = body_bad
    assert main_module.main(["--no-rpyc", "--port", "0"]) == 0
    wait_history_threads_exit()
    assert observed2["state"]["reason"] == "config_error"
    assert observed2["restore"]["outcome"] == "config_invalid"
    assert not history_bad.exists()
    assert not (config_dir2 / "history").exists()


# ═══════════════════════════════════════════════════════════════════════
# 5. build_state_dto 加性兼容：fake/旧 app 缺少 history 不破坏状态
# ═══════════════════════════════════════════════════════════════════════


def test_build_state_dto_history_is_additive_and_tolerates_missing_or_malformed_status():
    class FakeApp:
        instance_id = "fake-instance"
        mock = False
        running = False

        def authoritative_state(self):
            return {"instance_id": self.instance_id, "mock": False, "running": False}

    dto = build_state_dto(FakeApp())
    # 既有字段保持存在；history 为加性字段。
    assert {"ok", "instance_id", "mock", "running", "device", "measurement",
            "latest_fitted", "feedback", "restore"} <= set(dto)
    history = dto["history"]
    assert history["enabled"] is False and history["running"] is False
    assert history["reason"] == "not_configured"
    assert history["directory"] == ""
    assert history["interval_seconds"] == 5.0
    assert history["flush_interval_seconds"] == 600.0
    assert history["last_commit_utc"] is None and history["last_error"] == ""
    assert history["records_written"] == 0 and history["batches_written"] == 0
    for field in HISTORY_STATUS_FIELDS:
        assert field in history, field
    json.dumps(dto)

    class SparseApp:
        def __init__(self, status):
            self.status = status

        def authoritative_state(self):
            return {"history_status": self.status}

    # 缺字段/类型错误/非有限数：回退默认值，不抛且 JSON 安全。
    sparse = build_state_dto(SparseApp({
        "enabled": True, "running": True, "directory": 123,
        "interval_seconds": float("nan"), "flush_interval_seconds": "fast",
        "reason": None, "records_written": "many", "last_commit_utc": 42,
        "session_id": "abc", "active_tags": ["a"],
    }))["history"]
    assert sparse["enabled"] is True and sparse["running"] is True
    assert sparse["reason"] == "not_configured"
    assert sparse["directory"] == ""
    assert sparse["interval_seconds"] == 5.0 and sparse["flush_interval_seconds"] == 600.0
    assert sparse["records_written"] == 0
    assert sparse["last_commit_utc"] is None
    # 加性诊断字段透传。
    assert sparse["session_id"] == "abc" and sparse["active_tags"] == ["a"]
    json.dumps(sparse)

    # 非映射 history_status 也安全回退。
    fallback = build_state_dto(SparseApp("broken"))["history"]
    assert fallback["enabled"] is False and fallback["reason"] == "not_configured"
