"""
MeasurementProcessor — 测量处理器

消费 RawFrame，按 MeasurementSpec 列表计算特征值，输出 FittedSnapshot。

职责:
  1. 订阅 frame.raw topic
  2. 遍历 MeasurementSpec 列表计算每个测量值（先标量规格，再比值规格）
  3. 发布 FittedSnapshot 到 frame.fitted topic

比值规格 (feature="Ratio") 引用两个标量规格的 tag，同帧内相除；
分母接近 0 或源缺失时本帧不产出该值，原因写入 FittedSnapshot.invalid_reasons。

运行模型:
  - 独立线程，不阻塞采集线程
  - CPU 密集型计算 (numpy)，适合独立线程
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import math
import threading
import time
from typing import Optional

import numpy as np

from scope.model import RawFrame
from .event_bus import EventBus
from .fitted_snapshot import FittedSnapshot, PlateauQuality
from .measurement_change import MeasurementStatus
from .measurement_spec import MeasurementSpec

logger = logging.getLogger(__name__)

# 比值规格的分母保护阈值: |分母| 小于该值视为除零风险, 本帧不产出该比值。
RATIO_MIN_DENOM_ABS: float = 1e-9

# 同一测量项的无效告警节流间隔 (秒): 比值无效是逐帧事件, 不节流会刷爆日志
INVALID_LOG_INTERVAL_S: float = 1.0


class MeasurementProcessor:
    """
    测量处理器 — 消费 RawFrame，按规格计算，输出 FittedSnapshot。
    
    用法:
        processor = MeasurementProcessor(event_bus, specs=[
            MeasurementSpec(tag="CH1_vpp", channel=0, feature="Vpp"),
            MeasurementSpec(tag="CH2_power", channel=1, start_ms=10, end_ms=100, feature="Vrms"),
        ])
        processor.start()
        ...
        processor.stop()
    """
    
    def __init__(self, event_bus: EventBus, specs: Optional[list[MeasurementSpec]] = None):
        self._event_bus = event_bus
        self._specs = list(specs or [])
        self._status = MeasurementStatus(0, {spec.tag: 0 for spec in self._specs})
        self._obsolete_frames = 0
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        
        # 订阅 frame.raw
        self._queue = event_bus.subscribe("frame.raw")
        
        # 统计
        self._frames_processed = 0
        self._total_latency_ms = 0.0

        # 无效告警节流: tag → 上次告警 monotonic 时间
        self._invalid_log_ts: dict[str, float] = {}
        self._plateau_log_ts: dict[str, float] = {}
        self._plateau_file = None
    
    @property
    def metrics(self) -> dict:
        """运行统计"""
        avg_latency = (
            self._total_latency_ms / self._frames_processed
            if self._frames_processed > 0 else 0.0
        )
        return {
            "frames_processed": self._frames_processed,
            "obsolete_frames": self._obsolete_frames,
            "measurement_revision": self._status.revision,
            "avg_latency_ms": avg_latency,
            "queue_size": self._queue.qsize,
        }
    
    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def state_snapshot(self) -> tuple[MeasurementStatus, tuple[MeasurementSpec, ...]]:
        """在同一把锁内返回当前版本与完整定义，避免读到跨提交拼接的组合。

        ``MeasurementStatus`` 是不可变值对象，返回的规格元组也是只读副本；
        调用方无需再次拼装两个属性的快照。
        """
        with self._lock:
            return self._status, tuple(self._specs)
    
    def set_specs(self, specs: list[MeasurementSpec]) -> MeasurementStatus:
        """原子替换。标量变化同时改变引用它的比值版本，保留无关项的历史。"""
        with self._lock:
            previous = {spec.tag: spec for spec in self._specs}
            current = {spec.tag: spec for spec in specs}
            changed = {tag for tag in previous.keys() | current.keys()
                       if previous.get(tag) != current.get(tag)}
            revision = self._status.revision + 1
            versions = {}
            for spec in specs:
                affected = spec.tag in changed or (
                    spec.is_ratio() and (
                        spec.numerator_tag in changed or spec.denominator_tag in changed
                    )
                )
                versions[spec.tag] = revision if affected else self._status.tag_versions[spec.tag]
            self._specs = list(specs)
            # 状态与完整定义快照在同一把锁内原子发布，版本号与 tag_versions 一致。
            self._status = MeasurementStatus(
                revision, versions, tuple(self._specs), time.perf_counter(),
            )
            self._event_bus.publish("measurement.status", self._status)
            return self._status

    # ── 生命周期 ───────────────────────────────────────────────
    
    def start(self):
        """启动处理线程"""
        if self._thread is not None and self._thread.is_alive():
            logger.warning("MeasurementProcessor 已在运行")
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            daemon=True,
            name="measurement-processor",
        )
        self._thread.start()
        logger.info(f"MeasurementProcessor 已启动 ({len(self._specs)} specs)")
    
    def stop(self):
        """停止处理线程"""
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
            if self._thread.is_alive():
                logger.warning("MeasurementProcessor 线程未在 3s 内退出")
        logger.info(f"MeasurementProcessor 已停止 (处理 {self._frames_processed} 帧)")
    
    # ── 核心循环 ───────────────────────────────────────────────
    
    def _run_loop(self):
        """主循环：消费 frame.raw → 计算 → publish frame.fitted"""
        # 文件创建和写入只发生在测量线程，UI 与反馈线程不做日志 I/O。
        try:
            Path("logs").mkdir(exist_ok=True)
            self._plateau_file = RotatingFileHandler(
                "logs/plateau.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8",
            )
            self._plateau_file.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        except OSError:
            logger.exception("无法创建平台诊断日志，仅保留应用日志")
        try:
            self._consume_frames()
        finally:
            if self._plateau_file is not None:
                self._plateau_file.close()
                self._plateau_file = None

    def _consume_frames(self):
        while not self._stop_event.is_set():
            try:
                frame = self._queue.get(timeout=0.1)
                if frame is not None:
                    self._process_frame(frame)
            except Exception as e:
                logger.error(f"MeasurementProcessor 异常: {e}", exc_info=True)
    
    def _process_frame(self, frame: RawFrame):
        """处理一帧：遍历所有 spec 计算"""
        t0 = time.monotonic()
        
        measurements = {}
        invalid_reasons: dict[str, str] = {}
        quality = {}
        with self._lock:
            specs = self._specs  # set_specs 只替换列表，计算期间不占用锁
            revision = self._status.revision

        scalar_specs = [s for s in specs if not s.is_ratio()]
        ratio_specs = [s for s in specs if s.is_ratio()]

        # ── 第一遍: 标量规格 (单通道切片取特征) ──
        for spec in scalar_specs:
            try:
                if spec.feature.lower() == "mean" and spec.plateau_check:
                    segment, start, end = self._segment(frame, spec, strict=True)
                    if segment is None or len(segment) < 2 or not np.all(np.isfinite(segment)):
                        invalid_reasons[spec.tag] = "平台窗口不完整、采样不足或含非有限值"
                        continue
                    value = float(np.mean(segment))
                    vpp = float(np.ptp(segment))
                    limit = spec.plateau_abs_v + spec.plateau_rel * abs(value)
                    quality[spec.tag] = PlateauQuality(
                        value, vpp, limit, len(segment), start, end, vpp > limit,
                    )
                    if not self._quality_finite(quality[spec.tag]):
                        quality.pop(spec.tag)
                        invalid_reasons[spec.tag] = "平台诊断计算结果不是有限数"
                        continue
                    if vpp > limit:
                        now = time.monotonic()
                        if now - self._plateau_log_ts.get(spec.tag, -math.inf) >= 5:
                            self._record_plateau(
                                "平台波动超限 tag=%s CH%d seq=%d generation=%d revision=%d "
                                "window_ms=[%g,%g) mean=%g vpp=%g limit=%g source=%s acquired_at=%g；反馈继续",
                                spec.tag, spec.channel + 1, frame.sequence_num,
                                frame.device_generation, revision, start, end, value, vpp, limit,
                                frame.source, frame.timestamp,
                            )
                            self._plateau_log_ts[spec.tag] = now
                    else:
                        self._plateau_log_ts.pop(spec.tag, None)
                    # quality 检查已经包含 mean；同一局部值不再走标量有限性检查。
                    measurements[spec.tag] = value
                    continue
                else:
                    value = self._compute(frame, spec)
                if value is None:
                    invalid_reasons[spec.tag] = "通道、测量类型或时间窗口无效"
                elif not math.isfinite(value):
                    invalid_reasons[spec.tag] = "测量值不是有限数"
                else:
                    measurements[spec.tag] = value
            except Exception as e:
                invalid_reasons[spec.tag] = "标量测量计算异常"
                logger.warning(f"计算 spec '{spec.tag}' 失败: {e}")

        # ── 第二遍: 比值规格 (只引用本帧已算出的标量值, 同帧相除) ──
        # scalar_values 取副本, 使比值结果不会回流到源池 — 禁止 ratio 引用 ratio。
        scalar_values = dict(measurements)
        for spec in ratio_specs:
            try:
                value, reason = self._compute_ratio(spec, scalar_values)
            except Exception as e:
                value, reason = None, f"计算异常: {e}"
            if value is None:
                invalid_reasons[spec.tag] = reason
                self._log_invalid_ratio(spec.tag, reason)
            else:
                measurements[spec.tag] = value
        
        latency_ms = (time.monotonic() - t0) * 1000
        snap = FittedSnapshot(
            sequence_num=frame.sequence_num,
            event_measurements=measurements,
            invalid_reasons=invalid_reasons,
            pipeline_latency_ms=latency_ms,
            source=frame.source,
            device_generation=frame.device_generation,
            acquired_at=frame.timestamp,
            measurement_revision=revision,
            plateau_quality=quality,
        )
        with self._lock:
            if revision != self._status.revision:
                self._obsolete_frames += 1
                return
            self._event_bus.publish("frame.fitted", snap)
        
        self._frames_processed += 1
        self._total_latency_ms += latency_ms
        
        if self._frames_processed % 100 == 0:
            logger.debug(
                f"MeasurementProcessor: #{snap.sequence_num} "
                f"latency={latency_ms:.1f}ms "
                f"measurements={len(measurements)}"
            )
    
    @staticmethod
    def _quality_finite(quality):
        return all(math.isfinite(v) for v in (quality.mean, quality.vpp, quality.limit))

    def _record_plateau(self, message, *args):
        logger.warning(message, *args)
        if self._plateau_file is not None:
            self._plateau_file.handle(logger.makeRecord(
                logger.name, logging.WARNING, __file__, 0, message, args, None,
            ))

    @staticmethod
    def _compute_ratio(
        spec: MeasurementSpec,
        values: dict[str, float],
    ) -> tuple[Optional[float], str]:
        """
        计算比值规格: 分子 / 分母, 两个源都取自本帧标量结果。

        Returns:
            (value, "")   计算成功
            (None, reason) 源缺失或分母接近 0; reason 为人类可读原因
        """
        num = values.get(spec.numerator_tag)
        if num is None:
            return None, f"分子测量 '{spec.numerator_tag}' 本帧无有效值"

        den = values.get(spec.denominator_tag)
        if den is None:
            return None, f"分母测量 '{spec.denominator_tag}' 本帧无有效值"

        # 私有源池只包含本帧已通过有限性检查的标量，无跨线程写入。
        # 除法会产生新值，仍须检查小分母和结果溢出。
        if abs(den) < RATIO_MIN_DENOM_ABS:
            return None, f"分母接近 0 ({den:.6g})"

        result = num / den
        if not math.isfinite(result):
            return None, "比值不是有限数"
        return result, ""

    def _log_invalid_ratio(self, tag: str, reason: str):
        """比值无效告警 — 同一 tag 最多每 INVALID_LOG_INTERVAL_S 秒一条。"""
        now = time.monotonic()
        if now - self._invalid_log_ts.get(tag, 0.0) < INVALID_LOG_INTERVAL_S:
            return
        self._invalid_log_ts[tag] = now
        logger.warning(f"比值测量 '{tag}' 本帧无效: {reason}")

    @staticmethod
    def _segment(frame, spec, strict=False):
        if spec.channel < 0 or spec.channel >= frame.n_channels:
            return None, 0, 0
        fs = frame.sample_rate
        if not math.isfinite(fs) or fs <= 0:
            return None, 0, 0
        duration = frame.n_samples / fs * 1000
        end_ms = duration if spec.end_ms <= 0 else spec.end_ms
        if strict and (spec.start_ms >= duration or end_ms > duration + 1e-9):
            return None, 0, 0
        start = max(0, int(spec.start_ms / 1000 * fs))
        end = min(frame.n_samples, int(end_ms / 1000 * fs))
        if end <= start:
            return None, 0, 0
        return frame.data[spec.channel, start:end], start / fs * 1000, end / fs * 1000

    @staticmethod
    def _compute(frame: RawFrame, spec: MeasurementSpec) -> Optional[float]:
        """
        单个 spec 的计算逻辑。
        
        从 RawFrame 中切片并计算特征值。
        """
        # 与平台诊断共用切片入口；通道、采样率、窗口边界只维护一份检查。
        segment, _, _ = MeasurementProcessor._segment(frame, spec)
        if segment is None:
            return None

        # 特征计算 - 只支持 Vpp, Vmax, Vmin, Mean
        feature = spec.feature.lower()
        
        if feature == "vpp":
            return float(np.ptp(segment))
        elif feature == "vmax":
            return float(np.max(segment))
        elif feature == "vmin":
            return float(np.min(segment))
        elif feature == "mean":
            return float(np.mean(segment))
        else:
            logger.warning(f"未知特征类型: {spec.feature}")
            return None
