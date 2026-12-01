"""Adjust DDS and report PD readiness from incoming measurement windows."""

import math
import time

from .power_control import PowerFeedbackManager


class WindowPowerManager(PowerFeedbackManager):
    MIN_STABLE_CYCLES = 3
    MAX_SAMPLE_AGE_S = 0.3

    def __init__(self, *args, **kwargs):
        self.preparation = None
        self.has_settled = False
        self.validate_window = None
        self.stable_cycles = 0
        self.window_updates = 0
        self.held_frames = 0
        self.last_valid_window_sequence = -1
        super().__init__(*args, controls_gate=False, **kwargs)

    def _ready(self, now):
        return (
            self.state == "stable"
            and self.last_sample is not None
            and now - self.last_sample <= self.MAX_SAMPLE_AGE_S
        )

    def _power_snapshot(self, now):
        status = super()._power_snapshot(now)
        for field in ("gate_state", "gate_error", "scan_policy"):
            status.pop(field)
        return dict(
            status,
            stable_cycles=self.stable_cycles,
            window_updates=self.window_updates,
            held_frames=self.held_frames,
            measurement_key=self.measurement_key,
            last_valid_window_sequence=self.last_valid_window_sequence,
            preparation=self.preparation,
            ready=self._ready(now),
            ready_meaning="PD 已稳定到本组目标。本次实际 Rabi 仍需由原子数据验证",
        )

    async def accept(self, intent, latest_acquired_sequence, *, preparation=None):
        intent.validate()
        async with self._control_lock:
            self.preparation = None if preparation is None else preparation.summary()
            self.has_settled = False
            self.stable_cycles = 0
            self.last_valid_window_sequence = -1
            result = await self._accept_intent(intent, latest_acquired_sequence)
            if result["state"] != "fault":
                self.measured_mw = self.last_sample = None
                self.reason = "等待有效 PD 窗口"
                self._publish_power()
            return self.cached_status()

    async def watchdog(self):
        async with self._control_lock:
            if (self.state == "adjusting" and not self.has_settled
                    and self.clock() - self.accepted_at >= self.intent.timeout_s):
                await self._fault("稳光超时，请检查 PD 窗口或目标是否可达")
            self._publish_power()

    def _track_preparation(self, captured_at, value, fraction):
        if fraction < 1 or abs(value - self.intent.power_mw) > self.intent.tolerance_mw:
            self.stable_since = None
            self.stable_cycles = 0
        elif self.stable_since is None:
            self.stable_since = captured_at
            self.in_band_min = self.in_band_max = value
            self.stable_cycles = 1
        else:
            self.stable_cycles += 1
            self.in_band_min = min(self.in_band_min, value)
            self.in_band_max = max(self.in_band_max, value)

        if (self.stable_cycles >= self.MIN_STABLE_CYCLES
                and captured_at - self.stable_since >= self.intent.settle_s):
            self.has_settled = True
            self.state, self.reason = "stable", "PD 连续达标"
        else:
            self.state, self.reason = "adjusting", "PD 正在稳定"

    async def _dispatch_snapshot(self, snapshot):
        async with self._control_lock:
            if self.state not in ("adjusting", "stable"):
                return
            if snapshot.sequence_num <= max(self.min_sequence, self.last_sequence):
                return
            self.last_sequence = snapshot.sequence_num
            now = self.clock()
            captured_at = snapshot.captured_at if snapshot.captured_at is not None else now
            if captured_at < self.accepted_at or now - captured_at > self.MAX_SAMPLE_AGE_S:
                return
            if not self.has_settled and now - self.accepted_at >= self.intent.timeout_s:
                await self._fault("稳光超时，请检查 PD 窗口或目标是否可达")
                return
            if self.validate_window is not None:
                try:
                    self.validate_window()
                except ValueError as exc:
                    await self._fault(str(exc))
                    return
            value = snapshot.as_flat_dict().get(self.measurement_key)
            worker = self._workers["power"]
            if self.measurement_key not in (snapshot.feedback_allowed_tags or ()):
                self.held_frames += 1
                if value is not None and math.isfinite(value):
                    await worker.process(value, allow_feedback=False)
                self._publish_power()
                return
            if value is None or not math.isfinite(value):
                await self._fault("反馈窗口测量无效")
                return
            self.last_sample = captured_at
            self.measured_mw = value
            fraction = 1.0
            if self.intent.ramp_s:
                fraction = min(1.0, (now - self.accepted_at) / self.intent.ramp_s)
            self.setpoint_mw = self.ramp_from + (self.intent.power_mw - self.ramp_from) * fraction
            worker.set_setpoint(self.setpoint_mw, reset=False)
            if self.intent.power_mw == 0 and fraction == 1:
                if not self._zero_written:
                    if not await self.sender.set_amplitude(0):
                        await self._fault("零功率设置失败")
                        return
                    self._zero_written = True
            else:
                await worker.process(value)
                if worker._next_retry_ts > time.monotonic():
                    await self._fault("窗口反馈 DDS 通信失败")
                    return

            self.last_valid_window_sequence = snapshot.sequence_num
            self.window_updates += 1
            self._track_preparation(captured_at, value, fraction)
            self._publish_power()
