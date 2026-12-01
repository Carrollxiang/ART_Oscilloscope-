"""Standalone Qt window for a local Rabi scan at several optical powers."""

import json
import sys
from pathlib import Path

import pyqtgraph as pg
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import (
    QApplication,
    QDoubleSpinBox,
    QFormLayout,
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

from scope.simulation.pd_sequence import PdSequence


class PdMasterWindow(QMainWindow):
    def __init__(self, port, timing_port):
        super().__init__()
        self.seq = PdSequence(port, timing_port)
        self.closing = False
        self.curves = {}
        self.drawn_points = 0
        self.setWindowTitle("虚拟时序 — 不同功率的 Rabi 扫描")
        self.resize(720, 695)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        form = QFormLayout()
        self.targets = QLineEdit("0.432, 0.768, 1.200")
        self.targets.setToolTip("按顺序扫描这些 PD 目标，单位 V，用逗号分隔。")
        self.frequency = QDoubleSpinBox()
        self.frequency.setRange(60, 100)
        self.frequency.setDecimals(3)
        self.frequency.setValue(80)
        self.frequency.setSuffix(" MHz")
        self.points = QSpinBox()
        self.points.setRange(2, 201)
        self.points.setValue(25)
        self.end = QDoubleSpinBox()
        self.end.setRange(0.01, 20)
        self.end.setDecimals(2)
        self.end.setValue(0.8)
        self.end.setSuffix(" μs")
        for label, widget in (("PD 目标 (V)", self.targets), ("DDS 频率", self.frequency),
                              ("每组点数", self.points), ("脉冲终点", self.end)):
            form.addRow(label, widget)
        layout.addLayout(form)
        buttons = QHBoxLayout()
        self.start_button = QPushButton("开始 Rabi 扫描")
        self.stop_button = QPushButton("停止")
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        layout.addLayout(buttons)
        self.status = QLabel("就绪")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.plot = pg.PlotWidget(background="#142034")
        self.plot.addLegend(offset=(-12, 8))
        self.plot.setLabel("bottom", "Rabi 脉冲时长", units="μs")
        self.plot.getAxis("bottom").enableAutoSIPrefix(False)
        self.plot.setXRange(0, self.end.value(), padding=0.04)
        self.plot.setLabel("left", "原子存活率")
        self.plot.setYRange(0, 1, padding=0.04)
        self.plot.showGrid(x=True, y=True, alpha=0.20)
        layout.addWidget(self.plot, 1)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["PD 目标 (V)", "稳光读数 (V)", "空循环次数", "扫描点数"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setMaximumHeight(142)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table)
        layout.addWidget(QLabel("本机仿真 · 1 V = 1 mW"))
        self.start_button.clicked.connect(self.start)
        self.stop_button.clicked.connect(self.seq.cancel)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(100)
        self.error = ""
        self.refresh()

    def start(self):
        try:
            targets = [float(value) for value in self.targets.text().replace("，", ",").split(",")]
        except ValueError:
            self.error = "请输入用逗号分隔的 PD 目标，例如 0.432, 0.768, 1.200。"
            return
        try:
            self.seq.start(targets_v=targets, frequency_mhz=self.frequency.value(),
                           points=self.points.value(), pulse_end_us=self.end.value())
        except ValueError as exc:
            self.error = str(exc)
            return
        self.error = ""
        self.plot.clear()
        self.plot.setXRange(0, self.end.value(), padding=0.04)
        self.table.setRowCount(0)
        self.curves.clear()
        self.drawn_points = 0

    def draw_results(self, groups, points):
        self.table.setRowCount(len(groups))
        colors = ("#74D5EF", "#FCD477", "#F894BD", "#B1DE97", "#C7A8FB")
        for index, group in enumerate(groups):
            group_id = group["group"]
            rows = [row for row in points if row["group"] == group_id]
            for col, value in enumerate((f"{group['target_v']:.3f}", f"{group['measured_v']:.3f}",
                                         group["blank_cycles"], len(rows))):
                self.table.setItem(index, col, QTableWidgetItem(str(value)))
            if group_id not in self.curves:
                color = colors[index % len(colors)]
                self.curves[group_id] = self.plot.plot(
                    name=f"{group['target_v']:.3f} V", pen=pg.mkPen(color, width=2),
                    symbol="o", symbolBrush=color, symbolPen=None, symbolSize=4,
                )
            self.curves[group_id].setData(
                [row["pulse_us"] for row in rows], [row["survival"] for row in rows]
            )
        self.drawn_points = len(points)

    def refresh(self):
        state = self.seq.snapshot()
        busy = state["state"] == "running"
        self.start_button.setEnabled(not busy and not self.closing)
        self.stop_button.setEnabled(busy)
        self.status.setText(self.error or state["message"])
        groups, points = state["groups"], state["points"]
        if self.table.rowCount() != len(groups) or self.drawn_points != len(points):
            self.draw_results(groups, points)
        if self.closing and not busy:
            self.close()

    def closeEvent(self, event):
        if self.seq.snapshot()["state"] == "running":
            self.closing = True
            self.seq.cancel()
            event.ignore()
        else:
            event.accept()


def main():
    session = json.loads(Path(".venv/art-only-session.json").read_text(encoding="utf-8"))
    if session.get("mode") not in ("art-only-simulation", "web-dds-simulation"):
        raise RuntimeError("本时序只连接本机 ART 仿真")
    app = QApplication(sys.argv)
    window = PdMasterWindow(session["art_port"], session["dds_port"])
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
