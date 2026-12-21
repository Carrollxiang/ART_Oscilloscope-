"""真实 EventBus 与异步调度，假 sender 通过事件精确控制慢调用。"""

import asyncio
import threading
from unittest.mock import AsyncMock

import pytest

from scope.io.feedback_manager import FeedbackManager
from scope.io.feedback_worker import DACTarget, FeedbackConfig, FeedbackWorker
from scope.model.enums import SlotStatus
from scope.runtime import DeviceStatus, EventBus, FittedSnapshot, PidConfig


def config(name, port=9000, **pid):
    return FeedbackConfig(
        name, name, PidConfig(preset_value=1, kp=1, output_limit=10, max_error_ratio=0, **pid),
        DACTarget("127.0.0.1", port),
    )


async def until(condition, timeout=2):
    async def watch():
        while not condition():
            await asyncio.sleep(0.002)
    await asyncio.wait_for(watch(), timeout)


class Sender:
    def __init__(self):
        self.release = asyncio.Event()
        self.entered = asyncio.Event()
        self.sent = []
        self.closed = False
        self.busy = False
        self.overlap = False

    async def adjust_delta(self, delta):
        if self.busy or self.closed:
            self.overlap = True
        self.busy = True
        self.sent.append(delta)
        self.entered.set()
        try:
            await self.release.wait()
        finally:
            self.busy = False
        return True

    async def close(self):
        assert not self.busy
        self.closed = True


@pytest.fixture
async def stack(monkeypatch):
    bus = EventBus()
    bus.register_topic("device.status", maxsize=1)
    bus.register_topic("frame.fitted", maxsize=2)
    bus.register_topic("feedback.status", maxsize=2)
    manager = FeedbackManager(bus)
    bus.publish("device.status", DeviceStatus(1, "art", "healthy", "ready"))
    senders = {}

    def create(worker):
        sender = senders[worker.worker_id] = Sender()
        if worker.worker_id != "slow":
            sender.release.set()
        return sender

    monkeypatch.setattr(FeedbackWorker, "_create_sender", create)

    def publish(*, invalid=None, generation=1, **values):
        bus.publish("frame.fitted", FittedSnapshot(
            event_measurements=values, invalid_reasons=invalid or {},
            source="art", device_generation=generation,
        ))

    await manager.start()
    try:
        yield manager, senders, publish
    finally:
        for sender in senders.values():
            sender.release.set()
        await asyncio.wait_for(manager.stop(), 3)


async def test_slow_target_only_keeps_one_latest_value_other_target_continues(stack):
    manager, senders, publish = stack
    await manager.add_worker(config("slow", trend_window=0))
    await manager.add_worker(config("fast", 9001, trend_window=0))
    slow, fast = senders["slow"], senders["fast"]
    worker = manager._workers["slow"]
    publish(slow=0, fast=0)
    await asyncio.wait_for(slow.entered.wait(), 2)
    task = worker._consumer
    for i in range(1, 11):
        publish(slow=i, fast=i)
        await until(lambda: len(fast.sent) == i + 1)
        assert worker.last_value == i
        assert worker._consumer is task
    assert fast.sent == [1 - x for x in range(11)]
    assert slow.sent == [1]
    assert worker.frames_coalesced == 9
    assert manager.feedback_worker_snapshot("slow")["frames_coalesced"] == 9
    slow.release.set()
    await until(lambda: worker._consumer is None)
    assert slow.sent == [1, -9] and not slow.overlap
    assert worker.frames_processed == 2


async def test_evicted_fault_latched_per_key_during_send_and_no_replay(stack):
    manager, senders, publish = stack
    await manager.add_worker(config("slow"))
    await manager.add_worker(config("fast", 9001))
    slow, fast = senders["slow"], senders["fast"]
    worker = manager._workers["slow"]
    publish(slow=0.1, fast=0.1)
    await asyncio.wait_for(slow.entered.wait(), 2)
    publish(slow=0.3)
    await until(lambda: worker._pending == 0.3)

    # 独立发布线程在一次事件循环迭代内淹没共享队列。
    def burst():
        publish(invalid={"slow": "分母为零", "none": "无订阅"})
        for i in range(100):
            publish(slow=i, fast=i)

    publisher = threading.Thread(target=burst)
    publisher.start()
    publisher.join(timeout=1)
    assert not publisher.is_alive()
    assert manager._queue.stats.total_drops >= 99
    assert not worker._can_write()  # asyncio 尚未恢复，executor 已能发现保护事件
    await until(lambda: worker.last_value == 99 and manager._workers["fast"].last_value == 99
                and fast.sent[-1] == -10)  # 限幅后
    assert worker.status == SlotStatus.PAUSED and "分母为零" in worker.stop_reason
    assert worker._pending is None
    assert manager._workers["fast"].status == SlotStatus.RUNNING
    slow.release.set()
    await until(lambda: not worker._processing)
    assert not worker._trend_errors and not worker._first_send_logged
    assert slow.sent == [0.9]
    await manager.resume_worker("slow")
    publish(slow=0.5)
    await until(lambda: len(slow.sent) == 2)
    assert slow.sent == [0.9, 0.5]


async def test_multiple_dropped_invalid_tags_and_shared_measurement(stack):
    manager, _, publish = stack
    for name in ("a", "b", "c"):
        await manager.add_worker(FeedbackConfig(name, name, PidConfig(1)))
    await manager.add_worker(FeedbackConfig("duplicate", "a", PidConfig(1)))
    publish(invalid={"a": "first"})
    publish(invalid={"b": "second"})
    publish(invalid={"a": "last"})
    publish(a=1, b=1, c=1)
    publish(a=2, b=2, c=1)
    await until(lambda: manager._workers["c"].frames_processed > 0)
    for name in ("a", "duplicate", "b"):
        worker = manager._workers[name]
        assert worker.status == SlotStatus.PAUSED
        assert ("second" if name == "b" else "last") in worker.stop_reason
        assert worker.frames_processed == 0
    assert manager._workers["c"].status == SlotStatus.RUNNING


async def test_same_device_serializes_and_waiter_reads_latest_before_pid(stack):
    manager, senders, publish = stack
    await manager.add_worker(config("slow"))
    await manager.add_worker(config("same"))
    publish(slow=0.5)
    slow, same = senders["slow"], senders["same"]
    await asyncio.wait_for(slow.entered.wait(), 2)
    publish(same=0.2)
    await until(lambda: manager._workers["same"].last_value == 0.2)
    publish(same=0.8)
    await until(lambda: manager._workers["same"].last_value == 0.8)
    assert not same.sent
    assert manager._workers["same"].frames_processed == 0
    slow.release.set()
    await until(lambda: same.sent)
    assert same.sent == [pytest.approx(0.2)]


async def test_pause_resume_drops_pending_and_late_completion(stack):
    manager, senders, publish = stack
    await manager.add_worker(config("slow"))
    slow = senders["slow"]
    worker = manager._workers["slow"]
    publish(slow=0.2)
    await asyncio.wait_for(slow.entered.wait(), 2)
    publish(slow=0.4)
    await until(lambda: worker.last_value == 0.4)
    await manager.pause_worker("slow")
    await manager.resume_worker("slow")
    assert not worker._can_write()
    slow.release.set()
    await until(lambda: not worker._processing)
    assert not worker._trend_errors and slow.sent == [0.8]
    publish(slow=0.9)
    await until(lambda: len(slow.sent) == 2)
    assert list(worker._trend_errors) == [pytest.approx(0.1)]


async def test_trend_uses_sent_sample_and_status_refreshes_without_next_frame(stack):
    manager, senders, publish = stack
    status = manager._event_bus.subscribe("feedback.status")
    await manager.add_worker(config("slow", trend_window=2))
    slow = senders["slow"]
    worker = manager._workers["slow"]
    publish(slow=0.9)
    await asyncio.wait_for(slow.entered.wait(), 2)
    publish(slow=0.3)
    await until(lambda: worker.last_value == 0.3)
    slow.release.set()
    await until(lambda: status.snapshot().workers[0].status == "paused")
    assert "趋势" in worker.stop_reason
    assert len(slow.sent) == 2


@pytest.mark.parametrize("operation", ["remove", "reload", "stop", "retarget"])
async def test_cleanup_waits_for_inflight_discards_pending_and_releases_sender(stack, operation):
    manager, senders, publish = stack
    await manager.add_worker(config("slow"))
    slow = senders["slow"]
    worker = manager._workers["slow"]
    publish(slow=0.2)
    await asyncio.wait_for(slow.entered.wait(), 2)
    publish(slow=0.3)
    await until(lambda: worker._pending is not None)
    operations = {
        "remove": lambda: manager.remove_worker("slow"),
        "reload": lambda: manager.load_config(manager.get_config()),
        "stop": manager.stop,
        "retarget": lambda: manager.update_worker_target("slow", DACTarget("127.0.0.1", 9002)),
    }
    task = asyncio.create_task(operations[operation]())
    await until(lambda: worker.status == SlotStatus.IDLE)
    assert not slow.closed and slow.busy
    if operation != "stop":
        await asyncio.wait_for(task, 2)  # 旧发送没有结束时，命令消费者也能继续
    slow.release.set()
    await asyncio.wait_for(task, 2)
    await until(lambda: slow.closed)
    assert slow.closed and not slow.overlap and slow.sent == [0.8]
    assert worker._consumer is None and worker._pending is None
    if operation in ("reload", "retarget"):
        assert manager._workers["slow"].status == SlotStatus.PAUSED
    elif operation == "stop":
        for topic in ("device.status", "frame.fitted"):
            assert not manager._event_bus.metrics()[topic]


async def test_healthy_after_recovery_still_requires_resume_without_frames(stack):
    manager, senders, publish = stack
    await manager.add_worker(config("fast"))
    worker = manager._workers["fast"]
    manager._event_bus.publish("device.status", DeviceStatus(2, "art", "stopped", "device lost"))
    manager._event_bus.publish("device.status", DeviceStatus(3, "art", "healthy", "recovered"))
    await until(lambda: worker.status == SlotStatus.PAUSED)
    publish(generation=3, fast=0.2)
    await until(lambda: worker.last_value == 0.2)
    assert not senders["fast"].sent
    await manager.resume_worker("fast")
    publish(generation=3, fast=0.4)
    await until(lambda: senders["fast"].sent)
    assert senders["fast"].sent == [0.6]


async def test_error_isolated_to_one_worker_and_recovery_requires_resume(stack, monkeypatch):
    manager, senders, publish = stack
    await manager.add_worker(config("fast"))
    await manager.add_worker(config("faulty", 9003))
    faulty = manager._workers["faulty"]
    monkeypatch.setattr(faulty, "_process_value", AsyncMock(side_effect=RuntimeError("test")))
    publish(faulty=0.1, fast=0.5)
    await until(lambda: faulty.status == SlotStatus.PAUSED)
    publish(fast=0.4)
    await until(lambda: len(senders["fast"].sent) == 2)
    assert manager._workers["fast"].status == SlotStatus.RUNNING


async def test_ten_channels_remain_independent_with_one_slow_and_one_invalid(stack):
    manager, senders, publish = stack
    names = ["slow"] + [f"worker{i}" for i in range(1, 10)]
    for i, name in enumerate(names):
        await manager.add_worker(config(name, 9900 + i, trend_window=0))
    publish(**dict.fromkeys(names, 0.1))
    await until(lambda: all(s.entered.is_set() for s in senders.values()))
    publish(invalid={"worker2": "bad"})
    await until(lambda: manager._workers["worker2"].status == SlotStatus.PAUSED)
    for i in range(1, 6):
        publish(**dict.fromkeys(names, i))
        await until(lambda: all(len(senders[n].sent) == i + 1 for n in names
                                if n not in ("slow", "worker2")))
    assert len(senders["slow"].sent) == len(senders["worker2"].sent) == 1
    assert manager.get_active_count() == (9, 10)


async def test_resume_cannot_clear_unhandled_fault_or_replay_stale_device_fault(stack):
    manager, senders, publish = stack
    await manager.add_worker(config("fast"))
    worker = manager._workers["fast"]
    publish(invalid={"fast": "invalid"})
    with pytest.raises(ValueError, match="无效测量"):
        await manager.resume_worker("fast")
    assert worker.status == SlotStatus.PAUSED
    await manager.resume_worker("fast")
    publish(invalid={"fast": "stale"}, generation=42)
    publish(fast=0.1)
    publish(fast=0.2)
    await until(lambda: senders["fast"].sent)
    assert worker.status == SlotStatus.RUNNING


async def test_slow_removal_does_not_hold_up_unrelated_pause_command(stack):
    from scope.io.feedback_command_worker import FeedbackCommandWorker
    from scope.io.feedback_control import FeedbackControl
    from scope.runtime import DropStrategy

    manager, senders, publish = stack
    bus = manager._event_bus
    bus.register_topic("feedback.worker.command", maxsize=10, on_drop=DropStrategy.BLOCK)
    commands = FeedbackCommandWorker(bus, manager)
    control = FeedbackControl(bus)
    await manager.add_worker(config("slow"))
    await manager.add_worker(config("fast", 9002))
    publish(slow=0.4)
    await asyncio.wait_for(senders["slow"].entered.wait(), 2)
    task = asyncio.create_task(commands.run())
    try:
        remove = control.submit("remove", "slow")
        pause = control.submit("pause", "fast")
        await until(lambda: pause.completion.done())
        assert remove.completion.result()["ok"] and pause.completion.result()["ok"]
        assert manager._workers["fast"].status == SlotStatus.PAUSED
        assert senders["slow"].busy
    finally:
        commands.stop()
        control.close()
        await task
