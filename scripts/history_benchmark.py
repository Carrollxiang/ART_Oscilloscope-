"""长期测量历史记录路径的短时合成负载基准（30 / 50 路）。

用途
----
给首版历史记录器的“每路每区间一个统计点、每批一次 SQLite 事务”路径一个可复现的
短时量化观察：真实 ``HistoryRecorder`` + 真实 ``HistoryStore`` 写线程 + 真实
SQLite 月库 + 只读 ``HistoryReader``。事件通过真实 ``EventBus`` 发布（与生产
``frame.fitted`` / ``measurement.status`` / ``device.status`` 相同的公开载荷），不
启动 ``ScopeApplication``、不连接 ART、不创建反馈 sender、不写 ``~/.digital_scope``。

这**不是**长期性能验收：默认仅 3 秒/配置、临时目录、回环进程内合成数据；不覆盖
真实磁盘故障、跨天/跨月长跑、百 GB 容量或现场硬件。真实性能/容量对照见
``doc/status/ACTIVE_TODO.md`` 与 HISTORY_SPEC 的限制说明。

用法::

    .\\.venv\\Scripts\\python.exe -X utf8 -m scripts.history_benchmark
    .\\.venv\\Scripts\\python.exe -X utf8 -m scripts.history_benchmark --channels 30 50 --seconds 3 --rate 50
    .\\.venv\\Scripts\\python.exe -X utf8 -m scripts.history_benchmark --json
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import statistics
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _wait_until(predicate, timeout: float, message: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise RuntimeError(f"benchmark 等待超时: {message}")


def run_case(channels: int, *, seconds: float, rate: float, interval: float,
             flush: float, directory: str | None = None) -> dict:
    """在独立临时目录跑一个 30/50 路短时合成负载，返回量化结果。"""
    from scope.history.config import HistoryConfig
    from scope.history.query import HistoryReader
    from scope.history.recorder import HistoryRecorder
    from scope.runtime import (
        FeedbackStatusSnapshot,
        FeedbackWorkerStatus,
        FittedSnapshot,
        MeasurementSpec,
        MeasurementStatus,
        create_runtime_bus,
    )
    from scope.runtime.device_status import DeviceStatus

    temp_dir = None
    if directory is None:
        temp_dir = tempfile.mkdtemp(prefix="scope-history-bench-")
        target = Path(temp_dir)
    else:
        target = Path(directory).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)

    tags = [f"bench_{index:02d}" for index in range(channels)]
    specs = tuple(
        MeasurementSpec(tag=tag, channel=index % 8, feature="Mean", semantic=tag)
        for index, tag in enumerate(tags)
    )
    bus = create_runtime_bus()
    config = HistoryConfig(
        enabled=True, directory=str(target), interval_seconds=interval,
        flush_interval_seconds=flush,
    )
    recorder = HistoryRecorder(bus, config, poll_interval_s=0.005)
    if not recorder.start():
        raise RuntimeError(f"记录器启动失败: {recorder.status()}")

    frames = max(1, int(round(seconds * rate)))
    publish_latencies_ms: list[float] = []
    started_wall = time.time()
    started_mono = time.monotonic()
    stop_duration = None
    error = None
    try:
        # 等记录线程订阅就绪（start 已同步订阅；短暂等待首轮轮询）。
        time.sleep(0.03)
        bus.publish("device.status", DeviceStatus(
            generation=1, source="art", state="healthy", message="",
            config_revision=1,
        ))
        bus.publish("measurement.status", MeasurementStatus(1, {tag: 1 for tag in tags},
                                                           specs=specs))
        # 两个共用同路测量/不同路的反馈状态（不改实时许可；仅历史上下文）。
        bus.publish("feedback.status", FeedbackStatusSnapshot(
            workers=[
                FeedbackWorkerStatus(
                    worker_id="w0", status="running", measurement_key=tags[0],
                    last_value=None, last_error=None, errors_std=0.0,
                    errors_count=0, frames_processed=0, preset_value=2.0,
                    deadband=0.01, kp=0.03, ki=0.0, kd=0.0, output_limit=0.1,
                    i_limit=0.1, window_size=10,
                ),
                FeedbackWorkerStatus(
                    worker_id="w1", status="running", measurement_key=tags[0],
                    last_value=None, last_error=None, errors_std=0.0,
                    errors_count=0, frames_processed=0, preset_value=3.0,
                    deadband=0.01, kp=0.03, ki=0.0, kd=0.0, output_limit=0.1,
                    i_limit=0.1, window_size=10,
                ),
            ],
            running_count=2, total_count=2, timestamp=time.monotonic(),
        ))
        time.sleep(0.03)

        period = 1.0 / rate
        next_frame = time.perf_counter()
        for frame in range(frames):
            now = time.perf_counter()
            if now < next_frame:
                time.sleep(next_frame - now)
            next_frame += period
            acquired = time.perf_counter()
            values = {
                tag: 1.0 + 0.25 * index + 0.001 * (frame % 17)
                for index, tag in enumerate(tags)
            }
            snapshot = FittedSnapshot(
                sequence_num=frame + 1, event_measurements=values,
                invalid_reasons={}, timestamp=acquired, source="art",
                device_generation=1, acquired_at=acquired,
                measurement_revision=1,
            )
            t0 = time.perf_counter()
            bus.publish("frame.fitted", snapshot)
            publish_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        publish_done_wall = time.time()
        # 让记录线程消费已入队帧；随后 stop() 封存尾段并限时刷盘/回收线程。
        time.sleep(max(0.05, 2.0 * 0.005 + 0.02))
        stop_started = time.perf_counter()
        stopped = recorder.stop(timeout=15.0)
        stop_duration = time.perf_counter() - stop_started
        if not stopped:
            error = "recorder.stop() 未在限时内确认完成"
        _wait_until(
            lambda: not any(t.name in {"history-recorder", "history-writer"}
                            for t in threading.enumerate()),
            timeout=10.0, message="历史线程退出",
        )
        status = recorder.status()
    except BaseException as exc:  # noqa: BLE001 - 基准需报告一切失败
        error = f"{type(exc).__name__}: {exc}"
        try:
            recorder.stop(timeout=5.0)
        except Exception:  # pragma: no cover
            pass
        status = recorder.status()
    finally:
        live_history_threads = sorted(
            t.name for t in threading.enumerate()
            if t.name in {"history-recorder", "history-writer"}
        )
        duration_s = time.monotonic() - started_mono

    # 只读核对：通过公开 HistoryReader 读回已提交数据并与发布样本独立对账。
    reader = HistoryReader(str(target))
    summary = reader.summary(started_wall - 5, time.time() + 5, tags)
    items = {item["tag"]: item for item in summary["items"]}
    total_valid = sum(item["valid_count"] for item in items.values())
    total_invalid = sum(item["invalid_count"] for item in items.values())
    total_points = sum(item["point_count"] for item in items.values())
    # 每路独立参考：每帧值 = base + 0.001*(frame%17)；核对均值与总体标准差。
    frame_values = [0.001 * (frame % 17) for frame in range(frames)]
    expected_mean_delta = sum(frame_values) / frames
    expected_std = math.sqrt(
        sum((value - expected_mean_delta) ** 2 for value in frame_values) / frames)
    mean_errors = []
    for index, tag in enumerate(tags):
        item = items.get(tag)
        if item is None:
            continue
        base = 1.0 + 0.25 * index
        mean_errors.append(abs((item["mean"] - base) - expected_mean_delta))
        assert abs(item["std"] - expected_std) < 1e-9, (
            tag, item["std"], expected_std)
    db_files = sorted(p for p in target.glob("history-*.db"))
    db_bytes = sum(p.stat().st_size for p in db_files)
    wal_bytes = sum(p.stat().st_size for p in target.glob("history-*.db-wal"))
    result = {
        "channels": channels,
        "seconds_requested": seconds,
        "duration_s": round(duration_s, 3),
        "target_rate_hz": rate,
        "frames_published": frames,
        "samples_published": frames * channels,
        "effective_rate_hz": round(frames / max(duration_s, 1e-9), 2),
        "interval_seconds": interval,
        "flush_interval_seconds": flush,
        "publish_latency_ms": {
            "mean": round(statistics.fmean(publish_latencies_ms), 4)
            if publish_latencies_ms else None,
            "p95": round(sorted(publish_latencies_ms)[
                min(len(publish_latencies_ms) - 1,
                    int(0.95 * len(publish_latencies_ms)))], 4)
            if publish_latencies_ms else None,
            "max": round(max(publish_latencies_ms), 4)
            if publish_latencies_ms else None,
        },
        "stop_duration_s": round(stop_duration, 4) if stop_duration is not None else None,
        "stopped_confirmed": status.get("running") is False and not live_history_threads,
        "live_history_threads_after_stop": live_history_threads,
        "records_written": status.get("records_written"),
        "batches_written": status.get("batches_written"),
        "lost_records": status.get("lost_records"),
        "unsaved_from_utc": status.get("unsaved_from_utc"),
        "last_error": status.get("last_error") or error or "",
        "consecutive_failures": status.get("consecutive_failures"),
        "stats_points_read": total_points,
        "valid_samples_read": total_valid,
        "invalid_samples_read": total_invalid,
        "valid_count_matches_published": total_valid == frames * channels,
        "all_channels_present": len(items) == channels,
        "max_abs_mean_error": max(mean_errors) if mean_errors else None,
        "expected_std": expected_std,
        "db_files": [p.name for p in db_files],
        "db_bytes": db_bytes,
        "wal_bytes_after_stop": wal_bytes,
        "bytes_per_valid_sample": round(db_bytes / max(total_valid, 1), 2),
        "readonly_viewer_meta": reader.meta()["months"],
    }
    if temp_dir is not None:
        shutil.rmtree(temp_dir, ignore_errors=True)
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="测量历史记录路径短时合成负载基准（非长期性能验收）")
    parser.add_argument("--channels", type=int, nargs="+", default=[30, 50],
                        help="通道数列表（默认 30 50）")
    parser.add_argument("--seconds", type=float, default=3.0,
                        help="每个配置的合成时长（秒，默认 3）")
    parser.add_argument("--rate", type=float, default=50.0,
                        help="帧率 Hz（默认 50）")
    parser.add_argument("--interval", type=float, default=1.0,
                        help="统计区间秒数（默认 1.0）")
    parser.add_argument("--flush", type=float, default=0.5,
                        help="写入周期秒数（默认 0.5）")
    parser.add_argument("--directory", default=None,
                        help="可选固定临时目录（默认用系统临时目录并清理）")
    parser.add_argument("--calibrate-5s", action="store_true",
                        help="真实最终 schema 临时写入 5s 点校准每点字节/年估算/查询峰值")
    parser.add_argument("--sample-hours", type=float, default=1.0,
                        help="5s 校准每配置采样小时数（默认 1，不写整月/整年）")
    parser.add_argument("--json", action="store_true", help="只输出 JSON 结果")
    args = parser.parse_args(argv)
    if any(n <= 0 for n in args.channels):
        parser.error("--channels 必须为正整数")
    if args.seconds <= 0 or args.rate <= 0 or args.interval <= 0 or args.flush <= 0:
        parser.error("--seconds/--rate/--interval/--flush 必须为正数")
    if args.calibrate_5s and args.sample_hours <= 0:
        parser.error("--sample-hours 必须为正数")

    if args.calibrate_5s:
        results = [
            run_5s_calibration(channels, sample_hours=args.sample_hours)
            for channels in args.channels
        ]
        if args.json:
            print(json.dumps({
                "note": (
                    "临时目录真实最终 schema 写入校准；把短时采样线性映射到全年，"
                    "不写整月/整年，不代表长期磁盘/现场性能验收"
                ),
                "results": results,
            }, ensure_ascii=False, indent=2))
        else:
            for result in results:
                print(
                    f"[{result['channels']:>2} 路 5s] "
                    f"points={result['stats_points_written']} "
                    f"sample={result['sample_hours']}h "
                    f"db={result['total_bytes']}B "
                    f"bytes/point={result['bytes_per_point']} "
                    f"est={result['estimated_gb_per_year']}GB/y "
                    f"query_peak_MiB={result['query_peak_mib']} "
                    f"write={result['write_seconds']}s"
                )
        ok = all(
            result["stop_confirmed"]
            and result["stats_points_written"] > 0
            and result["items_count"] == result["channels"]
            and result["summary_point_count"] == result["stats_points_written"]
            for result in results
        )
        if not args.json:
            print("结论:", "5s 校准完成（临时目录已清理）" if ok else "校准存在失败项")
        return 0 if ok else 1

    results = []
    for channels in args.channels:
        result = run_case(
            channels, seconds=args.seconds, rate=args.rate,
            interval=args.interval, flush=args.flush, directory=args.directory,
        )
        results.append(result)
        if not args.json:
            print(
                f"[{channels:>2} 路] frames={result['frames_published']} "
                f"samples={result['samples_published']} "
                f"duration={result['duration_s']}s "
                f"publish(mean/p95/max)={result['publish_latency_ms']['mean']}/"
                f"{result['publish_latency_ms']['p95']}/"
                f"{result['publish_latency_ms']['max']}ms "
                f"points={result['stats_points_read']} valid={result['valid_samples_read']} "
                f"db={result['db_bytes']}B rows={result['batches_written']} batches "
                f"lost={result['lost_records']} stop={result['stop_duration_s']}s "
                f"threads_exit={result['stopped_confirmed']} "
                f"mean_err={result['max_abs_mean_error']:.3g}"
            )
    if args.json:
        print(json.dumps({
            "note": "短时合成负载，不是长期性能/容量验收；临时目录、回环进程内合成数据",
            "results": results,
        }, ensure_ascii=False, indent=2))
    ok = all(
        r["stopped_confirmed"] and r["valid_count_matches_published"]
        and r["all_channels_present"] and not r["last_error"]
        and r["lost_records"] == 0 and r["live_history_threads_after_stop"] == []
        for r in results
    )
    if not args.json:
        print("结论:", "全部有效结果与线程回收通过（短时合成；不代表长期容量/现场性能）"
              if ok else "存在失败项，见上")
    return 0 if ok else 1


def run_5s_calibration(
    channels: int,
    *,
    sample_hours: float = 1.0,
) -> dict:
    """在临时目录用真实最终 schema 写入 5s 点，校准每点字节、年估算与查询峰值。

    仅写 ``sample_hours`` 小时数据并映射到全年；不写整月/整年，退出前删除临时目录。
    """
    from scope.history.query import HistoryReader
    from scope.history.schema import DDL
    from scope.history.store import HistoryBatch, HistoryStore, MonthSeed

    if channels <= 0 or sample_hours <= 0:
        raise ValueError("channels/sample_hours 必须为正数")
    interval = 5.0
    intervals = max(1, int(round(sample_hours * 3600.0 / interval)))
    base_utc = 1767225600.0  # 2026-01-01T00:00:00Z
    tags = [f"calib_{index:02d}" for index in range(channels)]
    session_id = uuid.uuid4().hex
    segment_id = uuid.uuid4().hex
    temp_dir = tempfile.mkdtemp(prefix="scope-history-calib-")
    target = Path(temp_dir)
    result: dict = {}
    started = time.perf_counter()
    store = HistoryStore(
        target, retry_count=1, retry_backoff_s=0.0,
        max_batches=32, max_pending_records=500_000,
    )
    try:
        store.start()
        definitions = [
            (
                session_id, tag, 1, 1, "defined", tag, "V",
                json.dumps({
                    "tag": tag, "channel": index % 8, "feature": "Mean",
                    "semantic": tag, "start_ms": 0.0, "end_ms": 0.0,
                    "numerator_tag": "", "denominator_tag": "",
                    "plateau_check": False, "plateau_abs_v": 0.01,
                    "plateau_rel": 0.05,
                }, separators=(",", ":")),
                base_utc, base_utc,
            )
            for index, tag in enumerate(tags)
        ]
        seed = MonthSeed(definitions=list(definitions))
        # 每批一个默认 600s 提交窗口内的点，真实写入线程按批事务提交。
        batch_intervals = 120
        total_points = 0
        for batch_start in range(0, intervals, batch_intervals):
            batch_end = min(intervals, batch_start + batch_intervals)
            stats = []
            for step in range(batch_start, batch_end):
                start = base_utc + step * interval
                end = start + interval
                for index, tag in enumerate(tags):
                    value = 1.0 + 0.25 * index + 0.001 * (step % 17)
                    stats.append((
                        tag, 1, 1, segment_id, start, end,
                        value, 0.01, value - 0.05, start + 1.0,
                        value + 0.05, start + 3.0,
                        250, 0, 0,
                        '{"invalid_reasons":{},"plateau_exceeded":0}',
                        "art", 1, session_id, start, end,
                    ))
            batch = HistoryBatch(
                definitions=definitions if batch_start == 0 else [],
                stats=stats,
                seeds={"2026-01": seed} if batch_start == 0 else {},
                session_id=session_id,
            )
            if not store.enqueue(batch):
                raise RuntimeError("校准写入队列拒绝批次")
            total_points += len(stats)
            if store.snapshot()["pending_records"] > 20_000:
                if not store.wait_idle(30.0):
                    raise RuntimeError("校准等待写线程超时")
        if not store.wait_idle(60.0):
            raise RuntimeError("校准最终等待写线程超时")
    finally:
        stop_ok = store.stop(30.0)
    write_seconds = time.perf_counter() - started
    db_files = sorted(target.glob("history-*.db"))
    db_bytes = sum(path.stat().st_size for path in db_files)
    wal_bytes = sum(path.stat().st_size for path in target.glob("history-*.db-wal"))
    shm_bytes = sum(path.stat().st_size for path in target.glob("history-*.db-shm"))
    total_bytes = db_bytes + wal_bytes + shm_bytes
    bytes_per_point = total_bytes / max(total_points, 1)
    points_per_year = channels * (365.0 * 24.0 * 3600.0 / interval)
    bytes_per_year = bytes_per_point * points_per_year
    result.update({
        "channels": channels,
        "interval_seconds": interval,
        "sample_hours": sample_hours,
        "sample_intervals": intervals,
        "sample_seconds": intervals * interval,
        "stats_points_written": total_points,
        "write_seconds": round(write_seconds, 3),
        "write_points_per_second": round(total_points / max(write_seconds, 1e-9), 1),
        "db_bytes": db_bytes,
        "wal_bytes": wal_bytes,
        "shm_bytes": shm_bytes,
        "total_bytes": total_bytes,
        "bytes_per_point": round(bytes_per_point, 2),
        "points_per_year": round(points_per_year),
        "estimated_gb_per_year": round(bytes_per_year / 1e9, 3),
        "estimated_gib_per_year": round(bytes_per_year / (1024 ** 3), 3),
        "stop_confirmed": bool(stop_ok),
        "schema_table_count": len([
            line for line in DDL.split(";")
            if "CREATE TABLE" in line
        ]),
    })
    reader = HistoryReader(str(target))
    query_end = base_utc + intervals * interval
    import tracemalloc

    peaks: dict[str, int] = {}
    elapsed: dict[str, float] = {}
    counts: dict[str, int] = {}
    try:
        tracemalloc.start()
        for name, call in (
            ("items", lambda: reader.items(base_utc, query_end)),
            ("series", lambda: reader.series(base_utc, query_end, tags, 1200)),
            ("series_50", lambda: reader.series(base_utc, query_end, tags, 50)),
            ("summary", lambda: reader.summary(base_utc, query_end, tags)),
        ):
            payload = None
            import gc
            gc.collect()
            tracemalloc.reset_peak()
            t0 = time.perf_counter()
            payload = call()
            elapsed[name] = round(time.perf_counter() - t0, 3)
            peaks[name] = tracemalloc.get_traced_memory()[1]
            if name == "items":
                result["items_count"] = len(payload["items"])
                counts[name] = len(payload["items"])
            elif name in ("series", "series_50"):
                result[f"{name}_points"] = sum(
                    len(item["points"]) for item in payload["items"]
                )
                counts[name] = result[f"{name}_points"]
            elif name == "summary":
                result["summary_point_count"] = sum(
                    item["point_count"] for item in payload["items"]
                )
                counts[name] = result["summary_point_count"]
            payload = None
    finally:
        tracemalloc.stop()
    result["query_peak_bytes"] = peaks
    result["query_seconds"] = elapsed
    result["query_peak_mib"] = {
        key: round(value / (1024 ** 2), 2) for key, value in peaks.items()
    }
    shutil.rmtree(temp_dir, ignore_errors=True)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
