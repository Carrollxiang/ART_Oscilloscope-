"""
硬件抽象层 — AcquisitionDevice 基类

所有采集设备 (真实 ART USB 卡或模拟器) 实现此接口。
由 DeviceManager 管理 ArtDevice 和 SimulatorDevice 的采集会话。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Optional

import numpy as np

if TYPE_CHECKING:
    from .stream_watchdog import StreamWatchdog


def continuous_block_size(record_length: int) -> int:
    """驱动读取与断流时限共用的每通道采样块长度。"""
    return max(record_length // 8, 1024)


@dataclass
class DeviceConfig:
    """采集设备配置参数 (默认值与 ScopeApp 运行时一致: 16ch/15k/30kSa/s)"""
    sample_rate: float = 30_000           # 采样率 (Sa/s)
    channels_enabled: list[int] = field(default_factory=lambda: list(range(16)))
    vertical_ranges: list[float] = field(default_factory=lambda: [5.0] * 16)
    channel_min_vals: list[float] = field(default_factory=lambda: [-10.0] * 16)
    channel_max_vals: list[float] = field(default_factory=lambda: [10.0] * 16)
    trigger_source: int = 0
    trigger_level: float = 0.0
    trigger_slope: str = "rising"
    record_length: int = 15_000           # 每帧采样点
    acquisition_mode: str = "continuous"  # "continuous"(默认, 软件触发帧化) | "finite"(硬件触发每帧重建)


@dataclass
class DeviceInfo:
    """设备信息 — 由设备上报"""
    vendor_id: int = 0
    product_id: int = 0
    serial_number: str = ""
    channel_count: int = 4
    resolution_bits: int = 12
    max_sample_rate: float = 10_000_000
    firmware_version: str = ""


@dataclass
class DeviceHealthEvent:
    """设备健康状态变更事件"""
    state: str       # healthy / recovering / resetting / stopped / fatal
    attempt: int     # 当前重连尝试次数
    message: str     # 人类可读描述
    details: str = ""  # 原始异常堆栈；由驱动工作线程捕获


class AcquisitionDevice(ABC):
    """
    采集设备抽象基类

    关键设计:
    - open/close 配对使用
    - start/stop 控制采集流
    - read_chunk 是同步阻塞调用 (由独立线程执行)
    """

    def __init__(self):
        self._config: Optional[DeviceConfig] = None
        self._info: Optional[DeviceInfo] = None
        self._on_health_event: Optional[Callable[[DeviceHealthEvent], None]] = None
        self.stream_progress: StreamWatchdog | None = None

    # ── 生命周期 ────────────────────────────────────────────────

    @abstractmethod
    def open(self) -> bool:
        """打开设备连接"""
        ...

    @abstractmethod
    def close(self):
        """关闭设备连接"""
        ...

    @abstractmethod
    def start_acquisition(self):
        """开始采集"""
        ...

    @abstractmethod
    def stop_acquisition(self):
        """停止采集"""
        ...

    # ── 数据流 ─────────────────────────────────────────────────

    @abstractmethod
    def read_chunk(self) -> np.ndarray:
        """
        读取一块数据。
        返回 shape=(channels, samples) 的 float32 numpy 数组, 单位: 伏特。
        同步阻塞调用, 应在独立线程中执行。
        """
        ...

    @abstractmethod
    def set_data_callback(self, callback: Callable[[np.ndarray], None]):
        """
        注册数据回调 — 统一事件驱动接口。
        设备在每帧采集完成后调用 callback(chunk)，上层据此发布 RawFrame。
        """
        ...

    @abstractmethod
    def make_raw_frame(self, chunk: np.ndarray) -> "RawFrame":
        """
        将采集到的 chunk (shape=(channels, samples)) 包装为 RawFrame。
        """
        ...

    # ── 配置 ───────────────────────────────────────────────────

    @abstractmethod
    def configure(self, config: DeviceConfig):
        """
        应用设备配置。
        运行时通过 config.change 请求，由 DeviceManager 在新会话启动前下发。
        """
        ...

    @abstractmethod
    def get_config(self) -> DeviceConfig:
        """获取当前配置"""
        ...

    # ── Watchdog 支持 ──────────────────────────────────────────

    @abstractmethod
    def ping(self) -> bool:
        """
        探活。向设备发送短命令, 验证通信链路正常。
        返回 True 表示设备响应正常。
        """
        ...

    @abstractmethod
    def reset(self) -> bool:
        """
        USB 级重置。不涉及上层状态恢复。
        调用后设备应重新可枚举/可打开。
        """
        ...

    @abstractmethod
    def restore_state(self, config: DeviceConfig):
        """
        在 reset 或 reconnect 后, 恢复采集状态。
        将之前保存的 DeviceConfig 重新下发。
        """
        ...

    # ── 属性 ───────────────────────────────────────────────────

    @property
    def info(self) -> Optional[DeviceInfo]:
        """设备信息"""
        return self._info

    @property
    def config(self) -> Optional[DeviceConfig]:
        """当前配置"""
        return self._config

    # ── 事件 ───────────────────────────────────────────────────

    @property
    def on_health_event(self) -> Optional[Callable[[DeviceHealthEvent], None]]:
        return self._on_health_event

    @on_health_event.setter
    def on_health_event(self, callback: Optional[Callable[[DeviceHealthEvent], None]]):
        self._on_health_event = callback
