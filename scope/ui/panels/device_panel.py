"""
设备设置面板 — 替换"触发"Tab

包含 ART 采集卡所有配置项 + 通讯测试 + 应用按钮
(由原来的 ArtConfigDialog 改为内嵌 QWidget)
"""

from __future__ import annotations

from dataclasses import asdict

from PyQt6.QtCore import pyqtSignal, Qt
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QGroupBox,
    QScrollArea,
    QLabel,
    QLineEdit,
    QComboBox,
    QSpinBox,
    QDoubleSpinBox,
    QCheckBox,
    QPushButton,
)

from scope.hardware import DeviceConfig
from scope.hardware.device_settings import default_art_params, parse_ai_channels
from scope.runtime import ConfigResult, DeviceStatus


class DevicePanel(QWidget):
    """
    设备设置面板 (替换原来的"触发"Tab)。

    所有 ART 采集卡配置在此完成 + 通讯测试按钮。
    编辑区保存草稿，运行配置与应用结果由状态和回执分别更新。
    """

    config_requested = pyqtSignal(dict, object)
    test_requested = pyqtSignal(dict, object)
    retry_requested = pyqtSignal()

    TERMINAL_MODES = [
        ("NRSE", "NRSE"),
        ("RSE", "RSE"),
        ("DIFFERENTIAL", "Differential"),
        ("PSEUDODIFFERENTIAL", "Pseudo Diff"),
        ("DEFAULT", "Default"),
    ]
    SAMPLE_MODES = [("FINITE", "有限"), ("CONTINUOUS", "连续")]
    SLOPES = [("rising", "上升沿"), ("falling", "下降沿")]

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last_status = None
        self._build_ui()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet("QScrollArea { border: none; }")

        container = QWidget()
        grid = QHBoxLayout(container)
        grid.setSpacing(6)

        c1 = QVBoxLayout()
        c2 = QVBoxLayout()
        c3 = QVBoxLayout()
        c4 = QVBoxLayout()

        # ── 列1: 设备标识 ──
        g1 = QGroupBox("设备草稿")
        f1 = QFormLayout(g1)
        self.editDeviceName = QLineEdit()
        self.editAiChannels = QLineEdit()
        f1.addRow("设备名", self.editDeviceName)
        f1.addRow("AI 通道", self.editAiChannels)
        c1.addWidget(g1)
        self.activeStatus = QLabel("等待设备启动")
        self.activeStatus.setWordWrap(True)
        self.activeStatus.setTextFormat(Qt.TextFormat.PlainText)
        c1.addWidget(self.activeStatus)
        c1.addStretch()

        # ── 列2: 硬件触发 ──
        g3 = QGroupBox("硬件触发")
        f3 = QFormLayout(g3)
        self.chkTrig = QCheckBox("启用")
        f3.addRow("", self.chkTrig)
        self.editTrigSrc = QLineEdit()
        self.editTrigSrc.setPlaceholderText("如 ai1")
        f3.addRow("触发源", self.editTrigSrc)
        self.cmbTrigSlope = QComboBox()
        for code, label in self.SLOPES:
            self.cmbTrigSlope.addItem(label, code)
        f3.addRow("斜率", self.cmbTrigSlope)
        self.spinTrigLevel = QDoubleSpinBox()
        self.spinTrigLevel.setRange(-10, 10)
        self.spinTrigLevel.setValue(0.0)
        self.spinTrigLevel.setSuffix(" V")
        f3.addRow("电平", self.spinTrigLevel)
        self.chkTrig.toggled.connect(
            lambda on: (self.editTrigSrc.setEnabled(on),
                        self.cmbTrigSlope.setEnabled(on),
                        self.spinTrigLevel.setEnabled(on))
        )
        c2.addWidget(g3)
        c2.addStretch()

        # ── 列3: 采集参数 ──
        g2 = QGroupBox("采集参数")
        f2 = QFormLayout(g2)
        self.cmbTerminal = QComboBox()
        for code, label in self.TERMINAL_MODES:
            self.cmbTerminal.addItem(label, code)
        f2.addRow("接地方式", self.cmbTerminal)
        self.spinTimeout = QDoubleSpinBox()
        self.spinTimeout.setRange(0.1, 60.0)
        self.spinTimeout.setSuffix(" s")
        f2.addRow("读取超时", self.spinTimeout)
        self.spinSampleRate = QSpinBox()
        self.spinSampleRate.setRange(100, 250_000)
        self.spinSampleRate.setSuffix(" Sa/s")
        f2.addRow("采样率", self.spinSampleRate)
        dur = QHBoxLayout()
        self.spinDuration = QDoubleSpinBox()
        self.spinDuration.setDecimals(3)
        self.spinDuration.setRange(0.001, 60.0)
        self.spinDuration.setSuffix(" s")
        self.spinDuration.setSingleStep(0.1)
        self.lblSamples = QLabel()
        self.spinDuration.valueChanged.connect(self._update_samples)
        self.spinSampleRate.valueChanged.connect(self._update_samples)
        dur.addWidget(self.spinDuration)
        dur.addWidget(self.lblSamples)
        f2.addRow("采样时长", dur)
        self.cmbSampleMode = QComboBox()
        for code, label in self.SAMPLE_MODES:
            self.cmbSampleMode.addItem(label, code)
        f2.addRow("采样模式", self.cmbSampleMode)
        c3.addWidget(g2)
        c3.addStretch()

        # ── 列4: 通讯测试 ──
        g4 = QGroupBox("通讯测试")
        t4 = QVBoxLayout(g4)
        self.btnTest = QPushButton("测试硬件通讯")
        self.btnTest.setToolTip("已连接时等待当前设备新帧。故障停止后可临时测试草稿，不切换采集。")
        self.btnTest.clicked.connect(self._run_test)
        t4.addWidget(self.btnTest)
        self.testStatus = QLabel("就绪")
        self.testStatus.setWordWrap(True)
        self.testStatus.setTextFormat(Qt.TextFormat.PlainText)
        t4.addWidget(self.testStatus)
        c4.addWidget(g4)
        c4.addStretch()

        grid.addLayout(c1, 25)
        grid.addLayout(c2, 21)
        grid.addLayout(c3, 31)
        grid.addLayout(c4, 23)

        scroll.setWidget(container)
        layout.addWidget(scroll)

        # ── 应用按钮 (固定底部) ──
        self.applyStatus = QLabel("应用配置会中断采集，真实反馈需手动恢复")
        self.applyStatus.setTextFormat(Qt.TextFormat.PlainText)
        self.applyStatus.setWordWrap(True)
        layout.addWidget(self.applyStatus)
        self.btnApply = QPushButton("应用配置到设备")
        self.btnApply.setStyleSheet(
            "QPushButton {"
            "  padding: 8px; font-weight: bold; font-size: 13px;"
            "  background: #4CAF50; color: white;"
            "  border: 1px solid #388E3C; border-radius: 4px;"
            "}"
            "QPushButton:hover { background: #66BB6A; }"
            "QPushButton:pressed { background: #388E3C; }"
        )
        self.btnApply.clicked.connect(self._apply)
        layout.addWidget(self.btnApply)
        self.btnRetry = QPushButton("重试连接（使用最近生效配置）")
        self.btnRetry.setEnabled(False)
        self.btnRetry.clicked.connect(self.retry_requested.emit)
        layout.addWidget(self.btnRetry)

        self.load_params(default_art_params(), asdict(DeviceConfig()))

    # ── 内部 ───────────────────────────────────────────────────

    def _update_samples(self):
        rate = self.spinSampleRate.value()
        dur = self.spinDuration.value()
        self.lblSamples.setText(f"= {max(round(rate * dur), 10)} 样本")

    def _run_test(self):
        self.test_requested.emit(self.get_params(), self.get_config())

    def _apply(self):
        self.config_requested.emit(self.get_params(), self.get_config())

    def show_pending(self, action: str, change_id: int):
        if action == "retry":
            self.btnRetry.setEnabled(False)
        label = self.testStatus if action == "test" else self.applyStatus
        if action == "test":
            self.btnTest.setEnabled(False)
        label.setText(f"#{change_id} 已提交，等待{'通讯测试' if action == 'test' else '应用'}结果…")
        label.setToolTip("")
        label.setStyleSheet("border-left: 3px solid #CB9025; padding-left: 6px;")

    def show_result(self, result: ConfigResult):
        if result.action == "retry":
            self.btnRetry.setEnabled(bool(not result.ok and self._last_status and self._last_status.requires_attention))
        label = self.testStatus if result.action == "test" else self.applyStatus
        if result.action == "test":
            self.btnTest.setEnabled(True)
        color = "#33985B" if result.ok else "#DA5640"
        label.setStyleSheet(f"border-left: 3px solid {color}; padding-left: 6px;")
        text = result.message.replace("\n", " ")
        if len(text) > 120:
            text = text[:119] + "…"
        label.setText(f"#{result.change_id} {text}")
        label.setToolTip(result.message)

    def show_device_status(self, status: DeviceStatus):
        self._last_status = status
        self.btnRetry.setEnabled(status.requires_attention)
        active = status.active
        if active is None:
            self.activeStatus.setText(status.message[:100])
        else:
            mode = "连续" if active.acquisition_mode == "continuous" else "有限"
            prefix = {"stalled": "静默断流 · ", "recovering": "恢复中 · "}.get(status.state, "")
            self.activeStatus.setText(
                f"{prefix}运行配置 v{status.config_revision} · {active.device_name}/{active.ai_channels}\n"
                f"{active.sample_rate:g} Sa/s · {active.record_length} 点 · {mode}"
            )
        detail = status.message
        if active and status.source == "art":
            trigger = active.trigger_source or "关闭"
            detail += (
                f"\n{active.terminal_config} · 超时 {active.read_timeout:g} s"
                f"\n硬件触发 {trigger}"
            )
            if status.silence_timeout_s:
                detail += f"\n静默保护 {status.silence_timeout_s:g} s"
            if active.trigger_source:
                slope = "上升沿" if active.trigger_slope == "rising" else "下降沿"
                detail += f" · {slope} · {active.trigger_level:g} V"
        self.activeStatus.setToolTip(detail)

    # ── 公开接口 ───────────────────────────────────────────────

    def get_params(self) -> dict:
        return {
            "device_name": self.editDeviceName.text(),
            "ai_channels": self.editAiChannels.text(),
            "terminal_config": self.cmbTerminal.currentData(),
            "read_timeout": self.spinTimeout.value(),
            "trigger_source": self.editTrigSrc.text()
                              if self.chkTrig.isChecked() else "",
            "trigger_slope": self.cmbTrigSlope.currentData(),
            "trigger_level": self.spinTrigLevel.value(),
        }

    def get_config(self) -> DeviceConfig:
        rate = self.spinSampleRate.value()
        samples = round(rate * self.spinDuration.value())
        return DeviceConfig(
            sample_rate=rate,
            record_length=max(samples, 10),
            channels_enabled=parse_ai_channels(self.editAiChannels.text()),
            acquisition_mode=self.cmbSampleMode.currentData().lower(),
        )

    def get_state(self) -> dict:
        """返回可 JSON 序列化的设备面板状态。"""
        return {
            "params": self.get_params(),
            "config": asdict(self.get_config()),
            "duration": self.spinDuration.value(),
        }

    def load_params(self, params: dict, config_data: dict | None = None):
        """从现有设备参数回填。"""
        self.editDeviceName.setText(params.get("device_name", "Dev42"))
        self.editAiChannels.setText(params.get("ai_channels", "ai0:15"))

        term = params.get("terminal_config", "NRSE")
        for i in range(self.cmbTerminal.count()):
            if self.cmbTerminal.itemData(i) == term:
                self.cmbTerminal.setCurrentIndex(i)
                break

        self.spinTimeout.setValue(params.get("read_timeout", 5.0))

        cfg = config_data or params
        sample_rate = cfg.get("sample_rate", params.get("sample_rate", 30_000))
        record_length = cfg.get("record_length")
        duration = params.get("duration", 0.5)
        if record_length is not None and sample_rate:
            duration = max(float(record_length) / float(sample_rate), 0.001)

        self.spinSampleRate.setValue(int(sample_rate))
        self.spinDuration.setValue(duration)
        self._update_samples()

        src = params.get("trigger_source", "")
        if src:
            self.chkTrig.setChecked(True)
            self.editTrigSrc.setText(src)
        else:
            self.chkTrig.setChecked(False)

        slope = params.get("trigger_slope", "rising")
        for i in range(self.cmbTrigSlope.count()):
            if self.cmbTrigSlope.itemData(i) == slope:
                self.cmbTrigSlope.setCurrentIndex(i)
                break
        self.spinTrigLevel.setValue(params.get("trigger_level", 1.0))

        # 采集模式 (连续/有限), 默认 continuous
        mode = str(cfg.get("acquisition_mode", "continuous")).lower()
        for i in range(self.cmbSampleMode.count()):
            if self.cmbSampleMode.itemData(i).lower() == mode:
                self.cmbSampleMode.setCurrentIndex(i)
                break

    def set_config(self, state: dict):
        """恢复设备配置（兼容旧版扁平 dict 和新版嵌套 state）。"""
        if "params" in state or "config" in state:
            params = state.get("params", {})
            config_data = state.get("config", {})
            if "duration" in state:
                params = {**params, "duration": state["duration"]}
            self.load_params(params, config_data)
        else:
            self.load_params(state)
