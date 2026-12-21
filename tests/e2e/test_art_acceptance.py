"""验收 CLI 的离线合同。即使走实机分支，厂商模块也完全由 bench 替代。"""

import asyncio
import json
import sys
import threading
from dataclasses import asdict

import pytest

from scope.hardware import DeviceConfig
from scope.hardware.device_settings import default_art_params
from scripts import art_acceptance as cli

pytestmark = [pytest.mark.e2e, pytest.mark.usefixtures("bench")]


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "input.json"
    cfg = DeviceConfig(sample_rate=12000, record_length=1024, channels_enabled=[2, 3])
    params = {**default_art_params(), "device_name": "TestDaq", "ai_channels": "ai2:3",
              "trigger_source": "ai3", "read_timeout": 0.3}
    path.write_text(json.dumps({
        "device": {"params": params, "config": asdict(cfg)},
        "feedback_workers": [{"token": "must-not-be-exported"}],
    }), encoding="utf-8")
    return path


def invoke(path, *, timeout=2):
    target = path.with_name("evidence.jsonl")
    code = cli.main(["--hardware", "--config", str(path), "--output", str(target),
                     "--timeout", str(timeout), "--frames", "2"])
    data = target.read_text(encoding="utf-8")
    assert "must-not-be-exported" not in data
    events = [json.loads(line) for line in data.splitlines()]
    assert len({e["run_id"] for e in events}) == 1
    assert events[0]["event"] == "start" and events[0]["mode"] == "hardware"
    assert events[-2]["event"] == "cleanup" and events[-1]["event"] == "result"
    assert cli.main(["--verify", str(target)]) == (0 if code == 0 else 1)
    return code, events


def test_preflight_has_no_side_effects_or_feedback_data(bench, config, capsys):
    assert cli.main(["--config", str(config)]) == 0
    output = capsys.readouterr().out
    assert "must-not-be-exported" not in output
    assert json.loads(output)["mode"] == "plan"
    assert not bench.tasks and not config.with_name("evidence.jsonl").exists()


@pytest.mark.parametrize("extra", [
    ["--frames", "1"], ["--timeout", "nan"], ["--timeout", "0"],
    ["--hardware"], ["--hard"], ["--output", "ignored"], ["--timeout", "1e90"],
])
def test_bad_flags_never_touch_driver(bench, config, extra):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--config", str(config), *extra])
    assert exc.value.code == 2 and not bench.tasks


@pytest.mark.parametrize("bad", [
    {}, {"device": {}}, {"device": {"params": {}, "config": {}}},
    {"device": {"params": None, "config": None}},
])
def test_invalid_input_rejected_before_hardware(bench, config, bad):
    config.write_text(json.dumps(bad), encoding="utf-8")
    target = config.with_name("evidence.jsonl")
    assert cli.main(["--hardware", "--config", str(config), "--output", str(target)]) == 2
    assert not bench.tasks and not target.exists()


def test_both_modes_are_validated_before_hardware(bench, config):
    doc = json.loads(config.read_text(encoding="utf-8"))
    doc["device"]["config"]["acquisition_mode"] = "finite"
    doc["device"]["params"]["trigger_source"] = "ai9"  # 不在连续采集范围
    config.write_text(json.dumps(doc), encoding="utf-8")
    assert cli.main(["--hardware", "--config", str(config), "--output", str(config) + ".log"]) == 2
    assert not bench.tasks


def test_existing_report_never_overwritten(bench, config):
    original = config.read_bytes()
    assert cli.main(["--hardware", "--config", str(config), "--output", str(config)]) == 2
    assert config.read_bytes() == original and not bench.tasks


@pytest.mark.parametrize("start_mode", ["continuous", "finite"])
def test_acceptance_reconfigures_actual_driver_and_matches_frames(bench, config, start_mode):
    doc = json.loads(config.read_text(encoding="utf-8"))
    doc["device"]["config"]["acquisition_mode"] = start_mode
    config.write_text(json.dumps(doc), encoding="utf-8")
    code, events = invoke(config)
    assert code == 0 and events[-1]["outcome"] == "automated_pass"
    assert events[-1]["manual_acceptance"] == "pending"
    assert len(events[0]["source_sha256"]) == 64
    assert not events[0]["feedback_enabled"] and not events[0]["rpyc_enabled"]
    assert events[-2]["stopped"] and not events[-2]["threads"]
    assert all(t.closed for t in bench.tasks)
    assert len([t for t in bench.tasks if t.mode == "finite"]) >= 2
    assert all(t.channels == ["TestDaq/ai2", "TestDaq/ai3"] for t in bench.tasks)
    assert all(t.trigger_source == "TestDaq/ai3" for t in bench.tasks)
    assert bench.tasks[0].creator == "scope-device"
    assert all(t.creator in {"scope-device", "art-acquire"} for t in bench.tasks)

    def select(event):
        return [r for r in events if r["event"] == event]

    results = select("config.result")
    assert [r["outcome"] for r in results] == [
        "test_passed", "applied", "test_passed", "applied", "test_passed", "invalid",
    ]
    assert [r["change_id"] for r in results] == list(range(1, 7))
    assert [r["request_id"] for r in results] == [r["request_id"] for r in select("config.change")]
    healthy = [r for r in select("device.status") if r["state"] == "healthy"]
    assert [r["config_revision"] for r in healthy] == [0, 1, 2]
    assert [r["active"]["acquisition_mode"] for r in healthy] == events[0]["modes"]
    assert events[0]["modes"][0] == events[0]["modes"][-1] == start_mode
    assert len(set(events[0]["modes"])) == 2
    assert [r["matched"] for r in select("frames_checked")] == [2, 2, 2, 1]
    for frame, status in zip(select("frame"), [*healthy, healthy[-1]], strict=True):
        assert frame["matched_raw"]["generation"] == status["generation"]
        assert frame["first_raw"]["source"] == "art"
        assert frame["matched_raw"]["shape"] == [2, 1024]
        assert frame["values"] == {
            "ai2.mean": 1.0, "ai2.vpp": 2.0, "ai3.mean": 1.0, "ai3.vpp": 2.0,
        }
        assert frame["measurement_revision"] == 1


def test_no_driver_no_simulation_success(bench, config, monkeypatch):
    monkeypatch.setitem(sys.modules, "artdaq", None)
    code, events = invoke(config)
    assert code == 1 and events[-1]["outcome"] == "failed"
    assert not bench.tasks and events[-2]["stopped"]
    assert not any(e.get("source") == "simulator" for e in events)


def test_restored_is_failed_acceptance_while_waiting_for_verified_frame(bench, config):
    bench.fail_next_mode = "finite"
    code, events = invoke(config)
    assert code == 1 and events[-1]["outcome"] == "failed"
    restored = next(r for r in events if r.get("outcome") == "restored")
    assert restored["status"]["state"] == "recovering"
    assert restored["status"]["config_revision"] == 0
    assert events[-2]["stopped"] and all(t.closed for t in bench.tasks)


@pytest.mark.parametrize("fault", ["shape", "nonfinite", "silence", "no_trigger", "close"])
def test_missing_or_unusable_data_and_cleanup_failures_never_pass(bench, config, fault):
    if fault == "shape":
        bench.bad_shape = True
        doc = json.loads(config.read_text(encoding="utf-8"))
        doc["device"]["params"]["trigger_source"] = "ai2"
        config.write_text(json.dumps(doc), encoding="utf-8")
    if fault == "nonfinite":
        bench.nonfinite_row = 0
    if fault == "silence":
        bench.gate.clear()
    if fault == "no_trigger":
        bench.signal = False
    if fault == "close":
        bench.fail_close = True
    code, events = invoke(config, timeout=2.5 if fault == "silence" else 0.8)
    assert code == 1 and events[-1]["outcome"] == "failed"
    if fault == "silence":
        assert any(e.get("state") == "stalled" for e in events)
    diagnostic = next(e for e in events if e["event"] == "before_stop")
    if fault == "shape":
        assert diagnostic["first_raw"]["shape"] == [1, 1024]
    if fault == "nonfinite":
        assert "ai2" in events[-1]["message"]
    if fault == "no_trigger":
        assert diagnostic["device"]["phase"] == "samples"
        assert not any(e.get("state") == "stalled" for e in events)
        assert "超时" in events[-1]["message"]
    if fault == "close":
        assert not events[-2]["stopped"] and events[-2]["state"] == "error"
    else:
        assert events[-2]["stopped"] and all(t.closed for t in bench.tasks)
    assert not any(t.name == "scope-device" for t in threading.enumerate())


def test_flat_single_channel_with_software_edge_and_no_hardware_trigger(bench, config):
    doc = json.loads(config.read_text(encoding="utf-8"))
    doc["device"]["config"]["channels_enabled"] = [5]
    doc["device"]["params"].update(ai_channels="ai5", trigger_source="", trigger_slope="falling")
    config.write_text(json.dumps(doc), encoding="utf-8")
    code, events = invoke(config)
    assert code == 0 and all(t.trigger_source is None for t in bench.tasks)
    for frame in [event for event in events if event["event"] == "frame"]:
        assert frame["matched_raw"]["shape"] == [1, 1024]
        assert frame["values"] == {"ai5.mean": 1.0, "ai5.vpp": 2.0}


def test_nonfinite_second_input_is_not_hidden_by_healthy_first_channel(bench, config):
    doc = json.loads(config.read_text(encoding="utf-8"))
    doc["device"]["params"]["trigger_source"] = "ai2"
    config.write_text(json.dumps(doc), encoding="utf-8")
    bench.nonfinite_row = 1
    code, events = invoke(config)
    assert code == 1 and "ai3" in events[-1]["message"]
    assert events[-2]["stopped"]


def test_finite_wait_diagnosis_is_retained_before_cleanup(bench, config):
    bench.signal = False
    doc = json.loads(config.read_text(encoding="utf-8"))
    doc["device"]["config"]["acquisition_mode"] = "finite"
    config.write_text(json.dumps(doc), encoding="utf-8")
    code, events = invoke(config, timeout=1.8)
    diagnostic = next(e for e in events if e["event"] == "before_stop")
    assert code == 1 and "超时" in events[-1]["message"]
    assert diagnostic["device"]["phase"] == "waiting_trigger"
    assert diagnostic["first_raw"] is None and not diagnostic["device"]["stalls"]
    assert events[-2]["stopped"]


def test_interrupt_during_collection_leaves_a_closed_failed_run(bench, config, monkeypatch):
    async def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.AcquisitionCheck, "collect", interrupt)
    code, events = invoke(config)
    assert code == 130 and events[-1]["outcome"] == "interrupted"
    assert events[-2]["stopped"] and bench.tasks and all(task.closed for task in bench.tasks)


def test_losing_evidence_storage_still_closes_tasks(bench, config, monkeypatch):
    write = cli.Journal.write
    broken = False

    def disk_full(journal, event, **data):
        nonlocal broken
        if broken or event == "frame":
            broken = True
            raise OSError("disk full")
        write(journal, event, **data)

    monkeypatch.setattr(cli.Journal, "write", disk_full)
    out = config.with_name("incomplete.jsonl")
    code = cli.main(["--hardware", "--config", str(config), "--output", str(out), "--timeout", "2"])
    assert code == 2 and bench.tasks and all(task.closed for task in bench.tasks)
    assert "automated_pass" not in out.read_text(encoding="utf-8")


def test_verification_rejects_mixed_incomplete_or_inconsistent_evidence(bench, config, capsys):
    code, records = invoke(config)
    assert code == 0
    opened = len(bench.tasks)
    target = config.with_name("copy.jsonl")
    capsys.readouterr()

    def verify(lines):
        text = "".join(json.dumps(record) + "\n" for record in lines)
        target.write_text(text, encoding="utf-8")
        result = cli.main(["--verify", str(target)])
        assert len(bench.tasks) == opened and target.read_text(encoding="utf-8") == text
        return result

    assert verify(records) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["matched"] == 7 and summary["manual_acceptance"] == "pending"
    assert summary["run_id"] == records[0]["run_id"]
    assert [r["config_revision"] for r in summary["samples"]] == [0, 1, 2, 2]
    assert summary["samples"][-1]["after_rejection"]
    assert all(r["values"]["ai3.vpp"] == 2.0 for r in summary["samples"])
    assert verify([]) == 1
    assert verify(records[-1:]) == 1
    assert verify(records[:-1]) == 1
    assert verify([records[0], records[-1]]) == 1
    assert verify([r for r in records if r["event"] != "config.result"]) == 1
    for event, changes in [
        ("start", {"source_sha256": "z" * 64}),
        ("config.change", {"run_id": "other"}),
        ("config.result", {"elapsed_s": -1}),
        ("config.result", {"request_id": "other"}),
        ("device.status", {"state": "simulating"}),
        ("frame", {"measurement_revision": 23}),
        ("frame", {"values": {"ai2.mean": 1.0, "ai2.vpp": 2.0}}),
        ("frames_checked", {"matched": 1}),
        ("before_stop", {"device": {"stalls": 1, "state": "healthy"}}),
        ("cleanup", {"config": {"outcomes": {"applied": 1}}}),
        ("cleanup", {"threads": ["art-acquire"]}),
    ]:
        altered = records.copy()
        idx = next(i for i, record in enumerate(altered) if record["event"] == event)
        altered[idx] = {**altered[idx], **changes}
        assert verify(altered) == 1
    repeated = records.copy()
    samples = [i for i, record in enumerate(records) if record["event"] == "frame"]
    repeated[samples[-1]] = records[samples[-2]]
    assert verify(repeated) == 1
    for extra in (["--hardware", "--output", str(config)], ["--frames", "50"], ["--timeout", "1"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(["--verify", str(target), *extra])
        assert exc.value.code == 2 and len(bench.tasks) == opened


def test_failure_including_rollback_never_switches_to_simulation(bench, config):
    bench.fail_reopen = True
    code, events = invoke(config)
    assert code == 1 and events[-2]["stopped"]
    assert [r["outcome"] for r in events if r["event"] == "config.result"] == ["test_passed", "failed"]
    assert all(r["source"] == "art" for r in events if r["event"] == "device.status")
    assert len(bench.tasks) == 1 and bench.tasks[0].closed


def test_a_crashed_stream_monitor_prevents_acceptance_even_with_data(bench, config, monkeypatch):
    async def broken_monitor(manager):
        while not bench.tasks:
            await asyncio.sleep(0.005)
        raise RuntimeError("stream monitor fault")

    monkeypatch.setattr(cli.DeviceManager, "monitor_stream", broken_monitor)
    code, events = invoke(config)
    assert code == 1 and "stream monitor fault" in events[-1]["message"]
    assert events[-2]["stopped"] and all(t.closed for t in bench.tasks)
