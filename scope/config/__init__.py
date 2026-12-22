"""
Config 模块 — 配置数据读写（不依赖 UI/硬件）。

对外导出：
  - SettingsStore：用户/项目默认配置读取、校验与原子保存
  - ConfigManager：旧配置数据入口（路径与 JSON 读取）
  - ConfigError / ConfigWriteError / SettingsResult / validate_config_document
"""

from .settings import (
    ConfigError,
    ConfigManager,
    ConfigWriteError,
    SettingsResult,
    SettingsStore,
    validate_config_document,
)

__all__ = [
    "ConfigError",
    "ConfigManager",
    "ConfigWriteError",
    "SettingsResult",
    "SettingsStore",
    "validate_config_document",
]
