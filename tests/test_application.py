"""无 Qt 的独立 ScopeApplication：显式 apply 才采集、真实核心闭环、版本与退出。"""

from __future__ import annotations

import math
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scope.application import ScopeApplication
from scope.hardware import DeviceConfig
from scope.hardware.device_settings import default_art_params
from scope.io.feedback_worker import FeedbackWorker
from scope.runtime import MeasurementSpec

ROOT = Path(__file__).resolve().parents[1]


def wait_until(predicate, timeout=5.0, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail(f"等待超时: {message}")


def small_params():
    params = default_art_params()
    params["ai_channels"] = "ai0:1"
    params["trigger_source"] = "ai0"
    return params


def small_config(**overrides):
    values = dict(
        sample_rate=2000,
        channels_enabled=[0, 1],
        vertical_ranges=[5.0, 5.0],
        channel_min_vals=[-10.0, -10.0],
        channel_max_vals=[10.0, 10.0],
        trigger_source=0,
        trigger_level=0.0,
        trigger_slope="rising",
        record_length=200,
        acquisition_mode="continuous",
    )
    values.update(overrides)
    return DeviceConfig(**values)


def runtime_threads():
    return {t.name for t in threading.enumerate() if t.name in {
        "scope-device", "art-acquire", "art-reconnect", "sim-trigger",
        "measurement-processor", "async-worker", "feedback-rpyc",
    }}


@pytest.fixture
def mock_app(tmp_path, monkeypatch):
    """真实模拟器与真实核心；只替换 ART 构造器、sender 工厂并观察模拟器构造。"""
    from scope.hardware import simulator as simulator_module

    real_simulator = simulator_module.SimulatorDevice
    simulator_calls = []

    def make_simulator(*args, **kwargs):
        simulator_calls.append(1)
        return real_simulator(*args, **kwargs)

    art = Mock(side_effect=AssertionError("mock 模式不得构造 ART"))
    sender = Mock(side_effect=AssertionError("第一阶段不得创建真实输出 sender"))
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art)
    monkeypatch.setattr("scope.hardware.device_manager.SimulatorDevice", make_simulator)
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)

    app = ScopeApplication(
        mock=True, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
    )
    raw = app.event_bus.subscribe("frame.raw")
    fitted = app.event_bus.subscribe("frame.fitted")
    app.start()
    try:
        yield SimpleNamespace(
            app=app, raw=raw, fitted=fitted, art=art, sender=sender,
            simulator_calls=simulator_calls,
        )
    finally:
        app.stop()


def test_application_imports_without_qt():
    code = (
        "import sys\n"
        "import scope, scope.application, scope.main, scope.web\n"
        "banned = sorted(m for m in sys.modules if "
        "m.split('.')[0] in {'PyQt6', 'pyqtgraph', 'qasync'} or m == 'scope.ui' or m.startswith('scope.ui.'))\n"
        "try:\n"
        "    import scope.ui\n"
        "except ModuleNotFoundError:\n"
        "    removed = True\n"
        "else:\n"
        "    removed = False\n"
        "print('BANNED=' + repr(banned))\n"
        "print('UI_REMOVED=' + repr(removed))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert "BANNED=[]" in completed.stdout
    assert "UI_REMOVED=True" in completed.stdout


def test_start_leaves_device_stopped_without_auto_apply_output_or_frames(mock_app):
    app = mock_app.app
    state = app.authoritative_state()

    assert app.running is True
    assert state["running"] is True
    assert state["mock"] is True and state["instance_id"] == app.instance_id
    assert state["device_status"].state == "stopped"
    assert state["device_status"].active is None
    assert state["device_status"].config_revision == 0
    assert state["device_status"].output_allowed is False
    assert state["measurement_status"].revision == 0
    assert state["measurement_specs"] == ()
    assert state["latest_fitted"] is None
    assert state["feedback_status"] is None or state["feedback_status"].running_count == 0

    # 启动不等于采集：给模拟器误启动留出足够时间，仍不应出现构造、帧或输出。
    time.sleep(0.3)
    assert mock_app.raw.qsize == 0 and mock_app.fitted.qsize == 0
    assert mock_app.simulator_calls == []
    mock_app.art.assert_not_called()
    mock_app.sender.assert_not_called()
    assert app.authoritative_state()["device_status"].state == "stopped"
    assert set(runtime_threads()) <= {"scope-device", "measurement-processor", "async-worker"}


def test_explicit_mock_apply_runs_real_core_and_measurement_clear_updates_readout(mock_app):
    app = mock_app.app
    params, cfg = small_params(), small_config()
    assert mock_app.simulator_calls == []

    change = app.config_control.submit(params, cfg, action="apply")
    result = change.completion.result(timeout=5)
    assert result.ok and result.outcome == "applied"
    assert result.status.state == "simulating" and result.status.source == "simulator"
    assert result.status.config_revision == 1
    assert not result.status.output_allowed
    assert mock_app.simulator_calls == [1]
    mock_app.art.assert_not_called()
    mock_app.sender.assert_not_called()

    frame = mock_app.raw.get(timeout=5)
    assert frame.source == "simulator" and frame.device_generation == result.status.generation
    assert frame.data.shape == (2, 200) and frame.sample_rate == 2000
    assert frame.sequence_num >= 1

    spec = MeasurementSpec(tag="m", channel=0, feature="Vpp")
    measurement = app.measurement_control.submit([spec], source="web")
    applied = measurement.completion.result(timeout=5)
    assert applied.ok and applied.outcome == "applied"
    assert applied.status.revision == 1 and dict(applied.status.tag_versions) == {"m": 1}

    def has_reading():
        snap = app.authoritative_state()["latest_fitted"]
        value = snap.get("m") if snap is not None and snap.measurement_revision == 1 else None
        return value is not None and math.isfinite(value) and value > 0

    wait_until(has_reading, message="真实 MeasurementProcessor 读数")
    state = app.authoritative_state()
    snap = state["latest_fitted"]
    assert state["measurement_specs"] == (spec,)
    assert state["measurement_status"].revision == 1
    assert snap.source == "simulator" and snap.device_generation == result.status.generation
    assert snap.acquired_at > 0 and snap.pipeline_latency_ms >= 0
    assert state["device_status"].output_allowed is False
    assert state["feedback_status"] is None or state["feedback_status"].running_count == 0
    mock_app.sender.assert_not_called()

    cleared = app.measurement_control.submit([], source="web")
    clear_result = cleared.completion.result(timeout=5)
    assert clear_result.ok and clear_result.outcome == "applied"
    assert clear_result.status.revision == 2 and clear_result.status.tag_versions == {}

    def reading_cleared():
        state = app.authoritative_state()
        snap = state["latest_fitted"]
        return (state["measurement_specs"] == ()
                and snap is not None and snap.measurement_revision == 2
                and snap.event_measurements == {})

    wait_until(reading_cleared, message="空列表清空后的新版本读数")
    state = app.authoritative_state()
    assert state["measurement_status"].revision == 2
    assert state["measurement_status"].tag_versions == {}
    assert state["device_status"].output_allowed is False
    mock_app.art.assert_not_called()
    mock_app.sender.assert_not_called()

    app.stop()
    assert app.running is False
    stopped = app.authoritative_state()
    assert stopped["running"] is False
    assert stopped["device_status"].state == "stopped"
    assert not stopped["device_status"].output_allowed
    wait_until(lambda: not runtime_threads(), message="停止后后台线程退出")

    # 退出后的新命令立即被拒绝，不重新启动设备或线程。
    rejected = app.config_control.submit(params, cfg, action="apply")
    rejected_result = rejected.completion.result(timeout=2)
    assert not rejected_result.ok and rejected_result.outcome == "shutdown"
    rejected_measure = app.measurement_control.submit([spec], source="web")
    rejected_measure_result = rejected_measure.completion.result(timeout=2)
    assert not rejected_measure_result.ok and rejected_measure_result.outcome == "shutdown"
    app.stop()  # 幂等
    assert app.running is False and not runtime_threads()


def test_non_mock_first_apply_uses_only_art_and_never_fabricates_simulator(tmp_path, monkeypatch):
    """非 mock 首次 apply 只走 ART（隔离替身）；失败后保持 ART 来源，不偷偷切模拟器。"""
    art_calls = []
    simulator_calls = []

    class UnavailableArt:
        def __init__(self, **kwargs):
            self.closed = False

        def set_data_callback(self, callback):
            self.callback = callback

        def open(self):
            return False

        def stop_acquisition(self):
            pass

        def close(self):
            self.closed = True

    def art_factory(**kwargs):
        art_calls.append(kwargs)
        return UnavailableArt(**kwargs)

    def simulator_factory():
        simulator_calls.append(1)
        raise AssertionError("非 mock 首次 apply 不得构造模拟器")

    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art_factory)
    monkeypatch.setattr("scope.hardware.device_manager.SimulatorDevice", simulator_factory)
    sender = Mock(side_effect=AssertionError("不得创建真实输出 sender"))
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)

    app = ScopeApplication(
        mock=False, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
    )
    raw = app.event_bus.subscribe("frame.raw")
    try:
        app.start()
        assert art_calls == [] and simulator_calls == []
        assert app.authoritative_state()["device_status"].state == "stopped"

        change = app.config_control.submit(small_params(), small_config(sample_rate=12000), action="apply")
        result = change.completion.result(timeout=5)
        assert not result.ok and result.outcome == "failed"
        assert result.status.source == "art" and result.status.state == "error"
        assert result.status.requires_attention and not result.status.output_allowed
        assert result.status.config_revision == 0 and result.status.active is None
        # 首次失败与一次自动恢复尝试都只使用 ART 工厂；绝不构造模拟器。
        assert len(art_calls) == 2
        assert simulator_calls == []
        assert raw.qsize == 0
        assert app.authoritative_state()["latest_fitted"] is None
        sender.assert_not_called()
    finally:
        app.stop()
    assert not app.running
    assert app.authoritative_state()["device_status"].state == "stopped"
    wait_until(lambda: not runtime_threads(), message="非 mock 失败后退出线程")
    assert simulator_calls == []


def test_authoritative_state_never_returns_torn_measurement_revision_and_specs(tmp_path):
    """真实应用状态投影在并发测量更新中始终配对同一 revision 的定义。"""
    app = ScopeApplication(
        mock=True, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
    )
    app.start()
    alpha = MeasurementSpec(tag="alpha", channel=0, start_ms=0.0, end_ms=10.0, feature="Mean")
    beta = MeasurementSpec(tag="beta", channel=1, start_ms=20.0, end_ms=30.0, feature="Mean")
    total = 1200
    start = threading.Barrier(2)
    torn = []

    def write_definitions():
        start.wait(timeout=2)
        for index in range(total):
            app._processor.set_specs([alpha if index % 2 == 0 else beta])
            time.sleep(0)

    writer = threading.Thread(target=write_definitions, daemon=True)
    try:
        writer.start()
        start.wait(timeout=2)
        checked = 0
        while writer.is_alive():
            state = app.authoritative_state()
            status = state["measurement_status"]
            specs = state["measurement_specs"]
            revision = status.revision
            if revision == 0:
                valid = specs == () and dict(status.tag_versions) == {}
            else:
                expected = alpha if revision % 2 == 1 else beta
                valid = (
                    revision <= total
                    and specs == (expected,)
                    and dict(status.tag_versions) == {expected.tag: revision}
                )
            if not valid:
                torn.append((revision, [spec.tag for spec in specs], dict(status.tag_versions)))
            checked += 1
        writer.join(timeout=2)
        assert not writer.is_alive()
        assert checked > 0
        assert not torn, f"应用状态投影出现版本与定义错配: {torn[:3]}"
        final = app.authoritative_state()
        assert final["measurement_status"].revision == total
        assert final["measurement_specs"] == (beta,)
    finally:
        app.stop()


def test_cli_defaults_accepts_loopback_and_rejects_non_loopback():
    from scope import main as entry

    parser = entry.build_argument_parser()
    defaults = parser.parse_args([])
    assert defaults.mock is False and defaults.no_rpyc is False
    assert defaults.host == "127.0.0.1" and defaults.port == 8000
    assert defaults.rpyc_host == "127.0.0.1" and defaults.rpyc_port == 18864

    chosen = parser.parse_args(["--mock", "--no-rpyc", "--host", "localhost", "--port", "0"])
    assert chosen.mock and chosen.no_rpyc and chosen.host == "127.0.0.1" and chosen.port == 0
    assert parser.parse_args(["--host", "::1"]).host == "::1"

    for argv in (["--host", "0.0.0.0"], ["--host", "192.168.1.20"], ["--port", "70000"]):
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(argv)
        assert exc.value.code == 2

    # 非回环参数在启动任何后台资源前由入口明确拒绝。
    assert entry.main(["--host", "0.0.0.0"]) == 2
    assert not runtime_threads()


@pytest.fixture
def isolated_entry(tmp_path, monkeypatch):
    """隔离普通配置和演示临时目录。任一入口尝试构造硬件或发送器都应失败。"""
    from scope import main as entry
    from scope.config.settings import ConfigManager

    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    monkeypatch.setattr(ConfigManager, "_default_dir", tmp_path / "home")
    monkeypatch.setattr(ConfigManager, "_project_default_path", tmp_path / "default.json")
    monkeypatch.setattr("scope.web.DEFAULT_STATIC_DIR", tmp_path)
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    user = Path(ConfigManager.default_filepath())
    user.parent.mkdir()
    original = b'{"measurements":[{"tag":"original","channel":0}],"feedback_workers":[]}'
    user.write_bytes(original)
    art = Mock(side_effect=AssertionError("模拟入口不得构造 ART"))
    sender = Mock(side_effect=AssertionError("无目标演示不得构造 sender"))
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art)
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)
    yield entry
    art.assert_not_called()
    sender.assert_not_called()
    assert user.read_bytes() == original
    assert not list(tmp_path.glob("scope-demo-30-*"))
    assert not runtime_threads()


def test_cli_mock_demo_runs_all_workers_and_isolates_drafts(isolated_entry, monkeypatch):
    """打开演示即有真实模拟帧和 30 路 PID 进度。网页保存的草稿不能污染普通配置。"""
    from starlette.testclient import TestClient

    def visit_demo(web_app, **kwargs):
        with TestClient(web_app, base_url="http://127.0.0.1") as client:
            def state():
                return client.get("/api/state").json()

            initial = state()
            assert initial["mock"] and initial["device"]["state"] == "simulating"
            assert not initial["device"]["output_allowed"]
            assert initial["restore"]["phase"] == "applied"
            assert initial["history"]["reason"] == "mock"
            assert "feedback-rpyc" not in runtime_threads()
            first = initial["feedback"]
            assert first["running_count"] == first["total_count"] == 30
            counts = {w["worker_id"]: w["frames_processed"] for w in first["workers"]}
            assert set(counts) == {f"w{i}" for i in range(30)}

            def all_progressed():
                workers = state()["feedback"]["workers"]
                return len(workers) == 30 and all(
                    w["frames_processed"] >= counts[w["worker_id"]] + 2 for w in workers
                )

            wait_until(all_progressed, message="全部 30 路反馈从模拟帧连续计算")
            live = state()
            rows = live["feedback"]["workers"]
            assert all(w["status"] == "running" and math.isfinite(w["last_value"]) for w in rows)
            tags = {w["measurement_key"] for w in rows}
            assert len(tags) == 30 and tags == set(live["latest_fitted"]["measurements"])
            assert sum(s["feature"] == "Ratio" for s in live["measurement"]["specs"]) == 2
            edits = client.get("/api/feedback").json()["workers"]
            assert len(edits) == 30 and all(w["target"] is None for w in edits)

            # 保存走与启动恢复共用的临时 SettingsStore，普通用户文件必须保持原样。
            client.get("/")
            draft = client.get("/api/config").json()["config"]
            assert len(draft["feedback_workers"]) == len(draft["measurements"]) == 30
            draft["measurements"][0]["name"] = "仅本次演示"
            saved = client.put("/api/config", json={"config": draft},
                               headers={"X-Scope-Token": client.cookies["scope_session"]})
            assert saved.json()["ok"]
            assert client.get("/api/config").json()["config"]["measurements"][0]["name"] == "仅本次演示"

    serve = Mock(side_effect=visit_demo)
    monkeypatch.setattr("uvicorn.run", serve)
    assert isolated_entry.main(["--mock", "--demo-30", "--port", "0"]) == 0
    serve.assert_called_once()


def test_cli_mock_without_demo_restores_user_config_and_waits_for_apply(isolated_entry, monkeypatch):
    """单独 --mock 仍读用户的测量和显式空反馈列表，绝不因演示自动开始采集。"""
    from starlette.testclient import TestClient

    def visit(web_app, **kwargs):
        with TestClient(web_app, base_url="http://127.0.0.1") as client:
            wait_until(lambda: client.get("/api/state").json()["restore"]["phase"] == "applied")
            state = client.get("/api/state").json()
            assert state["device"]["state"] == "stopped" and state["latest_fitted"] is None
            assert [s["tag"] for s in state["measurement"]["specs"]] == ["original"]
            assert client.get("/api/feedback").json()["workers"] == []

    serve = Mock(side_effect=visit)
    monkeypatch.setattr("uvicorn.run", serve)
    assert isolated_entry.main(["--mock", "--no-rpyc", "--port", "0"]) == 0
    serve.assert_called_once()


def test_demo_requires_mock_and_stops_before_apply_on_failed_restore(isolated_entry, monkeypatch, caplog):
    """缺少 --mock 在解析时拒绝。演示任务批次冲突时不能开始采集或对外提供服务。"""
    from scope.config.settings import SettingsStore

    serve = Mock()
    simulator = Mock(side_effect=AssertionError("恢复失败不得打开模拟器"))
    monkeypatch.setattr("uvicorn.run", serve)
    monkeypatch.setattr("scope.hardware.simulator.SimulatorDevice.open", simulator)
    assert isolated_entry.main(["--demo-30", "--port", "0"]) == 2
    load = SettingsStore.load

    def conflicting_tasks(store):
        data = load(store)
        tasks = data["config"]["feedback_workers"]
        tasks[1]["worker_id"] = tasks[0]["worker_id"]
        return data

    monkeypatch.setattr(SettingsStore, "load", conflicting_tasks)
    assert isolated_entry.main(["--mock", "--demo-30", "--port", "0"]) == 1
    assert "反馈任务编号重复" in caplog.text
    simulator.assert_not_called()
    serve.assert_not_called()


def test_demo_rejected_simulator_apply_does_not_serve(isolated_entry, monkeypatch, caplog):
    """已恢复任务但模拟器启动失败时，以实际 apply 回执为准，退出并清理资源。"""
    serve = Mock()
    start = Mock(side_effect=RuntimeError("模拟器测试故障"))
    monkeypatch.setattr("uvicorn.run", serve)
    monkeypatch.setattr("scope.hardware.simulator.SimulatorDevice.start_acquisition", start)
    assert isolated_entry.main(["--mock", "--demo-30", "--port", "0"]) == 1
    assert "演示模拟采集启动失败" in caplog.text
    start.assert_called_once()
    serve.assert_not_called()


def test_auto_apply_device_on_start_starts_acquisition_from_config(tmp_path):
    """开启 auto_apply_device_on_start 且配置含有效 device 段时，启动即自动 apply 并采数。"""
    import json
    from dataclasses import asdict
    from scope.config.settings import SettingsStore
    from scope.hardware.device import DeviceConfig
    from scope.hardware.device_settings import DeviceSettings, default_art_params

    device = DeviceSettings(
        params={**default_art_params(), "device_name": "AutoDev"},
        config=DeviceConfig(sample_rate=30_000, record_length=3_000),
    )
    user_path = tmp_path / "config.json"
    user_path.write_text(
        json.dumps({
            "device": asdict(device),
            "measurements": [{"tag": "m0", "channel": 0, "start_ms": 0.0, "end_ms": 10.0, "feature": "Mean"}],
            "feedback_workers": [],
        }),
        encoding="utf-8",
    )
    store = SettingsStore(user_path=user_path, project_default_path=tmp_path / "default.json")
    app = ScopeApplication(
        mock=True,
        rpyc_enabled=False,
        settings=store,
        restore_config_on_start=True,
        auto_apply_device_on_start=True,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
    )
    try:
        app.start()
        wait_until(
            lambda: (
                app.authoritative_state()["device_status"].state == "simulating"
                and app.authoritative_state()["latest_fitted"] is not None
                and "m0" in app.authoritative_state()["latest_fitted"].event_measurements
            ),
            timeout=6.0,
            message="启动自动应用设备配置后应进入模拟采集并产出含 m0 的有效帧",
        )
        state = app.authoritative_state()
        assert state["device_status"].active.sample_rate == 30_000
        assert state["device_status"].active.record_length == 3_000
        assert "m0" in state["latest_fitted"].event_measurements
    finally:
        app.stop()
    wait_until(lambda: not runtime_threads(), message="自动采集停止后退出全部运行时线程")


def test_auto_apply_device_skips_invalid_device_and_cli_supports_no_auto_start(tmp_path, caplog):
    """空/缺失 device 段安全跳过不报错；CLI 默认自动采集，--no-auto-start 可显式关闭。"""
    import json
    from scope import main as entry
    from scope.config.settings import SettingsStore

    parser = entry.build_argument_parser()
    assert parser.parse_args([]).no_auto_start is False
    assert parser.parse_args(["--no-auto-start"]).no_auto_start is True

    user_path = tmp_path / "empty_device.json"
    user_path.write_text(
        json.dumps({"device": {"params": {}, "config": {}}, "measurements": [], "feedback_workers": []}),
        encoding="utf-8",
    )
    store = SettingsStore(user_path=user_path, project_default_path=tmp_path / "default.json")
    app = ScopeApplication(
        mock=True,
        rpyc_enabled=False,
        settings=store,
        auto_apply_device_on_start=True,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
    )
    try:
        app.start()
        assert app.authoritative_state()["device_status"].state == "stopped"
        assert "启动自动应用设备配置已跳过" in caplog.text
    finally:
        app.stop()
    wait_until(lambda: not runtime_threads(), message="跳过自动采集后退出全部运行时线程")
