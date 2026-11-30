import copy
import json
from unittest.mock import AsyncMock

import pytest

from scope.io.feedback_worker import Ad9910Target
from scope.io.window_power import WindowPowerManager
from scope.runtime import EventBus
from scope.runtime.fitted_snapshot import FittedSnapshot
from scope.runtime.rabi_preparation import (
    RabiPreparationAgent,
    ReferencePresetReader,
    make_rabi_request,
    validate_rabi_request,
)


def test_master_request_contains_only_rabi_and_timing():
    job = make_rabi_request({"rabi_mhz": [3, 5], "pulse_points": 3})
    assert job["groups"] == [{"target_rabi_mhz": 3}, {"target_rabi_mhz": 5}]
    assert validate_rabi_request(job) == job
    with pytest.raises(ValueError):
        make_rabi_request({"rabi_mhz": [3], "power_mw": 0.5})
    bad = copy.deepcopy(job)
    bad["groups"][0]["prepare"] = {"power_mw": 0.5}
    with pytest.raises(ValueError):
        validate_rabi_request(bad)


def test_agent_selects_compatible_history_without_claiming_rabi_verified():
    preparation = RabiPreparationAgent().resolve(3)
    assert preparation.pd_target_v == pytest.approx(0.432)
    assert preparation.measurement["tag"] == "m18"
    assert "pid" not in preparation.summary()
    assert preparation.record_id.startswith("native-")
    assert preparation.evidence["completed_points"] == 25
    assert not preparation.rabi_verified


@pytest.fixture
def reference_store(tmp_path):
    payload = {
        "schema_version": 2,
        "atomic_setup_id": "test-setup",
        "presets": {
            "2.5": {
                "target_MHz": 2.5,
                "status": "validated",
                "fitted_rabi_MHz": 2.5198,
                "blue_pd_V": 0.588885,
                "ir_pd_V": 0.546893,
                "eom_rf_MHz": 78.5202,
                "simulation_only": True,
            }
        },
    }
    path = tmp_path / "presets.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_reference_query_uses_target_key_and_keeps_window_mapping_unresolved(reference_store):
    original = reference_store.read_bytes()
    result = ReferencePresetReader(reference_store, "test-setup").get(2.50)
    assert result["record_key"] == "2.5"
    assert result["pd_targets"]["blue_420"]["target_v"] == 0.588885
    assert result["pd_targets"]["ir_1013"]["target_v"] == 0.546893
    assert all(v["measurement"] is None for v in result["pd_targets"].values())
    assert result["requires_art_window_mapping"] and not result["ready"]
    assert "pid" not in result
    assert reference_store.read_bytes() == original


@pytest.mark.parametrize("mutation", ["missing", "status", "setup", "pd", "target"])
def test_reference_query_rejects_unusable_presets(reference_store, mutation):
    data = json.loads(reference_store.read_text(encoding="utf-8"))
    record = data["presets"]["2.5"]
    if mutation == "missing":
        data["presets"] = {}
    elif mutation == "status":
        record["status"] = "failed"
    elif mutation == "setup":
        data["atomic_setup_id"] = "other-setup"
    elif mutation == "pd":
        record["ir_pd_V"] = float("nan")
    else:
        record["target_MHz"] = 3
    reference_store.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        ReferencePresetReader(reference_store, "test-setup").get(2.5)


@pytest.mark.parametrize("target", [4.5, True, float("nan"), -1])
def test_agent_does_not_guess_missing_or_invalid_target(target):
    with pytest.raises(ValueError):
        RabiPreparationAgent().resolve(target)


@pytest.mark.parametrize(
    "mutation", ["context", "unfinished", "nan", "window", "tolerance", "frequency_nan"]
)
def test_incompatible_history_rejected_before_pid(tmp_path, mutation):
    agent = RabiPreparationAgent()
    data = json.loads(agent.path.read_text(encoding="utf-8"))
    record = data["records"][0]
    if mutation == "context":
        data["context_id"] = "two-beam-reference-calibration"
    elif mutation == "unfinished":
        record["status"] = "cancelled"
    elif mutation == "nan":
        record["pd_target_v"] = float("nan")
    elif mutation == "window":
        record["measurement"]["channel"] = 1
    elif mutation == "tolerance":
        record["settling"]["tolerance_mw"] = 0.001
    else:
        record["frequency_hz"] = float("nan")
    path = tmp_path / "history.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        RabiPreparationAgent(path).resolve(3)


async def test_ready_requires_consecutive_in_range_blank_cycles_and_freshness():
    bus = EventBus()
    for name in ("frame.fitted", "feedback.status", "power.status"):
        bus.register_topic(name)
    now = [0.0]
    sender = AsyncMock()
    sender.adjust_delta.return_value = True
    manager = WindowPowerManager(
        bus, Ad9910Target("127.0.0.1", 1), sender, clock=lambda: now[0], measurement_key="m18"
    )
    preparation = RabiPreparationAgent().resolve(3)
    await manager.initialize()
    try:
        accepted = await manager.accept(preparation.intent(), 0, preparation=preparation)
        assert not accepted["ready"]
        assert accepted["preparation"]["record_id"] == preparation.record_id
        assert manager._workers["power"].pid_config.kp == 0.012
        async def sample(seq, value, captured_at=None):
            await manager._dispatch_snapshot(FittedSnapshot(
                seq, {"m18": value}, captured_at=captured_at,
                feedback_allowed_tags=frozenset({"m18"}),
            ))

        for seq, (ts, value) in enumerate(
            [(0.15, 0.430), (0.25, 0.465), (0.35, 0.430), (0.55, 0.434)], start=1
        ):
            now[0] = ts
            await sample(seq, value)
            assert not manager.cached_status()["ready"]
        assert manager.stable_cycles == 2
        now[0] = 0.6
        await sample(5, 0.432)
        status = manager.cached_status()
        assert status["ready"]
        assert status["stable_cycles"] == 3
        assert status["pd_span_v"] == pytest.approx(0.004)
        assert status["stable_for_s"] == pytest.approx(0.25)
        now[0] = 0.92
        await sample(6, 0.432, captured_at=0.59)
        await manager.watchdog()
        assert not manager.cached_status()["ready"]
        with pytest.raises(ValueError):
            await manager.enter_windows(manager.generation)
        now[0] = 0.94
        await sample(7, 0.432, captured_at=0.92)
        assert manager.cached_status()["ready"]
        assert manager.cached_status()["sample_age_s"] == pytest.approx(0.02)
        await manager.enter_windows(manager.generation)
        assert not manager.cached_status()["ready"]
        assert manager.state == "window_feedback"
    finally:
        await manager.stop()
