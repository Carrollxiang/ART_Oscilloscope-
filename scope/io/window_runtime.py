"""Acknowledged commands for original ART runtime; no UI/network blocking."""

import asyncio
import json
import threading
import time
from concurrent.futures import Future

import rpyc
from rpyc.utils.server import ThreadedServer

from scope.io.power_control import PowerIntent
from scope.runtime.config_change import ConfigChange
from scope.runtime.rabi_preparation import SIMULATION_MEASUREMENT, RabiPreparationAgent
from scope.simulation.art import PowerCommand, VirtualDdsSender
from scope.simulation.plant import finite


class VendorSender(VirtualDdsSender):
    async def _call_remote(self, conn, method, value):
        if method == "set_frequency":
            value /= 1e6
        return await super()._call_remote(conn, method, value)


class WindowRuntime:
    def __init__(self, bus, manager, device, *, processor=None, history_path=None):
        self.bus, self.manager, self.device = bus, manager, device
        self.queue = bus.subscribe("power.command")
        self.processor = processor
        self.agent = RabiPreparationAgent(history_path)
        self.running = True
        self.change_id = 0
        owner = self

        class Service(rpyc.Service):
            def exposed_status_json(self):
                return json.dumps(owner.status(), allow_nan=False)

            def exposed_command_json(self, encoded):
                if len(encoded) > 8192:
                    raise ValueError("command too large")
                cmd = PowerCommand(json.loads(encoded))
                owner.bus.publish("power.command", cmd)
                try:
                    return json.dumps(cmd.response.result(timeout=6), allow_nan=False)
                except Exception:
                    cmd.response.cancel()
                    raise

        self.server = ThreadedServer(
            Service, hostname="127.0.0.1", port=0, protocol_config={"allow_pickle": False}
        )
        self.thread = threading.Thread(target=self.server.start, daemon=True)
        self.port = self.server.port

    def status(self):
        return dict(self.manager.cached_status(), dds=dict(self.device.latest))

    async def change_mode(self, mode):
        reply = Future()
        self.change_id += 1
        self.bus.publish(
            "config.change",
            ConfigChange(
                self.device.config, {"simulation_mode": mode, "response": reply}, self.change_id
            ),
        )
        await asyncio.wait_for(asyncio.wrap_future(reply), 2)

    def _check_setup(self, expected):
        config = self.device.config
        channel = expected["channel"]
        tag = expected["tag"]
        if self.processor is None or tag != self.manager.measurement_key:
            raise ValueError(f"ART 尚未绑定反馈测量项 {tag}")
        specs = [spec for spec in self.processor.get_specs() if spec.tag == tag]
        if len(specs) != 1 or not all(getattr(specs[0], key) == value for key, value in expected.items()):
            raise ValueError(
                f"请将 ART 测量项 {tag} 设为 CH{channel + 1}、"
                f"{expected['start_ms']:g}–{expected['end_ms']:g} ms、电压平均值（V）"
            )
        if (
            channel not in config.channels_enabled
            or config.sample_rate <= 0
            or config.record_length * 1000 < expected["end_ms"] * config.sample_rate
        ):
            raise ValueError("采集配置未覆盖 PD 的通道或时间窗")
        if not any(
            ch == channel and start <= expected["start_ms"] and expected["end_ms"] <= end
            for ch, start, end in self.device.windows
        ):
            raise ValueError("PD 测量窗未落在本次实验的亮光阶段")
        target = self.manager.target
        if (target.ip, target.port, target.device_id, target.profile) != (
            "127.0.0.1", self.device.port, 0x443, 0
        ):
            raise ValueError("ART 反馈和虚拟光路未指向同一个模拟 DDS 设备与 Profile")

    async def _check_active_setup(self):
        preparation = self.manager.preparation
        expected = preparation["measurement"] if preparation else SIMULATION_MEASUREMENT
        try:
            self._check_setup(expected)
        except ValueError as exc:
            await self.manager.fault(str(exc))
            raise RuntimeError(self.manager.reason) from exc

    async def _cycle(self, generation, pulse):
        try:
            capture = await asyncio.wait_for(
                asyncio.wrap_future(self.device.request_cycle(pulse)), 3
            )
            deadline = time.monotonic() + 2
            while self.manager.last_sequence < capture["sequence"]:
                if time.monotonic() > deadline:
                    raise TimeoutError("窗口反馈处理未完成")
                await asyncio.sleep(0.01)
            # Wait for the feedback send that may still be running for this frame.
            async with self.manager._control_lock:
                if generation != self.manager.generation:
                    raise ValueError("窗口反馈许可已失效")
                if self.manager.state == "fault":
                    raise RuntimeError(self.manager.reason)
                if self.manager.last_valid_window_sequence != capture["sequence"]:
                    raise ValueError("本帧没有有效的亮光窗测量")
                return dict(self.status(), capture=capture)
        except Exception as exc:
            if generation != self.manager.generation:
                raise
            await self.manager.fault(f"实验窗口反馈失败：{str(exc) or '采集超时'}")
            raise RuntimeError(self.manager.reason) from exc

    async def run(self):
        await self.manager.initialize()
        self.thread.start()
        while self.running:
            cmd = self.queue.get_nowait()
            if cmd is None:
                await self.manager.watchdog()
                await asyncio.sleep(0.01)
                continue
            if cmd.expires_at < time.monotonic() or not cmd.response.set_running_or_notify_cancel():
                cmd.response.cancel()
                continue
            try:
                p = dict(cmd.payload)
                action = p.pop("action")
                if action == "prepare_rabi":
                    if set(p) != {"target_rabi_mhz"}:
                        raise ValueError("prepare_rabi 只接受 target_rabi_mhz")
                    preparation = await asyncio.to_thread(self.agent.resolve, p["target_rabi_mhz"])
                    self._check_setup(preparation.measurement)
                    await self.change_mode("preparing")
                    result = await self.manager.accept(
                        preparation.intent(), self.device.sequence, preparation=preparation
                    )
                elif action == "set":
                    intent = PowerIntent(**p)
                    intent.validate()
                    self._check_setup(SIMULATION_MEASUREMENT)
                    await self.change_mode("preparing")
                    result = await self.manager.accept(intent, self.device.sequence)
                elif action == "window_mode":
                    gen = p["generation"]
                    if type(gen) is not int or gen != self.manager.generation:
                        raise ValueError("准备目标已被替换")
                    await self._check_active_setup()
                    result = await self.manager.enter_windows(p["generation"])
                    try:
                        await self.change_mode("windows")
                    except Exception as exc:
                        await self.manager.fault(f"切换到窗口采集失败：{exc}")
                        raise RuntimeError(self.manager.reason) from exc
                elif action == "blank_cycle":
                    gen = p["generation"]
                    if (type(gen) is not int or gen != self.manager.generation
                            or self.manager.phase != "preparing"):
                        raise ValueError("需要本组有效的空循环准备许可")
                    await self.manager.watchdog()
                    if self.manager.state == "fault":
                        raise RuntimeError(self.manager.reason)
                    await self._check_active_setup()
                    result = await self._cycle(gen, None)
                elif action == "cycle":
                    gen = p["generation"]
                    if (type(gen) is not int or gen != self.manager.generation
                            or self.manager.state != "window_feedback"):
                        raise ValueError("需要本组有效的窗口反馈许可")
                    pulse = finite(p["pulse_us"], "pulse_us", 0, 20)
                    await self._check_active_setup()
                    result = await self._cycle(gen, pulse)
                elif action in ("hold", "off"):
                    result = await self.manager.hold(
                        off=action == "off", generation=p.get("generation")
                    )
                    await self.change_mode("monitor")
                else:
                    raise ValueError("未知指令")
                cmd.response.set_result(result)
            except Exception as exc:
                cmd.response.set_exception(exc)

    def close(self):
        self.running = False
        self.server.close()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
