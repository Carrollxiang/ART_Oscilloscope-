"""Triggered multi-channel acquisition adapter for the original ScopeApp."""

import json
import queue
import threading
from concurrent.futures import Future

import numpy as np
import rpyc

from scope.model import RawFrame


class WindowDevice:
    def __init__(self, port):
        self.port = port
        self.mode = "monitor"
        self.sequence = 0
        self.latest = {}
        self.jobs = queue.Queue()
        self.stop_event = threading.Event()
        self.callback = None
        self.thread = None
        self.on_health_event = None
        self.rng = np.random.default_rng(91)
        self.windows = [(4, 96.0, 103.0)]
        self.last_windows = []

    def open(self):
        return True

    def configure(self, config):
        self.config = config

    def set_data_callback(self, callback):
        self.callback = callback

    def set_mode(self, mode):
        self.mode = mode

    def request_cycle(self, pulse_us):
        result = Future()
        self.jobs.put((pulse_us, result))
        return result

    def start_acquisition(self):
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, daemon=True, name="window-acquisition")
        self.thread.start()

    def stop_acquisition(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)

    def close(self):
        self.stop_acquisition()

    def make_raw_frame(self, data):
        self.sequence += 1
        return RawFrame(
            self.sequence, data, self.config.sample_rate, feedback_windows=self.last_windows
        )

    def _capture(self, conn, pulse_us):
        expected_mode = "preparing" if pulse_us is None else "windows"
        if self.mode != expected_mode:
            raise RuntimeError("当前采集模式不接受此触发")
        d = json.loads(conn.root.sample_json())
        if pulse_us is not None and not conn.root.run_pulse(0x443, 0, pulse_us):
            raise RuntimeError("模拟 DDS 未确认 Rabi 脉冲")
        self.latest = d
        n, fs = self.config.record_length, self.config.sample_rate
        data = self.rng.normal(0, 0.008, (16, n)).astype(np.float32)
        # A blank and a scan shot share the same illuminated PD window.
        for begin, end, level in [
            (21, 29, 0.35),
            (31, 39, 0.55),
            (41, 49, 0.25),
            (51, 59, 0.75),
            (61, 69, 0.45),
            (71, 79, 0.2),
            (96, 103, d["peak_mw"]),
        ]:
            data[4, int(begin * fs / 1000) : int(end * fs / 1000)] += level
        data[1, int(21 * fs / 1000) : int(29 * fs / 1000)] += 0.6
        self.last_windows = list(self.windows)
        self.callback(data)
        return dict(sequence=self.sequence, **d)

    def _run(self):
        try:
            with rpyc.connect("127.0.0.1", self.port, config={"sync_request_timeout": 2}) as conn:
                while not self.stop_event.is_set():
                    try:
                        pulse_us, result = self.jobs.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    if not result.set_running_or_notify_cancel():
                        continue
                    try:
                        result.set_result(self._capture(conn, pulse_us))
                    except Exception as exc:
                        result.set_exception(exc)
                        self.latest = dict(self.latest, acquisition_error=str(exc))
                    self.stop_event.wait(0.1)
        except Exception as exc:
            self.latest = dict(self.latest, acquisition_error=str(exc))
