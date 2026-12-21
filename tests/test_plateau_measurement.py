"""平台诊断仅告警：同窗计算、有效反馈值保留、UI 锁定和双向定位。"""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PyQt6.QtWidgets import QApplication, QWidget

from scope.model import RawFrame
from scope.runtime import EventBus, MeasurementProcessor, MeasurementSpec
from scope.ui.panels.measurement_panel import MeasurementPanel
from scope.ui.waveform_view import WaveformView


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


@pytest.fixture
def linked_ui():
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    plot_parent = QWidget()
    panel = MeasurementPanel(parent, initial_measurements=[dict(
        tag="platform", name="平台", feature="Mean", channel=0,
        start_ms=2, end_ms=6, plateau_check=True, plateau_abs_v=.02, plateau_rel=.1)])
    view = WaveformView(plot_parent)
    panel.on_visual_changed = lambda: view.set_measurements(panel._rows)
    panel.on_selection = view.select_measurement
    view.on_measurement_selected = panel.select_measurement
    view.on_window_changed = panel.apply_window
    view.set_measurements(panel._rows)
    yield panel, view
    if panel._warning_dialog:
        panel._warning_dialog.close()
    parent.close()
    plot_parent.close()
    app.processEvents()


def test_locked_edit_commit_and_reverse_selection(linked_ui):
    panel, view = linked_ui
    row = panel._rows[0]
    region, label = view._measurement_items["platform"]
    assert not region.movable
    assert not row.start_spin.isEnabled()
    label.select_callback()
    assert panel.selected_tag == "platform"
    row.edit_button.setChecked(True)
    region, _ = view._measurement_items["platform"]
    assert region.movable
    region.setRegion((.003, .007))
    assert row.get_start_time() == 3
    assert row.get_end_time() == 7
    row.edit_button.setChecked(False)
    panel.apply_window("platform", 4, 8)
    assert row.get_start_time() == 3


def test_locate_zoom_and_config_roundtrip(linked_ui):
    panel, view = linked_ui
    before = view.plot_widget.viewRange()[0]
    panel.select_measurement("platform", False)
    assert view.plot_widget.viewRange()[0] == before
    panel.select_measurement("platform", True)
    assert view.plot_widget.viewRange()[0][1] < .02
    config = panel.get_measurement_specs()
    panel.set_config(config)
    spec = panel._runtime_spec_from_item(panel.get_measurement_specs()[0])
    assert spec.plateau_check and spec.plateau_abs_v == .02 and spec.plateau_rel == .1


def test_warning_nonmodal_throttled_and_frame_identity(linked_ui):
    panel, view = linked_ui
    snap, frame = calculate([1, 1, 1, 1, 2, 2, 1, 1])
    panel.update_from_fitted(snap)
    dialog = panel._warning_dialog
    assert dialog is not None and not dialog.isModal()
    panel.update_from_fitted(snap)
    assert panel._warning_dialog is dialog
    panel.select_measurement("platform")
    view.update_measurement_result(frame, snap)
    assert "Vpp" in view._measurement_items["platform"][1].toPlainText()
    panel.select_measurement("platform", True)
    assert "Vpp" in view._measurement_items["platform"][1].toPlainText()
    frame.sequence_num += 1
    view.update_measurement_result(frame, snap)
    assert "等待本帧结果" in view._measurement_items["platform"][1].toPlainText()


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


def test_bridge_preserves_received_warning_when_latest_frame_is_normal(linked_ui):
    from dataclasses import replace
    from scope.runtime import create_runtime_bus
    from scope.ui.ui_bridge import UIBridge
    bus = create_runtime_bus()
    bridge = UIBridge(bus)
    warnings, fitted = [], []
    bridge.signal_plateau_warning.connect(warnings.append)
    bridge.signal_fitted.connect(fitted.append)
    abnormal, _ = calculate([1, 1, 1, 1, 2, 2, 1, 1])
    normal = replace(abnormal, sequence_num=13, plateau_quality={})
    try:
        bus.publish("frame.fitted", abnormal)
        bus.publish("frame.fitted", normal)
        bridge.poll()
        assert warnings == [abnormal]
        assert fitted == [normal]
    finally:
        bridge.stop()
