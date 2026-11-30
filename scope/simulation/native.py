"""Native laboratory: original ART ScopeApp + DDSControl + separate sequencer."""

import csv
import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pyqtgraph as pg
from devices.generators.adiclockevals.control_service.native import DdsWindow
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from scope.main import ScopeApp
from scope.runtime.rabi_preparation import make_rabi_request

from .lab import ArtClient
from .vendor_dds import VendorDds
from .window_sequence import WindowSequencer


class MasterWindow(QMainWindow):
    def __init__(self, scope, dds):
        super().__init__()
        self.scope = scope
        self.dds = dds
        self.seq = WindowSequencer(scope._power_runtime.port)
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.export_future = None
        self.record_future = None
        self.file_note = ""
        self.input_error = ""
        self.art = {}
        self.last_plot = -1
        self.saved = False
        self.setWindowTitle("总时序 — Rabi 窗口反馈仿真")
        self.resize(900, 710)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.addWidget(
            QLabel("主控发送目标 Rabi → ART 查历史 PD 目标 → 空循环稳光 → READY → 扫描")
        )
        row = QHBoxLayout()
        layout.addLayout(row)
        self.rabis = QLineEdit("3,4,5")
        self.points = QSpinBox()
        self.points.setRange(2, 201)
        self.points.setValue(25)
        self.stop_us = QDoubleSpinBox()
        self.stop_us.setRange(0.01, 20)
        self.stop_us.setValue(0.8)
        self.stop_us.setSuffix(" μs")
        for name, w in [
            ("目标 Rabi MHz", self.rabis),
            ("每组点数", self.points),
            ("脉冲终点", self.stop_us),
        ]:
            row.addWidget(QLabel(name))
            row.addWidget(w)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.start = QPushButton("开始 Rabi 扫描")
        self.cancel = QPushButton("停止扫描")
        self.export = QPushButton("导出 CSV")
        for w in (self.start, self.cancel, self.export):
            row.addWidget(w)
        self.start.clicked.connect(self.run_scan)
        self.cancel.clicked.connect(self.seq.cancel)
        self.export.clicked.connect(self.save)
        self.status = QLabel("就绪")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(
            ["目标 Ω/2π MHz", "ART 返回 PD 目标 V", "空循环次数", "完成点数"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setMaximumHeight(155)
        self.table.setMinimumHeight(135)
        layout.addWidget(self.table)
        self.plot = pg.PlotWidget()
        self.plot.setLabel("bottom", "脉冲时长", units="μs")
        self.plot.getAxis("bottom").enableAutoSIPrefix(False)
        self.plot.setLabel("left", "条件存活率")
        self.plot.addLegend()
        self.plot.setYRange(0, 1)
        layout.addWidget(self.plot)
        self.log = QLabel()
        self.log.setWordWrap(True)
        layout.addWidget(self.log)
        layout.addWidget(
            QLabel(
                "当前历史库：3 / 4 / 5 MHz 单路仿真记录。READY 仅确认 PD 稳定，实际 Rabi 需扫描验证。\n420 nm 稳光、1013 nm 固定；窗口 CH5 96–103 ms；仿真标定 1 V = 1 mW。"
            )
        )
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(100)

    def read_art(self):
        with ArtClient(self.seq.art_port) as c:
            return c.status()

    def run_scan(self):
        try:
            labels = [float(x.strip()) for x in self.rabis.text().replace("，", ",").split(",")]
            job = make_rabi_request(
                {
                    "rabi_mhz": labels,
                    "pulse_points": self.points.value(),
                    "pulse_stop_us": self.stop_us.value(),
                }
            )
            self.seq.start_rabi(job)
            self.last_plot = -1
            self.saved = False
            self.input_error = ""
            self.file_note = ""
        except Exception as exc:
            self.input_error = str(exc)

    def refresh(self):
        for name in ("export_future", "record_future"):
            pending = getattr(self, name)
            if pending is not None and pending.done():
                try:
                    pending.result()
                    if name == "export_future":
                        self.file_note = "CSV 已导出"
                except Exception as exc:
                    self.file_note = f"文件保存失败：{exc}"
                setattr(self, name, None)
        self.export.setEnabled(self.export_future is None)
        if self.future and self.future.done():
            try:
                self.art = self.future.result()
            except Exception as exc:
                self.art = {"reason": str(exc)}
            self.future = None
        if self.future is None:
            self.future = self.pool.submit(self.read_art)
        s = self.seq.snapshot()
        busy = s["state"] in ("running", "stopping")
        self.start.setEnabled(not busy)
        self.cancel.setEnabled(busy)
        self.dds.owned = self.art.get("phase") in ("preparing", "windows")
        self.scope.main_win.feedback_panel.setEnabled(not self.dds.owned)
        self.scope.main_win.power_panel.locked = busy
        for button in (
            self.scope.main_win.power_panel.prepare,
            self.scope.main_win.power_panel.hold,
        ):
            button.setEnabled(not busy)
        if busy:
            self.scope.main_win.power_panel.windows.setEnabled(False)
        self.scope.main_win.tabMeasurements.setEnabled(not busy)
        if s["state"] in ("completed", "cancelled", "fault") and not self.saved:
            self.record_future = self.pool.submit(
                Path(".venv/native-results.json").write_text,
                json.dumps(s, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self.saved = True
        labels = {
            "idle": "就绪",
            "running": "运行中",
            "completed": "已完成",
            "fault": "异常",
            "cancelled": "已停止",
            "stopping": "停止中",
        }
        self.status.setText(
            f"{labels.get(s['state'], s['state'])} · 完成 {len(s['results'])} 点 · 已稳光 {len(s['prepared'])} 组 · 实验窗口反馈 {self.art.get('window_updates', 0)} 次\n{s['error'] or self.input_error or self.art.get('reason', '连接 ART')} "
        )
        groups = (s["rabi_job"] or {}).get("groups", [])
        self.table.setRowCount(len(groups))
        for i, g in enumerate(groups):
            prepared = next((p for p in s["prepared"] if p["group"] == i + 1), None)
            preparation = (
                prepared["preparation"]
                if prepared
                else (self.art.get("preparation") if i == s["index"] else None)
            )
            vals = [
                g["target_rabi_mhz"],
                round(preparation["pd_target_v"], 3) if preparation else "待 ART 查询",
                prepared["blank_cycles"] if prepared else 0,
                sum(r["group"] == i + 1 for r in s["results"]),
            ]
            for col, val in enumerate(vals):
                self.table.setItem(i, col, QTableWidgetItem(str(val)))
        if self.last_plot != len(s["results"]):
            self.last_plot = len(s["results"])
            self.plot.clear()
            for i, g in enumerate(groups):
                rows = [r for r in s["results"] if r["group"] == i + 1]
                color = pg.intColor(i, hues=max(3, len(groups)))
                self.plot.plot(
                    [r["pulse_us"] for r in rows],
                    [r["survival"] for r in rows],
                    pen=color,
                    symbol="o",
                    symbolSize=5,
                    name=f"目标 {g['target_rabi_mhz']:g} MHz",
                )
        self.log.setText("\n".join(e["text"] for e in s["events"][-3:]) + "\n" + self.file_note)

    def save(self):
        rows = self.seq.snapshot()["results"]
        if not rows:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出扫描结果", "rabi-window-feedback.csv", "CSV (*.csv)"
        )
        if path:
            self.file_note = "正在导出 CSV"
            self.export_future = self.pool.submit(self._write_csv, path, rows)
            self.export.setEnabled(False)

    @staticmethod
    def _write_csv(path, rows):
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    def closeEvent(self, event):
        self.seq.cancel()
        self.pool.shutdown(wait=False)
        QApplication.instance().quit()
        event.accept()


def main():
    logging.getLogger().setLevel(logging.WARNING)
    app = QApplication(sys.argv)
    vendor = VendorDds()
    scope = ScopeApp(mock=True, simulation_dds_port=vendor.port)
    scope.start()
    dds = DdsWindow(vendor.hub)
    master = MasterWindow(scope, dds)
    dds.show()
    master.show()
    session = {
        "mode": "native-window-feedback",
        "art_port": scope._power_runtime.port,
        "dds_port": vendor.port,
    }
    Path(".venv/native-session.json").write_text(json.dumps(session), encoding="utf-8")
    try:
        app.exec()
    finally:
        master.seq.close()
        scope.stop()
        vendor.close()


if __name__ == "__main__":
    main()
