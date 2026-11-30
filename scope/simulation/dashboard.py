"""Loopback-only dashboard; HTTP handlers talk to the master, not to DDS."""
from __future__ import annotations

from collections import deque
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlparse

from .lab import ArtClient
from .sequence import Sequencer, demo_plan
from .rydberg import rabi_demo, make_rabi_plan


class Dashboard:
    def __init__(self, lab, port=0):
        self.lab = lab
        self.sequencer = Sequencer(lab.art_port)
        self.lock = threading.Lock()
        self.samples = deque(maxlen=6000)
        self.latest = {}
        self.stop = threading.Event()
        self.token = secrets.token_urlsafe(24)
        self.server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.started = time.monotonic()
        self.monitor = threading.Thread(target=self._monitor, daemon=True)

    def _monitor(self):
        try:
            with ArtClient(self.lab.art_port) as client:
                while not self.stop.is_set():
                    state = client.status()
                    dds = state.get("dds", {})
                    sample = [round(time.monotonic()-self.started, 3),
                              state["target_mw"], state["setpoint_mw"], state["measured_mw"],
                              dds.get("frequency_hz", 0)/1e6, dds.get("amplitude", 0)]
                    with self.lock:
                        self.latest = state
                        self.samples.append(sample)
                    self.stop.wait(0.1)
        except Exception as exc:
            with self.lock:
                self.latest = dict(self.latest, state="fault", reason=f"ART 连接中断：{exc}")

    def _handler(self):
        app = self
        static = Path(__file__).parent / "static"

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, status, data, mime="application/json; charset=utf-8", extra=None):
                if not isinstance(data, bytes):
                    data = data.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/api/state":
                    with app.lock:
                        data = dict(art=dict(app.latest), samples=list(app.samples)[-600:])
                    data["sequence"] = app.sequencer.snapshot()
                    data["endpoints"] = dict(art=app.lab.art_port, dds=app.lab.dds_port)
                    self.send(200, json.dumps(data, allow_nan=False))
                elif path == "/api/demo":
                    self.send(200, json.dumps(demo_plan()))
                elif path == "/api/rabi-demo":
                    self.send(200, json.dumps(rabi_demo()))
                elif path == "/export.csv":
                    results = app.sequencer.snapshot()["results"]
                    buffer = io.StringIO(newline="")
                    writer = csv.DictWriter(buffer, fieldnames=list(results[0]) if results else
                                            ["step", "frequency_hz", "power_mw", "measured_mw"])
                    writer.writeheader()
                    writer.writerows(results)
                    self.send(200, b"\xef\xbb\xbf"+buffer.getvalue().encode("utf-8"), "text/csv; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="scan_results.csv"'})
                elif path == "/trace.csv":
                    buffer = io.StringIO(newline="")
                    writer = csv.writer(buffer)
                    writer.writerow(["time_s", "target_mw", "setpoint_mw", "measured_mw", "frequency_mhz", "amplitude"])
                    with app.lock:
                        writer.writerows(list(app.samples))
                    self.send(200, buffer.getvalue(), "text/csv; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="live_trace.csv"'})
                elif path in ("/", "/master", "/art", "/dds", "/app.js", "/style.css"):
                    file = {"/": "master.html", "/master": "master.html", "/art": "art.html", "/dds": "dds.html"}.get(path, path[1:])
                    text = (static / file).read_text(encoding="utf-8").replace("__LAB_TOKEN__", app.token)
                    mime = "text/html" if file.endswith(".html") else {"app.js": "text/javascript", "style.css": "text/css"}[file]
                    self.send(200, text, mime+"; charset=utf-8")
                else:
                    self.send(404, '{"error":"not found"}')

            def do_POST(self):
                origin = self.headers.get("Origin")
                if self.headers.get("X-Lab-Token") != app.token or (origin and origin != app.url):
                    self.send(403, '{"error":"invalid origin or token"}')
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if not 0 < size <= 65536:
                        raise ValueError("invalid request size")
                    payload = json.loads(self.rfile.read(size))
                    if self.path == "/api/start":
                        app.sequencer.start(payload["plan"])
                    elif self.path == "/api/start-rabi":
                        app.sequencer.start_rabi(payload["job"])
                    elif self.path == "/api/rabi-plan":
                        self.send(200, json.dumps(make_rabi_plan(payload)))
                        return
                    elif self.path == "/api/cancel":
                        app.sequencer.cancel()
                    elif self.path == "/api/command":
                        app.sequencer.manual(**payload)
                    elif self.path == "/api/disturb":
                        # Environment changes are independent of master control ownership.
                        with ArtClient(app.lab.art_port) as client:
                            client.command("disturb", transmission=payload["transmission"])
                    elif self.path == "/api/shutdown":
                        threading.Thread(target=app.server.shutdown, daemon=True).start()
                    else:
                        raise ValueError("unknown endpoint")
                    self.send(200, '{"ok":true}')
                except Exception as exc:
                    self.send(400, json.dumps({"error": str(exc)}))

        return Handler

    def run(self):
        self.monitor.start()
        try:
            self.server.serve_forever(poll_interval=0.2)
        finally:
            self.stop.set()
            self.sequencer.close()
            try:
                with ArtClient(self.lab.art_port) as client:
                    client.command("off")
            except Exception:
                pass
            self.monitor.join(timeout=4)
            self.server.server_close()
