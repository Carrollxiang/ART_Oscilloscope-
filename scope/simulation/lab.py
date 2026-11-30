"""Launch isolated virtual DDS and ART processes; master only connects to ART."""
import json
import multiprocessing as mp
from pathlib import Path
import time

import rpyc

from . import art, dds


class ArtClient:
    def __init__(self, port):
        self.conn = rpyc.connect("127.0.0.1", port,
                                 config={"sync_request_timeout": 7, "allow_pickle": False})

    def command(self, action, **kwargs):
        return json.loads(self.conn.root.command_json(json.dumps(dict(action=action, **kwargs), allow_nan=False)))

    def status(self):
        return json.loads(self.conn.root.status_json())

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class Lab:
    def __init__(self):
        self.ctx = mp.get_context("spawn")
        self.children = []
        self.art_port = self.dds_port = None

    def _start(self, name, fn, *args):
        parent, child = self.ctx.Pipe(duplex=False)
        stop = self.ctx.Event()
        process = self.ctx.Process(target=fn, args=(child, stop, *args), name=name)
        process.start()
        child.close()
        self.children.append((process, stop))
        try:
            if not parent.poll(15):
                raise TimeoutError(f"{name} startup timed out")
            return parent.recv()
        finally:
            parent.close()

    def start(self):
        try:
            self.dds_port = self._start("virtual-dds", dds.serve)
            self.art_port = self._start("virtual-art", art.serve, self.dds_port)
            deadline = time.monotonic() + 5
            with ArtClient(self.art_port) as client:
                while time.monotonic() < deadline:
                    if client.status()["measured_mw"] is not None:
                        return self
                    time.sleep(0.05)
            raise TimeoutError("ART acquisition did not become ready")
        except BaseException:
            self.close()
            raise

    def close(self):
        for process, stop in reversed(self.children):
            stop.set()
            process.join(timeout=5)
            if process.is_alive():
                process.terminate()
                process.join(timeout=3)
            process.close()
        self.children.clear()

    def __enter__(self):
        return self.start()

    def __exit__(self, *args):
        self.close()
