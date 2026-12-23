"""历史库 schema 常量：版本、月库边界/命名、DDL、缺口位与列顺序。

只包含纯函数与常量，不导入记录器/EventBus/设备模块，供记录器、写入线程与
只读查询共享。月份一律按 UTC 自然月。
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

__all__ = [
    "SCHEMA_VERSION",
    "DDL",
    "GAP_QUEUE_DROP",
    "GAP_SEQUENCE_GAP",
    "GAP_ACQUISITION_INTERRUPT",
    "GAP_NO_SAMPLES",
    "GAP_UNKNOWN_DEFINITION",
    "GAP_CLOCK_JUMP",
    "GAP_KINDS",
    "GAP_KIND_FLAGS",
    "GAP_BIT_KINDS",
    "DEFINITION_EVENT_KINDS",
    "MONTH_FILE_RE",
    "DEFINITION_COLUMNS",
    "STATS_COLUMNS",
    "GAPS_COLUMNS",
    "FEEDBACK_STATES_COLUMNS",
    "FEEDBACK_SESSION_COMMIT_PREFIX",
    "DEVICE_EVENTS_COLUMNS",
    "month_key",
    "month_key_from_db_filename",
    "month_bounds",
    "month_bounds_for_utc",
    "month_start_utc",
    "next_month_start",
    "db_filename",
    "db_path",
    "parse_db_filename",
    "iter_months",
    "utc_to_iso",
    "iso_to_utc",
    "align_down",
    "next_boundary",
    "next_interval_end",
    "schema_version_value",
]

SCHEMA_VERSION = 1

# gap_flags 位：与契约固定对应。
GAP_QUEUE_DROP = 1
GAP_SEQUENCE_GAP = 2
GAP_ACQUISITION_INTERRUPT = 4
GAP_NO_SAMPLES = 8
GAP_UNKNOWN_DEFINITION = 16
GAP_CLOCK_JUMP = 32

GAP_KINDS: tuple[str, ...] = (
    "queue_drop",
    "sequence_gap",
    "acquisition_interrupt",
    "no_samples",
    "unknown_definition",
    "clock_jump",
)
GAP_KIND_FLAGS: dict[str, int] = {
    "queue_drop": GAP_QUEUE_DROP,
    "sequence_gap": GAP_SEQUENCE_GAP,
    "acquisition_interrupt": GAP_ACQUISITION_INTERRUPT,
    "no_samples": GAP_NO_SAMPLES,
    "unknown_definition": GAP_UNKNOWN_DEFINITION,
    "clock_jump": GAP_CLOCK_JUMP,
}
GAP_BIT_KINDS: dict[int, str] = {flag: kind for kind, flag in GAP_KIND_FLAGS.items()}

DEFINITION_EVENT_KINDS: tuple[str, ...] = ("defined", "removed")

MONTH_FILE_RE = re.compile(r"^history-(\d{4})(\d{2})\.db$")

# 行元组顺序（记录器 → 写入线程），与 DDL 列顺序一致。
DEFINITION_COLUMNS: tuple[str, ...] = (
    "session_id", "tag", "version", "revision", "event_kind", "name", "unit",
    "spec_json", "valid_from_utc", "observed_at_utc",
)
STATS_COLUMNS: tuple[str, ...] = (
    "tag", "tag_version", "revision", "segment_id", "interval_start_utc",
    "interval_end_utc", "mean", "std", "min_value", "min_at_utc", "max_value",
    "max_at_utc", "valid_count", "invalid_count", "gap_flags", "quality_json",
    "source", "device_generation", "session_id", "first_sample_utc",
    "last_sample_utc",
)
GAPS_COLUMNS: tuple[str, ...] = (
    "kind", "tag", "start_utc", "end_utc", "observed_at_utc", "segment_id",
    "details_json",
)
FEEDBACK_STATES_COLUMNS: tuple[str, ...] = (
    "worker_id", "measurement_key", "status", "preset_value", "stop_reason",
    "chain_type", "target_info", "valid_from_utc", "valid_to_utc",
    "observed_at_utc", "session_id",
)
# 月库 meta 键前缀：记录每个记录器会话在该月最近一次成功提交的观察边界。
FEEDBACK_SESSION_COMMIT_PREFIX = "session_last_commit_utc:"
DEVICE_EVENTS_COLUMNS: tuple[str, ...] = (
    "effective_from_utc", "observed_at_utc", "state", "source", "generation",
    "message", "incident_id", "requires_attention", "recovery_attempt",
)

DDL = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS definitions (
  session_id TEXT NOT NULL,
  tag TEXT NOT NULL,
  version INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  event_kind TEXT NOT NULL CHECK (event_kind IN ('defined','removed')),
  name TEXT NOT NULL,
  unit TEXT NOT NULL,
  spec_json TEXT,
  valid_from_utc REAL NOT NULL,
  observed_at_utc REAL NOT NULL,
  PRIMARY KEY (tag, revision, event_kind, session_id)
);
CREATE INDEX IF NOT EXISTS definitions_time ON definitions(session_id, tag, valid_from_utc);

CREATE TABLE IF NOT EXISTS stats (
  tag TEXT NOT NULL,
  tag_version INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  segment_id TEXT NOT NULL,
  interval_start_utc REAL NOT NULL,
  interval_end_utc REAL NOT NULL,
  mean REAL, std REAL,
  min_value REAL, min_at_utc REAL,
  max_value REAL, max_at_utc REAL,
  valid_count INTEGER NOT NULL,
  invalid_count INTEGER NOT NULL,
  gap_flags INTEGER NOT NULL DEFAULT 0,
  quality_json TEXT NOT NULL DEFAULT '{}',
  source TEXT NOT NULL,
  device_generation INTEGER NOT NULL,
  session_id TEXT NOT NULL,
  first_sample_utc REAL,
  last_sample_utc REAL,
  PRIMARY KEY (tag, tag_version, revision, segment_id, interval_start_utc)
);
CREATE INDEX IF NOT EXISTS stats_time ON stats(interval_start_utc);
CREATE INDEX IF NOT EXISTS stats_tag_range ON stats(tag, interval_start_utc, interval_end_utc);

CREATE TABLE IF NOT EXISTS gaps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK (kind IN ('queue_drop','sequence_gap','acquisition_interrupt','no_samples','unknown_definition','clock_jump')),
  tag TEXT,
  start_utc REAL NOT NULL,
  end_utc REAL,
  observed_at_utc REAL NOT NULL,
  segment_id TEXT,
  details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS gaps_time ON gaps(start_utc, end_utc);

CREATE TABLE IF NOT EXISTS feedback_states (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  worker_id TEXT NOT NULL,
  measurement_key TEXT NOT NULL,
  status TEXT NOT NULL,
  preset_value REAL,
  stop_reason TEXT NOT NULL DEFAULT '',
  chain_type TEXT NOT NULL DEFAULT 'none',
  target_info TEXT NOT NULL DEFAULT '',
  valid_from_utc REAL NOT NULL,
  valid_to_utc REAL,
  observed_at_utc REAL NOT NULL,
  session_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS feedback_time ON feedback_states(valid_from_utc, valid_to_utc);

CREATE TABLE IF NOT EXISTS device_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  effective_from_utc REAL NOT NULL,
  observed_at_utc REAL NOT NULL,
  state TEXT NOT NULL,
  source TEXT NOT NULL,
  generation INTEGER NOT NULL,
  message TEXT NOT NULL DEFAULT '',
  incident_id TEXT NOT NULL DEFAULT '',
  requires_attention INTEGER NOT NULL DEFAULT 0,
  recovery_attempt INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS device_events_time ON device_events(effective_from_utc);
"""


def schema_version_value() -> str:
    """``meta.schema_version`` 中保存的文本值。"""
    return str(SCHEMA_VERSION)


# ── 时间与月库命名 ──────────────────────────────────────────────────────


def _finite_number(ts: Any, name: str = "时间") -> float:
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        raise ValueError(f"{name}必须是有限数值")
    value = float(ts)
    if not math.isfinite(value):
        raise ValueError(f"{name}必须是有限数值")
    return value


def _utc_datetime(ts: float) -> datetime:
    # 用 epoch + timedelta 兼容 Windows 的负 epoch 与极端值。
    return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=ts)


def _validate_month(month: str) -> tuple[int, int]:
    if not isinstance(month, str):
        raise ValueError("month 必须是 YYYY-MM 字符串")
    match = re.fullmatch(r"(\d{4})-(\d{2})", month)
    if not match:
        raise ValueError(f"无效的月份 {month!r}，应为 YYYY-MM")
    year, number = int(match.group(1)), int(match.group(2))
    if not 1 <= number <= 12:
        raise ValueError(f"无效的月份 {month!r}")
    return year, number


def month_key(utc_seconds: float) -> str:
    """UTC epoch 秒 → ``YYYY-MM``。"""
    value = _finite_number(utc_seconds, "UTC 时间")
    dt = _utc_datetime(value)
    return f"{dt.year:04d}-{dt.month:02d}"


def month_bounds(month: str) -> tuple[float, float]:
    """``YYYY-MM`` → 该月 ``[start, end)`` 的 UTC epoch 秒。"""
    year, number = _validate_month(month)
    start = datetime(year, number, 1, tzinfo=timezone.utc)
    if number == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, number + 1, 1, tzinfo=timezone.utc)
    return start.timestamp(), end.timestamp()


def month_bounds_for_utc(utc_seconds: float) -> tuple[str, float, float]:
    """UTC epoch 秒 → ``(month, month_start, month_end)``。"""
    keys = month_key(utc_seconds)
    start, end = month_bounds(keys)
    return keys, start, end


def month_start_utc(utc_seconds: float) -> float:
    return month_bounds_for_utc(utc_seconds)[1]


def next_month_start(utc_seconds: float) -> float:
    """给定时刻所在月的下一个月月初（UTC epoch 秒）。"""
    return month_bounds_for_utc(utc_seconds)[2]


def db_filename(month: str) -> str:
    """``YYYY-MM`` → ``history-YYYYMM.db``。"""
    year, number = _validate_month(month)
    return f"history-{year:04d}{number:02d}.db"


def db_path(directory: str | Path, month: str) -> Path:
    return Path(directory) / db_filename(month)


def parse_db_filename(name: str) -> str | None:
    """``history-YYYYMM.db`` → ``YYYY-MM``；不匹配返回 None。"""
    if not isinstance(name, str):
        return None
    match = MONTH_FILE_RE.match(name)
    if not match:
        return None
    year, number = match.group(1), int(match.group(2))
    if not 1 <= number <= 12:
        return None
    return f"{year}-{number:02d}"


def month_key_from_db_filename(name: str) -> str | None:
    return parse_db_filename(name)


def iter_months(start_utc: float, end_utc: float) -> list[str]:
    """返回与 ``[start_utc, end_utc)`` 相交的 UTC 月键（升序）。"""
    start = _finite_number(start_utc, "起始时间")
    end = _finite_number(end_utc, "结束时间")
    if end <= start:
        return []
    first = month_key(start)
    # 结束时刻恰为月初时，该月不与区间相交。
    last_anchor = end - 1e-9
    last = month_key(last_anchor)
    months: list[str] = []
    year, number = _validate_month(first)
    last_year, last_number = _validate_month(last)
    while (year, number) <= (last_year, last_number):
        months.append(f"{year:04d}-{number:02d}")
        number += 1
        if number > 12:
            number = 1
            year += 1
    return months


def utc_to_iso(utc_seconds: Any) -> str | None:
    """UTC epoch 秒 → ISO 8601 UTC 字符串（毫秒精度、``Z`` 结尾）。"""
    if utc_seconds is None or isinstance(utc_seconds, bool):
        return None
    if not isinstance(utc_seconds, (int, float)):
        return None
    value = float(utc_seconds)
    if not math.isfinite(value):
        return None
    try:
        dt = _utc_datetime(value)
    except (OverflowError, OSError, ValueError):
        return None
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def iso_to_utc(value: str) -> float:
    """ISO 8601（``Z`` 或显式偏移，必须带时区）→ UTC epoch 秒。"""
    if not isinstance(value, str) or not value:
        raise ValueError("ISO 时间必须是非空字符串")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError("ISO 时间必须带时区")
    return dt.timestamp()


# ── 区间边界对齐 ────────────────────────────────────────────────────────

_ALIGN_EPS = 1e-9


def align_down(utc_seconds: float, interval_seconds: float) -> float:
    """向下对齐到 ``interval_seconds`` 的 UTC 网格。"""
    value = _finite_number(utc_seconds, "UTC 时间")
    interval = _finite_number(interval_seconds, "统计周期")
    if interval <= 0:
        raise ValueError("统计周期必须为正数")
    return math.floor((value + _ALIGN_EPS) / interval) * interval


def next_boundary(utc_seconds: float, interval_seconds: float) -> float:
    """严格大于给定时刻的下一个对齐边界（恰在边界上则加一个周期）。"""
    value = _finite_number(utc_seconds, "UTC 时间")
    interval = _finite_number(interval_seconds, "统计周期")
    if interval <= 0:
        raise ValueError("统计周期必须为正数")
    return (math.floor((value + _ALIGN_EPS) / interval) + 1) * interval


def next_interval_end(
    start_utc: float, interval_seconds: float, *,
    max_end_utc: float | None = None,
) -> float:
    """统计区间终点：下一对齐边界，但不超过下月月初（以及可选的切换终点）。

    跨月不拆统计行：区间在 UTC 月界处封口，使每行只属于一个自然月库。
    """
    end = min(next_boundary(start_utc, interval_seconds), next_month_start(start_utc))
    if max_end_utc is not None:
        end = min(end, max_end_utc)
    return end
