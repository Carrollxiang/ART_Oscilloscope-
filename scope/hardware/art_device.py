"""
ART USB 采集卡设备驱动 — 基于 artdaq 库

将 artdaq (NI-DAQmx 兼容封装) 适配到 AcquisitionDevice 接口。
直接使用 artdaq.Task API，避免 artdaq_main.py 的全局 task 冲突。
"""

from __future__ import annotations

import logging
import threading
import traceback
from typing import Callable, Optional

import numpy as np

from scope.hardware.device import (
    AcquisitionDevice,
    DeviceConfig,
    DeviceInfo,
    DeviceHealthEvent,
    continuous_block_size,
)
from scope.hardware.trigger_detector import TriggerDetector
from scope.model import RawFrame

logger = logging.getLogger(__name__)

DEFAULT_DEVICE = "Dev42"
DEFAULT_AI_CHANNELS = "ai0:15"
DEFAULT_RATE = 30_000
DEFAULT_SAMPLES = 5000
DEFAULT_TIMEOUT = 5.0

# 故障恢复预算由 DeviceManager 统一管理；驱动不启动重连线程。

class ArtDevice(AcquisitionDevice):
    """
    ART USB 采集卡设备驱动。

    直接使用 artdaq.Task API (NI-DAQmx 兼容)。
    每个 ArtDevice 实例管理自己的 Task，无全局状态。
    """

    def __init__(
        self,
        device_name: str = DEFAULT_DEVICE,
        ai_channels: str = DEFAULT_AI_CHANNELS,
        terminal_config: str = "NRSE",
        min_val: float = -10.0,
        max_val: float = 10.0,
        trigger_source: str = "ai12",
        trigger_level: float = 1.0,
        trigger_slope: str = "rising",
        read_timeout: float = DEFAULT_TIMEOUT,
    ):
        super().__init__()

        self._device_name = device_name
        self._ai_channels = ai_channels
        self._terminal_config = terminal_config
        self._min_val = min_val
        self._max_val = max_val
        self._trigger_source = trigger_source
        self._trigger_level = trigger_level
        self._trigger_slope = trigger_slope

        self._task = None
        self._task_lock = threading.RLock()
        self._config: Optional[DeviceConfig] = None
        self._info = DeviceInfo(
            vendor_id=0xFFFF,
            product_id=0x0002,
            serial_number="ART-USB-001",
            channel_count=4,
            resolution_bits=16,
            max_sample_rate=250_000,
            firmware_version="artdaq-1.0",
        )
        self._running = False
        self._seq = 0
        self._read_timeout = read_timeout

        # 事件驱动采集
        self._done_event = threading.Event()
        self._awaiting_read = threading.Event()  # 读故障锁存；故障后保持停机，恢复由管理器建立新实例
        self._acquire_thread: Optional[threading.Thread] = None
        self._data_callback: Optional[Callable[[np.ndarray], None]] = None
        self._first_acquisition = True   # 首次采集 INFO，后续 rearm 用 DEBUG

        # 用于中断读取和启动，不承担自动恢复。
        self._reconnect_stop = threading.Event()

    # ── 生命周期 ────────────────────────────────────────────────

    def open(self) -> bool:
        """加载 artdaq 库。"""
        try:
            import artdaq as _artdaq
            self._artdaq = _artdaq
            from artdaq.constants import (
                AcquisitionType, TerminalConfiguration,
                Slope, Edge, WAIT_INFINITELY,
            )
            self._AcquisitionType = AcquisitionType
            self._TerminalConfiguration = TerminalConfiguration
            self._Slope = Slope
            self._Edge = Edge
            self._WAIT_INFINITELY = WAIT_INFINITELY
        except ImportError:
            logger.exception("artdaq 未安装, 请确认 Art_DAQ 驱动已安装")
            raise
        except OSError as e:
            logger.exception("加载 Art_DAQ.dll 失败")
            raise

        logger.info(
            f"ArtDevice 已创建: {self._device_name}/{self._ai_channels}, "
            f"{self._min_val}~{self._max_val}V"
        )
        return True

    def set_data_callback(self, callback: Callable[[np.ndarray], None]):
        """设置数据就绪回调 (采集线程回调，只处理 RawFrame)。"""
        self._data_callback = callback

    def close(self):
        """先中断读，确认旧采集线程退出后才允许新实例接管。"""
        if not self._reconnect_stop.is_set() or self._task is not None:
            self.stop_acquisition()
        for thread in (self._acquire_thread,):
            if thread and thread is not threading.current_thread() and thread.is_alive():
                thread.join(timeout=2.0)
                if thread.is_alive():
                    raise RuntimeError(f"{thread.name} 未能退出")
        logger.info("ArtDevice 已关闭")

    def start_acquisition(self, mark_stopped: bool = True):
        """
        配置并启动采集。

        按 NI-DAQmx 顺序:
          1. 创建 Task
          2. 添加 AI 电压通道
          3. 配置采样时钟
          4. 配置硬件触发 (可选)
          5. 启动 Task

        Args:
            mark_stopped: 失败时是否将 _running 置 False。
                首次启动应置停摆 (True); 正常 rearm 路径传 False,
                保持采集线程存活以便恢复后无缝续帧。
        """
        with self._task_lock:
            if mark_stopped:
                self._reconnect_stop.clear()
                self._done_event.clear()
                self._awaiting_read.clear()
            elif self._reconnect_stop.is_set():
                raise RuntimeError("设备已停止，取消重建")
            self._start_task(mark_stopped)

    def _start_task(self, mark_stopped: bool):
        cfg = self._config
        if cfg is None:
            raise RuntimeError("请先调用 configure()")

        self._close_task()

        try:
            task = self._artdaq.Task()
            self._task = task

            # 1. 添加 AI 电压通道 (逐通道设置独立量程)
            term_cfg = self._terminal_config.upper()
            term_map = {
                "DEFAULT": self._TerminalConfiguration.DEFAULT,
                "RSE": self._TerminalConfiguration.RSE,
                "NRSE": self._TerminalConfiguration.NRSE,
                "DIFFERENTIAL": self._TerminalConfiguration.DIFFERENTIAL,
                "PSEUDODIFFERENTIAL": self._TerminalConfiguration.PSEUDODIFFERENTIAL,
            }
            term = term_map.get(term_cfg, self._TerminalConfiguration.NRSE)
            n_ch = max(cfg.channels_enabled) + 1

            # 确保量程数组长度匹配
            while len(cfg.channel_min_vals) < n_ch:
                cfg.channel_min_vals.append(-10.0)
            while len(cfg.channel_max_vals) < n_ch:
                cfg.channel_max_vals.append(10.0)

            for ch_idx in cfg.channels_enabled:
                ch = f"{self._device_name}/ai{ch_idx}"
                task.ai_channels.add_ai_voltage_chan(
                    ch,
                    terminal_config=term,
                    min_val=cfg.channel_min_vals[ch_idx],
                    max_val=cfg.channel_max_vals[ch_idx],
                )

            # 2. 采样时钟 — 按采集模式配置
            #    continuous: 连续采集 + 软件触发帧化 (长期稳定, 不重建 Task);
            #                samps_per_chan 作为缓冲大小 (ART 驱动要求 >= 2;
            #                4 帧余量抗瞬时过载 -200279)
            #    finite:     有限点采集 + 硬件触发 (每帧重建 Task, 逐帧对齐)
            mode = getattr(cfg, "acquisition_mode", "continuous")
            if mode == "continuous":
                sample_mode = self._AcquisitionType.CONTINUOUS
                samps_per_chan = max(cfg.record_length * 4, 4096)
            else:
                sample_mode = self._AcquisitionType.FINITE
                samps_per_chan = cfg.record_length
            task.timing.cfg_samp_clk_timing(
                rate=cfg.sample_rate,
                sample_mode=sample_mode,
                samps_per_chan=samps_per_chan,
            )

            # 3. 硬件触发 (可选)
            if self._trigger_source:
                trig_ch = f"{self._device_name}/{self._trigger_source}"
                slope = (
                    self._Slope.RISING
                    if self._trigger_slope == "rising"
                    else self._Slope.FALLING
                )
                task.triggers.start_trigger.cfg_anlg_edge_start_trig(
                    trigger_source=trig_ch,
                    trigger_slope=slope,
                    trigger_level=self._trigger_level,
                )
                if self._first_acquisition:
                    logger.info(
                        f"硬件触发: src={trig_ch}, "
                        f"level={self._trigger_level}V, "
                        f"slope={self._trigger_slope}"
                    )
                else:
                    logger.debug(
                        f"rearm 触发: src={trig_ch}"
                    )

            # 4. DONE 事件仅 FINITE 模式注册
            #    (CONTINUOUS 模式由 _continuous_worker 软件触发帧化, 无 DONE 语义)
            if mode == "finite":
                task.register_done_event(self._on_task_done)

            # 5. 启动
            task.start()
            if self._reconnect_stop.is_set():
                raise RuntimeError("启动期间采集已停止")
            self._running = True

            # 6. 启动采集工作线程
            if self._acquire_thread is None or not self._acquire_thread.is_alive():
                self._acquire_thread = threading.Thread(
                    target=self._acquire_worker,
                    daemon=True,
                    name="art-acquire",
                )
                self._acquire_thread.start()

            if self._first_acquisition:
                logger.info(
                    f"采集已启动 [{mode}]: {cfg.sample_rate/1e3:.1f}kSa/s, "
                    f"{cfg.record_length}samples/ch, "
                    f"{len(cfg.channels_enabled)}ch"
                )
                self._first_acquisition = False
            else:
                logger.debug(
                    f"rearm [{mode}]: {cfg.sample_rate/1e3:.1f}kSa/s, "
                    f"{cfg.record_length}samples/ch"
                )

        except Exception as e:
            if mark_stopped:
                self._running = False
            # 关闭失败保留句柄，供 stop/close 再次释放。
            self._close_task()
            logger.error(f"启动采集失败: {e}")
            raise

    def stop_acquisition(self):
        """停止采集。"""
        self._reconnect_stop.set()
        self._running = False
        self._done_event.set()
        with self._task_lock:
            self._running = False
            if self._task is not None:
                try:
                    self._task.stop()
                except Exception as e:
                    logger.warning(f"stop_task 出错: {e}")
                finally:
                    self._close_task()
        logger.info("采集已停止")

    # ── 数据流 ─────────────────────────────────────────────────

    def read_chunk(self) -> np.ndarray:
        """
        从 ART 卡读取一帧数据 (FINITE 模式整帧读取)。

        Returns:
            ndarray, shape=(channels, samples), dtype=float32, 单位: 伏特

        Raises:
            TimeoutError: 读超时
        """
        if not self._running or self._task is None:
            raise RuntimeError("采集未运行")
        try:
            data = self._read_raw(self._config.record_length)
        except Exception as e:
            raise TimeoutError(f"ART 读取超时: {e}") from e
        self._seq += 1
        return data

    def _read_raw(self, n_samples: int) -> np.ndarray:
        """
        读取 n_samples 个样本 (channels, n_samples) float32。

        artdaq.Task.read() 返回 list of lists:
          [[ch1_s1, ch1_s2, ...], [ch2_s1, ch2_s2, ...]]
        失败抛异常 (由调用方转换为 TimeoutError)。
        """
        raw_data = self._task.read(
            number_of_samples_per_channel=n_samples,
            timeout=self._read_timeout,
        )
        data = np.array(raw_data, dtype=np.float32)
        if data.ndim == 1:
            data = data.reshape(1, -1)
        if data.ndim != 2 or not data.size:
            raise RuntimeError("未读到有效采样数据")
        return data

    def _trigger_channel_index(self) -> int:
        """从触发源名 (如 "ai12") 解析通道索引。"""
        s = str(self._trigger_source).lower()
        if s.startswith("ai"):
            try:
                channel = int(s[2:])
                if self._config is not None:
                    return self._config.channels_enabled.index(channel)
                return channel
            except ValueError:
                pass
        return 0

    def make_raw_frame(self, chunk: np.ndarray) -> RawFrame:
        """将原始数据组装成 RawFrame。"""
        return RawFrame(
            sequence_num=self._seq,
            data=chunk.copy(),
            sample_rate=self._config.sample_rate,
            source="art",
        )

    def rearm(self):
        """有限采集的正常换帧。失败即上报，由设备线程统一重连一次。"""
        if not self._running or self._reconnect_stop.is_set():
            return
        try:
            self.start_acquisition(mark_stopped=False)
        except Exception as exc:
            self._report_failure("重新触发失败", exc)

    def _report_failure(self, operation, exc):
        if self._reconnect_stop.is_set():
            return
        self._running = False
        self._awaiting_read.set()
        logger.exception("%s，停止本次采集并交给设备管理器", operation)
        if self._on_health_event:
            try:
                self._on_health_event(DeviceHealthEvent(
                    "stopped", 0, f"{operation}，{exc}", traceback.format_exc()))
            except Exception:
                logger.exception("设备故障上报失败；本次采集保持停止")

    # ── 配置 ───────────────────────────────────────────────────

    def configure(self, config: DeviceConfig):
        self._config = config
        self._first_acquisition = True  # 重配置后首次采集打 INFO
        n_ch = len(config.channels_enabled)
        while len(self._config.vertical_ranges) < n_ch:
            self._config.vertical_ranges.append(5.0)
        logger.info(
            f"ArtDevice 已配置: {n_ch}ch, "
            f"{config.sample_rate/1e3:.1f}kSa/s"
        )

    def get_config(self) -> DeviceConfig:
        return self._config or DeviceConfig()

    # ── Watchdog 支持 ──────────────────────────────────────────

    def ping(self) -> bool:
        """探活: 读取 1 个样本来验证设备在线。"""
        if self._task is None:
            return False
        try:
            self._task.read(number_of_samples_per_channel=1, timeout=1.0)
            return True
        except Exception:
            return False

    def reset(self) -> bool:
        """
        设备级 USB 重置 (ArtDAQ_ResetDevice), 释放被保留的硬件资源。

        -50103 (resource reserved) 表示设备端资源被保留, 仅重建 Task
        无法解决; 必须调用 DLL 的 ArtDAQ_ResetDevice 才能真正释放。
        """
        try:
            with self._task_lock:
                self._close_task()
            import ctypes
            from artdaq._lib import lib_importer
            raw = lib_importer.windll._library
            func = raw.ArtDAQ_ResetDevice
            func.argtypes = [ctypes.c_char_p]
            func.restype = ctypes.c_int
            ret = func(self._device_name.encode('ascii'))
            if ret != 0:
                logger.error(f"ArtDAQ_ResetDevice 失败, 错误码 {ret}")
                return False
            logger.info("设备级重置成功 (ArtDAQ_ResetDevice)")
            return True
        except Exception as e:
            logger.error(f"设备重置失败: {e}")
            return False

    def restore_state(self, config: DeviceConfig):
        self._config = config
        try:
            self.start_acquisition()
            logger.info("状态已恢复")
        except Exception as e:
            logger.error(f"状态恢复失败: {e}")
            raise

    # ── 内部 ───────────────────────────────────────────────────

    def _on_task_done(self, task_handle, status, callback_data):
        """
        NI-DAQmx DONE 事件回调 (在 DLL 线程中执行)。

        仅设置 Event 通知采集工作线程, 不在回调中做任何耗时操作。
        """
        self._done_event.set()
        return 0

    def _acquire_worker(self):
        """
        采集工作线程入口, 按采集模式分派:
          - continuous: 连续读取 + 软件触发帧化 (不重建 Task)
          - finite:     等 DONE 事件 → 读整帧 → 回调 → rearm (原逻辑)
        """
        mode = "continuous"
        if self._config is not None:
            mode = getattr(self._config, "acquisition_mode", "continuous")
        try:
            if mode == "continuous":
                self._continuous_worker()
            else:
                self._finite_worker()
        except Exception as exc:
            if self._reconnect_stop.is_set():
                return
            self._report_failure("采集线程异常", exc)

    def _finite_worker(self):
        """FINITE 模式: 等 DONE → 读整帧 → 回调 → rearm。"""
        while self._running:
            done = self._done_event.wait(timeout=0.5)
            if not done and not self._awaiting_read.is_set():
                if self.stream_progress is not None:
                    self.stream_progress.waiting_for_trigger()
                continue  # 正常等待硬件触发，不抢读尚未完成的 Task
            if not self._running:
                return
            self._done_event.clear()

            try:
                chunk = self.read_chunk()
            except Exception as exc:
                if self._running:
                    self._report_failure("有限采集读取失败", exc)
                return

            # 回调通知上层组帧
            if self._data_callback:
                self._data_callback(chunk)

            # rearm: 重建 Task, 注册新 DONE 回调, 等待下一次触发
            self.rearm()

    def _continuous_worker(self):
        """
        CONTINUOUS 模式: 循环读取数据块 → 软件触发帧化 → 回调。

        一次性 Task 连续采集 (硬件触发仅启动一次), 帧边界由
        TriggerDetector 在数据流中检测上升沿确定, 帧长 = record_length。
        任何读取失败都停止本会话，由 DeviceManager 在设备线程重连一次。
        """
        cfg = self._config
        if cfg is None:
            return
        frame_len = cfg.record_length
        # 读取块 = 帧长的 1/8 (更频繁读取, 及时清空驱动缓冲, 防 -200279)
        block = continuous_block_size(frame_len)
        detector = TriggerDetector(
            trigger_channel=self._trigger_channel_index(),
            level=self._trigger_level,
            frame_length=frame_len,
            slope=self._trigger_slope,
        )

        while self._running:
            try:
                chunk = self._read_raw(block)
            except Exception as exc:
                if self._running:
                    detector.reset()
                    self._report_failure("连续采集读取失败", exc)
                return

            if self.stream_progress is not None and not self.stream_progress.samples_read():
                detector.reset()  # 驱动未报错，但相邻块已经跨过静默时限
            for frame in detector.feed(chunk):
                self._seq += 1
                if self._data_callback:
                    self._data_callback(frame)

    def _close_task(self):
        if self._task is not None:
            self._task.close()
            self._task = None

    def _fire_health(self, state: str, attempt: int, message: str):
        """触发设备健康状态事件 (若上层注册了回调)。"""
        if self._reconnect_stop.is_set():
            return
        if state == "healthy" and self._awaiting_read.is_set():
            return  # rearm/重连成功不能替代读故障后的首次成功读取
        if self._on_health_event:
            try:
                self._on_health_event(DeviceHealthEvent(state, attempt, message))
            except Exception:
                logger.exception("设备健康回调失败")
