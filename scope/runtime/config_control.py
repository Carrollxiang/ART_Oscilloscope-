"""共享设备命令入口。编号和入队有序，调用者无需等待驱动。"""

from __future__ import annotations

import threading
from copy import deepcopy
from typing import TYPE_CHECKING

from .config_change import ConfigChange, ConfigResult
from .event_bus import BoundedQueue, EventBus


if TYPE_CHECKING:
    from scope.hardware.device import DeviceConfig


class ConfigControl:
    def __init__(self, event_bus: EventBus, consumer: BoundedQueue | None = None):
        self._bus = event_bus
        self._consumer = consumer
        self._lock = threading.Lock()
        self._closed = False
        self._change_id = 0
        self._rejected = 0

    @property
    def rejected(self) -> int:
        with self._lock:
            return self._rejected

    def submit(self, params: dict, config: DeviceConfig, *, action: str = "apply") -> ConfigChange:
        with self._lock:
            self._change_id += 1
            change = ConfigChange(deepcopy(config), deepcopy(params), self._change_id, action=action)
            if self._closed:
                result = change.result("shutdown", "正在退出，命令未入队", None)
            elif self._bus.publish("config.change", change, confirm=self._consumer):
                return change
            elif self._consumer is None:
                result = change.result("unavailable", "设备命令队列已满或服务不可用", None)
            else:
                result = change.result("queue_full", "设备命令队列已满，请稍后重试", None)
            self._rejected += 1
        self.finish(change, result)
        return change

    def finish(self, change: ConfigChange, result: ConfigResult):
        if change.complete(result):
            self._bus.publish("config.result", result)

    def close(self):
        with self._lock:
            self._closed = True
