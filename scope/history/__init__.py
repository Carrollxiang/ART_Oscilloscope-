"""长期测量记录（写入侧）。

包级导入保持轻量：只暴露名称映射，实际模块按访问懒加载。
独立回放（``scope.history_viewer`` / ``scope.history.query``）只导入 ``query``，
不会因为本 ``__init__`` 牵连记录器、EventBus 或实时应用模块。
"""

from __future__ import annotations

import importlib
from typing import Any

_LAZY: dict[str, tuple[str, str]] = {
    # 配置
    "HistoryConfig": ("scope.history.config", "HistoryConfig"),
    "default_history_directory": ("scope.history.config", "default_history_directory"),
    "history_config_from_document": ("scope.history.config", "history_config_from_document"),
    "load_history_config": ("scope.history.config", "load_history_config"),
    "coerce_history_config": ("scope.history.config", "coerce_history_config"),
    "validate_history_section": ("scope.history.config", "validate_history_section"),
    "DEFAULT_HISTORY_INTERVAL_SECONDS": ("scope.history.config", "DEFAULT_HISTORY_INTERVAL_SECONDS"),
    "DEFAULT_HISTORY_FLUSH_SECONDS": ("scope.history.config", "DEFAULT_HISTORY_FLUSH_SECONDS"),
    # schema
    "SCHEMA_VERSION": ("scope.history.schema", "SCHEMA_VERSION"),
    "GAP_QUEUE_DROP": ("scope.history.schema", "GAP_QUEUE_DROP"),
    "GAP_SEQUENCE_GAP": ("scope.history.schema", "GAP_SEQUENCE_GAP"),
    "GAP_ACQUISITION_INTERRUPT": ("scope.history.schema", "GAP_ACQUISITION_INTERRUPT"),
    "GAP_NO_SAMPLES": ("scope.history.schema", "GAP_NO_SAMPLES"),
    "GAP_UNKNOWN_DEFINITION": ("scope.history.schema", "GAP_UNKNOWN_DEFINITION"),
    "GAP_CLOCK_JUMP": ("scope.history.schema", "GAP_CLOCK_JUMP"),
    "GAP_KINDS": ("scope.history.schema", "GAP_KINDS"),
    "GAP_KIND_FLAGS": ("scope.history.schema", "GAP_KIND_FLAGS"),
    "DDL": ("scope.history.schema", "DDL"),
    "month_key": ("scope.history.schema", "month_key"),
    "month_bounds": ("scope.history.schema", "month_bounds"),
    "month_bounds_for_utc": ("scope.history.schema", "month_bounds_for_utc"),
    "db_filename": ("scope.history.schema", "db_filename"),
    "db_path": ("scope.history.schema", "db_path"),
    "parse_db_filename": ("scope.history.schema", "parse_db_filename"),
    "utc_to_iso": ("scope.history.schema", "utc_to_iso"),
    "iso_to_utc": ("scope.history.schema", "iso_to_utc"),
    # 写入实现
    "HistoryStore": ("scope.history.store", "HistoryStore"),
    "HistoryBatch": ("scope.history.store", "HistoryBatch"),
    "MonthSeed": ("scope.history.store", "MonthSeed"),
    "HistoryRecorder": ("scope.history.recorder", "HistoryRecorder"),
    "disabled_history_status": ("scope.history.recorder", "disabled_history_status"),
}

__all__ = sorted(_LAZY)


def __getattr__(name: str) -> Any:
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = importlib.import_module(target[0])
    value = getattr(module, target[1])
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY))
