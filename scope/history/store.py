"""有界历史写入线程与 SQLite 月库事务。

记录器只把不可变批次交给本模块；磁盘 I/O、重试、跨月拆分与失败/丢弃范围
全部在独立 ``history-writer`` 线程完成，调用线程不做 I/O、不被阻塞。

约定：

* 每批按行所属 UTC 月（统计按 ``interval_start_utc``，定义按 ``valid_from_utc``，
  缺口按 ``start_utc``，反馈按 ``valid_from_utc``，设备事件按 ``effective_from_utc``）
  拆分，每库独立 ``BEGIN IMMEDIATE`` / ``COMMIT`` 事务。
* ``feedback_closes`` 显式携带月份，对当月库中 ``valid_to_utc IS NULL`` 的区间做
  ``UPDATE``，用于状态变化/跨月封口。
* 月初种子只在当月库 ``meta.seeded`` 不存在时写入一次（幂等，跨进程安全）。
* 写入失败有限重试（``retry_count`` 次尝试）；仍失败则丢弃该月数据，累计
  ``unsaved_*`` 范围并记 ``last_error``，后续批次继续工作。
* 写队列有界（批次数 + 待写记录数）；溢出丢最旧批次，累计 ``lost_*`` 范围。
"""

from __future__ import annotations

import math
import sqlite3
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .schema import (
    DDL,
    DEFINITION_COLUMNS,
    DEVICE_EVENTS_COLUMNS,
    FEEDBACK_STATES_COLUMNS,
    FEEDBACK_SESSION_COMMIT_PREFIX,
    GAPS_COLUMNS,
    SCHEMA_VERSION,
    STATS_COLUMNS,
    db_path,
    month_key,
    utc_to_iso,
)

__all__ = [
    "HistoryStore",
    "HistoryBatch",
    "MonthSeed",
    "TableRows",
]


@dataclass
class MonthSeed:
    """新月可解释记录：仍生效的定义、反馈状态与设备状态。"""

    definitions: list[tuple] = field(default_factory=list)
    feedback_states: list[tuple] = field(default_factory=list)
    device_events: list[tuple] = field(default_factory=list)


@dataclass
class TableRows:
    """单个自然月库内待写入的行。"""

    definitions: list[tuple] = field(default_factory=list)
    stats: list[tuple] = field(default_factory=list)
    gaps: list[tuple] = field(default_factory=list)
    feedback_states: list[tuple] = field(default_factory=list)
    # (worker_id, session_id, valid_from, valid_to)
    feedback_closes: list[tuple] = field(default_factory=list)
    device_events: list[tuple] = field(default_factory=list)
    seed: MonthSeed | None = None


@dataclass
class _RecoveryContext:
    """失败/溢出批次里解释后续数据所需的最小上下文（有界）。"""

    definitions: dict[tuple, tuple] = field(default_factory=dict)
    feedback_states: dict[tuple, tuple] = field(default_factory=dict)
    feedback_closes: dict[tuple, tuple] = field(default_factory=dict)
    device_events: dict[tuple, tuple] = field(default_factory=dict)

    def is_empty(self) -> bool:
        return not (
            self.definitions or self.feedback_states
            or self.feedback_closes or self.device_events
        )


_MAX_RECOVERY_DEFINITIONS = 1024
_MAX_RECOVERY_FEEDBACK = 1024
_MAX_RECOVERY_DEVICE = 512
_MAX_RECOVERY_MONTHS = 128


def _definition_context_key(row: tuple) -> tuple:
    return (row[0], row[1], row[2], row[3], row[4])


def _feedback_context_key(row: tuple) -> tuple:
    # feedback_states: ..., valid_from_utc=row[7], ..., session_id=row[10]
    return (row[0], row[10] if len(row) > 10 else "", row[7])


def _feedback_close_context_key(row: tuple) -> tuple:
    # TableRows.feedback_closes: (worker_id, session_id, valid_from, valid_to)
    return (row[0], row[1], row[2])


def _device_context_key(row: tuple) -> tuple:
    return tuple(row)


def _put_bounded(mapping: dict, key: tuple, value: tuple, limit: int) -> None:
    if key in mapping:
        mapping[key] = value
    else:
        mapping[key] = value
        while len(mapping) > limit:
            mapping.pop(next(iter(mapping)))


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _extend_bounds(times: list[float], *values: Any) -> None:
    for value in values:
        number = _finite(value)
        if number is not None:
            times.append(number)


def _seed_times(seed: MonthSeed | None) -> list[float]:
    times: list[float] = []
    if seed is None:
        return times
    for row in seed.definitions:
        _extend_bounds(times, row[8], row[9])
    for row in seed.feedback_states:
        _extend_bounds(times, row[7], row[8] if row[8] is not None else row[7])
    for row in seed.device_events:
        _extend_bounds(times, row[0], row[1])
    return times


@dataclass
class HistoryBatch:
    """记录器→写入线程的一批不可变记录（行元组顺序见 ``schema`` 列常量）。"""

    definitions: list[tuple] = field(default_factory=list)
    stats: list[tuple] = field(default_factory=list)
    gaps: list[tuple] = field(default_factory=list)
    feedback_states: list[tuple] = field(default_factory=list)
    # (month, worker_id, session_id, valid_from_utc, valid_to_utc)：显式带月份。
    feedback_closes: list[tuple] = field(default_factory=list)
    device_events: list[tuple] = field(default_factory=list)
    seeds: dict[str, MonthSeed] = field(default_factory=dict)
    session_id: str | None = None

    def __post_init__(self) -> None:
        self.seeds = dict(self.seeds or {})

    def record_count(self) -> int:
        """本批记录数（用于待写/丢失计数；种子行在写入时按实际插入计）。"""
        count = (
            len(self.definitions) + len(self.stats) + len(self.gaps)
            + len(self.feedback_states) + len(self.feedback_closes)
            + len(self.device_events)
        )
        for seed in self.seeds.values():
            count += (
                len(seed.definitions) + len(seed.feedback_states)
                + len(seed.device_events)
            )
        return count

    def time_bounds(self) -> tuple[float, float] | None:
        """本批涉及的最小/最大 UTC 时间（时间范围状态用）。"""
        times: list[float] = []
        for row in self.definitions:
            _extend_bounds(times, row[8], row[9])
        for row in self.stats:
            _extend_bounds(times, row[4], row[5])
        for row in self.gaps:
            _extend_bounds(times, row[2], row[3] if row[3] is not None else row[4], row[4])
        for row in self.feedback_states:
            _extend_bounds(times, row[7], row[8] if row[8] is not None else row[7])
            _extend_bounds(times, row[9])
        for row in self.feedback_closes:
            _extend_bounds(times, row[3], row[4])
        for row in self.device_events:
            _extend_bounds(times, row[0], row[1])
        for seed in self.seeds.values():
            times.extend(_seed_times(seed))
        if not times:
            return None
        return min(times), max(times)

    def is_empty(self) -> bool:
        return self.record_count() == 0


def _insert_seed(conn: sqlite3.Connection, seed: MonthSeed) -> None:
    if seed.definitions:
        conn.executemany(
            "INSERT OR IGNORE INTO definitions (" + ", ".join(DEFINITION_COLUMNS)
            + ") VALUES (" + ", ".join("?" for _ in DEFINITION_COLUMNS) + ")",
            seed.definitions,
        )
    if seed.feedback_states:
        conn.executemany(
            "INSERT INTO feedback_states (" + ", ".join(FEEDBACK_STATES_COLUMNS)
            + ") VALUES (" + ", ".join("?" for _ in FEEDBACK_STATES_COLUMNS) + ")",
            seed.feedback_states,
        )
    if seed.device_events:
        conn.executemany(
            "INSERT INTO device_events (" + ", ".join(DEVICE_EVENTS_COLUMNS)
            + ") VALUES (" + ", ".join("?" for _ in DEVICE_EVENTS_COLUMNS) + ")",
            seed.device_events,
        )


def _insert_table_rows(conn: sqlite3.Connection, rows: TableRows) -> None:
    if rows.definitions:
        conn.executemany(
            "INSERT OR IGNORE INTO definitions (" + ", ".join(DEFINITION_COLUMNS)
            + ") VALUES (" + ", ".join("?" for _ in DEFINITION_COLUMNS) + ")",
            rows.definitions,
        )
    if rows.stats:
        conn.executemany(
            "INSERT OR IGNORE INTO stats (" + ", ".join(STATS_COLUMNS)
            + ") VALUES (" + ", ".join("?" for _ in STATS_COLUMNS) + ")",
            rows.stats,
        )
    if rows.gaps:
        conn.executemany(
            "INSERT INTO gaps (" + ", ".join(GAPS_COLUMNS)
            + ") VALUES (" + ", ".join("?" for _ in GAPS_COLUMNS) + ")",
            rows.gaps,
        )
    if rows.feedback_states:
        conn.executemany(
            "INSERT INTO feedback_states (" + ", ".join(FEEDBACK_STATES_COLUMNS)
            + ") VALUES (" + ", ".join("?" for _ in FEEDBACK_STATES_COLUMNS) + ")",
            rows.feedback_states,
        )
    if rows.device_events:
        conn.executemany(
            "INSERT INTO device_events (" + ", ".join(DEVICE_EVENTS_COLUMNS)
            + ") VALUES (" + ", ".join("?" for _ in DEVICE_EVENTS_COLUMNS) + ")",
            rows.device_events,
        )
    for worker_id, session_id, valid_from_utc, valid_to_utc in rows.feedback_closes:
        conn.execute(
            "UPDATE feedback_states SET valid_to_utc = ? "
            "WHERE worker_id = ? AND session_id = ? "
            "AND valid_from_utc = ? AND valid_to_utc IS NULL",
            (valid_to_utc, worker_id, session_id, valid_from_utc),
        )


def _rows_time_bounds(rows: TableRows) -> tuple[float, float] | None:
    times: list[float] = []
    for row in rows.definitions:
        _extend_bounds(times, row[8], row[9])
    for row in rows.stats:
        _extend_bounds(times, row[4], row[5])
    for row in rows.gaps:
        _extend_bounds(times, row[2], row[3] if row[3] is not None else row[4], row[4])
    for row in rows.feedback_states:
        _extend_bounds(times, row[7], row[8] if row[8] is not None else row[7], row[9])
    for row in rows.feedback_closes:
        _extend_bounds(times, row[2], row[3])
    for row in rows.device_events:
        _extend_bounds(times, row[0], row[1])
    times.extend(_seed_times(rows.seed))
    if not times:
        return None
    return min(times), max(times)


class HistoryStore:
    """有界队列 + 独立写线程；由 :class:`HistoryRecorder` 创建与停止。"""

    def __init__(
        self,
        directory: str | Path,
        *,
        retry_count: int = 3,
        retry_backoff_s: float = 0.1,
        busy_timeout_s: float = 1.0,
        max_batches: int = 8,
        max_pending_records: int = 200_000,
        wall_clock=time.time,
    ) -> None:
        self.directory = Path(directory)
        self._retry_count = max(1, int(retry_count))
        self._retry_backoff_s = max(0.0, float(retry_backoff_s))
        self._busy_timeout_s = max(0.0, float(busy_timeout_s))
        self._max_batches = max(1, int(max_batches))
        self._max_pending_records = max(1, int(max_pending_records))
        self._wall_clock = wall_clock
        self._mono = time.monotonic

        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._queue: deque[HistoryBatch] = deque()
        self._pending_records = 0
        self._in_flight = 0
        self._pending_since_utc: str | None = None
        self._stop_requested = False
        self._stop_deadline: float | None = None
        self._thread: threading.Thread | None = None
        self._started = False
        self._seeded_months: set[str] = set()
        self._recovery: dict[str, _RecoveryContext] = {}
        self._stats: dict[str, Any] = {
            "last_commit_utc": None,
            "last_attempt_utc": None,
            "last_error": "",
            "consecutive_failures": 0,
            "unsaved_from_utc": None,
            "unsaved_to_utc": None,
            "lost_records": 0,
            "lost_from_utc": None,
            "lost_to_utc": None,
            "records_written": 0,
            "batches_written": 0,
        }

    # ── 生命周期 ───────────────────────────────────────────────────────

    def start(self) -> None:
        """创建目录并启动写线程；目录创建失败抛 OSError（调用方转为状态）。"""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_requested = False
            self._stop_deadline = None
        self.directory.mkdir(parents=True, exist_ok=True)
        thread = threading.Thread(
            target=self._writer_loop, daemon=True, name="history-writer",
        )
        with self._lock:
            self._thread = thread
            self._started = True
        thread.start()

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive())

    def stop(self, timeout: float = 5.0) -> bool:
        """请求写线程刷完队列并退出；限时等待，返回是否已确认退出。"""
        deadline = self._mono() + max(0.0, float(timeout))
        with self._cond:
            thread = self._thread
            if thread is None:
                self._started = False
                return True
            if not thread.is_alive() and not self._queue and self._in_flight == 0:
                self._started = False
                self._thread = None
                return True
            self._stop_requested = True
            self._stop_deadline = deadline
            self._cond.notify_all()
        thread.join(max(0.0, deadline - self._mono()))
        alive = thread.is_alive()
        with self._cond:
            if alive:
                self._stats["last_error"] = (
                    "history writer did not exit within stop timeout"
                )
                return False
            self._thread = None
            self._started = False
            if self._queue:
                self._drop_queued_as_unsaved_locked(
                    "历史写入线程已退出，仍有未写批次",
                )
        return True

    # ── 入队与上限 ─────────────────────────────────────────────────────

    def enqueue(self, batch: HistoryBatch) -> bool:
        """非阻塞入队。队列/记录数溢出时丢最旧批次并累计 ``lost_*``。"""
        count = batch.record_count()
        with self._cond:
            if not self.is_running:
                return False
            if count == 0 and not batch.seeds:
                return True
            if count > self._max_pending_records:
                # 单批本身超过硬界：整批拒绝入队并显式记丢失；保留最小解释上下文。
                self._stats["lost_records"] += count
                self._update_range_locked("lost", batch.time_bounds())
                self._remember_batch_context_locked(batch)
                self._cond.notify_all()
                return True
            while self._queue and (
                len(self._queue) >= self._max_batches
                or self._pending_records + count > self._max_pending_records
            ):
                dropped = self._queue.popleft()
                dropped_count = dropped.record_count()
                self._pending_records = max(0, self._pending_records - dropped_count)
                self._stats["lost_records"] += dropped_count
                self._update_range_locked("lost", dropped.time_bounds())
                self._remember_batch_context_locked(dropped)
                if self._pending_records == 0 and self._in_flight == 0:
                    self._pending_since_utc = None
            self._queue.append(batch)
            self._pending_records += count
            if self._pending_since_utc is None:
                self._pending_since_utc = utc_to_iso(self._wall_clock())
            self._cond.notify_all()
            return True

    def _update_range_locked(self, prefix: str, bounds: tuple[float, float] | None) -> None:
        if bounds is None:
            return
        lo, hi = utc_to_iso(bounds[0]), utc_to_iso(bounds[1])
        if lo is None or hi is None:
            return
        current_from = self._stats[f"{prefix}_from_utc"]
        current_to = self._stats[f"{prefix}_to_utc"]
        if current_from is None or lo < current_from:
            self._stats[f"{prefix}_from_utc"] = lo
        if current_to is None or hi > current_to:
            self._stats[f"{prefix}_to_utc"] = hi

    def _drop_queued_as_unsaved_locked(self, reason: str) -> None:
        while self._queue:
            batch = self._queue.popleft()
            count = batch.record_count()
            self._pending_records = max(0, self._pending_records - count)
            self._update_range_locked("unsaved", batch.time_bounds())
            self._stats["last_error"] = reason
        if self._pending_records == 0 and self._in_flight == 0:
            self._pending_since_utc = None

    # ── 失败/溢出后的解释上下文恢复 ─────────────────────────────────────

    @staticmethod
    def _capture_batch_context(batch: HistoryBatch) -> dict[str, _RecoveryContext]:
        """从批次提取定义/反馈/设备上下文（不含统计点与种子）。"""
        months: dict[str, _RecoveryContext] = {}

        def bucket(month: str) -> _RecoveryContext:
            ctx = months.get(month)
            if ctx is None:
                ctx = _RecoveryContext()
                months[month] = ctx
            return ctx

        for row in batch.definitions:
            try:
                month = month_key(row[8])
            except (TypeError, ValueError):
                continue
            ctx = bucket(month)
            _put_bounded(
                ctx.definitions, _definition_context_key(row), row,
                _MAX_RECOVERY_DEFINITIONS,
            )
        for row in batch.feedback_states:
            try:
                month = month_key(row[7])
            except (TypeError, ValueError):
                continue
            ctx = bucket(month)
            _put_bounded(
                ctx.feedback_states, _feedback_context_key(row), row,
                _MAX_RECOVERY_FEEDBACK,
            )
        for row in batch.feedback_closes:
            try:
                month, worker_id, session_id, valid_from_utc, valid_to_utc = row
            except (TypeError, ValueError):
                continue
            close = (worker_id, session_id, valid_from_utc, valid_to_utc)
            ctx = bucket(str(month))
            key = _feedback_close_context_key(close)
            previous = ctx.feedback_closes.get(key)
            if previous is not None and previous[3] is not None and (
                valid_to_utc is None or previous[3] >= valid_to_utc
            ):
                continue
            _put_bounded(
                ctx.feedback_closes, key, close, _MAX_RECOVERY_FEEDBACK,
            )
        for row in batch.device_events:
            try:
                month = month_key(row[0])
            except (TypeError, ValueError):
                continue
            ctx = bucket(month)
            _put_bounded(
                ctx.device_events, _device_context_key(row), row,
                _MAX_RECOVERY_DEVICE,
            )
        return months

    @staticmethod
    def _capture_rows_context(month: str, rows: TableRows) -> _RecoveryContext:
        ctx = _RecoveryContext()
        for row in rows.definitions:
            _put_bounded(
                ctx.definitions, _definition_context_key(row), row,
                _MAX_RECOVERY_DEFINITIONS,
            )
        for row in rows.feedback_states:
            _put_bounded(
                ctx.feedback_states, _feedback_context_key(row), row,
                _MAX_RECOVERY_FEEDBACK,
            )
        for row in rows.feedback_closes:
            _put_bounded(
                ctx.feedback_closes, _feedback_close_context_key(row), row,
                _MAX_RECOVERY_FEEDBACK,
            )
        for row in rows.device_events:
            _put_bounded(
                ctx.device_events, _device_context_key(row), row,
                _MAX_RECOVERY_DEVICE,
            )
        return ctx

    def _remember_month_context_locked(
        self, month: str, ctx: _RecoveryContext,
    ) -> None:
        if ctx.is_empty():
            return
        target = self._recovery.get(month)
        if target is None:
            target = _RecoveryContext()
            self._recovery[month] = target
            while len(self._recovery) > _MAX_RECOVERY_MONTHS:
                self._recovery.pop(next(iter(self._recovery)))
        for row in ctx.definitions.values():
            _put_bounded(
                target.definitions, _definition_context_key(row), row,
                _MAX_RECOVERY_DEFINITIONS,
            )
        for row in ctx.feedback_states.values():
            _put_bounded(
                target.feedback_states, _feedback_context_key(row), row,
                _MAX_RECOVERY_FEEDBACK,
            )
        for row in ctx.feedback_closes.values():
            key = _feedback_close_context_key(row)
            previous = target.feedback_closes.get(key)
            if previous is not None and previous[3] is not None and (
                row[3] is None or previous[3] >= row[3]
            ):
                continue
            _put_bounded(
                target.feedback_closes, key, row, _MAX_RECOVERY_FEEDBACK,
            )
        for row in ctx.device_events.values():
            _put_bounded(
                target.device_events, _device_context_key(row), row,
                _MAX_RECOVERY_DEVICE,
            )

    def _remember_batch_context_locked(self, batch: HistoryBatch) -> None:
        for month, ctx in self._capture_batch_context(batch).items():
            self._remember_month_context_locked(month, ctx)

    def _take_recovery(self) -> dict[str, _RecoveryContext]:
        with self._lock:
            recovery = self._recovery
            self._recovery = {}
        return recovery

    def _remember_month_context(self, month: str, ctx: _RecoveryContext) -> None:
        with self._lock:
            self._remember_month_context_locked(month, ctx)

    @staticmethod
    def _merge_recovery_into_rows(rows: TableRows, ctx: _RecoveryContext) -> None:
        def dedupe(rows_list: list[tuple], key_fn) -> list[tuple]:
            if not rows_list:
                return []
            result: list[tuple] = []
            seen: dict[tuple, int] = {}
            for row in rows_list:
                key = key_fn(row)
                position = seen.get(key)
                if position is None:
                    seen[key] = len(result)
                    result.append(row)
                else:
                    result[position] = row
            return result

        rows.definitions = dedupe(
            list(ctx.definitions.values()) + list(rows.definitions),
            _definition_context_key,
        )
        rows.feedback_states = dedupe(
            list(ctx.feedback_states.values()) + list(rows.feedback_states),
            _feedback_context_key,
        )
        rows.feedback_closes = dedupe(
            list(ctx.feedback_closes.values()) + list(rows.feedback_closes),
            _feedback_close_context_key,
        )
        rows.device_events = dedupe(
            list(ctx.device_events.values()) + list(rows.device_events),
            _device_context_key,
        )

    # ── 写线程 ─────────────────────────────────────────────────────────

    def _writer_loop(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._stop_requested:
                    self._cond.wait()
                if not self._queue:
                    if self._stop_requested:
                        break
                    continue
                batch = self._queue.popleft()
                self._in_flight = batch.record_count()
            try:
                self._write_batch(batch)
            except Exception as exc:  # pragma: no cover - 防御：写入路径不应抛
                with self._lock:
                    self._stats["last_error"] = f"history writer batch error: {exc}"
                    self._update_range_locked("unsaved", batch.time_bounds())
            finally:
                with self._cond:
                    self._in_flight = 0
                    self._pending_records = max(0, self._pending_records - batch.record_count())
                    if self._pending_records == 0:
                        self._pending_since_utc = None
                    self._cond.notify_all()
            with self._cond:
                stopping = self._stop_requested
                deadline = self._stop_deadline
                has_more = bool(self._queue)
            if stopping and (not has_more or (deadline is not None and self._mono() >= deadline)):
                with self._cond:
                    if self._queue:
                        self._drop_queued_as_unsaved_locked(
                            "历史写入在退出等待时限内未完成，剩余批次未保存",
                        )
                break

    def _write_batch(self, batch: HistoryBatch) -> None:
        months: dict[str, TableRows] = {}

        def bucket(month: str) -> TableRows:
            rows = months.get(month)
            if rows is None:
                rows = TableRows()
                months[month] = rows
            return rows

        for row in batch.definitions:
            bucket(month_key(row[8])).definitions.append(row)
        for row in batch.stats:
            bucket(month_key(row[4])).stats.append(row)
        for row in batch.gaps:
            bucket(month_key(row[2])).gaps.append(row)
        for row in batch.feedback_states:
            bucket(month_key(row[7])).feedback_states.append(row)
        for row in batch.feedback_closes:
            month, worker_id, session_id, valid_from_utc, valid_to_utc = row
            bucket(month).feedback_closes.append(
                (worker_id, session_id, valid_from_utc, valid_to_utc),
            )
        for row in batch.device_events:
            bucket(month_key(row[0])).device_events.append(row)
        for month, seed in batch.seeds.items():
            bucket(month).seed = seed

        recovery = self._take_recovery()
        for month, ctx in recovery.items():
            self._merge_recovery_into_rows(bucket(month), ctx)

        written: set[str] = set()
        try:
            for month in sorted(months):
                if self._write_month(
                    month, months[month],
                    session_ids=self._session_ids_for_month(
                        batch, months[month],
                    ),
                ):
                    written.add(month)
                else:
                    self._remember_month_context(
                        month, self._capture_rows_context(month, months[month]),
                    )
        except BaseException:
            for month, rows in months.items():
                if month not in written:
                    self._remember_month_context(
                        month, self._capture_rows_context(month, rows),
                    )
            raise

    @staticmethod
    def _session_ids_for_month(
        batch: HistoryBatch, rows: TableRows,
    ) -> set[str]:
        session_ids: set[str] = set()
        if batch.session_id:
            session_ids.add(str(batch.session_id))
        for row in rows.definitions:
            session_ids.add(str(row[0]))
        for row in rows.stats:
            session_ids.add(str(row[18]))
        for row in rows.feedback_states:
            if len(row) > 10:
                session_ids.add(str(row[10]))
        for row in rows.feedback_closes:
            session_ids.add(str(row[1]))
        if rows.seed is not None:
            for row in rows.seed.definitions:
                session_ids.add(str(row[0]))
            for row in rows.seed.feedback_states:
                if len(row) > 10:
                    session_ids.add(str(row[10]))
        session_ids.discard("")
        return session_ids

    def _write_month(
        self, month: str, rows: TableRows, *, session_ids: set[str] | None = None,
    ) -> bool:
        path = db_path(self.directory, month)
        attempts = self._retry_count
        last_error = ""
        for attempt in range(attempts):
            with self._lock:
                self._stats["last_attempt_utc"] = utc_to_iso(self._wall_clock())
            conn: sqlite3.Connection | None = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(
                    str(path), timeout=self._busy_timeout_s, isolation_level=None,
                )
                conn.execute(f"PRAGMA busy_timeout = {int(self._busy_timeout_s * 1000)}")
                conn.execute("PRAGMA journal_mode = WAL")
                conn.execute("PRAGMA synchronous = FULL")
                conn.executescript(DDL)
                columns = {
                    str(row[1])
                    for row in conn.execute("PRAGMA table_info(feedback_states)")
                }
                if "session_id" not in columns:
                    # 旧版月库保持可写：只追加可选会话列，既有历史行默认空会话。
                    conn.execute(
                        "ALTER TABLE feedback_states "
                        "ADD COLUMN session_id TEXT NOT NULL DEFAULT ''",
                    )
                conn.execute("BEGIN IMMEDIATE")
                now_iso = utc_to_iso(self._wall_clock()) or ""
                conn.execute(
                    "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO meta(key, value) VALUES('month', ?)", (month,),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO meta(key, value) VALUES('created_at_utc', ?)",
                    (now_iso,),
                )
                seeded_row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'seeded'",
                ).fetchone()
                seeded = bool(seeded_row and seeded_row[0] == "1")
                before = conn.total_changes
                if rows.seed is not None and not seeded:
                    _insert_seed(conn, rows.seed)
                    conn.execute(
                        "INSERT OR REPLACE INTO meta(key, value) VALUES('seeded', '1')",
                    )
                    seeded = True
                _insert_table_rows(conn, rows)
                written = conn.total_changes - before
                commit_iso = utc_to_iso(self._wall_clock()) or ""
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES('last_commit_utc', ?)",
                    (commit_iso,),
                )
                for session_id in sorted(session_ids or ()):
                    key = FEEDBACK_SESSION_COMMIT_PREFIX + session_id
                    previous = conn.execute(
                        "SELECT value FROM meta WHERE key = ?", (key,),
                    ).fetchone()
                    if previous is None or str(previous[0]) < commit_iso:
                        conn.execute(
                            "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                            (key, commit_iso),
                        )
                conn.execute("COMMIT")
                with self._lock:
                    self._stats["last_commit_utc"] = commit_iso
                    self._stats["last_error"] = ""
                    self._stats["consecutive_failures"] = 0
                    self._stats["records_written"] += written
                    self._stats["batches_written"] += 1
                    if seeded:
                        self._seeded_months.add(month)
                return True
            except (sqlite3.Error, OSError) as exc:
                last_error = f"写入 {month} 失败: {type(exc).__name__}: {exc}"
                if conn is not None:
                    try:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                    except sqlite3.Error:
                        pass
                with self._lock:
                    self._stats["last_error"] = last_error
                    self._stats["consecutive_failures"] += 1
                if attempt + 1 < attempts:
                    if self._retry_backoff_s:
                        time.sleep(self._retry_backoff_s)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except sqlite3.Error:
                        pass
        # 重试耗尽：丢弃该月数据并累计未保存范围。
        with self._lock:
            self._stats["last_error"] = last_error
            self._update_range_locked("unsaved", _rows_time_bounds(rows))
        return False

    # ── 状态 ───────────────────────────────────────────────────────────

    def seeded_months(self) -> set[str]:
        with self._lock:
            return set(self._seeded_months)

    def wait_idle(self, timeout: float = 5.0) -> bool:
        """等待队列与在途批次完成（测试/诊断用；不触发提交）。"""
        deadline = self._mono() + max(0.0, float(timeout))
        with self._cond:
            while self._queue or self._in_flight or self._pending_records:
                remaining = deadline - self._mono()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=remaining)
            return True

    def snapshot(self) -> dict[str, Any]:
        """线程安全的 JSON 安全状态快照。"""
        with self._lock:
            return {
                "running": self.is_running,
                "queue_batches": len(self._queue),
                "pending_records": int(self._pending_records),
                "pending_since_utc": self._pending_since_utc,
                "records_written": int(self._stats["records_written"]),
                "batches_written": int(self._stats["batches_written"]),
                "last_commit_utc": self._stats["last_commit_utc"],
                "last_attempt_utc": self._stats["last_attempt_utc"],
                "last_error": self._stats["last_error"],
                "consecutive_failures": int(self._stats["consecutive_failures"]),
                "unsaved_from_utc": self._stats["unsaved_from_utc"],
                "unsaved_to_utc": self._stats["unsaved_to_utc"],
                "lost_records": int(self._stats["lost_records"]),
                "lost_from_utc": self._stats["lost_from_utc"],
                "lost_to_utc": self._stats["lost_to_utc"],
            }

    status = snapshot
