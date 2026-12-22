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
