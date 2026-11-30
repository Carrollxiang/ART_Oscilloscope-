"""Adapted seven-level propagation from the user-provided atomvm project.

Only the 420 nm beam is servoed in this one-channel ART demonstration. The
1013 nm beam stays at its reference power. Nominal Rabi labels use a declared
calibration; they are not a fit or a claim of experimentally verified resonance.
"""
from __future__ import annotations

from dataclasses import asdict
import json
import math
from pathlib import Path

import numpy as np

from scope.io.power_control import PowerIntent
from .plant import finite

BLUE_REFERENCE_MW = 1.2
IR_REFERENCE_MW = 80.0
NOMINAL_RABI_MHZ = 5.0


class RydbergModel:
    def __init__(self, seed=7):
        source = Path(__file__).parent / "data" / "rb87_420_1013_10G_IRground_v2.json"
        self.parameters = json.loads(source.read_text(encoding="utf-8-sig"))
        self.rng = np.random.default_rng(seed)

    def shift_prediction(self, blue_ratio):
        # Same fixed-IR differential-light-shift feed-forward as atomvm.model.
        return -self.parameters["atomic_snapshot"]["ac_ground_MHz"][1] * (blue_ratio-1)

    def excitation(self, pulse_us, blue_mw, rf_hz):
        t = finite(pulse_us, "pulse_us", 0, 20)
        pb = max(0.0, blue_mw) / BLUE_REFERENCE_MW
        pi = 1.0
        s = self.parameters["hamiltonian_inputs"]
        offset = rf_hz/1e6 - 80.0  # selected +1 EOM sideband, fixed IR carrier
        diagonal = np.r_[np.array(s["ground_relative_energy_MHz"])
                        + pb*np.array(s["blue_far_ground_shift_MHz"])
                        + pi*np.array(s["ir_far_ground_shift_MHz"]),
                        -np.array(s["intermediate_detuning_from_g1_MHz"])-offset,
                        np.array(s["rydberg_rotating_energy_at_d0_MHz"])-offset]
        h = np.diag(diagonal)
        blue = np.array(s["blue_Rabi_MHz_rows_e_columns_g"])*math.sqrt(pb)/2
        ir = np.array(s["ir_Rabi_MHz_rows_e_columns_r"])*math.sqrt(pi)/2
        h[2:5, :2], h[:2, 2:5] = blue, blue.T
        h[2:5, 5:], h[5:, 2:5] = ir, ir.T
        energies, vectors = np.linalg.eigh(h)
        amplitudes = vectors * vectors[1][None, :]
        psi = amplitudes @ np.exp(-2j*np.pi*energies*t)
        coherent = np.sum(np.abs(psi[5:])**2)
        incoherent = np.sum(np.abs(amplitudes[5:])**2)
        damping = math.exp(-t/8.0)
        return float(np.clip(damping*coherent+(1-damping)*incoherent, 0, 1))

    def acquire(self, pulse_us, measured_mw, rf_hz, atoms):
        excitation = self.excitation(pulse_us, measured_mw, rf_hz)
        # Conditional survival convention from the reference project. This is
        # aggregate binomial readout, not its pixel camera / loading simulation.
        probability = (1-0.025)*(1-0.96*excitation)
        survived = int(self.rng.binomial(atoms, probability))
        return dict(accepted_atoms=atoms, survived_atoms=survived,
                    survival=survived/atoms, model_survival=probability)


def make_rabi_plan(recipe=None):
    recipe = recipe or {}
    allowed = {"rabi_mhz", "pulse_start_us", "pulse_stop_us", "pulse_points", "atoms_per_point",
               "point_interval_s", "ramp_s", "settle_s", "tolerance_mw", "timeout_s"}
    if set(recipe)-allowed:
        raise ValueError("未知编排参数")
    labels = recipe.get("rabi_mhz", [3.0, 4.0, 5.0])
    if not isinstance(labels, list) or not 1 <= len(labels) <= 20:
        raise ValueError("请输入 1～20 个 Rabi 条件")
    model = RydbergModel()
    groups = []
    for rabi in labels:
        rabi = finite(rabi, "rabi_mhz", 0.1, 9)
        ratio = (rabi/NOMINAL_RABI_MHZ)**2
        groups.append(dict(nominal_rabi_mhz=rabi, prepare=dict(
            frequency_hz=(80+model.shift_prediction(ratio))*1e6,
            power_mw=BLUE_REFERENCE_MW*ratio, ramp_s=recipe.get("ramp_s", 0.1),
            tolerance_mw=recipe.get("tolerance_mw", 0.01), settle_s=recipe.get("settle_s", 0.15),
            timeout_s=recipe.get("timeout_s", 10))))
    count = recipe.get("pulse_points", 25)
    if type(count) is not int or not 2 <= count <= 201:
        raise ValueError("扫描点数应为 2～201 的整数")
    start = finite(recipe.get("pulse_start_us", 0), "pulse_start_us", 0, 20)
    end = finite(recipe.get("pulse_stop_us", 0.8), "pulse_stop_us", 0, 20)
    return validate_rabi_job(dict(groups=groups, pulse_us=np.linspace(start, end, count).tolist(),
                policy="freeze", atoms_per_point=recipe.get("atoms_per_point", 500),
                point_interval_s=recipe.get("point_interval_s", 0.02), seed=7, recovery_timeout_s=10))


def rabi_demo():
    return make_rabi_plan()


def validate_rabi_job(job, *, expected_policy="freeze"):
    if not isinstance(job, dict):
        raise ValueError("Rabi 扫描必须是配置对象")
    allowed = {"groups", "pulse_us", "policy", "atoms_per_point", "point_interval_s", "seed", "recovery_timeout_s"}
    if set(job)-allowed:
        raise ValueError("未知 Rabi 扫描参数")
    groups = job.get("groups")
    if not isinstance(groups, list) or not 1 <= len(groups) <= 20:
        raise ValueError("需要 1～20 组 Rabi 条件")
    normalized = []
    for group in groups:
        if not isinstance(group, dict) or set(group) != {"nominal_rabi_mhz", "prepare"}:
            raise ValueError("每组需要 nominal_rabi_mhz 与 prepare")
        nominal = finite(group["nominal_rabi_mhz"], "nominal_rabi_mhz", 0.1, 9)
        intent = PowerIntent(**group["prepare"])
        intent.validate()
        normalized.append(dict(nominal_rabi_mhz=nominal, prepare=asdict(intent)))
    pulses = job.get("pulse_us")
    if not isinstance(pulses, list) or not 2 <= len(pulses) <= 201:
        raise ValueError("脉冲时长扫描需要 2～201 个点")
    pulses = [finite(t, "pulse_us", 0, 20) for t in pulses]
    if any(b <= a for a, b in zip(pulses, pulses[1:])):
        raise ValueError("脉冲时长必须严格递增")
    policy = job.get("policy", expected_policy)
    if policy != expected_policy:
        raise ValueError(f"当前时序要求 policy={expected_policy}")
    atoms = job.get("atoms_per_point", 500)
    seed = job.get("seed", 7)
    if type(atoms) is not int or not 10 <= atoms <= 100000:
        raise ValueError("每点有效原子数应为 10～100000 的整数")
    if type(seed) is not int or not 0 <= seed <= 2**32-1:
        raise ValueError("seed 必须是 32 位无符号整数")
    return dict(groups=normalized, pulse_us=pulses, policy=policy, atoms_per_point=atoms,
                point_interval_s=finite(job.get("point_interval_s", 0.08), "point_interval_s", 0.02, 5),
                recovery_timeout_s=finite(job.get("recovery_timeout_s", 10), "recovery_timeout_s", 0.2, 60),
                seed=seed)
