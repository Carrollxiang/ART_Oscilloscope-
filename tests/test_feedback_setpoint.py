"""设定值更新、命令回执和并发发布的无硬件回归。"""

import asyncio
import dataclasses
from concurrent.futures import ThreadPoolExecutor

import pytest

from scope.io.feedback_command import FeedbackCommand
from scope.io.feedback_command_worker import FeedbackCommandWorker
from scope.io.feedback_control import FeedbackControl
from scope.io.feedback_manager import FeedbackManager
from scope.io.feedback_worker import DACTarget, FeedbackConfig, FeedbackWorker
from scope.model.enums import SlotStatus
from scope.runtime import DropStrategy, EventBus, PidConfig


def command_stack(capacity=32):
    bus = EventBus()
    bus.register_topic("feedback.worker.command", maxsize=capacity, on_drop=DropStrategy.BLOCK)
    bus.register_topic("feedback.status", maxsize=2)
    manager = FeedbackManager(bus)
    consumer = FeedbackCommandWorker(bus, manager)
    return bus, manager, consumer, FeedbackControl(bus)


@pytest.mark.parametrize("status", list(SlotStatus))
async def test_setpoint_preserves_state_and_other_config(status):
    config = PidConfig(preset_value=0.8, kp=0.2, ki=0.1, kd=0.02, trend_window=4)
    worker = FeedbackWorker(FeedbackConfig("w1", "m1", config))
    worker._pid.step(0.7)
    worker._trend_errors.append(0.1)
    worker._last_value = 0.7
    worker._stop_reason = "existing pause reason"
    worker._status = status
    sender = worker._sender = object()
    result = worker.set_setpoint(5.0)
    assert result["previous_value"] == 0.8
    assert result["changed"] is True
    assert worker.status is status
    assert worker.stop_reason == "existing pause reason"
    assert worker._sender is sender
    assert worker._pid.errors_count == 0
    assert not worker._trend_errors
    assert worker.last_error == pytest.approx(4.3)
    assert dataclasses.asdict(worker.pid_config) == {
        **dataclasses.asdict(config), "preset_value": 5.0,
    }


def test_same_value_preserves_guard_and_history():
    worker = FeedbackWorker(FeedbackConfig("w1", "m1", PidConfig(preset_value=1)))
    worker._pid.step(0.9)
    worker._trend_errors.append(0.1)
    controller = worker._pid
    assert worker.set_setpoint(1)["changed"] is False
    assert worker.pid_config.max_error_ratio == 0.3
    assert worker.pid_revision == 0
    assert worker._pid is controller
    assert controller.errors_count == 1
    assert list(worker._trend_errors) == [0.1]
    revision = worker.pid_revision
    assert worker.set_setpoint(1)["changed"] is False
    assert worker.pid_revision == revision
    assert worker._pid.errors_count == 1


@pytest.mark.parametrize("value", [True, False, None, "1", float("nan"),
                                        float("inf"), float("-inf"), 10**400])
def test_invalid_setpoint_leaves_config_untouched(value):
    worker = FeedbackWorker(FeedbackConfig("w1", "m1", PidConfig(preset_value=1)))
    with pytest.raises(ValueError):
        worker.set_setpoint(value)
    assert worker.pid_config.preset_value == 1
    assert worker.pid_config.max_error_ratio == 0.3
    assert worker.pid_revision == 0


async def test_old_send_cannot_repopulate_new_target_history():
    worker = FeedbackWorker(FeedbackConfig("w1", "m1", PidConfig(preset_value=1)))
    await worker.start()
    entered, release = asyncio.Event(), asyncio.Event()

    class Sender:
        async def adjust_delta(self, delta):
            entered.set()
            await release.wait()
            return True

    worker._target = DACTarget("127.0.0.1")
    sender = worker._sender = Sender()
    old_send = asyncio.create_task(worker.process(0.9))
    await entered.wait()
    worker.set_setpoint(10)
    release.set()
    await old_send
    assert not worker._trend_errors
    assert worker._pid.errors_count == 0
    assert worker._sender is sender
    assert worker.status is SlotStatus.RUNNING
    # 距离新目标过远的测量仍受原来的误差保护，接近后才恢复计算。
    await worker.process(0.9)
    assert worker.frames_processed == 1
    assert worker.frames_skipped == 1
    assert not worker._trend_errors
    await worker.process(9)
    assert worker.frames_processed == 2
    assert list(worker._trend_errors) == [pytest.approx(1.0)]


async def test_command_receipt_status_and_config_roundtrip():
    bus, manager, consumer, control = command_stack()
    status_queue = bus.subscribe("feedback.status")
    await manager.add_worker(FeedbackConfig("w1", "m1", PidConfig(preset_value=1)))
    await manager.pause_worker("w1")
    command = control.submit("set_setpoint", "w1", setpoint=-2.0)
    assert not command.completion.done()
    await consumer._apply_command(consumer._queue.get_nowait())
    result = command.completion.result()
    assert result["ok"] and result["status"] == "paused"
    assert result["request_id"] == command.request_id
    snapshot = status_queue.snapshot().workers[0]
    assert snapshot.preset_value == -2 and snapshot.max_error_ratio == 0.3
    restored = FeedbackManager()
    await restored.load_config(manager.get_config())
    assert restored.get_config() == manager.get_config()
    assert restored.feedback_worker_snapshot("w1")["preset_value"] == -2
    await restored.stop_all_workers()
    await manager.stop_all_workers()


async def test_failures_and_shutdown_have_receipts():
    _, manager, consumer, control = command_stack(capacity=1)
    first = control.submit("set_setpoint", "missing", setpoint=1)
    full = control.submit("set_setpoint", "w1", setpoint=2)
    assert full.completion.result()["error"] == "queue_full"
    await consumer._apply_command(consumer._queue.get_nowait())
    assert first.completion.result()["error"] == "worker_not_found"
    pending = control.submit("set_setpoint", "w1", setpoint=2)
    control.close()
    assert pending.completion.result()["error"] == "service_stopping"
    await consumer._apply_command(consumer._queue.get_nowait())
    assert manager.get_config() == []
    assert control.submit("pause", "w1").completion.result()["error"] == "service_stopping"


async def test_concurrent_sources_share_publish_order():
    _, manager, consumer, control = command_stack(capacity=128)
    await manager.add_worker(FeedbackConfig("w1", "m1", PidConfig(preset_value=1)))
    with ThreadPoolExecutor(max_workers=8) as executor:
        commands = list(executor.map(
            lambda value: control.submit("set_setpoint", "w1", setpoint=value), range(100),
        ))
    applied_ids = []
    while command := consumer._queue.get_nowait():
        applied_ids.append(command.change_id)
        await consumer._apply_command(command)
    assert applied_ids == sorted(applied_ids)
    assert len(set(applied_ids)) == 100
    assert all(c.completion.result()["ok"] for c in commands)
    assert consumer.metrics["commands_skipped"] == 0
    await manager.stop_all_workers()


async def test_stale_editor_cannot_overwrite_remote_target():
    _, manager, consumer, control = command_stack()
    original = PidConfig(preset_value=1)
    await manager.add_worker(FeedbackConfig("w1", "m1", original))
    command = control.submit("set_setpoint", "w1", setpoint=3)
    await consumer._apply_command(consumer._queue.get_nowait())
    edit = control.submit("update_pid", "w1", pid_config=original, expected_pid_revision=0)
    await consumer._apply_command(consumer._queue.get_nowait())
    assert command.completion.result()["ok"]
    assert not edit.completion.result()["ok"]
    assert manager.feedback_worker_snapshot("w1")["preset_value"] == 3
    await manager.stop_all_workers()


async def test_skipped_and_failed_commands_complete_receipt():
    _, _, consumer, _ = command_stack()
    from concurrent.futures import Future
    consumer._last_change_id = 10
    old = FeedbackCommand("pause", "w1", 1, completion=Future())
    await consumer._apply_command(old)
    assert old.completion.result()["error"] == "stale_command"
    bad = FeedbackCommand("set_setpoint", "missing", 11, completion=Future(), setpoint=1)
    await consumer._apply_command(bad)
    assert bad.completion.result()["error"] == "worker_not_found"


async def test_execution_failure_completes_receipt(monkeypatch):
    _, manager, consumer, control = command_stack()

    async def fail(*args):
        raise RuntimeError("injected runtime failure")

    monkeypatch.setattr(manager, "set_worker_setpoint", fail)
    command = control.submit("set_setpoint", "w1", setpoint=2)
    await consumer._apply_command(consumer._queue.get_nowait())
    assert command.completion.result()["error"] == "execution_failed"
