"""第二阶段 Web/恢复测试共享夹具与期望值（非测试模块，不会被收集）。

只提供隔离到临时目录的真实 ScopeApplication/FeedbackManager/EventBus/Starlette
装配；ART 构造与反馈 sender 工厂一律替换为断言失败替身，确保测试不会连接真实
硬件或输出目标。所有配置、日志、静态资源都位于 pytest 的临时目录内。
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from scope.application import ScopeApplication
from scope.config.settings import SettingsStore
from scope.hardware import DeviceConfig
from scope.hardware.device_settings import default_art_params
from scope.io.feedback_worker import FeedbackWorker
from scope.web import create_web_app

BASE = "http://testserver"
ORIGIN = BASE

SPEC_FIELDS = {
    "tag", "channel", "start_ms", "end_ms", "feature", "semantic",
    "numerator_tag", "denominator_tag", "plateau_check", "plateau_abs_v", "plateau_rel",
}
PID_FIELDS = {
    "preset_value", "kp", "ki", "kd", "i_limit", "output_limit", "window_size",
    "deadband", "max_error_ratio", "trend_window",
}
TARGET_FIELDS = {
    "Ad9910Target": {"type", "ip", "port", "device_id", "profile"},
    "RtmqTarget": {"type", "ip", "port", "card_index", "sbg_channel"},
    "DACTarget": {"type", "ip", "port", "scale"},
}
FEEDBACK_RESULT_FIELDS = {
    "ok", "action", "worker_id", "request_id", "change_id", "error_code", "message",
}
RUNTIME_THREADS = {
    "scope-device", "art-acquire", "art-reconnect", "sim-trigger",
    "measurement-processor", "async-worker", "feedback-rpyc",
}


def small_params():
    params = default_art_params()
    params["ai_channels"] = "ai0:1"
    params["trigger_source"] = "ai0"
    return params


def small_config(**overrides):
    values = dict(
        sample_rate=8000,
        channels_enabled=[0, 1],
        vertical_ranges=[5.0, 5.0],
        channel_min_vals=[-10.0, -10.0],
        channel_max_vals=[10.0, 10.0],
        trigger_source=0,
        trigger_level=0.0,
        trigger_slope="rising",
        record_length=800,
        acquisition_mode="continuous",
    )
    values.update(overrides)
    return DeviceConfig(**values)


def pid_config(**overrides):
    """完整 10 字段 PidConfig（与 scope.runtime.pid_controller.PidConfig 对齐）。"""
    values = dict(
        preset_value=2.0,
        kp=0.03,
        ki=0.0,
        kd=0.0,
        i_limit=0.1,
        output_limit=0.1,
        window_size=10,
        deadband=0.01,
        max_error_ratio=0.3,
        trend_window=5,
    )
    values.update(overrides)
    return values


def worker_config(worker_id="w0", measurement_key="signal", *, target=None, **pid_overrides):
    return {
        "worker_id": worker_id,
        "measurement_key": measurement_key,
        "pid_config": pid_config(**pid_overrides),
        "target": target,
    }


def dac_target(ip="127.0.0.1", port=9, scale=1.0):
    return {"type": "DACTarget", "ip": ip, "port": port, "scale": scale}


def ad9910_target(ip="192.0.2.20", port=3251, device_id=0x0D11, profile=0):
    # TEST-NET-1 地址；测试中任何真实连接尝试都会被离线审计或 sender 断言阻断。
    return {
        "type": "Ad9910Target", "ip": ip, "port": port,
        "device_id": device_id, "profile": profile,
    }


def legacy_document(**extra):
    doc = {
        "channels": [
            {"channel": 0, "enabled": True, "min_v": -10.0, "max_v": 10.0},
            {"channel": 1, "enabled": True, "min_v": -10.0, "max_v": 10.0},
        ],
        "device": {
            "params": small_params(),
            "config": asdict(small_config()),
            "duration": 0.1,
        },
        "measurements": [
            {"tag": "signal", "name": "原始读数", "feature": "Mean",
             "channel": 0, "start_ms": 0.0, "end_ms": 0.0},
        ],
        "feedback_workers": [
            worker_config("w0", "signal"),
        ],
    }
    doc.update(extra)
    return doc


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def wait_until(predicate, timeout=6.0, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail(f"等待超时: {message}")


def apply_payload(params=None, config=None):
    return {
        "art_params": params if params is not None else small_params(),
        "device_config": asdict(config if config is not None else small_config()),
    }


def login(client):
    response = client.get("/")
    assert response.status_code == 200
    token = client.cookies.get("scope_session")
    assert isinstance(token, str) and token
    return token


def auth_headers(token, *, origin=ORIGIN):
    headers = {"X-Scope-Token": token}
    if origin is not None:
        headers["Origin"] = origin
    return headers


def ws_headers(token, *, origin=ORIGIN):
    headers = {"Cookie": f"scope_session={token}"}
    if origin is not None:
        headers["Origin"] = origin
    return headers


def get_state(client):
    response = client.get("/api/state")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    return body


def get_feedback(client):
    response = client.get("/api/feedback")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    return body


def wait_state(client, predicate, timeout=8.0, message="state"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = get_state(client)
        if predicate(last):
            return last
        time.sleep(0.02)
    pytest.fail(f"等待状态超时: {message}; last={last}")


def wait_feedback(client, predicate, timeout=8.0, message="feedback"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = get_feedback(client)
        if predicate(last):
            return last
        time.sleep(0.02)
    pytest.fail(f"等待反馈数据超时: {message}; last={last}")


def wait_restore_terminal(client, timeout=15.0):
    """等待 state.restore 到达 applied/failed/cancelled 终态并返回 state。

    初始 idle 或进行中的 applying_* 不算完成；这样启动恢复不会在开始前被误判。
    """

    def terminal(s):
        restore = s.get("restore") or {}
        return bool(restore.get("known")) and restore.get("phase") in {
            "applied", "failed", "cancelled",
        }

    return wait_state(client, terminal, timeout=timeout, message="restore 终态")


def wait_threads_clean(timeout=6.0):
    wait_until(lambda: not any(t.name in RUNTIME_THREADS for t in __import__("threading").enumerate()),
               timeout=timeout, message="停止后运行时线程退出")


def reference_worker_dto(worker):
    """校验 GET /api/feedback 单个 worker 的完整编辑数据形状。"""
    assert isinstance(worker, dict)
    assert isinstance(worker.get("worker_id"), str) and worker["worker_id"]
    assert isinstance(worker.get("measurement_key"), str)
    assert worker.get("status") in {"running", "paused", "idle"}
    assert isinstance(worker.get("pid_revision"), int)
    pid = worker.get("pid_config")
    assert isinstance(pid, dict) and set(pid) == PID_FIELDS, pid
    target = worker.get("target")
    if target is not None:
        assert isinstance(target, dict)
        target_type = target.get("type")
        assert target_type in TARGET_FIELDS, target
        assert set(target) == TARGET_FIELDS[target_type], target
    return worker


@contextmanager
def web_env(
    tmp_path,
    monkeypatch,
    *,
    action_timeout_s=10.0,
    session_token=None,
    default_doc=None,
    user_doc=None,
    restore_config_on_start=False,
):
    """真实 ScopeApplication(mock)+真实 Starlette 应用，隔离配置/静态资源/硬件替身。"""
    art = Mock(side_effect=AssertionError("Web 测试不得构造真实 ART"))
    sender = Mock(side_effect=AssertionError("Web 测试不得创建真实输出 sender"))
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art)
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)

    project = tmp_path / "project.json"
    base_doc = legacy_document() if default_doc is None else default_doc
    write_json(project, base_doc)
    user = tmp_path / "home" / "config.json"
    if user_doc is not None:
        write_json(user, user_doc)
    static_dir = tmp_path / "dist"
    static_dir.mkdir(parents=True, exist_ok=True)
    (static_dir / "index.html").write_text(
        "<!doctype html><html><body>scope test index</body></html>", encoding="utf-8",
    )
    store = SettingsStore(user_path=user, project_default_path=project)
    app = ScopeApplication(
        mock=True, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
        settings=store,
        restore_config_on_start=restore_config_on_start,
    )
    web_app = create_web_app(
        app, static_dir=str(static_dir), settings=store,
        action_timeout_s=action_timeout_s, session_token=session_token,
    )
    client = TestClient(web_app, base_url=BASE)
    started = False
    try:
        app.start()
        started = True
        with client:
            yield SimpleNamespace(
                app=app, client=client, store=store, user=user, project=project,
                default_doc=base_doc, static_dir=static_dir, web_app=web_app,
                sender=sender, art=art,
            )
    finally:
        if started or app.running:
            app.stop()
        wait_threads_clean()


def install_feedback_submit_spy(app, monkeypatch):
    """记录经 FeedbackControl.submit 提交的每条命令及返回的 change 对象。"""
    changes = []
    real_submit = app.feedback_control.submit

    def spy(*args, **kwargs):
        change = real_submit(*args, **kwargs)
        action = args[0] if args else kwargs.get("action")
        worker_id = args[1] if len(args) > 1 else kwargs.get("worker_id")
        changes.append(SimpleNamespace(
            action=action, worker_id=worker_id, change=change,
            request_id=change.request_id, change_id=change.change_id,
            kwargs=dict(kwargs),
        ))
        return change

    monkeypatch.setattr(app.feedback_control, "submit", spy)
    return changes


def install_measurement_submit_spy(app, monkeypatch):
    changes = []
    real_submit = app.measurement_control.submit

    def spy(*args, **kwargs):
        change = real_submit(*args, **kwargs)
        changes.append(change)
        return change

    monkeypatch.setattr(app.measurement_control, "submit", spy)
    return changes
