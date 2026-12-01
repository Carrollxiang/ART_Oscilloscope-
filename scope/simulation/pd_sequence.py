"""Rabi scans at successive PD setpoints, with ART-owned DDS feedback."""

import copy
import threading

from scope.io.power_control import PowerIntent

from .lab import ArtClient
from .plant import finite
from .rydberg import RydbergModel
from .window_sequence import VirtualTiming, prepare_windows


class PdSequence:
    def __init__(self, port, timing_port):
        self.port = port
        self.timing_port = timing_port
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None
        self.data = {"state": "idle", "message": "等待开始", "points": [], "groups": []}

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def _update(self, **values):
        with self.lock:
            self.data.update(values)

    def start(self, *, targets_v, frequency_mhz, points, pulse_end_us):
        if not 1 <= len(targets_v) <= 20:
            raise ValueError("请输入 1–20 个 PD 目标")
        intents = [
            PowerIntent(frequency_hz=frequency_mhz * 1e6, power_mw=target_v,
                        ramp_s=0.1, tolerance_mw=0.01, settle_s=0.2, timeout_s=10)
            for target_v in targets_v
        ]
        for intent in intents:
            intent.validate()
        if type(points) is not int or not 2 <= points <= 201:
            raise ValueError("每组点数应为 2–201")
        pulse_end_us = finite(pulse_end_us, "脉冲终点", 0.01, 20)
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("时序正在运行")
            self.stop_event.clear()
            self.data = {"state": "running", "message": "正在发送 PD 目标",
                         "points": [], "groups": []}
            self.thread = threading.Thread(target=self._run, args=(intents, points, pulse_end_us),
                                           daemon=True, name="pd-sequence")
            self.thread.start()

    def cancel(self):
        self.stop_event.set()

    def _show_blank(self, state, count):
        self._update(message=(
            f"{state['target_mw']:.3f} V · 空循环 {count} 次 · "
            f"PD {state['measured_mw']:.3f} V · 连续达标 {state['stable_cycles']} 次"
        ))

    def _run(self, intents, points, pulse_end_us):
        generation = None
        error = None
        model = RydbergModel()
        try:
            with ArtClient(self.port) as art, VirtualTiming(self.timing_port) as timing:
                for group, intent in enumerate(intents, start=1):
                    if self.stop_event.is_set():
                        break
                    target = intent.power_mw
                    self._update(message=f"{target:.3f} V · 等待空循环")
                    accepted = art.command("set", **vars(intent))
                    generation = accepted["generation"]
                    permission = prepare_windows(art, timing, accepted, self.stop_event, self._show_blank)
                    if permission is None:
                        break
                    with self.lock:
                        self.data["groups"].append(dict(
                            group=group, target_v=target, blank_cycles=permission["blank_cycles"],
                            measured_v=permission["measured_mw"],
                        ))
                    for index in range(points):
                        if self.stop_event.is_set():
                            break
                        pulse = pulse_end_us * index / (points - 1)
                        frame, capture = timing.capture(
                            art, generation, pulse, require_ready=index == 0,
                        )
                        observation = model.acquire(pulse, capture["peak_mw"], capture["frequency_hz"], 500)
                        with self.lock:
                            self.data["points"].append(dict(
                                group=group, point=index + 1, pulse_us=pulse, target_v=target,
                                measured_v=frame["measured_mw"], amplitude=capture["amplitude"],
                                **observation,
                            ))
                            self.data["message"] = (
                                f"{target:.3f} V · 空循环 {permission['blank_cycles']} 次后达标 · "
                                f"扫描 {index + 1}/{points}"
                            )
        except Exception as exc:
            error = str(exc)
        finally:
            if generation is not None:
                try:
                    with ArtClient(self.port) as art:
                        held = art.command("hold", generation=generation)
                        if held["state"] == "fault":
                            raise RuntimeError(held["reason"])
                except Exception as exc:
                    error = error or f"保持输出失败：{exc}"
            if error:
                self._update(state="fault", message=error)
            elif self.stop_event.is_set():
                self._update(state="cancelled", message="已停止，DDS 幅度保持")
            else:
                self._update(state="completed", message="扫描完成，DDS 幅度保持")
