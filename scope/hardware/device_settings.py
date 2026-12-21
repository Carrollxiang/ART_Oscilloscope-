"""采集配置的输入检查与已接受配置快照，供设备管理和面板共用。"""

from __future__ import annotations

import math
import re
from copy import deepcopy
from dataclasses import dataclass, field
from numbers import Real

from scope.runtime.device_status import ActiveConfig
from .device import DeviceConfig


def _finite(value) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value)


def default_art_params() -> dict:
    return {
        "device_name": "Dev42", "ai_channels": "ai0:15", "terminal_config": "NRSE",
        "read_timeout": 5.0, "trigger_source": "ai12", "trigger_slope": "rising",
        "trigger_level": 1.0,
    }


def parse_ai_channels(text: str) -> list[int]:
    """面板支持一个 AI 通道或一段连续通道。非法草稿保留原文、返回空列表。"""
    match = re.fullmatch(r"ai([0-9]{1,2})(?::([0-9]{1,2}))?", text.strip().lower())
    if not match:
        return []
    start = int(match[1])
    end = int(match[2] or start)
    return list(range(start, end + 1)) if start <= end < 16 else []


@dataclass(frozen=True)
class DeviceSettings:
    """管理器私有的回退依据。驱动可能补齐可变数组，只给它独立副本。"""

    params: dict = field(default_factory=default_art_params)
    config: DeviceConfig = field(default_factory=DeviceConfig)

    @classmethod
    def validated(cls, params: dict, config: DeviceConfig) -> DeviceSettings:
        p = deepcopy(params)
        cfg = deepcopy(config)
        if not isinstance(p, dict) or set(p) != set(default_art_params()):
            raise ValueError("设备参数字段不完整或含未知字段")
        if not isinstance(cfg, DeviceConfig):
            raise ValueError("需要 DeviceConfig")
        for key in ("device_name", "ai_channels", "trigger_source", "terminal_config", "trigger_slope"):
            if not isinstance(p[key], str):
                raise ValueError(f"{key} 必须是字符串")
            p[key] = p[key].strip()
        if not p["device_name"]:
            raise ValueError("设备名不能为空")
        p["ai_channels"] = p["ai_channels"].lower()
        channels = parse_ai_channels(p["ai_channels"])
        if (not channels or not isinstance(cfg.channels_enabled, list)
                or not all(type(ch) is int for ch in cfg.channels_enabled)
                or channels != cfg.channels_enabled):
            raise ValueError("AI 通道与配置不符，请使用 ai0 或 ai0:15 等连续通道")
        if cfg.acquisition_mode not in ("finite", "continuous"):
            raise ValueError("采集模式无效")
        if not _finite(cfg.sample_rate) or not 0 < cfg.sample_rate <= 250_000:
            raise ValueError("采样率无效")
        if type(cfg.record_length) is not int or not 2 <= cfg.record_length <= cfg.sample_rate * 60:
            raise ValueError("每帧至少 2 个采样点，时长不能超过 60 秒")
        if p["terminal_config"] not in ("NRSE", "RSE", "DIFFERENTIAL", "PSEUDODIFFERENTIAL", "DEFAULT"):
            raise ValueError("接地方式无效")
        if not _finite(p["read_timeout"]) or not 0 < p["read_timeout"] <= 60:
            raise ValueError("读取超时应在 0 到 60 秒之间")
        if p["trigger_slope"] not in ("rising", "falling") or not _finite(p["trigger_level"]):
            raise ValueError("触发斜率或电平无效")
        if p["trigger_source"] and cfg.acquisition_mode == "continuous":
            if p["trigger_source"].lower() not in {f"ai{ch}" for ch in channels}:
                raise ValueError("连续模式的触发源必须在采集通道内")
        if (not isinstance(cfg.vertical_ranges, list)
                or not all(isinstance(values, list) and len(values) > channels[-1]
                           for values in (cfg.channel_min_vals, cfg.channel_max_vals))):
            raise ValueError("缺少所选通道的电压量程")
        for ch in channels:
            lo, hi = cfg.channel_min_vals[ch], cfg.channel_max_vals[ch]
            if not (_finite(lo) and _finite(hi) and lo < hi):
                raise ValueError(f"ai{ch} 电压量程无效")
        return cls(p, cfg)

    def summary(self, source: str) -> ActiveConfig:
        params = self.params if source == "art" else {
            "device_name": "模拟器", "ai_channels": self.params["ai_channels"],
        }
        return ActiveConfig(
            **params, sample_rate=self.config.sample_rate, record_length=self.config.record_length,
            acquisition_mode=self.config.acquisition_mode,
        )
