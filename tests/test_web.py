"""真实 Web 服务契约：只读初始状态、鉴权/输入边界、Control 回执、超时/取消与 WS 显示流。"""

from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import numpy as np
import pytest
from starlette.testclient import TestClient, WebSocketDisconnect

from scope.application import ScopeApplication
from scope.config.settings import ConfigWriteError, SettingsStore
from scope.hardware import DeviceConfig
from scope.hardware.device_settings import default_art_params
from scope.io.feedback_worker import FeedbackWorker
from scope.model import RawFrame
from scope.runtime import FittedSnapshot
from scope.runtime.measurement_processor import MeasurementProcessor
from scope.web import MAX_BODY_BYTES, _WakeCoalescer, create_web_app

BASE = "http://testserver"
ORIGIN = BASE

SPEC_FIELDS = {
    "tag", "channel", "start_ms", "end_ms", "feature", "semantic",
    "numerator_tag", "denominator_tag", "plateau_check", "plateau_abs_v", "plateau_rel",
}


# ── 测试数据与进程内服务夹具 ─────────────────────────────────────────


def small_params():
    params = default_art_params()
    params["ai_channels"] = "ai0:1"
    params["trigger_source"] = "ai0"
    return params


def small_config(**overrides):
    # 8 kHz / 800 点 = 100 ms 一帧；通道 0 的 1 kHz 正弦可算出非零 Vpp/分段 Mean。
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
            {"worker_id": "w0", "measurement_key": "signal",
             "pid_config": {"preset_value": 2.0, "max_error_ratio": 0.3},
             "target": None},
        ],
    }
    doc.update(extra)
    return doc


def apply_payload(params=None, config=None):
    return {
        "art_params": params if params is not None else small_params(),
        "device_config": asdict(config if config is not None else small_config()),
    }


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def wait_until(predicate, timeout=5.0, message="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    pytest.fail(f"等待超时: {message}")


@contextmanager
def web_env(tmp_path, monkeypatch, *, action_timeout_s=10.0, session_token=None,
            default_doc=None, user_doc=None):
    """真实 ScopeApplication(mock)+真实 Starlette 应用；只隔离配置/静态资源/硬件替身。"""
    monkeypatch.setattr(
        "scope.hardware.device_manager.ArtDevice",
        Mock(side_effect=AssertionError("Web 测试不得构造真实 ART")),
    )
    sender = Mock(side_effect=AssertionError("Web 测试不得创建真实输出 sender"))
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
    app = ScopeApplication(
        mock=True, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
    )
    store = SettingsStore(user_path=user, project_default_path=project)
    web_app = create_web_app(
        app, static_dir=str(static_dir), settings=store,
        action_timeout_s=action_timeout_s, session_token=session_token,
    )
    client = TestClient(web_app, base_url=BASE)
    app.start()
    try:
        with client:
            yield SimpleNamespace(
                app=app, client=client, store=store, user=user, project=project,
                default_doc=base_doc, static_dir=static_dir, web_app=web_app,
                sender=sender,
            )
    finally:
        app.stop()


def login(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "scope test index" in response.text
    token = client.cookies.get("scope_session")
    assert isinstance(token, str) and token
    return token


def auth_headers(token, *, origin=ORIGIN):
    headers = {"X-Scope-Token": token}
    if origin is not None:
        headers["Origin"] = origin
    return headers


def ws_headers(token, *, origin=ORIGIN):
    """Starlette TestClient 的 WS 握手显式携带同一个本地会话 cookie。"""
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


def wait_state(client, predicate, timeout=5.0, message="state"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = get_state(client)
        if predicate(last):
            return last
        time.sleep(0.02)
    pytest.fail(f"等待状态超时: {message}; last={last}")


def ws_recv(ws, timeout=5.0):
    box = {}

    def read():
        try:
            box["message"] = ws.receive_json()
        except BaseException as exc:  # 交给主测试线程重新抛出
            box["error"] = exc

    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"等待 WebSocket 消息超过 {timeout}s")
    if "error" in box:
        raise box["error"]
    return box["message"]


def wait_ws(ws, predicate, timeout=8.0, label="WebSocket 消息"):
    deadline = time.monotonic() + timeout
    seen = []
    while time.monotonic() < deadline:
        try:
            message = ws_recv(ws, timeout=max(0.2, deadline - time.monotonic()))
        except TimeoutError:
            break
        seen.append(message.get("type") if isinstance(message, dict) else type(message).__name__)
        if predicate(message):
            return message
    pytest.fail(f"等待 {label} 超时; seen={seen}")


# ── 只读初始状态与配置来源 ──────────────────────────────────────────


def test_initial_state_and_config_are_read_only(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        raw = env.app.event_bus.subscribe("frame.raw")
        response = env.client.get("/")
        assert response.status_code == 200
        set_cookie = response.headers.get("set-cookie", "")
        assert "scope_session=" in set_cookie and "SameSite=Strict" in set_cookie
        assert env.client.cookies.get("scope_session")

        state = get_state(env.client)
        assert state["instance_id"] == env.app.instance_id
        assert state["mock"] is True and state["running"] is True
        assert state["device"]["known"] is True
        assert state["device"]["state"] == "stopped"
        assert state["device"]["active"] is None
        assert state["device"]["config_revision"] == 0
        assert state["device"]["output_allowed"] is False
        assert state["measurement"]["known"] is True
        assert state["measurement"]["revision"] == 0
        assert state["measurement"]["specs"] == [] and state["measurement"]["tag_versions"] == {}
        assert state["latest_fitted"] is None
        assert state["feedback"] == {"known": False}

        config_response = env.client.get("/api/config")
        assert config_response.status_code == 200
        config_body = config_response.json()
        assert config_body["ok"] is True
        assert config_body["source"] == "default" and config_body["feedback_source"] == "default"
        assert config_body["config"] == env.default_doc
        assert not env.user.exists() and not env.user.parent.exists()
        assert json.loads(env.project.read_text(encoding="utf-8")) == env.default_doc

        time.sleep(0.2)
        assert raw.qsize == 0
        assert env.app.authoritative_state()["device_status"].state == "stopped"
        assert get_state(env.client)["latest_fitted"] is None
        env.sender.assert_not_called()


def test_create_web_app_requires_built_index(tmp_path):
    existing = tmp_path / "dist"
    existing.mkdir()
    with pytest.raises(RuntimeError, match="index.html"):
        create_web_app(object(), static_dir=str(existing))
    with pytest.raises(RuntimeError, match="不存在"):
        create_web_app(object(), static_dir=str(tmp_path / "missing-dist"))


# ── 鉴权与输入边界 ──────────────────────────────────────────────────


def test_write_requests_require_cookie_token_and_same_origin(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        url = "/api/device/apply"
        payload = apply_payload()

        # 1) 缺 X-Scope-Token
        response = env.client.post(url, json=payload, headers={"Origin": ORIGIN})
        assert response.status_code == 403 and response.json()["error_code"] == "forbidden"
        # 2) 错误 token
        response = env.client.post(
            url, json=payload, headers={"Origin": ORIGIN, "X-Scope-Token": "wrong-token"},
        )
        assert response.status_code == 403 and response.json()["error_code"] == "forbidden"
        # 3) 跨源
        response = env.client.post(
            url, json=payload,
            headers={"Origin": "http://evil.example", "X-Scope-Token": token},
        )
        assert response.status_code == 403 and response.json()["error_code"] == "forbidden"
        # 4) 缺 cookie，即使带正确 token
        env.client.cookies.clear()
        response = env.client.post(
            url, json=payload, headers={"Origin": ORIGIN, "X-Scope-Token": token},
        )
        assert response.status_code == 403 and response.json()["error_code"] == "forbidden"

        assert get_state(env.client)["device"]["state"] == "stopped"
        assert not env.user.exists()

        # 重新登录后，同源 cookie+token 成功；无 Origin 的本地非浏览器客户端也允许。
        token = login(env.client)
        response = env.client.post(url, json=payload, headers=auth_headers(token, origin=None))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True and body["outcome"] == "applied"
        assert body["status"]["state"] == "simulating"
        measurement = env.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "m", "channel": 0, "feature": "Vpp"}]},
            headers=auth_headers(token, origin=None),
        )
        assert measurement.status_code == 200 and measurement.json()["ok"] is True
        env.sender.assert_not_called()


def test_http_rejects_malformed_nonfinite_unknown_and_oversized_input(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        raw = env.app.event_bus.subscribe("frame.raw")
        apply_url = "/api/device/apply"
        payload = apply_payload()

        response = env.client.post(
            apply_url, content="{not json", headers={**headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"

        response = env.client.post(apply_url, json=[], headers=headers)
        assert response.status_code == 400 and response.json()["error_code"] == "invalid_request"

        config = asdict(small_config())
        base_raw = json.dumps({"art_params": small_params(), "device_config": config})
        number_token = f'"sample_rate": {config["sample_rate"]}'
        assert base_raw.count(number_token) == 1
        for constant in ("NaN", "Infinity", "-Infinity"):
            raw_text = base_raw.replace(number_token, f'"sample_rate": {constant}')
            response = env.client.post(
                apply_url, content=raw_text,
                headers={**headers, "Content-Type": "application/json"},
            )
            assert response.status_code == 400, constant
            assert response.json()["error_code"] == "invalid_json", constant

        variants = [
            payload | {"extra": 1},
            {**payload, "art_params": {**payload["art_params"], "extra": 1}},
            {**payload, "device_config": {**payload["device_config"], "extra": 1}},
            {**payload, "device_config": {**payload["device_config"], "sample_rate": "fast"}},
            {"art_params": payload["art_params"]},
            {"device_config": payload["device_config"]},
        ]
        for bad in variants:
            response = env.client.post(apply_url, json=bad, headers=headers)
            assert response.status_code == 400, bad
            assert response.json()["error_code"] == "invalid_request", bad

        response = env.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "m", "name": "legacy-ui-field"}]},
            headers=headers,
        )
        assert response.status_code == 400 and response.json()["error_code"] == "invalid_request"
        response = env.client.put(
            "/api/measurements", content='{"specs":[{"tag":"m","start_ms":NaN}]}',
            headers={**headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"

        oversized = json.dumps(payload | {"padding": "x" * (MAX_BODY_BYTES + 100)})
        response = env.client.post(
            apply_url, content=oversized,
            headers={**headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 413
        assert response.json()["error_code"] == "payload_too_large"

        assert raw.qsize == 0
        assert get_state(env.client)["device"]["state"] == "stopped"
        assert get_state(env.client)["measurement"]["specs"] == []
        assert not env.user.exists()


# ── 真实 Control completion 与无帧状态 ──────────────────────────────


def test_device_apply_and_measurements_wait_for_real_control_completion(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)

        config_changes, measurement_changes = [], []
        real_config_submit = env.app.config_control.submit

        def config_spy(params, config, *, action="apply"):
            change = real_config_submit(params, config, action=action)
            config_changes.append(change)
            return change

        real_measure_submit = env.app.measurement_control.submit

        def measure_spy(specs, **kwargs):
            change = real_measure_submit(specs, **kwargs)
            measurement_changes.append(change)
            return change

        monkeypatch.setattr(env.app.config_control, "submit", config_spy)
        monkeypatch.setattr(env.app.measurement_control, "submit", measure_spy)

        response = env.client.post("/api/device/apply", json=apply_payload(), headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True and body["outcome"] == "applied" and body["action"] == "apply"
        assert config_changes and body["request_id"] == config_changes[0].request_id
        assert body["change_id"] == config_changes[0].change_id
        assert config_changes[0].completion.done()
        assert config_changes[0].completion.result(timeout=0).ok is True
        assert body["status"]["state"] == "simulating"
        assert body["status"]["source"] == "simulator"
        assert body["status"]["config_revision"] == 1
        assert body["status"]["output_allowed"] is False
        generation = body["status"]["generation"]

        state = wait_state(
            env.client,
            lambda s: s["device"]["state"] == "simulating" and s["device"]["generation"] == generation,
            message="设备显式应用",
        )
        assert state["device"]["source"] == "simulator"
        assert state["device"]["active"]["sample_rate"] == 8000
        assert state["device"]["active"]["record_length"] == 800
        assert state["device"]["active"]["ai_channels"] == "ai0:1"
        assert state["device"]["config_revision"] == 1
        assert state["device"]["output_allowed"] is False
        wait_state(
            env.client, lambda s: s["latest_fitted"] is not None,
            message="模拟器原始帧经真实测量线程产生 fitted",
        )

        # 重复 tag 被真实 MeasurementConfigWorker 拒绝：业务失败 200 ok:false，不改变生效版本。
        duplicate = {"specs": [
            {"tag": "m", "channel": 0, "feature": "Vpp"},
            {"tag": "m", "channel": 0, "feature": "Mean"},
        ]}
        response = env.client.put("/api/measurements", json=duplicate, headers=headers)
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is False and body["outcome"] == "invalid"
        assert body["status"] is None and "重复" in body["message"]
        assert body["request_id"] == measurement_changes[0].request_id
        assert measurement_changes[0].completion.done()
        state = get_state(env.client)
        assert state["measurement"]["revision"] == 0 and state["measurement"]["specs"] == []

        # 完整测量快照经真实 worker/processor 生效，读数与设备代次/测量版本配对。
        response = env.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "m", "channel": 0, "feature": "Vpp"}]},
            headers=headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True and body["outcome"] == "applied" and body["action"] == "replace"
        assert body["request_id"] == measurement_changes[1].request_id
        assert body["status"] == {"revision": 1, "tag_versions": {"m": 1}}
        assert measurement_changes[1].completion.result(timeout=0).ok is True

        def reading_ready(s):
            fitted = s["latest_fitted"]
            return (
                s["measurement"]["revision"] == 1
                and fitted is not None and fitted["measurement_revision"] == 1
                and "m" in fitted["measurements"]
            )

        state = wait_state(env.client, reading_ready, message="新测量版本读数")
        spec = state["measurement"]["specs"][0]
        assert set(spec) == SPEC_FIELDS
        assert spec["tag"] == "m" and spec["channel"] == 0 and spec["feature"] == "Vpp"
        assert spec["start_ms"] == 0.0 and spec["end_ms"] == 0.0
        assert spec["semantic"] == "" and spec["numerator_tag"] == "" and spec["denominator_tag"] == ""
        assert spec["plateau_check"] is False
        assert spec["plateau_abs_v"] == 0.01 and spec["plateau_rel"] == 0.05
        fitted = state["latest_fitted"]
        assert fitted["source"] == "simulator" and fitted["device_generation"] == generation
        assert fitted["acquired_at"] > 0 and fitted["age_s"] >= 0
        assert fitted["pipeline_latency_ms"] >= 0
        assert math.isfinite(fitted["measurements"]["m"]) and fitted["measurements"]["m"] > 1.0
        assert fitted["invalid_reasons"] == {}
        assert isinstance(fitted["plateau_quality"], dict)

        # 空列表清空：修订递增、旧读数不再配对，无需等其他任何操作。
        response = env.client.put("/api/measurements", json={"specs": []}, headers=headers)
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True and body["outcome"] == "applied"
        assert body["status"] == {"revision": 2, "tag_versions": {}}
        assert body["request_id"] == measurement_changes[2].request_id

        def cleared_state(s):
            fitted = s["latest_fitted"]
            return (
                s["measurement"]["revision"] == 2 and s["measurement"]["specs"] == []
                and fitted is not None and fitted["measurement_revision"] == 2
                and fitted["measurements"] == {}
            )

        state = wait_state(env.client, cleared_state, message="空列表清空后的新版本读数")
        assert state["device"]["config_revision"] == 1
        assert state["device"]["output_allowed"] is False
        assert state["feedback"]["known"] is False or state["feedback"]["running_count"] == 0
        assert not env.user.exists()
        env.sender.assert_not_called()


def test_state_and_receipts_update_without_frames(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        # 1 Sa/s × 60 点 = 60 秒才一帧，确保本场景确实在无帧窗口内完成。
        slow = small_config(sample_rate=1, record_length=60)
        response = env.client.post("/api/device/apply", json=apply_payload(config=slow), headers=headers)
        assert response.status_code == 200 and response.json()["ok"] is True
        state = get_state(env.client)
        assert state["device"]["state"] == "simulating"
        assert state["latest_fitted"] is None

        response = env.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "m", "channel": 0, "feature": "Mean"}]},
            headers=headers,
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True and body["outcome"] == "applied"
        assert body["status"] == {"revision": 1, "tag_versions": {"m": 1}}

        state = wait_state(
            env.client,
            lambda s: s["measurement"]["revision"] == 1 and len(s["measurement"]["specs"]) == 1,
            message="无帧时测量状态/回执更新",
        )
        assert state["measurement"]["specs"][0]["tag"] == "m"
        assert state["latest_fitted"] is None
        assert state["device"]["state"] == "simulating" and state["device"]["output_allowed"] is False
        assert env.app.authoritative_state()["latest_fitted"] is None


# ── 超时、取消与核心 Future ─────────────────────────────────────────


def test_device_apply_timeout_returns_unknown_while_core_command_still_completes(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch, action_timeout_s=0.25) as env:
        token = login(env.client)
        headers = auth_headers(token)
        real_execute = env.app.device_manager.execute

        def delayed_execute(change):
            time.sleep(1.0)
            return real_execute(change)

        monkeypatch.setattr(env.app.device_manager, "execute", delayed_execute)
        changes = []
        real_submit = env.app.config_control.submit

        def spy(params, config, *, action="apply"):
            change = real_submit(params, config, action=action)
            changes.append(change)
            return change

        monkeypatch.setattr(env.app.config_control, "submit", spy)

        started = time.monotonic()
        response = env.client.post("/api/device/apply", json=apply_payload(), headers=headers)
        elapsed = time.monotonic() - started

        assert response.status_code == 504, response.text
        body = response.json()
        assert set(body) == {"ok", "outcome", "error_code", "message", "request_id", "change_id"}
        assert body["ok"] is False and body["outcome"] == "unknown"
        assert body["error_code"] == "wait_timeout" and body["message"]
        assert changes and body["request_id"] == changes[0].request_id
        assert body["change_id"] == changes[0].change_id
        # 实际进入等待超时窗口，而不是提前返回或等到核心完成。
        assert 0.2 <= elapsed < 0.9, elapsed

        change = changes[0]
        assert not change.completion.cancelled() and not change.completion.done()
        wait_until(lambda: change.completion.done(), timeout=4.0, message="超时后核心命令仍完成")
        result = change.completion.result(timeout=1)
        assert result.ok and result.outcome == "applied"
        assert not change.completion.cancelled()

        state = wait_state(
            env.client,
            lambda s: s["device"]["state"] == "simulating"
            and s["device"]["generation"] == result.status.generation,
            message="超时响应后重读权威状态",
        )
        assert state["device"]["config_revision"] == 1
        assert state["device"]["output_allowed"] is False


def test_measurement_timeout_returns_unknown_while_core_command_still_completes(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch, action_timeout_s=0.25) as env:
        token = login(env.client)
        headers = auth_headers(token)
        changes = []
        real_submit = env.app.measurement_control.submit

        def spy(specs, **kwargs):
            change = real_submit(specs, **kwargs)
            changes.append(change)
            return change

        monkeypatch.setattr(env.app.measurement_control, "submit", spy)

        real_set_specs = MeasurementProcessor.set_specs
        first = [True]

        def delayed_set_specs(processor, specs):
            if first[0]:
                first[0] = False
                time.sleep(1.0)
            return real_set_specs(processor, specs)

        monkeypatch.setattr(MeasurementProcessor, "set_specs", delayed_set_specs)

        started = time.monotonic()
        response = env.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "m", "channel": 0, "feature": "Vpp"}]},
            headers=headers,
        )
        elapsed = time.monotonic() - started

        assert response.status_code == 504, response.text
        body = response.json()
        assert set(body) == {"ok", "outcome", "error_code", "message", "request_id", "change_id"}
        assert body["ok"] is False and body["outcome"] == "unknown"
        assert body["error_code"] == "wait_timeout"
        assert changes and body["request_id"] == changes[0].request_id
        assert 0.2 <= elapsed < 0.9, elapsed

        change = changes[0]
        assert not change.completion.cancelled() and not change.completion.done()
        wait_until(lambda: change.completion.done(), timeout=4.0, message="超时后测量核心仍完成")
        result = change.completion.result(timeout=1)
        assert result.ok and result.outcome == "applied"
        assert result.status.revision == 1

        state = wait_state(
            env.client,
            lambda s: s["measurement"]["revision"] == 1
            and len(s["measurement"]["specs"]) == 1
            and s["measurement"]["specs"][0]["tag"] == "m",
            message="超时后重读已生效测量状态",
        )
        assert state["device"]["state"] == "stopped" and state["latest_fitted"] is None


async def test_client_cancellation_does_not_cancel_core_command(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "scope.hardware.device_manager.ArtDevice",
        Mock(side_effect=AssertionError("Web 测试不得构造真实 ART")),
    )
    monkeypatch.setattr(
        FeedbackWorker, "_create_sender",
        Mock(side_effect=AssertionError("Web 测试不得创建真实输出 sender")),
    )
    project = tmp_path / "project.json"
    write_json(project, legacy_document())
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html>cancel</html>", encoding="utf-8")
    user = tmp_path / "home" / "config.json"
    app = ScopeApplication(
        mock=True, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
    )
    token = "cancel-test-token"
    web_app = create_web_app(
        app, static_dir=str(static_dir),
        settings=SettingsStore(user_path=user, project_default_path=project),
        action_timeout_s=5.0, session_token=token,
    )
    real_execute = app.device_manager.execute

    def delayed_execute(change):
        time.sleep(0.8)
        return real_execute(change)

    monkeypatch.setattr(app.device_manager, "execute", delayed_execute)
    changes = []
    real_submit = app.config_control.submit

    def spy(params, config, *, action="apply"):
        change = real_submit(params, config, action=action)
        changes.append(change)
        return change

    monkeypatch.setattr(app.config_control, "submit", spy)
    headers = {
        "Cookie": f"scope_session={token}", "X-Scope-Token": token, "Origin": ORIGIN,
    }
    app.start()
    try:
        transport = httpx.ASGITransport(app=web_app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            request = asyncio.create_task(
                client.post("/api/device/apply", json=apply_payload(), headers=headers),
            )
            deadline = time.monotonic() + 3
            while not changes and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert changes, "请求未到达共享 ConfigControl"
            change = changes[0]
            await asyncio.sleep(0.05)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request

            # 客户端断开只能结束等待；核心 Future 未被取消且命令继续完成。
            assert not change.completion.cancelled() and not change.completion.done()
            for _ in range(300):
                if change.completion.done():
                    break
                await asyncio.sleep(0.02)
            assert change.completion.done()
            assert not change.completion.cancelled()
            result = change.completion.result(timeout=0)
            assert result.ok and result.outcome == "applied"

            state = await client.get("/api/state")
            assert state.status_code == 200
            body = state.json()
            assert body["device"]["state"] == "simulating"
            assert body["device"]["generation"] == result.status.generation
            assert body["device"]["output_allowed"] is False
    finally:
        app.stop()


# ── WebSocket 显示流 ────────────────────────────────────────────────


def test_websocket_handshake_requires_cookie_and_same_origin(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)

        env.client.cookies.clear()
        with pytest.raises(WebSocketDisconnect) as exc:
            with env.client.websocket_connect("/api/stream", headers={"origin": ORIGIN}):
                pass
        assert exc.value.code == 1008

        env.client.cookies.clear()
        with pytest.raises(WebSocketDisconnect) as exc:
            with env.client.websocket_connect(
                "/api/stream",
                headers={"Cookie": "scope_session=not-the-token", "Origin": ORIGIN},
            ):
                pass
        assert exc.value.code == 1008

        with pytest.raises(WebSocketDisconnect) as exc:
            with env.client.websocket_connect(
                "/api/stream", headers=ws_headers(token, origin="http://evil.example"),
            ):
                pass
        assert exc.value.code == 1008

        # 无 Origin 的本地非浏览器客户端仅凭 cookie 可连接并收到初始 state。
        with env.client.websocket_connect("/api/stream", headers=ws_headers(token, origin=None)) as ws:
            first = ws_recv(ws, 3)
            assert first["type"] == "state"
            assert first["data"]["instance_id"] == env.app.instance_id
            assert first["data"]["device"]["state"] == "stopped"
        assert get_state(env.client)["device"]["state"] == "stopped"


@pytest.mark.parametrize("query,code", [
    ("channels=0,16", "invalid_channels"),
    ("channels=0,0", "invalid_channels"),
    ("channels=0,1,2,3,4", "invalid_channels"),
    ("channels=", "invalid_channels"),
    ("channels=abc", "invalid_channels"),
    ("channels=-1", "invalid_channels"),
    ("channels=0,1&channels=2", "invalid_channels"),
    ("points=49", "invalid_points"),
    ("points=12001", "invalid_points"),
    ("points=x", "invalid_points"),
    ("hz=0", "invalid_hz"),
    ("hz=11", "invalid_hz"),
    ("hz=fast", "invalid_hz"),
    ("unknown=1", "invalid_query"),
])
def test_websocket_rejects_invalid_display_parameters(tmp_path, monkeypatch, query, code):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        with env.client.websocket_connect(
            f"/api/stream?{query}", headers=ws_headers(token),
        ) as ws:
            error = ws.receive_json()
            assert error["type"] == "error"
            assert error["data"]["code"] == code
            assert isinstance(error["data"]["message"], str) and error["data"]["message"]
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1008


def test_websocket_accepts_per_channel_point_budget_total(tmp_path, monkeypatch):
    """points 是可见通道共享的总预算：每路 3000 点 × 最多 4 路 = 12000 应被接受。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        with env.client.websocket_connect(
            "/api/stream?channels=0,1,2,3&points=12000&hz=10",
            headers=ws_headers(token),
        ) as ws:
            first = ws_recv(ws, 3)
            assert first["type"] == "state"


def test_websocket_initial_state_waveform_measurement_and_stale_filtering(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        assert env.client.post(
            "/api/device/apply", json=apply_payload(), headers=headers,
        ).status_code == 200
        assert env.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "m", "channel": 0, "feature": "Vpp"}]},
            headers=headers,
        ).status_code == 200
        state = wait_state(
            env.client,
            lambda s: s["latest_fitted"] is not None
            and s["latest_fitted"]["measurement_revision"] == 1
            and "m" in s["latest_fitted"]["measurements"],
            message="WS 前已生效读数",
        )
        generation = state["device"]["generation"]
        revision = state["measurement"]["revision"]

        with env.client.websocket_connect(
            "/api/stream?channels=0,1&points=100&hz=10", headers=ws_headers(token),
        ) as ws:
            first = ws_recv(ws, 3)
            assert first["type"] == "state"
            assert first["data"]["instance_id"] == env.app.instance_id
            assert first["data"]["device"]["generation"] == generation
            assert first["data"]["measurement"]["revision"] == revision

            waveforms, measurements = [], []
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and (not waveforms or not measurements):
                message = ws_recv(ws, timeout=max(0.2, deadline - time.monotonic()))
                if message["type"] == "waveform":
                    waveforms.append(message["data"])
                elif message["type"] == "measurement":
                    measurements.append(message["data"])
            assert waveforms and measurements, "未收到 waveform/measurement 消息"

            waveform = waveforms[-1]
            assert waveform["source"] == "simulator"
            assert waveform["device_generation"] == generation
            assert waveform["sample_rate"] == 8000 and waveform["n_samples"] == 800
            assert isinstance(waveform["sequence_num"], int)
            assert waveform["points"] == len(waveform["time_ms"])
            assert 0 < waveform["points"] <= 100
            assert waveform["age_s"] >= 0 and math.isfinite(waveform["age_s"])
            assert [channel["channel"] for channel in waveform["channels"]] == [0, 1]
            assert all(
                later > earlier
                for earlier, later in zip(waveform["time_ms"], waveform["time_ms"][1:])
            )
            for channel in waveform["channels"]:
                assert len(channel["values"]) == waveform["points"]
                assert all(value is None or math.isfinite(value) for value in channel["values"])

            measured = measurements[-1]
            assert measured["source"] == "simulator"
            assert measured["device_generation"] == generation
            assert measured["measurement_revision"] == revision
            assert {"sequence_num", "source", "device_generation", "measurement_revision",
                    "acquired_at", "age_s", "pipeline_latency_ms", "measurements",
                    "invalid_reasons", "plateau_quality"} <= set(measured)
            assert math.isfinite(measured["measurements"]["m"]) and measured["measurements"]["m"] > 1.0
            assert measured["invalid_reasons"] == {}
            assert isinstance(measured["plateau_quality"], dict)
            assert measured["age_s"] >= 0

            # 注入旧设备代次原始帧与旧代次/旧测量版本 fitted：不应出现在显示流。
            stale_generation = generation + 5
            stale_revision = revision + 3
            for offset in range(4):
                env.app.event_bus.publish("frame.raw", RawFrame(
                    1_000_000 + offset, np.ones((2, 800), dtype=np.float32), 8000,
                    source="simulator", device_generation=stale_generation,
                ))
                env.app.event_bus.publish("frame.fitted", FittedSnapshot(
                    sequence_num=2_000_000 + offset, event_measurements={"m": 12345.0},
                    source="simulator", device_generation=generation,
                    measurement_revision=stale_revision, acquired_at=time.perf_counter(),
                ))
                env.app.event_bus.publish("frame.fitted", FittedSnapshot(
                    sequence_num=2_500_000 + offset, event_measurements={"m": -12345.0},
                    source="simulator", device_generation=stale_generation,
                    measurement_revision=revision, acquired_at=time.perf_counter(),
                ))

            fresh_waveforms, fresh_measurements = [], []
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and (
                len(fresh_waveforms) < 2 or len(fresh_measurements) < 2
            ):
                message = ws_recv(ws, timeout=max(0.2, deadline - time.monotonic()))
                if message["type"] == "waveform":
                    fresh_waveforms.append(message["data"])
                elif message["type"] == "measurement":
                    fresh_measurements.append(message["data"])
            assert fresh_waveforms and fresh_measurements
            assert not [w for w in waveforms + fresh_waveforms if w["sequence_num"] >= 1_000_000]
            assert not [m for m in measurements + fresh_measurements if m["sequence_num"] >= 2_000_000]
            assert all(w["device_generation"] == generation for w in fresh_waveforms)
            assert all(
                m["device_generation"] == generation and m["measurement_revision"] == revision
                for m in fresh_measurements
            )


def test_websocket_state_message_precedes_new_measurement_revision_readings(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        assert env.client.post(
            "/api/device/apply", json=apply_payload(), headers=headers,
        ).status_code == 200
        wait_state(env.client, lambda s: s["latest_fitted"] is not None, message="采集帧")

        with env.client.websocket_connect(
            "/api/stream?channels=0&points=100&hz=10", headers=ws_headers(token),
        ) as ws:
            first = ws_recv(ws, 3)
            assert first["type"] == "state"
            assert first["data"]["measurement"]["revision"] == 0

            response = env.client.put(
                "/api/measurements",
                json={"specs": [{"tag": "m", "channel": 0, "feature": "Mean"}]},
                headers=headers,
            )
            assert response.status_code == 200 and response.json()["ok"] is True

            state_message = wait_ws(
                ws,
                lambda m: m["type"] == "state" and m["data"]["measurement"]["revision"] == 1,
                label="测量提交后的 WS state 推送",
            )
            assert state_message["data"]["measurement"]["specs"][0]["tag"] == "m"
            meas_message = wait_ws(
                ws,
                lambda m: m["type"] == "measurement"
                and m["data"]["measurement_revision"] == 1
                and "m" in m["data"]["measurements"],
                label="新测量版本读数",
            )
            assert math.isfinite(meas_message["data"]["measurements"]["m"])

            # Mean 窗口编辑：新 revision 的状态与读数依次到达，旧 revision 读数被过滤。
            response = env.client.put(
                "/api/measurements",
                json={"specs": [{"tag": "m", "channel": 0, "feature": "Mean",
                                 "start_ms": 0.0, "end_ms": 0.5}]},
                headers=headers,
            )
            assert response.status_code == 200 and response.json()["ok"] is True
            edited_state = wait_ws(
                ws,
                lambda m: m["type"] == "state" and m["data"]["measurement"]["revision"] == 2,
                label="编辑 Mean 后的 WS state",
            )
            assert edited_state["data"]["measurement"]["specs"][0]["end_ms"] == 0.5
            edited_measurement = wait_ws(
                ws,
                lambda m: m["type"] == "measurement"
                and m["data"]["measurement_revision"] == 2
                and "m" in m["data"]["measurements"],
                label="编辑后新版本读数",
            )
            assert math.isfinite(edited_measurement["data"]["measurements"]["m"])


def test_slow_unread_websocket_does_not_block_core_and_cleans_up(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        assert env.client.post(
            "/api/device/apply", json=apply_payload(), headers=headers,
        ).status_code == 200
        assert env.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "m", "channel": 0, "feature": "Vpp"}]},
            headers=headers,
        ).status_code == 200
        wait_state(
            env.client,
            lambda s: s["latest_fitted"] is not None
            and s["latest_fitted"]["measurement_revision"] == 1,
            message="慢连接测试前读数",
        )

        topics = ("device.status", "measurement.status", "feedback.status",
                  "frame.raw", "frame.fitted")
        baseline = {topic: len(env.app.event_bus.metrics()[topic]) for topic in topics}
        seq_before = get_state(env.client)["latest_fitted"]["sequence_num"]

        with env.client.websocket_connect(
            "/api/stream?channels=0,1&points=100&hz=10", headers=ws_headers(token),
        ) as ws:
            first = ws_recv(ws, 3)
            assert first["type"] == "state"
            during = {topic: len(env.app.event_bus.metrics()[topic]) for topic in topics}
            for topic in topics:
                assert during[topic] == baseline[topic] + 1, topic

            # 故意不再读取该连接；核心采集/测量和后台锁存必须继续推进。
            wait_until(
                lambda: (
                    (snap := env.app.authoritative_state()["latest_fitted"]) is not None
                    and snap.sequence_num > seq_before
                ),
                timeout=3.0, message="未读取 WS 时核心仍在推进",
            )
            mid = env.app.authoritative_state()["latest_fitted"].sequence_num
            time.sleep(0.6)
            later = env.app.authoritative_state()["latest_fitted"]
            assert later is not None and later.sequence_num > mid
            # 同一服务的 HTTP 状态读取仍可响应（事件循环未被慢连接独占）。
            started = time.monotonic()
            response = env.client.get("/api/state")
            elapsed = time.monotonic() - started
            assert response.status_code == 200 and elapsed < 2.0
            # EventBus 每订阅队列仍保持有界容量。
            metrics = env.app.event_bus.metrics()
            for topic, limit in (("device.status", 1), ("measurement.status", 1),
                                 ("feedback.status", 2), ("frame.raw", 2), ("frame.fitted", 2)):
                assert all(stats.qsize <= limit for stats in metrics[topic]), topic

        # 关闭该连接只释放它自己的订阅；核心继续运行并可再次取状态。
        wait_until(
            lambda: {topic: len(env.app.event_bus.metrics()[topic]) for topic in topics} == baseline,
            timeout=3.0, message="WS 关闭后每连接订阅释放",
        )
        state = get_state(env.client)
        assert state["device"]["state"] == "simulating"
        assert state["running"] is True
        wait_until(
            lambda: (
                (snap := env.app.authoritative_state()["latest_fitted"]) is not None
                and snap.sequence_num > later.sequence_num
            ),
            timeout=3.0, message="WS 断开后核心继续产生新帧",
        )


def test_websocket_wakeup_signal_coalesces_concurrent_publications():
    """每条连接的待执行唤醒回调最多一个，处理后才允许安排下一次。"""

    class _FakeLoop:
        def __init__(self):
            self.callbacks = []
            self.closed = False

        def call_soon_threadsafe(self, callback):
            if self.closed:
                raise RuntimeError("loop closed")
            self.callbacks.append(callback)

    loop = _FakeLoop()
    wakeup = threading.Event()
    signal = _WakeCoalescer(loop, wakeup)
    barrier = threading.Barrier(8)

    def publish_many():
        barrier.wait(timeout=2)
        for _ in range(500):
            signal.notify("frame")

    threads = [threading.Thread(target=publish_many) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=3)
        assert not thread.is_alive()

    assert len(loop.callbacks) == 1
    assert not wakeup.is_set()
    loop.callbacks.pop()()
    assert wakeup.is_set()
    wakeup.clear()

    # 回调已经处理过，下一次发布可以安排一个新的回调。
    signal.notify("frame")
    assert len(loop.callbacks) == 1
    loop.callbacks.pop()()
    assert wakeup.is_set()
    wakeup.clear()

    # 事件循环正在关闭时失败不能把“已安排”永久锁住；恢复后可重新通知。
    loop.closed = True
    signal.notify("frame")
    assert not wakeup.is_set()
    loop.closed = False
    signal.notify("frame")
    assert len(loop.callbacks) == 1


# ── 配置 HTTP 保存/回读 ─────────────────────────────────────────────


def test_config_http_roundtrip_user_priority_fallback_unknown_fields_and_safe_error(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)

        response = env.client.get("/api/config")
        body = response.json()
        assert body["source"] == "default" and body["feedback_source"] == "default"
        assert body["config"] == env.default_doc
        assert not env.user.exists() and not env.user.parent.exists()

        # 显式空 feedback_workers 保留，未知顶层字段与旧格式字段一并保存/回读。
        user_doc = legacy_document(
            feedback_workers=[],
            extra_section={"remember": True, "nested": [1, 2, 3]},
        )
        response = env.client.put("/api/config", json={"config": user_doc}, headers=headers)
        assert response.status_code == 200, response.text
        saved = response.json()
        assert saved["ok"] is True and saved["source"] == "user" and saved["config"] == user_doc
        assert env.user.exists()
        assert json.loads(env.user.read_text(encoding="utf-8")) == user_doc
        assert not env.store.backup_path.exists()

        body = env.client.get("/api/config").json()
        assert body["source"] == "user" and body["feedback_source"] == "user"
        assert body["config"] == user_doc
        assert body["config"]["feedback_workers"] == []
        assert body["config"]["extra_section"] == {"remember": True, "nested": [1, 2, 3]}
        first_bytes = env.user.read_bytes()

        # 用户文件优先于项目默认；覆盖保存时旧文件保留为 .bak。
        user_doc_two = legacy_document(
            feedback_workers=[{"worker_id": "w-user", "measurement_key": "signal",
                               "pid_config": {"preset_value": 3.0, "max_error_ratio": 0.3},
                               "target": None}],
            user_flag="second",
        )
        response = env.client.put("/api/config", json={"config": user_doc_two}, headers=headers)
        assert response.status_code == 200 and response.json()["ok"] is True
        assert env.store.backup_path.read_bytes() == first_bytes
        body = env.client.get("/api/config").json()
        assert body["source"] == "user" and body["feedback_source"] == "user"
        assert body["config"]["feedback_workers"][0]["worker_id"] == "w-user"
        assert body["config"]["user_flag"] == "second"

        # 旧客户端文件缺少 feedback_workers 键：仅该段回退项目默认；用户其他字段保留。
        legacy_client_doc = legacy_document(user_flag="old-client")
        legacy_client_doc.pop("feedback_workers")
        write_json(env.user, legacy_client_doc)
        body = env.client.get("/api/config").json()
        assert body["source"] == "user" and body["feedback_source"] == "default"
        assert body["config"]["feedback_workers"] == env.default_doc["feedback_workers"]
        assert body["config"]["user_flag"] == "old-client"
        assert "feedback_workers" not in json.loads(env.user.read_text(encoding="utf-8"))

        # 保存只是写草稿：不应用设备或测量，不创建 sender。
        state = get_state(env.client)
        assert state["device"]["state"] == "stopped"
        assert state["device"]["config_revision"] == 0
        assert state["measurement"]["revision"] == 0
        assert state["latest_fitted"] is None
        env.sender.assert_not_called()

        # 错误保存不损坏旧文件：校验失败、未知请求字段、畸形数字和写盘失败。
        old_bytes = env.user.read_bytes()
        before_backup = env.store.backup_path.read_bytes()
        for bad_body, expected_status, expected_code in [
            ({"config": {"channels": "bad"}}, 400, "config_invalid"),
            ({"config": {"measurements": [{"tag": "m", "channel": "zero"}]}}, 400, "config_invalid"),
            ({}, 400, "invalid_request"),
            ({"config": user_doc, "extra": 1}, 400, "invalid_request"),
        ]:
            response = env.client.put("/api/config", json=bad_body, headers=headers)
            assert response.status_code == expected_status, (bad_body, response.text)
            assert response.json()["error_code"] == expected_code
            assert env.user.read_bytes() == old_bytes
            assert env.store.backup_path.read_bytes() == before_backup

        bad_raw = json.dumps({"config": {"measurements": [{"tag": "m", "start_ms": float("nan")}]}})
        response = env.client.put(
            "/api/config", content=bad_raw.replace("NaN", "NaN"),
            headers={**headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"
        assert env.user.read_bytes() == old_bytes

        def fail_save(doc):
            raise ConfigWriteError("injected disk write failure")

        monkeypatch.setattr(env.store, "save", fail_save)
        response = env.client.put("/api/config", json={"config": user_doc}, headers=headers)
        assert response.status_code == 500
        assert response.json()["error_code"] == "config_write_failed"
        assert env.user.read_bytes() == old_bytes
        assert env.store.backup_path.read_bytes() == before_backup


def test_config_load_validates_document_without_writing_or_applying(tmp_path, monkeypatch):
    """POST /api/config/load 只校验并回规范化副本：不写用户文件、不应用、不改既有来源。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)

        file_doc = legacy_document(
            feedback_workers=[
                {"worker_id": "w-file", "measurement_key": "signal",
                 "pid_config": {"preset_value": 2.5, "max_error_ratio": 0.3},
                 "target": None},
            ],
            file_flag="from-file",
        )

        # 与写请求相同的本地会话守卫：缺 token / 跨源都被拒绝，且不落盘。
        response = env.client.post("/api/config/load", json={"config": file_doc})
        assert response.status_code == 403
        response = env.client.post(
            "/api/config/load", json={"config": file_doc},
            headers={**auth_headers(token), "Origin": "http://evil.example"},
        )
        assert response.status_code == 403
        assert not env.user.exists()

        # 有效文档：原样返回规范化副本，来源标记为 file（未保存），未知字段保留。
        response = env.client.post("/api/config/load", json={"config": file_doc}, headers=headers)
        assert response.status_code == 200, response.text
        loaded = response.json()
        assert loaded["ok"] is True and loaded["source"] == "file"
        assert loaded["feedback_source"] == "file"
        assert loaded["config"] == file_doc
        assert not env.user.exists() and not env.user.parent.exists()

        # 加载不改变已存配置：GET /api/config 仍按用户/项目默认解析。
        body = env.client.get("/api/config").json()
        assert body["source"] == "default" and body["config"] == env.default_doc

        # 缺 feedback_workers 段：不回退用户/项目默认，只报告 none。
        without_feedback = legacy_document()
        without_feedback.pop("feedback_workers")
        response = env.client.post(
            "/api/config/load", json={"config": without_feedback}, headers=headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["config"] == without_feedback
        assert response.json()["feedback_source"] == "none"

        # 无效文档与畸形请求：400，且不写任何文件。
        for bad_body, expected_code in [
            ({"config": {"channels": "bad"}}, "config_invalid"),
            ({"config": {"measurements": [{"tag": "m", "channel": "zero"}]}}, "config_invalid"),
            ({"config": ["not", "an", "object"]}, "config_invalid"),
            ({}, "invalid_request"),
            ({"config": file_doc, "extra": 1}, "invalid_request"),
        ]:
            response = env.client.post("/api/config/load", json=bad_body, headers=headers)
            assert response.status_code == 400, (bad_body, response.text)
            assert response.json()["error_code"] == expected_code
            assert not env.user.exists()

        # 校验通过同样不应用任何东西：设备未启动、测量版本未变、无 sender。
        state = get_state(env.client)
        assert state["device"]["state"] == "stopped"
        assert state["device"]["config_revision"] == 0
        assert state["measurement"]["revision"] == 0
        env.sender.assert_not_called()
