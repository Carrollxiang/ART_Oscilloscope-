"""Illustrative plant, not a calibrated AD9910/AOM or USB3136A hardware model."""
from __future__ import annotations

import math
import random
import time

AMP_MAX = math.sqrt(0.2)
FREQ_MIN = 60e6
FREQ_MAX = 100e6


def finite(value, name, low, high):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")
    value = float(value)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be finite and within [{low}, {high}]")
    return value


class OpticalPlant:
    """First-order response, frequency-dependent efficiency, drift and detector noise."""

    def __init__(self, *, seed=42, clock=time.monotonic):
        self.clock = clock
        self.started = self.updated = clock()
        self.rng = random.Random(seed)
        self.frequency_hz = 80e6
        self.amplitude = 0.0
        self.power_mw = 0.0
        self.transmission = 1.0
        self.writes = 0
        self.gate_open = True
        self.pulse_count = 0
        self.last_pulse_us = None
        self.tau_s = 0.12

    def capacity(self, now=None):
        now = self.clock() if now is None else now
        efficiency = math.exp(-((self.frequency_hz / 1e6 - 80) / 25) ** 2)
        drift = 1 + 0.015 * math.sin((now - self.started) * 0.35)
        return 10.0 * efficiency * drift * self.transmission

    def advance(self):
        now = self.clock()
        target = self.capacity(now) * (self.amplitude / AMP_MAX) ** 2 if self.gate_open else 0.0
        self.power_mw += (target - self.power_mw) * (1 - math.exp(-(now-self.updated)/self.tau_s))
        self.updated = now

    def set_frequency(self, frequency_hz):
        value = finite(frequency_hz, "frequency_hz", FREQ_MIN, FREQ_MAX)
        self.advance()
        self.frequency_hz = value
        self.writes += 1
        return True

    def set_amplitude(self, amplitude):
        value = finite(amplitude, "amplitude", 0, AMP_MAX)
        self.advance()
        self.amplitude = value
        self.writes += 1
        return True

    def adjust_amplitude(self, delta):
        delta = finite(delta, "delta", -AMP_MAX, AMP_MAX)
        return self.set_amplitude(max(0, min(AMP_MAX, self.amplitude + delta)))

    def set_transmission(self, value):
        value = finite(value, "transmission", 0.05, 1.0)
        self.advance()
        self.transmission = value

    def set_gate(self, opened):
        if type(opened) is not bool:
            raise ValueError("gate must be boolean")
        self.advance()
        self.gate_open = opened
        return True

    def run_pulse(self, pulse_us):
        duration = finite(pulse_us, "pulse_us", 0, 20)
        self.advance()
        # Virtual pulse time, never a Python sleep pretending to be microsecond timing.
        peak = self.capacity() * (self.amplitude / AMP_MAX)**2
        self.power_mw += (peak-self.power_mw)*(1-math.exp(-duration*1e-6/self.tau_s))
        self.gate_open = False
        self.pulse_count += 1
        self.last_pulse_us = duration
        return True

    def snapshot(self):
        self.advance()
        return dict(frequency_hz=self.frequency_hz, amplitude=self.amplitude,
                    power_mw=self.power_mw, transmission=self.transmission,
                    capacity_mw=self.capacity(), writes=self.writes,
                    saturated=self.amplitude >= AMP_MAX - 1e-7,
                    gate_open=self.gate_open, pulse_count=self.pulse_count,
                    last_pulse_us=self.last_pulse_us)

    def sample(self):
        state = self.snapshot()
        # Simulation-only photodiode calibration: 1 V corresponds to 1 mW.
        state["volts"] = [self.power_mw + self.rng.gauss(0, 0.008) for _ in range(32)]
        return state
