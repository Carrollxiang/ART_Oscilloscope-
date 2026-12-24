"""历史记录与独立回放的独立验收（工作流 E）。

本文件只使用公开入口与临时目录：

* 通过真实 ``ScopeApplication(history_config=...)`` / 正式入口 ``scope.main`` 驱动
  真实 EventBus、记录器、写线程和 SQLite 库；
* 通过真实只读查看器（TestClient 或子进程）读取已提交数据；
* 数值参考由本文件独立实现（直接对原始样本、统计行做朴素计算），不导入或复制
  产品聚合代码；SQLite 夹具按实施约定的 schema 独立构造时也不经产品写入器。

验收矩阵（每一行对应独立可观察结果；不依赖私有方法）：

A. 默认/配置边界
  A1 正式入口（非 mock）默认开启记录并写入临时历史目录           -> test_main_default_enabled_non_mock
  A2 --mock 即使配置开启也零建库/零写入，state.history.reason=mock -> test_main_mock_writes_nothing
  A3 history.enabled=false 不构造记录器、不建目录                 -> test_main_disabled_records_nothing
  A4 非法 history 配置不阻塞服务，记录禁用并可见原因             -> test_invalid_history_config_disables_without_blocking
  A5 ScopeApplication 未传 history_config 时默认禁用且不读用户目录 -> test_application_requires_explicit_history_config
  A6 记录失败不阻塞实时/反馈许可（写失败注入）                   -> test_write_failure_does_not_block_publish_or_recover

B. 数值与语义
  B1 独立算例：均值、总体方差、min/max 及时间、有效/无效计数    -> test_numeric_reference_real_recorder
  B2 有效/无效样本计数与 quality.invalid_reasons、空有效区间NULL -> test_invalid_samples_and_quality
  B3 无订阅测量与 Ratio 均被记录，多 worker 共用只存一份         -> test_no_subscription_ratio_and_shared_workers
  B4 定义切换在区间内切分旧/新版本；无关 tag 改版不拆本路        -> test_definition_switch_and_unrelated_tag_revision
  B5 删除/同名重建/Ratio 来源变化产生新版本与独立归属           -> test_delete_recreate_and_ratio_source_change
  B6 同月重启：同 tag/tag_version 号但定义不同或相同均不冲突归属 -> test_same_month_restart_same_version_attribution
  B7 跨月拆分写入与跨月查询合并（不重复计数）                    -> test_cross_month_write_and_query
  B8 反馈目标/状态变化与无帧时提交；共用测量不受单 worker 目标影响 -> test_feedback_context_and_no_frame_commit
  B9 设备故障/恢复、generation/source 切换分段；不重填旧值      -> test_device_fault_recovery_and_segment_breaks
  B10 序号缺口/队列丢弃/未知定义缺口 → gap_flags 与缺口记录      -> test_gap_flags_and_records
  B11 退出尾段封存与线程退出                                    -> test_stop_seals_tail_and_joins_threads

C. 只读回放
  C1 跨月查询、定义/目标/故障/缺口返回                         -> test_viewer_cross_month_definitions_feedback_device_gaps
  C2 显示预算下加权合并方差与极值独立参考一致                   -> test_viewer_weighted_merge_matches_reference
  C3 合并边界不跨版本/分段/gap/无效/断流                       -> test_viewer_merge_respects_breaks
  C4 summary 精确且与 max_points 无关                          -> test_viewer_summary_exact
  C5 CSV 原始行、固定表头、数值/文本编码与 413 上限             -> test_viewer_csv_export
  C6 只读：不修改库 mtime/内容、不创建 WAL/SHM、空库不建目录     -> test_viewer_readonly_and_empty_directory
  C7 参数/方法/损坏库错误语义                                    -> test_viewer_request_validation_and_corrupt_db
  C8 查看器不导入设备/反馈/实时应用、不启动记录线程              -> test_viewer_import_isolation

D. 性能/故障边界
  D1 30/50 路短时合成负载（scripts/history_benchmark.py）        -> 由脚本单独报告（非长期性能验收）
"""

from __future__ import annotations

import math
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


# ── 独立参考计算（不导入产品聚合/查询代码）────────────────────────────


def ref_mean_std(values):
    """朴素两遍算法：均值与总体（除以 N）标准差。独立于任何产品实现。"""
    numbers = [float(v) for v in values]
    assert all(math.isfinite(v) for v in numbers)
    n = len(numbers)
    if n == 0:
        return None, None
    mean = sum(numbers) / n
    variance = sum((v - mean) ** 2 for v in numbers) / n
    return mean, math.sqrt(variance)


def ref_intervals(samples, interval_seconds, *, start_utc=None):
    """把带采集时间映射 UTC 的样本按对齐区间独立分箱并统计。

    ``samples`` 为 ``(value_or_None, utc)``；``None``/非有限值计为无效。
    首段从 ``start_utc`` 开始；其余边界对齐到 ``interval_seconds``。
    返回 ``{interval_start_utc: {...}}``，含均值、总体标准差、极值及时间、计数。
    """
    from collections import defaultdict

    buckets = defaultdict(list)
    for value, utc in samples:
        index = math.floor(utc / interval_seconds)
        buckets[index].append((value, utc))
    result = {}
    for index in sorted(buckets):
        start = index * interval_seconds
        if start_utc is not None and index == math.floor(start_utc / interval_seconds):
            start = start_utc
        rows = buckets[index]
        valid = [(v, t) for v, t in rows
                 if v is not None and isinstance(v, (int, float)) and math.isfinite(v)]
        values = [v for v, _ in valid]
        mean, std = ref_mean_std(values)
        if valid:
            min_value, min_at = min(valid, key=lambda item: (item[0], item[1]))
            max_value, max_at = max(valid, key=lambda item: (item[0], item[1]))
        else:
            min_value = min_at = max_value = max_at = None
        result[start] = {
            "mean": mean, "std": std,
            "min": min_value, "min_at": min_at,
            "max": max_value, "max_at": max_at,
            "valid_count": len(valid), "invalid_count": len(rows) - len(valid),
        }
    return result


def _ref_row(row):
    """把夹具行（min_value/max_value 列名）或 API 行统一成参考算法字段。"""
    def pick(short, column):
        return row[short] if short in row else row[column]

    return {
        "mean": row["mean"], "std": row["std"],
        "valid_count": row["valid_count"],
        "invalid_count": row.get("invalid_count", 0),
        "min": pick("min", "min_value"), "min_at": pick("min_at", "min_at_utc"),
        "max": pick("max", "max_value"), "max_at": pick("max_at", "max_at_utc"),
    }


def ref_merge_rows(rows):
    """按实施约定公式从原始统计行独立重算加权合并结果。

    rows 每项可含 mean/std/valid_count/min/min_at/max/max_at/invalid_count，
    或数据库列名 min_value/max_value/min_at_utc/max_at_utc。
    仅用于同一版本、同一分段、连续、非 gap、全有效的行；调用方负责分组。
    """
    rows = [_ref_row(r) for r in rows]
    usable = [r for r in rows if r["valid_count"] > 0]
    total = sum(r["valid_count"] for r in usable)
    if total == 0:
        return {"mean": None, "std": None, "min": None, "min_at": None,
                "max": None, "max_at": None, "valid_count": 0,
                "invalid_count": sum(r["invalid_count"] for r in rows),
                "merged_count": len(rows)}
    mean = sum(r["valid_count"] * r["mean"] for r in usable) / total
    m2 = sum(
        r["valid_count"] * (r["std"] ** 2) + r["valid_count"] * ((r["mean"] - mean) ** 2)
        for r in usable
    )
    std = math.sqrt(m2 / total)
    min_row = min(usable, key=lambda r: (r["min"], r["min_at"]))
    max_row = max(usable, key=lambda r: (r["max"], r["max_at"]))
    return {
        "mean": mean, "std": std,
        "min": min_row["min"], "min_at": min_row["min_at"],
        "max": max_row["max"], "max_at": max_row["max_at"],
        "valid_count": total,
        "invalid_count": sum(r["invalid_count"] for r in rows),
        "merged_count": len(rows),
    }


def test_reference_math_self_check():
    """参考实现自检：合并方差展开后必须等于全量原始样本的朴素总体方差。"""
    # 三组原始样本，均值/方差互不相同；先按组算统计点，再独立合并。
    groups = [
        [1.0, 2.0, 3.0, 4.0],
        [10.0, 10.5, 11.5, 12.0, 14.0],
        [-3.0, 0.0, 3.0],
    ]
    rows = []
    for group in groups:
        mean, std = ref_mean_std(group)
        rows.append({
            "mean": mean, "std": std, "valid_count": len(group),
            "min": min(group), "min_at": 1.0,
            "max": max(group), "max_at": 2.0,
            "invalid_count": 1,
        })
    merged = ref_merge_rows(rows)
    all_values = [v for group in groups for v in group]
    full_mean, full_std = ref_mean_std(all_values)
    assert merged["valid_count"] == len(all_values)
    assert merged["invalid_count"] == len(groups)
    assert merged["mean"] == full_mean
    assert math.isclose(merged["std"], full_std, rel_tol=1e-12, abs_tol=1e-12), (
        merged["std"], full_std)
    assert merged["min"] == min(all_values) and merged["max"] == max(all_values)

    # 经典反例：不加 (mean_i - mean)^2 的“平均标准差”会低估整体离散度。
    naive_std = math.sqrt(sum(r["valid_count"] * r["std"] ** 2 for r in rows) / len(all_values))
    assert naive_std < full_std - 0.5


# ── 独立 SQLite 夹具（按 HISTORY_SPEC schema v1 构造；不经过产品写入器）──────

import sqlite3  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS definitions (
  tag TEXT NOT NULL,
  version INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  event_kind TEXT NOT NULL CHECK (event_kind IN ('defined','removed')),
  session_id TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL,
  unit TEXT NOT NULL,
  spec_json TEXT,
  valid_from_utc REAL NOT NULL,
  observed_at_utc REAL NOT NULL,
  PRIMARY KEY (tag, revision, event_kind, session_id)
);
CREATE INDEX IF NOT EXISTS definitions_time ON definitions(tag, valid_from_utc);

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
  observed_at_utc REAL NOT NULL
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


def utc_epoch(year, month, day, hour=0, minute=0, second=0.0):
    """独立把 UTC 日历时间转成 epoch 秒，避免依赖产品时间工具。"""
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp() + second


def iso_to_epoch(text):
    """严格解析 API 返回的 UTC ISO 字符串（必须带 Z/偏移）。"""
    assert isinstance(text, str), text
    assert text.endswith("Z") or "+" in text[10:] or "-" in text[10:], text
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def month_db_path(directory, year, month):
    return Path(directory) / f"history-{year:04d}{month:02d}.db"


def create_fixture_db(directory, year, month, *, commit_iso=None):
    """按 schema v1 直接建立一个独立历史库；返回 sqlite3 连接。"""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = month_db_path(directory, year, month)
    conn = sqlite3.connect(str(path))
    conn.executescript(SCHEMA_V1)
    # 夹具使用 DELETE 日志模式：库本身不带 -wal/-shm，便于断言“只读不产生副作用”。
    conn.execute("PRAGMA journal_mode=DELETE")
    now_iso = commit_iso or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    conn.executemany(
        "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
        [
            ("schema_version", "1"),
            ("month", f"{year:04d}-{month:02d}"),
            ("created_at_utc", now_iso),
            ("last_commit_utc", now_iso),
        ],
    )
    conn.commit()
    return conn


def insert_definition(conn, *, tag, version, revision, session_id, valid_from,
                      name=None, unit="V", kind="defined", spec=None,
                      observed_at=None):
    import json

    conn.execute(
        "INSERT OR REPLACE INTO definitions"
        "(tag, version, revision, event_kind, session_id, name, unit, spec_json,"
        " valid_from_utc, observed_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            tag, version, revision, kind, session_id, name or tag, unit,
            json.dumps(spec, ensure_ascii=False) if spec is not None else None,
            valid_from, observed_at if observed_at is not None else valid_from,
        ),
    )


def insert_stat(conn, *, tag, tag_version=1, revision=1, segment_id="seg-1",
                start, end, mean=None, std=None, min_value=None, min_at=None,
                max_value=None, max_at=None, valid_count=1, invalid_count=0,
                gap_flags=0, quality=None, source="art", device_generation=1,
                session_id="session-1", first_sample=None, last_sample=None):
    import json

    conn.execute(
        "INSERT OR REPLACE INTO stats"
        "(tag, tag_version, revision, segment_id, interval_start_utc, interval_end_utc,"
        " mean, std, min_value, min_at_utc, max_value, max_at_utc, valid_count,"
        " invalid_count, gap_flags, quality_json, source, device_generation, session_id,"
        " first_sample_utc, last_sample_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            tag, tag_version, revision, segment_id, start, end, mean, std,
            min_value, min_at, max_value, max_at, valid_count, invalid_count,
            gap_flags, json.dumps(quality or {}, ensure_ascii=False), source,
            device_generation, session_id, first_sample, last_sample,
        ),
    )


def insert_gap(conn, *, kind, start, end=None, observed_at=None, tag=None,
               segment_id="seg-1", details=None):
    import json

    conn.execute(
        "INSERT INTO gaps(kind, tag, start_utc, end_utc, observed_at_utc, segment_id,"
        " details_json) VALUES (?,?,?,?,?,?,?)",
        (kind, tag, start, end, observed_at if observed_at is not None else start,
         segment_id, json.dumps(details or {}, ensure_ascii=False)),
    )


def insert_feedback(conn, *, worker_id="w0", measurement_key="a", status="running",
                    preset_value=None, stop_reason="", chain_type="none",
                    target_info="", valid_from, valid_to=None, observed_at=None):
    conn.execute(
        "INSERT INTO feedback_states(worker_id, measurement_key, status, preset_value,"
        " stop_reason, chain_type, target_info, valid_from_utc, valid_to_utc,"
        " observed_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (worker_id, measurement_key, status, preset_value, stop_reason, chain_type,
         target_info, valid_from, valid_to,
         observed_at if observed_at is not None else valid_from),
    )


def insert_device_event(conn, *, effective_from, observed_at=None, state="healthy",
                        source="art", generation=1, message="", incident_id="",
                        requires_attention=False, recovery_attempt=0):
    conn.execute(
        "INSERT INTO device_events(effective_from_utc, observed_at_utc, state, source,"
        " generation, message, incident_id, requires_attention, recovery_attempt)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (effective_from, observed_at if observed_at is not None else effective_from,
         state, source, generation, message, incident_id,
         int(requires_attention), recovery_attempt),
    )


def spec_json(tag, *, feature="Mean", channel=0, start_ms=0.0, end_ms=0.0,
              semantic="", numerator_tag="", denominator_tag=""):
    """构造与 MeasurementSpec 公开字段一致的 spec_json。"""
    import json

    return json.dumps({
        "tag": tag, "channel": channel, "start_ms": start_ms, "end_ms": end_ms,
        "feature": feature, "semantic": semantic,
        "numerator_tag": numerator_tag, "denominator_tag": denominator_tag,
        "plateau_check": False, "plateau_abs_v": 0.01, "plateau_rel": 0.05,
    }, ensure_ascii=False)


def build_cross_month_fixture(directory):
    """独立构造跨 2026-11/2026-12 的历史库，返回期望值字典。"""
    import json

    directory = Path(directory)
    nov = create_fixture_db(directory, 2026, 11, commit_iso="2026-12-01T00:00:01.000000Z")
    dec = create_fixture_db(directory, 2026, 12, commit_iso="2026-12-01T00:00:26.000000Z")
    t = lambda month, day, h, m, s=0.0: utc_epoch(2026, month, day, h, m, s)  # noqa: E731
    base_nov = t(11, 30, 23, 59, 0)
    base_dec = t(12, 1, 0, 0, 5)

    # ── 定义：a 先定义→删除→同名重建为新版本；b 两月种子去重；s 重启复用版本号 ──
    insert_definition(nov, tag="a", version=1, revision=1, session_id="session-1",
                      valid_from=t(11, 30, 23, 50), name="Alpha", unit="V",
                      spec=json.loads(spec_json("a", semantic="Alpha")))
    insert_definition(nov, tag="b", version=1, revision=1, session_id="session-1",
                      valid_from=t(11, 30, 23, 50), name="Beta", unit="V",
                      spec=json.loads(spec_json("b", channel=1, semantic="Beta")))
    insert_definition(dec, tag="b", version=1, revision=1, session_id="session-1",
                      valid_from=t(12, 1, 0, 0), observed_at=t(11, 30, 23, 50),
                      name="Beta", unit="V",
                      spec=json.loads(spec_json("b", channel=1, semantic="Beta")))
    insert_definition(dec, tag="a", version=1, revision=1, session_id="session-1",
                      kind="removed", valid_from=t(12, 1, 0, 0, 25), name="Alpha", unit="V")
    insert_definition(dec, tag="a", version=2, revision=2, session_id="session-1",
                      valid_from=t(12, 1, 0, 0, 28), name="Alpha2", unit="V",
                      spec=json.loads(spec_json("a", feature="Vpp", channel=1,
                                                semantic="Alpha2")))
    # 同月重启：新会话的 version/revision 从 1 重新开始，但定义不同。
    insert_definition(nov, tag="s", version=1, revision=1, session_id="session-1",
                      valid_from=t(11, 30, 23, 50), name="Session One", unit="V",
                      spec=json.loads(spec_json("s", feature="Mean", channel=0,
                                                semantic="Session One")))
    insert_definition(dec, tag="s", version=1, revision=1, session_id="session-2",
                      valid_from=t(12, 1, 0, 0, 10), name="Session Two", unit="V",
                      spec=json.loads(spec_json("s", feature="Vpp", channel=1,
                                                semantic="Session Two", start_ms=1.0,
                                                end_ms=2.0)))

    def q(**kwargs):
        return {"invalid_reasons": {}, "plateau_exceeded": 0, **kwargs}

    # ── a：v1 在 11/30 23:59:00 起 3 个区间，12/1 00:00:05 起 4 个区间；v2 一个区间 ──
    insert_stat(nov, tag="a", tag_version=1, revision=1, segment_id="seg-1",
                start=base_nov, end=base_nov + 5, mean=1.0, std=0.5,
                min_value=0.2, min_at=base_nov + 1, max_value=1.8, max_at=base_nov + 3,
                valid_count=4, invalid_count=0, quality=q(), first_sample=base_nov + 0.2,
                last_sample=base_nov + 4.5)
    insert_stat(nov, tag="a", tag_version=1, revision=1, segment_id="seg-1",
                start=base_nov + 5, end=base_nov + 10, mean=3.0, std=1.0,
                min_value=1.5, min_at=base_nov + 6, max_value=5.0, max_at=base_nov + 8,
                valid_count=5, invalid_count=0, quality=q())
    insert_stat(nov, tag="a", tag_version=1, revision=1, segment_id="seg-1",
                start=base_nov + 10, end=base_nov + 15, mean=2.0, std=0.2,
                min_value=0.5, min_at=base_nov + 11, max_value=2.5, max_at=base_nov + 12,
                valid_count=3, invalid_count=0, gap_flags=2, quality=q())
    insert_stat(dec, tag="a", tag_version=1, revision=1, segment_id="seg-1",
                start=base_dec, end=base_dec + 5, mean=7.0, std=2.0,
                min_value=4.0, min_at=base_dec + 1, max_value=10.0, max_at=base_dec + 2.5,
                valid_count=6, invalid_count=0, quality=q())
    insert_stat(dec, tag="a", tag_version=1, revision=1, segment_id="seg-1",
                start=base_dec + 5, end=base_dec + 10, mean=9.0, std=1.0,
                min_value=8.0, min_at=base_dec + 5.5, max_value=10.5, max_at=base_dec + 9,
                valid_count=4, invalid_count=1,
                quality={"invalid_reasons": {"ratio_den": 1}, "plateau_exceeded": 2})
    insert_stat(dec, tag="a", tag_version=1, revision=1, segment_id="seg-1",
                start=base_dec + 10, end=base_dec + 15, valid_count=0, invalid_count=2,
                gap_flags=8, quality=q(invalid_reasons={"window_invalid": 2}),
                mean=None, std=None, min_value=None, min_at=None,
                max_value=None, max_at=None)
    insert_stat(dec, tag="a", tag_version=1, revision=1, segment_id="seg-1",
                start=base_dec + 15, end=base_dec + 20, mean=4.0, std=0.5,
                min_value=3.0, min_at=base_dec + 16, max_value=4.5, max_at=base_dec + 17,
                valid_count=2, invalid_count=0, quality=q())
    insert_stat(dec, tag="a", tag_version=2, revision=2, segment_id="seg-1",
                start=base_dec + 25, end=base_dec + 30, mean=6.0, std=0.5,
                min_value=5.0, min_at=base_dec + 26, max_value=7.0, max_at=base_dec + 27,
                valid_count=2, invalid_count=0, quality=q())

    # ── b：跨月两个区间 ──
    insert_stat(nov, tag="b", tag_version=1, revision=1, segment_id="seg-1",
                start=base_nov, end=base_nov + 5, mean=10.0, std=1.0,
                min_value=9.0, min_at=base_nov + 1, max_value=11.0, max_at=base_nov + 4,
                valid_count=2, invalid_count=0, quality=q())
    insert_stat(dec, tag="b", tag_version=1, revision=1, segment_id="seg-1",
                start=base_dec, end=base_dec + 5, mean=20.0, std=2.0,
                min_value=18.0, min_at=base_dec + 2, max_value=22.0, max_at=base_dec + 3,
                valid_count=3, invalid_count=0, quality=q())
    insert_stat(dec, tag="b", tag_version=1, revision=1, segment_id="seg-1",
                start=base_dec + 5, end=base_dec + 10, mean=30.0, std=3.0,
                min_value=27.0, min_at=base_dec + 6, max_value=33.0, max_at=base_dec + 8,
                valid_count=4, invalid_count=0, quality=q())

    # ── s：同月重启，同一 tag/version 号在 session-2 复用但定义不同 ──
    insert_stat(nov, tag="s", tag_version=1, revision=1, segment_id="seg-1",
                session_id="session-1", start=t(11, 30, 23, 59, 50),
                end=t(11, 30, 23, 59, 55), mean=1.5, std=0.1,
                min_value=1.4, min_at=t(11, 30, 23, 59, 51),
                max_value=1.6, max_at=t(11, 30, 23, 59, 52),
                valid_count=2, invalid_count=0, quality=q())
    insert_stat(dec, tag="s", tag_version=1, revision=1, segment_id="seg-2",
                session_id="session-2", start=t(12, 1, 0, 0, 10),
                end=t(12, 1, 0, 0, 15), mean=2.5, std=0.2,
                min_value=2.3, min_at=t(12, 1, 0, 0, 11),
                max_value=2.7, max_at=t(12, 1, 0, 0, 12),
                valid_count=3, invalid_count=0, quality=q())
    insert_stat(dec, tag="s", tag_version=1, revision=1, segment_id="seg-2",
                session_id="session-2", start=t(12, 1, 0, 0, 15),
                end=t(12, 1, 0, 0, 20), mean=3.5, std=0.2,
                min_value=3.3, min_at=t(12, 1, 0, 0, 16),
                max_value=3.7, max_at=t(12, 1, 0, 0, 17),
                valid_count=3, invalid_count=0, quality=q())

    # ── 缺口 ──
    insert_gap(nov, kind="sequence_gap", tag="a", start=base_nov + 11,
               end=base_nov + 12, observed_at=base_nov + 12, segment_id="seg-1",
               details={"expected": 3, "got": 5})
    insert_gap(nov, kind="acquisition_interrupt", tag=None, start=base_nov + 16,
               end=base_nov + 18, observed_at=base_nov + 18, segment_id="seg-1")
    insert_gap(dec, kind="no_samples", tag="a", start=base_dec + 10,
               end=base_dec + 15, observed_at=base_dec + 15, segment_id="seg-1")
    insert_gap(dec, kind="queue_drop", tag=None, start=base_dec + 11,
               end=base_dec + 12, observed_at=base_dec + 12, segment_id="seg-1",
               details={"dropped": 1})
    insert_gap(dec, kind="unknown_definition", tag="zzz", start=base_dec + 20,
               end=base_dec + 21, observed_at=base_dec + 21, segment_id="seg-1")

    # ── 反馈状态：w0 跨月连续 running 后 paused；w1 一直 paused 带目标信息 ──
    insert_feedback(nov, worker_id="w0", measurement_key="a", status="running",
                    preset_value=2.0, valid_from=t(11, 30, 23, 58),
                    valid_to=t(12, 1, 0, 0))
    insert_feedback(dec, worker_id="w0", measurement_key="a", status="running",
                    preset_value=2.0, valid_from=t(12, 1, 0, 0),
                    valid_to=t(12, 1, 0, 0, 20))
    insert_feedback(dec, worker_id="w0", measurement_key="a", status="paused",
                    preset_value=2.5, stop_reason="target_updated",
                    valid_from=t(12, 1, 0, 0, 20), valid_to=None)
    insert_feedback(nov, worker_id="w1", measurement_key="b", status="paused",
                    preset_value=5.0, stop_reason="error_trend", chain_type="ad9910",
                    target_info="192.0.2.10:3251", valid_from=t(11, 30, 23, 59, 30),
                    valid_to=t(12, 1, 0, 0))
    insert_feedback(dec, worker_id="w1", measurement_key="b", status="paused",
                    preset_value=5.0, stop_reason="error_trend", chain_type="ad9910",
                    target_info="192.0.2.10:3251", valid_from=t(12, 1, 0, 0),
                    valid_to=None)

    # ── 设备事件：健康→故障→恢复（代次变化）→健康 ──
    insert_device_event(nov, effective_from=t(11, 30, 23, 58), state="healthy",
                        source="art", generation=1)
    insert_device_event(nov, effective_from=t(11, 30, 23, 59, 30), state="error",
                        source="art", generation=1, message="driver timeout",
                        incident_id="inc-1", requires_attention=True,
                        recovery_attempt=1)
    insert_device_event(dec, effective_from=t(12, 1, 0, 0), state="recovering",
                        source="art", generation=1, recovery_attempt=1)
    insert_device_event(dec, effective_from=t(12, 1, 0, 0, 10), state="healthy",
                        source="art", generation=2)

    nov.commit()
    dec.commit()
    nov.close()
    dec.close()
    return {
        "directory": str(directory),
        "from": t(11, 30, 23, 58, 0),
        "to": t(12, 1, 0, 0, 35),
        "a_rows": 8, "b_rows": 3, "s_rows": 3,
    }


def _resolve_viewer_factory():
    """从公开查看器模块取得 Starlette 应用工厂（名称以最终实现为准，保持适配面集中）。"""
    from scope.history import viewer as viewer_module

    for name in ("create_history_app", "create_viewer_app", "build_history_app"):
        factory = getattr(viewer_module, name, None)
        if callable(factory):
            return factory
    raise AssertionError("scope.history.viewer 未提供公开的应用工厂")


def open_viewer(directory, static_dir, *, max_export_rows=None):
    """用真实只读查看器构造 TestClient；静态目录为临时假页面，不依赖前端构建。"""
    from starlette.testclient import TestClient

    static_dir = Path(static_dir)
    static_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "history.html").write_text(
        "<!doctype html><html><body>history test</body></html>", encoding="utf-8",
    )
    factory = _resolve_viewer_factory()
    kwargs = {"directory": str(directory), "static_dir": str(static_dir)}
    if max_export_rows is not None:
        kwargs["max_export_rows"] = max_export_rows
    try:
        app = factory(**kwargs)
    except TypeError:
        app = factory(str(directory))
    return TestClient(app, base_url="http://testserver")


def test_viewer_csv_row_limit_and_static_assets(tmp_path):
    """导出超限 413 JSON、未超限导出；静态入口缺失启动失败、命中入口与资源。"""
    from starlette.testclient import TestClient

    info = build_cross_month_fixture(tmp_path / "history")
    from_iso, to_iso_text = to_iso(info["from"]), to_iso(info["to"])

    # 静态入口缺失：构造查看器前明确失败（不启动服务）
    empty_static = tmp_path / "empty-dist"
    empty_static.mkdir()
    with pytest.raises(RuntimeError):
        _resolve_viewer_factory()(directory=info["directory"], static_dir=str(empty_static))

    # 公开工厂的测试用行上限：5 行
    static = tmp_path / "dist"
    static.mkdir()
    (static / "history.html").write_text(
        "<!doctype html><html><body>history test</body></html>", encoding="utf-8")
    (static / "assets").mkdir()
    (static / "assets" / "app.js").write_text("console.log('history');", encoding="utf-8")
    app = _resolve_viewer_factory()(
        directory=info["directory"], static_dir=str(static), max_export_rows=5)
    client = TestClient(app, base_url="http://testserver")

    over = client.get("/api/history/export.csv",
                      params={"from": from_iso, "to": to_iso_text, "tags": "a,b,s"})
    assert over.status_code == 413, (over.status_code, over.text[:300])
    assert over.headers.get("cache-control") == "no-store"
    body = over.json()
    assert body["ok"] is False and body["error_code"] == "export_too_large"
    assert body["message"]
    # 只导出 b（3 行）在 5 行上限内：成功且行数头正确
    ok = client.get("/api/history/export.csv",
                    params={"from": from_iso, "to": to_iso_text, "tags": "b"})
    assert ok.status_code == 200, ok.text[:300]
    assert ok.headers.get("x-history-row-count") == "3"
    assert len(list(csv_rows(ok))) - 1 == 3

    # 入口与静态资源
    index = client.get("/")
    assert index.status_code == 200 and "history test" in index.text
    assert index.headers.get("cache-control") == "no-store"
    assert client.get("/history.html").status_code == 200
    asset = client.get("/assets/app.js")
    assert asset.status_code == 200 and "console.log" in asset.text
    assert "javascript" in asset.headers.get("content-type", "")
    # 未知 API 路径 404 JSON；非法资源路径 404
    missing = client.get("/api/history/nope")
    assert missing.status_code == 404 and missing.json()["ok"] is False
    assert client.get("/assets/does-not-exist.js").status_code == 404
    # 非 GET 方法 405 JSON
    assert client.post("/api/history/export.csv").status_code == 405
    assert client.post("/api/history/export.csv").json()["ok"] is False

    # 独立 CLI：入口缺失时返回非零且在绑定端口前失败（--port 0 不应实际服务）
    from scope import history_viewer

    assert history_viewer.main([
        "--directory", info["directory"], "--static-dir", str(empty_static),
        "--host", "127.0.0.1", "--port", "0",
    ]) == 1
    # CLI：非回环监听地址被参数解析拒绝（退出码 2）
    assert history_viewer.main(["--host", "0.0.0.0"]) == 2
    parser = history_viewer.build_argument_parser()
    parsed = parser.parse_args(["--directory", str(info["directory"]), "--port", "0"])
    assert parsed.host == "127.0.0.1" and parsed.port == 0


# ── 配置边界（含默认值、非法配置、SettingsStore）────────────────────────


def test_history_config_defaults_and_validation(tmp_path):
    """history 配置默认值/非法值；validate_config_document 与 HistoryConfig 一致拒绝。"""
    import json

    from scope.config.settings import ConfigError, validate_config_document
    from scope.history.config import (
        HistoryConfig, history_config_from_document, validate_history_section,
    )

    # 默认值：enabled=True、5s/600s、默认目录为 ~/.digital_scope/history（仅计算，不创建）。
    defaults = HistoryConfig()
    assert defaults.enabled is True
    assert defaults.interval_seconds == 5.0
    assert defaults.flush_interval_seconds == 600.0
    assert Path(defaults.directory) == Path.home() / ".digital_scope" / "history"
    assert not (tmp_path / "unused").exists()

    # 合法：小数/不整除、未知字段保留、enabled False。
    doc = validate_config_document({
        "history": {"enabled": False, "directory": str(tmp_path / "h"),
                    "interval_seconds": 0.25, "flush_interval_seconds": 1.3,
                    "future_option": {"a": 1}},
    })
    assert doc["history"]["enabled"] is False
    assert doc["history"]["directory"] == str(tmp_path / "h")
    assert doc["history"]["interval_seconds"] == 0.25
    assert doc["history"]["flush_interval_seconds"] == 1.3
    assert doc["history"]["future_option"] == {"a": 1}
    config = history_config_from_document(doc)
    assert isinstance(config, HistoryConfig)
    assert config.enabled is False
    assert config.directory == str((tmp_path / "h").resolve())
    assert config.interval_seconds == 0.25 and config.flush_interval_seconds == 1.3
    assert not (tmp_path / "h").exists(), "解析历史配置不得创建目录"

    # 缺省字段：history={} → enabled True / 5 / 600；只给 history 段也接受。
    assert history_config_from_document({"history": {}}).enabled is True
    assert history_config_from_document({"history": {"enabled": True}}).interval_seconds == 5.0
    # 周期可为 int / 小数值；bool 不是数字。
    assert HistoryConfig(interval_seconds=3, flush_interval_seconds=2).interval_seconds == 3.0

    invalid_history = [
        "not-an-object",
        {"enabled": "true"},
        {"enabled": 1},
        {"enabled": None},
        {"directory": ""},
        {"directory": "   "},
        {"directory": 123},
        {"interval_seconds": 0},
        {"interval_seconds": -1},
        {"interval_seconds": True},
        {"interval_seconds": "5"},
        {"interval_seconds": float("inf")},
        {"interval_seconds": float("nan")},
        {"flush_interval_seconds": 0},
        {"flush_interval_seconds": -0.1},
        {"flush_interval_seconds": False},
        {"flush_interval_seconds": float("inf")},
    ]
    for section in invalid_history:
        with pytest.raises(ConfigError):
            validate_config_document({"history": section})
        with pytest.raises(ConfigError):
            validate_history_section(section)
        with pytest.raises(ConfigError):
            history_config_from_document({"history": section})
    # 直接构造 HistoryConfig 也不能绕过校验
    for kwargs in ({"enabled": "yes"}, {"directory": ""}, {"interval_seconds": 0},
                   {"flush_interval_seconds": float("inf")},
                   {"interval_seconds": True}):
        with pytest.raises(ConfigError):
            HistoryConfig(**kwargs)

    # 项目默认配置：写入 enabled/interval/flush，不写机器相关 directory。
    default_doc = json.loads(
        (Path(__file__).resolve().parents[1] / "config" / "default_config.json").read_text(
            encoding="utf-8"))
    assert default_doc["history"]["enabled"] is True
    assert default_doc["history"]["interval_seconds"] == 5
    assert default_doc["history"]["flush_interval_seconds"] == 600
    assert "directory" not in default_doc["history"]


def test_settings_store_loads_and_validates_history(tmp_path):
    """SettingsStore 读取 history：用户覆盖/缺省/非法配置抛 ConfigError，不创建目录。"""
    import json

    from scope.config.settings import ConfigError, SettingsStore
    from scope.history.config import history_config_from_document

    def write(path, payload):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    project = tmp_path / "project.json"
    user = tmp_path / "home" / "config.json"
    history_dir = tmp_path / "user-history"
    write(project, {"history": {"enabled": True, "interval_seconds": 5,
                                "flush_interval_seconds": 600}})
    store = SettingsStore(user_path=user, project_default_path=project)

    # 无用户文件：读项目默认 history，不创建目录/用户文件。
    result = store.load()
    config = history_config_from_document(result)
    assert config.enabled is True and config.interval_seconds == 5.0
    assert not user.exists() and not history_dir.exists()

    # 用户显式 history 覆盖项目默认（含未知字段保留），且读取不创建历史目录。
    write(user, {"history": {"enabled": False, "directory": str(history_dir),
                             "interval_seconds": 0.5, "flush_interval_seconds": 2.5,
                             "custom": "keep"}})
    result = store.load()
    assert result["config"]["history"]["custom"] == "keep"
    config = history_config_from_document(result)
    assert config.enabled is False
    assert config.directory == str(history_dir.resolve())
    assert config.interval_seconds == 0.5 and config.flush_interval_seconds == 2.5
    assert not history_dir.exists()

    # 用户文件 history 非法：加载即 ConfigError（main 会捕获并禁用记录）。
    write(user, {"history": {"interval_seconds": -1}})
    with pytest.raises(ConfigError):
        store.load()
    write(user, {"history": {"directory": ""}})
    with pytest.raises(ConfigError):
        store.load()
    # 用户显式 history 为空对象：使用缺省（enabled True、默认目录、5/600）。
    write(user, {"history": {}})
    config = history_config_from_document(store.load())
    assert config.enabled is True and config.interval_seconds == 5.0
    assert config.flush_interval_seconds == 600.0


def test_application_requires_explicit_history_config(tmp_path, monkeypatch):
    """ScopeApplication 未显式传 history_config 时默认禁用，不读取/创建用户历史目录。"""
    from scope.application import ScopeApplication
    from scope.io.feedback_worker import FeedbackWorker

    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice",
                        Mock(side_effect=AssertionError("不得构造 ART")))
    monkeypatch.setattr(FeedbackWorker, "_create_sender",
                        Mock(side_effect=AssertionError("不得创建 sender")))
    default_history = Path.home() / ".digital_scope" / "history"
    existed_before = default_history.exists()
    entries_before = set(default_history.iterdir()) if default_history.is_dir() else set()
    baseline_threads = set(_thread_names())

    app = ScopeApplication(mock=False, rpyc_enabled=False,
                           diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"))
    try:
        app.start()
        status = history_status(app)
        assert status["enabled"] is False
        assert status["running"] is False
        assert isinstance(status["reason"], str) and status["reason"]
        assert status["reason"] in {"not_configured", "disabled"}
        assert not _new_history_threads(baseline_threads), (
            "未显式配置时不应启动历史记录/写盘线程", _new_history_threads(baseline_threads))
        # 默认禁用不影响实时入口：state 可读、设备仍为 stopped。
        state = app.authoritative_state()
        assert state["device_status"].state == "stopped"
        assert history_status(app)["enabled"] is False
    finally:
        app.stop()
    existed_after = default_history.exists()
    entries_after = set(default_history.iterdir()) if default_history.is_dir() else set()
    assert (existed_before, entries_before) == (existed_after, entries_after), (
        "未显式配置时 ScopeApplication 不得触碰 ~/.digital_scope/history")
    _wait_history_threads_exit(baseline=baseline_threads)


# ── 定义切换/无关 tag 改版/删除重建/Ratio 来源变化 ──────────────────────


def test_definition_switch_and_unrelated_tag_revision(tmp_path, monkeypatch):
    """区间内定义切换切分旧/新版本；无关 tag 改版不拆本路统计、不丢归属。"""
    from scope.runtime.measurement_spec import MeasurementSpec

    interval = 3.0
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=0.2) as env:
        app = env.app
        _wait_recorder_ready(app)
        publish_device(app, state="healthy", generation=1)
        keep = MeasurementSpec(tag="keep", channel=0, feature="Mean", semantic="Keep")
        change_v1 = MeasurementSpec(tag="change", channel=0, feature="Mean",
                                    semantic="Change One")
        change_v2 = MeasurementSpec(tag="change", channel=0, feature="Vpp", end_ms=5.0,
                                    semantic="Change Two")
        other_v1 = MeasurementSpec(tag="other", channel=1, feature="Mean",
                                   semantic="Other One")
        other_v2 = MeasurementSpec(tag="other", channel=1, feature="Vpp",
                                   semantic="Other Two")
        s1 = set_specs(app, [keep, change_v1, other_v1])
        assert s1.revision == 1 and dict(s1.tag_versions) == {
            "keep": 1, "change": 1, "other": 1}
        _settle()
        base_wall = env.clock.wall()
        boundary = math.floor(base_wall / interval) * interval
        t0 = env.clock.mono()
        publish_fitted(app, seq=1, values={"keep": 10.0, "change": 100.0, "other": 1.0},
                       acquired_at=t0, revision=1)
        publish_fitted(app, seq=2, values={"keep": 20.0, "change": 200.0, "other": 2.0},
                       acquired_at=t0 + 0.02, revision=1)
        _settle(0.04)
        env.clock.advance(0.05)

        # 仅 change 改版：revision 变为 2，keep/other 的 tag_version 保持 1。
        s2 = set_specs(app, [keep, change_v2, other_v1])
        assert s2.revision == 2 and dict(s2.tag_versions) == {
            "keep": 1, "change": 2, "other": 1}
        _settle()
        env.clock.advance(0.05)
        t1 = env.clock.mono()
        publish_fitted(app, seq=3, values={"keep": 30.0, "change": 300.0, "other": 3.0},
                       acquired_at=t1, revision=2)

        # 仅 other 改版：revision 变为 3，keep 仍为 1、change 仍为 2；
        # 核心的 tag_version 取发生改动的 revision（other → 3），不是每路自增序号。
        _settle(0.04)
        env.clock.advance(0.05)
        s3 = set_specs(app, [keep, change_v2, other_v2])
        assert s3.revision == 3 and dict(s3.tag_versions) == {
            "keep": 1, "change": 2, "other": 3}
        _settle()
        env.clock.advance(0.05)
        t2 = env.clock.mono()
        publish_fitted(app, seq=4, values={"keep": 40.0, "change": 400.0, "other": 4.0},
                       acquired_at=t2, revision=3)
        _settle(0.04)
        end_phase = env.clock.wall() - boundary
        assert end_phase < interval - 0.2, f"场景跨越了区间边界: phase={end_phase}"

    client = open_viewer(env.directory, tmp_path / "dist")
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(boundary), "to": to_iso(boundary + interval),
                       "tags": "keep,change,other"})
    series = {item["tag"]: item for item in body["items"]}
    assert set(series) == {"keep", "change", "other"}

    # keep：revision 从 1→2→3 递增，但 tag_version 不变、定义未变 → 单行 4 个样本。
    keep_item = series["keep"]
    assert len(keep_item["points"]) == 1, (
        "无关 tag 改版导致 keep 被拆分", keep_item["points"])
    keep_point = keep_item["points"][0]
    expected_keep = ref_mean_std([10.0, 20.0, 30.0, 40.0])
    assert keep_point["valid_count"] == 4 and keep_point["merged_count"] == 1
    assert math.isclose(keep_point["mean"], expected_keep[0], rel_tol=1e-12)
    assert math.isclose(keep_point["std"], expected_keep[1], rel_tol=1e-12)
    assert keep_point["min"] == 10.0 and keep_point["max"] == 40.0
    assert keep_point["tag_version"] == 1
    keep_defs = {(d["session_id"], d["version"]): d for d in keep_item["definitions"]}
    assert len(keep_defs) == 1
    keep_def = next(iter(keep_defs.values()))
    assert keep_def["name"] == "Keep" and keep_def["feature"] == "Mean"
    assert keep_def["revision"] == 1
    assert keep_point["session_id"] == keep_def["session_id"]
    # 该路只有一个版本定义事件（revision 2/3 只是帧版本，不要求独立定义事件）。
    assert keep_point["revision"] >= 1

    # change：v1 两样本 [100,200]，v2 两样本 [300,400]；v2 不因 other 改版（rev3）拆分。
    change_item = series["change"]
    change_points = sorted(change_item["points"], key=lambda p: p["tag_version"])
    assert [p["tag_version"] for p in change_points] == [1, 2]
    assert [p["valid_count"] for p in change_points] == [2, 2]
    exp1 = ref_mean_std([100.0, 200.0])
    exp2 = ref_mean_std([300.0, 400.0])
    for point, expected in zip(change_points, (exp1, exp2)):
        assert math.isclose(point["mean"], expected[0], rel_tol=1e-12)
        assert math.isclose(point["std"], expected[1], rel_tol=1e-12)
    change_defs = {(d["session_id"], d["version"]): d for d in change_item["definitions"]}
    assert len(change_defs) == 2
    c1 = change_defs[(change_points[0]["session_id"], 1)]
    c2 = change_defs[(change_points[1]["session_id"], 2)]
    assert c1["name"] == "Change One" and c1["feature"] == "Mean"
    assert c2["name"] == "Change Two" and c2["feature"] == "Vpp"
    assert c2["end_ms"] == 5.0
    assert c1["valid_to_utc"] is not None
    assert iso_to_epoch(c1["valid_to_utc"]) <= iso_to_epoch(c2["valid_from_utc"]) + 1e-6
    # 定义切换点位于第三帧之前；旧行结束时间接近切换时刻而非区间结束。
    old_end = iso_to_epoch(change_points[0]["end_utc"])
    new_start = iso_to_epoch(change_points[1]["start_utc"])
    assert abs(old_end - new_start) < 1e-6
    assert boundary < old_end < boundary + interval

    # other：v1（tag_version 1）三样本 [1,2,3]，v2（tag_version 3）一样本 [4]；
    # v1 不因 change 改版（rev2）而拆分。
    other_item = series["other"]
    other_points = sorted(other_item["points"], key=lambda p: p["tag_version"])
    assert [p["tag_version"] for p in other_points] == [1, 3]
    assert [p["revision"] for p in other_points] == [1, 3]
    assert [p["valid_count"] for p in other_points] == [3, 1]
    exp_other1 = ref_mean_std([1.0, 2.0, 3.0])
    assert math.isclose(other_points[0]["mean"], exp_other1[0], rel_tol=1e-12)
    assert math.isclose(other_points[0]["std"], exp_other1[1], rel_tol=1e-12)
    assert other_points[1]["mean"] == 4.0 and other_points[1]["std"] == 0.0
    other_defs = {(d["session_id"], d["version"]): d for d in other_item["definitions"]}
    assert len(other_defs) == 2
    assert other_defs[(other_points[0]["session_id"], 1)]["name"] == "Other One"
    assert other_defs[(other_points[1]["session_id"], 3)]["name"] == "Other Two"
    assert other_defs[(other_points[1]["session_id"], 3)]["feature"] == "Vpp"
    # 所有点均可通过 (session_id, tag, tag_version) 唯一关联定义；revision 仅追溯。
    for item in series.values():
        defs = {(d["session_id"], d["version"]): d for d in item["definitions"]}
        for point in item["points"]:
            assert (point["session_id"], point["tag_version"]) in defs
            assert point["revision"] >= defs[(point["session_id"], point["tag_version"])]["revision"]


def test_delete_recreate_and_ratio_source_change(tmp_path, monkeypatch):
    """删除/同名重建得新版本；Ratio 来源变化换版本；缺源帧计无效且不丢归属。"""
    from scope.runtime.measurement_spec import MeasurementSpec

    interval = 4.0
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=0.2) as env:
        app = env.app
        _wait_recorder_ready(app)
        publish_device(app, state="healthy", generation=1)
        a_mean = MeasurementSpec(tag="a", channel=0, feature="Mean", semantic="A mean")
        b_mean = MeasurementSpec(tag="b", channel=1, feature="Mean", semantic="B mean")
        b_vpp = MeasurementSpec(tag="b", channel=1, feature="Vpp", semantic="B vpp")
        a_vpp = MeasurementSpec(tag="a", channel=1, feature="Vpp", semantic="A vpp")
        ratio = MeasurementSpec(tag="r", feature="Ratio", numerator_tag="a",
                                denominator_tag="b", semantic="A over B")
        s1 = set_specs(app, [a_mean, b_mean, ratio])
        assert dict(s1.tag_versions) == {"a": 1, "b": 1, "r": 1}
        _settle()
        base_wall = env.clock.wall()
        boundary = math.floor(base_wall / interval) * interval
        t0 = env.clock.mono()
        publish_fitted(app, seq=1, values={"a": 2.0, "b": 4.0, "r": 0.5},
                       acquired_at=t0, revision=1)
        publish_fitted(app, seq=2, values={"a": 4.0, "b": 4.0, "r": 1.0},
                       acquired_at=t0 + 0.02, revision=1)
        _settle(0.04)
        env.clock.advance(0.05)

        # 改 b 的定义：b 换版本，Ratio 来源变化 → r 也换版本；a 不变。
        s2 = set_specs(app, [a_mean, b_vpp, ratio])
        assert s2.revision == 2 and dict(s2.tag_versions) == {"a": 1, "b": 2, "r": 2}
        _settle()
        env.clock.advance(0.05)
        t1 = env.clock.mono()
        publish_fitted(app, seq=3, values={"a": 6.0, "b": 2.0, "r": 3.0},
                       acquired_at=t1, revision=2)
        publish_fitted(app, seq=4, values={"a": 8.0, "b": 2.0, "r": 4.0},
                       acquired_at=t1 + 0.02, revision=2)
        _settle(0.04)
        env.clock.advance(0.05)

        # 删除 a（Ratio 的分子来源）：a 发 removed；r 因来源变化再换版本，帧中无 a/r 有效值。
        s3 = set_specs(app, [b_vpp, ratio])
        assert s3.revision == 3 and dict(s3.tag_versions) == {"b": 2, "r": 3}
        _settle()
        env.clock.advance(0.05)
        t2 = env.clock.mono()
        publish_fitted(app, seq=5, values={"b": 3.0},
                       invalid={"r": "分子测量 'a' 本帧无有效值"},
                       acquired_at=t2, revision=3)
        _settle(0.04)
        env.clock.advance(0.05)

        # 同名重建 a（新定义）→ 必须取得新 tag_version（4），而非复用旧 1；r 也随之换版本。
        s4 = set_specs(app, [a_vpp, b_vpp, ratio])
        assert s4.revision == 4
        assert dict(s4.tag_versions) == {"a": 4, "b": 2, "r": 4}
        _settle()
        env.clock.advance(0.05)
        t3 = env.clock.mono()
        publish_fitted(app, seq=6, values={"a": 10.0, "b": 2.0, "r": 5.0},
                       acquired_at=t3, revision=4)
        publish_fitted(app, seq=7, values={"a": 12.0, "b": 2.0, "r": 6.0},
                       acquired_at=t3 + 0.02, revision=4)
        _settle(0.04)
        env.clock.advance(0.05)

        # 删除 r：不影响 a/b 的版本与当前行。
        s5 = set_specs(app, [a_vpp, b_vpp])
        assert s5.revision == 5 and dict(s5.tag_versions) == {"a": 4, "b": 2}
        _settle()
        env.clock.advance(0.05)
        t4 = env.clock.mono()
        publish_fitted(app, seq=8, values={"a": 14.0, "b": 2.0},
                       acquired_at=t4, revision=5)
        _settle(0.04)
        assert env.clock.wall() - boundary < interval - 0.15, "场景跨越了区间边界"

    client = open_viewer(env.directory, tmp_path / "dist")
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(boundary), "to": to_iso(boundary + interval),
                       "tags": "a,b,r"})
    series = {item["tag"]: item for item in body["items"]}

    # a：v1 四样本 [2,4,6,8]（删除前 b 改版不影响 a），重建 v4 三样本 [10,12,14]。
    a_points = sorted(series["a"]["points"], key=lambda p: p["tag_version"])
    assert [p["tag_version"] for p in a_points] == [1, 4], a_points
    assert [p["valid_count"] for p in a_points] == [4, 3]
    exp_a1 = ref_mean_std([2.0, 4.0, 6.0, 8.0])
    exp_a4 = ref_mean_std([10.0, 12.0, 14.0])
    assert math.isclose(a_points[0]["mean"], exp_a1[0], rel_tol=1e-12)
    assert math.isclose(a_points[0]["std"], exp_a1[1], rel_tol=1e-12)
    assert math.isclose(a_points[1]["mean"], exp_a4[0], rel_tol=1e-12)
    assert math.isclose(a_points[1]["std"], exp_a4[1], rel_tol=1e-12)
    a_defs = {(d["session_id"], d["version"]): d for d in series["a"]["definitions"]}
    assert set(a_defs) == {(a_points[0]["session_id"], 1), (a_points[0]["session_id"], 4)}
    assert a_defs[(a_points[0]["session_id"], 1)]["name"] == "A mean"
    assert a_defs[(a_points[0]["session_id"], 4)]["name"] == "A vpp"
    assert a_defs[(a_points[0]["session_id"], 4)]["feature"] == "Vpp"
    # 删除后 v1 定义有结束时间；重建 v4 在删除之后生效。
    assert a_defs[(a_points[0]["session_id"], 1)]["valid_to_utc"] is not None
    assert iso_to_epoch(a_defs[(a_points[0]["session_id"], 4)]["valid_from_utc"]) >= \
        iso_to_epoch(a_defs[(a_points[0]["session_id"], 1)]["valid_to_utc"]) - 1e-6

    # b：v1 [4,4]；v2 跨 rev2→rev5 的六样本 [2,2,3,2,2,2]，不因 a/r 删除或改版拆分。
    b_points = sorted(series["b"]["points"], key=lambda p: p["tag_version"])
    assert [p["tag_version"] for p in b_points] == [1, 2]
    assert [p["valid_count"] for p in b_points] == [2, 6]
    exp_b2 = ref_mean_std([2.0, 2.0, 3.0, 2.0, 2.0, 2.0])
    assert b_points[0]["mean"] == 4.0 and b_points[0]["std"] == 0.0
    assert math.isclose(b_points[1]["mean"], exp_b2[0], rel_tol=1e-12)
    assert math.isclose(b_points[1]["std"], exp_b2[1], rel_tol=1e-12)
    b_defs = {(d["session_id"], d["version"]): d for d in series["b"]["definitions"]}
    assert b_defs[(b_points[0]["session_id"], 1)]["name"] == "B mean"
    assert b_defs[(b_points[0]["session_id"], 2)]["name"] == "B vpp"

    # r：v1 [0.5,1.0]、v2 [3.0,4.0]、v3 仅无效样本（null 数值、invalid_count=1）、v4 [5.0,6.0]。
    r_points = sorted(series["r"]["points"], key=lambda p: p["tag_version"])
    assert [p["tag_version"] for p in r_points] == [1, 2, 3, 4], r_points
    assert [p["valid_count"] for p in r_points] == [2, 2, 0, 2]
    assert [p["invalid_count"] for p in r_points] == [0, 0, 1, 0]
    exp_r1 = ref_mean_std([0.5, 1.0])
    exp_r2 = ref_mean_std([3.0, 4.0])
    exp_r4 = ref_mean_std([5.0, 6.0])
    for point, expected in zip((r_points[0], r_points[1], r_points[3]),
                               (exp_r1, exp_r2, exp_r4)):
        assert math.isclose(point["mean"], expected[0], rel_tol=1e-12)
        assert math.isclose(point["std"], expected[1], rel_tol=1e-12)
    missing = r_points[2]
    for field in ("mean", "std", "min", "min_at_utc", "max", "max_at_utc"):
        assert missing[field] is None, (field, missing[field])
    assert missing["quality"]["invalid_reasons"].get("分子测量 'a' 本帧无有效值") == 1
    r_defs = {(d["session_id"], d["version"]): d for d in series["r"]["definitions"]}
    assert {v for _, v in r_defs} == {1, 2, 3, 4}
    for version in (1, 2, 3, 4):
        definition = r_defs[(r_points[0]["session_id"], version)]
        assert definition["feature"] == "Ratio"
        assert definition["numerator_tag"] == "a" and definition["denominator_tag"] == "b"
        assert definition["unit"] == ""
    # 所有点按 (session_id, tag, tag_version) 关联定义
    for item in series.values():
        defs = {(d["session_id"], d["version"]): d for d in item["definitions"]}
        for point in item["points"]:
            assert (point["session_id"], point["tag_version"]) in defs


def test_same_month_restart_same_version_attribution(tmp_path, monkeypatch):
    """同月重启：revision/tag_version 从 1 重来，同号不同定义/相同定义都保留并正确归属。"""
    from scope.runtime.measurement_spec import MeasurementSpec

    shared = tmp_path / "shared-history"
    interval = 4.0

    # ── 会话 1 ──
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=0.2,
                              directory=shared) as env1:
        app1 = env1.app
        _wait_recorder_ready(app1)
        publish_device(app1, state="healthy", generation=1)
        s1 = set_specs(app1, [
            MeasurementSpec(tag="same", channel=0, feature="Mean", semantic="Same One"),
            MeasurementSpec(tag="stable", channel=0, feature="Mean", semantic="Stable"),
            MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="Sig One"),
        ])
        assert s1.revision == 1 and dict(s1.tag_versions) == {
            "same": 1, "stable": 1, "sig": 1}
        _settle()
        env1.clock.advance(0.05)
        boundary = math.floor(env1.clock.wall() / interval) * interval
        t0 = env1.clock.mono()
        publish_fitted(app1, seq=1, values={"same": 10.0, "stable": 100.0, "sig": 1.0},
                       acquired_at=t0, revision=1)
        publish_fitted(app1, seq=2, values={"same": 20.0, "stable": 200.0, "sig": 2.0},
                       acquired_at=t0 + 0.02, revision=1)
        _settle(0.05)
        env1.clock.advance(0.05)  # 让退出封存点晚于首帧，尾段区间非零长

    # ── 会话 2：同一历史目录、同一 UTC 月；新 session；版本号从 1 重新开始 ──
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=0.2,
                              directory=shared) as env2:
        app2 = env2.app
        _wait_recorder_ready(app2)
        publish_device(app2, state="healthy", generation=1)
        s2 = set_specs(app2, [
            MeasurementSpec(tag="same", channel=1, feature="Vpp", semantic="Same Two"),
            MeasurementSpec(tag="stable", channel=0, feature="Mean", semantic="Stable"),
            MeasurementSpec(tag="sig", channel=1, feature="Vpp", semantic="Sig Two"),
        ])
        assert s2.revision == 1 and dict(s2.tag_versions) == {
            "same": 1, "stable": 1, "sig": 1}
        _settle()
        env2.clock.advance(0.05)
        t1 = env2.clock.mono()
        publish_fitted(app2, seq=1, values={"same": 30.0, "stable": 300.0, "sig": 3.0},
                       acquired_at=t1, revision=1)
        publish_fitted(app2, seq=2, values={"same": 40.0, "stable": 400.0, "sig": 4.0},
                       acquired_at=t1 + 0.02, revision=1)
        _settle(0.05)
        env2.clock.advance(0.3)  # 越过 flush 周期（0.2s）触发提交，不睡真实时间
        # 重启后的新会话沿用已有月库并成功提交（定义/设备等首批即可见）。
        _wait_commit(app2, timeout=6.0, message="重启后批次提交")
        status2 = history_status(app2)
        assert status2["last_commit_utc"], "重启后应沿用已有月库并成功提交"
        assert status2["consecutive_failures"] == 0

    # 月库只有一个（同月），包含两个会话的数据，无覆盖/冲突
    month_files = sorted(p.name for p in Path(shared).glob("history-*.db"))
    assert len(month_files) == 1, month_files
    client = open_viewer(shared, tmp_path / "dist")
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(boundary), "to": to_iso(boundary + interval * 2),
                       "tags": "same,stable,sig"})
    series = {item["tag"]: item for item in body["items"]}
    assert set(series) == {"same", "stable", "sig"}
    assert body["feedback"] == []  # 未创建反馈 worker
    # 三个 tag 各 2 行（每会话一行），共 6 行；两个会话 session_id 不同。
    all_sessions = set()
    for tag, item in series.items():
        points = item["points"]
        assert len(points) == 2, (tag, points)
        points = sorted(points, key=lambda p: iso_to_epoch(p["start_utc"]))
        sessions = [p["session_id"] for p in points]
        assert sessions[0] != sessions[1] and all(sessions), (tag, sessions)
        assert points[0]["segment_id"] != points[1]["segment_id"], (
            "重启后新会话应使用新 segment_id", tag)
        all_sessions.update(sessions)
        assert [p["tag_version"] for p in points] == [1, 1]
        assert [p["revision"] for p in points] == [1, 1]
        assert [p["valid_count"] for p in points] == [2, 2]
    assert len(all_sessions) == 2
    # 每次会话的 tag/version 号都从 1 开始，但没有丢失定义：每路有 2 条定义（按 session 区分）。
    for tag in ("same", "stable", "sig"):
        item = series[tag]
        defs = {(d["session_id"], d["version"]): d for d in item["definitions"]}
        assert len(defs) == 2, (tag, item["definitions"])
        assert {v for _, v in defs} == {1}
        assert {s for s, _ in defs} == all_sessions
        points = sorted(item["points"], key=lambda p: iso_to_epoch(p["start_utc"]))
        for point in points:
            assert (point["session_id"], point["tag_version"]) in defs, (
                f"{tag} 点按 (session_id, tag_version) 无法唯一定位定义", point)
    # same：同号不同定义，各自归属正确
    same_defs = {(d["session_id"], d["version"]): d for d in series["same"]["definitions"]}
    same_points = sorted(series["same"]["points"], key=lambda p: iso_to_epoch(p["start_utc"]))
    d_first = same_defs[(same_points[0]["session_id"], 1)]
    d_second = same_defs[(same_points[1]["session_id"], 1)]
    assert d_first["name"] == "Same One" and d_first["feature"] == "Mean"
    assert d_first["channel"] == 0 and d_first["revision"] == 1
    assert d_second["name"] == "Same Two" and d_second["feature"] == "Vpp"
    assert d_second["channel"] == 1 and d_second["revision"] == 1
    assert d_first["session_id"] != d_second["session_id"]
    # 数值不跨会话混合：会话 1 [10,20]，会话 2 [30,40]。
    assert math.isclose(same_points[0]["mean"], 15.0) and same_points[0]["std"] == 5.0
    assert math.isclose(same_points[1]["mean"], 35.0) and same_points[1]["std"] == 5.0
    # stable：同号且定义相同 → 两会话各有定义与统计行，数值不混合 [100,200] vs [300,400]。
    stable_points = sorted(series["stable"]["points"], key=lambda p: iso_to_epoch(p["start_utc"]))
    assert math.isclose(stable_points[0]["mean"], 150.0)
    assert math.isclose(stable_points[1]["mean"], 350.0)
    stable_defs = series["stable"]["definitions"]
    assert len(stable_defs) == 2
    assert all(d["name"] == "Stable" and d["feature"] == "Mean" for d in stable_defs)
    # sig：同号不同定义（Mean vs Vpp，ch0 vs ch1），数值与定义均不串会话。
    sig_defs = {(d["session_id"], d["version"]): d for d in series["sig"]["definitions"]}
    sig_points = sorted(series["sig"]["points"], key=lambda p: iso_to_epoch(p["start_utc"]))
    assert sig_defs[(sig_points[0]["session_id"], 1)]["name"] == "Sig One"
    assert sig_defs[(sig_points[0]["session_id"], 1)]["feature"] == "Mean"
    assert sig_defs[(sig_points[1]["session_id"], 1)]["name"] == "Sig Two"
    assert sig_defs[(sig_points[1]["session_id"], 1)]["feature"] == "Vpp"
    assert math.isclose(sig_points[0]["mean"], 1.5)
    assert math.isclose(sig_points[1]["mean"], 3.5)


def test_no_subscription_ratio_and_shared_workers(tmp_path, monkeypatch):
    """无订阅测量与 Ratio 自动记录；多 Worker 共用一路只存一份；暂停反馈仍记录。"""
    from scope.runtime.measurement_spec import MeasurementSpec

    interval = 3.0
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=0.2) as env:
        app = env.app
        _wait_recorder_ready(app)
        publish_device(app, state="healthy", generation=1)
        s1 = set_specs(app, [
            MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="Sig"),
            MeasurementSpec(tag="den", channel=1, feature="Mean", semantic="Den"),
            MeasurementSpec(tag="ratio_ab", feature="Ratio", numerator_tag="sig",
                            denominator_tag="den", semantic="Ratio"),
        ])
        assert dict(s1.tag_versions) == {"sig": 1, "den": 1, "ratio_ab": 1}
        _settle()
        boundary = math.floor(env.clock.wall() / interval) * interval
        t0 = env.clock.mono()
        # 此时尚未创建任何反馈 worker：无订阅测量与 Ratio 仍必须记录。
        publish_fitted(app, seq=1, values={"sig": 2.0, "den": 1.0, "ratio_ab": 2.0},
                       acquired_at=t0, revision=1)
        publish_fitted(app, seq=2, values={"sig": 4.0, "den": 2.0, "ratio_ab": 2.0},
                       acquired_at=t0 + 0.02, revision=1)
        _settle(0.05)
        env.clock.advance(0.05)

        # 两个 worker 共用 sig：统计只能存一份。
        _add_worker(app, "w0", "sig", preset=2.0)
        _add_worker(app, "w1", "sig", preset=3.0)

        def two_workers():
            snapshot = app.authoritative_state().get("feedback_status")
            return snapshot is not None and {w.worker_id for w in snapshot.workers} == {
                "w0", "w1"}

        _wait_until(two_workers, timeout=6.0, message="两个反馈 worker 进入状态快照")
        _settle(0.06)
        env.clock.advance(0.05)
        _feedback_command(app, "pause", "w0")

        def w0_paused():
            snapshot = app.authoritative_state().get("feedback_status")
            return snapshot is not None and any(
                w.worker_id == "w0" and w.status == "paused" for w in snapshot.workers)

        _wait_until(w0_paused, timeout=6.0, message="w0 进入 paused")
        _settle(0.06)
        env.clock.advance(0.05)
        t1 = env.clock.mono()
        # 暂停反馈后继续发布有效帧：测量仍记录。
        publish_fitted(app, seq=3, values={"sig": 6.0, "den": 2.0, "ratio_ab": 3.0},
                       acquired_at=t1, revision=1)
        publish_fitted(app, seq=4, values={"sig": 8.0, "den": 2.0, "ratio_ab": 4.0},
                       acquired_at=t1 + 0.02, revision=1)
        _settle(0.06)
        env.clock.advance(0.05)
        assert env.clock.wall() - boundary < interval - 0.15, "场景跨越了区间边界"

    client = open_viewer(env.directory, tmp_path / "dist")
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(boundary), "to": to_iso(boundary + interval),
                       "tags": "sig,den,ratio_ab"})
    series = {item["tag"]: item for item in body["items"]}
    sig_points = series["sig"]["points"]
    assert len(sig_points) == 1, ("多 worker 共用一路不应产生多份统计", sig_points)
    sig_point = sig_points[0]
    assert sig_point["valid_count"] == 4, "共用同一测量的两个 worker 不应使计数翻倍"
    exp_sig = ref_mean_std([2.0, 4.0, 6.0, 8.0])
    assert math.isclose(sig_point["mean"], exp_sig[0], rel_tol=1e-12)
    assert math.isclose(sig_point["std"], exp_sig[1], rel_tol=1e-12)
    # 暂停 w0 后发布的 6.0/8.0 仍进入统计
    assert sig_point["min"] == 2.0 and sig_point["max"] == 8.0

    ratio_points = series["ratio_ab"]["points"]
    assert len(ratio_points) == 1
    assert ratio_points[0]["valid_count"] == 4
    assert ratio_points[0]["mean"] == 2.75
    den_point = series["den"]["points"][0]
    assert den_point["valid_count"] == 4
    assert den_point["mean"] == 1.75

    # 反馈上下文：两个 worker 各自状态区间，共用 sig；暂停状态可见。
    feedback = body["feedback"]
    assert {f["worker_id"] for f in feedback} == {"w0", "w1"}
    for entry in feedback:
        assert entry["measurement_key"] == "sig"
        assert entry["chain_type"] == "none" and entry["target_info"] == ""
    w0_states = sorted([f for f in feedback if f["worker_id"] == "w0"],
                       key=lambda f: iso_to_epoch(f["valid_from_utc"]))
    assert w0_states[-1]["status"] == "paused", w0_states
    assert w0_states[0]["preset_value"] == 2.0
    # 暂停段在退出时封口（真实退出时刻晚于暂停但早于查询终点）；查询范围裁剪到 to。
    paused_from = iso_to_epoch(w0_states[-1]["valid_from_utc"])
    paused_to = iso_to_epoch(w0_states[-1]["valid_to_utc"])
    assert paused_from < paused_to <= boundary + interval + 1e-6, w0_states[-1]
    w1_states = [f for f in feedback if f["worker_id"] == "w1"]
    assert all(f["preset_value"] == 3.0 for f in w1_states)


def test_feedback_context_and_no_frame_commit(tmp_path, monkeypatch):
    """反馈设定值/暂停变化在无新帧时仍提交；退出尾段不丢反馈；不重填旧测量值。"""
    from scope.runtime.measurement_spec import MeasurementSpec

    interval, flush = 0.6, 0.15
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=flush) as env:
        app = env.app
        _wait_recorder_ready(app)
        publish_device(app, state="healthy", generation=1)
        set_specs(app, [MeasurementSpec(tag="sig", channel=0, feature="Mean",
                                        semantic="Sig")])
        _settle()
        boundary = math.floor(env.clock.wall() / interval) * interval
        publish_fitted(app, seq=1, values={"sig": 5.0},
                       acquired_at=env.clock.mono(), revision=1)
        _settle(0.05)
        env.clock.advance(flush)
        _add_worker(app, "w0", "sig", preset=2.0)

        def snapshot_worker():
            snapshot = app.authoritative_state().get("feedback_status")
            if snapshot is None:
                return None
            for worker in snapshot.workers:
                if worker.worker_id == "w0":
                    return worker
            return None

        _wait_until(lambda: snapshot_worker() is not None, timeout=6.0,
                    message="w0 首次进入状态快照")
        _settle(0.06)
        env.clock.advance(flush)
        # 等待一次提交（可能只含首帧与初始反馈状态）
        _wait_commit(app, timeout=6.0, message="首帧提交")
        # 修改设定值：不改 PID 增益，仅 preset_value
        _feedback_command(app, "set_setpoint", "w0", setpoint=4.5)
        _wait_until(lambda: snapshot_worker() is not None
                    and snapshot_worker().preset_value == 4.5, timeout=6.0,
                    message="w0 设定值更新为 4.5")
        _settle(0.06)
        env.clock.advance(flush)
        changed_wall = env.clock.wall()
        _feedback_command(app, "pause", "w0")
        _wait_until(lambda: snapshot_worker() is not None
                    and snapshot_worker().status == "paused", timeout=6.0,
                    message="w0 进入 paused")
        _settle(0.06)
        pause_wall = env.clock.wall()
        env.clock.advance(flush + 0.05)  # 无新帧也由注入时钟推进触发提交
        # 此后不发布任何帧；必须仍有时刻晚于暂停观察时间的提交出现。
        _wait_commit(
            app, timeout=6.0,
            predicate=lambda status: iso_to_epoch(status["last_commit_utc"]) >= pause_wall,
            message="无新帧时反馈变化仍被提交",
        )
        # 暂停后未再发布任何帧；提交时刻晚于暂停观察时间即证明反馈变化独立于新帧被提交。
        assert env.clock.wall() >= changed_wall
        assert env.clock.wall() >= pause_wall

    client = open_viewer(env.directory, tmp_path / "dist")
    query_from = boundary - interval
    query_to = env.clock.wall() + 1.0
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(query_from), "to": to_iso(query_to),
                       "tags": "sig"})
    # 测量：只发布过一帧 sig=5.0；后续空区间不得重填 5.0。
    points = body["items"][0]["points"]
    valid_points = [p for p in points if p["valid_count"] > 0]
    assert len(valid_points) == 1, points
    assert valid_points[0]["valid_count"] == 1 and valid_points[0]["mean"] == 5.0
    assert valid_points[0]["std"] == 0.0
    for point in points:
        if point["valid_count"] == 0:
            assert point["mean"] is None and point["min"] is None and point["max"] is None
            assert point["gap_flags"] != 0
    # 反馈：w0 的初始状态、设定值 4.5、paused；至少 paused 段在提交中可见。
    feedback = [f for f in body["feedback"] if f["worker_id"] == "w0"]
    assert feedback, "无新帧时反馈变化未被提交"
    ordered = sorted(feedback, key=lambda f: iso_to_epoch(f["valid_from_utc"]))
    assert ordered[0]["preset_value"] == 2.0
    assert any(f["preset_value"] == 4.5 for f in ordered), ordered
    assert ordered[-1]["status"] == "paused", ordered
    assert ordered[-1]["preset_value"] == 4.5
    assert ordered[-1]["measurement_key"] == "sig"
    # 所有反馈段的观察时间单调，且没有把暂停后的时间填到更早状态
    for entry in ordered:
        assert iso_to_epoch(entry["valid_to_utc"] if entry["valid_to_utc"] else to_iso(query_to)) \
            >= iso_to_epoch(entry["valid_from_utc"])


def test_device_fault_recovery_and_segment_breaks(tmp_path, monkeypatch):
    """设备故障中断分段、恢复后新代次新段；故障期不重填旧值；设备事件可见。"""
    import csv

    from scope.runtime.measurement_spec import MeasurementSpec

    interval, flush = 0.5, 0.12
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=flush) as env:
        app = env.app
        _wait_recorder_ready(app)
        publish_device(app, state="healthy", generation=1)
        set_specs(app, [MeasurementSpec(tag="sig", channel=0, feature="Mean",
                                        semantic="Sig")])
        _settle()
        boundary = math.floor(env.clock.wall() / interval) * interval
        t0 = env.clock.mono()
        publish_fitted(app, seq=1, values={"sig": 1.0}, acquired_at=t0, revision=1)
        publish_fitted(app, seq=2, values={"sig": 2.0}, acquired_at=t0 + 0.02,
                       revision=1)
        _settle(0.06)
        env.clock.advance(0.05)

        publish_device(app, state="error", generation=1, message="driver timeout",
                       incident_id="inc-fault", requires_attention=True,
                       recovery_attempt=1)
        fault_wall = env.clock.wall()
        _settle(0.06)
        # 保持故障跨越至少两个完整区间（无帧、无采集）
        env.clock.advance(interval * 2 + 0.12)
        publish_device(app, state="healthy", generation=2)
        recover_wall = env.clock.wall()
        _settle(0.06)
        env.clock.advance(0.05)
        t1 = env.clock.mono()
        # 恢复后设备为 generation=2 健康 ART：旧代次帧会被丢弃，新帧必须带新代次。
        publish_fitted(app, seq=3, values={"sig": 10.0}, acquired_at=t1,
                       revision=1, generation=2)
        publish_fitted(app, seq=4, values={"sig": 12.0}, acquired_at=t1 + 0.02,
                       revision=1, generation=2)
        _settle(0.06)
        env.clock.advance(0.05)

    client = open_viewer(env.directory, tmp_path / "dist")
    query_from = boundary - interval
    query_to = env.clock.wall() + 1.0
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(query_from), "to": to_iso(query_to),
                       "tags": "sig"})
    item = body["items"][0]
    points = item["points"]
    valid_points = [p for p in points if p["valid_count"] > 0]
    # 故障前后各有且仅有一组有效样本：[1,2] 与 [10,12]
    assert len(valid_points) == 2, [
        (p["start_utc"], p["mean"], p["valid_count"], p["segment_id"]) for p in points]
    before, after = sorted(valid_points, key=lambda p: iso_to_epoch(p["start_utc"]))
    exp_before = ref_mean_std([1.0, 2.0])
    exp_after = ref_mean_std([10.0, 12.0])
    assert before["valid_count"] == 2 and before["mean"] == exp_before[0]
    assert before["std"] == exp_before[1]
    assert after["valid_count"] == 2 and after["mean"] == exp_after[0]
    assert after["std"] == exp_after[1]
    assert before["segment_id"] != after["segment_id"], "故障/新代次恢复必须切分段"
    # 代次/来源不在 series 点 DTO 中，经 CSV 原始行核对：故障前后有效行分别为 gen1/gen2、art。
    csv_response = client.get("/api/history/export.csv", params={
        "from": to_iso(query_from), "to": to_iso(query_to), "tags": "sig"})
    assert csv_response.status_code == 200
    csv_table = list(csv.reader(textwrap_io(csv_response.content.decode("utf-8"))))
    csv_header = csv_table[0]
    csv_valid = [dict(zip(csv_header, row)) for row in csv_table[1:]
                 if row[csv_header.index("valid_count")] != "0"]
    assert [(int(r["device_generation"]), r["source"]) for r in csv_valid] == [
        (1, "art"), (2, "art")], csv_valid
    assert before["tag_version"] == after["tag_version"] == 1
    assert before["session_id"] == after["session_id"]
    assert len({(d["session_id"], d["version"]) for d in item["definitions"]}) == 1

    # 采集中断缺口记录：从离开 healthy 到恢复后首帧；应覆盖多个完整区间。
    gap_kinds = {g["kind"] for g in item["gaps"]}
    assert "acquisition_interrupt" in gap_kinds, ("设备故障中断未记录缺口", gap_kinds, points)
    interrupt = next(g for g in item["gaps"] if g["kind"] == "acquisition_interrupt")
    gap_start = iso_to_epoch(interrupt["start_utc"])
    gap_end = iso_to_epoch(interrupt["end_utc"])
    assert gap_end - gap_start >= interval * 1.5, (
        "采集中断缺口未覆盖故障持续窗口", gap_start, gap_end)
    # 故障期间（严格落在中断缺口内）的统计行必须是空有效样本、NULL 数值、仅采集中断/无样本标志；
    # 不得出现任何有效读数或重填上次值 1.5。
    fault_points = [
        p for p in points
        if iso_to_epoch(p["start_utc"]) >= gap_start - 1e-6
        and iso_to_epoch(p["end_utc"]) <= gap_end + 1e-6
    ]
    assert fault_points, ("故障期间没有空区间统计行", points)
    for point in fault_points:
        assert point["valid_count"] == 0, ("故障期出现有效读数（疑似重填旧值）", point)
        assert point["invalid_count"] == 0, point
        assert point["mean"] is None and point["min"] is None and point["max"] is None
        assert point["min_at_utc"] is None and point["max_at_utc"] is None
        assert point["gap_flags"] & 12 == 12, ("中断空区间应带采集中断+无样本标志", point)
    # 有效段紧接中断边界：故障前段结束于 gap_start，恢复后段开始于 gap_end。
    assert abs(iso_to_epoch(before["end_utc"]) - gap_start) < 0.02
    assert abs(iso_to_epoch(after["start_utc"]) - gap_end) < 0.02

    # 设备事件：healthy(gen1) → error → healthy(gen2)，含故障字段
    events = body["device_events"]
    states = [(e["state"], e["generation"]) for e in events]
    assert ("error", 1) in states and ("healthy", 2) in states, states
    error = next(e for e in events if e["state"] == "error")
    assert error["message"] == "driver timeout" and error["incident_id"] == "inc-fault"
    assert error["requires_attention"] is True and error["recovery_attempt"] == 1
    assert abs(iso_to_epoch(error["effective_from_utc"]) - fault_wall) < 0.3

    # summary：有效样本 [1,2,10,12]，不修补缺口；不完整区间计数与原始点一致。
    summary = get_json(client, "/api/history/summary",
                       **{"from": to_iso(query_from), "to": to_iso(query_to),
                          "tags": "sig"})["items"][0]
    exp_all = ref_mean_std([1.0, 2.0, 10.0, 12.0])
    assert summary["valid_count"] == 4 and summary["invalid_count"] == 0
    assert summary["point_count"] == len(points)
    assert summary["incomplete_count"] == sum(1 for p in points if p["gap_flags"] != 0)
    assert math.isclose(summary["mean"], exp_all[0], rel_tol=1e-12)
    assert math.isclose(summary["std"], exp_all[1], rel_tol=1e-12)
    assert summary["min"] == 1.0 and summary["max"] == 12.0


def test_gap_flags_sequence_and_unknown_definition(tmp_path, monkeypatch):
    """序号缺口与未知定义缺口：记录缺口、置位受影响区间、未知定义帧不猜定义不写入。"""
    from scope.runtime.measurement_spec import MeasurementSpec

    interval = 2.0
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=0.2) as env:
        app = env.app
        _wait_recorder_ready(app)
        publish_device(app, state="healthy", generation=1)
        s1 = set_specs(app, [MeasurementSpec(tag="sig", channel=0, feature="Mean",
                                             semantic="Sig")])
        assert s1.revision == 1
        _settle()
        boundary = math.floor(env.clock.wall() / interval) * interval
        t0 = env.clock.mono()
        # 正常帧 1,2；跳号到 5,6（序号缺口）
        for offset, (seq, value) in enumerate([(1, 1.0), (2, 2.0), (5, 5.0), (6, 6.0)]):
            publish_fitted(app, seq=seq, values={"sig": value},
                           acquired_at=t0 + offset * 0.01, revision=1)
        _settle(0.05)
        # 版本号 999 不存在对应 measurement.status → unknown_definition，必须跳过该帧。
        publish_fitted(app, seq=7, values={"sig": 999.0},
                       acquired_at=t0 + 0.05, revision=999)
        _settle(0.05)
        # 后续正常帧序号 8、版本 1
        publish_fitted(app, seq=8, values={"sig": 8.0},
                       acquired_at=t0 + 0.07, revision=1)
        _settle(0.06)
        env.clock.advance(0.2)  # 让退出封存点晚于最后一帧（仍在同一区间内）

    client = open_viewer(env.directory, tmp_path / "dist")
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(boundary), "to": to_iso(boundary + interval),
                       "tags": "sig"})
    item = body["items"][0]
    points = item["points"]
    assert len(points) == 1, points
    point = points[0]
    # 未知定义帧的 999.0 不得写入：只有 1,2,5,6,8 五个样本
    assert point["valid_count"] == 5, point
    exp = ref_mean_std([1.0, 2.0, 5.0, 6.0, 8.0])
    assert math.isclose(point["mean"], exp[0], rel_tol=1e-12), (point["mean"], exp[0])
    assert math.isclose(point["std"], exp[1], rel_tol=1e-12)
    assert point["max"] == 8.0, "未知定义帧的值 999.0 不得进入统计"
    assert point["gap_flags"] & 2, ("序号缺口未置位", point["gap_flags"])
    assert point["gap_flags"] & 16, ("未知定义缺口未置位", point["gap_flags"])
    gap_kinds = [g["kind"] for g in item["gaps"]]
    assert "sequence_gap" in gap_kinds, gap_kinds
    assert "unknown_definition" in gap_kinds, gap_kinds
    seq_gap = next(g for g in item["gaps"] if g["kind"] == "sequence_gap")
    assert seq_gap["start_utc"] and iso_to_epoch(seq_gap["start_utc"]) >= boundary - 1e-6
    # 定义仍只有 sig 的 1 个版本，未被未知版本污染
    assert len(item["definitions"]) == 1
    assert item["definitions"][0]["version"] == 1


# ══════════════════════════════════════════════════════════════════════
# 真实 HistoryRecorder + 真实 EventBus/store/写线程：受控时钟下确定性验收
# （跨月拆分、时钟跳变、队列丢弃、写失败/慢写/溢出、退出超时）
# ══════════════════════════════════════════════════════════════════════


class FakeClock:
    """受控单调+墙钟；只由测试推进，供确定性跨月/时钟跳变/队列用例。"""

    def __init__(self, start_wall):
        self._lock = threading.Lock()
        self._mono = 1000.0
        self._wall = float(start_wall)

    def mono(self):
        with self._lock:
            return self._mono

    def wall(self):
        with self._lock:
            return self._wall

    def advance(self, seconds):
        with self._lock:
            self._mono += float(seconds)
            self._wall += float(seconds)

    def jump_wall(self, seconds):
        with self._lock:
            self._wall += float(seconds)


@contextmanager
def running_recorder(tmp_path, *, start_wall, interval, flush, directory=None,
                     **recorder_kwargs):
    """真实 EventBus + HistoryRecorder + HistoryStore + writer，受控时钟与临时目录。"""
    from scope.history.config import HistoryConfig
    from scope.history.recorder import HistoryRecorder
    from scope.runtime import create_runtime_bus

    bus = create_runtime_bus()
    clock = FakeClock(start_wall)
    history_directory = Path(directory) if directory is not None else tmp_path / "history"
    config = HistoryConfig(
        enabled=True, directory=str(history_directory),
        interval_seconds=interval, flush_interval_seconds=flush,
    )
    kwargs = {"clock": clock.mono, "wall_clock": clock.wall, "poll_interval_s": 0.005}
    kwargs.update(recorder_kwargs)
    baseline_threads = set(_thread_names())
    recorder = HistoryRecorder(bus, config, **kwargs)
    assert recorder.start() is True
    env = SimpleNamespace(recorder=recorder, bus=bus, clock=clock,
                          directory=history_directory, config=config,
                          baseline_threads=baseline_threads)
    try:
        yield env
    finally:
        try:
            recorder.stop(timeout=6.0)
        finally:
            assert recorder.running is False
            _wait_history_threads_exit(timeout=8.0, baseline=baseline_threads)


def _env_status(env, revision, specs, tag_versions=None):
    from scope.runtime import MeasurementStatus

    versions = {spec.tag: revision for spec in specs}
    if tag_versions:
        versions.update(tag_versions)
    env.bus.publish("measurement.status",
                    MeasurementStatus(revision, versions, specs=tuple(specs)))


def _env_device(env, *, state="healthy", generation=1, source="art", message="",
                incident_id="", requires_attention=False, recovery_attempt=0):
    from scope.runtime.device_status import DeviceStatus

    env.bus.publish("device.status", DeviceStatus(
        generation=generation, source=source, state=state, message=message,
        config_revision=1, incident_id=incident_id,
        requires_attention=requires_attention, recovery_attempt=recovery_attempt,
    ))


def _env_frame(env, *, seq, values, revision=1, source="art", generation=1,
               invalid=None, acquired_at=None):
    from scope.runtime import FittedSnapshot

    when = env.clock.mono() if acquired_at is None else acquired_at
    env.bus.publish("frame.fitted", FittedSnapshot(
        sequence_num=seq, event_measurements=dict(values),
        invalid_reasons=dict(invalid or {}), timestamp=when, source=source,
        device_generation=generation, acquired_at=when,
        measurement_revision=revision,
    ))


def _env_feedback(env, workers):
    from scope.runtime import FeedbackStatusSnapshot, FeedbackWorkerStatus

    statuses = []
    for item in workers:
        statuses.append(FeedbackWorkerStatus(
            worker_id=item["worker_id"], status=item.get("status", "running"),
            measurement_key=item["measurement_key"], last_value=None, last_error=None,
            errors_std=0.0, errors_count=0, frames_processed=0,
            preset_value=item.get("preset_value", 2.0), deadband=0.01, kp=0.03,
            ki=0.0, kd=0.0, output_limit=0.1, i_limit=0.1, window_size=10,
            chain_type=item.get("chain_type", "none"),
            target_info=item.get("target_info", ""),
            stop_reason=item.get("stop_reason", ""),
        ))
    snapshot = FeedbackStatusSnapshot(
        workers=statuses,
        running_count=sum(1 for w in statuses if w.status == "running"),
        total_count=len(statuses), timestamp=env.clock.mono(),
    )
    env.bus.publish("feedback.status", snapshot)


def _env_advance_to(env, target_wall, settle=0.035):
    """推进受控时钟到目标墙钟（只前进），并给记录线程若干轮询周期。"""
    delta = target_wall - env.clock.wall()
    assert delta >= -1e-9, (target_wall, env.clock.wall())
    if delta > 0:
        env.clock.advance(delta)
    time.sleep(settle)


def _read_raw_db(directory, year, month):
    """只读打开月库，返回带 Row 工厂的连接。"""
    path = month_db_path(directory, year, month)
    assert path.is_file(), f"缺少月库 {path}"
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def test_cross_month_write_and_query_with_real_recorder(tmp_path):
    """受控时钟跨 2026-11→2026-12：按所属月分库写入、月初种子、跨月查询合并与参考一致。"""
    import csv

    from scope.runtime import MeasurementSpec

    start_wall = utc_epoch(2026, 11, 30, 23, 59, 40)
    interval, flush = 5.0, 10.0
    t = lambda s: start_wall + s  # noqa: E731
    spec = MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="跨月信号")
    with running_recorder(tmp_path, start_wall=start_wall, interval=interval,
                          flush=flush) as env:
        _env_status(env, 1, [spec])
        time.sleep(0.04)
        _env_device(env, state="healthy", generation=1)
        _env_feedback(env, [{"worker_id": "w0", "measurement_key": "sig",
                             "status": "running", "preset_value": 2.0}])
        time.sleep(0.05)
        # 11 月：23:59:51、53 落在区间 [23:59:51,23:59:55)；56、59 落在 [23:59:55,00:00:00)。
        for seq, (offset, value) in enumerate(
                [(11, 1.0), (13, 2.0), (16, 3.0), (19, 4.0)], start=1):
            _env_advance_to(env, t(offset))
            _env_frame(env, seq=seq, values={"sig": value}, revision=1)
            time.sleep(0.035)
        # 12 月：00:00:01、03 在 [00:00:00,00:00:05)；06 在 [00:00:05,00:00:10)。
        _env_advance_to(env, t(21))       # 00:00:01，触发跨月 rollover+seed
        _env_frame(env, seq=5, values={"sig": 10.0}, revision=1)
        time.sleep(0.035)
        _env_advance_to(env, t(23))       # 00:00:03
        _env_frame(env, seq=6, values={"sig": 20.0}, revision=1)
        time.sleep(0.035)
        _env_advance_to(env, t(26))       # 00:00:06
        _env_frame(env, seq=7, values={"sig": 30.0}, revision=1)
        time.sleep(0.035)
        _env_advance_to(env, t(31))       # 00:00:11：flush 12 月已结束区间
        _wait_until(lambda: env.recorder.status()["pending_records"] == 0
                    and env.recorder.status()["last_commit_utc"] is not None
                    and iso_to_epoch(env.recorder.status()["last_commit_utc"]) >= t(30),
                    timeout=5.0, message="跨月批次写入（含 12 月已结束区间）")
        _env_advance_to(env, t(32))
        status = env.recorder.status()
        assert status["last_error"] == "" and status["consecutive_failures"] == 0
        assert status["seeded_months"] == ["2026-12"], status["seeded_months"]

    # ── 原始月库：数据确实按所属月份拆到两个月库 ──
    assert sorted(p.name for p in env.directory.glob("history-*.db")) == [
        "history-202611.db", "history-202612.db"]
    nov = _read_raw_db(env.directory, 2026, 11)
    dec = _read_raw_db(env.directory, 2026, 12)
    try:
        nov_rows = [dict(r) for r in nov.execute(
            "SELECT * FROM stats WHERE tag='sig' ORDER BY interval_start_utc")]
        dec_rows = [dict(r) for r in dec.execute(
            "SELECT * FROM stats WHERE tag='sig' ORDER BY interval_start_utc")]
        nov_defs = [dict(r) for r in nov.execute(
            "SELECT * FROM definitions WHERE tag='sig'")]
        dec_defs = [dict(r) for r in dec.execute(
            "SELECT * FROM definitions WHERE tag='sig'")]
        nov_fb = [dict(r) for r in nov.execute("SELECT * FROM feedback_states")]
        dec_fb = [dict(r) for r in dec.execute("SELECT * FROM feedback_states")]
        nov_dev = [dict(r) for r in nov.execute("SELECT * FROM device_events")]
        dec_dev = [dict(r) for r in dec.execute("SELECT * FROM device_events")]
    finally:
        nov.close()
        dec.close()
    assert [(r["interval_start_utc"], r["interval_end_utc"]) for r in nov_rows] == [
        (t(11), t(15)), (t(15), t(20))]
    assert [(r["mean"], r["std"], r["valid_count"]) for r in nov_rows] == [
        (1.5, 0.5, 2), (3.5, 0.5, 2)]
    dec_positive = [r for r in dec_rows if r["valid_count"] > 0]
    assert [(r["interval_start_utc"], r["interval_end_utc"]) for r in dec_positive] == [
        (t(20), t(25)), (t(25), t(30))]
    assert [(r["mean"], r["std"], r["valid_count"]) for r in dec_positive] == [
        (15.0, 5.0, 2), (30.0, 0.0, 1)]
    # 退出时未结束的尾段 [t(30), stop) 为空有效区间：NULL 数值 + no_samples，不重填 30.0。
    for tail_row in [r for r in dec_rows if r["valid_count"] == 0]:
        assert tail_row["interval_start_utc"] == t(30), tail_row
        assert tail_row["mean"] is None and tail_row["min_value"] is None
        assert tail_row["gap_flags"] & 8, tail_row
    assert all(r["session_id"] for r in nov_rows + dec_rows)
    assert len(nov_defs) == 1 and nov_defs[0]["valid_from_utc"] == t(0)
    assert len(nov_defs) == 1 and nov_defs[0]["event_kind"] == "defined"
    # 12 月种子：定义/反馈/设备状态都有可解释月初记录，valid_from/effective_from 截到月初。
    assert len(dec_defs) == 1
    assert dec_defs[0]["valid_from_utc"] == t(20)
    assert dec_defs[0]["observed_at_utc"] == t(0)
    assert len(dec_fb) == 1 and dec_fb[0]["worker_id"] == "w0"
    assert dec_fb[0]["valid_from_utc"] == t(20)
    assert dec_fb[0]["observed_at_utc"] == t(0)
    assert dec_fb[0]["status"] == "running" and dec_fb[0]["preset_value"] == 2.0
    assert len(nov_fb) == 1 and nov_fb[0]["valid_from_utc"] == t(0)
    assert nov_fb[0]["valid_to_utc"] == t(20)
    assert len(dec_dev) == 1 and dec_dev[0]["effective_from_utc"] == t(20)
    assert dec_dev[0]["observed_at_utc"] == t(0)
    assert len(nov_dev) == 1 and nov_dev[0]["effective_from_utc"] == t(0)

    # ── 查看器跨月合并：定义去重取最早、反馈跨月合并裁剪、事件去重 ──
    client = open_viewer(env.directory, tmp_path / "dist")
    meta = get_json(client, "/api/history/meta")
    assert [m["month"] for m in meta["months"]] == ["2026-11", "2026-12"]
    assert all(m["size_bytes"] > 0 for m in meta["months"])
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(t(0)), "to": to_iso(t(30)),
                       "tags": "sig"})
    item = body["items"][0]
    points = item["points"]
    assert [(iso_to_epoch(p["start_utc"]), iso_to_epoch(p["end_utc"])) for p in points] == [
        (t(11), t(15)), (t(15), t(20)), (t(20), t(25)), (t(25), t(30))]
    assert [p["mean"] for p in points] == [1.5, 3.5, 15.0, 30.0]
    assert [p["valid_count"] for p in points] == [2, 2, 2, 1]
    assert all(p["tag_version"] == 1 and p["revision"] == 1 for p in points)
    assert len({p["session_id"] for p in points}) == 1
    # 跨月种子与原定义按 (session, tag, revision, event_kind) 去重，取最早 valid_from。
    assert len(item["definitions"]) == 1, item["definitions"]
    definition = item["definitions"][0]
    assert iso_to_epoch(definition["valid_from_utc"]) == t(0)
    assert definition["name"] == "跨月信号" and definition["feature"] == "Mean"
    assert definition["session_id"] == points[0]["session_id"]
    # 反馈：11 月行 + 12 月种子 + 结束封口跨月合并/裁剪为一段运行状态。
    feedback = body["feedback"]
    assert len(feedback) == 1, feedback
    entry = feedback[0]
    assert entry["worker_id"] == "w0" and entry["measurement_key"] == "sig"
    assert entry["status"] == "running" and entry["preset_value"] == 2.0
    assert iso_to_epoch(entry["valid_from_utc"]) == t(0)
    # 反馈段实际结束于退出时刻 t(32)，在查询范围 [t(0),t(30)) 内裁剪为范围终点 t(30)。
    assert iso_to_epoch(entry["valid_to_utc"]) == t(30), entry
    assert iso_to_epoch(entry["observed_at_utc"]) == t(0)
    # 设备事件：月初种子与 11 月同一健康事件去重为一条，保留最早 effective_from。
    assert len(body["device_events"]) == 1, body["device_events"]
    event = body["device_events"][0]
    assert event["state"] == "healthy" and event["generation"] == 1
    assert iso_to_epoch(event["effective_from_utc"]) == t(0)

    # 跨月 summary：对 4 个原始行（7 个样本）加权合并，与独立参考一致。
    summary = get_json(client, "/api/history/summary",
                       **{"from": to_iso(t(0)), "to": to_iso(t(30)),
                          "tags": "sig"})["items"][0]
    all_values = [1.0, 2.0, 3.0, 4.0, 10.0, 20.0, 30.0]
    ref_mean, ref_std = ref_mean_std(all_values)
    assert summary["valid_count"] == 7 and summary["invalid_count"] == 0
    assert summary["point_count"] == 4 and summary["incomplete_count"] == 0
    assert math.isclose(summary["mean"], ref_mean, rel_tol=1e-12)
    assert math.isclose(summary["std"], ref_std, rel_tol=1e-12)
    assert summary["min"] == 1.0 and summary["max"] == 30.0
    assert iso_to_epoch(summary["min_at_utc"]) == t(11)
    assert iso_to_epoch(summary["max_at_utc"]) == t(26)
    assert iso_to_epoch(summary["start_utc"]) == t(11)
    assert iso_to_epoch(summary["end_utc"]) == t(30)
    # 跨月 CSV 原始行：4 行，含两月数据，不丢不重
    csv_response = client.get("/api/history/export.csv", params={
        "from": to_iso(t(0)), "to": to_iso(t(30)), "tags": "sig"})
    assert csv_response.status_code == 200
    rows = list(csv.reader(textwrap_io(csv_response.content.decode("utf-8"))))
    assert len(rows) - 1 == 4
    assert {iso_to_epoch(r[3]) for r in rows[1:]} == {t(11), t(15), t(20), t(25)}


def textwrap_io(text):
    import io

    return io.StringIO(text)


def test_clock_jump_segments_and_flags(tmp_path):
    """墙钟相对单调时钟跳变：结束当前分段/置位 clock_jump/记录缺口/新段不混时间轴。"""
    from scope.runtime import MeasurementSpec

    start_wall = utc_epoch(2026, 11, 30, 12, 0, 10)
    interval, flush = 5.0, 1.0
    t = lambda s: start_wall + s  # noqa: E731
    spec = MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="Sig")
    with running_recorder(tmp_path, start_wall=start_wall, interval=interval,
                          flush=flush) as env:
        _env_status(env, 1, [spec])
        time.sleep(0.04)
        _env_device(env, state="healthy", generation=1)
        time.sleep(0.04)
        _env_advance_to(env, t(1))
        _env_frame(env, seq=1, values={"sig": 1.0}, revision=1)
        time.sleep(0.03)
        _env_advance_to(env, t(2))
        _env_frame(env, seq=2, values={"sig": 2.0}, revision=1)
        time.sleep(0.04)
        assert env.recorder.status()["active_tags"] == ["sig"]

        # 墙钟向前跳 +30s（单调时钟不变）；推进 0.3s 让记录线程检测到跳变。
        env.clock.jump_wall(30.0)
        _env_advance_to(env, t(32.3))
        status = env.recorder.status()
        assert status["active_tags"] == [], "时钟跳变后当前分段应已结束"
        old_cut = t(2.3)  # 旧时间轴上的映射时刻（约）
        # 新时间轴上的帧：跳变后的 wall≈t(32.3)，帧在 t(33) 发布。
        _env_advance_to(env, t(33.0))
        _env_frame(env, seq=3, values={"sig": 10.0}, revision=1)
        time.sleep(0.04)
        _env_advance_to(env, t(35.5))
        _wait_until(lambda: env.recorder.status()["records_written"] >= 2
                    and env.recorder.status()["pending_records"] == 0,
                    timeout=5.0, message="跳变前后区间提交")
        _env_advance_to(env, t(36.0))

    client = open_viewer(env.directory, tmp_path / "dist")
    # 查询止于第二个区间结束 t(35)，排除退出尾段空区间行（[t(35), stop)）。
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(t(0)), "to": to_iso(t(35)), "tags": "sig"})
    item = body["items"][0]
    points = sorted(item["points"], key=lambda p: iso_to_epoch(p["start_utc"]))
    assert len(points) == 2, points
    first, second = points
    assert first["valid_count"] == 2 and first["mean"] == 1.5 and first["std"] == 0.5
    assert second["valid_count"] == 1 and second["mean"] == 10.0 and second["std"] == 0.0
    assert first["segment_id"] != second["segment_id"], "时钟跳变必须切分段"
    assert first["session_id"] == second["session_id"]
    assert first["tag_version"] == second["tag_version"] == 1
    assert first["gap_flags"] & 32, ("时钟跳变未置位", first["gap_flags"])
    assert second["gap_flags"] == 0
    # 跳变前的行截止于旧时间轴跳变点附近；跳变后的行使用新时间轴（约 t(33) 起）。
    assert abs(iso_to_epoch(first["end_utc"]) - old_cut) < 0.05, first["end_utc"]
    assert abs(iso_to_epoch(second["start_utc"]) - t(33.0)) < 0.05, second["start_utc"]
    assert abs(iso_to_epoch(second["end_utc"]) - t(35.0)) < 0.05, second["end_utc"]
    # 缺口记录：clock_jump，覆盖旧/新墙钟差值约 30s
    jump_gaps = [g for g in item["gaps"] if g["kind"] == "clock_jump"]
    assert len(jump_gaps) == 1, item["gaps"]
    jump = jump_gaps[0]
    assert abs(iso_to_epoch(jump["start_utc"]) - old_cut) < 0.05
    assert abs(iso_to_epoch(jump["end_utc"]) - t(32.3)) < 0.05
    assert math.isclose(jump["details"]["delta_seconds"], 30.0, abs_tol=1e-6)
    # 不重填：有效样本只有 [1,2,10]；summary 的 incomplete_count 只计跳变行。
    summary = get_json(client, "/api/history/summary",
                       **{"from": to_iso(t(0)), "to": to_iso(t(35)),
                          "tags": "sig"})["items"][0]
    assert summary["valid_count"] == 3 and summary["point_count"] == 2
    assert summary["incomplete_count"] == 1
    ref_m, ref_s = ref_mean_std([1.0, 2.0, 10.0])
    assert math.isclose(summary["mean"], ref_m, rel_tol=1e-12)
    assert math.isclose(summary["std"], ref_s, rel_tol=1e-12)
    assert summary["min"] == 1.0 and summary["max"] == 10.0


def test_queue_drop_records_gap_and_does_not_backfill(tmp_path):
    """小容量 frame.fitted 队列丢弃：记录 queue_drop、置位受影响区间、不重填、不误报序号缺口。"""
    from scope.runtime import MeasurementSpec

    start_wall = utc_epoch(2026, 11, 30, 12, 0, 10)
    interval, flush = 5.0, 1.0
    t = lambda s: start_wall + s  # noqa: E731
    spec = MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="Sig")
    with running_recorder(tmp_path, start_wall=start_wall, interval=interval,
                          flush=flush, queue_sizes={"frame.fitted": 1},
                          poll_interval_s=0.2) as env:
        _env_status(env, 1, [spec])
        _env_device(env, state="healthy", generation=1)
        time.sleep(0.35)
        # 先发一帧建立活跃分段（记录线程轮询周期 0.2s）。
        env.clock.advance(1.0)
        _env_frame(env, seq=1, values={"sig": 1.0}, revision=1)
        time.sleep(0.55)
        assert env.recorder.status()["active_tags"] == ["sig"]
        # 队列容量 1：连续发 4 帧，必有 3 帧被淘汰（DROP_OLDEST）。
        for seq, value in [(2, 2.0), (3, 3.0), (4, 4.0), (5, 5.0)]:
            _env_frame(env, seq=seq, values={"sig": value}, revision=1)
        time.sleep(0.55)  # 等待记录线程处理丢弃回调 + 保留的最后一帧
        status = env.recorder.status()
        assert status["running"] is True
        # 推进过区间边界 + flush，写入已结束区间。
        env.clock.advance(5.0)
        _wait_until(lambda: env.recorder.status()["pending_records"] == 0
                    and env.recorder.status()["last_commit_utc"] is not None
                    and iso_to_epoch(env.recorder.status()["last_commit_utc"]) >= t(5),
                    timeout=5.0, message="队列丢弃场景的区间提交")
        env.clock.advance(1.0)

    client = open_viewer(env.directory, tmp_path / "dist")
    # 查询止于 t(5)（区间 [t(1),t(5)) 结束），排除退出尾段空区间 [t(5), stop)。
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(t(0)), "to": to_iso(t(5)), "tags": "sig"})
    item = body["items"][0]
    points = item["points"]
    assert len(points) == 1, points
    point = points[0]
    # 只有 seq1(值1) 与 seq5(值5) 被记录：被丢弃的 2/3/4 不写入、不重填。
    assert point["valid_count"] == 2, point
    assert point["mean"] == 3.0 and point["std"] == 2.0
    assert point["min"] == 1.0 and point["max"] == 5.0
    assert point["gap_flags"] & 1, ("队列丢弃未置位", point["gap_flags"])
    assert point["gap_flags"] & 2 == 0, "被丢弃序号已解释时不应再误报序号缺口"
    gap_kinds = [g["kind"] for g in item["gaps"]]
    assert "queue_drop" in gap_kinds, gap_kinds
    assert "sequence_gap" not in gap_kinds, gap_kinds
    drop = next(g for g in item["gaps"] if g["kind"] == "queue_drop")
    assert drop["details"]["count"] == 3, drop
    assert drop["details"]["sequences"] == [2, 3, 4], drop
    assert iso_to_epoch(drop["start_utc"]) == t(1)
    assert iso_to_epoch(drop["end_utc"]) == t(5)


def test_write_failure_isolated_and_recovers(tmp_path):
    """写失败有限重试后批次丢弃但状态可见；实时发布不受阻；后续批次恢复写入。"""
    from scope.runtime import MeasurementSpec
    import scope.history.store as store_module

    start_wall = utc_epoch(2026, 11, 30, 12, 0, 10)
    interval, flush = 5.0, 1.0
    t = lambda s: start_wall + s  # noqa: E731
    spec = MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="Sig")
    real_connect = store_module.sqlite3.connect
    fail_calls = []

    def failing_connect(*args, **kwargs):
        fail_calls.append(1)
        raise sqlite3.OperationalError("disk full (simulated)")

    with running_recorder(tmp_path, start_wall=start_wall, interval=interval,
                          flush=flush, retry_count=2, retry_backoff_s=0.01) as env:
        _env_status(env, 1, [spec])
        time.sleep(0.04)
        _env_device(env, state="healthy", generation=1)
        time.sleep(0.04)
        _env_advance_to(env, t(1))
        _env_frame(env, seq=1, values={"sig": 1.0}, revision=1)
        time.sleep(0.03)
        _env_advance_to(env, t(2))
        _env_frame(env, seq=2, values={"sig": 2.0}, revision=1)
        time.sleep(0.04)
        # 等首批定义/设备批次真正提交完成后再取基线：慢调度下该批可能仍在途，
        # 若基线早于它完成，records_written/batches_written 的增长会被误判为失败批写入。
        _wait_until(
            lambda: env.recorder.status()["pending_records"] == 0
            and env.recorder.status()["last_commit_utc"] is not None,
            timeout=5.0, message="写失败注入前首批定义/设备写入完成",
        )
        baseline = env.recorder.status()

        # 注入写失败：直到批次重试耗尽。
        store_module.sqlite3.connect = failing_connect
        publish_cost = None
        try:
            start = time.perf_counter()
            _env_advance_to(env, t(6))
            publish_cost = time.perf_counter() - start
            env.clock.advance(0.01)
            _wait_until(lambda: env.recorder.status()["unsaved_from_utc"] is not None
                        and env.recorder.status()["pending_records"] == 0,
                        timeout=5.0, message="写失败批次耗尽重试并报告未保存范围")

            def failed_state():
                st = env.recorder.status()
                return (st["last_error"] != "" and st["consecutive_failures"] >= 2
                        and st["records_written"] == baseline["records_written"]
                        and st["batches_written"] == baseline["batches_written"]
                        and st["running"] is True)
            _wait_until(failed_state, timeout=5.0, message="写失败状态可见且记录器仍运行")
            failed = env.recorder.status()
            assert "disk full" in failed["last_error"], failed["last_error"]
            assert len(fail_calls) >= 2, fail_calls
            assert failed["unsaved_from_utc"] is not None
            assert iso_to_epoch(failed["unsaved_from_utc"]) <= t(6)
            assert failed["batches_written"] == baseline["batches_written"], (
                "写失败批次不应被计入成功提交")
            # 实时发布在写阻塞/失败期间不等待磁盘：发布耗时远小于 flush 周期。
            assert publish_cost is not None and publish_cost < 1.0
        finally:
            store_module.sqlite3.connect = real_connect

        # 恢复写入：后续样本正常提交并清理 last_error/失败计数；历史失败范围仍可见。
        _env_advance_to(env, t(7))
        _env_frame(env, seq=3, values={"sig": 10.0}, revision=1)
        time.sleep(0.04)
        _env_advance_to(env, t(12))
        _wait_until(lambda: env.recorder.status()["batches_written"] > baseline["batches_written"]
                    and env.recorder.status()["pending_records"] == 0,
                    timeout=5.0, message="写恢复后的批次提交")
        recovered = env.recorder.status()
        assert recovered["last_error"] == "" and recovered["consecutive_failures"] == 0
        assert recovered["records_written"] > baseline["records_written"]
        assert recovered["unsaved_from_utc"] is not None, "失败范围应保持可见"
        assert recovered["running"] is True
        _env_advance_to(env, t(13))

    client = open_viewer(env.directory, tmp_path / "dist")
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(t(0)), "to": to_iso(t(15)), "tags": "sig"})
    points = body["items"][0]["points"]
    valid_points = [p for p in points if p["valid_count"] > 0]
    # 失败的区间 [t(1),t(5)) 无行（不伪造/不重填）；恢复后 [t(5),t(10)) 的 10.0 可见。
    assert len(valid_points) == 1, points
    assert valid_points[0]["valid_count"] == 1 and valid_points[0]["mean"] == 10.0
    assert iso_to_epoch(valid_points[0]["start_utc"]) == t(5), valid_points[0]
    assert all(iso_to_epoch(p["start_utc"]) != t(1) for p in points), points
    summary = get_json(client, "/api/history/summary",
                       **{"from": to_iso(t(0)), "to": to_iso(t(15)),
                          "tags": "sig"})["items"][0]
    assert summary["valid_count"] == 1 and summary["mean"] == 10.0


def test_slow_writer_causes_bounded_queue_loss_not_blocking_realtime(tmp_path):
    """慢写期间有界写队列溢出：丢最旧批次并报告 lost_*，发布不阻塞，实时后续批次继续。"""
    from scope.runtime import MeasurementSpec
    import scope.history.store as store_module

    start_wall = utc_epoch(2026, 11, 30, 12, 0, 10)
    interval, flush = 5.0, 1.0
    t = lambda s: start_wall + s  # noqa: E731
    spec = MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="Sig")
    real_connect = store_module.sqlite3.connect
    gate = threading.Event()
    entered = threading.Event()

    def slow_connect(*args, **kwargs):
        entered.set()
        gate.wait(timeout=10.0)
        return real_connect(*args, **kwargs)

    store_module.sqlite3.connect = slow_connect
    try:
        with running_recorder(tmp_path, start_wall=start_wall, interval=interval,
                              flush=flush, max_batches=1,
                              max_pending_records=1000, retry_count=1,
                              retry_backoff_s=0.0) as env:
            _env_status(env, 1, [spec])
            time.sleep(0.04)
            _env_device(env, state="healthy", generation=1)
            time.sleep(0.04)
            # 推进到 t(1) 触发首个 flush（定义/设备批次），写线程进入受控慢写。
            _env_advance_to(env, t(1), settle=0.06)
            assert entered.wait(timeout=3.0), "写线程未进入慢写替身"
            _env_frame(env, seq=1, values={"sig": 1.0}, revision=1)
            time.sleep(0.04)
            # 区间1 [t(1),t(5)) 在 t(6) flush → 批次入队（队列容量 1）。
            _env_advance_to(env, t(6), settle=0.06)
            _env_advance_to(env, t(6.5))
            _env_frame(env, seq=2, values={"sig": 2.0}, revision=1)
            time.sleep(0.04)
            # 区间2 [t(5),t(10)) 在 t(11) flush → 队列满，丢最旧（区间1）。
            _env_advance_to(env, t(11), settle=0.08)
            _env_advance_to(env, t(11.5))
            publish_start = time.perf_counter()
            _env_frame(env, seq=3, values={"sig": 3.0}, revision=1)
            publish_cost = time.perf_counter() - publish_start
            assert publish_cost < 0.1, "慢写期间发布被阻塞"
            time.sleep(0.04)
            # 区间3 [t(10),t(15)) 在 t(16) flush → 丢弃区间2，队列保留区间3。
            _env_advance_to(env, t(16), settle=0.08)
            status = env.recorder.status()
            assert status["running"] is True
            assert status["lost_records"] >= 1, (
                "慢写队列溢出未报告丢失", status["lost_records"])
            assert status["lost_from_utc"] is not None
            assert status["lost_to_utc"] is not None
            # 释放慢写；剩余批次写入。
            gate.set()
            _wait_until(lambda: env.recorder.status()["pending_records"] == 0
                        and env.recorder.status()["batches_written"] >= 2,
                        timeout=6.0, message="慢写释放后的批次写入")
            _env_advance_to(env, t(17))
            status = env.recorder.status()
            assert status["running"] is True
            assert status["lost_from_utc"] is not None and status["lost_to_utc"] is not None
    finally:
        gate.set()
        store_module.sqlite3.connect = real_connect

    client = open_viewer(env.directory, tmp_path / "dist")
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(t(0)), "to": to_iso(t(20)), "tags": "sig"})
    points = body["items"][0]["points"]
    valid_points = [p for p in points if p["valid_count"] > 0]
    # 至少一个早期区间因溢出永久丢失；最后保留的区间3 仍写入且不重填丢失区间的值。
    assert len(valid_points) >= 1
    assert any(p["mean"] == 3.0 for p in valid_points), (
        "最后入队批次应继续写入", [(p["start_utc"], p["mean"]) for p in valid_points])
    # 丢失区间不应以旧值补写：区间1/2 的 1.0/2.0 不得同时出现在有效点中。
    assert not any(p["mean"] in (1.0, 2.0) for p in valid_points), valid_points
    summary = get_json(client, "/api/history/summary",
                       **{"from": to_iso(t(0)), "to": to_iso(t(20)),
                          "tags": "sig"})["items"][0]
    assert summary["valid_count"] == 1 and summary["mean"] == 3.0


def test_exit_timeout_visible_and_threads_bounded(tmp_path):
    """退出时慢写超过限时：停止回执失败、错误可见，释放后线程退出（不永久悬挂）。"""
    from scope.runtime import MeasurementSpec
    import scope.history.store as store_module

    start_wall = utc_epoch(2026, 11, 30, 12, 0, 10)
    interval, flush = 5.0, 1.0
    t = lambda s: start_wall + s  # noqa: E731
    spec = MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="Sig")
    real_connect = store_module.sqlite3.connect
    gate = threading.Event()
    entered = threading.Event()

    def slow_connect(*args, **kwargs):
        entered.set()
        gate.wait(timeout=10.0)
        return real_connect(*args, **kwargs)

    store_module.sqlite3.connect = slow_connect
    try:
        with running_recorder(tmp_path, start_wall=start_wall, interval=interval,
                              flush=flush, retry_count=1, retry_backoff_s=0.0) as env:
            _env_status(env, 1, [spec])
            time.sleep(0.04)
            _env_device(env, state="healthy", generation=1)
            time.sleep(0.04)
            _env_advance_to(env, t(1), settle=0.05)
            _env_frame(env, seq=1, values={"sig": 1.0}, revision=1)
            time.sleep(0.04)
            _env_advance_to(env, t(6), settle=0.1)
            assert entered.wait(timeout=3.0), "写线程未进入慢写替身"
            # 此时写线程被慢写替身卡住；停止限时 0.25s 必须返回 False 且错误可见。
            stop_ok = env.recorder.stop(timeout=0.25)
            assert stop_ok is False, "慢写超出退出限时却报告停止成功"
            status = env.recorder.status()
            assert status["last_error"], "退出超时未在状态中可见"
            assert "timeout" in status["last_error"].lower() or "没有" in status["last_error"], (
                status["last_error"])
            # 释放慢写后，被阻塞的写线程应自行退出（有界回收）。
            gate.set()
            _wait_until(
                lambda: not ((_thread_names() & set(HISTORY_THREADS))
                             - env.baseline_threads),
                timeout=6.0, message="释放慢写后历史线程退出")
            assert env.recorder.running is False
            assert not ((_thread_names() & set(HISTORY_THREADS))
                        - env.baseline_threads)
    finally:
        gate.set()
        store_module.sqlite3.connect = real_connect
    # 释放后线程已退出；退出后的数据库可读（未损坏）。
    client = open_viewer(env.directory, tmp_path / "dist")
    meta = get_json(client, "/api/history/meta")
    assert meta["months"] == [] or all(m["size_bytes"] >= 0 for m in meta["months"])


# ══════════════════════════════════════════════════════════════════════
# 正式入口（scope.main，非 mock 默认开启 / mock 零写入 / 禁用 / 非法配置）
# ══════════════════════════════════════════════════════════════════════


def _entry_worker_config():
    return {
        "worker_id": "w0", "measurement_key": "sig",
        "pid_config": {
            "preset_value": 2.0, "kp": 0.03, "ki": 0.0, "kd": 0.0,
            "i_limit": 0.1, "output_limit": 0.1, "window_size": 10,
            "deadband": 0.01, "max_error_ratio": 0.3, "trend_window": 5,
        },
        "target": None,
    }


def _entry_project_doc(history_dir, *, history=None):
    return {
        "channels": [],
        "device": {"params": {}, "config": {}, "duration": 0.1},
        "measurements": [{
            "tag": "sig", "name": "Entry Sig", "semantic": "Entry Sig",
            "feature": "Mean", "channel": 0, "start_ms": 0.0, "end_ms": 0.0,
        }],
        "feedback_workers": [_entry_worker_config()],
        "history": history if history is not None else {
            "directory": str(history_dir), "interval_seconds": 2.0,
            "flush_interval_seconds": 0.2,
        },
    }


def _entry_state_restored(client, timeout=10.0):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get("/api/state")
        assert response.status_code == 200, response.text[:300]
        last = response.json()
        restore = last.get("restore") or {}
        if restore.get("known") and restore.get("phase") in {
                "applied", "failed", "cancelled"}:
            return last
        time.sleep(0.02)
    pytest.fail(f"正式入口启动恢复未到终态: {last}")


def _entry_measurement_ready(client, timeout=8.0):
    def ready():
        state = client.get("/api/state").json()
        measurement = state.get("measurement") or {}
        return measurement.get("known") is True and "sig" in (
            measurement.get("tag_versions") or {})
    _wait_until(ready, timeout=timeout, message="正式入口测量 sig 恢复生效")
    return client.get("/api/state").json()


def _run_entry_main(tmp_path, monkeypatch, project_doc, argv, during, *, mock=False):
    """在隔离配置/临时静态目录下运行真实 scope.main；用测试替身替换 uvicorn.run。

    ART 构造与真实 sender 一律断言失败；mock 场景允许真实模拟器（不连接硬件）。
    期间回调在应用 start() 之后、stop() 之前运行，可发事件/读 /api/state。
    """
    import json as jsonlib
    import sys
    import types

    from starlette.testclient import TestClient

    from scope import main as entry
    from scope.config.settings import SettingsStore
    from scope.io.feedback_worker import FeedbackWorker
    from scope.web import create_web_app as real_create_web_app

    art = Mock(side_effect=AssertionError("正式入口验收不得构造真实 ART"))
    sender = Mock(side_effect=AssertionError("正式入口验收不得创建真实 sender"))
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art)
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)
    if not mock:
        monkeypatch.setattr(
            "scope.hardware.device_manager.SimulatorDevice",
            Mock(side_effect=AssertionError("非 mock 正式入口不得构造模拟器")),
        )

    project = tmp_path / "project.json"
    user = tmp_path / "home" / "config.json"
    project.write_text(jsonlib.dumps(project_doc, ensure_ascii=False), encoding="utf-8")
    real_store_cls = SettingsStore

    def make_store(*args, **kwargs):
        return real_store_cls(user_path=user, project_default_path=project)

    monkeypatch.setattr(entry, "SettingsStore", make_store)

    static_dir = tmp_path / "dist"
    static_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text(
        "<!doctype html><html><body>entry</body></html>", encoding="utf-8")

    def web_factory(app, *, settings=None, **kwargs):
        return real_create_web_app(
            app, static_dir=str(static_dir), settings=settings)

    monkeypatch.setattr("scope.web.create_web_app", web_factory)

    real_app_cls = entry.ScopeApplication
    captured = []

    def app_factory(*args, **kwargs):
        instance = real_app_cls(*args, **kwargs)
        captured.append(instance)
        return instance

    monkeypatch.setattr(entry, "ScopeApplication", app_factory)

    fake_uvicorn = types.ModuleType("uvicorn")
    served = {}

    def fake_run(web_app, host=None, port=None, log_level=None):
        assert captured, "main 未构造 ScopeApplication"
        served["host"], served["port"] = host, port
        client = TestClient(web_app, base_url="http://testserver")
        during(SimpleNamespace(app=captured[-1], client=client, web_app=web_app))
        return None

    fake_uvicorn.run = fake_run
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    rc = entry.main(list(argv))
    return SimpleNamespace(
        rc=rc, app=captured[0] if captured else None, served=served,
        art=art, sender=sender, static_dir=static_dir, project=project,
    )


def test_main_default_enabled_non_mock(tmp_path, monkeypatch):
    """正式入口非 mock：未显式写 enabled 也默认开启记录，写临时目录并与 viewer 闭环。"""
    history_dir = tmp_path / "entry-history"
    doc = _entry_project_doc(history_dir)
    observed = {}
    baseline_threads = set(_thread_names())

    def during(env):
        state = _entry_state_restored(env.client)
        hist = state["history"]
        observed["state_hist"] = hist
        assert hist["enabled"] is True, hist
        assert hist["running"] is True, hist
        assert Path(hist["directory"]) == history_dir.resolve(), hist["directory"]
        assert hist["interval_seconds"] == 2.0 and hist["flush_interval_seconds"] == 0.2
        assert hist["reason"] == ""
        assert "history-recorder" in _new_history_threads(baseline_threads), (
            _thread_names())
        assert "history-writer" in _new_history_threads(baseline_threads), _thread_names()
        # 启动恢复的测量/反馈在没有新帧时也生效；设备仍不自动 apply。
        state = _entry_measurement_ready(env.client)
        assert state["device"]["state"] == "stopped", state["device"]
        assert state["running"] is True
        # 记录器不启动采集：等一小段，设备仍 stopped、无模拟器/ART。
        time.sleep(0.15)
        assert env.client.get("/api/state").json()["device"]["state"] == "stopped"
        observed["art_calls"] = env.app.config_control is not None
        # 发布健康设备状态与两帧真实 EventBus 数据（非 real ART；source=art）。
        publish_device(env.app, state="healthy", generation=1)
        time.sleep(0.06)
        revision = env.client.get("/api/state").json()["measurement"]["revision"]
        t0 = time.perf_counter()
        publish_fitted(env.app, seq=1, values={"sig": 4.0}, acquired_at=t0,
                       revision=revision)
        publish_fitted(env.app, seq=2, values={"sig": 6.0}, acquired_at=t0 + 0.02,
                       revision=revision)
        time.sleep(0.12)

    outcome = _run_entry_main(
        tmp_path, monkeypatch, doc, ["--no-rpyc", "--host", "127.0.0.1", "--port", "0"],
        during,
    )
    assert outcome.rc == 0, outcome.rc
    assert outcome.served == {"host": "127.0.0.1", "port": 0}
    outcome.art.assert_not_called()
    outcome.sender.assert_not_called()
    assert outcome.app.running is False
    assert not _new_history_threads(baseline_threads), _thread_names()
    assert not (_thread_names() & set(LIVE_THREADS)), _thread_names()
    assert outcome.app.history_status()["enabled"] is True
    # 目录/月库只有临时历史目录；viewer 读到正式入口封存的尾段数据。
    assert sorted(p.name for p in history_dir.glob("history-*.db")), "正式入口未写入历史库"
    client = open_viewer(history_dir, tmp_path / "viewer-dist")
    now = time.time()
    body = get_json(client, "/api/history/series",
                    **{"from": to_iso(now - 10), "to": to_iso(now + 2),
                       "tags": "sig"})
    item = body["items"][0]
    valid_points = [p for p in item["points"] if p["valid_count"] > 0]
    assert len(valid_points) == 1, item["points"]
    assert valid_points[0]["valid_count"] == 2
    assert valid_points[0]["mean"] == 5.0 and valid_points[0]["std"] == 1.0
    assert len(item["definitions"]) == 1
    definition = item["definitions"][0]
    assert definition["name"] == "Entry Sig" and definition["feature"] == "Mean"
    assert definition["tag"] == "sig"
    # 启动恢复的反馈 worker 也进入历史反馈上下文。
    assert any(f["worker_id"] == "w0" and f["measurement_key"] == "sig"
               for f in body["feedback"]), body["feedback"]
    # 设备事件来自发布过的 healthy 状态（记录器不自行探测设备）。
    assert any(e["state"] == "healthy" and e["source"] == "art"
               for e in body["device_events"]), body["device_events"]


def test_main_mock_writes_nothing(tmp_path, monkeypatch):
    """--mock（含真实模拟器帧/测量/反馈事件）：不建历史目录/库、不启记录线程，state 明确 mock。"""
    from scope.hardware import DeviceConfig
    from scope.hardware.device_settings import default_art_params

    history_dir = tmp_path / "mock-history"
    doc = _entry_project_doc(history_dir)
    observed = {}
    baseline_threads = set(_thread_names())

    def during(env):
        state = _entry_state_restored(env.client)
        hist = state["history"]
        observed["mock_hist"] = hist
        assert hist["enabled"] is False and hist["reason"] == "mock", hist
        assert not _new_history_threads(baseline_threads), _thread_names()
        assert not history_dir.exists(), "mock 启动即创建了历史目录"
        # 真实模拟器路径：apply 后产生帧、MeasurementProcessor 计算、feedback.status 发布。
        _entry_measurement_ready(env.client)
        params = default_art_params()
        params["ai_channels"] = "ai0:1"
        params["trigger_source"] = "ai0"
        config = DeviceConfig(
            sample_rate=8000, channels_enabled=[0, 1],
            vertical_ranges=[5.0, 5.0], channel_min_vals=[-10.0, -10.0],
            channel_max_vals=[10.0, 10.0], trigger_source=0, trigger_level=0.0,
            trigger_slope="rising", record_length=200, acquisition_mode="continuous",
        )
        change = env.app.config_control.submit(params, config, action="apply")
        result = change.completion.result(timeout=10)
        assert result.ok and result.outcome == "applied", result
        assert result.status.source == "simulator" and not result.status.output_allowed
        generation = result.status.generation
        revision = env.app.authoritative_state()["measurement_status"].revision

        def has_fitted():
            snap = env.app.authoritative_state()["latest_fitted"]
            return (snap is not None and snap.source == "simulator"
                    and snap.device_generation == generation
                    and snap.measurement_revision == revision
                    and "sig" in snap.event_measurements)

        _wait_until(has_fitted, timeout=10.0, message="mock 真实测量帧到达")
        # 模拟反馈状态（worker 恢复为 paused）与运行中事件流也已存在。
        fb = env.client.get("/api/state").json().get("feedback") or {}
        assert (fb.get("total_count") or 0) >= 1, fb
        time.sleep(0.35)
        assert not _new_history_threads(baseline_threads), _thread_names()
        assert not history_dir.exists(), "mock 运行中创建了历史目录"
        observed["fitted"] = env.app.authoritative_state()["latest_fitted"]

    outcome = _run_entry_main(
        tmp_path, monkeypatch, doc, ["--mock", "--no-rpyc", "--port", "0"],
        during, mock=True,
    )
    assert outcome.rc == 0
    outcome.art.assert_not_called()
    outcome.sender.assert_not_called()
    assert outcome.app.running is False
    assert observed["fitted"] is not None
    # 运行全程及退出后：临时历史目录不存在、无任何历史库文件。
    assert not history_dir.exists(), "--mock 不得创建历史目录"
    assert list(tmp_path.rglob("history-*.db")) == [], "--mock 不得写入历史库"
    status = outcome.app.history_status()
    assert status["enabled"] is False and status["reason"] == "mock"
    assert not _new_history_threads(baseline_threads), _thread_names()


def test_main_disabled_records_nothing(tmp_path, monkeypatch):
    """history.enabled=false：不构造记录器、不建目录/库，实时入口与恢复仍工作。"""
    history_dir = tmp_path / "disabled-history"
    baseline_threads = set(_thread_names())
    doc = _entry_project_doc(
        history_dir,
        history={"enabled": False, "directory": str(history_dir),
                 "interval_seconds": 2.0, "flush_interval_seconds": 0.2},
    )

    def during(env):
        state = _entry_state_restored(env.client)
        hist = state["history"]
        assert hist["enabled"] is False and hist["reason"] == "disabled", hist
        assert not _new_history_threads(baseline_threads), _thread_names()
        assert not history_dir.exists()
        _entry_measurement_ready(env.client)
        time.sleep(0.15)
        assert not history_dir.exists()

    outcome = _run_entry_main(
        tmp_path, monkeypatch, doc, ["--no-rpyc", "--port", "0"], during)
    assert outcome.rc == 0
    outcome.art.assert_not_called()
    assert outcome.app.running is False
    assert not history_dir.exists(), "enabled=false 不得创建历史目录"
    assert list(tmp_path.rglob("history-*.db")) == []
    status = outcome.app.history_status()
    assert status["enabled"] is False and status["reason"] == "disabled"
    assert not _new_history_threads(baseline_threads), _thread_names()


def test_invalid_history_config_disables_without_blocking(tmp_path, monkeypatch):
    """非法 history 配置：正式入口捕获并禁用记录、错误可见，服务仍完成启动/退出。"""
    history_dir = tmp_path / "invalid-history"
    baseline_threads = set(_thread_names())
    doc = _entry_project_doc(
        history_dir,
        history={"directory": str(history_dir), "interval_seconds": -1},
    )

    def during(env):
        state = env.client.get("/api/state").json()
        hist = state["history"]
        assert hist["enabled"] is False, hist
        assert hist["reason"] == "config_error", hist
        assert hist["last_error"], "非法历史配置未在状态中给出错误原因"
        assert state["running"] is True
        assert not _new_history_threads(baseline_threads), _thread_names()
        assert not history_dir.exists(), "非法历史配置不得创建目录"

    outcome = _run_entry_main(
        tmp_path, monkeypatch, doc, ["--no-rpyc", "--port", "0"], during)
    assert outcome.rc == 0, "历史配置错误不应阻塞服务启动"
    outcome.art.assert_not_called()
    outcome.sender.assert_not_called()
    assert outcome.app.running is False
    assert not history_dir.exists()
    assert list(tmp_path.rglob("history-*.db")) == []
    status = outcome.app.history_status()
    assert status["enabled"] is False and status["reason"] == "config_error"
    assert status["last_error"]
    assert not _new_history_threads(baseline_threads), _thread_names()


def test_history_start_failure_does_not_block_live_runtime(tmp_path, monkeypatch):
    """记录器启动失败（历史路径是文件）：只进入状态/日志，实时测量与反馈照常工作。"""
    from scope.application import ScopeApplication
    from scope.history.config import HistoryConfig
    from scope.io.feedback_worker import FeedbackWorker
    from scope.runtime.measurement_spec import MeasurementSpec

    art = Mock(side_effect=AssertionError("不得构造 ART"))
    sender = Mock(side_effect=AssertionError("不得创建 sender"))
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art)
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)
    bad_dir = tmp_path / "history-is-a-file"
    bad_dir.write_text("not a directory", encoding="utf-8")
    baseline_threads = set(_thread_names())
    app = ScopeApplication(
        mock=False, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
        history_config=HistoryConfig(
            enabled=True, directory=str(bad_dir),
            interval_seconds=1.0, flush_interval_seconds=0.2,
        ),
    )
    try:
        app.start()  # 不得因历史启动失败抛出或中止实时装配
        assert app.running is True
        state = app.authoritative_state()
        hist = state["history_status"]
        assert hist["enabled"] is True and hist["running"] is False, hist
        assert hist["reason"] == "start_failed", hist
        assert hist["last_error"], "记录器启动失败需在状态中可见"
        assert bad_dir.is_file() and bad_dir.read_text(encoding="utf-8") == "not a directory"
        assert not _new_history_threads(baseline_threads), _thread_names()

        # 实时测量照常：真实 EventBus + MeasurementProcessor 结果锁存、可发布。
        publish_device(app, state="healthy", generation=1)
        time.sleep(0.06)
        status = set_specs(app, [MeasurementSpec(tag="sig", channel=0, feature="Mean")])
        time.sleep(0.06)
        t0 = time.perf_counter()
        publish_fitted(app, seq=1, values={"sig": 1.0}, acquired_at=t0,
                       revision=status.revision)
        _wait_until(
            lambda: app.authoritative_state()["latest_fitted"] is not None
            and "sig" in app.authoritative_state()["latest_fitted"].event_measurements,
            timeout=5.0, message="历史启动失败时实时锁存仍工作",
        )
        # 反馈控制照常可用（无目标 worker 不创建 sender）。
        _add_worker(app, "w0", "sig")
        _wait_until(
            lambda: (app.authoritative_state().get("feedback_status") is not None
                     and any(w.worker_id == "w0" for w in
                             app.authoritative_state()["feedback_status"].workers)),
            timeout=6.0, message="历史启动失败时反馈仍可创建",
        )
        _feedback_command(app, "pause", "w0")
        assert app.running is True
        assert not _new_history_threads(baseline_threads), _thread_names()
        assert "not a directory" == bad_dir.read_text(encoding="utf-8")
    finally:
        app.stop()
        _wait_history_threads_exit(baseline=baseline_threads)
    assert app.running is False
    assert not (_thread_names() & set(LIVE_THREADS)), _thread_names()


def get_json(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, (path, response.status_code, response.text[:500])
    assert response.headers.get("cache-control") == "no-store", (
        path, response.headers.get("cache-control"))
    body = response.json()
    assert body.get("ok") is True, body
    return body


# 供后续查看器测试复用的 12 月/11 月时间基准
NOV_T0 = utc_epoch(2026, 11, 30, 23, 59, 0)
DEC_T0 = utc_epoch(2026, 12, 1, 0, 0, 5)


def to_iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def test_viewer_cross_month_definitions_feedback_device_gaps(tmp_path):
    """独立夹具：跨月 series/items/definitions（含重启同版本号归属）/gaps/feedback/device_events。"""
    info = build_cross_month_fixture(tmp_path / "history")
    client = open_viewer(info["directory"], tmp_path / "dist")
    from_iso, to_iso_text = to_iso(info["from"]), to_iso(info["to"])

    # ── meta：扫描两个月库，latest_committed 取最大 last_commit_utc ──
    meta = get_json(client, "/api/history/meta")
    assert meta["schema_version"] == 1
    assert meta["timezone"] == "UTC"
    assert [m["month"] for m in meta["months"]] == ["2026-11", "2026-12"]
    for month in meta["months"]:
        assert month["size_bytes"] > 0
        assert iso_to_epoch(month["first_utc"]) <= iso_to_epoch(month["last_utc"])
    assert iso_to_epoch(meta["latest_committed_utc"]) == iso_to_epoch(
        "2026-12-01T00:00:26.000000Z")
    assert iso_to_epoch(meta["server_time_utc"]) > 0

    # ── items：范围内有统计的 tag、versions、point_count ──
    items = get_json(client, "/api/history/items", **{"from": from_iso, "to": to_iso_text})
    by_tag = {item["tag"]: item for item in items["items"]}
    assert set(by_tag) == {"a", "b", "s"}
    assert by_tag["a"]["point_count"] == 8
    assert sorted(by_tag["a"]["versions"]) == [1, 2]
    assert by_tag["b"]["point_count"] == 3 and by_tag["b"]["versions"] == [1]
    assert by_tag["s"]["point_count"] == 3 and by_tag["s"]["versions"] == [1]
    assert iso_to_epoch(by_tag["a"]["first_utc"]) == NOV_T0
    assert iso_to_epoch(by_tag["a"]["last_utc"]) == DEC_T0 + 30
    assert by_tag["a"]["unit"] == "V" and by_tag["a"]["feature"] == "Vpp"
    assert by_tag["a"]["name"] == "Alpha2"

    # 带 +08:00 偏移的查询参数被接受并归一化为 UTC 输出
    shifted = get_json(
        client, "/api/history/series",
        **{"from": "2026-12-01T07:58:00+08:00", "to": "2026-12-01T08:00:35+08:00",
           "tags": "a,b,s"},
    )
    assert iso_to_epoch(shifted["from"]) == info["from"]
    assert iso_to_epoch(shifted["to"]) == info["to"]
    assert shifted["from"].endswith("Z") and shifted["to"].endswith("Z")
    assert {i["tag"] for i in shifted["items"]} == {"a", "b", "s"}

    body = get_json(client, "/api/history/series",
                    **{"from": from_iso, "to": to_iso_text, "tags": "a,b,s"})
    assert body["max_points"] == 1200
    assert body["latest_committed_utc"] == meta["latest_committed_utc"]
    series = {item["tag"]: item for item in body["items"]}
    assert set(series) == {"a", "b", "s"}

    # ── a：定义 v1 定义→删除，v2 同名重建；点携带 tag_version/revision/session_id ──
    a = series["a"]
    a_points = a["points"]
    assert len(a_points) == 8
    a_defs = {(d["session_id"], d["version"]): d for d in a["definitions"]}
    assert set(a_defs) == {("session-1", 1), ("session-1", 2)}
    d1, d2 = a_defs[("session-1", 1)], a_defs[("session-1", 2)]
    assert d1["name"] == "Alpha" and d1["feature"] == "Mean" and d1["channel"] == 0
    assert d1["revision"] == 1 and iso_to_epoch(d1["valid_from_utc"]) == utc_epoch(
        2026, 11, 30, 23, 50)
    assert d1["valid_to_utc"] is not None
    assert iso_to_epoch(d1["valid_to_utc"]) <= iso_to_epoch(d2["valid_from_utc"]) + 1e-6
    assert d2["name"] == "Alpha2" and d2["feature"] == "Vpp" and d2["channel"] == 1
    assert d2["revision"] == 2 and iso_to_epoch(d2["valid_from_utc"]) == DEC_T0 + 23
    assert d2["valid_to_utc"] is None
    # 每个点都能通过 (session_id, tag, tag_version) 关联到唯一定义；revision 仅追溯。
    for point in a_points:
        key = (point["session_id"], point["tag_version"])
        assert key in a_defs, point
        assert point["revision"] == a_defs[key]["revision"]
    assert [p["tag_version"] for p in a_points] == [1] * 7 + [2]
    assert [p["revision"] for p in a_points] == [1] * 7 + [2]
    # 原始点数值与缺口标记原样保留（未缩小时 merged_count=1）
    assert all(p["merged_count"] == 1 for p in a_points)
    assert a_points[0]["mean"] == 1.0 and a_points[0]["std"] == 0.5
    assert iso_to_epoch(a_points[0]["min_at_utc"]) == NOV_T0 + 1
    assert iso_to_epoch(a_points[0]["max_at_utc"]) == NOV_T0 + 3
    assert a_points[0]["min"] == 0.2 and a_points[0]["max"] == 1.8
    assert a_points[2]["gap_flags"] == 2
    assert iso_to_epoch(a_points[3]["start_utc"]) == DEC_T0
    assert a_points[5]["valid_count"] == 0 and a_points[5]["gap_flags"] == 8
    assert a_points[5]["mean"] is None and a_points[5]["std"] is None
    assert a_points[5]["min"] is None and a_points[5]["min_at_utc"] is None
    assert a_points[5]["max"] is None and a_points[5]["max_at_utc"] is None
    assert a_points[4]["invalid_count"] == 1
    assert a_points[4]["quality"]["invalid_reasons"] == {"ratio_den": 1}
    assert a_points[4]["quality"]["plateau_exceeded"] == 2

    # ── b：同版本定义跨月复制按 (tag, revision, event_kind, session_id) 去重取最早 ──
    b = series["b"]
    assert len(b["points"]) == 3
    assert len(b["definitions"]) == 1, b["definitions"]
    b_def = b["definitions"][0]
    assert iso_to_epoch(b_def["valid_from_utc"]) == utc_epoch(2026, 11, 30, 23, 50)
    assert b_def["session_id"] == "session-1" and b_def["version"] == 1

    # ── s：同月重启后 version 号复用为 1，但定义不同；点按 session_id 归属 ──
    s = series["s"]
    s_defs = {(d["session_id"], d["version"]): d for d in s["definitions"]}
    assert set(s_defs) == {("session-1", 1), ("session-2", 1)}
    assert s_defs[("session-1", 1)]["name"] == "Session One"
    assert s_defs[("session-1", 1)]["feature"] == "Mean"
    assert s_defs[("session-1", 1)]["channel"] == 0
    assert s_defs[("session-2", 1)]["name"] == "Session Two"
    assert s_defs[("session-2", 1)]["feature"] == "Vpp"
    assert s_defs[("session-2", 1)]["channel"] == 1
    assert s_defs[("session-2", 1)]["start_ms"] == 1.0
    assert s_defs[("session-2", 1)]["end_ms"] == 2.0
    assert [p["session_id"] for p in s["points"]] == ["session-1", "session-2", "session-2"]
    for point in s["points"]:
        definition = s_defs[(point["session_id"], point["tag_version"])]
        assert point["revision"] == definition["revision"] == 1
    # 两个 session 的定义各自保留且不互相覆盖；点按 (session_id, tag_version) 归属。
    # 注：旧会话定义没有 removed 事件，其 valid_to 可能保持 null（实现按会话分组推导），
    # 因此消费方必须用点的 session_id 消歧，而不能仅按时间重叠挑选定义。
    old, new = s_defs[("session-1", 1)], s_defs[("session-2", 1)]
    assert iso_to_epoch(old["valid_from_utc"]) < iso_to_epoch(new["valid_from_utc"])
    assert len({(d["session_id"], d["version"]) for d in s["definitions"]}) == 2

    # ── 缺口：全局缺口 + 匹配 tag 的缺口；不相关 tag 的缺口不返回 ──
    a_gap_kinds = sorted(g["kind"] for g in a["gaps"])
    assert a_gap_kinds == ["acquisition_interrupt", "no_samples", "queue_drop", "sequence_gap"]
    seq = next(g for g in a["gaps"] if g["kind"] == "sequence_gap")
    assert iso_to_epoch(seq["start_utc"]) == NOV_T0 + 11
    assert iso_to_epoch(seq["end_utc"]) == NOV_T0 + 12
    assert iso_to_epoch(seq["observed_at_utc"]) == NOV_T0 + 12
    assert seq["details"] == {"expected": 3, "got": 5}
    queue = next(g for g in a["gaps"] if g["kind"] == "queue_drop")
    assert queue["details"] == {"dropped": 1}
    assert sorted(g["kind"] for g in b["gaps"]) == ["acquisition_interrupt", "queue_drop"]
    assert sorted(g["kind"] for g in s["gaps"]) == ["acquisition_interrupt", "queue_drop"]

    # ── 反馈状态：跨月相邻同状态合并、范围裁剪、目标/原因字段 ──
    feedback = body["feedback"]
    w0 = [f for f in feedback if f["worker_id"] == "w0"]
    w0_sorted = sorted(w0, key=lambda f: iso_to_epoch(f["valid_from_utc"]))
    # 允许运行段按“跨月相邻同状态合并”为一段；若实现保留相邻两段，也必须是连续同状态。
    running = [f for f in w0_sorted if f["status"] == "running"]
    assert running, w0
    assert iso_to_epoch(running[0]["valid_from_utc"]) == info["from"]
    assert iso_to_epoch(running[-1]["valid_to_utc"]) == DEC_T0 + 15
    for left, right in zip(running, running[1:]):
        assert left["measurement_key"] == right["measurement_key"]
        assert iso_to_epoch(left["valid_to_utc"]) == iso_to_epoch(right["valid_from_utc"])
    for run in running:
        assert run["measurement_key"] == "a" and run["preset_value"] == 2.0
    paused = [f for f in w0_sorted if f["status"] == "paused"]
    assert len(paused) == 1
    assert iso_to_epoch(paused[0]["valid_from_utc"]) == DEC_T0 + 15
    # 未关闭状态只到已提交观察边界（最后提交 00:00:26），不延伸到查询终点 00:00:35。
    committed_boundary = iso_to_epoch(body["latest_committed_utc"])
    assert iso_to_epoch(paused[0]["valid_to_utc"]) == committed_boundary
    assert paused[0]["preset_value"] == 2.5
    assert paused[0]["stop_reason"] == "target_updated"
    w1 = [f for f in feedback if f["worker_id"] == "w1"]
    w1_sorted = sorted(w1, key=lambda f: iso_to_epoch(f["valid_from_utc"]))
    assert w1_sorted and all(f["status"] == "paused" for f in w1_sorted)
    assert iso_to_epoch(w1_sorted[0]["valid_from_utc"]) == utc_epoch(2026, 11, 30, 23, 59, 30)
    assert iso_to_epoch(w1_sorted[-1]["valid_to_utc"]) == committed_boundary
    for f in w1_sorted:
        assert f["measurement_key"] == "b" and f["preset_value"] == 5.0
        assert f["stop_reason"] == "error_trend"
        assert f["chain_type"] == "ad9910"
        assert f["target_info"] == "192.0.2.10:3251"
    # 范围外的旧状态不返回
    assert all(iso_to_epoch(f["valid_to_utc"] if f["valid_to_utc"] else "9999-01-01T00:00:00Z")
               > info["from"] for f in feedback)

    # ── 设备事件：范围内故障/恢复/健康；字段与顺序 ──
    events = body["device_events"]
    assert events == sorted(events, key=lambda e: iso_to_epoch(e["effective_from_utc"]))
    in_range = [e for e in events
                if info["from"] - 1e-6 <= iso_to_epoch(e["effective_from_utc"]) < info["to"]]
    assert [(e["state"], e["generation"]) for e in in_range] == [
        ("healthy", 1), ("error", 1), ("recovering", 1), ("healthy", 2)]
    assert iso_to_epoch(in_range[0]["effective_from_utc"]) == info["from"]
    error = in_range[1]
    assert error["source"] == "art" and error["message"] == "driver timeout"
    assert error["incident_id"] == "inc-1"
    assert error["requires_attention"] is True and error["recovery_attempt"] == 1
    assert in_range[2]["recovery_attempt"] == 1
    assert all(iso_to_epoch(e["effective_from_utc"]) < info["to"] for e in events)


# ── 加权合并独立参考夹具 ─────────────────────────────────────────────


def build_merge_fixture(directory):
    """构造 80 个跨月连续、同版本/同分段/无缺口有效区间，用于强制显示合并。"""
    import json  # noqa: F401

    directory = Path(directory)
    nov = create_fixture_db(directory, 2026, 11, commit_iso="2026-12-01T00:05:41.000000Z")
    dec = create_fixture_db(directory, 2026, 12, commit_iso="2026-12-01T00:05:41.000000Z")
    base = utc_epoch(2026, 11, 30, 23, 59, 0)
    insert_definition(nov, tag="m", version=1, revision=1, session_id="session-1",
                      valid_from=utc_epoch(2026, 11, 30, 23, 50), name="Merge", unit="V",
                      spec=json.loads(spec_json("m", semantic="Merge")))
    insert_definition(dec, tag="m", version=1, revision=1, session_id="session-1",
                      valid_from=utc_epoch(2026, 12, 1, 0, 0), name="Merge", unit="V",
                      observed_at=utc_epoch(2026, 11, 30, 23, 50),
                      spec=json.loads(spec_json("m", semantic="Merge")))
    rows = []
    for index in range(80):
        start = base + index * 5
        mean = 10.0 + 0.2 * index
        std = 0.5 + 0.1 * (index % 5)
        row = {
            "index": index, "tag": "m", "tag_version": 1, "revision": 1,
            "segment_id": "seg-1", "session_id": "session-1",
            "start": start, "end": start + 5,
            "mean": mean, "std": std,
            "min_value": mean - 1.5 - std, "min_at": start + 0.5 + index * 0.01,
            "max_value": mean + 1.5 + std, "max_at": start + 4.2 - index * 0.01,
            "valid_count": 3 + (index % 4), "invalid_count": 0,
            "gap_flags": 0,
            "quality": {"invalid_reasons": {}, "plateau_exceeded": index % 3},
        }
        rows.append(row)
        target = nov if start < utc_epoch(2026, 12, 1, 0, 0) else dec
        insert_stat(
            target, tag="m", tag_version=1, revision=1, segment_id="seg-1",
            session_id="session-1", start=row["start"], end=row["end"],
            mean=row["mean"], std=row["std"], min_value=row["min_value"],
            min_at=row["min_at"], max_value=row["max_value"], max_at=row["max_at"],
            valid_count=row["valid_count"], invalid_count=0, gap_flags=0,
            quality=row["quality"],
        )
    nov.commit()
    dec.commit()
    nov.close()
    dec.close()
    return {"directory": str(directory), "rows": rows,
            "from": base, "to": base + 80 * 5}


def _covered_rows(points, raw_rows):
    """把每个返回点按 [start,end] 映射回原始统计行；返回 (point, covered) 列表。"""
    raw_rows = sorted(raw_rows, key=lambda r: r["start"])
    result = []
    for point in points:
        start = iso_to_epoch(point["start_utc"])
        end = iso_to_epoch(point["end_utc"])
        covered = [r for r in raw_rows
                   if r["start"] >= start - 1e-6 and r["end"] <= end + 1e-6]
        assert covered, f"返回点没有对应原始行: {point}"
        assert abs(start - covered[0]["start"]) < 1e-6
        assert abs(end - covered[-1]["end"]) < 1e-6
        result.append((point, covered))
    return result


def _assert_point_matches_ref(point, rows):
    expected = ref_merge_rows(rows)
    assert point["merged_count"] == expected["merged_count"] == len(rows)
    assert point["valid_count"] == expected["valid_count"]
    assert point["invalid_count"] == expected["invalid_count"]
    if expected["valid_count"] == 0:
        assert point["mean"] is None and point["std"] is None
        assert point["min"] is None and point["max"] is None
        assert point["min_at_utc"] is None and point["max_at_utc"] is None
        return
    assert math.isclose(point["mean"], expected["mean"], rel_tol=1e-9, abs_tol=1e-9), (
        point["mean"], expected["mean"])
    assert math.isclose(point["std"], expected["std"], rel_tol=1e-9, abs_tol=1e-9), (
        point["std"], expected["std"])
    assert math.isclose(point["min"], expected["min"], rel_tol=1e-12, abs_tol=1e-12)
    assert math.isclose(point["max"], expected["max"], rel_tol=1e-12, abs_tol=1e-12)
    assert abs(iso_to_epoch(point["min_at_utc"]) - expected["min_at"]) < 1e-6, (
        point["min_at_utc"], expected["min_at"])
    assert abs(iso_to_epoch(point["max_at_utc"]) - expected["max_at"]) < 1e-6, (
        point["max_at_utc"], expected["max_at"])


def test_viewer_weighted_merge_matches_reference(tmp_path):
    """80 个跨月连续有效区间 + max_points=50：每点必须等于独立加权合并参考。"""
    info = build_merge_fixture(tmp_path / "history")
    client = open_viewer(info["directory"], tmp_path / "dist")
    from_iso, to_iso_text = to_iso(info["from"]), to_iso(info["to"])

    merged_body = get_json(client, "/api/history/series",
                           **{"from": from_iso, "to": to_iso_text, "tags": "m",
                              "max_points": 50})
    item = merged_body["items"][0]
    points = item["points"]
    assert 1 < len(points) <= 50, f"显示预算未生效: {len(points)}"
    assert any(p["merged_count"] > 1 for p in points)

    covered_all = _covered_rows(points, info["rows"])
    # 每个原始行恰好被一个点覆盖，顺序与时间单调
    seen = []
    for point, covered in covered_all:
        _assert_point_matches_ref(point, covered)
        seen.extend(r["index"] for r in covered)
        assert point["tag_version"] == 1 and point["session_id"] == "session-1"
        assert point["segment_id"] == "seg-1" and point["gap_flags"] == 0
        # 质量计数与 gap_flags 按合并规则累加/按位或
        assert point["quality"]["plateau_exceeded"] == sum(
            r["quality"]["plateau_exceeded"] for r in covered)
    assert seen == list(range(80)), "合并点覆盖的原始行不连续/重复/遗漏"
    assert [iso_to_epoch(p["start_utc"]) for p in points] == sorted(
        iso_to_epoch(p["start_utc"]) for p in points)
    # 合并公式不是“平均标准差”：用全局点与 summary 对照
    all_values_mean, all_values_std = ref_merge_rows(info["rows"])["mean"], ref_merge_rows(
        info["rows"])["std"]

    summary = get_json(client, "/api/history/summary",
                       **{"from": from_iso, "to": to_iso_text, "tags": "m"})
    assert len(summary["items"]) == 1
    item_summary = summary["items"][0]
    assert item_summary["tag"] == "m"
    assert item_summary["point_count"] == 80
    assert item_summary["incomplete_count"] == 0
    assert item_summary["valid_count"] == sum(r["valid_count"] for r in info["rows"])
    assert item_summary["invalid_count"] == 0
    assert math.isclose(item_summary["mean"], all_values_mean, rel_tol=1e-9, abs_tol=1e-9)
    assert math.isclose(item_summary["std"], all_values_std, rel_tol=1e-9, abs_tol=1e-9)
    expected_all = ref_merge_rows(info["rows"])
    assert item_summary["min"] == expected_all["min"]
    assert item_summary["max"] == expected_all["max"]
    assert iso_to_epoch(item_summary["min_at_utc"]) == expected_all["min_at"]
    assert iso_to_epoch(item_summary["max_at_utc"]) == expected_all["max_at"]
    assert iso_to_epoch(item_summary["start_utc"]) == info["from"]
    assert iso_to_epoch(item_summary["end_utc"]) == info["to"]
    # 对显示点再合并（按有效样本加权）也应还原全局参考，验证各点方差未丢失组间项。
    merged_again = ref_merge_rows([
        {"mean": p["mean"], "std": p["std"], "valid_count": p["valid_count"],
         "min": p["min"], "min_at": iso_to_epoch(p["min_at_utc"]),
         "max": p["max"], "max_at": iso_to_epoch(p["max_at_utc"]),
         "invalid_count": p["invalid_count"]}
        for p in points
    ])
    assert math.isclose(merged_again["mean"], all_values_mean, rel_tol=1e-9, abs_tol=1e-9)
    assert math.isclose(merged_again["std"], all_values_std, rel_tol=1e-9, abs_tol=1e-9)

    # max_points=5000 不触发合并：80 个原始点原样返回
    full_body = get_json(client, "/api/history/series",
                         **{"from": from_iso, "to": to_iso_text, "tags": "m",
                            "max_points": 5000})
    full_points = full_body["items"][0]["points"]
    assert len(full_points) == 80
    assert all(p["merged_count"] == 1 for p in full_points)
    assert [p["mean"] for p in full_points] == [r["mean"] for r in info["rows"]]
    # 默认 max_points=1200 同样不合并
    default_body = get_json(client, "/api/history/series",
                            **{"from": from_iso, "to": to_iso_text, "tags": "m"})
    assert len(default_body["items"][0]["points"]) == 80
    # 不同显示预算下 summary 必须始终是同一份原始行加权结果
    for budget in (50, 1200, 5000):
        get_json(client, "/api/history/series",
                 **{"from": from_iso, "to": to_iso_text, "tags": "m",
                    "max_points": budget})
        again = get_json(client, "/api/history/summary",
                         **{"from": from_iso, "to": to_iso_text, "tags": "m"})
        assert again["items"][0]["mean"] == item_summary["mean"]
        assert again["items"][0]["std"] == item_summary["std"]
        assert again["items"][0]["valid_count"] == item_summary["valid_count"]


def build_break_fixture(directory):
    """构造跨版本、跨分段、跨会话、含缺口/空有效区间的连续时间序列，测试合并阻断。"""
    import json

    directory = Path(directory)
    dec = create_fixture_db(directory, 2026, 12, commit_iso="2026-12-01T00:20:00.000000Z")
    base = utc_epoch(2026, 12, 1, 0, 0, 0)
    insert_definition(dec, tag="c", version=1, revision=1, session_id="session-1",
                      valid_from=base - 60, name="C-one", unit="V",
                      spec=json.loads(spec_json("c", semantic="C-one")))
    insert_definition(dec, tag="c", version=2, revision=2, session_id="session-1",
                      valid_from=base + 150, name="C-two", unit="V",
                      spec=json.loads(spec_json("c", channel=1, semantic="C-two")))
    insert_definition(dec, tag="c", version=1, revision=1, session_id="session-2",
                      valid_from=base + 600, name="C-restart", unit="V",
                      spec=json.loads(spec_json("c", feature="Vpp", channel=0,
                                                semantic="C-restart")))

    rows = []

    def add(index, start, *, version, revision, segment, session, gap_flags=0,
            valid_count=None, invalid_count=0, mean=None):
        valid_count = (3 + index % 4) if valid_count is None else valid_count
        if mean is None:
            mean = 20.0 + 0.37 * index
        std = 0.4 + 0.05 * (index % 3)
        row = {
            "index": index, "tag": "c", "tag_version": version,
            "revision": revision, "segment_id": segment, "session_id": session,
            "start": start, "end": start + 5,
            "mean": mean if valid_count else None,
            "std": std if valid_count else None,
            "min_value": (mean - 1.0 - std) if valid_count else None,
            "min_at": (start + 0.7 + index * 0.001) if valid_count else None,
            "max_value": (mean + 1.0 + std) if valid_count else None,
            "max_at": (start + 3.9 - index * 0.001) if valid_count else None,
            "valid_count": valid_count, "invalid_count": invalid_count,
            "gap_flags": gap_flags,
            "quality": {"invalid_reasons": {}, "plateau_exceeded": index % 2},
        }
        rows.append(row)
        insert_stat(
            dec, tag="c", tag_version=version, revision=revision, segment_id=segment,
            session_id=session, start=row["start"], end=row["end"],
            mean=row["mean"], std=row["std"], min_value=row["min_value"],
            min_at=row["min_at"], max_value=row["max_value"], max_at=row["max_at"],
            valid_count=valid_count, invalid_count=invalid_count,
            gap_flags=gap_flags, quality=row["quality"],
        )

    # A：v1 / seg-1 / session-1，30 行连续
    for index in range(30):
        add(index, base + index * 5, version=1, revision=1,
            segment="seg-1", session="session-1")
    # B：v2 / seg-1 / session-1，30 行连续（定义切换）
    for index in range(30, 60):
        add(index, base + index * 5, version=2, revision=2,
            segment="seg-1", session="session-1")
    # C：v2 / seg-2 / session-1，25 行，与 B 之间有不连续（从 base+305 开始）
    for k, index in enumerate(range(60, 85)):
        add(index, base + 305 + k * 5, version=2, revision=2,
            segment="seg-2", session="session-1")
    # N：5 行无有效样本（gap_flags=8），夹在 C 后
    n_start = base + 305 + 25 * 5  # base + 430
    for k, index in enumerate(range(85, 90)):
        add(index, n_start + k * 5, version=2, revision=2, segment="seg-2",
            session="session-1", gap_flags=8, valid_count=0, invalid_count=2)
    # D：v2 / seg-2 / session-1，25 行，其中一行 gap_flags=2（序号缺口），前后连续
    d_start = n_start + 25
    for k, index in enumerate(range(90, 115)):
        flags = 2 if k == 12 else 0
        add(index, d_start + k * 5, version=2, revision=2, segment="seg-2",
            session="session-1", gap_flags=flags)
    # E：重启后的 session-2，version 号复用 1，seg-3，25 行；与 D 不连续（D 止于 base+580）
    e_start = base + 600
    for k, index in enumerate(range(115, 140)):
        add(index, e_start + k * 5, version=1, revision=1, segment="seg-3",
            session="session-2")

    insert_gap(dec, kind="no_samples", tag="c", start=n_start,
               end=n_start + 25, observed_at=n_start + 25, segment_id="seg-2")
    insert_gap(dec, kind="sequence_gap", tag="c", start=d_start + 12 * 5,
               end=d_start + 12 * 5 + 1, observed_at=d_start + 12 * 5 + 1,
               segment_id="seg-2")
    dec.commit()
    dec.close()
    return {"directory": str(directory), "rows": rows,
            "from": base, "to": e_start + 25 * 5}


def test_viewer_merge_respects_breaks(tmp_path):
    """合并只能在同 (session_id, tag_version, segment) 连续且全有效区间内进行。"""
    info = build_break_fixture(tmp_path / "history")
    client = open_viewer(info["directory"], tmp_path / "dist")
    from_iso, to_iso_text = to_iso(info["from"]), to_iso(info["to"])
    body = get_json(client, "/api/history/series",
                    **{"from": from_iso, "to": to_iso_text, "tags": "c",
                       "max_points": 50})
    item = body["items"][0]
    points = item["points"]
    assert 1 < len(points) <= 50
    covered_all = _covered_rows(points, info["rows"])
    covered_indexes = []
    for point, covered in covered_all:
        _assert_point_matches_ref(point, covered)
        covered_indexes.extend(r["index"] for r in covered)
        versions = {r["tag_version"] for r in covered}
        segments = {r["segment_id"] for r in covered}
        sessions = {r["session_id"] for r in covered}
        gaps = {r["gap_flags"] for r in covered}
        empties = {r["valid_count"] == 0 for r in covered}
        assert len(versions) == 1 and point["tag_version"] in versions, point
        assert len(segments) == 1 and point["segment_id"] in segments, point
        assert len(sessions) == 1 and point["session_id"] in sessions, point
        assert len(gaps) == 1 and gaps == {0} or len(covered) == 1, (
            "缺口区间与其它区间合并", point)
        assert (not any(empties)) or len(covered) == 1, ("空有效区间被合并", point)
        if len(covered) > 1:
            assert point["gap_flags"] == 0
            assert all(r["valid_count"] > 0 for r in covered)
            for left, right in zip(covered, covered[1:]):
                assert abs(left["end"] - right["start"]) < 1e-6, ("跨不连续区间合并", point)
        assert point["quality"]["plateau_exceeded"] == sum(
            r["quality"]["plateau_exceeded"] for r in covered)
        # start/end 取并集边界
        assert iso_to_epoch(point["start_utc"]) == covered[0]["start"]
        assert iso_to_epoch(point["end_utc"]) == covered[-1]["end"]
    assert covered_indexes == list(range(140)), (
        "合并点覆盖的原始行不连续/重复/遗漏", covered_indexes[:10], len(covered_indexes))
    assert [iso_to_epoch(p["start_utc"]) for p in points] == sorted(
        iso_to_epoch(p["start_utc"]) for p in points)

    # 关键阻断点：版本切换、分段/会话切换、缺口行、空有效行都必须单独成点。
    def point_for(index):
        return next(p for p, covered in covered_all
                    if any(r["index"] == index for r in covered))

    for left, right in ((29, 30), (59, 60), (84, 85), (89, 90), (101, 102),
                        (102, 103), (114, 115)):
        assert point_for(left) is not point_for(right), (
            f"合并跨越边界 index {left}->{right}", point_for(left))
    # 缺口/无样本行必须 merged_count=1（含相邻无样本行之间也不合并）
    for gap_index in (85, 86, 87, 88, 89, 102):
        point = point_for(gap_index)
        assert point["merged_count"] == 1, point
        if gap_index == 102:
            assert point["gap_flags"] == 2
        else:
            assert point["valid_count"] == 0 and point["gap_flags"] == 8

    # summary 覆盖全部原始行（含缺口/空有效行），必须与独立参考一致
    summary = get_json(client, "/api/history/summary",
                       **{"from": from_iso, "to": to_iso_text, "tags": "c"})
    item_summary = summary["items"][0]
    expected = ref_merge_rows(info["rows"])
    assert item_summary["point_count"] == 140
    assert item_summary["incomplete_count"] == 6
    assert item_summary["valid_count"] == expected["valid_count"]
    assert item_summary["invalid_count"] == sum(r["invalid_count"] for r in info["rows"])
    assert math.isclose(item_summary["mean"], expected["mean"], rel_tol=1e-9, abs_tol=1e-9)
    assert math.isclose(item_summary["std"], expected["std"], rel_tol=1e-9, abs_tol=1e-9)
    assert item_summary["min"] == expected["min"] and item_summary["max"] == expected["max"]
    assert abs(iso_to_epoch(item_summary["min_at_utc"]) - expected["min_at"]) < 1e-6
    assert abs(iso_to_epoch(item_summary["max_at_utc"]) - expected["max_at"]) < 1e-6
    assert iso_to_epoch(item_summary["start_utc"]) == info["from"]
    assert iso_to_epoch(item_summary["end_utc"]) == info["to"]

    # 定义：c 在 session-1 有 v1/v2，在 session-2 复用 version=1；点必须按 session 归属
    defs = {(d["session_id"], d["version"]): d for d in item["definitions"]}
    assert set(defs) == {("session-1", 1), ("session-1", 2), ("session-2", 1)}
    assert defs[("session-1", 1)]["name"] == "C-one"
    assert defs[("session-1", 2)]["name"] == "C-two"
    assert defs[("session-2", 1)]["name"] == "C-restart"
    for point in points:
        assert (point["session_id"], point["tag_version"]) in defs


def test_viewer_csv_export_matches_raw_rows(tmp_path):
    """CSV 导出原始统计行（不合并），固定表头、字段值、编码与附件头。"""
    import csv
    import io

    info = build_cross_month_fixture(tmp_path / "history")
    client = open_viewer(info["directory"], tmp_path / "dist")
    from_iso, to_iso_text = to_iso(info["from"]), to_iso(info["to"])
    response = client.get("/api/history/export.csv",
                          params={"from": from_iso, "to": to_iso_text, "tags": "a,s"})
    assert response.status_code == 200, response.text[:500]
    content_type = response.headers.get("content-type", "")
    assert content_type.lower().startswith("text/csv"), content_type
    assert "charset=utf-8" in content_type.lower()
    disposition = response.headers.get("content-disposition", "")
    assert "attachment" in disposition.lower(), disposition
    assert "20261130" in disposition or "2026-11-30" in disposition, disposition
    assert response.headers.get("cache-control") == "no-store"
    text = response.content.decode("utf-8")
    rows = list(csv.reader(io.StringIO(text)))
    expected_header = [
        "tag", "definition_version", "revision", "interval_start_utc",
        "interval_end_utc", "mean", "std", "min", "min_at_utc", "max",
        "max_at_utc", "valid_count", "invalid_count", "gap_flags", "quality_json",
        "segment_id", "source", "device_generation", "session_id",
    ]
    assert rows[0] == expected_header, rows[0]
    data = rows[1:]
    assert len(data) == 11, f"应导出 a(8)+s(3) 共 11 行原始点，实际 {len(data)}"
    import json as jsonlib

    exported = {}
    for row in data:
        record = dict(zip(expected_header, row))
        assert record["source"] == "art" and record["device_generation"] == "1"
        exported[(record["tag"], iso_to_epoch(record["interval_start_utc"]))] = record
    # a 的第 6 行：无有效样本 → 数值列留空，不写 NaN/Infinity
    empty_row = exported[("a", DEC_T0 + 10)]
    for column in ("mean", "std", "min", "min_at_utc", "max", "max_at_utc"):
        assert empty_row[column] == "", (column, empty_row[column])
    assert empty_row["valid_count"] == "0" and empty_row["invalid_count"] == "2"
    assert empty_row["gap_flags"] == "8"
    assert jsonlib.loads(empty_row["quality_json"])["invalid_reasons"] == {
        "window_invalid": 2}
    # a 的第 5 行：quality_json 原样编码、invalid_count 保留
    row5 = exported[("a", DEC_T0 + 5)]
    assert row5["valid_count"] == "4" and row5["invalid_count"] == "1"
    assert jsonlib.loads(row5["quality_json"]) == {
        "invalid_reasons": {"ratio_den": 1}, "plateau_exceeded": 2}
    assert float(row5["mean"]) == 9.0 and float(row5["std"]) == 1.0
    assert iso_to_epoch(row5["min_at_utc"]) == DEC_T0 + 5.5
    # s 的两条 session-2 行与一条 session-1 行都保留 session_id
    s_rows = [r for r in data if r[0] == "s"]
    assert sorted(r[18] for r in s_rows) == ["session-1", "session-2", "session-2"]
    # 数值列不得出现 NaN/Infinity（时间列为 ISO 字符串，单独解析）
    for row in data:
        for column in ("mean", "std", "min", "max"):
            value = row[expected_header.index(column)]
            if value != "":
                assert math.isfinite(float(value)), (column, value)


def test_viewer_readonly_and_empty_directory(tmp_path):
    """查看器不修改库字节/mtime、不创建 WAL/SHM；缺失目录不创建。"""
    import hashlib

    # 缺失目录：按空历史返回，不创建目录
    missing = tmp_path / "does-not-exist" / "history"
    client = open_viewer(missing, tmp_path / "dist1")
    meta = get_json(client, "/api/history/meta")
    assert meta["months"] == [] and meta["latest_committed_utc"] is None
    assert not missing.exists(), "查看器不得创建缺失的历史目录"
    items = get_json(client, "/api/history/items",
                     **{"from": to_iso(NOV_T0), "to": to_iso(DEC_T0)})
    assert items["items"] == []
    series = get_json(client, "/api/history/series",
                      **{"from": to_iso(NOV_T0), "to": to_iso(DEC_T0), "tags": "a"})
    assert series["items"] == [] or all(i["points"] == [] for i in series["items"])
    summary = get_json(client, "/api/history/summary",
                       **{"from": to_iso(NOV_T0), "to": to_iso(DEC_T0), "tags": "a"})
    assert summary["items"] == []
    response = client.get("/api/history/export.csv",
                          params={"from": to_iso(NOV_T0), "to": to_iso(DEC_T0),
                                  "tags": "a"})
    assert response.status_code == 200
    assert len(list(csv_rows(response))) <= 1
    assert not missing.exists()

    # 已有库：所有只读端点调用前后，字节哈希/mtime/大小/目录条目完全一致
    info = build_cross_month_fixture(tmp_path / "history")
    directory = Path(info["directory"])
    client = open_viewer(directory, tmp_path / "dist2")

    def snapshot():
        files = {}
        for path in sorted(directory.iterdir()):
            stat = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            files[path.name] = (stat.st_mtime_ns, stat.st_size, digest)
        return files

    before = snapshot()
    assert set(before) == {"history-202611.db", "history-202612.db"}
    from_iso, to_iso_text = to_iso(info["from"]), to_iso(info["to"])
    get_json(client, "/api/history/meta")
    get_json(client, "/api/history/items", **{"from": from_iso, "to": to_iso_text})
    get_json(client, "/api/history/series",
             **{"from": from_iso, "to": to_iso_text, "tags": "a,b,s", "max_points": 50})
    get_json(client, "/api/history/summary",
             **{"from": from_iso, "to": to_iso_text, "tags": "a,b,s"})
    response = client.get("/api/history/export.csv",
                          params={"from": from_iso, "to": to_iso_text, "tags": "a,b,s"})
    assert response.status_code == 200
    # 重复刷新也不修改
    get_json(client, "/api/history/meta")
    after = snapshot()
    assert after == before, (
        "只读查看器修改了历史库或产生了额外文件",
        {k: (before.get(k), after.get(k)) for k in set(before) | set(after) if before.get(k) != after.get(k)},
    )


def csv_rows(response):
    import csv
    import io

    return list(csv.reader(io.StringIO(response.content.decode("utf-8"))))


def test_viewer_request_validation_and_corrupt_db(tmp_path):
    """错误请求 400、只读方法 405、未知 tag 空序列、损坏库不修改且有界错误。"""
    import hashlib

    info = build_cross_month_fixture(tmp_path / "history")
    client = open_viewer(info["directory"], tmp_path / "dist")
    from_iso, to_iso_text = to_iso(info["from"]), to_iso(info["to"])

    bad_queries = [
        ("/api/history/series", {"to": to_iso_text}),                 # 缺 from
        ("/api/history/series", {"from": from_iso}),                  # 缺 to
        ("/api/history/series", {"from": "2026-11-30T23:59:30", "to": to_iso_text, "tags": "a"}),
        ("/api/history/series", {"from": from_iso, "to": "2026-12-01T00:00:35", "tags": "a"}),
        ("/api/history/series", {"from": to_iso_text, "to": from_iso, "tags": "a"}),
        ("/api/history/series", {"from": from_iso, "to": from_iso, "tags": "a"}),
        ("/api/history/series", {"from": from_iso, "to": to_iso_text, "tags": "a",
                                 "max_points": "49"}),
        ("/api/history/series", {"from": from_iso, "to": to_iso_text, "tags": "a",
                                 "max_points": "5001"}),
        ("/api/history/series", {"from": from_iso, "to": to_iso_text, "tags": "a",
                                 "max_points": "abc"}),
        ("/api/history/series", {"from": from_iso, "to": to_iso_text, "tags": "a",
                                 "unknown": "1"}),
        ("/api/history/series", {"from": from_iso, "to": to_iso_text,
                                 "tags": ",".join(f"t{i}" for i in range(65))}),
        ("/api/history/items", {"from": "not-a-time", "to": to_iso_text}),
        ("/api/history/summary", {"from": from_iso, "to": to_iso_text, "tags": "a",
                                  "unknown": "1"}),
        ("/api/history/export.csv", {"from": from_iso, "to": to_iso_text, "tags": "a",
                                     "max_points": "50"}),
        ("/api/history/summary", {"from": from_iso, "to": to_iso_text, "tags": "a",
                                  "max_points": "50"}),
        ("/api/history/meta", {"from": from_iso}),
    ]
    for path, params in bad_queries:
        response = client.get(path, params=params)
        assert response.status_code == 400, (path, params, response.status_code, response.text[:300])
        body = response.json()
        assert body.get("ok") is False and body.get("error_code") and body.get("message"), body
    # 重复冲突参数 → 400
    for path in ("/api/history/series", "/api/history/items", "/api/history/summary",
                 "/api/history/export.csv"):
        response = client.get(
            path, params=[("from", from_iso), ("to", to_iso_text), ("tags", "a"),
                          ("tags", "b")])
        if path == "/api/history/items":
            # items 不接受 tags；重复 tags 属于未知参数，同样 400
            pass
        assert response.status_code == 400, (path, response.text[:300])
        assert response.json()["ok"] is False

    # 未知 tag：空序列（200）
    unknown = get_json(client, "/api/history/series",
                       **{"from": from_iso, "to": to_iso_text, "tags": "nope"})
    assert unknown["items"] == [] or all(i["points"] == [] for i in unknown["items"])
    unknown_summary = get_json(client, "/api/history/summary",
                               **{"from": from_iso, "to": to_iso_text, "tags": "nope"})
    assert unknown_summary["items"] == []

    # 只读：非 GET 方法 405 且不改变库
    before = {p.name: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
              for p in Path(info["directory"]).iterdir()}
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        response = client.request(
            method, "/api/history/meta",
            headers={"content-type": "application/json"}, content=b"{}")
        assert response.status_code == 405, (method, response.status_code, response.text[:200])
    assert client.get("/api/history/meta").status_code == 200
    after = {p.name: (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
             for p in Path(info["directory"]).iterdir()}
    assert after == before

    # 损坏库：不得被修改/重建；响应必须是有界 JSON 错误或安全跳过，而不是未处理异常。
    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    corrupt_file = corrupt_dir / "history-202612.db"
    corrupt_file.write_bytes(b"this is not a sqlite database" * 16)
    corrupt_before = (corrupt_file.stat().st_mtime_ns, hashlib.sha256(
        corrupt_file.read_bytes()).hexdigest())
    corrupt_client = open_viewer(corrupt_dir, tmp_path / "dist-corrupt")
    for path, params in (
        ("/api/history/meta", {}),
        ("/api/history/items", {"from": from_iso, "to": to_iso_text}),
        ("/api/history/series", {"from": from_iso, "to": to_iso_text, "tags": "a"}),
        ("/api/history/summary", {"from": from_iso, "to": to_iso_text, "tags": "a"}),
        ("/api/history/export.csv", {"from": from_iso, "to": to_iso_text, "tags": "a"}),
    ):
        response = corrupt_client.get(path, params=params)
        assert response.status_code in (200, 500, 503), (
            path, response.status_code, response.text[:300])
        content_type = response.headers.get("content-type", "")
        assert "json" in content_type.lower(), (path, content_type, response.text[:200])
        body = response.json()
        if response.status_code != 200:
            assert body.get("ok") is False and body.get("error_code"), body
    corrupt_after = (corrupt_file.stat().st_mtime_ns, hashlib.sha256(
        corrupt_file.read_bytes()).hexdigest())
    assert corrupt_after == corrupt_before, "损坏库被查看器修改"
    assert [p.name for p in corrupt_dir.iterdir()] == ["history-202612.db"], (
        "损坏库查看产生了额外文件", [p.name for p in corrupt_dir.iterdir()])


def test_viewer_import_isolation(tmp_path):
    """查看器导入链不得加载设备/反馈/实时应用模块，也不得启动后台线程。"""
    import subprocess
    import sys

    code = (
        "import sys, threading\n"
        "import scope.history.viewer as viewer\n"
        "import scope.history_viewer as entry\n"
        "import scope.history.query as query\n"
        "banned = {'scope.application', 'scope.web', 'scope.hardware', 'scope.io',"
        " 'artdaq', 'scope.main', 'scope.runtime', 'scope.io.feedback_worker'}\n"
        "loaded = sorted(m for m in sys.modules if m in banned or"
        " m.split('.')[0] == 'artdaq' or m.startswith(('scope.application.',"
        " 'scope.hardware.', 'scope.io.', 'scope.web.')))\n"
        "print('LOADED=' + repr(loaded))\n"
        "threads = sorted(t.name for t in threading.enumerate()"
        " if t.name != 'MainThread')\n"
        "print('THREADS=' + repr(threads))\n"
    )
    completed = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                               cwd=str(Path(__file__).resolve().parents[1]),
                               capture_output=True, text=True, timeout=90)
    assert completed.returncode == 0, completed.stderr
    assert "LOADED=[]" in completed.stdout, completed.stdout
    assert "THREADS=[]" in completed.stdout, completed.stdout


def test_viewer_does_not_start_recorder_threads(tmp_path):
    """构造查看器并发出请求后不应出现记录/设备/反馈运行线程。"""
    import threading

    info = build_cross_month_fixture(tmp_path / "history")
    before = {t.name for t in threading.enumerate()}
    client = open_viewer(info["directory"], tmp_path / "dist")
    get_json(client, "/api/history/series",
             **{"from": to_iso(info["from"]), "to": to_iso(info["to"]), "tags": "a"})
    after = {t.name for t in threading.enumerate()}
    new_names = after - before
    forbidden = {"history-recorder", "history-writer", "scope-device", "art-acquire",
                 "measurement-processor", "async-worker", "feedback-rpyc"}
    assert not (new_names & forbidden), new_names


# ══════════════════════════════════════════════════════════════════════
# 真实 ScopeApplication + 真实 EventBus + 真实记录器/写线程 + 真实查看器
# ══════════════════════════════════════════════════════════════════════

HISTORY_THREADS = ("history-recorder", "history-writer")
LIVE_THREADS = ("scope-device", "art-acquire", "art-reconnect", "sim-trigger",
                "measurement-processor", "async-worker", "feedback-rpyc")


def _wait_until(predicate, timeout=8.0, message="condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception as exc:  # noqa: BLE001 - 只用于轮询诊断
            last = exc
        time.sleep(0.01)
    pytest.fail(f"等待超时: {message}; last={last!r}")


def _thread_names():
    return {t.name for t in threading.enumerate()}


def _wait_history_threads_exit(timeout=6.0, baseline=None):
    """等待历史线程退出；``baseline`` 为本测试开始前已存在的线程名（隔离其他用例泄漏）。"""
    baseline = set(baseline or ()) & set(HISTORY_THREADS)
    _wait_until(
        lambda: not ((_thread_names() & set(HISTORY_THREADS)) - baseline),
        timeout=timeout,
        message=f"历史线程退出; 仍存活={sorted((_thread_names() & set(HISTORY_THREADS)) - baseline)}",
    )


def _new_history_threads(baseline):
    return sorted((_thread_names() & set(HISTORY_THREADS)) - set(baseline))


@contextmanager
def running_history_app(tmp_path, monkeypatch, *, interval=2.0, flush=0.2,
                        mock=False, enabled=True, directory=None,
                        config_error=None, extra_config=None, clock=None):
    """真实 ScopeApplication + 显式临时历史配置；ART/sender 一律断言失败。

    注入受控时钟（``env.clock``）：记录器的区间边界与刷盘只由测试 ``advance()`` 推进，
    起始墙钟对齐到 ``interval`` 边界，场景默认整段落在同一区间内，不再按真实 UTC
    相位等待；记录线程仍按真实 5 ms 轮询消费队列。
    """
    from scope.application import ScopeApplication
    from scope.history.config import HistoryConfig
    from scope.io.feedback_worker import FeedbackWorker

    art = Mock(side_effect=AssertionError("历史验收不得构造真实 ART"))
    simulator = Mock(side_effect=AssertionError("非 mock 历史验收不得构造模拟器"))
    sender = Mock(side_effect=AssertionError("历史验收不得创建真实输出 sender"))
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art)
    monkeypatch.setattr("scope.hardware.device_manager.SimulatorDevice", simulator)
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)

    history_directory = Path(directory) if directory is not None else tmp_path / "history"
    if config_error is not None:
        history_config = config_error
    elif isinstance(extra_config, dict) or extra_config is None:
        fields = {
            "enabled": enabled, "directory": str(history_directory),
            "interval_seconds": interval, "flush_interval_seconds": flush,
        }
        fields.update(extra_config or {})
        history_config = HistoryConfig(**fields)
    else:
        history_config = extra_config  # 直接传入映射/对象（配置边界用例）
    baseline_threads = set(_thread_names())
    if isinstance(clock, FakeClock):
        controlled = clock
    else:
        controlled = FakeClock(
            math.floor(time.time() / interval) * interval if clock is None else clock,
        )
    app = ScopeApplication(
        mock=mock, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
        history_config=history_config,
        history_clock=controlled.mono, history_wall_clock=controlled.wall,
        history_poll_interval_s=0.005,
    )
    app.start()
    try:
        yield SimpleNamespace(app=app, directory=history_directory, art=art,
                              sender=sender, simulator=simulator, clock=controlled,
                              baseline_threads=baseline_threads)
    finally:
        app.stop()
        assert app.running is False
        _wait_history_threads_exit(baseline=baseline_threads)


def history_status(app):
    """读取公开 authoritative_state.history_status（JSON 安全字典）。"""
    state = app.authoritative_state()
    status = state.get("history_status")
    assert isinstance(status, dict), (
        f"authoritative_state 未暴露 history_status; keys={sorted(state)}")
    return status


def _wait_recorder_ready(app, timeout=6.0):
    def ready():
        status = history_status(app)
        return status.get("enabled") is True and status.get("running") is True
    _wait_until(ready, timeout=timeout, message="history 记录器进入 running")
    return history_status(app)


def _wait_commit(app, *, predicate=None, timeout=6.0, message="历史批次提交"):
    def committed():
        status = history_status(app)
        if not status.get("last_commit_utc"):
            return False
        return predicate(status) if predicate is not None else True
    _wait_until(committed, timeout=timeout, message=message)
    return history_status(app)


def set_specs(app, specs):
    """经共享 MeasurementControl 提交完整规格快照并等待 applied 回执。"""
    change = app.measurement_control.submit(list(specs), source="qa-e2e")
    result = change.completion.result(timeout=8)
    assert result.ok and result.outcome == "applied", result
    assert result.status is not None
    return result.status


def publish_device(app, *, state="healthy", generation=1, source="art", message="",
                   incident_id="", requires_attention=False, recovery_attempt=0):
    from scope.runtime.device_status import DeviceStatus

    app.event_bus.publish("device.status", DeviceStatus(
        generation=generation, source=source, state=state, message=message,
        config_revision=1, incident_id=incident_id,
        requires_attention=requires_attention, recovery_attempt=recovery_attempt,
    ))


def publish_fitted(app, *, seq, values=None, invalid=None, acquired_at=None,
                   revision=1, source="art", generation=1, plateau_quality=None):
    from scope.runtime.fitted_snapshot import FittedSnapshot

    when = time.perf_counter() if acquired_at is None else acquired_at
    snapshot = FittedSnapshot(
        sequence_num=seq, event_measurements=dict(values or {}),
        invalid_reasons=dict(invalid or {}), timestamp=when, pipeline_latency_ms=0.0,
        source=source, device_generation=generation, acquired_at=when,
        measurement_revision=revision, plateau_quality=dict(plateau_quality or {}),
    )
    app.event_bus.publish("frame.fitted", snapshot)
    return snapshot


def _settle(seconds=0.06):
    """给记录线程消费刚发布的 measurement.status/device.status 的短暂窗口。"""
    time.sleep(seconds)


def _add_worker(app, worker_id, measurement_key, *, preset=2.0):
    raw_config = {
        "worker_id": worker_id, "measurement_key": measurement_key,
        "pid_config": {
            "preset_value": preset, "kp": 0.03, "ki": 0.0, "kd": 0.0,
            "i_limit": 0.1, "output_limit": 0.1, "window_size": 10,
            "deadband": 0.01, "max_error_ratio": 0.3, "trend_window": 5,
        },
        "target": None,
    }
    command = app.feedback_control.submit("add", worker_id, raw_config=raw_config)
    result = command.completion.result(timeout=8)
    assert result.get("ok") is True, result
    return result


def _feedback_command(app, action, worker_id, **kwargs):
    command = app.feedback_control.submit(action, worker_id, **kwargs)
    result = command.completion.result(timeout=8)
    assert result.get("ok") is True, result
    return result


def test_numeric_reference_real_recorder(tmp_path, monkeypatch):
    """真实 app→EventBus→recorder→writer→SQLite→viewer：独立算例核对均值/总体标准差/极值时间/计数/质量。"""
    interval = 0.8
    from scope.runtime.measurement_spec import MeasurementSpec

    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=0.15) as env:
        app = env.app
        _wait_recorder_ready(app)
        publish_device(app, state="healthy", generation=1)
        specs = [
            MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="信号"),
            MeasurementSpec(tag="den", channel=1, feature="Mean", semantic="分母"),
            MeasurementSpec(tag="ratio_ab", feature="Ratio", numerator_tag="sig",
                            denominator_tag="den", semantic="比值"),
        ]
        status = set_specs(app, specs)
        assert status.revision == 1 and dict(status.tag_versions) == {
            "sig": 1, "den": 1, "ratio_ab": 1}
        _settle()

        env.clock.advance(0.2)  # 相位 0.2s：给负偏移样本留出区间内余量
        base_perf = env.clock.mono()
        base_wall = env.clock.wall()
        boundary = math.floor(base_wall / interval) * interval
        assert base_wall - boundary < 0.4, "相位窗口不应逼近区间末尾"
        offsets = [-0.04, -0.03, -0.02, -0.01]
        # 样本：(frame, sig, den, ratio)，frame 3 的 sig 无效 → ratio 也无效。
        frames = [
            (1, 1.0, 2.0, 1.0 / 2.0),
            (2, 2.0, 2.2, 2.0 / 2.2),
            (3, None, 2.4, None),          # sig 缺失/invalid_reason；ratio 分母有效但分子缺失
            (4, 4.0, 2.6, 4.0 / 2.6),
        ]
        from scope.runtime.fitted_snapshot import PlateauQuality

        for index, (seq, sig_v, den_v, ratio_v) in enumerate(frames):
            acquired = base_perf + offsets[index]
            if sig_v is None:
                publish_fitted(
                    app, seq=seq, values={"den": den_v},
                    invalid={"sig": "测量值不是有限数",
                             "ratio_ab": "分子测量 'sig' 本帧无有效值"},
                    acquired_at=acquired, revision=1,
                )
            else:
                quality = {}
                if seq == 2:
                    quality["sig"] = PlateauQuality(
                        mean=sig_v, vpp=0.2, limit=0.1, sample_count=8,
                        start_ms=0.0, end_ms=1.0, exceeded=True)
                publish_fitted(
                    app, seq=seq,
                    values={"sig": sig_v, "den": den_v, "ratio_ab": ratio_v},
                    acquired_at=acquired, revision=1, plateau_quality=quality,
                )
        publish_wall = env.clock.wall()

        # 独立参考
        sig_values = [1.0, 2.0, 4.0]
        den_values = [2.0, 2.2, 2.4, 2.6]
        ratio_values = [1.0 / 2.0, 2.0 / 2.2, 4.0 / 2.6]
        expected = {
            "sig": ref_mean_std(sig_values),
            "den": ref_mean_std(den_values),
            "ratio_ab": ref_mean_std(ratio_values),
        }
        expected_min_at = {
            "sig": base_wall + offsets[0],
            "den": base_wall + offsets[0],
            "ratio_ab": base_wall + offsets[0],
        }
        # 极值出现时间：按采集单调时间映射 UTC；与观测墙钟锚点误差应在毫秒级。
        expected_max_at = {
            "sig": base_wall + offsets[3],
            "den": base_wall + offsets[3],
            "ratio_ab": base_wall + offsets[3],
        }

        # 非阻塞实时：发布调用总耗时应远小于一个区间/写盘等待
        assert publish_wall - base_wall < 0.6, "帧发布被记录器阻塞"
        env.clock.advance(interval)  # 越过区间结束边界，触发已结束区间提交
        # 等真实写线程提交已结束的区间（提交时刻晚于区间结束边界，而非仅定义/设备首批）。
        _wait_commit(
            app, timeout=6.0, message="首区间批次提交",
            predicate=lambda st: iso_to_epoch(st["last_commit_utc"]) >= boundary + interval - 0.01,
        )
        _wait_until(lambda: history_status(app)["pending_records"] == 0, timeout=4.0,
                    message="已提交批次清空待写记录")
        # 记录器状态字段齐全、无失败
        status = history_status(app)
        for field in ("enabled", "reason", "running", "directory", "interval_seconds",
                      "flush_interval_seconds", "last_commit_utc", "last_attempt_utc",
                      "last_error", "consecutive_failures", "pending_records",
                      "pending_since_utc", "unsaved_from_utc", "unsaved_to_utc",
                      "lost_records", "lost_from_utc", "lost_to_utc",
                      "records_written", "batches_written"):
            assert field in status, f"history_status 缺少字段 {field}: {sorted(status)}"
        assert status["enabled"] is True and status["running"] is True
        assert status["last_error"] == "" and status["consecutive_failures"] == 0
        assert status["lost_records"] == 0
        assert status["last_commit_utc"].endswith("Z")
        assert status["records_written"] >= 3 and status["batches_written"] >= 1
        assert status["pending_records"] == 0

    # app 已停止：真实查看器读取已提交数据
    client = open_viewer(env.directory, tmp_path / "dist")
    from_iso, to_iso_text = to_iso(boundary), to_iso(boundary + interval)
    body = get_json(client, "/api/history/series",
                    **{"from": from_iso, "to": to_iso_text, "tags": "sig,den,ratio_ab"})
    series = {item["tag"]: item for item in body["items"]}
    assert set(series) == {"sig", "den", "ratio_ab"}
    for tag, item in series.items():
        points = item["points"]
        assert len(points) == 1, f"{tag} 应恰有一个原始统计点, 实际 {len(points)}: {points}"
        point = points[0]
        mean, std = expected[tag]
        assert point["merged_count"] == 1
        assert math.isclose(point["mean"], mean, rel_tol=1e-12, abs_tol=1e-12), (
            tag, point["mean"], mean)
        assert math.isclose(point["std"], std, rel_tol=1e-12, abs_tol=1e-12), (
            tag, point["std"], std)
        assert point["valid_count"] == len(
            {"sig": sig_values, "den": den_values, "ratio_ab": ratio_values}[tag])
        assert abs(iso_to_epoch(point["min_at_utc"]) - expected_min_at[tag]) < 0.04, (
            tag, point["min_at_utc"], expected_min_at[tag])
        assert abs(iso_to_epoch(point["max_at_utc"]) - expected_max_at[tag]) < 0.04, (
            tag, point["max_at_utc"], expected_max_at[tag])
        # 首段自首个样本（分段生效）起，区间结束对齐下一 UTC 边界。
        assert abs(iso_to_epoch(point["start_utc"]) - (base_wall + offsets[0])) < 0.04, (
            tag, point["start_utc"], base_wall + offsets[0])
        assert abs(iso_to_epoch(point["end_utc"]) - (boundary + interval)) < 1e-6
        assert point["session_id"]
    sig_point = series["sig"]["points"][0]
    assert sig_point["valid_count"] == 3 and sig_point["invalid_count"] == 1
    assert sig_point["quality"]["plateau_exceeded"] == 1
    assert sig_point["quality"]["invalid_reasons"].get("测量值不是有限数") == 1
    ratio_point = series["ratio_ab"]["points"][0]
    assert ratio_point["valid_count"] == 3 and ratio_point["invalid_count"] == 1
    assert ratio_point["quality"]["invalid_reasons"].get(
        "分子测量 'sig' 本帧无有效值") == 1
    den_point = series["den"]["points"][0]
    assert den_point["valid_count"] == 4 and den_point["invalid_count"] == 0
    assert den_point["min"] == 2.0 and den_point["max"] == 2.6
    assert sig_point["min"] == 1.0 and sig_point["max"] == 4.0
    assert ratio_point["min"] == 1.0 / 2.0 and ratio_point["max"] == 4.0 / 2.6

    # 定义快照按 (session, tag, version) 可关联，name/unit/feature 正确
    for tag, item in series.items():
        defs = item["definitions"]
        assert len(defs) == 1, (tag, defs)
        definition = defs[0]
        assert definition["tag"] == tag and definition["version"] == 1
        assert (definition["session_id"], definition["version"]) == (
            item["points"][0]["session_id"], item["points"][0]["tag_version"])
        assert definition["name"] in {"信号", "分母", "比值"}
        assert definition["unit"] == ("" if tag == "ratio_ab" else "V")
    assert series["ratio_ab"]["definitions"][0]["feature"] == "Ratio"
    assert series["ratio_ab"]["definitions"][0]["numerator_tag"] == "sig"
    assert series["ratio_ab"]["definitions"][0]["denominator_tag"] == "den"

    # summary 使用同一原始行：单区间与参考完全一致
    summary = get_json(client, "/api/history/summary",
                       **{"from": from_iso, "to": to_iso_text, "tags": "sig,den,ratio_ab"})
    by_tag = {item["tag"]: item for item in summary["items"]}
    assert by_tag["sig"]["valid_count"] == 3 and by_tag["sig"]["invalid_count"] == 1
    assert by_tag["den"]["valid_count"] == 4 and by_tag["den"]["invalid_count"] == 0
    assert math.isclose(by_tag["sig"]["std"], expected["sig"][1], rel_tol=1e-12)
    assert by_tag["ratio_ab"]["point_count"] == 1 and by_tag["ratio_ab"]["incomplete_count"] == 0
    # 本用例启动的历史线程已清理（相对用例开始前的基线；不把其他用例的残留算到本用例）
    assert not _new_history_threads(env.baseline_threads), _thread_names()


def test_nonfinite_samples_never_written(tmp_path, monkeypatch):
    """非有限样本按无效计数处理，绝不写 NaN/Infinity；极值只来自有效样本。"""
    from scope.runtime.measurement_spec import MeasurementSpec

    interval = 0.8
    with running_history_app(tmp_path, monkeypatch, interval=interval, flush=0.15) as env:
        app = env.app
        _wait_recorder_ready(app)
        publish_device(app, state="healthy", generation=1)
        set_specs(app, [MeasurementSpec(tag="nf", channel=0, feature="Mean")])
        _settle()
        env.clock.advance(0.2)  # 相位 0.2s：给负偏移样本留出区间内余量
        base_perf = env.clock.mono()
        base_wall = env.clock.wall()
        boundary = math.floor(base_wall / interval) * interval
        publish_fitted(app, seq=1, values={"nf": 1.0}, acquired_at=base_perf - 0.03, revision=1)
        publish_fitted(app, seq=2, values={"nf": float("nan")}, acquired_at=base_perf - 0.02,
                       revision=1)
        publish_fitted(app, seq=3, values={"nf": float("inf")}, acquired_at=base_perf - 0.01,
                       revision=1)
        publish_fitted(app, seq=4, values={"nf": 3.0}, acquired_at=base_perf, revision=1)
        env.clock.advance(interval)  # 越过区间结束边界，触发已结束区间提交
        _wait_commit(
            app, timeout=6.0, message="含非有限样本的批次提交",
            predicate=lambda st: iso_to_epoch(st["last_commit_utc"]) >= boundary + interval - 0.01,
        )

    client = open_viewer(env.directory, tmp_path / "dist")
    from_iso, to_iso_text = to_iso(boundary), to_iso(boundary + interval)
    body = get_json(client, "/api/history/series",
                    **{"from": from_iso, "to": to_iso_text, "tags": "nf"})
    points = body["items"][0]["points"]
    assert len(points) == 1
    point = points[0]
    assert point["valid_count"] == 2 and point["invalid_count"] == 2
    assert point["mean"] == 2.0 and point["std"] == 1.0
    assert point["min"] == 1.0 and point["max"] == 3.0
    assert sum(point["quality"]["invalid_reasons"].values()) == 2
    # CSV 中不能出现 nan/inf 文本
    response = client.get("/api/history/export.csv",
                          params={"from": from_iso, "to": to_iso_text, "tags": "nf"})
    assert response.status_code == 200
    text = response.content.decode("utf-8")
    lowered = text.lower()
    assert "nan" not in lowered and "inf" not in lowered, text
    # 原始 SQLite 行同样不含非有限数
    boundary_dt = datetime.fromtimestamp(boundary, timezone.utc)
    conn = sqlite3.connect(str(month_db_path(env.directory, boundary_dt.year, boundary_dt.month)))
    try:
        row = conn.execute(
            "SELECT mean, std, min_value, max_value, min_at_utc, max_at_utc,"
            " valid_count, invalid_count FROM stats WHERE tag='nf'").fetchone()
    finally:
        conn.close()
    assert row is not None
    for numeric in row[:6]:
        assert numeric is not None and math.isfinite(numeric), row
    assert row[6] == 2 and row[7] == 2


def test_viewer_reads_committed_data_while_recorder_is_still_running(tmp_path):
    """记录器仍在运行时查看器可读已提交数据；后续提交刷新后可见，记录线程不停止。

    与“停止后读取”的场景互补：验证只读查询不依赖记录器退出、不强制 flush，
    新的已提交区间在下一次查询出现；历史库由活跃记录器写入（WAL 模式）。
    """
    from scope.runtime import MeasurementSpec

    start_wall = utc_epoch(2026, 11, 30, 12, 0, 10)
    interval, flush = 5.0, 1.0
    t = lambda s: start_wall + s  # noqa: E731
    spec = MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="在线读取")
    with running_recorder(tmp_path, start_wall=start_wall, interval=interval,
                          flush=flush) as env:
        _env_status(env, 1, [spec])
        time.sleep(0.04)
        _env_device(env, state="healthy", generation=1)
        time.sleep(0.04)
        _env_advance_to(env, t(1))
        _env_frame(env, seq=1, values={"sig": 5.0}, revision=1)
        time.sleep(0.04)
        _env_advance_to(env, t(2))
        _env_frame(env, seq=2, values={"sig": 7.0}, revision=1)
        time.sleep(0.04)
        _env_advance_to(env, t(6))
        env.clock.advance(0.01)

        client = open_viewer(env.directory, tmp_path / "viewer-dist")
        first_window = {"from": to_iso(t(0)), "to": to_iso(t(6)), "tags": "sig"}
        _wait_until(
            lambda: sum(p["valid_count"] for p in get_json(
                client, "/api/history/series", **first_window)["items"][0]["points"]) == 2,
            timeout=6.0, message="记录器运行中首个批次可由查看器读取",
        )
        assert env.recorder.running is True
        first = get_json(client, "/api/history/series", **first_window)["items"][0]["points"]
        assert len(first) == 1 and first[0]["mean"] == 6.0 and first[0]["std"] == 1.0

        # 不停止记录器、不请求强制 flush：继续写入并提交第二个区间，刷新后可读。
        _env_advance_to(env, t(7))
        _env_frame(env, seq=3, values={"sig": 11.0}, revision=1)
        time.sleep(0.04)
        _env_advance_to(env, t(12))
        env.clock.advance(0.01)
        second_window = {"from": to_iso(t(0)), "to": to_iso(t(11)), "tags": "sig"}
        _wait_until(
            lambda: sum(p["valid_count"] for p in get_json(
                client, "/api/history/series", **second_window)["items"][0]["points"]) == 3,
            timeout=6.0, message="记录器运行中新提交区间可由查看器刷新读取",
        )
        second = get_json(client, "/api/history/series", **second_window)["items"][0]["points"]
        assert len(second) == 2
        assert sum(p["valid_count"] for p in second) == 3
        assert env.recorder.running is True and "history-recorder" in _thread_names()


def test_reader_open_does_not_block_live_writer_and_no_data_is_lost(tmp_path):
    """真实写盘线程先提交后保持只读打开，第二批提交成功且下一次查询不丢数据。"""
    from scope.runtime import MeasurementSpec
    from scope.history.query import HistoryReader

    start_wall = utc_epoch(2026, 11, 30, 12, 0, 10)
    interval, flush = 5.0, 1.0
    t = lambda s: start_wall + s  # noqa: E731
    spec = MeasurementSpec(tag="sig", channel=0, feature="Mean", semantic="写入优先")
    with running_recorder(tmp_path, start_wall=start_wall, interval=interval,
                          flush=flush) as env:
        _env_status(env, 1, [spec])
        time.sleep(0.04)
        _env_device(env, state="healthy", generation=1)
        time.sleep(0.04)
        _env_advance_to(env, t(1))
        _env_frame(env, seq=1, values={"sig": 5.0}, revision=1)
        time.sleep(0.04)
        _env_advance_to(env, t(6))
        env.clock.advance(0.01)

        def committed_points():
            items = HistoryReader(env.directory).items(t(0), t(15))["items"]
            return items[0]["point_count"] if items else 0

        _wait_until(
            lambda: committed_points() >= 1
            and env.recorder.status()["pending_records"] == 0,
            timeout=6.0, message="首批真实写盘提交完成",
        )
        baseline = env.recorder.status()
        reader = HistoryReader(env.directory)
        with reader._open_all() as months:
            assert months
            # 读端保持打开（干净 WAL 无边车路径）期间写线程继续提交第二批。
            _env_advance_to(env, t(7))
            _env_frame(env, seq=2, values={"sig": 9.0}, revision=1)
            time.sleep(0.04)
            _env_advance_to(env, t(12))
            env.clock.advance(0.01)
            _wait_until(
                lambda: env.recorder.status()["batches_written"]
                > baseline["batches_written"]
                and env.recorder.status()["pending_records"] == 0,
                timeout=6.0, message="读端打开期间写线程仍提交第二批",
            )
            status = env.recorder.status()
            assert status["last_error"] == ""
            assert status["unsaved_from_utc"] is None
            assert status["lost_records"] == 0

        body = HistoryReader(env.directory).series(
            t(0), t(15), ["sig"], 50,
        )
        points = body["items"][0]["points"]
        valid_points = [point for point in points if point["valid_count"] > 0]
        assert len(valid_points) == 2
        assert sum(point["valid_count"] for point in valid_points) == 2
        assert status["running"] is True
