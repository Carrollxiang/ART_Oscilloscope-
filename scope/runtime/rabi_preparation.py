"""Resolve Rabi requests into recorded PD targets; no live PID or hardware access.

This local retrieval agent is deterministic. It does not infer missing calibration
or treat a photodiode-ready signal as a new measurement of the atomic Rabi rate.
"""

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

from scope.io.power_control import PowerIntent

SIMULATION_CONTEXT = "native-blue-fixed-ir80-pd1v1mw-v1"
SIMULATION_MEASUREMENT = {
    "tag": "m18",
    "channel": 4,
    "feature": "Mean",
    "start_ms": 96.0,
    "end_ms": 103.0,
}


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是数值")
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} 必须在 {low}～{high} 范围内")
    return float(value)


@dataclass(frozen=True)
class RabiPreparation:
    target_rabi_mhz: float
    record_id: str
    context_id: str
    pd_target_v: float
    measurement: dict
    frequency_hz: float
    settling: dict
    evidence: dict
    rabi_verified: bool = False

    def intent(self):
        # The current native adapter explicitly uses 1 V = 1 mW.
        return PowerIntent(self.frequency_hz, self.pd_target_v, **self.settling)

    def summary(self):
        return asdict(self)


class RabiPreparationAgent:
    """Exact target + compatible setup lookup, executed outside the UI/runtime loop."""

    def __init__(self, path=None, *, context_id=SIMULATION_CONTEXT):
        self.path = (
            Path(path)
            if path
            else (Path(__file__).parents[1] / "simulation/data/native_rabi_history.json")
        )
        self.context_id = context_id

    def resolve(self, target_rabi_mhz):
        target = number(target_rabi_mhz, "目标 Rabi MHz", 0.1, 9)
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data.get("schema_version") != 1 or data.get("context_id") != self.context_id:
            raise ValueError("历史记录的光路/PD 标定条件与当前 ART 不匹配")
        if data.get("simulation_only") is not True:
            raise ValueError("本入口只接纳明确标记的软件仿真记录")
        records = data.get("records")
        if not isinstance(records, list):
            raise ValueError("历史记录缺少 records 列表")
        matches = [
            r
            for r in records
            if isinstance(r, dict)
            and isinstance(r.get("target_rabi_mhz"), (int, float))
            and not isinstance(r.get("target_rabi_mhz"), bool)
            and math.isclose(r["target_rabi_mhz"], target, rel_tol=0, abs_tol=1e-9)
        ]
        if not matches:
            raise ValueError(f"没有 {target:g} MHz 的兼容历史记录，需要先标定；未启动 PID")
        record = max(matches, key=lambda r: r.get("recorded_at", ""))
        if record.get("status") != "completed_simulation_scan":
            raise ValueError("历史实验未完成，不能作为稳光准备记录")
        measurement = record.get("measurement")
        if measurement != SIMULATION_MEASUREMENT:
            raise ValueError("记录的 PD 测量通道/时间窗不适用于当前单路仿真")
        if not isinstance(record.get("record_id"), str) or not record["record_id"]:
            raise ValueError("记录缺少可追溯 ID")
        result = RabiPreparation(
            target,
            record["record_id"],
            self.context_id,
            number(record.get("pd_target_v"), "PD 目标 V", 0, 10),
            dict(measurement),
            number(record.get("frequency_hz"), "DDS RF Hz", 60e6, 100e6),
            dict(record["settling"]),
            dict(record["evidence"]),
            rabi_verified=False,
        )
        result.intent().validate()
        return result


class ReferencePresetReader:
    """Read atomvm PresetStore records without applying its actuator commands.

    Target-key normalization and model/status checks follow atomvm/presets.py.
    PD channel/time-window mappings are not present in those records.
    """

    def __init__(self, path, setup_id):
        self.path = Path(path)
        self.setup_id = setup_id

    def get(self, target_rabi_mhz):
        target = number(target_rabi_mhz, "目标 Rabi MHz", 0.5, 6)
        data = json.loads(self.path.read_text(encoding="utf-8-sig"))
        if data.get("atomic_setup_id") != self.setup_id:
            raise ValueError("历史记录的原子模型与当前模型不一致")
        key = f"{target:g}"
        if key not in data.get("presets", {}):
            raise ValueError(f"尚无 {target:g} MHz 的已验证配置")
        record = data["presets"][key]
        if record.get("status") != "validated" or record.get("target_MHz") != target:
            raise ValueError("只能查询目标一致且通过验证的历史配置")
        return {
            "source": str(self.path),
            "record_key": key,
            "atomic_setup_id": self.setup_id,
            "target_rabi_mhz": target,
            "historical_fitted_rabi_mhz": number(
                record.get("fitted_rabi_MHz"), "历史拟合 Rabi", 0.01, 20
            ),
            "pd_targets": {
                "blue_420": {
                    "target_v": number(record.get("blue_pd_V"), "420 PD V", 0, 10),
                    "measurement": None,
                },
                "ir_1013": {
                    "target_v": number(record.get("ir_pd_V"), "1013 PD V", 0, 10),
                    "measurement": None,
                },
            },
            "rf_mhz": number(record.get("eom_rf_MHz"), "EOM RF MHz", 0, 500),
            "simulation_only": record.get("simulation_only") is True,
            "requires_art_window_mapping": True,
            "ready": False,
        }


def make_rabi_request(recipe=None):
    """Master-side recipe: only atomic targets and timing, no PD/DDS calculation."""
    recipe = dict(recipe or {})
    allowed = {
        "rabi_mhz",
        "pulse_points",
        "pulse_start_us",
        "pulse_stop_us",
        "atoms_per_point",
        "point_interval_s",
        "seed",
    }
    if set(recipe) - allowed:
        raise ValueError("主控只提供 Rabi 目标和扫描时序参数")
    targets = recipe.get("rabi_mhz", [3.0, 4.0, 5.0])
    if not isinstance(targets, list) or not 1 <= len(targets) <= 20:
        raise ValueError("需要 1～20 个 Rabi 目标")
    targets = [number(v, "目标 Rabi MHz", 0.1, 9) for v in targets]
    points = recipe.get("pulse_points", 25)
    if type(points) is not int or not 2 <= points <= 201:
        raise ValueError("每组点数应为 2～201 的整数")
    start = number(recipe.get("pulse_start_us", 0), "起始时长", 0, 20)
    stop = number(recipe.get("pulse_stop_us", 0.8), "结束时长", 0, 20)
    if stop <= start:
        raise ValueError("脉冲时长必须递增")
    atoms = recipe.get("atoms_per_point", 500)
    seed = recipe.get("seed", 7)
    if type(atoms) is not int or not 10 <= atoms <= 100000:
        raise ValueError("原子数应为 10～100000 的整数")
    if type(seed) is not int or not 0 <= seed <= 2**32 - 1:
        raise ValueError("seed 必须为 32 位无符号整数")
    return {
        "groups": [{"target_rabi_mhz": v} for v in targets],
        "pulse_us": [start + (stop - start) * i / (points - 1) for i in range(points)],
        "policy": "windows",
        "atoms_per_point": atoms,
        "seed": seed,
        "point_interval_s": number(recipe.get("point_interval_s", 0.12), "点间隔", 0.02, 5),
    }


def validate_rabi_request(job):
    if (
        not isinstance(job, dict)
        or set(job)
        != {"groups", "pulse_us", "policy", "atoms_per_point", "seed", "point_interval_s"}
        or job["policy"] != "windows"
    ):
        raise ValueError("需要 Rabi 目标级扫描方案，不能由主控指定 PD/DDS 参数")
    if not isinstance(job["groups"], list) or any(
        not isinstance(g, dict) or set(g) != {"target_rabi_mhz"} for g in job["groups"]
    ):
        raise ValueError("每组只允许 target_rabi_mhz")
    pulses = job["pulse_us"]
    if not isinstance(pulses, list) or not 2 <= len(pulses) <= 201:
        raise ValueError("需要 2～201 个时长点")
    pulses = [number(p, "脉冲时长", 0, 20) for p in pulses]
    if any(b <= a for a, b in zip(pulses, pulses[1:])):
        raise ValueError("脉冲时长必须严格递增")
    result = make_rabi_request(
        {
            "rabi_mhz": [g["target_rabi_mhz"] for g in job["groups"]],
            "pulse_points": len(pulses),
            "pulse_start_us": pulses[0],
            "pulse_stop_us": pulses[-1],
            "atoms_per_point": job["atoms_per_point"],
            "seed": job["seed"],
            "point_interval_s": job["point_interval_s"],
        }
    )
    result["pulse_us"] = pulses
    return result
