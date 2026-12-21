"""每个 ART 会话的采集进度。只记录单调时间，不调用驱动或轮询 Qt。"""

from __future__ import annotations

import threading
import time
from typing import Callable

from scope.runtime.device_status import ActiveConfig
from .device import continuous_block_size


def silence_timeout(config: ActiveConfig) -> float:
    """给长帧、正常读超时和低采样率下的最小读取块留出余量。"""
    frame_s = config.record_length / config.sample_rate
    if config.acquisition_mode == "finite":
        read_budget = frame_s + config.read_timeout + 0.5
    else:
        block_s = continuous_block_size(config.record_length) / config.sample_rate
        read_budget = max(2 * block_s, config.read_timeout + 0.5)
    return max(1.5, 3 * frame_s, read_budget)


class StreamWatchdog:
    """长间隔一旦发生就锁存。即使检查器稍后才运行，也不能被后到的心跳掩盖。"""

    def __init__(self, config: ActiveConfig, clock: Callable[[], float] = time.perf_counter):
        self.timeout = silence_timeout(config)
        self._clock = clock
        self._lock = threading.Lock()
        self._triggered_finite = config.acquisition_mode == "finite" and bool(config.trigger_source)
        self._continuous = config.acquisition_mode == "continuous"
        self.reset()

    def reset(self):
        with self._lock:
            self._last_progress = self._clock()
            self._last_frame = None
            self._phase = "starting"
            self._expired = False

    def resume(self):
        """保留恢复帧的实际到达时间，检查器调度延迟不能延长采集时限。"""
        with self._lock:
            self._expired = False

    def samples_read(self) -> bool:
        """返回本块和上一块是否连续。跨断流间隙时上层必须清空半帧。"""
        if not self._continuous:
            return True
        now = self._clock()
        with self._lock:
            continuous = now < self._last_progress + self.timeout
            self._record("samples", now)
            return continuous

    def waiting_for_trigger(self):
        """仅外部触发的 FINITE 可把正常的 DONE 等待作为存活依据。"""
        if self._triggered_finite:
            with self._lock:
                self._record("waiting_trigger", self._clock())

    def frame_received(self, acquired_at: float) -> bool:
        with self._lock:
            self._record("frame", acquired_at)
            self._last_frame = acquired_at
            return not self._expired

    def _record(self, phase: str, now: float):
        if now >= self._last_progress + self.timeout:
            self._expired = True
        self._last_progress = max(self._last_progress, now)
        self._phase = phase

    def expired(self) -> bool:
        with self._lock:
            if self._clock() >= self._last_progress + self.timeout:
                self._expired = True
            return self._expired

    def metrics(self) -> dict:
        with self._lock:
            now = self._clock()
            return {
                "phase": self._phase,
                "silence_timeout_s": self.timeout,
                "progress_age_s": now - self._last_progress,
                "frame_age_s": None if self._last_frame is None else now - self._last_frame,
            }
