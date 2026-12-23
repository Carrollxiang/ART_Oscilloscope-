"""第二阶段 Web 契约：设备 test/retry、完整反馈 CRUD、版本/超时/取消与显式恢复。

真实 ScopeApplication(mock=True)/FeedbackManager/FeedbackControl/EventBus 与真实
Starlette 应用；只隔离临时配置/日志/静态资源，并把 ART 构造和反馈 sender 工厂
替换为断言失败替身。所有请求都通过真实 HTTP/星标路由与共享 Control 执行。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from starlette.testclient import TestClient

from scope.application import ScopeApplication
from scope.config.settings import SettingsStore
from scope.hardware import DeviceConfig
from scope.io.feedback_worker import FeedbackWorker
from scope.runtime import MeasurementSpec
from scope.runtime.pid_controller import PidConfig
from scope.web import MAX_BODY_BYTES, create_web_app

from phase2_support import (
    BASE, FEEDBACK_RESULT_FIELDS, ORIGIN, PID_FIELDS, SPEC_FIELDS,
    TARGET_FIELDS, ad9910_target, apply_payload, auth_headers, dac_target,
    get_feedback, get_state, install_feedback_submit_spy,
    install_measurement_submit_spy, legacy_document, login, pid_config,
    reference_worker_dto, small_config, small_params, wait_feedback,
    wait_restore_terminal, wait_state, wait_threads_clean, wait_until,
    web_env, worker_config, write_json, ws_headers,
)


def assert_feedback_result_shape(body, *, action=None, worker_id=None):
    """反馈命令统一回执字段；错误/超时回执必须保留可观察的失败信息。"""
    assert isinstance(body, dict)
    assert FEEDBACK_RESULT_FIELDS <= set(body), sorted(set(body))
    assert isinstance(body["ok"], bool)
    assert isinstance(body["action"], str) and body["action"]
    if action is not None:
        assert body["action"] == action
    assert isinstance(body["worker_id"], str)
    if worker_id is not None:
        assert body["worker_id"] == worker_id
    assert isinstance(body["request_id"], str) and body["request_id"]
    assert type(body["change_id"]) is int and body["change_id"] >= 0
    assert body["error_code"] is None or isinstance(body["error_code"], str)
    assert isinstance(body["message"], str)
    if not body["ok"]:
        assert body["error_code"], body
    return body


# ═════════════════════════════════════════════════════════════════════════
# 设备通讯测试 / 人工 retry
# ═════════════════════════════════════════════════════════════════════════


def test_device_test_uses_shared_control_and_mock_is_not_reported_as_success(tmp_path, monkeypatch):
    """POST /api/device/test 经 ConfigControl action=test；mock 明确失败且不触碰 ART/状态。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        changes = []
        real_submit = env.app.config_control.submit

        def spy(params, config, *, action="apply"):
            change = real_submit(params, config, action=action)
            changes.append(change)
            return change

        monkeypatch.setattr(env.app.config_control, "submit", spy)
        raw = env.app.event_bus.subscribe("frame.raw")

        response = env.client.post("/api/device/test", json=apply_payload(), headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is False, "mock 下通讯测试不得伪装成功"
        assert body["action"] == "test" and body["outcome"] == "mock"
        assert body["request_id"] == changes[0].request_id
        assert body["change_id"] == changes[0].change_id
        assert changes[0].action == "test"
        assert changes[0].completion.done() and not changes[0].completion.cancelled()
        assert changes[0].completion.result(timeout=0).outcome == "mock"
        assert body["message"] and "模拟" in body["message"]
        # 测试不是应用：不改变设备代次/配置版本，不构造 ART/模拟器、不产生帧。
        assert body["status"] is None or body["status"]["state"] == "stopped"
        env.art.assert_not_called()
        env.sender.assert_not_called()
        assert raw.qsize == 0
        state = get_state(env.client)
        assert state["device"]["state"] == "stopped"
        assert state["device"]["generation"] == 0
        assert state["device"]["config_revision"] == 0
        assert state["device"]["active"] is None
        assert state["latest_fitted"] is None
        assert state["measurement"]["revision"] == 0
        env.sender.assert_not_called()


def test_device_test_and_retry_reject_bad_auth_and_bodies_before_control(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        calls = []
        real_submit = env.app.config_control.submit

        def spy(params, config, *, action="apply"):
            calls.append(action)
            return real_submit(params, config, action=action)

        monkeypatch.setattr(env.app.config_control, "submit", spy)
        valid = apply_payload()
        good_headers = auth_headers(token)

        # 1) 无令牌/错误 token/跨源/缺 cookie 一律 403，不进入 Control。
        for url, payload in (("/api/device/test", valid), ("/api/device/retry", {})):
            for headers in (
                {"Origin": ORIGIN},
                {"Origin": ORIGIN, "X-Scope-Token": "wrong"},
                auth_headers(token, origin="http://evil.example"),
            ):
                response = env.client.post(url, json=payload, headers=headers)
                assert response.status_code == 403, (url, headers, response.text)
                assert response.json()["error_code"] == "forbidden"
        saved_cookies = dict(env.client.cookies)
        env.client.cookies.clear()
        for url, payload in (("/api/device/test", valid), ("/api/device/retry", {})):
            response = env.client.post(url, json=payload, headers=good_headers)
            assert response.status_code == 403 and response.json()["error_code"] == "forbidden"
        for name, value in saved_cookies.items():
            env.client.cookies.set(name, value)

        # 2) 结构/类型/未知字段/非有限数/超长输入在路由边界拒绝。
        for url, payload in (("/api/device/test", valid), ("/api/device/retry", {})):
            for bad in (
                payload | {"extra": 1},
                [payload],
                "not-an-object",
            ):
                response = env.client.post(url, json=bad, headers=good_headers)
                assert response.status_code == 400, (url, bad, response.text)
                assert response.json()["error_code"] == "invalid_request"
            raw_text = "{not json"
            response = env.client.post(
                url, content=raw_text,
                headers={**good_headers, "Content-Type": "application/json"},
            )
            assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"

        # test 与 apply 同形：缺段/未知段内字段/类型错误/NaN 均 400。
        for bad in (
            {"art_params": valid["art_params"]},
            {"device_config": valid["device_config"]},
            {**valid, "art_params": {**valid["art_params"], "extra": 1}},
            {**valid, "device_config": {**valid["device_config"], "extra": 1}},
            {**valid, "device_config": {**valid["device_config"], "sample_rate": "fast"}},
        ):
            response = env.client.post("/api/device/test", json=bad, headers=good_headers)
            assert response.status_code == 400, (bad, response.text)
            assert response.json()["error_code"] == "invalid_request"
        bad_raw = '{"art_params":{"device_name":"x"},"device_config":{"sample_rate":NaN}}'
        response = env.client.post(
            "/api/device/test", content=bad_raw,
            headers={**good_headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"

        # retry body 必须精确为 {}。
        for bad in (
            {"art_params": valid["art_params"]},
            {**valid},
            {"draft": {"sample_rate": 1}},
            {"action": "apply"},
        ):
            response = env.client.post("/api/device/retry", json=bad, headers=good_headers)
            assert response.status_code == 400, (bad, response.text)
            assert response.json()["error_code"] == "invalid_request"

        # 超长请求体 413。
        oversized = json.dumps(valid | {"padding": "x" * (MAX_BODY_BYTES + 100)})
        response = env.client.post(
            "/api/device/test", content=oversized,
            headers={**good_headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 413
        assert response.json()["error_code"] == "payload_too_large"

        assert calls == [], f"非法请求不得提交共享 Control: {calls}"
        state = get_state(env.client)
        assert state["device"]["state"] == "stopped"
        assert state["device"]["config_revision"] == 0 and state["device"]["generation"] == 0
        assert state["measurement"]["revision"] == 0
        env.art.assert_not_called()
        env.sender.assert_not_called()


def test_device_retry_uses_last_applied_config_and_never_reads_a_draft(tmp_path, monkeypatch):
    """retry {} 经 action=retry 提交空参数；核心沿用最后生效配置，页面草稿不参与。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        applied = env.client.post(
            "/api/device/apply",
            json=apply_payload(config=small_config(sample_rate=4000, record_length=400)),
            headers=headers,
        )
        assert applied.status_code == 200 and applied.json()["ok"] is True
        generation = applied.json()["status"]["generation"]
        state = wait_state(
            env.client,
            lambda s: s["device"]["state"] == "simulating"
            and s["device"]["generation"] == generation,
            message="retry 前已显式应用配置",
        )
        assert state["device"]["config_revision"] == 1
        assert state["device"]["active"]["sample_rate"] == 4000
        assert state["device"]["active"]["record_length"] == 400

        changes = []
        real_submit = env.app.config_control.submit

        def spy(params, config, *, action="apply"):
            change = real_submit(params, config, action=action)
            changes.append((params, config, action, change))
            return change

        monkeypatch.setattr(env.app.config_control, "submit", spy)
        response = env.client.post("/api/device/retry", json={}, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is False and body["action"] == "retry" and body["outcome"] == "mock"
        assert changes, "retry 必须经共享 ConfigControl 提交"
        params, config, action, change = changes[0]
        assert action == "retry"
        assert params == {} and config == DeviceConfig(), "retry 只提交占位空参数，不携带任何页面草稿"
        assert body["request_id"] == change.request_id and body["change_id"] == change.change_id
        assert change.completion.done()
        assert body["message"] and "模拟" in body["message"]

        # 核心仍保持最后生效配置与代次，不因 retry 的 mock 结果改变/回退。
        assert env.app.device_manager._settings.config.sample_rate == 4000
        assert env.app.device_manager._settings.config.record_length == 400
        after = wait_state(
            env.client,
            lambda s: s["device"]["state"] == "simulating"
            and s["device"]["generation"] == generation,
            message="retry 后设备仍为最后生效配置",
        )
        assert after["device"]["config_revision"] == 1
        assert after["device"]["active"]["sample_rate"] == 4000
        assert after["device"]["active"]["record_length"] == 400
        env.art.assert_not_called()
        env.sender.assert_not_called()


@pytest.mark.parametrize("route", ["test", "retry"])
def test_device_test_or_retry_timeout_is_unknown_and_does_not_cancel_core(
    tmp_path, monkeypatch, route,
):
    with web_env(tmp_path, monkeypatch, action_timeout_s=0.25) as env:
        token = login(env.client)
        headers = auth_headers(token)
        changes = []
        real_submit = env.app.config_control.submit

        def spy(params, config, *, action="apply"):
            change = real_submit(params, config, action=action)
            changes.append(change)
            return change

        monkeypatch.setattr(env.app.config_control, "submit", spy)
        real_execute = env.app.device_manager.execute

        def delayed_execute(change):
            time.sleep(1.0)
            return real_execute(change)

        monkeypatch.setattr(env.app.device_manager, "execute", delayed_execute)

        url = "/api/device/test" if route == "test" else "/api/device/retry"
        payload = apply_payload() if route == "test" else {}
        started = time.monotonic()
        response = env.client.post(url, json=payload, headers=headers)
        elapsed = time.monotonic() - started

        assert response.status_code == 504, response.text
        body = response.json()
        assert body["ok"] is False and body["outcome"] == "unknown"
        assert body["error_code"] == "wait_timeout" and body["message"]
        assert changes, "请求未到达共享 ConfigControl"
        change = changes[0]
        assert body["request_id"] == change.request_id
        assert body["change_id"] == change.change_id
        assert body.get("action", route) == route
        # 实际进入等待超时窗口，而不是等核心完成或提前返回。
        assert 0.2 <= elapsed < 0.9, elapsed

        assert not change.completion.cancelled() and not change.completion.done()
        wait_until(lambda: change.completion.done(), timeout=4.0,
                   message="超时后设备核心命令仍完成")
        result = change.completion.result(timeout=1)
        assert not change.completion.cancelled()
        assert result.ok is False and result.outcome == "mock" and result.action == route
        state = get_state(env.client)
        assert state["device"]["state"] == "stopped"
        assert state["device"]["generation"] == 0 and state["device"]["config_revision"] == 0
        assert state["latest_fitted"] is None
        env.art.assert_not_called()
        env.sender.assert_not_called()


# ═════════════════════════════════════════════════════════════════════════
# 反馈 HTTP：GET /api/feedback + 经共享 FeedbackControl 的全部写路由
# ═════════════════════════════════════════════════════════════════════════


def _apply_measurements(client, headers, *specs):
    response = client.put("/api/measurements", json={"specs": list(specs)}, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["outcome"] == "applied", body
    return body


def _find_worker(feedback, worker_id):
    matches = [worker for worker in feedback["workers"] if worker["worker_id"] == worker_id]
    assert len(matches) == 1, (worker_id, feedback)
    return reference_worker_dto(matches[0])


def _prepare_running_worker(env, headers, *, worker_id="w-test", tag="signal",
                            **pid_overrides):
    """真实 core：先让测量生效，再加一个无目标 worker（可在无设备/无输出下运行）。"""
    if not any(spec["tag"] == tag for spec in get_state(env.client)["measurement"]["specs"]):
        _apply_measurements(env.client, headers, {"tag": tag, "channel": 0, "feature": "Mean"})
    payload = worker_config(worker_id, tag, **pid_overrides)
    response = env.client.post("/api/feedback/workers", json=payload, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert_feedback_result_shape(body, action="add", worker_id=worker_id)
    assert body["ok"] is True, body
    return payload


def test_feedback_get_and_add_expose_complete_authoritative_editing_data(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        raw = env.app.event_bus.subscribe("frame.raw")

        empty = get_feedback(env.client)
        assert empty["workers"] == [] and empty["running_count"] == 0 and empty["total_count"] == 0
        assert set(empty) >= {"ok", "workers", "running_count", "total_count"}

        _apply_measurements(env.client, headers, {"tag": "signal", "channel": 0, "feature": "Mean"})
        payload = worker_config(
            "w-test", "signal", preset_value=1.25, kp=0.04, ki=0.01, kd=0.002,
            i_limit=0.2, output_limit=0.3, window_size=12, deadband=0.02,
            max_error_ratio=0.25, trend_window=7,
        )
        response = env.client.post("/api/feedback/workers", json=payload, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="add", worker_id="w-test")
        assert body["ok"] is True, body
        assert changes and changes[-1].action == "add"
        change = changes[-1].change
        assert change.completion.done() and not change.completion.cancelled()
        assert change.completion.result(timeout=0)["ok"] is True
        assert body["request_id"] == change.request_id and body["change_id"] == change.change_id
        # add 经 raw_config 进入 Manager 权威校验；路由不复制业务规则。
        assert change.raw_config["worker_id"] == "w-test"
        assert change.raw_config["measurement_key"] == "signal"
        assert change.raw_config["pid_config"] == payload["pid_config"]
        assert PidConfig(**change.raw_config["pid_config"]) == PidConfig(**payload["pid_config"])

        feedback = get_feedback(env.client)
        assert feedback["total_count"] == 1 and feedback["running_count"] == 1
        worker = _find_worker(feedback, "w-test")
        assert worker["measurement_key"] == "signal"
        assert worker["status"] == "running"
        assert worker["pid_revision"] == 0
        assert worker["pid_config"] == payload["pid_config"]
        assert worker["target"] is None
        assert set(worker["pid_config"]) == PID_FIELDS and len(PID_FIELDS) == 10

        # state.feedback 是实时锁存，GET /api/feedback 是权威编辑数据；二者无需新帧。
        state = wait_state(
            env.client,
            lambda s: s["feedback"].get("known") is True
            and s["feedback"]["total_count"] == 1
            and s["feedback"]["running_count"] == 1,
            message="反馈状态锁存",
        )
        assert state["feedback"]["workers"][0]["worker_id"] == "w-test"
        assert state["feedback"]["workers"][0]["status"] == "running"
        assert state["latest_fitted"] is None and raw.qsize == 0
        assert state["device"]["state"] == "stopped"
        assert state["device"]["output_allowed"] is False
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_feedback_add_rejects_duplicate_and_invalid_workers_without_mutating(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _prepare_running_worker(env, headers, worker_id="w-exist", kp=0.05)
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        before = get_feedback(env.client)
        original = _find_worker(before, "w-exist")

        # 重复 worker_id：业务失败 200 ok:false，原 worker 完全不变。
        duplicate = worker_config("w-exist", "signal", kp=0.9)
        response = env.client.post("/api/feedback/workers", json=duplicate, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="add", worker_id="w-exist")
        assert body["ok"] is False and body["message"]
        assert changes and changes[-1].action == "add"
        assert changes[-1].change.completion.done()
        after = get_feedback(env.client)
        assert after["total_count"] == 1
        assert _find_worker(after, "w-exist") == original

        # 业务校验失败（窗口 0）同样 200 ok:false；不新增、不改原 worker。
        invalid_window = worker_config("w-window", "signal", window_size=0)
        response = env.client.post("/api/feedback/workers", json=invalid_window, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="add", worker_id="w-window")
        assert body["ok"] is False and body["error_code"] and body["message"]
        assert _find_worker(get_feedback(env.client), "w-exist") == original
        assert [w["worker_id"] for w in get_feedback(env.client)["workers"]] == ["w-exist"]

        # 非法数值/非有限值在 JSON 边界拒绝；负 trend_window 由权威校验拒绝。
        bad_raw = (
            '{"worker_id":"w-nan","measurement_key":"signal","pid_config":'
            '{"preset_value":NaN,"kp":0.03,"ki":0,"kd":0,"i_limit":0.1,'
            '"output_limit":0.1,"window_size":10,"deadband":0,"max_error_ratio":0.3,'
            '"trend_window":5},"target":null}'
        )
        response = env.client.post(
            "/api/feedback/workers", content=bad_raw,
            headers={**headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"
        invalid_trend = worker_config("w-trend", "signal", trend_window=-1)
        response = env.client.post("/api/feedback/workers", json=invalid_trend, headers=headers)
        assert response.status_code == 200, response.text
        assert response.json()["ok"] is False

        # 结构缺字段/未知字段/错类型在路由边界 400，且不提交 Control。
        submitted = len(changes)
        base = worker_config("w-struct", "signal")
        bad_bodies = [
            {key: value for key, value in base.items() if key != "target"},
            {key: value for key, value in base.items() if key != "pid_config"},
            base | {"extra": 1},
            {**base, "pid_config": {**base["pid_config"], "extra": 1}},
            {**base, "pid_config": {**base["pid_config"], "window_size": "ten"}},
            {**base, "target": "not-a-target"},
            {**base, "target": {"type": "UnknownTarget", "ip": "127.0.0.1"}},
        ]
        for bad in bad_bodies:
            response = env.client.post("/api/feedback/workers", json=bad, headers=headers)
            assert response.status_code in (200, 400), (bad, response.text)
            assert response.status_code == 400 or response.json()["ok"] is False
        assert len(changes) == submitted, "纯结构/目标类型错误不应提交共享 Control"
        assert [w["worker_id"] for w in get_feedback(env.client)["workers"]] == ["w-exist"]
        env.sender.assert_not_called()


def test_feedback_update_pid_revision_and_invalid_values(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _prepare_running_worker(env, headers, worker_id="w-pid", kp=0.03)
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        original = _find_worker(get_feedback(env.client), "w-pid")
        assert original["pid_revision"] == 0

        new_pid = pid_config(kp=0.07, ki=0.02, kd=0.001, window_size=20, preset_value=3.5)
        response = env.client.put(
            "/api/feedback/workers/w-pid/pid",
            json={"pid_config": new_pid, "expected_pid_revision": 0},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="update_pid", worker_id="w-pid")
        assert body["ok"] is True, body
        assert changes[-1].action == "update_pid"
        assert changes[-1].change.expected_pid_revision == 0
        worker = _find_worker(get_feedback(env.client), "w-pid")
        assert worker["pid_config"] == new_pid
        assert worker["pid_revision"] == 1
        assert worker["status"] == "running"
        wait_state(
            env.client,
            lambda s: s["feedback"].get("known") is True
            and s["feedback"]["workers"][0]["pid_revision"] == 1,
            message="PID revision 状态锁存",
        )

        # 旧 expected_pid_revision 拒绝：不修改 PID、不递增 revision。
        stale_pid = pid_config(kp=0.09, window_size=20, preset_value=3.5)
        response = env.client.put(
            "/api/feedback/workers/w-pid/pid",
            json={"pid_config": stale_pid, "expected_pid_revision": 0},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="update_pid", worker_id="w-pid")
        assert body["ok"] is False and body["error_code"] and body["message"]
        assert "PID" in body["message"] or "版本" in body["message"] or "changed" in body["message"]
        unchanged = _find_worker(get_feedback(env.client), "w-pid")
        assert unchanged == worker
        assert unchanged["pid_config"]["kp"] == 0.07
        assert unchanged["pid_revision"] == 1

        # 窗口 0 / 非法窗口类型拒绝（业务/结构边界），仍保持不变。
        bad_window = pid_config(kp=0.5, window_size=0)
        response = env.client.put(
            "/api/feedback/workers/w-pid/pid",
            json={"pid_config": bad_window, "expected_pid_revision": 1},
            headers=headers,
        )
        assert response.status_code in (200, 400), response.text
        if response.status_code == 200:
            body = response.json()
            assert_feedback_result_shape(body, action="update_pid", worker_id="w-pid")
            assert body["ok"] is False and body["error_code"]
        else:
            assert response.json()["error_code"] == "invalid_request"
        assert _find_worker(get_feedback(env.client), "w-pid") == worker

        # NaN 在 JSON 边界拒绝；未知字段/错误类型 400。
        nan_raw = (
            '{"pid_config":{"preset_value":2,"kp":NaN,"ki":0,"kd":0,'
            '"i_limit":0.1,"output_limit":0.1,"window_size":10,"deadband":0,'
            '"max_error_ratio":0.3,"trend_window":5},"expected_pid_revision":1}'
        )
        response = env.client.put(
            "/api/feedback/workers/w-pid/pid", content=nan_raw,
            headers={**headers, "Content-Type": "application/json"},
        )
        assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"
        for bad in (
            {"pid_config": new_pid, "expected_pid_revision": 1, "extra": 1},
            {"pid_config": new_pid},
            {"pid_config": new_pid, "expected_pid_revision": "one"},
            {"pid_config": {**new_pid, "extra": 1}, "expected_pid_revision": 1},
            {"pid_config": {key: value for key, value in new_pid.items() if key != "kp"},
             "expected_pid_revision": 1},
        ):
            response = env.client.put(
                "/api/feedback/workers/w-pid/pid", json=bad, headers=headers,
            )
            assert response.status_code == 400, (bad, response.text)
            assert response.json()["error_code"] == "invalid_request"
        assert _find_worker(get_feedback(env.client), "w-pid") == worker

        # 使用当前 revision 的新请求成功并递增到 2。
        second_pid = pid_config(kp=0.11, window_size=30, preset_value=4.0)
        response = env.client.put(
            "/api/feedback/workers/w-pid/pid",
            json={"pid_config": second_pid, "expected_pid_revision": 1},
            headers=headers,
        )
        assert response.status_code == 200 and response.json()["ok"] is True, response.text
        updated = _find_worker(get_feedback(env.client), "w-pid")
        assert updated["pid_config"] == second_pid and updated["pid_revision"] == 2

        # 不存在的 worker：业务失败 200 ok:false（带 error_code），不返回假成功。
        response = env.client.put(
            "/api/feedback/workers/w-missing/pid",
            json={"pid_config": new_pid, "expected_pid_revision": 0},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="update_pid", worker_id="w-missing")
        assert body["ok"] is False and body["error_code"]
        env.sender.assert_not_called()


def test_feedback_update_target_pauses_requires_resume_and_removes_with_null(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _prepare_running_worker(env, headers, worker_id="w-target")
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        original = _find_worker(get_feedback(env.client), "w-target")
        assert original["target"] is None and original["status"] == "running"
        assert original["pid_revision"] == 0

        # 更新到 DAC 目标（回环地址，仅作为目标配置；不得创建 sender 或连接）。
        target = dac_target(ip="127.0.0.1", port=9, scale=2.5)
        response = env.client.put(
            "/api/feedback/workers/w-target/target",
            json={"target": target, "expected_pid_revision": 0},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="update_target", worker_id="w-target")
        assert body["ok"] is True, body
        assert changes[-1].action == "update_target"
        assert getattr(changes[-1].change, "expected_pid_revision", None) == 0
        updated = _find_worker(get_feedback(env.client), "w-target")
        assert updated["target"] == target
        assert updated["pid_revision"] == 1
        # 核心 require_resume / 无输出许可：绝不能因更新成功就变为 running 或创建 sender。
        assert updated["status"] == "paused"
        state = wait_state(
            env.client,
            lambda s: s["feedback"].get("known") is True
            and s["feedback"]["total_count"] == 1
            and s["feedback"]["running_count"] == 0,
            message="目标更新后核心仍暂停",
        )
        status_dto = state["feedback"]["workers"][0]
        assert status_dto["status"] == "paused"
        assert status_dto["stop_reason"], "目标更新后应显示核心暂停原因"
        assert "禁止输出" in status_dto["stop_reason"] or "手动恢复" in status_dto["stop_reason"]
        assert state["device"]["output_allowed"] is False
        env.sender.assert_not_called()
        env.art.assert_not_called()

        # 旧 expected_pid_revision：拒绝且原 worker 完整不变（目标/暂停/revision 均不变）。
        response = env.client.put(
            "/api/feedback/workers/w-target/target",
            json={"target": None, "expected_pid_revision": 0},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="update_target", worker_id="w-target")
        assert body["ok"] is False and body["error_code"] and body["message"]
        assert "PID" in body["message"] or "版本" in body["message"] or "changed" in body["message"]
        assert _find_worker(get_feedback(env.client), "w-target") == updated
        assert get_feedback(env.client)["running_count"] == 0
        env.sender.assert_not_called()

        # 非法目标结构/业务值不得替换 worker。
        bad_targets = [
            {"type": "DACTarget", "ip": "", "port": 9, "scale": 1.0},
            {"type": "DACTarget", "ip": "127.0.0.1", "port": 0, "scale": 1.0},
            {"type": "DACTarget", "ip": "127.0.0.1", "port": 9, "scale": None},
            {"type": "Ad9910Target", "ip": "127.0.0.1"},
            {"type": "UnknownTarget", "ip": "127.0.0.1", "port": 9},
        ]
        for bad in bad_targets:
            response = env.client.put(
                "/api/feedback/workers/w-target/target",
                json={"target": bad, "expected_pid_revision": 1},
                headers=headers,
            )
            assert response.status_code in (200, 400), (bad, response.text)
            if response.status_code == 200:
                body = response.json()
                assert_feedback_result_shape(body, action="update_target", worker_id="w-target")
                assert body["ok"] is False and body["error_code"]
            else:
                assert response.json()["error_code"] == "invalid_request"
            assert _find_worker(get_feedback(env.client), "w-target") == updated

        # 当前 revision + target=null：显式移除目标成功（不是缺字段歧义）。
        response = env.client.put(
            "/api/feedback/workers/w-target/target",
            json={"target": None, "expected_pid_revision": 1},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="update_target", worker_id="w-target")
        assert body["ok"] is True, body
        removed = _find_worker(get_feedback(env.client), "w-target")
        assert removed["target"] is None
        assert removed["pid_revision"] == 2
        assert removed["pid_config"] == original["pid_config"]
        assert removed["measurement_key"] == "signal"
        assert removed["status"] in {"running", "paused"}
        # 无目标worker不创建真实输出 sender；即使核心选择继续暂停也保持有效。
        env.sender.assert_not_called()
        assert get_feedback(env.client)["total_count"] == 1

        # 缺 target 键与未知字段是结构错误，不能与显式 null 混淆。
        for bad_body in (
            {"expected_pid_revision": 2},
            {"target": None, "expected_pid_revision": 2, "extra": 1},
            {"target": None},
            {"target": None, "expected_pid_revision": "two"},
        ):
            response = env.client.put(
                "/api/feedback/workers/w-target/target", json=bad_body, headers=headers,
            )
            assert response.status_code == 400, (bad_body, response.text)
            assert response.json()["error_code"] == "invalid_request"
        assert _find_worker(get_feedback(env.client), "w-target") == removed
        env.sender.assert_not_called()


def test_feedback_pause_resume_remove_and_resume_cannot_bypass_core_permission(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _prepare_running_worker(env, headers, worker_id="w-ctl")
        changes = install_feedback_submit_spy(env.app, monkeypatch)

        # 1) pause：真实核心暂停，状态锁存 running_count=0。
        response = env.client.post("/api/feedback/workers/w-ctl/pause", json={}, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="pause", worker_id="w-ctl")
        assert body["ok"] is True, body
        paused = _find_worker(get_feedback(env.client), "w-ctl")
        assert paused["status"] == "paused"
        wait_state(
            env.client,
            lambda s: s["feedback"].get("known") is True
            and s["feedback"]["running_count"] == 0,
            message="pause 后 running_count=0",
        )

        # 2) resume 无目标任务：真实核心允许恢复为 running。
        response = env.client.post("/api/feedback/workers/w-ctl/resume", json={}, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="resume", worker_id="w-ctl")
        assert body["ok"] is True, body
        running = _find_worker(get_feedback(env.client), "w-ctl")
        assert running["status"] == "running"
        wait_state(
            env.client,
            lambda s: s["feedback"].get("known") is True
            and s["feedback"]["running_count"] == 1,
            message="无目标 resume 后 running_count=1",
        )

        # 3) 加真实目标后核心强制暂停；人工 resume 回执不能满足输出许可。
        target = dac_target(ip="127.0.0.1", port=9, scale=1.0)
        response = env.client.put(
            "/api/feedback/workers/w-ctl/target",
            json={"target": target, "expected_pid_revision": 0},
            headers=headers,
        )
        assert response.status_code == 200 and response.json()["ok"] is True, response.text
        target_worker = _find_worker(get_feedback(env.client), "w-ctl")
        assert target_worker["status"] == "paused"
        rev = target_worker["pid_revision"]

        response = env.client.post("/api/feedback/workers/w-ctl/resume", json={}, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="resume", worker_id="w-ctl")
        # resume 只是人工放行请求：即使某实现回执 ok=true，也绝不能据此推断 running/已许可。
        if not body["ok"]:
            assert body["error_code"]
            assert "禁止输出" in body["message"] or "恢复" in body["message"] or "等待" in body["message"]
        after_resume = _find_worker(get_feedback(env.client), "w-ctl")
        assert after_resume["status"] == "paused", "mock/无输出许可下人工 resume 后仍必须暂停"
        assert after_resume["pid_revision"] == rev
        state = wait_state(
            env.client,
            lambda s: s["feedback"].get("known") is True and s["feedback"]["total_count"] == 1,
            message="resume 后反馈状态",
        )
        assert state["feedback"]["running_count"] == 0
        stop_reason = state["feedback"]["workers"][0]["stop_reason"]
        assert stop_reason and ("禁止输出" in stop_reason or "手动恢复" in stop_reason)
        assert state["device"]["output_allowed"] is False
        env.sender.assert_not_called()
        env.art.assert_not_called()

        # 4) remove：真实核心移除并清理；无目标/有目标均不创建 sender。
        response = env.client.delete("/api/feedback/workers/w-ctl", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="remove", worker_id="w-ctl")
        assert body["ok"] is True, body
        feedback = get_feedback(env.client)
        assert feedback["workers"] == [] and feedback["total_count"] == 0 and feedback["running_count"] == 0
        wait_state(
            env.client,
            lambda s: s["feedback"].get("known") is True
            and s["feedback"]["total_count"] == 0,
            message="remove 后 total_count=0",
        )
        actions = [entry.action for entry in changes]
        assert actions[:4] == ["pause", "resume", "update_target", "resume"], actions
        assert actions[-1] == "remove"
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_feedback_write_routes_require_auth_same_origin_and_strict_bodies(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _prepare_running_worker(env, headers, worker_id="w-auth")
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        before = get_feedback(env.client)
        pid = pid_config(kp=0.08)

        cases = [
            ("POST", "/api/feedback/workers", worker_config("w-extra", "signal")),
            ("PUT", "/api/feedback/workers/w-auth/pid",
             {"pid_config": pid, "expected_pid_revision": 0}),
            ("PUT", "/api/feedback/workers/w-auth/target",
             {"target": None, "expected_pid_revision": 0}),
            ("POST", "/api/feedback/workers/w-auth/pause", {}),
            ("POST", "/api/feedback/workers/w-auth/resume", {}),
            ("DELETE", "/api/feedback/workers/w-auth", None),
            ("POST", "/api/feedback/batch",
             {"configs": [worker_config("w-batch", "signal")], "expected_measurement_revision": 1}),
        ]
        for method, url, payload in cases:
            kwargs = {} if payload is None else {"json": payload}
            # 1) 缺 token / 跨源 / 错 token / 缺 cookie 均 403，不进入 Control。
            for bad_headers in (
                {"Origin": ORIGIN},
                {"Origin": ORIGIN, "X-Scope-Token": "wrong"},
                auth_headers(token, origin="http://evil.example"),
            ):
                response = env.client.request(method, url, headers=bad_headers, **kwargs)
                assert response.status_code == 403, (method, url, bad_headers, response.text)
                assert response.json()["error_code"] == "forbidden"
            saved = dict(env.client.cookies)
            env.client.cookies.clear()
            response = env.client.request(method, url, headers=headers, **kwargs)
            assert response.status_code == 403, (method, url, response.text)
            assert response.json()["error_code"] == "forbidden"
            for name, value in saved.items():
                env.client.cookies.set(name, value)
            # 2) 未认证/跨源违规不得改变任何 worker/状态。
            assert get_feedback(env.client) == before
            env.client.cookies.clear()
            login(env.client)

        # 结构错误严格 400（且不提交 Control）：未知字段/非对象/畸形 JSON。
        structural = [
            ("POST", "/api/feedback/workers",
             worker_config("w-extra", "signal") | {"extra": 1}),
            ("PUT", "/api/feedback/workers/w-auth/pid",
             {"pid_config": pid, "expected_pid_revision": 0, "extra": 1}),
            ("PUT", "/api/feedback/workers/w-auth/target",
             {"target": None, "expected_pid_revision": 0, "extra": 1}),
            ("POST", "/api/feedback/workers/w-auth/pause", {"extra": 1}),
            ("POST", "/api/feedback/workers/w-auth/resume", {"extra": 1}),
            ("POST", "/api/feedback/batch",
             {"configs": [], "expected_measurement_revision": 1, "extra": 1}),
            ("POST", "/api/feedback/batch", {"configs": []}),
        ]
        for method, url, payload in structural:
            response = env.client.request(method, url, json=payload, headers=headers)
            assert response.status_code == 400, (method, url, payload, response.text)
            assert response.json()["error_code"] == "invalid_request"
        for method, url in (
            ("POST", "/api/feedback/workers"),
            ("POST", "/api/feedback/workers/w-auth/pause"),
            ("POST", "/api/feedback/batch"),
        ):
            response = env.client.request(
                method, url, content="{not json",
                headers={**headers, "Content-Type": "application/json"},
            )
            assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"

        assert changes == [], "未认证/结构错误请求不得提交共享 FeedbackControl"
        assert get_feedback(env.client) == before
        env.sender.assert_not_called()


def test_feedback_batch_is_atomic_and_checks_expected_measurement_revision(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _prepare_running_worker(env, headers, worker_id="w-keep", tag="signal")
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        before = get_feedback(env.client)
        revision = get_state(env.client)["measurement"]["revision"]
        assert revision == 1
        keep = _find_worker(before, "w-keep")

        # 1) 批次内存在非法项（窗口 0）：整批拒绝，旧 worker 保留，新 worker 一个也不加入。
        invalid_batch = [worker_config("w-new", "signal"), worker_config("w-bad", "signal", window_size=0)]
        response = env.client.post(
            "/api/feedback/batch",
            json={"configs": invalid_batch, "expected_measurement_revision": revision},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="load_batch")
        assert body["ok"] is False and body["error_code"] and body["message"]
        assert changes[-1].action == "load_batch"
        assert changes[-1].change.expected_measurement_revision == revision
        assert changes[-1].change.config_list == invalid_batch
        after = get_feedback(env.client)
        assert [worker["worker_id"] for worker in after["workers"]] == ["w-keep"]
        assert _find_worker(after, "w-keep") == keep

        # 2) expected_measurement_revision 过期：整批拒绝且原 worker 保留。
        stale_batch = [worker_config("w-b1", "signal"), worker_config("w-b2", "signal")]
        response = env.client.post(
            "/api/feedback/batch",
            json={"configs": stale_batch, "expected_measurement_revision": revision - 1},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="load_batch")
        assert body["ok"] is False and body["error_code"] and body["message"]
        assert "测量" in body["message"] or "revision" in body["message"] or "版本" in body["message"]
        assert [worker["worker_id"] for worker in get_feedback(env.client)["workers"]] == ["w-keep"]
        assert _find_worker(get_feedback(env.client), "w-keep") == keep

        # 3) 重复 worker_id 也是整批校验失败：不能先替换部分任务。
        duplicate_batch = [worker_config("w-b1", "signal"), worker_config("w-b1", "signal")]
        response = env.client.post(
            "/api/feedback/batch",
            json={"configs": duplicate_batch, "expected_measurement_revision": revision},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        assert response.json()["ok"] is False
        assert [worker["worker_id"] for worker in get_feedback(env.client)["workers"]] == ["w-keep"]

        # 4) 当前版本 + 有效批次：真实核心整批替换旧 worker。
        response = env.client.post(
            "/api/feedback/batch",
            json={"configs": stale_batch, "expected_measurement_revision": revision},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="load_batch")
        assert body["ok"] is True, body
        assert changes[-1].action == "load_batch"
        assert changes[-1].change.expected_measurement_revision == revision
        after = get_feedback(env.client)
        assert [worker["worker_id"] for worker in after["workers"]] == ["w-b1", "w-b2"]
        for worker_id in ("w-b1", "w-b2"):
            worker = _find_worker(after, worker_id)
            assert worker["status"] == "running" and worker["target"] is None
        assert after["running_count"] == 2 and after["total_count"] == 2
        wait_state(
            env.client,
            lambda s: s["feedback"].get("known") is True
            and s["feedback"]["total_count"] == 2
            and s["feedback"]["running_count"] == 2,
            message="batch 后的权威反馈状态",
        )
        # 旧 worker 已不在列表中。
        assert all(worker["worker_id"] != "w-keep" for worker in after["workers"])
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_feedback_pid_revision_not_reused_after_remove_or_batch_exclusion(tmp_path, monkeypatch):
    """直接移除或批次排除后同名重建不回退版本；旧编辑失败，合法编辑与批次原子性保留。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _apply_measurements(env.client, headers, {"tag": "signal", "channel": 0, "feature": "Mean"})
        stale_target = dac_target(ip="127.0.0.1", port=9, scale=1.5)

        def add(worker_id, **pid):
            response = env.client.post(
                "/api/feedback/workers",
                json=worker_config(worker_id, "signal", **pid),
                headers=headers,
            )
            assert response.status_code == 200 and response.json()["ok"] is True, response.text
            return _find_worker(get_feedback(env.client), worker_id)

        def edit_pid(worker_id, pid, expected):
            response = env.client.put(
                f"/api/feedback/workers/{worker_id}/pid",
                json={"pid_config": pid_config(**pid), "expected_pid_revision": expected},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            return response.json()

        def assert_stale_edits_rejected(worker_id, stale_revisions, snapshot, target):
            for stale in stale_revisions:
                body = edit_pid(worker_id, {"kp": 0.6, "window_size": 15}, stale)
                assert_feedback_result_shape(body, action="update_pid", worker_id=worker_id)
                assert body["ok"] is False and body["error_code"]
                response = env.client.put(
                    f"/api/feedback/workers/{worker_id}/target",
                    json={"target": target, "expected_pid_revision": stale},
                    headers=headers,
                )
                assert response.status_code == 200, response.text
                body = response.json()
                assert_feedback_result_shape(body, action="update_target", worker_id=worker_id)
                assert body["ok"] is False and body["error_code"]
                assert _find_worker(get_feedback(env.client), worker_id) == snapshot

        # 1) 直接删除后同名重建：首建 0，推进到 1 后删除，重建从 2 开始。
        first = add("w-direct", kp=0.03)
        assert first["pid_revision"] == 0
        assert edit_pid("w-direct", {"kp": 0.07, "window_size": 20}, 0)["ok"] is True
        response = env.client.delete("/api/feedback/workers/w-direct", headers=headers)
        assert response.status_code == 200 and response.json()["ok"] is True, response.text
        assert get_feedback(env.client)["workers"] == []
        recreated = add("w-direct", kp=0.05, window_size=15)
        assert recreated["pid_revision"] == 2 and recreated["target"] is None
        assert recreated["pid_config"] == pid_config(kp=0.05, window_size=15)
        assert_stale_edits_rejected("w-direct", (0, 1), recreated, stale_target)
        assert edit_pid("w-direct", {"kp": 0.09, "window_size": 25}, 2)["ok"] is True
        response = env.client.put(
            "/api/feedback/workers/w-direct/target",
            json={"target": stale_target, "expected_pid_revision": 3},
            headers=headers,
        )
        assert response.status_code == 200 and response.json()["ok"] is True, response.text
        with_target = _find_worker(get_feedback(env.client), "w-direct")
        assert with_target["target"] == stale_target
        assert with_target["pid_revision"] == 4 and with_target["status"] == "paused"
        response = env.client.delete("/api/feedback/workers/w-direct", headers=headers)
        assert response.status_code == 200 and response.json()["ok"] is True, response.text

        # 2) 批次排除后同名重建：失败批次不改旧任务且不消耗版本，新 ID 首建仍为 0。
        assert add("w-batch", kp=0.03)["pid_revision"] == 0
        assert edit_pid("w-batch", {"kp": 0.07, "window_size": 20}, 0)["ok"] is True
        assert add("w-keep")["pid_revision"] == 0
        revision = get_state(env.client)["measurement"]["revision"]
        response = env.client.post(
            "/api/feedback/batch",
            json={"configs": [worker_config("w-keep", "signal", kp=0.04)],
                  "expected_measurement_revision": revision},
            headers=headers,
        )
        assert response.status_code == 200 and response.json()["ok"] is True, response.text
        after_drop = get_feedback(env.client)
        assert [worker["worker_id"] for worker in after_drop["workers"]] == ["w-keep"]
        kept = _find_worker(after_drop, "w-keep")
        assert kept["pid_revision"] == 1
        response = env.client.post(
            "/api/feedback/batch",
            json={
                "configs": [worker_config("w-batch", "signal"),
                            worker_config("w-bad", "signal", window_size=0)],
                "expected_measurement_revision": revision,
            },
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="load_batch")
        assert body["ok"] is False and body["error_code"]
        after_failed = get_feedback(env.client)
        assert [worker["worker_id"] for worker in after_failed["workers"]] == ["w-keep"]
        assert _find_worker(after_failed, "w-keep") == kept
        response = env.client.post(
            "/api/feedback/batch",
            json={
                "configs": [worker_config("w-batch", "signal", kp=0.05, window_size=15),
                            worker_config("w-fresh", "signal")],
                "expected_measurement_revision": revision,
            },
            headers=headers,
        )
        assert response.status_code == 200 and response.json()["ok"] is True, response.text
        after = get_feedback(env.client)
        assert [worker["worker_id"] for worker in after["workers"]] == ["w-batch", "w-fresh"]
        reused = _find_worker(after, "w-batch")
        fresh = _find_worker(after, "w-fresh")
        assert reused["pid_revision"] == 2 and reused["target"] is None
        assert reused["pid_config"] == pid_config(kp=0.05, window_size=15)
        assert fresh["pid_revision"] == 0
        assert_stale_edits_rejected("w-batch", (0, 1), reused, stale_target)
        assert edit_pid("w-batch", {"kp": 0.11, "window_size": 30}, 2)["ok"] is True
        final = get_feedback(env.client)
        assert _find_worker(final, "w-batch")["pid_revision"] == 3
        assert _find_worker(final, "w-batch")["pid_config"]["kp"] == pytest.approx(0.11)
        assert _find_worker(final, "w-fresh") == fresh
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_feedback_batch_rejected_when_measurement_revision_changes_before_execution(tmp_path, monkeypatch):
    """命令在队列中等待时测量版本被改变：执行边界必须拒绝且保留原 worker。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _prepare_running_worker(env, headers, worker_id="w-keep", tag="signal")
        before = _find_worker(get_feedback(env.client), "w-keep")
        revision = get_state(env.client)["measurement"]["revision"]
        assert revision == 1

        entered, release = threading.Event(), threading.Event()
        manager = env.app._feedback_manager
        real_resume = manager.resume_worker

        async def blocked_resume(worker_id):
            entered.set()
            await asyncio.to_thread(release.wait, 5.0)
            return await real_resume(worker_id)

        monkeypatch.setattr(manager, "resume_worker", blocked_resume)
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        # 先让反馈命令消费者阻塞在一条无害的 resume 上，再排队 batch。
        blocker = env.app.feedback_control.submit("resume", "w-keep")
        assert entered.wait(3.0), "反馈命令消费者未进入可控等待"

        updated = env.app.measurement_control.submit(
            [MeasurementSpec(tag="signal", channel=0, feature="Mean")], source="web",
        )
        assert updated.completion.result(timeout=5).ok is True
        wait_state(
            env.client,
            lambda s: s["measurement"]["revision"] == revision + 1,
            message="执行前测量 revision 已改变",
        )

        batch_body = {
            "configs": [worker_config("w-new", "signal")],
            "expected_measurement_revision": revision,
        }
        response_box = {}

        def send_batch():
            response_box["response"] = env.client.post(
                "/api/feedback/batch", json=batch_body, headers=headers,
            )

        sender_thread = threading.Thread(target=send_batch, daemon=True)
        sender_thread.start()
        wait_until(
            lambda: any(entry.action == "load_batch" for entry in changes),
            timeout=5.0, message="batch 已入队等待执行",
        )
        release.set()
        sender_thread.join(timeout=8.0)
        assert not sender_thread.is_alive()
        assert not blocker.completion.cancelled()
        assert blocker.completion.result(timeout=3).get("ok") is True

        response = response_box["response"]
        assert response.status_code == 200, response.text
        body = response.json()
        assert_feedback_result_shape(body, action="load_batch")
        assert body["ok"] is False and body["error_code"]
        assert "测量" in body["message"] or "版本" in body["message"] or "revision" in body["message"]
        # 执行时版本已变：w-new 不得加入，原 w-keep 保留且未被替换。
        after = get_feedback(env.client)
        assert [worker["worker_id"] for worker in after["workers"]] == ["w-keep"]
        assert _find_worker(after, "w-keep") == before
        env.sender.assert_not_called()


def test_feedback_timeout_is_unknown_and_core_command_still_completes(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch, action_timeout_s=0.25) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _apply_measurements(env.client, headers, {"tag": "signal", "channel": 0, "feature": "Mean"})
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        real_add = env.app._feedback_manager.add_worker

        async def delayed_add(config, *args, **kwargs):
            await asyncio.sleep(1.0)
            return await real_add(config, *args, **kwargs)

        monkeypatch.setattr(env.app._feedback_manager, "add_worker", delayed_add)
        payload = worker_config("w-slow", "signal")
        started = time.monotonic()
        response = env.client.post("/api/feedback/workers", json=payload, headers=headers)
        elapsed = time.monotonic() - started

        assert response.status_code == 504, response.text
        body = response.json()
        assert body["ok"] is False and body["outcome"] == "unknown"
        assert body["error_code"] == "wait_timeout" and body["message"]
        assert body["action"] == "add" and body["worker_id"] == "w-slow"
        assert 0.2 <= elapsed < 0.9, elapsed
        assert changes and changes[-1].action == "add"
        change = changes[-1].change
        assert body["request_id"] == change.request_id and body["change_id"] == change.change_id
        assert not change.completion.cancelled() and not change.completion.done()

        # 等待方超时只结束等待；核心 Future 未被取消且命令继续完成。
        wait_until(lambda: change.completion.done(), timeout=4.0,
                   message="反馈超时后核心命令仍完成")
        assert not change.completion.cancelled()
        result = change.completion.result(timeout=1)
        assert result["ok"] is True
        worker = _find_worker(get_feedback(env.client), "w-slow")
        assert worker["status"] == "running" and worker["target"] is None
        assert worker["pid_config"] == payload["pid_config"]
        env.sender.assert_not_called()


async def test_feedback_client_cancellation_does_not_cancel_core_command(tmp_path, monkeypatch):
    art = Mock(side_effect=AssertionError("Web 测试不得构造真实 ART"))
    sender = Mock(side_effect=AssertionError("Web 测试不得创建真实输出 sender"))
    monkeypatch.setattr("scope.hardware.device_manager.ArtDevice", art)
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)
    project = tmp_path / "project.json"
    write_json(project, legacy_document())
    user = tmp_path / "home" / "config.json"
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    (static_dir / "index.html").write_text("<html>cancel feedback</html>", encoding="utf-8")
    store = SettingsStore(user_path=user, project_default_path=project)
    app = ScopeApplication(
        mock=True, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / "logs" / "hardware.jsonl"),
        settings=store, restore_config_on_start=False,
    )
    token = "cancel-feedback-token"
    web_app = create_web_app(
        app, static_dir=str(static_dir), settings=store,
        action_timeout_s=5.0, session_token=token,
    )
    changes = []
    real_submit = app.feedback_control.submit

    def spy(*args, **kwargs):
        change = real_submit(*args, **kwargs)
        changes.append(change)
        return change

    monkeypatch.setattr(app.feedback_control, "submit", spy)
    real_add = app._feedback_manager.add_worker

    async def delayed_add(config, *args, **kwargs):
        await asyncio.sleep(0.8)
        return await real_add(config, *args, **kwargs)

    monkeypatch.setattr(app._feedback_manager, "add_worker", delayed_add)
    headers = {
        "Cookie": f"scope_session={token}", "X-Scope-Token": token, "Origin": ORIGIN,
    }
    app.start()
    try:
        measurement = app.measurement_control.submit(
            [MeasurementSpec(tag="signal", channel=0, feature="Mean")], source="web",
        )
        assert measurement.completion.result(timeout=5).ok is True
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=web_app), base_url=BASE,
        ) as client:
            request = asyncio.create_task(client.post(
                "/api/feedback/workers",
                json=worker_config("w-cancel", "signal"), headers=headers,
            ))
            deadline = time.monotonic() + 3
            while not changes and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert changes, "请求未到达共享 FeedbackControl"
            change = changes[0]
            await asyncio.sleep(0.05)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await request

            # 客户端断开只结束等待；核心 Future 未取消且命令继续完成。
            assert not change.completion.cancelled() and not change.completion.done()
            for _ in range(250):
                if change.completion.done():
                    break
                await asyncio.sleep(0.02)
            assert change.completion.done() and not change.completion.cancelled()
            result = change.completion.result(timeout=0)
            assert result["ok"] is True

            state = await client.get("/api/state")
            assert state.status_code == 200
            feedback_state = state.json()["feedback"]
            assert feedback_state["known"] is True and feedback_state["total_count"] == 1
            assert feedback_state["running_count"] == 1
            data = await client.get("/api/feedback")
            assert data.status_code == 200
            assert [w["worker_id"] for w in data.json()["workers"]] == ["w-cancel"]
            assert data.json()["workers"][0]["status"] == "running"
            sender.assert_not_called()
    finally:
        app.stop()
    wait_threads_clean()


def test_feedback_write_after_shutdown_returns_503_and_preserves_command_identity(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _prepare_running_worker(env, headers, worker_id="w-shutdown")
        env.app.stop()
        assert env.app.running is False

        response = env.client.post(
            "/api/feedback/workers/w-shutdown/pause", json={}, headers=headers,
        )
        assert response.status_code == 503, response.text
        body = response.json()
        assert body["ok"] is False
        assert body["error_code"] == "service_stopping"
        if "outcome" in body:
            assert body["outcome"] in {"service_stopping", "shutdown", "unknown"}
        assert body["action"] == "pause" and body["worker_id"] == "w-shutdown"
        assert body["request_id"] and type(body["change_id"]) is int
        assert body["message"]

        # 设备与测量入口关闭后的既有 503 语义不受影响。
        response = env.client.post(
            "/api/device/apply", json=apply_payload(), headers=headers,
        )
        assert response.status_code == 503
        assert response.json()["outcome"] == "shutdown"
        response = env.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "m", "channel": 0, "feature": "Mean"}]},
            headers=headers,
        )
        assert response.status_code == 503
        assert response.json()["outcome"] == "shutdown"
        env.sender.assert_not_called()


def test_feedback_queue_full_returns_503_without_executing_rejected_command(tmp_path, monkeypatch):
    """真实填满 feedback.worker.command（32）后，新写请求明确 503 queue_full，不阻塞/不执行。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _apply_measurements(env.client, headers, {"tag": "signal", "channel": 0, "feature": "Mean"})
        entered, release = threading.Event(), threading.Event()
        real_add = env.app._feedback_manager.add_worker

        async def blocked_add(config, *args, **kwargs):
            entered.set()
            await asyncio.to_thread(release.wait, 8.0)
            return await real_add(config, *args, **kwargs)

        monkeypatch.setattr(env.app._feedback_manager, "add_worker", blocked_add)
        first = env.app.feedback_control.submit(
            "add", "w-blocker", raw_config=worker_config("w-blocker", "signal"),
        )
        assert entered.wait(4.0), "反馈命令消费者未进入阻塞执行阶段"
        fillers = []
        try:
            # 消费者在途 1 条，队列容量 32；填满全部槽位。
            for index in range(32):
                fillers.append(env.app.feedback_control.submit("pause", f"w-fill-{index}"))
            queue_stats = env.app.event_bus.metrics()["feedback.worker.command"]
            assert any(stats.qsize == 32 for stats in queue_stats), [
                stats.qsize for stats in queue_stats
            ]

            started = time.monotonic()
            response = env.client.post(
                "/api/feedback/workers",
                json=worker_config("w-overflow", "signal"), headers=headers,
            )
            elapsed = time.monotonic() - started
            assert elapsed < 2.0, f"队列满应快速返回 503，而不是阻塞等待: {elapsed}"
            assert response.status_code == 503, response.text
            body = response.json()
            assert_feedback_result_shape(body, action="add", worker_id="w-overflow")
            assert body["ok"] is False and body["error_code"] == "queue_full"
            assert body["request_id"] and body["change_id"] > first.change_id
            assert body["message"]
            assert "outcome" not in body or body["outcome"] in {"unknown", "queue_full"}
            # 未入队的命令本身已完成失败回执；不会在队列腾空后被偷偷执行。
            assert not first.completion.done()
        finally:
            release.set()

        # 阻塞命令与 32 条排队命令都继续完成；被拒绝的 w-overflow 从未执行。
        assert first.completion.result(timeout=6)["ok"] is True
        wait_until(lambda: all(item.completion.done() for item in fillers), timeout=6.0,
                   message="排队的反馈命令全部完成")
        assert all(item.completion.result(timeout=0)["ok"] is True for item in fillers)
        assert len(fillers) == 32
        feedback = get_feedback(env.client)
        assert [w["worker_id"] for w in feedback["workers"]] == ["w-blocker"]
        assert feedback["total_count"] == 1 and feedback["running_count"] == 1
        assert all(w["worker_id"] != "w-overflow" for w in feedback["workers"])
        # 新请求在容量恢复后可以正常成功，证明 503 不是永久关闭。
        after = env.client.post(
            "/api/feedback/workers",
            json=worker_config("w-after-full", "signal"), headers=headers,
        )
        assert after.status_code == 200 and after.json()["ok"] is True, after.text
        assert [w["worker_id"] for w in get_feedback(env.client)["workers"]] == [
            "w-blocker", "w-after-full",
        ]
        env.sender.assert_not_called()
