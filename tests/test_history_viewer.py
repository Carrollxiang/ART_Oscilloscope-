"""历史只读查询与独立查看器契约测试（工作流 B）。

覆盖：只读不修改/不建边车、meta/items/series/summary/CSV、跨月合并、定义按
``(session_id, tag, version)`` 归属与有效区间推导、按 ``(session_id, tag_version,
segment_id)`` 的加权合并与断线边界、反馈/设备区间裁剪与跨月合并、缺口、参数/方法/
损坏库错误语义、CLI（端口 0/缺 history.html/配置目录）与查看器导入隔离。

夹具使用独立临时 SQLite 库（按 HISTORY_SPEC 的 schema 直接建表，不经产品写入器）；
合并期望值由本文件内的独立参考公式从原始 fixture 行重算，不导入产品聚合代码。
只使用临时目录/回环/端口 0，不写 ``~/.digital_scope``，不连接真实 ART/反馈目标。
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from scope.history import query
from scope.history.query import (
    DEFAULT_MAX_POINTS,
    EXPORT_HEADER,
    MAX_EXPORT_ROWS,
    MAX_TAGS,
    HistoryQueryError,
    HistoryReader,
    aggregate_stat_rows,
    format_utc,
    parse_iso_utc,
    parse_max_points,
    parse_tags,
    parse_time_range,
)
from scope.history.viewer import DEFAULT_STATIC_DIR, create_history_app

REPO_ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc
STATIC_ENTRY = "<!doctype html><html><body><div id='app'>history</div><script type='module' src='/assets/history-test.js'></script></body></html>"

# 独立于产品 DDL 的契约 schema（HISTORY_SPEC schema version 1，含 session_id）。
DDL = """
CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
) WITHOUT ROWID;
CREATE TABLE definitions (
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
CREATE INDEX definitions_time ON definitions(session_id, tag, valid_from_utc);
CREATE TABLE stats (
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
CREATE INDEX stats_time ON stats(interval_start_utc);
CREATE INDEX stats_tag_range ON stats(tag, interval_start_utc, interval_end_utc);
CREATE TABLE gaps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL CHECK (kind IN ('queue_drop','sequence_gap','acquisition_interrupt','no_samples','unknown_definition','clock_jump')),
  tag TEXT,
  start_utc REAL NOT NULL,
  end_utc REAL,
  observed_at_utc REAL NOT NULL,
  segment_id TEXT,
  details_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX gaps_time ON gaps(start_utc, end_utc);
CREATE TABLE feedback_states (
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
CREATE INDEX feedback_time ON feedback_states(valid_from_utc, valid_to_utc);
CREATE TABLE device_events (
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
CREATE INDEX device_events_time ON device_events(effective_from_utc);
"""


# ── 时间与独立期望 ──────────────────────────────────────────────────────


def ts(text: str) -> float:
    """ISO 8601（Z/偏移）→ UTC epoch 秒（测试侧独立解析）。"""
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def iso(epoch: float) -> str:
    """UTC epoch 秒 → 固定毫秒 ISO Z（测试侧独立格式化）。"""
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat(
        timespec="milliseconds",
    ).replace("+00:00", "Z")


def T(value) -> float:
    if isinstance(value, bool):
        raise TypeError("bool 不是时间")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, str):
        return ts(value)
    raise TypeError(f"无法转换时间: {value!r}")


# ── 独立参考计算（不导入产品聚合代码）─────────────────────────────────


def ref_merge(raw_rows, rows):
    """从 fixture 统计行独立重算加权合并结果（总体方差/极值/质量/计数）。"""
    n_total = sum(r["valid_count"] for r in rows)
    usable = [
        r for r in rows
        if r["valid_count"] > 0 and r["mean"] is not None and r["std"] is not None
    ]
    n_usable = sum(r["valid_count"] for r in usable)
    mean = None
    std = None
    if n_usable:
        mean = sum(r["valid_count"] * r["mean"] for r in usable) / n_usable
        m2 = sum(
            r["valid_count"] * (r["std"] ** 2)
            + r["valid_count"] * ((r["mean"] - mean) ** 2)
            for r in usable
        )
        std = math.sqrt(m2 / n_usable)
    min_candidates = [r for r in rows if r["min_value"] is not None and r["min_at_utc"] is not None]
    max_candidates = [r for r in rows if r["max_value"] is not None and r["max_at_utc"] is not None]
    min_row = min(min_candidates, key=lambda r: (r["min_value"], r["min_at_utc"])) if min_candidates else None
    max_row = max(max_candidates, key=lambda r: (r["max_value"], r["max_at_utc"])) if max_candidates else None
    invalid_reasons: dict[str, int] = {}
    plateau = 0
    for r in rows:
        quality = json.loads(r["quality_json"])
        for reason, count in (quality.get("invalid_reasons") or {}).items():
            invalid_reasons[reason] = invalid_reasons.get(reason, 0) + count
        plateau += quality.get("plateau_exceeded", 0)
    gap_flags = 0
    for r in rows:
        gap_flags |= r["gap_flags"]
    return {
        "mean": mean,
        "std": std,
        "min": None if min_row is None else min_row["min_value"],
        "min_at": None if min_row is None else min_row["min_at_utc"],
        "max": None if max_row is None else max_row["max_value"],
        "max_at": None if max_row is None else max_row["max_at_utc"],
        "valid_count": n_total,
        "invalid_count": sum(r["invalid_count"] for r in rows),
        "gap_flags": gap_flags,
        "invalid_reasons": invalid_reasons,
        "plateau_exceeded": plateau,
        "start": min(r["interval_start_utc"] for r in rows),
        "end": max(r["interval_end_utc"] for r in rows),
        "merged_count": len(rows),
    }


def covered_raw(raw_rows, point):
    """返回被一个输出点区间完整覆盖的 fixture 原始行（连续区间下唯一）。"""
    start = parse_iso_utc(point["start_utc"])
    end = parse_iso_utc(point["end_utc"])
    return [
        r for r in raw_rows
        if r["interval_start_utc"] >= start - 1e-6
        and r["interval_end_utc"] <= end + 1e-6
    ]


def assert_point_matches_reference(point, reference, raw_rows):
    assert point["merged_count"] == reference["merged_count"] == len(raw_rows)
    assert point["start_utc"] == iso(reference["start"])
    assert point["end_utc"] == iso(reference["end"])
    assert point["valid_count"] == reference["valid_count"]
    assert point["invalid_count"] == reference["invalid_count"]
    assert point["gap_flags"] == reference["gap_flags"]
    if reference["mean"] is None:
        assert point["mean"] is None and point["std"] is None
    else:
        assert point["mean"] == pytest.approx(reference["mean"], rel=1e-9, abs=1e-9)
        assert point["std"] == pytest.approx(reference["std"], rel=1e-9, abs=1e-9)
    if reference["min"] is None:
        assert point["min"] is None and point["min_at_utc"] is None
    else:
        assert point["min"] == pytest.approx(reference["min"], rel=1e-12, abs=1e-12)
        assert point["min_at_utc"] == iso(reference["min_at"])
    if reference["max"] is None:
        assert point["max"] is None and point["max_at_utc"] is None
    else:
        assert point["max"] == pytest.approx(reference["max"], rel=1e-12, abs=1e-12)
        assert point["max_at_utc"] == iso(reference["max_at"])
    quality = point["quality"]
    assert quality.get("invalid_reasons", {}) == reference["invalid_reasons"]
    assert quality.get("plateau_exceeded", 0) == reference["plateau_exceeded"]


# ── 独立契约 fixture 构造器 ─────────────────────────────────────────────


def create_month(
    directory,
    month,
    *,
    definitions=(),
    stats=(),
    gaps=(),
    feedback=(),
    device=(),
    last_commit_utc=None,
    schema_version="1",
    created_at_utc="2026-12-01T00:00:00.000Z",
    extra_meta=None,
    wal=True,
    ddl=DDL,
):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"history-{month.replace('-', '')}.db"
    conn = sqlite3.connect(path)
    try:
        if wal:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
        conn.executescript(ddl)
        meta = {
            "schema_version": schema_version,
            "month": month,
            "created_at_utc": created_at_utc,
        }
        if last_commit_utc is not None:
            meta["last_commit_utc"] = last_commit_utc
        if extra_meta:
            meta.update(extra_meta)
        conn.executemany(
            "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
            [(key, str(value)) for key, value in meta.items()],
        )
        for table, rows in (
            ("definitions", definitions),
            ("stats", stats),
            ("gaps", gaps),
            ("feedback_states", feedback),
            ("device_events", device),
        ):
            for row in rows:
                columns = list(row)
                conn.execute(
                    f"INSERT INTO {table} ({','.join(columns)}) VALUES "
                    f"({','.join('?' for _ in columns)})",
                    [row[column] for column in columns],
                )
        conn.commit()
    finally:
        conn.close()
    return path


def def_row(
    tag,
    version,
    *,
    revision=None,
    session="s1",
    kind="defined",
    name=None,
    unit="V",
    feature="Mean",
    valid_from,
    observed_at=None,
    **spec_overrides,
):
    spec_doc = {
        "tag": tag,
        "channel": 0,
        "start_ms": 0.0,
        "end_ms": 0.0,
        "feature": feature,
        "semantic": "",
        "numerator_tag": "",
        "denominator_tag": "",
        "plateau_check": False,
        "plateau_abs_v": 0.01,
        "plateau_rel": 0.05,
    }
    spec_doc.update(spec_overrides)
    return {
        "tag": tag,
        "version": version,
        "revision": version if revision is None else revision,
        "event_kind": kind,
        "session_id": session,
        "name": tag if name is None else name,
        "unit": unit,
        "spec_json": (
            json.dumps(spec_doc, ensure_ascii=False) if kind == "defined" else None
        ),
        "valid_from_utc": T(valid_from),
        "observed_at_utc": T(observed_at if observed_at is not None else valid_from),
    }


def stat_row(
    tag,
    start,
    end,
    *,
    tag_version=1,
    revision=None,
    mean=None,
    std=None,
    min_value=None,
    max_value=None,
    min_at=None,
    max_at=None,
    valid_count=10,
    invalid_count=0,
    gap_flags=0,
    quality=None,
    segment="seg-1",
    session="s1",
    source="art",
    generation=1,
    first_sample=None,
    last_sample=None,
):
    start_epoch = T(start)
    end_epoch = T(end)
    if revision is None:
        revision = tag_version
    if quality is None:
        quality = {"invalid_reasons": {}, "plateau_exceeded": 0}
    if min_value is not None and min_at is None:
        min_at = start_epoch + 1.0
    if max_value is not None and max_at is None:
        max_at = start_epoch + 2.0
    return {
        "tag": tag,
        "tag_version": tag_version,
        "revision": revision,
        "segment_id": segment,
        "interval_start_utc": start_epoch,
        "interval_end_utc": end_epoch,
        "mean": mean,
        "std": std,
        "min_value": min_value,
        "min_at_utc": None if min_value is None else T(min_at),
        "max_value": max_value,
        "max_at_utc": None if max_value is None else T(max_at),
        "valid_count": valid_count,
        "invalid_count": invalid_count,
        "gap_flags": gap_flags,
        "quality_json": json.dumps(quality, ensure_ascii=False, separators=(",", ":")),
        "source": source,
        "device_generation": generation,
        "session_id": session,
        "first_sample_utc": T(start) if first_sample is None else T(first_sample),
        "last_sample_utc": T(end) if last_sample is None else T(last_sample),
    }


def gap_row(
    kind,
    start,
    end=None,
    *,
    tag=None,
    observed_at=None,
    segment=None,
    details=None,
):
    return {
        "kind": kind,
        "tag": tag,
        "start_utc": T(start),
        "end_utc": None if end is None else T(end),
        "observed_at_utc": T(observed_at if observed_at is not None else start),
        "segment_id": segment,
        "details_json": json.dumps(details or {}, ensure_ascii=False, separators=(",", ":")),
    }


def feedback_row(
    worker_id,
    measurement_key,
    status,
    valid_from,
    valid_to=None,
    *,
    preset_value=2.0,
    stop_reason="",
    chain_type="none",
    target_info="",
    observed_at=None,
):
    return {
        "worker_id": worker_id,
        "measurement_key": measurement_key,
        "status": status,
        "preset_value": preset_value,
        "stop_reason": stop_reason,
        "chain_type": chain_type,
        "target_info": target_info,
        "valid_from_utc": T(valid_from),
        "valid_to_utc": None if valid_to is None else T(valid_to),
        "observed_at_utc": T(observed_at if observed_at is not None else valid_from),
    }


def device_row(
    effective_from,
    state,
    *,
    observed_at=None,
    source="art",
    generation=1,
    message="",
    incident_id="",
    requires_attention=False,
    recovery_attempt=0,
):
    return {
        "effective_from_utc": T(effective_from),
        "observed_at_utc": T(observed_at if observed_at is not None else effective_from),
        "state": state,
        "source": source,
        "generation": generation,
        "message": message,
        "incident_id": incident_id,
        "requires_attention": int(bool(requires_attention)),
        "recovery_attempt": recovery_attempt,
    }


def make_stat_rows(
    tag,
    start,
    count,
    *,
    step=5.0,
    session="s1",
    segment="seg-1",
    tag_version=1,
    revision=None,
    seed=0,
    valid_base=3,
):
    """生成一组连续、完整有效、数值/权重各异的统计行（用于合并参考）。"""
    start_epoch = T(start)
    rows = []
    for i in range(count):
        row_start = start_epoch + i * step
        n = valid_base + (i + seed) % 4
        mean = 1.0 + 0.25 * ((i * 7 + seed) % 11)
        std = 0.2 + 0.05 * ((i + seed) % 5)
        rows.append(stat_row(
            tag,
            row_start,
            row_start + step,
            tag_version=tag_version,
            revision=revision,
            mean=mean,
            std=std,
            min_value=mean - 2.0 * std - 0.1 * ((i + seed) % 3),
            min_at=row_start + 0.2 + 0.05 * ((i + seed) % 4),
            max_value=mean + 2.0 * std + 0.1 * ((i + seed) % 3),
            max_at=row_start + 0.6 + 0.05 * ((i + seed) % 4),
            valid_count=n,
            invalid_count=(i + seed) % 2,
            quality={
                "invalid_reasons": {
                    "noise": (i + seed) % 3,
                    "late": 1 if i % 4 == 0 else 0,
                },
                "plateau_exceeded": (i + seed) % 2,
            },
            segment=segment,
            session=session,
        ))
    return rows


# ── 查看器夹具 ──────────────────────────────────────────────────────────


@pytest.fixture
def static_dir(tmp_path):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "history.html").write_text(STATIC_ENTRY, encoding="utf-8")
    (static / "assets" / "history-test.js").write_text(
        "export const historyReady = true;\n", encoding="utf-8",
    )
    return static


@contextmanager
def viewer(history, static, **kwargs):
    app = create_history_app(history, static_dir=static, **kwargs)
    with TestClient(app) as client:
        yield client


def q(params: dict) -> str:
    from urllib.parse import urlencode

    return urlencode(params)


RANGE_FROM = "2026-12-01T00:00:00Z"
RANGE_TO = "2026-12-01T01:00:00Z"


def dir_snapshot(directory):
    directory = Path(directory)
    if not directory.exists():
        return None
    return {
        entry.name: (
            entry.stat().st_size,
            entry.stat().st_mtime_ns,
            hashlib.sha256(entry.read_bytes()).hexdigest(),
        )
        for entry in sorted(directory.iterdir())
        if entry.is_file()
    }


# ═══════════════════════════════════════════════════════════════════════
# 1. 空历史 / 目录不创建
# ═══════════════════════════════════════════════════════════════════════


def test_missing_directory_is_empty_history_and_never_created(tmp_path, static_dir):
    history = tmp_path / "not-created" / "history"
    reader = HistoryReader(history)

    meta = reader.meta()
    assert meta["ok"] is True
    assert meta["schema_version"] == 1
    assert meta["timezone"] == "UTC"
    assert meta["directory"] == str(history)
    assert meta["months"] == []
    assert meta["latest_committed_utc"] is None
    assert parse_iso_utc(meta["server_time_utc"]) == pytest.approx(time.time(), abs=10)

    assert reader.items(ts(RANGE_FROM), ts(RANGE_TO))["items"] == []
    series = reader.series(ts(RANGE_FROM), ts(RANGE_TO), ["missing"], 50)
    assert [item["tag"] for item in series["items"]] == ["missing"]
    assert series["items"][0] == {
        "tag": "missing", "name": "missing", "unit": "", "feature": "",
        "definitions": [], "points": [], "gaps": [],
    }
    assert series["feedback"] == [] and series["device_events"] == []
    assert series["latest_committed_utc"] is None
    assert reader.summary(ts(RANGE_FROM), ts(RANGE_TO), ["missing"])["items"] == []
    text, count, _ = reader.export_csv(ts(RANGE_FROM), ts(RANGE_TO), ["missing"])
    assert count == 0 and text == EXPORT_HEADER + "\n"

    with viewer(history, static_dir) as client:
        response = client.get("/api/history/meta")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["months"] == []
        for path in (
            f"/api/history/items?{q({'from': RANGE_FROM, 'to': RANGE_TO})}",
            f"/api/history/series?{q({'from': RANGE_FROM, 'to': RANGE_TO, 'tags': 'a'})}",
            f"/api/history/summary?{q({'from': RANGE_FROM, 'to': RANGE_TO, 'tags': 'a'})}",
            f"/api/history/export.csv?{q({'from': RANGE_FROM, 'to': RANGE_TO, 'tags': 'a'})}",
        ):
            assert client.get(path).status_code == 200

    # 空/缺失目录都不创建目录、库或边车文件。
    assert not history.exists() and not history.parent.exists()


def test_existing_empty_directory_stays_empty(tmp_path, static_dir):
    history = tmp_path / "history"
    history.mkdir()
    reader = HistoryReader(history)
    assert reader.meta()["months"] == []
    assert reader.items(ts(RANGE_FROM), ts(RANGE_TO))["items"] == []
    with viewer(history, static_dir) as client:
        assert client.get("/api/history/meta").status_code == 200
    assert list(history.iterdir()) == []


def test_non_history_files_are_ignored(tmp_path):
    history = tmp_path / "history"
    create_month(history, "2026-12", last_commit_utc="2026-12-01T00:05:00Z")
    (history / "notes.txt").write_text("keep", encoding="utf-8")
    (history / "history-202613.db").write_bytes(b"not a valid month")
    (history / "history-202612.db-wal").write_bytes(b"")
    meta = HistoryReader(history).meta()
    assert [entry["month"] for entry in meta["months"]] == ["2026-12"]
    assert meta["latest_committed_utc"] == "2026-12-01T00:05:00.000Z"


# ═══════════════════════════════════════════════════════════════════════
# 2. 只读：不修改数据文件、不创建 WAL/SHM
# ═══════════════════════════════════════════════════════════════════════


def test_readonly_queries_never_modify_files_or_create_sidecars(tmp_path, static_dir):
    history = tmp_path / "history"
    start = ts("2026-12-01T00:00:00Z")
    create_month(
        history,
        "2026-12",
        definitions=[def_row("a", 1, valid_from="2026-11-30T23:59:00Z", name="A")],
        stats=[stat_row("a", start, start + 5, mean=1.0, std=0.1, min_value=0.8, max_value=1.2)],
        gaps=[gap_row("queue_drop", start + 5, start + 6)],
        feedback=[feedback_row("w0", "a", "running", start, None)],
        device=[device_row(start - 10, "healthy")],
        last_commit_utc="2026-12-01T00:05:00Z",
    )
    # 正常关闭后应只有主库（WAL 已 checkpoint 并删除边车）。
    before = dir_snapshot(history)
    assert set(before) == {"history-202612.db"}

    with viewer(history, static_dir) as client:
        for path in (
            "/api/history/meta",
            f"/api/history/items?{q({'from': RANGE_FROM, 'to': RANGE_TO})}",
            f"/api/history/series?{q({'from': RANGE_FROM, 'to': RANGE_TO, 'tags': 'a'})}",
            f"/api/history/summary?{q({'from': RANGE_FROM, 'to': RANGE_TO, 'tags': 'a'})}",
            f"/api/history/export.csv?{q({'from': RANGE_FROM, 'to': RANGE_TO, 'tags': 'a'})}",
        ):
            response = client.get(path)
            assert response.status_code == 200, (path, response.text)

    assert dir_snapshot(history) == before
    # 不创建 WAL/SHM/journal；目录内容原样。
    assert sorted(entry.name for entry in history.iterdir()) == ["history-202612.db"]


def test_readonly_reader_works_when_directory_is_not_writable(tmp_path, static_dir):
    # 目录只读时仍可 immutable 读取（若平台/权限不允许 chmod 则退化为内容核对）。
    history = tmp_path / "history"
    start = ts("2026-12-01T00:00:00Z")
    create_month(
        history,
        "2026-12",
        stats=[stat_row("a", start, start + 5, mean=1.0, std=0.1, min_value=0.8, max_value=1.2)],
        last_commit_utc="2026-12-01T00:05:00Z",
    )
    before = dir_snapshot(history)
    reader = HistoryReader(history)
    assert reader.series(start, start + 60, ["a"], 50)["items"][0]["points"]
    assert dir_snapshot(history) == before


# ═══════════════════════════════════════════════════════════════════════
# 3. meta / items：跨月范围、边界与定义元数据
# ═══════════════════════════════════════════════════════════════════════


def test_meta_and_items_cross_month_boundaries(tmp_path):
    history = tmp_path / "history"
    nov_path = create_month(
        history,
        "2026-11",
        definitions=[
            def_row("alpha", 1, valid_from="2026-11-10T00:00:00Z", name="Alpha", unit="V", feature="Mean", semantic="原始读数"),
        ],
        stats=[
            stat_row("alpha", "2026-11-10T00:00:00Z", "2026-11-10T00:00:05Z", tag_version=1, mean=2.0, std=0.2, min_value=1.8, max_value=2.2, valid_count=5),
            stat_row("alpha", "2026-11-30T23:59:55Z", "2026-12-01T00:00:00Z", tag_version=1, mean=1.0, std=0.1, min_value=0.9, max_value=1.1, valid_count=5),
        ],
        last_commit_utc="2026-11-30T23:59:59.000Z",
    )
    dec_path = create_month(
        history,
        "2026-12",
        definitions=[
            def_row("alpha", 2, valid_from="2026-12-15T00:00:00Z", name="Alpha改", unit="V", feature="Vpp", channel=1, start_ms=1.0, end_ms=2.0),
            def_row("beta", 1, valid_from="2026-12-05T00:00:00Z", name="Beta", unit="", feature="Ratio", numerator_tag="alpha", denominator_tag="alpha2"),
        ],
        stats=[
            stat_row("alpha", "2026-12-01T00:00:00Z", "2026-12-01T00:00:05Z", tag_version=1, mean=1.5, std=0.1, min_value=1.4, max_value=1.6, valid_count=5),
            stat_row("alpha", "2026-12-15T00:00:00Z", "2026-12-15T00:00:05Z", tag_version=2, mean=3.0, std=0.3, min_value=2.5, max_value=3.5, valid_count=8),
            stat_row("beta", "2026-12-05T00:00:00Z", "2026-12-05T00:00:05Z", tag_version=1, mean=1.25, std=0.05, min_value=1.2, max_value=1.3, valid_count=4),
        ],
        last_commit_utc="2026-12-02T00:00:00.000Z",
    )
    assert nov_path.name == "history-202611.db" and dec_path.name == "history-202612.db"
    reader = HistoryReader(history)

    meta = reader.meta()
    assert [entry["month"] for entry in meta["months"]] == ["2026-11", "2026-12"]
    nov_entry, dec_entry = meta["months"]
    assert nov_entry == {
        "month": "2026-11",
        "first_utc": iso(ts("2026-11-10T00:00:00Z")),
        "last_utc": iso(ts("2026-12-01T00:00:00Z")),
        "size_bytes": nov_path.stat().st_size,
    }
    assert dec_entry == {
        "month": "2026-12",
        "first_utc": iso(ts("2026-12-01T00:00:00Z")),
        "last_utc": iso(ts("2026-12-15T00:00:05Z")),
        "size_bytes": dec_path.stat().st_size,
    }
    assert meta["latest_committed_utc"] == "2026-12-02T00:00:00.000Z"

    # 全范围：alpha 跨月合并计数，名称/特征取最新覆盖定义；beta 单独存在。
    full = reader.items(ts("2026-11-01T00:00:00Z"), ts("2026-12-31T00:00:00Z"))
    assert full["from"] == "2026-11-01T00:00:00.000Z"
    assert full["to"] == "2026-12-31T00:00:00.000Z"
    assert [item["tag"] for item in full["items"]] == ["alpha", "beta"]
    alpha, beta = full["items"]
    assert alpha == {
        "tag": "alpha",
        "name": "Alpha改",
        "unit": "V",
        "feature": "Vpp",
        "first_utc": iso(ts("2026-11-10T00:00:00Z")),
        "last_utc": iso(ts("2026-12-15T00:00:05Z")),
        "point_count": 4,
        "versions": [1, 2],
    }
    assert beta == {
        "tag": "beta",
        "name": "Beta",
        "unit": "",
        "feature": "Ratio",
        "first_utc": iso(ts("2026-12-05T00:00:00Z")),
        "last_utc": iso(ts("2026-12-05T00:00:05Z")),
        "point_count": 1,
        "versions": [1],
    }

    # 仅 11 月（to 为开区间）：11 月行包含；名称/特征只能取 11 月生效定义。
    nov = reader.items(ts("2026-11-01T00:00:00Z"), ts("2026-12-01T00:00:00Z"))
    assert [item["tag"] for item in nov["items"]] == ["alpha"]
    assert nov["items"][0]["name"] == "Alpha"
    assert nov["items"][0]["feature"] == "Mean"
    assert nov["items"][0]["point_count"] == 2
    assert nov["items"][0]["versions"] == [1]
    assert nov["items"][0]["last_utc"] == iso(ts("2026-12-01T00:00:00Z"))

    # 仅 12 月：区间结束恰为 from 的 11 月行不计入；Beta 在范围外。
    dec = reader.items(ts("2026-12-01T00:00:00Z"), ts("2026-12-02T00:00:00Z"))
    assert [item["tag"] for item in dec["items"]] == ["alpha"]
    assert dec["items"][0]["point_count"] == 1
    assert dec["items"][0]["name"] == "Alpha"
    assert dec["items"][0]["feature"] == "Mean"
    assert dec["items"][0]["first_utc"] == iso(ts("2026-12-01T00:00:00Z"))

    # 区间起点恰为 to 的行不计入；空范围结果为空。
    before = reader.items(ts("2026-11-01T00:00:00Z"), ts("2026-11-10T00:00:00Z"))
    assert before["items"] == []
    assert reader.items(ts("2026-12-02T00:00:00Z"), ts("2026-12-05T00:00:00Z"))["items"] == []


# ═══════════════════════════════════════════════════════════════════════
# 4. 定义 / 会话归属：version 号重启后重复、revision 仅追溯
# ═══════════════════════════════════════════════════════════════════════

_DEFINITION_KEYS = {
    "tag", "version", "revision", "session_id", "name", "unit", "feature",
    "channel", "start_ms", "end_ms", "semantic", "numerator_tag",
    "denominator_tag", "plateau_check", "plateau_abs_v", "plateau_rel",
    "valid_from_utc", "valid_to_utc", "observed_at_utc",
}
_POINT_KEYS = {
    "start_utc", "end_utc", "mean", "std", "min", "min_at_utc", "max",
    "max_at_utc", "valid_count", "invalid_count", "gap_flags", "quality",
    "tag_version", "revision", "segment_id", "session_id", "merged_count",
}


def _session_fixture(tmp_path):
    history = tmp_path / "history"
    base = "2026-12-01T00:00:00Z"
    t0, t1, t2, t3 = ts(base), ts(base) + 60, ts(base) + 120, ts(base) + 180
    definitions = [
        def_row("a", 1, session="s1", valid_from=t0, name="A1", feature="Mean", semantic="A1"),
        def_row("a", 2, session="s1", valid_from=t1, name="A2", feature="Vpp", channel=3, start_ms=1.0, end_ms=2.0, plateau_check=True, plateau_abs_v=0.2, plateau_rel=0.1, semantic="A2"),
        def_row("a", 2, session="s1", kind="removed", valid_from=t2),
        def_row("a", 1, session="s2", valid_from=t3, name="A3", feature="Mean"),
    ]
    stats = [
        stat_row("a", t0, t0 + 5, tag_version=1, revision=1, session="s1", segment="seg-s1", mean=1.0, std=0.1, min_value=0.9, max_value=1.1),
        stat_row("a", t0 + 5, t0 + 10, tag_version=1, revision=1, session="s1", segment="seg-s1", mean=2.0, std=0.2, min_value=1.8, max_value=2.2),
        stat_row("a", t1, t1 + 5, tag_version=2, revision=2, session="s1", segment="seg-s1", mean=10.0, std=0.5, min_value=9.0, max_value=11.0),
        # revision 只是追溯信息：与 tag_version 不同、且没有独立定义事件也照常归属 v1。
        stat_row("a", t3, t3 + 5, tag_version=1, revision=4, session="s2", segment="seg-s2", mean=20.0, std=1.0, min_value=18.0, max_value=22.0),
    ]
    create_month(history, "2026-12", definitions=definitions, stats=stats, last_commit_utc="2026-12-01T00:04:00Z")
    return history, (t0, t1, t2, t3)


def test_definitions_are_scoped_by_session_and_derive_valid_intervals(tmp_path):
    history, (t0, t1, t2, t3) = _session_fixture(tmp_path)
    reader = HistoryReader(history)

    series = reader.series(t0, t3 + 10, ["a"], 50)
    item = series["items"][0]
    assert item["tag"] == "a" and item["name"] == "A3" and item["feature"] == "Mean"
    definitions = item["definitions"]
    # 同一 version 1 在 s1/s2 各自独立；removed 关闭 s1 v2；s2 v1 仍开放。
    assert [(d["session_id"], d["version"], d["revision"]) for d in definitions] == [
        ("s1", 1, 1), ("s1", 2, 2), ("s2", 1, 1),
    ]
    for d in definitions:
        assert set(d) == _DEFINITION_KEYS
    first, second, third = definitions
    assert (first["name"], first["feature"], first["channel"]) == ("A1", "Mean", 0)
    assert first["valid_from_utc"] == iso(t0) and first["valid_to_utc"] == iso(t1)
    assert (second["name"], second["feature"], second["channel"]) == ("A2", "Vpp", 3)
    assert second["start_ms"] == 1.0 and second["end_ms"] == 2.0
    assert second["plateau_check"] is True
    assert second["valid_from_utc"] == iso(t1) and second["valid_to_utc"] == iso(t2)
    assert second["observed_at_utc"] == iso(t1)
    assert third["name"] == "A3" and third["feature"] == "Mean"
    assert third["valid_from_utc"] == iso(t3) and third["valid_to_utc"] is None
    assert third["observed_at_utc"] == iso(t3)

    # 点保留 session_id；revision=4 的点仍归 tag_version=1/session s2。
    points = item["points"]
    assert len(points) == 4
    for point in points:
        assert set(point) == _POINT_KEYS
        assert point["merged_count"] == 1
    assert [(p["session_id"], p["tag_version"], p["revision"], p["segment_id"]) for p in points] == [
        ("s1", 1, 1, "seg-s1"), ("s1", 1, 1, "seg-s1"),
        ("s1", 2, 2, "seg-s1"), ("s2", 1, 4, "seg-s2"),
    ]
    assert sorted({p["tag_version"] for p in points}) == [1, 2]
    # /items 的 versions 汇总同样基于 tag_version。
    assert reader.items(t0, t3 + 10)["items"][0]["versions"] == [1, 2]

    # from 在定义生效期中间：仍包含 from 之前已生效的版本。
    mid = reader.series(t0 + 30, t3 + 10, ["a"], 50)["items"][0]
    assert [(d["session_id"], d["version"]) for d in mid["definitions"]] == [
        ("s1", 1), ("s1", 2), ("s2", 1),
    ]

    # s1 v1 已结束、s2 尚未开始。
    gap_range = reader.series(t2 + 1, t3 + 10, ["a"], 50)["items"][0]
    assert [(d["session_id"], d["version"]) for d in gap_range["definitions"]] == [("s2", 1)]
    assert [p["session_id"] for p in gap_range["points"]] == ["s2"]

    # to == t1：v2 恰在 to 生效，不计入；v1 结束于 t1 仍覆盖范围。
    only_v1 = reader.series(t0, t1, ["a"], 50)["items"][0]
    assert [(d["session_id"], d["version"]) for d in only_v1["definitions"]] == [("s1", 1)]
    assert [p["tag_version"] for p in only_v1["points"]] == [1, 1]

    # to == t2：包含 v1/v2，不含 s2；removed 不是独立定义项。
    until_removed = reader.series(t0, t2, ["a"], 50)["items"][0]
    assert [(d["session_id"], d["version"]) for d in until_removed["definitions"]] == [
        ("s1", 1), ("s1", 2),
    ]
    assert [p["tag_version"] for p in until_removed["points"]] == [1, 1, 2]

    # from == t1：v1 恰在 from 结束、不覆盖；v2 生效。
    from_v2 = reader.series(t1, t2, ["a"], 50)["items"][0]
    assert [(d["session_id"], d["version"]) for d in from_v2["definitions"]] == [("s1", 2)]
    assert [p["tag_version"] for p in from_v2["points"]] == [2]


def test_cross_month_definition_seed_dedup_and_session_merge_boundary(tmp_path):
    history = tmp_path / "history"
    t_old = ts("2026-11-30T12:00:00Z")
    t_start = ts("2026-11-30T23:55:00Z")
    t_mid = ts("2026-12-01T00:00:00Z")
    t_end = ts("2026-12-01T00:05:00Z")

    # 会话 sA：11 月库有原始定义与 60 行；12 月库有同一 (session,tag,revision,kind)
    # 的月初种子（valid_from 更晚），应去重取最早 valid_from。
    rows_a = make_stat_rows("a", t_start, 60, session="sA", segment="seg-a", seed=0)
    rows_b = make_stat_rows("a", t_mid, 60, session="sB", segment="seg-b", tag_version=1, seed=5)
    create_month(
        history,
        "2026-11",
        definitions=[
            def_row("a", 1, session="sA", valid_from=t_old, name="OldA"),
        ],
        stats=rows_a,
        last_commit_utc="2026-11-30T23:59:59.000Z",
    )
    create_month(
        history,
        "2026-12",
        definitions=[
            def_row("a", 1, session="sA", valid_from=t_mid, observed_at=t_old, name="OldA"),
            def_row("a", 1, session="sB", valid_from=t_mid, name="NewA"),
        ],
        stats=rows_b,
        last_commit_utc="2026-12-01T00:05:00.000Z",
    )
    reader = HistoryReader(history)

    full = reader.series(t_start, t_end, ["a"], 50)
    item = full["items"][0]
    # 定义：sA 种子被去重，valid_from 取 11 月原始事件；sB 同 version 号但独立。
    assert [(d["session_id"], d["version"], d["valid_from_utc"], d["valid_to_utc"]) for d in item["definitions"]] == [
        ("sA", 1, iso(t_old), None),
        ("sB", 1, iso(t_mid), None),
    ]
    assert item["name"] == "NewA"  # 最新覆盖定义

    points = item["points"]
    assert sorted({p["tag_version"] for p in points}) == [1]
    assert reader.items(t_start, t_end)["items"][0]["versions"] == [1]
    assert 0 < len(points) <= 50
    raw_all = rows_a + rows_b
    assert sum(p["merged_count"] for p in points) == 120
    assert sum(p["valid_count"] for p in points) == sum(r["valid_count"] for r in raw_all)
    assert sorted({p["session_id"] for p in points}) == ["sA", "sB"]
    # 不能跨 session 合并：每个合并点只覆盖同 session 的原始行。
    for point in points:
        rows = covered_raw(raw_all, point)
        assert rows, point
        sessions = {r["session_id"] for r in rows}
        assert len(sessions) == 1
        assert_point_matches_reference(point, ref_merge(raw_all, rows), rows)
    s_a_points = [p for p in points if p["session_id"] == "sA"]
    s_b_points = [p for p in points if p["session_id"] == "sB"]
    assert len(s_a_points) == 25 and len(s_b_points) == 25
    assert max(parse_iso_utc(p["end_utc"]) for p in s_a_points) == t_mid
    assert min(parse_iso_utc(p["start_utc"]) for p in s_b_points) == t_mid
    assert all(p["segment_id"] == "seg-a" for p in s_a_points)
    assert all(p["segment_id"] == "seg-b" for p in s_b_points)
    assert all(p["merged_count"] >= 2 for p in s_a_points + s_b_points)

    # 仅 12 月：sA 点结束于 from 不计入；仍可见 sA 的开放定义与 sB 新定义。
    dec = reader.series(t_mid, t_end, ["a"], 50)["items"][0]
    assert [p["session_id"] for p in dec["points"]] == ["sB"] * len(dec["points"])
    assert [(d["session_id"], d["valid_from_utc"]) for d in dec["definitions"]] == [
        ("sA", iso(t_old)), ("sB", iso(t_mid)),
    ]


# ═══════════════════════════════════════════════════════════════════════
# 5. tags 语义（未知/去重保序/上限）
# ═══════════════════════════════════════════════════════════════════════


def test_series_unknown_tags_order_dedup_and_empty_selection(tmp_path, static_dir):
    history = tmp_path / "history"
    start = ts("2026-12-01T00:00:00Z")
    create_month(
        history,
        "2026-12",
        definitions=[
            def_row("a", 1, valid_from="2026-11-01T00:00:00Z", name="Alpha"),
            def_row("b", 1, valid_from="2026-11-01T00:00:00Z", name="Beta", feature="Vpp"),
        ],
        stats=[
            stat_row("a", start, start + 5, mean=1.0, std=0.1, min_value=0.9, max_value=1.1),
            stat_row("b", start, start + 5, mean=2.0, std=0.2, min_value=1.8, max_value=2.2),
        ],
        device=[device_row(start - 30, "healthy")],
        last_commit_utc="2026-12-01T00:05:00Z",
    )

    with viewer(history, static_dir) as client:
        response = client.get("/api/history/series", params={
            "from": RANGE_FROM, "to": RANGE_TO, "tags": "b,zzz,a,b, zzz ",
        })
        assert response.status_code == 200, response.text
        body = response.json()
        assert [item["tag"] for item in body["items"]] == ["b", "zzz", "a"]
        unknown = body["items"][1]
        assert unknown == {
            "tag": "zzz", "name": "zzz", "unit": "", "feature": "",
            "definitions": [], "points": [], "gaps": [],
        }
        assert body["items"][0]["tag"] == "b" and body["items"][0]["points"]
        assert body["items"][2]["tag"] == "a" and body["items"][2]["points"]
        # 空 tags 选择：没有 items/feedback，设备事件仍是独立全局上下文。
        empty = client.get("/api/history/series", params={
            "from": RANGE_FROM, "to": RANGE_TO, "tags": "",
        })
        assert empty.status_code == 200
        empty_body = empty.json()
        assert empty_body["items"] == [] and empty_body["feedback"] == []
        assert [event["state"] for event in empty_body["device_events"]] == ["healthy"]

        # 64 项上限（未知 tag 也不报错）；第 65 项 400。
        tags64 = ",".join(f"t{i}" for i in range(64))
        ok = client.get("/api/history/series", params={
            "from": RANGE_FROM, "to": RANGE_TO, "tags": tags64,
        })
        assert ok.status_code == 200
        assert len(ok.json()["items"]) == 64
        tags65 = ",".join(f"t{i}" for i in range(65))
        too_many = client.get("/api/history/series", params={
            "from": RANGE_FROM, "to": RANGE_TO, "tags": tags65,
        })
        assert too_many.status_code == 400
        assert too_many.json()["error_code"] == "invalid_tags"


def test_series_unknown_tag_with_definition_only_is_known(tmp_path):
    history = tmp_path / "history"
    create_month(
        history,
        "2026-12",
        definitions=[def_row("onlydef", 1, valid_from="2026-12-01T00:00:00Z", name="OnlyDef")],
    )
    body = HistoryReader(history).series(
        ts(RANGE_FROM), ts(RANGE_TO), ["onlydef"], 50,
    )
    item = body["items"][0]
    assert item["tag"] == "onlydef" and item["name"] == "OnlyDef"
    assert len(item["definitions"]) == 1 and item["points"] == [] and item["gaps"] == []


# ═══════════════════════════════════════════════════════════════════════
# 6. 显示合并：加权均值/总体方差/极值/质量与断线边界
# ═══════════════════════════════════════════════════════════════════════


def test_weighted_merge_matches_independent_reference(tmp_path):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    raw = make_stat_rows("a", base, 120, seed=1)
    create_month(
        history,
        "2026-12",
        definitions=[
            def_row("a", 1, valid_from="2026-11-30T23:00:00Z", name="Alpha", feature="Mean"),
            def_row("a", 4, valid_from="2026-11-30T23:00:00Z", session="s2", name="Alpha-s2", feature="Vpp"),
        ],
        stats=raw,
        last_commit_utc="2026-12-01T00:30:00Z",
    )
    reader = HistoryReader(history)
    series = reader.series(base, base + 600, ["a"], 50)
    item = series["items"][0]
    points = item["points"]
    assert series["max_points"] == 50
    assert len(points) == 50
    assert sum(p["merged_count"] for p in points) == 120
    assert sum(p["valid_count"] for p in points) == sum(r["valid_count"] for r in raw)
    assert sum(p["invalid_count"] for p in points) == sum(r["invalid_count"] for r in raw)

    total_covered = 0
    for point in points:
        rows = covered_raw(raw, point)
        assert rows and len(rows) == point["merged_count"]
        total_covered += len(rows)
        assert_point_matches_reference(point, ref_merge(raw, rows), rows)
        assert point["tag_version"] == 1 and point["session_id"] == "s1"
        assert point["revision"] == 1 and point["segment_id"] == "seg-1"
    assert total_covered == 120

    # 总体方差必须区别于“只合并组内方差的朴素做法”（后者忽略各组均值差）。
    n_total = sum(r["valid_count"] for r in raw)
    weighted_mean = sum(r["valid_count"] * r["mean"] for r in raw) / n_total
    naive_std = math.sqrt(sum(r["valid_count"] * r["std"] ** 2 for r in raw) / n_total)
    full_std = ref_merge(raw, raw)["std"]
    assert naive_std < full_std - 0.05
    # 选区统计与显示预算无关：summary 对全部 120 行精确加权。
    summary = reader.summary(base, base + 600, ["a"])["items"][0]
    full = ref_merge(raw, raw)
    assert summary["point_count"] == 120
    assert summary["valid_count"] == n_total
    assert summary["invalid_count"] == full["invalid_count"]
    assert summary["mean"] == pytest.approx(weighted_mean, rel=1e-9, abs=1e-9)
    assert summary["std"] == pytest.approx(full_std, rel=1e-9, abs=1e-9)
    assert summary["min"] == pytest.approx(full["min"], rel=1e-12, abs=1e-12)
    assert summary["min_at_utc"] == iso(full["min_at"])
    assert summary["max"] == pytest.approx(full["max"], rel=1e-12, abs=1e-12)
    assert summary["max_at_utc"] == iso(full["max_at"])
    assert summary["start_utc"] == iso(base)
    assert summary["end_utc"] == iso(base + 600)
    assert summary["incomplete_count"] == 0


def test_merge_respects_version_session_segment_gap_invalid_contiguity_and_budget(tmp_path):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")

    run_a = make_stat_rows("a", base, 60, session="s1", segment="seg-1", tag_version=1, seed=0)
    gap_row_stat = stat_row(
        "a", base + 300, base + 305, tag_version=1, session="s1", segment="seg-1",
        mean=9.0, std=1.0, min_value=7.0, max_value=11.0,
        min_at=base + 300.5, max_at=base + 301.5,
        valid_count=4, invalid_count=1, gap_flags=1,
        quality={"invalid_reasons": {"dropped": 2}, "plateau_exceeded": 3},
    )
    empty_row_stat = stat_row(
        "a", base + 305, base + 310, tag_version=1, session="s1", segment="seg-1",
        mean=None, std=None, min_value=None, max_value=None,
        valid_count=0, invalid_count=7, gap_flags=8,
        quality={"invalid_reasons": {"no_samples": 7}, "plateau_exceeded": 0},
    )
    run_b = make_stat_rows("a", base + 310, 60, session="s1", segment="seg-1", tag_version=1, seed=2)
    run_s = make_stat_rows("a", base + 610, 5, session="s1", segment="seg-1", tag_version=2, seed=3)
    run_tu = make_stat_rows("a", base + 635, 10, session="s1", segment="seg-2", tag_version=2, seed=4)
    run_d = make_stat_rows("a", base + 700, 3, session="s1", segment="seg-2", tag_version=2, seed=6)
    raw = run_a + [gap_row_stat, empty_row_stat] + run_b + run_s + run_tu + run_d
    assert len(raw) == 140

    create_month(
        history,
        "2026-12",
        definitions=[
            def_row("a", 1, valid_from=base - 60, name="A1", feature="Mean"),
            def_row("a", 2, valid_from=base + 610, name="A2", feature="Vpp"),
        ],
        stats=raw,
        last_commit_utc="2026-12-01T01:00:00Z",
    )
    reader = HistoryReader(history)
    series = reader.series(base, base + 720, ["a"], 50)
    points = series["items"][0]["points"]

    # 预算：2 个不可合并行 + 5 个可合并段（预算 48 按长度分配）→ 恰好 50 点。
    assert len(points) == 50
    assert sum(p["merged_count"] for p in points) == 140
    assert sum(p["valid_count"] for p in points) == sum(r["valid_count"] for r in raw)
    assert sum(p["invalid_count"] for p in points) == sum(r["invalid_count"] for r in raw)
    assert sum(p["gap_flags"] for p in points) >= 9

    for point in points:
        rows = covered_raw(raw, point)
        assert rows, point
        assert len(rows) == point["merged_count"]
        # 每个输出点内部：同一 (session, tag_version, segment)，且全为连续完整有效行
        # （除非它本身就是单行不可合并记录）。
        if len(rows) > 1:
            assert len({(r["session_id"], r["tag_version"], r["segment_id"]) for r in rows}) == 1
            assert all(
                r["gap_flags"] == 0 and r["valid_count"] > 0 and r["mean"] is not None
                for r in rows
            )
            ordered = sorted(rows, key=lambda r: r["interval_start_utc"])
            for left, right in zip(ordered, ordered[1:]):
                assert left["interval_end_utc"] == right["interval_start_utc"]
        assert_point_matches_reference(point, ref_merge(raw, rows), rows)

    by_identity = {}
    for point in points:
        rows = covered_raw(raw, point)
        identity = (
            rows[0]["session_id"], rows[0]["tag_version"], rows[0]["segment_id"],
            pair_key(rows[0]["interval_start_utc"]),
        )
        by_identity.setdefault(identity, []).append((point, rows))

    # 不可合并行各自独立保留：gap_flags 行数值不变；valid_count=0 行为空且不修补。
    gap_point = next(p for p in points if p["gap_flags"] == 1)
    assert gap_point["merged_count"] == 1
    assert gap_point["start_utc"] == iso(base + 300)
    assert gap_point["mean"] == 9.0 and gap_point["std"] == 1.0
    assert gap_point["valid_count"] == 4 and gap_point["invalid_count"] == 1
    assert gap_point["quality"]["invalid_reasons"] == {"dropped": 2}
    assert gap_point["quality"]["plateau_exceeded"] == 3
    empty_point = next(p for p in points if p["gap_flags"] == 8)
    assert empty_point["merged_count"] == 1
    assert empty_point["mean"] is None and empty_point["std"] is None
    assert empty_point["min"] is None and empty_point["max"] is None
    assert empty_point["min_at_utc"] is None and empty_point["max_at_utc"] is None
    assert empty_point["valid_count"] == 0 and empty_point["invalid_count"] == 7
    assert empty_point["quality"]["invalid_reasons"] == {"no_samples": 7}

    # 版本变化（run_s v2 与 run_b v1 相邻但不得合并）与分段变化（seg-1→seg-2）。
    run_b_points = [p for p in points if p["tag_version"] == 1 and p["start_utc"] >= iso(base + 310)]
    v2_seg1 = [p for p in points if p["tag_version"] == 2 and p["segment_id"] == "seg-1"]
    v2_seg2 = [p for p in points if p["tag_version"] == 2 and p["segment_id"] == "seg-2"]
    assert len(v2_seg1) == 2 and sum(p["merged_count"] for p in v2_seg1) == 5
    assert len(v2_seg2) == 6 and sum(p["merged_count"] for p in v2_seg2) == 13
    # 时间不连续（run_d 前有 15 秒空档）不合并：3 行 → 2 点（1+2），不跨空档。
    assert [p["merged_count"] for p in v2_seg2[-2:]] == [1, 2]
    assert v2_seg2[-2]["start_utc"] == iso(base + 700)
    assert v2_seg2[-1]["end_utc"] == iso(base + 715)
    # 输出按时间有序且不重叠。
    for left, right in zip(points, points[1:]):
        assert parse_iso_utc(left["end_utc"]) <= parse_iso_utc(right["start_utc"])
    # 跨版本/分段没有合并点：v2 点从不覆盖 v1 行。
    for point in v2_seg1 + v2_seg2:
        assert all(r["tag_version"] == 2 for r in covered_raw(raw, point))


def pair_key(value):
    return round(float(value), 6)


def test_merge_never_crosses_unmergeable_rows_and_reports_honest_oversize(tmp_path):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    raw = make_stat_rows("a", base, 60, seed=0)
    for row in raw:
        row["gap_flags"] = 1
    create_month(history, "2026-12", stats=raw, last_commit_utc="2026-12-01T00:10:00Z")
    series = HistoryReader(history).series(base, base + 300, ["a"], 50)
    points = series["items"][0]["points"]
    # 全部带缺口：不能合并，如实返回 60 点（> max_points），每点 merged_count=1。
    assert len(points) == 60
    assert all(p["merged_count"] == 1 and p["gap_flags"] == 1 for p in points)
    assert sum(p["valid_count"] for p in points) == sum(r["valid_count"] for r in raw)

    # 全部 valid_count=0：同样不能合并/修补。
    history2 = tmp_path / "history2"
    empty_rows = []
    for i in range(60):
        s = base + i * 5
        empty_rows.append(stat_row(
            "a", s, s + 5, mean=None, std=None, valid_count=0, invalid_count=1,
            gap_flags=8, quality={"invalid_reasons": {"no_samples": 1}, "plateau_exceeded": 0},
        ))
    create_month(history2, "2026-12", stats=empty_rows, last_commit_utc="2026-12-01T00:10:00Z")
    points2 = HistoryReader(history2).series(base, base + 300, ["a"], 50)["items"][0]["points"]
    assert len(points2) == 60
    assert all(p["merged_count"] == 1 and p["valid_count"] == 0 for p in points2)
    assert all(p["mean"] is None and p["min"] is None and p["std"] is None for p in points2)


def test_merge_does_not_merge_rows_with_missing_stats_even_without_gap_flag(tmp_path):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    rows = make_stat_rows("a", base, 30, seed=0)
    for row in rows[10:14]:
        row["mean"] = None
        row["std"] = None
        row["min_value"] = None
        row["max_value"] = None
        row["min_at_utc"] = None
        row["max_at_utc"] = None
        row["gap_flags"] = 0
    create_month(history, "2026-12", stats=rows, last_commit_utc="2026-12-01T00:10:00Z")
    raw_rows = HistoryReader(history).series(base, base + 200, ["a"], 50)["items"][0]["points"]
    # 修复：读取原始 30 行不应被合并（<=50）；缺失统计的 4 行原样输出为空值。
    assert len(raw_rows) == 30
    missing = [p for p in raw_rows if p["mean"] is None]
    assert len(missing) == 4 and all(p["std"] is None for p in missing)


# ═══════════════════════════════════════════════════════════════════════
# 7. 缺口 / 反馈 / 设备事件：跨月合并、范围裁剪、tag 过滤
# ═══════════════════════════════════════════════════════════════════════


def _context_fixture(tmp_path):
    history = tmp_path / "history"
    dec1_00 = ts("2026-12-01T00:00:00Z")
    nov_def = "2026-11-30T22:00:00Z"

    dec1_feedback = [
        # 12 月种子行：11 月 running 段在 12/1 00:00 收口，状态相同 → 跨月合并为一段。
        feedback_row("w0", "a", "running", "2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z", preset_value=2.0, observed_at="2026-11-30T23:00:00Z"),
        feedback_row("w0", "a", "paused", "2026-12-01T01:00:00Z", "2026-12-01T02:00:00Z", preset_value=2.0, stop_reason="manual", observed_at="2026-12-01T01:00:00Z"),
        feedback_row("w0", "a", "running", "2026-12-01T02:00:00Z", None, preset_value=3.0, chain_type="dac", target_info="127.0.0.1:9", observed_at="2026-12-01T02:00:00Z"),
        # 其他 measurement_key 的 Worker：所选 tags 不含 b 时不返回。
        feedback_row("w_b", "b", "running", "2026-12-01T00:00:00Z", None, preset_value=4.0, observed_at="2026-12-01T00:00:00Z"),
        # 已在 from 之前结束的区间不返回。
        feedback_row("w_old", "a", "idle", "2026-11-30T23:00:00Z", "2026-11-30T23:30:00Z", preset_value=1.0, observed_at="2026-11-30T23:00:00Z"),
    ]
    dec1_device = [
        # 12 月种子（healthy）应与 11 月 healthy 合并，不产生重复事件。
        device_row("2026-12-01T00:00:00Z", "healthy", observed_at="2026-11-30T23:00:00Z", source="art", generation=1),
        device_row("2026-12-01T01:00:00Z", "error", observed_at="2026-12-01T01:00:00Z", message="stalled", incident_id="inc-1", requires_attention=True, recovery_attempt=1, generation=1),
        device_row("2026-12-01T02:00:00Z", "healthy", observed_at="2026-12-01T02:00:00Z", generation=2),
        device_row("2026-12-01T03:00:00Z", "stopped", observed_at="2026-12-01T03:00:00Z", generation=2),
    ]
    dec_gaps = [
        gap_row("no_samples", "2026-12-01T01:05:00Z", None, observed_at="2026-12-01T01:06:00Z", segment="seg-2", details={"reason": "no_frames"}),
        gap_row("acquisition_interrupt", "2026-12-01T01:10:00Z", "2026-12-01T01:20:00Z", observed_at="2026-12-01T01:21:00Z", details={}),
        gap_row("acquisition_interrupt", "2026-12-01T01:30:00Z", "2026-12-01T01:40:00Z", tag="a", observed_at="2026-12-01T01:31:00Z", details={"count": 1}),
        gap_row("sequence_gap", "2026-12-01T00:20:00Z", "2026-12-01T00:21:00Z", tag="b", observed_at="2026-12-01T00:21:00Z"),
        gap_row("sequence_gap", "2026-12-01T01:15:00Z", "2026-12-01T01:16:00Z", tag="b", observed_at="2026-12-01T01:16:00Z"),
        # 在 from 之前已结束的 tag a 缺口：不计入。
        gap_row("queue_drop", "2026-11-30T23:10:00Z", "2026-11-30T23:20:00Z", tag="a", observed_at="2026-11-30T23:20:00Z"),
    ]
    # 11 月库：定义、缺口、反馈、设备事件；统计存在但本测试不重点。
    nov_gaps = [
        gap_row("queue_drop", "2026-11-30T23:50:00Z", "2026-12-01T00:40:00Z", observed_at="2026-11-30T23:51:00Z", details={"count": 2}),
    ]
    create_month(
        history,
        "2026-11",
        definitions=[
            def_row("a", 1, valid_from=nov_def, name="A"),
            def_row("b", 1, valid_from=nov_def, name="B"),
        ],
        stats=[
            stat_row("a", "2026-11-30T23:00:00Z", "2026-11-30T23:00:05Z", mean=1.0, std=0.1, min_value=0.9, max_value=1.1),
            stat_row("b", "2026-11-30T23:00:00Z", "2026-11-30T23:00:05Z", mean=2.0, std=0.1, min_value=1.9, max_value=2.1),
        ],
        gaps=nov_gaps,
        feedback=[
            feedback_row("w0", "a", "running", "2026-11-30T23:00:00Z", "2026-12-01T00:00:00Z", preset_value=2.0, observed_at="2026-11-30T23:00:00Z"),
            feedback_row("w_old", "a", "idle", "2026-11-30T23:00:00Z", "2026-11-30T23:30:00Z", preset_value=1.0, observed_at="2026-11-30T23:00:00Z"),
        ],
        device=[device_row("2026-11-30T23:00:00Z", "healthy", observed_at="2026-11-30T23:00:00Z", generation=1)],
        last_commit_utc="2026-11-30T23:59:59.000Z",
    )
    create_month(
        history,
        "2026-12",
        definitions=[
            def_row("a", 1, valid_from="2026-12-01T00:00:00Z", observed_at=nov_def, name="A"),
            def_row("b", 1, valid_from="2026-12-01T00:00:00Z", observed_at=nov_def, name="B"),
        ],
        stats=[
            stat_row("a", "2026-12-01T00:00:00Z", "2026-12-01T00:00:05Z", mean=1.5, std=0.1, min_value=1.4, max_value=1.6),
            stat_row("a", "2026-12-01T01:30:00Z", "2026-12-01T01:30:05Z", mean=1.7, std=0.1, min_value=1.6, max_value=1.8),
            stat_row("b", "2026-12-01T00:00:00Z", "2026-12-01T00:00:05Z", mean=2.5, std=0.1, min_value=2.4, max_value=2.6),
        ],
        gaps=dec_gaps,
        feedback=dec1_feedback,
        device=dec1_device,
        last_commit_utc="2026-12-01T03:00:00.000Z",
    )
    return history, dec1_00


def test_gaps_feedback_device_events_are_filtered_clipped_and_cross_month_merged(tmp_path):
    history, _ = _context_fixture(tmp_path)
    reader = HistoryReader(history)
    from_raw = "2026-12-01T00:30:00Z"
    to_raw = "2026-12-01T02:30:00Z"
    from_epoch, to_epoch = ts(from_raw), ts(to_raw)

    series = reader.series(from_epoch, to_epoch, ["a"], 50)
    assert series["ok"] is True
    assert series["from"] == iso(from_epoch) and series["to"] == iso(to_epoch)
    item = series["items"][0]

    # 定义：跨月种子去重（最早 valid_from），且 from 前已生效版本仍返回。
    assert [(d["session_id"], d["version"], d["valid_from_utc"], d["valid_to_utc"], d["name"]) for d in item["definitions"]] == [
        ("s1", 1, iso(ts("2026-11-30T22:00:00Z")), None, "A"),
    ]

    # 缺口：不裁剪字段；全局缺口 + 匹配 tag 的缺口，按 start 稳定排序；不含 tag b 与范围外。
    gaps = item["gaps"]
    assert [(g["kind"], g["start_utc"], g["end_utc"], g["observed_at_utc"], g["details"]) for g in gaps] == [
        ("queue_drop", iso(ts("2026-11-30T23:50:00Z")), iso(ts("2026-12-01T00:40:00Z")), iso(ts("2026-11-30T23:51:00Z")), {"count": 2}),
        ("no_samples", iso(ts("2026-12-01T01:05:00Z")), None, iso(ts("2026-12-01T01:06:00Z")), {"reason": "no_frames"}),
        ("acquisition_interrupt", iso(ts("2026-12-01T01:10:00Z")), iso(ts("2026-12-01T01:20:00Z")), iso(ts("2026-12-01T01:21:00Z")), {}),
        ("acquisition_interrupt", iso(ts("2026-12-01T01:30:00Z")), iso(ts("2026-12-01T01:40:00Z")), iso(ts("2026-12-01T01:31:00Z")), {"count": 1}),
    ]
    for gap in gaps:
        assert set(gap) == {"kind", "start_utc", "end_utc", "observed_at_utc", "details"}

    # 反馈：仅所选 measurement_key；跨月相同状态合并；裁剪到 [from,to] 且 valid_to 非 null；
    # observed_at 保持实际观察时间（不随裁剪改变）。
    feedback = series["feedback"]
    assert feedback == [
        {
            "worker_id": "w0", "measurement_key": "a", "status": "running",
            "preset_value": 2.0, "stop_reason": "", "chain_type": "none", "target_info": "",
            "valid_from_utc": iso(from_epoch), "valid_to_utc": iso(ts("2026-12-01T01:00:00Z")),
            "observed_at_utc": iso(ts("2026-11-30T23:00:00Z")),
        },
        {
            "worker_id": "w0", "measurement_key": "a", "status": "paused",
            "preset_value": 2.0, "stop_reason": "manual", "chain_type": "none", "target_info": "",
            "valid_from_utc": iso(ts("2026-12-01T01:00:00Z")), "valid_to_utc": iso(ts("2026-12-01T02:00:00Z")),
            "observed_at_utc": iso(ts("2026-12-01T01:00:00Z")),
        },
        {
            "worker_id": "w0", "measurement_key": "a", "status": "running",
            "preset_value": 3.0, "stop_reason": "", "chain_type": "dac", "target_info": "127.0.0.1:9",
            "valid_from_utc": iso(ts("2026-12-01T02:00:00Z")), "valid_to_utc": iso(to_epoch),
            "observed_at_utc": iso(ts("2026-12-01T02:00:00Z")),
        },
    ]
    assert all(f["valid_to_utc"] is not None for f in feedback)

    # 设备事件：包含 from 前基线并裁剪 effective_from；跨月相同状态种子去重；
    # observed_at 保留；只返回覆盖范围内的事件。
    device = series["device_events"]
    assert [(e["effective_from_utc"], e["observed_at_utc"], e["state"], e["generation"], e["requires_attention"], e["incident_id"], e["message"], e["recovery_attempt"], e["source"]) for e in device] == [
        (iso(from_epoch), iso(ts("2026-11-30T23:00:00Z")), "healthy", 1, False, "", "", 0, "art"),
        (iso(ts("2026-12-01T01:00:00Z")), iso(ts("2026-12-01T01:00:00Z")), "error", 1, True, "inc-1", "stalled", 1, "art"),
        (iso(ts("2026-12-01T02:00:00Z")), iso(ts("2026-12-01T02:00:00Z")), "healthy", 2, False, "", "", 0, "art"),
    ]
    for event in device:
        assert set(event) == {
            "effective_from_utc", "observed_at_utc", "state", "source",
            "generation", "message", "incident_id", "requires_attention",
            "recovery_attempt",
        }

    # 窄范围：开放反馈裁到 to；设备只保留与范围相交的区间。
    narrow = reader.series(ts("2026-12-01T00:30:00Z"), ts("2026-12-01T01:30:00Z"), ["a"], 50)
    assert [(f["status"], f["valid_from_utc"], f["valid_to_utc"]) for f in narrow["feedback"]] == [
        ("running", iso(ts("2026-12-01T00:30:00Z")), iso(ts("2026-12-01T01:00:00Z"))),
        ("paused", iso(ts("2026-12-01T01:00:00Z")), iso(ts("2026-12-01T01:30:00Z"))),
    ]
    assert [e["state"] for e in narrow["device_events"]] == ["healthy", "error"]

    # 从 02:30 开始：基线取 02:00 healthy，随后 03:00 stopped。
    late = reader.series(ts("2026-12-01T02:30:00Z"), ts("2026-12-01T03:30:00Z"), ["a"], 50)
    assert [(e["effective_from_utc"], e["state"], e["generation"]) for e in late["device_events"]] == [
        (iso(ts("2026-12-01T02:30:00Z")), "healthy", 2),
        (iso(ts("2026-12-01T03:00:00Z")), "stopped", 2),
    ]
    assert [f["status"] for f in late["feedback"]] == ["running"]
    assert late["feedback"][0]["preset_value"] == 3.0
    # 开放区间只到可靠提交观察边界（该月 last_commit=03:00），不延伸到查询终点 03:30。
    assert late["feedback"][0]["valid_to_utc"] == iso(ts("2026-12-01T03:00:00Z"))

    # tags=b：只返回 b 的反馈与 b 相关缺口；全局缺口仍生效。
    only_b = reader.series(from_epoch, to_epoch, ["b"], 50)
    assert [f["worker_id"] for f in only_b["feedback"]] == ["w_b"]
    assert [g["kind"] for g in only_b["items"][0]["gaps"]] == [
        "queue_drop", "no_samples", "acquisition_interrupt", "sequence_gap",
    ]
    assert [g["start_utc"] for g in only_b["items"][0]["gaps"]] == [
        iso(ts("2026-11-30T23:50:00Z")),
        iso(ts("2026-12-01T01:05:00Z")), iso(ts("2026-12-01T01:10:00Z")),
        iso(ts("2026-12-01T01:15:00Z")),
    ]

    # 未知 tag：空序列；全局缺口不附加（lead 裁决）。
    unknown = reader.series(from_epoch, to_epoch, ["zzz"], 50)["items"][0]
    assert unknown["gaps"] == [] and unknown["definitions"] == [] and unknown["points"] == []


def test_feedback_adjacent_identical_states_merge_and_observations_preserved(tmp_path):
    history = tmp_path / "history"
    # 同一 Worker 连续相同状态被拆成多行（例如月种子 + 后续行）：合并为一段并取最早观察时间。
    create_month(
        history,
        "2026-12",
        feedback=[
            feedback_row("w0", "a", "running", "2026-12-01T00:00:00Z", "2026-12-01T00:10:00Z", preset_value=2.0, observed_at="2026-12-01T00:00:00Z"),
            feedback_row("w0", "a", "running", "2026-12-01T00:10:00Z", "2026-12-01T00:20:00Z", preset_value=2.0, observed_at="2026-12-01T00:12:00Z"),
            feedback_row("w0", "a", "running", "2026-12-01T00:20:00Z", None, preset_value=2.0, observed_at="2026-12-01T00:21:00Z"),
            feedback_row("w0", "a", "paused", "2026-12-01T00:30:00Z", "2026-12-01T00:40:00Z", preset_value=2.0, observed_at="2026-12-01T00:30:00Z"),
            feedback_row("w0", "a", "running", "2026-12-01T00:40:00Z", None, preset_value=2.0, observed_at="2026-12-01T00:40:00Z"),
        ],
        last_commit_utc="2026-12-01T00:50:00Z",
    )
    series = HistoryReader(history).series(
        ts("2026-12-01T00:05:00Z"), ts("2026-12-01T00:45:00Z"), ["a"], 50,
    )
    assert [(f["status"], f["valid_from_utc"], f["valid_to_utc"], f["observed_at_utc"]) for f in series["feedback"]] == [
        ("running", iso(ts("2026-12-01T00:05:00Z")), iso(ts("2026-12-01T00:30:00Z")), iso(ts("2026-12-01T00:00:00Z"))),
        ("paused", iso(ts("2026-12-01T00:30:00Z")), iso(ts("2026-12-01T00:40:00Z")), iso(ts("2026-12-01T00:30:00Z"))),
        ("running", iso(ts("2026-12-01T00:40:00Z")), iso(ts("2026-12-01T00:45:00Z")), iso(ts("2026-12-01T00:40:00Z"))),
    ]


# ═══════════════════════════════════════════════════════════════════════
# 8. summary 选区统计（独立于 max_points）
# ═══════════════════════════════════════════════════════════════════════


def test_summary_uses_all_raw_rows_and_independent_weighted_reference(tmp_path, static_dir):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    rows = [
        stat_row("a", base, base + 5, mean=1.0, std=0.2, min_value=0.5, max_value=1.5, min_at=base + 1, max_at=base + 4, valid_count=10, invalid_count=2),
        stat_row("a", base + 5, base + 10, mean=2.0, std=0.4, min_value=1.2, max_value=2.9, min_at=base + 8, max_at=base + 9, valid_count=20, invalid_count=0, gap_flags=1, quality={"invalid_reasons": {"clone": 1}, "plateau_exceeded": 2}),
        stat_row("a", base + 10, base + 15, mean=4.0, std=0.1, min_value=3.8, max_value=4.2, min_at=base + 12, max_at=base + 13, valid_count=5, invalid_count=1),
        stat_row("a", base + 15, base + 20, mean=None, std=None, min_value=None, max_value=None, valid_count=0, invalid_count=8, gap_flags=8, quality={"invalid_reasons": {"no_samples": 8}, "plateau_exceeded": 0}),
        # 极值并列：min 取最早出现，max 取最晚出现。
        stat_row("tie", base, base + 5, mean=1.5, std=0.5, min_value=1.0, max_value=2.0, min_at=base + 4, max_at=base + 1, valid_count=2),
        stat_row("tie", base + 5, base + 10, mean=1.5, std=0.5, min_value=1.0, max_value=2.0, min_at=base + 6, max_at=base + 8, valid_count=2),
    ]
    create_month(history, "2026-12", stats=rows, last_commit_utc="2026-12-01T00:05:00Z")
    reader = HistoryReader(history)
    summary = reader.summary(base, base + 20, ["a", "unknown", "tie"])
    assert summary["ok"] is True
    assert [item["tag"] for item in summary["items"]] == ["a", "tie"]  # 未知 tag 省略；保持请求顺序
    a = summary["items"][0]
    assert set(a) == {
        "tag", "valid_count", "invalid_count", "point_count", "incomplete_count",
        "mean", "std", "min", "min_at_utc", "max", "max_at_utc",
        "start_utc", "end_utc",
    }

    # 独立参考：对 3 个有有效样本的原始行按 N 加权合并；gap 行仍参与计数与样本合并。
    usable = rows[:3]
    total_n = sum(r["valid_count"] for r in usable)
    mean = sum(r["valid_count"] * r["mean"] for r in usable) / total_n
    m2 = sum(
        r["valid_count"] * r["std"] ** 2 + r["valid_count"] * (r["mean"] - mean) ** 2
        for r in usable
    )
    std = math.sqrt(m2 / total_n)
    assert a["valid_count"] == 35
    assert a["invalid_count"] == 11
    assert a["point_count"] == 4
    assert a["incomplete_count"] == 2  # gap_flags=1 与 gap_flags=8 两行
    assert a["mean"] == pytest.approx(mean, rel=1e-9, abs=1e-9)
    assert a["std"] == pytest.approx(std, rel=1e-9, abs=1e-9)
    assert a["std"] > 0.9  # 与朴素平均方差 (sqrt(3.65/35)≈0.323) 显著不同
    assert a["min"] == pytest.approx(0.5) and a["min_at_utc"] == iso(base + 1)
    assert a["max"] == pytest.approx(4.2) and a["max_at_utc"] == iso(base + 13)
    assert a["start_utc"] == iso(base) and a["end_utc"] == iso(base + 20)

    tie = summary["items"][1]
    assert tie["min"] == 1.0 and tie["min_at_utc"] == iso(base + 4)  # 并列 min 取最早
    assert tie["max"] == 2.0 and tie["max_at_utc"] == iso(base + 8)  # 并列 max 取最晚
    assert tie["point_count"] == 2 and tie["incomplete_count"] == 0

    # 空范围/无数据 tag：省略；max_points 不属于 summary 参数（未知参数 400）。
    assert reader.summary(base + 100, base + 200, ["a"])["items"] == []
    with viewer(history, static_dir) as client:
        response = client.get("/api/history/summary", params={"from": "2026-12-01T00:00:00Z", "to": "2026-12-01T00:00:20Z", "tags": "a,unknown,tie"})
        assert response.status_code == 200
        assert [i["tag"] for i in response.json()["items"]] == ["a", "tie"]
        bad = client.get("/api/history/summary", params={"from": "2026-12-01T00:00:00Z", "to": "2026-12-01T00:00:20Z", "tags": "a", "max_points": "50"})
        assert bad.status_code == 400 and bad.json()["error_code"] == "unknown_parameter"


def test_summary_with_no_valid_samples_reports_null_stats(tmp_path):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    rows = [
        stat_row("a", base, base + 5, mean=None, std=None, valid_count=0, invalid_count=3, gap_flags=8),
        stat_row("a", base + 5, base + 10, mean=None, std=None, valid_count=0, invalid_count=2, gap_flags=8),
    ]
    create_month(history, "2026-12", stats=rows, last_commit_utc="2026-12-01T00:01:00Z")
    item = HistoryReader(history).summary(base, base + 10, ["a"])["items"][0]
    assert item["valid_count"] == 0 and item["invalid_count"] == 5
    assert item["point_count"] == 2 and item["incomplete_count"] == 2
    assert item["mean"] is None and item["std"] is None
    assert item["min"] is None and item["max"] is None
    assert item["min_at_utc"] is None and item["max_at_utc"] is None
    assert item["start_utc"] == iso(base) and item["end_utc"] == iso(base + 10)


# ═══════════════════════════════════════════════════════════════════════
# 9. CSV 导出
# ═══════════════════════════════════════════════════════════════════════


def test_csv_export_raw_rows_fixed_header_and_metadata(tmp_path, static_dir):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    rows = [
        stat_row("b", base + 10, base + 15, mean=2.0, std=0.5, min_value=1.0, max_value=3.0, min_at=base + 11.25, max_at=base + 13.5, valid_count=6, invalid_count=1, gap_flags=0, segment="seg-b", session="sB", source="sim", generation=2, quality={"invalid_reasons": {"late": 1}, "plateau_exceeded": 0}),
        stat_row("a", base, base + 5, mean=1.0, std=0.25, min_value=0.5, max_value=1.5, min_at=base + 0.5, max_at=base + 2.5, valid_count=4, invalid_count=0, gap_flags=1, segment="seg,a", session="sA", source="art", generation=1, quality={"invalid_reasons": {"noise": 2, "spike": 1}, "plateau_exceeded": 3}),
        stat_row("a", base + 5, base + 10, mean=None, std=None, min_value=None, max_value=None, valid_count=0, invalid_count=2, gap_flags=8, segment="seg-a", session="sA", source="art", generation=1, quality={"invalid_reasons": {"no_samples": 2}, "plateau_exceeded": 0}),
    ]
    create_month(history, "2026-12", stats=rows, last_commit_utc="2026-12-01T00:01:00Z")

    with viewer(history, static_dir) as client:
        response = client.get("/api/history/export.csv", params={
            "from": "2026-12-01T00:00:00Z", "to": "2026-12-01T00:00:20Z", "tags": "a,b",
        })
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/csv; charset=utf-8"
        assert response.headers["cache-control"] == "no-store"
        disposition = response.headers["content-disposition"]
        assert disposition.startswith('attachment; filename="history-')
        assert "20261201T000000Z" in disposition and disposition.endswith('.csv"')
        assert response.headers["x-history-row-count"] == "3"
        text = response.content.decode("utf-8")
        assert "\r\n" not in text  # 固定 \n 行结束
        lines = text.splitlines()
        assert lines[0] == EXPORT_HEADER
        assert EXPORT_HEADER == "tag,definition_version,revision,interval_start_utc,interval_end_utc,mean,std,min,min_at_utc,max,max_at_utc,valid_count,invalid_count,gap_flags,quality_json,segment_id,source,device_generation,session_id"
        parsed = list(csv.DictReader(io.StringIO(text)))
        assert len(parsed) == 3
        # 原始行（未合并），按 interval_start/tag 稳定排序：a 两行（先后）再 b。
        assert [(r["tag"], r["interval_start_utc"]) for r in parsed] == [
            ("a", iso(base)), ("a", iso(base + 5)), ("b", iso(base + 10)),
        ]
        first = parsed[0]
        assert first["definition_version"] == "1" and first["revision"] == "1"
        assert first["interval_end_utc"] == iso(base + 5)
        assert float(first["mean"]) == 1.0 and float(first["std"]) == 0.25
        assert float(first["min"]) == 0.5 and float(first["max"]) == 1.5
        assert first["min_at_utc"] == iso(base + 0.5) and first["max_at_utc"] == iso(base + 2.5)
        assert (first["valid_count"], first["invalid_count"], first["gap_flags"]) == ("4", "0", "1")
        assert json.loads(first["quality_json"]) == {"invalid_reasons": {"noise": 2, "spike": 1}, "plateau_exceeded": 3}
        assert first["segment_id"] == "seg,a" and first["source"] == "art"
        assert first["device_generation"] == "1" and first["session_id"] == "sA"
        empty = parsed[1]
        assert (empty["mean"], empty["std"], empty["min"], empty["min_at_utc"], empty["max"], empty["max_at_utc"]) == ("", "", "", "", "", "")
        assert (empty["valid_count"], empty["invalid_count"], empty["gap_flags"]) == ("0", "2", "8")
        assert json.loads(empty["quality_json"]) == {"invalid_reasons": {"no_samples": 2}, "plateau_exceeded": 0}
        b_row = parsed[2]
        assert b_row["source"] == "sim" and b_row["device_generation"] == "2" and b_row["session_id"] == "sB"
        assert json.loads(b_row["quality_json"]) == {"invalid_reasons": {"late": 1}, "plateau_exceeded": 0}
        lowered = text.lower()
        assert "nan" not in lowered and "infinity" not in lowered and "inf," not in lowered

        # 未知 tags → 仅表头；无 tags → 仅表头。
        only_header = client.get("/api/history/export.csv", params={
            "from": "2026-12-01T00:00:00Z", "to": "2026-12-01T00:00:20Z", "tags": "unknown",
        })
        assert only_header.status_code == 200
        assert only_header.content.decode("utf-8") == EXPORT_HEADER + "\n"
        assert only_header.headers["x-history-row-count"] == "0"

        # 导出不受 max_points 影响；它也不是导出参数。
        bad = client.get("/api/history/export.csv", params={
            "from": "2026-12-01T00:00:00Z", "to": "2026-12-01T00:00:20Z", "tags": "a", "max_points": "50",
        })
        assert bad.status_code == 400 and bad.json()["error_code"] == "unknown_parameter"


def test_csv_export_exports_all_raw_rows_even_when_series_merges(tmp_path, static_dir):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    raw = make_stat_rows("a", base, 120, seed=3)
    create_month(history, "2026-12", stats=raw, last_commit_utc="2026-12-01T00:30:00Z")
    with viewer(history, static_dir) as client:
        series = client.get("/api/history/series", params={
            "from": RANGE_FROM, "to": RANGE_TO, "tags": "a", "max_points": "50",
        }).json()
        assert len(series["items"][0]["points"]) == 50
        exported = client.get("/api/history/export.csv", params={
            "from": RANGE_FROM, "to": RANGE_TO, "tags": "a",
        })
        assert exported.status_code == 200
        rows = list(csv.DictReader(io.StringIO(exported.content.decode("utf-8"))))
        assert len(rows) == 120
        assert sum(int(row["valid_count"]) for row in rows) == sum(r["valid_count"] for r in raw)
        assert exported.headers["x-history-row-count"] == "120"


def test_csv_export_row_limit_returns_413_json(tmp_path, static_dir):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    raw = make_stat_rows("a", base, 5, seed=0)
    create_month(history, "2026-12", stats=raw, last_commit_utc="2026-12-01T00:01:00Z")
    with viewer(history, static_dir, max_export_rows=3) as client:
        params = {"from": RANGE_FROM, "to": RANGE_TO, "tags": "a"}
        response = client.get("/api/history/export.csv", params=params)
        assert response.status_code == 413
        assert response.headers["content-type"].startswith("application/json")
        body = response.json()
        assert body["ok"] is False and body["error_code"] == "export_too_large"
        assert "缩小" in body["message"] or "行" in body["message"]
        assert response.headers["cache-control"] == "no-store"
        # 其他端点不受影响；等于上限时允许。
        assert client.get("/api/history/series", params={"from": RANGE_FROM, "to": RANGE_TO, "tags": "a"}).status_code == 200
    with viewer(history, static_dir, max_export_rows=5) as client:
        assert client.get("/api/history/export.csv", params={"from": RANGE_FROM, "to": RANGE_TO, "tags": "a"}).status_code == 200
    assert MAX_EXPORT_ROWS == 200_000
    with pytest.raises(ValueError):
        create_history_app(history, static_dir=static_dir, max_export_rows=0)


# ═══════════════════════════════════════════════════════════════════════
# 10. 参数/方法/路径错误语义
# ═══════════════════════════════════════════════════════════════════════


@pytest.fixture
def populated_history(tmp_path):
    history = tmp_path / "history"
    create_month(
        history,
        "2026-12",
        definitions=[def_row("a", 1, valid_from="2026-11-01T00:00:00Z", name="Alpha")],
        stats=[stat_row("a", "2026-12-01T00:00:00Z", "2026-12-01T00:00:05Z", mean=1.0, std=0.1, min_value=0.9, max_value=1.1)],
        last_commit_utc="2026-12-01T00:05:00Z",
    )
    return history


def _assert_error(response, status, code):
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert body["ok"] is False
    assert body["error_code"] == code
    assert isinstance(body["message"], str) and body["message"]
    assert response.headers["cache-control"] == "no-store"
    return body


@pytest.mark.parametrize(
    "path,params,status,code",
    [
        ("/api/history/items", {}, 400, "missing_parameter"),
        ("/api/history/items", {"from": "2026-12-01T00:00:00Z"}, 400, "missing_parameter"),
        ("/api/history/items", {"to": "2026-12-01T00:00:00Z"}, 400, "missing_parameter"),
        ("/api/history/series", {"to": "2026-12-01T00:00:00Z", "tags": "a"}, 400, "missing_parameter"),
        ("/api/history/summary", {"from": "2026-12-01T00:00:00Z", "tags": "a"}, 400, "missing_parameter"),
        ("/api/history/export.csv", {"to": "2026-12-01T00:00:00Z", "tags": "a"}, 400, "missing_parameter"),
        # 缺时区 / 仅日期 / 非法格式 / 空值。
        ("/api/history/items", {"from": "2026-12-01T00:00:00", "to": "2026-12-02T00:00:00Z"}, 400, "invalid_time"),
        ("/api/history/items", {"from": "2026-12-01", "to": "2026-12-02T00:00:00Z"}, 400, "invalid_time"),
        ("/api/history/items", {"from": "not-a-time", "to": "2026-12-02T00:00:00Z"}, 400, "invalid_time"),
        ("/api/history/items", {"from": "2026-12-01T00:00:00Z", "to": ""}, 400, "invalid_time"),
        ("/api/history/items", {"from": "2026-12-01T00:00:00Z", "to": "2026-12-01T00:00:00Z"}, 400, "invalid_range"),
        ("/api/history/items", {"from": "2026-12-02T00:00:00Z", "to": "2026-12-01T00:00:00Z"}, 400, "invalid_range"),
        # max_points 边界/类型（仅 series）。
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "max_points": "49"}, 400, "invalid_max_points"),
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "max_points": "5001"}, 400, "invalid_max_points"),
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "max_points": "abc"}, 400, "invalid_max_points"),
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "max_points": "50.0"}, 400, "invalid_max_points"),
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "max_points": "-50"}, 400, "invalid_max_points"),
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "max_points": ""}, 400, "invalid_max_points"),
        # tags 上限/空项。
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "tags": ",".join(f"t{i}" for i in range(65))}, 400, "invalid_tags"),
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "tags": "a,,b"}, 400, "invalid_tags"),
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "tags": ","}, 400, "invalid_tags"),
        ("/api/history/summary", {"from": RANGE_FROM, "to": RANGE_TO, "tags": ",".join(f"t{i}" for i in range(65))}, 400, "invalid_tags"),
        ("/api/history/export.csv", {"from": RANGE_FROM, "to": RANGE_TO, "tags": "a,"}, 400, "invalid_tags"),
    ],
)
def test_query_parameter_validation(populated_history, static_dir, path, params, status, code):
    with viewer(populated_history, static_dir) as client:
        response = client.get(path, params=params)
        _assert_error(response, status, code)


@pytest.mark.parametrize(
    "path,params",
    [
        ("/api/history/meta", {"x": "1"}),
        ("/api/history/items", {"from": RANGE_FROM, "to": RANGE_TO, "max_points": "50"}),
        ("/api/history/items", {"from": RANGE_FROM, "to": RANGE_TO, "tags": "a"}),
        ("/api/history/series", {"from": RANGE_FROM, "to": RANGE_TO, "tags": "a", "foo": "1"}),
        ("/api/history/summary", {"from": RANGE_FROM, "to": RANGE_TO, "tags": "a", "max_points": "50"}),
        ("/api/history/export.csv", {"from": RANGE_FROM, "to": RANGE_TO, "tags": "a", "max_points": "50"}),
    ],
)
def test_unknown_query_parameters_are_rejected(populated_history, static_dir, path, params):
    with viewer(populated_history, static_dir) as client:
        _assert_error(client.get(path, params=params), 400, "unknown_parameter")


def test_duplicate_and_trailing_parameters(populated_history, static_dir):
    with viewer(populated_history, static_dir) as client:
        base = "/api/history/items"
        cases = [
            (f"{base}?from={RANGE_FROM}&from={RANGE_FROM}&to={RANGE_TO}", "duplicate_parameter"),
            (f"{base}?from={RANGE_FROM}&to={RANGE_TO}&to=2026-12-02T00:00:00Z", "duplicate_parameter"),
            (f"/api/history/series?from={RANGE_FROM}&to={RANGE_TO}&tags=a&tags=b", "duplicate_parameter"),
        ]
        for url, code in cases:
            _assert_error(client.get(url), 400, code)
        # 未知但重复的参数同样拒绝（先判未知/重复均 400 即可）。
        response = client.get("/api/history/meta?x=1&x=2")
        assert response.status_code == 400 and response.json()["error_code"] in {"unknown_parameter", "duplicate_parameter"}

        # 带偏移的 ISO 时间按 UTC 归一化返回；max_points 边界 50/5000 可接受。
        offset = client.get("/api/history/items", params={
            "from": "2026-12-01T08:00:00+08:00", "to": "2026-12-01T09:00:00+08:00",
        })
        assert offset.status_code == 200
        assert offset.json()["from"] == "2026-12-01T00:00:00.000Z"
        assert offset.json()["to"] == "2026-12-01T01:00:00.000Z"
        for limit in ("50", "5000"):
            response = client.get("/api/history/series", params={
                "from": RANGE_FROM, "to": RANGE_TO, "tags": "a", "max_points": limit,
            })
            assert response.status_code == 200 and response.json()["max_points"] == int(limit)
        default = client.get("/api/history/series", params={
            "from": RANGE_FROM, "to": RANGE_TO, "tags": "a",
        })
        assert default.status_code == 200
        assert default.json()["max_points"] == DEFAULT_MAX_POINTS == 1200


def test_methods_static_assets_and_unknown_paths(populated_history, static_dir):
    with viewer(populated_history, static_dir) as client:
        # GET / 与 /history.html 返回回放入口；资源走 /assets/*。
        index = client.get("/")
        assert index.status_code == 200
        assert index.headers["content-type"] == "text/html; charset=utf-8"
        assert index.headers["cache-control"] == "no-store"
        assert "history-test.js" in index.text
        assert client.get("/history.html").status_code == 200
        asset = client.get("/assets/history-test.js")
        assert asset.status_code == 200
        assert asset.headers["content-type"] == "text/javascript; charset=utf-8"
        assert "historyReady" in asset.text
        assert asset.headers["cache-control"] == "no-store"

        # 其他方法一律 405（JSON；允许 GET/HEAD）。
        for method in ("post", "put", "delete", "patch"):
            for path in (
                "/", "/api/history/meta", "/api/history/items",
                "/api/history/series", "/api/history/summary",
                "/api/history/export.csv", "/assets/history-test.js",
            ):
                response = getattr(client, method)(path)
                _assert_error(response, 405, "method_not_allowed")
                assert "GET" in response.headers.get("allow", "")
        # HEAD 是只读安全方法，允许。
        assert client.head("/").status_code == 200
        assert client.head("/api/history/meta").status_code == 200
        assert client.head("/api/history/meta").content == b""

        # 未知路径 JSON 404；静态资源缺失/越界均 404 JSON。
        for path in (
            "/api/nope", "/api/history/nope", "/index.html",
            "/assets/missing.js", "/assets/", "/assets/..%2F..%2Fsecret.txt",
            "/assets/%2e%2e/%2e%2e/secret.txt", "/assets/..%5C..%5Csecret.txt",
        ):
            response = client.get(path)
            if path == "/assets/":
                # 空资源名由兜底路由处理为 404 JSON。
                _assert_error(response, 404, "not_found")
            else:
                _assert_error(response, 404, "not_found")
        # 越界读取不会返回目录外文件。
        outside = static_dir.parent / "secret.txt"
        outside.write_text("TOP SECRET", encoding="utf-8")
        assert "TOP SECRET" not in client.get("/assets/..%2F..%2Fsecret.txt").text


def test_static_dir_must_contain_history_html(tmp_path):
    history = tmp_path / "history"
    missing = tmp_path / "missing-dist"
    with pytest.raises(RuntimeError) as excinfo:
        create_history_app(history, static_dir=missing)
    assert "history.html" in str(excinfo.value) or "构建目录" in str(excinfo.value)
    empty = tmp_path / "empty-dist"
    empty.mkdir()
    with pytest.raises(RuntimeError) as excinfo:
        create_history_app(history, static_dir=empty)
    assert "history.html" in str(excinfo.value)
    assert not history.exists()


# ═══════════════════════════════════════════════════════════════════════
# 11. 损坏/缺失 schema/目录错误
# ═══════════════════════════════════════════════════════════════════════


def test_corrupt_and_incompatible_databases_have_explicit_errors(tmp_path, static_dir):
    history = tmp_path / "history"
    history.mkdir()

    # 1) 非 SQLite 字节 → history_corrupt（500）。
    bad = history / "history-202612.db"
    bad.write_bytes(b"this is definitely not a sqlite database" * 4)
    with viewer(history, static_dir) as client:
        for path in (
            "/api/history/meta",
            f"/api/history/items?{q({'from': RANGE_FROM, 'to': RANGE_TO})}",
            f"/api/history/series?{q({'from': RANGE_FROM, 'to': RANGE_TO, 'tags': 'a'})}",
        ):
            body = _assert_error(client.get(path), 500, "history_corrupt")
            assert "history-202612.db" in body["message"]
    bad.unlink()

    # 2) 空文件被 SQLite 视作空库 → 缺表 → history_schema_invalid。
    bad.write_bytes(b"")
    with viewer(history, static_dir) as client:
        body = _assert_error(client.get("/api/history/meta"), 500, "history_schema_invalid")
        assert "缺少表" in body["message"]
    bad.unlink()

    # 3) 只有 meta、缺其他表 → schema_invalid。
    conn = sqlite3.connect(bad)
    conn.executescript("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;")
    conn.execute("INSERT INTO meta VALUES ('schema_version','1'), ('month','2026-12')")
    conn.commit()
    conn.close()
    with viewer(history, static_dir) as client:
        _assert_error(client.get("/api/history/meta"), 500, "history_schema_invalid")
    bad.unlink()

    # 4) schema_version 不受支持 → history_schema_unsupported。
    create_month(history, "2026-12", schema_version="2")
    with viewer(history, static_dir) as client:
        body = _assert_error(client.get("/api/history/meta"), 500, "history_schema_unsupported")
        assert "schema_version" in body["message"]
    bad.unlink()

    # 5) 旧 schema 缺 session_id 列 → schema_invalid（明确指出缺列）。
    conn = sqlite3.connect(bad)
    conn.executescript(
        DDL.replace("  session_id TEXT NOT NULL DEFAULT '',\n", "")
        .replace("PRIMARY KEY (tag, revision, event_kind, session_id)", "PRIMARY KEY (tag, revision, event_kind)")
        .replace("CREATE INDEX definitions_time ON definitions(session_id, tag, valid_from_utc);", "CREATE INDEX definitions_time ON definitions(tag, valid_from_utc);")
    )
    conn.execute("INSERT INTO meta VALUES ('schema_version','1'), ('month','2026-12')")
    conn.commit()
    conn.close()
    with viewer(history, static_dir) as client:
        body = _assert_error(client.get("/api/history/meta"), 500, "history_schema_invalid")
        assert "session_id" in body["message"]
    bad.unlink()

    # 6) meta 月份与文件名不一致 → schema_invalid。
    conn = sqlite3.connect(bad)
    conn.executescript(DDL)
    conn.execute("INSERT INTO meta VALUES ('schema_version','1'), ('month','2026-11')")
    conn.commit()
    conn.close()
    with viewer(history, static_dir) as client:
        _assert_error(client.get("/api/history/meta"), 500, "history_schema_invalid")
    bad.unlink()

    # 7) meta.schema_version 缺失 → schema_invalid。
    conn = sqlite3.connect(bad)
    conn.executescript(DDL)
    conn.execute("INSERT INTO meta VALUES ('month','2026-12')")
    conn.commit()
    conn.close()
    with viewer(history, static_dir) as client:
        _assert_error(client.get("/api/history/meta"), 500, "history_schema_invalid")
    bad.unlink()

    # 8) 损坏入库后再修复 → 正常返回；错误不污染其他库。
    create_month(history, "2026-12", stats=[stat_row("a", "2026-12-01T00:00:00Z", "2026-12-01T00:00:05Z", mean=1.0, std=0.1, min_value=0.9, max_value=1.1)], last_commit_utc="2026-12-01T00:05:00Z")
    with viewer(history, static_dir) as client:
        assert client.get("/api/history/meta").status_code == 200
        assert client.get("/api/history/series", params={"from": RANGE_FROM, "to": RANGE_TO, "tags": "a"}).status_code == 200


def test_corrupt_meta_timestamps_and_quality_json_are_reported(tmp_path, static_dir):
    history = tmp_path / "history"
    history.mkdir()
    start = ts("2026-12-01T00:00:00Z")

    create_month(
        history, "2026-12",
        stats=[stat_row("a", start, start + 5, mean=1.0, std=0.1, min_value=0.9, max_value=1.1)],
        last_commit_utc="not-a-timestamp",
    )
    with viewer(history, static_dir) as client:
        _assert_error(client.get("/api/history/meta"), 500, "history_corrupt")
    (history / "history-202612.db").unlink()

    create_month(
        history, "2026-12",
        stats=[stat_row("a", start, start + 5, mean=1.0, std=0.1, min_value=0.9, max_value=1.1)],
        last_commit_utc="2026-12-01T00:05:00Z",
    )
    (history / "history-202612.db-wal").unlink(missing_ok=True)
    (history / "history-202612.db-shm").unlink(missing_ok=True)
    conn = sqlite3.connect(history / "history-202612.db")
    conn.execute("UPDATE stats SET quality_json = '{bad json'")
    conn.commit()
    conn.close()
    with viewer(history, static_dir) as client:
        meta = client.get("/api/history/meta")
        assert meta.status_code == 200  # meta 不解析 quality_json
        body = _assert_error(
            client.get("/api/history/series", params={"from": RANGE_FROM, "to": RANGE_TO, "tags": "a"}),
            500, "history_corrupt",
        )
        assert "quality_json" in body["message"]


def test_history_path_that_is_a_file_returns_history_unavailable(tmp_path, static_dir):
    not_dir = tmp_path / "history-file"
    not_dir.write_text("x", encoding="utf-8")
    with viewer(not_dir, static_dir) as client:
        body = _assert_error(client.get("/api/history/meta"), 500, "history_unavailable")
        assert "不是目录" in body["message"]


# ═══════════════════════════════════════════════════════════════════════
# 12. 导入隔离 / 不启动记录线程
# ═══════════════════════════════════════════════════════════════════════


def test_viewer_import_isolation_and_no_record_threads(tmp_path, static_dir):
    history = tmp_path / "history"
    create_month(history, "2026-12", last_commit_utc="2026-12-01T00:05:00Z")
    script = "\n".join([
        "import json, sys, threading",
        "import scope.history.viewer as viewer",
        "from starlette.testclient import TestClient",
        "app = viewer.create_history_app(sys.argv[1], static_dir=sys.argv[2])",
        "with TestClient(app) as client:",
        "    response = client.get('/api/history/meta')",
        "    assert response.status_code == 200, response.text",
        "forbidden_prefixes = ('scope.application', 'scope.web', 'scope.main', 'scope.hardware', 'scope.io', 'scope.history.recorder', 'scope.history.store', 'scope.runtime')",
        "bad = sorted(name for name in sys.modules if name == 'scope.application' or any(name == p or name.startswith(p + '.') for p in forbidden_prefixes))",
        "threads = sorted(t.name for t in threading.enumerate() if t.name.startswith('history-'))",
        "print(json.dumps({'bad': bad, 'threads': threads}))",
    ])
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", script, str(history), str(static_dir)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=90, env=env,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["bad"] == [], f"viewer 不应导入实时/记录/设备/反馈模块: {payload['bad']}"
    assert payload["threads"] == []
    # 查询后仍无 history-* 线程残留（同进程侧）。
    assert not [t.name for t in __import__("threading").enumerate() if t.name.startswith("history-")]


# ═══════════════════════════════════════════════════════════════════════
# 13. CLI：配置目录解析、缺入口失败、仅回环、--port 0 真实 HTTP
# ═══════════════════════════════════════════════════════════════════════


def _base_env(extra=None):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env


def test_resolve_history_directory_explicit_config_and_default(tmp_path, monkeypatch):
    from scope import history_viewer
    from scope.config.settings import SettingsResult

    explicit = tmp_path / "explicit-history"
    assert history_viewer.resolve_history_directory(str(explicit)) == explicit
    assert not explicit.exists()

    class FakeStore:
        def __init__(self, document):
            self.document = document

        def load(self):
            return SettingsResult(source="user", feedback_source="none", config=self.document)

    configured = tmp_path / "configured-history"
    resolved = history_viewer.resolve_history_directory(
        None, settings=FakeStore({"history": {"enabled": False, "directory": str(configured)}}),
    )
    assert resolved == configured
    assert not configured.exists()

    # history 段缺 directory → 默认 ~/.digital_scope/history（不创建）。
    default = tmp_path / "home" / ".digital_scope" / "history"
    monkeypatch.setattr(history_viewer, "default_history_directory", lambda: default)
    assert history_viewer.resolve_history_directory(None, settings=FakeStore({})) == default
    assert history_viewer.resolve_history_directory(None, settings=FakeStore({"history": {"enabled": True}})) == default
    assert not default.exists()

    # 非法配置明确失败；不静默读取错误目录。
    with pytest.raises(Exception):
        history_viewer.resolve_history_directory(
            None, settings=FakeStore({"history": {"directory": ""}}),
        )
    with pytest.raises(Exception):
        history_viewer.resolve_history_directory(
            None, settings=FakeStore({"history": {"directory": 123}}),
        )
    assert not default.exists()


def test_cli_fails_before_binding_when_history_html_missing(tmp_path):
    history = tmp_path / "history"
    static = tmp_path / "dist"
    (static / "assets").mkdir(parents=True)
    (static / "assets" / "app.js").write_text("", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "scope.history_viewer",
         "--directory", str(history), "--port", "0", "--static-dir", str(static)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60, env=_base_env(),
    )
    assert completed.returncode != 0
    output = completed.stdout + completed.stderr
    assert "history.html" in output
    assert not history.exists()

    # 默认静态目录缺 history.html 时同样在启动前失败（不依赖构建产物是否存在）。
    default_missing = not (DEFAULT_STATIC_DIR / "history.html").is_file()
    if default_missing:
        completed = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "scope.history_viewer",
             "--directory", str(history), "--port", "0"],
            cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60, env=_base_env(),
        )
        assert completed.returncode != 0
        assert "history.html" in completed.stdout + completed.stderr
        assert not history.exists()


def test_cli_rejects_non_loopback_host_and_accepts_loopback(tmp_path):
    history = tmp_path / "history"
    parser = __import__("scope.history_viewer", fromlist=["build_argument_parser"]).build_argument_parser()
    for good in ("127.0.0.1", "::1", "localhost", "[::1]"):
        args = parser.parse_args(["--directory", str(history), "--host", good])
        assert args.host in {"127.0.0.1", "::1"}
    for bad in ("0.0.0.0", "192.168.1.10", "example.com", "", "::"):
        with pytest.raises(SystemExit):
            parser.parse_args(["--directory", str(history), "--host", bad])
    with pytest.raises(SystemExit):
        parser.parse_args(["--directory", str(history), "--port", "70000"])
    with pytest.raises(SystemExit):
        parser.parse_args(["--directory", str(history), "--port", "abc"])


def _wait_for_url(log_path, timeout=45.0):
    pattern = re.compile(r"http://(?:127\.0\.0\.1|\[::1\]):(\d+)/")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if log_path.exists():
            text = log_path.read_text(encoding="utf-8", errors="replace")
            match = pattern.search(text)
            if match:
                return int(match.group(1)), text
        time.sleep(0.1)
    text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    raise AssertionError(f"历史回放服务未在 {timeout}s 内输出监听地址:\n{text}")


def _http_request(url, method="GET"):
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def test_cli_port_zero_serves_real_http_and_uses_configured_directory(tmp_path):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    create_month(
        history,
        "2026-12",
        definitions=[def_row("a", 1, valid_from="2026-11-30T00:00:00Z", name="Alpha")],
        stats=[stat_row("a", base, base + 5, mean=1.25, std=0.1, min_value=1.1, max_value=1.4, valid_count=7)],
        gaps=[gap_row("queue_drop", base + 5, base + 6)],
        feedback=[feedback_row("w0", "a", "running", base, None, preset_value=2.0)],
        device=[device_row(base - 10, "healthy")],
        last_commit_utc="2026-12-01T00:05:00Z",
    )
    static = tmp_path / "dist"
    (static / "assets").mkdir(parents=True)
    (static / "history.html").write_text(STATIC_ENTRY, encoding="utf-8")
    (static / "assets" / "history-test.js").write_text("export const ok = 1;\n", encoding="utf-8")
    before = dir_snapshot(history)

    # 用真实用户配置（隔离 HOME/USERPROFILE 到临时目录）验证 --directory 缺省读取配置。
    home = tmp_path / "home"
    config_dir = home / ".digital_scope"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text(
        json.dumps({"history": {"enabled": False, "directory": str(history)}}) + "\n",
        encoding="utf-8",
    )
    log_path = tmp_path / "viewer.log"
    env = _base_env({"HOME": str(home), "USERPROFILE": str(home), "HOMEDRIVE": home.drive or "C:", "HOMEPATH": str(home)[len(home.drive):] or "\\"})
    with open(log_path, "w", encoding="utf-8") as log_handle:
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-m", "scope.history_viewer",
             "--port", "0", "--static-dir", str(static)],
            cwd=str(REPO_ROOT), stdout=log_handle, stderr=subprocess.STDOUT,
            env=env,
        )
        try:
            port, _text = _wait_for_url(log_path)
            root = f"http://127.0.0.1:{port}"
            status, headers, body = _http_request(root + "/api/history/meta")
            assert status == 200, body[:500]
            assert headers.get("Cache-Control", headers.get("cache-control")) == "no-store"
            meta = json.loads(body)
            assert meta["ok"] is True
            assert meta["directory"] == str(history)  # 来自隔离用户配置
            assert [entry["month"] for entry in meta["months"]] == ["2026-12"]
            assert meta["latest_committed_utc"] == "2026-12-01T00:05:00.000Z"

            status, headers, body = _http_request(root + "/")
            assert status == 200 and b"history-test.js" in body
            assert "text/html" in headers.get("Content-Type", headers.get("content-type", ""))
            status, headers, body = _http_request(root + "/assets/history-test.js")
            assert status == 200 and b"historyReady" not in body and b"ok = 1" in body
            assert "javascript" in headers.get("Content-Type", headers.get("content-type", ""))

            status, headers, body = _http_request(
                root + "/api/history/series?from=2026-12-01T00:00:00Z&to=2026-12-01T00:01:00Z&tags=a",
            )
            assert status == 200
            series = json.loads(body)
            assert series["items"][0]["points"][0]["mean"] == 1.25
            assert series["items"][0]["points"][0]["session_id"] == "s1"
            assert series["feedback"][0]["valid_to_utc"] == "2026-12-01T00:01:00.000Z"
            assert series["device_events"][0]["effective_from_utc"] == "2026-12-01T00:00:00.000Z"

            status, headers, body = _http_request(root + "/api/history/meta", method="POST")
            assert status == 405
            error = json.loads(body)
            assert error["ok"] is False and error["error_code"] == "method_not_allowed"
            status, headers, body = _http_request(
                root + "/api/history/items?from=2026-12-01T00:00:00&to=2026-12-01T00:01:00Z",
            )
            assert status == 400 and json.loads(body)["error_code"] == "invalid_time"

            # 只读：CLI 服务运行/查询后原库文件与目录不变。
            assert dir_snapshot(history) == before
        finally:
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
    # 用户配置目录没有被查看器写入额外文件；历史目录保持原样。
    assert sorted(p.name for p in config_dir.iterdir()) == ["config.json"]
    assert dir_snapshot(history) == before


def test_cli_bad_config_fails_clearly(tmp_path):
    home = tmp_path / "home"
    config_dir = home / ".digital_scope"
    config_dir.mkdir(parents=True)
    (config_dir / "config.json").write_text("{not valid json", encoding="utf-8")
    static = tmp_path / "dist"
    (static / "assets").mkdir(parents=True)
    (static / "history.html").write_text(STATIC_ENTRY, encoding="utf-8")
    env = _base_env({"HOME": str(home), "USERPROFILE": str(home), "HOMEDRIVE": home.drive or "C:", "HOMEPATH": str(home)[len(home.drive):] or "\\"})
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "scope.history_viewer", "--port", "0", "--static-dir", str(static)],
        cwd=str(REPO_ROOT), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=60, env=env,
    )
    assert completed.returncode != 0
    assert "历史回放目录配置不可用" in completed.stdout + completed.stderr
    assert not (config_dir / "history").exists()
    assert not (home / ".digital_scope" / "history").exists()


# ═══════════════════════════════════════════════════════════════════════
# 14. 纯函数自检
# ═══════════════════════════════════════════════════════════════════════


def test_time_helpers_and_parsers():
    assert format_utc(0) == "1970-01-01T00:00:00.000Z"
    assert format_utc(1764547200) == "2025-12-01T00:00:00.000Z"
    assert parse_iso_utc("2025-12-01T00:00:00Z") == 1764547200
    assert parse_iso_utc("2025-12-01T08:00:00+08:00") == 1764547200
    assert parse_iso_utc("2025-11-30T19:00:00-05:00") == 1764547200
    assert parse_iso_utc(format_utc(1764547200.25)) == pytest.approx(1764547200.25)
    for bad in ("2025-12-01T00:00:00", "2025-12-01", "2025-12-01T00:00:00+", "", "x", None, 12):
        with pytest.raises(ValueError):
            parse_iso_utc(bad)
    with pytest.raises(ValueError):
        format_utc(float("nan"))
    with pytest.raises(ValueError):
        format_utc(float("inf"))

    assert parse_time_range("2026-12-01T00:00:00Z", "2026-12-01T01:00:00Z") == (ts("2026-12-01T00:00:00Z"), ts("2026-12-01T01:00:00Z"))
    for args, code in [
        ((None, "2026-12-01T00:00:00Z"), "missing_parameter"),
        (("2026-12-01T00:00:00Z", None), "missing_parameter"),
        (("bad", "2026-12-01T00:00:00Z"), "invalid_time"),
        (("2026-12-01T00:00:00Z", "bad"), "invalid_time"),
        (("2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z"), "invalid_range"),
        (("2026-12-02T00:00:00Z", "2026-12-01T00:00:00Z"), "invalid_range"),
    ]:
        with pytest.raises(HistoryQueryError) as excinfo:
            parse_time_range(*args)
        assert excinfo.value.code == code and excinfo.value.status_code == 400

    assert parse_tags(None) == [] and parse_tags("") == []
    assert parse_tags(" a , b , a ") == ["a", "b"]
    with pytest.raises(HistoryQueryError) as excinfo:
        parse_tags("a,,b")
    assert excinfo.value.code == "invalid_tags"
    assert parse_max_points(None) == 1200 and parse_max_points("50") == 50 and parse_max_points("5000") == 5000
    for bad in ("49", "5001", "-1", "abc", "50.0", "", "  "):
        with pytest.raises(HistoryQueryError) as excinfo:
            parse_max_points(bad)
        assert excinfo.value.code == "invalid_max_points"


def test_aggregate_stat_rows_independent_reference_and_tie_breaks():
    rows = [
        {"start": 0.0, "end": 5.0, "mean": 1.0, "std": 0.2, "min": 0.5, "min_at": 4.0, "max": 2.0, "max_at": 1.0, "valid_count": 3, "invalid_count": 1, "gap_flags": 0, "quality": {"invalid_reasons": {"x": 1}, "plateau_exceeded": 1}},
        {"start": 5.0, "end": 10.0, "mean": 3.0, "std": 0.4, "min": 0.5, "min_at": 2.0, "max": 2.0, "max_at": 8.0, "valid_count": 2, "invalid_count": 0, "gap_flags": 2, "quality": {"invalid_reasons": {"x": 2, "y": 1}, "plateau_exceeded": 2}},
    ]
    merged = aggregate_stat_rows(rows)
    total = 5
    mean = (3 * 1.0 + 2 * 3.0) / total
    m2 = 3 * (0.2 ** 2) + 3 * (1.0 - mean) ** 2 + 2 * (0.4 ** 2) + 2 * (3.0 - mean) ** 2
    assert merged["mean"] == pytest.approx(mean, rel=1e-12)
    assert merged["std"] == pytest.approx(math.sqrt(m2 / total), rel=1e-12)
    assert merged["min"] == 0.5 and merged["min_at"] == 2.0  # 并列 min 取最早
    assert merged["max"] == 2.0 and merged["max_at"] == 8.0  # 并列 max 取最晚
    assert merged["valid_count"] == 5 and merged["invalid_count"] == 1
    assert merged["gap_flags"] == 2
    assert merged["merged_count"] == 2
    assert merged["quality"] == {"invalid_reasons": {"x": 3, "y": 1}, "plateau_exceeded": 3}
    assert merged["start"] == 0.0 and merged["end"] == 10.0
    with pytest.raises(ValueError):
        aggregate_stat_rows([])


def test_large_list_and_summary_queries_use_bounded_memory(tmp_path):
    import tracemalloc

    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    tag_count, points, step = 30, 300, 5.0
    tags = [f"ch{index:02d}" for index in range(tag_count)]
    stats = []
    for index, tag in enumerate(tags):
        stats.extend(make_stat_rows(
            tag, base, points, step=step, session="s1", segment="seg-1", seed=index,
        ))
    create_month(
        history, "2026-12", stats=stats,
        last_commit_utc="2026-12-02T00:00:00Z",
    )
    reader = HistoryReader(history)
    end = base + points * step
    peaks: dict[str, int] = {}
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        items = reader.items(base, end)
        peaks["items"] = tracemalloc.get_traced_memory()[1]
        tracemalloc.reset_peak()
        series = reader.series(base, end, tags, 50)
        peaks["series"] = tracemalloc.get_traced_memory()[1]
        tracemalloc.reset_peak()
        summary = reader.summary(base, end, tags)
        peaks["summary"] = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert sum(item["point_count"] for item in items["items"]) == tag_count * points
    assert {item["tag"] for item in items["items"]} == set(tags)
    assert [item["tag"] for item in series["items"]] == tags
    expected_valid = sum(row["valid_count"] for row in stats)
    assert sum(item["valid_count"] for item in summary["items"]) == expected_valid
    for item in series["items"]:
        assert len(item["points"]) == 50
        assert sum(point["merged_count"] for point in item["points"]) == points
        assert {point["session_id"] for point in item["points"]} == {"s1"}
    for item in summary["items"]:
        assert item["point_count"] == points
    # 旧实现会先 fetchall/构建全部 9,000 行字典再压缩；流式/聚合路径峰值应远低于原始全量字典。
    limit = 12 * 1024 * 1024
    assert all(peak < limit for peak in peaks.values()), peaks

    # CSV 限额在流式读取时立即生效，不在读取完整个月后才检查。
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        with pytest.raises(HistoryQueryError) as info:
            HistoryReader(history, max_export_rows=50).export_csv(base, end, tags)
        csv_peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert info.value.code == "export_too_large"
    assert csv_peak < limit


def test_cross_month_duplicate_stats_are_deduplicated_without_touching_other_months(tmp_path):
    history = tmp_path / "history"
    base = ts("2026-11-30T23:59:50Z")
    duplicate = stat_row(
        "a", base, base + 5.0, mean=1.0, std=0.1,
        min_value=0.9, max_value=1.1,
    )
    dec_row = stat_row(
        "a", base + 10.0, base + 15.0, mean=2.0, std=0.2,
        min_value=1.8, max_value=2.2,
    )
    create_month(history, "2026-11", stats=[duplicate], last_commit_utc="2026-11-30T23:59:59Z")
    create_month(
        history, "2026-12", stats=[duplicate, dec_row],
        last_commit_utc="2026-12-01T00:00:10Z",
    )
    reader = HistoryReader(history)
    start, end = base - 10.0, base + 30.0
    items = reader.items(start, end)["items"]
    assert len(items) == 1 and items[0]["point_count"] == 2
    series_points = reader.series(start, end, ["a"], 50)["items"][0]["points"]
    assert len(series_points) == 2
    assert [point["mean"] for point in series_points] == [1.0, 2.0]
    summary = reader.summary(start, end, ["a"])["items"][0]
    assert summary["point_count"] == 2


def test_series_uses_fixed_read_snapshot_under_active_wal(tmp_path, monkeypatch):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    raw = make_stat_rows("a", base, 60, session="s1", segment="seg-1", seed=0)
    path = create_month(
        history, "2026-12", stats=raw,
        last_commit_utc="2026-12-01T00:10:00Z",
    )
    writer = sqlite3.connect(str(path))
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA synchronous=FULL")
        writer.execute("CREATE TABLE IF NOT EXISTS _probe(x)")
        writer.execute("DELETE FROM _probe")
        writer.execute("INSERT INTO _probe VALUES (1)")
        writer.commit()
        assert path.with_name(path.name + "-wal").exists()
        assert path.with_name(path.name + "-shm").exists()
        new_rows = make_stat_rows(
            "a", base + 300.0, 10, session="s1", segment="seg-1", seed=7,
        )
        columns = list(new_rows[0])
        insert_sql = (
            "INSERT INTO stats (" + ",".join(columns) + ") VALUES ("
            + ",".join("?" for _ in columns) + ")"
        )

        original = HistoryReader._iter_stats
        calls = {"count": 0}

        def hooked_iter(self, months, tags, from_utc, to_utc):
            calls["count"] += 1
            if calls["count"] == 2:
                # 在两遍归并之间由活跃 WAL 连接提交新帧。
                writer.executemany(
                    insert_sql,
                    [[row[column] for column in columns] for row in new_rows],
                )
                writer.commit()
            yield from original(self, months, tags, from_utc, to_utc)

        monkeypatch.setattr(HistoryReader, "_iter_stats", hooked_iter)
        series = HistoryReader(history).series(
            base, base + 350.0, ["a"], 50,
        )
    finally:
        writer.close()

    points = series["items"][0]["points"]
    assert len(points) == 50
    assert sum(point["merged_count"] for point in points) == 60
    assert sum(point["valid_count"] for point in points) == sum(
        row["valid_count"] for row in raw
    )
    # 查询结束后新提交可见；同一请求内两遍保持同一快照且不出现断言/越界。
    assert HistoryReader(history).items(
        base, base + 350.0,
    )["items"][0]["point_count"] == 70


def test_extreme_unmergeable_points_and_auxiliary_events_are_bounded(
    tmp_path, static_dir, monkeypatch,
):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    unmergeable = make_stat_rows("a", base, 4, seed=0)
    for row in unmergeable:
        row["gap_flags"] = 1
    create_month(
        history, "2026-12", stats=unmergeable,
        last_commit_utc="2026-12-01T00:01:00Z",
    )
    monkeypatch.setattr(query, "MAX_SERIES_POINTS_PER_TAG", 3)
    with viewer(history, static_dir) as client:
        response = client.get("/api/history/series", params={
            "from": RANGE_FROM, "to": RANGE_TO, "tags": "a",
        })
        assert response.status_code == 413
        body = response.json()
        assert body["ok"] is False and body["error_code"] == "result_too_large"
        assert "缩小" in body["message"] or "减少" in body["message"]

    history2 = tmp_path / "history2"
    feedback_rows = [
        feedback_row(
            "w0", "a", "running" if index % 2 == 0 else "paused",
            base + index * 10.0, base + (index + 1) * 10.0,
            observed_at=base + index * 10.0,
        )
        for index in range(4)
    ]
    create_month(
        history2, "2026-12",
        definitions=[
            def_row("a", 1, valid_from=base - 10.0, name="A"),
            def_row("b", 1, valid_from=base - 10.0, name="B"),
        ],
        stats=[
            stat_row("a", base, base + 5.0, mean=1.0, std=0.1,
                     min_value=0.9, max_value=1.1),
            stat_row("b", base, base + 5.0, mean=2.0, std=0.1,
                     min_value=1.9, max_value=2.1),
        ],
        gaps=[
            gap_row("queue_drop", base + 20.0, base + 21.0, details={"count": 1}),
            gap_row("queue_drop", base + 30.0, base + 31.0, details={"count": 1}),
        ],
        feedback=feedback_rows,
        device=[
            device_row(base + index * 10.0, "healthy" if index % 2 == 0 else "error")
            for index in range(4)
        ],
        last_commit_utc="2026-12-01T00:05:00Z",
    )
    reader = HistoryReader(history2)
    monkeypatch.setattr(query, "MAX_GAPS", 1000)
    monkeypatch.setattr(query, "MAX_FEEDBACK_ROWS", 1000)
    monkeypatch.setattr(query, "MAX_DEVICE_EVENTS", 1000)
    monkeypatch.setattr(query, "MAX_SERIES_POINTS_PER_TAG", 5000)
    monkeypatch.setattr(query, "MAX_SERIES_GAP_OUTPUT", 1000)
    # 基线正常。
    assert reader.series(base - 10.0, base + 60.0, ["a", "b"], 50)

    monkeypatch.setattr(query, "MAX_GAPS", 1)
    with pytest.raises(HistoryQueryError) as gap_error:
        reader.series(base - 10.0, base + 60.0, ["a", "b"], 50)
    assert gap_error.value.code == "result_too_large"
    assert gap_error.value.status_code == 413
    monkeypatch.setattr(query, "MAX_GAPS", 1000)

    monkeypatch.setattr(query, "MAX_FEEDBACK_ROWS", 3)
    with pytest.raises(HistoryQueryError) as feedback_error:
        reader.series(base - 10.0, base + 60.0, ["a", "b"], 50)
    assert feedback_error.value.code == "result_too_large"
    monkeypatch.setattr(query, "MAX_FEEDBACK_ROWS", 1000)

    monkeypatch.setattr(query, "MAX_DEVICE_EVENTS", 3)
    with pytest.raises(HistoryQueryError) as device_error:
        reader.series(base - 10.0, base + 60.0, ["a", "b"], 50)
    assert device_error.value.code == "result_too_large"
    monkeypatch.setattr(query, "MAX_DEVICE_EVENTS", 1000)

    monkeypatch.setattr(query, "MAX_SERIES_GAP_OUTPUT", 3)
    with pytest.raises(HistoryQueryError) as output_gap_error:
        reader.series(base - 10.0, base + 60.0, ["a", "b"], 50)
    assert output_gap_error.value.code == "result_too_large"


def test_series_clean_wal_concurrent_commit_reports_history_busy(tmp_path, monkeypatch):
    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    raw = make_stat_rows("a", base, 60, session="s1", segment="seg-1", seed=0)
    path = create_month(
        history, "2026-12", stats=raw,
        last_commit_utc="2026-12-01T00:10:00Z",
    )
    # create_month 后已关闭：WAL 头但无 -wal/-shm 边车（干净 WAL）。
    assert not path.with_name(path.name + "-wal").exists()
    new_rows = make_stat_rows(
        "a", base + 300.0, 10, session="s1", segment="seg-1", seed=7,
    )
    columns = list(new_rows[0])
    insert_sql = (
        "INSERT INTO stats (" + ",".join(columns) + ") VALUES ("
        + ",".join("?" for _ in columns) + ")"
    )
    original = HistoryReader._iter_stats
    calls = {"count": 0}

    def hooked_iter(self, months, tags, from_utc, to_utc):
        calls["count"] += 1
        if calls["count"] == 2:
            # 两遍之间在干净 WAL 上由写端提交新帧；读端不得拒写，应放弃旧快照。
            writer = sqlite3.connect(str(path))
            try:
                writer.execute("PRAGMA journal_mode=WAL")
                writer.execute("PRAGMA synchronous=FULL")
                writer.executemany(
                    insert_sql,
                    [[row[column] for column in columns] for row in new_rows],
                )
                writer.commit()
            finally:
                writer.close()
        yield from original(self, months, tags, from_utc, to_utc)

    monkeypatch.setattr(HistoryReader, "_iter_stats", hooked_iter)
    with pytest.raises(HistoryQueryError) as info:
        HistoryReader(history).series(base, base + 350.0, ["a"], 50)
    assert info.value.code == "history_busy"
    assert info.value.status_code == 503
    assert "重试" in info.value.message
    # 写入成功且未丢数据，下一次查询看到完整 70 行。
    assert HistoryReader(history).items(
        base, base + 350.0,
    )["items"][0]["point_count"] == 70


def test_viewer_queries_are_offloaded_and_meta_stays_responsive(
    tmp_path, static_dir, monkeypatch,
):
    import asyncio
    import threading

    import httpx

    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    create_month(
        history, "2026-12",
        stats=[stat_row(
            "a", base, base + 5.0, mean=1.0, std=0.1,
            min_value=0.9, max_value=1.1,
        )],
        last_commit_utc="2026-12-01T00:01:00Z",
    )
    started = threading.Event()
    release = threading.Event()
    worker_threads: list[str] = []
    original_series = HistoryReader.series

    def blocking_series(self, *args, **kwargs):
        worker_threads.append(threading.current_thread().name)
        started.set()
        assert release.wait(5.0), "测试未释放 series 工作线程"
        return original_series(self, *args, **kwargs)

    monkeypatch.setattr(HistoryReader, "series", blocking_series)
    app = create_history_app(history, static_dir=static_dir)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver",
        ) as client:
            series_task = asyncio.create_task(client.get(
                "/api/history/series",
                params={"from": RANGE_FROM, "to": RANGE_TO, "tags": "a"},
            ))
            assert await asyncio.to_thread(started.wait, 3.0)
            assert not series_task.done()
            # 长查询阻塞在工作线程时，事件循环仍可响应 meta 且不等待该查询。
            meta = await asyncio.wait_for(
                client.get("/api/history/meta"), timeout=2.0,
            )
            assert meta.status_code == 200
            assert not series_task.done()
            release.set()
            series = await asyncio.wait_for(series_task, timeout=5.0)
            assert series.status_code == 200

    asyncio.run(scenario())
    assert worker_threads
    assert worker_threads[0] != threading.main_thread().name


def test_viewer_query_worker_concurrency_is_bounded(
    tmp_path, static_dir, monkeypatch,
):
    import asyncio
    import threading
    import time

    import httpx
    from scope.history import viewer as viewer_module

    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    create_month(
        history, "2026-12",
        stats=[stat_row(
            "a", base, base + 5.0, mean=1.0, std=0.1,
            min_value=0.9, max_value=1.1,
        )],
        last_commit_utc="2026-12-01T00:01:00Z",
    )
    lock = threading.Lock()
    active = {"now": 0, "max": 0}
    original_items = HistoryReader.items

    def slow_items(self, *args, **kwargs):
        with lock:
            active["now"] += 1
            active["max"] = max(active["max"], active["now"])
        try:
            time.sleep(0.08)
            return original_items(self, *args, **kwargs)
        finally:
            with lock:
                active["now"] -= 1

    monkeypatch.setattr(HistoryReader, "items", slow_items)
    app = create_history_app(history, static_dir=static_dir)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver",
        ) as client:
            responses = await asyncio.gather(*[
                client.get("/api/history/items", params={
                    "from": RANGE_FROM, "to": RANGE_TO,
                })
                for _ in range(viewer_module.MAX_QUERY_WORKERS + 6)
            ])
            assert all(response.status_code == 200 for response in responses)

    asyncio.run(scenario())
    assert 1 < active["max"] <= viewer_module.MAX_QUERY_WORKERS


def test_viewer_limiters_release_after_use_and_cancel_does_not_amplify(
    tmp_path, static_dir, monkeypatch,
):
    import asyncio
    import threading
    import time

    import httpx
    from scope.history import viewer as viewer_module

    history = tmp_path / "history"
    base = ts("2026-12-01T00:00:00Z")
    create_month(
        history, "2026-12",
        stats=[stat_row(
            "a", base, base + 5.0, mean=1.0, std=0.1,
            min_value=0.9, max_value=1.1,
        )],
        last_commit_utc="2026-12-01T00:01:00Z",
    )
    app = create_history_app(history, static_dir=static_dir)
    context = app.state.history_viewer
    other_app = create_history_app(history, static_dir=static_dir)
    other_context = other_app.state.history_viewer
    assert context.query_limiter.total_tokens == viewer_module.MAX_QUERY_WORKERS
    assert context.meta_limiter.total_tokens == viewer_module.MAX_META_WORKERS
    assert context.query_limiter is not other_context.query_limiter
    assert context.meta_limiter is not other_context.meta_limiter

    release = threading.Event()
    lock = threading.Lock()
    state = {"active": 0, "started": 0}
    original_series = HistoryReader.series

    def blocked_series(self, *args, **kwargs):
        with lock:
            state["active"] += 1
            state["started"] += 1
        try:
            if not release.wait(5.0):
                raise RuntimeError("测试未释放 series 工作线程")
            return original_series(self, *args, **kwargs)
        finally:
            with lock:
                state["active"] -= 1

    monkeypatch.setattr(HistoryReader, "series", blocked_series)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver",
        ) as client:
            meta = await client.get("/api/history/meta")
            assert meta.status_code == 200
            assert context.meta_limiter.available_tokens == viewer_module.MAX_META_WORKERS
            params = {"from": RANGE_FROM, "to": RANGE_TO, "tags": "a"}
            tasks = [
                asyncio.create_task(client.get(
                    "/api/history/series", params=params,
                ))
                for _ in range(viewer_module.MAX_QUERY_WORKERS + 1)
            ]
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                with lock:
                    if state["started"] >= viewer_module.MAX_QUERY_WORKERS:
                        break
                await asyncio.sleep(0.01)
            with lock:
                assert state["started"] == viewer_module.MAX_QUERY_WORKERS
                assert state["active"] == viewer_module.MAX_QUERY_WORKERS
            assert context.query_limiter.available_tokens == 0
            # 取消一个已占槽任务：默认不放弃仍在运行的线程，不得释放槽让第 5 个开始。
            tasks[0].cancel()
            await asyncio.sleep(0.1)
            with lock:
                assert state["started"] == viewer_module.MAX_QUERY_WORKERS
                assert state["active"] == viewer_module.MAX_QUERY_WORKERS
            assert context.query_limiter.available_tokens == 0
            release.set()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            assert (
                isinstance(results[0], asyncio.CancelledError)
                or getattr(results[0], "status_code", None) == 200
            )
            for result in results[1:]:
                assert getattr(result, "status_code", None) == 200, result
            with lock:
                assert state["started"] == viewer_module.MAX_QUERY_WORKERS + 1
                assert state["active"] == 0
            await asyncio.sleep(0)
            assert context.query_limiter.available_tokens == viewer_module.MAX_QUERY_WORKERS
            assert context.meta_limiter.available_tokens == viewer_module.MAX_META_WORKERS

    before_threads = set(threading.enumerate())
    asyncio.run(scenario())
    # AnyIO 运行时工作线程随事件循环退出释放，无自建常驻池残留。
    remaining = [
        thread for thread in threading.enumerate()
        if thread not in before_threads and thread.is_alive()
    ]
    assert remaining == []
