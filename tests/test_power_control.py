import asyncio
from unittest.mock import AsyncMock

import pytest

from scope.io.feedback_worker import Ad9910Target
from scope.io.power_control import PowerFeedbackManager, PowerIntent
from scope.runtime import EventBus
from scope.runtime.fitted_snapshot import FittedSnapshot


async def make_manager():
    bus = EventBus()
    for topic in ("frame.fitted", "feedback.status", "power.status"):
        bus.register_topic(topic)
    sender = AsyncMock()
    sender.set_frequency.return_value = True
    sender.set_amplitude.return_value = True
    sender.adjust_delta.return_value = True
    now = [0.0]
    manager = PowerFeedbackManager(bus, Ad9910Target("127.0.0.1", 1), sender,
                                   clock=lambda: now[0])
    await manager.initialize()
    return manager, sender, now


async def test_old_frames_cannot_satisfy_new_intent_and_stale_data_faults():
    manager, sender, now = await make_manager()
    try:
        await manager.accept(PowerIntent(80e6, 2, ramp_s=0), 10)
        for seq in (9, 10):
            await manager._dispatch_snapshot(FittedSnapshot(seq, {"power_mw": 2}))
        assert manager.measured_mw is None
        assert sender.adjust_delta.await_count == 0
        now[0] = 1.1
        await manager.watchdog()
        assert manager.state == "fault"
        assert "未更新" in manager.reason
    finally:
        await manager.stop()


async def test_new_target_after_long_hold_allows_fresh_sample_before_watchdog_fault():
    manager, sender, now = await make_manager()
    try:
        await manager.accept(PowerIntent(80e6, 1, ramp_s=0), 0)
        await manager._dispatch_snapshot(FittedSnapshot(1, {"power_mw": 1}))
        await manager.hold()
        now[0] = 100
        await manager.accept(PowerIntent(80e6, 2, ramp_s=0), 1)
        await manager.watchdog()
        assert manager.state == "adjusting"
        now[0] = 100.5
        await manager._dispatch_snapshot(FittedSnapshot(2, {"power_mw": 1.5}))
        now[0] = 101.4
        await manager.watchdog()
        assert manager.state != "fault"
        now[0] = 101.6
        await manager.watchdog()
        assert manager.state == "fault"
    finally:
        await manager.stop()


@pytest.mark.parametrize("value", [None, float("nan"), float("inf")])
async def test_invalid_measurement_pauses_without_actuator_write(value):
    manager, sender, now = await make_manager()
    try:
        await manager.accept(PowerIntent(80e6, 2), 0)
        await manager._dispatch_snapshot(FittedSnapshot(1, {"power_mw": value}))
        assert manager.state == "fault"
        sender.adjust_delta.assert_not_awaited()
    finally:
        await manager.stop()


async def test_ramp_and_continuous_stability_window():
    manager, sender, now = await make_manager()
    try:
        await manager.accept(PowerIntent(80e6, 4, ramp_s=2, settle_s=0.4), 0)
        now[0] = 1
        await manager._dispatch_snapshot(FittedSnapshot(1, {"power_mw": 2}))
        assert manager.setpoint_mw == 2
        assert manager.state == "adjusting"
        now[0] = 2
        await manager._dispatch_snapshot(FittedSnapshot(2, {"power_mw": 4}))
        now[0] = 2.3
        await manager._dispatch_snapshot(FittedSnapshot(3, {"power_mw": 3.8}))
        now[0] = 2.5
        await manager._dispatch_snapshot(FittedSnapshot(4, {"power_mw": 4}))
        assert manager.state == "adjusting"
        now[0] = 2.91
        await manager._dispatch_snapshot(FittedSnapshot(5, {"power_mw": 4}))
        assert manager.state == "stable"
    finally:
        await manager.stop()


async def test_new_command_waits_for_inflight_pid_send():
    manager, sender, now = await make_manager()
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_send(value):
        entered.set()
        await release.wait()
        return True

    try:
        await manager.accept(PowerIntent(80e6, 2, ramp_s=0), 0)
        sender.adjust_delta.side_effect = slow_send
        frame = asyncio.create_task(manager._dispatch_snapshot(FittedSnapshot(1, {"power_mw": 0})))
        await entered.wait()
        hold = asyncio.create_task(manager.hold())
        await asyncio.sleep(0)
        assert not hold.done()
        release.set()
        await frame
        await hold
        count = sender.adjust_delta.await_count
        await manager._dispatch_snapshot(FittedSnapshot(2, {"power_mw": 0}))
        assert sender.adjust_delta.await_count == count
        assert manager.state == "hold"
    finally:
        release.set()
        await manager.stop()


async def test_failed_frequency_ack_and_failed_adjustment_enter_fault():
    manager, sender, now = await make_manager()
    try:
        sender.set_frequency.return_value = False
        await manager.accept(PowerIntent(80e6, 2), 0)
        assert manager.state == "fault"
        sender.set_frequency.return_value = True
        sender.adjust_delta.return_value = False
        await manager.accept(PowerIntent(80e6, 2, ramp_s=0), 0)
        await manager._dispatch_snapshot(FittedSnapshot(1, {"power_mw": 0}))
        assert manager.state == "fault"
    finally:
        await manager.stop()


async def test_restart_after_off_ramps_from_measurement_and_zero_is_written_once():
    manager, sender, now = await make_manager()
    try:
        manager.setpoint_mw = 4
        await manager.hold(off=True)
        await manager._dispatch_snapshot(FittedSnapshot(1, {"power_mw": 0}))
        await manager.accept(PowerIntent(80e6, 1, ramp_s=2), 1)
        now[0] = 1
        await manager._dispatch_snapshot(FittedSnapshot(2, {"power_mw": 0.2}))
        assert manager.setpoint_mw == 0.5
        await manager.accept(PowerIntent(80e6, 0, ramp_s=0), 2)
        before = sender.set_amplitude.await_count
        for seq in range(3, 7):
            now[0] += 0.2
            await manager._dispatch_snapshot(FittedSnapshot(seq, {"power_mw": 0}))
        assert sender.set_amplitude.await_count == before+1
        assert manager.state == "stable"
    finally:
        await manager.stop()


async def test_sample_hold_requires_fresh_stable_generation_and_ignores_dark_signal():
    manager, sender, now = await make_manager()
    try:
        await manager.accept(PowerIntent(80e6, 1, ramp_s=0, settle_s=0.1), 0)
        generation = manager.generation
        with pytest.raises(ValueError, match="尚未稳定"):
            await manager.begin_scan(generation, "freeze")
        await manager._dispatch_snapshot(FittedSnapshot(1, {"power_mw": 1}))
        now[0] = 0.11
        await manager._dispatch_snapshot(FittedSnapshot(2, {"power_mw": 1}))
        with pytest.raises(ValueError, match="已变化"):
            await manager.begin_scan(generation-1, "freeze")
        now[0] = 0.5
        with pytest.raises(ValueError, match="尚未稳定"):
            await manager.begin_scan(generation, "freeze")
        await manager._dispatch_snapshot(FittedSnapshot(3, {"power_mw": 1}))
        await manager.begin_scan(generation, "freeze")
        count = sender.adjust_delta.await_count
        await manager.execute_pulse(generation, 0.2)
        sender.run_pulse.assert_awaited_once_with(0.2)
        now[0] = 0.7
        await manager._dispatch_snapshot(FittedSnapshot(4, {"power_mw": 0}))
        assert sender.adjust_delta.await_count == count
        assert manager.state == "hold" and manager.measured_mw == 0
        await manager.end_scan(generation)
        with pytest.raises(ValueError, match="先稳定"):
            await manager.execute_pulse(generation, 0.2)
        await manager.accept(PowerIntent(80e6, 1, ramp_s=0), 4)
        assert sender.set_gate.await_count == 2  # reopen CW for the next point
        await manager._dispatch_snapshot(FittedSnapshot(5, {"power_mw": 0}))
        assert sender.adjust_delta.await_count == count+1
        with pytest.raises(ValueError, match="旧扫描"):
            await manager.end_scan(generation)
        with pytest.raises(ValueError, match="旧扫描"):
            await manager.hold(generation=generation)
        assert manager.state == "adjusting"
    finally:
        await manager.stop()


async def test_sample_hold_still_faults_on_lost_acquisition():
    manager, sender, now = await make_manager()
    try:
        await manager.accept(PowerIntent(80e6, 1, ramp_s=0, settle_s=0.1), 0)
        await manager._dispatch_snapshot(FittedSnapshot(1, {"power_mw": 1}))
        now[0] = 0.11
        await manager._dispatch_snapshot(FittedSnapshot(2, {"power_mw": 1}))
        await manager.begin_scan(manager.generation, "freeze")
        now[0] = 1.2
        await manager.watchdog()
        assert manager.state == "fault"
        with pytest.raises(ValueError):
            await manager.execute_pulse(manager.generation, 0.1)
        sender.run_pulse.assert_not_awaited()
    finally:
        await manager.stop()
