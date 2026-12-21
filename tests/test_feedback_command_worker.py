"""
FeedbackCommandWorker 单元测试
"""

import pytest

from scope.io import FeedbackCommand, FeedbackCommandWorker, FeedbackManager
from scope.io.feedback_worker import FeedbackConfig
from scope.runtime import (
    DropStrategy, EventBus, MeasurementProcessor, MeasurementSpec, PidConfig, create_runtime_bus,
)


def make_worker():
    event_bus = EventBus()
    event_bus.register_topic(
        "feedback.worker.command",
        maxsize=32,
        on_drop=DropStrategy.BLOCK,
    )
    manager = FeedbackManager()
    worker = FeedbackCommandWorker(event_bus, manager)
    return worker, manager


@pytest.fixture
def sample_config():
    return FeedbackConfig(
        worker_id="w1",
        measurement_key="m0",
        pid_config=PidConfig(preset_value=1.0, kp=0.1),
    )


async def test_add_pause_resume_remove(sample_config):
    worker, manager = make_worker()

    await worker._apply_command(
        FeedbackCommand(
            action="add",
            worker_id="w1",
            config=sample_config,
            change_id=1,
        )
    )
    assert manager.get_active_count() == (1, 1)

    await worker._apply_command(
        FeedbackCommand(action="pause", worker_id="w1", change_id=2)
    )
    assert manager.get_active_count() == (0, 1)

    await worker._apply_command(
        FeedbackCommand(action="resume", worker_id="w1", change_id=3)
    )
    assert manager.get_active_count() == (1, 1)

    await worker._apply_command(
        FeedbackCommand(action="remove", worker_id="w1", change_id=4)
    )
    assert manager.get_active_count() == (0, 0)
    assert worker.metrics["commands_applied"] == 4


async def test_update_pid(sample_config):
    worker, manager = make_worker()
    await worker._apply_command(
        FeedbackCommand(
            action="add",
            worker_id="w1",
            config=sample_config,
            change_id=1,
        )
    )

    new_pid = PidConfig(preset_value=2.0, kp=0.2)
    await worker._apply_command(
        FeedbackCommand(
            action="update_pid",
            worker_id="w1",
            pid_config=new_pid,
            change_id=2,
        )
    )

    assert manager.list_workers()[0]["preset_value"] == 2.0
    assert manager.list_workers()[0]["kp"] == 0.2


async def test_load_batch_replaces_existing_workers(sample_config):
    worker, manager = make_worker()
    await worker._apply_command(
        FeedbackCommand(
            action="add",
            worker_id="w1",
            config=sample_config,
            change_id=1,
        )
    )
    assert manager.get_active_count() == (1, 1)

    await worker._apply_command(
        FeedbackCommand(
            action="load_batch",
            worker_id="_batch_",
            config_list=[],
            change_id=2,
        )
    )

    assert manager.get_active_count() == (0, 0)


async def test_skip_old_command(sample_config):
    worker, manager = make_worker()
    await worker._apply_command(
        FeedbackCommand(
            action="add",
            worker_id="w1",
            config=sample_config,
            change_id=2,
        )
    )
    await worker._apply_command(
        FeedbackCommand(action="remove", worker_id="w1", change_id=1)
    )

    assert manager.get_active_count() == (1, 1)
    assert worker.metrics["commands_skipped"] == 1


async def test_update_target(sample_config):
    """update_target action changes worker's target device"""
    from scope.io.feedback_worker import Ad9910Target

    worker, manager = make_worker()
    await worker._apply_command(
        FeedbackCommand(
            action="add",
            worker_id="w1",
            config=sample_config,
            change_id=1,
        )
    )

    ad9910 = Ad9910Target(ip="10.0.0.1", port=3251, device_id=0x0D11)
    await worker._apply_command(
        FeedbackCommand(
            action="update_target",
            worker_id="w1",
            config=FeedbackConfig(
                worker_id="w1", measurement_key="m0",
                pid_config=PidConfig(preset_value=1.0),
                target=ad9910,
            ),
            change_id=2,
        )
    )

    assert isinstance(manager.get_worker_target("w1"), Ad9910Target)
    assert manager.get_worker_target("w1").ip == "10.0.0.1"


def test_feedback_receipt_tracks_the_actual_consumer_not_observers():
    bus = EventBus()
    topic = "feedback.worker.command"
    bus.register_topic(topic, maxsize=1, on_drop=DropStrategy.BLOCK)
    processor = FeedbackCommandWorker(bus, FeedbackManager())
    observer = bus.subscribe(topic)
    first = processor.control.submit("load_batch", "file", config_list=[])
    assert observer.get_nowait() is first and not first.completion.cancel()
    second = processor.control.submit("load_batch", "file", config_list=[])
    assert observer.get_nowait() is second
    assert second.completion.result(timeout=0)["error"] == "queue_full"
    assert not first.completion.done()
    processor.stop()
    assert first.completion.result(timeout=0)["error"] == "service_stopping"
    assert not processor.control._pending
    rejected = processor.control.submit("pause", "w1")
    assert rejected.completion.result(timeout=0)["error"] == "service_stopping"


async def test_stale_batch_cannot_replace_workers_after_queued_measurement_change(sample_config):
    bus = create_runtime_bus()
    manager = FeedbackManager(bus)
    processor = MeasurementProcessor(bus)
    worker = FeedbackCommandWorker(bus, manager)
    version = processor.set_specs([MeasurementSpec("m0", feature="Vpp")])
    await manager.add_worker(sample_config)
    command = worker.control.submit(
        "load_batch", "file", config_list=[], expected_measurement_revision=version.revision,
    )
    processor.set_specs([MeasurementSpec("m0", feature="Mean")])
    await worker._apply_command(worker._queue.get_nowait())
    result = command.completion.result(timeout=0)
    assert result["error"] == "invalid_value" and "测量版本" in result["message"]
    assert manager.get_active_count() == (1, 1)
    worker.stop()
    await manager.stop()


@pytest.mark.parametrize("bad", [
    {"worker_id": ""},
    {"measurement_key": None},
    {"pid_config": None},
    {"pid_config": {"preset_value": float("nan")}},
    {"pid_config": {"preset_value": 1.0, "window_size": 0}},
    {"target": "invalid"},
    {"target": {"type": "unknown"}},
    {"target": {"type": "DACTarget"}},
    {"target": {"type": "DACTarget", "ip": "localhost", "scale": float("inf")}},
    {"target": {"type": "DACTarget", "ip": "localhost", "port": 0}},
    {"target": {"type": "RtmqTarget", "ip": "localhost", "port": 18861, "card_index": []}},
])
async def test_batch_is_all_or_nothing_with_invalid_later_entry(sample_config, bad):
    worker, manager = make_worker()
    await manager.add_worker(sample_config)
    previous = manager.get_config()
    valid = dict(previous[0], worker_id="w2")
    invalid = {**valid, "worker_id": "w3", **bad}
    cmd = worker.control.submit("load_batch", "file", config_list=[valid, invalid])
    await worker._apply_command(worker._queue.get_nowait())
    result = cmd.completion.result(timeout=0)
    assert not result["ok"] and result["error"] == "invalid_value"
    assert manager.get_config() == previous and manager.get_active_count() == (1, 1)
    assert not manager._retiring
    worker.stop()
    await manager.stop()


async def test_batch_with_same_worker_id_rejects_an_older_pid_editor(sample_config):
    worker, manager = make_worker()
    await manager.add_worker(sample_config)
    saved = manager.get_config()
    saved[0]["pid_config"]["preset_value"] = 2.5
    await manager.load_config(saved)
    command = worker.control.submit(
        "update_pid", "w1", pid_config=sample_config.pid_config, expected_pid_revision=0,
    )
    await worker._apply_command(worker._queue.get_nowait())
    assert not command.completion.result(timeout=0)["ok"]
    assert manager.get_config() == saved
    worker.stop()
    await manager.stop()
