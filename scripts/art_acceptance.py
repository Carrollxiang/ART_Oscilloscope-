"""ART 采集验收。默认只检查导出的设备配置，显式 --hardware 才启动驱动。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import platform
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

from scope.hardware import DeviceConfig, DeviceManager
from scope.hardware.device_settings import DeviceSettings
from scope.hardware.stream_watchdog import silence_timeout
from scope.runtime import (
    MeasurementConfigWorker, MeasurementProcessor, MeasurementSpec, create_runtime_bus,
)
from scope.runtime.config_worker import ConfigWorker


class AcceptanceError(Exception):
    """自动检查未通过。"""


def require(condition, message):
    if not condition:
        raise AcceptanceError(message)


def load_plan(path: Path) -> list[DeviceSettings]:
    """只取用户指定文件的 device 段。两个模式都通过预检后才能打开第一台设备。"""
    with path.open(encoding="utf-8-sig") as file:
        return build_plan(json.load(file)["device"])


def build_plan(device: dict) -> list[DeviceSettings]:
    params, cfg = device["params"], device["config"]
    for field in ("sample_rate", "record_length", "acquisition_mode", "channels_enabled",
                  "channel_min_vals", "channel_max_vals"):
        if field not in cfg:
            raise ValueError(f"设备配置缺少 {field}")
    first = DeviceSettings.validated(params, DeviceConfig(**cfg))
    other_mode = "finite" if first.config.acquisition_mode == "continuous" else "continuous"
    second = DeviceSettings.validated(params, replace(first.config, acquisition_mode=other_mode))
    # 不把反馈、账户、通道显示或整份原文件带入验收报告。
    json.dumps(asdict(first), allow_nan=False)
    return [first, second, first]


def describe(plan, frames, timeout):
    return {
        "device": asdict(plan[0]),
        "modes": [item.config.acquisition_mode for item in plan],
        "silence_timeout_s": [silence_timeout(item.summary("art")) for item in plan],
        "frames_per_mode": frames,
        "step_timeout_s": timeout,
        "feedback_enabled": False,
        "rpyc_enabled": False,
        "manual_acceptance": "pending",
    }


def code_identity():
    """工作树可能尚未提交，额外记录实际执行的源码指纹。"""
    root = Path(__file__).resolve().parents[1]
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True,
            text=True, timeout=3, check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        commit = None
    digest = hashlib.sha256()
    sources = [Path(__file__).resolve()]
    for package in ("scope", "artdaq"):
        sources.extend(sorted((root / package).rglob("*.py")))
    for path in sources:
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return {"commit": commit, "source_sha256": digest.hexdigest(),
            "python": platform.python_version(), "system": platform.system()}


class Journal:
    """只在验收主线程落盘。每条记录独立可读，中断时已完成的步骤仍可查。"""

    def __init__(self, file):
        self.file = file
        self.run_id = uuid.uuid4().hex
        self.started = time.perf_counter()

    def write(self, event, **data):
        record = {
            "event": event, "run_id": self.run_id,
            "utc": datetime.now(timezone.utc).isoformat(),
            "elapsed_s": round(time.perf_counter() - self.started, 6), **data,
        }
        self.file.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
        self.file.flush()


class FrameEvidence:
    """只缓存帧头。原始帧与计算结果按代次、帧号、采集时间精确配对。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._recent = OrderedDict()
        self._first = {}

    def observe(self, frame):
        key = (frame.device_generation, frame.sequence_num, frame.timestamp)
        header = {
            "generation": frame.device_generation, "sequence": frame.sequence_num,
            "source": frame.source, "acquired_at": frame.timestamp,
            "shape": frame.data.shape, "sample_rate": frame.sample_rate,
        }
        with self._lock:
            self._first.setdefault(frame.device_generation, header)
            self._recent[key] = header
            if len(self._recent) > 128:
                self._recent.popitem(last=False)

    def first(self, generation):
        with self._lock:
            return self._first.get(generation)

    def match(self, snapshot):
        with self._lock:
            key = (snapshot.device_generation, snapshot.sequence_num, snapshot.acquired_at)
            return self._recent.get(key), self._first.get(snapshot.device_generation)


def measurement_specs(settings):
    # MeasurementSpec.channel 是帧内行号，报告 tag 按物理 AI 编号命名。
    return [
        MeasurementSpec(f"ai{channel}.{feature.lower()}", channel=row, feature=feature)
        for row, channel in enumerate(settings.config.channels_enabled)
        for feature in ("Mean", "Vpp")
    ]


def check_header(header, cfg, generation):
    require(header["source"] == "art" and header["generation"] == generation, "帧来源或代次错误")
    require(tuple(header["shape"]) == (len(cfg.channels_enabled), cfg.record_length),
            "原始帧通道数或点数不符")
    require(header["sample_rate"] == cfg.sample_rate, "帧的采样率与运行配置不符")
    require(type(header["sequence"]) is int and header["sequence"] > 0, "帧序号无效")
    require(math.isfinite(header["acquired_at"]), "采集时间无效")


def check_measurements(values, specs, reasons):
    invalid = [spec.tag for spec in specs if type(values.get(spec.tag)) not in (int, float)
               or not math.isfinite(values[spec.tag])]
    require(not reasons and not invalid, f"通道测量无效 {reasons or invalid}")


class AcquisitionCheck:
    """复用生产设备和测量链路。此进程不创建 GUI、反馈任务或网络服务。"""

    def __init__(self, plan, frames, timeout, journal):
        self.plan, self.frames, self.timeout = plan, frames, timeout
        self.journal = journal
        bus = create_runtime_bus()
        self.manager = DeviceManager(bus, initial_settings=plan[0])
        self.devices = ConfigWorker(bus, self.manager)
        self.processor = MeasurementProcessor(bus)
        self.measurements = MeasurementConfigWorker(bus, self.processor)
        self.history = deque()
        self.evidence = FrameEvidence()
        bus.subscribe("device.status", on_publish=lambda s: self.history.append((time.perf_counter(), s)))
        bus.subscribe("frame.raw", on_publish=self.evidence.observe)
        self.fitted = bus.subscribe("frame.fitted")
        self.fault = None
        self.revision = None
        self.step = "准备"
        self.specs = measurement_specs(plan[0])
        self.services = []

    def drain_states(self):
        while self.history:
            when, status = self.history.popleft()
            self.journal.write("device.status", observed_s=when - self.journal.started, **asdict(status))
            if status.state in ("error", "fatal", "recovering", "stalled", "simulating"):
                self.fault = self.fault or status

    def check_services(self):
        for task in self.services:
            if task.done():
                reason = "被取消" if task.cancelled() else (task.exception() or "提前退出")
                raise AcceptanceError(f"{task.get_name()} 已停止，{reason}")

    async def wait(self, predicate, step, *, wait_receipt=False):
        self.step = step
        deadline = time.monotonic() + self.timeout
        while True:
            self.drain_states()
            self.check_services()
            if self.fault and not wait_receipt:
                raise AcceptanceError(f"{step} 期间设备进入 {self.fault.state}，{self.fault.message}")
            if predicate():
                return
            if time.monotonic() >= deadline:
                raise AcceptanceError(f"{step} 超时")
            await asyncio.sleep(0.005)

    async def command(self, settings, expected, *, action="apply"):
        command = self.devices.control.submit(settings.params, settings.config, action=action)
        info = {"change_id": command.change_id, "request_id": command.request_id, "action": action}
        self.journal.write("config.change", **info, requested=asdict(settings.summary("art")))
        await self.wait(command.completion.done, f"设备命令 #{command.change_id}", wait_receipt=True)
        receipt = command.completion.result()
        self.journal.write("config.result", **asdict(receipt))
        require(all(getattr(receipt, k) == v for k, v in info.items()), "设备回执与请求不匹配")
        require(receipt.outcome == expected, f"设备命令期望 {expected}，实际 {receipt.outcome}")
        require(receipt.status is self.manager.status, "回执返回时设备状态已经改变")
        return receipt.status

    async def collect(self, settings, status, count, *, since=0.0):
        cfg = settings.config
        observed = 0
        last_seq = -1
        mode = cfg.acquisition_mode

        def consume():
            nonlocal observed, last_seq
            require(self.manager.status is status, "采集期间设备状态改变")
            for snap in self.fitted.dequeue_all():
                if snap.device_generation != status.generation or snap.acquired_at < since:
                    continue
                require(snap.source == "art" and snap.measurement_revision == self.revision,
                        "测量结果来源或规格版本错误")
                header, first = self.evidence.match(snap)
                if header is None:
                    continue  # 帧头已淘汰，不计入成功数
                check_header(header, cfg, status.generation)
                require(snap.sequence_num > last_seq, "同一代次内帧号没有递增")
                require(status.accepts_timestamp(snap.acquired_at, time.perf_counter()), "测量帧已过期")
                values = snap.event_measurements
                check_measurements(values, self.specs, snap.invalid_reasons)
                if not observed:
                    check_header(first, cfg, status.generation)
                    self.journal.write("frame", mode=mode, first_raw=first, matched_raw=header,
                                       measurement_revision=self.revision, values=values,
                                       pipeline_latency_ms=snap.pipeline_latency_ms)
                last_seq = snap.sequence_num
                observed += 1
                if observed == count:
                    return True
            return False

        await self.wait(consume, f"{mode} 等待 {count} 帧有效测量")
        self.journal.write("frames_checked", mode=mode, generation=status.generation,
                           matched=observed, last_sequence=last_seq, progress=self.manager.metrics)

    async def exercise(self):
        measurement = self.measurements.control.submit(
            self.specs, source="art_acceptance",
        )
        await self.wait(measurement.completion.done, "应用测量规格")
        result = measurement.completion.result()
        self.journal.write("measurement.result", change_id=result.change_id, request_id=result.request_id,
                           outcome=result.outcome, revision=result.status.revision if result.ok else None)
        require(result.request_id == measurement.request_id and result.change_id == measurement.change_id,
                "测量回执与请求不匹配")
        require(result.ok, result.message)
        require(set(result.status.tag_versions) == {s.tag for s in self.specs}, "测量规格未全部生效")
        self.revision = result.status.revision
        self.processor.start()
        self.devices.start()
        await self.wait(lambda: self.manager.status.output_allowed, "启动 ART")

        for revision, settings in enumerate(self.plan):
            previous = self.manager.status
            status = await self.command(settings, "applied") if revision else previous
            require(status.output_allowed and status.active == settings.summary("art"),
                    "ART 未健康启动或运行配置不匹配")
            require(status.config_revision == revision, "配置版本错误")
            require(not revision or status.generation > previous.generation, "重配后设备未换代")
            await self.collect(settings, status, self.frames)
            checked = await self.command(settings, "test_passed", action="test")
            require(checked is status, "通讯测试改变了采集会话")

        # 在软件预检中拒绝，绝不向硬件注入读故障或执行强制断连。
        bad = replace(settings, config=replace(settings.config, sample_rate=0))
        rejected = await self.command(bad, "invalid")
        require(rejected is status, "参数预检拒绝中断了运行会话")
        await self.collect(settings, status, 1, since=time.perf_counter())

    async def run(self):
        self.services = [
            asyncio.create_task(self.measurements.run(), name="测量命令服务"),
            asyncio.create_task(self.manager.monitor_stream(), name="采集进度监控"),
        ]
        try:
            await self.exercise()
            self.check_services()
        finally:
            # 先取内存快照，等退出后再写文件。磁盘错误不能阻止设备清理。
            status = self.manager.status
            snapshot = dict(observed_s=time.perf_counter() - self.journal.started, step=self.step,
                            generation=status.generation, device=self.manager.metrics,
                            first_raw=self.evidence.first(status.generation))
            self.devices.stop()
            self.measurements.stop()
            self.processor.stop()
            for task in self.services:
                task.cancel()
            await asyncio.gather(*self.services, return_exceptions=True)
            self.devices.join(timeout=self.timeout)
            self.drain_states()
            self.journal.write("before_stop", **snapshot)
            live = [t.name for t in threading.enumerate()
                    if t.name in {"art-acquire", "art-reconnect", "scope-device", "measurement-processor"}]
            stopped = (self.manager.status.state == "stopped" and not self.devices.is_alive
                       and not self.processor.is_running and not live)
            self.journal.write("cleanup", stopped=stopped, threads=live,
                               state=self.manager.status.state, config=self.devices.metrics,
                               measurement=self.processor.metrics, device=self.manager.metrics)
        require(not self.fault, "验收期间出现设备故障")
        require(stopped, "设备未完成关闭或存在残留线程")


def verify_report(path: Path):
    """离线检查本工具的 JSONL 是否记录了一次完整的自动通过。实物身份与精度另行核对。"""
    with path.open(encoding="utf-8") as file:
        records = [json.loads(line) for line in file]
    require(records and all(isinstance(r, dict) for r in records), "报告为空或行格式不正确")
    start, end = records[0], records[-1]
    require(start["event"] == "start" and start["mode"] == "hardware" and start["schema"] == 1,
            "缺少支持的实机报告头")
    require(end["event"] == "result" and end["outcome"] == "automated_pass"
            and end["manual_acceptance"] == "pending", "缺少自动通过的终态，需复核原始记录")
    run_id = start["run_id"]
    require(run_id and all(r["run_id"] == run_id for r in records), "混入不同批次的记录")
    require(start["feedback_enabled"] is False and start["rpyc_enabled"] is False
            and isinstance(start["source_sha256"], str)
            and len(bytes.fromhex(start["source_sha256"])) == 32, "运行环境记录不完整")
    plan = build_plan(start["device"])
    modes = [s.config.acquisition_mode for s in plan]
    count = start["frames_per_mode"]
    require(start["modes"] == modes and type(count) is int and count >= 2, "模式或帧数计划不正确")

    groups = defaultdict(list)
    elapsed = 0.0
    for record in records:
        groups[record["event"]].append(record)
        require(datetime.fromisoformat(record["utc"]).tzinfo is not None, "缺少带时区的时间")
        require(elapsed <= record["elapsed_s"] < math.inf, "报告时间无效或倒序")
        elapsed = record["elapsed_s"]

    frames = ["frame", "frames_checked"]
    pair = ["config.change", "config.result"]
    order = ["start", "measurement.result"] + (frames + pair + pair) * 3 + frames
    order += ["before_stop", "cleanup", "result"]
    require([r["event"] for r in records if r["event"] != "device.status"] == order,
            "命令、帧或清理记录缺失、重复或乱序")
    healthy = check_sessions(groups["device.status"], plan)
    check_receipts(groups, healthy)
    samples = check_samples(groups, healthy, plan, count)
    before, cleanup = groups["before_stop"][0], groups["cleanup"][0]
    require(before["generation"] == healthy[-1]["generation"]
            and before["device"]["state"] == "healthy" and before["device"]["stalls"] == 0,
            "停止前的采集状态异常")
    require(cleanup["stopped"] is True and cleanup["state"] == "stopped" and cleanup["threads"] == []
            and cleanup["device"]["state"] == "stopped" and cleanup["device"]["stalls"] == 0,
            "缺少退出确认")
    require(cleanup["config"]["outcomes"] == {"test_passed": 3, "applied": 2, "invalid": 1}
            and cleanup["measurement"]["measurement_revision"] == groups["measurement.result"][0]["revision"],
            "清理阶段统计与运行记录不一致")
    return {"run_id": run_id, "device": plan[0].params["device_name"], "modes": modes,
            "matched": sum(r["matched"] for r in groups["frames_checked"]), "samples": samples,
            "source_sha256": start["source_sha256"], "manual_acceptance": "pending"}


def check_sessions(states, plan):
    # 设备状态由另一线程发布，按其自身顺序核对，不依赖主线程写入时机。
    expected = ["starting", "healthy"] + ["reconfiguring", "starting", "healthy"] * 2
    require([s["state"] for s in states] == [*expected, "stopping", "stopped"]
            and all(s["source"] == "art" and s["generation"] == i
                    for i, s in enumerate(states, 1)), "设备状态或代次异常")
    healthy = [s for s in states if s["state"] == "healthy"]
    for i, status in enumerate(healthy):
        require(status["config_revision"] == i and status["active"] == asdict(plan[i].summary("art")),
                "实际配置与计划不符")

    return healthy


def check_receipts(groups, healthy):
    seen = set()
    steps = [(0, "test_passed"), (1, "applied"), (1, "test_passed"),
             (2, "applied"), (2, "test_passed"), (2, "invalid")]
    pairs = zip(groups["config.change"], groups["config.result"], steps, strict=True)
    for i, (request, result, (revision, outcome)) in enumerate(pairs):
        action = "test" if outcome == "test_passed" else "apply"
        session = healthy[revision]
        requested = dict(session["active"])
        if outcome == "invalid":
            requested["sample_rate"] = 0
        require(request["request_id"] and request["request_id"] not in seen
                and request["request_id"] == result["request_id"]
                and request["change_id"] == result["change_id"] == i + 1
                and request["action"] == result["action"] == action
                and request["requested"] == requested and result["outcome"] == outcome
                and all(session[k] == result["status"][k] for k in ("generation", "config_revision",
                                                                  "active", "source", "state")),
                f"设备命令 #{i + 1} 或回执不匹配")
        seen.add(request["request_id"])


def check_samples(groups, healthy, plan, count):
    measurement = groups["measurement.result"][0]
    require(measurement["outcome"] == "applied" and measurement["revision"] > 0, "测量未生效")
    samples = []
    for i, (frame, checked) in enumerate(zip(groups["frame"], groups["frames_checked"], strict=True)):
        index = min(i, 2)
        generation = healthy[index]["generation"]
        require(frame["mode"] == checked["mode"] == plan[index].config.acquisition_mode
                and frame["measurement_revision"] == measurement["revision"]
                and checked["generation"] == generation and checked["matched"] == (count if i < 3 else 1)
                and checked["last_sequence"] >= frame["matched_raw"]["sequence"] + checked["matched"] - 1,
                "帧统计或版本不一致")
        for key in ("first_raw", "matched_raw"):
            check_header(frame[key], plan[index].config, generation)
        check_measurements(frame["values"], measurement_specs(plan[index]), {})
        first, matched = frame["first_raw"], frame["matched_raw"]
        require(first["sequence"] <= matched["sequence"] and first["acquired_at"] <= matched["acquired_at"],
                "样本早于会话首帧")
        if i == 3:
            require(first == groups["frame"][2]["first_raw"]
                    and matched["sequence"] > groups["frames_checked"][2]["last_sequence"],
                    "拒绝配置后的证据未使用同一会话的新帧")
        samples.append({"mode": frame["mode"], "config_revision": index, "generation": generation,
                        "after_rejection": i == 3, "sequence": matched["sequence"],
                        "values": frame["values"]})
    return samples


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--verify", type=Path, help="离线复核一份已生成的 JSONL 报告")
    source.add_argument("--config", type=Path, help="界面导出的 JSON 文件，仅使用 device 段")
    parser.add_argument("--hardware", action="store_true", help="实际启动指定 ART 并切换采集模式")
    parser.add_argument("--output", type=Path, help="新建 JSONL 证据文件，不覆盖已有文件")
    parser.add_argument("--frames", type=int, help="每段采集核对的帧数，默认 3，不能小于 2")
    parser.add_argument("--timeout", type=float, help="单步骤等待上限，默认 30 秒")
    args = parser.parse_args(argv)
    if args.verify:
        if args.hardware or args.output or args.frames is not None or args.timeout is not None:
            parser.error("复核只读取现有报告，不能同时指定采集参数")
        try:
            summary = verify_report(args.verify)
        except (OSError, KeyError, TypeError, ValueError, OverflowError, AttributeError,
                IndexError, AcceptanceError) as exc:
            print(f"报告复核失败。{exc}", file=sys.stderr)
            return 1
        print(json.dumps({"mode": "verified", **summary}, ensure_ascii=False, indent=2))
        return 0
    if args.frames is None:
        args.frames = 3
    if args.timeout is None:
        args.timeout = 30.0
    if args.frames < 2 or not 0 < args.timeout <= threading.TIMEOUT_MAX:
        parser.error("帧数至少为 2，步骤超时须为系统支持的正数")
    if args.output and not args.hardware:
        parser.error("预检只输出计划，--output 仅用于实机模式")
    if args.hardware and not args.output:
        parser.error("实机模式需要 --output 指定新的证据文件")
    try:
        plan = load_plan(args.config)
        description = describe(plan, args.frames, args.timeout)
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        print(f"配置预检失败，未启动设备。{exc}", file=sys.stderr)
        return 2
    if not args.hardware:
        print(json.dumps({"mode": "plan", **description}, ensure_ascii=False, indent=2))
        return 0
    try:
        with args.output.open("x", encoding="utf-8") as file:
            journal = Journal(file)
            journal.write("start", schema=1, mode="hardware", **description, **code_identity())
            try:
                asyncio.run(AcquisitionCheck(plan, args.frames, args.timeout, journal).run())
            except KeyboardInterrupt:
                journal.write("result", outcome="interrupted")
                return 130
            except Exception as exc:
                journal.write("result", outcome="failed", message=str(exc))
                print(f"采集检查失败。{exc}", file=sys.stderr)
                return 1
            journal.write("result", outcome="automated_pass", manual_acceptance="pending")
    except OSError as exc:
        print(f"无法创建或保存证据。{exc}", file=sys.stderr)
        return 2
    print(f"采集自动检查通过，待人工复核。证据保存在 {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
