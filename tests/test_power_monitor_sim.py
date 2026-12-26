"""Real loopback protocol checks for the small AtomPilot test double only."""

from contextlib import contextmanager
import threading

import pytest
import rpyc

from scripts.power_monitor_sim import make_server


@pytest.fixture
def simulator():
    @contextmanager
    def running(mode="normal"):
        server = make_server(port=0, mode=mode)
        server._listen()
        thread = threading.Thread(target=server.start, name="power-monitor-sim", daemon=True)
        thread.start()
        try:
            yield server.port
        finally:
            server.close()
            thread.join(timeout=3)
            assert not thread.is_alive()
    return running


def connect(port):
    return rpyc.connect("127.0.0.1", port, config={"allow_pickle": False, "sync_request_timeout": 3})


def test_shared_read_write_receipts_and_restart(simulator):
    # Two workers and multiple connections: state is shared, repeat writes report unchanged.
    with simulator() as port, connect(port) as first, connect(port) as second:
        ids = set()
        for worker, key, initial, value in (("w10", "power_420", 1.25, 0.0),
                                             ("w11", "power_1013", 1.28, 5.0)):
            snapshot = first.root.get_feedback_worker(worker)["worker"]
            assert snapshot["worker_id"] == worker
            assert snapshot["measurement_key"] == key
            assert snapshot["preset_value"] == initial
            for previous, changed in ((initial, True), (value, False)):
                reply = first.root.set_feedback_setpoint(worker, value)
                assert reply["ok"] is True
                assert reply["worker_id"] == worker
                assert reply["previous_value"] == previous
                assert reply["preset_value"] == value
                assert reply["changed"] is changed
                assert reply["status"] == "paused"
                assert reply["max_error_ratio"] == 0.002
                assert reply["request_id"] and reply["request_id"] not in ids
                ids.add(reply["request_id"])
            assert second.root.get_feedback_worker(worker)["worker"]["preset_value"] == value
        with pytest.raises(AttributeError):
            first.root.make_server()
    with simulator() as port, connect(port) as conn:
        assert conn.root.get_feedback_worker("w10")["worker"]["preset_value"] == 1.25


@pytest.mark.parametrize("value", [True, None, "2", float("nan"), float("inf"), -0.1, 5.1, 10**400])
def test_invalid_value_rejected_without_change(simulator, value):
    # External malformed/out-of-range inputs cannot alter the stored setpoint.
    with simulator() as port, connect(port) as conn:
        assert conn.root.set_feedback_setpoint("w10", value)["error"] == "invalid_value"
        assert conn.root.get_feedback_worker("w10")["worker"]["preset_value"] == 1.25


def test_unknown_and_invalid_worker(simulator):
    with simulator() as port, connect(port) as conn:
        for worker, error in (("missing", "worker_not_found"), (None, "invalid_value"), ("", "invalid_value")):
            assert conn.root.get_feedback_worker(worker)["error"] == error
            assert conn.root.set_feedback_setpoint(worker, 1.0)["error"] == error


@pytest.mark.parametrize("mode", ["read-offline", "write-timeout", "mismatch-worker", "mismatch-value"])
def test_fixed_fault_modes(simulator, mode):
    # Faults affect only the selected reply; timeout is immediate and never updates state.
    with simulator(mode) as port, connect(port) as conn:
        if mode == "read-offline":
            assert conn.root.get_feedback_worker("w10")["error"] == "device_offline"
            return
        reply = conn.root.set_feedback_setpoint("w10", 2.0)
        if mode == "write-timeout":
            assert reply["ok"] is False and reply["error"] == "timeout"
            assert reply["outcome"] == "unknown" and reply["request_id"]
            assert reply["worker_id"] == "w10"
            expected = 1.25
        else:
            assert reply["ok"] is True
            if mode == "mismatch-worker":
                assert reply["worker_id"] != "w10"
            else:
                assert reply["preset_value"] != 2.0
            expected = 2.0
        assert conn.root.get_feedback_worker("w10")["worker"]["preset_value"] == expected
