"""真实 Qt 窗口、EventBus、命令消费者、采集及测量线程的离线系统回归。"""

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QFileDialog, QMessageBox, QPushButton

from scripts import art_acceptance
from scope.config.settings import ConfigManager
from scope.io.feedback_worker import FeedbackWorker
from scope.main import ScopeApp
from scope.runtime import MeasurementConfigWorker
from scope.ui.panels.feedback_panel import FeedbackDialog, PidEditDialog

pytestmark = pytest.mark.e2e


def wait(qt, predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qt.processEvents()
        if predicate():
            return
        time.sleep(0.005)
    pytest.fail(f"等待界面/事件超时 {predicate!r}")


def worker(worker_id="w0", *, target=None):
    return {"worker_id": worker_id, "measurement_key": "signal",
            "pid_config": {"preset_value": 2.1, "max_error_ratio": 0.3}, "target": target}


def project(*workers):
    return {
        "measurements": [{"tag": "signal", "name": "原始读数", "feature": "Vpp", "channel": 0}],
        "feedback_workers": list(workers),
    }


@pytest.fixture
def launch(tmp_path, monkeypatch, bench):
    """隔离两个默认配置入口、监听器、目标探测、重启和外部写入。"""
    qt = QApplication.instance() or QApplication([])
    user = tmp_path / "user.json"
    default = tmp_path / "project.json"
    save = tmp_path / "saved.json"
    warnings = []
    sender = AsyncMock()
    create = Mock(return_value=sender)
    ping, restart = Mock(), Mock()
    monkeypatch.setattr(ConfigManager, "default_filepath", lambda: str(user))
    monkeypatch.setattr(ConfigManager, "_project_default_path", default)
    monkeypatch.setattr(FeedbackWorker, "_create_sender", lambda _worker: create())
    monkeypatch.setattr(ScopeApp, "_ping_one_target", ping)
    monkeypatch.setattr(ScopeApp, "_schedule_app_restart", restart, raising=False)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.No)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (str(save), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (str(save), ""))
    apps = []

    def start(config, *, mock=True, defaults=None):
        if config is not None:
            user.write_text(json.dumps(config), encoding="utf-8")
        default.write_text(json.dumps(defaults or {}), encoding="utf-8")
        app = ScopeApp(mock=mock, rpyc_enabled=False)
        apps.append(app)
        commands = []
        app._event_bus.subscribe("feedback.worker.command", on_publish=commands.append)
        app.start()
        window = app.main_win
        wait(qt, lambda: window._device_status and window._device_status.state in ("healthy", "simulating"))
        panel = window.feedback_panel

        def status():
            return panel._last_status.workers[0] if panel._last_status and panel._last_status.workers else None

        return SimpleNamespace(
            qt=qt, app=app, window=window, measurements=window.measure_panel, status=status,
            panel=panel, commands=commands, sender=sender, create=create, saved=save,
            warnings=warnings, user=user, bench=bench,
        )

    try:
        yield start
    finally:
        bench.gate.set()
        for app in apps:
            app.stop()
            app.main_win.close()
            app.main_win.deleteLater()
            qt.processEvents()
            assert app.device_manager.status.state == "stopped"
            assert not app._config_worker.is_alive and not app._processor.is_running
            assert not app._async_thread.is_alive()
            assert app._async_loop.is_closed()
            assert not app._feedback_control._pending
        restart.assert_not_called()
        assert all(t.closed for t in bench.tasks)
        assert not any(t.name == "sim-trigger" for t in threading.enumerate())


def accept_dialog(qt, click, dialog_type, *, preset, kp):
    """进入真实模态事件循环后填写表单并点击确定按钮。"""
    seen = []

    def fill():
        dlg = qt.activeModalWidget()
        if not isinstance(dlg, dialog_type):
            if dlg:
                dlg.reject()
            return
        seen.append(type(dlg))
        if isinstance(dlg, FeedbackDialog):
            dlg._meas_key.setCurrentIndex(dlg._meas_key.findData("signal"))
            dlg._chain_combo.setCurrentIndex(0)
        dlg._preset.setValue(preset)
        dlg._kp.setValue(kp)
        box = dlg.findChild(QDialogButtonBox)
        box.button(QDialogButtonBox.StandardButton.Ok).click()
        if dlg.isVisible():
            dlg.reject()

    QTimer.singleShot(0, fill)
    click()
    assert seen == [dialog_type]


def test_simulator_ui_add_edit_pause_save_remove_and_restore(launch):
    r = launch(project())
    wait(r.qt, lambda: r.window._measurement_status is not None and r.commands
         and r.commands[-1].completion.done() and r.window._latest_fitted is not None)
    button = next(b for b in r.panel.findChildren(QPushButton) if "添加反馈" in b.text())
    accept_dialog(r.qt, button.click, FeedbackDialog, preset=2.0, kp=0.1)
    wait(r.qt, lambda: r.status() and r.status().frames_processed > 0)
    assert r.status().measurement_key == "signal" and r.status().status == "running"
    card = r.panel._card_widgets[r.status().worker_id]
    row = r.measurements._rows[0]
    wait(r.qt, lambda: row._last_value is not None and row._last_value == r.status().last_value)
    assert card._value_label.text() == f"{row._last_value:.4f}"
    card._pause_btn.click()
    wait(r.qt, lambda: r.status().status == "paused")
    paused_count = r.status().frames_processed
    paused_value = r.status().last_value
    wait(r.qt, lambda: r.status().last_value != paused_value)
    assert r.status().frames_processed == paused_count
    card._resume_btn.click()
    wait(r.qt, lambda: r.status().status == "running" and r.status().frames_processed > paused_count)
    accept_dialog(r.qt, card._edit_btn.click, PidEditDialog, preset=1.05, kp=0.02)
    wait(r.qt, lambda: r.status().preset_value == 1.05 and r.status().kp == 0.02)

    row.meas_combo.setCurrentIndex(row.meas_combo.findData("Vmax"))
    row.start_spin.setValue(2.0)
    row.end_spin.setValue(50.0)
    change = r.measurements.latest_change
    wait(r.qt, lambda: change.completion.done() and r.window._latest_fitted is not None
         and r.window._latest_fitted.measurement_revision == change.completion.result().status.revision
         and r.status().last_value is not None and r.status().last_value == row._last_value)
    assert r.window._latest_fitted.get("signal") == row._last_value
    r.window._save_config()
    saved = ConfigManager.load_json(r.saved)
    assert saved["measurements"][0]["feature"] == "Vmax"
    assert saved["measurements"][0]["start_ms"] == 2.0
    assert saved["measurements"][0]["end_ms"] == 50.0
    assert saved["feedback_workers"][0]["pid_config"]["preset_value"] == 1.05
    assert saved["feedback_workers"][0]["target"] is None
    assert saved["device"]["config"]["record_length"] == 15000
    card._remove_btn.click()
    wait(r.qt, lambda: r.status() is None and not r.panel._card_widgets)
    r.measurements.clear_all()
    wait(r.qt, lambda: not r.window._measurement_status.tag_versions)
    r.window._load_config()
    wait(r.qt, lambda: r.status() and r.status().frames_processed > 0)
    assert r.status().kp == 0.02 and r.status().measurement_key == "signal"
    assert r.measurements.get_measurement_specs() == saved["measurements"]
    assert [c.action for c in r.commands] == [
        "load_batch", "add", "pause", "resume", "update_pid", "remove", "load_batch",
    ]
    assert all(c.completion.result(timeout=0.5)["ok"] for c in r.commands)
    assert not r.warnings and not r.bench.tasks
    r.create.assert_not_called()
    assert art_acceptance.main(["--config", str(r.saved)]) == 0
    assert not r.bench.tasks


def test_explicit_empty_feedback_does_not_restore_default_targets(launch):
    r = launch(project(), defaults=project(worker("default")))
    wait(r.qt, lambda: r.commands and r.commands[0].completion.done())
    assert r.commands[0].config_list == []
    assert r.status() is None and not r.panel._card_widgets
    r.create.assert_not_called()


@pytest.fixture
def measurement_gate(monkeypatch):
    gate = threading.Event()
    real_run = MeasurementConfigWorker.run

    async def delayed(self):
        while not gate.is_set():
            await asyncio.sleep(0.005)
        await real_run(self)

    monkeypatch.setattr(MeasurementConfigWorker, "run", delayed)
    try:
        yield gate
    finally:
        gate.set()


@pytest.mark.parametrize("origin", ["startup", "file"])
def test_restore_waits_for_matching_measurement_receipt_without_frames(launch, measurement_gate, origin, bench):
    data = project(worker())
    if origin == "file":
        initial = {"measurements": [{"tag": "other", "feature": "Mean"}]}
    else:
        initial = data
    bench.gate.clear()
    r = launch(initial, mock=False)
    if origin == "file":
        r.saved.write_text(json.dumps(data), encoding="utf-8")
        r.window._load_config()
    change = r.measurements.latest_change
    start = time.monotonic()
    wait(r.qt, lambda: time.monotonic() - start > 0.6)
    assert not change.completion.done() and not r.commands
    measurement_gate.set()
    wait(r.qt, lambda: r.status() is not None and r.status().status == "running")
    assert r.window._latest_fitted is None and r.status().frames_processed == 0
    assert len(r.commands) == 1
    assert r.commands[0].expected_measurement_revision == change.completion.result().status.revision
    assert r.status().measurement_key == "signal"
    assert not r.warnings


def test_invalid_measurement_or_worker_batch_keeps_previous_feedback(launch):
    r = launch(project(worker("previous")))
    wait(r.qt, lambda: r.status() and r.status().worker_id == "previous")
    bad = project(worker("replacement"))
    bad["measurements"] *= 2
    r.saved.write_text(json.dumps(bad), encoding="utf-8")
    r.window._load_config()
    wait(r.qt, lambda: "未加载反馈" in r.window.statusBar().currentMessage())
    assert len(r.commands) == 1 and r.status().worker_id == "previous"
    malformed = project(worker("new"), worker("new"))
    r.saved.write_text(json.dumps(malformed), encoding="utf-8")
    r.window._load_config()
    wait(r.qt, lambda: r.warnings)
    assert "重复" in r.warnings[-1]
    assert not r.commands[-1].completion.result()["ok"]
    assert r.status().worker_id == "previous"
    assert r.app.feedback_mgr.get_config()[0]["worker_id"] == "previous"


def set_mode(panel, mode):
    panel.cmbSampleMode.setCurrentIndex(panel.cmbSampleMode.findData(mode.upper()))
    panel.spinSampleRate.setValue(12000)
    panel.spinDuration.setValue(0.1)
    panel.spinTimeout.setValue(0.3)
    panel.chkTrig.setChecked(True)
    panel.editTrigSrc.setText("ai12")
    panel.btnApply.click()


def test_art_ui_reconfigure_stall_recover_and_rollback_keep_output_disarmed(launch, bench):
    target = {"type": "DACTarget", "ip": "127.0.0.1", "port": 18863}
    r = launch(project(worker(target=target)), mock=False)
    r.sender.adjust_delta.return_value = True
    panel = r.window.device_panel
    results = []
    r.app._event_bus.subscribe("config.result", on_publish=results.append)

    def has_reading():
        return (r.status() and r.status().last_value == 2.0
                and r.measurements._rows[0]._last_value == 2.0
                and r.window._latest_fitted is not None
                and r.window._latest_fitted.device_generation == r.window._device_status.generation)

    def resume():
        sent = r.sender.adjust_delta.await_count
        r.panel._card_widgets["w0"]._resume_btn.click()
        wait(r.qt, lambda: r.status().status == "running" and r.sender.adjust_delta.await_count > sent)

    wait(r.qt, has_reading)
    assert r.status().status == "paused"
    r.create.assert_not_called()
    original = r.window._device_status
    assert original.output_allowed and original.active.acquisition_mode == "continuous"
    resume()
    set_mode(panel, "finite")
    wait(r.qt, lambda: results and r.window._device_status is results[-1].status
         and has_reading() and r.status().status == "paused")
    active = results[0].status
    assert results[0].outcome == "applied" and active.generation > original.generation
    assert active.config_revision == 1 and active.active.record_length == 1200
    assert r.window._latest_frame.data.shape == (16, 1200)
    assert "有限" in panel.activeStatus.text()
    sent = r.sender.adjust_delta.await_count
    panel.btnTest.click()
    wait(r.qt, lambda: len(results) == 2 and panel.btnTest.isEnabled())
    assert results[1].outcome == "test_passed" and results[1].status is active
    assert r.sender.adjust_delta.await_count == sent
    resume()

    bench.gate.clear()  # DONE 已到，读操作卡住，无异常也无帧
    wait(r.qt, lambda: r.window._device_status.state in ("stalled", "starting", "recovering")
         and r.status().status == "paused" and r.status().last_value is None)
    stalled = r.window._device_status
    assert stalled.generation > active.generation
    assert r.window._latest_frame is r.window._latest_fitted is None
    assert r.measurements._rows[0]._last_value is None
    assert r.app.device_manager.metrics["stalls"] == 1
    sent = r.sender.adjust_delta.await_count
    bench.gate.set()
    wait(r.qt, lambda: r.window._device_status.output_allowed and has_reading())
    recovered = r.window._device_status
    assert recovered.generation > stalled.generation and recovered.config_revision == 1
    assert r.status().status == "paused" and r.sender.adjust_delta.await_count == sent
    resume()

    bench.fail_next_mode = "continuous"
    set_mode(panel, "continuous")
    wait(r.qt, lambda: len(results) == 3 and r.window._device_status.output_allowed
         and r.status().status == "paused" and has_reading() and not r.window._pending_config)
    restored = r.window._device_status
    assert results[-1].outcome == "restored" and not results[-1].ok
    assert restored.generation > recovered.generation and restored.config_revision == 1
    assert restored.active == active.active and r.app.device_manager.metrics["stalls"] == 1
    assert "未生效" in panel.applyStatus.text() and "有限" in panel.activeStatus.text()
    assert panel.get_config().acquisition_mode == "continuous"
    sent = r.sender.adjust_delta.await_count
    sequence = r.window._latest_fitted.sequence_num
    wait(r.qt, lambda: r.window._latest_fitted.sequence_num > sequence)
    assert r.sender.adjust_delta.await_count == sent
    assert not r.warnings


def test_art_ui_waiting_for_external_trigger_is_not_a_stall(launch, bench):
    bench.signal = False
    r = launch(project(), mock=False)
    set_mode(r.window.device_panel, "finite")
    wait(r.qt, lambda: r.window._device_status.config_revision == 1
         and r.app.device_manager.metrics.get("phase") == "waiting_trigger")
    waiting = r.window._device_status
    start = time.monotonic()
    wait(r.qt, lambda: time.monotonic() - start > waiting.silence_timeout_s)
    assert r.window._device_status is waiting and waiting.output_allowed
    assert r.app.device_manager.metrics["stalls"] == 0
    assert r.window._latest_fitted is None
    bench.signal = True
    bench.tasks[-1].done(None, 0, None)
    wait(r.qt, lambda: r.window._latest_fitted and r.window._latest_fitted.get("signal") == 2.0)
    assert r.window._device_status is waiting


@pytest.mark.parametrize("newer", ["edit", "file", "manual"])
def test_newer_intent_cancels_unsent_startup_restoration(launch, measurement_gate, newer):
    r = launch(project(worker("older")))
    assert r.window._pending_feedback_load and not r.commands
    if newer == "edit":
        r.measurements._rows[0].meas_combo.setCurrentIndex(
            r.measurements._rows[0].meas_combo.findData("Mean")
        )
    elif newer == "file":
        r.saved.write_text(json.dumps({"measurements": []}), encoding="utf-8")
        r.window._load_config()
    else:
        button = next(b for b in r.panel.findChildren(QPushButton) if "添加反馈" in b.text())
        accept_dialog(r.qt, button.click, FeedbackDialog, preset=2.0, kp=0.1)
    wait(r.qt, lambda: r.window._pending_feedback_load is None)
    if newer != "file":
        assert "取消本次反馈加载" in r.window.statusBar().currentMessage()
    measurement_gate.set()
    command = r.measurements.latest_change
    wait(r.qt, lambda: command.completion.done() and r.window._measurement_status is not None
         and r.window._measurement_status.revision == command.completion.result().status.revision)
    if newer == "manual":
        wait(r.qt, lambda: r.status() and r.status().frames_processed > 0)
        assert [c.action for c in r.commands] == ["add"]
        assert r.status().worker_id != "older"
    else:
        assert not r.commands and r.status() is None


def test_gui_export_preflight_and_explicit_file_apply_use_the_same_plan(launch, monkeypatch, bench):
    r = launch(project(worker()), mock=False)
    wait(r.qt, lambda: r.status() and r.status().frames_processed)
    panel = r.window.device_panel
    original = r.window._device_status
    panel.cmbSampleMode.setCurrentIndex(panel.cmbSampleMode.findData("FINITE"))
    panel.spinSampleRate.setValue(12000)
    panel.spinDuration.setValue(0.1)
    panel.spinTimeout.setValue(0.4)
    r.window._save_config()
    exported = r.saved.read_bytes()
    plan = art_acceptance.load_plan(r.saved)
    assert plan[0].config.acquisition_mode == "finite"
    assert art_acceptance.main(["--config", str(r.saved)]) == 0
    assert len(bench.tasks) == 1 and r.app.device_manager.status is original
    changes, results = [], []
    r.app._event_bus.subscribe("config.change", on_publish=changes.append)
    r.app._event_bus.subscribe("config.result", on_publish=results.append)
    panel.spinSampleRate.setValue(9000)
    r.window._load_config()  # 默认拒绝硬件应用，只回填草稿
    assert r.app.device_manager.status is original and not changes and panel.spinSampleRate.value() == 12000
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    r.window._load_config()
    wait(r.qt, lambda: results and r.window._device_status is results[0].status
         and r.window._latest_fitted and r.window._pending_feedback_load is None
         and r.commands[-1].completion.done())
    assert len(changes) == len(results) == 1 and results[0].outcome == "applied"
    assert changes[0].request_id == results[0].request_id
    assert results[0].status.active == plan[0].summary("art")
    assert r.window._latest_fitted.device_generation == results[0].status.generation
    assert r.commands[-1].completion.result()["ok"] and r.saved.read_bytes() == exported
    r.create.assert_not_called()


def test_gui_stops_after_failed_rollback_and_manual_retry_requires_output_rearm(launch, bench):
    target = {"type": "DACTarget", "ip": "127.0.0.1"}
    r = launch(project(worker(target=target)), mock=False)
    wait(r.qt, lambda: r.status() and r.status().last_value == 2.0)
    r.sender.adjust_delta.return_value = True
    r.panel._card_widgets["w0"]._resume_btn.click()
    wait(r.qt, lambda: r.sender.adjust_delta.await_count > 0)
    results = []
    r.app._event_bus.subscribe("config.result", on_publish=results.append)
    bench.fail_reopen = True
    set_mode(r.window.device_panel, "finite")
    wait(r.qt, lambda: results and r.window._device_status.requires_attention
         and r.status().status == "paused" and r.status().last_value is None)
    fault = r.window._device_status
    assert results[0].outcome == "failed" and not results[0].ok
    assert fault.source == "art" and fault.recovery_attempt == 1
    assert fault.config_revision == 0 and not fault.output_allowed
    assert r.window._hardware_fault_dialog and not r.window._hardware_fault_dialog.isModal()
    assert r.window._latest_frame is r.window._latest_fitted is None
    assert all(t.closed for t in bench.tasks)
    sent = r.sender.adjust_delta.await_count
    r.panel._card_widgets["w0"]._resume_btn.click()
    wait(r.qt, lambda: r.warnings)
    assert not r.commands[-1].completion.result()["ok"]
    assert r.sender.adjust_delta.await_count == sent
    bench.fail_reopen = False
    r.window.device_panel.btnRetry.click()
    wait(r.qt, lambda: len(results) == 2 and r.window._device_status.output_allowed
         and r.status().last_value == 2.0)
    assert r.window._device_status.active.acquisition_mode == "continuous"
    assert r.status().status == "paused" and r.sender.adjust_delta.await_count == sent
    r.panel._card_widgets["w0"]._resume_btn.click()
    wait(r.qt, lambda: r.sender.adjust_delta.await_count > sent)


@pytest.mark.parametrize("origin", ["missing_user_file", "missing_feedback_section"])
def test_startup_uses_project_defaults_through_real_restore_flow(launch, origin):
    config = None if origin == "missing_user_file" else project()
    if config is not None:
        config.pop("feedback_workers")
    r = launch(config, defaults=project(worker("from-project")))
    wait(r.qt, lambda: r.status() is not None and r.commands[-1].completion.done())
    assert r.status().worker_id == "from-project"
    assert r.commands[-1].completion.result()["ok"]
    assert r.commands[-1].expected_measurement_revision == r.window._measurement_status.revision
    assert bool(r.user.exists()) == (origin != "missing_user_file")
    assert not r.warnings
    r.create.assert_not_called()
