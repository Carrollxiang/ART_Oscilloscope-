"""长跑内存/队列诊断脚本（mock 模式，无 Qt 的服务化版本）。

通过真实 ``ScopeApplication(mock=True)`` 与共享 ``ConfigControl`` 显式启动模拟采集，
周期采样并输出一行 CSV / 控制台摘要：

  - 进程私有内存/工作集（ctypes psapi，无需 psutil）
  - EventBus 各 topic 队列统计（qsize/drops/puts）
  - ``runtime.metrics`` 发布次数与状态快照中的最新模拟帧号/帧龄

不安装 Qt、不 monkey-patch 生产类、不连接真实 ART 或反馈目标。诊断配置与硬件
journal 写入本次运行专用的临时输出目录，不触碰 ``~/.digital_scope`` 或现场 logs。

用法:
  .venv\\Scripts\\python.exe -X utf8 scripts/mem_profiler.py --minutes 30 --tag baseline
输出:
  <TEMP>/mem_profiler_out/<tag>.csv 与 <tag>.tracemalloc.txt
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import os
import sys
import tempfile
import time
from ctypes import wintypes

# 确保可从仓库根目录 import scope
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ── Windows 进程内存采样 (psapi, 无需 psutil) ─────────────────────

class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


_psapi = ctypes.WinDLL("psapi", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_GetProcessMemoryInfo = _psapi.GetProcessMemoryInfo
_GetProcessMemoryInfo.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX),
    wintypes.DWORD,
]
_GetProcessMemoryInfo.restype = wintypes.BOOL
_GetCurrentProcess = _kernel32.GetCurrentProcess
_GetCurrentProcess.restype = wintypes.HANDLE


def process_memory_mb() -> tuple[float, float]:
    """返回 (private_mb, working_set_mb)。失败时返回 (0, 0)。"""
    counters = PROCESS_MEMORY_COUNTERS_EX()
    counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS_EX)
    ok = _GetProcessMemoryInfo(
        _GetCurrentProcess(), ctypes.byref(counters), counters.cb
    )
    if not ok:
        return 0.0, 0.0
    return counters.PrivateUsage / 1048576.0, counters.WorkingSetSize / 1048576.0


# ── 指标收集 ─────────────────────────────────────────────────────

def collect_row(app, metrics_publishes: int, elapsed_min: float) -> dict:
    private_mb, working_mb = process_memory_mb()

    eb = app.event_bus.metrics()
    topics = {}
    for topic, queues in eb.items():
        qs = sum(q.qsize for q in queues)
        drops = sum(q.total_drops for q in queues)
        puts = sum(q.total_puts for q in queues)
        topics[f"{topic}#q"] = qs
        topics[f"{topic}#drops"] = drops
        topics[f"{topic}#puts"] = puts

    state = app.authoritative_state()
    latest = state.get("latest_fitted")
    row = {
        "t_min": round(elapsed_min, 2),
        "private_mb": round(private_mb, 1),
        "working_mb": round(working_mb, 1),
        "running": int(bool(state.get("running"))),
        "metrics_publishes": metrics_publishes,
        "latest_sequence": getattr(latest, "sequence_num", "") if latest else "",
        "latest_age_s": (
            round(max(0.0, time.perf_counter() - latest.acquired_at), 3) if latest else ""
        ),
    }
    row.update(topics)
    return row


# ── 主流程 ───────────────────────────────────────────────────────

def main(argv=None):
    parser = argparse.ArgumentParser(description="长跑内存/队列诊断（mock 模式，无 Qt）")
    parser.add_argument("--minutes", type=float, default=30.0, help="运行分钟数 (0=无限)")
    parser.add_argument("--interval", type=float, default=30.0, help="采样间隔秒")
    parser.add_argument("--tag", default="run", help="输出文件名标签")
    parser.add_argument("--tracemalloc", action="store_true", help="记录 tracemalloc 快照")
    args = parser.parse_args(argv)

    out_dir = os.path.join(tempfile.gettempdir(), "mem_profiler_out")
    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, f"{args.tag}.csv")
    trac_path = os.path.join(out_dir, f"{args.tag}.tracemalloc.txt")
    diagnostic_path = os.path.join(out_dir, f"{args.tag}-hardware.jsonl")

    import tracemalloc as tm
    if args.tracemalloc:
        tm.start(25)

    from scope.application import ScopeApplication
    from scope.hardware import DeviceConfig
    from scope.hardware.device_settings import default_art_params

    app = ScopeApplication(mock=True, rpyc_enabled=False, diagnostic_path=diagnostic_path)
    publishes = {"count": 0}

    def on_metrics(_snapshot):
        publishes["count"] += 1

    app.event_bus.subscribe("runtime.metrics", on_publish=on_metrics)

    csv_file = None
    writer = None
    snapshots = []
    t0 = time.monotonic()
    rows: list[dict] = []

    def sample():
        nonlocal writer
        elapsed_min = (time.monotonic() - t0) / 60.0
        row = collect_row(app, publishes["count"], elapsed_min)
        rows.append(row)
        if writer is None:
            writer = csv.DictWriter(csv_file, fieldnames=list(row.keys()))
            writer.writeheader()
        writer.writerow(row)
        csv_file.flush()
        print(
            f"[{elapsed_min:7.1f}min] private={row['private_mb']:8.1f}MB "
            f"working={row['working_mb']:8.1f}MB metrics={row['metrics_publishes']} "
            f"latest_seq={row['latest_sequence']} latest_age_s={row['latest_age_s']}",
            flush=True,
        )
        if args.tracemalloc:
            snap = tm.take_snapshot()
            snapshots.append(snap)
            top = snap.statistics("lineno")[:15]
            with open(trac_path, "a", encoding="utf-8") as ft:
                ft.write(f"\n=== t={elapsed_min:.1f}min ===\n")
                for stat in top:
                    ft.write(
                        f"{stat.size / 1048576.0:8.2f}MB  x{stat.count:<8d} "
                        f"{stat.traceback.format()[-1]}\n"
                    )

    try:
        app.start()
        change = app.config_control.submit(default_art_params(), DeviceConfig(), action="apply")
        result = change.completion.result(timeout=15)
        if not result.ok:
            raise RuntimeError(f"模拟采集未启动: {result.outcome} {result.message}")
        csv_file = open(csv_path, "w", newline="", encoding="utf-8")
        print(f"CSV -> {csv_path}", flush=True)
        if args.tracemalloc:
            print(f"tracemalloc -> {trac_path}", flush=True)
        sample()
        deadline = None if args.minutes <= 0 else time.monotonic() + args.minutes * 60.0
        next_sample = time.monotonic() + args.interval
        while deadline is None or time.monotonic() < deadline:
            wake = next_sample if deadline is None else min(next_sample, deadline)
            delay = wake - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            if deadline is not None and time.monotonic() >= deadline:
                break
            sample()
            next_sample = max(next_sample + args.interval, time.monotonic())
    except KeyboardInterrupt:
        print("\n收到 Ctrl+C，终止并打印汇总", flush=True)
    finally:
        if csv_file is not None and rows:
            sample()
        app.stop()
        if csv_file is not None:
            csv_file.close()

    if len(rows) >= 2:
        first, last = rows[0], rows[-1]
        delta_mb = float(last["private_mb"]) - float(first["private_mb"])
        hours = (float(last["t_min"]) - float(first["t_min"])) / 60.0
        rate = delta_mb / hours if hours > 0 else 0.0
        print("\n===== 汇总 =====", flush=True)
        print(
            f"运行 {float(last['t_min']):.1f} min, 私有内存 {first['private_mb']} -> "
            f"{last['private_mb']} MB (Δ {delta_mb:+.1f} MB, 约 {rate:+.1f} MB/h)",
            flush=True,
        )
        print(f"metrics 发布次数: {last['metrics_publishes']}", flush=True)
        print(f"latest_sequence 首尾: {first['latest_sequence']} -> {last['latest_sequence']}", flush=True)

    if args.tracemalloc and len(snapshots) >= 2:
        growth = snapshots[-1].compare_to(snapshots[0], "lineno")
        print("\n===== tracemalloc 首尾对比 (增长 top 10) =====", flush=True)
        with open(trac_path, "a", encoding="utf-8") as ft:
            ft.write("\n\n===== 首尾对比 (增长) =====\n")
            for stat in growth[:10]:
                line = (
                    f"{stat.size_diff / 1048576.0:+9.2f}MB  x{stat.count_diff:+8d} "
                    f"{stat.traceback.format()[-1]}"
                )
                print(line, flush=True)
                ft.write(line + "\n")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
