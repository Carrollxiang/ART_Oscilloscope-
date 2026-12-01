from unittest.mock import AsyncMock

import numpy as np
import pytest

from scope.io.feedback_worker import Ad9910Target
from scope.io.power_control import PowerIntent
from scope.io.window_power import WindowPowerManager
from scope.model import RawFrame
from scope.runtime import EventBus
from scope.runtime.fitted_snapshot import FittedSnapshot
from scope.runtime.measurement_processor import MeasurementProcessor
from scope.runtime.measurement_spec import MeasurementSpec


def test_window_authorization_is_independent_of_dark_value_and_monitoring():
    bus = EventBus()
    bus.register_topic("frame.raw")
    bus.register_topic("frame.fitted")
    output = bus.subscribe("frame.fitted")
    processor = MeasurementProcessor(
        bus,
        [
            MeasurementSpec("light", channel=0, start_ms=2, end_ms=4, feature="Mean"),
            MeasurementSpec("dark", channel=0, start_ms=6, end_ms=8, feature="Mean"),
        ],
    )
    data = np.zeros((1, 10))
    data[0, 2:4] = 1.2
    processor._process_frame(RawFrame(1, data, 1000, feedback_windows=[(0, 2, 4)]))
    snap = output.get_nowait()
    assert snap.event_measurements == {"light": 1.2, "dark": 0}
    assert snap.feedback_allowed_tags == frozenset({"light"})
    processor._process_frame(RawFrame(2, data, 1000, feedback_windows=[]))
    assert output.get_nowait().feedback_allowed_tags == frozenset()


async def test_dark_invalid_ratio_holds_without_pausing_then_valid_window_resumes():
    from scope.io.feedback_manager import FeedbackManager
    from scope.io.feedback_worker import FeedbackConfig
    from scope.model.enums import SlotStatus
    from scope.runtime.pid_controller import PidConfig

    manager = FeedbackManager()
    await manager.add_worker(
        FeedbackConfig(
            "ratio", "ratio", PidConfig(preset_value=1, kp=0.1, max_error_ratio=0, trend_window=0)
        )
    )
    worker = manager._workers["ratio"]
    try:
        await manager._dispatch_snapshot(
            FittedSnapshot(
                1,
                {},
                invalid_reasons={"ratio": "dark denominator"},
                feedback_allowed_tags=frozenset(),
            )
        )
        assert worker.status == SlotStatus.RUNNING
        assert not worker.stop_reason
        await manager._dispatch_snapshot(
            FittedSnapshot(2, {"ratio": 0.8}, feedback_allowed_tags=frozenset({"ratio"}))
        )
        assert worker.last_value == 0.8
        await manager._dispatch_snapshot(
            FittedSnapshot(
                3,
                {},
                invalid_reasons={"ratio": "invalid illuminated sample"},
                feedback_allowed_tags=frozenset({"ratio"}),
            )
        )
        assert worker.status == SlotStatus.PAUSED
    finally:
        await manager.stop()


async def test_passive_feedback_uses_only_authorized_windows():
    bus = EventBus()
    for name in ("frame.fitted", "feedback.status", "power.status"):
        bus.register_topic(name)
    sender = AsyncMock()
    sender.adjust_delta.return_value = True
    now = [0.0]
    mgr = WindowPowerManager(
        bus, Ad9910Target("127.0.0.1", 1), sender, clock=lambda: now[0], measurement_key="m18"
    )
    await mgr.initialize()
    try:
        await mgr.accept(PowerIntent(80e6, 1, ramp_s=0, settle_s=0.1), 0)
        assert not mgr.cached_status()["ready"]
        await mgr._dispatch_snapshot(FittedSnapshot(1, {"m18": 1}))
        assert mgr.window_updates == 0
        for seq in range(2, 5):
            now[0] = seq * 0.15
            await mgr._dispatch_snapshot(
                FittedSnapshot(seq, {"m18": 1}, feedback_allowed_tags=frozenset({"m18"}))
            )
        assert mgr.window_updates == 3
        assert mgr.cached_status()["ready"]
        sender.set_gate.assert_not_awaited()
        before = sender.adjust_delta.await_count
        await mgr._dispatch_snapshot(
            FittedSnapshot(5, {"m18": 0}, feedback_allowed_tags=frozenset())
        )
        assert sender.adjust_delta.await_count == before
        await mgr._dispatch_snapshot(
            FittedSnapshot(6, {"m18": 0.8}, feedback_allowed_tags=frozenset({"m18"}))
        )
        assert sender.adjust_delta.await_count == before + 1
        await mgr._dispatch_snapshot(
            FittedSnapshot(6, {"m18": 0.8}, feedback_allowed_tags=frozenset({"m18"}))
        )
        assert sender.adjust_delta.await_count == before + 1
        now[0] = 10
        await mgr.watchdog()  # waiting for another trigger is a hold, not lost acquisition
        assert mgr.state == "adjusting"
        assert not mgr.cached_status()["ready"]
        await mgr._dispatch_snapshot(
            FittedSnapshot(7, {"m18": 0.999}, feedback_allowed_tags=frozenset({"m18"}))
        )
        await mgr._dispatch_snapshot(
            FittedSnapshot(8, {"m18": 0.8}, feedback_allowed_tags=frozenset({"m18"}))
        )
        assert sender.adjust_delta.await_count == before + 2
        await mgr.hold()
        sender.set_gate.assert_not_awaited()
    finally:
        await mgr.stop()


async def test_watchdog_reports_timeout_without_gate_control():
    bus = EventBus()
    for name in ("frame.fitted", "feedback.status", "power.status"):
        bus.register_topic(name)
    sender = AsyncMock()
    sender.set_frequency.return_value = True
    now = [0.0]
    mgr = WindowPowerManager(bus, Ad9910Target("127.0.0.1", 1), sender, clock=lambda: now[0])
    await mgr.initialize()
    try:
        await mgr.accept(PowerIntent(80e6, 1), 0)
        now[0] = 8.1
        await mgr.watchdog()
        await mgr.watchdog()
        state = mgr.cached_status()
        assert state["state"] == "fault" and not state["ready"]
        assert "gate_state" not in state
        assert "稳光超时" in state["reason"]
        sender.set_gate.assert_not_awaited()
        sender.adjust_delta.assert_not_awaited()
    finally:
        await mgr.stop()


def test_original_scopeapp_with_vendor_dds_prepares_once_per_group():
    import time

    from PyQt6.QtWidgets import QApplication

    from scope.main import ScopeApp
    from scope.runtime.rabi_preparation import make_rabi_request
    from scope.simulation.lab import ArtClient
    from scope.simulation.pd_sequence import PdSequence
    from scope.simulation.vendor_dds import VendorDds
    from scope.simulation.window_sequence import VirtualTiming, WindowSequencer

    app = QApplication.instance() or QApplication([])
    vendor = VendorDds()
    scope = ScopeApp(mock=True, simulation_dds_port=vendor.port)
    seq = None
    try:
        scope.start()
        before = vendor.hub.get_state_snapshot()["revision"]
        panel = scope.main_win.measure_panel
        specs = panel.get_measurement_specs()

        def apply_measurement_window(start_ms):
            panel.set_config([
                dict(spec, start_ms=start_ms) if spec["tag"] == "m18" else spec
                for spec in specs
            ])
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                app.processEvents()
                if any(s.tag == "m18" and s.start_ms == start_ms for s in scope._processor.get_specs()):
                    return
                time.sleep(0.01)
            pytest.fail("PD window change was not applied")

        apply_measurement_window(95.0)
        with ArtClient(scope._power_runtime.port) as client:
            with pytest.raises(ValueError, match="没有 4.5"):
                client.command("prepare_rabi", target_rabi_mhz=4.5)
            with pytest.raises(ValueError, match="CH5.*96–103 ms"):
                client.command("set", frequency_hz=80e6, power_mw=0.8)
            with pytest.raises(ValueError, match="CH5.*96–103 ms"):
                client.command("prepare_rabi", target_rabi_mhz=3)
            assert client.status()["state"] == "idle"
        assert vendor.hub.get_state_snapshot()["revision"] == before
        apply_measurement_window(96.0)
        seq = WindowSequencer(scope._power_runtime.port, vendor.port)
        job = make_rabi_request({"rabi_mhz": [3, 5], "pulse_points": 3, "pulse_stop_us": 0.2})
        seq.start_rabi(job)
        deadline = time.monotonic() + 25
        while seq.thread.is_alive() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        state = seq.snapshot()
        assert state["state"] == "completed", state["error"]
        assert len(state["prepared"]) == 2 and len(state["results"]) == 6
        assert all(p["blank_cycles"] >= 3 for p in state["prepared"])
        assert vendor.sample()["pulse_count"] == 6
        assert state["rabi_job"]["policy"] == "windows"
        assert len({r["generation"] for r in state["results"]}) == 2
        assert len({r["feedback_sequence"] for r in state["results"]}) == 6
        assert all(r["policy"] == "windows" for r in state["results"])
        assert all(r["ready_confirmed"] and r["record_id"] for r in state["results"])
        assert all(not r["rabi_verified"] for r in state["results"])
        assert all(set(g) == {"target_rabi_mhz"} for g in state["rabi_job"]["groups"])
        assert scope.feedback_mgr.window_updates == 6 + sum(p["blank_cycles"] for p in state["prepared"])
        assert all(scope.main_win.tabWidget.tabText(i) != "实验反馈" for i in range(scope.main_win.tabWidget.count()))
        assert all(r["frequency_hz"] >= 60e6 for r in state["results"])
        before = vendor.hub.get_state_snapshot()["revision"]
        for _ in range(15):
            app.processEvents()
            time.sleep(0.02)
        assert vendor.hub.get_state_snapshot()["revision"] == before

        with ArtClient(scope._power_runtime.port) as client:
            accepted = client.command("set", frequency_hz=80e6, power_mw=0.8, ramp_s=1)
            assert not accepted["ready"]
            assert "gate_state" not in accepted
            for action in ("window_mode", "blank_cycle", "cycle"):
                with pytest.raises(ValueError, match="未知指令"):
                    client.command(action, generation=accepted["generation"], pulse_us=0.2)
            with VirtualTiming(vendor.port) as timing:
                with pytest.raises(RuntimeError, match="ART 尚未确认"):
                    timing.capture(client, accepted["generation"], 0.2, require_ready=True)
            assert client.status()["state"] == "adjusting"
            assert vendor.sample()["pulse_count"] == 6
            client.command("hold", generation=accepted["generation"])

        pd = PdSequence(scope._power_runtime.port, vendor.port)
        pd.start(targets_v=[0.432, 0.768, 1.2], frequency_mhz=80, points=3, pulse_end_us=0.4)
        deadline = time.monotonic() + 20
        while pd.thread.is_alive() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        pd_state = pd.snapshot()
        assert pd_state["state"] == "completed", pd_state["message"]
        assert len(pd_state["points"]) == 9
        assert [g["target_v"] for g in pd_state["groups"]] == [0.432, 0.768, 1.2]
        assert all(g["blank_cycles"] >= 3 for g in pd_state["groups"])
        assert all(abs(g["target_v"] - g["measured_v"]) <= 0.01 for g in pd_state["groups"])
        assert [r["pulse_us"] for r in pd_state["points"]] == [0, 0.2, 0.4] * 3
        assert vendor.sample()["pulse_count"] == 15
        blank_count = sum(p["blank_cycles"] for p in state["prepared"])
        blank_count += sum(g["blank_cycles"] for g in pd_state["groups"])
        assert scope.feedback_mgr.window_updates == 15 + blank_count
        assert scope.feedback_mgr.cached_status()["state"] == "hold"

        scope.device.stop_acquisition()
        with ArtClient(scope._power_runtime.port) as client:
            accepted = client.command("set", frequency_hz=80e6, power_mw=0.9,
                                      ramp_s=0, settle_s=0.1, timeout_s=0.5)
            with VirtualTiming(vendor.port) as timing:
                with pytest.raises(RuntimeError, match="稳光超时"):
                    timing.capture(client, accepted["generation"])
            fault = client.status()
            assert fault["state"] == "fault" and not fault["ready"]
            assert vendor.sample()["pulse_count"] == 15
    finally:
        if seq:
            seq.close()
        scope.stop()
        if scope.main_win:
            scope.main_win.close()
        vendor.close()
