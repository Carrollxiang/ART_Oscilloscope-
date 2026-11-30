"""Real loopback RPC and real feedback/measurement code, never hardware."""
import asyncio
import math
import time

import pytest

from scope.io.power_control import PowerIntent
from scope.runtime.pid_controller import PidConfig, PidController
from scope.simulation.lab import Lab, ArtClient
from scope.simulation.plant import OpticalPlant, AMP_MAX
from scope.simulation.sequence import Sequencer, validate_plan
from scope.simulation.rydberg import make_rabi_plan


def wait_for(client, predicate, timeout=12):
    deadline = time.monotonic()+timeout
    while time.monotonic() < deadline:
        status = client.status()
        if predicate(status):
            return status
        time.sleep(0.05)
    raise AssertionError(f"timed out: {status}")


@pytest.fixture(scope="module")
def lab():
    with Lab() as value:
        yield value


@pytest.mark.parametrize("kwargs", [dict(power_mw=float("nan")),
    dict(power_mw=float("inf")), dict(power_mw=-1), dict(frequency_hz=1),
    dict(ramp_s=9, timeout_s=8), dict(power_mw=True)])
def test_reject_invalid_intents(kwargs):
    values = dict(frequency_hz=80e6, power_mw=1)
    values.update(kwargs)
    with pytest.raises(ValueError):
        PowerIntent(**values).validate()


def test_deadband_reawakens_and_new_goal_discards_old_integral():
    pid = PidController(PidConfig(1, kp=0.1, ki=0.01, deadband=0.02))
    pid.step(0.5)
    assert pid.step(0.995) is None
    assert pid.step(0.8) > 0  # deadband is not a terminal stop
    pid.set_setpoint(4)
    assert pid.errors_count == 0
    assert pid.step(1) > 0
    with pytest.raises(ValueError):
        pid.set_setpoint(float("nan"))


def test_plant_frequency_and_transmission_affect_optical_power():
    clock = [0.0]
    plant = OpticalPlant(clock=lambda: clock[0])
    plant.set_amplitude(AMP_MAX)
    clock[0] = 2
    center = plant.snapshot()["power_mw"]
    plant.set_frequency(60e6)
    clock[0] = 4
    edge = plant.snapshot()["power_mw"]
    assert edge < center * 0.6
    plant.set_transmission(0.5)
    clock[0] = 6
    assert plant.snapshot()["power_mw"] < edge * 0.55
    plant.adjust_amplitude(AMP_MAX)
    assert plant.amplitude == AMP_MAX


def test_rpc_power_scan_frequency_scan_disturbance_and_zero(lab):
    with ArtClient(lab.art_port) as client:
        for frequency, power in [(80e6, 0.5), (70e6, 4), (90e6, 4), (80e6, 2)]:
            accepted = client.command("set", frequency_hz=frequency, power_mw=power, ramp_s=0.2)
            state = wait_for(client, lambda s: s["state"] == "stable")
            assert state["generation"] == accepted["generation"]
            assert abs(state["measured_mw"]-power) <= 0.03
            assert state["dds"]["frequency_hz"] == frequency
            assert 0 <= state["dds"]["amplitude"] <= AMP_MAX
        before = state["dds"]["amplitude"]
        client.command("disturb", transmission=0.6)
        wait_for(client, lambda s: s["state"] == "adjusting")
        state = wait_for(client, lambda s: s["state"] == "stable")
        assert state["dds"]["amplitude"] > before*1.15
        client.command("set", frequency_hz=80e6, power_mw=0, ramp_s=0.1)
        state = wait_for(client, lambda s: s["state"] == "stable")
        assert state["dds"]["amplitude"] == 0
        client.command("disturb", transmission=1)


def test_unreachable_target_times_out_and_hold_has_no_late_writes(lab):
    with ArtClient(lab.art_port) as client:
        client.command("set", frequency_hz=60e6, power_mw=10,
                       ramp_s=0, settle_s=0.1, timeout_s=2)
        state = wait_for(client, lambda s: s["state"] == "fault", timeout=5)
        assert "超时" in state["reason"]
        client.command("hold")
        time.sleep(0.15)
        before = client.status()["dds"]["writes"]
        time.sleep(0.25)
        assert client.status()["dds"]["writes"] == before
        client.command("off")
        wait_for(client, lambda s: s["dds"]["amplitude"] == 0)


def test_invalid_remote_request_does_not_take_control(lab):
    with ArtClient(lab.art_port) as client:
        before = client.status()["generation"]
        with pytest.raises(Exception):
            client.command("set", frequency_hz=80e6, power_mw=-1)
        assert client.status()["generation"] == before


def test_sequencer_completes_dwell_and_cancel_preserves_ownership(lab):
    seq = Sequencer(lab.art_port)
    try:
        seq.start([dict(frequency_hz=80e6, power_mw=1, ramp_s=0.1, dwell_s=0.2),
                   dict(frequency_hz=75e6, power_mw=3, ramp_s=0.1, dwell_s=0.2)])
        seq.thread.join(timeout=23)
        result = seq.snapshot()
        assert result["state"] == "completed", result
        assert len(result["results"]) == 2
        assert all(abs(row["measured_mw"]-row["power_mw"]) <= 0.03 for row in result["results"])
        seq.start([dict(frequency_hz=80e6, power_mw=4, dwell_s=10)])
        with pytest.raises(ValueError, match="控制权"):
            seq.manual("off")
        time.sleep(0.2)
        seq.cancel()
        seq.thread.join(timeout=5)
        assert seq.snapshot()["state"] == "cancelled"
        with ArtClient(lab.art_port) as client:
            assert client.status()["state"] == "hold"
    finally:
        seq.close()


def test_plan_is_fully_validated_before_starting():
    with pytest.raises(ValueError):
        validate_plan([dict(frequency_hz=80e6, power_mw=1),
                       dict(frequency_hz=80e6, power_mw=-1)])


def test_pulse_darkness_never_changes_held_amplitude_and_next_point_reopens_cw(lab):
    with ArtClient(lab.art_port) as client:
        accepted = client.command("set", frequency_hz=80e6, power_mw=1.2, ramp_s=0.1, settle_s=0.15)
        wait_for(client, lambda s: s["state"] == "stable")
        client.command("begin_scan", generation=accepted["generation"], policy="freeze")
        time.sleep(0.1)  # latest DDS readback includes the last completed PID write
        before = client.status()["dds"]
        client.command("pulse", generation=accepted["generation"], pulse_us=0.25)
        state = wait_for(client, lambda s: not s["dds"]["gate_open"] and s["measured_mw"] < 0.02)
        assert state["state"] == "hold"
        assert state["dds"]["amplitude"] == before["amplitude"]
        assert state["dds"]["writes"] == before["writes"]
        assert state["dds"]["pulse_count"] == before["pulse_count"]+1
        client.command("end_scan", generation=accepted["generation"])
        client.command("set", frequency_hz=80e6, power_mw=0.6, ramp_s=0.1, settle_s=0.15)
        state = wait_for(client, lambda s: s["state"] == "stable")
        assert state["dds"]["gate_open"]
        assert abs(state["measured_mw"]-0.6) <= 0.03


def test_rabi_reprepares_every_point_before_pulse_and_exports_counts(lab):
    seq = Sequencer(lab.art_port)
    try:
        job = make_rabi_plan(dict(rabi_mhz=[3, 5], pulse_points=3, pulse_stop_us=0.2))
        seq.start_rabi(job)
        seq.thread.join(timeout=40)
        snapshot = seq.snapshot()
        assert snapshot["state"] == "completed", snapshot
        rows, prepared = snapshot["results"], snapshot["prepared"]
        assert len(rows) == len(prepared) == 6
        assert len({row["generation"] for row in rows}) == 6
        for row, prep in zip(rows, prepared):
            assert row["generation"] == prep["generation"]
            assert row["acquired_elapsed_s"] > row["prepared_elapsed_s"]
            assert abs(row["measured_mw"]-row["target_mw"]) <= 0.01
            assert row["accepted_atoms"] == 500
            assert row["survival"] == row["survived_atoms"]/500
        with ArtClient(lab.art_port) as client:
            state = wait_for(client, lambda s: not s["dds"]["gate_open"])
            assert state["state"] == "hold" and state["scan_policy"] is None
    finally:
        seq.close()


def test_rabi_failed_preparation_never_pulses_and_stale_cleanup_cannot_take_ownership(lab):
    seq = Sequencer(lab.art_port)
    try:
        job = make_rabi_plan(dict(rabi_mhz=[3], pulse_points=2))
        job["groups"][0]["prepare"].update(frequency_hz=60e6, power_mw=10, ramp_s=0, settle_s=0.1, timeout_s=0.5)
        with ArtClient(lab.art_port) as client:
            before = client.status()["dds"]["pulse_count"]
            seq.start_rabi(job)
            seq.thread.join(timeout=8)
            result = seq.snapshot()
            assert result["state"] == "fault", result
            assert result["results"] == result["prepared"] == []
            assert client.status()["dds"]["pulse_count"] == before
            old_generation = client.status()["generation"]
            newer = client.command("set", frequency_hz=80e6, power_mw=1)
            seq._pause_owned(old_generation)
            state = client.status()
            assert state["generation"] == newer["generation"]
            assert state["state"] == "adjusting"
    finally:
        seq.close()


def test_cancel_during_preparation_does_not_execute_experiment(lab):
    seq = Sequencer(lab.art_port)
    try:
        job = make_rabi_plan(dict(rabi_mhz=[3], pulse_points=2, settle_s=2, timeout_s=5))
        with ArtClient(lab.art_port) as client:
            before = client.status()["dds"]["pulse_count"]
            seq.start_rabi(job)
            time.sleep(0.15)
            seq.cancel()
            seq.thread.join(timeout=5)
            assert seq.snapshot()["state"] == "cancelled"
            assert seq.snapshot()["results"] == seq.snapshot()["prepared"] == []
            assert client.status()["dds"]["pulse_count"] == before
    finally:
        seq.close()
