"""真实 HTTP/WS 的第一阶段闭环：模拟配置→波形/测量→Mean 编辑→保存→重启回读→显式应用。"""

from __future__ import annotations

import json
import math
import threading
import time
from contextlib import contextmanager
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest
from starlette.testclient import TestClient

from scope.application import ScopeApplication
from scope.config.settings import SettingsStore
from scope.hardware import DeviceConfig
from scope.hardware.device_settings import default_art_params
from scope.io.feedback_worker import FeedbackWorker
from scope.web import create_web_app

pytestmark = pytest.mark.e2e

BASE = "http://testserver"
ORIGIN = BASE
FS = 8000
RUNTIME_THREADS = {
    "scope-device", "art-acquire", "art-reconnect", "sim-trigger",
    "measurement-processor", "async-worker", "feedback-rpyc",
}


# ── 测试数据与独立参考计算 ──────────────────────────────────────────


def small_params():
    params = default_art_params()
    params["ai_channels"] = "ai0:1"
    params["trigger_source"] = "ai0"
    return params


def small_config(**overrides):
    values = dict(
        sample_rate=FS,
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


def expected_mean(sample, channel, start_ms, end_ms, sample_rate=FS):
    """独立参考：按规格的解释窗口在原始帧样本上直接求均值。"""
    n_samples = sample.shape[1]
    end = n_samples if end_ms <= 0 else min(n_samples, int(end_ms / 1000 * sample_rate))
    start = max(0, int(start_ms / 1000 * sample_rate))
    assert end > start
    return float(np.mean(sample[channel, start:end]))


class FrameCapture:
    """只观察真实发布的 frame.raw；供独立的窗口 Mean 算例配对。"""

    def __init__(self):
        self._frames = {}
        self._lock = threading.Lock()

    def __call__(self, frame):
        with self._lock:
            self._frames[frame.sequence_num] = frame.data.copy()
            while len(self._frames) > 64:
                self._frames.pop(next(iter(self._frames)))

    def get(self, sequence_num):
        with self._lock:
            return self._frames.get(sequence_num)


# ── HTTP/WS 小工具与站点夹具 ────────────────────────────────────────


def login(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "scope test index" in response.text
    token = client.cookies.get("scope_session")
    assert isinstance(token, str) and token
    return token


def auth_headers(token):
    return {"X-Scope-Token": token, "Origin": ORIGIN}


def ws_headers(token):
    return {"Cookie": f"scope_session={token}", "Origin": ORIGIN}


def get_state(client):
    response = client.get("/api/state")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    return body


def wait_state(client, predicate, timeout=6.0, message="state"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = get_state(client)
        if predicate(last):
            return last
        time.sleep(0.02)
    pytest.fail(f"等待状态超时: {message}; last={last}")


def ws_recv(ws, timeout=6.0):
    box = {}

    def read():
        try:
            box["message"] = ws.receive_json()
        except BaseException as exc:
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


def wait_reading(client, capture, revision, *, start_ms, end_ms, timeout=6.0):
    """等当前版本读数与 raw 帧都可配对，并返回 (state, fitted, expected)。"""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        state = get_state(client)
        last = state["latest_fitted"]
        if (
            state["measurement"]["revision"] == revision
            and last is not None
            and last["measurement_revision"] == revision
            and "signal" in last["measurements"]
        ):
            raw = capture.get(last["sequence_num"])
            if raw is not None:
                return state, last, expected_mean(raw, 0, start_ms, end_ms)
        time.sleep(0.02)
    pytest.fail(f"等待版本 {revision} 的 Mean 读数超时; last={last}")


@contextmanager
def running_site(tmp_path, name, *, user, project, capture):
    static_dir = tmp_path / "dist"
    static_dir.mkdir(parents=True, exist_ok=True)
    index = static_dir / "index.html"
    if not index.exists():
        index.write_text(
            "<!doctype html><html><body>scope test index</body></html>", encoding="utf-8",
        )
    app = ScopeApplication(
        mock=True, rpyc_enabled=False,
        diagnostic_path=str(tmp_path / f"logs-{name}" / "hardware.jsonl"),
    )
    app.event_bus.subscribe("frame.raw", on_publish=capture)
    web_app = create_web_app(
        app, static_dir=str(static_dir),
        settings=SettingsStore(user_path=user, project_default_path=project),
    )
    client = TestClient(web_app, base_url=BASE)
    app.start()
    try:
        with client:
            yield SimpleNamespace(app=app, client=client, capture=capture)
    finally:
        app.stop()


# ── 端到端流程 ──────────────────────────────────────────────────────


def test_web_flow_simulator_mean_edit_save_restart_and_explicit_apply(tmp_path, monkeypatch):
    # 无真实 ART、无真实反馈输出；所有配置/日志/静态资源均位于临时目录。
    monkeypatch.setattr(
        "scope.hardware.device_manager.ArtDevice",
        Mock(side_effect=AssertionError("端到端流程不得构造真实 ART")),
    )
    sender = Mock(side_effect=AssertionError("端到端流程不得创建真实输出 sender"))
    monkeypatch.setattr(FeedbackWorker, "_create_sender", sender)

    project = tmp_path / "project.json"
    write_json(project, legacy_document())
    user = tmp_path / "home" / "config.json"
    assert not user.exists()

    # ── 实例 A：配置→采集→Mean→编辑→WS→保存草稿 ──────────────────
    capture_a = FrameCapture()
    with running_site(tmp_path, "a", user=user, project=project, capture=capture_a) as site:
        instance_a = site.app.instance_id
        token = login(site.client)
        headers = auth_headers(token)

        assert not user.exists()
        state = get_state(site.client)
        assert state["device"]["state"] == "stopped" and state["latest_fitted"] is None
        loaded = site.client.get("/api/config").json()
        assert loaded["source"] == "default" and loaded["config"] == legacy_document()
        saved_doc = json.loads(json.dumps(loaded["config"], ensure_ascii=False))
        assert set(saved_doc["device"]["params"]) == set(default_art_params())
        assert len(saved_doc["device"]["config"]) == 10

        # 1) 显式应用模拟配置：经 ConfigControl/ConfigWorker 启动模拟器并产出真实核心帧。
        response = site.client.post(
            "/api/device/apply",
            json={
                "art_params": saved_doc["device"]["params"],
                "device_config": saved_doc["device"]["config"],
            },
            headers=headers,
        )
        assert response.status_code == 200, response.text
        applied = response.json()
        assert applied["ok"] is True and applied["outcome"] == "applied"
        assert applied["status"]["state"] == "simulating"
        assert applied["status"]["source"] == "simulator"
        assert applied["status"]["output_allowed"] is False
        generation = applied["status"]["generation"]
        wait_state(
            site.client,
            lambda s: s["device"]["state"] == "simulating"
            and s["device"]["generation"] == generation
            and s["latest_fitted"] is not None,
            message="模拟采集产生真实帧",
        )

        # 2) 提交 Mean（全帧窗口），读数与同帧原始样本的独立参考一致。
        response = site.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "signal", "channel": 0, "feature": "Mean"}]},
            headers=headers,
        )
        assert response.status_code == 200 and response.json()["ok"] is True
        revision_one = response.json()["status"]["revision"]
        assert revision_one == 1 and response.json()["status"]["tag_versions"] == {"signal": 1}
        state, fitted, expected = wait_reading(
            site.client, capture_a, revision_one, start_ms=0.0, end_ms=0.0,
        )
        assert fitted["device_generation"] == generation
        assert fitted["source"] == "simulator"
        assert fitted["measurements"]["signal"] == pytest.approx(expected, abs=1e-5)
        assert state["device"]["output_allowed"] is False

        # WS 初始 state、waveform 与 measurement：同一真实 HTTP/WS 服务。
        with site.client.websocket_connect(
            "/api/stream?channels=0,1&points=100&hz=10", headers=ws_headers(token),
        ) as ws:
            first = ws_recv(ws, 4)
            assert first["type"] == "state"
            assert first["data"]["instance_id"] == site.app.instance_id
            assert first["data"]["device"]["generation"] == generation
            assert first["data"]["measurement"]["revision"] == revision_one
            waveform = wait_ws(
                ws,
                lambda m: m["type"] == "waveform"
                and m["data"]["device_generation"] == generation,
                label="端到端 waveform",
            )
            assert waveform["data"]["source"] == "simulator"
            assert waveform["data"]["sample_rate"] == FS
            assert 0 < waveform["data"]["points"] <= 100
            assert [ch["channel"] for ch in waveform["data"]["channels"]] == [0, 1]
            assert all(
                len(ch["values"]) == waveform["data"]["points"]
                for ch in waveform["data"]["channels"]
            )
            measured = wait_ws(
                ws,
                lambda m: m["type"] == "measurement"
                and m["data"]["measurement_revision"] == revision_one
                and "signal" in m["data"]["measurements"],
                label="端到端 measurement",
            )
            assert measured["data"]["device_generation"] == generation
            raw = capture_a.get(measured["data"]["sequence_num"])
            assert raw is not None and raw.shape == (2, 800)
            assert measured["data"]["measurements"]["signal"] == pytest.approx(
                expected_mean(raw, 0, 0.0, 0.0), abs=1e-5,
            )

        # 3) 编辑 Mean 的起止时间：新 revision 的读数按编辑后的窗口计算。
        #    0–0.25 ms = 前 2 个采样点；对模拟器 10 帧缓存的每一帧都与全帧均值明显不同。
        response = site.client.put(
            "/api/measurements",
            json={"specs": [{"tag": "signal", "channel": 0, "feature": "Mean",
                             "start_ms": 0.0, "end_ms": 0.25}]},
            headers=headers,
        )
        assert response.status_code == 200 and response.json()["ok"] is True
        revision_two = response.json()["status"]["revision"]
        assert revision_two == 2
        state, fitted, edited_expected = wait_reading(
            site.client, capture_a, revision_two, start_ms=0.0, end_ms=0.25,
        )
        raw = capture_a.get(fitted["sequence_num"])
        full_expected = expected_mean(raw, 0, 0.0, 0.0)
        # 手工参考显示窗口确实从全帧变为前 2 个采样点，并非只换了版本号。
        assert abs(edited_expected - full_expected) > 0.05
        assert fitted["measurements"]["signal"] == pytest.approx(edited_expected, abs=1e-5)
        spec = state["measurement"]["specs"][0]
        assert spec["tag"] == "signal" and spec["feature"] == "Mean"
        assert spec["start_ms"] == 0.0 and spec["end_ms"] == 0.25
        assert state["measurement"]["revision"] == revision_two
        assert state["device"]["config_revision"] == 1

        # 4) 保存为临时用户配置草稿（含旧格式字段与未知字段）；保存不改变生效状态。
        saved_doc["measurements"] = [
            {"tag": "signal", "name": "原始读数", "feature": "Mean", "channel": 0,
             "start_ms": 0.0, "end_ms": 0.25},
        ]
        saved_doc["operator_note"] = "e2e saved draft"
        response = site.client.put("/api/config", json={"config": saved_doc}, headers=headers)
        assert response.status_code == 200, response.text
        configured = response.json()
        assert configured["ok"] is True and configured["source"] == "user"
        assert configured["config"] == saved_doc
        assert user.exists() and user.is_relative_to(tmp_path)
        assert json.loads(user.read_text(encoding="utf-8")) == saved_doc

        state = get_state(site.client)
        assert state["device"]["state"] == "simulating"
        assert state["device"]["generation"] == generation
        assert state["device"]["config_revision"] == 1
        assert state["measurement"]["revision"] == revision_two
        assert state["measurement"]["specs"][0]["end_ms"] == 0.25
        assert state["device"]["output_allowed"] is False
        assert state["feedback"]["known"] is False or state["feedback"]["running_count"] == 0

        # 5) 停止服务：设备释放、后台线程退出；浏览器仍能读到停止后的权威状态。
        site.app.stop()
        stopped = get_state(site.client)
        assert stopped["running"] is False
        assert stopped["device"]["state"] == "stopped"
        assert stopped["device"]["output_allowed"] is False

    wait_until(lambda: not any(t.name in RUNTIME_THREADS for t in threading.enumerate()),
               message="实例 A 停止后后台线程退出")
    assert json.loads(user.read_text(encoding="utf-8")) == saved_doc

    # ── 实例 B：新实例重启，读取草稿但不自动应用 ───────────────────
    capture_b = FrameCapture()
    with running_site(tmp_path, "b", user=user, project=project, capture=capture_b) as site:
        instance_b = site.app.instance_id
        assert instance_b != instance_a
        token = login(site.client)
        headers = auth_headers(token)

        state = get_state(site.client)
        assert state["running"] is True and state["mock"] is True
        assert state["device"]["state"] == "stopped"
        assert state["device"]["active"] is None
        assert state["device"]["config_revision"] == 0
        assert state["device"]["output_allowed"] is False
        assert state["measurement"]["revision"] == 0
        assert state["measurement"]["specs"] == []
        assert state["latest_fitted"] is None

        loaded = site.client.get("/api/config").json()
        assert loaded["source"] == "user" and loaded["feedback_source"] == "user"
        assert loaded["config"] == saved_doc
        assert loaded["config"]["measurements"][0]["end_ms"] == 0.25
        assert loaded["config"]["operator_note"] == "e2e saved draft"

        # 只读草稿不会触发采集；稍等后仍无帧/无设备启动。
        time.sleep(0.25)
        state = get_state(site.client)
        assert state["device"]["state"] == "stopped" and state["latest_fitted"] is None
        assert capture_b.get(1) is None

        # 6) 显式应用草稿中的设备配置：仍不自动应用草稿测量定义。
        response = site.client.post(
            "/api/device/apply",
            json={
                "art_params": saved_doc["device"]["params"],
                "device_config": saved_doc["device"]["config"],
            },
            headers=headers,
        )
        assert response.status_code == 200, response.text
        applied = response.json()
        assert applied["ok"] is True and applied["outcome"] == "applied"
        assert applied["status"]["state"] == "simulating"
        generation_b = applied["status"]["generation"]
        state = wait_state(
            site.client,
            lambda s: s["device"]["state"] == "simulating"
            and s["device"]["generation"] == generation_b
            and s["latest_fitted"] is not None,
            message="重启后显式应用产生帧",
        )
        assert state["device"]["config_revision"] == 1
        assert state["measurement"]["revision"] == 0
        assert state["measurement"]["specs"] == []
        assert state["latest_fitted"]["measurements"] == {}

        with site.client.websocket_connect(
            "/api/stream?channels=0,1&points=100&hz=10", headers=ws_headers(token),
        ) as ws:
            first = ws_recv(ws, 4)
            assert first["type"] == "state"
            assert first["data"]["device"]["state"] == "simulating"
            assert first["data"]["measurement"]["revision"] == 0
            waveform = wait_ws(
                ws,
                lambda m: m["type"] == "waveform"
                and m["data"]["device_generation"] == generation_b,
                label="重启后 waveform",
            )
            assert waveform["data"]["points"] > 0

            # 显式提交草稿中的 Mean 编辑值：此时才生效并产生匹配读数。
            response = site.client.put(
                "/api/measurements",
                json={"specs": [{"tag": "signal", "channel": 0, "feature": "Mean",
                                 "start_ms": 0.0, "end_ms": 0.25}]},
                headers=headers,
            )
            assert response.status_code == 200 and response.json()["ok"] is True
            assert response.json()["status"] == {"revision": 1, "tag_versions": {"signal": 1}}
            state_message = wait_ws(
                ws,
                lambda m: m["type"] == "state"
                and m["data"]["measurement"]["revision"] == 1,
                label="重启后测量状态",
            )
            assert state_message["data"]["measurement"]["specs"][0]["end_ms"] == 0.25
            measured = wait_ws(
                ws,
                lambda m: m["type"] == "measurement"
                and m["data"]["measurement_revision"] == 1
                and "signal" in m["data"]["measurements"],
                label="重启后测量读数",
            )
            assert measured["data"]["device_generation"] == generation_b
            raw = capture_b.get(measured["data"]["sequence_num"])
            assert raw is not None
            assert measured["data"]["measurements"]["signal"] == pytest.approx(
                expected_mean(raw, 0, 0.0, 0.25), abs=1e-5,
            )

        final_state = wait_state(
            site.client,
            lambda s: s["measurement"]["revision"] == 1
            and s["latest_fitted"] is not None
            and s["latest_fitted"]["measurement_revision"] == 1
            and "signal" in s["latest_fitted"]["measurements"],
            message="重启后最终读数",
        )
        assert final_state["device"]["config_revision"] == 1
        assert final_state["device"]["output_allowed"] is False
        assert final_state["feedback"]["known"] is False or final_state["feedback"]["running_count"] == 0
        # 读取/应用/保存流程没有意外改写用户草稿。
        assert json.loads(user.read_text(encoding="utf-8")) == saved_doc
        site.app.stop()

    wait_until(lambda: not any(t.name in RUNTIME_THREADS for t in threading.enumerate()),
               message="实例 B 停止后后台线程退出")
    sender.assert_not_called()
    assert json.loads(user.read_text(encoding="utf-8")) == saved_doc
