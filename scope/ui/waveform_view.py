"""
波形视图 — 基于 pyqtgraph 的多通道示波器波形显示

职责:
  - 多通道波形叠加显示 (每个通道不同颜色)
  - 图例显示 (通道名+颜色)
  - 触发位置标记
  - 网格、时间轴
  - 高性能渲染 (pyqtgraph 自动降采样)
"""

from __future__ import annotations

import logging
from typing import Optional, Callable

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, QRectF, QPointF
from PyQt6.QtGui import QColor, QPen

logger = logging.getLogger(__name__)

# 每通道最大显示点数 (降采样目标, 屏幕分辨率内足够清晰)
MAX_PLOT_POINTS = 2000

# 通道颜色 (最多支持 32 通道)
CHANNEL_COLORS = [
    QColor("#FFFF00"),  # CH1:  黄
    QColor("#00FFFF"),  # CH2:  青
    QColor("#FF00FF"),  # CH3:  紫
    QColor("#00FF00"),  # CH4:  绿
    QColor("#FFA500"),  # CH5:  橙
    QColor("#FF69B4"),  # CH6:  粉
    QColor("#87CEEB"),  # CH7:  天蓝
    QColor("#98FB98"),  # CH8:  淡绿
    QColor("#FFD700"),  # CH9:  金
    QColor("#DDA0DD"),  # CH10: 梅
    QColor("#40E0D0"),  # CH11: 碧绿
    QColor("#FF6347"),  # CH12: 番茄红
    QColor("#B0C4DE"),  # CH13: 灰蓝
    QColor("#F0E68C"),  # CH14: 卡其
    QColor("#C0C0C0"),  # CH15: 银灰
    QColor("#FFB6C1"),  # CH16: 浅粉
]

CHANNEL_NAMES = [f"CH{i+1}" for i in range(32)]


class MeasurementRegion(pg.LinearRegionItem):
    def mouseClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.select_callback()
            event.accept()
        else:
            super().mouseClickEvent(event)


class MeasurementLabel(pg.TextItem):
    def mouseClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.select_callback()
            event.accept()
        else:
            event.ignore()


class WaveformView:
    """
    波形视图控件 — 带图例的 pyqtgraph PlotWidget。
    """

    def __init__(self, parent_widget, channel_count: int = 16):
        self._channel_count = channel_count
        self._result_frame = self._result_snap = None
        self._dragging = set()
        self._measurement_items = {}
        self._selected_measurement = None
        self._measurement_specs = {}
        self._frame_duration_ms = 500.0
        self.on_measurement_selected = None
        self.on_window_changed = None
        self._curves: dict[int, pg.PlotDataItem] = {}
        self._trigger_line: Optional[pg.InfiniteLine] = None
        self._parent = parent_widget

        # 创建 PlotWidget
        self.plot_widget = pg.PlotWidget(parent=parent_widget)
        self.plot_widget.setLabel("left", "电压", units="V")
        self.plot_widget.setLabel("bottom", "时间", units="s")
        self.plot_widget.showGrid(x=True, y=True, alpha=0.3)
        # 软件渲染 (QPicture): OpenGL 路径在每帧 setData 时存在
        # GL 缓冲/纹理未释放导致的内存增长 (实测 ~500MB/h), 故默认关闭。
        try:
            self.plot_widget.useOpenGL(False)
        except Exception:
            pass
        self.plot_widget.setMouseEnabled(x=True, y=False)

        # 嵌入父容器
        if parent_widget.layout():
            while parent_widget.layout().count():
                item = parent_widget.layout().takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            parent_widget.layout().addWidget(self.plot_widget)
        else:
            from PyQt6.QtWidgets import QVBoxLayout
            layout = QVBoxLayout(parent_widget)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.addWidget(self.plot_widget)

        # 创建各通道曲线
        for ch in range(channel_count):
            color = CHANNEL_COLORS[ch % len(CHANNEL_COLORS)]
            pen = pg.mkPen(color=color, width=1.5)
            name = CHANNEL_NAMES[ch] if ch < len(CHANNEL_NAMES) else f"CH{ch+1}"
            curve = self.plot_widget.plot(pen=pen, name=name)
            curve.hide()
            self._curves[ch] = curve

        # ── 图例 (2列, 右上角) ──
        self._legend = pg.LegendItem(
            size=(120, 20),
            offset=(10, 10),
            brush=(30, 30, 30, 200),
            pen=(100, 100, 100),
            labelTextColor=(220, 220, 220),
            colCount=2,
        )
        self._legend.setParentItem(self.plot_widget.plotItem.vb)
        self._legend.anchor((1, 0), (1, 0), (10, 10))
        self._legend.setZValue(100)
        for ch in range(channel_count):
            curve = self._curves[ch]
            name = CHANNEL_NAMES[ch] if ch < len(CHANNEL_NAMES) else f"CH{ch+1}"
            self._legend.addItem(curve, name)

        # 触发线
        self._trigger_line = pg.InfiniteLine(
            pos=0.5, angle=90,
            pen=pg.mkPen(color="#FFFFFF", width=1, style=Qt.PenStyle.DashLine),
            label="触发",
        )
        self.plot_widget.addItem(self._trigger_line)

        # Y 轴固定 0~5.5V (不自动 scale); 仅 X 轴(时间)自动缩放
        self.plot_widget.enableAutoRange(axis="x")
        self.plot_widget.setYRange(0, 5.5, padding=0)
        self.plot_widget.setMouseEnabled(y=False)

        # 可见性状态 (与 ChannelPanel 同步)
        self._visible: dict[int, bool] = {ch: True for ch in range(channel_count)}
        self._on_visible_changed: Optional[Callable[[int, bool], None]] = None

        self._update_legend_appearance()
        # 图例点击: 使用 pyqtgraph 内置回调
        self._legend.sigSampleClicked.connect(self._on_legend_sample_clicked)

        logger.info("WaveformView 已创建 (2列图例)")

    def set_frame_duration(self, duration_ms):
        if duration_ms == self._frame_duration_ms:
            return
        self._frame_duration_ms = duration_ms
        for tag, (region, _) in self._measurement_items.items():
            row = self._measurement_specs[tag]
            if row.get_end_time() == 0 and tag not in self._dragging:
                region.blockSignals(True)
                region.setRegion((row.get_start_time() / 1000, duration_ms / 1000))
                region.blockSignals(False)

    def set_measurements(self, rows):
        self._result_snap = None
        self._dragging.clear()
        for region, label in self._measurement_items.values():
            self.plot_widget.removeItem(region)
            self.plot_widget.removeItem(label)
        self._measurement_items.clear()
        self._measurement_specs.clear()
        for index, row in enumerate(rows):
            if row.is_ratio():
                continue
            tag = row.stable_tag
            self._measurement_specs[tag] = row
            color = CHANNEL_COLORS[row.get_channel_index() % len(CHANNEL_COLORS)]
            end = row.get_end_time() or self._frame_duration_ms
            region = MeasurementRegion(
                values=(row.get_start_time() / 1000, end / 1000),
                movable=False, bounds=(0, 60), brush=pg.mkBrush(100, 100, 100, 12),
                pen=pg.mkPen(color, width=1), swapMode="block")
            label = MeasurementLabel(
                text=f"{row.get_channel()} · {row.get_name()}", color=color, anchor=(0, 1))
            label.setPos(row.get_start_time() / 1000, 5.3 - (index % 16) * 0.28)
            label.setZValue(30)
            region.setZValue(5)
            select = lambda t=tag: self.on_measurement_selected(t, False) if self.on_measurement_selected else None
            region.select_callback = label.select_callback = select
            for line_index, line in enumerate(region.lines):
                line.label = pg.InfLineLabel(line, text="{value:.4f} s", position=.15 + line_index * .12)
                line.label.hide()
                line.sigClicked.connect(lambda *_, t=tag: self.on_measurement_selected(t, False)
                                        if self.on_measurement_selected else None)
            region.sigRegionChanged.connect(lambda _, t=tag: self._window_preview(t))
            region.sigRegionChangeFinished.connect(lambda _, t=tag: self._window_finished(t))
            self.plot_widget.addItem(region)
            self.plot_widget.addItem(label)
            self._measurement_items[tag] = region, label
        self.select_measurement(self._selected_measurement)

    def select_measurement(self, tag, locate=False):
        self._selected_measurement = tag
        selected = self._measurement_specs.get(tag)
        for key, (region, label) in self._measurement_items.items():
            active = key == tag
            row = self._measurement_specs[key]
            region.setMovable(active and row.edit_button.isChecked())
            for line in region.lines:
                line.label.setVisible(active)
            region.setBrush(pg.mkBrush(100, 160, 220, 45 if active else 8))
            label.setOpacity(1 if active else 0.5)
            if row is selected:
                label.setText(f"{row.get_channel()} · {row.get_name()} · "
                              f"{row.get_start_time():g}–{row.get_end_time() or self._frame_duration_ms:g} ms · 等待本帧结果")
        for ch, curve in self._curves.items():
            curve.setOpacity(1 if selected is None or ch == selected.get_channel_index() else 0.3)
        if selected and locate:
            start = selected.get_start_time() / 1000
            end = (selected.get_end_time() or self._frame_duration_ms) / 1000
            width = max(end - start, 0.001)
            self.plot_widget.setXRange(max(0, start - width * .5), end + width * .5, padding=0)

        self.update_measurement_result(self._result_frame, self._result_snap)

    def _window_preview(self, tag):
        self._dragging.add(tag)
        region, label = self._measurement_items[tag]
        start, end = region.getRegion()
        label.setText(f"{self._measurement_specs[tag].get_channel()} · "
                      f"{start * 1000:.1f}–{end * 1000:.1f} ms · 待提交")
        label.setPos(start, label.pos().y())

    def _window_finished(self, tag):
        self._dragging.discard(tag)
        if self.on_window_changed:
            start, end = self._measurement_items[tag][0].getRegion()
            self.on_window_changed(tag, start * 1000, end * 1000)

    def update_measurement_result(self, frame, snap):
        self._result_frame, self._result_snap = frame, snap
        matched = (frame is not None and snap is not None and
                   (frame.source, frame.device_generation, frame.sequence_num) ==
                   (snap.source, snap.device_generation, snap.sequence_num))
        for tag, (_, label) in self._measurement_items.items():
            row = self._measurement_specs[tag]
            if tag != self._selected_measurement or tag in self._dragging:
                continue
            text = f"{row.get_channel()} · {row.get_name()} · "
            if matched:
                q = snap.plateau_quality.get(tag)
                if row.get_channel_index() < frame.n_channels:
                    sample = min(frame.n_samples - 1, int(row.get_start_time() / 1000 * frame.sample_rate))
                    y = float(frame.data[row.get_channel_index(), sample])
                    if np.isfinite(y):
                        label.setPos(row.get_start_time() / 1000, y)
                value = snap.get(tag)
                text += f"{row.get_start_time():g}–{row.get_end_time() or self._frame_duration_ms:g} ms · "
                text += f"{value:.4g} V" if value is not None else "无效"
                if q:
                    text += f" · Vpp {q.vpp:.4g} V · " + ("超限（反馈继续）" if q.exceeded else "平稳性通过")
            else:
                text += "等待本帧结果"
            label.setText(text)

    # ── 波形数据 ───────────────────────────────────────────────

    def update_waveform(self, ch: int, time_axis: np.ndarray, data: np.ndarray,
                        enabled: bool = True, color: Optional[QColor] = None):
        """更新通道波形数据 (自动降采样至 ~MAX_PLOT_POINTS 点以提升性能)。"""
        curve = self._curves.get(ch)
        if curve is None:
            return
        selected = self._measurement_specs.get(self._selected_measurement)
        temporary = selected is not None and ch == selected.get_channel_index()
        if (not enabled or not self._visible.get(ch, False)) and not temporary:
            curve.hide()
            return

        # 降采样: 均匀抽取至 MAX_PLOT_POINTS 点 (屏幕分辨率内, 降低 setData 数据量)
        n = len(data)
        stride = max(1, n // MAX_PLOT_POINTS)
        if stride > 1:
            data = data[::stride]
            time_axis = time_axis[::stride]

        curve.setData(time_axis, data)
        curve.show()
        if color:
            curve.setPen(pg.mkPen(color=color, width=1.5))

    def _update_legend_appearance(self):
        """更新图例条目外观: 可见→不透明, 隐藏→半透明+标注"""
        for ch in range(self._channel_count):
            if ch >= len(self._legend.items):
                continue
            sample, label = self._legend.items[ch]
            visible = self._visible.get(ch, False)
            name = CHANNEL_NAMES[ch] if ch < len(CHANNEL_NAMES) else f"CH{ch+1}"
            if visible:
                sample.setOpacity(1.0)
                label.setText(name)
                label.setAttr("color", (220, 220, 220))
            else:
                sample.setOpacity(0.25)
                label.setText(f"{name} (隐藏)")
                label.setAttr("color", (100, 100, 100))

    # ── 图例点击 ──────────────────────────────────────────────

    def _on_legend_sample_clicked(self, item):
        """图例点击回调: 切换对应通道的显隐。"""
        # item 是 (sample_curve, label) 元组, sigSampleClicked 发单个 LegendItem
        # 但 pyqtgraph 实际发的是被点击的 sample 曲线对象
        curve = item[0] if isinstance(item, tuple) else item
        for ch, c in self._curves.items():
            if c is curve:
                new_visible = not self._visible.get(ch, False)
                self.set_channel_visible(ch, new_visible)
                if self._on_visible_changed:
                    self._on_visible_changed(ch, new_visible)
                return

    # ── 可见性控制 ────────────────────────────────────────────

    def set_channel_visible(self, ch: int, visible: bool):
        """显示/隐藏指定通道的波形。"""
        self._visible[ch] = visible
        curve = self._curves.get(ch)
        if curve is None:
            return
        if visible:
            curve.show()
        else:
            curve.hide()
        self._update_legend_appearance()

    def is_channel_visible(self, ch: int) -> bool:
        return self._visible.get(ch, False)

    # ── 触发标记 ───────────────────────────────────────────────

    def set_trigger_position(self, position_ratio: float = 0.5):
        if self._trigger_line:
            self._trigger_line.setValue(position_ratio)

    # ── 缩放 ───────────────────────────────────────────────────

    def set_time_range(self, seconds_per_div: float):
        self.plot_widget.setXRange(0, seconds_per_div * 10)

    def set_voltage_range(self, volts_per_div: float):
        self.plot_widget.setYRange(-volts_per_div * 4, volts_per_div * 4)

    def clear_all(self):
        for curve in self._curves.values():
            curve.hide()
            curve.clear()

    def auto_range(self):
        self.plot_widget.enableAutoRange(axis="xy")
