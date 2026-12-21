"""不可变采集状态。代次隔离跨设备、跨恢复周期的帧，版本标识已接受的配置。"""

import math
from dataclasses import dataclass
from enum import Enum


class DeviceState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    HEALTHY = "healthy"
    SIMULATING = "simulating"
    RECONFIGURING = "reconfiguring"
    RECOVERING = "recovering"
    STALLED = "stalled"
    ERROR = "error"
    FATAL = "fatal"
    STOPPING = "stopping"


@dataclass(frozen=True)
class ActiveConfig:
    """已启动采集的配置摘要。来自软件提交值，不代表硬件读回值。"""

    device_name: str
    ai_channels: str
    sample_rate: float
    record_length: int
    acquisition_mode: str
    terminal_config: str = ""
    read_timeout: float = 0.0
    trigger_source: str = ""
    trigger_slope: str = ""
    trigger_level: float = 0.0


@dataclass(frozen=True)
class DeviceStatus:
    generation: int
    source: str
    state: str
    message: str
    config_revision: int = 0
    active: ActiveConfig | None = None
    silence_timeout_s: float = 0.0
    incident_id: str = ""
    recovery_attempt: int = 0
    requires_attention: bool = False

    @property
    def output_allowed(self) -> bool:
        return self.generation > 0 and self.source == "art" and self.state == DeviceState.HEALTHY

    def accepts_timestamp(self, acquired_at: float, now: float) -> bool:
        """真实写入只允许在本次采集的有效时间窗内使用原帧。"""
        return (
            isinstance(acquired_at, (int, float)) and math.isfinite(acquired_at)
            and acquired_at <= now
            and (self.silence_timeout_s == 0 or now < acquired_at + self.silence_timeout_s)
        )
