"""EventBus 到 Qt 主线程的桥。采集停摆时照常转发状态和命令回执。"""

from __future__ import annotations

import logging

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from scope.runtime import EventBus

logger = logging.getLogger(__name__)


class UIBridge(QObject):
    signal_raw_frame = pyqtSignal(object)
    signal_fitted = pyqtSignal(object)
    signal_plateau_warning = pyqtSignal(object)
    signal_feedback_status = pyqtSignal(object)
    signal_device_status = pyqtSignal(object)
    signal_config_result = pyqtSignal(object)
    signal_measurement_status = pyqtSignal(object)
    signal_measurement_result = pyqtSignal(object)

    def __init__(self, event_bus: EventBus, parent=None):
        super().__init__(parent)
        self._event_bus = event_bus
        self._queues = {
            topic: event_bus.subscribe(topic)
            for topic in ("device.status", "config.result", "measurement.status", "measurement.result",
                          "feedback.status", "frame.raw", "frame.fitted")
        }
        self._metrics = {
            f"{name}_{counter}": 0
            for name in ("raw", "fitted", "status", "device", "result", "measurement", "measurement_result")
            for counter in ("emitted", "errors")
        }
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.poll)
        self._timer.start(50)

    @property
    def metrics(self) -> dict:
        return self._metrics.copy()

    def poll(self):
        """先转发状态，再转发帧。按周期取最新数据，避免高频信号积压。"""
        # 先取帧，再读取状态，避免在两次取队列之间错过新版本的唯一一帧。
        raw = self._queues["frame.raw"].dequeue_all()
        fitted = self._queues["frame.fitted"].dequeue_all()
        self.poll_status()
        # 普通显示只取最新值；本轮已收到的超限帧仍需提醒。
        for snap in fitted:
            if any(q.exceeded for q in snap.plateau_quality.values()):
                self.signal_plateau_warning.emit(snap)
        self._emit(raw[-1:], self.signal_raw_frame, "raw")
        self._emit(fitted[-1:], self.signal_fitted, "fitted")

    def poll_status(self):
        self._forward("device.status", self.signal_device_status, "device")
        self._forward("config.result", self.signal_config_result, "result", latest=False)
        self._forward("measurement.status", self.signal_measurement_status, "measurement")
        self._forward("measurement.result", self.signal_measurement_result, "measurement_result", latest=False)
        self._forward("feedback.status", self.signal_feedback_status, "status")

    def _forward(self, topic, signal, name, *, latest=True):
        items = self._queues[topic].dequeue_all()
        self._emit(items[-1:] if latest else items, signal, name)

    def _emit(self, items, signal, name):
        for item in items:
            try:
                signal.emit(item)
                self._metrics[f"{name}_emitted"] += 1
            except Exception:
                self._metrics[f"{name}_errors"] += 1
                logger.exception("UIBridge 转发 %s 失败", name)

    def stop(self):
        self._timer.stop()
        for topic, queue in self._queues.items():
            self._event_bus.unsubscribe(topic, queue)
            queue.dequeue_all()
