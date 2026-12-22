"""配置数据层：旧 JSON 可读、来源优先级、反馈段回退/空列表与安全保存。"""

import json

import pytest

from scope.config.settings import (
    ConfigError,
    ConfigManager,
    ConfigWriteError,
    SettingsStore,
)


def test_load_default_measurements_from_project_config(tmp_path, monkeypatch):
    config_path = tmp_path / "default_config.json"
    config_path.write_text(
        json.dumps({
            "measurements": [
                {
                    "tag": "m3",
                    "name": "default measurement",
                    "channel": 1,
                    "feature": "Mean",
                    "start_ms": 21.0,
                    "end_ms": 29.0,
                }
            ]
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(ConfigManager, "_project_default_path", config_path)

    measurements = ConfigManager.load_default_measurements()

    assert len(measurements) == 1
    assert measurements[0]["tag"] == "m3"
    assert measurements[0]["name"] == "default measurement"


def test_load_default_measurements_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ConfigManager,
        "_project_default_path",
        tmp_path / "missing.json",
    )

    assert ConfigManager.load_default_measurements() == []


def test_project_default_config_has_feedback_workers():
    """项目默认配置保留合法的 feedback_workers 段，兼容旧配置读写语义。"""
    config = ConfigManager.load_project_default_config()
    fw = config.get("feedback_workers")
    assert fw, "default_config.json 应包含 feedback_workers"
    assert isinstance(fw, list) and len(fw) >= 1
    w = fw[0]
    assert w.get("worker_id"), "worker_id 不能为空"
    assert w.get("measurement_key"), "measurement_key 不能为空"
    assert w.get("pid_config"), "pid_config 不能为空"
    # target 结构 (Ad9910Target 序列化)
    target = w.get("target")
    if target:
        assert target.get("type") in ("Ad9910Target", "RtmqTarget")
        assert target.get("ip") and target.get("port")


def legacy_document(**extra):
    """迁移前 channels/device/measurements/feedback_workers 格式的完整草稿。"""
    doc = {
        "channels": [
            {"channel": 0, "enabled": True, "min_v": -10.0, "max_v": 10.0},
            {"channel": 1, "enabled": True, "min_v": -10.0, "max_v": 10.0},
        ],
        "device": {
            "params": {
                "device_name": "Dev42", "ai_channels": "ai0:1",
                "terminal_config": "NRSE", "read_timeout": 5.0,
                "trigger_source": "ai0", "trigger_slope": "rising",
                "trigger_level": 1.0,
            },
            "config": {
                "sample_rate": 2000,
                "channels_enabled": [0, 1],
                "vertical_ranges": [5.0, 5.0],
                "channel_min_vals": [-10.0, -10.0],
                "channel_max_vals": [10.0, 10.0],
                "trigger_source": 0,
                "trigger_level": 0.0,
                "trigger_slope": "rising",
                "record_length": 200,
                "acquisition_mode": "continuous",
            },
            "duration": 0.1,
        },
        "measurements": [
            {"tag": "signal", "name": "原始读数", "feature": "Mean",
             "channel": 0, "start_ms": 0.0, "end_ms": 0.0},
        ],
        "feedback_workers": [
            {"worker_id": "w0", "measurement_key": "signal",
             "pid_config": {"preset_value": 2.0, "max_error_ratio": 0.3},
             "target": None},
        ],
    }
    doc.update(extra)
    return doc


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def test_load_prefers_existing_user_file_and_keeps_legacy_and_unknown_fields(tmp_path):
    default = tmp_path / "project.json"
    user = tmp_path / "user" / "config.json"
    write_json(default, legacy_document(feedback_workers=[
        {"worker_id": "from-default", "measurement_key": "signal", "pid_config": {}},
    ]))
    user_doc = legacy_document(
        extra_section={"remember": True, "nested": [1, 2, 3]},
        feedback_workers=[
            {"worker_id": "from-user", "measurement_key": "signal",
             "pid_config": {"preset_value": 4.0, "max_error_ratio": 0.3},
             "target": {"type": "Ad9910Target", "ip": "127.0.0.1", "port": 1}},
        ],
    )
    write_json(user, user_doc)
    before = user.read_bytes()

    store = SettingsStore(user_path=user, project_default_path=default)
    loaded = store.load()

    assert loaded.source == "user" and loaded.feedback_source == "user"
    assert loaded.config == user_doc
    assert loaded.config["feedback_workers"][0]["worker_id"] == "from-user"
    assert loaded.config["extra_section"] == {"remember": True, "nested": [1, 2, 3]}
    assert loaded.config["device"]["params"]["device_name"] == "Dev42"
    assert user.read_bytes() == before
    assert not store.backup_path.exists()


def test_load_uses_project_default_only_when_user_file_missing_without_writing(tmp_path):
    default = tmp_path / "project.json"
    user = tmp_path / "missing-user-dir" / "config.json"
    default_doc = legacy_document(extra_section="only-default")
    write_json(default, default_doc)
    default_before = default.read_bytes()

    store = SettingsStore(user_path=user, project_default_path=default)
    loaded = store.load()

    assert loaded.source == "default" and loaded.feedback_source == "default"
    assert loaded.config == default_doc
    assert not user.exists() and not user.parent.exists()
    assert not store.backup_path.exists()
    assert default.read_bytes() == default_before


def test_load_missing_feedback_workers_falls_back_to_project_default_segment(tmp_path):
    default = tmp_path / "project.json"
    user = tmp_path / "config.json"
    default_workers = [
        {"worker_id": "from-project", "measurement_key": "signal",
         "pid_config": {"preset_value": 1.0, "max_error_ratio": 0.3}, "target": None},
    ]
    write_json(default, legacy_document(feedback_workers=default_workers))
    user_doc = legacy_document()
    user_doc.pop("feedback_workers")
    user_doc["only_user"] = {"kept": True}
    write_json(user, user_doc)
    before = user.read_bytes()

    store = SettingsStore(user_path=user, project_default_path=default)
    loaded = store.load()

    assert loaded.source == "user" and loaded.feedback_source == "default"
    assert loaded.config["feedback_workers"] == default_workers
    assert loaded.config["only_user"] == {"kept": True}
    assert "feedback_workers" not in json.loads(user.read_text(encoding="utf-8"))
    assert user.read_bytes() == before


def test_explicit_empty_feedback_workers_is_preserved_not_replaced_by_default(tmp_path):
    default = tmp_path / "project.json"
    user = tmp_path / "config.json"
    write_json(default, legacy_document())
    user_doc = legacy_document(feedback_workers=[])
    write_json(user, user_doc)

    loaded = SettingsStore(user_path=user, project_default_path=default).load()

    assert loaded.source == "user" and loaded.feedback_source == "user"
    assert loaded.config["feedback_workers"] == []
    assert loaded.config["measurements"][0]["name"] == "原始读数"


def test_save_roundtrips_legacy_and_unknown_fields_and_backs_up_previous_file(tmp_path):
    default = tmp_path / "project.json"
    user = tmp_path / "user" / "config.json"
    write_json(default, legacy_document())
    old_user_doc = legacy_document(old_marker="previous")
    write_json(user, old_user_doc)
    old_bytes = user.read_bytes()

    store = SettingsStore(user_path=user, project_default_path=default)
    saved_doc = legacy_document(
        unknown_top={"nested": ["x", 1, None]},
        channels=[
            {"channel": 0, "enabled": True, "min_v": -5.0, "max_v": 5.0, "color": "#123456"},
        ],
        measurements=[
            {"tag": "signal", "name": "编辑后的 Mean", "feature": "Mean", "channel": 0,
             "start_ms": 20.0, "end_ms": 80.0, "ui_only": {"locked": False}},
        ],
    )
    result = store.save(saved_doc)

    assert result.source == "user" and result.feedback_source == "user"
    assert result.config == saved_doc
    on_disk = json.loads(user.read_text(encoding="utf-8"))
    assert on_disk == saved_doc
    assert on_disk["unknown_top"] == {"nested": ["x", 1, None]}
    assert on_disk["channels"][0]["color"] == "#123456"
    assert on_disk["measurements"][0]["start_ms"] == 20.0
    assert on_disk["measurements"][0]["ui_only"] == {"locked": False}
    # 旧文件可追溯；读取回显刚保存的完整草稿与用户来源。
    assert store.backup_path.read_bytes() == old_bytes
    reloaded = store.load()
    assert reloaded.source == "user" and reloaded.config == saved_doc
    # 保存只是写入草稿，不触碰注入路径之外的现场配置。
    assert not (default.parent / "config.json").exists()


def test_save_missing_feedback_section_preserves_current_but_explicit_empty_clears(tmp_path):
    default = tmp_path / "project.json"
    user = tmp_path / "config.json"
    write_json(default, legacy_document())
    write_json(user, legacy_document())
    store = SettingsStore(user_path=user, project_default_path=default)

    without_section = legacy_document()
    without_section.pop("feedback_workers")
    preserved = store.save(without_section)
    assert [w["worker_id"] for w in preserved.config["feedback_workers"]] == ["w0"]
    assert [w["worker_id"] for w in json.loads(user.read_text(encoding="utf-8"))["feedback_workers"]] == ["w0"]

    cleared_doc = legacy_document(feedback_workers=[])
    cleared = store.save(cleared_doc)
    assert cleared.config["feedback_workers"] == []
    assert json.loads(user.read_text(encoding="utf-8"))["feedback_workers"] == []
    assert store.load().config["feedback_workers"] == []

    # 显式清空后，后续缺省段不能从项目默认“复活”任务。
    again = store.save(without_section)
    assert again.config["feedback_workers"] == []


@pytest.mark.parametrize("bad_doc", [
    [],
    {"channels": "not-a-list"},
    {"measurements": [{"tag": "m", "channel": "zero"}]},
    {"feedback_workers": [{"worker_id": 5}]},
    {"device": {"params": {"read_timeout": "soon"}}},
    {"record": {"value": float("nan")}},
])
def test_invalid_save_does_not_damage_existing_file(tmp_path, bad_doc):
    default = tmp_path / "project.json"
    user = tmp_path / "user" / "config.json"
    write_json(default, legacy_document())
    write_json(user, legacy_document())
    before = user.read_bytes()
    store = SettingsStore(user_path=user, project_default_path=default)
    backup_before = store.backup_path.exists()

    with pytest.raises(ConfigError):
        store.save(bad_doc)

    assert user.read_bytes() == before
    assert store.backup_path.exists() == backup_before
    assert sorted(p.name for p in user.parent.iterdir()) == [user.name]
    assert store.load().config == legacy_document()


def test_failed_atomic_replace_keeps_old_file_and_cleans_temporary_files(tmp_path, monkeypatch):
    default = tmp_path / "project.json"
    user = tmp_path / "user" / "config.json"
    write_json(default, legacy_document())
    old_doc = legacy_document(old_marker="keep-me")
    write_json(user, old_doc)
    old_bytes = user.read_bytes()
    import scope.config.settings as settings_module

    monkeypatch.setattr(settings_module.os, "replace", lambda *a, **k: (_ for _ in ()).throw(
        OSError("injected replace failure")))
    store = SettingsStore(user_path=user, project_default_path=default)

    with pytest.raises(ConfigWriteError):
        store.save(legacy_document(extra="new"))

    assert user.read_bytes() == old_bytes
    leftovers = [p.name for p in user.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
    assert store.load().config == old_doc


def test_corrupt_user_config_is_reported_instead_of_silently_falling_back(tmp_path):
    default = tmp_path / "project.json"
    user = tmp_path / "config.json"
    write_json(default, legacy_document())
    user.write_text('{"channels": [', encoding="utf-8")
    before = user.read_bytes()
    store = SettingsStore(user_path=user, project_default_path=default)

    with pytest.raises(ConfigError):
        store.load()

    assert user.read_bytes() == before
    assert json.loads(default.read_text(encoding="utf-8"))["measurements"][0]["tag"] == "signal"
