"""Prepare each Rabi group with blank shots, then scan with window feedback."""

import json
import time

import rpyc

from scope.runtime.rabi_preparation import validate_rabi_request

from .lab import ArtClient
from .rydberg import RydbergModel
from .sequence import Sequencer


class VirtualTiming:
    """Drive the simulated switch and readout separately from ART's feedback endpoint."""

    def __init__(self, port):
        self.conn = rpyc.connect("127.0.0.1", port, config={"sync_request_timeout": 3})
        self.next_shot_at = 0.0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.conn.close()

    def capture(self, art, generation, pulse_us=None, *, require_ready=False):
        time.sleep(max(0.0, self.next_shot_at - time.monotonic()))
        status = art.status()
        Sequencer._check_generation(status, generation)
        if require_ready and not status["ready"]:
            raise RuntimeError("ART 尚未确认本组 PD 稳定")
        capture = json.loads(self.conn.root.timing_shot_json(pulse_us))
        self.next_shot_at = time.monotonic() + 0.1

        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            status = art.status()
            Sequencer._check_generation(status, generation)
            if status["last_valid_window_sequence"] == capture["sequence"]:
                return status, capture
            if status["sequence"] > capture["sequence"]:
                raise RuntimeError("ART 已跳过本次 PD 波形")
            time.sleep(0.01)
        raise TimeoutError("未收到本次 PD 波形的反馈")


def prepare_windows(client, timing, accepted, stop_event, on_blank):
    generation = accepted["generation"]
    Sequencer._check_generation(accepted, generation)
    blank_cycles = 0
    while not stop_event.is_set():
        state, _ = timing.capture(client, generation)
        blank_cycles += 1
        on_blank(state, blank_cycles)
        if state["ready"] and not stop_event.is_set():
            return dict(state, blank_cycles=blank_cycles)
    return None


class WindowSequencer(Sequencer):
    rabi_policy = "windows"

    def __init__(self, art_port, timing_port):
        super().__init__(art_port)
        self.timing_port = timing_port

    def _normalize_rabi_job(self, job):
        return validate_rabi_request(job)

    def _on_blank(self, state, count):
        with self.lock:
            self._event(f"空循环 {count}：PD {state['measured_mw']:.3f} V")

    def _run_rabi(self):
        generation = None
        started = time.monotonic()
        model = RydbergModel(self.rabi_job["seed"])
        try:
            with ArtClient(self.art_port) as client, VirtualTiming(self.timing_port) as timing:
                for index, group in enumerate(self.rabi_job["groups"]):
                    if self.cancel_event.is_set():
                        break
                    with self.lock:
                        self.index = index
                        self.phase = "preparing"
                        self._event(
                            f"组 {index + 1}：请求 {group['target_rabi_mhz']:g} MHz，等待 ART 查历史记录并稳光"
                        )
                    accepted = client.command(
                        "prepare_rabi", target_rabi_mhz=group["target_rabi_mhz"]
                    )
                    generation = accepted["generation"]
                    preparation = accepted["preparation"]
                    with self.lock:
                        self._event(
                            f"ART 采用记录 {preparation['record_id']}，PD 目标 {preparation['pd_target_v']:.3f} V"
                        )
                    permission = prepare_windows(client, timing, accepted, self.cancel_event, self._on_blank)
                    if permission is None:
                        break
                    prepared = time.monotonic() - started
                    with self.lock:
                        self.prepared.append(
                            {
                                "group": index + 1,
                                "generation": generation,
                                "prepared_elapsed_s": prepared,
                                "measured_mw": permission["measured_mw"],
                                "preparation": preparation,
                                "blank_cycles": permission["blank_cycles"],
                                "ready_confirmed": True,
                            }
                        )
                        self.phase = "window_feedback"
                        self._event(
                            f"空循环 {permission['blank_cycles']} 次后 PD 已达标，开始 Rabi 扫描"
                        )
                    for point, pulse in enumerate(self.rabi_job["pulse_us"]):
                        if self.cancel_event.is_set():
                            break
                        with self.lock:
                            self.point_index = point
                        result, capture = timing.capture(
                            client, generation, pulse, require_ready=point == 0,
                        )
                        observation = model.acquire(
                            pulse,
                            capture["peak_mw"],
                            capture["frequency_hz"],
                            self.rabi_job["atoms_per_point"],
                        )
                        row = dict(
                            group=index + 1,
                            point=point + 1,
                            target_rabi_mhz=group["target_rabi_mhz"],
                            nominal_rabi_mhz=group["target_rabi_mhz"],
                            record_id=preparation["record_id"],
                            ready_confirmed=True,
                            rabi_verified=False,
                            pulse_us=pulse,
                            target_pd_v=preparation["pd_target_v"],
                            target_mw=preparation["pd_target_v"],
                            measured_mw=result["measured_mw"],
                            amplitude=capture["amplitude"],
                            frequency_hz=capture["frequency_hz"],
                            generation=generation,
                            feedback_sequence=capture["sequence"],
                            window_updates=result["window_updates"],
                            prepared_elapsed_s=prepared,
                            acquired_elapsed_s=time.monotonic() - started,
                            policy="windows",
                            **observation,
                        )
                        with self.lock:
                            self.results.append(row)
                        self.cancel_event.wait(max(0.12, self.rabi_job["point_interval_s"]))
                    if self.cancel_event.is_set():
                        break
                self._pause_owned(generation, strict=True)
                with self.lock:
                    self.state = "cancelled" if self.cancel_event.is_set() else "completed"
                    self.phase = self.state
                    self._event("实验已结束，DDS 幅度保持")
        except Exception as exc:
            self._pause_owned(generation)
            with self.lock:
                self.state = self.phase = "fault"
                self.error = str(exc)
                self._event(str(exc))
