"""长期测量记录器：订阅既有 EventBus，聚合统计并交给有界写线程落库。

职责与边界（见 ``doc/specs/HISTORY_SPEC.md``）：

* 只消费 ``frame.fitted`` / ``measurement.status`` / ``feedback.status`` /
  ``device.status``，不新增或发布 topic，不参与测量计算、设备健康或反馈许可。
* 记录线程 ``history-recorder`` 只做内存统计与批次组装；磁盘 I/O、重试与跨月
  事务在 ``history-writer``（``HistoryStore``）。事件发布线程不做 I/O。
* 统计按 UTC 对齐窗口在线计算均值/总体标准差/极值及出现时间；定义切换、分段、
  时钟跳变、采集中断、队列丢弃/序号缺口/未知定义均显式标记或保存缺口。
* ``session_id`` 为记录器实例（应用实例）唯一 ID；``segment_id`` 为每次采集
  分段唯一 ID（uuid），跨重启不会复用。
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from scope.runtime.device_status import DeviceStatus
from scope.runtime.event_bus import BoundedQueue, EventBus
from scope.runtime.feedback_status import FeedbackStatusSnapshot
from scope.runtime.fitted_snapshot import FittedSnapshot
from scope.runtime.measurement_change import MeasurementStatus
from scope.runtime.measurement_spec import MeasurementSpec

from .config import DEFAULT_HISTORY_FLUSH_SECONDS, DEFAULT_HISTORY_INTERVAL_SECONDS, HistoryConfig
from .schema import (
    GAP_ACQUISITION_INTERRUPT,
    GAP_CLOCK_JUMP,
    GAP_KIND_FLAGS,
    GAP_NO_SAMPLES,
    GAP_QUEUE_DROP,
    GAP_SEQUENCE_GAP,
    GAP_UNKNOWN_DEFINITION,
    align_down,
    month_bounds,
    month_key,
    next_interval_end,
    utc_to_iso,
)
from .store import HistoryBatch, HistoryStore, MonthSeed

logger = logging.getLogger(__name__)

__all__ = [
    "HistoryRecorder",
    "disabled_history_status",
    "DEFAULT_QUEUE_SIZES",
    "HISTORY_THREAD_NAME",
    "WRITER_THREAD_NAME",
]

HISTORY_THREAD_NAME = "history-recorder"
WRITER_THREAD_NAME = "history-writer"

# 记录器每个订阅的独立容量（只覆盖记录器自己的队列，其他订阅者不变）。
DEFAULT_QUEUE_SIZES: dict[str, int] = {
    "frame.fitted": 1024,
    "measurement.status": 64,
    "feedback.status": 64,
    "device.status": 64,
}
_CONSUMED_TOPICS: tuple[str, ...] = tuple(DEFAULT_QUEUE_SIZES)

_MAX_REVISION_HISTORY = 256
_MAX_DROPPED_CALLBACK_ITEMS = 4096
_MAX_DEFERRED_DROPS = 8192
_MAX_DROPPED_SEQS = 4096
_MAX_GAP_RANGES = 4096
_MAX_CLOSED_ACCS = 8000
_PENDING_RECORD_FLUSH_THRESHOLD = 8000
_MAX_EMPTY_INTERVALS = 1024
_GAP_EPS = 1e-12
_NON_RECORDABLE_SOURCES = frozenset({"sim", "simulator", "mock"})

_EMPTY_STATUS_FIELDS: dict[str, Any] = {
    "last_commit_utc": None,
    "last_attempt_utc": None,
    "last_error": "",
    "consecutive_failures": 0,
    "pending_records": 0,
    "pending_since_utc": None,
    "unsaved_from_utc": None,
    "unsaved_to_utc": None,
    "lost_records": 0,
    "lost_from_utc": None,
    "lost_to_utc": None,
    "records_written": 0,
    "batches_written": 0,
}


def disabled_history_status(
    reason: str = "disabled", config: HistoryConfig | None = None,
) -> dict[str, Any]:
    """未构造记录器时的完整状态形状（``enabled:false``）。

    ``reason`` 可为 ``mock`` / ``disabled`` / ``not_configured`` / ``config_error`` 等。
    ``config`` 为 ``None`` 时 ``directory`` 返回空字符串（不读取真实用户目录）。
    """
    cfg = config if isinstance(config, HistoryConfig) else None
    return {
        "enabled": False,
        "reason": str(reason or "disabled"),
        "running": False,
        "directory": cfg.directory if cfg is not None else "",
        "interval_seconds": (
            cfg.interval_seconds if cfg is not None else DEFAULT_HISTORY_INTERVAL_SECONDS
        ),
        "flush_interval_seconds": (
            cfg.flush_interval_seconds if cfg is not None else DEFAULT_HISTORY_FLUSH_SECONDS
        ),
        **_EMPTY_STATUS_FIELDS,
        "session_id": None,
        "active_segment_id": None,
        "active_tags": [],
        "seeded_months": [],
        "queue_batches": 0,
    }


def _recordable_source(source: Any) -> bool:
    return str(source or "").strip().lower() not in _NON_RECORDABLE_SOURCES


def _state_value(state: Any) -> str:
    value = getattr(state, "value", state)
    return str(value)


def _compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _event_mono(value: Any, now_mono: float, tolerance_s: float = 300.0) -> float:
    """把事件自带的单调时间戳对齐到记录器时钟；明显不同基准时回退到观测时刻。"""
    ts = _finite_float(value)
    if ts is not None and abs(ts - now_mono) <= tolerance_s:
        return ts
    return now_mono


def _spec_to_json(spec: MeasurementSpec) -> str:
    payload: dict[str, Any] = {}
    for item in dataclasses.fields(spec):
        value = getattr(spec, item.name)
        if isinstance(value, float) and not math.isfinite(value):
            value = None
        payload[item.name] = value
    return _compact_json(payload)


def _definition_name(spec: MeasurementSpec) -> str:
    return spec.semantic if spec.semantic else spec.tag


def _definition_unit(spec: MeasurementSpec) -> str:
    return "" if spec.is_ratio() else "V"


@dataclass
class _Definition:
    spec: MeasurementSpec
    version: int
    revision: int
    valid_from_utc: float
    observed_at_utc: float


@dataclass
class _Segment:
    segment_id: str
    source: str
    device_generation: int
    start_utc: float
    prev_sequence: int | None = None
    prev_time_utc: float | None = None


@dataclass
class _Interrupt:
    start_utc: float
    segment_id: str
    zero_segment_id: str
    source: str
    device_generation: int


@dataclass
class _Accumulator:
    """单个 tag 在一个对齐区间内的在线统计；也用于采集中断的零样本区间。"""

    tag: str
    version: int
    revision: int
    segment_id: str
    source: str
    device_generation: int
    start_utc: float
    end_utc: float
    is_interrupt: bool = False
    valid_count: int = 0
    invalid_count: int = 0
    mean: float = 0.0
    m2: float = 0.0
    min_value: float | None = None
    min_at_utc: float | None = None
    max_value: float | None = None
    max_at_utc: float | None = None
    first_sample_utc: float | None = None
    last_sample_utc: float | None = None
    gap_flags: int = 0
    invalid_reasons: dict[str, int] = field(default_factory=dict)
    plateau_exceeded: int = 0

    def add_valid(self, value: float, sample_utc: float) -> None:
        self.valid_count += 1
        n = self.valid_count
        delta = value - self.mean
        self.mean += delta / n
        self.m2 += delta * (value - self.mean)
        if self.min_value is None or value < self.min_value:
            self.min_value = value
            self.min_at_utc = sample_utc
        if self.max_value is None or value > self.max_value:
            self.max_value = value
            self.max_at_utc = sample_utc
        if self.first_sample_utc is None or sample_utc < self.first_sample_utc:
            self.first_sample_utc = sample_utc
        if self.last_sample_utc is None or sample_utc > self.last_sample_utc:
            self.last_sample_utc = sample_utc

    def add_invalid(self, reason: str, sample_utc: float) -> None:
        self.invalid_count += 1
        key = reason or "invalid"
        self.invalid_reasons[key] = self.invalid_reasons.get(key, 0) + 1
        if self.first_sample_utc is None or sample_utc < self.first_sample_utc:
            self.first_sample_utc = sample_utc
        if self.last_sample_utc is None or sample_utc > self.last_sample_utc:
            self.last_sample_utc = sample_utc


@dataclass
class _FeedbackOpen:
    worker_id: str
    measurement_key: str
    status: str
    preset_value: float | None
    stop_reason: str
    chain_type: str
    target_info: str
    valid_from_utc: float
    observed_at_utc: float
    month: str

    @property
    def fields(self) -> tuple:
        return (
            self.measurement_key, self.status, self.preset_value, self.stop_reason,
            self.chain_type, self.target_info,
        )


class HistoryRecorder:
    """背景历史记录器；由 ``ScopeApplication`` 创建/启动/停止。"""

    def __init__(
        self,
        event_bus: EventBus,
        config: HistoryConfig | Mapping[str, Any] | None,
        *,
        clock=time.perf_counter,
        wall_clock=time.time,
        queue_sizes: Mapping[str, int] | None = None,
        poll_interval_s: float = 0.05,
        retry_count: int = 3,
        retry_backoff_s: float = 0.1,
        busy_timeout_s: float = 1.0,
        max_batches: int = 8,
        max_pending_records: int = 200_000,
        clock_jump_threshold_s: float = 1.5,
    ) -> None:
        from .config import coerce_history_config

        if config is None:
            # 契约：显式缺省禁用；仅构造状态对象，不订阅、不建目录。
            self._config = HistoryConfig(enabled=False)
        else:
            coerced = coerce_history_config(config)
            assert coerced is not None
            self._config = coerced
        self._event_bus = event_bus
        self._clock = clock
        self._wall_clock = wall_clock
        sizes = dict(DEFAULT_QUEUE_SIZES)
        for topic, size in (queue_sizes or {}).items():
            sizes[str(topic)] = max(1, int(size))
        self._queue_sizes = sizes
        self._poll_interval_s = max(0.002, float(poll_interval_s))
        self._clock_jump_threshold_s = max(0.0, float(clock_jump_threshold_s))

        self.session_id: str = uuid.uuid4().hex
        self._store = HistoryStore(
            self._config.directory,
            retry_count=retry_count,
            retry_backoff_s=retry_backoff_s,
            busy_timeout_s=busy_timeout_s,
            max_batches=max_batches,
            max_pending_records=max_pending_records,
            wall_clock=wall_clock,
        )

        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._wake = threading.Event()
        self._queues: dict[str, BoundedQueue] = {}
        self._subscribed: list[tuple[str, BoundedQueue]] = []
        self._started = False
        self._reason = "" if self._config.enabled else "disabled"
        self._fatal_error = ""

        # 丢弃回调（发布线程）→ 记录线程；不做 I/O。
        self._drop_lock = threading.Lock()
        self._dropped_frames: list[tuple] = []
        # 发布时刻（发布线程的 clock()）→ 记录线程；用于把无时间戳的设备/状态事件
        # 与帧按真实发布次序交错，避免一次轮询内把晚到的设备故障当成发生在帧之后。
        self._publish_lock = threading.Lock()
        self._publish_times: OrderedDict[int, float] = OrderedDict()
        self._deferred_drops: list[tuple] = []

        # 单调 ↔ UTC 映射（每分段锚定；时钟跳变后重锚）。
        self._anchor_mono: float | None = None
        self._anchor_wall: float | None = None
        self._current_month: str | None = None
        self._last_flush_mono: float = 0.0
        self._frames_seen: int = 0
        self._clock_jump_mono_cut: float | None = None

        # 定义与版本快照。
        self._revision_defs: OrderedDict[int, dict[str, tuple[int, MeasurementSpec]]] = OrderedDict()
        self._latest_revision: int | None = None
        self._active_defs: dict[str, _Definition] = {}

        # 分段、聚合与缺口。
        self._segment: _Segment | None = None
        self._accs: dict[str, _Accumulator] = {}
        self._closed_accs: list[_Accumulator] = []
        self._interrupt: _Interrupt | None = None
        self._zero_accs: dict[str, _Accumulator] = {}
        self._gap_ranges: list[tuple[float, float, int]] = []
        self._dropped_seqs: dict[int, int] = {}
        self._unknown_gap_start: float | None = None
        self._unknown_gap_revision: Any = None

        # 反馈与设备。
        self._feedback_open: dict[str, _FeedbackOpen] = {}
        self._device: DeviceStatus | None = None
        self._device_sig: tuple | None = None
        self._device_observed_at: float | None = None

        # 待写记录（记录线程独占，入批后清空）。
        self._pending_definitions: list[tuple] = []
        self._pending_gaps: list[tuple] = []
        self._pending_feedback_inserts: list[tuple] = []
        self._pending_feedback_closes: list[tuple] = []
        self._pending_device_events: list[tuple] = []
        self._pending_seeds: dict[str, MonthSeed] = {}

    # ── 公开属性/状态 ──────────────────────────────────────────────────

    @property
    def config(self) -> HistoryConfig:
        return self._config

    @property
    def directory(self) -> str:
        return self._config.directory or ""

    @property
    def running(self) -> bool:
        with self._state_lock:
            thread = self._thread
        return bool(thread is not None and thread.is_alive())

    @staticmethod
    def disabled_status(
        reason: str = "disabled", config: HistoryConfig | None = None,
    ) -> dict[str, Any]:
        return disabled_history_status(reason=reason, config=config)

    def status(self) -> dict[str, Any]:
        """JSON 安全的记录器状态；字段见契约（另含少量诊断附加字段）。"""
        with self._state_lock:
            thread = self._thread
            running = bool(thread is not None and thread.is_alive())
            reason = self._reason
            fatal = self._fatal_error
            active_segment = self._segment.segment_id if self._segment is not None else None
            active_tags = sorted(self._accs)
            frames_seen = self._frames_seen
        store = self._store.snapshot()
        enabled = self._config.enabled
        if not enabled:
            reason = reason or "disabled"
        error = fatal or store["last_error"]
        return {
            "enabled": enabled,
            "reason": reason,
            "running": running,
            "directory": self._config.directory,
            "interval_seconds": self._config.interval_seconds,
            "flush_interval_seconds": self._config.flush_interval_seconds,
            "last_commit_utc": store["last_commit_utc"],
            "last_attempt_utc": store["last_attempt_utc"],
            "last_error": error,
            "consecutive_failures": store["consecutive_failures"],
            "pending_records": store["pending_records"],
            "pending_since_utc": store["pending_since_utc"],
            "unsaved_from_utc": store["unsaved_from_utc"],
            "unsaved_to_utc": store["unsaved_to_utc"],
            "lost_records": store["lost_records"],
            "lost_from_utc": store["lost_from_utc"],
            "lost_to_utc": store["lost_to_utc"],
            "records_written": store["records_written"],
            "batches_written": store["batches_written"],
            # 附加诊断（只增不减契约字段）。
            "session_id": self.session_id,
            "active_segment_id": active_segment,
            "active_tags": active_tags,
            "seeded_months": sorted(self._store.seeded_months()),
            "queue_batches": store["queue_batches"],
            "writer_running": store["running"],
            "frames_seen": frames_seen,
        }

    # ── 生命周期 ───────────────────────────────────────────────────────

    def start(self) -> bool:
        """订阅既有 topic 并启动记录/写盘线程；失败只进入状态、不抛异常。"""
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            if not self._config.enabled:
                self._reason = "disabled"
                return False
            if self._started:
                return False  # 已停止的实例不重启；调用方创建新记录器
            self._fatal_error = ""
            self._reason = ""
        if not self._config.enabled:
            return False
        queues: dict[str, BoundedQueue] = {}
        subscribed: list[tuple[str, BoundedQueue]] = []
        try:
            for topic in _CONSUMED_TOPICS:
                size = self._queue_sizes.get(topic)
                try:
                    queue = self._event_bus.subscribe(
                        topic,
                        maxsize=size,
                        on_publish=(
                            self._make_publish_callback()
                            if topic != "frame.fitted" else None
                        ),
                    )
                except KeyError:
                    continue
                if topic == "frame.fitted":
                    queue.set_drop_callback(self._on_fitted_drop)
                queues[topic] = queue
                subscribed.append((topic, queue))
            now_mono = self._clock()
            now_wall = self._wall_clock()
            self._anchor_mono = now_mono
            self._anchor_wall = now_wall
            self._current_month = month_key(now_wall)
            self._last_flush_mono = now_mono
            self._store.start()
            thread = threading.Thread(
                target=self._run_loop, daemon=True, name=HISTORY_THREAD_NAME,
            )
            with self._state_lock:
                self._queues = queues
                self._subscribed = subscribed
                self._thread = thread
                self._started = True
                self._reason = ""
            thread.start()
            logger.info(
                "历史记录器已启动 session=%s directory=%s", self.session_id, self._config.directory,
            )
            return True
        except Exception as exc:
            logger.exception("历史记录器启动失败")
            for topic, queue in subscribed:
                try:
                    self._event_bus.unsubscribe(topic, queue)
                except Exception:  # pragma: no cover
                    pass
            try:
                self._store.stop(timeout=0.5)
            except Exception:  # pragma: no cover
                pass
            with self._state_lock:
                self._queues = {}
                self._subscribed = []
                self._thread = None
                self._reason = "start_failed"
                self._fatal_error = f"history recorder start failed: {type(exc).__name__}: {exc}"
            return False

    def stop(self, timeout: float = 5.0) -> bool:
        """封存尾段、请求最终提交并限时回收线程；幂等，超时写入状态。"""
        try:
            budget = max(0.0, float(timeout))
        except (TypeError, ValueError):
            budget = 5.0
        deadline = time.monotonic() + budget
        with self._state_lock:
            thread = self._thread
        if thread is None:
            return True
        self._stop_event.set()
        self._wake.set()
        remaining = max(0.0, deadline - time.monotonic())
        # 记录线程负责封存尾段并入队；为写线程预留刷盘时间。
        recorder_budget = remaining * 0.6 if remaining > 0.2 else remaining
        thread.join(recorder_budget)
        recorder_alive = thread.is_alive()
        if not recorder_alive:
            self._unsubscribe_all()
            with self._state_lock:
                if self._thread is thread:
                    self._thread = None
        else:
            with self._state_lock:
                if not self._fatal_error:
                    self._fatal_error = "history recorder did not stop within timeout"
        remaining = max(0.0, deadline - time.monotonic())
        writer_ok = self._store.stop(timeout=remaining)
        if recorder_alive or not writer_ok:
            with self._state_lock:
                if not writer_ok:
                    self._fatal_error = "history writer did not exit within stop timeout"
                elif not self._fatal_error:
                    self._fatal_error = "history recorder did not stop within timeout"
            logger.warning(
                "历史记录器停止未完全确认 recorder_alive=%s writer_ok=%s",
                recorder_alive, writer_ok,
            )
            return False
        if not self._fatal_error:
            with self._state_lock:
                self._reason = ""
        logger.info(
            "历史记录器已停止 session=%s records_written=%s",
            self.session_id, self._store.snapshot()["records_written"],
        )
        return True

    def _unsubscribe_all(self) -> None:
        with self._state_lock:
            subscriptions = list(self._subscribed)
            self._subscribed = []
            self._queues = {}
        for topic, queue in subscriptions:
            try:
                self._event_bus.unsubscribe(topic, queue)
            except Exception:  # pragma: no cover
                pass

    def _make_publish_callback(self):
        """发布线程回调：只记录对象 id → 发布时刻（有界、无 I/O）。"""
        clock = self._clock

        def record(item: Any) -> None:
            try:
                mono = clock()
                key = id(item)
            except Exception:  # pragma: no cover - 防御
                return
            with self._publish_lock:
                self._publish_times[key] = mono
                while len(self._publish_times) > 8192:
                    self._publish_times.popitem(last=False)

        return record

    def _publish_mono(self, item: Any) -> float | None:
        with self._publish_lock:
            return self._publish_times.pop(id(item), None)

    # ── 记录线程主循环 ─────────────────────────────────────────────────

    def _run_loop(self) -> None:
        try:
            while not self._stop_event.is_set():
                self._wake.clear()
                self._wake.wait(self._poll_interval_s)
                if self._stop_event.is_set():
                    break
                now_mono = self._clock()
                now_wall = self._wall_clock()
                try:
                    self._tick(now_mono, now_wall)
                except Exception as exc:
                    logger.exception("历史记录器处理异常")
                    with self._state_lock:
                        self._fatal_error = f"history recorder tick error: {type(exc).__name__}: {exc}"
            self._finalize_on_stop()
        except BaseException as exc:  # pragma: no cover - 防御：线程不应静默死亡
            logger.exception("历史记录器线程异常退出")
            with self._state_lock:
                self._fatal_error = f"history recorder crashed: {type(exc).__name__}: {exc}"

    def _tick(self, now_mono: float, now_wall: float) -> None:
        if self._check_clock_jump(now_mono, now_wall):
            now_wall = self._map_now(now_mono)
        self._drain_dropped_frames(now_mono, now_wall)
        self._drain_events_ordered(now_mono, now_wall)
        self._drain_feedback_statuses(now_mono, now_wall)
        # 先消费旧月积压，再按当前墙钟封口/切到新月；事件自身跨月时已在消费点切换。
        self._check_month_rollover(now_mono, now_wall)
        if now_mono - self._last_flush_mono >= self._config.flush_interval_seconds:
            self._flush(now_mono, now_wall)
        else:
            self._maybe_flush_under_pressure(now_mono, now_wall)

    # ── 时间映射与时钟跳变 ─────────────────────────────────────────────

    def _set_anchor(self, mono: float, wall: float) -> None:
        self._anchor_mono = mono
        self._anchor_wall = wall

    def _map_mono(self, mono: float) -> float | None:
        if self._anchor_mono is None or self._anchor_wall is None:
            return None
        return self._anchor_wall + (mono - self._anchor_mono)

    def _map_now(self, now_mono: float) -> float:
        mapped = self._map_mono(now_mono)
        return mapped if mapped is not None else self._wall_clock()

    def _check_clock_jump(self, now_mono: float, now_wall: float) -> bool:
        if self._anchor_mono is None or self._anchor_wall is None:
            self._set_anchor(now_mono, now_wall)
            return False
        expected = self._anchor_wall + (now_mono - self._anchor_mono)
        actual = float(now_wall)
        if not math.isfinite(expected) or not math.isfinite(actual):
            return False
        if abs(actual - expected) <= self._clock_jump_threshold_s:
            return False
        gap_start = min(expected, actual)
        gap_end = max(expected, actual)
        if gap_end - gap_start < 1e-6:
            gap_end = gap_start + 1e-6
        old_est = expected
        self._set_anchor(now_mono, actual)
        self._clock_jump_mono_cut = now_mono
        details = {
            "expected_utc": old_est,
            "actual_utc": actual,
            "delta_seconds": actual - old_est,
        }
        if self._segment is not None:
            seg = self._segment
            cut = max(seg.start_utc, old_est)
            for acc in list(self._accs.values()):
                acc.gap_flags |= GAP_CLOCK_JUMP
            if self._unknown_gap_start is not None:
                self._close_pending_unknown(cut, actual, seg.segment_id)
            for acc in list(self._accs.values()):
                self._finalize_accumulator(acc, end_utc=min(acc.end_utc, cut), observed=actual)
            self._accs.clear()
            self._gap_ranges.clear()
            self._dropped_seqs.clear()
            self._segment = None
            self._append_gap_row(
                "clock_jump", None, gap_start, gap_end, actual, seg.segment_id, details,
            )
        elif self._interrupt is not None:
            inter = self._interrupt
            cut = max(inter.start_utc, old_est)
            self._close_zero_accs_at(cut, actual)
            self._append_gap_row(
                "clock_jump", None, gap_start, gap_end, actual, inter.segment_id, details,
            )
            inter.zero_segment_id = uuid.uuid4().hex
            self._start_zero_accs(actual, inter.source, inter.device_generation)
        else:
            self._append_gap_row("clock_jump", None, gap_start, gap_end, actual, None, details)
        logger.warning(
            "历史记录器检测到时钟跳变 expected=%s actual=%s，已分段并记录缺口",
            old_est, actual,
        )
        return True

    # ── 月初种子与跨月切换 ─────────────────────────────────────────────

    def _check_month_rollover(self, now_mono: float, now_wall: float) -> None:
        if self._anchor_mono is None or self._anchor_wall is None:
            self._set_anchor(now_mono, now_wall)
        month = month_key(now_wall)
        if self._current_month is None:
            self._current_month = month
            return
        if month == self._current_month or month < self._current_month:
            return
        self._rollover_to_month(
            month, observed=now_wall, now_mono=now_mono, now_wall=now_wall,
        )

    def _rollover_to_month(
        self,
        month: str,
        *,
        observed: float,
        now_mono: float,
        now_wall: float,
    ) -> None:
        old = self._current_month
        if old is None:
            self._current_month = month
            return
        if month <= old:
            return
        new_start, _ = month_bounds(month)
        interval = self._config.interval_seconds

        if self._unknown_gap_start is not None and self._segment is not None:
            self._close_pending_unknown(new_start, observed, self._segment.segment_id)

        if self._segment is not None:
            seg = self._segment
            for acc in list(self._accs.values()):
                self._finalize_accumulator(
                    acc, end_utc=min(acc.end_utc, new_start), observed=observed,
                )
            self._accs.clear()
            self._gap_ranges.clear()
            for tag, definition in self._active_defs.items():
                self._accs[tag] = self._new_accumulator(
                    definition, seg.segment_id, seg.source, seg.device_generation,
                    start_utc=new_start, end_utc=next_interval_end(new_start, interval),
                )

        if self._interrupt is not None:
            inter = self._interrupt
            self._close_zero_accs_at(new_start, observed)
            for tag, definition in self._active_defs.items():
                self._zero_accs[tag] = self._new_zero_accumulator(
                    definition, inter.zero_segment_id, inter.source,
                    inter.device_generation, start_utc=new_start,
                )

        # 反馈：旧月行封口到月初，新月种子开新行（观测时间保留原值）。
        seed_feedback: list[tuple] = []
        for worker_id, fb in list(self._feedback_open.items()):
            self._pending_feedback_closes.append(
                (old, worker_id, self.session_id, fb.valid_from_utc, new_start),
            )
            fb.valid_from_utc = new_start
            fb.month = month
            seed_feedback.append(self._feedback_insert_row(fb))

        seed_definitions = [
            self._seed_definition_row(definition, new_start)
            for definition in self._active_defs.values()
        ]
        seed_device: list[tuple] = []
        if self._device_sig is not None and self._device_observed_at is not None:
            seed_device.append(
                self._device_row(self._device_sig, new_start, self._device_observed_at),
            )
        self._pending_seeds[month] = MonthSeed(
            definitions=seed_definitions,
            feedback_states=seed_feedback,
            device_events=seed_device,
        )
        self._current_month = month
        self._last_flush_mono = now_mono
        self._flush(now_mono, now_wall)

    # ── 定义版本 ───────────────────────────────────────────────────────

    def _drain_status_items(self, limit: int = _MAX_REVISION_HISTORY) -> list[MeasurementStatus]:
        queue = self._queues.get("measurement.status")
        items: list[MeasurementStatus] = []
        if queue is None:
            return items
        while len(items) < limit:
            item = queue.get_nowait()
            if item is None:
                break
            if isinstance(item, MeasurementStatus):
                items.append(item)
        return items

    def _handle_measurement_status(
        self, status: MeasurementStatus, now_mono: float, now_wall: float,
        event_mono: float | None = None,
    ) -> None:
        try:
            revision = int(status.revision)
        except (TypeError, ValueError):
            return
        if revision in self._revision_defs:
            return  # 重复/乱序旧事件，已登记
        tag_versions = {str(tag): int(v) for tag, v in dict(status.tag_versions).items()}
        specs = tuple(getattr(status, "specs", ()) or ())
        if not specs and tag_versions:
            # 旧式/不完整状态未携带完整定义：不猜测、不修改当前定义；相关帧记 unknown_definition。
            return
        snapshot: dict[str, tuple[int, MeasurementSpec]] = {}
        for spec in specs:
            if not isinstance(spec, MeasurementSpec):
                continue
            if spec.tag not in tag_versions:
                continue
            snapshot[spec.tag] = (tag_versions[spec.tag], spec)
        self._revision_defs[revision] = snapshot
        while len(self._revision_defs) > _MAX_REVISION_HISTORY:
            self._revision_defs.popitem(last=False)
        if self._latest_revision is not None and revision <= self._latest_revision:
            return  # 迟到的旧 revision：仅登记快照供帧关联
        self._latest_revision = revision
        if event_mono is None:
            captured = self._publish_mono(status)
            if captured is not None and abs(captured - now_mono) <= 300.0:
                event_mono = captured
            else:
                event_mono = _event_mono(getattr(status, "timestamp", None), now_mono)
        mapped = self._map_mono(event_mono)
        effective_t = mapped if mapped is not None else self._map_now(now_mono)
        if (
            self._current_month is not None
            and month_key(effective_t) > self._current_month
        ):
            self._rollover_to_month(
                month_key(effective_t), observed=now_wall,
                now_mono=now_mono, now_wall=now_wall,
            )
        self._apply_definition_snapshot(
            snapshot, effective_t,
        )

    def _pull_definition_start(self, definition: _Definition, t_utc: float) -> None:
        """迟到的首帧早于定义观测时间时，把尚未落盘的 defined 生效时间提前到首帧。"""
        if t_utc >= definition.valid_from_utc - _GAP_EPS:
            return
        old_start = definition.valid_from_utc
        found = False
        for index in range(len(self._pending_definitions) - 1, -1, -1):
            row = self._pending_definitions[index]
            if (
                row[0] == self.session_id and row[1] == definition.spec.tag
                and row[2] == definition.version and row[3] == definition.revision
                and row[4] == "defined"
            ):
                self._pending_definitions[index] = row[:8] + (t_utc,) + row[9:]
                found = True
                break
        if not found:
            return  # 定义事件已提交，保留原生效时间；样本仍按采集时间记录
        definition.valid_from_utc = t_utc
        acc = self._accs.get(definition.spec.tag)
        if (
            acc is not None and not acc.is_interrupt
            and acc.version == definition.version
            and abs(acc.start_utc - old_start) <= 1e-9
        ):
            acc.start_utc = t_utc

    def _apply_definition_snapshot(
        self, snapshot: dict[str, tuple[int, MeasurementSpec]], t_now: float,
    ) -> None:
        for tag in list(self._active_defs):
            if tag not in snapshot:
                definition = self._active_defs.pop(tag)
                self._emit_definition_row(definition, "removed", t_now)
                self._close_tag_definition(tag, t_now)
        for tag, (version, spec) in snapshot.items():
            current = self._active_defs.get(tag)
            if current is not None and current.version == version and current.spec == spec:
                continue  # 无关 tag 改版：本路区间/版本/revision 不变
            if current is not None:
                self._close_tag_definition(tag, t_now)
            definition = _Definition(
                spec=spec, version=version, revision=version,
                valid_from_utc=t_now, observed_at_utc=t_now,
            )
            self._active_defs[tag] = definition
            self._emit_definition_row(definition, "defined", t_now)
            if self._segment is not None:
                seg = self._segment
                self._accs[tag] = self._new_accumulator(
                    definition, seg.segment_id, seg.source, seg.device_generation,
                    start_utc=t_now,
                )
            elif self._interrupt is not None:
                inter = self._interrupt
                self._zero_accs[tag] = self._new_zero_accumulator(
                    definition, inter.zero_segment_id, inter.source,
                    inter.device_generation, start_utc=t_now,
                )

    def _close_tag_definition(self, tag: str, t_now: float) -> None:
        acc = self._accs.pop(tag, None)
        if acc is not None:
            self._finalize_accumulator(acc, end_utc=min(acc.end_utc, t_now), observed=t_now)
        zero = self._zero_accs.pop(tag, None)
        if zero is not None:
            self._finalize_accumulator(zero, end_utc=min(zero.end_utc, t_now), observed=t_now)

    def _emit_definition_row(self, definition: _Definition, kind: str, t_now: float) -> None:
        spec = definition.spec
        row = (
            self.session_id,
            spec.tag,
            int(definition.version),
            int(definition.revision),
            kind,
            _definition_name(spec),
            _definition_unit(spec),
            _spec_to_json(spec) if kind == "defined" else None,
            t_now,
            t_now,
        )
        self._pending_definitions.append(row)

    def _seed_definition_row(self, definition: _Definition, month_start_utc: float) -> tuple:
        spec = definition.spec
        return (
            self.session_id,
            spec.tag,
            int(definition.version),
            int(definition.revision),
            "defined",
            _definition_name(spec),
            _definition_unit(spec),
            _spec_to_json(spec),
            month_start_utc,
            definition.observed_at_utc,
        )

    # ── 区间累计辅助 ───────────────────────────────────────────────────

    def _flags_for(self, start_utc: float, end_utc: float) -> int:
        flags = 0
        for gap_start, gap_end, flag in self._gap_ranges:
            if start_utc < gap_end - _GAP_EPS and end_utc > gap_start + _GAP_EPS:
                flags |= flag
        return flags

    def _new_accumulator(
        self,
        definition: _Definition,
        segment_id: str,
        source: str,
        device_generation: int,
        *,
        start_utc: float,
        end_utc: float | None = None,
    ) -> _Accumulator:
        interval = self._config.interval_seconds
        if end_utc is None:
            end_utc = next_interval_end(start_utc, interval)
        acc = _Accumulator(
            tag=definition.spec.tag,
            version=definition.version,
            revision=definition.revision,
            segment_id=segment_id,
            source=source,
            device_generation=device_generation,
            start_utc=start_utc,
            end_utc=end_utc,
        )
        acc.gap_flags |= self._flags_for(start_utc, end_utc)
        return acc

    def _new_zero_accumulator(
        self,
        definition: _Definition,
        segment_id: str,
        source: str,
        device_generation: int,
        *,
        start_utc: float,
    ) -> _Accumulator:
        acc = self._new_accumulator(
            definition, segment_id, source, device_generation, start_utc=start_utc,
        )
        acc.is_interrupt = True
        acc.gap_flags |= GAP_ACQUISITION_INTERRUPT | GAP_NO_SAMPLES
        return acc

    def _clone_empty(self, acc: _Accumulator, start_utc: float) -> _Accumulator:
        end_utc = next_interval_end(start_utc, self._config.interval_seconds)
        clone = _Accumulator(
            tag=acc.tag, version=acc.version, revision=acc.revision,
            segment_id=acc.segment_id, source=acc.source,
            device_generation=acc.device_generation,
            start_utc=start_utc, end_utc=end_utc, is_interrupt=acc.is_interrupt,
        )
        if acc.is_interrupt:
            clone.gap_flags = GAP_ACQUISITION_INTERRUPT | GAP_NO_SAMPLES
        else:
            clone.gap_flags |= self._flags_for(start_utc, end_utc)
        return clone

    def _append_gap_row(
        self,
        kind: str,
        tag: str | None,
        start_utc: float,
        end_utc: float | None,
        observed_at_utc: float,
        segment_id: str | None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if end_utc is not None and end_utc < start_utc:
            end_utc = start_utc
        self._pending_gaps.append((
            kind, tag, float(start_utc), None if end_utc is None else float(end_utc),
            float(observed_at_utc), segment_id, _compact_json(dict(details or {})),
        ))

    def _add_gap(
        self,
        kind: str,
        start_utc: float,
        end_utc: float,
        observed_at_utc: float,
        segment_id: str | None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if end_utc <= start_utc:
            end_utc = start_utc + 1e-6
        flag = GAP_KIND_FLAGS.get(kind, 0)
        if flag:
            self._gap_ranges.append((start_utc, end_utc, flag))
            if len(self._gap_ranges) > _MAX_GAP_RANGES:
                del self._gap_ranges[: len(self._gap_ranges) - _MAX_GAP_RANGES]
            for acc in list(self._accs.values()):
                if acc.start_utc < end_utc - _GAP_EPS and acc.end_utc > start_utc + _GAP_EPS:
                    acc.gap_flags |= flag
            for acc in self._closed_accs:
                if acc.start_utc < end_utc - _GAP_EPS and acc.end_utc > start_utc + _GAP_EPS:
                    acc.gap_flags |= flag
            for acc in list(self._zero_accs.values()):
                if acc.start_utc < end_utc - _GAP_EPS and acc.end_utc > start_utc + _GAP_EPS:
                    acc.gap_flags |= flag
        self._append_gap_row(kind, None, start_utc, end_utc, observed_at_utc, segment_id, details)

    def _finalize_accumulator(
        self,
        acc: _Accumulator,
        *,
        end_utc: float | None = None,
        observed: float | None = None,
    ) -> None:
        if end_utc is not None:
            acc.end_utc = min(acc.end_utc, end_utc)
        if acc.end_utc <= acc.start_utc + _GAP_EPS:
            return
        acc.gap_flags |= self._flags_for(acc.start_utc, acc.end_utc)
        if acc.valid_count == 0 and acc.invalid_count == 0:
            acc.gap_flags |= GAP_NO_SAMPLES
            if acc.gap_flags == GAP_NO_SAMPLES and not acc.is_interrupt:
                observed_at = self._map_now(self._clock()) if observed is None else observed
                self._append_gap_row(
                    "no_samples", None, acc.start_utc, acc.end_utc, observed_at,
                    acc.segment_id, {"reason": "no_frames"},
                )
        self._closed_accs.append(acc)

    def _stats_row(self, acc: _Accumulator) -> tuple:
        quality = {
            "invalid_reasons": {
                key: int(value) for key, value in sorted(acc.invalid_reasons.items())
            },
            "plateau_exceeded": int(acc.plateau_exceeded),
        }
        quality_json = _compact_json(quality)
        n = acc.valid_count
        if n > 0:
            mean = float(acc.mean)
            variance = acc.m2 / n
            std = math.sqrt(variance) if variance > 0.0 else 0.0
            if not math.isfinite(std):
                std = 0.0
            min_value, min_at = acc.min_value, acc.min_at_utc
            max_value, max_at = acc.max_value, acc.max_at_utc
        else:
            mean = std = None
            min_value = min_at = max_value = max_at = None
        return (
            acc.tag, int(acc.version), int(acc.revision), acc.segment_id,
            float(acc.start_utc), float(acc.end_utc),
            mean, std, min_value, min_at, max_value, max_at,
            int(acc.valid_count), int(acc.invalid_count), int(acc.gap_flags),
            quality_json, acc.source, int(acc.device_generation), self.session_id,
            acc.first_sample_utc, acc.last_sample_utc,
        )

    def _prune_gap_ranges(self, now_utc: float) -> None:
        starts = [acc.start_utc for acc in self._accs.values()]
        starts.extend(acc.start_utc for acc in self._zero_accs.values())
        starts.append(align_down(now_utc, self._config.interval_seconds))
        cutoff = min(starts)
        self._gap_ranges = [
            entry for entry in self._gap_ranges if entry[1] > cutoff + _GAP_EPS
        ]

    # ── 帧、丢弃与序号 ─────────────────────────────────────────────────

    def _on_fitted_drop(self, snapshot: Any) -> None:
        """EventBus 丢弃回调（发布线程）：只记录最小信息，不做 I/O。"""
        try:
            acquired = getattr(snapshot, "acquired_at", None)
            seq = getattr(snapshot, "sequence_num", None)
            source = str(getattr(snapshot, "source", "") or "")
            generation = getattr(snapshot, "device_generation", 0)
            mono = self._clock()
        except Exception:  # pragma: no cover - 防御
            return
        with self._drop_lock:
            if len(self._dropped_frames) < _MAX_DROPPED_CALLBACK_ITEMS:
                self._dropped_frames.append((mono, acquired, seq, source, generation))

    def _drain_drops_unlocked(self) -> list[tuple]:
        with self._drop_lock:
            items = self._dropped_frames
            self._dropped_frames = []
        return items

    def _drain_dropped_frames(self, now_mono: float, now_wall: float) -> None:
        items = self._drain_drops_unlocked()
        if items:
            self._deferred_drops.extend(items)
            if len(self._deferred_drops) > _MAX_DEFERRED_DROPS:
                del self._deferred_drops[: len(self._deferred_drops) - _MAX_DEFERRED_DROPS]
        self._process_deferred_drops(now_mono, now_wall, force=False)
        self._maybe_flush_under_pressure(now_mono, now_wall)

    def _process_deferred_drops(
        self, now_mono: float, now_wall: float, *, force: bool,
    ) -> None:
        """把丢弃回调归因到当前分段；首帧前发生的丢弃延迟到分段建立后再归因。"""
        if not self._deferred_drops:
            return
        seg = self._segment
        if seg is None:
            if not force:
                return  # 尚无活跃分段：保留到首帧建立分段后再归因
            items = self._deferred_drops
            self._deferred_drops = []
            # 无分段可归因（例如从未收到有效帧）：仍记录全局队列丢弃窗口。
            interval = self._config.interval_seconds
            windows_force: dict[tuple[float, float], list[int]] = {}
            for mono, acquired, seq, source, generation in items:
                if not _recordable_source(source):
                    continue
                acquired_value = _finite_float(acquired)
                t = self._map_mono(acquired_value) if acquired_value is not None else None
                if t is None:
                    t = self._map_mono(mono)
                if t is None:
                    t = self._map_now(now_mono)
                window_start = align_down(t, interval)
                window_end = next_interval_end(window_start, interval)
                if isinstance(seq, int) and not isinstance(seq, bool):
                    windows_force.setdefault((window_start, window_end), []).append(seq)
                else:
                    windows_force.setdefault((window_start, window_end), [])
            for (gap_start, gap_end), sequences in windows_force.items():
                details: dict[str, Any] = {"count": len(sequences) or 1}
                if sequences:
                    details["sequences"] = sequences[:64]
                self._append_gap_row(
                    "queue_drop", None, gap_start, gap_end,
                    self._map_now(now_mono), None, details,
                )
            return
        items = self._deferred_drops
        self._deferred_drops = []
        interval = self._config.interval_seconds
        windows: dict[tuple[float, float], list[int]] = {}
        for mono, acquired, seq, source, generation in items:
            if not _recordable_source(source):
                continue
            try:
                generation = int(generation)
            except (TypeError, ValueError):
                generation = 0
            if source != seg.source or generation != seg.device_generation:
                continue
            acquired_value = _finite_float(acquired)
            if acquired_value is not None:
                t = self._map_mono(acquired_value)
                if t is None:
                    t = now_wall
            else:
                t = self._map_now(mono)
            t = max(seg.start_utc, min(t, self._map_now(now_mono)))
            if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0:
                self._dropped_seqs[seq] = self._dropped_seqs.get(seq, 0) + 1
                while len(self._dropped_seqs) > _MAX_DROPPED_SEQS:
                    self._dropped_seqs.pop(next(iter(self._dropped_seqs)))
            window_start = align_down(t, interval)
            window_end = next_interval_end(window_start, interval)
            gap_start = max(window_start, seg.start_utc)
            gap_end = window_end
            if gap_end <= gap_start + _GAP_EPS:
                gap_start = t
                gap_end = t + 1e-6
            key = (gap_start, gap_end)
            window_info = windows.setdefault(key, [])
            if isinstance(seq, int) and not isinstance(seq, bool):
                window_info.append(seq)
        for (gap_start, gap_end), sequences in windows.items():
            details: dict[str, Any] = {"count": len(sequences) or 1}
            if sequences:
                details["sequences"] = sequences[:64]
            self._add_gap(
                "queue_drop", gap_start, gap_end, self._map_now(now_mono),
                seg.segment_id, details,
            )

    def _drain_frame_items(self, limit: int = 1024) -> list[FittedSnapshot]:
        queue = self._queues.get("frame.fitted")
        items: list[FittedSnapshot] = []
        if queue is None:
            return items
        while len(items) < limit:
            item = queue.get_nowait()
            if item is None:
                break
            if isinstance(item, FittedSnapshot):
                items.append(item)
        return items

    def _drain_events_ordered(self, now_mono: float, now_wall: float) -> None:
        """按生效时间交错处理测量状态、帧与设备状态。

        * 定义切换窗口：用发布时刻（EventBus ``on_publish`` 捕获的 clock()）或
          ``MeasurementStatus.timestamp`` 把切换前采集的旧 revision 帧排在状态之前，
          旧帧按旧定义累计；切换后的帧按新定义累计。
        * 设备状态（无自带时间戳）同样按发布时刻与帧交错，使“故障→恢复→新帧”
          即使在同一轮询批次里也按真实发生次序触发采集中断/恢复分段。
        * 没有可信发布时刻的手工状态视为“先于本批帧”（状态优先）：新 revision
          帧可关联，旧 revision 帧因定义已切换而安全跳过，不会误套新定义。
        """
        statuses = self._drain_status_items()
        frames = self._drain_frame_items()
        devices = self._drain_device_items()
        events: list[tuple[float, int, Any]] = []
        publish_times: dict[int, float | None] = {}
        for status in statuses:
            captured = self._publish_mono(status)
            publish_times[id(status)] = captured
            event_mono: float | None = None
            if captured is not None and abs(captured - now_mono) <= 300.0:
                event_mono = captured
            else:
                ts = _finite_float(getattr(status, "timestamp", None))
                if ts is not None and abs(ts - now_mono) <= 300.0:
                    event_mono = ts
            if event_mono is not None:
                mapped = self._map_mono(event_mono)
                key = mapped if mapped is not None else self._map_now(now_mono)
            else:
                key = -math.inf
            events.append((key, 0, status))
        for snap in frames:
            acquired = _finite_float(getattr(snap, "acquired_at", None))
            if acquired is not None and abs(acquired - now_mono) <= 300.0:
                mapped = self._map_mono(acquired)
                key = mapped if mapped is not None else self._map_now(now_mono)
            else:
                key = self._map_now(now_mono)
            events.append((key, 1, snap))
        for device in devices:
            captured = self._publish_mono(device)
            publish_times[id(device)] = captured
            if captured is not None:
                mapped = self._map_mono(captured)
                key = mapped if mapped is not None else self._map_now(now_mono)
            else:
                key = self._map_now(now_mono)
            events.append((key, 2, device))
        events.sort(key=lambda entry: (entry[0], entry[1]))
        for key, kind, item in events:
            if math.isfinite(key) and self._current_month is not None:
                event_month = month_key(key)
                if event_month > self._current_month:
                    self._rollover_to_month(
                        event_month, observed=now_wall,
                        now_mono=now_mono, now_wall=now_wall,
                    )
            if kind == 0:
                self._handle_measurement_status(
                    item, now_mono, now_wall,
                    event_mono=publish_times.get(id(item)),
                )
            elif kind == 1:
                self._handle_frame(item, now_mono, now_wall)
            else:
                captured = publish_times.get(id(item))
                self._handle_device_status(
                    item, now_mono, now_wall,
                    event_mono=(
                        captured
                        if captured is not None and abs(captured - now_mono) <= 300.0
                        else None
                    ),
                )
            self._maybe_flush_under_pressure(now_mono, now_wall)

    def _handle_frame(self, snap: FittedSnapshot, now_mono: float, now_wall: float) -> None:
        source = str(getattr(snap, "source", "") or "")
        if not _recordable_source(source):
            return
        try:
            generation = int(getattr(snap, "device_generation", 0))
        except (TypeError, ValueError):
            generation = 0
        acquired_raw = _finite_float(getattr(snap, "acquired_at", None))
        if acquired_raw is None:
            return
        if (
            self._clock_jump_mono_cut is not None
            and acquired_raw <= self._clock_jump_mono_cut + 1e-9
        ):
            return  # 时钟跳变前采集、跳变后才轮询到的旧帧不映射到新时间轴
        acquired = _event_mono(acquired_raw, now_mono)
        self._frames_seen += 1
        try:
            sequence = int(getattr(snap, "sequence_num", 0))
        except (TypeError, ValueError):
            sequence = 0

        device = self._device
        if device is not None and _state_value(device.state) == "healthy":
            try:
                device_generation = int(device.generation)
            except (TypeError, ValueError):
                device_generation = 0
            if str(device.source) == source and generation < device_generation:
                return  # 旧代次的迟到帧不改写当前分段

        probe_t = self._map_mono(acquired)
        if probe_t is not None and self._current_month is not None:
            probe_month = month_key(probe_t)
            if probe_month < self._current_month:
                # 跨月封口后才到达的旧月帧：按采集时间显式标记，不改写到新月。
                self._mark_late_frame(
                    probe_t, sequence, source, generation, now_wall,
                )
                return
            if probe_month > self._current_month:
                self._rollover_to_month(
                    probe_month, observed=now_wall,
                    now_mono=now_mono, now_wall=now_wall,
                )

        switching = self._segment is not None and (
            self._segment.source != source
            or self._segment.device_generation != generation
        )
        if switching:
            self._set_anchor(now_mono, now_wall)
            t_switch = self._map_mono(acquired)
            if t_switch is None:
                t_switch = now_wall
            self._end_segment(t_switch, observed=now_wall)

        if self._interrupt is not None:
            self._set_anchor(now_mono, now_wall)
            t_resume = self._map_mono(acquired)
            if t_resume is None:
                t_resume = now_wall
            self._resume_interrupt(t_resume, observed=now_wall)

        if self._segment is None:
            self._set_anchor(now_mono, now_wall)
            t = self._map_mono(acquired)
            if t is None:
                t = now_wall
            self._start_segment(t, source, generation)
        else:
            t = self._map_mono(acquired)
            if t is None:
                t = now_wall
        seg = self._segment
        if seg is None:  # pragma: no cover - 防御
            return
        if t < seg.start_utc - _GAP_EPS:
            self._mark_late_frame(t, sequence, source, generation, now_wall)
            return

        revision = getattr(snap, "measurement_revision", None)
        snapshot = (
            self._revision_defs.get(revision)
            if isinstance(revision, int) and not isinstance(revision, bool)
            else None
        )
        if snapshot is None:
            if self._unknown_gap_start is None:
                self._unknown_gap_start = t
                self._unknown_gap_revision = revision
            self._track_sequence(seg, sequence, t, now_wall)
            return

        # 已封口区间（当前活动区间起点之前）不静默夹到新区间起点：显式记为迟到缺口。
        late_for_sealed = False
        if self._accs and t < min(acc.start_utc for acc in self._accs.values()) - _GAP_EPS:
            late_for_sealed = True
        if not late_for_sealed:
            for tag, (version, spec) in snapshot.items():
                active = self._active_defs.get(tag)
                if active is None or active.version != version or active.spec != spec:
                    continue
                acc = self._accs.get(tag)
                if acc is not None and t < acc.start_utc - _GAP_EPS:
                    late_for_sealed = True
                    break
        if late_for_sealed:
            self._mark_late_frame(t, sequence, source, generation, now_wall)
            if (
                isinstance(sequence, int)
                and not isinstance(sequence, bool)
                and sequence >= 0
            ):
                self._dropped_seqs[sequence] = self._dropped_seqs.get(sequence, 0) + 1
                while len(self._dropped_seqs) > _MAX_DROPPED_SEQS:
                    self._dropped_seqs.pop(next(iter(self._dropped_seqs)))
            return

        if self._unknown_gap_start is not None:
            self._close_pending_unknown(t, now_wall, seg.segment_id)
        self._track_sequence(seg, sequence, t, now_wall)

        measurements = snap.event_measurements if isinstance(snap.event_measurements, Mapping) else {}
        invalid_reasons = snap.invalid_reasons if isinstance(snap.invalid_reasons, Mapping) else {}
        plateau_quality = getattr(snap, "plateau_quality", None)

        for tag, (version, spec) in snapshot.items():
            active = self._active_defs.get(tag)
            if active is None or active.version != version or active.spec != spec:
                continue  # 旧帧不套用新定义
            self._pull_definition_start(active, t)
            acc = self._accs.get(tag)
            if acc is None:
                acc = self._new_accumulator(
                    active, seg.segment_id, seg.source, seg.device_generation,
                    start_utc=t,
                )
                self._accs[tag] = acc
            sample_t = self._advance_for_sample(acc, t)
            acc = self._accs[tag]
            if tag in measurements:
                raw = measurements[tag]
                number = _finite_float(raw)
                if number is not None:
                    acc.add_valid(number, sample_t)
                else:
                    acc.add_invalid("non_finite", sample_t)
            elif tag in invalid_reasons:
                acc.add_invalid(str(invalid_reasons[tag] or "invalid"), sample_t)
            # 两者都不存在：该帧未给出该 tag 的结果，不计为样本。
            if isinstance(plateau_quality, Mapping):
                plateau = plateau_quality.get(tag)
                if plateau is not None and bool(getattr(plateau, "exceeded", False)):
                    acc.plateau_exceeded += 1

    def _mark_late_frame(
        self,
        t_utc: float,
        sequence: int,
        source: str,
        generation: int,
        observed: float,
    ) -> None:
        interval = self._config.interval_seconds
        start = align_down(t_utc, interval)
        end = next_interval_end(start, interval)
        seg = self._segment
        segment_id = (
            seg.segment_id
            if seg is not None
            and seg.source == source
            and seg.device_generation == generation
            else None
        )
        details: dict[str, Any] = {
            "reason": "late_frame",
            "count": 1,
            "acquired_at_utc": float(t_utc),
        }
        if isinstance(sequence, int) and not isinstance(sequence, bool):
            details["sequences"] = [sequence]
        self._add_gap(
            "queue_drop", start, end, observed, segment_id, details,
        )

    def _advance_acc_to(
        self, acc: _Accumulator, target_utc: float, observed: float,
    ) -> _Accumulator:
        guard = 0
        while target_utc >= acc.end_utc - _GAP_EPS:
            if guard >= _MAX_EMPTY_INTERVALS:
                self._finalize_accumulator(acc, observed=observed)
                gap_start = acc.end_utc
                target_start = align_down(target_utc, self._config.interval_seconds)
                if target_start < gap_start:
                    target_start = gap_start
                if target_start > gap_start + _GAP_EPS and not acc.is_interrupt:
                    skipped = max(
                        1,
                        int(round(
                            (target_start - gap_start)
                            / self._config.interval_seconds
                        )),
                    )
                    self._add_gap(
                        "no_samples", gap_start, target_start, observed,
                        acc.segment_id,
                        {"reason": "gap_collapsed", "skipped_intervals": skipped},
                    )
                acc = self._clone_empty(acc, target_start)
                if acc.is_interrupt:
                    self._zero_accs[acc.tag] = acc
                else:
                    self._accs[acc.tag] = acc
                break
            self._finalize_accumulator(acc, observed=observed)
            acc = self._clone_empty(acc, acc.end_utc)
            if acc.is_interrupt:
                self._zero_accs[acc.tag] = acc
            else:
                self._accs[acc.tag] = acc
            guard += 1
            if guard % 512 == 0:
                self._flush_pressure()
        return acc

    def _advance_for_sample(self, acc: _Accumulator, t: float) -> float:
        self._advance_acc_to(acc, t, self._map_now(self._clock()))
        return t

    def _track_sequence(self, seg: _Segment, sequence: int, t: float, observed: float) -> None:
        prev_seq = seg.prev_sequence
        prev_t = seg.prev_time_utc
        if prev_seq is not None and prev_t is not None and sequence != prev_seq + 1:
            missing: set[int] = (
                set(range(prev_seq + 1, sequence)) if sequence > prev_seq + 1 else set()
            )
            unexplained = missing - set(self._dropped_seqs)
            if sequence <= prev_seq or unexplained:
                gap_start = min(prev_t, t)
                gap_end = max(prev_t, t)
                if gap_end <= gap_start:
                    gap_end = gap_start + 1e-6
                details: dict[str, Any] = {
                    "from_sequence": prev_seq, "to_sequence": sequence,
                }
                if sequence <= prev_seq:
                    details["rollback"] = True
                elif unexplained:
                    details["missing_sequences"] = sorted(unexplained)[:64]
                self._add_gap(
                    "sequence_gap", gap_start, gap_end, observed, seg.segment_id, details,
                )
        if prev_seq is None or sequence >= prev_seq:
            for dropped in [s for s in self._dropped_seqs if s <= sequence]:
                self._dropped_seqs.pop(dropped, None)
        seg.prev_sequence = sequence
        seg.prev_time_utc = t

    def _close_pending_unknown(
        self, t: float, observed: float, segment_id: str | None,
    ) -> None:
        start = self._unknown_gap_start
        if start is None:
            return
        self._unknown_gap_start = None
        revision = self._unknown_gap_revision
        self._unknown_gap_revision = None
        end = t if t > start else start + 1e-6
        details = {"revision": revision}
        if segment_id is not None:
            self._add_gap(
                "unknown_definition", start, end, observed, segment_id, details,
            )
        else:
            self._append_gap_row(
                "unknown_definition", None, start, end, observed, None, details,
            )

    # ── 分段与采集中断 ─────────────────────────────────────────────────

    def _start_segment(self, start_utc: float, source: str, generation: int) -> None:
        self._segment = _Segment(
            segment_id=uuid.uuid4().hex, source=source,
            device_generation=generation, start_utc=start_utc,
        )
        self._gap_ranges = []
        self._dropped_seqs.clear()
        self._unknown_gap_start = None
        self._unknown_gap_revision = None
        for tag, definition in self._active_defs.items():
            self._accs[tag] = self._new_accumulator(
                definition, self._segment.segment_id, source, generation,
                start_utc=start_utc,
            )

    def _end_segment(self, cut_utc: float, *, observed: float) -> None:
        seg = self._segment
        if seg is None:
            return
        if self._unknown_gap_start is not None:
            self._close_pending_unknown(cut_utc, observed, seg.segment_id)
        for acc in list(self._accs.values()):
            self._finalize_accumulator(acc, end_utc=min(acc.end_utc, cut_utc), observed=observed)
        self._accs.clear()
        self._gap_ranges.clear()
        self._dropped_seqs.clear()
        self._segment = None

    def _begin_interrupt(
        self, time_utc: float, *, observed: float, source: str, generation: int,
    ) -> None:
        seg = self._segment
        if seg is None:
            return
        cut = max(seg.start_utc, time_utc)
        if self._unknown_gap_start is not None:
            self._close_pending_unknown(cut, observed, seg.segment_id)
        for acc in list(self._accs.values()):
            self._finalize_accumulator(acc, end_utc=min(acc.end_utc, cut), observed=observed)
        self._accs.clear()
        self._gap_ranges.clear()
        self._dropped_seqs.clear()
        self._segment = None
        self._interrupt = _Interrupt(
            start_utc=cut, segment_id=seg.segment_id, zero_segment_id=seg.segment_id,
            source=seg.source, device_generation=seg.device_generation,
        )
        self._start_zero_accs(cut, seg.source, seg.device_generation)

    def _start_zero_accs(self, start_utc: float, source: str, generation: int) -> None:
        inter = self._interrupt
        if inter is None:
            return
        self._zero_accs.clear()
        for tag, definition in self._active_defs.items():
            self._zero_accs[tag] = self._new_zero_accumulator(
                definition, inter.zero_segment_id, source, generation, start_utc=start_utc,
            )

    def _fill_zero_accs_to(self, limit_utc: float, observed: float) -> None:
        for tag, acc in list(self._zero_accs.items()):
            acc = self._advance_acc_to(acc, limit_utc, observed)
            self._zero_accs[tag] = acc

    def _close_zero_accs_at(self, time_utc: float, observed: float) -> None:
        for tag, acc in list(self._zero_accs.items()):
            acc = self._advance_acc_to(acc, time_utc, observed)
            self._finalize_accumulator(
                acc, end_utc=min(acc.end_utc, time_utc), observed=observed,
            )
        self._zero_accs.clear()

    def _resume_interrupt(self, frame_time_utc: float, *, observed: float) -> None:
        inter = self._interrupt
        if inter is None:
            return
        cut = max(frame_time_utc, inter.start_utc)
        self._close_zero_accs_at(cut, observed)
        gap_end = cut if cut > inter.start_utc else inter.start_utc + 1e-6
        self._append_gap_row(
            "acquisition_interrupt", None, inter.start_utc, gap_end, observed,
            inter.segment_id, {"resumed_at_utc": cut},
        )
        self._interrupt = None

    # ── 反馈与设备事件 ─────────────────────────────────────────────────

    def _drain_feedback_statuses(self, now_mono: float, now_wall: float) -> None:
        queue = self._queues.get("feedback.status")
        if queue is None:
            return
        processed = 0
        while processed < 64:
            item = queue.get_nowait()
            if item is None:
                break
            processed += 1
            if isinstance(item, FeedbackStatusSnapshot):
                self._handle_feedback_status(item, now_mono, now_wall)
                self._maybe_flush_under_pressure(now_mono, now_wall)

    def _handle_feedback_status(
        self, snapshot: FeedbackStatusSnapshot, now_mono: float, now_wall: float,
    ) -> None:
        if self._anchor_mono is None or self._anchor_wall is None:
            self._set_anchor(now_mono, now_wall)
        captured = self._publish_mono(snapshot)
        if captured is not None and abs(captured - now_mono) <= 300.0:
            timestamp = captured
        else:
            timestamp = _event_mono(getattr(snapshot, "timestamp", None), now_mono)
        mapped = self._map_mono(timestamp)
        observed_at = mapped if mapped is not None else self._map_now(now_mono)
        if (
            self._current_month is not None
            and month_key(observed_at) > self._current_month
        ):
            self._rollover_to_month(
                month_key(observed_at), observed=now_wall,
                now_mono=now_mono, now_wall=now_wall,
            )
        workers = getattr(snapshot, "workers", None) or []
        seen: set[str] = set()
        for worker in workers:
            worker_id = str(getattr(worker, "worker_id", "") or "")
            if not worker_id:
                continue
            seen.add(worker_id)
            status_value = _state_value(getattr(worker, "status", ""))
            preset_raw = getattr(worker, "preset_value", None)
            preset = _finite_float(preset_raw)
            fields = (
                str(getattr(worker, "measurement_key", "") or ""),
                status_value,
                preset,
                str(getattr(worker, "stop_reason", "") or ""),
                str(getattr(worker, "chain_type", "none") or "none"),
                str(getattr(worker, "target_info", "") or ""),
            )
            current = self._feedback_open.get(worker_id)
            if current is not None and current.fields == fields:
                continue
            effective = observed_at
            if current is not None:
                close_to = max(effective, current.valid_from_utc)
                self._pending_feedback_closes.append(
                    (
                        current.month, worker_id, self.session_id,
                        current.valid_from_utc, close_to,
                    ),
                )
                self._feedback_open.pop(worker_id, None)
                effective = close_to
            opened = _FeedbackOpen(
                worker_id=worker_id,
                measurement_key=fields[0], status=fields[1], preset_value=fields[2],
                stop_reason=fields[3], chain_type=fields[4], target_info=fields[5],
                valid_from_utc=effective, observed_at_utc=observed_at,
                month=month_key(effective),
            )
            self._feedback_open[worker_id] = opened
            self._pending_feedback_inserts.append(self._feedback_insert_row(opened))
        for worker_id in list(self._feedback_open):
            if worker_id in seen:
                continue
            current = self._feedback_open.pop(worker_id)
            effective = max(observed_at, current.valid_from_utc)
            self._pending_feedback_closes.append(
                (
                    current.month, worker_id, self.session_id,
                    current.valid_from_utc, effective,
                ),
            )

    def _feedback_insert_row(self, opened: _FeedbackOpen) -> tuple:
        return (
            opened.worker_id, opened.measurement_key, opened.status,
            opened.preset_value, opened.stop_reason, opened.chain_type,
            opened.target_info, opened.valid_from_utc, None, opened.observed_at_utc,
            self.session_id,
        )

    def _drain_device_items(self, limit: int = 64) -> list[DeviceStatus]:
        queue = self._queues.get("device.status")
        items: list[DeviceStatus] = []
        if queue is None:
            return items
        while len(items) < limit:
            item = queue.get_nowait()
            if item is None:
                break
            if isinstance(item, DeviceStatus):
                items.append(item)
        return items

    def _device_row(self, sig: tuple, effective_from_utc: float, observed_at_utc: float) -> tuple:
        state, source, generation, message, incident_id, requires_attention, recovery_attempt = sig
        return (
            float(effective_from_utc), float(observed_at_utc), state, source,
            int(generation), message, incident_id, 1 if requires_attention else 0,
            int(recovery_attempt),
        )

    def _handle_device_status(
        self, status: DeviceStatus, now_mono: float, now_wall: float,
        event_mono: float | None = None,
    ) -> None:
        source = str(getattr(status, "source", "") or "")
        if not _recordable_source(source):
            return
        state = _state_value(getattr(status, "state", ""))
        try:
            generation = int(getattr(status, "generation", 0))
        except (TypeError, ValueError):
            generation = 0
        sig = (
            state,
            source,
            generation,
            str(getattr(status, "message", "") or ""),
            str(getattr(status, "incident_id", "") or ""),
            bool(getattr(status, "requires_attention", False)),
            int(getattr(status, "recovery_attempt", 0) or 0),
        )
        if event_mono is not None:
            mapped = self._map_mono(event_mono)
            t_now = mapped if mapped is not None else self._map_now(now_mono)
        else:
            t_now = self._map_now(now_mono)
        if (
            self._current_month is not None
            and month_key(t_now) > self._current_month
        ):
            self._rollover_to_month(
                month_key(t_now), observed=t_now,
                now_mono=now_mono, now_wall=now_wall,
            )
        self._device = status
        if sig != self._device_sig:
            self._device_sig = sig
            self._device_observed_at = t_now
            self._pending_device_events.append(self._device_row(sig, t_now, t_now))

        acquiring = state == "healthy"
        seg = self._segment
        if not acquiring:
            if seg is not None:
                self._begin_interrupt(
                    t_now, observed=t_now, source=seg.source,
                    generation=seg.device_generation,
                )
        else:
            if seg is not None and (
                seg.source != source or seg.device_generation != generation
            ):
                self._end_segment(t_now, observed=t_now)

    # ── 批次构建与刷盘 ─────────────────────────────────────────────────

    def _flush(
        self,
        now_mono: float,
        now_wall: float,
        *,
        flush_time_utc: float | None = None,
        final: bool = False,
        seal_ended: bool = True,
    ) -> None:
        interval = self._config.interval_seconds
        if flush_time_utc is None:
            flush_time_utc = self._map_now(now_mono)

        # 只封口已结束的统计区间；未结束的继续累计。
        if seal_ended and self._segment is not None and not final:
            for tag, acc in list(self._accs.items()):
                self._advance_acc_to(acc, flush_time_utc, flush_time_utc)
        if seal_ended and self._interrupt is not None and not final:
            self._fill_zero_accs_to(flush_time_utc, flush_time_utc)

        stats_rows: list[tuple] = []
        for acc in self._closed_accs:
            acc.gap_flags |= self._flags_for(acc.start_utc, acc.end_utc)
            stats_rows.append(self._stats_row(acc))
        self._closed_accs.clear()

        seeded = self._store.seeded_months()
        seeds = {
            month: seed for month, seed in self._pending_seeds.items()
            if month not in seeded
        }
        batch = HistoryBatch(
            definitions=list(self._pending_definitions),
            stats=stats_rows,
            gaps=list(self._pending_gaps),
            feedback_states=list(self._pending_feedback_inserts),
            feedback_closes=list(self._pending_feedback_closes),
            device_events=list(self._pending_device_events),
            seeds=seeds,
            session_id=self.session_id,
        )
        self._pending_definitions = []
        self._pending_gaps = []
        self._pending_feedback_inserts = []
        self._pending_feedback_closes = []
        self._pending_device_events = []
        self._last_flush_mono = now_mono
        self._prune_gap_ranges(flush_time_utc)
        if batch.is_empty():
            return
        self._store.enqueue(batch)

    def _flush_pressure(self) -> None:
        if not self._closed_accs and (
            len(self._pending_definitions) + len(self._pending_gaps)
            + len(self._pending_feedback_inserts)
            + len(self._pending_feedback_closes)
            + len(self._pending_device_events)
        ) < _PENDING_RECORD_FLUSH_THRESHOLD:
            return
        now_mono = self._clock()
        self._flush(
            now_mono, self._map_now(now_mono), seal_ended=False,
        )

    def _maybe_flush_under_pressure(self, now_mono: float, now_wall: float) -> None:
        if (
            len(self._closed_accs) >= _MAX_CLOSED_ACCS
            or (
                len(self._pending_definitions) + len(self._pending_gaps)
                + len(self._pending_feedback_inserts)
                + len(self._pending_feedback_closes)
                + len(self._pending_device_events)
            ) >= _PENDING_RECORD_FLUSH_THRESHOLD
        ):
            self._flush(now_mono, now_wall, seal_ended=False)

    def _finalize_on_stop(self) -> None:
        now_mono = self._clock()
        now_wall = self._wall_clock()
        if self._anchor_mono is None or self._anchor_wall is None:
            self._set_anchor(now_mono, now_wall)
        try:
            # 生产者已先于记录器停止；把停止前已入队但尚未轮询的事件全部消费完再封存。
            if self._check_clock_jump(now_mono, now_wall):
                now_wall = self._map_now(now_mono)
            for _ in range(32):
                self._drain_dropped_frames(now_mono, now_wall)
                self._drain_events_ordered(now_mono, now_wall)
                self._drain_feedback_statuses(now_mono, now_wall)
            self._process_deferred_drops(now_mono, now_wall, force=True)
            self._check_month_rollover(now_mono, now_wall)
            t_stop = self._map_now(self._clock())
            now_mono = self._clock()
            now_wall = self._map_now(now_mono)
        except Exception as exc:
            logger.exception("历史记录器停止前消费队列失败")
            with self._state_lock:
                self._fatal_error = f"history recorder drain error: {type(exc).__name__}: {exc}"
            t_stop = self._map_now(now_mono)
        try:
            if self._segment is not None:
                self._end_segment(t_stop, observed=t_stop)
            if self._interrupt is not None:
                inter = self._interrupt
                cut = max(t_stop, inter.start_utc)
                self._close_zero_accs_at(cut, t_stop)
                gap_end = cut if cut > inter.start_utc else inter.start_utc + 1e-6
                self._append_gap_row(
                    "acquisition_interrupt", None, inter.start_utc, gap_end, t_stop,
                    inter.segment_id, {"stopped_during_interrupt": True},
                )
                self._interrupt = None
            for worker_id, opened in list(self._feedback_open.items()):
                self._pending_feedback_closes.append(
                    (opened.month, worker_id, self.session_id, opened.valid_from_utc,
                     max(t_stop, opened.valid_from_utc)),
                )
                self._feedback_open.pop(worker_id, None)
            self._flush(now_mono, t_stop, flush_time_utc=t_stop, final=True)
        except Exception as exc:
            logger.exception("历史记录器封存尾段失败")
            with self._state_lock:
                self._fatal_error = f"history recorder finalization error: {type(exc).__name__}: {exc}"
