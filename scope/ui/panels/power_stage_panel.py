"""Native ART stage control; commands use EventBus, status uses UIBridge."""

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from scope.simulation.art import PowerCommand


class PowerStagePanel(QWidget):
    def __init__(self, bus):
        super().__init__()
        self.bus = bus
        self.state = {}
        self.pending = []
        self.locked = False
        self.manual_prepare = None
        self.manual_generation = None
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.title = QLabel("等待指令")
        self.record = QLabel("手动模式")
        self.details_button = QPushButton("详情")
        self.details_button.setCheckable(True)
        row.addWidget(self.title)
        row.addWidget(self.record)
        row.addStretch()
        row.addWidget(self.details_button)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.freq = QDoubleSpinBox()
        self.freq.setRange(60, 100)
        self.freq.setValue(80)
        self.freq.setSuffix(" MHz")
        self.target = QDoubleSpinBox()
        self.target.setDecimals(3)
        self.target.setRange(0, 10)
        self.target.setValue(1.2)
        self.target.setSuffix(" V")
        row.addWidget(QLabel("频率"))
        row.addWidget(self.freq)
        row.addWidget(QLabel("PD 目标"))
        row.addWidget(self.target)
        self.prepare = QPushButton("空循环稳光")
        self.windows = QPushButton("窗口反馈")
        self.hold = QPushButton("保持输出")
        row = QHBoxLayout()
        layout.addLayout(row)
        for btn in (self.prepare, self.windows, self.hold):
            row.addWidget(btn)
        self.prepare.clicked.connect(self.start_manual)
        self.windows.clicked.connect(
            lambda: self.send("window_mode", generation=self.state.get("generation"))
        )
        self.hold.clicked.connect(lambda: self.send("hold"))
        self.status = QLabel("等待状态")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        layout.addWidget(self.error)
        self.details = QWidget()
        detail_layout = QVBoxLayout(self.details)
        detail_layout.setContentsMargins(0, 0, 0, 0)
        self.description = QLabel("测量 m18 · CH5 · 96–103 ms · Mean")
        detail_layout.addWidget(self.description)
        self.record_detail = QLabel("尚无 Rabi 准备记录")
        self.record_detail.setWordWrap(True)
        detail_layout.addWidget(self.record_detail)
        self.reason = QLabel()
        self.reason.setWordWrap(True)
        detail_layout.addWidget(self.reason)
        help_text = QLabel(
            "空循环和扫描都在指定亮光窗反馈，窗外保持幅度。\n"
            "READY 表示 PD 已达标；实际 Rabi 需扫描验证。\n"
            "仿真标定：1 V = 1 mW。"
        )
        help_text.setWordWrap(True)
        detail_layout.addWidget(help_text)
        layout.addWidget(self.details)
        self.details.hide()
        self.details_button.toggled.connect(self.details.setVisible)
        self.details_button.toggled.connect(
            lambda expanded: self.details_button.setText("收起" if expanded else "详情")
        )
        layout.addStretch()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check_replies)
        self.timer.start(80)

    def start_manual(self):
        self.manual_generation = None
        self.manual_prepare = self.send(
            "set",
            frequency_hz=self.freq.value() * 1e6,
            power_mw=self.target.value(),
            ramp_s=0.1,
            settle_s=0.2,
            tolerance_mw=0.01,
            timeout_s=10,
        )

    def send(self, action, **args):
        command = PowerCommand(dict(action=action, **args))
        self.pending.append(command.response)
        self.bus.publish("power.command", command)
        return command.response

    def check_replies(self):
        for f in list(self.pending):
            if f.done():
                self.pending.remove(f)
                try:
                    result = f.result()
                    if f is self.manual_prepare:
                        self.manual_generation = result["generation"]
                    self.error.clear()
                    self.error.hide()
                except Exception as exc:
                    self.error.setText(str(exc))
                    self.error.show()

        if (not self.pending and not self.locked and self.manual_generation is not None
                and self.state.get("generation") == self.manual_generation
                and self.state.get("phase") == "preparing"
                and self.state.get("state") != "fault"):
            self.send("blank_cycle", generation=self.manual_generation)

    def on_status(self, state):
        self.state = state
        labels = {"preparing": "空循环稳光", "windows": "窗口反馈", "monitor": "保持中"}
        if state.get("state") == "fault":
            self.title.setText("反馈故障")
        elif state.get("ready"):
            self.title.setText("已稳定 · READY")
        else:
            self.title.setText(labels.get(state.get("phase"), "准备中"))
        value = state.get("measured_mw")
        preparation = state.get("preparation")
        if preparation:
            self.record.setText(f"Rabi {preparation['target_rabi_mhz']:g} MHz")
            self.record_detail.setText(f"历史记录：{preparation['record_id']}")
        else:
            self.record.setText("手动模式")
            self.record_detail.setText("尚无 Rabi 准备记录")
        measured = f"{value:.3f}" if value is not None else "—"
        self.status.setText(
            f"PD {measured} V / 目标 {state['target_mw']:.3f} V"
            f" · 空循环 {state.get('blank_cycles', 0)} 次"
            f" · 扫描窗反馈 {state.get('window_updates', 0)} 次"
            + (f"\n{state['reason']}" if state.get("state") == "fault" else "")
        )
        self.reason.setText(state["reason"])
        self.windows.setEnabled(bool(state.get("ready")) and not self.locked)
