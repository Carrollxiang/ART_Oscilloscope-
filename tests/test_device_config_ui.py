"""Qt 离线集成。真实总线、设备线程和定时器，假采集设备不连接 ART。"""

import json
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox

from scope.config.settings import ConfigManager
from scope.hardware import DeviceHealthEvent
from scope.main import ScopeApp
from scope.model import RawFrame
from scope.runtime import ConfigResult, DeviceStatus, FittedSnapshot
from scope.ui.panels.device_panel import DevicePanel


def wait_ui(qt, predicate, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qt.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    pytest.fail("Qt 没有在限时内收到期望的状态或回执")


@pytest.fixture
def qt():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def ui(qt, monkeypatch):
    first = Mock()
    first.open.return_value = True
    art = Mock(return_value=first)
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art)
    monkeypatch.setattr(ConfigManager, "load_default_measurements", lambda: [])
    monkeypatch.setattr(ScopeApp, "_auto_load_feedback_workers", lambda self: None)
    monkeypatch.setattr(ScopeApp, "_startup_rpyc_ping", lambda self: None)
    restart = Mock()
    monkeypatch.setattr(ScopeApp, "_schedule_app_restart", restart, raising=False)
    app = ScopeApp(rpyc_enabled=False)
    bus = app._event_bus
    receipts = bus.subscribe("config.result")
    app.start()
    try:
        window = app.main_win
        wait_ui(qt, lambda: window._device_status and window._device_status.output_allowed)
        yield SimpleNamespace(
            qt=qt, app=app, window=window, panel=window.device_panel, bus=bus, art=art,
            first=first, restart=restart, receipts=receipts,
        )
    finally:
        app.stop()
        app.main_win.close()
        app.main_win.deleteLater()
        qt.processEvents()
        assert not app._config_worker._thread.is_alive()
        assert app.device_manager.status.state == "stopped"


def test_device_panel_emits_drafts_without_touching_driver(qt, monkeypatch):
    art = Mock(side_effect=AssertionError("hardware in UI"))
    monkeypatch.setattr("scope.hardware.art_device.ArtDevice", art)
    panel = DevicePanel()
    try:
        assert panel.get_config().acquisition_mode == "continuous"
        panel.spinSampleRate.setValue(12000)
        assert "6000" in panel.lblSamples.text()
        panel.editAiChannels.setText("ai4")
        assert panel.get_config().channels_enabled == [4]
        panel.editAiChannels.setText("ai2:5")
        panel.editTrigSrc.setText("ai3")
        commands = []
        panel.test_requested.connect(lambda p, cfg: commands.append(("test", p, cfg)))
        panel.config_requested.connect(lambda p, cfg: commands.append(("apply", p, cfg)))
        panel.btnTest.click()
        panel.btnApply.click()
        assert [action for action, _, _ in commands] == ["test", "apply"]
        assert all(cfg.channels_enabled == [2, 3, 4, 5] for _, _, cfg in commands)
        assert all(p["trigger_source"] == "ai3" for _, p, _ in commands)
        panel.editAiChannels.setText("oops")
        assert panel.get_config().channels_enabled == []
        art.assert_not_called()
    finally:
        panel.deleteLater()


def test_apply_without_frames_is_async_keeps_draft_and_shows_active_version(ui):
    entered, release = threading.Event(), threading.Event()

    def block():
        entered.set()
        release.wait(3)

    active = Mock()
    active.start_acquisition.side_effect = block
    ui.art.return_value = active
    ui.panel.spinSampleRate.setValue(12345)
    try:
        ui.panel.btnApply.click()
        assert entered.wait(1)
        assert "等待" in ui.panel.applyStatus.text()
        ui.panel.spinSampleRate.setValue(54321)
        wait_ui(ui.qt, lambda: ui.window._device_status.state == "starting")
        assert ui.window._device_status.active is None
        assert ui.first.close.call_count == 1
    finally:
        release.set()
    wait_ui(ui.qt, lambda: "12345" in ui.panel.activeStatus.text() and not ui.window._pending_config)
    assert ui.panel.spinSampleRate.value() == 54321
    assert "v1" in ui.panel.activeStatus.text() and "已启动" in ui.panel.applyStatus.text()
    assert ui.receipts.get_nowait().outcome == "applied"
    assert ui.app._ui_bridge.metrics["raw_emitted"] == 0


def test_file_load_no_only_changes_draft_yes_uses_same_ack_and_rollback(ui, tmp_path, monkeypatch):
    path = tmp_path / "device.json"
    monkeypatch.setattr(ConfigManager, "default_filepath", lambda: str(path))
    state = ui.panel.get_state()
    state["params"]["device_name"] = "Dev19"
    state["config"]["sample_rate"] = 40000
    path.write_text(json.dumps({"device": state}), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(path), ""))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    ui.window._load_config()
    assert ui.panel.editDeviceName.text() == "Dev19"
    assert "Dev42" in ui.panel.activeStatus.text()
    assert not ui.receipts.qsize and not ui.window._pending_config
    ui.art.assert_called_once()

    failed, restored = Mock(), Mock()
    failed.open.return_value = False
    ui.art.side_effect = [failed, restored]
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    ui.window._load_config()
    wait_ui(ui.qt, lambda: "未生效" in ui.panel.applyStatus.text())
    receipt = ui.receipts.get_nowait()
    assert receipt.change_id == 1 and not receipt.ok and receipt.outcome == "restored"
    assert "Dev42" in ui.panel.activeStatus.text() and ui.panel.editDeviceName.text() == "Dev19"
    assert ui.art.call_args_list[1].kwargs["device_name"] == "Dev19"
    assert ui.art.call_args_list[2].kwargs["device_name"] == "Dev42"
    ui.panel.editAiChannels.setText("invalid")
    ui.panel.btnApply.click()
    wait_ui(ui.qt, lambda: "配置无效" in ui.panel.applyStatus.text())
    assert ui.receipts.get_nowait().change_id == 2
    assert ui.art.call_count == 3


def test_diagnostics_return_on_qt_timer_even_if_no_frames(ui):
    ui.panel.spinTimeout.setValue(0.1)
    ui.panel.btnTest.click()
    assert not ui.panel.btnTest.isEnabled()
    wait_ui(ui.qt, lambda: ui.panel.btnTest.isEnabled())
    assert "超时" in ui.panel.testStatus.text()
    assert ui.receipts.get_nowait().outcome == "test_failed"
    assert ui.window._device_status.output_allowed and not ui.window._pending_config
    ui.art.assert_called_once()


def test_busy_ui_recovers_own_result_after_observer_overflow_and_ignores_older_ack(ui):
    second = Mock()
    ui.art.return_value = second
    ui.panel.spinSampleRate.setValue(12000)
    ui.panel.btnApply.click()
    # 刻意不处理 Qt 事件，等设备线程完成后挤掉 config.result 的观察队列记录。
    result = ui.receipts.get(timeout=2)
    assert result.ok
    for i in range(40):
        ui.bus.publish("config.result", ConfigResult(i + 2, "other", "apply", "failed", "无关", None))
    wait_ui(ui.qt, lambda: not ui.window._pending_config)
    assert "已启动" in ui.panel.applyStatus.text()
    ui.panel.editAiChannels.setText("invalid")
    ui.panel.btnApply.click()
    wait_ui(ui.qt, lambda: "配置无效" in ui.panel.applyStatus.text())
    ui.bus.publish("config.result", result)
    ui.app._ui_bridge.poll_status()
    assert "配置无效" in ui.panel.applyStatus.text()


def test_health_clears_stale_frames_and_prompts_without_restart(ui):
    generation = ui.window._device_status.generation
    raw = RawFrame(1, np.ones((1, 2)), 30000, source="art", device_generation=generation)
    ui.bus.publish("frame.raw", raw)
    wait_ui(ui.qt, lambda: ui.window._latest_frame is raw)
    failed = Mock()
    failed.open.return_value = False
    ui.art.side_effect = [failed]
    ui.first.on_health_event(DeviceHealthEvent("stopped", 0, "read failed", "original trace"))
    wait_ui(ui.qt, lambda: ui.window._device_status.requires_attention)
    assert ui.window._latest_frame is None and ui.window._latest_fitted is None
    assert ui.window._hardware_fault_dialog and not ui.window._hardware_fault_dialog.isModal()
    assert "read failed" in ui.window._hardware_fault_dialog.text()
    ui.first.on_health_event(DeviceHealthEvent("healthy", 0, "late"))
    ui.bus.publish("device.status", DeviceStatus(generation, "art", "healthy", "old"))
    ui.app._ui_bridge.poll_status()
    assert ui.window._device_status.state == "error"
    assert ui.panel.btnRetry.isEnabled() and ui.art.call_count == 2
    ui.restart.assert_not_called()


def test_full_device_queue_reports_rejection_without_late_result_overwrite(ui):
    entered, release = threading.Event(), threading.Event()

    def stalled_start():
        entered.set()
        release.wait(3)

    active = Mock()
    active.start_acquisition.side_effect = stalled_start
    ui.art.return_value = active
    try:
        ui.panel.btnApply.click()
        assert entered.wait(1)
        ui.panel.editAiChannels.setText("invalid")
        for _ in range(9):  # 前 8 条排队，最后一条立即拒绝
            ui.panel.btnApply.click()
        message = ui.panel.applyStatus.text()
        assert "#10" in message and "队列已满" in message
        assert not ui.window._pending_config
    finally:
        release.set()
    wait_ui(ui.qt, lambda: ui.receipts.qsize == 10 and "v1" in ui.panel.activeStatus.text())
    ui.app._ui_bridge.poll_status()
    assert ui.panel.applyStatus.text() == message
    assert ui.app._config_worker.metrics["changes_applied"] == 1
    assert ui.art.call_count == 2


def test_stalled_without_frames_clears_display_and_never_requests_restart(ui, monkeypatch):
    manager = ui.app.device_manager
    session = manager._session
    generation = manager.status.generation
    ui.bus.publish("frame.raw", RawFrame(1, np.ones((1, 4)), 30_000, source="art", device_generation=generation))
    wait_ui(ui.qt, lambda: ui.window._latest_frame is not None)
    replacement = Mock()
    replacement.open.return_value = True
    ui.art.side_effect = [replacement]
    now = time.perf_counter() + manager.status.silence_timeout_s
    monkeypatch.setattr(session.stream, "_clock", lambda: now)
    wait_ui(ui.qt, lambda: ui.window._device_status.state == "recovering" and ui.art.call_count == 2)
    assert ui.window._latest_frame is None and ui.window._latest_fitted is None
    assert "恢复中" in ui.panel.activeStatus.text()
    assert manager.metrics["stalls"] == 1
    ui.restart.assert_not_called()


def test_deletion_burst_converges_and_clears_plot_legend_without_frames(ui):
    panel = ui.window.measure_panel
    chart = ui.window.mini_chart
    worker = ui.app._measurement_config_worker
    wait_ui(ui.qt, lambda: panel._pending_change is None)
    applied_before = worker.metrics["changes_applied"]
    panel.set_config([{"tag": f"m{i}", "channel": 0} for i in range(13)])
    wait_ui(ui.qt, lambda: panel._pending_change is None and
            len(ui.window._measurement_status.tag_versions) == 13)
    assert worker.metrics["changes_applied"] == applied_before + 1
    initial = ui.window._measurement_status
    stale = FittedSnapshot(
        source="art", device_generation=ui.window._device_status.generation,
        measurement_revision=initial.revision, event_measurements={tag: 1.0 for tag in initial.tag_versions},
    )
    ui.bus.publish("frame.fitted", stale)
    ui.app._ui_bridge.poll()
    ui.window._flush_ui()
    chart.add_data(stale.event_measurements)
    chart._refresh()
    assert len(chart._curves) == len(chart._legend.items) == len(chart.plot.listDataItems()) == 13

    # 确定性地使删除量超过实际的 8 槽订阅容量，同时没有采集帧。
    entered, release = threading.Event(), threading.Event()

    def hold_worker():
        entered.set()
        release.wait(3)

    ui.app._async_loop.call_soon_threadsafe(hold_worker)
    assert entered.wait(1)
    changes = []
    try:
        for row in list(panel._rows):
            panel._on_remove(row)
            changes.append(panel._pending_change)
        assert worker.metrics["queue_size"] == 8
        assert worker.metrics["outcomes"]["superseded"] == 5
    finally:
        release.set()
    wait_ui(ui.qt, lambda: panel._pending_change is None and not ui.window._measurement_status.tag_versions)
    assert all(c.completion.done() for c in changes)
    assert changes[-1].completion.result().ok
    assert "已移除 m12" in panel.command_status.text()
    assert not chart._data.keys() and not chart._curves and not chart._legend.items
    assert not chart.plot.listDataItems() and not chart._display_names
    assert ui.window._latest_fitted is None and not ui.app._processor._specs
    ui.bus.publish("frame.fitted", stale)
    ui.app._ui_bridge.poll()
    ui.window._flush_ui()
    assert not chart._data.keys() and ui.window._latest_fitted is None
    assert ui.app._ui_bridge.metrics["raw_emitted"] == 0


def test_measurement_ui_receipt_fallback_draft_and_retry(ui):
    panel = ui.window.measure_panel
    wait_ui(ui.qt, lambda: panel._pending_change is None)
    panel.set_config([{"tag": "a"}, {"tag": "a"}])
    rejected = panel._pending_change.completion.result(timeout=1)
    assert rejected.outcome == "invalid"
    ui.window._flush_ui()
    assert "重复" in panel.command_status.text() and not panel.retry_button.isHidden()
    panel.retry_button.click()
    wait_ui(ui.qt, lambda: panel._pending_change is None)
    assert not panel.retry_button.isHidden() and "重复" in panel.command_status.text()
    panel._on_remove(panel._rows[-1])  # 重复 tag 仍存在，提交修正后的整份规格
    own = panel._pending_change.completion.result(timeout=1)
    assert own.ok and own.action == "replace"
    # 压满结果广播队列，再由 Qt 刷新从自己的句柄找回最新终态。
    for _ in range(40):
        ui.bus.publish("measurement.result", rejected)
    ui.app._ui_bridge.poll_status()
    assert panel._pending_change is not None
    ui.window._flush_ui()
    assert panel._pending_change is None and panel.retry_button.isHidden()
    assert f"#{own.change_id}" in panel.command_status.text() and "已应用 1 项" in panel.command_status.text()
    panel.show_result(rejected)
    assert "已应用 1 项" in panel.command_status.text()
    panel.add_row(name="incomplete", meas_key="Ratio", stable_tag="draft")
    wait_ui(ui.qt, lambda: panel._pending_change is None)
    assert "跳过 1 项草稿" in panel.command_status.text()
    assert "draft" in panel.command_status.toolTip()
    assert set(ui.window._measurement_status.tag_versions) == {"a"}


def test_batch_replace_preserves_unrelated_history_and_invalidates_ratio(ui):
    panel = ui.window.measure_panel
    chart = ui.window.mini_chart
    rows = [{"tag": "r", "feature": "Ratio", "numerator_tag": "a", "denominator_tag": "b"},
            {"tag": "a", "feature": "Mean"}, {"tag": "b", "feature": "Vpp"}]
    panel.set_config(rows)
    wait_ui(ui.qt, lambda: panel._pending_change is None)
    assert set(ui.window._measurement_status.tag_versions) == {"a", "b", "r"}
    chart.add_data({"a": 0.3, "b": 0.6, "r": 0.5})
    panel.set_config([rows[0], {"tag": "a", "feature": "Vmax"}, rows[2]])
    wait_ui(ui.qt, lambda: panel._pending_change is None and chart._data.keys() == ["b"])
    assert chart._data.trace("b")[1].tolist() == [0.6]
    before = ui.app._measurement_config_worker.metrics["changes_applied"]
    panel.clear_all()
    wait_ui(ui.qt, lambda: panel._pending_change is None and not chart._data.keys())
    assert ui.app._measurement_config_worker.metrics["changes_applied"] == before + 1
    assert "已应用 0 项" in panel.command_status.text()


def test_raw_only_refresh_does_not_repeat_last_measurement(ui):
    window = ui.window
    wait_ui(ui.qt, lambda: window._measurement_status is not None)
    generation = window._device_status.generation
    status = window._measurement_status
    tag = next(iter(status.tag_versions))
    fitted = FittedSnapshot(source="art", device_generation=generation,
                            measurement_revision=status.revision, event_measurements={tag: 0.3})
    window._on_ui_fitted(fitted)
    window._flush_ui()
    window._on_ui_raw_frame(RawFrame(2, np.ones((1, 4)), 30_000, source="art",
                                     device_generation=generation))
    window._flush_ui()
    assert window.mini_chart._data.trace(tag)[1].tolist() == [0.3]
