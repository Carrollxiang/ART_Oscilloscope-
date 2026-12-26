"""AtomPilot-only RPyC test double. No scope runtime, hardware or persistence."""

from __future__ import annotations

import argparse
import math
import threading
import uuid

import rpyc
from rpyc.utils.server import ThreadedServer


MODES = ("normal", "read-offline", "write-timeout", "mismatch-worker", "mismatch-value")


def make_server(port: int = 18864, mode: str = "normal") -> ThreadedServer:
    """Create one loopback server; all its connections share in-memory setpoints."""
    if mode not in MODES:
        raise ValueError(f"unknown mode: {mode}")
    workers = {
        "w10": {"worker_id": "w10", "measurement_key": "power_420", "preset_value": 1.25},
        "w11": {"worker_id": "w11", "measurement_key": "power_1013", "preset_value": 1.28},
    }
    lock = threading.Lock()

    class PowerMonitorService(rpyc.Service):
        def exposed_get_feedback_worker(self, worker_id):
            if type(worker_id) is not str or not worker_id:
                return {"ok": False, "error": "invalid_value"}
            with lock:
                if worker_id not in workers:
                    return {"ok": False, "error": "worker_not_found"}
                if mode == "read-offline":
                    return {"ok": False, "error": "device_offline"}
                return {"ok": True, "worker": dict(workers[worker_id])}

        def exposed_set_feedback_setpoint(self, worker_id, value):
            if type(worker_id) is not str or not worker_id or type(value) not in (int, float):
                return {"ok": False, "error": "invalid_value"}
            try:
                value = float(value)
            except (OverflowError, ValueError):
                return {"ok": False, "error": "invalid_value"}
            if not math.isfinite(value) or not 0.0 <= value <= 5.0:
                return {"ok": False, "error": "invalid_value"}
            with lock:
                if worker_id not in workers:
                    return {"ok": False, "error": "worker_not_found"}
                request_id = uuid.uuid4().hex
                if mode == "write-timeout":
                    # Fixed rejection scenario: do not update, delay or retry.
                    return {"ok": False, "error": "timeout", "outcome": "unknown",
                            "request_id": request_id, "worker_id": worker_id}
                previous = workers[worker_id]["preset_value"]
                workers[worker_id]["preset_value"] = value
                return {
                    "ok": True, "request_id": request_id,
                    "worker_id": "wrong-worker" if mode == "mismatch-worker" else worker_id,
                    "previous_value": previous,
                    "preset_value": (0.0 if value != 0.0 else 1.0) if mode == "mismatch-value" else value,
                    "max_error_ratio": 0.002, "status": "paused", "changed": previous != value,
                }

    return ThreadedServer(
        PowerMonitorService, hostname="127.0.0.1", port=port, auto_register=False,
        protocol_config={
            "include_local_traceback": False, "allow_public_attrs": False,
            "allow_all_attrs": False, "allow_pickle": False,
            "allow_setattr": False, "allow_delattr": False,
            "import_custom_exceptions": False,
        },
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18864, help="loopback port; 0 selects a free port")
    parser.add_argument("--mode", choices=MODES, default="normal")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    server = make_server(args.port, args.mode)
    try:
        server._listen()
        print(f"PowerMonitor simulator 127.0.0.1:{server.port} mode={args.mode}", flush=True)
        server.start()
    finally:
        server.close()


if __name__ == "__main__":
    main()
