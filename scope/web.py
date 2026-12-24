"""Starlette HTTP / WebSocket 业务接口（V2/V3）。

本模块只做传输、序列化、显示节流与请求边界检查，不承担业务裁决：

* 业务命令直接交给共享 ``ConfigControl`` / ``MeasurementControl``，并异步等待
  原 ``concurrent.futures.Future`` 完成回执；等待超时或客户端断开只结束等待，
  绝不取消或撤回已经入队的核心命令。
* 状态只从 ``app.authoritative_state()`` 读取；WebSocket 状态事件只是“该重读了”
  的通知，不把事件载荷或浏览器草稿当作权威状态。
* 配置读写走 :class:`scope.config.settings.SettingsStore`；读取/保存都不会应用
  硬件配置或恢复反馈任务。
* 每个 WebSocket 连接独立订阅 EventBus 的有界队列，慢连接只丢失自身最新显示
  数据或关闭自身，不阻塞核心发布线程，也不向其它连接回放历史。

接口契约（字段名固定）：

* ``GET  /api/state``
* ``POST /api/device/apply``
* ``POST /api/device/test``
* ``POST /api/device/retry``
* ``PUT  /api/measurements``
* ``GET  /api/config``
* ``PUT  /api/config``
* ``POST /api/config/load``
* ``POST /api/config/restore``
* ``GET  /api/feedback``
* ``POST /api/feedback/workers``
* ``PUT  /api/feedback/workers/{worker_id}/pid``
* ``PUT  /api/feedback/workers/{worker_id}/target``
* ``POST /api/feedback/workers/{worker_id}/pause``
* ``POST /api/feedback/workers/{worker_id}/resume``
* ``DELETE /api/feedback/workers/{worker_id}``
* ``POST /api/feedback/batch``
* ``WS   /api/stream?channels=0,1&points=1000&hz=10``
* ``GET  /``（设置本地会话 cookie，并提供同源静态资源）

认证：``GET /`` 设置可读 cookie ``scope_session=<token>``（SameSite=Strict）。
写请求必须带与 cookie 一致的 ``X-Scope-Token`` 头，且若有 ``Origin`` 必须与请求
同源；WebSocket 握手要求 cookie 一致，浏览器 ``Origin`` 若存在也必须同源（无
Origin 的本地非浏览器客户端仅凭 cookie）。凭据不进入 URL、响应体或日志。
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import secrets
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, fields, is_dataclass
from enum import Enum
from functools import wraps
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import numpy as np
from starlette.applications import Starlette
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from scope.application import measurement_result_payload
from scope.config.settings import (
    ConfigError, ConfigWriteError, SettingsStore, validate_config_document,
)
from scope.io.feedback_command import command_result_dto, command_timeout_dto

logger = logging.getLogger(__name__)

__all__ = [
    "create_web_app",
    "decimate_extrema",
    "build_state_dto",
    "MAX_BODY_BYTES",
    "DEFAULT_STATIC_DIR",
]

# ── 固定契约常量 ─────────────────────────────────────────────────────────

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_STATIC_DIR = REPO_ROOT / "frontend" / "dist"

MAX_BODY_BYTES = 1024 * 1024  # 约 1MB
SESSION_COOKIE_NAME = "scope_session"
SESSION_HEADER_NAME = "X-Scope-Token"

DEFAULT_CHANNELS: tuple[int, ...] = (0, 1, 2, 3)
MAX_CHANNELS = 4
CHANNEL_MIN, CHANNEL_MAX = 0, 15
# ``points`` 是可见通道共享的总预算（按通道均分）：前端按每路通道 3000 点、
# 最多 ``MAX_CHANNELS`` 路请求，上限因此为 4 * 3000。
PER_CHANNEL_POINTS = 3000
DEFAULT_POINTS, MIN_POINTS = 1000, 50
MAX_POINTS = MAX_CHANNELS * PER_CHANNEL_POINTS
DEFAULT_HZ, MIN_HZ, MAX_HZ = 10, 1, 10

STATE_TOPICS: tuple[str, ...] = (
    "device.status", "measurement.status", "feedback.status",
)
FRAME_TOPICS: tuple[str, ...] = ("frame.raw", "frame.fitted")
WS_TOPICS: tuple[str, ...] = STATE_TOPICS + FRAME_TOPICS

# 单次 WebSocket 发送的上限；超时即认为无法保持该连接，关闭后由客户端重连取新状态。
WS_SEND_TIMEOUT_S = 3.0
# 无唤醒时的最长等待，用于检测客户端断开与到期的波形发送窗口。
WS_MAX_WAIT_S = 0.05

# 旧的 JSON 配置字段（顺序即错误信息中的展示顺序）。
ART_PARAM_KEYS: tuple[str, ...] = (
    "device_name", "ai_channels", "terminal_config", "read_timeout",
    "trigger_source", "trigger_slope", "trigger_level",
)
DEVICE_CONFIG_KEYS: tuple[str, ...] = (
    "sample_rate", "channels_enabled", "vertical_ranges",
    "channel_min_vals", "channel_max_vals", "trigger_source",
    "trigger_level", "trigger_slope", "record_length", "acquisition_mode",
)
MEASUREMENT_SPEC_FIELDS: tuple[str, ...] = (
    "tag", "channel", "start_ms", "end_ms", "feature", "semantic",
    "numerator_tag", "denominator_tag", "plateau_check",
    "plateau_abs_v", "plateau_rel",
)

# ═════════════════════════════════════════════════════════════════════════
# 通用小工具
# ═════════════════════════════════════════════════════════════════════════


def _get(obj: Any, name: str, default: Any = None) -> Any:
    """同时兼容 dataclass / 普通对象与映射的只读字段读取。"""
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        return default
    return int(value)


def _strict_int(value: Any) -> int | None:
    """严格整数（拒绝 bool / 浮点 / 字符串）；用于事件身份标识校验。"""
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        return None
    return int(value)


def _as_float(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, np.integer, np.floating)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _enum_str(value: Any) -> str:
    if isinstance(value, Enum):
        value = value.value
    if isinstance(value, str):
        return value
    return str(value)


def _json_value(value: Any, depth: int = 0) -> Any:
    """把 DTO/事件对象转成严格 JSON 可序列化的值；非有限浮点显示为 None。"""
    if depth > 64:
        return None
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, Enum):
        return _json_value(value.value, depth + 1)
    if isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, Mapping):
        return {str(key): _json_value(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item, depth + 1) for item in value]
    if is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: _json_value(getattr(value, field.name, None), depth + 1)
            for field in fields(value)
        }
    if isinstance(value, np.ndarray):
        return _json_value(value.tolist(), depth + 1)
    return str(value)


def _display_value(value: Any) -> float | None:
    """显示值转换：非有限/不可转换的值显式返回 None（绝不替换为 0）。"""
    if type(value) is float:
        return value if math.isfinite(value) else None
    if type(value) is int:
        try:
            number = float(value)
        except OverflowError:
            return None
        return number if math.isfinite(number) else None
    if isinstance(value, (bool, np.bool_)):
        return float(value)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and _finite_float(value) is not None


# ═════════════════════════════════════════════════════════════════════════
# 显示抽取（纯函数，独立于帧/运行时）
# ═════════════════════════════════════════════════════════════════════════


def decimate_extrema(values: Any, max_points: int) -> tuple[list[int], list[float | None]]:
    """保极值抽取：保留每个分桶的最小/最大极值位置（及首个非有限位置）。

    Args:
        values: 一维样本序列（list/tuple/numpy 一维数组等）。
        max_points: 输出位置数的硬上限。

    Returns:
        ``(indices, samples)``：二者等长且不超过 ``max_points``；``indices`` 为
        原样本位置升序（位置顺序），``samples`` 为对应显示值，非有限值输出
        ``None``。输入长度不超过上限时全量保留（非有限值仍为显式 ``None``）。

    Notes:
        每个分桶选取有限值的最小/最大位置与首个非有限位置（最多 3 个）；分桶
        数量按 ``max_points // 3`` 取，保证预算硬上限。剩余预算用均匀补充的
        原始位置填满，保持位置顺序。绝不修改输入数组，也绝不用于核心测量。
    """
    try:
        n = len(values)
    except TypeError as exc:
        raise TypeError("values 必须是支持 len()/下标的序列") from exc
    try:
        cap = int(max_points)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TypeError("max_points 必须是整数") from exc
    if isinstance(max_points, (float, np.floating)) and not math.isfinite(float(max_points)):
        raise ValueError("max_points 必须是有限整数")
    if cap <= 0 or n <= 0:
        return [], []
    if n <= cap:
        return list(range(n)), [_display_value(values[i]) for i in range(n)]

    # 每桶最多 3 个点（min、max、首个非有限），因此桶数 <= cap // 3 时硬上限成立。
    buckets = max(1, cap // 3)
    selected: set[int] = set()
    for bucket in range(buckets):
        start = (bucket * n) // buckets
        end = ((bucket + 1) * n) // buckets
        if end <= start:
            continue
        min_idx = max_idx = -1
        min_val: float | None = None
        max_val: float | None = None
        first_nonfinite = -1
        for idx in range(start, end):
            number = _display_value(values[idx])
            if number is None:
                if first_nonfinite < 0:
                    first_nonfinite = idx
                continue
            if min_val is None or number < min_val:
                min_val, min_idx = number, idx
            if max_val is None or number > max_val:
                max_val, max_idx = number, idx
        if min_idx >= 0:
            selected.add(min_idx)
        if max_idx >= 0:
            selected.add(max_idx)
        if first_nonfinite >= 0:
            selected.add(first_nonfinite)

    if len(selected) > cap:  # pragma: no cover - 防御性硬上限（理论不可达）
        selected = set(sorted(selected)[:cap])

    if len(selected) < cap:
        need = cap - len(selected)
        # 优先均匀补充未选中的原始位置，保持位置顺序与时间分辨率。
        step = max(1, n // (need + 1))
        idx = 0
        while idx < n and need > 0:
            if idx not in selected:
                selected.add(idx)
                need -= 1
            idx += step
        if need > 0:
            for idx in range(n):
                if idx not in selected:
                    selected.add(idx)
                    need -= 1
                    if need == 0:
                        break

    indices = sorted(selected)
    return indices, [_display_value(values[idx]) for idx in indices]


# ═════════════════════════════════════════════════════════════════════════
# 权威状态 → JSON DTO
# ═════════════════════════════════════════════════════════════════════════


def _device_dto(status: Any) -> dict:
    """DeviceStatus（或映射）→ 只读 DTO；未知时显式 known:false。"""
    if status is None:
        return {
            "known": False,
            "generation": 0,
            "source": "",
            "state": "unknown",
            "message": "",
            "config_revision": 0,
            "active": None,
            "silence_timeout_s": 0.0,
            "incident_id": "",
            "recovery_attempt": 0,
            "requires_attention": False,
            "output_allowed": False,
        }
    active = _get(status, "active", None)
    state = _enum_str(_get(status, "state", "unknown"))
    generation = _as_int(_get(status, "generation", 0), 0)
    source = _get(status, "source", "")
    source = source if isinstance(source, str) else str(source)
    output_allowed = _get(status, "output_allowed", None)
    if output_allowed is None:
        output_allowed = bool(generation > 0 and source == "art" and state == "healthy")
    return {
        "known": True,
        "generation": generation,
        "source": source,
        "state": state,
        "message": _enum_str(_get(status, "message", "")),
        "config_revision": _as_int(_get(status, "config_revision", 0), 0),
        "active": None if active is None else _json_value(active),
        "silence_timeout_s": _as_float(_get(status, "silence_timeout_s", 0.0), 0.0),
        "incident_id": _enum_str(_get(status, "incident_id", "")),
        "recovery_attempt": _as_int(_get(status, "recovery_attempt", 0), 0),
        "requires_attention": bool(_get(status, "requires_attention", False)),
        "output_allowed": bool(output_allowed),
    }


def _measurement_spec_dto(spec: Any) -> dict:
    if isinstance(spec, Mapping):
        return {name: _json_value(spec.get(name)) for name in MEASUREMENT_SPEC_FIELDS}
    if is_dataclass(spec) and not isinstance(spec, type):
        return {
            field.name: _json_value(getattr(spec, field.name, None))
            for field in fields(spec)
        }
    return {name: _json_value(getattr(spec, name, None)) for name in MEASUREMENT_SPEC_FIELDS}


def _measurement_dto(status: Any, specs: Any) -> dict:
    """MeasurementStatus + MeasurementSpec 快照 → 只读 DTO。"""
    if status is None:
        return {"known": False, "revision": 0, "specs": [], "tag_versions": {}}
    spec_items: list[dict] = []
    if specs is not None:
        try:
            for spec in specs:
                spec_items.append(_measurement_spec_dto(spec))
        except TypeError:
            spec_items = []
    raw_versions = _get(status, "tag_versions", {}) or {}
    tag_versions: dict[str, int] = {}
    try:
        items = raw_versions.items()
    except AttributeError:
        items = ()
    for tag, version in items:
        if isinstance(tag, str):
            tag_versions[tag] = _as_int(version, 0)
    return {
        "known": True,
        "revision": _as_int(_get(status, "revision", 0), 0),
        "specs": spec_items,
        "tag_versions": tag_versions,
    }


def _fitted_body(snapshot: Any, now: float) -> dict | None:
    """FittedSnapshot → DTO 主体；字段损坏/非有限时返回 None（丢弃）。"""
    if snapshot is None:
        return None
    acquired_at = _finite_float(_get(snapshot, "acquired_at"))
    sequence_num = _strict_int(_get(snapshot, "sequence_num"))
    generation = _strict_int(_get(snapshot, "device_generation"))
    revision = _strict_int(_get(snapshot, "measurement_revision"))
    if acquired_at is None or sequence_num is None or generation is None or revision is None:
        return None
    raw_source = _get(snapshot, "source", "unknown")
    source = raw_source if isinstance(raw_source, str) else str(raw_source)
    latency = _finite_float(_get(snapshot, "pipeline_latency_ms"))
    if latency is None:
        latency = 0.0

    raw_measurements = _get(snapshot, "event_measurements", None)
    measurements: dict[str, float] = {}
    if isinstance(raw_measurements, Mapping):
        for tag, value in raw_measurements.items():
            if not isinstance(tag, str):
                continue
            number = _finite_float(value)
            if number is not None:
                measurements[tag] = number

    raw_invalid = _get(snapshot, "invalid_reasons", None)
    invalid_reasons: dict[str, str] = {}
    if isinstance(raw_invalid, Mapping):
        for tag, reason in raw_invalid.items():
            if isinstance(tag, str):
                invalid_reasons[tag] = reason if isinstance(reason, str) else str(reason)

    quality = _get(snapshot, "plateau_quality", None)
    if quality is None:
        quality_dto: Any = {}
    elif isinstance(quality, Mapping):
        quality_dto = {str(tag): _json_value(value) for tag, value in quality.items()}
    else:
        quality_dto = _json_value(quality)

    return {
        "sequence_num": sequence_num,
        "source": source,
        "device_generation": generation,
        "measurement_revision": revision,
        "acquired_at": acquired_at,
        "age_s": max(0.0, float(now) - acquired_at),
        "pipeline_latency_ms": latency,
        "measurements": measurements,
        "invalid_reasons": invalid_reasons,
        "plateau_quality": quality_dto,
    }


def _fitted_dto(
    snapshot: Any, device_status: Any, measurement_status: Any, now: float,
) -> dict | None:
    """仅当快照身份与当前设备代次、测量版本都一致时才输出读数。"""
    if snapshot is None or device_status is None or measurement_status is None:
        return None
    body = _fitted_body(snapshot, now)
    if body is None:
        return None
    device_generation = _strict_int(_get(device_status, "generation"))
    measurement_revision = _strict_int(_get(measurement_status, "revision"))
    if device_generation is None or measurement_revision is None:
        return None
    if (body["device_generation"] != device_generation
            or body["measurement_revision"] != measurement_revision):
        return None
    return body


def _feedback_dto(status: Any) -> dict:
    """反馈状态 DTO；未知/损坏时 known:false，绝不默认成空闲。"""
    if status is None:
        return {"known": False}
    workers_raw = _get(status, "workers", None)
    if workers_raw is None:
        return {"known": False}
    try:
        workers = [_json_value(worker) for worker in workers_raw]
    except TypeError:
        return {"known": False}
    running_count = _strict_int(_get(status, "running_count", None))
    total_count = _strict_int(_get(status, "total_count", None))
    if running_count is None:
        running_count = sum(
            1 for worker in workers
            if isinstance(worker, Mapping) and worker.get("status") == "running"
        )
    if total_count is None:
        total_count = len(workers)
    return {
        "known": True,
        "running_count": running_count,
        "total_count": total_count,
        "workers": workers,
    }


_RESTORE_SOURCES = ("startup", "web", "none")
_RESTORE_PHASES = (
    "idle", "applying_measurements", "applying_feedback",
    "applied", "failed", "cancelled",
)


def _restore_dto(status: Any) -> dict:
    """恢复状态只读 DTO；初始/未知时显式 idle + restore_id=0（known 恒为 true）。"""
    if not isinstance(status, Mapping):
        return {
            "known": True, "restore_id": 0, "source": "none", "phase": "idle",
            "outcome": "", "message": "", "measurement_revision": None,
        }
    raw_source = status.get("source")
    source = raw_source if raw_source in _RESTORE_SOURCES else "none"
    raw_phase = status.get("phase")
    phase = raw_phase if raw_phase in _RESTORE_PHASES else "idle"
    restore_id = _strict_int(status.get("restore_id"))
    if restore_id is None or restore_id < 0:
        restore_id = 0
    raw_outcome = status.get("outcome")
    outcome = raw_outcome if isinstance(raw_outcome, str) else ""
    raw_message = status.get("message")
    message = raw_message if isinstance(raw_message, str) else ""
    revision = _strict_int(status.get("measurement_revision"))
    return {
        "known": True,
        "restore_id": restore_id,
        "source": source,
        "phase": phase,
        "outcome": outcome,
        "message": message,
        "measurement_revision": revision,
    }


_HISTORY_STATUS_DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "reason": "not_configured",
    "running": False,
    "directory": "",
    "interval_seconds": 5.0,
    "flush_interval_seconds": 600.0,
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
_HISTORY_STATUS_STRINGS = ("reason", "directory", "last_error")
_HISTORY_STATUS_NUMBERS = ("interval_seconds", "flush_interval_seconds")
_HISTORY_STATUS_INTS = (
    "consecutive_failures", "pending_records", "lost_records",
    "records_written", "batches_written",
)
_HISTORY_STATUS_TIMES = (
    "last_commit_utc", "last_attempt_utc", "pending_since_utc",
    "unsaved_from_utc", "unsaved_to_utc", "lost_from_utc", "lost_to_utc",
)


def _history_dto(status: Any) -> dict:
    """长期历史记录只读 DTO（``GET /api/state.history``）。

    兼容缺少 ``history_status`` 的旧/替身应用：缺省为禁用
    ``enabled:false, reason:"not_configured"``；字段按契约形状归一化并保证 JSON
    安全（非有限数/未知类型回退默认值）。记录器状态里的附加诊断字段原样保留。
    """
    raw = _json_value(status) if isinstance(status, Mapping) else {}
    if not isinstance(raw, dict):
        raw = {}
    result: dict[str, Any] = {}
    for key, default in _HISTORY_STATUS_DEFAULTS.items():
        value = raw.get(key, default)
        if key in ("enabled", "running"):
            result[key] = value if isinstance(value, bool) else default
        elif key in _HISTORY_STATUS_STRINGS:
            result[key] = value if isinstance(value, str) else default
        elif key in _HISTORY_STATUS_NUMBERS:
            number = _finite_float(value)
            result[key] = number if number is not None else default
        elif key in _HISTORY_STATUS_INTS:
            number = _strict_int(value)
            result[key] = number if number is not None else default
        elif key in _HISTORY_STATUS_TIMES:
            result[key] = value if (value is None or isinstance(value, str)) else None
        else:  # pragma: no cover - 契约字段均已覆盖
            result[key] = value
    # 加性诊断字段（session_id/active_segment_id/active_tags/seeded_months/
    # queue_batches/writer_running 等）原样透传，仍为 JSON 安全值。
    for key, value in raw.items():
        if key not in result:
            result[key] = value
    return result


def build_state_dto(app: Any) -> dict:
    """从 ``app.authoritative_state()`` 归并只读状态 DTO（GET /api/state 同形）。"""
    raw = app.authoritative_state()
    if raw is None:
        raw = {}
    device_status = _get(raw, "device_status", None)
    measurement_status = _get(raw, "measurement_status", None)
    measurement_specs = _get(raw, "measurement_specs", None)
    latest_fitted = _get(raw, "latest_fitted", None)
    feedback_status = _get(raw, "feedback_status", None)
    restore_status = _get(raw, "restore_status", None)
    history_status = _get(raw, "history_status", None)
    now = time.perf_counter()

    instance_id = _get(raw, "instance_id", None)
    if instance_id is None:
        instance_id = _get(app, "instance_id", "")
    mock = _get(raw, "mock", None)
    if mock is None:
        mock = _get(app, "mock", False)
    running = _get(raw, "running", None)
    if running is None:
        running = _get(app, "running", False)

    return {
        "ok": True,
        "instance_id": instance_id if isinstance(instance_id, str) else str(instance_id),
        "mock": bool(mock),
        "running": bool(running),
        "device": _device_dto(device_status),
        "measurement": _measurement_dto(measurement_status, measurement_specs),
        "latest_fitted": _fitted_dto(
            latest_fitted, device_status, measurement_status, now,
        ),
        "feedback": _feedback_dto(feedback_status),
        "restore": _restore_dto(restore_status),
        "history": _history_dto(history_status),
    }


def _state_generation(state_dto: Mapping) -> int | None:
    device = state_dto.get("device") if isinstance(state_dto, Mapping) else None
    if not isinstance(device, Mapping) or not device.get("known"):
        return None
    generation = device.get("generation")
    return generation if type(generation) is int else None


def _state_measurement_revision(state_dto: Mapping) -> int | None:
    measurement = state_dto.get("measurement") if isinstance(state_dto, Mapping) else None
    if not isinstance(measurement, Mapping) or not measurement.get("known"):
        return None
    revision = measurement.get("revision")
    return revision if type(revision) is int else None


# ═════════════════════════════════════════════════════════════════════════
# 鉴权 / 同源检查
# ═════════════════════════════════════════════════════════════════════════


def _same_secret(actual: Any, expected: str) -> bool:
    if not isinstance(actual, str) or not actual:
        return False
    try:
        return hmac.compare_digest(actual.encode("utf-8"), expected.encode("utf-8"))
    except (UnicodeError, TypeError):  # pragma: no cover - 防御
        return False


def _normalized_port(parsed: Any, scheme: str) -> int | None:
    if parsed.port is not None:
        return parsed.port
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return None


def _origin_matches(origin: str, scheme: str, host: str) -> bool:
    """Origin 是否与请求 scheme + Host 同源（严格 scheme/host/port 比较）。"""
    if not isinstance(origin, str) or not origin or not isinstance(host, str) or not host:
        return False
    try:
        parsed = urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    try:
        origin_host = parsed.hostname
        origin_port = _normalized_port(parsed, parsed.scheme)
        expected = urlsplit(f"//{host}")
        host_name = expected.hostname
        host_port = _normalized_port(expected, scheme)
    except ValueError:
        return False
    if not origin_host or not host_name:
        return False
    return (
        parsed.scheme == scheme
        and origin_host.lower() == host_name.lower()
        and origin_port is not None
        and host_port is not None
        and origin_port == host_port
    )


def _request_origin_ok(connection: Any, *, request_scheme: str) -> bool:
    """检查 Origin（若存在）是否同源；无 Origin 的本地客户端由令牌兜底。"""
    origin_values = connection.headers.getlist("origin")
    if not origin_values:
        return True
    if len(origin_values) != 1:
        return False
    origin = origin_values[0]
    if not isinstance(origin, str) or not origin.strip():
        return False
    host_values = connection.headers.getlist("host")
    if len(host_values) != 1:
        return False
    scheme = "https" if request_scheme in ("https", "wss") else "http"
    return _origin_matches(origin.strip(), scheme, host_values[0].strip())


def _write_guard(request: Request, token: str) -> JSONResponse | None:
    """写请求：校验 Origin（若有）、cookie 与 X-Scope-Token 一致。"""
    if not _request_origin_ok(request, request_scheme=request.url.scheme):
        return _error(403, "forbidden", "写请求的 Origin 与当前服务不同源")
    header_values = request.headers.getlist(SESSION_HEADER_NAME.lower())
    if len(header_values) != 1:
        return _error(403, "forbidden", "写请求缺少有效的本地会话令牌")
    header_token = header_values[0]
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not (_same_secret(cookie_token, token) and _same_secret(header_token, token)):
        return _error(403, "forbidden", "写请求的本地会话令牌无效或已过期，请刷新页面")
    return None


def _websocket_origin_ok(websocket: WebSocket) -> bool:
    """WebSocket：浏览器 Origin 若存在必须同源；无 Origin 的本地客户端允许。"""
    return _request_origin_ok(websocket, request_scheme=websocket.url.scheme)


# ═════════════════════════════════════════════════════════════════════════
# HTTP 错误 / 响应
# ═════════════════════════════════════════════════════════════════════════


class _RequestError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _json_response(content: Mapping[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        content, status_code=status_code,
        headers={"Cache-Control": "no-store"},
    )


def _error(status_code: int, code: str, message: str, **extra: Any) -> JSONResponse:
    payload: dict[str, Any] = {
        "ok": False, "error_code": code, "message": message,
    }
    payload.update(extra)
    return _json_response(payload, status_code)


def _require_exact_keys(obj: Mapping[str, Any], expected: tuple[str, ...] | set[str], path: str) -> None:
    expected_set = set(expected)
    actual = set(obj.keys())
    if actual == expected_set:
        return
    missing = sorted(expected_set - actual)
    unknown = sorted(actual - expected_set)
    details: list[str] = []
    if missing:
        details.append("缺少字段 " + ", ".join(missing))
    if unknown:
        details.append("未知字段 " + ", ".join(unknown))
    raise _RequestError(400, "invalid_request", f"{path} 字段不符（" + "；".join(details) + "）")


async def _read_json_object(request: Request, *, max_bytes: int = MAX_BODY_BYTES) -> dict:
    """流式读取并严格解析 JSON 对象；超长 → 413，畸形/非对象 → 400。"""
    content_length_values = request.headers.getlist("content-length")
    if len(content_length_values) > 1:
        raise _RequestError(400, "invalid_request", "重复的 Content-Length")
    if content_length_values:
        try:
            declared = int(content_length_values[0].strip())
        except (TypeError, ValueError):
            raise _RequestError(400, "invalid_request", "Content-Length 无效") from None
        if declared < 0:
            raise _RequestError(400, "invalid_request", "Content-Length 无效")
        if declared > max_bytes:
            raise _RequestError(
                413, "payload_too_large", f"请求体超过 {max_bytes} 字节上限",
            )

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise _RequestError(
                413, "payload_too_large", f"请求体超过 {max_bytes} 字节上限",
            )
        chunks.append(chunk)
    body = b"".join(chunks)
    if not body:
        raise _RequestError(400, "invalid_json", "请求体不能为空，需为 JSON 对象")
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        raise _RequestError(400, "invalid_json", "请求体必须是 UTF-8 编码的 JSON") from None

    def _reject_constant(token: str) -> None:
        raise ValueError(f"不允许的 JSON 常量 {token}")

    def _parse_float(token: str) -> float:
        number = float(token)
        if not math.isfinite(number):
            raise ValueError("数值必须是有限数")
        return number

    try:
        parsed = json.loads(
            text, parse_constant=_reject_constant, parse_float=_parse_float,
        )
    except (ValueError, RecursionError) as exc:
        raise _RequestError(400, "invalid_json", f"JSON 无效: {exc}") from None
    if not isinstance(parsed, dict):
        raise _RequestError(400, "invalid_request", "JSON 顶层必须是对象")
    return parsed


def _http_endpoint(handler):
    """统一捕获请求错误并记录未预期异常（不把堆栈/凭据返回给客户端）。"""

    @wraps(handler)
    async def endpoint(request: Request):
        try:
            return await handler(request)
        except _RequestError as exc:
            return _error(exc.status_code, exc.code, exc.message)
        except ConfigError as exc:
            return _error(400, "config_invalid", str(exc))
        except Exception:
            logger.exception("处理 %s %s 时发生异常", request.method, request.url.path)
            return _error(500, "internal_error", "服务器内部错误")

    return endpoint


# ═════════════════════════════════════════════════════════════════════════
# 请求体解析：设备 apply / 测量 specs
# ═════════════════════════════════════════════════════════════════════════


_ART_FIELD_KINDS: dict[str, str] = {
    "device_name": "str",
    "ai_channels": "str",
    "terminal_config": "str",
    "read_timeout": "number",
    "trigger_source": "str",
    "trigger_slope": "str",
    "trigger_level": "number",
}
_DEVICE_FIELD_KINDS: dict[str, str] = {
    "sample_rate": "number",
    "channels_enabled": "int_list",
    "vertical_ranges": "number_list",
    "channel_min_vals": "number_list",
    "channel_max_vals": "number_list",
    "trigger_source": "int",
    "trigger_level": "number",
    "trigger_slope": "str",
    "record_length": "int",
    "acquisition_mode": "str",
}


def _validate_field_kind(value: Any, kind: str) -> bool:
    if kind == "str":
        return isinstance(value, str)
    if kind == "number":
        return _is_finite_number(value)
    if kind == "int":
        return type(value) is int
    if kind == "bool":
        return type(value) is bool
    if kind == "int_list":
        return isinstance(value, list) and all(type(item) is int for item in value)
    if kind == "number_list":
        return isinstance(value, list) and all(_is_finite_number(item) for item in value)
    return False


def _validate_fields(obj: Mapping[str, Any], kinds: Mapping[str, str], path: str) -> None:
    for key, kind in kinds.items():
        if key not in obj:
            continue
        value = obj[key]
        if not _validate_field_kind(value, kind):
            expected = {
                "str": "字符串", "number": "有限数", "int": "整数", "bool": "布尔值",
                "int_list": "整数数组", "number_list": "有限数数组",
            }[kind]
            raise _RequestError(400, "invalid_request", f"{path}.{key} 必须是{expected}")


def _parse_device_apply(body: dict) -> tuple[dict, Any]:
    """严格校验 POST /api/device/apply 结构/类型并构造 DeviceConfig。"""
    _require_exact_keys(body, ("art_params", "device_config"), "请求体")
    art = body["art_params"]
    cfg_raw = body["device_config"]
    if not isinstance(art, dict):
        raise _RequestError(400, "invalid_request", "art_params 必须是对象")
    if not isinstance(cfg_raw, dict):
        raise _RequestError(400, "invalid_request", "device_config 必须是对象")
    _require_exact_keys(art, ART_PARAM_KEYS, "art_params")
    _require_exact_keys(cfg_raw, DEVICE_CONFIG_KEYS, "device_config")
    _validate_fields(art, _ART_FIELD_KINDS, "art_params")
    _validate_fields(cfg_raw, _DEVICE_FIELD_KINDS, "device_config")

    from scope.hardware.device import DeviceConfig

    try:
        config = DeviceConfig(
            sample_rate=cfg_raw["sample_rate"],
            channels_enabled=list(cfg_raw["channels_enabled"]),
            vertical_ranges=list(cfg_raw["vertical_ranges"]),
            channel_min_vals=list(cfg_raw["channel_min_vals"]),
            channel_max_vals=list(cfg_raw["channel_max_vals"]),
            trigger_source=cfg_raw["trigger_source"],
            trigger_level=cfg_raw["trigger_level"],
            trigger_slope=cfg_raw["trigger_slope"],
            record_length=cfg_raw["record_length"],
            acquisition_mode=cfg_raw["acquisition_mode"],
        )
    except (TypeError, ValueError) as exc:
        raise _RequestError(400, "invalid_request", f"device_config 无效: {exc}") from None
    art_params = {key: art[key] for key in ART_PARAM_KEYS}
    return art_params, config


def _parse_measurement_specs(specs_raw: Any) -> list[Any]:
    if not isinstance(specs_raw, list):
        raise _RequestError(400, "invalid_request", "specs 必须是数组")
    from scope.runtime.measurement_spec import MeasurementSpec

    allowed = set(MEASUREMENT_SPEC_FIELDS)
    string_fields = ("tag", "feature", "semantic", "numerator_tag", "denominator_tag")
    number_fields = ("start_ms", "end_ms", "plateau_abs_v", "plateau_rel")
    specs: list[Any] = []
    for index, item in enumerate(specs_raw):
        path = f"specs[{index}]"
        if not isinstance(item, dict):
            raise _RequestError(400, "invalid_request", f"{path} 必须是对象")
        unknown = sorted(set(item.keys()) - allowed)
        if unknown:
            raise _RequestError(
                400, "invalid_request", f"{path} 含未知字段 " + ", ".join(unknown),
            )
        for key in string_fields:
            if key in item and not isinstance(item[key], str):
                raise _RequestError(400, "invalid_request", f"{path}.{key} 必须是字符串")
        if "channel" in item and type(item["channel"]) is not int:
            raise _RequestError(400, "invalid_request", f"{path}.channel 必须是整数")
        for key in number_fields:
            if key in item and not _is_finite_number(item[key]):
                raise _RequestError(400, "invalid_request", f"{path}.{key} 必须是有限数")
        if "plateau_check" in item and type(item["plateau_check"]) is not bool:
            raise _RequestError(400, "invalid_request", f"{path}.plateau_check 必须是布尔值")
        try:
            spec = MeasurementSpec(**{key: item[key] for key in item})
        except (TypeError, ValueError, OverflowError) as exc:
            raise _RequestError(
                400, "invalid_request", f"{path} 不是有效的 MeasurementSpec: {exc}",
            ) from None
        specs.append(spec)
    return specs


# ── 反馈请求体解析（结构/类型边界；业务合法性由 FeedbackManager 裁决） ──

PID_CONFIG_FIELDS: tuple[str, ...] = (
    "preset_value", "kp", "ki", "kd", "i_limit", "output_limit",
    "window_size", "deadband", "max_error_ratio", "trend_window",
)
_PID_NUMBER_FIELDS: tuple[str, ...] = (
    "preset_value", "kp", "ki", "kd", "i_limit", "output_limit",
    "deadband", "max_error_ratio",
)
_PID_INT_FIELDS: tuple[str, ...] = ("window_size", "trend_window")
_TARGET_FIELD_KINDS: dict[str, dict[str, str]] = {
    "Ad9910Target": {
        "ip": "str", "port": "int", "device_id": "int", "profile": "int",
    },
    "RtmqTarget": {
        "ip": "str", "port": "int", "card_index": "int", "sbg_channel": "int",
    },
    "DACTarget": {
        "ip": "str", "port": "int", "scale": "number",
    },
}


def _parse_pid_config(raw: Any, path: str) -> Any:
    """严格校验 PidConfig 的 10 字段结构并构造对象；业务规则由 Manager 复核。"""
    if not isinstance(raw, dict):
        raise _RequestError(400, "invalid_request", f"{path} 必须是对象")
    _require_exact_keys(raw, PID_CONFIG_FIELDS, path)
    for key in _PID_NUMBER_FIELDS:
        if not _is_finite_number(raw[key]):
            raise _RequestError(400, "invalid_request", f"{path}.{key} 必须是有限数")
    for key in _PID_INT_FIELDS:
        if type(raw[key]) is not int:
            raise _RequestError(400, "invalid_request", f"{path}.{key} 必须是整数")
    from scope.runtime.pid_controller import PidConfig

    try:
        return PidConfig(**{key: raw[key] for key in PID_CONFIG_FIELDS})
    except (TypeError, ValueError, OverflowError) as exc:
        raise _RequestError(400, "invalid_request", f"{path} 无效: {exc}") from None


def _validate_target_payload(raw: Any, path: str) -> dict | None:
    """严格校验 target_to_dict 结构（或显式 null）；IP/端口范围等由 Manager 裁决。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise _RequestError(400, "invalid_request", f"{path} 必须是对象或 null")
    target_type = raw.get("type")
    if target_type not in _TARGET_FIELD_KINDS:
        raise _RequestError(
            400, "invalid_request",
            f"{path}.type 必须是 Ad9910Target/RtmqTarget/DACTarget 之一",
        )
    kinds = _TARGET_FIELD_KINDS[target_type]
    allowed = {"type", *kinds.keys()}
    unknown = sorted(set(raw.keys()) - allowed)
    if unknown:
        raise _RequestError(
            400, "invalid_request", f"{path} 含未知字段 " + ", ".join(unknown),
        )
    if "ip" not in raw:
        raise _RequestError(400, "invalid_request", f"{path} 缺少字段 ip")
    if target_type in ("Ad9910Target", "RtmqTarget") and "port" not in raw:
        raise _RequestError(400, "invalid_request", f"{path} 缺少字段 port")
    for key, kind in kinds.items():
        if key not in raw:
            continue
        value = raw[key]
        if kind == "str" and not isinstance(value, str):
            raise _RequestError(400, "invalid_request", f"{path}.{key} 必须是字符串")
        if kind == "int" and type(value) is not int:
            raise _RequestError(400, "invalid_request", f"{path}.{key} 必须是整数")
        if kind == "number" and not _is_finite_number(value):
            raise _RequestError(400, "invalid_request", f"{path}.{key} 必须是有限数")
    return {key: raw[key] for key in raw}


def _parse_feedback_add_body(body: dict) -> tuple[str, dict]:
    _require_exact_keys(
        body, ("worker_id", "measurement_key", "pid_config", "target"), "请求体",
    )
    for key in ("worker_id", "measurement_key"):
        if not isinstance(body[key], str):
            raise _RequestError(400, "invalid_request", f"{key} 必须是字符串")
    pid_raw = body["pid_config"]
    _parse_pid_config(pid_raw, "pid_config")  # 结构/类型边界
    target = _validate_target_payload(body["target"], "target")
    document = {
        "worker_id": body["worker_id"],
        "measurement_key": body["measurement_key"],
        "pid_config": {key: pid_raw[key] for key in PID_CONFIG_FIELDS},
        "target": target,
    }
    return body["worker_id"], document


def _parse_expected_pid_revision(body: dict) -> int:
    revision = body["expected_pid_revision"]
    if type(revision) is not int or revision < 0:
        raise _RequestError(
            400, "invalid_request", "expected_pid_revision 必须是非负整数",
        )
    return revision


def _feedback_error_dto(
    action: str, worker_id: str, error_code: str, message: str,
) -> dict:
    return {
        "ok": False,
        "action": action,
        "worker_id": worker_id,
        "request_id": "",
        "change_id": 0,
        "error_code": error_code,
        "message": message,
    }


async def _wait_feedback_command(context: _WebContext, action: str, worker_id: str, **kwargs: Any) -> JSONResponse:
    """经共享 FeedbackControl 提交并异步等待原 completion；绝不取消核心 Future。"""
    app = context.app
    control = getattr(app, "feedback_control", None)
    if control is None:
        return _json_response(
            _feedback_error_dto(action, worker_id, "unavailable", "反馈控制入口不可用，命令未提交"),
            503,
        )
    submitter = getattr(app, "submit_feedback_command", None)
    cancel_pending = getattr(app, "cancel_pending_restore", None)
    try:
        if callable(submitter):
            command = submitter(action, worker_id, **kwargs)
        else:
            # 仅兼容没有恢复编排的替身 app：先取消未投递恢复，再提交命令。
            if callable(cancel_pending):
                cancel_pending("已开始手动反馈操作，未投递的旧恢复已取消。")
            command = control.submit(action, worker_id, **kwargs)
    except Exception:
        logger.exception("提交反馈命令失败 action=%s worker_id=%s", action, worker_id)
        return _error(500, "internal_error", "提交反馈命令失败")

    try:
        result = await _await_completion(command.completion, context.action_timeout_s)
    except asyncio.TimeoutError:
        return _json_response(command_timeout_dto(command), 504)
    except Exception:
        logger.exception(
            "等待反馈命令 #%s 完成回执异常", _get(command, "change_id", "?"),
        )
        return _error(500, "internal_error", "等待反馈命令完成回执时发生异常")
    dto = command_result_dto(command, result)
    if not dto["ok"] and dto["error_code"] in ("queue_full", "service_stopping"):
        return _json_response(dto, 503)
    return _json_response(dto, 200)


# ═════════════════════════════════════════════════════════════════════════
# 完成回执等待（不取消核心 Future）
# ═════════════════════════════════════════════════════════════════════════


async def _await_completion(completion: Any, timeout: float) -> Any:
    """异步等待核心 concurrent Future；超时/取消只结束等待，不取消核心。

    ``asyncio.wrap_future`` 在 asyncio Future 被取消时会尝试 cancel 底层
    concurrent Future；这里用 ``asyncio.shield`` 包住 wrap 结果，等待方被
    ``wait_for`` 超时或请求任务被取消时，内层包装与核心 Future 都保持原样。
    """
    wrapped = asyncio.wrap_future(completion)
    return await asyncio.wait_for(asyncio.shield(wrapped), timeout=timeout)


def _device_result_response(result: Any) -> JSONResponse:
    outcome = _get(result, "outcome", "")
    status_obj = _get(result, "status", None)
    payload: dict[str, Any] = {
        "ok": bool(_get(result, "ok", False)),
        "request_id": _get(result, "request_id", ""),
        "change_id": _as_int(_get(result, "change_id", 0), 0),
        "action": _get(result, "action", ""),
        "outcome": outcome,
        "message": _get(result, "message", ""),
        "status": None if status_obj is None else _device_dto(status_obj),
    }
    if outcome in ("shutdown", "unavailable"):
        payload["error_code"] = outcome
        return _json_response(payload, 503)
    return _json_response(payload, 200)


def _measurement_result_response(result: Any) -> JSONResponse:
    payload = measurement_result_payload(result)
    if payload["outcome"] in ("shutdown", "unavailable"):
        return _json_response(payload, 503)
    return _json_response(payload, 200)


def _wait_timeout_response(change: Any, *, what: str) -> JSONResponse:
    return _json_response({
        "ok": False,
        "outcome": "unknown",
        "error_code": "wait_timeout",
        "message": (
            f"等待{what}完成回执超时；核心仍在后台执行或结果尚未回执，结果未知。"
            "请重新读取当前状态，不要自动重试。"
        ),
        "request_id": _get(change, "request_id", ""),
        "change_id": _as_int(_get(change, "change_id", 0), 0),
    }, 504)


# ═════════════════════════════════════════════════════════════════════════
# HTTP 路由实现
# ═════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class _WebContext:
    app: Any
    settings: Any
    token: str
    action_timeout_s: float
    index_path: Path
    static_dir: Path


def _context(connection: Any) -> _WebContext:
    context = getattr(connection.app.state, "scope_web", None)
    if context is None:  # pragma: no cover - 装配错误
        raise RuntimeError("Web 上下文未初始化")
    return context


@_http_endpoint
async def _api_state(request: Request) -> JSONResponse:
    context = _context(request)
    return _json_response(build_state_dto(context.app))


async def _submit_device_command(
    context: _WebContext, art_params: dict, device_config: Any, *,
    action: str, what: str,
) -> JSONResponse:
    control = getattr(context.app, "config_control", None)
    if control is None:
        return _error(
            503, "unavailable", "设备控制入口不可用，命令未提交", outcome="unavailable",
        )
    try:
        change = control.submit(art_params, device_config, action=action)
    except Exception:
        logger.exception("提交设备命令失败 action=%s", action)
        return _error(500, "internal_error", "提交设备命令失败")

    try:
        result = await _await_completion(change.completion, context.action_timeout_s)
    except asyncio.TimeoutError:
        return _wait_timeout_response(change, what=what)
    except Exception:
        logger.exception(
            "等待设备命令 #%s 完成回执异常", _get(change, "change_id", "?"),
        )
        return _error(500, "internal_error", "等待设备命令完成回执时发生异常")
    return _device_result_response(result)


@_http_endpoint
async def _api_device_apply(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    art_params, device_config = _parse_device_apply(body)
    return await _submit_device_command(
        context, art_params, device_config, action="apply", what="设备配置",
    )


@_http_endpoint
async def _api_device_test(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    art_params, device_config = _parse_device_apply(body)
    return await _submit_device_command(
        context, art_params, device_config, action="test", what="设备通讯测试",
    )


@_http_endpoint
async def _api_device_retry(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    _require_exact_keys(body, (), "请求体")
    from scope.hardware.device import DeviceConfig

    # retry 不读取任何页面草稿：空参数 + 默认 DeviceConfig；由 DeviceManager
    # 使用最后已生效配置执行，因此首次 apply 前/无故障上下文会被核心拒绝。
    return await _submit_device_command(
        context, {}, DeviceConfig(), action="retry", what="设备重试",
    )


@_http_endpoint
async def _api_measurements(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    _require_exact_keys(body, ("specs",), "请求体")
    specs = _parse_measurement_specs(body["specs"])

    control = getattr(context.app, "measurement_control", None)
    if control is None:
        return _error(
            503, "unavailable", "测量控制入口不可用，命令未提交", outcome="unavailable",
        )
    try:
        change = control.submit(specs, source="web")
    except Exception:
        logger.exception("提交测量规格命令失败")
        return _error(500, "internal_error", "提交测量规格命令失败")

    try:
        result = await _await_completion(change.completion, context.action_timeout_s)
    except asyncio.TimeoutError:
        return _wait_timeout_response(change, what="测量规格")
    except Exception:
        logger.exception(
            "等待测量命令 #%s 完成回执异常", _get(change, "change_id", "?"),
        )
        return _error(500, "internal_error", "等待测量规格完成回执时发生异常")
    return _measurement_result_response(result)


@_http_endpoint
async def _api_get_config(request: Request) -> JSONResponse:
    context = _context(request)
    try:
        loaded = await asyncio.to_thread(context.settings.load)
    except ConfigError as exc:
        logger.warning("读取配置失败，用户/默认配置文件可能损坏: %s", exc)
        return _error(500, "config_invalid", f"读取配置失败: {exc}")
    except OSError as exc:
        logger.exception("读取配置失败")
        return _error(500, "config_read_failed", "读取配置失败")
    loaded_config = _get(loaded, "config", None)
    if not isinstance(loaded_config, dict):
        logger.error("配置读取结果缺少 config 对象")
        return _error(500, "config_invalid", "配置读取结果缺少 config 对象")
    return _json_response({
        "ok": True,
        "source": _get(loaded, "source", "missing"),
        "feedback_source": _get(loaded, "feedback_source", "none"),
        "config": loaded_config,
    })


@_http_endpoint
async def _api_put_config(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    _require_exact_keys(body, ("config",), "请求体")
    doc = body["config"]
    if not isinstance(doc, dict):
        raise _RequestError(400, "config_invalid", "config 必须是 JSON 对象")
    try:
        saved = await asyncio.to_thread(context.settings.save, doc)
    except ConfigError as exc:
        logger.warning("拒绝保存无效配置: %s", exc)
        return _error(400, "config_invalid", str(exc))
    except ConfigWriteError as exc:
        logger.exception("保存用户配置失败，旧配置保持不变")
        return _error(500, "config_write_failed", "保存配置失败，旧配置保持不变")
    except OSError as exc:
        logger.exception("保存用户配置失败，旧配置保持不变")
        return _error(500, "config_write_failed", "保存配置失败，旧配置保持不变")
    saved_config = _get(saved, "config", None)
    if not isinstance(saved_config, dict):
        logger.error("配置保存结果缺少 config 对象")
        return _error(500, "internal_error", "保存配置后未得到有效文档")
    saved_feedback_source = _get(saved, "feedback_source", None)
    if not isinstance(saved_feedback_source, str):
        saved_feedback_source = (
            "user" if "feedback_workers" in saved_config else "none"
        )
    return _json_response({
        "ok": True,
        "source": _get(saved, "source", "user") or "user",
        # 含 resolved feedback_workers 的当前来源；没有该段时为 "none"。
        "feedback_source": saved_feedback_source,
        "config": saved_config,
    })


@_http_endpoint
async def _api_config_load(request: Request) -> JSONResponse:
    """POST /api/config/load：校验页面提交的外来配置文档并返回规范化副本。

    只做边界校验（结构/类型/长度）；不写配置文件、不应用设备/测量/反馈，
    也不读取磁盘。回填草稿与后续自动 apply/restore 由页面显式发起。
    """
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    _require_exact_keys(body, ("config",), "请求体")
    doc = body["config"]
    if not isinstance(doc, dict):
        raise _RequestError(400, "config_invalid", "config 必须是 JSON 对象")
    try:
        loaded = await asyncio.to_thread(validate_config_document, doc)
    except ConfigError as exc:
        logger.warning("拒绝加载无效配置文档: %s", exc)
        return _error(400, "config_invalid", str(exc))
    return _json_response({
        "ok": True,
        "source": "file",
        # 文件中的反馈段随草稿一起使用；没有该段时不回退用户/项目默认。
        "feedback_source": "file" if "feedback_workers" in loaded else "none",
        "config": loaded,
    })


@_http_endpoint
async def _api_get_feedback(request: Request) -> JSONResponse:
    """GET /api/feedback：从 Manager 权威 worker 对象读取完整编辑数据。"""
    context = _context(request)
    app = context.app
    reader = getattr(app, "feedback_workers", None)
    if not callable(reader):
        return _error(503, "unavailable", "反馈查询服务不可用")
    try:
        snapshot = await reader()
    except Exception:
        logger.exception("读取反馈任务失败")
        return _error(500, "internal_error", "读取反馈任务失败")
    if not isinstance(snapshot, Mapping):
        return _error(500, "internal_error", "反馈任务快照无效")
    workers_raw = snapshot.get("workers")
    if not isinstance(workers_raw, list):
        return _error(500, "internal_error", "反馈任务快照缺少 workers 数组")
    workers = [_json_value(worker) for worker in workers_raw]
    running_count = _strict_int(snapshot.get("running_count"))
    if running_count is None:
        running_count = sum(
            1 for worker in workers
            if isinstance(worker, Mapping) and worker.get("status") == "running"
        )
    total_count = _strict_int(snapshot.get("total_count"))
    if total_count is None:
        total_count = len(workers)
    return _json_response({
        "ok": True,
        "workers": workers,
        "running_count": running_count,
        "total_count": total_count,
    })


@_http_endpoint
async def _api_feedback_add(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    worker_id, document = _parse_feedback_add_body(body)
    return await _wait_feedback_command(
        context, "add", worker_id, raw_config=document,
    )


@_http_endpoint
async def _api_feedback_update_pid(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    worker_id = request.path_params.get("worker_id", "")
    body = await _read_json_object(request)
    _require_exact_keys(body, ("pid_config", "expected_pid_revision"), "请求体")
    pid_config = _parse_pid_config(body["pid_config"], "pid_config")
    revision = _parse_expected_pid_revision(body)
    return await _wait_feedback_command(
        context, "update_pid", worker_id,
        pid_config=pid_config, expected_pid_revision=revision,
    )


@_http_endpoint
async def _api_feedback_update_target(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    worker_id = request.path_params.get("worker_id", "")
    body = await _read_json_object(request)
    _require_exact_keys(body, ("target", "expected_pid_revision"), "请求体")
    target = _validate_target_payload(body["target"], "target")
    revision = _parse_expected_pid_revision(body)
    return await _wait_feedback_command(
        context, "update_target", worker_id,
        target=target, expected_pid_revision=revision,
    )


@_http_endpoint
async def _api_feedback_pause(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    worker_id = request.path_params.get("worker_id", "")
    body = await _read_json_object(request)
    _require_exact_keys(body, (), "请求体")
    return await _wait_feedback_command(context, "pause", worker_id)


@_http_endpoint
async def _api_feedback_resume(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    worker_id = request.path_params.get("worker_id", "")
    body = await _read_json_object(request)
    _require_exact_keys(body, (), "请求体")
    return await _wait_feedback_command(context, "resume", worker_id)


@_http_endpoint
async def _api_feedback_remove(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    worker_id = request.path_params.get("worker_id", "")
    return await _wait_feedback_command(context, "remove", worker_id)


@_http_endpoint
async def _api_feedback_batch(request: Request) -> JSONResponse:
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    _require_exact_keys(body, ("configs", "expected_measurement_revision"), "请求体")
    configs = body["configs"]
    if not isinstance(configs, list):
        raise _RequestError(400, "invalid_request", "configs 必须是数组")
    revision = body["expected_measurement_revision"]
    if type(revision) is not int or revision < 0:
        raise _RequestError(
            400, "invalid_request", "expected_measurement_revision 必须是非负整数",
        )
    return await _wait_feedback_command(
        context, "load_batch", "web",
        config_list=configs, expected_measurement_revision=revision,
    )


@_http_endpoint
async def _api_config_restore(request: Request) -> JSONResponse:
    """显式恢复：完整测量快照 applied 后才按实际 revision 提交反馈批次。"""
    context = _context(request)
    forbidden = _write_guard(request, context.token)
    if forbidden is not None:
        return forbidden
    body = await _read_json_object(request)
    _require_exact_keys(body, ("config", "restore_feedback"), "请求体")
    if type(body["restore_feedback"]) is not bool:
        raise _RequestError(400, "invalid_request", "restore_feedback 必须是布尔值")
    doc = body["config"]
    if not isinstance(doc, dict):
        raise _RequestError(400, "config_invalid", "config 必须是 JSON 对象")
    # 结构/类型/有限数校验；业务合法性由测量/反馈核心整组裁决。
    validate_config_document(doc)
    app = context.app
    starter = getattr(app, "start_restore", None)
    if not callable(starter):
        return _error(503, "unavailable", "恢复服务不可用，未提交恢复", outcome="unavailable")
    try:
        op = starter(doc, restore_feedback=body["restore_feedback"], source="web")
    except RuntimeError as exc:
        return _error(503, "unavailable", f"恢复服务不可用，未提交恢复：{exc}", outcome="unavailable")
    except Exception:
        logger.exception("提交配置恢复失败")
        return _error(500, "internal_error", "提交配置恢复失败")
    try:
        result = await _await_completion(op.completion, context.action_timeout_s)
    except asyncio.TimeoutError:
        expire = getattr(app, "expire_restore", None)
        expired = None
        if callable(expire):
            try:
                expired = expire(
                    op.restore_id,
                    "等待恢复完成回执超时，结果未知；未恢复反馈。请读取当前状态，不要自动重试。",
                )
            except Exception:
                logger.exception("超时后取消未投递恢复失败 restore_id=%s", op.restore_id)
        if isinstance(expired, Mapping):
            payload = dict(expired)
            payload["outcome"] = "unknown"
            payload["error_code"] = "wait_timeout"
            return _json_response(payload, 504)
        return _json_response({
            "ok": False,
            "restore_id": op.restore_id,
            "outcome": "unknown",
            "error_code": "wait_timeout",
            "message": (
                "等待恢复完成回执超时；核心仍在后台执行或结果尚未回执，结果未知。"
                "请重新读取当前状态，不要自动重试。"
            ),
            "measurement_revision": None,
            "measurement": None,
            "feedback": None,
        }, 504)
    except Exception:
        logger.exception("等待配置恢复 #%s 完成回执异常", op.restore_id)
        return _error(500, "internal_error", "等待配置恢复完成回执时发生异常")
    if not isinstance(result, Mapping):
        return _error(500, "internal_error", "配置恢复回执无效")
    payload = dict(result)
    if payload.get("outcome") == "unknown":
        payload.setdefault("error_code", "wait_timeout")
        return _json_response(payload, 504)
    return _json_response(payload, 200)


async def _serve_index(request: Request) -> Any:
    context = _context(request)
    try:
        response = FileResponse(
            context.index_path,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
    except Exception:  # pragma: no cover - 文件在运行中被删除
        logger.exception("读取前端入口文件失败: %s", context.index_path)
        return _error(500, "static_unavailable", "前端入口文件不可用")
    # 可读 cookie（前端从 document.cookie 读取）供写请求的 X-Scope-Token 使用；
    # SameSite=Strict 防止跨站请求携带；不设置 HttpOnly，凭据不进入 URL/日志。
    response.headers.append(
        "set-cookie",
        f"{SESSION_COOKIE_NAME}={context.token}; Path=/; SameSite=Strict",
    )
    return response


async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    status_code = int(getattr(exc, "status_code", 500))
    if status_code == 404:
        code, message = "not_found", "请求的资源不存在"
    elif status_code == 405:
        code, message = "method_not_allowed", "请求方法不允许"
    else:
        code, message = "http_error", str(getattr(exc, "detail", "请求失败"))
    response = _error(status_code, code, message)
    headers = getattr(exc, "headers", None) or {}
    for key, value in headers.items():
        response.headers[key] = value
    return response


async def _handle_unexpected_exception(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("未处理的服务异常: %s %s", request.method, request.url.path)
    return _error(500, "internal_error", "服务器内部错误")


# ═════════════════════════════════════════════════════════════════════════
# WebSocket 显示流
# ═════════════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class _StreamParams:
    channels: tuple[int, ...]
    points: int
    hz: int


class _StreamParamError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _parse_int_param(raw: str, *, name: str, code: str, minimum: int, maximum: int) -> int:
    text = raw.strip()
    if not text or not all("0" <= ch <= "9" for ch in text):
        raise _StreamParamError(code, f"{name} 必须是 {minimum}..{maximum} 的十进制整数")
    try:
        number = int(text, 10)
    except ValueError:
        raise _StreamParamError(code, f"{name} 必须是 {minimum}..{maximum} 的整数") from None
    if not minimum <= number <= maximum:
        raise _StreamParamError(code, f"{name} 超出范围 {minimum}..{maximum}")
    return number


def _parse_stream_params(query_params: Any) -> _StreamParams:
    """解析并校验 WS 查询参数；只接受 channels/points/hz。"""
    for key in query_params.keys():
        if key not in ("channels", "points", "hz"):
            raise _StreamParamError("invalid_query", f"不支持的查询参数: {key}")

    channel_values = query_params.getlist("channels")
    if not channel_values:
        channels = DEFAULT_CHANNELS
    else:
        if len(channel_values) != 1:
            raise _StreamParamError("invalid_channels", "channels 只能出现一次，格式如 0,1")
        raw_channels = channel_values[0].strip()
        if not raw_channels:
            raise _StreamParamError("invalid_channels", "channels 不能为空")
        tokens = raw_channels.split(",")
        parsed_channels: list[int] = []
        for token in tokens:
            text = token.strip()
            if not text or not all("0" <= ch <= "9" for ch in text):
                raise _StreamParamError(
                    "invalid_channels", "channels 必须是逗号分隔的通道整数（0..15）",
                )
            try:
                number = int(text, 10)
            except ValueError:
                raise _StreamParamError("invalid_channels", "channels 含无效整数") from None
            if not CHANNEL_MIN <= number <= CHANNEL_MAX:
                raise _StreamParamError("invalid_channels", "通道必须在 0..15 范围内")
            parsed_channels.append(number)
        if not parsed_channels:
            raise _StreamParamError("invalid_channels", "至少需要选择 1 个通道")
        if len(parsed_channels) > MAX_CHANNELS:
            raise _StreamParamError("invalid_channels", f"最多只能选择 {MAX_CHANNELS} 个通道")
        if len(set(parsed_channels)) != len(parsed_channels):
            raise _StreamParamError("invalid_channels", "channels 不允许重复通道")
        channels = tuple(parsed_channels)

    points_values = query_params.getlist("points")
    if not points_values:
        points = DEFAULT_POINTS
    elif len(points_values) != 1:
        raise _StreamParamError("invalid_points", "points 只能出现一次")
    else:
        points = _parse_int_param(
            points_values[0], name="points", code="invalid_points",
            minimum=MIN_POINTS, maximum=MAX_POINTS,
        )

    hz_values = query_params.getlist("hz")
    if not hz_values:
        hz = DEFAULT_HZ
    elif len(hz_values) != 1:
        raise _StreamParamError("invalid_hz", "hz 只能出现一次")
    else:
        hz = _parse_int_param(
            hz_values[0], name="hz", code="invalid_hz",
            minimum=MIN_HZ, maximum=MAX_HZ,
        )
    return _StreamParams(channels=channels, points=points, hz=hz)


def _frame_generation(frame: Any) -> int | None:
    """从原始帧读取严格整数代次；畸形帧返回 None。"""
    return _strict_int(_get(frame, "device_generation", None))


def _frame_to_array(frame: Any) -> np.ndarray | None:
    """只读校验并取得二维样本数组；不修改 RawFrame。"""
    raw_data = _get(frame, "data", None)
    if raw_data is None:
        return None
    try:
        data = np.asarray(raw_data)
    except Exception:
        return None
    if data.ndim != 2 or data.shape[0] < 1 or data.shape[1] < 1:
        return None
    return data


def _frame_identity(frame: Any) -> tuple[int, int, float, float, str] | None:
    """校验帧关键字段，返回 (generation, sequence_num, sample_rate, timestamp, source)。"""
    generation = _strict_int(_get(frame, "device_generation", None))
    sequence_num = _strict_int(_get(frame, "sequence_num", None))
    sample_rate = _finite_float(_get(frame, "sample_rate", None))
    timestamp = _finite_float(_get(frame, "timestamp", None))
    if generation is None or sequence_num is None or sample_rate is None or timestamp is None:
        return None
    if sample_rate <= 0:
        return None
    raw_source = _get(frame, "source", "unknown")
    source = raw_source if isinstance(raw_source, str) else str(raw_source)
    return generation, sequence_num, sample_rate, timestamp, source


def _build_waveform_payload(
    frame: Any, params: _StreamParams, now: float,
) -> dict | None:
    """把原始帧按可见通道抽取为共享时间轴的显示载荷（不修改帧）。

    多通道共享同一 ``time_ms``：各可用通道按均分预算独立抽取极值位置，再取
    位置并集（总数不超过 ``points``），因此任一通道的窄尖峰都不会因为其它
    通道的极值位置而丢失；每个通道统一输出并集位置上的值，非有限 → None。
    请求但帧中不存在的通道输出等长 null 数组，显式表示缺失。
    """
    identity = _frame_identity(frame)
    if identity is None:
        return None
    generation, sequence_num, sample_rate, timestamp, source = identity
    if _frame_generation(frame) != generation:  # pragma: no cover - 防御
        return None
    data = _frame_to_array(frame)
    if data is None:
        return None
    n_channels, n_samples = int(data.shape[0]), int(data.shape[1])

    available: list[int] = [ch for ch in params.channels if 0 <= ch < n_channels]
    if not available:
        return None

    point_budget = int(params.points)
    if len(available) == 1:
        budgets = [point_budget]
    else:
        base = max(1, point_budget // len(available))
        budgets = [base] * len(available)
        remainder = point_budget - base * len(available)
        for index in range(max(0, remainder)):
            budgets[index % len(available)] += 1

    rows: dict[int, list[Any]] = {}
    selected: set[int] = set()
    for channel, budget in zip(available, budgets):
        try:
            raw_row = data[channel]
            row = raw_row.tolist() if hasattr(raw_row, "tolist") else list(raw_row)
        except Exception:
            continue
        rows[channel] = row
        indices, _ = decimate_extrema(row, budget)
        selected.update(indices)

    if not rows:
        return None
    union = sorted(selected)
    time_ms = [float(index) * 1000.0 / sample_rate for index in union]
    channels_payload: list[dict] = []
    for channel in params.channels:
        row = rows.get(channel)
        if row is None:
            values = [None] * len(union)
        else:
            values = [
                _display_value(row[index]) if index < len(row) else None
                for index in union
            ]
        channels_payload.append({"channel": int(channel), "values": values})

    return {
        "source": source,
        "device_generation": generation,
        "sequence_num": sequence_num,
        "sample_rate": sample_rate,
        "n_samples": n_samples,
        "points": len(union),
        "age_s": max(0.0, float(now) - timestamp),
        "time_ms": time_ms,
        "channels": channels_payload,
    }


def _fitted_payload(
    item: Any, generation: int | None, revision: int | None, now: float,
) -> dict | None:
    """校验 frame.fitted 事件并与当前代次/版本配对；不匹配/损坏 → None。"""
    if generation is None or revision is None:
        return None
    body = _fitted_body(item, now)
    if body is None:
        return None
    if body["device_generation"] != generation or body["measurement_revision"] != revision:
        return None
    return body


def _state_event_is_current(topic: str, item: Any, state_dto: Mapping) -> bool:
    """状态事件仅作为重读通知：载荷类型/身份损坏或过旧时丢弃。"""
    if topic == "device.status":
        generation = _strict_int(_get(item, "generation", None))
        if generation is None:
            return False
        current_generation = _state_generation(state_dto)
        return current_generation is None or generation >= current_generation
    if topic == "measurement.status":
        revision = _strict_int(_get(item, "revision", None))
        if revision is None:
            return False
        raw_versions = _get(item, "tag_versions", {})
        if raw_versions is not None and not isinstance(raw_versions, Mapping):
            return False
        current_revision = _state_measurement_revision(state_dto)
        return current_revision is None or revision >= current_revision
    if topic == "feedback.status":
        workers = _get(item, "workers", None)
        if not isinstance(workers, (list, tuple)):
            return False
        for worker in workers:
            if not (isinstance(worker, Mapping) or is_dataclass(worker) or hasattr(worker, "worker_id")):
                return False
        return True
    return False


async def _ws_send_json(websocket: WebSocket, payload: Mapping[str, Any]) -> None:
    """发送 JSON 文本；超过发送上限抛出 TimeoutError 由调用方关闭连接。"""
    text = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    await asyncio.wait_for(websocket.send_text(text), timeout=WS_SEND_TIMEOUT_S)


async def _ws_send_error_and_close(
    websocket: WebSocket, code: str, message: str, *, close_code: int = 1008,
) -> None:
    try:
        await _ws_send_json(websocket, {"type": "error", "data": {"code": code, "message": message}})
    except BaseException:
        pass
    try:
        await asyncio.wait_for(websocket.close(code=close_code, reason=code[:100]), timeout=1.0)
    except BaseException:
        pass


async def _ws_receive_until_disconnect(websocket: WebSocket) -> None:
    """读侧监视：及时感知客户端断开（后台忽略客户端发来的任何消息）。"""
    try:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
    except (WebSocketDisconnect, RuntimeError):
        return
    except asyncio.CancelledError:
        raise
    except Exception:
        return


class _WakeCoalescer:
    """把后台发布合并成每条连接至多一个待执行的唤醒回调。

    EventBus 的显示队列本身有界；这个对象保护另一端：高频发布不能无限堆积
    ``call_soon_threadsafe`` 回调。``notify`` 可在任意线程调用，只有事件循环
    尚未收到通知时才安排一次回调；回调先把标记清掉再唤醒等待者。
    """

    def __init__(self, loop: asyncio.AbstractEventLoop, wakeup: asyncio.Event):
        self._loop = loop
        self._wakeup = wakeup
        self._lock = threading.Lock()
        self._scheduled = False

    def notify(self, _item: Any = None) -> None:
        with self._lock:
            if self._scheduled:
                return
            self._scheduled = True
        try:
            self._loop.call_soon_threadsafe(self._deliver)
        except RuntimeError:
            # 循环已关闭：不留下永久置位的标记。
            with self._lock:
                self._scheduled = False

    def _deliver(self) -> None:
        with self._lock:
            self._scheduled = False
        self._wakeup.set()


async def _cleanup_ws(
    websocket: WebSocket,
    bus: Any,
    queues: dict[str, Any],
    receiver_task: asyncio.Task | None,
    close_code: int,
    close_reason: str,
) -> None:
    """只清理本连接的队列/任务；绝不触碰 app 或其它连接。"""
    # 先同步退订，保证即便后续 await 被取消也不会泄漏订阅。
    for topic, queue in queues.items():
        try:
            bus.unsubscribe(topic, queue)
        except Exception:
            logger.exception("WebSocket 退订 topic %s 失败", topic)
    queues.clear()
    if receiver_task is not None:
        if not receiver_task.done():
            receiver_task.cancel()
        try:
            await asyncio.gather(receiver_task, return_exceptions=True)
        except BaseException:
            pass
    try:
        if getattr(websocket, "application_state", None) != WebSocketState.DISCONNECTED:
            await asyncio.wait_for(
                websocket.close(code=close_code, reason=close_reason or None), timeout=1.0,
            )
    except BaseException:
        pass


async def _ws_stream(websocket: WebSocket) -> None:
    """WS /api/stream：先鉴权，再订阅，后读取权威状态并持续推送最新显示。"""
    context = _context(websocket)
    # 1) 握手鉴权（未 accept 前关闭，不建立会话）。
    if not _same_secret(websocket.cookies.get(SESSION_COOKIE_NAME), context.token):
        try:
            await websocket.close(code=1008, reason="unauthorized")
        except Exception:
            pass
        return
    if not _websocket_origin_ok(websocket):
        try:
            await websocket.close(code=1008, reason="forbidden origin")
        except Exception:
            pass
        return
    await websocket.accept()

    # 2) 校验订阅参数；畸形/越界在 accept 后发送 error 并以 1008 关闭。
    try:
        params = _parse_stream_params(websocket.query_params)
    except _StreamParamError as exc:
        await _ws_send_error_and_close(websocket, exc.code, exc.message, close_code=1008)
        return

    bus = getattr(context.app, "event_bus", None)
    if bus is None:
        await _ws_send_error_and_close(
            websocket, "service_unavailable", "实时数据服务不可用", close_code=1011,
        )
        return

    loop = asyncio.get_running_loop()
    wakeup = asyncio.Event()
    wakeup_signal = _WakeCoalescer(loop, wakeup)

    queues: dict[str, Any] = {}
    try:
        # 3) 先订阅全部显示 topic，再读取权威状态，避免状态与订阅之间的漏变更。
        for topic in WS_TOPICS:
            queues[topic] = bus.subscribe(topic, on_publish=wakeup_signal.notify)
    except Exception:
        logger.exception("WebSocket 订阅事件总线失败")
        await _cleanup_ws(websocket, bus, queues, None, 1011, "subscribe failed")
        return

    receiver_task: asyncio.Task | None = None
    close_code, close_reason = 1000, ""
    try:
        receiver_task = asyncio.create_task(
            _ws_receive_until_disconnect(websocket), name="scope-web-ws-receiver",
        )
        initial_state = build_state_dto(context.app)
        await _ws_send_json(websocket, {"type": "state", "data": initial_state})

        last_generation = _state_generation(initial_state)
        next_waveform_at = 0.0
        pending_raw: Any = None

        def _note_generation(generation: int | None) -> None:
            nonlocal last_generation, pending_raw, next_waveform_at
            if generation != last_generation:
                last_generation = generation
                pending_raw = None  # 旧代次帧/待发波形立即丢弃
                next_waveform_at = 0.0

        while not receiver_task.done():
            wakeup.clear()
            fresh_state: dict | None = None

            def _fresh() -> dict:
                nonlocal fresh_state
                if fresh_state is None:
                    fresh_state = build_state_dto(context.app)
                return fresh_state

            # 取出本轮到期的全部事件；每类只保留最新状态/最新原始帧。
            state_events: list[tuple[str, Any]] = []
            for topic in STATE_TOPICS:
                queue = queues[topic]
                while True:
                    item = queue.get_nowait()
                    if item is None:
                        break
                    state_events.append((topic, item))

            raw_items: list[Any] = []
            queue = queues["frame.raw"]
            while True:
                item = queue.get_nowait()
                if item is None:
                    break
                raw_items.append(item)

            fitted_items: list[Any] = []
            queue = queues["frame.fitted"]
            while True:
                item = queue.get_nowait()
                if item is None:
                    break
                fitted_items.append(item)

            # 状态变化合并后发完整 state（从权威对象重读，不转发事件载荷）。
            if state_events:
                snapshot = _fresh()
                if any(
                    _state_event_is_current(topic, item, snapshot)
                    for topic, item in state_events
                ):
                    await _ws_send_json(websocket, {"type": "state", "data": snapshot})
                    _note_generation(_state_generation(snapshot))

            # 原始帧：只保留与当前设备代次一致的最新有效帧，按 hz 限速。
            if raw_items:
                snapshot = _fresh()
                current_generation = _state_generation(snapshot)
                _note_generation(current_generation)
                for raw in raw_items:
                    if current_generation is None:
                        continue
                    if _frame_generation(raw) != current_generation:
                        continue  # 旧代次/损坏帧（无法解析代次）直接丢弃
                    pending_raw = raw

            if pending_raw is not None and loop.time() >= next_waveform_at:
                candidate = pending_raw
                snapshot = _fresh()
                _note_generation(_state_generation(snapshot))
                if pending_raw is candidate and _frame_generation(candidate) == last_generation:
                    pending_raw = None
                    # 抽取/显示值转换是逐帧 CPU 工作：放到线程池，避免占用 Web 事件循环
                    # （核心采集/测量/反馈各自在独立线程，不受显示处理影响）。
                    payload = await asyncio.to_thread(
                        _build_waveform_payload, candidate, params, time.perf_counter(),
                    )
                    if payload is not None:
                        await _ws_send_json(websocket, {"type": "waveform", "data": payload})
                        next_waveform_at = loop.time() + 1.0 / params.hz

            # 测量结果：仅发与当前代次 + 当前测量版本都匹配的快照。
            if fitted_items:
                snapshot = _fresh()
                generation = _state_generation(snapshot)
                revision = _state_measurement_revision(snapshot)
                _note_generation(generation)
                for item in fitted_items:
                    payload = _fitted_payload(item, generation, revision, time.perf_counter())
                    if payload is None:
                        continue  # 旧代次/旧测量版本/损坏事件
                    await _ws_send_json(websocket, {"type": "measurement", "data": payload})

            if receiver_task.done():
                break
            timeout = WS_MAX_WAIT_S
            if pending_raw is not None:
                timeout = min(timeout, max(0.0, next_waveform_at - loop.time()))
            if timeout <= 0:
                await asyncio.sleep(0)
            else:
                try:
                    await asyncio.wait_for(wakeup.wait(), timeout=timeout)
                except asyncio.TimeoutError:
                    pass
    except asyncio.TimeoutError:
        logger.warning("WebSocket 发送超时，关闭连接；重连后将重新读取当前状态")
        close_code, close_reason = 1011, "send timeout"
    except WebSocketDisconnect:
        close_code, close_reason = 1000, ""
    except asyncio.CancelledError:
        close_code, close_reason = 1001, ""
        raise
    except Exception:
        logger.exception("WebSocket 处理异常，关闭连接")
        close_code, close_reason = 1011, "internal error"
    finally:
        await _cleanup_ws(websocket, bus, queues, receiver_task, close_code, close_reason)


# ═════════════════════════════════════════════════════════════════════════
# 应用装配
# ═════════════════════════════════════════════════════════════════════════


def _validate_session_token(token: Any) -> str:
    """会话令牌必须是安全的本地 ASCII 可见字符（可安全放入 cookie/头）。"""
    if not isinstance(token, str) or not token:
        raise ValueError("session_token 必须是非空字符串")
    if len(token) > 512:
        raise ValueError("session_token 过长")
    for ch in token:
        if not (0x21 <= ord(ch) <= 0x7E) or ch in ';,\\"':
            raise ValueError("session_token 只能包含 ASCII 可见字符，且不能含 ; , \\ \"")
    return token


def create_web_app(
    app: Any,
    *,
    static_dir: str | Path | None = None,
    settings: Any = None,
    action_timeout_s: float = 10.0,
    session_token: str | None = None,
) -> Starlette:
    """构造同源业务 HTTP/WS 应用（同步；不启动任何线程/设备/采集）。

    Args:
        app: ``ScopeApplication``（或具备相同权威状态/Control/EventBus 接口的对象）。
        static_dir: 前端构建目录；默认仓库 ``frontend/dist``。
        settings: 配置读写对象；默认 ``SettingsStore()``。
        action_timeout_s: 等待核心 completion 的秒数；超时返回 504 且不取消核心命令。
        session_token: 注入的本地会话令牌；默认每个 Web app 实例随机生成。
    """
    if app is None:
        raise ValueError("app 不能为空")
    resolved_static = Path(
        static_dir if static_dir is not None else DEFAULT_STATIC_DIR,
    ).expanduser()
    try:
        resolved_static = resolved_static.resolve()
    except OSError as exc:
        raise RuntimeError(f"无法解析前端构建目录 {resolved_static}: {exc}") from exc
    index_path = resolved_static / "index.html"
    if not resolved_static.is_dir():
        raise RuntimeError(
            f"前端构建资源目录不存在: {resolved_static}；"
            "请先在 frontend 目录执行 npm run build 生成构建产物"
        )
    if not index_path.is_file():
        raise RuntimeError(
            f"前端构建资源缺失: {index_path} 不存在；"
            "请先在 frontend 目录执行 npm run build 生成构建产物后重试"
        )

    if isinstance(action_timeout_s, bool) or not isinstance(action_timeout_s, (int, float)):
        raise TypeError("action_timeout_s 必须是正数")
    timeout = float(action_timeout_s)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("action_timeout_s 必须是有限正数")
    if settings is None:
        # 让 Web 与应用共用同一 store（当应用注入了 settings 时），避免读写分离。
        app_settings = getattr(app, "settings", None)
        settings = app_settings if app_settings is not None else SettingsStore()
    if not callable(getattr(settings, "load", None)) or not callable(getattr(settings, "save", None)):
        raise TypeError("settings 必须提供 load() 与 save(doc)")

    token = secrets.token_urlsafe(32) if session_token is None else session_token
    token = _validate_session_token(token)

    context = _WebContext(
        app=app,
        settings=settings,
        token=token,
        action_timeout_s=timeout,
        index_path=index_path,
        static_dir=resolved_static,
    )

    routes = [
        Route("/", _serve_index, methods=["GET"]),
        Route("/index.html", _serve_index, methods=["GET"]),
        Route("/api/state", _api_state, methods=["GET"]),
        Route("/api/device/apply", _api_device_apply, methods=["POST"]),
        Route("/api/device/test", _api_device_test, methods=["POST"]),
        Route("/api/device/retry", _api_device_retry, methods=["POST"]),
        Route("/api/measurements", _api_measurements, methods=["PUT"]),
        Route("/api/config", _api_get_config, methods=["GET"]),
        Route("/api/config", _api_put_config, methods=["PUT"]),
        Route("/api/config/load", _api_config_load, methods=["POST"]),
        Route("/api/config/restore", _api_config_restore, methods=["POST"]),
        Route("/api/feedback", _api_get_feedback, methods=["GET"]),
        Route("/api/feedback/workers", _api_feedback_add, methods=["POST"]),
        Route(
            "/api/feedback/workers/{worker_id}/pid",
            _api_feedback_update_pid, methods=["PUT"],
        ),
        Route(
            "/api/feedback/workers/{worker_id}/target",
            _api_feedback_update_target, methods=["PUT"],
        ),
        Route(
            "/api/feedback/workers/{worker_id}/pause",
            _api_feedback_pause, methods=["POST"],
        ),
        Route(
            "/api/feedback/workers/{worker_id}/resume",
            _api_feedback_resume, methods=["POST"],
        ),
        Route(
            "/api/feedback/workers/{worker_id}",
            _api_feedback_remove, methods=["DELETE"],
        ),
        Route("/api/feedback/batch", _api_feedback_batch, methods=["POST"]),
        WebSocketRoute("/api/stream", _ws_stream),
        Mount(
            "/",
            app=StaticFiles(directory=str(resolved_static), html=True, check_dir=True),
            name="static",
        ),
    ]
    web_app = Starlette(
        routes=routes,
        exception_handlers={
            StarletteHTTPException: _handle_http_exception,
            Exception: _handle_unexpected_exception,
        },
    )
    web_app.state.scope_web = context
    return web_app
