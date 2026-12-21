"""
runtime — 运行时基础设施 (v0.4)

提供:
  - BoundedQueue: 有界队列 + 背压策略
  - EventBus: 多 topic 数据分发路由器
  - FittedSnapshot: MeasurementProcessor 产出数据包
  - MeasurementSpec: 测量规格 (纯配置)
  - MeasurementProcessor: 测量处理器
  - ConfigControl / ConfigChange / ConfigResult: 设备命令入口、请求与回执
  - DeviceStatus / DeviceState / ActiveConfig: 设备状态与运行配置摘要
  - MeasurementControl / MeasurementSpecsChanged / MeasurementResult / MeasurementStatus: 测量命令与状态
  - MeasurementConfigWorker: 测量规格配置 worker
  - PidController / PidConfig: PID 控制器
"""

from .event_bus import BoundedQueue, DropStrategy, QueueStats, EventBus, TopicConfig
from .topics import create_runtime_bus
from .fitted_snapshot import FittedSnapshot
from .measurement_spec import MeasurementSpec
from .measurement_processor import MeasurementProcessor
from .config_change import ConfigChange, ConfigResult
from .config_control import ConfigControl
from .device_status import ActiveConfig, DeviceState, DeviceStatus
from .measurement_change import MeasurementResult, MeasurementSpecsChanged, MeasurementStatus
from .measurement_control import MeasurementControl
from .measurement_config_worker import MeasurementConfigWorker
from .pid_controller import PidConfig, PidController
from .feedback_status import FeedbackWorkerStatus, FeedbackStatusSnapshot
from .runtime_metrics import RuntimeMetricsSnapshot

__all__ = [
    "BoundedQueue",
    "DropStrategy",
    "QueueStats",
    "EventBus",
    "create_runtime_bus",
    "TopicConfig",
    "FittedSnapshot",
    "MeasurementSpec",
    "MeasurementProcessor",
    "ConfigChange",
    "ConfigControl",
    "ConfigResult",
    "ActiveConfig",
    "DeviceState",
    "DeviceStatus",
    "MeasurementControl",
    "MeasurementResult",
    "MeasurementStatus",
    "MeasurementSpecsChanged",
    "MeasurementConfigWorker",
    "PidConfig",
    "PidController",
    "FeedbackWorkerStatus",
    "FeedbackStatusSnapshot",
    "RuntimeMetricsSnapshot",
]
