"""只替换厂商 Task。真实 ArtDevice、触发检测、设备线程和运行时均参与测试。"""

import os
import sys
import threading
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class DaqBench:
    def __init__(self):
        self.tasks = []
        self.fail_next_mode = None
        self.fail_close = False
        self.fail_reopen = False
        self.gate = threading.Event()
        self.gate.set()
        self.signal = True
        self.bad_shape = False
        self.nonfinite_row = None
        self.overlapped = False

    def task(self):
        if self.tasks and not self.tasks[-1].closed:
            self.overlapped = True
            raise RuntimeError("another Task is still open")
        if self.tasks and self.fail_reopen:
            raise RuntimeError("injected driver unavailable on reopen")
        task = FakeTask(self)
        self.tasks.append(task)
        return task


class FakeTask:
    def __init__(self, bench):
        self.bench = bench
        self.creator = threading.current_thread().name
        self.channels = []
        self.ai_channels = SimpleNamespace(add_ai_voltage_chan=self.add_channel)
        self.timing = SimpleNamespace(cfg_samp_clk_timing=self.configure)
        self.triggers = SimpleNamespace(start_trigger=SimpleNamespace(
            cfg_anlg_edge_start_trig=self.trigger,
        ))
        self.done = None
        self.mode = self.trigger_source = None
        self.closed = False
        self.stopped = threading.Event()
        self.reads = 0

    def add_channel(self, channel, **kwargs):
        self.channels.append(channel)

    def configure(self, rate, sample_mode, samps_per_chan):
        self.rate = rate
        self.mode = sample_mode

    def trigger(self, trigger_source, **kwargs):
        self.trigger_source = trigger_source

    def register_done_event(self, callback):
        self.done = callback

    def start(self):
        if self.mode == self.bench.fail_next_mode:
            self.bench.fail_next_mode = None
            raise RuntimeError("injected Task start failure")
        if self.done and (not self.trigger_source or self.bench.signal):
            self.done(None, 0, None)

    def read(self, number_of_samples_per_channel, timeout):
        while not self.bench.gate.is_set():
            if self.stopped.wait(0.005):
                raise RuntimeError("stopped")
        if self.stopped.wait(0.012):
            raise RuntimeError("stopped")
        self.reads += 1
        size = number_of_samples_per_channel
        n_channels = len(self.channels) - int(self.bench.bad_shape)
        block = np.zeros((n_channels, size), dtype=np.float32)
        if self.bench.signal:
            block[:, size // 4:3 * size // 4] = 2.0
        if self.bench.nonfinite_row is not None:
            block[self.bench.nonfinite_row, :] = np.nan
        return block[0].tolist() if n_channels == 1 else block

    def stop(self):
        self.stopped.set()

    def close(self):
        self.stopped.set()
        if self.bench.fail_close:
            raise RuntimeError("injected Task close failure")
        self.closed = True


@pytest.fixture
def bench(monkeypatch):
    bench = DaqBench()
    driver = ModuleType("artdaq")
    constants = ModuleType("artdaq.constants")
    constants.AcquisitionType = SimpleNamespace(CONTINUOUS="continuous", FINITE="finite")
    constants.TerminalConfiguration = SimpleNamespace(
        DEFAULT=0, RSE=1, NRSE=2, DIFFERENTIAL=3, PSEUDODIFFERENTIAL=4,
    )
    constants.Slope = constants.Edge = SimpleNamespace(RISING=1, FALLING=2)
    constants.WAIT_INFINITELY = -1
    driver.Task = bench.task
    driver.constants = constants
    monkeypatch.setitem(sys.modules, "artdaq", driver)
    monkeypatch.setitem(sys.modules, "artdaq.constants", constants)
    monkeypatch.setitem(sys.modules, "artdaq._lib", None)
    try:
        yield bench
    finally:
        bench.gate.set()
        for task in bench.tasks:
            task.stop()
        assert not bench.overlapped
        for thread in threading.enumerate():
            if thread.name in {"art-acquire", "art-reconnect", "scope-device", "measurement-processor"}:
                thread.join(timeout=1)
                assert not thread.is_alive(), thread.name
