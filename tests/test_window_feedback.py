from dataclasses import replace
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


async def test_blank_cycles_then_window_pid_and_hold_between_triggers():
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
        with pytest.raises(ValueError):
            await mgr.enter_windows(mgr.generation)
        await mgr._dispatch_snapshot(FittedSnapshot(1, {"m18": 1}))
        assert mgr.blank_cycles == 0
        for seq in range(2, 5):
            now[0] = seq * 0.15
            await mgr._dispatch_snapshot(
                FittedSnapshot(seq, {"m18": 1}, feedback_allowed_tags=frozenset({"m18"}))
            )
        assert mgr.blank_cycles == 3
        await mgr.enter_windows(mgr.generation)
        sender.set_gate.assert_awaited_once_with(False)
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
        assert mgr.state == "window_feedback"
        await mgr._dispatch_snapshot(
            FittedSnapshot(7, {"m18": 0.999}, feedback_allowed_tags=frozenset({"m18"}))
        )
        await mgr._dispatch_snapshot(
            FittedSnapshot(8, {"m18": 0.8}, feedback_allowed_tags=frozenset({"m18"}))
        )
        assert sender.adjust_delta.await_count == before + 2
    finally:
        await mgr.stop()


@pytest.mark.parametrize("close_result", [True, False, TimeoutError("gate offline")])
async def test_watchdog_stops_feedback_and_reports_gate_result(close_result):
    bus = EventBus()
    for name in ("frame.fitted", "feedback.status", "power.status"):
        bus.register_topic(name)
    sender = AsyncMock()
    sender.set_frequency.return_value = True
    sender.set_gate.side_effect = [True, close_result]
    now = [0.0]
    mgr = WindowPowerManager(bus, Ad9910Target("127.0.0.1", 1), sender, clock=lambda: now[0])
    await mgr.initialize()
    try:
        await mgr.accept(PowerIntent(80e6, 1), 0)
        now[0] = 8.1
        await mgr.watchdog()
        await mgr.watchdog()
        state = mgr.cached_status()
        closed = close_result is True
        assert state["state"] == "fault" and not state["ready"]
        assert state["gate_state"] == ("closed" if closed else "unknown")
        assert bool(state["gate_error"]) is not closed
        assert "空循环准备超时" in state["reason"]
        assert [call.args for call in sender.set_gate.await_args_list] == [(False,), (False,)]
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
    from scope.simulation.window_sequence import WindowSequencer

    app = QApplication.instance() or QApplication([])
    vendor = VendorDds()
    scope = ScopeApp(mock=True, simulation_dds_port=vendor.port)
    seq = None
    try:
        scope.start()
        before = vendor.hub.get_state_snapshot()["revision"]
        specs = scope._processor.get_specs()
        scope._processor.set_specs([
            replace(s, start_ms=95.0) if s.tag == "m18" else s for s in specs
        ])
        with ArtClient(scope._power_runtime.port) as client:
            with pytest.raises(ValueError, match="没有 4.5"):
                client.command("prepare_rabi", target_rabi_mhz=4.5)
            with pytest.raises(ValueError, match="CH5.*96–103 ms"):
                client.command("set", frequency_hz=80e6, power_mw=0.8)
            with pytest.raises(ValueError, match="CH5.*96–103 ms"):
                client.command("prepare_rabi", target_rabi_mhz=3)
            assert client.status()["state"] == "idle"
        assert vendor.hub.get_state_snapshot()["revision"] == before
        scope._processor.set_specs(specs)
        seq = WindowSequencer(scope._power_runtime.port)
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
        assert scope.feedback_mgr.window_updates == 6
        assert all(r["frequency_hz"] >= 60e6 for r in state["results"])
        before = vendor.hub.get_state_snapshot()["revision"]
        for _ in range(15):
            app.processEvents()
            time.sleep(0.02)
        assert vendor.hub.get_state_snapshot()["revision"] == before

        with ArtClient(scope._power_runtime.port) as client:
            accepted = client.command("set", frequency_hz=80e6, power_mw=0.8, ramp_s=1)
            assert not accepted["ready"]
            assert accepted["gate_state"] == "closed"
            assert accepted["blank_cycles"] == 0
            with pytest.raises(ValueError, match="先执行空循环"):
                client.command("window_mode", generation=accepted["generation"])
            with pytest.raises(ValueError, match="窗口反馈许可"):
                client.command("cycle", generation=accepted["generation"], pulse_us=0.2)
            client.command("hold", generation=accepted["generation"])

        pd = PdSequence(scope._power_runtime.port)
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
        assert scope.feedback_mgr.window_updates == 15
        assert scope.feedback_mgr.cached_status()["gate_state"] == "closed"

        scope.device.stop_acquisition()
        with ArtClient(scope._power_runtime.port) as client:
            accepted = client.command("set", frequency_hz=80e6, power_mw=0.9)
            assert accepted["gate_state"] == "closed"
            with pytest.raises(RuntimeError, match="采集超时"):
                client.command("blank_cycle", generation=accepted["generation"])
            fault = client.status()
            assert fault["state"] == "fault" and not fault["ready"]
            assert "实验窗口反馈失败" in fault["reason"]
            assert fault["gate_state"] == "closed"
            assert not vendor.sample()["gate_open"]
    finally:
        if seq:
            seq.close()
        scope.stop()
        if scope.main_win:
            scope.main_win.close()
        vendor.close()
