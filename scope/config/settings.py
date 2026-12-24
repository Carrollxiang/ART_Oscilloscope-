"""配置数据读写（不依赖 UI、硬件或反馈运行时）。

本模块只负责 JSON 配置文档的读取、校验与安全保存：

* :class:`SettingsStore` 读取用户配置与项目默认配置，产生可回填的草稿；
  读取或保存都不会应用硬件配置、启动设备或恢复反馈任务。
* :class:`ConfigManager` 保留旧配置文件的路径/读取数据能力（不接收 UI 窗口）。

文件格式继续沿用旧版 ``channels`` / ``device`` / ``measurements`` /
``feedback_workers`` 段；未知字段与未编辑字段原样保留。
"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

__all__ = [
    "ConfigError",
    "ConfigWriteError",
    "SettingsResult",
    "SettingsStore",
    "ConfigManager",
    "validate_config_document",
]


class ConfigError(ValueError):
    """配置文档（或磁盘上的配置文件）结构/类型/内容无效。"""


class ConfigWriteError(OSError):
    """配置原子写入失败；旧文件仍应保持原样。"""


# ── 严格 JSON 与类型检查 ────────────────────────────────────────────────


def _reject_json_constant(token: str) -> None:
    raise ValueError(f"不允许的 JSON 常量 {token}")


def _parse_json_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("数值必须是有限数")
    return value


def _loads_strict(text: str) -> Any:
    """按 JSON 规范解析；拒绝 NaN/Infinity/溢出浮点与深层畸形文本。"""
    try:
        return json.loads(
            text,
            parse_constant=_reject_json_constant,
            parse_float=_parse_json_float,
        )
    except ConfigError:
        raise
    except (ValueError, RecursionError) as exc:
        raise ConfigError(f"JSON 无效: {exc}") from exc


def _is_number(value: Any) -> bool:
    """有限实数（bool 不是数字）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _expect_type(value: Any, kind: Any, path: str) -> None:
    if kind == "str":
        ok = isinstance(value, str)
        expected = "字符串"
    elif kind == "number":
        ok = _is_number(value)
        expected = "有限数"
    elif kind == "int":
        ok = type(value) is int
        expected = "整数"
    elif kind == "bool":
        ok = type(value) is bool
        expected = "布尔值"
    elif kind == "int_list":
        ok = isinstance(value, list) and all(type(item) is int for item in value)
        expected = "整数数组"
    elif kind == "number_list":
        ok = isinstance(value, list) and all(_is_number(item) for item in value)
        expected = "有限数数组"
    else:  # pragma: no cover - 内部定义错误
        raise AssertionError(f"未知字段类型 {kind!r}")
    if not ok:
        raise ConfigError(f"{path} 必须是{expected}")


def _check_json_tree(value: Any, path: str, depth: int = 0) -> None:
    """确认任意字段都是可 JSON 序列化的数据，并且所有浮点数有限。"""
    if depth > 100:
        raise ConfigError(f"{path} 嵌套过深")
    if value is None or isinstance(value, (str, bool)):
        return
    if isinstance(value, int):
        # 超大整数无法参与有限实数计算，也不应出现在配置里。
        if not _is_number(value):
            raise ConfigError(f"{path} 数值超出有限范围")
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ConfigError(f"{path} 必须是有限数")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check_json_tree(item, f"{path}[{index}]", depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ConfigError(f"{path} 的对象键必须是字符串")
            _check_json_tree(item, f"{path}.{key}", depth + 1)
        return
    raise ConfigError(f"{path} 不是可 JSON 序列化的值（{type(value).__name__}）")


def _validate_mapping(obj: dict, types: dict[str, Any], path: str) -> None:
    """只检查已知字段的类型；未知额外字段由 ``_check_json_tree`` 保证可序列化。"""
    for key, kind in types.items():
        if key in obj:
            _expect_type(obj[key], kind, f"{path}.{key}")


_ART_PARAMS_TYPES: dict[str, Any] = {
    "device_name": "str",
    "ai_channels": "str",
    "terminal_config": "str",
    "read_timeout": "number",
    "trigger_source": "str",
    "trigger_slope": "str",
    "trigger_level": "number",
}

_DEVICE_CONFIG_TYPES: dict[str, Any] = {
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

# 旧版扁平 device 状态（params 与 DeviceConfig 字段混在一起）。
_DEVICE_FLAT_TYPES: dict[str, Any] = {
    **_ART_PARAMS_TYPES,
    "sample_rate": "number",
    "record_length": "int",
    "acquisition_mode": "str",
    "duration": "number",
}

_CHANNEL_TYPES: dict[str, Any] = {
    "channel": "int",
    "enabled": "bool",
    "min_v": "number",
    "max_v": "number",
}

# 旧 UI 测量草稿除 MeasurementSpec 外还带 name / channel_name 等展示字段。
_MEASUREMENT_TYPES: dict[str, Any] = {
    "tag": "str",
    "name": "str",
    "channel": "int",
    "channel_name": "str",
    "feature": "str",
    "start_ms": "number",
    "end_ms": "number",
    "semantic": "str",
    "numerator_tag": "str",
    "denominator_tag": "str",
    "plateau_check": "bool",
    "plateau_abs_v": "number",
    "plateau_rel": "number",
}

_PID_NUMERIC_TYPES: dict[str, Any] = {
    "preset_value": "number",
    "kp": "number",
    "ki": "number",
    "kd": "number",
    "i_limit": "number",
    "output_limit": "number",
    "deadband": "number",
    "max_error_ratio": "number",
}
_PID_INT_TYPES: dict[str, Any] = {
    "window_size": "int",
    "trend_window": "int",
}
_TARGET_TYPES: dict[str, Any] = {
    "type": "str",
    "ip": "str",
    "port": "int",
    "scale": "number",
    "device_id": "int",
    "profile": "int",
    "card_index": "int",
    "sbg_channel": "int",
}


def _validate_channels(value: Any, path: str = "channels") -> None:
    if not isinstance(value, list):
        raise ConfigError(f"{path} 必须是数组")
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ConfigError(f"{path}[{index}] 必须是对象")
        _validate_mapping(item, _CHANNEL_TYPES, f"{path}[{index}]")


def _validate_measurements(value: Any, path: str = "measurements") -> None:
    if not isinstance(value, list):
        raise ConfigError(f"{path} 必须是数组")
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            raise ConfigError(f"{path}[{index}] 必须是对象")
        _validate_mapping(item, _MEASUREMENT_TYPES, f"{path}[{index}]")


def _validate_device(value: Any, path: str = "device") -> None:
    if not isinstance(value, dict):
        raise ConfigError(f"{path} 必须是对象")
    if "params" in value:
        if not isinstance(value["params"], dict):
            raise ConfigError(f"{path}.params 必须是对象")
        _validate_mapping(value["params"], _ART_PARAMS_TYPES, f"{path}.params")
    if "config" in value:
        if not isinstance(value["config"], dict):
            raise ConfigError(f"{path}.config 必须是对象")
        _validate_mapping(value["config"], _DEVICE_CONFIG_TYPES, f"{path}.config")
    if "duration" in value:
        _expect_type(value["duration"], "number", f"{path}.duration")
    # 兼容旧版扁平 device 状态；已知字段按旧类型检查，未知字段保留。
    _validate_mapping(value, _DEVICE_FLAT_TYPES, path)


def _validate_feedback_workers(value: Any, path: str = "feedback_workers") -> None:
    if not isinstance(value, list):
        raise ConfigError(f"{path} 必须是数组")
    for index, item in enumerate(value):
        item_path = f"{path}[{index}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{item_path} 必须是对象")
        _validate_mapping(
            item,
            {"worker_id": "str", "measurement_key": "str"},
            item_path,
        )
        if "pid_config" in item:
            pid = item["pid_config"]
            if not isinstance(pid, dict):
                raise ConfigError(f"{item_path}.pid_config 必须是对象")
            _validate_mapping(
                pid,
                {**_PID_NUMERIC_TYPES, **_PID_INT_TYPES},
                f"{item_path}.pid_config",
            )
        if "target" in item and item["target"] is not None:
            target = item["target"]
            if not isinstance(target, dict):
                raise ConfigError(f"{item_path}.target 必须是对象或 null")
            _validate_mapping(target, _TARGET_TYPES, f"{item_path}.target")


def _validate_history(value: Any, path: str = "history") -> None:
    """校验 ``history`` 段；规则与 ``scope.history.config`` 共用同一权威。"""
    from scope.history.config import validate_history_section

    validate_history_section(value, path)


def validate_config_document(doc: Any) -> dict:
    """校验并返回配置文档的独立深拷贝；不写文件、不触发任何应用行为。

    顶层未知字段与各段内未知字段都会被保留。已知段只检查类型/结构：
    测量与反馈字段的业务合法性仍由现有 Control/Worker 在应用时裁决。
    """
    if not isinstance(doc, dict):
        raise ConfigError("配置文档必须是 JSON 对象")
    _check_json_tree(doc, "config")
    result = copy.deepcopy(doc)
    if "channels" in result:
        _validate_channels(result["channels"])
    if "device" in result:
        _validate_device(result["device"])
    if "measurements" in result:
        _validate_measurements(result["measurements"])
    if "feedback_workers" in result:
        _validate_feedback_workers(result["feedback_workers"])
    if "history" in result:
        _validate_history(result["history"])
    return result


class SettingsResult(dict):
    """``load`` / ``save`` 结果：既可作 dict 下标访问，也可作对象属性访问。

    固定键：``source``、``feedback_source``、``config``。
    """

    def __init__(self, *, source: str, feedback_source: str, config: dict):
        super().__init__(
            source=source,
            feedback_source=feedback_source,
            config=config,
        )

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError as exc:  # pragma: no cover - 仅便于调用者
            raise AttributeError(name) from exc


class SettingsStore:
    """用户/项目默认配置的普通数据读写类。

    * ``load()`` 读取草稿：用户文件存在时优先用户，仅当用户文件缺失才使用
      项目默认文件；用户文件缺少 ``feedback_workers`` 键时回退项目默认段，
      显式 ``[]`` 保留为空（不回退）。读取不创建目录、不写文件。
    * ``save(doc)`` 校验明确完整文档后原子保存到用户路径，并把旧文件保留为
      ``<user_path>.bak``。文档缺少 ``feedback_workers`` 时保留已有/当前加载
      段；显式 ``[]`` 表示清空。保存不触发设备/反馈应用。
    """

    def __init__(
        self,
        user_path: str | os.PathLike[str] | None = None,
        project_default_path: str | os.PathLike[str] | None = None,
    ):
        if user_path is None:
            # 延迟到构造时解析 ConfigManager 的当前默认路径，便于测试隔离。
            user_path = ConfigManager.default_filepath()
        if project_default_path is None:
            project_default_path = ConfigManager._project_default_path
        self.user_path = Path(user_path).expanduser()
        self.project_default_path = Path(project_default_path).expanduser()
        self._save_lock = threading.Lock()

    # ── 路径 ──────────────────────────────────────────────────────────

    @property
    def backup_path(self) -> Path:
        """保存时旧用户文件的备份路径。"""
        return self.user_path.with_name(self.user_path.name + ".bak")

    # ── 读取 ──────────────────────────────────────────────────────────

    def _read_document(self, path: Path, label: str) -> dict | None:
        """读取并校验单个配置文件；文件不存在返回 None，损坏则抛 ConfigError。"""
        try:
            # utf-8-sig 同时接受旧版无 BOM 与 Windows 编辑器带 BOM 的 JSON 文件。
            text = path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return None
        except UnicodeDecodeError as exc:
            raise ConfigError(f"{label}不是有效 UTF-8 JSON（{path}）: {exc}") from exc
        except OSError as exc:
            raise ConfigError(f"无法读取{label}（{path}）: {exc}") from exc
        try:
            raw = _loads_strict(text)
        except ConfigError as exc:
            raise ConfigError(f"{label}无效（{path}）: {exc}") from exc
        try:
            doc = validate_config_document(raw)
        except ConfigError as exc:
            raise ConfigError(f"{label}无效（{path}）: {exc}") from exc
        return doc

    def load(self) -> SettingsResult:
        """读取配置草稿，不创建用户目录/文件，不应用硬件或反馈。"""
        user_doc = None
        if self.user_path.exists():
            user_doc = self._read_document(self.user_path, "用户配置")

        if user_doc is not None:
            doc = user_doc
            if "feedback_workers" in doc:
                feedback_source = "user"
            else:
                project_doc = self._read_document(self.project_default_path, "项目默认配置")
                segment = project_doc.get("feedback_workers") if project_doc is not None else None
                if isinstance(segment, list):
                    doc = copy.deepcopy(doc)
                    doc["feedback_workers"] = copy.deepcopy(segment)
                    feedback_source = "default"
                else:
                    feedback_source = "none"
            return SettingsResult(source="user", feedback_source=feedback_source, config=doc)

        project_doc = self._read_document(self.project_default_path, "项目默认配置")
        if project_doc is not None:
            feedback_source = "default" if "feedback_workers" in project_doc else "none"
            return SettingsResult(
                source="default", feedback_source=feedback_source, config=project_doc,
            )
        return SettingsResult(source="missing", feedback_source="none", config={})

    # ── 保存 ──────────────────────────────────────────────────────────

    def _current_feedback_segment(self) -> list | None:
        """当前生效/已有反馈段，用于 ``save`` 时文档缺少该键的保留语义。"""
        loaded: SettingsResult | None
        try:
            loaded = self.load()
        except ConfigError:
            loaded = None
        if loaded is not None and loaded["feedback_source"] != "none":
            segment = loaded["config"].get("feedback_workers")
            if isinstance(segment, list):
                return copy.deepcopy(segment)
        if loaded is None:
            # 现有用户文件损坏时不能信任其内容；仍可尝试项目默认段。
            try:
                project_doc = self._read_document(self.project_default_path, "项目默认配置")
            except ConfigError:
                project_doc = None
            if project_doc is not None:
                segment = project_doc.get("feedback_workers")
                if isinstance(segment, list):
                    return copy.deepcopy(segment)
        return None

    def _write_atomic(self, payload: dict) -> None:
        """临时文件 + fsync + replace；旧文件保留为 .bak，失败不破坏旧文件。"""
        target = self.user_path
        parent = target.parent
        backup = self.backup_path
        try:
            serialized = json.dumps(
                payload, ensure_ascii=False, indent=2, allow_nan=False,
            ) + "\n"
        except (TypeError, ValueError) as exc:  # 防御：validate 后不应出现
            raise ConfigError(f"配置无法序列化为 JSON: {exc}") from exc

        tmp_path: Path | None = None
        backup_tmp: Path | None = None
        try:
            try:
                parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise ConfigWriteError(f"无法创建用户配置目录 {parent}: {exc}") from exc

            try:
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{target.name}.", suffix=".tmp", dir=str(parent),
                )
                tmp_path = Path(tmp_name)
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(serialized)
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError as exc:
                raise ConfigWriteError(f"写入临时配置文件失败: {exc}") from exc

            if target.exists():
                try:
                    previous = target.read_bytes()
                except OSError as exc:
                    raise ConfigWriteError(f"读取旧配置以创建备份失败: {exc}") from exc
                try:
                    bfd, btmp_name = tempfile.mkstemp(
                        prefix=f".{backup.name}.", suffix=".tmp", dir=str(parent),
                    )
                    backup_tmp = Path(btmp_name)
                    with os.fdopen(bfd, "wb") as backup_handle:
                        backup_handle.write(previous)
                        backup_handle.flush()
                        os.fsync(backup_handle.fileno())
                    os.replace(backup_tmp, backup)
                    backup_tmp = None
                except OSError as exc:
                    raise ConfigWriteError(f"创建旧配置备份失败: {exc}") from exc

            try:
                os.replace(tmp_path, target)
                tmp_path = None
            except OSError as exc:
                raise ConfigWriteError(f"替换用户配置文件失败: {exc}") from exc
        finally:
            for leftover in (tmp_path, backup_tmp):
                if leftover is not None:
                    try:
                        leftover.unlink(missing_ok=True)
                    except OSError:  # pragma: no cover - 清理失败不掩盖主错误
                        logger.warning("清理临时配置文件失败: %s", leftover)

    def save(self, doc: Any) -> SettingsResult:
        """校验并原子保存完整配置文档，返回保存后的来源与文档。

        未知/未编辑字段原样保留。缺少 ``feedback_workers`` 时保留已有/当前
        加载段；显式 ``[]`` 保留为空列表（清除）。保存不会应用硬件或反馈。
        """
        if isinstance(doc, SettingsResult):
            doc = doc["config"]
        payload = validate_config_document(doc)
        if "feedback_workers" not in payload:
            segment = self._current_feedback_segment()
            if segment is not None:
                payload["feedback_workers"] = segment

        with self._save_lock:
            self._write_atomic(payload)

        feedback_source = "user" if "feedback_workers" in payload else "none"
        logger.info("配置已保存到用户路径 %s", self.user_path)
        return SettingsResult(
            source="user",
            feedback_source=feedback_source,
            config=copy.deepcopy(payload),
        )


class ConfigManager:
    """旧配置数据入口（只保留数据读写能力，不接收 main_window/UI）。"""

    # 默认配置目录与项目默认配置都在仓库根下的 config/（与 scope 同级），
    # 不再落到用户主目录的 ~/.digital_scope。
    _project_root = Path(__file__).resolve().parents[2]
    _default_dir = _project_root / "config"
    _project_default_path = _default_dir / "default_config.json"
    # 覆盖默认配置目录的环境变量：测试/浏览器回归/多实例演示用于隔离；
    # 未设置时就是仓库 config/。
    ENV_CONFIG_DIR = "SCOPE_CONFIG_DIR"

    @staticmethod
    def default_dir() -> Path:
        """当前生效的默认配置目录（`SCOPE_CONFIG_DIR` 非空时以它为准）。"""
        override = os.environ.get(ConfigManager.ENV_CONFIG_DIR, "").strip()
        if override:
            return Path(override).expanduser()
        return ConfigManager._default_dir

    @staticmethod
    def default_filepath() -> str:
        """返回默认用户配置文件路径；不创建目录、不写文件。"""
        return str(ConfigManager.default_dir() / "config.json")

    @staticmethod
    def project_default_filepath() -> str:
        """返回项目内默认配置文件路径。"""
        return str(ConfigManager._project_default_path)

    @staticmethod
    def load_json(filepath: str | Path) -> dict:
        """读取 JSON 配置文件。"""
        with open(filepath, "r", encoding="utf-8") as f:
            return json.load(f)

    @staticmethod
    def load_project_default_config() -> dict:
        """读取项目默认配置；文件不存在时返回空 dict。"""
        path = Path(ConfigManager._project_default_path)
        if not path.exists():
            logger.info("项目默认配置不存在: %s", path)
            return {}
        try:
            return ConfigManager.load_json(path)
        except Exception as e:
            logger.warning("读取项目默认配置失败: %s", e)
            return {}

    @staticmethod
    def load_default_measurements() -> list[dict]:
        """读取项目默认测量项配置。"""
        config = ConfigManager.load_project_default_config()
        measurements = config.get("measurements", [])
        if not isinstance(measurements, list):
            logger.warning("项目默认配置 measurements 字段不是 list")
            return []
        return measurements
