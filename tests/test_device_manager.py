"""设备生命周期、配置事务及回执。假驱动只通过公开接口触发回调。"""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from scope.hardware import DeviceConfig, DeviceHealthEvent, DeviceManager
from scope.hardware.device_settings import default_art_params
from scope.model import RawFrame
from scope.runtime import ConfigChange, ConfigControl, DropStrategy, EventBus
from scope.runtime.config_worker import ConfigWorker


class Driver:
    def __init__(self, *, source="art", fail=None, start=None):
        self.source = source
        self.fail = fail
        self.on_start = start
        self.calls = []
        self.threads = set()
        self.closed = threading.Event()
        self.started = threading.Event()
        self.on_health_event = None

    def _record(self, step):
        self.calls.append(step)
        self.threads.add(threading.current_thread())
        if self.fail == step:
            raise RuntimeError(f"injected {step}")

    def open(self):
        self._record("open")
        return self.fail != "unavailable"

    def configure(self, config):
        self._record("configure")
        self.config = config

    def set_data_callback(self, callback):
        self.callback = callback

    def start_acquisition(self):
        self._record("start")
        self.started.set()
        if self.on_start:
            self.on_start(self)

    def emit(self):
        self.callback(np.array([[0.5, 1.0]]))

    def make_raw_frame(self, chunk):
        return RawFrame(1, chunk.copy(), self.config.sample_rate, source=self.source)

    def health(self, state):
        self.on_health_event(DeviceHealthEvent(state, 1, f"driver {state}"))

    def stop_acquisition(self):
        self._record("stop")

    def close(self):
        self._record("close")
        self.closed.set()


def command(change_id=1, *, action="apply", rate=12000, **params):
    return ConfigChange(DeviceConfig(sample_rate=rate), {**default_art_params(), **params},
                        change_id, action=action)


@pytest.fixture
def rig(tmp_path):
    bus = EventBus()
    bus.register_topic("device.status", maxsize=1)
    bus.register_topic("frame.raw", maxsize=2)
    bus.register_topic("config.change", maxsize=2, on_drop=DropStrategy.BLOCK)
    bus.register_topic("config.result", maxsize=32)
    history = []
    bus.subscribe("device.status", on_publish=history.append)
    art = Mock(side_effect=lambda **kw: Driver())
    sim = Mock(side_effect=lambda: Driver(source="simulator"))
    mgr = DeviceManager(bus, art_factory=art, simulator_factory=sim, diagnostic_path=tmp_path / "hardware.jsonl")
    try:
        yield SimpleNamespace(bus=bus, art=art, sim=sim, mgr=mgr, history=history)
    finally:
        mgr.close()


def test_start_is_lazy_idempotent_and_stop_is_terminal(rig):
    driver = Driver()
    rig.art.side_effect = [driver]
    assert rig.mgr.status.state == "stopped"
    rig.art.assert_not_called()
    healthy = rig.mgr.start()
    assert healthy.output_allowed and healthy.active.device_name == "Dev42"
    assert rig.mgr.start() is healthy
    rig.mgr.request_stop()
    assert rig.mgr.status.state == "stopping" and not rig.mgr.status.output_allowed
    assert not driver.closed.is_set()
    driver.health("healthy")
    rig.mgr.close()
    rig.mgr.close()
    assert rig.mgr.start().state == "stopped"
    assert rig.mgr.execute(command()).outcome == "shutdown"
    assert driver.calls == ["open", "configure", "start", "stop", "close"]
    assert [s.state for s in rig.history] == ["starting", "healthy", "stopping", "stopped"]
    assert [s.generation for s in rig.history] == [1, 2, 3, 4]


@pytest.mark.parametrize("fail", ["unavailable", "open", "configure", "start"])
def test_initial_failure_releases_candidate_and_allows_later_art_retry(rig, fail):
    candidate, retry = Driver(fail=fail), Driver()
    rig.art.side_effect = [candidate, retry]
    status = rig.mgr.start()
    assert candidate.calls[-2:] == ["stop", "close"]
    assert status.state == "recovering" and not status.output_allowed
    assert status.recovery_attempt == 1 and not status.requires_attention
    retry.health("healthy")
    assert rig.mgr.status is status
    retry.emit()
    rig.mgr.service_recovery()
    assert rig.mgr.status.output_allowed
    assert rig.art.call_count == 2
    rig.sim.assert_not_called()

def test_recovery_requires_reconnecting_then_healthy_and_fatal_is_sticky(rig):
    old, new, failed = Driver(), Driver(), Driver(fail="start")
    rig.art.side_effect = [old, new, failed]
    rig.mgr.start()
    queue = rig.bus.subscribe("frame.raw")
    old.health("stopped")
    old.health("healthy")
    old.emit()
    assert rig.mgr.status.state == "recovering" and not queue.qsize
    rig.mgr.service_recovery()
    assert old.closed.is_set() and new.started.is_set()
    new.health("healthy")
    assert not rig.mgr.status.output_allowed
    new.emit()
    rig.mgr.service_recovery()
    assert rig.mgr.status.output_allowed and queue.get_nowait() is not None
    new.health("fatal")
    rig.mgr.service_recovery()
    status = rig.mgr.status
    assert status.requires_attention and status.state == "error"
    new.health("healthy")
    new.emit()
    rig.mgr.service_recovery()
    assert rig.mgr.status is status and not queue.qsize
    assert rig.art.call_count == 3
    rig.sim.assert_not_called()

def test_fatal_during_start_cannot_be_overwritten_by_fallback(rig):
    first = Driver(start=lambda dev: dev.health("fatal"))
    second = Driver(start=lambda dev: dev.health("fatal"))
    rig.art.side_effect = [first, second]
    status = rig.mgr.start()
    assert status.state == "error" and status.requires_attention
    assert first.closed.is_set() and second.closed.is_set()
    assert rig.art.call_count == 2
    rig.sim.assert_not_called()

def test_early_failure_never_commits_candidate_or_frame(rig):
    queue = rig.bus.subscribe("frame.raw")

    def early(dev):
        dev.health("healthy")
        dev.emit()
        assert not queue.qsize and not rig.mgr.status.output_allowed
        dev.health("recovering")

    candidate = Driver(start=early)
    rig.art.side_effect = [Driver(), candidate, Driver()]
    rig.mgr.start()
    result = rig.mgr.execute(command())
    assert result.outcome == "restored" and not result.ok
    assert candidate.closed.is_set() and not queue.qsize
    assert [s.active.sample_rate for s in rig.history if s.output_allowed] == [30000]
    assert result.status.state == "recovering" and not result.status.output_allowed


def test_rollback_uses_independent_last_accepted_settings_and_serial_release(rig):
    initial, good, failed, restored = Driver(), Driver(), Driver(fail="start"), Driver()
    drivers = iter([initial, good, failed, restored])
    previous = []

    def factory(**params):
        if previous:
            assert previous[-1].closed.is_set()
            assert not rig.mgr.status.output_allowed
        previous.append(next(drivers))
        return previous[-1]

    rig.art.side_effect = factory
    rig.mgr.start()
    accepted = command(device_name="Dev7", read_timeout=1.25, trigger_level=0.25)
    first = rig.mgr.execute(accepted)
    accepted.art_params["device_name"] = "mutated"
    accepted.device_config.sample_rate = 42
    good.config.channels_enabled.clear()
    result = rig.mgr.execute(command(2, rate=40000))
    assert result.outcome == "restored" and not result.ok
    assert result.status.active == first.status.active
    assert result.status.config_revision == first.status.config_revision == 1
    assert result.status.generation > first.status.generation
    assert restored.config.sample_rate == 12000 and restored.config.channels_enabled == list(range(16))
    assert rig.art.call_args.kwargs["device_name"] == "Dev7"
    assert rig.art.call_args.kwargs["read_timeout"] == 1.25
    assert rig.art.call_args.kwargs["trigger_level"] == 0.25
    failed.health("fatal")
    assert rig.mgr.status is result.status


def test_all_attempts_failed_then_another_command_can_recover(rig):
    rig.art.side_effect = [Driver(), Driver(fail="open"), Driver(fail="start"), Driver()]
    rig.mgr.start()
    result = rig.mgr.execute(command())
    assert result.outcome == "failed" and not result.ok
    assert result.status.requires_attention and result.status.active is None
    assert "injected open" in result.message and "injected start" in result.message
    rig.sim.assert_not_called()
    assert rig.mgr.execute(command(2)).status.config_revision == 1

@pytest.mark.parametrize("field,value", [
    ("device_name", " "), ("ai_channels", "ai0:2"), ("ai_channels", "ai0:999999999"),
    ("trigger_source", "ai18"), ("trigger_level", float("nan")), ("read_timeout", 0.0),
    ("terminal_config", "TYPO"), ("trigger_slope", "unknown"), ("sample_rate", float("inf")),
    ("sample_rate", -1), ("record_length", 0), ("channels_enabled", []),
    ("read_timeout", True), ("trigger_level", False), ("vertical_ranges", None),
    ("channels_enabled", [False, *range(1, 16)]),
    ("channel_min_vals", []), ("channel_max_vals", [-12.0] * 16), ("acquisition_mode", "typo"),
])
def test_preflight_invalid_keeps_existing_capture_and_permit(rig, field, value):
    status = rig.mgr.start()
    change = command()
    if field in change.art_params:
        change.art_params[field] = value
    else:
        setattr(change.device_config, field, value)
    result = rig.mgr.execute(change)
    assert result.outcome == "invalid" and not result.ok
    assert rig.mgr.status is status and len(rig.history) == 2
    rig.art.assert_called_once()


def test_late_frame_copy_cannot_publish_across_generation_change(rig):
    driver = Driver()
    rig.art.side_effect = [driver]
    rig.mgr.start()
    queue = rig.bus.subscribe("frame.raw")
    entered, release = threading.Event(), threading.Event()
    copy = driver.make_raw_frame

    def slow_copy(chunk):
        entered.set()
        assert release.wait(2)
        return copy(chunk)

    driver.make_raw_frame = slow_copy
    thread = threading.Thread(target=driver.emit)
    thread.start()
    try:
        assert entered.wait(1)
        driver.health("recovering")
        driver.health("healthy")
    finally:
        release.set()
        thread.join(2)
    assert not queue.qsize


@pytest.fixture
def worker(rig):
    worker = ConfigWorker(rig.bus, rig.mgr)
    try:
        yield worker
    finally:
        worker.stop()
        worker.join()
        assert not worker._thread.is_alive()


def test_worker_correlates_every_result_and_counts_only_applied(rig, worker):
    before, first, bad, restored = Driver(), Driver(), Driver(fail="open"), Driver()
    rig.art.side_effect = [before, first, bad, restored]
    results = rig.bus.subscribe("config.result")
    params = default_art_params()
    cfg = DeviceConfig(sample_rate=12000)
    cmd = worker.control.submit(params, cfg)
    params["device_name"] = "mutated"
    cfg.sample_rate = 0
    second = worker.control.submit(default_art_params(), DeviceConfig())
    assert not cmd.completion.done()
    worker.start()
    a, b = [item.completion.result(timeout=2) for item in (cmd, second)]
    assert [results.get(timeout=1), results.get(timeout=1)] == [a, b]
    assert [a.change_id, b.change_id] == [1, 2]
    assert a.request_id == cmd.request_id and a.request_id != b.request_id
    assert a.ok and a.status.active.sample_rate == 12000 and a.status.active.device_name == "Dev42"
    assert b.outcome == "restored" and b.status.active == a.status.active and not b.ok
    assert worker.metrics["changes_applied"] == 1
    assert worker.metrics["outcomes"] == {"applied": 1, "restored": 1}
    worker.stop()
    worker.join()
    assert not restored.threads.intersection({threading.current_thread()})
    assert before.threads == first.threads == bad.threads == restored.threads == {worker._thread}


def test_full_consumer_queue_rejected_even_with_listener_and_shutdown_drains(rig, worker):
    listener = rig.bus.subscribe("config.change")
    results = rig.bus.subscribe("config.result")
    queued = [worker.control.submit(default_art_params(), DeviceConfig()) for _ in range(2)]
    listener.dequeue_all()
    rejected = worker.control.submit(default_art_params(), DeviceConfig())
    assert listener.get_nowait() is rejected
    assert rejected.completion.result(timeout=0).outcome == "queue_full"
    worker.stop()
    late = worker.control.submit(default_art_params(), DeviceConfig())
    assert late.completion.result(timeout=0).outcome == "shutdown"
    assert all(c.completion.result(timeout=0).outcome == "shutdown" for c in queued)
    assert [r.outcome for r in results.dequeue_all()] == ["queue_full", "shutdown", "shutdown", "shutdown"]
    assert worker.metrics["changes_rejected"] == 2 and worker.metrics["changes_applied"] == 0
    worker.start()
    assert rig.mgr.status.state == "stopped"
    rig.art.assert_not_called()


def test_no_consumer_completes_immediately(rig):
    receipts = rig.bus.subscribe("config.result")
    change = ConfigControl(rig.bus).submit(default_art_params(), DeviceConfig())
    result = change.completion.result(timeout=0)
    assert result.outcome == "unavailable" and not result.ok
    assert receipts.get_nowait() is result


def test_stale_id_and_duplicate_delivery_never_apply_twice(rig, worker):
    results = rig.bus.subscribe("config.result")
    worker.start()
    first = command(3)
    rig.bus.publish("config.change", first)
    assert first.completion.result(timeout=2).ok
    rig.bus.publish("config.change", first)
    stale = command(2)
    rig.bus.publish("config.change", stale)
    assert stale.completion.result(timeout=2).outcome == "stale"
    assert [results.get(timeout=1).outcome for _ in range(2)] == ["applied", "stale"]
    assert not results.qsize
    assert worker.metrics["changes_skipped"] == 2
    assert rig.art.call_count == 2


def test_worker_survives_unexpected_exception_and_bad_command(rig, worker, monkeypatch):
    original = rig.mgr.execute

    def execute(change):
        if change.action == "explodes":
            raise RuntimeError("injected worker failure")
        return original(change)

    monkeypatch.setattr(rig.mgr, "execute", execute)
    worker.start()
    for action, expected in [("explodes", "failed"), ("invalid", "invalid"), ("apply", "applied")]:
        req = worker.control.submit(default_art_params(), DeviceConfig(), action=action)
        assert req.completion.result(timeout=2).outcome == expected
    assert worker.metrics["changes_applied"] == 1


@pytest.mark.parametrize("during_startup", [True, False])
def test_shutdown_while_driver_is_blocked_never_rearms_or_opens_replacements(rig, worker, during_startup):
    release = threading.Event()
    stalled = Driver(start=lambda dev: release.wait(3))
    rig.art.side_effect = [stalled] if during_startup else [Driver(), stalled]
    frames = rig.bus.subscribe("frame.raw")
    worker.start()
    change = worker.control.submit(default_art_params(), DeviceConfig())
    try:
        assert stalled.started.wait(2)
        queued = worker.control.submit(default_art_params(), DeviceConfig())
        worker.stop()
        assert rig.mgr.status.state == "stopping" and not rig.mgr.status.output_allowed
        assert queued.completion.result(timeout=0).outcome == "shutdown"
        stalled.emit()
        stalled.health("healthy")
        assert not frames.qsize and not rig.mgr.status.output_allowed
    finally:
        release.set()
        worker.join()
    assert change.completion.result(timeout=0).outcome == "shutdown"
    assert stalled.calls == ["open", "configure", "start", "stop", "close"]
    assert rig.mgr.status.state == "stopped" and not worker._thread.is_alive()
    assert worker.metrics["changes_applied"] == 0
    rig.sim.assert_not_called()


def test_explicit_mock_apply_only_starts_simulator_and_never_constructs_art(rig):
    """服务化入口允许显式 apply 启动模拟器；test/retry 仍被拒绝且均不触碰 ART。"""
    with_mock = DeviceManager(rig.bus, mock=True, art_factory=rig.art, simulator_factory=rig.sim)
    try:
        assert with_mock.status.state == "stopped"
        result = with_mock.execute(command(action="apply"))
        assert result.ok and result.outcome == "applied"
        assert result.status.state == "simulating" and result.status.source == "simulator"
        assert not result.status.output_allowed
        assert rig.sim.call_count == 1
        rig.art.assert_not_called()

        for action in ("test", "retry"):
            rejected = with_mock.execute(command(action=action))
            assert not rejected.ok and rejected.outcome == "mock"
            assert rejected.status is result.status
        rig.art.assert_not_called()

        replaced = with_mock.execute(command(change_id=2, action="apply", rate=9000))
        assert replaced.ok and replaced.outcome == "applied"
        assert replaced.status.config_revision == 2
        assert rig.sim.call_count == 2
        rig.art.assert_not_called()
    finally:
        with_mock.close()


def test_diagnostics_wait_for_a_fresh_frame_without_reopening_or_reconfiguring(rig, worker, monkeypatch):
    driver = Driver()
    rig.art.side_effect = [driver]
    subscribed = threading.Event()
    subscribe = rig.bus.subscribe

    def observe(topic, **kw):
        queue = subscribe(topic, **kw)
        if topic == "frame.raw":
            get = queue.get

            def receive(**kwargs):
                subscribed.set()
                return get(**kwargs)

            queue.get = receive
        return queue

    monkeypatch.setattr(rig.bus, "subscribe", observe)
    worker.start()
    request = worker.control.submit(default_art_params(), DeviceConfig(sample_rate=9000), action="test")
    assert subscribed.wait(2) and not request.completion.done()
    status = rig.mgr.status
    driver.emit()
    result = request.completion.result(timeout=2)
    assert result.ok and result.outcome == "test_passed" and result.action == "test"
    assert status is result.status and status.active.sample_rate == 30000
    assert driver.calls == ["open", "configure", "start"]
    assert worker.metrics["changes_applied"] == 0 and not rig.bus.metrics()["frame.raw"]
    rig.art.assert_called_once()


def test_diagnostic_timeout_or_wrong_device_keeps_current_status(rig):
    status = rig.mgr.start()
    for change in (command(action="test", device_name="Dev7"),
                   command(action="test", read_timeout=0.01)):
        result = rig.mgr.execute(change)
        assert result.outcome == "test_failed" and not result.ok and rig.mgr.status is status
    rig.art.assert_called_once()
    assert not rig.bus.metrics()["frame.raw"]


@pytest.mark.parametrize("fail", [None, "open", "start"])
def test_diagnostic_from_error_closes_probe_and_does_not_publish_test_frames(rig, fail):
    probe = Driver(fail=fail, start=lambda dev: dev.emit())
    rig.art.side_effect = [Driver(fail="unavailable"), Driver(fail="open"), probe]
    status = rig.mgr.start()
    frames = rig.bus.subscribe("frame.raw")
    result = rig.mgr.execute(command(action="test"))
    assert result.status is status and status.requires_attention
    assert result.ok == (fail is None)
    assert not frames.qsize and probe.closed.is_set()
    assert probe.calls[-2:] == ["stop", "close"]


def test_old_close_failure_aborts_handover_and_retries_before_next_command(rig):
    old, replacement = Driver(fail="close"), Driver()
    rig.art.side_effect = [old, replacement]
    rig.mgr.start()
    result = rig.mgr.execute(command())
    assert result.outcome == "failed" and "injected close" in result.message
    assert result.status.state == "error" and not result.status.output_allowed
    old.health("healthy")
    old.health("recovering")
    assert rig.mgr.status is result.status
    assert rig.mgr.execute(command(2)).outcome == "failed"
    rig.art.assert_called_once()
    rig.sim.assert_not_called()
    old.fail = None
    assert rig.mgr.execute(command(3)).ok
    assert old.closed.is_set() and replacement.started.is_set()


def test_failed_candidate_close_blocks_rollback_and_never_arms(rig):
    def failed_start(driver):
        driver.emit()
        raise RuntimeError("start failure")

    candidate = Driver(start=failed_start, fail="close")
    rig.art.side_effect = [Driver(), candidate]
    rig.mgr.start()
    result = rig.mgr.execute(command())
    assert result.outcome == "failed" and result.status.active is None
    assert "start failure" in result.message and "injected close" in result.message
    rig.sim.assert_not_called()
    assert rig.art.call_count == 2 and result.status.config_revision == 0
    candidate.fail = None
    rig.mgr.close()
    assert candidate.closed.is_set() and rig.mgr.status.state == "stopped"


def test_shutdown_close_failure_is_visible_and_retryable_but_cannot_restart(rig):
    driver = Driver(fail="close")
    rig.art.side_effect = [driver]
    rig.mgr.start()
    rig.mgr.close()
    assert rig.mgr.status.state == "error" and not rig.mgr.status.output_allowed
    assert rig.mgr.execute(command()).outcome == "shutdown"
    driver.fail = None
    rig.mgr.close()
    assert rig.mgr.start().state == "stopped" and driver.closed.is_set()
    rig.art.assert_called_once()


def test_probe_close_failure_not_reported_as_success(rig):
    probe = Driver(fail="close", start=lambda dev: dev.emit())
    rig.art.side_effect = [Driver(fail="open"), Driver(fail="open"), probe]
    status = rig.mgr.start()
    result = rig.mgr.execute(command(action="test"))
    assert not result.ok and result.outcome == "test_failed"
    assert result.status is status and "injected close" in result.message
    probe.fail = None
    rig.mgr.close()
    assert probe.closed.is_set()


def test_probe_terminal_fault_is_isolated_from_failed_session(rig):
    probe = Driver(start=lambda dev: dev.health("fatal"))
    rig.art.side_effect = [Driver(fail="open"), Driver(fail="open"), probe]
    status = rig.mgr.start()
    result = rig.mgr.execute(command(action="test", read_timeout=0.1))
    assert result.outcome == "test_failed" and "driver fatal" in result.message
    assert rig.mgr.status is status and status.requires_attention
    assert probe.closed.is_set()


def test_shutdown_during_probe_open_skips_configure_and_start(rig, worker):
    entered, release = threading.Event(), threading.Event()
    probe = Driver()

    def stalled_open():
        entered.set()
        release.wait(3)
        return True

    probe.open = stalled_open
    rig.art.side_effect = [Driver(fail="open"), Driver(fail="open"), probe]
    worker.start()
    request = worker.control.submit(default_art_params(), DeviceConfig(), action="test")
    try:
        assert entered.wait(1)
        worker.stop()
    finally:
        release.set()
        worker.join()
    assert request.completion.result(timeout=0).outcome == "shutdown"
    assert probe.calls == ["stop", "close"]
    assert rig.mgr.status.state == "stopped"


@pytest.fixture
def stream(rig):
    clock = Mock(return_value=100.0)
    driver = Driver()
    replacement = Driver()
    rig.art.side_effect = [driver, replacement]
    manager = DeviceManager(rig.bus, art_factory=rig.art, clock=clock)
    status = manager.start()
    try:
        yield SimpleNamespace(mgr=manager, driver=driver, replacement=replacement, clock=clock, status=status,
                              frames=rig.bus.subscribe("frame.raw"), timeout=status.silence_timeout_s)
    finally:
        manager.close()


@pytest.mark.parametrize("before_first_frame", [False, True])
def test_silence_latches_once_and_requires_fresh_frame(stream, before_first_frame):
    s = stream
    if not before_first_frame:
        s.driver.emit()
        assert s.frames.get_nowait().timestamp == 100
    s.clock.return_value += s.timeout
    s.mgr.check_stream()
    fault = s.mgr.status
    assert fault.state == "stalled" and not fault.output_allowed
    s.driver.health("healthy")
    s.driver.emit()
    assert s.mgr.status is fault and not s.frames.qsize
    s.mgr.service_recovery()
    assert s.driver.closed.is_set() and s.replacement.started.is_set()
    assert s.mgr.status.state == "recovering"
    s.replacement.emit()
    s.mgr.service_recovery()
    assert s.mgr.status.output_allowed
    assert s.frames.get_nowait().device_generation == s.mgr.status.generation
    assert s.mgr.metrics["stalls"] == 1

def test_late_frame_before_poll_cannot_mask_gap_or_replay_stale_frame(stream):
    s = stream
    s.clock.return_value += s.timeout + 1
    s.driver.emit()
    assert not s.frames.qsize
    s.mgr.check_stream()
    assert s.mgr.status.state == "stalled"
    s.mgr.service_recovery()
    s.driver.emit()
    assert not s.frames.qsize
    s.replacement.emit()
    s.mgr.service_recovery()
    assert s.frames.get_nowait().timestamp == s.clock()
    assert s.mgr.metrics["stalls"] == 1

def test_stalled_frame_outranked_by_explicit_driver_fault_and_stop(stream):
    s = stream
    s.clock.return_value += s.timeout
    s.mgr.check_stream()
    s.driver.emit()
    s.driver.health("recovering")
    s.driver.health("healthy")
    assert s.mgr.status.state == "stalled" and not s.frames.qsize
    s.mgr.service_recovery()
    s.replacement.health("fatal")
    s.replacement.health("healthy")
    assert s.mgr.status.requires_attention and not s.frames.qsize
    s.mgr.request_stop()
    s.replacement.emit()
    s.mgr.service_recovery()
    assert s.mgr.status.state == "stopping" and not s.frames.qsize

def test_reconfigure_from_stalled_rebinds_clock_and_ignores_old_activity(stream, rig):
    s = stream
    s.clock.return_value += s.timeout
    s.mgr.check_stream()
    new = Driver()
    rig.art.side_effect = [new]
    result = s.mgr.execute(command(rate=3000))
    assert result.outcome == "applied"
    assert result.status.config_revision == 1 and result.status.silence_timeout_s == 15
    s.clock.return_value += 15
    s.driver.emit()
    s.driver.stream_progress.samples_read()
    s.mgr.check_stream()
    assert not s.frames.qsize and s.mgr.status.state == "stalled"
    assert s.mgr.metrics["stalls"] == 2
    new.emit()
    s.mgr.check_stream()
    assert not s.frames.qsize and s.mgr.status.state == "stalled"
    assert s.mgr.status.config_revision == 1


def test_simulation_has_no_hardware_watchdog(rig):
    clock = Mock(return_value=0)
    manager = DeviceManager(rig.bus, mock=True, simulator_factory=rig.sim, clock=clock)
    try:
        simulated = manager.start()
        clock.return_value += 1000
        manager.check_stream()
        assert manager.status is simulated and not simulated.output_allowed
        assert manager.metrics == {"stalls": 0, "state": "simulating"}
    finally:
        manager.close()


async def test_monitor_runs_without_frames_or_device_operation_lock(stream):
    import asyncio

    s = stream
    s.clock.return_value += s.timeout
    with s.mgr._operations:
        task = asyncio.create_task(s.mgr.monitor_stream())
        await asyncio.sleep(0)
        assert s.mgr.status.state == "stalled"
        s.mgr.request_stop()
        await asyncio.wait_for(task, 1)


def test_delayed_recovery_poll_does_not_extend_age_of_recovery_frame(stream):
    s = stream
    s.clock.return_value += s.timeout
    s.mgr.check_stream()
    s.mgr.service_recovery()
    s.replacement.emit()
    s.clock.return_value += s.timeout - .125
    s.mgr.service_recovery()
    assert s.mgr.status.output_allowed
    assert s.mgr.metrics["progress_age_s"] == s.timeout - .125
    s.clock.return_value += .125
    s.mgr.check_stream()
    assert s.mgr.status.state == "stalled" and s.mgr.metrics["stalls"] == 2


def test_failed_reconnect_is_latched_and_journal_links_original_and_retry(rig):
    import json
    original, failed = Driver(), Driver(fail="start")
    rig.art.side_effect = [original, failed]
    rig.mgr.start()
    original.emit()
    original.on_health_event(DeviceHealthEvent("stopped", 0, "USB disconnected", "original traceback"))
    rig.mgr.service_recovery()
    fault = rig.mgr.status
    for _ in range(5):
        rig.mgr.service_recovery()
        rig.mgr.check_stream()
        original.health("healthy")
    assert rig.mgr.status is fault and fault.requires_attention
    assert rig.art.call_count == 2 and original.closed.is_set() and failed.closed.is_set()
    rig.sim.assert_not_called()
    records = [json.loads(line) for line in rig.mgr._journal.path.read_text(encoding="utf-8").splitlines()]
    assert [r["phase"] for r in records] == ["failure", "reconnect_started", "reconnect_failed"]
    assert {r["incident_id"] for r in records} == {fault.incident_id}
    assert records[0]["details"] == "original traceback" and records[0]["last_frame"] == 1
    assert "injected start" in records[-1]["details"]
    assert records[0]["config"]["sample_rate"] == 30000


def test_manual_retry_uses_last_accepted_config_and_starts_new_budget(rig):
    import json
    rig.art.side_effect = [Driver(), Driver(fail="open"), Driver(fail="open"), Driver()]
    rig.mgr.start()
    result = rig.mgr.execute(command(rate=40000))
    assert result.status.requires_attention
    records = [json.loads(line) for line in rig.mgr._journal.path.read_text(encoding="utf-8").splitlines()]
    first = next(r for r in records if r["phase"] == "failure")
    assert first["config"]["sample_rate"] == 30000
    assert first["requested_config"]["sample_rate"] == 40000
    result = rig.mgr.execute(command(2, action="retry", rate=1000, device_name="draft"))
    assert result.ok and result.status.active.device_name == "Dev42"
    assert result.status.active.sample_rate == 30000
    assert not result.status.requires_attention
    assert rig.art.call_count == 4
    assert rig.mgr.execute(command(3, action="retry")).outcome == "invalid"


def test_retry_read_failure_never_gets_a_second_automatic_reconnect(rig):
    original, retry = Driver(), Driver()
    rig.art.side_effect = [original, retry]
    rig.mgr.start()
    original.health("stopped")
    rig.mgr.service_recovery()
    retry.on_health_event(DeviceHealthEvent("stopped", 0, "second read failed", "retry traceback"))
    rig.mgr.service_recovery()
    assert rig.mgr.status.requires_attention and retry.closed.is_set()
    assert "second read failed" in rig.mgr.status.message
    rig.mgr.service_recovery()
    assert rig.art.call_count == 2


@pytest.mark.parametrize("bad", [np.empty((1, 0)), np.array([[float("nan")]])])
def test_bad_recovery_frame_requires_manual_attention(rig, bad):
    original, retry = Driver(), Driver()
    rig.art.side_effect = [original, retry]
    rig.mgr.start()
    original.health("stopped")
    rig.mgr.service_recovery()
    retry.callback(bad)
    rig.mgr.service_recovery()
    assert rig.mgr.status.requires_attention and rig.art.call_count == 2


def test_reconnect_progress_timeout_stops_without_another_attempt(stream):
    s = stream
    s.driver.health("stopped")
    s.mgr.service_recovery()
    s.clock.return_value += s.timeout
    s.mgr.check_stream()
    s.mgr.service_recovery()
    assert s.mgr.status.requires_attention and s.replacement.closed.is_set()


def test_reconnect_waiting_for_external_trigger_does_not_consume_extra_attempts(rig):
    from scope.hardware.device_settings import DeviceSettings
    clock = Mock(return_value=100)
    original, retry = Driver(), Driver()
    art = Mock(side_effect=[original, retry])
    settings = DeviceSettings.validated(default_art_params(), DeviceConfig(acquisition_mode="finite"))
    manager = DeviceManager(rig.bus, art_factory=art, clock=clock, initial_settings=settings)
    try:
        manager.start()
        original.health("stopped")
        manager.service_recovery()
        for _ in range(4):
            clock.return_value += manager.status.silence_timeout_s / 2
            retry.stream_progress.waiting_for_trigger()
            manager.service_recovery()
        assert manager.status.state == "recovering" and not manager.status.requires_attention
        assert art.call_count == 2
        retry.emit()
        manager.service_recovery()
        assert manager.status.output_allowed
    finally:
        manager.close()


def test_log_storage_failure_does_not_prevent_bounded_recovery(rig, monkeypatch):
    from pathlib import Path
    original, retry = Driver(), Driver(fail="open")
    rig.art.side_effect = [original, retry]
    rig.mgr.start()
    monkeypatch.setattr(Path, "mkdir", Mock(side_effect=PermissionError("read-only storage")))
    original.health("stopped")
    rig.mgr.service_recovery()
    assert rig.mgr.status.requires_attention and rig.art.call_count == 2
    assert "日志写入失败" in rig.mgr.status.message
    assert rig.mgr._journal.error
