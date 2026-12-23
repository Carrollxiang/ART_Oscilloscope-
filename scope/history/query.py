"""只读历史查询：扫描月度 SQLite 库并返回回放 API 所需的 JSON 数据。

本模块只依赖标准库与 SQLite。它不导入 ``ScopeApplication``、设备、反馈、RPyC
或实时 Web 层，不创建记录器、线程或目录，也不写入历史目录。查看器进程因此可以
在实时服务未启动/已关闭时独立运行。

只读打开策略（保证不修改数据文件、不在历史目录创建 WAL/SHM）：

* 已正常关闭的 WAL 库（没有 ``-wal`` 边车）用 ``mode=ro&immutable=1`` 打开：
  SQLite 不会创建 ``-wal``/``-shm``，数据已在主库中；
* 正在写入的 WAL 库（``-wal`` 与 ``-shm`` 已存在）直接 ``mode=ro``：读取已提交
  的 WAL 内容，主库与 WAL 不被修改（共享内存索引 ``-shm`` 的读锁标记可能更新）；
* 缺少 ``-shm`` 的 WAL 库或带热回滚日志的库：把主库与边车文件复制到系统临时目录
  的私有快照后再读，原目录零写入；
* 所有连接设置 ``PRAGMA query_only=ON``，查询结束即关闭，不持有长事务。

数据语义以 ``doc/specs/HISTORY_SPEC.md`` 为准；纯函数（时间解析/输出、加权合并）
不依赖 SQLite，便于独立复核。
"""

from __future__ import annotations

import copy
import csv
import io
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

__all__ = [
    "DEFAULT_MAX_POINTS",
    "MAX_EXPORT_ROWS",
    "MAX_MAX_POINTS",
    "MAX_TAGS",
    "MIN_MAX_POINTS",
    "EXPORT_HEADER",
    "MAX_DEFINITION_EVENTS",
    "MAX_GAPS",
    "MAX_FEEDBACK_ROWS",
    "MAX_DEVICE_EVENTS",
    "MAX_SERIES_POINTS_PER_TAG",
    "MAX_SERIES_POINTS_TOTAL",
    "MAX_SERIES_GAP_OUTPUT",
    "HistoryQueryError",
    "HistoryReader",
    "aggregate_stat_rows",
    "format_utc",
    "parse_iso_utc",
    "parse_max_points",
    "parse_tags",
    "parse_time_range",
]

SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = frozenset({"1"})

DEFAULT_MAX_POINTS = 1200
MIN_MAX_POINTS = 50
MAX_MAX_POINTS = 5000
MAX_TAGS = 64
MAX_EXPORT_ROWS = 200_000
# 极端不可合并统计/辅助事件的有界输出硬上限；正常有效数据 30 天查询按
# max_points 合并后不受这些上限拒绝。
MAX_DEFINITION_EVENTS = 20_000
MAX_GAPS = 10_000
MAX_FEEDBACK_ROWS = 10_000
MAX_DEVICE_EVENTS = 5_000
MAX_SERIES_POINTS_PER_TAG = 5_000
MAX_SERIES_POINTS_TOTAL = 350_000
MAX_SERIES_GAP_OUTPUT = 20_000

MONTH_FILE_RE = re.compile(r"^history-(\d{4})(\d{2})\.db$")

# 连续区间判定容差（秒）；记录器写出的边界来自同一浮点值，容差只吸收序列化误差。
_CONTIGUOUS_EPS = 1e-6
_FEEDBACK_SESSION_COMMIT_PREFIX = "session_last_commit_utc:"

EXPORT_HEADER = (
    "tag,definition_version,revision,interval_start_utc,interval_end_utc,"
    "mean,std,min,min_at_utc,max,max_at_utc,valid_count,invalid_count,gap_flags,"
    "quality_json,segment_id,source,device_generation,session_id"
)

_REQUIRED_TABLES: dict[str, tuple[str, ...]] = {
    "meta": ("key", "value"),
    "definitions": (
        "tag", "version", "revision", "event_kind", "session_id", "name", "unit",
        "spec_json", "valid_from_utc", "observed_at_utc",
    ),
    "stats": (
        "tag", "tag_version", "revision", "segment_id", "interval_start_utc",
        "interval_end_utc", "mean", "std", "min_value", "min_at_utc",
        "max_value", "max_at_utc", "valid_count", "invalid_count", "gap_flags",
        "quality_json", "source", "device_generation", "session_id",
        "first_sample_utc", "last_sample_utc",
    ),
    "gaps": (
        "kind", "tag", "start_utc", "end_utc", "observed_at_utc", "segment_id",
        "details_json",
    ),
    "feedback_states": (
        "worker_id", "measurement_key", "status", "preset_value", "stop_reason",
        "chain_type", "target_info", "valid_from_utc", "valid_to_utc",
        "observed_at_utc",
    ),
    "device_events": (
        "effective_from_utc", "observed_at_utc", "state", "source", "generation",
        "message", "incident_id", "requires_attention", "recovery_attempt",
    ),
}

_STATS_COLUMNS = (
    "tag, tag_version, revision, segment_id, interval_start_utc, "
    "interval_end_utc, mean, std, min_value, min_at_utc, max_value, max_at_utc, "
    "valid_count, invalid_count, gap_flags, quality_json, source, "
    "device_generation, session_id, first_sample_utc, last_sample_utc"
)
_DEFINITION_COLUMNS = (
    "tag, version, revision, event_kind, session_id, name, unit, spec_json, "
    "valid_from_utc, observed_at_utc"
)
_GAP_COLUMNS = (
    "kind, tag, start_utc, end_utc, observed_at_utc, segment_id, details_json"
)
_FEEDBACK_COLUMNS = (
    "id, worker_id, measurement_key, status, preset_value, stop_reason, "
    "chain_type, target_info, valid_from_utc, valid_to_utc, observed_at_utc"
)
_DEVICE_COLUMNS = (
    "id, effective_from_utc, observed_at_utc, state, source, generation, "
    "message, incident_id, requires_attention, recovery_attempt"
)

_FEEDBACK_STATE_FIELDS = (
    "measurement_key", "status", "preset_value", "stop_reason", "chain_type",
    "target_info",
)
_DEVICE_STATE_FIELDS = (
    "state", "source", "generation", "message", "incident_id",
    "requires_attention", "recovery_attempt",
)


# ═════════════════════════════════════════════════════════════════════════
# 错误与时间/参数解析
# ═════════════════════════════════════════════════════════════════════════


class HistoryQueryError(Exception):
    """带稳定错误码与 HTTP 状态的历史读取/参数错误。

    错误码：
    * 参数（400）：missing_parameter / invalid_time / invalid_range /
      invalid_parameter / invalid_max_points / invalid_tags /
      unknown_parameter / duplicate_parameter
    * 资源：not_found（404）、method_not_allowed（405）、
      export_too_large（413）
    * 存储：history_busy（503）；history_corrupt / history_unavailable /
      history_schema_invalid / history_schema_unsupported（500）
    """

    def __init__(self, code: str, message: str, *, status_code: int = 500):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.status_code = int(status_code)


def _result_too_large(detail: str) -> HistoryQueryError:
    return HistoryQueryError(
        "result_too_large",
        f"{detail}；请缩小时间范围或减少测量项",
        status_code=413,
    )


def _snapshot_busy_error() -> HistoryQueryError:
    return HistoryQueryError(
        "history_busy",
        "历史库在读取期间发生变化，请稍后重试",
        status_code=503,
    )


def format_utc(epoch: float | int) -> str:
    """UTC epoch 秒 → ISO 8601 UTC 字符串（固定毫秒精度，以 ``Z`` 结尾）。"""
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
        raise ValueError("时间必须是有限数值")
    value = float(epoch)
    if not math.isfinite(value):
        raise ValueError("时间必须是有限数值")
    try:
        moment = datetime.fromtimestamp(value, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        raise ValueError("时间超出可表示范围") from None
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso_utc(value: str) -> float:
    """解析带时区的 ISO 8601 时间（``Z`` 或偏移）为 UTC epoch 秒。

    缺少时区、仅日期、格式错误或超出可表示范围时抛出 ``ValueError``。
    """
    if not isinstance(value, str):
        raise ValueError("时间必须是 ISO 8601 字符串")
    text = value.strip()
    if not text or len(text) > 64:
        raise ValueError("时间格式无效")
    normalized = text[:-1] + "+00:00" if text[-1] in ("Z", "z") else text
    try:
        moment = datetime.fromisoformat(normalized)
    except ValueError:
        raise ValueError("时间必须是带时区的 ISO 8601 字符串") from None
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("时间必须带时区（Z 或偏移）")
    try:
        epoch = moment.timestamp()
    except (OverflowError, OSError, ValueError):
        raise ValueError("时间超出可表示范围") from None
    if not math.isfinite(epoch):
        raise ValueError("时间超出可表示范围")
    return epoch


def parse_time_range(raw_from: str | None, raw_to: str | None) -> tuple[float, float]:
    """校验并解析 ``from``/``to``；错误统一抛 :class:`HistoryQueryError` (400)。"""
    if raw_from is None:
        raise HistoryQueryError("missing_parameter", "缺少查询参数 from", status_code=400)
    if raw_to is None:
        raise HistoryQueryError("missing_parameter", "缺少查询参数 to", status_code=400)
    try:
        start = parse_iso_utc(raw_from)
    except ValueError as exc:
        raise HistoryQueryError(
            "invalid_time", f"参数 from 无效（需要带时区的 ISO 8601）: {exc}", status_code=400,
        ) from None
    try:
        end = parse_iso_utc(raw_to)
    except ValueError as exc:
        raise HistoryQueryError(
            "invalid_time", f"参数 to 无效（需要带时区的 ISO 8601）: {exc}", status_code=400,
        ) from None
    if start >= end:
        raise HistoryQueryError("invalid_range", "from 必须早于 to", status_code=400)
    return start, end


def parse_tags(raw: str | None) -> list[str]:
    """解析逗号分隔的 ``tags``：去首尾空白、去重保序、最多 64 项。"""
    if raw is None or raw == "":
        return []
    if not isinstance(raw, str):
        raise HistoryQueryError("invalid_tags", "tags 必须是逗号分隔的字符串", status_code=400)
    tags: list[str] = []
    seen: set[str] = set()
    for token in raw.split(","):
        tag = token.strip()
        if not tag:
            raise HistoryQueryError("invalid_tags", "tags 不能包含空项", status_code=400)
        if tag in seen:
            continue
        seen.add(tag)
        tags.append(tag)
        if len(tags) > MAX_TAGS:
            raise HistoryQueryError(
                "invalid_tags", f"tags 最多 {MAX_TAGS} 项", status_code=400,
            )
    return tags


def parse_max_points(raw: str | None) -> int:
    """解析 ``max_points``：默认 1200，范围 50..5000（按每路预算）。"""
    if raw is None:
        return DEFAULT_MAX_POINTS
    text = raw.strip()
    if not text or not all("0" <= ch <= "9" for ch in text):
        raise HistoryQueryError(
            "invalid_max_points",
            f"max_points 必须是 {MIN_MAX_POINTS}..{MAX_MAX_POINTS} 的十进制整数",
            status_code=400,
        )
    value = int(text, 10)
    if not MIN_MAX_POINTS <= value <= MAX_MAX_POINTS:
        raise HistoryQueryError(
            "invalid_max_points",
            f"max_points 超出范围 {MIN_MAX_POINTS}..{MAX_MAX_POINTS}",
            status_code=400,
        )
    return value


# ═════════════════════════════════════════════════════════════════════════
# 纯函数：合并、质量、定义区间
# ═════════════════════════════════════════════════════════════════════════


def _is_number(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _finite_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _int_value(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _merge_quality(target: dict[str, Any], source: Mapping[str, Any]) -> None:
    """把 ``source`` 质量计数累加到 ``target``。

    ``invalid_reasons`` 按原因累加，``plateau_exceeded`` 等数值字段求和，布尔字段按
    逻辑或，嵌套映射递归处理；无法相加的值以最后一次出现的为准。
    """
    for key, value in source.items():
        if key == "invalid_reasons" and isinstance(value, Mapping):
            bucket = target.get("invalid_reasons")
            if not isinstance(bucket, dict):
                bucket = {}
                target["invalid_reasons"] = bucket
            for reason, count in value.items():
                name = str(reason)
                if _is_number(count):
                    previous = bucket.get(name, 0)
                    bucket[name] = (previous if _is_number(previous) else 0) + count
                else:
                    bucket[name] = count
            continue
        if key not in target:
            target[key] = copy.deepcopy(value) if isinstance(value, (dict, list)) else value
            continue
        current = target[key]
        if isinstance(value, Mapping):
            bucket = current if isinstance(current, dict) else {}
            target[key] = bucket
            _merge_quality(bucket, value)
        elif isinstance(value, bool) or isinstance(current, bool):
            if isinstance(current, bool) and isinstance(value, bool):
                target[key] = current or value
            else:
                target[key] = value
        elif _is_number(value):
            target[key] = (current if _is_number(current) else 0) + value
        else:
            target[key] = copy.deepcopy(value) if isinstance(value, (dict, list)) else value


def _min_extreme(rows: Sequence[Mapping[str, Any]]) -> tuple[float | None, float | None]:
    candidates = [
        r for r in rows
        if r.get("min") is not None and r.get("min_at") is not None
    ]
    if not candidates:
        return None, None
    chosen = min(candidates, key=lambda r: (float(r["min"]), float(r["min_at"])))
    return float(chosen["min"]), float(chosen["min_at"])


def _max_extreme(rows: Sequence[Mapping[str, Any]]) -> tuple[float | None, float | None]:
    candidates = [
        r for r in rows
        if r.get("max") is not None and r.get("max_at") is not None
    ]
    if not candidates:
        return None, None
    chosen = max(candidates, key=lambda r: (float(r["max"]), float(r["max_at"])))
    return float(chosen["max"]), float(chosen["max_at"])


def aggregate_stat_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """按有效样本数加权合并统计行（纯函数，独立参考可复算）。

    行使用查询层内部字段 ``start/end/mean/std/min/min_at/max/max_at/
    valid_count/invalid_count/gap_flags/quality``。公式::

        N = Σ nᵢ
        mean = Σ nᵢ·meanᵢ / N
        M2 = Σ (nᵢ·stdᵢ² + nᵢ·(meanᵢ − mean)²)
        std = sqrt(M2 / N)

    ``mean/std/min/max`` 无可用样本时为 ``None``；``min`` 并列取最早出现时间，
    ``max`` 并列取最晚出现时间；质量计数累加、``gap_flags`` 按位或。
    """
    items = list(rows)
    if not items:
        raise ValueError("aggregate_stat_rows 至少需要一行")
    usable = [
        r for r in items
        if _int_value(r.get("valid_count")) > 0
        and _finite_or_none(r.get("mean")) is not None
        and _finite_or_none(r.get("std")) is not None
    ]
    sample_total = sum(_int_value(r.get("valid_count")) for r in usable)
    mean: float | None = None
    std: float | None = None
    if sample_total > 0:
        mean = math.fsum(
            _int_value(r["valid_count"]) * float(r["mean"]) for r in usable
        ) / sample_total
        m2 = math.fsum(
            _int_value(r["valid_count"]) * (float(r["std"]) ** 2)
            + _int_value(r["valid_count"]) * ((float(r["mean"]) - mean) ** 2)
            for r in usable
        )
        std = math.sqrt(max(m2 / sample_total, 0.0))
    min_value, min_at = _min_extreme(items)
    max_value, max_at = _max_extreme(items)
    quality: dict[str, Any] = {}
    for index, row in enumerate(items):
        source = row.get("quality")
        if isinstance(source, Mapping):
            if index == 0:
                quality = copy.deepcopy(dict(source))
            else:
                _merge_quality(quality, source)
    gap_flags = 0
    for row in items:
        gap_flags |= _int_value(row.get("gap_flags"))
    first = items[0]
    return {
        "start": min(float(r["start"]) for r in items),
        "end": max(float(r["end"]) for r in items),
        "mean": mean,
        "std": std,
        "min": min_value,
        "min_at": min_at,
        "max": max_value,
        "max_at": max_at,
        "valid_count": sum(_int_value(r.get("valid_count")) for r in items),
        "invalid_count": sum(_int_value(r.get("invalid_count")) for r in items),
        "gap_flags": gap_flags,
        "quality": quality,
        "merged_count": sum(max(1, _int_value(r.get("merged_count"), 1)) for r in items),
        "tag_version": _int_value(first.get("tag_version")),
        "revision": _int_value(first.get("revision")),
        "segment_id": str(first.get("segment_id", "")),
        "session_id": str(first.get("session_id", "")),
    }


def _is_complete_valid(row: Mapping[str, Any]) -> bool:
    """是否为可参与显示合并的“完整有效区间”。"""
    if _int_value(row.get("gap_flags")) != 0:
        return False
    if _int_value(row.get("valid_count")) <= 0:
        return False
    for key in ("mean", "std", "min", "min_at", "max", "max_at"):
        if row.get(key) is None:
            return False
    return True


def _merge_key(row: Mapping[str, Any]) -> tuple[str, int, str]:
    return (
        str(row.get("session_id", "")),
        _int_value(row.get("tag_version")),
        str(row.get("segment_id", "")),
    )


def _is_contiguous(previous: Mapping[str, Any], current: Mapping[str, Any]) -> bool:
    return abs(float(current["start"]) - float(previous["end"])) <= _CONTIGUOUS_EPS


def _build_merge_runs(
    rows: Sequence[Mapping[str, Any]],
) -> list[tuple[bool, list[Mapping[str, Any]]]]:
    """把按时间排序的行切成最大连续可合并段；不可合并行各自成段。"""
    runs: list[tuple[bool, list[Mapping[str, Any]]]] = []
    index = 0
    count = len(rows)
    while index < count:
        row = rows[index]
        if not _is_complete_valid(row):
            runs.append((False, [row]))
            index += 1
            continue
        end = index + 1
        while (
            end < count
            and _is_complete_valid(rows[end])
            and _merge_key(rows[end]) == _merge_key(rows[end - 1])
            and _is_contiguous(rows[end - 1], rows[end])
        ):
            end += 1
        runs.append((True, list(rows[index:end])))
        index = end
    return runs


def _reduce_points(
    rows: Sequence[Mapping[str, Any]], max_points: int,
) -> list[dict[str, Any]]:
    """按每路预算合并统计点：只在同一 (session_id, tag_version, segment_id) 的
    连续完整有效区间内合并，不跨定义/会话/分段/缺口/无效/断流。

    预算分配：不可合并行原样保留；其余预算按各可合并段的长度比例分配（每段至少
    保留 1 点），段内按连续行等分。无法合并的行本身超过预算时如实返回（不违反
    “不得跨段合并”），其余情况输出点数不超过 ``max_points``。
    """
    items = [dict(r) for r in rows]
    for item in items:
        item["merged_count"] = 1
    if len(items) <= max_points:
        return items
    runs = _build_merge_runs(items)
    mergeable = [(position, run) for position, (flag, run) in enumerate(runs) if flag]
    fixed = sum(len(run) for flag, run in runs if not flag)
    run_count = len(mergeable)
    total_mergeable = sum(len(run) for _, run in mergeable)
    budget = max_points - fixed
    quotas: list[int] = []
    if run_count:
        if budget <= run_count:
            quotas = [1] * run_count
        else:
            extra = budget - run_count
            remainders: list[tuple[float, int, int]] = []
            for position, (_, run) in enumerate(mergeable):
                share = extra * len(run) / total_mergeable if total_mergeable else 0.0
                base = int(math.floor(share))
                quotas.append(1 + base)
                remainders.append((share - base, len(run), position))
            left = budget - sum(quotas)
            for _, _, position in sorted(
                remainders, key=lambda entry: (-entry[0], -entry[1], entry[2]),
            ):
                if left <= 0:
                    break
                _, run = mergeable[position]
                if quotas[position] < len(run):
                    quotas[position] += 1
                    left -= 1
    outputs: list[dict[str, Any]] = []
    merge_index = 0
    for flag, run in runs:
        if not flag:
            outputs.extend(run)
            continue
        quota = quotas[merge_index]
        merge_index += 1
        length = len(run)
        for part in range(quota):
            low = (part * length) // quota
            high = ((part + 1) * length) // quota
            group = run[low:high]
            if not group:  # pragma: no cover - quota <= length 保证非空
                continue
            if len(group) == 1:
                outputs.append(dict(group[0], merged_count=1))
            else:
                outputs.append(aggregate_stat_rows(group))
    return outputs


class _StatAggregator:
    """流式统计聚合：与 ``aggregate_stat_rows`` 同一加权/极值/质量语义，内存 O(1)。"""

    __slots__ = (
        "count", "incomplete_count", "start", "end",
        "valid_count", "invalid_count", "gap_flags", "quality",
        "usable_n", "mean", "m2", "min", "min_at", "max", "max_at",
        "merged_count", "tag_version", "revision", "segment_id", "session_id",
    )

    def __init__(self) -> None:
        self.count = 0
        self.incomplete_count = 0
        self.start: float | None = None
        self.end: float | None = None
        self.valid_count = 0
        self.invalid_count = 0
        self.gap_flags = 0
        self.quality: dict[str, Any] = {}
        self.usable_n = 0
        self.mean = 0.0
        self.m2 = 0.0
        self.min: float | None = None
        self.min_at: float | None = None
        self.max: float | None = None
        self.max_at: float | None = None
        self.merged_count = 0
        self.tag_version = 0
        self.revision = 0
        self.segment_id = ""
        self.session_id = ""

    def add(self, row: Mapping[str, Any]) -> None:
        row_start = float(row["start"])
        row_end = float(row["end"])
        if self.count == 0:
            self.start = row_start
            self.end = row_end
            self.tag_version = _int_value(row.get("tag_version"))
            self.revision = _int_value(row.get("revision"))
            self.segment_id = str(row.get("segment_id", ""))
            self.session_id = str(row.get("session_id", ""))
            source = row.get("quality")
            self.quality = copy.deepcopy(dict(source)) if isinstance(source, Mapping) else {}
        else:
            self.start = min(self.start, row_start)
            self.end = max(self.end, row_end)
            source = row.get("quality")
            if isinstance(source, Mapping):
                _merge_quality(self.quality, source)
        self.count += 1
        gap_flags = _int_value(row.get("gap_flags"))
        if gap_flags != 0:
            self.incomplete_count += 1
        self.gap_flags |= gap_flags
        self.valid_count += _int_value(row.get("valid_count"))
        self.invalid_count += _int_value(row.get("invalid_count"))
        self.merged_count += max(1, _int_value(row.get("merged_count"), 1))

        if row.get("min") is not None and row.get("min_at") is not None:
            value, at = float(row["min"]), float(row["min_at"])
            if self.min is None or (value, at) < (self.min, self.min_at):
                self.min, self.min_at = value, at
        if row.get("max") is not None and row.get("max_at") is not None:
            value, at = float(row["max"]), float(row["max_at"])
            if self.max is None or (value, at) > (self.max, self.max_at):
                self.max, self.max_at = value, at

        valid_n = _int_value(row.get("valid_count"))
        row_mean = _finite_or_none(row.get("mean"))
        row_std = _finite_or_none(row.get("std"))
        if valid_n > 0 and row_mean is not None and row_std is not None:
            row_m2 = valid_n * (row_std ** 2)
            if self.usable_n == 0:
                self.usable_n = valid_n
                self.mean = row_mean
                self.m2 = row_m2
            else:
                old_n = self.usable_n
                new_n = old_n + valid_n
                delta = row_mean - self.mean
                self.mean += delta * valid_n / new_n
                self.m2 += row_m2 + delta * delta * old_n * valid_n / new_n
                self.usable_n = new_n

    def to_row(self, *, include_merged_count: bool = True) -> dict[str, Any]:
        if self.usable_n > 0:
            mean: float | None = self.mean
            variance = self.m2 / self.usable_n
            std: float | None = math.sqrt(max(variance, 0.0))
        else:
            mean = std = None
        result: dict[str, Any] = {
            "start": self.start,
            "end": self.end,
            "mean": mean,
            "std": std,
            "min": self.min,
            "min_at": self.min_at,
            "max": self.max,
            "max_at": self.max_at,
            "valid_count": self.valid_count,
            "invalid_count": self.invalid_count,
            "gap_flags": self.gap_flags,
            "quality": copy.deepcopy(self.quality),
            "tag_version": self.tag_version,
            "revision": self.revision,
            "segment_id": self.segment_id,
            "session_id": self.session_id,
        }
        if include_merged_count:
            result["merged_count"] = self.merged_count
        return result


def _allocate_run_quotas(
    run_lengths: Sequence[int], fixed_count: int, max_points: int,
) -> list[int]:
    run_count = len(run_lengths)
    if not run_count:
        return []
    budget = max_points - fixed_count
    if budget <= run_count:
        return [1] * run_count
    total_mergeable = sum(run_lengths)
    extra = budget - run_count
    quotas: list[int] = []
    remainders: list[tuple[float, int, int]] = []
    for position, length in enumerate(run_lengths):
        share = extra * length / total_mergeable if total_mergeable else 0.0
        base = int(math.floor(share))
        quotas.append(1 + base)
        remainders.append((share - base, length, position))
    left = budget - sum(quotas)
    for _, _, position in sorted(
        remainders, key=lambda entry: (-entry[0], -entry[1], entry[2]),
    ):
        if left <= 0:
            break
        if quotas[position] < run_lengths[position]:
            quotas[position] += 1
            left -= 1
    return quotas


def _reduce_streaming_points(
    make_iterator,
    max_points: int,
    *,
    max_retained_points: int | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """流式两遍归并，内存只保留当前合并组与计数元数据。"""
    if max_retained_points is None:
        max_retained_points = MAX_SERIES_POINTS_PER_TAG
    small_rows: list[dict[str, Any]] = []
    keep_small = True
    total = 0
    fixed_count = 0
    merge_run_count = 0
    merge_lengths: list[int] = []
    prev: dict[str, Any] | None = None
    prev_complete = False
    current_merge_len = 0
    current_is_merge = False
    for row in make_iterator():
        total += 1
        if keep_small:
            if total <= max_points:
                small_rows.append(row)
            else:
                keep_small = False
                small_rows.clear()
        complete = _is_complete_valid(row)
        if complete:
            if (
                current_is_merge
                and prev is not None
                and prev_complete
                and _merge_key(prev) == _merge_key(row)
                and _is_contiguous(prev, row)
            ):
                current_merge_len += 1
            else:
                if current_is_merge:
                    merge_lengths.append(current_merge_len)
                current_is_merge = True
                current_merge_len = 1
                merge_run_count += 1
                if fixed_count + merge_run_count > max_retained_points:
                    raise _result_too_large(
                        "选区内不可合并的缺口/无效/分段统计点过多"
                        f"（单路上限 {max_retained_points} 点）",
                    )
            prev = row
            prev_complete = True
        else:
            if current_is_merge:
                merge_lengths.append(current_merge_len)
                current_is_merge = False
                current_merge_len = 0
            fixed_count += 1
            if fixed_count + merge_run_count > max_retained_points:
                raise _result_too_large(
                    "选区内不可合并的缺口/无效/分段统计点过多"
                    f"（单路上限 {max_retained_points} 点）",
                )
            prev = row
            prev_complete = False
    if current_is_merge:
        merge_lengths.append(current_merge_len)
    if total == 0:
        return [], False
    if total <= max_points:
        return _reduce_points(small_rows, max_points), True

    quotas = _allocate_run_quotas(merge_lengths, fixed_count, max_points)
    outputs: list[dict[str, Any]] = []
    merge_index = 0
    run_length = 0
    run_quota = 1
    run_pos = 0
    run_part = 0
    run_high = 0
    aggregator: _StatAggregator | None = None
    prev = None
    prev_complete = False
    for row in make_iterator():
        if not _is_complete_valid(row):
            outputs.append(dict(row, merged_count=1))
            prev = row
            prev_complete = False
            continue
        continues = (
            prev is not None
            and prev_complete
            and _merge_key(prev) == _merge_key(row)
            and _is_contiguous(prev, row)
        )
        if not continues:
            if merge_index >= len(merge_lengths):
                raise _snapshot_busy_error()
            run_length = merge_lengths[merge_index]
            run_quota = quotas[merge_index]
            merge_index += 1
            run_pos = 0
            run_part = 0
            run_high = max(1, run_length // run_quota)
            aggregator = _StatAggregator()
        if aggregator is None:
            raise _snapshot_busy_error()
        aggregator.add(row)
        run_pos += 1
        if run_pos >= run_high:
            outputs.append(aggregator.to_row())
            run_part += 1
            if run_part < run_quota:
                run_high = ((run_part + 1) * run_length) // run_quota
                aggregator = _StatAggregator()
            else:
                aggregator = None
        prev = row
        prev_complete = True
    return outputs, True


# ── 定义事件 → 有效区间 ────────────────────────────────────────────────


def _derive_definition_intervals(
    events: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """按 ``(session_id, tag)`` 的事件时间推导定义的 ``[valid_from, valid_to)``。

    ``defined`` 开始一个新版本并关闭同一会话/同一 tag 的旧版本；``removed`` 关闭
    当前版本。同一时刻先处理 removed、再按 revision/version 处理 defined。
    未被关闭的最后一个版本 ``valid_to`` 为 ``None``。
    """
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for event in events:
        key = (str(event["session_id"]), str(event["tag"]))
        groups.setdefault(key, []).append(event)
    intervals: list[dict[str, Any]] = []
    for (session_id, tag), group in groups.items():
        ordered = sorted(
            group,
            key=lambda event: (
                float(event["valid_from"]),
                0 if event["event_kind"] == "removed" else 1,
                _int_value(event["revision"]),
                _int_value(event["version"]),
            ),
        )
        current: dict[str, Any] | None = None
        for event in ordered:
            valid_from = float(event["valid_from"])
            if event["event_kind"] == "removed":
                if current is not None:
                    if valid_from > current["valid_from"]:
                        current["valid_to"] = valid_from
                        intervals.append(current)
                    current = None
                continue
            if current is not None:
                if valid_from > current["valid_from"]:
                    current["valid_to"] = valid_from
                    intervals.append(current)
                current = None
            current = {
                "session_id": session_id,
                "tag": tag,
                "version": _int_value(event["version"]),
                "revision": _int_value(event["revision"]),
                "name": str(event["name"]),
                "unit": str(event["unit"]),
                "spec_json": event["spec_json"],
                "valid_from": valid_from,
                "valid_to": None,
                "observed_at": float(event["observed_at"]),
            }
        if current is not None:
            intervals.append(current)
    return intervals


def _definitions_for(
    intervals: Sequence[Mapping[str, Any]],
    tag: str,
    from_utc: float,
    to_utc: float,
) -> list[Mapping[str, Any]]:
    selected = [
        interval for interval in intervals
        if interval["tag"] == tag
        and float(interval["valid_from"]) < to_utc
        and (interval["valid_to"] is None or float(interval["valid_to"]) > from_utc)
    ]
    selected.sort(
        key=lambda interval: (
            float(interval["valid_from"]),
            str(interval["session_id"]),
            _int_value(interval["version"]),
            _int_value(interval["revision"]),
            float(interval["observed_at"]),
        ),
    )
    return selected


def _pick_item_definition(
    intervals: Sequence[Mapping[str, Any]],
    tag: str,
    from_utc: float,
    to_utc: float,
) -> Mapping[str, Any] | None:
    """为条目元数据挑选“当前/最新定义”：优先覆盖范围的版本，其次历史最新。"""
    candidates = [
        interval for interval in intervals
        if interval["tag"] == tag
        and float(interval["valid_from"]) < to_utc
        and (interval["valid_to"] is None or float(interval["valid_to"]) > from_utc)
    ]
    if not candidates:
        candidates = [
            interval for interval in intervals
            if interval["tag"] == tag and float(interval["valid_from"]) < to_utc
        ]
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda interval: (
            float(interval["valid_from"]),
            float(interval["observed_at"]),
            _int_value(interval["revision"]),
            _int_value(interval["version"]),
            str(interval["session_id"]),
        ),
    )


def _decode_spec(spec_json: Any, tag: str) -> dict[str, Any]:
    if spec_json is None or spec_json == "":
        return {}
    try:
        parsed = json.loads(spec_json)
    except (TypeError, ValueError) as exc:
        raise HistoryQueryError(
            "history_corrupt", f"定义 spec_json 不是有效 JSON（tag={tag!r}）: {exc}",
        ) from None
    if not isinstance(parsed, dict):
        raise HistoryQueryError(
            "history_corrupt", f"定义 spec_json 必须是 JSON 对象（tag={tag!r}）",
        )
    return parsed


def _spec_text(spec: Mapping[str, Any], key: str) -> str:
    value = spec.get(key, "")
    return value if isinstance(value, str) else ""


def _spec_int(spec: Mapping[str, Any], key: str) -> int:
    value = spec.get(key, 0)
    return value if type(value) is int else 0


def _spec_float(spec: Mapping[str, Any], key: str, default: float = 0.0) -> float:
    value = spec.get(key, default)
    number = _finite_or_none(value)
    return number if number is not None else default


def _spec_bool(spec: Mapping[str, Any], key: str) -> bool:
    value = spec.get(key, False)
    return value if isinstance(value, bool) else False


def _definition_dto(interval: Mapping[str, Any]) -> dict[str, Any]:
    spec = _decode_spec(interval["spec_json"], str(interval["tag"]))
    return {
        "tag": interval["tag"],
        "version": _int_value(interval["version"]),
        "revision": _int_value(interval["revision"]),
        "session_id": interval["session_id"],
        "name": interval["name"],
        "unit": interval["unit"],
        "feature": _spec_text(spec, "feature"),
        "channel": _spec_int(spec, "channel"),
        "start_ms": _spec_float(spec, "start_ms", 0.0),
        "end_ms": _spec_float(spec, "end_ms", 0.0),
        "semantic": _spec_text(spec, "semantic"),
        "numerator_tag": _spec_text(spec, "numerator_tag"),
        "denominator_tag": _spec_text(spec, "denominator_tag"),
        "plateau_check": _spec_bool(spec, "plateau_check"),
        "plateau_abs_v": _spec_float(spec, "plateau_abs_v", 0.01),
        "plateau_rel": _spec_float(spec, "plateau_rel", 0.05),
        "valid_from_utc": format_utc(float(interval["valid_from"])),
        "valid_to_utc": (
            None if interval["valid_to"] is None
            else format_utc(float(interval["valid_to"]))
        ),
        "observed_at_utc": format_utc(float(interval["observed_at"])),
    }


def _item_metadata(
    intervals: Sequence[Mapping[str, Any]],
    tag: str,
    from_utc: float,
    to_utc: float,
) -> tuple[str, str, str]:
    chosen = _pick_item_definition(intervals, tag, from_utc, to_utc)
    if chosen is None:
        return tag, "", ""
    spec = _decode_spec(chosen["spec_json"], tag)
    return str(chosen["name"]), str(chosen["unit"]), _spec_text(spec, "feature")


# ═════════════════════════════════════════════════════════════════════════
# Reader
# ═════════════════════════════════════════════════════════════════════════


@dataclass
class _Month:
    month: str
    path: Path
    size_bytes: int
    meta: dict[str, str]
    conn: sqlite3.Connection
    tempdir: str | None = None
    fingerprint: tuple | None = None


def _file_sig(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return (int(stat.st_size), int(stat.st_mtime_ns))


def _file_fingerprint(path: Path) -> tuple:
    return (
        _file_sig(path),
        _file_sig(path.with_name(path.name + "-wal")),
        _file_sig(path.with_name(path.name + "-shm")),
        _file_sig(path.with_name(path.name + "-journal")),
    )


def _row_get(row: sqlite3.Row | Mapping[str, Any], key: str) -> Any:
    return row[key]


def _month_bounds_utc(month: str) -> tuple[float, float]:
    match = MONTH_FILE_RE.match(f"history-{month.replace('-', '')}.db")
    if match is None:
        raise ValueError(f"无效月份 {month!r}")
    year, number = int(match.group(1)), int(match.group(2))
    start = datetime(year, number, 1, tzinfo=timezone.utc)
    if number == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, number + 1, 1, tzinfo=timezone.utc)
    return start.timestamp(), end.timestamp()


class HistoryReader:
    """只读历史目录读取器；每个查询独立打开连接并在结束时关闭。"""

    def __init__(
        self,
        directory: str | os.PathLike[str],
        *,
        max_export_rows: int = MAX_EXPORT_ROWS,
    ):
        if not isinstance(directory, (str, os.PathLike)):
            raise TypeError("directory 必须是路径字符串或 PathLike")
        raw = os.fspath(directory)
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("directory 不能为空")
        if isinstance(max_export_rows, bool) or not isinstance(max_export_rows, int):
            raise TypeError("max_export_rows 必须是正整数")
        if max_export_rows <= 0:
            raise ValueError("max_export_rows 必须是正整数")
        self.max_export_rows = max_export_rows
        # 只做路径规范化，不创建目录/文件；目录不存在时按空历史处理。
        self.directory = Path(os.path.abspath(os.path.expanduser(raw)))

    # ── 目录扫描与只读打开 ─────────────────────────────────────────────

    def _scan_months(self) -> list[tuple[str, Path, int]]:
        directory = self.directory
        try:
            if not directory.exists():
                return []
            if not directory.is_dir():
                raise HistoryQueryError(
                    "history_unavailable", f"历史路径不是目录: {directory}",
                )
            with os.scandir(directory) as iterator:
                entries = list(iterator)
        except HistoryQueryError:
            raise
        except OSError as exc:
            raise HistoryQueryError(
                "history_unavailable", f"无法读取历史目录 {directory}: {exc}",
            ) from exc
        found: list[tuple[str, Path, int]] = []
        for entry in entries:
            match = MONTH_FILE_RE.match(entry.name)
            if match is None:
                continue
            year, month_number = int(match.group(1)), int(match.group(2))
            if not 1 <= month_number <= 12:
                continue
            try:
                if not entry.is_file():
                    continue
                size = int(entry.stat().st_size)
            except OSError as exc:
                raise HistoryQueryError(
                    "history_unavailable", f"无法读取历史库 {entry.name}: {exc}",
                ) from exc
            found.append((f"{year:04d}-{month_number:02d}", Path(entry.path), size))
        found.sort(key=lambda item: item[0])
        return found

    @staticmethod
    def _sqlite_header_mode(path: Path) -> str:
        try:
            with open(path, "rb") as handle:
                header = handle.read(100)
        except OSError:
            return "unknown"
        if len(header) >= 20 and header[:16] == b"SQLite format 3\x00":
            if header[18] == 2 or header[19] == 2:
                return "wal"
            return "rollback"
        return "unknown"

    @staticmethod
    def _connect(
        path: Path, *, read_only: bool, immutable: bool = False,
    ) -> sqlite3.Connection:
        if read_only:
            uri = path.as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
            conn = sqlite3.connect(
                uri, uri=True, timeout=2.0, isolation_level=None,
            )
        else:
            conn = sqlite3.connect(str(path), timeout=2.0, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
        except BaseException:
            conn.close()
            raise
        return conn

    @staticmethod
    def _snapshot_copy(path: Path) -> tuple[str, Path]:
        """把库及边车文件复制到私有临时目录；原目录零写入。"""
        tempdir = tempfile.mkdtemp(prefix="scope-history-ro-")
        try:
            target = Path(tempdir) / "snapshot.db"
            shutil.copyfile(path, target)
            for suffix in ("-wal", "-journal"):
                source = path.with_name(path.name + suffix)
                if source.is_file():
                    shutil.copyfile(source, target.with_name(target.name + suffix))
            return tempdir, target
        except BaseException:
            shutil.rmtree(tempdir, ignore_errors=True)
            raise

    def _open_month(self, month: str, path: Path, size: int) -> _Month:
        wal = path.with_name(path.name + "-wal")
        shm = path.with_name(path.name + "-shm")
        journal = path.with_name(path.name + "-journal")
        tempdir: str | None = None
        conn: sqlite3.Connection | None = None
        fingerprint: tuple | None = None

        def open_with_sidecars() -> None:
            nonlocal tempdir, conn
            if wal.exists() and shm.exists() and not journal.exists():
                # 活跃 WAL：直接只读打开（不创建新边车），随后固定读事务快照；
                # 写端新提交只在 WAL 追加，不阻塞写入，也不改变本快照。
                try:
                    conn = self._connect(path, read_only=True)
                    return
                except sqlite3.Error:
                    conn = None
            # 缺 -shm 或带热回滚日志：复制到私有临时目录，避免原目录写入/回滚。
            tempdir, copy = self._snapshot_copy(path)
            conn = self._connect(copy, read_only=False)

        try:
            try:
                for _attempt in range(3):
                    if wal.exists() or journal.exists():
                        open_with_sidecars()
                        break
                    mode = self._sqlite_header_mode(path)
                    if mode == "wal":
                        # 无边车干净 WAL：不拒写、不加锁，优先保证后续写入成功。
                        # 用 immutable 避免原目录建边车；读取前后/两遍之间用文件与
                        # 边车 stat 变化检测，发现并发提交则放弃结果报 history_busy。
                        fingerprint = _file_fingerprint(path)
                        conn = self._connect(path, read_only=True, immutable=True)
                        break
                    else:
                        conn = self._connect(path, read_only=True)
                        break
            except sqlite3.Error as exc:
                raise self._database_error(path, exc) from exc
            if conn is None:  # pragma: no cover - 防御
                raise HistoryQueryError(
                    "history_unavailable", f"无法打开历史库: {path.name}",
                )
            try:
                # 同一请求固定只读快照：后续所有多遍/多表查询共享此读事务。
                conn.execute("BEGIN")
                meta = self._load_meta(conn, path, month)
            except sqlite3.Error as exc:
                if fingerprint is not None and _file_fingerprint(path) != fingerprint:
                    raise _snapshot_busy_error() from exc
                raise self._database_error(path, exc) from exc
            if fingerprint is not None and _file_fingerprint(path) != fingerprint:
                raise HistoryQueryError(
                    "history_busy",
                    f"历史库在读取期间发生变化，请稍后重试: {path.name}",
                    status_code=503,
                )
            return _Month(
                month=month, path=path, size_bytes=size, meta=meta,
                conn=conn, tempdir=tempdir, fingerprint=fingerprint,
            )
        except BaseException:
            if conn is not None:
                try:
                    if conn.in_transaction:
                        conn.rollback()
                except Exception:
                    pass
                try:
                    conn.close()
                except Exception:
                    pass
            if tempdir is not None:
                shutil.rmtree(tempdir, ignore_errors=True)
            raise

    @staticmethod
    def _database_error(path: Path, exc: sqlite3.Error) -> HistoryQueryError:
        text = str(exc).lower()
        if "locked" in text or "busy" in text:
            return HistoryQueryError(
                "history_busy",
                f"历史库正忙，请稍后重试: {path.name}",
                status_code=503,
            )
        if "readonly" in text or "unable to open" in text or "permission" in text:
            return HistoryQueryError(
                "history_unavailable",
                f"历史库不可读: {path.name}: {exc}",
            )
        return HistoryQueryError(
            "history_corrupt", f"历史库损坏或无法读取: {path.name}: {exc}",
        )

    @staticmethod
    def _check_month_stable(item: _Month) -> None:
        if item.fingerprint is None:
            return
        if _file_fingerprint(item.path) != item.fingerprint:
            raise HistoryQueryError(
                "history_busy",
                f"历史库在读取期间发生变化，请稍后重试: {item.path.name}",
                status_code=503,
            )

    @staticmethod
    def _month_error(item: _Month, exc: sqlite3.Error) -> HistoryQueryError:
        if item.fingerprint is not None and _file_fingerprint(item.path) != item.fingerprint:
            return HistoryQueryError(
                "history_busy",
                f"历史库在读取期间发生变化，请稍后重试: {item.path.name}",
                status_code=503,
            )
        return HistoryReader._database_error(item.path, exc)

    @staticmethod
    def _load_meta(
        conn: sqlite3.Connection, path: Path, month: str,
    ) -> dict[str, str]:
        tables = {
            str(row["name"]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        missing_tables = sorted(set(_REQUIRED_TABLES) - tables)
        if missing_tables:
            raise HistoryQueryError(
                "history_schema_invalid",
                f"历史库结构不完整: {path.name} 缺少表 {', '.join(missing_tables)}",
            )
        meta: dict[str, str] = {}
        for row in conn.execute("SELECT key, value FROM meta"):
            meta[str(row["key"])] = str(row["value"])
        version = meta.get("schema_version")
        if version is None:
            raise HistoryQueryError(
                "history_schema_invalid",
                f"历史库缺少 meta.schema_version: {path.name}",
            )
        if version not in SUPPORTED_SCHEMA_VERSIONS:
            raise HistoryQueryError(
                "history_schema_unsupported",
                f"不支持的历史库 schema_version={version!r}: {path.name}",
            )
        declared_month = meta.get("month")
        if declared_month is not None and declared_month != month:
            raise HistoryQueryError(
                "history_schema_invalid",
                f"历史库月份与文件名不一致: {path.name} meta.month={declared_month!r}",
            )
        for table, columns in _REQUIRED_TABLES.items():
            present = {
                str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")
            }
            missing = sorted(set(columns) - present)
            if missing:
                raise HistoryQueryError(
                    "history_schema_invalid",
                    f"历史库结构不完整: {path.name} 表 {table} 缺少列 {', '.join(missing)}",
                )
        return meta

    @contextmanager
    def _open_all(self) -> Iterator[list[_Month]]:
        months = self._scan_months()
        opened: list[_Month] = []
        try:
            for month, path, size in months:
                opened.append(self._open_month(month, path, size))
            yield opened
        finally:
            for item in opened:
                try:
                    if item.conn.in_transaction:
                        item.conn.rollback()
                except Exception:
                    pass
                try:
                    item.conn.close()
                except Exception:
                    pass
                if item.tempdir is not None:
                    shutil.rmtree(item.tempdir, ignore_errors=True)

    # ── 数据加载 ──────────────────────────────────────────────────────

    @staticmethod
    def _latest_committed(months: Sequence[_Month]) -> float | None:
        latest: float | None = None
        for item in months:
            raw = item.meta.get("last_commit_utc")
            if raw is None or not str(raw).strip():
                continue
            try:
                value = parse_iso_utc(str(raw))
            except ValueError as exc:
                raise HistoryQueryError(
                    "history_corrupt",
                    f"历史库 meta.last_commit_utc 无效: {item.path.name}: {exc}",
                ) from None
            if latest is None or value > latest:
                latest = value
        return latest

    @staticmethod
    def _load_definition_events(months: Sequence[_Month]) -> list[dict[str, Any]]:
        # 同一 (session_id, tag, revision, event_kind) 跨月复制去重，取最早 valid_from。
        chosen: dict[tuple[str, str, int, str], dict[str, Any]] = {}
        for item in months:
            HistoryReader._check_month_stable(item)
            try:
                rows = item.conn.execute(
                    f"SELECT {_DEFINITION_COLUMNS} FROM definitions"
                )
            except sqlite3.Error as exc:
                raise HistoryReader._month_error(item, exc) from exc
            try:
                for row in rows:
                    valid_from = _finite_or_none(_row_get(row, "valid_from_utc"))
                    observed_at = _finite_or_none(_row_get(row, "observed_at_utc"))
                    if valid_from is None or observed_at is None:
                        raise HistoryQueryError(
                            "history_corrupt",
                            f"历史库定义时间无效: {item.path.name} tag={row['tag']!r}",
                        )
                    event = {
                        "session_id": str(_row_get(row, "session_id") or ""),
                        "tag": str(_row_get(row, "tag")),
                        "version": _int_value(_row_get(row, "version")),
                        "revision": _int_value(_row_get(row, "revision")),
                        "event_kind": str(_row_get(row, "event_kind")),
                        "name": str(_row_get(row, "name") or ""),
                        "unit": str(_row_get(row, "unit") or ""),
                        "spec_json": _row_get(row, "spec_json"),
                        "valid_from": valid_from,
                        "observed_at": observed_at,
                    }
                    key = (
                        event["session_id"], event["tag"], event["revision"],
                        event["event_kind"],
                    )
                    previous = chosen.get(key)
                    if previous is None or (
                        event["valid_from"], event["observed_at"],
                    ) < (previous["valid_from"], previous["observed_at"]):
                        chosen[key] = event
                        if len(chosen) > MAX_DEFINITION_EVENTS:
                            raise _result_too_large(
                                "选区内定义事件过多"
                                f"（上限 {MAX_DEFINITION_EVENTS} 条）",
                            )
            except sqlite3.Error as exc:
                raise HistoryReader._month_error(item, exc) from exc
            HistoryReader._check_month_stable(item)
        return list(chosen.values())

    @staticmethod
    def _decode_quality(raw: Any, path_name: str, tag: Any) -> dict[str, Any]:
        if raw is None or raw == "":
            return {}
        if not isinstance(raw, str):
            raise HistoryQueryError(
                "history_corrupt",
                f"历史库 quality_json 必须是字符串: {path_name} tag={tag!r}",
            )

        def _reject(token: str) -> Any:
            raise ValueError(f"不允许的 JSON 常量 {token}")

        try:
            parsed = json.loads(raw, parse_constant=_reject)
        except (TypeError, ValueError) as exc:
            raise HistoryQueryError(
                "history_corrupt",
                f"历史库 quality_json 无效: {path_name} tag={tag!r}: {exc}",
            ) from None
        if not isinstance(parsed, dict):
            raise HistoryQueryError(
                "history_corrupt",
                f"历史库 quality_json 必须是对象: {path_name} tag={tag!r}",
            )
        return parsed

    def _stats_record(
        self, row: sqlite3.Row | Mapping[str, Any], path_name: str,
    ) -> dict[str, Any]:
        tag = str(_row_get(row, "tag"))
        start = _finite_or_none(_row_get(row, "interval_start_utc"))
        end = _finite_or_none(_row_get(row, "interval_end_utc"))
        if start is None or end is None:
            raise HistoryQueryError(
                "history_corrupt",
                f"历史库统计时间无效: {path_name} tag={tag!r}",
            )
        return {
            "tag": tag,
            "tag_version": _int_value(_row_get(row, "tag_version")),
            "revision": _int_value(_row_get(row, "revision")),
            "segment_id": str(_row_get(row, "segment_id") or ""),
            "session_id": str(_row_get(row, "session_id") or ""),
            "source": str(_row_get(row, "source") or ""),
            "device_generation": _int_value(_row_get(row, "device_generation")),
            "start": start,
            "end": end,
            "mean": _finite_or_none(_row_get(row, "mean")),
            "std": _finite_or_none(_row_get(row, "std")),
            "min": _finite_or_none(_row_get(row, "min_value")),
            "min_at": _finite_or_none(_row_get(row, "min_at_utc")),
            "max": _finite_or_none(_row_get(row, "max_value")),
            "max_at": _finite_or_none(_row_get(row, "max_at_utc")),
            "valid_count": _int_value(_row_get(row, "valid_count")),
            "invalid_count": _int_value(_row_get(row, "invalid_count")),
            "gap_flags": _int_value(_row_get(row, "gap_flags")),
            "quality": self._decode_quality(
                _row_get(row, "quality_json"), path_name, tag,
            ),
            "first_sample": _finite_or_none(_row_get(row, "first_sample_utc")),
            "last_sample": _finite_or_none(_row_get(row, "last_sample_utc")),
        }

    def _iter_stats(
        self,
        months: Sequence[_Month],
        tags: Sequence[str] | None,
        from_utc: float,
        to_utc: float,
    ) -> Iterator[dict[str, Any]]:
        """按月流式读取与 ``[from, to)`` 相交的统计行（单行解码，常数内存）。

        统计行按 ``interval_start_utc`` 归属其 UTC 自然月库；附加月界条件既利用
        索引、跳过无关月份，也避免跨月重复副本被计数（跨月去重）。
        """
        selected_tags = None if tags is None else list(tags)
        if selected_tags is not None and not selected_tags:
            return
        tag_clause = ""
        tag_params: list[Any] = []
        if selected_tags is not None:
            tag_clause = " AND tag IN (" + ",".join("?" for _ in selected_tags) + ")"
            tag_params = list(selected_tags)
        sql = (
            f"SELECT {_STATS_COLUMNS} FROM stats "
            "WHERE interval_end_utc > ? AND interval_start_utc < ? "
            "AND interval_start_utc >= ? AND interval_start_utc < ?"
            + tag_clause
            + " ORDER BY interval_start_utc, interval_end_utc, tag, session_id, "
            "tag_version, revision, segment_id"
        )
        for item in months:
            month_start, month_end = _month_bounds_utc(item.month)
            if to_utc <= month_start or from_utc >= month_end:
                continue
            self._check_month_stable(item)
            try:
                cursor = item.conn.execute(
                    sql, [from_utc, to_utc, month_start, month_end, *tag_params],
                )
                for row in cursor:
                    yield self._stats_record(row, item.path.name)
            except sqlite3.Error as exc:
                raise self._month_error(item, exc) from exc
            except HistoryQueryError as exc:
                if (
                    item.fingerprint is not None
                    and _file_fingerprint(item.path) != item.fingerprint
                ):
                    raise _snapshot_busy_error() from exc
                raise
            self._check_month_stable(item)

    @staticmethod
    def _load_gaps(
        months: Sequence[_Month], from_utc: float, to_utc: float,
        tags: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        selected = None if tags is None else list(tags)
        if selected is not None and not selected:
            return []
        seen: set[tuple[Any, ...]] = set()
        gaps: list[dict[str, Any]] = []
        tag_clause = ""
        tag_params: list[Any] = []
        if selected is not None:
            tag_clause = " AND (tag IS NULL OR tag IN (" + ",".join(
                "?" for _ in selected
            ) + "))"
            tag_params = list(selected)
        for item in months:
            HistoryReader._check_month_stable(item)
            try:
                rows = item.conn.execute(
                    f"SELECT {_GAP_COLUMNS} FROM gaps "
                    "WHERE start_utc < ? AND (end_utc IS NULL OR end_utc > ?)"
                    + tag_clause,
                    [to_utc, from_utc, *tag_params],
                )
            except sqlite3.Error as exc:
                raise HistoryReader._month_error(item, exc) from exc
            try:
                for row in rows:
                    start = _finite_or_none(_row_get(row, "start_utc"))
                    observed_at = _finite_or_none(_row_get(row, "observed_at_utc"))
                    raw_end = _row_get(row, "end_utc")
                    end = _finite_or_none(raw_end)
                    if start is None or observed_at is None or (
                        raw_end is not None and end is None
                    ):
                        raise HistoryQueryError(
                            "history_corrupt",
                            f"历史库缺口时间无效: {item.path.name} kind={row['kind']!r}",
                        )
                    details_raw = _row_get(row, "details_json")
                    details: Any = {}
                    if details_raw not in (None, ""):
                        try:
                            details = json.loads(
                                details_raw,
                                parse_constant=lambda token: (_ for _ in ()).throw(
                                    ValueError(f"不允许的 JSON 常量 {token}")
                                ),
                            )
                        except (TypeError, ValueError) as exc:
                            raise HistoryQueryError(
                                "history_corrupt",
                                f"历史库缺口 details_json 无效: {item.path.name}: {exc}",
                            ) from None
                    kind = str(_row_get(row, "kind"))
                    tag_value = _row_get(row, "tag")
                    tag = None if tag_value is None else str(tag_value)
                    segment_value = _row_get(row, "segment_id")
                    segment = None if segment_value is None else str(segment_value)
                    key = (kind, tag, start, end, observed_at, segment, details_raw)
                    if key in seen:
                        continue
                    seen.add(key)
                    gaps.append({
                        "kind": kind,
                        "tag": tag,
                        "start": start,
                        "end": end,
                        "observed_at": observed_at,
                        "segment_id": segment,
                        "details": details,
                    })
                    if len(gaps) > MAX_GAPS:
                        raise _result_too_large(
                            f"选中范围内的缺口事件过多（上限 {MAX_GAPS} 条）",
                        )
            except sqlite3.Error as exc:
                raise HistoryReader._month_error(item, exc) from exc
            HistoryReader._check_month_stable(item)
        gaps.sort(
            key=lambda gap: (
                gap["start"],
                gap["end"] if gap["end"] is not None else math.inf,
                gap["kind"],
                gap["tag"] or "",
                gap["observed_at"],
            ),
        )
        return gaps

    @staticmethod
    def _feedback_observation_bounds(
        months: Sequence[_Month],
    ) -> tuple[dict[str, float], dict[str, float]]:
        session_bounds: dict[str, float] = {}
        month_commits: dict[str, float] = {}
        for item in months:
            HistoryReader._check_month_stable(item)
            raw_commit = item.meta.get("last_commit_utc")
            if raw_commit is not None and str(raw_commit).strip():
                try:
                    month_commits[item.month] = parse_iso_utc(str(raw_commit))
                except ValueError as exc:
                    raise HistoryQueryError(
                        "history_corrupt",
                        f"历史库 meta.last_commit_utc 无效: {item.path.name}: {exc}",
                    ) from None
            for key, raw in item.meta.items():
                if not key.startswith(_FEEDBACK_SESSION_COMMIT_PREFIX):
                    continue
                session_id = key[len(_FEEDBACK_SESSION_COMMIT_PREFIX):]
                if not session_id:
                    continue
                try:
                    value = parse_iso_utc(str(raw))
                except ValueError as exc:
                    raise HistoryQueryError(
                        "history_corrupt",
                        f"历史库会话观察边界无效: {item.path.name} {key}: {exc}",
                    ) from None
                if value > session_bounds.get(session_id, -math.inf):
                    session_bounds[session_id] = value
        return session_bounds, month_commits

    @staticmethod
    def _load_feedback(
        months: Sequence[_Month], from_utc: float, to_utc: float,
        measurement_keys: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        sequence = 0
        selected_keys = (
            None if measurement_keys is None else list(measurement_keys)
        )
        if selected_keys is not None and not selected_keys:
            return []
        session_bounds, month_commits = HistoryReader._feedback_observation_bounds(months)
        key_clause = ""
        key_params: list[Any] = []
        if selected_keys is not None:
            key_clause = " AND measurement_key IN (" + ",".join(
                "?" for _ in selected_keys
            ) + ")"
            key_params = list(selected_keys)
        for item in months:
            HistoryReader._check_month_stable(item)
            try:
                columns = {
                    str(column["name"])
                    for column in item.conn.execute("PRAGMA table_info(feedback_states)")
                }
                has_session = "session_id" in columns
                select_columns = _FEEDBACK_COLUMNS + (", session_id" if has_session else "")
                db_rows = item.conn.execute(
                    f"SELECT {select_columns} FROM feedback_states "
                    "WHERE valid_from_utc < ? "
                    "AND (valid_to_utc IS NULL OR valid_to_utc > ?) "
                    + key_clause
                    + " ORDER BY id",
                    [to_utc, from_utc, *key_params],
                )
            except sqlite3.Error as exc:
                raise HistoryReader._month_error(item, exc) from exc
            try:
                for row in db_rows:
                    valid_from = _finite_or_none(_row_get(row, "valid_from_utc"))
                    observed_at = _finite_or_none(_row_get(row, "observed_at_utc"))
                    raw_to = _row_get(row, "valid_to_utc")
                    valid_to = _finite_or_none(raw_to)
                    if valid_from is None or observed_at is None or (
                        raw_to is not None and valid_to is None
                    ):
                        raise HistoryQueryError(
                            "history_corrupt",
                            f"历史库反馈时间无效: {item.path.name} worker={row['worker_id']!r}",
                        )
                    if valid_to is not None and valid_to <= valid_from:
                        continue
                    session_id = (
                        str(_row_get(row, "session_id") or "") if has_session else ""
                    )
                    bound = session_bounds.get(session_id) if session_id else None
                    if bound is None:
                        bound = month_commits.get(item.month)
                    sequence += 1
                    rows.append({
                        "worker_id": str(_row_get(row, "worker_id")),
                        "session_id": session_id,
                        "measurement_key": str(
                            _row_get(row, "measurement_key") or ""
                        ),
                        "status": str(_row_get(row, "status") or ""),
                        "preset_value": _finite_or_none(
                            _row_get(row, "preset_value"),
                        ),
                        "stop_reason": str(_row_get(row, "stop_reason") or ""),
                        "chain_type": str(_row_get(row, "chain_type") or "none"),
                        "target_info": str(_row_get(row, "target_info") or ""),
                        "valid_from": valid_from,
                        "valid_to": valid_to,
                        "observed_at": observed_at,
                        "bound_utc": bound,
                        "seq": sequence,
                    })
                    if len(rows) > MAX_FEEDBACK_ROWS:
                        raise _result_too_large(
                            "选中范围内的反馈状态变化过多"
                            f"（上限 {MAX_FEEDBACK_ROWS} 条）",
                        )
            except sqlite3.Error as exc:
                raise HistoryReader._month_error(item, exc) from exc
            HistoryReader._check_month_stable(item)
        return HistoryReader._merge_feedback_rows(rows)

    @staticmethod
    def _merge_feedback_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """按 (worker_id, session_id) 隔离合并跨月种子/相邻同状态区间。"""
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in rows:
            key = (row["worker_id"], str(row.get("session_id", "")))
            groups.setdefault(key, []).append(row)
        merged: list[dict[str, Any]] = []
        for group in groups.values():
            group.sort(
                key=lambda row: (
                    row["valid_from"],
                    row["valid_to"] if row["valid_to"] is not None else math.inf,
                    row["observed_at"],
                    row["seq"],
                ),
            )
            output: list[dict[str, Any]] = []
            for row in group:
                previous = output[-1] if output else None
                if previous is not None:
                    same_state = all(
                        previous[field] == row[field]
                        for field in _FEEDBACK_STATE_FIELDS
                    )
                    touching = (
                        previous["valid_to"] is None
                        or row["valid_from"] <= previous["valid_to"] + _CONTIGUOUS_EPS
                    )
                    if same_state and touching:
                        if previous["valid_to"] is None:
                            previous["valid_to"] = row["valid_to"]
                        elif row["valid_to"] is None:
                            previous["valid_to"] = None
                        else:
                            previous["valid_to"] = max(
                                previous["valid_to"], row["valid_to"],
                            )
                        prev_bound = previous.get("bound_utc")
                        row_bound = row.get("bound_utc")
                        if prev_bound is None:
                            previous["bound_utc"] = row_bound
                        elif row_bound is not None:
                            previous["bound_utc"] = max(prev_bound, row_bound)
                        continue
                    if previous["valid_to"] is None:
                        close_to = row["valid_from"]
                        bound = previous.get("bound_utc")
                        if bound is not None and bound < close_to:
                            close_to = bound
                        previous["valid_to"] = close_to
                        if previous["valid_to"] <= previous["valid_from"]:
                            output.pop()
                    elif previous["valid_to"] > row["valid_from"] + _CONTIGUOUS_EPS:
                        previous["valid_to"] = row["valid_from"]
                        if previous["valid_to"] <= previous["valid_from"]:
                            output.pop()
                output.append(row)
            merged.extend(output)
        merged.sort(
            key=lambda row: (
                row["worker_id"],
                row["valid_from"],
                row["valid_to"] if row["valid_to"] is not None else math.inf,
                row["observed_at"],
                row["seq"],
            ),
        )
        return merged

    @staticmethod
    def _load_device_events(
        months: Sequence[_Month], to_utc: float,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        sequence = 0
        for item in months:
            HistoryReader._check_month_stable(item)
            try:
                db_rows = item.conn.execute(
                    f"SELECT {_DEVICE_COLUMNS} FROM device_events "
                    "WHERE effective_from_utc < ? ORDER BY effective_from_utc, id",
                    [to_utc],
                )
            except sqlite3.Error as exc:
                raise HistoryReader._month_error(item, exc) from exc
            try:
                for row in db_rows:
                    effective_from = _finite_or_none(
                        _row_get(row, "effective_from_utc"),
                    )
                    observed_at = _finite_or_none(_row_get(row, "observed_at_utc"))
                    if effective_from is None or observed_at is None:
                        raise HistoryQueryError(
                            "history_corrupt",
                            f"历史库设备事件时间无效: {item.path.name} state={row['state']!r}",
                        )
                    sequence += 1
                    rows.append({
                        "effective_from": effective_from,
                        "observed_at": observed_at,
                        "state": str(_row_get(row, "state") or ""),
                        "source": str(_row_get(row, "source") or ""),
                        "generation": _int_value(_row_get(row, "generation")),
                        "message": str(_row_get(row, "message") or ""),
                        "incident_id": str(_row_get(row, "incident_id") or ""),
                        "requires_attention": bool(
                            _int_value(_row_get(row, "requires_attention")),
                        ),
                        "recovery_attempt": _int_value(
                            _row_get(row, "recovery_attempt"),
                        ),
                        "seq": sequence,
                    })
                    if len(rows) > MAX_DEVICE_EVENTS:
                        raise _result_too_large(
                            "选中范围内的设备事件过多"
                            f"（上限 {MAX_DEVICE_EVENTS} 条）",
                        )
            except sqlite3.Error as exc:
                raise HistoryReader._month_error(item, exc) from exc
            HistoryReader._check_month_stable(item)
        rows.sort(
            key=lambda row: (
                row["effective_from"], row["observed_at"], row["seq"],
            ),
        )
        merged: list[dict[str, Any]] = []
        for row in rows:
            if merged and all(
                merged[-1][field] == row[field] for field in _DEVICE_STATE_FIELDS
            ):
                # 跨月种子/重复的同状态事件：保留最早一段。
                continue
            merged.append(row)
        return merged

    # ── 输出 DTO ──────────────────────────────────────────────────────

    @staticmethod
    def _point_dto(row: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "start_utc": format_utc(float(row["start"])),
            "end_utc": format_utc(float(row["end"])),
            "mean": _finite_or_none(row.get("mean")),
            "std": _finite_or_none(row.get("std")),
            "min": _finite_or_none(row.get("min")),
            "min_at_utc": (
                None if row.get("min_at") is None
                else format_utc(float(row["min_at"]))
            ),
            "max": _finite_or_none(row.get("max")),
            "max_at_utc": (
                None if row.get("max_at") is None
                else format_utc(float(row["max_at"]))
            ),
            "valid_count": _int_value(row.get("valid_count")),
            "invalid_count": _int_value(row.get("invalid_count")),
            "gap_flags": _int_value(row.get("gap_flags")),
            "quality": copy.deepcopy(
                row.get("quality") if isinstance(row.get("quality"), dict) else {}
            ),
            "tag_version": _int_value(row.get("tag_version")),
            "revision": _int_value(row.get("revision")),
            "segment_id": str(row.get("segment_id", "")),
            "session_id": str(row.get("session_id", "")),
            "merged_count": max(1, _int_value(row.get("merged_count"), 1)),
        }

    @staticmethod
    def _gap_dto(gap: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "kind": gap["kind"],
            "start_utc": format_utc(float(gap["start"])),
            "end_utc": (
                None if gap["end"] is None else format_utc(float(gap["end"]))
            ),
            "observed_at_utc": format_utc(float(gap["observed_at"])),
            "details": copy.deepcopy(
                gap["details"] if isinstance(gap["details"], dict) else {}
            ),
        }

    @staticmethod
    def _feedback_dto(
        row: Mapping[str, Any], from_utc: float, to_utc: float,
    ) -> dict[str, Any] | None:
        start = max(float(row["valid_from"]), from_utc)
        raw_end = row["valid_to"]
        if raw_end is not None:
            effective_end = float(raw_end)
        else:
            # 不把未关闭区间延伸到查询终点：仅到已提交会话观察边界/月提交边界。
            bound = _finite_or_none(row.get("bound_utc"))
            if bound is None:
                bound = float(row["observed_at"])
            effective_end = bound
        end = min(effective_end, to_utc)
        if end <= start:
            return None
        return {
            "worker_id": row["worker_id"],
            "measurement_key": row["measurement_key"],
            "status": row["status"],
            "preset_value": _finite_or_none(row.get("preset_value")),
            "stop_reason": row["stop_reason"],
            "chain_type": row["chain_type"],
            "target_info": row["target_info"],
            "valid_from_utc": format_utc(start),
            "valid_to_utc": format_utc(end),
            "observed_at_utc": format_utc(float(row["observed_at"])),
        }

    @staticmethod
    def _device_dto(
        events: Sequence[Mapping[str, Any]], from_utc: float, to_utc: float,
    ) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        count = len(events)
        for index, event in enumerate(events):
            start = float(event["effective_from"])
            end = (
                float(events[index + 1]["effective_from"])
                if index + 1 < count else None
            )
            effective = max(start, from_utc)
            if effective >= to_utc:
                continue
            if end is not None and effective >= end:
                continue
            if end is not None and end <= from_utc:
                continue
            output.append({
                "effective_from_utc": format_utc(effective),
                "observed_at_utc": format_utc(float(event["observed_at"])),
                "state": event["state"],
                "source": event["source"],
                "generation": _int_value(event["generation"]),
                "message": event["message"],
                "incident_id": event["incident_id"],
                "requires_attention": bool(event["requires_attention"]),
                "recovery_attempt": _int_value(event["recovery_attempt"]),
            })
        return output

    # ── 公共查询 API ──────────────────────────────────────────────────

    def meta(self) -> dict[str, Any]:
        """GET /api/history/meta：目录扫描、月份范围、最后提交时间。"""
        with self._open_all() as months:
            month_entries: list[dict[str, Any]] = []
            for item in months:
                self._check_month_stable(item)
                try:
                    row = item.conn.execute(
                        "SELECT MIN(interval_start_utc) AS first_utc, "
                        "MAX(interval_end_utc) AS last_utc FROM stats"
                    ).fetchone()
                except sqlite3.Error as exc:
                    raise self._month_error(item, exc) from exc
                first_raw = row["first_utc"] if row is not None else None
                last_raw = row["last_utc"] if row is not None else None
                first = _finite_or_none(first_raw)
                last = _finite_or_none(last_raw)
                if first_raw is not None and first is None:
                    raise HistoryQueryError(
                        "history_corrupt",
                        f"历史库统计时间无效: {item.path.name}",
                    )
                if last_raw is not None and last is None:
                    raise HistoryQueryError(
                        "history_corrupt",
                        f"历史库统计时间无效: {item.path.name}",
                    )
                month_entries.append({
                    "month": item.month,
                    "first_utc": None if first is None else format_utc(first),
                    "last_utc": None if last is None else format_utc(last),
                    "size_bytes": item.size_bytes,
                })
                self._check_month_stable(item)
            latest = self._latest_committed(months)
        return {
            "ok": True,
            "schema_version": SCHEMA_VERSION,
            "directory": str(self.directory),
            "timezone": "UTC",
            "server_time_utc": format_utc(time.time()),
            "latest_committed_utc": (
                None if latest is None else format_utc(latest)
            ),
            "months": month_entries,
        }

    def items(self, from_utc: float, to_utc: float) -> dict[str, Any]:
        """GET /api/history/items：范围内有统计数据的 tag 列表。"""
        grouped: dict[str, dict[str, Any]] = {}
        with self._open_all() as months:
            intervals = _derive_definition_intervals(
                self._load_definition_events(months),
            )
            sql = (
                "SELECT tag, COUNT(*) AS point_count, "
                "MIN(interval_start_utc) AS first_utc, "
                "MAX(interval_end_utc) AS last_utc, "
                "GROUP_CONCAT(DISTINCT tag_version) AS versions "
                "FROM stats "
                "WHERE interval_end_utc > ? AND interval_start_utc < ? "
                "AND interval_start_utc >= ? AND interval_start_utc < ? "
                "GROUP BY tag"
            )
            for item in months:
                month_start, month_end = _month_bounds_utc(item.month)
                if to_utc <= month_start or from_utc >= month_end:
                    continue
                self._check_month_stable(item)
                try:
                    cursor = item.conn.execute(
                        sql, [from_utc, to_utc, month_start, month_end],
                    )
                    for row in cursor:
                        tag = str(row["tag"])
                        first_raw = _row_get(row, "first_utc")
                        last_raw = _row_get(row, "last_utc")
                        first = _finite_or_none(first_raw)
                        last = _finite_or_none(last_raw)
                        if first is None or last is None:
                            raise HistoryQueryError(
                                "history_corrupt",
                                f"历史库统计时间无效: {item.path.name} tag={tag!r}",
                            )
                        versions_raw = _row_get(row, "versions")
                        versions: set[int] = set()
                        if versions_raw is not None:
                            for token in str(versions_raw).split(","):
                                token = token.strip()
                                if token:
                                    versions.add(_int_value(token))
                        entry = grouped.get(tag)
                        if entry is None:
                            grouped[tag] = {
                                "first": first,
                                "last": last,
                                "point_count": _int_value(row["point_count"]),
                                "versions": versions,
                            }
                        else:
                            entry["first"] = min(entry["first"], first)
                            entry["last"] = max(entry["last"], last)
                            entry["point_count"] += _int_value(row["point_count"])
                            entry["versions"].update(versions)
                except sqlite3.Error as exc:
                    raise self._month_error(item, exc) from exc
                self._check_month_stable(item)
        items: list[dict[str, Any]] = []
        for tag, entry in grouped.items():
            name, unit, feature = _item_metadata(intervals, tag, from_utc, to_utc)
            items.append({
                "tag": tag,
                "name": name,
                "unit": unit,
                "feature": feature,
                "first_utc": format_utc(entry["first"]),
                "last_utc": format_utc(entry["last"]),
                "point_count": entry["point_count"],
                "versions": sorted(entry["versions"]),
            })
        items.sort(key=lambda item: (item["name"], item["tag"]))
        return {
            "ok": True,
            "from": format_utc(from_utc),
            "to": format_utc(to_utc),
            "items": items,
        }

    def series(
        self,
        from_utc: float,
        to_utc: float,
        tags: Sequence[str],
        max_points: int = DEFAULT_MAX_POINTS,
    ) -> dict[str, Any]:
        """GET /api/history/series：定义、合并统计点、缺口、反馈与设备事件。"""
        selected = list(dict.fromkeys(str(tag) for tag in tags))
        items: list[dict[str, Any]] = []
        total_points = 0
        emitted_gaps = 0
        with self._open_all() as months:
            intervals = _derive_definition_intervals(
                self._load_definition_events(months),
            )
            gaps = self._load_gaps(months, from_utc, to_utc, selected)
            feedback_rows = self._load_feedback(
                months, from_utc, to_utc, selected,
            )
            device_rows = self._load_device_events(months, to_utc)
            latest = self._latest_committed(months)
            for tag in selected:
                definitions = _definitions_for(intervals, tag, from_utc, to_utc)
                remaining_points = MAX_SERIES_POINTS_TOTAL - total_points
                if remaining_points <= 0:
                    raise _result_too_large(
                        "选中范围的返回点数过多"
                        f"（总数上限 {MAX_SERIES_POINTS_TOTAL} 点）",
                    )
                retained, has_rows = _reduce_streaming_points(
                    lambda tag=tag: self._iter_stats(
                        months, [tag], from_utc, to_utc,
                    ),
                    max_points,
                    max_retained_points=min(
                        MAX_SERIES_POINTS_PER_TAG, remaining_points,
                    ),
                )
                if not has_rows and not definitions:
                    # 未知 tag：返回空序列（不报错）。
                    items.append({
                        "tag": tag,
                        "name": tag,
                        "unit": "",
                        "feature": "",
                        "definitions": [],
                        "points": [],
                        "gaps": [],
                    })
                    continue
                name, unit, feature = _item_metadata(
                    intervals, tag, from_utc, to_utc,
                )
                item_gaps = [
                    gap for gap in gaps
                    if gap["tag"] is None or gap["tag"] == tag
                ]
                if emitted_gaps + len(item_gaps) > MAX_SERIES_GAP_OUTPUT:
                    raise _result_too_large(
                        "选中范围的缺口输出过多"
                        f"（上限 {MAX_SERIES_GAP_OUTPUT} 条）",
                    )
                emitted_gaps += len(item_gaps)
                total_points += len(retained)
                if total_points > MAX_SERIES_POINTS_TOTAL:
                    raise _result_too_large(
                        "选中范围的返回点数过多"
                        f"（总数上限 {MAX_SERIES_POINTS_TOTAL} 点）",
                    )
                items.append({
                    "tag": tag,
                    "name": name,
                    "unit": unit,
                    "feature": feature,
                    "definitions": [
                        _definition_dto(interval) for interval in definitions
                    ],
                    "points": [self._point_dto(point) for point in retained],
                    "gaps": [self._gap_dto(gap) for gap in item_gaps],
                })
        selected_set = set(selected)
        feedback: list[dict[str, Any]] = []
        for row in feedback_rows:
            if row["measurement_key"] not in selected_set:
                continue
            dto = self._feedback_dto(row, from_utc, to_utc)
            if dto is not None:
                feedback.append(dto)
        device_events = self._device_dto(device_rows, from_utc, to_utc)
        return {
            "ok": True,
            "from": format_utc(from_utc),
            "to": format_utc(to_utc),
            "max_points": int(max_points),
            "latest_committed_utc": (
                None if latest is None else format_utc(latest)
            ),
            "items": items,
            "feedback": feedback,
            "device_events": device_events,
        }

    def summary(
        self, from_utc: float, to_utc: float, tags: Sequence[str],
    ) -> dict[str, Any]:
        """GET /api/history/summary：对范围内原始统计行的加权选区统计。"""
        selected = list(dict.fromkeys(str(tag) for tag in tags))
        aggregators: dict[str, _StatAggregator] = {
            tag: _StatAggregator() for tag in selected
        }
        with self._open_all() as months:
            if selected:
                for row in self._iter_stats(months, selected, from_utc, to_utc):
                    aggregator = aggregators.get(row["tag"])
                    if aggregator is not None:
                        aggregator.add(row)
        items: list[dict[str, Any]] = []
        for tag in selected:
            aggregator = aggregators[tag]
            if aggregator.count == 0:
                continue
            combined = aggregator.to_row(include_merged_count=False)
            items.append({
                "tag": tag,
                "valid_count": combined["valid_count"],
                "invalid_count": combined["invalid_count"],
                "point_count": aggregator.count,
                "incomplete_count": aggregator.incomplete_count,
                "mean": combined["mean"],
                "std": combined["std"],
                "min": combined["min"],
                "min_at_utc": (
                    None if combined["min_at"] is None
                    else format_utc(combined["min_at"])
                ),
                "max": combined["max"],
                "max_at_utc": (
                    None if combined["max_at"] is None
                    else format_utc(combined["max_at"])
                ),
                "start_utc": format_utc(combined["start"]),
                "end_utc": format_utc(combined["end"]),
            })
        return {
            "ok": True,
            "from": format_utc(from_utc),
            "to": format_utc(to_utc),
            "items": items,
        }

    def export_csv(
        self, from_utc: float, to_utc: float, tags: Sequence[str],
    ) -> tuple[str, int, str]:
        """导出范围内所选 tag 的原始统计点；返回 (CSV 文本, 行数, 文件名)。

        超过 :data:`MAX_EXPORT_ROWS` 行时抛 413 错误（``export_too_large``）。
        """
        selected = list(dict.fromkeys(str(tag) for tag in tags))
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(EXPORT_HEADER.split(","))
        row_count = 0
        with self._open_all() as months:
            if selected:
                tag_clause = " AND tag IN (" + ",".join("?" for _ in selected) + ")"
                count_params: list[Any] = list(selected)
                total_rows = 0
                for item in months:
                    month_start, month_end = _month_bounds_utc(item.month)
                    if to_utc <= month_start or from_utc >= month_end:
                        continue
                    self._check_month_stable(item)
                    try:
                        count_row = item.conn.execute(
                            "SELECT COUNT(*) AS n FROM stats "
                            "WHERE interval_end_utc > ? AND interval_start_utc < ? "
                            "AND interval_start_utc >= ? AND interval_start_utc < ?"
                            + tag_clause,
                            [from_utc, to_utc, month_start, month_end, *count_params],
                        ).fetchone()
                    except sqlite3.Error as exc:
                        raise self._month_error(item, exc) from exc
                    self._check_month_stable(item)
                    total_rows += _int_value(count_row["n"] if count_row is not None else 0)
                    if total_rows > self.max_export_rows:
                        raise HistoryQueryError(
                            "export_too_large",
                            f"导出结果超过 {self.max_export_rows} 行，"
                            "请缩小时间范围或减少测量项",
                            status_code=413,
                        )
                for row in self._iter_stats(months, selected, from_utc, to_utc):
                    row_count += 1
                    if row_count > self.max_export_rows:
                        raise HistoryQueryError(
                            "export_too_large",
                            f"导出结果超过 {self.max_export_rows} 行，"
                            "请缩小时间范围或减少测量项",
                            status_code=413,
                        )
                    quality_text = json.dumps(
                        row["quality"], ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"), allow_nan=False,
                    )
                    writer.writerow([
                        row["tag"],
                        row["tag_version"],
                        row["revision"],
                        format_utc(row["start"]),
                        format_utc(row["end"]),
                        _csv_number(row["mean"]),
                        _csv_number(row["std"]),
                        _csv_number(row["min"]),
                        "" if row["min_at"] is None else format_utc(row["min_at"]),
                        _csv_number(row["max"]),
                        "" if row["max_at"] is None else format_utc(row["max_at"]),
                        row["valid_count"],
                        row["invalid_count"],
                        row["gap_flags"],
                        quality_text,
                        row["segment_id"],
                        row["source"],
                        row["device_generation"],
                        row["session_id"],
                    ])
        stamp_from = _filename_stamp(from_utc)
        stamp_to = _filename_stamp(to_utc)
        filename = f"history-{stamp_from}-{stamp_to}.csv"
        return buffer.getvalue(), row_count, filename


def _csv_number(value: float | None) -> str:
    number = _finite_or_none(value)
    if number is None:
        return ""
    return repr(number)


def _filename_stamp(epoch: float) -> str:
    try:
        moment = datetime.fromtimestamp(float(epoch), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return "range"
    return moment.strftime("%Y%m%dT%H%M%SZ")
