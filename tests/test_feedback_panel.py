"""反馈面板新增 ID 的离线回归，不创建硬件 sender。"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication, QDialog

from scope.io.feedback_command_worker import FeedbackCommandWorker
from scope.io.feedback_manager import FeedbackManager
from scope.io.feedback_worker import FeedbackConfig
from scope.runtime import EventBus, PidConfig
from scope.ui.panels.feedback_panel import FeedbackDialog, FeedbackPanel, PidEditDialog


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


class MeasurementPanelStub:
    def get_measurement_specs(self):
        return [{"tag": "new_measurement"}]


@pytest.mark.parametrize(
    "existing_numbers,counter,expected_numbers",
    [
        ([0, 2, 6, 7, 8, 9, 12, 13, 1, 3, 4, 5], 6, [10, 11, 14]),
        ([0, 2, 6, 7, 8, 9, 12, 13, 1, 3, 4, 5], 0, [10, 11, 14]),
        ([0, 1, 2], 0, [3, 4, 5]),
        ([], 0, [0, 1, 2]),
    ],
)
async def test_add_skips_restored_ids_before_status_refresh(
    qt_app, monkeypatch, existing_numbers, counter, expected_numbers
):
    bus = EventBus()
    bus.register_topic("feedback.worker.command", maxsize=32)
    manager = FeedbackManager()
    command_worker = FeedbackCommandWorker(bus, manager)
    panel = FeedbackPanel(measurement_panel=MeasurementPanelStub(), event_bus=bus)

    for number in existing_numbers:
        await manager.add_worker(FeedbackConfig(
            worker_id=f"w{number}", measurement_key=f"m{number}",
            pid_config=PidConfig(preset_value=1), target=None,
        ))
    panel.on_status_update(manager._build_status_snapshot())
    panel._worker_counter = counter

    def accept_dialog(dialog):
        dialog._on_accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(FeedbackDialog, "exec", accept_dialog)
    try:
        # 多次新增期间不刷新状态，仍应生成互不冲突的 ID。
        for number in expected_numbers:
            panel._on_add()
            command = command_worker._queue.get_nowait()
            assert command.worker_id == f"w{number}"
            assert command.config.worker_id == command.worker_id
            await command_worker._apply_command(command)
        assert command_worker.metrics["commands_failed"] == 0
        assert manager.get_active_count()[1] == len(existing_numbers) + len(expected_numbers)
        assert {item["worker_id"] for item in manager.get_config()} == {
            f"w{number}" for number in existing_numbers + expected_numbers
        }
    finally:
        await manager.stop_all_workers()
        panel.close()
        panel.deleteLater()


async def test_remote_change_refreshes_ui_and_rejects_open_editor(qt_app, monkeypatch):
    from scope.io.feedback_control import FeedbackControl
    from PyQt6.QtWidgets import QMessageBox

    bus = EventBus()
    bus.register_topic("feedback.worker.command", maxsize=32)
    bus.register_topic("feedback.status", maxsize=2)
    manager = FeedbackManager(bus)
    consumer = FeedbackCommandWorker(bus, manager)
    control = FeedbackControl(bus)
    panel = FeedbackPanel(event_bus=bus, feedback_manager=manager, feedback_control=control)
    await manager.add_worker(FeedbackConfig("w1", "m1", PidConfig(preset_value=1)))
    panel.on_status_update(manager._build_status_snapshot())
    warning = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warning.append(args))

    def edit_with_remote_update(dialog):
        manager._workers["w1"].set_setpoint(5)
        panel.on_status_update(manager._build_status_snapshot())
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PidEditDialog, "exec", edit_with_remote_update)
    panel._on_edit_worker("w1")
    assert warning and consumer._queue.get_nowait() is None
    assert panel._last_status.workers[0].preset_value == 5
    assert panel._last_status.workers[0].max_error_ratio == 0.3
    assert panel._card_widgets["w1"]._preset_label.text() == "5.0000"
    await manager.stop_all_workers()
    panel.close()
    panel.deleteLater()


async def test_card_shows_pause_reason_skips_and_coalesced_count(qt_app):
    manager = FeedbackManager()
    panel = FeedbackPanel(feedback_manager=manager)
    try:
        await manager.add_worker(FeedbackConfig("w1", "m1", PidConfig(preset_value=1)))
        worker = manager._workers["w1"]
        await worker.process(10)
        worker.offer(0.9)
        worker.offer(0.8)
        worker.report_invalid("分母为零")
        panel.on_status_update(manager._build_status_snapshot())
        card = panel._card_widgets["w1"]
        assert "分母为零" in card._stop_reason_label.text()
        assert "跳过 1" in card._frames_label.text()
        assert "合并 1" in card._frames_label.text()
    finally:
        await manager.stop()
        panel.close()
        panel.deleteLater()
