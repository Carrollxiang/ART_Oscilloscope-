"""第二阶段配置恢复与安全边界：启动恢复、显式 restore、旧恢复取消与版本竞态。

全部使用真实 ScopeApplication/FeedbackManager/MeasurementProcessor/EventBus 和
真实 Starlette 应用。配置、日志、静态资源在临时目录；ART 构造与 sender 工厂
是断言失败替身，真实目标只作为暂停配置存在，不创建 sender、不探测、不输出。
"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from scope.io.feedback_manager import FeedbackManager
from scope.runtime import MeasurementSpec
from scope.runtime.measurement_processor import MeasurementProcessor

from phase2_support import (
    BASE, ORIGIN, PID_FIELDS, SPEC_FIELDS, ad9910_target, asdict, auth_headers,
    get_feedback, get_state, install_feedback_submit_spy,
    install_measurement_submit_spy, legacy_document, login, pid_config,
    reference_worker_dto, small_config, small_params, wait_feedback,
    wait_restore_terminal, wait_state, wait_until, web_env, worker_config,
    ws_headers,
)


def _find_worker(feedback, worker_id):
    matches = [worker for worker in feedback["workers"] if worker["worker_id"] == worker_id]
    assert len(matches) == 1, (worker_id, feedback)
    return reference_worker_dto(matches[0])


def _doc_with(measurements, feedback_workers, **extra):
    return legacy_document(
        measurements=measurements, feedback_workers=feedback_workers, **extra,
    )


def _apply_measurements(client, headers, *specs):
    response = client.put("/api/measurements", json={"specs": list(specs)}, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["outcome"] == "applied", body
    return body


# ═════════════════════════════════════════════════════════════════════════
# 默认行为与启动自动恢复
# ═════════════════════════════════════════════════════════════════════════


def test_default_application_does_not_auto_restore_or_start_device(tmp_path, monkeypatch):
    """默认 restore_config_on_start=False：保持第一阶段 STOPPED、无自动测量/反馈。"""
    doc = _doc_with(
        [{"tag": "signal", "channel": 0, "feature": "Mean"}],
        [worker_config("w0", "signal", target=ad9910_target())],
    )
    with web_env(tmp_path, monkeypatch, default_doc=doc) as env:
        raw = env.app.event_bus.subscribe("frame.raw")
        login(env.client)  # 仅建立会话 cookie，下面只读
        time.sleep(0.4)
        state = get_state(env.client)
        assert state["running"] is True and state["mock"] is True
        assert state["device"]["state"] == "stopped"
        assert state["device"]["generation"] == 0 and state["device"]["config_revision"] == 0
        assert state["device"]["active"] is None and state["device"]["output_allowed"] is False
        assert state["measurement"]["revision"] == 0 and state["measurement"]["specs"] == []
        assert state["latest_fitted"] is None
        assert state["feedback"].get("known") is False or state["feedback"].get("total_count", 0) == 0
        assert state["restore"]["known"] is True
        assert state["restore"]["phase"] == "idle" and state["restore"]["restore_id"] == 0
        assert state["restore"]["measurement_revision"] is None
        feedback = get_feedback(env.client)
        assert feedback["workers"] == [] and feedback["total_count"] == 0
        assert raw.qsize == 0
        env.sender.assert_not_called()
        env.art.assert_not_called()
        assert not env.user.exists(), "只读启动不得创建用户配置"


def test_startup_restore_applies_measurements_and_pauses_real_target_without_frames(tmp_path, monkeypatch):
    """启动恢复：先测量、后反馈；真实目标任务暂停；设备不启动、不发帧/不建 sender。"""
    doc = _doc_with(
        [
            {"tag": "signal", "name": "原始读数", "channel": 0, "feature": "Mean",
             "start_ms": 0.0, "end_ms": 0.0},
            {"tag": "signal2", "name": "派生读数", "channel": 1, "feature": "Vpp",
             "start_ms": 1.0, "end_ms": 2.0},
        ],
        [worker_config("w-real", "signal", target=ad9910_target())],
        # 设备段故意使用与默认不同的参数；恢复绝不能自动应用它。
        device={
            "params": small_params(),
            "config": asdict(small_config(sample_rate=12345, record_length=12345)),
            "duration": 1.0,
        },
    )
    with web_env(tmp_path, monkeypatch, default_doc=doc, restore_config_on_start=True) as env:
        raw = env.app.event_bus.subscribe("frame.raw")
        token = login(env.client)
        state = wait_restore_terminal(env.client, timeout=20.0)
        restore = state["restore"]
        assert restore["known"] is True
        assert restore["source"] == "startup"
        assert restore["phase"] == "applied", restore
        assert restore["outcome"] == "applied"
        assert restore["restore_id"] > 0
        assert restore["measurement_revision"] == 1
        assert restore["message"]

        # 设备配置未自动应用：STOPPED、代次 0、配置版本 0、无输出许可、无帧。
        assert state["device"]["state"] == "stopped"
        assert state["device"]["generation"] == 0 and state["device"]["config_revision"] == 0
        assert state["device"]["active"] is None and state["device"]["output_allowed"] is False
        assert state["latest_fitted"] is None
        assert state["measurement"]["revision"] == 1
        assert [spec["tag"] for spec in state["measurement"]["specs"]] == ["signal", "signal2"]
        assert state["measurement"]["tag_versions"] == {"signal": 1, "signal2": 1}
        for spec in state["measurement"]["specs"]:
            assert set(spec) == SPEC_FIELDS

        # 真实目标反馈任务：暂停等待人工确认/健康输出许可，状态权威可见。
        assert state["feedback"]["known"] is True
        assert state["feedback"]["total_count"] == 1
        assert state["feedback"]["running_count"] == 0
        status_dto = state["feedback"]["workers"][0]
        assert status_dto["worker_id"] == "w-real" and status_dto["status"] == "paused"
        assert status_dto["stop_reason"] and (
            "禁止输出" in status_dto["stop_reason"]
            or "手动恢复" in status_dto["stop_reason"]
            or "待确认" in status_dto["stop_reason"]
        )
        assert status_dto["chain_type"] == "ad9910"

        feedback = get_feedback(env.client)
        assert feedback["total_count"] == 1 and feedback["running_count"] == 0
        worker = _find_worker(feedback, "w-real")
        assert worker["measurement_key"] == "signal" and worker["status"] == "paused"
        assert worker["target"] == ad9910_target()
        assert worker["pid_config"] == pid_config()
        assert worker["pid_revision"] == 0

        # 无新帧也能完成恢复并读取状态；没有设备/ART/sender 构造，没有帧。
        time.sleep(0.25)
        assert raw.qsize == 0
        env.sender.assert_not_called()
        env.art.assert_not_called()
        final = get_state(env.client)
        assert final["device"]["state"] == "stopped" and final["latest_fitted"] is None
        assert final["restore"]["restore_id"] == restore["restore_id"]
        assert not env.user.exists(), "启动恢复只读取配置，不写用户文件"

        # WS 初始 state 同样携带 restore 终态，而不是默认 idle。
        with env.client.websocket_connect("/api/stream", headers=ws_headers(token)) as ws:
            first = ws.receive_json()
            assert first["type"] == "state"
            ws_restore = first["data"]["restore"]
            assert ws_restore["known"] is True
            assert ws_restore["phase"] == "applied"
            assert ws_restore["source"] == "startup"
            assert ws_restore["restore_id"] == restore["restore_id"]
            assert ws_restore["measurement_revision"] == 1


def test_startup_restore_targetless_worker_runs_and_explicit_empty_or_missing_feedback_does_not_fabricate(
    tmp_path, monkeypatch,
):
    # 1) 无目标 worker 在无设备/无输出下可运行；不创建 sender。
    doc = _doc_with(
        [{"tag": "signal", "channel": 0, "feature": "Mean"}],
        [worker_config("w-free", "signal", target=None)],
    )
    with web_env(tmp_path / "free", monkeypatch, default_doc=doc, restore_config_on_start=True) as env:
        state = wait_restore_terminal(env.client, timeout=20.0)
        assert state["restore"]["phase"] == "applied" and state["restore"]["outcome"] == "applied"
        assert state["feedback"]["known"] is True
        assert state["feedback"]["total_count"] == 1 and state["feedback"]["running_count"] == 1
        worker = _find_worker(get_feedback(env.client), "w-free")
        assert worker["status"] == "running" and worker["target"] is None
        assert state["device"]["state"] == "stopped" and state["latest_fitted"] is None
        env.sender.assert_not_called()
        env.art.assert_not_called()

    # 2) 用户显式 feedback_workers=[] 优先于项目默认任务：恢复不得偷偷回退默认任务。
    project_doc = _doc_with(
        [{"tag": "signal", "channel": 0, "feature": "Mean"}],
        [worker_config("w-default", "signal", target=None)],
    )
    user_doc = _doc_with(
        [{"tag": "signal", "channel": 0, "feature": "Mean"}],
        [],
    )
    with web_env(
        tmp_path / "empty", monkeypatch, default_doc=project_doc, user_doc=user_doc,
        restore_config_on_start=True,
    ) as env:
        loader = env.store.load()
        assert loader["source"] == "user" and loader["feedback_source"] == "user"
        assert loader["config"]["feedback_workers"] == []
        state = wait_restore_terminal(env.client, timeout=20.0)
        assert state["restore"]["phase"] == "applied" and state["restore"]["outcome"] == "applied"
        assert state["measurement"]["revision"] == 1
        assert state["feedback"]["known"] is True
        assert state["feedback"]["total_count"] == 0 and state["feedback"]["running_count"] == 0
        assert get_feedback(env.client)["workers"] == []
        env.sender.assert_not_called()
        env.art.assert_not_called()

    # 3) 两处都不存在 feedback_workers 键：没有可恢复批次，不凭空造任务，也不崩服务。
    bare_project = {
        "channels": [{"channel": 0, "enabled": True, "min_v": -10.0, "max_v": 10.0}],
        "device": project_doc["device"],
        "measurements": [{"tag": "signal", "channel": 0, "feature": "Mean"}],
    }
    with web_env(
        tmp_path / "missing", monkeypatch, default_doc=bare_project,
        restore_config_on_start=True,
    ) as env:
        state = wait_restore_terminal(env.client, timeout=20.0)
        assert state["restore"]["phase"] == "applied"
        assert state["measurement"]["revision"] == 1
        assert state["feedback"].get("known") is False or state["feedback"].get("total_count", 0) == 0
        assert get_feedback(env.client)["workers"] == []
        assert not env.user.exists()
        env.sender.assert_not_called()


def test_startup_restore_invalid_measurements_fails_without_submitting_feedback(tmp_path, monkeypatch):
    calls = []
    real_load = FeedbackManager.load_config

    async def spy(self, config_list, **kwargs):
        calls.append((list(config_list), dict(kwargs)))
        return await real_load(self, config_list, **kwargs)

    monkeypatch.setattr(FeedbackManager, "load_config", spy)
    doc = _doc_with(
        [
            {"tag": "dup", "channel": 0, "feature": "Mean"},
            {"tag": "dup", "channel": 1, "feature": "Vpp"},
        ],
        [worker_config("w-never", "dup", target=None)],
    )
    with web_env(tmp_path, monkeypatch, default_doc=doc, restore_config_on_start=True) as env:
        state = wait_restore_terminal(env.client, timeout=20.0)
        restore = state["restore"]
        assert restore["source"] == "startup"
        assert restore["phase"] == "failed", restore
        assert restore["outcome"].startswith("measurement_"), restore
        assert restore["measurement_revision"] is None
        assert restore["message"]
        # 测量未生效，反馈不得投递；服务仍可读、无 worker/帧/设备。
        assert state["running"] is True
        assert state["measurement"]["revision"] == 0 and state["measurement"]["specs"] == []
        assert state["feedback"].get("known") is False or state["feedback"].get("total_count", 0) == 0
        assert get_feedback(env.client)["workers"] == []
        assert calls == [], f"测量失败时不得投递反馈批次: {calls}"
        assert state["device"]["state"] == "stopped"
        assert get_state(env.client)["restore"]["outcome"] == restore["outcome"]
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_startup_restore_invalid_feedback_batch_keeps_applied_measurements(tmp_path, monkeypatch):
    doc = _doc_with(
        [{"tag": "signal", "channel": 0, "feature": "Mean"}],
        [worker_config("w-bad", "signal", target=None, window_size=0)],
    )
    with web_env(tmp_path, monkeypatch, default_doc=doc, restore_config_on_start=True) as env:
        state = wait_restore_terminal(env.client, timeout=20.0)
        restore = state["restore"]
        assert restore["phase"] == "failed", restore
        assert restore["outcome"] == "feedback_failed", restore
        assert restore["measurement_revision"] == 1
        assert restore["message"]
        # 测量已先应用并保留；反馈批次整批失败，不产生任何 worker。
        assert state["measurement"]["revision"] == 1
        assert [spec["tag"] for spec in state["measurement"]["specs"]] == ["signal"]
        assert state["feedback"].get("known") is False or state["feedback"].get("total_count", 0) == 0
        assert get_feedback(env.client)["workers"] == []
        assert state["device"]["state"] == "stopped" and state["latest_fitted"] is None
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_startup_restore_corrupt_config_does_not_crash_service(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text("{this is not valid json", encoding="utf-8")
    doc = _doc_with(
        [{"tag": "signal", "channel": 0, "feature": "Mean"}],
        [worker_config("w0", "signal", target=None)],
    )
    with web_env(tmp_path, monkeypatch, default_doc=doc, restore_config_on_start=True) as env:
        state = wait_restore_terminal(env.client, timeout=20.0)
        restore = state["restore"]
        assert state["running"] is True, "读取配置失败不应使服务退出"
        assert restore["phase"] == "failed", restore
        assert restore["outcome"] and restore["outcome"] != "applied"
        assert restore["measurement_revision"] is None
        assert restore["message"]
        # 不应用任何测量/反馈/设备；GET state 与 config 仍可用（后者明确报告损坏）。
        assert state["measurement"]["revision"] == 0 and state["measurement"]["specs"] == []
        assert state["feedback"].get("known") is False or state["feedback"].get("total_count", 0) == 0
        assert state["device"]["state"] == "stopped"
        assert get_state(env.client)["running"] is True
        config_response = env.client.get("/api/config")
        assert config_response.status_code in (200, 500)
        env.sender.assert_not_called()
        env.art.assert_not_called()


# ═════════════════════════════════════════════════════════════════════════
# 显式 POST /api/config/restore
# ═════════════════════════════════════════════════════════════════════════


def test_explicit_restore_applies_measurements_then_feedback_without_applying_device(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        feedback_changes = install_feedback_submit_spy(env.app, monkeypatch)
        measurement_changes = install_measurement_submit_spy(env.app, monkeypatch)
        doc = _doc_with(
            [
                {"tag": "m1", "name": "测量一", "channel": 0, "feature": "Mean",
                 "start_ms": 0.0, "end_ms": 0.0},
                {"tag": "m2", "name": "测量二", "channel": 1, "feature": "Vpp",
                 "start_ms": 1.0, "end_ms": 2.0},
            ],
            [
                worker_config("w-r1", "m1", target=None),
                worker_config("w-r2", "m2", target=None),
            ],
            device={
                "params": small_params(),
                "config": asdict(small_config(sample_rate=12345, record_length=12345)),
                "duration": 1.0,
            },
        )
        response = env.client.post(
            "/api/config/restore",
            json={"config": doc, "restore_feedback": True},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True and body["outcome"] == "applied", body
        assert type(body["restore_id"]) is int and body["restore_id"] > 0
        assert body["measurement_revision"] == 1
        assert body["message"]
        assert body["measurement"]["ok"] is True
        assert body["measurement"]["outcome"] == "applied"
        assert body["measurement"]["status"] == {"revision": 1, "tag_versions": {"m1": 1, "m2": 1}}
        assert body["feedback"]["ok"] is True
        assert body["feedback"]["action"] == "load_batch"
        assert body["feedback"]["request_id"] and body["feedback"]["change_id"] >= 0

        # 顺序与参数：先提交测量，measurement applied 拿实际 revision 后才提交 load_batch。
        assert len(measurement_changes) == 1 and len(feedback_changes) == 1
        assert feedback_changes[0].action == "load_batch"
        assert feedback_changes[0].change.config_list == doc["feedback_workers"]
        assert feedback_changes[0].change.expected_measurement_revision == 1
        assert measurement_changes[0].completion.result(timeout=0).ok is True
        assert feedback_changes[0].change.completion.result(timeout=0)["ok"] is True

        state = get_state(env.client)
        # 设备配置完全不应用：STOPPED、代次/配置版本不变、没有帧。
        assert state["device"]["state"] == "stopped"
        assert state["device"]["generation"] == 0 and state["device"]["config_revision"] == 0
        assert state["device"]["active"] is None and state["device"]["output_allowed"] is False
        assert state["latest_fitted"] is None
        assert env.app.device_manager._settings.config.sample_rate != 12345
        assert env.app.device_manager._settings.config.record_length != 12345
        assert state["measurement"]["revision"] == 1
        assert [spec["tag"] for spec in state["measurement"]["specs"]] == ["m1", "m2"]
        assert state["feedback"]["known"] is True
        assert state["feedback"]["total_count"] == 2 and state["feedback"]["running_count"] == 2
        restore = state["restore"]
        assert restore["known"] is True
        assert restore["source"] == "web"
        assert restore["phase"] == "applied" and restore["outcome"] == "applied"
        assert restore["restore_id"] == body["restore_id"]
        assert restore["measurement_revision"] == 1
        assert restore["message"]
        env.sender.assert_not_called()
        env.art.assert_not_called()

        # restore_feedback=False：只提交测量，保留原 worker 集合（不投递反馈批次）。
        doc2 = _doc_with(
            [{"tag": "m3", "channel": 0, "feature": "Mean"}],
            [worker_config("w-should-not", "m3", target=None)],
        )
        before_feedback_submits = len(feedback_changes)
        response = env.client.post(
            "/api/config/restore",
            json={"config": doc2, "restore_feedback": False},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body2 = response.json()
        assert body2["ok"] is True and body2["outcome"] == "applied", body2
        assert body2["restore_id"] > body["restore_id"]
        assert body2["measurement_revision"] == 2
        assert body2["measurement"]["ok"] is True
        assert body2["measurement"]["status"]["revision"] == 2
        assert body2["feedback"] is None or body2.get("feedback_skipped") is True
        assert len(feedback_changes) == before_feedback_submits, "restore_feedback=false 不得提交 feedback"
        assert len(measurement_changes) == 2

        state2 = get_state(env.client)
        assert state2["measurement"]["revision"] == 2
        assert [spec["tag"] for spec in state2["measurement"]["specs"]] == ["m3"]
        # 原 worker 集合保留（不因 restore_feedback=false 被清除或替换）；输入已缺失的会由核心里暂停。
        feedback2 = get_feedback(env.client)
        assert [w["worker_id"] for w in feedback2["workers"]] == ["w-r1", "w-r2"]
        assert all(w["target"] is None for w in feedback2["workers"])
        restore2 = state2["restore"]
        assert restore2["source"] == "web" and restore2["phase"] == "applied"
        assert restore2["outcome"] == "applied"
        assert restore2["restore_id"] == body2["restore_id"]
        assert restore2["measurement_revision"] == 2
        assert state2["device"]["state"] == "stopped"
        assert state2["device"]["generation"] == 0 and state2["device"]["config_revision"] == 0
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_explicit_restore_rejects_invalid_body_before_starting_restore(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        changes = install_feedback_submit_spy(env.app, monkeypatch)
        base = legacy_document()
        initial = get_state(env.client)

        body_cases = [
            {},
            {"config": base},
            {"restore_feedback": True},
            {"config": base, "restore_feedback": True, "extra": 1},
            {"config": base, "restore_feedback": "yes"},
            {"config": base, "restore_feedback": 1},
            {"config": [], "restore_feedback": True},
            {"config": "doc", "restore_feedback": True},
            {"config": {"channels": "bad"}, "restore_feedback": True},
            {"config": {"measurements": [{"tag": "m", "channel": "zero"}]},
             "restore_feedback": True},
            {"config": {"feedback_workers": "bad"}, "restore_feedback": True},
            {"config": {"device": "bad"}, "restore_feedback": True},
        ]
        for bad in body_cases:
            response = env.client.post("/api/config/restore", json=bad, headers=headers)
            assert response.status_code == 400, (bad, response.text)
            error = response.json()
            assert error["ok"] is False and error["error_code"] in {"invalid_request", "config_invalid"}
        for raw in ("{not json", '{"config":{"measurements":[{"tag":"m","start_ms":NaN}]},"restore_feedback":true}'):
            response = env.client.post(
                "/api/config/restore", content=raw,
                headers={**headers, "Content-Type": "application/json"},
            )
            assert response.status_code == 400 and response.json()["error_code"] == "invalid_json"
        # 无认证/跨源 403，不改变状态/不启动恢复。
        for bad_headers in ({"Origin": ORIGIN}, auth_headers(token, origin="http://evil.example")):
            response = env.client.post(
                "/api/config/restore",
                json={"config": base, "restore_feedback": True}, headers=bad_headers,
            )
            assert response.status_code == 403 and response.json()["error_code"] == "forbidden"
        after = get_state(env.client)
        assert after["measurement"]["revision"] == 0 and after["measurement"]["specs"] == []
        assert after["feedback"].get("known") is False or after["feedback"].get("total_count", 0) == 0
        assert after["device"]["state"] == "stopped"
        assert after["restore"]["restore_id"] == initial["restore"]["restore_id"] == 0
        assert after["restore"]["phase"] == "idle"
        assert changes == []
        env.sender.assert_not_called()


def test_explicit_restore_invalid_measurement_skips_feedback_and_preserves_workers(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _apply_measurements(env.client, headers, {"tag": "signal", "channel": 0, "feature": "Mean"})
        add = env.client.post(
            "/api/feedback/workers", json=worker_config("w-keep", "signal"), headers=headers,
        )
        assert add.status_code == 200 and add.json()["ok"] is True
        before_worker = _find_worker(get_feedback(env.client), "w-keep")
        before_restore = get_state(env.client)["restore"]
        feedback_changes = install_feedback_submit_spy(env.app, monkeypatch)
        measurement_changes = install_measurement_submit_spy(env.app, monkeypatch)

        bad_doc = _doc_with(
            [
                {"tag": "dup", "channel": 0, "feature": "Mean"},
                {"tag": "dup", "channel": 1, "feature": "Vpp"},
            ],
            [worker_config("w-restored", "dup", target=None)],
        )
        response = env.client.post(
            "/api/config/restore",
            json={"config": bad_doc, "restore_feedback": True},
            headers=headers,
        )
        # 业务失败按统一回执：ok=false outcome=measurement_<outcome>，不假成功。
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is False
        assert body["outcome"].startswith("measurement_"), body
        assert body["measurement_revision"] is None
        assert body["feedback"] is None
        assert body["message"]
        assert body["restore_id"] > before_restore["restore_id"]
        assert len(measurement_changes) == 1
        assert measurement_changes[0].completion.result(timeout=0).ok is False
        assert feedback_changes == [], "测量无效时不得投递反馈批次"

        state = get_state(env.client)
        assert state["measurement"]["revision"] == 1
        assert [spec["tag"] for spec in state["measurement"]["specs"]] == ["signal"]
        feedback = get_feedback(env.client)
        assert [w["worker_id"] for w in feedback["workers"]] == ["w-keep"]
        assert _find_worker(feedback, "w-keep") == before_worker
        restore = state["restore"]
        assert restore["source"] == "web" and restore["phase"] == "failed"
        assert restore["outcome"] == body["outcome"]
        assert restore["measurement_revision"] is None
        assert state["device"]["state"] == "stopped"
        env.sender.assert_not_called()


def test_explicit_restore_feedback_failure_keeps_measurement_and_old_workers(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _apply_measurements(env.client, headers, {"tag": "signal", "channel": 0, "feature": "Mean"})
        add = env.client.post(
            "/api/feedback/workers", json=worker_config("w-keep", "signal"), headers=headers,
        )
        assert add.status_code == 200 and add.json()["ok"] is True
        before_worker = _find_worker(get_feedback(env.client), "w-keep")
        assert before_worker["status"] == "running"
        feedback_changes = install_feedback_submit_spy(env.app, monkeypatch)

        # 测量有效（保留 signal 并新增 m-new），反馈批次含窗口 0 的非法 worker：整批失败。
        bad_doc = _doc_with(
            [
                {"tag": "signal", "channel": 0, "feature": "Mean"},
                {"tag": "m-new", "channel": 1, "feature": "Vpp"},
            ],
            [worker_config("w-bad", "m-new", target=None, window_size=0)],
        )
        response = env.client.post(
            "/api/config/restore",
            json={"config": bad_doc, "restore_feedback": True},
            headers=headers,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is False and body["outcome"] == "feedback_failed", body
        assert body["measurement_revision"] == 2
        assert body["measurement"]["ok"] is True and body["measurement"]["outcome"] == "applied"
        assert body["measurement"]["status"]["revision"] == 2
        assert body["feedback"]["ok"] is False
        assert body["feedback"]["action"] == "load_batch"
        assert body["feedback"]["error_code"] and body["feedback"]["message"]
        assert feedback_changes and feedback_changes[-1].change.expected_measurement_revision == 2

        state = get_state(env.client)
        # 测量先 applied 的结果仍保留；旧 workers 完整保留，新 worker 未加入。
        assert state["measurement"]["revision"] == 2
        assert [spec["tag"] for spec in state["measurement"]["specs"]] == ["signal", "m-new"]
        feedback = get_feedback(env.client)
        assert [w["worker_id"] for w in feedback["workers"]] == ["w-keep"]
        assert _find_worker(feedback, "w-keep") == before_worker
        restore = state["restore"]
        assert restore["source"] == "web" and restore["phase"] == "failed"
        assert restore["outcome"] == "feedback_failed"
        assert restore["measurement_revision"] == 2
        assert state["device"]["state"] == "stopped"
        assert state["device"]["generation"] == 0 and state["device"]["config_revision"] == 0
        env.sender.assert_not_called()
        env.art.assert_not_called()


# ═════════════════════════════════════════════════════════════════════════
# 旧恢复取消 / 版本竞态（确定性窗口，不靠 sleep 猜测）
# ═════════════════════════════════════════════════════════════════════════


def test_restore_http_timeout_is_unknown_and_never_submits_feedback_after_unknown(tmp_path, monkeypatch):
    """HTTP 等待超时：返回 504 unknown，取消未投递恢复；随后测量完成也不得补投反馈。"""
    with web_env(tmp_path, monkeypatch, action_timeout_s=0.25) as env:
        token = login(env.client)
        headers = auth_headers(token)
        feedback_changes = install_feedback_submit_spy(env.app, monkeypatch)
        measurement_changes = install_measurement_submit_spy(env.app, monkeypatch)
        real_set_specs = MeasurementProcessor.set_specs
        first = [True]

        def delayed_set_specs(processor, specs):
            if first[0]:
                first[0] = False
                time.sleep(1.0)
            return real_set_specs(processor, specs)

        monkeypatch.setattr(MeasurementProcessor, "set_specs", delayed_set_specs)
        doc = _doc_with(
            [{"tag": "m-late", "channel": 0, "feature": "Mean"}],
            [worker_config("w-after-unknown", "m-late", target=None)],
        )
        started = time.monotonic()
        response = env.client.post(
            "/api/config/restore",
            json={"config": doc, "restore_feedback": True},
            headers=headers,
        )
        elapsed = time.monotonic() - started

        assert response.status_code == 504, response.text
        body = response.json()
        assert body["ok"] is False and body["outcome"] == "unknown"
        assert body["error_code"] == "wait_timeout" and body["message"]
        assert type(body["restore_id"]) is int and body["restore_id"] == 1
        assert body["measurement"] is None and body["feedback"] is None
        assert body["measurement_revision"] in (None, 0)
        # 实际进入 HTTP 等待超时窗口（早于 1s 的核心测量完成）。
        assert 0.2 <= elapsed < 0.9, elapsed

        assert len(measurement_changes) == 1
        change = measurement_changes[0]
        assert not change.completion.cancelled()
        # 超时只结束等待/取消恢复编排；已提交的测量核心命令继续完成，不被取消。
        wait_until(lambda: change.completion.done(), timeout=5.0,
                   message="恢复超时后已提交的测量核心命令仍完成")
        result = change.completion.result(timeout=1)
        assert result.ok is True and result.outcome == "applied" and result.status.revision == 1
        assert not change.completion.cancelled()

        state = wait_state(
            env.client,
            lambda s: s["measurement"]["revision"] == 1
            and [spec["tag"] for spec in s["measurement"]["specs"]] == ["m-late"],
            message="超时后实际测量状态",
        )
        assert state["restore"]["phase"] == "failed"
        assert state["restore"]["outcome"] == "unknown"
        assert state["restore"]["restore_id"] == body["restore_id"]
        assert state["restore"]["message"]
        # 给被取消的旧恢复任务留出调度机会；它绝不能因测量随后完成而补投反馈。
        time.sleep(0.35)
        assert feedback_changes == [], "结果未知后不得把迟到的测量完成当作成功并提交反馈"
        assert get_feedback(env.client)["workers"] == []
        final = get_state(env.client)
        assert final["measurement"]["revision"] == 1
        assert final["measurement"]["specs"][0]["tag"] == "m-late"
        assert final["feedback"].get("known") is False or final["feedback"].get("total_count", 0) == 0
        assert final["restore"]["outcome"] == "unknown" and final["restore"]["phase"] == "failed"
        assert final["device"]["state"] == "stopped"
        assert final["device"]["generation"] == 0 and final["device"]["config_revision"] == 0
        assert final["latest_fitted"] is None
        env.sender.assert_not_called()
        env.art.assert_not_called()


def _install_restore_feedback_gate(env):
    """在“测量已 applied、反馈尚未提交”的协调器 hook 上暂停第一个恢复。

    使用 asyncio.Event 在应用事件循环内等待，不阻塞事件循环或工作线程；
    release 通过 loop.call_soon_threadsafe 唤醒。新恢复/手动反馈取消旧恢复
    任务时等待自然被取消，因此这是真实且确定的窗口，不依赖 sleep 猜测。
    """
    holder = {"event": None, "restore_id": None, "revision": None, "blocked": False}
    entered = threading.Event()

    async def hook(restore_id, revision):
        if holder["blocked"]:
            return
        holder["blocked"] = True
        holder["restore_id"] = restore_id
        holder["revision"] = revision
        holder["event"] = asyncio.Event()
        entered.set()
        await holder["event"].wait()

    env.app.restore_before_feedback_hook = hook

    def release():
        event = holder["event"]

        def setter():
            if event is not None:
                event.set()

        env.app._async_loop.call_soon_threadsafe(setter)

    return SimpleNamespace(entered=entered, holder=holder, release=release)


def _start_restore_thread(env, headers, doc, *, restore_feedback=True, box_key, box):
    def run():
        try:
            box[box_key] = env.client.post(
                "/api/config/restore",
                json={"config": doc, "restore_feedback": restore_feedback},
                headers=headers,
            )
        except BaseException as exc:  # 交给主线程断言
            box[box_key] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


def test_new_restore_cancels_old_undelivered_feedback_batch(tmp_path, monkeypatch):
    """旧恢复在 measurement 已完成、反馈未投递窗口被新恢复取消，绝不提交旧批次/覆盖新状态。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        gate = _install_restore_feedback_gate(env)
        feedback_changes = install_feedback_submit_spy(env.app, monkeypatch)
        box = {}
        doc_a = _doc_with(
            [{"tag": "mA", "channel": 0, "feature": "Mean"}],
            [worker_config("wA", "mA", target=None)],
        )
        doc_b = _doc_with(
            [{"tag": "mB", "channel": 1, "feature": "Vpp"}],
            [worker_config("wB", "mB", target=None)],
        )

        thread_a = _start_restore_thread(env, headers, doc_a, box_key="A", box=box)
        assert gate.entered.wait(8.0), "旧恢复未到达 measurement 完成、反馈未投递窗口"
        assert gate.holder["restore_id"] == 1 and gate.holder["revision"] == 1

        # 窗口内：旧恢复的 measurement 已实际生效，但旧反馈尚未提交。
        mid = wait_state(
            env.client,
            lambda s: s["measurement"]["revision"] == 1
            and [spec["tag"] for spec in s["measurement"]["specs"]] == ["mA"],
            message="旧恢复 measurement 已生效",
        )
        assert mid["restore"]["known"] is True
        assert mid["restore"]["restore_id"] == 1
        assert mid["restore"]["phase"] in {"applying_measurements", "applying_feedback"}
        assert feedback_changes == [], "反馈尚未投递"
        assert get_feedback(env.client)["workers"] == []

        # 新恢复 B 开始并完成：先测量，后只投递 B 的反馈。
        thread_b = _start_restore_thread(env, headers, doc_b, box_key="B", box=box)
        thread_b.join(timeout=15.0)
        assert not thread_b.is_alive(), "新恢复应无需等待旧恢复完成"
        response_b = box["B"]
        assert not isinstance(response_b, BaseException), response_b
        assert response_b.status_code == 200, response_b.text
        body_b = response_b.json()
        assert body_b["ok"] is True and body_b["outcome"] == "applied", body_b
        assert body_b["measurement_revision"] == 2
        assert body_b["restore_id"] > 1
        assert [entry.action for entry in feedback_changes] == ["load_batch"]
        assert feedback_changes[-1].change.config_list == doc_b["feedback_workers"]
        assert feedback_changes[-1].change.expected_measurement_revision == 2
        feedback_b = get_feedback(env.client)
        assert [w["worker_id"] for w in feedback_b["workers"]] == ["wB"]
        assert _find_worker(feedback_b, "wB")["status"] == "running"
        state_b = get_state(env.client)
        assert state_b["measurement"]["revision"] == 2
        assert [spec["tag"] for spec in state_b["measurement"]["specs"]] == ["mB"]
        assert state_b["restore"]["restore_id"] == body_b["restore_id"]
        assert state_b["restore"]["phase"] == "applied"

        # 旧恢复的等待已被新恢复取消；释放 hook 让旧任务收尾，不得投递旧 load_batch。
        gate.release()
        thread_a.join(timeout=10.0)
        assert not thread_a.is_alive()
        response_a = box["A"]
        assert not isinstance(response_a, BaseException), response_a
        assert response_a.status_code == 200, response_a.text
        body_a = response_a.json()
        assert body_a["ok"] is False and body_a["outcome"] == "cancelled", body_a
        assert body_a["restore_id"] == 1
        assert body_a["feedback"] is None
        assert body_a["restore_id"] != body_b["restore_id"]

        # 旧取消不得提交旧批次、不得覆盖新恢复状态/worker；事件总线无旧任务。
        assert [entry.action for entry in feedback_changes] == ["load_batch"]
        assert feedback_changes[-1].change.config_list == doc_b["feedback_workers"]
        final_feedback = get_feedback(env.client)
        assert [w["worker_id"] for w in final_feedback["workers"]] == ["wB"]
        assert final_feedback["running_count"] == 1 and final_feedback["total_count"] == 1
        final_state = get_state(env.client)
        assert final_state["measurement"]["revision"] == 2
        assert [spec["tag"] for spec in final_state["measurement"]["specs"]] == ["mB"]
        assert final_state["restore"] == state_b["restore"]
        assert final_state["device"]["state"] == "stopped"
        assert final_state["device"]["generation"] == 0 and final_state["device"]["config_revision"] == 0
        assert final_state["latest_fitted"] is None
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_manual_feedback_operation_cancels_pending_restore_feedback_delivery(tmp_path, monkeypatch):
    """手动反馈写操作取消尚未投递的旧恢复；旧恢复之后到达的完成不得覆盖手动结果。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        gate = _install_restore_feedback_gate(env)
        feedback_changes = install_feedback_submit_spy(env.app, monkeypatch)
        box = {}
        doc_a = _doc_with(
            [{"tag": "mA", "channel": 0, "feature": "Mean"}],
            [worker_config("wA", "mA", target=None)],
        )
        thread_a = _start_restore_thread(env, headers, doc_a, box_key="A", box=box)
        assert gate.entered.wait(8.0), "旧恢复未到达 measurement 完成、反馈未投递窗口"

        # 窗口内：手动新增一条无目标 worker；路由必须先取消旧恢复再提交。
        manual = worker_config("wM", "mA", target=None, kp=0.06)
        response = env.client.post("/api/feedback/workers", json=manual, headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ok"] is True and body["action"] == "add", body
        assert [entry.action for entry in feedback_changes] == ["add"]
        manual_feedback = get_feedback(env.client)
        assert [w["worker_id"] for w in manual_feedback["workers"]] == ["wM"]
        assert _find_worker(manual_feedback, "wM")["status"] == "running"

        # 旧恢复已被手动操作取消；释放 hook 让旧任务收尾，不得 load_batch 替换 wM。
        gate.release()
        thread_a.join(timeout=10.0)
        assert not thread_a.is_alive()
        response_a = box["A"]
        assert not isinstance(response_a, BaseException), response_a
        assert response_a.status_code == 200, response_a.text
        body_a = response_a.json()
        assert body_a["ok"] is False and body_a["outcome"] == "cancelled", body_a
        assert body_a["feedback"] is None
        assert body_a["measurement_revision"] == 1

        assert [entry.action for entry in feedback_changes] == ["add"], \
            "被取消的旧恢复不得投递 load_batch"
        final_feedback = get_feedback(env.client)
        assert [w["worker_id"] for w in final_feedback["workers"]] == ["wM"]
        worker = _find_worker(final_feedback, "wM")
        assert worker["status"] == "running" and worker["pid_config"] == manual["pid_config"]
        final_state = get_state(env.client)
        assert final_state["measurement"]["revision"] == 1
        assert [spec["tag"] for spec in final_state["measurement"]["specs"]] == ["mA"]
        assert final_state["restore"]["phase"] == "cancelled"
        assert final_state["restore"]["outcome"] == "cancelled"
        assert final_state["restore"]["restore_id"] == body_a["restore_id"]
        assert final_state["restore"]["source"] == "web"
        assert final_state["device"]["state"] == "stopped"
        assert final_state["device"]["generation"] == 0
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_restore_feedback_rejected_when_measurement_changes_before_batch_execution(tmp_path, monkeypatch):
    """恢复拿到测量 revision 后又发生新测量：反馈执行边界拒绝并保留原 workers。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _apply_measurements(env.client, headers, {"tag": "signal", "channel": 0, "feature": "Mean"})
        add = env.client.post(
            "/api/feedback/workers", json=worker_config("w-keep", "signal"), headers=headers,
        )
        assert add.status_code == 200 and add.json()["ok"] is True
        before_worker = _find_worker(get_feedback(env.client), "w-keep")
        assert before_worker["status"] == "running"

        gate = _install_restore_feedback_gate(env)
        feedback_changes = install_feedback_submit_spy(env.app, monkeypatch)
        box = {}
        doc_a = _doc_with(
            [
                {"tag": "signal", "channel": 0, "feature": "Mean"},
                {"tag": "mA", "channel": 1, "feature": "Vpp"},
            ],
            [worker_config("wA", "mA", target=None)],
        )
        thread_a = _start_restore_thread(env, headers, doc_a, box_key="A", box=box)
        assert gate.entered.wait(8.0), "恢复未到达 measurement 完成、反馈未投递窗口"
        # 恢复的 measurement 已生效（revision 2），但反馈尚未提交。
        wait_state(
            env.client,
            lambda s: s["measurement"]["revision"] == 2
            and [spec["tag"] for spec in s["measurement"]["specs"]] == ["signal", "mA"],
            message="恢复 measurement 已生效",
        )
        assert feedback_changes == []

        # 在反馈投递前，经同一共享 Control 再提交新测量（revision 3），只保留 signal。
        real_submit = env.app.measurement_control.submit
        direct = real_submit(
            [MeasurementSpec(tag="signal", channel=0, feature="Mean")],
            source="web",
        )
        assert direct.completion.result(timeout=5).ok is True
        wait_state(
            env.client,
            lambda s: s["measurement"]["revision"] == 3
            and [spec["tag"] for spec in s["measurement"]["specs"]] == ["signal"],
            message="恢复投递前测量 revision 已改变",
        )

        gate.release()
        thread_a.join(timeout=10.0)
        assert not thread_a.is_alive()
        response_a = box["A"]
        assert not isinstance(response_a, BaseException), response_a
        assert response_a.status_code == 200, response_a.text
        body_a = response_a.json()
        assert body_a["ok"] is False and body_a["outcome"] == "feedback_failed", body_a
        assert body_a["measurement_revision"] == 2
        assert body_a["measurement"]["ok"] is True and body_a["measurement"]["outcome"] == "applied"
        assert body_a["feedback"]["ok"] is False
        assert body_a["feedback"]["action"] == "load_batch"
        assert body_a["feedback"]["error_code"] and body_a["feedback"]["message"]
        assert "测量" in body_a["feedback"]["message"] or "版本" in body_a["feedback"]["message"] \
            or "revision" in body_a["feedback"]["message"]

        # 批次在执行时被 manager 拒绝：wA 未加入；原 w-keep 保留，新测量 revision 3 保持。
        assert [entry.action for entry in feedback_changes] == ["load_batch"]
        assert feedback_changes[-1].change.expected_measurement_revision == 2
        final_feedback = get_feedback(env.client)
        assert [w["worker_id"] for w in final_feedback["workers"]] == ["w-keep"]
        assert _find_worker(final_feedback, "w-keep") == before_worker
        assert final_feedback["running_count"] == 1 and final_feedback["total_count"] == 1
        final_state = get_state(env.client)
        assert final_state["measurement"]["revision"] == 3
        assert [spec["tag"] for spec in final_state["measurement"]["specs"]] == ["signal"]
        assert final_state["restore"]["phase"] == "failed"
        assert final_state["restore"]["outcome"] == "feedback_failed"
        assert final_state["restore"]["measurement_revision"] == 2
        assert final_state["restore"]["restore_id"] == body_a["restore_id"]
        assert final_state["device"]["state"] == "stopped"
        assert final_state["device"]["generation"] == 0
        assert final_state["latest_fitted"] is None
        env.sender.assert_not_called()
        env.art.assert_not_called()


def test_delivered_restore_batch_is_not_cancelled_and_manual_operation_orders_after_it(tmp_path, monkeypatch):
    """反馈批次已投递后不再被手动操作取消；二者按 EventBus 顺序执行。"""
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        feedback_changes = install_feedback_submit_spy(env.app, monkeypatch)
        entered, release = threading.Event(), threading.Event()
        manager = env.app._feedback_manager
        real_load = manager.load_config

        async def blocked_load(config_list, **kwargs):
            entered.set()
            await asyncio.to_thread(release.wait, 8.0)
            return await real_load(config_list, **kwargs)

        monkeypatch.setattr(manager, "load_config", blocked_load)
        doc_a = _doc_with(
            [{"tag": "mA", "channel": 0, "feature": "Mean"}],
            [worker_config("wA", "mA", target=None)],
        )
        box = {}
        thread_a = _start_restore_thread(env, headers, doc_a, box_key="A", box=box)
        assert entered.wait(8.0), "恢复反馈批次未进入执行阶段"
        # 批次已投递（delivered_feedback=True），正在 Manager 执行边界等待。
        mid = get_state(env.client)
        assert mid["restore"]["phase"] in {"applying_feedback", "applied"}
        assert mid["measurement"]["revision"] == 1
        # 此时恢复尚未终态；反馈批次已在途。
        assert "A" not in box

        manual = worker_config("wM", "mA", target=None, kp=0.06)
        manual_box = {}

        def send_manual():
            try:
                manual_box["response"] = env.client.post(
                    "/api/feedback/workers", json=manual, headers=headers,
                )
            except BaseException as exc:  # 交给主线程断言
                manual_box["response"] = exc

        thread_m = threading.Thread(target=send_manual, daemon=True)
        thread_m.start()
        wait_until(
            lambda: any(entry.action == "add" for entry in feedback_changes),
            timeout=5.0, message="手动 add 已入队",
        )
        # 手动操作不得取消已投递批次：恢复仍保持进行中（未提前 cancelled）。
        still = get_state(env.client)
        assert still["restore"]["phase"] in {"applying_feedback", "applied"}
        assert still["restore"]["outcome"] != "cancelled"
        assert "A" not in box

        release.set()
        thread_a.join(timeout=10.0)
        thread_m.join(timeout=10.0)
        assert not thread_a.is_alive() and not thread_m.is_alive()
        response_a = box["A"]
        assert not isinstance(response_a, BaseException), response_a
        assert response_a.status_code == 200, response_a.text
        body_a = response_a.json()
        assert body_a["ok"] is True and body_a["outcome"] == "applied", body_a
        assert body_a["feedback"]["ok"] is True and body_a["feedback"]["action"] == "load_batch"
        manual_response = manual_box["response"]
        assert not isinstance(manual_response, BaseException), manual_response
        assert manual_response.status_code == 200, manual_response.text
        manual_body = manual_response.json()
        assert manual_body["ok"] is True and manual_body["action"] == "add", manual_body

        # 已投递的 load_batch 先执行（workers=[wA]），随后手动 add 追加 wM。
        actions = [entry.action for entry in feedback_changes]
        assert actions == ["load_batch", "add"], actions
        assert feedback_changes[0].change.config_list == doc_a["feedback_workers"]
        assert feedback_changes[0].change.expected_measurement_revision == 1
        final_feedback = get_feedback(env.client)
        assert [w["worker_id"] for w in final_feedback["workers"]] == ["wA", "wM"]
        assert final_feedback["running_count"] == 2 and final_feedback["total_count"] == 2
        assert _find_worker(final_feedback, "wM")["pid_config"] == manual["pid_config"]
        final_state = get_state(env.client)
        assert final_state["restore"]["phase"] == "applied"
        assert final_state["restore"]["outcome"] == "applied"
        assert final_state["restore"]["restore_id"] == body_a["restore_id"]
        assert final_state["measurement"]["revision"] == 1
        assert [spec["tag"] for spec in final_state["measurement"]["specs"]] == ["mA"]
        assert final_state["device"]["state"] == "stopped"
        assert final_state["device"]["generation"] == 0 and final_state["device"]["config_revision"] == 0
        env.sender.assert_not_called()
        env.art.assert_not_called()


# ═════════════════════════════════════════════════════════════════════════
# 并发读取：状态与反馈编辑数据不依赖帧
# ═════════════════════════════════════════════════════════════════════════


def test_state_and_feedback_reads_are_safe_during_concurrent_updates_without_frames(tmp_path, monkeypatch):
    with web_env(tmp_path, monkeypatch) as env:
        token = login(env.client)
        headers = auth_headers(token)
        _apply_measurements(env.client, headers, {"tag": "signal", "channel": 0, "feature": "Mean"})
        add = env.client.post(
            "/api/feedback/workers", json=worker_config("w-read", "signal"), headers=headers,
        )
        assert add.status_code == 200 and add.json()["ok"] is True
        info = env.app.authoritative_state()
        assert info["latest_fitted"] is None and info["device_status"].state == "stopped"

        errors = []
        checked = {"reads": 0}
        stop = threading.Event()
        barrier = threading.Barrier(4)

        def reader(index):
            from starlette.testclient import TestClient

            client = TestClient(env.web_app, base_url=BASE)
            try:
                barrier.wait(timeout=5)
                while not stop.is_set():
                    state_response = client.get("/api/state")
                    feedback_response = client.get("/api/feedback")
                    if state_response.status_code != 200:
                        errors.append(("state", state_response.status_code, state_response.text))
                        break
                    if feedback_response.status_code != 200:
                        errors.append(("feedback", feedback_response.status_code, feedback_response.text))
                        break
                    state = state_response.json()
                    feedback = feedback_response.json()
                    if state.get("ok") is not True or feedback.get("ok") is not True:
                        errors.append(("shape", state.get("ok"), feedback.get("ok")))
                        break
                    if state["device"]["state"] != "stopped":
                        errors.append(("device", state["device"]))
                        break
                    if state["latest_fitted"] is not None:
                        errors.append(("unexpected-fitted", state["latest_fitted"]))
                        break
                    workers = feedback.get("workers")
                    if not isinstance(workers, list) or not all(
                        isinstance(w.get("pid_config"), dict)
                        and set(w["pid_config"]) == PID_FIELDS
                        and type(w.get("pid_revision")) is int
                        for w in workers
                    ):
                        errors.append(("worker-shape", workers))
                        break
                    if feedback.get("running_count") != feedback.get("total_count"):
                        # 无目标 worker 应始终可运行；读取不得看到撕裂计数。
                        errors.append(("counts", feedback.get("running_count"), feedback.get("total_count")))
                        break
                    checked["reads"] += 1
            except BaseException as exc:  # pragma: no cover - 失败时给出线程异常
                errors.append(("exception", repr(exc)))
            finally:
                client.close()

        readers = [threading.Thread(target=reader, args=(i,), daemon=True) for i in range(3)]
        for thread in readers:
            thread.start()
        barrier.wait(timeout=5)
        try:
            for expected_revision in range(1, 13):
                pid = pid_config(
                    kp=0.01 * expected_revision, preset_value=1.0 + expected_revision,
                    window_size=10 + expected_revision,
                )
                response = env.client.put(
                    "/api/feedback/workers/w-read/pid",
                    json={"pid_config": pid, "expected_pid_revision": expected_revision - 1},
                    headers=headers,
                )
                assert response.status_code == 200, response.text
                body = response.json()
                assert body["ok"] is True and body["action"] == "update_pid", body
                # 每次提交后写线程也能读到已提交值（不靠新帧）。
                wait_feedback(
                    env.client,
                    lambda data, rev=expected_revision, pid=pid: len(data["workers"]) == 1
                    and data["workers"][0]["pid_revision"] == rev
                    and data["workers"][0]["pid_config"] == pid,
                    timeout=5.0, message=f"PID revision {expected_revision} 权威可见",
                )
                assert get_state(env.client)["latest_fitted"] is None
        finally:
            stop.set()
            for thread in readers:
                thread.join(timeout=8.0)
                assert not thread.is_alive(), "并发读取线程未退出"
        assert errors == [], errors
        assert checked["reads"] > 0, "读取线程没有执行任何一次检查"
        final = get_feedback(env.client)
        assert len(final["workers"]) == 1
        assert final["workers"][0]["pid_revision"] == 12
        assert final["workers"][0]["pid_config"]["kp"] == pytest.approx(0.12)
        assert env.app.authoritative_state()["latest_fitted"] is None
        env.sender.assert_not_called()
        env.art.assert_not_called()
