"""历史记录配置：解析、校验与默认值。

本模块只处理配置数据，不读取用户配置、不创建目录、不连接设备。
``default_history_directory()`` 在**调用时**解析 ``~/.digital_scope/history``，
模块导入阶段不访问 home 目录。
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from scope.config.settings import ConfigError, validate_config_document

__all__ = [
    "HistoryConfig",
    "DEFAULT_HISTORY_INTERVAL_SECONDS",
    "DEFAULT_HISTORY_FLUSH_SECONDS",
    "MIN_HISTORY_INTERVAL_SECONDS",
    "MAX_HISTORY_INTERVAL_SECONDS",
    "MIN_HISTORY_FLUSH_SECONDS",
    "MAX_HISTORY_FLUSH_SECONDS",
    "default_history_directory",
    "validate_history_section",
    "history_config_from_document",
    "load_history_config",
    "coerce_history_config",
]

DEFAULT_HISTORY_INTERVAL_SECONDS = 5.0
DEFAULT_HISTORY_FLUSH_SECONDS = 600.0
# 支持范围同时约束极端周期造成的无界在线缓存/磁盘事务；保留小数与互不整除配置。
MIN_HISTORY_INTERVAL_SECONDS = 0.05
MAX_HISTORY_INTERVAL_SECONDS = 3600.0
MIN_HISTORY_FLUSH_SECONDS = 0.02
MAX_HISTORY_FLUSH_SECONDS = 86400.0

_PERIOD_KEYS = ("interval_seconds", "flush_interval_seconds")
_PERIOD_RANGES = {
    "interval_seconds": (MIN_HISTORY_INTERVAL_SECONDS, MAX_HISTORY_INTERVAL_SECONDS),
    "flush_interval_seconds": (MIN_HISTORY_FLUSH_SECONDS, MAX_HISTORY_FLUSH_SECONDS),
}
_DOCUMENT_TOP_KEYS = ("channels", "device", "measurements", "feedback_workers", "history")


def default_history_directory() -> Path:
    """默认历史库目录（仅计算路径，不创建目录）。"""
    return Path.home() / ".digital_scope" / "history"


def _is_positive_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return False
    return math.isfinite(number) and number > 0


def validate_history_section(value: Any, path: str = "history") -> None:
    """校验配置文档中的 ``history`` 段；未知字段保留且不解释。"""
    if not isinstance(value, dict):
        raise ConfigError(f"{path} 必须是对象")
    if "enabled" in value and type(value["enabled"]) is not bool:
        raise ConfigError(f"{path}.enabled 必须是布尔值")
    if "directory" in value:
        directory = value["directory"]
        if not isinstance(directory, str) or not directory.strip():
            raise ConfigError(f"{path}.directory 必须是非空字符串")
    for key in _PERIOD_KEYS:
        if key not in value:
            continue
        number = value[key]
        if not _is_positive_number(number):
            raise ConfigError(f"{path}.{key} 必须是正的有限数")
        low, high = _PERIOD_RANGES[key]
        if not low <= float(number) <= high:
            raise ConfigError(
                f"{path}.{key} 必须在 {low:g}..{high:g} 秒范围内",
            )


@dataclass(frozen=True)
class HistoryConfig:
    """历史记录配置（不可变、已规范化）。

    ``directory`` 在构造时展开 ``~`` 并转成绝对路径字符串；构造不会创建目录。
    """

    enabled: bool = True
    directory: str | None = None
    interval_seconds: float = DEFAULT_HISTORY_INTERVAL_SECONDS
    flush_interval_seconds: float = DEFAULT_HISTORY_FLUSH_SECONDS

    def __post_init__(self) -> None:
        if type(self.enabled) is not bool:
            raise ConfigError("history.enabled 必须是布尔值")
        directory = self.directory
        if directory is None:
            directory = str(default_history_directory())
        elif not isinstance(directory, (str, os.PathLike)):
            raise ConfigError("history.directory 必须是非空字符串")
        else:
            directory = os.fspath(directory)
            if not isinstance(directory, str) or not directory.strip():
                raise ConfigError("history.directory 必须是非空字符串")
        expanded = os.path.abspath(os.path.expanduser(directory))
        object.__setattr__(self, "directory", expanded)
        for key in _PERIOD_KEYS:
            value = getattr(self, key)
            if not _is_positive_number(value):
                raise ConfigError(f"history.{key} 必须是正的有限数")
            low, high = _PERIOD_RANGES[key]
            if not low <= float(value) <= high:
                raise ConfigError(
                    f"history.{key} 必须在 {low:g}..{high:g} 秒范围内",
                )
            object.__setattr__(self, key, float(value))

    def as_dict(self) -> dict[str, Any]:
        """JSON 安全的配置视图（用于日志/状态，不是草稿保存）。"""
        return {
            "enabled": self.enabled,
            "directory": self.directory,
            "interval_seconds": self.interval_seconds,
            "flush_interval_seconds": self.flush_interval_seconds,
        }


def history_config_from_document(document: Mapping[str, Any] | None) -> HistoryConfig:
    """从完整配置文档取 ``history`` 段；缺失时使用默认值。"""
    if document is None:
        return HistoryConfig()
    if not isinstance(document, Mapping):
        raise ConfigError("配置文档必须是 JSON 对象")
    # 兼容 SettingsResult（含 source/config 键）直接传入。
    if (
        "history" not in document
        and isinstance(document.get("config"), Mapping)
        and not any(key in document for key in _DOCUMENT_TOP_KEYS)
    ):
        document = document["config"]
    if "history" not in document:
        return HistoryConfig()
    section = document["history"]
    validate_history_section(section)
    return HistoryConfig(
        enabled=section.get("enabled", True),
        directory=section.get("directory"),
        interval_seconds=section.get("interval_seconds", DEFAULT_HISTORY_INTERVAL_SECONDS),
        flush_interval_seconds=section.get(
            "flush_interval_seconds", DEFAULT_HISTORY_FLUSH_SECONDS,
        ),
    )


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"不允许的 JSON 常量 {token}")


def load_history_config(source: Any = None) -> HistoryConfig:
    """读取历史配置。

    ``source`` 可以是：

    * ``None``：读取项目默认配置 ``config/default_config.json``（缺失则用默认值）；
    * ``HistoryConfig``：原样返回；
    * ``SettingsStore``：调用其 ``load()`` 后取 ``config``；
    * ``SettingsResult`` / 完整配置文档 / 仅含 ``history`` 的映射；
    * 配置文件路径（UTF-8 JSON，严格解析并走 ``validate_config_document``）。
    """
    if isinstance(source, HistoryConfig):
        return source
    if source is None:
        source = Path(__file__).resolve().parents[2] / "config" / "default_config.json"
    if hasattr(source, "load") and callable(getattr(source, "load")):
        source = source.load()
    if isinstance(source, Mapping):
        if (
            "history" not in source
            and "config" not in source
            and not any(key in source for key in _DOCUMENT_TOP_KEYS)
            and any(key in source for key in ("enabled", "directory", *_PERIOD_KEYS))
        ):
            # 只给了 history 段。
            return coerce_history_config(dict(source))
        return history_config_from_document(source)
    if isinstance(source, (str, os.PathLike)):
        path = Path(source).expanduser()
        try:
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError as exc:
            raise ConfigError(f"历史配置路径不存在: {path}") from exc
        except (OSError, UnicodeDecodeError) as exc:
            raise ConfigError(f"无法读取历史配置文件（{path}）: {exc}") from exc
        try:
            raw = json.loads(text, parse_constant=_reject_json_constant)
        except (ValueError, RecursionError) as exc:
            raise ConfigError(f"历史配置文件 JSON 无效（{path}）: {exc}") from exc
        document = validate_config_document(raw)
        return history_config_from_document(document)
    raise ConfigError(f"无法从 {type(source).__name__} 读取历史配置")


def coerce_history_config(value: Any) -> HistoryConfig | None:
    """把 HistoryConfig / 映射 / 仅 history 段转为 HistoryConfig；None 表示禁用。

    ``None`` 原样返回，调用方（如 ``ScopeApplication``）应据此禁用记录器，
    不读取真实用户目录。映射既可以是完整配置文档（含 ``history`` 键），
    也可以直接是 ``history`` 段。
    """
    if value is None:
        return None
    if isinstance(value, HistoryConfig):
        return value
    if isinstance(value, Mapping):
        if "history" in value:
            return history_config_from_document(value)
        if "config" in value and isinstance(value["config"], Mapping) and not any(
            key in value for key in _DOCUMENT_TOP_KEYS
        ):
            return history_config_from_document(value["config"])
        validate_history_section(dict(value))
        return HistoryConfig(
            enabled=value.get("enabled", True),
            directory=value.get("directory"),
            interval_seconds=value.get("interval_seconds", DEFAULT_HISTORY_INTERVAL_SECONDS),
            flush_interval_seconds=value.get(
                "flush_interval_seconds", DEFAULT_HISTORY_FLUSH_SECONDS,
            ),
        )
    raise ConfigError(f"history 配置必须是 HistoryConfig 或映射，不能是 {type(value).__name__}")
