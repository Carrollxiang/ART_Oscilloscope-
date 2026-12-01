"""Intent-level optical-power control layered over the existing feedback runtime.

The master owns desired frequency/power; this manager owns every DDS write.
All mutations and frame dispatch share one lock, including in-flight RPC calls.
"""
from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass

from scope.runtime.pid_controller import PidConfig
from .feedback_manager import FeedbackManager
from .feedback_worker import FeedbackWorker, FeedbackConfig


@dataclass(frozen=True)
class PowerIntent:
    frequency_hz: float
    power_mw: float
    ramp_s: float = 0.5
    tolerance_mw: float = 0.03
    settle_s: float = 0.4
    timeout_s: float = 8.0

    def validate(self):
        limits = dict(frequency_hz=(60e6, 100e6), power_mw=(0, 10),
                      ramp_s=(0, 20), tolerance_mw=(0.005, 0.5),
                      settle_s=(0.1, 10), timeout_s=(0.2, 60))
        for name, (low, high) in limits.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be numeric")
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{name} must be finite and within [{low}, {high}]")
        if self.timeout_s <= self.ramp_s + self.settle_s:
            raise ValueError("timeout_s must exceed ramp_s + settle_s")


class PowerFeedbackWorker(FeedbackWorker):
    def __init__(self, config, sender):
        self._intent_sender = sender
        super().__init__(config)

    def _create_sender(self):
        return self._intent_sender


class PowerFeedbackManager(FeedbackManager):
    """One optical-power channel, explicit settle/hold/fault states, bounded output.

Ranges and calibration are for the local demonstration. Hardware deployment needs
its own units, limits, PID tuning and actuator adapter.
"""

    def __init__(self, event_bus, target, sender, *, clock=time.monotonic,
                 measurement_key="power_mw", controls_gate=True):
        super().__init__(event_bus, worker_factory=lambda cfg: PowerFeedbackWorker(cfg, sender))
        self.clock = clock
        self.measurement_key = measurement_key
        self.sender = sender
        self.controls_gate = controls_gate
        self.target = target
        self._control_lock = asyncio.Lock()
        self.intent = PowerIntent(80e6, 0)
        self.generation = 0
        self.state = "idle"
        self.reason = "等待总时序下达目标"
        self.measured_mw = None
        self.setpoint_mw = 0.0
        self.last_sample = None
        self.min_sequence = -1
        self.last_sequence = -1
        self.started = self.clock()
        self.accepted_at = self.started
        self.stable_since = None
        self.in_band_min = self.in_band_max = None
        self.gate_state = "unknown"
        self.gate_error = None
        self.ramp_from = 0.0
        self._zero_written = False
        self.scan_policy = None
        self._state_cache = {}
        self._publish_power()

    async def initialize(self):
        # Intent changes deliberately permit large errors. Sensor validity, bounded
        # deltas, measured settling, freshness and deadlines supervise this mode.
        pid = PidConfig(preset_value=0, kp=0.012, ki=0, kd=0,
                        deadband=0.002, output_limit=0.008,
                        max_error_ratio=0, trend_window=0)
        await self.add_worker(FeedbackConfig("power", self.measurement_key, pid, self.target))
        await self.pause_worker("power")
        await self.start()

    def cached_status(self):
        return dict(self._state_cache)

    def _power_snapshot(self, now):
        return dict(
            state=self.state, reason=self.reason, generation=self.generation,
            target_mw=self.intent.power_mw, setpoint_mw=self.setpoint_mw,
            measured_mw=self.measured_mw, frequency_hz=self.intent.frequency_hz,
            tolerance_mw=self.intent.tolerance_mw, deadband_mw=0.002,
            stable_for_s=0 if self.stable_since is None else self.last_sample - self.stable_since,
            sample_age_s=None if self.last_sample is None else now-self.last_sample,
            elapsed_s=now-self.started, sequence=self.last_sequence,
            scan_policy=self.scan_policy,
            gate_state=self.gate_state, gate_error=self.gate_error,
            pd_span_v=(None if self.stable_since is None else self.in_band_max - self.in_band_min),
        )

    def _publish_power(self):
        self._state_cache = self._power_snapshot(self.clock())
        self._event_bus.publish("power.status", dict(self._state_cache))

    async def _set_gate(self, opened):
        self.gate_state = "unknown"
        self.gate_error = None
        action = "打开光门" if opened else "关闭光门"
        try:
            if not await self.sender.set_gate(opened):
                raise RuntimeError("DDS 未确认")
        except Exception as exc:
            self.gate_error = f"{action}失败：{exc}"
            raise RuntimeError(self.gate_error) from exc
        self.gate_state = "open" if opened else "closed"

    async def accept(self, intent: PowerIntent, latest_acquired_sequence: int):
        intent.validate()  # Reject without interrupting the current request.
        async with self._control_lock:
            return await self._accept_intent(intent, latest_acquired_sequence)

    async def _accept_intent(self, intent, latest_acquired_sequence):
        await self.pause_worker("power")
        self.generation += 1
        self.scan_policy = None
        self.intent = intent
        self.state = "adjusting"
        self.reason = "目标已接收，ART 正在调节 DDS"
        self.stable_since = None
        self.min_sequence = latest_acquired_sequence
        self.accepted_at = self.clock()
        self.ramp_from = max(0.0, self.measured_mw or 0.0)
        self.setpoint_mw = self.ramp_from
        self._zero_written = False
        try:
            if not await self.sender.set_frequency(intent.frequency_hz):
                raise RuntimeError("DDS 频率设置失败")
            if self.controls_gate and hasattr(self.sender, "set_gate"):
                await self._set_gate(True)
            self._workers["power"].set_setpoint(self.setpoint_mw)
            await self.resume_worker("power")
        except Exception as exc:
            await self._fault(str(exc))
        self._publish_power()
        return self.cached_status()

    async def hold(self, *, off=False, generation=None, close_gate=False):
        async with self._control_lock:
            if generation is not None:
                if type(generation) is not int or generation != self.generation:
                    raise ValueError("旧扫描不能暂停新目标")
                if self.state == "fault":
                    return self.cached_status()  # cleanup must preserve the fault
            await self.pause_worker("power")  # Any preceding adjustment has completed.
            self.generation += 1
            self.scan_policy = None
            self.state = "off" if off else "hold"
            self.reason = "DDS 输出已关闭" if off else "反馈已暂停，保持当前 DDS 幅度"
            self.stable_since = None
            try:
                if self.controls_gate and close_gate:
                    await self._set_gate(False)
                if off and not await self.sender.set_amplitude(0):
                    raise RuntimeError("DDS 幅度置零失败")
            except Exception as exc:
                await self._fault(str(exc), close_gate=not close_gate)
            self._publish_power()
            return self.cached_status()

    async def _fault(self, reason, *, close_gate=True):
        if self.state == "fault":
            return
        await self.pause_worker("power")
        self.state = "fault"
        self.stable_since = None
        self.scan_policy = None
        self.reason = reason
        if self.controls_gate and hasattr(self.sender, "set_gate"):
            if close_gate:
                try:
                    await self._set_gate(False)
                except RuntimeError:
                    pass  # Keep the feedback fault and expose the gate failure separately.
            gate_result = "光门已确认关闭" if self.gate_state == "closed" else "光门状态未知"
            self.reason = f"{reason}。{gate_result}"
        self._publish_power()

    async def begin_scan(self, generation: int, policy: str):
        """Atomic preparation barrier: a previous 'stable' observation is not enough."""
        async with self._control_lock:
            if type(generation) is not int or generation != self.generation:
                raise ValueError("ART 目标已变化，扫描准备确认失效")
            if policy != "freeze":
                raise ValueError("脉冲实验采用 Sample and Hold，policy 必须为 freeze")
            fresh = self.last_sample is not None and self.clock()-self.last_sample <= 0.3
            in_band = self.measured_mw is not None and abs(self.measured_mw-self.intent.power_mw) <= self.intent.tolerance_mw
            if self.state != "stable" or not fresh or not in_band or self.scan_policy:
                raise ValueError("ART 尚未稳定，不能开始参数扫描")
            self.scan_policy = policy
            await self.pause_worker("power")
            self.state = "hold"
            self.reason = "扫描已获准：冻结 PID，保持 DDS 幅度"
            self._publish_power()
            return self.cached_status()

    async def end_scan(self, generation: int):
        async with self._control_lock:
            if type(generation) is not int or generation != self.generation:
                raise ValueError("旧扫描不能修改新目标的控制状态")
            self.scan_policy = None
            if self.state == "hold":
                self.reason = "本实验点结束，保持幅度，等待下一点常开准备"
            self._publish_power()
            return self.cached_status()

    async def execute_pulse(self, generation: int, pulse_us: float):
        async with self._control_lock:
            if type(generation) is not int or generation != self.generation:
                raise ValueError("扫描准备确认已失效")
            if self.state != "hold" or self.scan_policy != "freeze":
                raise ValueError("脉冲实验必须先稳定并进入 Sample and Hold")
            if isinstance(pulse_us, bool) or not isinstance(pulse_us, (int, float)) or not math.isfinite(pulse_us) or not 0 <= pulse_us <= 20:
                raise ValueError("脉冲时长必须为 0～20 us")
            if not hasattr(self.sender, "run_pulse"):
                raise ValueError("此执行器未提供脉冲门控接口")
            try:
                if not await self.sender.run_pulse(pulse_us):
                    raise RuntimeError("DDS 脉冲执行失败")
            except Exception as exc:
                await self._fault(str(exc))
                raise
            self.reason = "脉冲已执行，门控关闭；PID 保持冻结"
            self.gate_state = "closed"
            self._publish_power()
            return self.cached_status()

    async def fault(self, reason):
        async with self._control_lock:
            await self._fault(reason)

    async def watchdog(self):
        async with self._control_lock:
            now = self.clock()
            if self.state in ("adjusting", "stable") or self.scan_policy:
                # A new target gets one second to receive its first fresh frame;
                # an old sample from an earlier held group must not fault it immediately.
                last_activity = max(self.accepted_at, self.last_sample or self.accepted_at)
                age = now - last_activity
                if age > 1.0:
                    await self._fault("采集数据超过 1 秒未更新")
                elif self.state == "adjusting" and now-self.accepted_at > self.intent.timeout_s:
                    await self._fault("稳定超时：检查输出限幅、目标可达性或 PID 参数")
            self._publish_power()

    async def _dispatch_snapshot(self, snapshot):
        async with self._control_lock:
            if snapshot.sequence_num <= max(self.min_sequence, self.last_sequence):
                return
            value = snapshot.as_flat_dict().get(self.measurement_key)
            self.last_sequence = snapshot.sequence_num
            now = self.clock()
            captured_at = snapshot.captured_at if snapshot.captured_at is not None else now
            if self.state in ("adjusting", "stable") and now - captured_at > 0.3:
                return  # The watchdog handles prolonged loss of fresh data.
            if value is None or not math.isfinite(value):
                await self._fault("无效测量：禁止将 NaN / 缺失数据送入 PID")
                return
            self.last_sample = captured_at
            self.measured_mw = value
            if self.state in ("adjusting", "stable"):
                elapsed = now - self.accepted_at
                fraction = min(1.0, elapsed / self.intent.ramp_s) if self.intent.ramp_s else 1.0
                self.setpoint_mw = self.ramp_from + (self.intent.power_mw-self.ramp_from)*fraction
                self._workers["power"].set_setpoint(self.setpoint_mw, reset=False)
                # At zero, explicitly remove RF amplitude. Noise/deadband must not
                # leave a residual command forever; the optical plant then decays.
                if self.intent.power_mw == 0 and fraction == 1:
                    if not self._zero_written:
                        if not await self.sender.set_amplitude(0):
                            await self._fault("零功率设置失败")
                        else:
                            self._zero_written = True
                else:
                    await super()._dispatch_snapshot(snapshot)
                    if self._workers["power"]._next_retry_ts > time.monotonic():
                        await self._fault("DDS 通信失败，已暂停反馈")
                if self.state != "fault":
                    in_band = fraction == 1 and abs(value-self.intent.power_mw) <= self.intent.tolerance_mw
                    if in_band:
                        if self.stable_since is None:
                            self.stable_since = captured_at
                            self.in_band_min = self.in_band_max = value
                        else:
                            self.in_band_min = min(self.in_band_min, value)
                            self.in_band_max = max(self.in_band_max, value)
                        if captured_at-self.stable_since >= self.intent.settle_s:
                            self.state, self.reason = "stable", "测量连续处于容差范围"
                    else:
                        if self.state == "stable":
                            # A disturbance receives a fresh bounded recovery deadline.
                            self.accepted_at = now
                            self.ramp_from = self.setpoint_mw
                        self.stable_since = None
                        self.state = "adjusting"
                        self.reason = "等待光功率稳定"
                    if self.state != "stable" and now-self.accepted_at > self.intent.timeout_s:
                        await self._fault("稳定超时：目标可能超出当前输出能力")
            self._publish_power()
