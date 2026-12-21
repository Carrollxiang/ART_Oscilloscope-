"""
主窗口控制器 — 整合所有面板和背后数据流

前端 (.ui 文件) 与 后端 (控制器代码) 的桥梁。
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from typing import Optional

import numpy as np
from PyQt6 import uic
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import QFileDialog, QMainWindow, QVBoxLayout, QMessageBox, QLabel

from scope.model import RawFrame
from scope.runtime import (
    ConfigChange, ConfigControl, ConfigResult, DeviceStatus, FittedSnapshot, FeedbackStatusSnapshot,
    MeasurementControl, MeasurementStatus,
)
from scope.io import FeedbackManager
from scope.io.feedback_control import FeedbackControl
from scope.hardware import DeviceConfig
from .waveform_view import WaveformView
from .panels.channel_panel import ChannelPanel
from .panels.measurement_panel import MeasurementPanel
from .panels.feedback_panel import FeedbackPanel
from .panels.device_panel import DevicePanel
from .mini_chart import MiniChartWidget
from scope.config.settings import ConfigManager

logger = logging.getLogger(__name__)

UI_PATH = "scope/ui/main_window.ui"

class MainWindow(QMainWindow):
    """
    示波器主窗口。

    架构:
      - main_window.ui 定义布局
      - 子控件通过 objectName 访问 (uic.loadUi 自动绑定)
      - 各 panel 控制器用组合而非继承
      - UIBridge 转发采集数据、状态和配置回执
    """


    def __init__(self, feedback_manager: Optional[FeedbackManager] = None,
                 async_loop=None, event_bus=None, feedback_control=None, config_control=None,
                 measurement_control: MeasurementControl | None = None):
        super().__init__()
        self._async_loop = async_loop
        self._event_bus = event_bus
        self._config_control = config_control or (
            ConfigControl(event_bus) if event_bus is not None else None
        )
        self._pending_config: dict[str, ConfigChange] = {}
        self._hardware_fault_dialog = None
        self._shown_hardware_incidents = set()
        self._pending_feedback_load = None
        self._device_status: DeviceStatus | None = None
        self._measurement_status: MeasurementStatus | None = None
        self._feedback_control = feedback_control or (
            FeedbackControl(event_bus) if event_bus is not None else None
        )

        # ── 加载 UI ──
        uic.loadUi(UI_PATH, self)

        # ── 设备健康提示 (状态栏右侧) ──
        self._health_label = QLabel("")
        self._health_label.setStyleSheet("color: #FFA500; font-size: 11px;")
        self.statusBar().addPermanentWidget(self._health_label)
        self._health_label.setTextFormat(Qt.TextFormat.PlainText)

        # ── 波形视图 (替换 waveformContainer) ──
        self.waveform = WaveformView(self.waveformContainer, channel_count=16)

        # ── 通道面板 (替换 channelList) ──
        self.channel_panel = ChannelPanel(channel_count=16)
        self._embed_widget(self.tabChannels.layout(), self.channel_panel)
        self.channel_panel.channel_changed.connect(self._on_channel_changed)

        # 初始可见性: 默认打开全部通道 (由 ChannelPanel 的复选框控制)
        for ch in range(16):
            visible = self.channel_panel.is_channel_enabled(ch)
            self.waveform.set_channel_visible(ch, visible)

        # 图例点击 → 同步通道面板复选框
        self.waveform._on_visible_changed = self._on_legend_toggle

        # 强制垂直分割: 波形区 2/3, 底部 1/3
        cl = self.centralWidget().layout()
        if cl:
            cl.setStretch(0, 1)  # waveformContainer
            cl.setStretch(1, 1)  # bottomSplitter
        # 水平分割: 迷你图 1/4, 配置Tab 3/4
        bs = getattr(self, 'bottomSplitter', None)
        if bs:
            bs.setSizes([300, 900])

        # ── 迷你图 (左下角持久化) ──
        self.mini_chart = MiniChartWidget()
        # 填入 miniChartContainer 的布局
        mc_lay = self.miniChartContainer.layout() or QVBoxLayout(self.miniChartContainer)
        self.miniChartContainer.setLayout(mc_lay)
        while mc_lay.count():
            item = mc_lay.takeAt(0)
            if item.widget(): item.widget().deleteLater()
        mc_lay.addWidget(self.mini_chart)

        # ── 设备面板 (替换触发) ──
        self.device_panel = DevicePanel()
        self._embed_widget(self.tabDevice.layout(), self.device_panel)
        self.device_panel.config_requested.connect(self._on_device_config)
        self.device_panel.retry_requested.connect(self._retry_device)
        self.device_panel.test_requested.connect(
            lambda params, config: self._on_device_config(params, config, action="test")
        )

        # ── 测量面板 (动态行) ──
        default_measurements = ConfigManager.load_default_measurements()
        self.measure_panel = MeasurementPanel(
            self.tabMeasurements,
            event_bus=event_bus,
            initial_measurements=default_measurements,
            measurement_control=measurement_control,
        )
        self.measure_panel.set_name_change_callback(
            lambda: self.feedback_panel.on_status_update(self.feedback_panel._last_status)
            if hasattr(self, 'feedback_panel') and self.feedback_panel._last_status
            else None
        )

        self.measure_panel.on_visual_changed = lambda: self.waveform.set_measurements(self.measure_panel._rows)
        self.measure_panel.on_selection = self.waveform.select_measurement
        self.waveform.on_measurement_selected = self.measure_panel.select_measurement
        self.waveform.on_window_changed = self.measure_panel.apply_window
        self.waveform.set_measurements(self.measure_panel._rows)

        # ── 反馈面板 ──
        self._feedback_mgr = feedback_manager or FeedbackManager()
        self.feedback_panel = FeedbackPanel(
            parent_widget=self.tabFeedback,
            feedback_manager=self._feedback_mgr,
            measurement_panel=self.measure_panel,
            status_callback=self._update_status_bar,
            async_loop=getattr(self, '_async_loop', None),
            event_bus=self._event_bus,
            feedback_control=self._feedback_control,
        )
        self._embed_widget(self.tabFeedback.layout(), self.feedback_panel)

        # ── 初始化 MeasurementBar / StatusBar ──
        self._update_status_bar()

        # ── 信号连接 ──
        self._connect_actions()

        # ── 显示合并刷新 (QTimer 节流 + 丢旧留新) ──
        # 采集线程到达的 raw/fitted 先缓存, 由 20Hz 定时器统一刷新,
        # 避免高频 emit 导致 Qt 事件队列积压/渲染层对象累积 (内存增长)。
        self._displayed_frame = None
        self._raw_display_cache = OrderedDict()
        self._latest_frame = None
        self._latest_fitted = None
        self._frame_dirty = self._fitted_dirty = False
        self._time_axis_cache: tuple = None  # ((sample_rate, n_samples), np.ndarray)
        self._ui_flush_timer = QTimer()
        self._ui_flush_timer.setInterval(50)  # 20Hz 显示上限
        self._ui_flush_timer.timeout.connect(self._flush_ui)
        self._ui_flush_timer.start()

        logger.info("MainWindow 初始化完成")

    def _save_config(self):
        """保存当前配置到 JSON 文件。"""
        path, _ = QFileDialog.getSaveFileName(
            self, "保存配置", ConfigManager.default_filepath(),
            "JSON 配置 (*.json)")
        if path:
            ConfigManager.save_to_file(self, path)

    def _load_config(self):
        """从 JSON 文件加载配置 — 回填 UI，可选发布控制面命令。"""
        path, _ = QFileDialog.getOpenFileName(
            self, "加载配置", ConfigManager.default_filepath(),
            "JSON 配置 (*.json)")
        if not path:
            return

        result = ConfigManager.load_from_file(self, path)
        if not result:
            return

        # 新文件即使没有反馈段，也要取消前一份文件尚未投递的恢复。
        self._pending_feedback_load = None
        # ── 设备配置 → 问用户是否应用到硬件 ──
        device_info = result.get("device")
        if device_info is not None and self._event_bus:
            reply = QMessageBox.question(
                self,
                "应用设备配置",
                "是否将设备配置应用到硬件？\n\n"
                "选择「是」会重建设备（当前采集会中断）。\n"
                "选择「否」只回填 UI，不生效到硬件。",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._on_device_config(device_info["params"], device_info["config"])

        # ── 反馈配置 → 走 EventBus 控制面 ──
        fw = result.get("feedback_workers")
        if fw is not None:
            self.restore_feedback(fw)

        self._update_status_bar()

    def restore_feedback(self, configs, *, source="_batch_"):
        """启动与手动加载都等待对应的测量回执。即使没有采集帧也能推进。"""
        self._pending_feedback_load = (
            self.measure_panel.latest_change, self.feedback_panel.last_manual_request_id, configs, source,
        )
        self._poll_feedback_load()

    def _poll_feedback_load(self):
        if self._pending_feedback_load is None:
            return
        change, manual_id, configs, source = self._pending_feedback_load
        if manual_id != self.feedback_panel.last_manual_request_id:
            message = "已手动操作反馈，已取消本次反馈加载"
        elif not change or change is not self.measure_panel.latest_change:
            message = "测量请求已改变或未连接，已取消本次反馈加载"
        elif not change.completion.done():
            return
        elif not (result := change.completion.result()).ok:
            message = f"测量 #{change.change_id} 未生效，未加载反馈。{result.message}"
        else:
            self._pending_feedback_load = None
            self.feedback_panel.load_batch(configs, source, result.status.revision)
            return
        self._pending_feedback_load = None
        self.statusBar().showMessage(message, 8000)
        logger.warning("%s", message)

    def _on_device_config(self, params: dict, config: DeviceConfig, *, action: str = "apply"):
        """面板与文件加载共享编号和回执通道，提交时不等待硬件。"""
        if self._config_control is None:
            self.device_panel.show_result(ConfigResult(
                0, "", action, "unavailable", "设备服务未连接", None,
            ))
            return
        command = self._config_control.submit(params, config, action=action)
        self._pending_config[action] = command
        if command.completion.done():
            self._on_config_result(command.completion.result())
        else:
            self.device_panel.show_pending(action, command.change_id)

    def _on_config_result(self, result: ConfigResult):
        pending = self._pending_config.get(result.action)
        if pending and pending.request_id == result.request_id:
            del self._pending_config[result.action]
            self.device_panel.show_result(result)

    def _on_legend_toggle(self, ch: int, visible: bool):
        """图例点击切换时, 同步通道面板的复选框。"""
        # ChannelPanel 的复选框切换会触发 channel_changed 信号
        # 我们直接设置复选框状态, 但不额外 emit 事件
        block = self.channel_panel._controls[ch]["enable"].blockSignals(True)
        self.channel_panel._controls[ch]["enable"].setChecked(visible)
        self.channel_panel._controls[ch]["enable"].blockSignals(block)

    # ── UIBridge 连接 (v0.4 数据面桥接) ─────────────────────

    def connect_ui_bridge(self, ui_bridge):
        """
        连接 UIBridge 的信号到 UI 更新槽函数。

        取代旧的 data_received → update_display 路径。
        """
        ui_bridge.signal_raw_frame.connect(self._on_ui_raw_frame)
        ui_bridge.signal_fitted.connect(self._on_ui_fitted)
        ui_bridge.signal_plateau_warning.connect(self._on_plateau_warning)
        ui_bridge.signal_feedback_status.connect(self._on_ui_feedback_status)
        ui_bridge.signal_device_status.connect(self._on_device_status)
        ui_bridge.signal_config_result.connect(self._on_config_result)
        ui_bridge.signal_measurement_status.connect(self._on_measurement_status)
        ui_bridge.signal_measurement_result.connect(self.measure_panel.show_result)

    def _on_ui_raw_frame(self, frame: RawFrame):
        """原始帧到达 → 缓存最新帧, 由 _flush_ui 节流刷新波形。"""
        if self._device_status and frame.device_generation != self._device_status.generation:
            return
        key = (frame.source, frame.device_generation, frame.sequence_num)
        self._raw_display_cache[key] = frame
        while len(self._raw_display_cache) > 4:
            self._raw_display_cache.popitem(last=False)
        self._latest_frame = frame
        self._frame_dirty = True

    def _on_plateau_warning(self, snap):
        if self._measurement_status and snap.measurement_revision != self._measurement_status.revision:
            return
        if self._device_status and snap.device_generation != self._device_status.generation:
            return
        self.measure_panel.show_plateau_warnings(snap)

    def _on_ui_fitted(self, fitted_snapshot: FittedSnapshot):
        """拟合结果到达 → 测量面板立即更新 (轻量), MiniChart 缓存后合并刷新。"""
        if self._measurement_status and fitted_snapshot.measurement_revision != self._measurement_status.revision:
            return
        if self._device_status and fitted_snapshot.device_generation != self._device_status.generation:
            return
        try:
            if hasattr(self, 'measure_panel'):
                self.measure_panel.update_from_fitted(fitted_snapshot)
            self._latest_fitted = fitted_snapshot
            self._fitted_dirty = True
        except Exception as e:
            logger.error(f"拟合结果更新异常: {e}", exc_info=True)

    def _flush_ui(self):
        """合并刷新: 波形 + MiniChart (20Hz 上限, 丢旧留新)。"""
        # 观察者队列有界，界面繁忙时仍可从自己的命令获取终态。
        self.measure_panel.poll_result()
        self._poll_feedback_load()
        for command in list(self._pending_config.values()):
            if command.completion.done():
                self._on_config_result(command.completion.result())
        # 独立消费，单独到达的原始帧不能把上一条测量再次写入趋势图。
        frame_dirty, fitted_dirty = self._frame_dirty, self._fitted_dirty
        self._frame_dirty = self._fitted_dirty = False
        try:
            render_frame = self._latest_frame if frame_dirty else None
            snap = self._latest_fitted
            if fitted_dirty and snap is not None and self.measure_panel.matches_applied_snapshot(snap):
                paired = self._raw_display_cache.get((snap.source, snap.device_generation, snap.sequence_num))
                if paired is not None:
                    render_frame = paired
            if render_frame is not None:
                self._render_waveform(render_frame)
                self._displayed_frame = render_frame
            if fitted_dirty and self._latest_fitted is not None:
                self._render_mini_chart(self._latest_fitted)
            if frame_dirty or fitted_dirty:
                matched_snap = self._latest_fitted if self.measure_panel.matches_applied_snapshot(self._latest_fitted) else None
                self.waveform.update_measurement_result(self._displayed_frame, matched_snap)
        except Exception as e:
            logger.error(f"合并刷新异常: {e}", exc_info=True)

    def _render_waveform(self, frame: RawFrame):
        """主波形渲染 (time_axis 按采样率缓存复用)。"""
        self.waveform.set_frame_duration(frame.n_samples / frame.sample_rate * 1000)
        t = self._cached_time_axis(frame.sample_rate, frame.n_samples)
        for ch in range(frame.n_channels):
            visible = self.waveform.is_channel_visible(ch)
            color = self.channel_panel.get_channel_color(ch)
            self.waveform.update_waveform(
                ch=ch,
                time_axis=t,
                data=frame.data[ch],
                enabled=visible,
                color=color,
            )
        self._update_status_bar(frame)

    def _render_mini_chart(self, fitted_snapshot: FittedSnapshot):
        """用当前规格版本的有效测量值刷新趋势图。"""
        flat = fitted_snapshot.as_flat_dict()
        if flat and hasattr(self, 'mini_chart') and hasattr(self, 'measure_panel'):
            self.mini_chart.set_display_names(self.measure_panel.get_display_name_mapping())
            self.mini_chart.add_data(flat)
            self.mini_chart.refresh_now()

    def _on_measurement_status(self, status: MeasurementStatus):
        previous = self._measurement_status
        if previous and status.revision <= previous.revision:
            return
        self._measurement_status = status
        self._latest_fitted = None
        self._fitted_dirty = False
        self.waveform.update_measurement_result(None, None)
        unchanged = {key for key, version in status.tag_versions.items()
                     if previous and previous.tag_versions.get(key) == version}
        self.mini_chart.retain_keys(unchanged)
        self.measure_panel.clear_changed_values(unchanged)

    def _cached_time_axis(self, sample_rate: float, n_samples: int) -> np.ndarray:
        """按 (采样率, 点数) 缓存 time_axis, 避免每帧重建大数组。"""
        key = (sample_rate, n_samples)
        if self._time_axis_cache and self._time_axis_cache[0] == key:
            return self._time_axis_cache[1]
        axis = np.arange(n_samples, dtype=np.float64) / sample_rate
        self._time_axis_cache = (key, axis)
        return axis

    def _update_status_bar(self, frame: RawFrame = None):
        """更新底部信息条（帧信息部分）"""
        if frame:
            sample_rate = self._format_sample_rate(frame.sample_rate)
            self.statusSampling.setText(f"采样率: {sample_rate}")
            self.statusFrames.setText(f"帧 #: {frame.sequence_num}")
            self.statusTrigger.setText(f"触发: {frame.n_channels}ch")

    def _on_device_status(self, status: DeviceStatus):
        if self._device_status and status.generation <= self._device_status.generation:
            return
        self._device_status = status
        self._latest_frame = self._latest_fitted = None
        self._displayed_frame = None
        self._raw_display_cache.clear()
        self.waveform.update_measurement_result(None, None)
        self._frame_dirty = self._fitted_dirty = False
        self.waveform.clear_all()
        self.mini_chart.clear_all()
        self.measure_panel.update_from_fitted(FittedSnapshot())
        self.statusFrames.setText("帧 # —")
        self.statusSampling.setText("采样率 —")
        self.statusTrigger.setText("触发 —")
        self.device_panel.show_device_status(status)
        label = "ART 采集正常" if status.output_allowed else status.message
        self._health_label.setText(label if len(label) <= 35 else label[:34] + "…")
        self._health_label.setToolTip(status.message)
        color = {"healthy": "#4CAF50", "stalled": "#F44", "error": "#F44", "fatal": "#F44"}.get(status.state, "#FFA500")
        self._health_label.setStyleSheet(f"color: {color}; font-size: 11px;")
        if status.requires_attention:
            self._show_hardware_fault(status)
        elif self._hardware_fault_dialog:
            self._hardware_fault_dialog.close()

    def _retry_device(self):
        if "retry" in self._pending_config:
            return
        self._on_device_config({}, DeviceConfig(), action="retry")

    def _show_hardware_fault(self, status):
        key = status.incident_id or str(status.generation)
        if key in self._shown_hardware_incidents:
            return
        self._shown_hardware_incidents.add(key)
        if self._hardware_fault_dialog:
            self._hardware_fault_dialog.close()
        dialog = QMessageBox(self)
        dialog.setWindowTitle("硬件采集恢复失败")
        dialog.setIcon(QMessageBox.Icon.Critical)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(status.message)
        dialog.setInformativeText("自动恢复已停止。请检查设备、驱动与接线；处理后可重试连接。真实反馈需手动放行。")
        retry = dialog.addButton("重试连接", QMessageBox.ButtonRole.ActionRole)
        dialog.addButton(QMessageBox.StandardButton.Close)
        dialog.buttonClicked.connect(lambda button: self._retry_device()
            if button is retry and self._device_status and self._device_status.requires_attention
            and self._device_status.incident_id == status.incident_id else None)
        dialog.setModal(False)
        self._hardware_fault_dialog = dialog
        def closed(*_):
            if self._hardware_fault_dialog is dialog:
                self._hardware_fault_dialog = None
            dialog.deleteLater()
        dialog.finished.connect(closed)
        dialog.show()

    def _on_ui_feedback_status(self, snapshot: FeedbackStatusSnapshot):
        """反馈状态更新 → 反馈面板 + 状态栏。"""
        if hasattr(self, 'feedback_panel'):
            self.feedback_panel.on_status_update(snapshot)

        running = snapshot.running_count
        total = snapshot.total_count
        paused = total - running
        status_parts = []
        if running:
            status_parts.append(f"{running} 运行")
        if paused:
            status_parts.append(f"{paused} 暂停")
        if not running and not paused:
            status_parts.append("0 活跃")
        self.statusFeedback.setText(f"反馈: {' | '.join(status_parts)}/{total}")

    # ── 内部 ──────────────────────────────────────────────────

    def _connect_actions(self):
        """连接菜单动作"""
        self.actionSaveConfig.triggered.connect(self._save_config)
        self.actionLoadConfig.triggered.connect(self._load_config)
        self.actionQuit.triggered.connect(self.close)
        self.actionAbout.triggered.connect(self._show_about)
        self.actionResetLayout.triggered.connect(
            lambda: logger.info("重置布局 (待实现)")
        )

    def _show_about(self):
        QMessageBox.about(
            self,
            "关于 数字示波器",
            "数字示波器 v0.1\n"
            "基于 PyQt6 + pyqtgraph + rpyc\n"
            "驱动 ART 多通道 USB 采集卡",
        )

    def _on_channel_changed(self, ch: int, key: str, value):
        """通道参数变化回调"""
        logger.debug(f"通道 CH{ch+1} {key} → {value}")

        if key == "enabled":
            self.waveform.set_channel_visible(ch, bool(value))

    def _embed_widget(self, layout, widget):
        """将 widget 填入指定 layout"""
        if layout is None:
            return
        # 清空布局
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        layout.addWidget(widget)

    @staticmethod
    def _format_sample_rate(rate: float) -> str:
        if rate >= 1_000_000:
            return f"{rate/1e6:.1f} MSa/s"
        elif rate >= 1_000:
            return f"{rate/1e3:.1f} kSa/s"
        else:
            return f"{rate:.0f} Sa/s"
