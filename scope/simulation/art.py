"""Headless ART process: acquisition -> MeasurementProcessor -> FeedbackManager.

Network handlers only submit acknowledged EventBus commands. They never write DDS.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
import json
import threading
import time

import numpy as np
import rpyc
from rpyc.utils.server import ThreadedServer

from scope.io.ad9910_sender import Ad9910Sender
from scope.io.feedback_worker import Ad9910Target
from scope.io.power_control import PowerFeedbackManager, PowerIntent
from scope.io.rpyc_pool import PoolConfig
from scope.model import RawFrame
from scope.runtime import EventBus, DropStrategy, MeasurementProcessor
from scope.runtime.measurement_spec import MeasurementSpec
from scope.runtime.config_worker import ConfigWorker
from scope.runtime.config_change import ConfigChange
from scope.hardware.device import DeviceConfig


@dataclass
class PowerCommand:
    payload: dict
    response: Future = field(default_factory=Future)
    expires_at: float = field(default_factory=lambda: time.monotonic() + 2)


def connect(port):
    return rpyc.connect("127.0.0.1", port, config={"sync_request_timeout": 2,
                                                "allow_pickle": False})


class VirtualDdsSender(Ad9910Sender):
    async def _gate_call(self, method, value):
        conn = await self._pool.acquire()
        try:
            await self._call_remote(conn, method, value)
            return True
        finally:
            await self._pool.release(conn)

    async def set_gate(self, opened):
        return await self._gate_call("set_gate", opened)

    async def run_pulse(self, pulse_us):
        return await self._gate_call("run_pulse", pulse_us)


async def run(ready, stop, dds_port):
    bus = EventBus()
    for topic in ("frame.raw", "frame.fitted", "feedback.status", "power.status"):
        bus.register_topic(topic, maxsize=2)
    bus.register_topic("power.command", maxsize=16, on_drop=DropStrategy.DROP_NEWEST)
    bus.register_topic("config.change", maxsize=8, on_drop=DropStrategy.DROP_NEWEST)
    commands = bus.subscribe("power.command")
    processor = MeasurementProcessor(bus, [MeasurementSpec("power_mw", feature="Mean")])
    target = Ad9910Target("127.0.0.1", dds_port, 0x443, 0)
    sender = VirtualDdsSender(target.ip, target.port, target.device_id, target.profile,
                          pool_config=PoolConfig(connect_timeout=0.5, acquire_timeout=1,
                              rpyc_config={"sync_request_timeout": 1, "allow_pickle": False}))
    manager = PowerFeedbackManager(bus, target, sender)
    latest = {"sequence": 0, "dds": {}}
    acquisition_stop = threading.Event()

    def acquire():
        try:
            with connect(dds_port) as conn:
                while not acquisition_stop.is_set():
                    started = time.monotonic()
                    data = json.loads(conn.root.sample_json())
                    volts = data.pop("volts")
                    latest["dds"] = data
                    latest["sequence"] += 1
                    # Only packaging here; actual Mean measurement runs in processor.
                    bus.publish("frame.raw", RawFrame(latest["sequence"],
                        np.array([volts], dtype=np.float32), 640.0))
                    acquisition_stop.wait(max(0, 0.05-(time.monotonic()-started)))
        except Exception as exc:
            latest["acquisition_error"] = str(exc)

    def configure_plant(params, config):
        reply = params["response"]
        if not reply.set_running_or_notify_cancel():
            return
        try:
            with connect(dds_port) as conn:
                conn.root.set_transmission(params["transmission"])
            reply.set_result(True)
        except Exception as exc:
            reply.set_exception(exc)

    config_worker = ConfigWorker(bus, configure_plant)

    async def consume():
        change_id = 0
        while not stop.is_set():
            command = commands.get_nowait()
            if command is None:
                await manager.watchdog()
                await asyncio.sleep(0.02)
                continue
            if command.expires_at < time.monotonic():
                command.response.cancel()
                continue
            if not command.response.set_running_or_notify_cancel():
                continue
            try:
                payload = dict(command.payload)
                action = payload.pop("action")
                if action == "set":
                    result = await manager.accept(PowerIntent(**payload), latest["sequence"] + 1)
                elif action in ("hold", "off"):
                    result = await manager.hold(off=action == "off", generation=payload.get("generation"))
                elif action == "begin_scan":
                    result = await manager.begin_scan(payload["generation"], payload["policy"])
                elif action == "end_scan":
                    result = await manager.end_scan(payload["generation"])
                elif action == "pulse":
                    result = await manager.execute_pulse(payload["generation"], payload["pulse_us"])
                elif action == "disturb":
                    from .plant import finite
                    value = finite(payload["transmission"], "transmission", 0.05, 1)
                    reply = Future()
                    change_id += 1
                    bus.publish("config.change", ConfigChange(DeviceConfig(),
                        {"transmission": value, "response": reply}, change_id))
                    try:
                        await asyncio.wait_for(asyncio.wrap_future(reply), 2)
                    except BaseException:
                        reply.cancel()
                        raise
                    result = manager.cached_status()
                else:
                    raise ValueError(f"unknown action: {action}")
                command.response.set_result(result)
            except Exception as exc:
                command.response.set_exception(exc)

    class Service(rpyc.Service):
        def exposed_status_json(self):
            result = manager.cached_status()
            result["dds"] = dict(latest["dds"])
            result["acquisition_error"] = latest.get("acquisition_error", "")
            return json.dumps(result, allow_nan=False)

        def exposed_command_json(self, encoded):
            if len(encoded) > 8192:
                raise ValueError("command too large")
            payload = json.loads(encoded)
            if not isinstance(payload, dict):
                raise ValueError("command must be an object")
            command = PowerCommand(payload)
            bus.publish("power.command", command)
            try:
                result = command.response.result(timeout=5)
            except FutureTimeout:
                command.response.cancel()  # Queued commands must not apply much later.
                raise TimeoutError("ART command not acknowledged; inspect status before retry")
            return json.dumps(result, allow_nan=False)

    server = ThreadedServer(Service, hostname="127.0.0.1", port=0,
                            protocol_config={"allow_pickle": False})
    server_thread = threading.Thread(target=server.start, daemon=True)
    acquisition = threading.Thread(target=acquire, name="virtual-art-acquisition", daemon=True)
    await manager.initialize()
    processor.start()
    acquisition.start()
    tasks = [asyncio.create_task(consume()), asyncio.create_task(config_worker.run())]
    server_thread.start()
    ready.send(server.port)
    ready.close()
    try:
        while not stop.is_set():
            await asyncio.sleep(0.05)
    finally:
        acquisition_stop.set()
        server.close()
        config_worker.stop()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await manager.stop()
        processor.stop()
        acquisition.join(timeout=3)
        server_thread.join(timeout=2)


def serve(ready, stop, dds_port):
    asyncio.run(run(ready, stop, dds_port))
