"""设备切换、数据来源、输出许可与实际写调用的离线验证。"""

import asyncio
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from scope.hardware.device import DeviceConfig, DeviceHealthEvent
from scope.hardware.device_settings import default_art_params
from scope.io.feedback_worker import Ad9910Target, DACTarget, FeedbackConfig, FeedbackWorker, RtmqTarget
from scope.main import ScopeApp
from scope.model import RawFrame
from scope.model.enums import SlotStatus
from scope.runtime import ConfigChange, FittedSnapshot, MeasurementSpec, PidConfig


class Device:
    def __init__(self, source="art", *, fail=False):
        self.source = source
        self.fail = fail
        self.closed = False
        self.running = False

    def open(self):
        return True

    def configure(self, config):
        self.config = config

    def set_data_callback(self, callback):
        self.callback = callback

    def start_acquisition(self):
        assert self.on_health_event is not None
        if self.fail:
            raise RuntimeError("injected startup failure")
        self.running = True
        self.emit()  # 启动返回之前的首帧也必须使用新设备的元数据

    def emit(self):
        self.callback(np.array([[0.5, 1.0]]))

    def make_raw_frame(self, chunk):
        return RawFrame(1, chunk, self.config.sample_rate, source=self.source)

    def stop_acquisition(self):
        self.running = False

    def close(self):
        self.closed = True


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", lambda **kwargs: Device())
    monkeypatch.setattr("scope.hardware.device_manager.SimulatorDevice", lambda: Device("simulator"))
    app = ScopeApp(rpyc_enabled=False)
    assert app.device_manager.start().output_allowed
    try:
        yield app
    finally:
        app.device_manager.close()
        app._async_loop.close()


def test_rebuild_routes_first_frame_and_health_only_from_current_binding(app):
    old = app.device_manager._session.device
    queue = app._event_bus.subscribe("frame.raw")
    old_event = old.on_health_event
    old_frame = old.callback
    result = app.device_manager.execute(ConfigChange(DeviceConfig(sample_rate=12000), default_art_params(), 1))
    assert result.outcome == "applied" and old.closed
    assert app.device_manager._session.device is not old and app.device_manager._session.device.running
    assert queue.get_nowait().sample_rate == 12000
    active = app.device_manager.status
    assert active.output_allowed
    old_event(DeviceHealthEvent("fatal", 1, "late failure"))
    old_frame(np.ones((1, 4)))
    assert not queue.qsize and app.device_manager.status is active
    app.device_manager._session.device.on_health_event(DeviceHealthEvent("recovering", 2, "recovery"))
    assert not app.device_manager.status.output_allowed
    app.device_manager._session.device.on_health_event(DeviceHealthEvent("healthy", 0, "OK"))
    assert not app.device_manager.status.output_allowed
    app.device_manager.service_recovery()
    assert app.device_manager.status.output_allowed
    assert app.device_manager.status.generation > active.generation
    app.device_manager._session.device.emit()
    assert queue.get_nowait().device_generation == app.device_manager.status.generation


@pytest.mark.parametrize("fail_restore", [True, False])
async def test_rebuild_failure_never_auto_rearms(app, monkeypatch, fail_restore):
    old = app.device_manager._session.device
    failed = Device(fail=True)
    art_factory = Mock(side_effect=[failed, Device(fail=fail_restore)])
    monkeypatch.setattr(app.device_manager, "_art_factory", art_factory)
    sender = AsyncMock()
    monkeypatch.setattr(FeedbackWorker, "_create_sender", lambda self: sender)
    mgr = app.feedback_mgr
    await mgr.add_worker(output_config())
    worker = mgr._workers["w"]
    assert worker.status == SlotStatus.RUNNING
    result = app.device_manager.execute(ConfigChange(DeviceConfig(sample_rate=12000), default_art_params(), 1))
    assert failed.closed and old.closed
    assert result.outcome == ("failed" if fail_restore else "restored")
    assert app.device_manager.status.source == "art" and not app.device_manager.status.output_allowed
    worker.sync_device()
    assert worker.status == SlotStatus.PAUSED and worker.stop_reason
    if fail_restore:
        assert result.status.active is None and result.status.requires_attention
        assert app.device_manager._session is None
        with pytest.raises(ValueError, match="禁止输出"):
            await mgr.resume_worker("w")
    else:
        assert result.status.active.sample_rate == 30000
        app.device_manager.service_recovery()
        worker.sync_device()
        assert app.device_manager.status.output_allowed
        assert worker.status == SlotStatus.PAUSED
    sender.adjust_delta.assert_not_called()
    await mgr.stop()


def output_config(target=None):
    return FeedbackConfig("w", "m", PidConfig(preset_value=1.0),
                          target=target or DACTarget("127.0.0.1"))


@pytest.mark.parametrize("explicit_mock", [True, False])
async def test_only_explicit_mock_produces_simulated_measurement_and_neither_fault_nor_mock_outputs(monkeypatch, explicit_mock):
    failed_art = Mock()
    failed_art.open.return_value = False
    art_constructor = Mock(return_value=failed_art)
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art_constructor)
    monkeypatch.setattr("scope.hardware.device_manager.SimulatorDevice", lambda: Device("simulator"))
    app = ScopeApp(mock=explicit_mock, rpyc_enabled=False)
    create = Mock(side_effect=AssertionError("simulator must never create a sender"))
    monkeypatch.setattr(FeedbackWorker, "_create_sender", create)
    manager = app.feedback_mgr
    try:
        app.device_manager.start()
        assert not app.device_manager.status.output_allowed
        if explicit_mock:
            result = app.device_manager.execute(ConfigChange(DeviceConfig(), default_art_params(), 1))
            assert result.outcome == "mock"
            art_constructor.assert_not_called()
        else:
            assert art_constructor.call_count == 2
            assert app.device_manager.status.requires_attention
            assert app.device_manager._session is None
        await manager.add_worker(output_config())
        await manager.load_config(manager.get_config())
        await manager.add_worker(FeedbackConfig("display", "m", PidConfig(1)))
        worker = manager._workers["w"]
        with pytest.raises(ValueError):
            await manager.resume_worker("w")
        await manager.update_worker_target("w", Ad9910Target("127.0.0.1"))
        worker = manager._workers["w"]
        await manager.set_worker_setpoint("w", 0.9)
        assert worker.status == SlotStatus.PAUSED
        assert "禁止输出" in worker.stop_reason
        if explicit_mock:
            app._processor.set_specs([MeasurementSpec("m", feature="Vmax")])
            raw, fitted = (app._event_bus.subscribe(t) for t in ("frame.raw", "frame.fitted"))
            app.device_manager._session.device.emit()
            frame = raw.get_nowait()
            app._processor._process_frame(frame)
            snap = fitted.get_nowait()
            assert snap.source == "simulator" and snap.acquired_at == frame.timestamp
            assert snap.device_generation == app.device_manager.status.generation
            await manager._dispatch_snapshot(snap)
            assert worker.last_value == 1 and worker.frames_processed == 0
            assert manager._workers["display"].frames_processed == 1
        else:
            assert manager._workers["display"].frames_processed == 0
            assert worker.last_value is None
        app._startup_rpyc_ping()
        app._ping_one_target = Mock()
        await app._async_rpyc_ping()
        app._ping_one_target.assert_not_called()
        create.assert_not_called()
    finally:
        await manager.stop()
        app.device_manager.close()
        app._async_loop.close()


async def test_explicit_rearm_requires_fresh_frame_from_current_art(app, monkeypatch):
    manager = app.feedback_mgr
    sender = AsyncMock()
    monkeypatch.setattr(FeedbackWorker, "_create_sender", lambda self: sender)
    await manager.add_worker(output_config())
    await manager.load_config(manager.get_config())
    worker = manager._workers["w"]
    assert worker.status == SlotStatus.PAUSED
    generation = app.device_manager.status.generation
    old = FittedSnapshot(source="art", device_generation=generation, event_measurements={"m": 0.98})
    await manager.resume_worker("w")
    await manager._dispatch_snapshot(old)
    old.acquired_at = worker._accept_after
    await manager._dispatch_snapshot(old)
    for source, gen in [("art", generation - 1), ("simulator", generation), ("unknown", generation)]:
        await manager._dispatch_snapshot(FittedSnapshot(
            source=source, device_generation=gen, event_measurements={"m": 0.98},
        ))
    sender.adjust_delta.assert_not_called()
    await manager._dispatch_snapshot(FittedSnapshot(
        source="art", device_generation=generation, event_measurements={"m": 0.98},
    ))
    sender.adjust_delta.assert_awaited_once()
    await manager.update_worker_target("w", RtmqTarget("127.0.0.1"))
    assert manager._workers["w"].status == SlotStatus.PAUSED
    await manager.stop()


@pytest.mark.parametrize("target", [Ad9910Target("127.0.0.1"), DACTarget("127.0.0.1"),
                                    RtmqTarget("127.0.0.1")])
@pytest.mark.parametrize("reason", ["driver", "stale", "remove", "redefine"])
async def test_revocation_after_connect_started_blocks_real_sender_write(app, monkeypatch, target, reason):
    """真实 sender + 假连接；覆盖 AD9910 获取代理、DAC 读取、RTMQ 建连期间撤销。"""
    manager = app.feedback_mgr
    status = app._processor.set_specs([MeasurementSpec("m")])
    await manager.add_worker(output_config(target))
    worker = manager._workers["w"]
    root = Mock()
    root.get_ad9910_service.return_value = root
    root.read.return_value = {"status": "success", "b_voltage": 1.0}
    conn = SimpleNamespace(root=root)
    release = AsyncMock()
    entered, proceed = asyncio.Event(), asyncio.Event()
    calls = 0

    async def acquire():
        nonlocal calls
        calls += 1
        if calls == (2 if isinstance(target, DACTarget) else 1):
            entered.set()
            await proceed.wait()
        return conn

    monkeypatch.setattr(worker._sender._pool, "acquire", acquire)
    monkeypatch.setattr(worker._sender._pool, "release", release)
    try:
        await manager._dispatch_snapshot(FittedSnapshot(
            source="art", device_generation=app.device_manager.status.generation,
            event_measurements={"m": 0.94}, measurement_revision=status.revision,
        ))
        await asyncio.wait_for(entered.wait(), 2)
        if reason in ("remove", "redefine"):
            # 不先运行分发循环。撤销必须在真正写入的线程里可见。
            app._processor.set_specs([] if reason == "remove" else [MeasurementSpec("m", feature="Mean")])
        elif reason == "stale":
            # 监控协程还没调度时，实际写入处也必须拒绝过期测量值。
            now = time.perf_counter() + app.device_manager.status.silence_timeout_s
            monkeypatch.setattr("scope.io.feedback_worker.time.perf_counter", lambda: now)
        else:
            app.device_manager._session.device.on_health_event(DeviceHealthEvent("stopped", 0, "no data"))
        proceed.set()
        await asyncio.wait_for(asyncio.shield(worker._consumer), 2)
        root.adjust_amplitude.assert_not_called()
        root.set_sideband.assert_not_called()
        root.set_ab.assert_not_called()
        assert release.await_count == calls
        assert not worker._trend_errors
        assert worker._next_retry_ts == 0
    finally:
        proceed.set()
        await manager.stop()


def test_failed_start_cannot_restore_permission_via_late_health(app, monkeypatch):
    failed = Device()
    monkeypatch.setattr(app.device_manager, "_art_factory", Mock(side_effect=[failed, Device(fail=True)]))
    queue = app._event_bus.subscribe("frame.raw")

    def start():
        failed.on_health_event(DeviceHealthEvent("healthy", 0, "early"))
        assert not app.device_manager.status.output_allowed
        raise RuntimeError("failed after early event")

    failed.start_acquisition = start
    result = app.device_manager.execute(ConfigChange(DeviceConfig(), default_art_params(), 1))
    assert result.outcome == "failed" and "early event" in result.message
    assert result.status.requires_attention and not queue.qsize
    failed.on_health_event(DeviceHealthEvent("healthy", 0, "late"))
    failed.emit()
    assert not app.device_manager.status.output_allowed
    assert not queue.qsize


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf])
def test_processor_rejects_nonfinite_scalars_and_invalid_windows(app, value):
    specs = [MeasurementSpec("bad", feature="Vmax"),
             MeasurementSpec("outside", feature="Vmax", channel=4),
             MeasurementSpec("empty", feature="Mean", start_ms=100),
             MeasurementSpec("good", feature="Mean", channel=1)]
    app._processor.set_specs(specs)
    queue = app._event_bus.subscribe("frame.fitted")
    frame = RawFrame(1, np.array([[value], [2.0]]), 30000)
    app._processor._process_frame(frame)
    snapshot = queue.get_nowait()
    assert snapshot.event_measurements == {"good": 2.0}
    assert set(snapshot.invalid_reasons) == {"bad", "outside", "empty"}


async def test_successful_command_requires_manual_resume_and_a_fresh_measurement(app, monkeypatch):
    """真实设备命令队列、测量线程和反馈循环，使用假采集设备和假 DAC 发送器。"""
    replacement = Device()
    monkeypatch.setattr(app.device_manager, "_art_factory", lambda **kwargs: replacement)
    sender = AsyncMock()
    monkeypatch.setattr(FeedbackWorker, "_create_sender", lambda self: sender)
    config_worker = app._config_worker
    manager = app.feedback_mgr
    app._processor.set_specs([MeasurementSpec("m", feature="Vmax")])

    async def until(predicate):
        while not predicate():
            await asyncio.sleep(0.005)

    await manager.start()
    await manager.add_worker(output_config())
    worker = manager._workers["w"]
    assert worker.status == SlotStatus.RUNNING
    config_worker.start()
    try:
        # 预检拒绝没有中断采集，继续使用原许可。
        before = app.device_manager.status
        rejected = config_worker.control.submit(default_art_params(), DeviceConfig(sample_rate=0))
        result = await asyncio.wait_for(asyncio.wrap_future(rejected.completion), 2)
        assert not result.ok and app.device_manager.status is before
        assert worker.status == SlotStatus.RUNNING

        change = config_worker.control.submit(default_art_params(), DeviceConfig(sample_rate=12000))
        result = await asyncio.wait_for(asyncio.wrap_future(change.completion), 2)
        assert result.outcome == "applied" and result.status.output_allowed
        assert result.status.generation > before.generation
        app._processor.start()  # 此时队列包含切换前的旧帧和新会话同步首帧
        await asyncio.wait_for(until(lambda: worker.last_value == 1.0), 2)
        assert worker.status == SlotStatus.PAUSED and worker.frames_processed == 0
        sender.adjust_delta.assert_not_called()
        await manager.resume_worker("w")
        sender.adjust_delta.assert_not_called()
        replacement.callback(np.array([[0.5, 0.98]]))
        await asyncio.wait_for(until(lambda: sender.adjust_delta.await_count == 1), 2)
        assert worker.frames_processed == 1
    finally:
        config_worker.stop()
        app._processor.stop()
        config_worker.join()
        await manager.stop()


def test_mock_app_saved_physical_target_displays_live_data_but_never_connects(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QApplication
    from scope.config.settings import ConfigManager

    qt = QApplication.instance() or QApplication([])
    path = tmp_path / "mock.json"
    path.write_text(json.dumps({
        "measurements": [{"tag": "m1", "channel": 0, "feature": "Vpp"}],
        "feedback_workers": [{
            "worker_id": "w1", "measurement_key": "m1",
            "pid_config": {"preset_value": 4.0, "max_error_ratio": 0},
            "target": {"type": "Ad9910Target", "ip": "127.0.0.1", "port": 1},
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(ConfigManager, "default_filepath", lambda: str(path))
    monkeypatch.setattr(ConfigManager, "load_default_measurements", lambda: [])
    monkeypatch.setattr(ConfigManager, "load_project_default_config", lambda: {})
    create = Mock(side_effect=AssertionError("unexpected outgoing feedback"))
    ping = Mock(side_effect=AssertionError("unexpected outgoing probe"))
    monkeypatch.setattr(FeedbackWorker, "_create_sender", create)
    local = ScopeApp(mock=True, rpyc_enabled=False)
    monkeypatch.setattr(local, "_ping_one_target", ping)
    local.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            qt.processEvents()
            snapshot = local.main_win.feedback_panel._last_status
            if snapshot and snapshot.workers and snapshot.workers[0].last_value is not None:
                break
            time.sleep(0.01)
        else:
            pytest.fail("No measurement reached the restored feedback card")
        status = snapshot.workers[0]
        assert status.status == "paused" and "模拟" in status.stop_reason
        assert status.last_value > 0 and not status.frames_processed
        local._startup_rpyc_ping()
        command = local._feedback_control.submit("resume", "w1")
        assert not command.completion.result(timeout=2)["ok"]
        create.assert_not_called()
        ping.assert_not_called()
    finally:
        local.stop()
        local.main_win.close()
        local.main_win.deleteLater()
    assert not local._async_thread.is_alive()


async def test_silence_pauses_real_output_without_frames_and_requires_manual_rearm(app, monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(FeedbackWorker, "_create_sender", lambda self: sender)
    manager = app.feedback_mgr
    await manager.add_worker(output_config())
    await manager.start()
    worker = manager._workers["w"]
    device = app.device_manager
    session = device._session
    now = time.perf_counter() + device.status.silence_timeout_s
    monkeypatch.setattr(session.stream, "_clock", lambda: now)
    raw = app._event_bus.subscribe("frame.raw")

    async def until(predicate):
        while not predicate():
            await asyncio.sleep(0.005)

    try:
        device.check_stream()
        monkeypatch.setattr(session.stream, "_clock", time.perf_counter)
        await asyncio.wait_for(until(lambda: worker.status == SlotStatus.PAUSED), 1)
        assert "静默断流" in worker.stop_reason and worker._pending is None
        with pytest.raises(ValueError, match="禁止输出"):
            await manager.resume_worker("w")
        session.device.emit()
        assert not raw.qsize
        device.service_recovery()
        first = raw.get_nowait()
        assert device.status.output_allowed and first.device_generation == device.status.generation
        await asyncio.wait_for(until(lambda: "手动恢复" in worker.stop_reason), 1)
        snapshot = FittedSnapshot(source="art", device_generation=first.device_generation,
                                  acquired_at=first.timestamp, event_measurements={"m": 0.99})
        await manager._dispatch_snapshot(snapshot)
        await manager.resume_worker("w")
        await manager._dispatch_snapshot(snapshot)
        sender.adjust_delta.assert_not_called()
        snapshot.acquired_at = time.perf_counter()
        await manager._dispatch_snapshot(snapshot)
        sender.adjust_delta.assert_awaited_once()
    finally:
        await manager.stop()


async def test_spec_change_pauses_only_affected_outputs_without_frames(app, monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(FeedbackWorker, "_create_sender", lambda self: sender)
    control = app._measurement_config_worker.control
    manager = app.feedback_mgr
    spec = MeasurementSpec("m")
    other = MeasurementSpec("b")
    ratio = MeasurementSpec("r", feature="Ratio", numerator_tag="m", denominator_tag="b")
    initial = app._processor.set_specs([spec, other, ratio])
    await manager.start()
    tasks = asyncio.create_task(app._measurement_config_worker.run())
    for key in ("m", "b", "r"):
        await manager.add_worker(FeedbackConfig(key, key, PidConfig(1), DACTarget("127.0.0.1")))
    m, b, r = (manager._workers[k] for k in ("m", "b", "r"))

    async def until(predicate):
        while not predicate():
            await asyncio.sleep(0.005)

    async def apply(specs, removed_tag=""):
        change = control.submit(specs, removed_tag=removed_tag)
        return (await asyncio.wait_for(asyncio.wrap_future(change.completion), 2)).status

    def snapshot(version, **values):
        return FittedSnapshot(
            source="art", device_generation=app.device_manager.status.generation,
            measurement_revision=version.revision, event_measurements=values,
        )

    try:
        # 一条正在等待同一设备锁的旧值必须在规格生效时丢弃。
        async with m._send_lock:
            await manager._dispatch_snapshot(snapshot(initial, m=0.98, r=0.99))
            assert m._pending is not None and r._pending is not None
            changed = await apply([MeasurementSpec("m", feature="Mean"), other, ratio])
            await asyncio.wait_for(until(lambda: m.status == r.status == SlotStatus.PAUSED), 2)
            assert m._pending is None and r._pending is None
            assert m.last_value is None and r.last_value is None
            assert b.status == SlotStatus.RUNNING and "测量定义" in m.stop_reason
        await asyncio.sleep(0)
        sender.adjust_delta.assert_not_called()
        await manager.resume_worker("m")
        await manager.resume_worker("r")
        obsolete = snapshot(initial, m=0.97, b=0.99)
        obsolete.invalid_reasons = {"r": "old reason"}
        app._event_bus.publish("frame.fitted", obsolete)
        await asyncio.wait_for(until(lambda: not manager._queue.qsize), 1)
        assert r.status == SlotStatus.RUNNING and m.last_value is None
        sender.adjust_delta.assert_not_called()
        await manager._dispatch_snapshot(snapshot(changed, m=0.99))
        await asyncio.wait_for(until(lambda: sender.adjust_delta.await_count == 1), 1)
        await apply([other, ratio], removed_tag="m")
        await asyncio.wait_for(until(lambda: m.status == r.status == SlotStatus.PAUSED), 1)
        with pytest.raises(ValueError, match="移除"):
            await manager.resume_worker("m")
        assert m.last_value is None and b.status == SlotStatus.RUNNING
        restored = await apply([spec, other, ratio])
        await asyncio.wait_for(until(lambda: "手动恢复" in m.stop_reason), 1)
        await manager._dispatch_snapshot(snapshot(restored, m=0.98))
        assert m.last_value == 0.98 and m.status == SlotStatus.PAUSED
        assert sender.adjust_delta.await_count == 1
        await manager.resume_worker("m")
        await manager._dispatch_snapshot(snapshot(restored, m=0.97))
        await asyncio.wait_for(until(lambda: sender.adjust_delta.await_count == 2), 1)
    finally:
        app._measurement_config_worker.stop()
        await asyncio.wait_for(tasks, 1)
        await manager.stop()


async def test_readded_identical_tag_cannot_restore_previous_armed_worker(app, monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(FeedbackWorker, "_create_sender", lambda self: sender)
    manager = app.feedback_mgr
    spec = MeasurementSpec("m")
    app._processor.set_specs([spec])
    await manager.add_worker(output_config())
    worker = manager._workers["w"]
    try:
        app._processor.set_specs([])  # 这一条状态会被容量 1 的新状态覆盖
        restored = app._processor.set_specs([spec])
        await manager._dispatch_snapshot(FittedSnapshot(
            source="art", device_generation=app.device_manager.status.generation,
            measurement_revision=restored.revision, event_measurements={"m": 0.98},
        ))
        assert worker.status == SlotStatus.PAUSED and worker.last_value == 0.98
        sender.adjust_delta.assert_not_called()
    finally:
        await manager.stop()


async def test_expired_input_cannot_run_pid_after_waiting_for_send_lock(app, monkeypatch):
    sender = AsyncMock()
    monkeypatch.setattr(FeedbackWorker, "_create_sender", lambda self: sender)
    manager = app.feedback_mgr
    await manager.add_worker(output_config())
    worker = manager._workers["w"]
    status = app.device_manager.status
    try:
        async with worker._send_lock:
            snap = FittedSnapshot(source="art", device_generation=status.generation,
                                  event_measurements={"m": 0.97})
            await manager._dispatch_snapshot(snap)
            assert worker._pending == 0.97
            now = snap.acquired_at + status.silence_timeout_s
            monkeypatch.setattr("scope.io.feedback_worker.time.perf_counter", lambda: now)
        await asyncio.wait_for(worker._consumer, 1)
        assert worker.frames_processed == 0
        sender.adjust_delta.assert_not_called()
        for bad in (None, float("inf"), float("nan"), now + 1):
            snap.acquired_at = bad
            assert not worker.accepts_frame(snap)
    finally:
        await manager.stop()


async def test_display_worker_drops_old_value_on_stall_and_ignores_queued_generation(app):
    manager = app.feedback_mgr
    await manager.add_worker(FeedbackConfig("display", "m", PidConfig(1)))
    worker = manager._workers["display"]
    await manager.start()
    original = app.device_manager.status

    async def until(predicate):
        while not predicate():
            await asyncio.sleep(0.005)

    try:
        snap = FittedSnapshot(source="art", device_generation=original.generation,
                              event_measurements={"m": 0.9})
        await manager._dispatch_snapshot(snap)
        assert worker.last_value == 0.9
        from dataclasses import replace
        app._event_bus.publish("device.status", replace(
            original, generation=original.generation + 1, state="stalled", message="no data",
        ))
        await asyncio.wait_for(until(lambda: worker.last_value is None), 1)
        await manager._dispatch_snapshot(snap)
        assert worker.last_value is None and worker.last_error is None
        assert worker.frames_processed == 1
        restored = replace(original, generation=original.generation + 2)
        app._event_bus.publish("device.status", restored)
        await asyncio.wait_for(until(lambda: manager._last_device is restored), 1)
        await manager._dispatch_snapshot(snap)
        assert worker.last_value is None
        await manager._dispatch_snapshot(replace(snap, device_generation=restored.generation))
        assert worker.last_value == 0.9 and worker.status == SlotStatus.RUNNING
    finally:
        await manager.stop()
