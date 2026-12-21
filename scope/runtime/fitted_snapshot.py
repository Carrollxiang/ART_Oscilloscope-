"""
FittedSnapshot — MeasurementProcessor 产出数据包

MeasurementProcessor 消费 RawFrame 后，产出此轻量快照。
不含原始波形数据，仅含测量结果。所有消费者（UI、反馈）从此读取。

用法:
    snap = FittedSnapshot(
        sequence_num=42,
        event_measurements={"CH1_vpp": 3.3, "A_power": 5.3},
        invalid_reasons={"ratio_12": "分母接近 0 (1e-12)"},
    )
    value = snap.get("CH1_vpp")
    reason = snap.get_invalid("ratio_12")
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional


@dataclass(frozen=True)
class PlateauQuality:
    """同一原始切片的诊断信息。超限仅告警，不撤销有效反馈值。"""

    mean: float
    vpp: float
    limit: float
    sample_count: int
    start_ms: float
    end_ms: float
    exceeded: bool


@dataclass
class FittedSnapshot:
    """MeasurementProcessor 产出 — 测量结果快照，不含原始波形。"""

    sequence_num: int = 0

    # 测量结果 (MeasurementSpec.tag → value)
    event_measurements: dict[str, float] = field(default_factory=dict)

    # 本帧算不出有效值的测量项 (tag → 原因)，如比值分母接近 0 / 源测量缺失。
    # 这些 tag 不会出现在 event_measurements 中。
    invalid_reasons: dict[str, str] = field(default_factory=dict)

    # 元信息
    timestamp: float = field(default_factory=time.perf_counter)
    pipeline_latency_ms: float = 0.0
    source: str = "unknown"
    device_generation: int = 0
    acquired_at: float = field(default_factory=time.perf_counter)
    measurement_revision: int = 0
    plateau_quality: dict[str, PlateauQuality] = field(default_factory=dict)

    def get(self, key: str) -> Optional[float]:
        """
        按 key 获取测量值:
          - "tag_name"     → event_measurements["tag_name"]
          - "meta:seq"     → float(sequence_num)
          - "meta:latency" → pipeline_latency_ms
        """
        if key.startswith("meta:"):
            meta_key = key[5:]
            if meta_key == "seq":
                return float(self.sequence_num)
            if meta_key == "timestamp":
                return self.timestamp
            if meta_key == "latency":
                return self.pipeline_latency_ms
            return None
        return self.event_measurements.get(key)

    def get_invalid(self, key: str) -> Optional[str]:
        """获取测量项本帧无效的原因 (有效或未登记时返回 None)。"""
        return self.invalid_reasons.get(key)

    def as_flat_dict(self) -> dict[str, float]:
        """返回所有有效测量值（用于反馈 dispatch）"""
        return dict(self.event_measurements)
