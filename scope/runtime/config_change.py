"""设备命令与终态回执。入队、启动成功和收到首帧是不同的事件。"""

from __future__ import annotations

import time
import uuid
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .device_status import DeviceStatus

if TYPE_CHECKING:
    from scope.hardware.device import DeviceConfig


@dataclass(frozen=True)
class ConfigResult:
    change_id: int
    request_id: str
    action: str
    outcome: str
    message: str
    status: DeviceStatus | None

    @property
    def ok(self) -> bool:
        return self.outcome in ("applied", "test_passed")


@dataclass(frozen=True)
class ConfigChange:
    device_config: DeviceConfig
    art_params: dict[str, Any]
    change_id: int
    timestamp: float = field(default_factory=time.monotonic)
    action: str = "apply"
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    completion: Future[ConfigResult] = field(default_factory=Future, repr=False, compare=False)

    def result(self, outcome: str, message: str, status: DeviceStatus | None) -> ConfigResult:
        return ConfigResult(self.change_id, self.request_id, self.action, outcome, message, status)

    def complete(self, result: ConfigResult) -> bool:
        """同一对象被重复投递时只完成一次。"""
        try:
            self.completion.set_result(result)
            return True
        except InvalidStateError:
            return False
