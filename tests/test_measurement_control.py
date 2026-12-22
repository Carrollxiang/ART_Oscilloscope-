"""真实 EventBus 与处理器上的测量命令、饱和、退出和版本边界。"""

import asyncio
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from scope.model import RawFrame
from scope.runtime import (
    DropStrategy, EventBus, MeasurementConfigWorker, MeasurementControl, MeasurementProcessor,
    MeasurementSpec, MeasurementSpecsChanged,
)


def stack(size=2, policy=DropStrategy.DROP_OLDEST, results=64):
    bus = EventBus()
    bus.register_topic("frame.raw")
    bus.register_topic("frame.fitted")
    bus.register_topic("measurement.specs.changed", size, policy)
    bus.register_topic("measurement.remove", size, policy)
    bus.register_topic("measurement.result", results)
    bus.register_topic("measurement.status", 1)
    processor = MeasurementProcessor(bus)
    worker = MeasurementConfigWorker(bus, processor)
    return SimpleNamespace(
        bus=bus, processor=processor, worker=worker, control=worker.control,
        results=bus.subscribe("measurement.result"), status=bus.subscribe("measurement.status"),
        fitted=bus.subscribe("frame.fitted"),
    )


def outcome(cmd):
    return cmd.completion.result(timeout=0.5).outcome


def test_overflow_both_queues_finishes_every_request_and_converges():
    s = stack()
    tags = [MeasurementSpec(f"m{i}") for i in range(12)]
    requests = [s.control.submit(tags)]
    while tags:
        removed = tags.pop()
        requests.append(s.control.submit(tags, removed_tag=removed.tag))
        requests.append(s.control.submit(list(reversed(tags))))
    assert len(requests[0].specs) == 12  # 后续修改不影响已投递快照
    assert [c.change_id for c in requests] == list(range(1, 26))
    assert s.worker.metrics["queue_size"] == 4
    s.worker._consume()
    assert s.processor._specs == []
    final = requests[-1].completion.result()
    assert final.ok and final.status is s.status.snapshot() and not final.status.tag_versions
    assert Counter(map(outcome, requests)) == {"superseded": 21, "applied": 4}
    assert s.worker.metrics["outcomes"] == {"superseded": 21, "applied": 4}
    assert Counter(r.request_id for r in s.results.dequeue_all()) == Counter(c.request_id for c in requests)
    assert requests[-2].completion.result().removed_tag == "m0"


@pytest.mark.parametrize("policy", [DropStrategy.BLOCK, DropStrategy.DROP_NEWEST])
@pytest.mark.parametrize("remove", [True, False])
def test_command_rejection_cannot_be_hidden_by_listener(policy, remove):
    s = stack(size=1, policy=policy)
    tag = "m" if remove else ""
    first = s.control.submit([], removed_tag=tag)
    observer = s.bus.subscribe(first.topic)
    second = s.control.submit([MeasurementSpec("pending")], removed_tag=tag)
    assert observer.get_nowait() is second
    assert outcome(second) == "queue_full" and not second.completion.result().ok
    s.worker._consume()
    assert outcome(first) == "applied" and not s.processor._specs
    assert len(s.results.dequeue_all()) == 2


def test_reentrant_eviction_callback_observes_replacement_without_queue_lock():
    s = stack(size=1)
    first = s.control.submit([MeasurementSpec("a")])
    seen = []
    first.completion.add_done_callback(lambda _: seen.append(s.bus.metrics()[first.topic][0].qsize))
    second = s.control.submit([])
    assert seen == [1] and outcome(first) == "superseded"
    s.worker._consume()
    assert outcome(second) == "applied"


def test_repeated_delivery_stale_command_and_malformed_payload_cannot_roll_back():
    s = stack(size=8)
    current = s.control.submit([MeasurementSpec("ok")])
    s.bus.publish(current.topic, current)
    s.worker._consume()
    stale = MeasurementSpecsChanged((), current.change_id, removed_tag="ok")
    wrong_topic = MeasurementSpecsChanged((), 2)
    s.bus.publish(stale.topic, stale)
    s.bus.publish("measurement.remove", wrong_topic)
    s.bus.publish("measurement.remove", "legacy")
    s.worker._consume()
    assert outcome(stale) == "stale" and outcome(wrong_topic) == "invalid"
    assert s.status.snapshot().revision == 1
    assert s.processor._specs == [MeasurementSpec("ok")]
    assert s.worker.metrics["changes_applied"] == 1
    assert s.worker.metrics["changes_skipped"] == 3  # 重复、过期与无回执格式各一次
    assert list(s.status.snapshot().tag_versions) == ["ok"]
    assert Counter(r.outcome for r in s.results.dequeue_all()) == {"applied": 1, "stale": 1, "invalid": 1}
    new = s.control.submit([], removed_tag="ok")
    s.worker._consume()
    assert outcome(new) == "applied"
    # 相等序号与严格更旧序号都要拒绝；只测相等会漏掉 == 替代 <= 的回归。
    older = MeasurementSpecsChanged((), current.change_id)
    s.bus.publish(older.topic, older)
    s.worker._consume()
    assert outcome(older) == "stale"
    assert s.status.snapshot().revision == 2 and not s.processor._specs


@pytest.mark.parametrize("invalid", [
    [MeasurementSpec("a"), MeasurementSpec("a")],
    [MeasurementSpec(" ")],
    [MeasurementSpec("a", feature="Vrms")],
    [MeasurementSpec("a", start_ms=float("nan"))],
    [MeasurementSpec("a", channel=1.5)],
    ["wrong payload"],
])
def test_invalid_snapshot_preserves_active_version_and_worker_can_continue(invalid):
    s = stack()
    good = s.control.submit([MeasurementSpec("safe")])
    bad = s.control.submit(invalid)
    s.worker._consume()
    assert outcome(bad) == "invalid" and not bad.completion.result().ok
    assert good.completion.result().status is s.status.snapshot()
    assert s.processor._specs == [MeasurementSpec("safe")]
    next_change = s.control.submit([])
    s.worker._consume()
    assert outcome(next_change) == "applied"


def test_inconsistent_remove_or_draft_markers_rejected():
    s = stack()
    spec = MeasurementSpec("x")
    bad_remove = s.control.submit([spec], removed_tag="x")
    bad_skip = s.control.submit([spec], skipped_tags=["x"])
    s.worker._consume()
    assert outcome(bad_remove) == outcome(bad_skip) == "invalid"
    assert s.status.snapshot() is None


@pytest.mark.parametrize("markers", [
    {"skipped_tags": [None]}, {"skipped_tags": [" "]}, {"removed_tag": 1},
])
def test_bad_removal_or_draft_marker_is_a_rejection_not_a_commit(markers):
    s = stack()
    change = s.control.submit([], **markers)
    s.worker._consume()
    assert outcome(change) == "invalid" and s.status.snapshot() is None


def test_failure_does_not_kill_worker_and_result_queue_loss_does_not_lose_completion(monkeypatch):
    s = stack(results=1)
    original = s.processor.set_specs
    monkeypatch.setattr(s.processor, "set_specs", Mock(side_effect=RuntimeError("boom")))
    failed = s.control.submit([MeasurementSpec("a")])
    s.worker._consume()
    monkeypatch.setattr(s.processor, "set_specs", original)
    applied = s.control.submit([], skipped_tags=["draft"])
    s.worker._consume()
    assert s.results.dequeue_all() == [applied.completion.result()]
    assert outcome(failed) == "failed"
    assert applied.completion.result().skipped_tags == ("draft",)
    assert applied.completion.result().status.revision == 1


def test_no_consumer_early_shutdown_and_repeat_stop_complete_every_request_once():
    s = stack()
    first = s.control.submit([])
    second = s.control.submit([], removed_tag="m")
    s.worker.stop()
    s.worker.stop()
    third = s.control.submit([])
    assert [outcome(req) for req in (first, second, third)] == ["shutdown"] * 3
    assert len(s.results.dequeue_all()) == 3 and not s.worker.metrics["queue_size"]
    assert not s.bus.metrics()["measurement.remove"]
    assert not s.bus.metrics()["measurement.specs.changed"]
    assert outcome(MeasurementControl(s.bus).submit([])) == "unavailable"


async def test_worker_cancellation_drains_both_topics():
    s = stack()
    task = asyncio.create_task(s.worker.run())
    await asyncio.sleep(0)
    queued = [s.control.submit([]), s.control.submit([], removed_tag="m")]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(outcome(c) == "shutdown" for c in queued)
    assert outcome(s.control.submit([])) == "shutdown"


def test_concurrent_producers_share_one_sequence_and_shutdown_loses_no_receipts():
    s = stack(size=4, results=128)
    start = threading.Barrier(5)

    def publish(i):
        start.wait(timeout=2)
        return [s.control.submit([MeasurementSpec(f"m{i}")], removed_tag="old" if i % 2 else "")
                for _ in range(30)]

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(publish, i) for i in range(4)]
        start.wait(timeout=2)
        s.worker.stop()
        commands = [c for f in futures for c in f.result(timeout=2)]
    assert sorted(c.change_id for c in commands) == list(range(1, 121))
    assert all(outcome(c) in ("superseded", "shutdown") for c in commands)
    assert len({r.request_id for r in s.results.dequeue_all()}) == len(commands)


def test_versions_follow_scalar_dependencies_and_readded_same_tag():
    s = stack()
    a, b = MeasurementSpec("a"), MeasurementSpec("b")
    ratio = MeasurementSpec("r", feature="Ratio", numerator_tag="a", denominator_tag="b")
    first = s.processor.set_specs([a, b, ratio])
    again = s.processor.set_specs([ratio, a, b])
    assert again.revision == 2 and again.tag_versions == first.tag_versions
    changed = s.processor.set_specs([replace(a, feature="Mean"), b, ratio])
    assert changed.tag_versions == {"a": 3, "r": 3, "b": 1}
    missing = s.processor.set_specs([b, ratio])
    assert missing.tag_versions == {"b": 1, "r": 4}
    restored = s.processor.set_specs([a, b, ratio])
    assert restored.tag_versions == {"a": 5, "b": 1, "r": 5}
    assert s.status.snapshot() is restored
    with pytest.raises(TypeError):
        restored.tag_versions["a"] = 1
    with pytest.raises(FrozenInstanceError):
        a.tag = "b"


def test_in_flight_measurement_is_discarded_after_new_specs_commit(monkeypatch):
    s = stack()
    s.processor.set_specs([MeasurementSpec("a")])
    frame = RawFrame(1, np.array([[0.5, 1.0]]), 30000)
    entered, release = threading.Event(), threading.Event()

    def compute(*args):
        entered.set()
        assert release.wait(2)
        return 2.0

    monkeypatch.setattr(s.processor, "_compute", compute)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(s.processor._process_frame, frame)
        assert entered.wait(1)
        change = s.control.submit([], removed_tag="a")
        s.worker._consume()
        release.set()
        pending.result(timeout=2)
    assert not s.fitted.qsize and s.processor.metrics["obsolete_frames"] == 1
    s.processor._process_frame(frame)
    snapshot = s.fitted.get_nowait()
    assert snapshot.measurement_revision == change.completion.result().status.revision
    assert not snapshot.event_measurements


async def test_cancelling_a_waiter_cannot_cancel_queued_measurement_change():
    s = stack()
    change = s.control.submit([MeasurementSpec("a")])
    waiter = asyncio.wrap_future(change.completion)
    waiter.cancel()
    await asyncio.sleep(0)
    assert not change.completion.cancelled()
    s.worker._consume()
    assert outcome(change) == "applied"
    assert s.results.dequeue_all() == [change.completion.result()]


@pytest.mark.parametrize("removed_tag", ["", "removed"])
def test_observer_alone_is_not_a_measurement_consumer(removed_tag):
    s = stack()
    s.worker.stop()
    control = MeasurementControl(s.bus)
    topic = "measurement.remove" if removed_tag else "measurement.specs.changed"
    observer = s.bus.subscribe(topic)
    command = control.submit([], removed_tag=removed_tag)
    assert outcome(command) == "unavailable"
    assert s.results.get_nowait() is command.completion.result()
    assert not observer.qsize


def test_state_snapshot_never_pairs_old_revision_with_new_definition():
    """并发 set_specs 时，一次 snapshot 必须对应同一个 revision 的完整定义。"""
    s = stack(results=1)
    processor = s.processor
    alpha = MeasurementSpec("alpha", channel=0, start_ms=0.0, end_ms=10.0, feature="Mean")
    beta = MeasurementSpec("beta", channel=1, start_ms=20.0, end_ms=30.0, feature="Mean")
    total = 1500
    start = threading.Barrier(2)
    torn = []

    def write_definitions():
        start.wait(timeout=2)
        for index in range(total):
            processor.set_specs([alpha if index % 2 == 0 else beta])
            # 让读者在连续提交之间实际取得旧/新版本中间的状态。
            time.sleep(0)

    writer = threading.Thread(target=write_definitions, daemon=True)
    writer.start()
    start.wait(timeout=2)
    checked = 0
    while writer.is_alive():
        status, specs = processor.state_snapshot()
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

    status, specs = processor.state_snapshot()
    assert status.revision == total
    assert specs == (beta,)
    assert dict(status.tag_versions) == {"beta": total}
    assert checked > 0
    assert not torn, f"版本与定义不匹配: {torn[:3]}"
