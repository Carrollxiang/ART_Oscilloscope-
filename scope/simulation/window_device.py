"""Passive PD waveform reader for the simulated acquisition device."""

import json
import threading

import numpy as np
import rpyc

from scope.hardware.device import DeviceHealthEvent
from scope.model import RawFrame


class WindowDevice:
    def __init__(self, port):
        self.port = port
        self.sequence = 0
        self.captured_at = None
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
        return RawFrame(
            self.sequence, data, self.config.sample_rate, timestamp=self.captured_at,
            feedback_windows=self.last_windows,
        )

    def _receive_capture(self, capture):
        self.sequence = capture["sequence"]
        self.captured_at = capture["captured_at"]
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
            (96, 103, capture["peak_mw"]),
        ]:
            data[4, int(begin * fs / 1000) : int(end * fs / 1000)] += level
        data[1, int(21 * fs / 1000) : int(29 * fs / 1000)] += 0.6
        self.last_windows = list(self.windows)
        self.callback(data)

    def _run(self):
        try:
            with rpyc.connect("127.0.0.1", self.port, config={"sync_request_timeout": 2}) as conn:
                while not self.stop_event.is_set():
                    capture = json.loads(conn.root.next_capture_json())
                    if capture is not None:
                        self._receive_capture(capture)
        except Exception as exc:
            if self.on_health_event is not None and not self.stop_event.is_set():
                self.on_health_event(DeviceHealthEvent("stopped", 0, f"模拟 PD 采集失败：{exc}"))
