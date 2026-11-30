"""A master sequencer which knows optical targets, never DDS amplitude commands."""
from __future__ import annotations

from dataclasses import asdict
import copy
import threading
import time

from scope.io.power_control import PowerIntent
from .lab import ArtClient


def validate_plan(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError("时序应包含 1～100 步")
    result = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"第 {i+1} 步必须是对象")
        values = dict(row)
        dwell = values.pop("dwell_s", 0.7)
        from .plant import finite
        dwell = finite(dwell, "dwell_s", 0, 30)
        intent = PowerIntent(**values)
        intent.validate()
        result.append(dict(**asdict(intent), dwell_s=dwell))
    return result


def demo_plan():
    return [dict(frequency_hz=f*1e6, power_mw=p, ramp_s=0.4,
                 settle_s=0.35, timeout_s=10, dwell_s=0.6)
            for p in (0.5, 2.0, 4.0) for f in (70, 80, 90)]


class Sequencer:
    def __init__(self, art_port):
        self.art_port = art_port
        self.lock = threading.Lock()
        self.cancel_event = threading.Event()
        self.thread = None
        self.state = "idle"
        self.index = -1
        self.plan = []
        self.results = []
        self.error = ""
        self.events = []
        self.mode = "power"
        self.phase = "idle"
        self.point_index = -1
        self.prepared = []
        self.rabi_job = None

    def snapshot(self):
        with self.lock:
            return dict(state=self.state, index=self.index, plan=list(self.plan),
                        results=list(self.results), error=self.error, events=list(self.events[-60:]),
                        mode=self.mode, phase=self.phase, point_index=self.point_index,
                        prepared=list(self.prepared), rabi_job=copy.deepcopy(self.rabi_job))

    def _event(self, text):
        self.events.append(dict(time=time.strftime("%H:%M:%S"), text=text))
        self.events = self.events[-100:]

    def start(self, rows):
        plan = validate_plan(rows)
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("已有时序运行，请先停止")
            self.plan, self.results = plan, []
            self.index, self.error = -1, ""
            self.state = "running"
            self.mode, self.phase = "power", "preparing"
            self.rabi_job, self.prepared = None, []
            self.cancel_event.clear()
            self._event(f"开始扫描，共 {len(plan)} 步")
            self.thread = threading.Thread(target=self._run, daemon=True, name="master-sequence")
            self.thread.start()

    def _normalize_rabi_job(self, job):
        from .rydberg import validate_rabi_job
        return validate_rabi_job(job, expected_policy=getattr(self, "rabi_policy", "freeze"))

    def start_rabi(self, job):
        normalized = self._normalize_rabi_job(job)
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("已有时序运行，请先停止")
            self.rabi_job = normalized
            self.mode, self.phase, self.state = "rabi", "preparing", "running"
            self.plan = normalized["groups"]
            self.results, self.prepared = [], []
            self.index, self.point_index, self.error = -1, -1, ""
            self.cancel_event.clear()
            self._event(f"开始 Rabi 扫描：{len(self.plan)} 组，ART 按方案管理稳光")
            self.thread = threading.Thread(target=self._run_rabi, daemon=True, name="rabi-sequence")
            self.thread.start()

    @staticmethod
    def _check_generation(status, generation):
        if status["generation"] != generation:
            raise RuntimeError("控制权已被其他指令接管，扫描中止")
        if status["state"] == "fault":
            raise RuntimeError(status["reason"])

    def _pause_owned(self, generation, *, strict=False):
        if generation is None:
            return
        try:
            with ArtClient(self.art_port) as client:
                status = client.status()
                if strict:
                    self._check_generation(status, generation)
                if status["generation"] == generation and status["state"] != "fault":
                    held = client.command("hold", generation=generation)
                    if strict and held["state"] == "fault":
                        raise RuntimeError(held["reason"])
        except Exception:
            if strict:
                raise

    def _scan_ready(self, client, generation, policy, deadline):
        while not self.cancel_event.is_set():
            status = client.status()
            self._check_generation(status, generation)
            expected = "hold" if policy == "freeze" else "stable"
            fresh = status["sample_age_s"] is not None and status["sample_age_s"] <= 0.3
            if status["state"] == expected and status["scan_policy"] == policy and fresh:
                return status
            if time.monotonic() > deadline:
                raise TimeoutError("扫描期间 ART 未在期限内恢复有效状态")
            with self.lock:
                self.phase = "recovering"
            self.cancel_event.wait(0.03)
        return None

    def _run_rabi(self):
        from .rydberg import RydbergModel
        generation = None
        started = time.monotonic()
        try:
            job = self.rabi_job
            model = RydbergModel(seed=job["seed"])
            with ArtClient(self.art_port) as client:
                for index, group in enumerate(job["groups"]):
                    if self.cancel_event.is_set():
                        break
                    with self.lock:
                        self.index = index
                        self._event(f"组 {index+1}：名义 Ω/2π={group['nominal_rabi_mhz']:g} MHz")
                    for point_index, pulse in enumerate(job["pulse_us"]):
                        if self.cancel_event.is_set():
                            break
                        with self.lock:
                            self.point_index, self.phase = point_index, "cw"
                        # Every experimental point reopens the CW beam and asks
                        # ART to stabilize. Pulse-width changes never set power.
                        accepted = client.command("set", **group["prepare"])
                        generation = accepted["generation"]
                        deadline = time.monotonic()+group["prepare"]["timeout_s"]+1
                        with self.lock:
                            self.phase = "stabilizing"
                        while not self.cancel_event.wait(0.03):
                            status = client.status()
                            self._check_generation(status, generation)
                            if status["state"] == "stable":
                                break
                            if time.monotonic() > deadline:
                                raise TimeoutError("扫描前准备超时，没有执行本实验点")
                        if self.cancel_event.is_set():
                            break
                        permission = client.command("begin_scan", generation=generation, policy="freeze")
                        prepared_at = time.monotonic()-started
                        with self.lock:
                            self.prepared.append(dict(group=index+1, point=point_index+1,
                                generation=generation, prepared_elapsed_s=prepared_at,
                                measured_mw=permission["measured_mw"], target_mw=permission["target_mw"],
                                policy="freeze"))
                            self.phase = "sample_hold"
                            self._event(f"组 {index+1} / 点 {point_index+1}：ART 稳定，Sample and Hold")
                        try:
                            status = self._scan_ready(client, generation, "freeze", time.monotonic()+job["recovery_timeout_s"])
                            if status is None or self.cancel_event.is_set():
                                break
                            with self.lock:
                                self.phase = "experiment"
                            # The virtual gate closes after this microsecond pulse.
                            # PID remains frozen while the photodiode sees darkness.
                            client.command("pulse", generation=generation, pulse_us=pulse)
                            if self.cancel_event.wait(job["point_interval_s"]):
                                break
                            observation = model.acquire(pulse, permission["measured_mw"],
                                                        status["dds"]["frequency_hz"], job["atoms_per_point"])
                            after = client.status()
                            self._check_generation(after, generation)
                            if after["state"] != "hold" or after["scan_policy"] != "freeze":
                                raise RuntimeError("实验期间 Sample and Hold 状态失效，本点未接纳")
                            if self.cancel_event.is_set():
                                break
                            row = dict(group=index+1, point=point_index+1,
                                nominal_rabi_mhz=group["nominal_rabi_mhz"], pulse_us=pulse,
                                target_mw=group["prepare"]["power_mw"], measured_mw=permission["measured_mw"],
                                frequency_hz=status["dds"]["frequency_hz"], amplitude=status["dds"]["amplitude"],
                                generation=generation, prepared_elapsed_s=prepared_at,
                                acquired_elapsed_s=time.monotonic()-started, policy="freeze", **observation)
                            with self.lock:
                                self.results.append(row)
                        finally:
                            if client.status()["generation"] == generation:
                                client.command("end_scan", generation=generation)
                    if self.cancel_event.is_set():
                        break
                    with self.lock:
                        self._event(f"组 {index+1} 完成：{len(job['pulse_us'])} 个脉冲时长点")
                if self.cancel_event.is_set():
                    self._pause_owned(generation)
                with self.lock:
                    self.state = "cancelled" if self.cancel_event.is_set() else "completed"
                    self.phase = self.state
                    self._event("扫描已停止，保留已采集点" if self.state == "cancelled" else "全部 Rabi 条件扫描完成，保持关门与冻结状态")
        except Exception as exc:
            self._pause_owned(generation)
            with self.lock:
                self.state, self.phase, self.error = "fault", "fault", str(exc)
                self._event(f"Rabi 扫描失败：{exc}")

    def cancel(self):
        self.cancel_event.set()
        with self.lock:
            if self.state == "running":
                self.state = "stopping"
                self._event("正在停止扫描，等待 ART 确认暂停")

    def manual(self, action, **kwargs):
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("时序拥有控制权，请先停止扫描")
            # Hold this lock through acknowledgement: a sequence cannot start
            # between the ownership check and an old manual write.
            with ArtClient(self.art_port) as client:
                result = client.command(action, **kwargs)
            self._event(f"手动指令：{action}")
            return result

    def _run(self):
        generation = None
        try:
            with ArtClient(self.art_port) as client:
                for i, row in enumerate(self.plan):
                    if self.cancel_event.is_set():
                        break
                    values = dict(row)
                    dwell = values.pop("dwell_s")
                    with self.lock:
                        self.index = i
                        self.phase = "preparing"
                        self._event(f"步骤 {i+1}：{values['frequency_hz']/1e6:g} MHz / {values['power_mw']:g} mW")
                    response = client.command("set", **values)
                    generation = response["generation"]
                    started = time.monotonic()
                    stable_since = None
                    while not self.cancel_event.wait(0.05):
                        status = client.status()
                        if status["generation"] != generation:
                            raise RuntimeError("控制权已被其他指令接管，扫描中止")
                        if status["state"] == "fault":
                            raise RuntimeError(status["reason"])
                        if status["state"] == "stable":
                            with self.lock:
                                self.phase = "holding"
                            if stable_since is None:
                                stable_since = time.monotonic()
                            if time.monotonic()-stable_since >= dwell:
                                with self.lock:
                                    self.results.append(dict(step=i+1, **row,
                                        measured_mw=status["measured_mw"],
                                        amplitude=status["dds"]["amplitude"],
                                        actual_frequency_hz=status["dds"]["frequency_hz"],
                                        duration_s=time.monotonic()-started))
                                    self._event(f"步骤 {i+1} 稳定并完成保持")
                                break
                        else:
                            stable_since = None
                        if time.monotonic()-started > values["timeout_s"]+dwell+2:
                            raise TimeoutError("步骤未在期限内稳定并完成保持")
                    if self.cancel_event.is_set():
                        break
                if self.cancel_event.is_set():
                    self._pause_owned(generation)
                    final = "cancelled"
                else:
                    final = "completed"
                with self.lock:
                    self.state = final
                    self.phase = final
                    self._event("已停止，保持 DDS 当前输出" if final == "cancelled" else "扫描完成，ART 保持最后一个光功率目标")
        except Exception as exc:
            # Stop any still-active loop on a master-side failure. Preserve an
            # existing ART fault so its cause remains visible.
            self._pause_owned(generation)
            with self.lock:
                self.state, self.phase, self.error = "fault", "fault", str(exc)
                self._event(f"扫描失败：{exc}")

    def close(self):
        self.cancel()
        if self.thread:
            self.thread.join(timeout=9)
