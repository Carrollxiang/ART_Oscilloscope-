"""平台诊断仅告警：同窗计算、有效反馈值与后台日志。Qt 面板行为由 Web 测试承接。"""
import numpy as np
import pytest

from scope.model import RawFrame
from scope.runtime import EventBus, MeasurementProcessor, MeasurementSpec


def calculate(data, **options):
    bus = EventBus()
    bus.register_topic("frame.raw")
    bus.register_topic("frame.fitted")
    queue = bus.subscribe("frame.fitted")
    spec = MeasurementSpec(tag="platform", feature="Mean", plateau_check=True,
                           start_ms=2, end_ms=6, **options)
    processor = MeasurementProcessor(bus, [spec, MeasurementSpec(tag="base", feature="Mean"),
        MeasurementSpec(tag="ratio", feature="Ratio", numerator_tag="platform", denominator_tag="base")])
    frame = RawFrame(sequence_num=12, data=np.array([data], dtype=float), sample_rate=1000)
    processor._process_frame(frame)
    return queue.get_nowait(), frame


def test_same_window_excludes_outside_edges_and_retains_feedback_value():
    snap, _ = calculate([0, 0, 1, 1, 1, 1, 4, 4])
    q = snap.plateau_quality["platform"]
    assert (q.mean, q.vpp, q.sample_count, q.start_ms, q.end_ms) == (1, 0, 4, 2, 6)
    assert not q.exceeded
    assert snap.get("platform") == 1


def test_exceeded_is_warning_and_ratio_still_valid(caplog):
    snap, _ = calculate([1, 1, 1, 1, 2, 2, 1, 1])
    assert snap.plateau_quality["platform"].exceeded
    assert snap.get("platform") == 1.5
    assert snap.get("ratio") is not None
    assert not snap.invalid_reasons
    assert "反馈继续" in caplog.text
    assert "seq=12" in caplog.text


async def test_exceeded_mean_reaches_running_feedback_worker():
    from scope.io.feedback_manager import FeedbackManager
    from scope.io.feedback_worker import FeedbackConfig
    from scope.runtime.pid_controller import PidConfig
    from scope.model.enums import SlotStatus
    snap, _ = calculate([1, 1, 1, 1, 2, 2, 1, 1])
    manager = FeedbackManager()
    try:
        await manager.add_worker(FeedbackConfig(
            worker_id="plateau-worker", measurement_key="platform",
            pid_config=PidConfig(preset_value=1.5)), publish=False)
        await manager._dispatch_snapshot(snap)
        worker = manager._workers["plateau-worker"]
        assert worker.status == SlotStatus.RUNNING
        assert worker.frames_processed == 1
        assert worker.last_value == 1.5
    finally:
        await manager.stop()


@pytest.mark.parametrize("data", [[1] * 4, [1, 1, 1, float("nan"), 1, 1, 1]])
def test_bad_input_remains_invalid(data):
    snap, _ = calculate(data)
    assert snap.get("platform") is None
    assert "platform" in snap.invalid_reasons
    assert "ratio" in snap.invalid_reasons


def test_zero_mean_uses_absolute_tolerance():
    snap, _ = calculate([0, 0, -.002, .002, -.002, .002, 0], plateau_abs_v=.01)
    assert snap.plateau_quality["platform"].limit == .01
    assert not snap.plateau_quality["platform"].exceeded


@pytest.mark.parametrize("options", [{"plateau_abs_v": -1}, {"plateau_rel": float("nan")},
                                     {"plateau_rel": float("inf")}, {"plateau_check": "yes"}])
def test_reject_bad_thresholds(options):
    with pytest.raises(ValueError):
        MeasurementSpec(tag="m", **options)


def test_background_log_is_persisted_and_closed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    bus = EventBus()
    bus.register_topic("frame.raw")
    bus.register_topic("frame.fitted")
    queue = bus.subscribe("frame.fitted")
    processor = MeasurementProcessor(bus, [MeasurementSpec(
        tag="persisted", feature="Mean", plateau_check=True)])
    try:
        processor.start()
        bus.publish("frame.raw", RawFrame(sequence_num=42, data=np.array([[1., 2.]]), sample_rate=1000))
        assert queue.get(timeout=2).plateau_quality["persisted"].exceeded
    finally:
        processor.stop()
    text = (tmp_path / "logs/plateau.log").read_text(encoding="utf-8")
    assert "tag=persisted" in text and "seq=42" in text
    assert processor._plateau_file is None
