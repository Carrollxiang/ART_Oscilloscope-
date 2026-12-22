"""
RuntimeMetricsSnapshot — runtime.metrics topic 载荷

ScopeApplication 周期聚合各后台 worker 的 metrics 并发布，不依赖 UI 桥接。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class RuntimeMetricsSnapshot:
    """各运行时组件 metrics 聚合快照。"""

    measurement_processor: dict
    event_bus: dict
    config_worker: dict
    measurement_config_worker: dict
    feedback_command_worker: dict
    timestamp: float = field(default_factory=time.monotonic)
    device: dict = field(default_factory=dict)
