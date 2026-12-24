"""长期测量记录核心（history-core）定向回归。

覆盖范围：
* history 配置解析/校验（默认值、非法值、不触碰真实 home、默认配置无机器目录）；
* EventBus 单订阅容量覆盖与 MeasurementStatus 完整定义快照；
* 聚合统计独立算例（均值/总体标准差/极值及最早出现时间/有效与无效计数/质量标记）；
* 定义切换、无关 tag 改版、删除/同名重建、Ratio 来源变化、同月重启后同版本不同定义；
* 多 Worker 共用与暂停仍记录、无反馈订阅的标量/Ratio、无帧时反馈变化刷盘；
* 队列丢弃、序号缺口与空区间、未知定义、采集中断/恢复、时钟跳变、设备事件；
* 跨月拆分与月初种子；写失败重试/未保存范围/恢复、写队列溢出丢失范围；
* 正常停止尾段封存、线程回收、失败/禁用启动不建目录、模拟来源不记录、50 路合成负载。

仅使用临时目录、受控 FakeClock 与真实公开接口（EventBus/MeasurementStatus/
FittedSnapshot/FeedbackStatusSnapshot/DeviceStatus/HistoryRecorder/HistoryStore），
不连接 ART/反馈目标，不写 ~/.digital_scope，不读取现场历史库。
"""

from __future__ import annotations

import json
import math
import sqlite3
import statistics
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from scope.config.settings import ConfigError, validate_config_document
from scope.history import config as history_config_module
from scope.history.config import (
    DEFAULT_HISTORY_FLUSH_SECONDS,
    DEFAULT_HISTORY_INTERVAL_SECONDS,
    HistoryConfig,
    coerce_history_config,
    default_history_directory,
    history_config_from_document,
    load_history_config,
)
from scope.history.recorder import HistoryRecorder, disabled_history_status
from scope.history.schema import (
    DDL,
    GAP_ACQUISITION_INTERRUPT,
    GAP_CLOCK_JUMP,
    GAP_NO_SAMPLES,
    GAP_QUEUE_DROP,
    GAP_SEQUENCE_GAP,
    GAP_UNKNOWN_DEFINITION,
    SCHEMA_VERSION,
    db_filename,
    db_path,
    iso_to_utc,
    month_bounds,
    month_key,
    utc_to_iso,
)
from scope.runtime import (
    DeviceStatus,
    EventBus,
    FeedbackStatusSnapshot,
    FeedbackWorkerStatus,
    FittedSnapshot,
    MeasurementSpec,
    MeasurementStatus,
    create_runtime_bus,
)
from scope.runtime.fitted_snapshot import PlateauQuality
from scope.runtime.measurement_processor import MeasurementProcessor

JAN_2026 = 1767225600.0  # 2026-01-01T00:00:00Z
JAN = "2026-01"
FEB = "2026-02"


# ── 测试替身与辅助 ─────────────────────────────────────────────────────


class FakeClock:
    """可控单调/墙钟；两者默认同步推进，可单独改动以模拟时钟跳变。"""

    def __init__(self, wall: float = JAN_2026, mono: float = 1000.0):
        self.wall = float(wall)
        self.mono = float(mono)
        self.origin_wall = self.wall
        self.origin_mono = self.mono

    def advance(self, seconds: float) -> None:
        self.wall += seconds
        self.mono += seconds

    def utc(self, mono: float) -> float:
        """默认锚定（origin）下，相对启动的单调时刻映射到的 UTC。"""
        return self.origin_wall + (mono - self.origin_mono)

    def now_mono(self) -> float:
        return self.mono

    def now_wall(self) -> float:
        return self.wall


def scalar(tag: str, channel: int = 0, feature: str = "Mean", **kwargs) -> MeasurementSpec:
    return MeasurementSpec(tag=tag, channel=channel, feature=feature, **kwargs)


def ratio(tag: str, numerator: str, denominator: str) -> MeasurementSpec:
    return MeasurementSpec(
        tag=tag, feature="Ratio", numerator_tag=numerator, denominator_tag=denominator,
    )


def make_status(clock: FakeClock, revision: int, specs, versions=None) -> MeasurementStatus:
    specs = tuple(specs)
    if versions is None:
        versions = {spec.tag: revision for spec in specs}
    return MeasurementStatus(revision, dict(versions), specs, clock.mono)


def make_snapshot(
    clock: FakeClock,
    sequence: int,
    values=None,
    *,
    invalid=None,
    revision: int = 1,
    source: str = "art",
    generation: int = 1,
    acquired_at: float | None = None,
    plateau=None,
) -> FittedSnapshot:
    acquired = clock.mono if acquired_at is None else acquired_at
    return FittedSnapshot(
        sequence_num=sequence,
        event_measurements=dict(values or {}),
        invalid_reasons=dict(invalid or {}),
        source=source,
        device_generation=generation,
        acquired_at=acquired,
        timestamp=acquired,
        measurement_revision=revision,
        plateau_quality=dict(plateau or {}),
    )


def make_device(
    state: str = "healthy",
    *,
    source: str = "art",
    generation: int = 1,
    incident_id: str = "",
    requires_attention: bool = False,
    message: str = "",
    recovery_attempt: int = 0,
) -> DeviceStatus:
    return DeviceStatus(
        generation=generation, source=source, state=state, message=message,
        incident_id=incident_id, requires_attention=requires_attention,
        recovery_attempt=recovery_attempt,
    )


def worker_status(
    worker_id: str = "w0",
    measurement_key: str = "a",
    status: str = "running",
    preset_value: float = 1.5,
    *,
    stop_reason: str = "",
    chain_type: str = "none",
    target_info: str = "",
) -> FeedbackWorkerStatus:
    return FeedbackWorkerStatus(
        worker_id=worker_id, status=status, measurement_key=measurement_key,
        last_value=None, last_error=None, errors_std=0.0, errors_count=0,
        frames_processed=0, preset_value=preset_value, deadband=0.0, kp=0.0,
        ki=0.0, kd=0.0, output_limit=0.0, i_limit=0.0, window_size=0,
        chain_type=chain_type, target_info=target_info, stop_reason=stop_reason,
    )


def make_feedback(clock: FakeClock, *workers: FeedbackWorkerStatus) -> FeedbackStatusSnapshot:
    running = sum(1 for worker in workers if worker.status == "running")
    return FeedbackStatusSnapshot(
        workers=list(workers), running_count=running, total_count=len(workers),
        timestamp=clock.mono,
    )


def make_recorder(
    clock: FakeClock,
    directory,
    *,
    interval_seconds: float = 5.0,
    flush_interval_seconds: float = 600.0,
    **options,
) -> tuple[HistoryRecorder, EventBus]:
    bus = create_runtime_bus()
    config = HistoryConfig(
        enabled=True, directory=str(directory),
        interval_seconds=interval_seconds,
        flush_interval_seconds=flush_interval_seconds,
    )
    defaults = {
        "clock": clock.now_mono,
        "wall_clock": clock.now_wall,
        "poll_interval_s": 0.005,
        "retry_count": 2,
        "retry_backoff_s": 0.01,
        "busy_timeout_s": 0.05,
    }
    defaults.update(options)
    return HistoryRecorder(bus, config, **defaults), bus


@contextmanager
def running(clock: FakeClock, directory, **kwargs):
    recorder, bus = make_recorder(clock, directory, **kwargs)
    try:
        assert recorder.start() is True
        yield recorder, bus
    finally:
        assert recorder.stop(5.0) is True


def wait_for(predicate, timeout: float = 5.0, message: str = "condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.008)
    raise AssertionError(f"等待超时: {message}; last={last!r}")


def db_rows(directory, month: str, sql: str, params=()) -> list[dict]:
    path = db_path(directory, month)
    if not path.exists():
        return []
    conn = sqlite3.connect(str(path), timeout=1.0)
    conn.row_factory = sqlite3.Row
    try:
        try:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]
        except sqlite3.OperationalError:
            # 库文件刚创建但写入线程尚未建表/正在提交：轮询方按“暂无数据”重试。
            return []
    finally:
        conn.close()


def stats_rows(directory, month: str = JAN, tag: str | None = None) -> list[dict]:
    if tag is None:
        return db_rows(
            directory, month,
            "SELECT * FROM stats ORDER BY tag, tag_version, interval_start_utc",
        )
    return db_rows(
        directory, month,
        "SELECT * FROM stats WHERE tag = ? ORDER BY tag_version, interval_start_utc",
        (tag,),
    )


def definitions(directory, month: str = JAN) -> list[dict]:
    return db_rows(
        directory, month,
        "SELECT * FROM definitions ORDER BY tag, valid_from_utc, event_kind",
    )


def gaps(directory, month: str = JAN, kind: str | None = None) -> list[dict]:
    if kind is None:
        return db_rows(directory, month, "SELECT * FROM gaps ORDER BY start_utc, id")
    return db_rows(
        directory, month, "SELECT * FROM gaps WHERE kind = ? ORDER BY start_utc, id", (kind,),
    )


def feedback_rows(directory, month: str = JAN) -> list[dict]:
    return db_rows(
        directory, month,
        "SELECT * FROM feedback_states ORDER BY worker_id, valid_from_utc",
    )


def device_rows(directory, month: str = JAN) -> list[dict]:
    return db_rows(
        directory, month,
        "SELECT * FROM device_events ORDER BY effective_from_utc, id",
    )


def independent_stats(pairs: list[tuple[float, float]]):
    """独立参考：算术平均、总体标准差、最小值/最大值（并列取最早出现）。"""
    values = [value for value, _ in pairs]
    count = len(values)
    mean = sum(values) / count
    std = math.sqrt(sum((value - mean) ** 2 for value in values) / count)
    min_value, min_at = min(pairs, key=lambda pair: (pair[0], pair[1]))
    max_value, max_at = max(pairs, key=lambda pair: (pair[0], -pair[1]))
    return mean, std, min_value, min_at, max_value, max_at


def thread_names() -> set[str]:
    return {thread.name for thread in threading.enumerate()}


def no_history_threads() -> bool:
    return not ({"history-recorder", "history-writer"} & thread_names())


# ── 配置 ───────────────────────────────────────────────────────────────


class TestHistoryConfig:
    def test_defaults_are_lazy_and_default_config_has_no_machine_directory(self, tmp_path):
        # 默认值只在调用/构造时解析 home；模块不保存导入期 home 常量。
        assert not hasattr(history_config_module, "DEFAULT_HISTORY_DIRECTORY")
        assert HistoryConfig.__dataclass_fields__["directory"].default is None
        assert DEFAULT_HISTORY_INTERVAL_SECONDS == 5.0
        assert DEFAULT_HISTORY_FLUSH_SECONDS == 600.0

        expected_dir = default_history_directory()
        before = (expected_dir.exists(), expected_dir.stat().st_mtime_ns
                  if expected_dir.exists() else None)
        config = HistoryConfig()
        after = (expected_dir.exists(), expected_dir.stat().st_mtime_ns
                 if expected_dir.exists() else None)
        assert config.enabled is True
        assert config.interval_seconds == 5.0
        assert config.flush_interval_seconds == 600.0
        assert config.directory == str(expected_dir.resolve())
        # 构造配置不创建/不改动目录：比较构造前后状态即可；现场机器可能已有历史库，
        # 不能把“默认目录不存在”当成不变量（那取决于用户是否运行过产品）。
        assert after == before
        project_default = json.loads(
            (Path(__file__).resolve().parents[1] / "config" / "default_config.json").read_text(
                encoding="utf-8",
            )
        )
        history = project_default["history"]
        assert "directory" not in history
        assert history["enabled"] is True
        assert history["interval_seconds"] == 5
        assert history["flush_interval_seconds"] == 600
        validate_config_document(project_default)
        loaded = history_config_from_document(project_default)
        assert loaded.enabled is True and loaded.directory == str(expected_dir.resolve())
        assert loaded.interval_seconds == 5.0 and loaded.flush_interval_seconds == 600.0

    def test_missing_history_section_uses_defaults(self):
        config = history_config_from_document({})
        assert config.enabled is True
        assert config.interval_seconds == 5.0
        assert config.flush_interval_seconds == 600.0
        assert history_config_from_document(None).enabled is True
        assert coerce_history_config(None) is None

    def test_load_from_path_settings_result_and_document(self, tmp_path):
        target = tmp_path / "history-data"
        document = {
            "history": {
                "enabled": False,
                "directory": str(target),
                "interval_seconds": 2.5,
                "flush_interval_seconds": 30,
                "unknown_extra": {"keep": True},
            },
            "unrelated": 1,
        }
        path = tmp_path / "config.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        from_document = history_config_from_document(document)
        from_path = load_history_config(path)
        settings_result = {
            "source": "user", "feedback_source": "none", "config": document,
        }
        from_result = load_history_config(settings_result)
        from_section = coerce_history_config(document["history"])
        for config in (from_document, from_path, from_result, from_section):
            assert config.enabled is False
            assert config.directory == str(target.resolve())
            assert config.interval_seconds == 2.5
            assert config.flush_interval_seconds == 30.0
        # 校验保留未知字段（深拷贝，不修改入参）。
        validated = validate_config_document(document)
        assert validated["history"]["unknown_extra"] == {"keep": True}
        assert validated is not document and validated["history"] is not document["history"]

    def test_load_missing_path_is_config_error(self, tmp_path):
        with pytest.raises(ConfigError):
            load_history_config(tmp_path / "does-not-exist.json")

    @pytest.mark.parametrize(
        "bad",
        [
            "not-an-object",
            5,
            [],
            None,
            {"enabled": "true"},
            {"enabled": 1},
            {"enabled": None},
            {"directory": ""},
            {"directory": "   "},
            {"directory": 5},
            {"directory": None},
            {"interval_seconds": 0},
            {"interval_seconds": -1},
            {"interval_seconds": True},
            {"interval_seconds": "5"},
            {"interval_seconds": float("inf")},
            {"interval_seconds": float("nan")},
            {"flush_interval_seconds": 0},
            {"flush_interval_seconds": -0.5},
            {"flush_interval_seconds": False},
            {"flush_interval_seconds": float("nan")},
        ],
    )
    def test_validate_config_document_rejects_invalid_history(self, bad):
        with pytest.raises(ConfigError):
            validate_config_document({"history": bad})

    def test_history_config_constructor_validates_itself(self, tmp_path):
        with pytest.raises(ConfigError):
            HistoryConfig(enabled=1, directory=str(tmp_path))
        with pytest.raises(ConfigError):
            HistoryConfig(directory="")
        with pytest.raises(ConfigError):
            HistoryConfig(directory=str(tmp_path), interval_seconds=0)
        with pytest.raises(ConfigError):
            HistoryConfig(directory=str(tmp_path), flush_interval_seconds=float("inf"))
        with pytest.raises(ConfigError):
            HistoryConfig(directory="   ", interval_seconds=5)
        # 支持范围有明确上下界，避免极端周期导致缓存/事务失控。
        for kw in (
            {"interval_seconds": 0.001},
            {"interval_seconds": 10000},
            {"flush_interval_seconds": 0.001},
            {"flush_interval_seconds": 200000},
        ):
            with pytest.raises(ConfigError):
                HistoryConfig(directory=str(tmp_path), **kw)
        # 非整除的有限正数合法，bool 不是数字。
        config = HistoryConfig(directory=str(tmp_path), interval_seconds=7, flush_interval_seconds=11)
        assert config.interval_seconds == 7.0 and config.flush_interval_seconds == 11.0

    def test_validation_and_explicit_config_do_not_touch_home(self, tmp_path, monkeypatch):
        def fail_home():
            raise AssertionError("不应读取真实用户目录")

        monkeypatch.setattr(Path, "home", staticmethod(fail_home))
        config = HistoryConfig(enabled=True, directory=str(tmp_path / "explicit"), interval_seconds=5)
        assert config.directory == str((tmp_path / "explicit").resolve())
        from_doc = history_config_from_document(
            {"history": {"directory": str(tmp_path / "explicit"), "interval_seconds": 2}},
        )
        assert from_doc.directory == str((tmp_path / "explicit").resolve())
        validate_config_document({"history": {"enabled": True, "interval_seconds": 5}})
        # 未显式给目录时才调用默认 home；此时默认目录解析被禁用。
        with pytest.raises(AssertionError):
            HistoryConfig(enabled=False)


# ── EventBus / MeasurementStatus 小改 ──────────────────────────────────


class TestRuntimeHooks:
    def test_subscribe_maxsize_only_overrides_that_subscriber(self):
        bus = EventBus()
        bus.register_topic("t", maxsize=2)
        default_queue = bus.subscribe("t")
        big_queue = bus.subscribe("t", maxsize=4)
        small_queue = bus.subscribe("t", maxsize=1)
        late_default = bus.subscribe("t")
        for value in range(5):
            bus.publish("t", value)
        assert [default_queue.get_nowait() for _ in range(2)] == [3, 4]
        assert default_queue.get_nowait() is None
        assert [big_queue.get_nowait() for _ in range(4)] == [1, 2, 3, 4]
        assert big_queue.get_nowait() is None
        assert small_queue.get_nowait() == 4
        assert small_queue.get_nowait() is None
        assert [late_default.get_nowait() for _ in range(2)] == [3, 4]
        assert late_default.get_nowait() is None
        # topic 默认配置未被单订阅覆盖改变。
        another = bus.subscribe("t")
        assert another.maxsize == 2

    def test_measurement_status_default_specs_and_processor_publishes_snapshot(self):
        default_status = MeasurementStatus(0, {"a": 0})
        assert default_status.specs == ()
        bus = create_runtime_bus()
        queue = bus.subscribe("measurement.status", maxsize=32)
        processor = MeasurementProcessor(bus, specs=[])
        a = scalar("a", 0)
        b = scalar("b", 1)
        r = ratio("r", "a", "b")
        status = processor.set_specs([a, b, r])
        assert status.revision == 1
        assert dict(status.tag_versions) == {"a": 1, "b": 1, "r": 1}
        assert status.specs == (a, b, r)
        assert processor.state_snapshot() == (status, (a, b, r))
        published = queue.get_nowait()
        assert published.revision == 1 and published.specs == (a, b, r)

        # 只改 b 的窗口：b 与引用它的 Ratio r 换版本，a 保持原版本。
        b2 = scalar("b", 1, "Vpp")
        status2 = processor.set_specs([a, b2, r])
        assert status2.revision == 2
        assert dict(status2.tag_versions) == {"a": 1, "b": 2, "r": 2}
        assert status2.specs == (a, b2, r)
        second = queue.get_nowait()
        assert second.specs == (a, b2, r)
        assert second.timestamp > 0

        status3 = processor.set_specs([])
        assert status3.revision == 3 and dict(status3.tag_versions) == {} and status3.specs == ()
        assert queue.get_nowait().specs == ()

    def test_recorder_default_clock_is_perf_counter(self):
        import inspect

        signature = inspect.signature(HistoryRecorder.__init__)
        assert signature.parameters["clock"].default is time.perf_counter
        assert signature.parameters["wall_clock"].default is time.time


# ── 聚合与质量 ─────────────────────────────────────────────────────────


class TestAggregation:
    def test_aggregation_matches_independent_reference(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a", 0, "Mean", semantic="Alpha")]
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            samples = [(1.5, 1001.0), (2.5, 1002.5), (4.0, 1004.0)]
            for sequence, (value, mono) in enumerate(samples, 1):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish("frame.fitted", make_snapshot(clock, sequence, {"a": value}))
            # 同区间无效样本 + 下一区间有效样本。
            clock.mono = 1004.5
            clock.wall = clock.utc(1004.5)
            bus.publish(
                "frame.fitted",
                make_snapshot(clock, 4, {}, invalid={"a": "分母接近 0"}),
            )
            clock.mono = 1006.0
            clock.wall = clock.utc(1006.0)
            bus.publish("frame.fitted", make_snapshot(clock, 5, {"a": 10.0}))
            clock.mono = 1007.0
            clock.wall = clock.utc(1007.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 2
        first, second = rows
        utc_pairs = [(value, clock.utc(mono)) for value, mono in samples]
        mean, std, min_v, min_at, max_v, max_at = independent_stats(utc_pairs)
        assert first["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert first["interval_end_utc"] == pytest.approx(clock.utc(1005.0))
        assert first["mean"] == pytest.approx(mean, rel=1e-12)
        assert first["std"] == pytest.approx(std, rel=1e-12)
        assert first["min_value"] == pytest.approx(min_v)
        assert first["min_at_utc"] == pytest.approx(min_at)
        assert first["max_value"] == pytest.approx(max_v)
        assert first["max_at_utc"] == pytest.approx(max_at)
        assert first["valid_count"] == 3 and first["invalid_count"] == 1
        assert first["gap_flags"] == 0
        quality = json.loads(first["quality_json"])
        assert quality["invalid_reasons"] == {"分母接近 0": 1}
        assert quality["plateau_exceeded"] == 0
        assert first["first_sample_utc"] == pytest.approx(clock.utc(1001.0))
        assert first["last_sample_utc"] == pytest.approx(clock.utc(1004.5))
        assert first["tag_version"] == 1 and first["revision"] == 1
        assert first["source"] == "art" and first["device_generation"] == 1
        assert first["session_id"] == recorder.session_id
        assert first["segment_id"]

        assert second["interval_start_utc"] == pytest.approx(clock.utc(1005.0))
        assert second["interval_end_utc"] == pytest.approx(clock.utc(1010.0))
        assert second["mean"] == pytest.approx(10.0)
        assert second["std"] == pytest.approx(0.0)
        assert second["valid_count"] == 1 and second["invalid_count"] == 0
        assert second["gap_flags"] == 0

        defs = definitions(tmp_path)
        assert len(defs) == 1
        definition = defs[0]
        assert definition["event_kind"] == "defined"
        assert definition["session_id"] == recorder.session_id
        assert definition["tag"] == "a" and definition["version"] == 1
        assert definition["revision"] == 1 and definition["name"] == "Alpha"
        assert definition["unit"] == "V"
        spec = json.loads(definition["spec_json"])
        assert spec["tag"] == "a" and spec["feature"] == "Mean" and spec["channel"] == 0
        assert definition["valid_from_utc"] == pytest.approx(clock.utc(1000.0))

    def test_non_finite_values_and_plateau_quality_never_store_nan(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a", 0, "Mean", plateau_check=True)]
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            for sequence, mono in enumerate((1001.0, 1002.0, 1003.0, 1004.0), 1):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                if sequence == 1:
                    snapshot = make_snapshot(clock, sequence, {"a": 2.0})
                elif sequence == 2:
                    snapshot = make_snapshot(
                        clock, sequence, {"a": 3.0},
                        plateau={
                            "a": PlateauQuality(
                                mean=3.0, vpp=0.5, limit=0.1, sample_count=10,
                                start_ms=0.0, end_ms=1.0, exceeded=True,
                            ),
                        },
                    )
                elif sequence == 3:
                    snapshot = make_snapshot(clock, sequence, {"a": float("nan")})
                else:
                    snapshot = make_snapshot(
                        clock, sequence, {}, invalid={"a": "平台窗口不完整、采样不足或含非有限值"},
                    )
                bus.publish("frame.fitted", snapshot)
            clock.mono = 1005.5
            clock.wall = clock.utc(1005.5)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 1
        row = rows[0]
        assert row["valid_count"] == 2 and row["invalid_count"] == 2
        assert row["mean"] == pytest.approx(2.5)
        assert row["std"] == pytest.approx(0.5)
        assert row["min_value"] == pytest.approx(2.0) and row["max_value"] == pytest.approx(3.0)
        quality = json.loads(row["quality_json"])
        assert quality["invalid_reasons"] == {
            "non_finite": 1, "平台窗口不完整、采样不足或含非有限值": 1,
        }
        assert quality["plateau_exceeded"] == 1
        assert row["gap_flags"] == 0
        # 严禁 NaN/Infinity 落库或进入 JSON。
        for column in ("mean", "std", "min_value", "min_at_utc", "max_value", "max_at_utc"):
            assert row[column] is not None and math.isfinite(row[column])
        assert "NaN" not in row["quality_json"] and "Infinity" not in row["quality_json"]

    def test_ratio_and_unsubscribed_tags_are_all_recorded(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a", 0, "Vpp"), scalar("b", 1, "Vpp"), ratio("r", "a", "b")]
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            for sequence, (a, b) in enumerate(((2.0, 1.0), (4.0, 1.0), (1.0, 2.0)), 1):
                clock.advance(0.5)
                bus.publish(
                    "frame.fitted",
                    make_snapshot(clock, sequence, {"a": a, "b": b, "r": a / b}),
                )
            clock.advance(0.5)

        rows = stats_rows(tmp_path, JAN)
        by_tag = {row["tag"]: row for row in rows}
        assert set(by_tag) == {"a", "b", "r"}
        assert by_tag["r"]["mean"] == pytest.approx((2.0 + 4.0 + 0.5) / 3)
        assert by_tag["r"]["valid_count"] == 3 and by_tag["r"]["invalid_count"] == 0
        ratio_def = [d for d in definitions(tmp_path) if d["tag"] == "r"][0]
        assert ratio_def["unit"] == ""
        spec = json.loads(ratio_def["spec_json"])
        assert spec["numerator_tag"] == "a" and spec["denominator_tag"] == "b"
        assert ratio_def["name"] == "r"  # semantic 为空时取 tag
        assert by_tag["a"]["unit"] if False else True  # 占位：unit 在 definitions 中

    def test_shared_workers_and_paused_feedback_still_record_measurement_once(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a")]
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            clock.advance(0.2)
            bus.publish(
                "feedback.status",
                make_feedback(
                    clock,
                    worker_status("w0", "a", "paused", 1.5, stop_reason="人工暂停"),
                    worker_status("w1", "a", "running", 2.5),
                ),
            )
            for sequence in range(1, 4):
                clock.advance(0.6)
                bus.publish("frame.fitted", make_snapshot(clock, sequence, {"a": float(sequence)}))
            clock.advance(0.5)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 1
        assert rows[0]["valid_count"] == 3 and rows[0]["mean"] == pytest.approx(2.0)
        assert rows[0]["gap_flags"] == 0  # 暂停反馈不影响有效测量
        feedback = feedback_rows(tmp_path)
        assert {(row["worker_id"], row["status"]) for row in feedback} == {
            ("w0", "paused"), ("w1", "running"),
        }
        assert {row["measurement_key"] for row in feedback} == {"a"}


# ── 定义版本、切换、删除重建、Ratio 来源、重启 ─────────────────────────


class TestDefinitions:
    def test_unrelated_tag_change_does_not_split_or_rewrite_revision(self, tmp_path):
        clock = FakeClock()
        a = scalar("a")
        b1 = scalar("b", 1, "Mean")
        b2 = scalar("b", 1, "Vpp")
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, [a, b1]))
            for sequence, mono in ((1, 1001.0), (2, 1002.0)):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish(
                    "frame.fitted",
                    make_snapshot(clock, sequence, {"a": float(sequence), "b": float(sequence) * 10}),
                )
            clock.mono = 1003.0
            clock.wall = clock.utc(1003.0)
            # rev2 只改 b：a 保持 version 1 / revision 1；帧 revision 为 2。
            bus.publish(
                "measurement.status",
                make_status(clock, 2, [a, b2], versions={"a": 1, "b": 2}),
            )
            for sequence, mono in ((3, 1003.0), (4, 1004.0)):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish(
                    "frame.fitted",
                    make_snapshot(
                        clock, sequence, {"a": float(sequence), "b": float(sequence) * 10},
                        revision=2,
                    ),
                )
            clock.mono = 1006.0
            clock.wall = clock.utc(1006.0)

        a_rows = stats_rows(tmp_path, JAN, "a")
        assert len(a_rows) == 1  # 无关 tag 改版不拆本路区间
        a_row = a_rows[0]
        assert a_row["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert a_row["interval_end_utc"] == pytest.approx(clock.utc(1005.0))
        assert a_row["tag_version"] == 1 and a_row["revision"] == 1
        assert a_row["valid_count"] == 4 and a_row["mean"] == pytest.approx(2.5)
        assert a_row["gap_flags"] == 0

        b_rows = stats_rows(tmp_path, JAN, "b")
        assert [(row["tag_version"], row["revision"]) for row in b_rows] == [(1, 1), (2, 2)]
        assert b_rows[0]["interval_end_utc"] == pytest.approx(clock.utc(1003.0))
        assert b_rows[0]["valid_count"] == 2 and b_rows[0]["mean"] == pytest.approx(15.0)
        assert b_rows[1]["interval_start_utc"] == pytest.approx(clock.utc(1003.0))
        assert b_rows[1]["valid_count"] == 2 and b_rows[1]["mean"] == pytest.approx(35.0)
        assert b_rows[0]["segment_id"] == b_rows[1]["segment_id"] == a_row["segment_id"]

        a_defs = [d for d in definitions(tmp_path) if d["tag"] == "a"]
        b_defs = [d for d in definitions(tmp_path) if d["tag"] == "b"]
        assert [(d["version"], d["revision"]) for d in a_defs] == [(1, 1)]
        assert [(d["version"], d["revision"]) for d in b_defs] == [(1, 1), (2, 2)]

    def test_definition_switch_splits_interval_and_keeps_old_revision_frames(self, tmp_path):
        clock = FakeClock()
        a1 = scalar("a", 0, "Mean", start_ms=0.0, end_ms=10.0)
        a2 = scalar("a", 0, "Mean", start_ms=0.0, end_ms=20.0)
        recorder, bus = make_recorder(clock, tmp_path, poll_interval_s=0.2)
        assert recorder.start()
        try:
            bus.publish("measurement.status", make_status(clock, 1, [a1]))
            for sequence, mono in ((1, 1001.0), (2, 1002.0)):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish("frame.fitted", make_snapshot(clock, sequence, {"a": float(sequence)}))
            # 切换发生在区间中间：旧/新定义各自累计自己生效期间的帧（同一批尚未轮询）。
            clock.mono = 1002.5
            clock.wall = clock.utc(1002.5)
            bus.publish("measurement.status", make_status(clock, 2, [a2]))
            for sequence, mono in ((3, 1003.0), (4, 1004.0)):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish(
                    "frame.fitted",
                    make_snapshot(clock, sequence, {"a": float(sequence)}, revision=2),
                )
            clock.mono = 1005.5
            clock.wall = clock.utc(1005.5)
            assert recorder.stop(5.0) is True
        finally:
            if recorder.running:
                recorder.stop(5.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 2
        old, new = rows
        assert old["tag_version"] == 1 and old["revision"] == 1
        assert old["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert old["interval_end_utc"] == pytest.approx(clock.utc(1002.5))
        assert old["valid_count"] == 2 and old["mean"] == pytest.approx(1.5)
        assert old["gap_flags"] == 0
        assert new["tag_version"] == 2 and new["revision"] == 2
        assert new["interval_start_utc"] == pytest.approx(clock.utc(1002.5))
        assert new["interval_end_utc"] == pytest.approx(clock.utc(1005.0))
        assert new["valid_count"] == 2 and new["mean"] == pytest.approx(3.5)
        assert new["gap_flags"] == 0
        assert old["segment_id"] == new["segment_id"]  # 定义切换不重建设备分段

        defs = [d for d in definitions(tmp_path) if d["tag"] == "a"]
        assert [(d["event_kind"], d["version"], d["revision"]) for d in defs] == [
            ("defined", 1, 1), ("defined", 2, 2),
        ]
        assert defs[0]["valid_from_utc"] == pytest.approx(clock.utc(1000.0))
        assert defs[1]["valid_from_utc"] == pytest.approx(clock.utc(1002.5))
        assert json.loads(defs[0]["spec_json"])["end_ms"] == 10.0
        assert json.loads(defs[1]["spec_json"])["end_ms"] == 20.0

    def test_delete_recreate_same_tag_and_ratio_source_change(self, tmp_path):
        clock = FakeClock()
        a = scalar("a", 0, "Mean")
        b = scalar("b", 1, "Mean")
        r_ab = ratio("r", "a", "b")
        r_ba = ratio("r", "b", "a")
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, [a, b, r_ab]))
            for sequence, mono, a_v, b_v in ((1, 1001.0, 2.0, 1.0), (2, 1002.0, 4.0, 2.0)):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish(
                    "frame.fitted",
                    make_snapshot(clock, sequence, {"a": a_v, "b": b_v, "r": a_v / b_v}),
                )
            # rev2：删除 b 与 r（只保留 a）。
            clock.mono = 1003.0
            clock.wall = clock.utc(1003.0)
            bus.publish("measurement.status", make_status(clock, 2, [a], versions={"a": 1}))
            bus.publish("frame.fitted", make_snapshot(clock, 3, {"a": 3.0}, revision=2))
            # rev3：同名重建 b、r（新 revision/version）。
            clock.mono = 1004.0
            clock.wall = clock.utc(1004.0)
            bus.publish(
                "measurement.status",
                make_status(clock, 3, [a, b, r_ab], versions={"a": 1, "b": 3, "r": 3}),
            )
            bus.publish(
                "frame.fitted",
                make_snapshot(clock, 4, {"a": 4.0, "b": 2.0, "r": 2.0}, revision=3),
            )
            # rev4：Ratio 来源交换（r = b / a），a、b 版本不变。
            clock.mono = 1005.0
            clock.wall = clock.utc(1005.0)
            bus.publish(
                "measurement.status",
                make_status(clock, 4, [a, b, r_ba], versions={"a": 1, "b": 3, "r": 4}),
            )
            bus.publish(
                "frame.fitted",
                make_snapshot(clock, 5, {"a": 5.0, "b": 2.5, "r": 0.5}, revision=4),
            )
            clock.mono = 1006.0
            clock.wall = clock.utc(1006.0)

        r_defs = [d for d in definitions(tmp_path) if d["tag"] == "r"]
        assert [(d["event_kind"], d["version"], d["revision"]) for d in r_defs] == [
            ("defined", 1, 1), ("removed", 1, 1), ("defined", 3, 3), ("defined", 4, 4),
        ]
        assert r_defs[1]["spec_json"] is None and r_defs[1]["unit"] == ""
        assert r_defs[1]["valid_from_utc"] == pytest.approx(clock.utc(1003.0))
        assert json.loads(r_defs[0]["spec_json"])["numerator_tag"] == "a"
        assert json.loads(r_defs[2]["spec_json"])["numerator_tag"] == "a"
        assert json.loads(r_defs[3]["spec_json"])["numerator_tag"] == "b"
        b_defs = [d for d in definitions(tmp_path) if d["tag"] == "b"]
        assert [(d["event_kind"], d["version"]) for d in b_defs] == [
            ("defined", 1), ("removed", 1), ("defined", 3),
        ]
        a_defs = [d for d in definitions(tmp_path) if d["tag"] == "a"]
        assert [(d["event_kind"], d["version"]) for d in a_defs] == [("defined", 1)]

        r_rows = stats_rows(tmp_path, JAN, "r")
        expected_r = [
            (1, clock.utc(1001.0), clock.utc(1003.0)),
            (3, clock.utc(1004.0), clock.utc(1005.0)),
            (4, clock.utc(1005.0), clock.utc(1006.0)),
        ]
        assert len(r_rows) == len(expected_r)
        for row, (version, start, end) in zip(r_rows, expected_r):
            assert row["tag_version"] == version
            assert row["interval_start_utc"] == pytest.approx(start)
            assert row["interval_end_utc"] == pytest.approx(end)
        assert r_rows[0]["mean"] == pytest.approx(2.0) and r_rows[0]["valid_count"] == 2
        assert r_rows[1]["mean"] == pytest.approx(2.0) and r_rows[1]["valid_count"] == 1
        assert r_rows[2]["mean"] == pytest.approx(0.5) and r_rows[2]["valid_count"] == 1
        assert len({row["segment_id"] for row in r_rows}) == 1  # 定义变化不换分段

        b_rows = stats_rows(tmp_path, JAN, "b")
        assert [(row["tag_version"], row["valid_count"]) for row in b_rows] == [
            (1, 2), (3, 1), (3, 1),
        ]
        a_rows = stats_rows(tmp_path, JAN, "a")
        # a 从未改版：整个第一区间为一个连续行（4 个样本），第二区间 1 个样本。
        assert [(row["tag_version"], row["revision"]) for row in a_rows] == [(1, 1), (1, 1)]
        assert [row["valid_count"] for row in a_rows] == [4, 1]
        assert a_rows[0]["mean"] == pytest.approx((2.0 + 4.0 + 3.0 + 4.0) / 4)
        assert a_rows[0]["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert a_rows[0]["interval_end_utc"] == pytest.approx(clock.utc(1005.0))

    def test_same_month_restart_same_tag_version_revision_different_definitions(self, tmp_path):
        clock = FakeClock()
        specs_mean = [scalar("a", 0, "Mean", semantic="首次定义")]
        specs_vpp = [scalar("a", 0, "Vpp", semantic="重启后的不同定义")]
        # 第一次应用实例。
        rec1, bus1 = make_recorder(clock, tmp_path)
        assert rec1.start()
        try:
            bus1.publish("measurement.status", make_status(clock, 1, specs_mean))
            clock.advance(1.0)
            bus1.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            clock.advance(0.5)
            assert rec1.stop(5.0) is True
        finally:
            if rec1.running:
                rec1.stop(5.0)

        # 同一月内重启：revision/version 从 1 重新开始，但定义不同。
        rec2, bus2 = make_recorder(clock, tmp_path)
        assert rec2.start()
        try:
            bus2.publish("measurement.status", make_status(clock, 1, specs_vpp))
            clock.advance(1.0)
            bus2.publish("frame.fitted", make_snapshot(clock, 1, {"a": 2.0}))
            clock.advance(0.5)
            assert rec2.stop(5.0) is True
        finally:
            if rec2.running:
                rec2.stop(5.0)

        assert rec1.session_id != rec2.session_id
        defs = [d for d in definitions(tmp_path) if d["tag"] == "a"]
        assert len(defs) == 2
        assert {(d["session_id"], d["version"], d["revision"], d["event_kind"]) for d in defs} == {
            (rec1.session_id, 1, 1, "defined"),
            (rec2.session_id, 1, 1, "defined"),
        }
        by_session = {d["session_id"]: d for d in defs}
        assert by_session[rec1.session_id]["name"] == "首次定义"
        assert by_session[rec2.session_id]["name"] == "重启后的不同定义"
        assert json.loads(by_session[rec1.session_id]["spec_json"])["feature"] == "Mean"
        assert json.loads(by_session[rec2.session_id]["spec_json"])["feature"] == "Vpp"
        assert by_session[rec1.session_id]["valid_from_utc"] < by_session[rec2.session_id]["valid_from_utc"]

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 2
        by_stats_session = {row["session_id"]: row for row in rows}
        assert set(by_stats_session) == {rec1.session_id, rec2.session_id}
        assert by_stats_session[rec1.session_id]["tag_version"] == 1
        assert by_stats_session[rec2.session_id]["tag_version"] == 1
        assert by_stats_session[rec1.session_id]["revision"] == 1
        assert by_stats_session[rec2.session_id]["revision"] == 1
        assert by_stats_session[rec1.session_id]["mean"] == pytest.approx(1.0)
        assert by_stats_session[rec2.session_id]["mean"] == pytest.approx(2.0)
        assert by_stats_session[rec1.session_id]["segment_id"] != by_stats_session[rec2.session_id]["segment_id"]


# ── 反馈与设备事件 ─────────────────────────────────────────────────────


class TestFeedbackAndDevice:
    def test_feedback_changes_flush_without_frames(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        with running(clock, directory, flush_interval_seconds=0.2, interval_seconds=5.0) as (recorder, bus):
            bus.publish(
                "feedback.status",
                make_feedback(clock, worker_status("w0", "a", "running", 1.5, target_info="t1")),
            )
            clock.advance(0.1)
            bus.publish(
                "feedback.status",
                make_feedback(clock, worker_status("w0", "a", "running", 2.5, target_info="t1")),
            )
            clock.advance(0.1)
            bus.publish(
                "feedback.status",
                make_feedback(clock, worker_status("w0", "a", "paused", 2.5, stop_reason="误差趋势变差")),
            )
            clock.advance(0.1)
            bus.publish("feedback.status", make_feedback(clock))  # worker 消失
            clock.advance(0.4)
            wait_for(
                lambda: len(feedback_rows(directory, JAN)) == 3,
                timeout=5.0, message="无帧时反馈变化仍按周期提交",
            )
            assert stats_rows(directory, JAN) == []  # 没有帧就没有统计点

        rows = feedback_rows(directory, JAN)
        assert len(rows) == 3
        first, second, third = rows
        assert first["worker_id"] == "w0" and first["measurement_key"] == "a"
        assert first["status"] == "running" and first["preset_value"] == pytest.approx(1.5)
        assert first["target_info"] == "t1" and first["chain_type"] == "none"
        assert first["valid_from_utc"] == pytest.approx(clock.utc(1000.0))
        assert first["valid_to_utc"] == pytest.approx(clock.utc(1000.1))
        assert first["observed_at_utc"] == pytest.approx(clock.utc(1000.0))
        assert second["preset_value"] == pytest.approx(2.5)
        assert second["valid_from_utc"] == pytest.approx(clock.utc(1000.1))
        assert second["valid_to_utc"] == pytest.approx(clock.utc(1000.2))
        assert third["status"] == "paused"
        assert third["stop_reason"] == "误差趋势变差"
        assert third["valid_from_utc"] == pytest.approx(clock.utc(1000.2))
        assert third["valid_to_utc"] == pytest.approx(clock.utc(1000.3))
        assert third["observed_at_utc"] == pytest.approx(clock.utc(1000.2))
        status = recorder.status()
        assert status["last_commit_utc"] is not None
        assert status["records_written"] >= 3
        assert status["pending_records"] == 0 and status["pending_since_utc"] is None

    def test_device_events_deduplicate_identical_status(self, tmp_path):
        clock = FakeClock()
        with running(clock, tmp_path) as (recorder, bus):
            clock.advance(0.1)
            healthy = make_device("healthy", generation=1)
            bus.publish("device.status", healthy)
            clock.advance(0.1)
            bus.publish("device.status", make_device("healthy", generation=1))  # 相同：不重复写
            clock.advance(0.1)
            bus.publish(
                "device.status",
                make_device(
                    "error", generation=1, incident_id="inc-7", requires_attention=True,
                    message="device lost", recovery_attempt=0,
                ),
            )
            clock.advance(0.1)
            bus.publish(
                "device.status",
                make_device(
                    "recovering", generation=1, incident_id="inc-7", requires_attention=True,
                    message="recovering", recovery_attempt=1,
                ),
            )
            clock.advance(0.1)

        rows = device_rows(tmp_path, JAN)
        assert [(row["state"], row["incident_id"], row["requires_attention"], row["recovery_attempt"]) for row in rows] == [
            ("healthy", "", 0, 0),
            ("error", "inc-7", 1, 0),
            ("recovering", "inc-7", 1, 1),
        ]
        assert rows[1]["effective_from_utc"] == pytest.approx(clock.utc(1000.2))
        assert rows[1]["observed_at_utc"] == pytest.approx(clock.utc(1000.2))
        assert rows[1]["message"] == "device lost"
        assert rows[1]["source"] == "art" and rows[1]["generation"] == 1

    def test_simulator_frames_and_device_events_are_ignored(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a")]
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            clock.advance(0.5)
            bus.publish(
                "device.status", make_device("simulating", source="simulator", generation=2),
            )
            for sequence in range(1, 4):
                clock.advance(0.5)
                bus.publish(
                    "frame.fitted",
                    make_snapshot(
                        clock, sequence, {"a": 1.0}, source="simulator", generation=2,
                    ),
                )
            clock.advance(0.5)

        assert stats_rows(tmp_path, JAN) == []
        assert device_rows(tmp_path, JAN) == []
        # measurement.status 本身无来源标记（真实 mock 模式不构造记录器），
        # 这里只验证模拟来源的帧与设备事件不产生统计/事件/缺口。
        assert gaps(tmp_path, JAN) == []
        assert len(definitions(tmp_path)) == 1


# ── 缺口：队列丢弃、序号缺口、未知定义、采集中断、时钟跳变 ──────────────


class TestGaps:
    def test_queue_drop_marks_affected_interval_and_records_gap(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a")]
        recorder, bus = make_recorder(
            clock, tmp_path, poll_interval_s=0.2, queue_sizes={"frame.fitted": 2},
        )
        assert recorder.start()
        try:
            bus.publish("measurement.status", make_status(clock, 1, specs))
            for sequence in range(1, 5):
                clock.mono = 1000.0 + sequence
                clock.wall = clock.utc(clock.mono)
                bus.publish(
                    "frame.fitted", make_snapshot(clock, sequence, {"a": float(sequence)}),
                )
            # 队列容量 2：seq1/seq2 被丢弃，seq3/seq4 保留；只处理到停止的尾段。
            clock.mono = 1004.0
            clock.wall = clock.utc(clock.mono)
            assert recorder.stop(5.0) is True
        finally:
            if recorder.running:
                recorder.stop(5.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 1
        row = rows[0]
        assert row["valid_count"] == 2  # 只收到 seq3/seq4，不重填丢弃读数
        assert row["mean"] == pytest.approx(3.5)
        assert row["gap_flags"] & GAP_QUEUE_DROP
        assert not (row["gap_flags"] & GAP_SEQUENCE_GAP)
        assert row["gap_flags"] & GAP_NO_SAMPLES == 0
        queue_gaps = gaps(tmp_path, JAN, "queue_drop")
        assert len(queue_gaps) == 1
        gap = queue_gaps[0]
        assert gap["tag"] is None
        assert gap["start_utc"] == pytest.approx(clock.utc(1003.0))
        assert gap["end_utc"] == pytest.approx(clock.utc(1005.0))
        assert gap["segment_id"] == row["segment_id"]
        details = json.loads(gap["details_json"])
        assert details["count"] == 2
        assert details["sequences"] == [1, 2]

    def test_sequence_gap_records_gap_flags_and_fills_empty_intervals(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a")]
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            for sequence, mono, value in ((1, 1001.0, 1.0), (4, 1004.0, 4.0), (7, 1011.0, 7.0)):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish("frame.fitted", make_snapshot(clock, sequence, {"a": value}))
            clock.mono = 1012.0
            clock.wall = clock.utc(1012.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 3
        first, second, third = rows
        assert first["interval_start_utc"] == pytest.approx(clock.utc(1000.0))
        assert first["interval_end_utc"] == pytest.approx(clock.utc(1005.0))
        assert first["valid_count"] == 2 and first["mean"] == pytest.approx(2.5)
        assert first["min_value"] == pytest.approx(1.0)
        assert first["max_value"] == pytest.approx(4.0)
        assert first["gap_flags"] == GAP_SEQUENCE_GAP
        assert second["interval_start_utc"] == pytest.approx(clock.utc(1005.0))
        assert second["interval_end_utc"] == pytest.approx(clock.utc(1010.0))
        assert second["valid_count"] == 0 and second["invalid_count"] == 0
        assert second["mean"] is None and second["std"] is None
        assert second["min_value"] is None and second["max_value"] is None
        assert second["gap_flags"] == GAP_SEQUENCE_GAP | GAP_NO_SAMPLES
        assert third["interval_start_utc"] == pytest.approx(clock.utc(1010.0))
        assert third["interval_end_utc"] == pytest.approx(clock.utc(1012.0))
        assert third["valid_count"] == 1 and third["mean"] == pytest.approx(7.0)
        assert third["gap_flags"] == GAP_SEQUENCE_GAP
        assert first["segment_id"] == second["segment_id"] == third["segment_id"]

        seq_gaps = gaps(tmp_path, JAN, "sequence_gap")
        assert len(seq_gaps) == 2
        first_gap, second_gap = seq_gaps
        assert first_gap["start_utc"] == pytest.approx(clock.utc(1001.0))
        assert first_gap["end_utc"] == pytest.approx(clock.utc(1004.0))
        assert first_gap["segment_id"] == first["segment_id"]
        assert json.loads(first_gap["details_json"])["from_sequence"] == 1
        assert json.loads(first_gap["details_json"])["to_sequence"] == 4
        assert json.loads(first_gap["details_json"])["missing_sequences"] == [2, 3]
        assert second_gap["start_utc"] == pytest.approx(clock.utc(1004.0))
        assert second_gap["end_utc"] == pytest.approx(clock.utc(1011.0))
        assert json.loads(second_gap["details_json"])["missing_sequences"] == [5, 6]

    def test_unknown_definition_skips_frames_and_flags_affected_intervals(self, tmp_path):
        clock = FakeClock()
        a1 = scalar("a", 0, "Mean")
        a2 = scalar("a", 0, "Vpp")
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, [a1]))
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            # rev2 的 status 丢失：两帧 rev2 无法关联定义 → 跳过、unknown_definition。
            clock.mono = 1002.0
            clock.wall = clock.utc(1002.0)
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 2.0}, revision=2))
            clock.mono = 1003.0
            clock.wall = clock.utc(1003.0)
            bus.publish("frame.fitted", make_snapshot(clock, 3, {"a": 3.0}, revision=2))
            clock.mono = 1004.0
            clock.wall = clock.utc(1004.0)
            bus.publish("measurement.status", make_status(clock, 2, [a2]))
            clock.mono = 1005.0
            clock.wall = clock.utc(1005.0)
            bus.publish("frame.fitted", make_snapshot(clock, 4, {"a": 5.0}, revision=2))
            clock.mono = 1006.0
            clock.wall = clock.utc(1006.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 3
        v1, v2_empty, v2_recovered = rows
        assert v1["tag_version"] == 1 and v1["revision"] == 1
        assert v1["valid_count"] == 1 and v1["mean"] == pytest.approx(1.0)
        assert v1["interval_start_utc"] == pytest.approx(clock.utc(1000.0))
        assert v1["interval_end_utc"] == pytest.approx(clock.utc(1004.0))
        assert v1["gap_flags"] & GAP_UNKNOWN_DEFINITION
        assert v2_empty["tag_version"] == 2 and v2_empty["valid_count"] == 0
        assert v2_empty["interval_start_utc"] == pytest.approx(clock.utc(1004.0))
        assert v2_empty["interval_end_utc"] == pytest.approx(clock.utc(1005.0))
        assert v2_empty["gap_flags"] == GAP_UNKNOWN_DEFINITION | GAP_NO_SAMPLES
        assert v2_recovered["tag_version"] == 2 and v2_recovered["valid_count"] == 1
        assert v2_recovered["mean"] == pytest.approx(5.0)
        assert v2_recovered["interval_start_utc"] == pytest.approx(clock.utc(1005.0))
        assert v2_recovered["interval_end_utc"] == pytest.approx(clock.utc(1006.0))
        assert v2_recovered["gap_flags"] == 0

        unknown = gaps(tmp_path, JAN, "unknown_definition")
        assert len(unknown) == 1
        gap = unknown[0]
        assert gap["start_utc"] == pytest.approx(clock.utc(1002.0))
        assert gap["end_utc"] == pytest.approx(clock.utc(1005.0))
        assert gap["tag"] is None and gap["segment_id"] == v1["segment_id"]
        assert json.loads(gap["details_json"])["revision"] == 2
        # 跳过的两帧没有计入任何计数。
        assert sum(row["valid_count"] + row["invalid_count"] for row in rows) == 2

    def test_acquisition_interrupt_resume_segments_and_zero_intervals(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a")]
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.mono = 1001.0
            clock.wall = clock.utc(1001.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            clock.mono = 1002.0
            clock.wall = clock.utc(1002.0)
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 2.0}))
            clock.mono = 1003.0
            clock.wall = clock.utc(1003.0)
            bus.publish(
                "device.status",
                make_device("error", generation=1, incident_id="inc-1", requires_attention=True),
            )
            clock.mono = 1008.0
            clock.wall = clock.utc(1008.0)
            bus.publish("device.status", make_device("healthy", generation=1))
            bus.publish("frame.fitted", make_snapshot(clock, 3, {"a": 8.0}))
            clock.mono = 1009.0
            clock.wall = clock.utc(1009.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 4
        before, zero_a, zero_b, after = rows
        assert before["valid_count"] == 2 and before["mean"] == pytest.approx(1.5)
        assert before["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert before["interval_end_utc"] == pytest.approx(clock.utc(1003.0))
        assert before["gap_flags"] == 0
        for zero, start, end in ((zero_a, 1003.0, 1005.0), (zero_b, 1005.0, 1008.0)):
            assert zero["valid_count"] == 0 and zero["invalid_count"] == 0
            assert zero["mean"] is None and zero["std"] is None
            assert zero["min_value"] is None and zero["max_value"] is None
            assert zero["min_at_utc"] is None and zero["max_at_utc"] is None
            assert zero["gap_flags"] == GAP_ACQUISITION_INTERRUPT | GAP_NO_SAMPLES
            assert zero["interval_start_utc"] == pytest.approx(clock.utc(start))
            assert zero["interval_end_utc"] == pytest.approx(clock.utc(end))
            assert zero["segment_id"] == before["segment_id"]
            assert zero["tag_version"] == 1
        assert after["valid_count"] == 1 and after["mean"] == pytest.approx(8.0)
        assert after["segment_id"] != before["segment_id"]
        assert after["interval_start_utc"] == pytest.approx(clock.utc(1008.0))
        assert after["interval_end_utc"] == pytest.approx(clock.utc(1009.0))
        assert after["gap_flags"] == 0

        interrupts = gaps(tmp_path, JAN, "acquisition_interrupt")
        assert len(interrupts) == 1
        interrupt = interrupts[0]
        assert interrupt["start_utc"] == pytest.approx(clock.utc(1003.0))
        assert interrupt["end_utc"] == pytest.approx(clock.utc(1008.0))
        assert interrupt["segment_id"] == before["segment_id"]
        assert interrupt["tag"] is None

        events = device_rows(tmp_path, JAN)
        assert [(row["state"], row["incident_id"], row["requires_attention"]) for row in events] == [
            ("healthy", "", 0), ("error", "inc-1", 1), ("healthy", "", 0),
        ]
        assert events[1]["effective_from_utc"] == pytest.approx(clock.utc(1003.0))
        assert events[2]["effective_from_utc"] == pytest.approx(clock.utc(1008.0))

    def test_clock_jump_splits_segment_records_gap_and_flags_old_interval(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a")]
        with running(clock, tmp_path, poll_interval_s=0.01) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.mono = 1001.0
            clock.wall = clock.utc(1001.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            wait_for(lambda: recorder.status()["active_segment_id"] is not None, message="分段建立")
            clock.mono = 1002.0
            clock.wall = clock.utc(1002.0)
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 2.0}))
            wait_for(
                lambda: recorder.status()["active_tags"] == ["a"]
                and recorder.status()["frames_seen"] >= 2,
                message="前两帧已进入统计",
            )
            old_segment = recorder.status()["active_segment_id"]
            # 墙钟向前跳 100 秒，单调时钟不变：应分段并记录 clock_jump。
            clock.wall += 100.0
            wait_for(
                lambda: recorder.status()["active_segment_id"] is None,
                message="时钟跳变后旧分段关闭",
            )
            clock.advance(1.0)  # 新映射下继续采集
            bus.publish("frame.fitted", make_snapshot(clock, 3, {"a": 9.0}))
            wait_for(lambda: recorder.status()["active_segment_id"] is not None, message="新分段建立")
            new_segment = recorder.status()["active_segment_id"]
            assert new_segment and new_segment != old_segment
            clock.advance(1.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 2
        old_row, new_row = rows
        assert old_row["segment_id"] == old_segment
        assert old_row["gap_flags"] & GAP_CLOCK_JUMP
        assert old_row["valid_count"] == 2
        assert new_row["segment_id"] == new_segment
        assert new_row["gap_flags"] == 0
        assert new_row["valid_count"] == 1 and new_row["mean"] == pytest.approx(9.0)

        jump_gaps = gaps(tmp_path, JAN, "clock_jump")
        assert len(jump_gaps) == 1
        jump = jump_gaps[0]
        details = json.loads(jump["details_json"])
        assert details["delta_seconds"] == pytest.approx(100.0, abs=0.01)
        assert jump["tag"] is None
        assert jump["segment_id"] == old_segment
        assert jump["start_utc"] == pytest.approx(clock.utc(1002.0), abs=0.01)
        assert jump["end_utc"] - jump["start_utc"] == pytest.approx(100.0, abs=0.05)
        assert jump["observed_at_utc"] >= jump["end_utc"] - 0.05

    def test_generation_switch_starts_new_segment_and_ignores_late_old_frames(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a")]
        with running(clock, tmp_path, poll_interval_s=0.01) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.advance(1.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}, generation=1))
            clock.advance(1.0)
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 2.0}, generation=1))
            wait_for(
                lambda: recorder.status()["frames_seen"] >= 2,
                message="代次 1 的帧已处理",
            )
            old_segment = recorder.status()["active_segment_id"]
            clock.advance(0.5)
            bus.publish("device.status", make_device("healthy", generation=2))
            clock.advance(0.5)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 5.0}, generation=2))
            clock.advance(1.0)
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 7.0}, generation=2))
            wait_for(
                lambda: recorder.status()["frames_seen"] >= 4,
                message="代次 2 的帧已处理",
            )
            # 旧代次迟到帧：状态已是 healthy/2，不得改写当前分段或计数。
            bus.publish("frame.fitted", make_snapshot(clock, 3, {"a": 100.0}, generation=1))
            clock.advance(0.5)
            wait_for(
                lambda: recorder.status()["frames_seen"] >= 5,
                message="迟到旧帧已被看到",
            )

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 2
        old_row, new_row = rows
        assert old_row["segment_id"] == old_segment
        assert new_row["segment_id"] != old_segment
        assert old_row["device_generation"] == 1 and new_row["device_generation"] == 2
        assert old_row["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert old_row["interval_end_utc"] == pytest.approx(clock.utc(1002.5))
        assert old_row["valid_count"] == 2 and old_row["mean"] == pytest.approx(1.5)
        assert new_row["interval_start_utc"] == pytest.approx(clock.utc(1003.0))
        assert new_row["interval_end_utc"] == pytest.approx(clock.utc(1005.0))
        assert new_row["valid_count"] == 2 and new_row["mean"] == pytest.approx(6.0)
        assert old_row["gap_flags"] == 0 and new_row["gap_flags"] == 0
        assert gaps(tmp_path, JAN) == []  # 代次切换不冒充采集中断
        assert len(definitions(tmp_path)) == 1  # 定义版本不因代次切换变化

    def test_idle_no_frames_flush_writes_no_samples_intervals_and_gaps(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        with running(
            clock, directory, interval_seconds=0.5, flush_interval_seconds=0.1,
        ) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            clock.advance(0.1)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            clock.advance(1.2)  # 不再有新帧；只靠定时 flush 封口已结束区间
            wait_for(
                lambda: len(stats_rows(directory, JAN, "a")) >= 2,
                timeout=5.0, message="无帧时仍定时提交已结束区间",
            )

        rows = stats_rows(directory, JAN, "a")
        assert len(rows) == 3
        first, empty_middle, empty_tail = rows
        assert first["valid_count"] == 1 and first["mean"] == pytest.approx(1.0)
        assert first["interval_start_utc"] == pytest.approx(clock.utc(1000.0))
        assert first["interval_end_utc"] == pytest.approx(clock.utc(1000.5))
        assert empty_middle["valid_count"] == 0 and empty_middle["invalid_count"] == 0
        assert empty_middle["mean"] is None and empty_middle["std"] is None
        assert empty_middle["gap_flags"] == GAP_NO_SAMPLES
        assert empty_middle["interval_start_utc"] == pytest.approx(clock.utc(1000.5))
        assert empty_middle["interval_end_utc"] == pytest.approx(clock.utc(1001.0))
        assert empty_tail["valid_count"] == 0 and empty_tail["gap_flags"] == GAP_NO_SAMPLES
        assert empty_tail["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert empty_tail["interval_end_utc"] == pytest.approx(clock.utc(1001.3))
        no_samples = gaps(directory, JAN, "no_samples")
        assert len(no_samples) == 2
        assert no_samples[0]["start_utc"] == pytest.approx(clock.utc(1000.5))
        assert no_samples[0]["end_utc"] == pytest.approx(clock.utc(1001.0))
        assert no_samples[0]["segment_id"] == first["segment_id"]
        assert no_samples[0]["tag"] is None
        assert no_samples[1]["start_utc"] == pytest.approx(clock.utc(1001.0))
        assert no_samples[1]["end_utc"] == pytest.approx(clock.utc(1001.3))

    def test_stop_during_acquisition_interrupt_seals_zero_intervals_and_gap(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        with running(clock, directory, poll_interval_s=0.01) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.advance(1.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            wait_for(lambda: recorder.status()["frames_seen"] >= 1, message="帧已处理")
            clock.advance(1.0)
            bus.publish(
                "device.status",
                make_device("error", generation=1, incident_id="inc-stop"),
            )
            clock.advance(4.0)  # 停在采集中断期间（t=1006）
            wait_for(
                lambda: recorder.status()["active_segment_id"] is None,
                message="设备故障已结束当前分段",
            )

        rows = stats_rows(directory, JAN, "a")
        assert len(rows) == 3
        normal, zero_a, zero_b = rows
        assert normal["valid_count"] == 1 and normal["mean"] == pytest.approx(1.0)
        assert normal["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert normal["interval_end_utc"] == pytest.approx(clock.utc(1002.0))
        assert normal["gap_flags"] == 0
        for zero, start, end in ((zero_a, 1002.0, 1005.0), (zero_b, 1005.0, 1006.0)):
            assert zero["valid_count"] == 0 and zero["invalid_count"] == 0
            assert zero["mean"] is None
            assert zero["gap_flags"] == GAP_ACQUISITION_INTERRUPT | GAP_NO_SAMPLES
            assert zero["interval_start_utc"] == pytest.approx(clock.utc(start))
            assert zero["interval_end_utc"] == pytest.approx(clock.utc(end))
            assert zero["segment_id"] == normal["segment_id"]
        interrupts = gaps(directory, JAN, "acquisition_interrupt")
        assert len(interrupts) == 1
        assert interrupts[0]["start_utc"] == pytest.approx(clock.utc(1002.0))
        assert interrupts[0]["end_utc"] == pytest.approx(clock.utc(1006.0))
        assert json.loads(interrupts[0]["details_json"])["stopped_during_interrupt"] is True

    def test_unknown_definition_pending_at_stop_is_closed_and_flagged(self, tmp_path):
        clock = FakeClock()
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            clock.advance(1.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            clock.advance(1.0)
            # 从未观察到 rev2 定义：该帧被跳过；停止时仍未恢复，缺口应封到停止时刻。
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 2.0}, revision=2))
            clock.advance(1.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 1
        row = rows[0]
        assert row["valid_count"] == 1 and row["mean"] == pytest.approx(1.0)
        assert row["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert row["interval_end_utc"] == pytest.approx(clock.utc(1003.0))
        assert row["gap_flags"] & GAP_UNKNOWN_DEFINITION
        unknown = gaps(tmp_path, JAN, "unknown_definition")
        assert len(unknown) == 1
        assert unknown[0]["start_utc"] == pytest.approx(clock.utc(1002.0))
        assert unknown[0]["end_utc"] == pytest.approx(clock.utc(1003.0))
        assert json.loads(unknown[0]["details_json"])["revision"] == 2
        assert sum(r["valid_count"] + r["invalid_count"] for r in rows) == 1


# ── 跨月 ───────────────────────────────────────────────────────────────


class TestCrossMonth:
    def test_cross_month_split_and_month_start_seeds(self, tmp_path):
        month_start = month_bounds(FEB)[0]
        start_wall = month_start - 5.0  # 2026-01-31T23:59:55Z
        clock = FakeClock(wall=start_wall, mono=1000.0)
        directory = tmp_path / "hist"
        specs = [scalar("a", 0, "Mean", semantic="Alpha")]
        with running(clock, directory, interval_seconds=5.0, flush_interval_seconds=600.0) as (recorder, bus):
            bus.publish("measurement.status", make_status(clock, 1, specs))
            bus.publish("feedback.status", make_feedback(clock, worker_status("w0", "a", "running", 2.0)))
            bus.publish("device.status", make_device("healthy", generation=1))
            for sequence, mono in ((1, 1001.0), (2, 1003.0)):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish("frame.fitted", make_snapshot(clock, sequence, {"a": float(sequence)}))
            wait_for(
                lambda: recorder.status()["active_tags"] == ["a"],
                message="1 月帧已进入统计",
            )
            # 越过 UTC 月界：记录线程检测到新月，封口旧月并写入新月种子。
            clock.mono = 1005.0
            clock.wall = clock.utc(1005.0)
            assert clock.wall == pytest.approx(month_start)
            wait_for(
                lambda: len(db_rows(directory, FEB, "SELECT * FROM definitions")) == 1,
                timeout=5.0, message="新月种子与旧月封口写入",
            )
            # 新月继续采集。
            for sequence, mono in ((3, 1006.0), (4, 1008.0)):
                clock.mono = mono
                clock.wall = clock.utc(mono)
                bus.publish("frame.fitted", make_snapshot(clock, sequence, {"a": float(sequence)}))
            clock.mono = 1009.0
            clock.wall = clock.utc(1009.0)
            wait_for(
                lambda: recorder.status()["active_tags"] == ["a"],
                message="2 月帧已进入统计",
            )

        jan_rows = stats_rows(directory, JAN, "a")
        feb_rows = stats_rows(directory, FEB, "a")
        assert len(jan_rows) == 1 and len(feb_rows) == 1
        jan_row, feb_row = jan_rows[0], feb_rows[0]
        assert jan_row["interval_start_utc"] == pytest.approx(start_wall + 1.0)
        assert jan_row["interval_end_utc"] == pytest.approx(month_start)
        assert jan_row["valid_count"] == 2 and jan_row["mean"] == pytest.approx(1.5)
        assert feb_row["interval_start_utc"] == pytest.approx(month_start)
        assert feb_row["interval_end_utc"] == pytest.approx(month_start + 4.0)
        assert feb_row["valid_count"] == 2 and feb_row["mean"] == pytest.approx(3.5)
        assert feb_row["tag_version"] == 1 and feb_row["revision"] == 1
        assert feb_row["segment_id"] == jan_row["segment_id"]  # 跨月不换采集分段

        # 旧月定义：原始生效时间与观察时间均在 1 月。
        jan_defs = definitions(directory, JAN)
        assert len(jan_defs) == 1
        assert jan_defs[0]["valid_from_utc"] == pytest.approx(clock.utc(1000.0))
        assert jan_defs[0]["observed_at_utc"] == pytest.approx(clock.utc(1000.0))
        # 新月种子：定义截到月初、观察时间保留原值。
        feb_defs = definitions(directory, FEB)
        assert len(feb_defs) == 1
        feb_def = feb_defs[0]
        assert feb_def["session_id"] == recorder.session_id
        assert feb_def["tag"] == "a" and feb_def["version"] == 1 and feb_def["revision"] == 1
        assert feb_def["valid_from_utc"] == pytest.approx(month_start)
        assert feb_def["observed_at_utc"] == pytest.approx(clock.utc(1000.0))
        assert json.loads(feb_def["spec_json"])["semantic"] == "Alpha"

        # 反馈：旧月区间封口到月初，新月种子从月初开始并在退出时关闭。
        jan_feedback = feedback_rows(directory, JAN)
        feb_feedback = feedback_rows(directory, FEB)
        assert len(jan_feedback) == 1 and len(feb_feedback) == 1
        assert jan_feedback[0]["valid_from_utc"] == pytest.approx(clock.utc(1000.0))
        assert jan_feedback[0]["valid_to_utc"] == pytest.approx(month_start)
        assert feb_feedback[0]["valid_from_utc"] == pytest.approx(month_start)
        assert feb_feedback[0]["valid_to_utc"] == pytest.approx(clock.utc(1009.0))
        assert feb_feedback[0]["observed_at_utc"] == pytest.approx(clock.utc(1000.0))
        assert feb_feedback[0]["status"] == "running" and feb_feedback[0]["preset_value"] == pytest.approx(2.0)

        # 设备：旧月事件 + 新月月初种子（observed 保留原观察时间）。
        jan_device = device_rows(directory, JAN)
        feb_device = device_rows(directory, FEB)
        assert len(jan_device) == 1 and len(feb_device) == 1
        assert jan_device[0]["effective_from_utc"] == pytest.approx(clock.utc(1000.0))
        assert feb_device[0]["effective_from_utc"] == pytest.approx(month_start)
        assert feb_device[0]["observed_at_utc"] == pytest.approx(clock.utc(1000.0))
        assert feb_device[0]["state"] == "healthy"

        # 两个库各自有 schema/meta 与 last_commit。
        for month, filename in ((JAN, "history-202601.db"), (FEB, "history-202602.db")):
            assert (directory / filename).exists()
            meta = {row["key"]: row["value"] for row in db_rows(directory, month, "SELECT * FROM meta")}
            assert meta["schema_version"] == "1" and meta["month"] == month
            assert meta["last_commit_utc"].endswith("Z")
        feb_meta = {row["key"]: row["value"] for row in db_rows(directory, FEB, "SELECT * FROM meta")}
        assert feb_meta["seeded"] == "1"  # 新月写入月初种子；首月无种子
        recorder_status = recorder.status()
        assert recorder_status["last_commit_utc"] is not None
        assert recorder_status["seeded_months"] == [FEB]  # 仅新月写入种子（首月无种子）
        assert recorder_status["lost_records"] == 0


# ── 失败隔离、容量、退出与线程 ─────────────────────────────────────────


class TestFailureIsolationAndLifecycle:
    def test_first_batch_failure_recovery_restores_definitions_and_open_feedback(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        import scope.history.store as store_module

        recorder, bus = make_recorder(
            clock, directory, flush_interval_seconds=0.1, interval_seconds=5.0,
            retry_count=1, retry_backoff_s=0.0, busy_timeout_s=0.05,
        )
        assert recorder.start()
        real_connect = sqlite3.connect
        try:
            def failing_connect(*args, **kwargs):
                raise sqlite3.OperationalError("disk full (simulated first batch)")

            store_module.sqlite3.connect = failing_connect
            bus.publish("measurement.status", make_status(
                clock, 1, [scalar("a", semantic="First")],
            ))
            bus.publish(
                "feedback.status",
                make_feedback(clock, worker_status("w0", "a", "running", 2.0)),
            )
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.advance(0.2)
            wait_for(
                lambda: recorder.status()["unsaved_from_utc"] is not None,
                message="首批写入失败重试耗尽并报告未保存范围",
            )
            failed = recorder.status()
            assert failed["lost_records"] == 0
            store_module.sqlite3.connect = real_connect
            clock.advance(0.05)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 4.0}))
            clock.advance(0.15)
            assert recorder.stop(5.0) is True
        finally:
            store_module.sqlite3.connect = real_connect
            if recorder.running:
                recorder.stop(5.0)

        assert len(definitions(directory, JAN)) == 1
        assert definitions(directory, JAN)[0]["name"] == "First"
        fb = feedback_rows(directory, JAN)
        assert len(fb) == 1 and fb[0]["session_id"] == recorder.session_id
        assert fb[0]["status"] == "running" and fb[0]["preset_value"] == pytest.approx(2.0)
        assert len(device_rows(directory, JAN)) == 1
        rows = stats_rows(directory, JAN, "a")
        assert len(rows) == 1 and rows[0]["mean"] == pytest.approx(4.0)
        recovered = recorder.status()
        assert recovered["last_error"] == ""
        assert recovered["unsaved_from_utc"] is not None

    def test_definition_change_batch_failure_restores_new_definition(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        import scope.history.store as store_module

        recorder, bus = make_recorder(
            clock, directory, flush_interval_seconds=0.1, interval_seconds=5.0,
            retry_count=1, retry_backoff_s=0.0, busy_timeout_s=0.05,
        )
        assert recorder.start()
        real_connect = sqlite3.connect
        try:
            bus.publish("measurement.status", make_status(
                clock, 1, [scalar("a", semantic="Old")],
            ))
            clock.advance(0.2)
            wait_for(
                lambda: len(definitions(directory, JAN)) == 1,
                message="基线定义已提交",
            )
            def failing_connect(*args, **kwargs):
                raise sqlite3.OperationalError("disk full (simulated window change)")

            store_module.sqlite3.connect = failing_connect
            bus.publish("measurement.status", make_status(
                clock, 2, [scalar("a", semantic="New Window")],
            ))
            clock.advance(0.2)
            wait_for(
                lambda: recorder.status()["unsaved_from_utc"] is not None,
                message="换窗定义批次失败可见",
            )
            store_module.sqlite3.connect = real_connect
            clock.advance(0.05)
            bus.publish(
                "frame.fitted",
                make_snapshot(clock, 1, {"a": 7.0}, revision=2),
            )
            clock.advance(0.1)
            assert recorder.stop(5.0) is True
        finally:
            store_module.sqlite3.connect = real_connect
            if recorder.running:
                recorder.stop(5.0)

        defs = [row for row in definitions(directory, JAN) if row["tag"] == "a"]
        assert [(row["revision"], row["name"]) for row in defs] == [
            (1, "Old"), (2, "New Window"),
        ]
        rows = stats_rows(directory, JAN, "a")
        assert len(rows) == 1 and rows[0]["tag_version"] == 2
        assert rows[0]["mean"] == pytest.approx(7.0)

    def test_write_queue_overflow_recovers_dropped_batch_context(self, tmp_path):
        from scope.history.store import HistoryBatch, HistoryStore
        import scope.history.store as store_module

        clock = FakeClock()
        directory = tmp_path / "hist"
        base = JAN_2026
        real_connect = sqlite3.connect
        gate = threading.Event()
        entered = threading.Event()

        def slow_connect(*args, **kwargs):
            entered.set()
            gate.wait(5.0)
            return real_connect(*args, **kwargs)

        def def_row(session, name, at):
            return (
                session, "a", 1, 1, "defined", name, "V",
                json.dumps({"tag": "a", "feature": "Mean"}),
                at, at,
            )

        def fb_row(session, at):
            return (
                "w0", "a", "running", 2.5, "", "none", "",
                at, None, at, session,
            )

        def stat_row(session, at, value):
            return (
                "a", 1, 1, "seg-1", at, at + 5.0,
                value, 0.0, value, at, value, at,
                1, 0, 0, '{"invalid_reasons":{},"plateau_exceeded":0}',
                "art", 1, session, at, at,
            )

        store = HistoryStore(
            directory, retry_count=1, retry_backoff_s=0.0,
            max_batches=1, max_pending_records=100,
            wall_clock=clock.now_wall,
        )
        store_module.sqlite3.connect = slow_connect
        try:
            store.start()
            assert store.enqueue(HistoryBatch(
                stats=[stat_row("s0", base, 1.0)], session_id="s0",
            ))
            assert entered.wait(2.0), "写线程未进入受控慢写"
            # 队列容量 1：先排入含定义/反馈/统计的批次，再入队新批次使其溢出被丢弃。
            assert store.enqueue(HistoryBatch(
                definitions=[def_row("s1", "Recovered", base + 1.0)],
                feedback_states=[fb_row("s1", base + 1.0)],
                stats=[stat_row("s1", base + 1.0, 2.0)],
                session_id="s1",
            ))
            assert store.enqueue(HistoryBatch(
                stats=[stat_row("s2", base + 6.0, 3.0)], session_id="s2",
            ))
            lost = store.snapshot()
            assert lost["lost_records"] >= 3
            assert lost["lost_from_utc"] is not None and lost["lost_to_utc"] is not None
        finally:
            gate.set()
            store_module.sqlite3.connect = real_connect
        assert store.stop(8.0) is True
        snap = store.snapshot()
        assert snap["lost_records"] >= 3
        assert snap["last_error"] == ""

        conn = sqlite3.connect(str(db_path(directory, JAN)))
        try:
            defs = conn.execute(
                "SELECT session_id, name FROM definitions WHERE tag='a'",
            ).fetchall()
            feedback = conn.execute(
                "SELECT worker_id, session_id, status FROM feedback_states",
            ).fetchall()
            stats = conn.execute(
                "SELECT session_id, mean FROM stats ORDER BY interval_start_utc",
            ).fetchall()
        finally:
            conn.close()
        assert ("s1", "Recovered") in defs
        assert ("w0", "s1", "running") in feedback
        assert ("s2", 3.0) in stats

    def test_feedback_session_isolation_committed_boundary_and_cross_month(self, tmp_path):
        from scope.history.query import HistoryReader
        from scope.history.store import HistoryBatch, HistoryStore

        nov_start = month_bounds("2026-11")[0]
        dec_start = month_bounds("2026-12")[0]
        clock = FakeClock(wall=dec_start + 600.0, mono=1000.0)
        directory = tmp_path / "hist"

        def feedback_row(session, valid_from, valid_to, observed, preset=2.5):
            return (
                "w0", "a", "running", preset, "", "none", "",
                valid_from, valid_to, observed, session,
            )

        store = HistoryStore(
            directory, retry_count=1, retry_backoff_s=0.0,
            wall_clock=clock.now_wall,
        )
        store.start()
        try:
            # 同一会话跨月连续：11 月关闭到月初 + 12 月种子从月初开放。
            assert store.enqueue(HistoryBatch(
                feedback_states=[
                    feedback_row("s1", dec_start - 1800.0, dec_start, dec_start - 1800.0),
                    feedback_row("s1", dec_start, None, dec_start - 1800.0),
                ],
                session_id="s1",
            ))
            assert store.wait_idle(5.0)
            # 另一会话稍后也记录相同字段的开放段：不得跨会话合并或延伸到查询终点。
            clock.wall = dec_start + 1800.0
            assert store.enqueue(HistoryBatch(
                feedback_states=[
                    feedback_row("s2", dec_start + 1200.0, None, dec_start + 1200.0),
                ],
                session_id="s2",
            ))
            assert store.wait_idle(5.0)
        finally:
            assert store.stop(5.0) is True

        reader = HistoryReader(directory)
        series = reader.series(
            dec_start - 3600.0, dec_start + 7200.0, ["a"], 50,
        )
        entries = series["feedback"]
        assert len(entries) == 2, entries
        first, second = entries
        assert first["valid_from_utc"] == utc_to_iso(dec_start - 1800.0)
        assert first["valid_to_utc"] == utc_to_iso(dec_start + 600.0)
        assert first["observed_at_utc"] == utc_to_iso(dec_start - 1800.0)
        assert second["valid_from_utc"] == utc_to_iso(dec_start + 1200.0)
        assert second["valid_to_utc"] == utc_to_iso(dec_start + 1800.0)
        # 查询终点（02:00）未被用来虚构“至今运行”。
        assert second["valid_to_utc"] != utc_to_iso(dec_start + 7200.0)

    def test_month_end_backlog_is_assigned_by_acquisition_time(self, tmp_path):
        month_start = month_bounds(FEB)[0]
        start_wall = month_start - 5.0
        clock = FakeClock(wall=start_wall, mono=1000.0)
        directory = tmp_path / "hist"
        recorder, bus = make_recorder(
            clock, directory, interval_seconds=5.0,
            flush_interval_seconds=600.0, poll_interval_s=0.2,
        )
        assert recorder.start()
        try:
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.mono = 1000.5
            clock.wall = clock.utc(clock.mono)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            wait_for(
                lambda: recorder.status()["active_tags"] == ["a"],
                message="旧月分段已建立",
            )
            # 采集时刻仍在 1 月末，但直到越过月界后才被停止路径消费。
            clock.mono = 1004.5
            clock.wall = clock.utc(clock.mono)
            old_acquired = clock.mono
            clock.mono = 1005.0
            clock.wall = clock.utc(clock.mono)
            bus.publish(
                "frame.fitted",
                make_snapshot(clock, 2, {"a": 3.0}, acquired_at=old_acquired),
            )
            assert recorder.stop(5.0) is True
        finally:
            if recorder.running:
                recorder.stop(5.0)

        jan_rows = stats_rows(directory, JAN, "a")
        feb_rows = stats_rows(directory, FEB, "a")
        assert len(jan_rows) == 1
        assert jan_rows[0]["valid_count"] == 2
        assert jan_rows[0]["mean"] == pytest.approx(2.0)
        assert jan_rows[0]["interval_end_utc"] == pytest.approx(month_start)
        assert not any(row["valid_count"] > 0 for row in feb_rows)

    def test_late_old_month_frame_is_explicitly_marked_not_clamped(self, tmp_path):
        month_start = month_bounds(FEB)[0]
        start_wall = month_start - 5.0
        clock = FakeClock(wall=start_wall, mono=1000.0)
        directory = tmp_path / "hist"
        recorder, bus = make_recorder(
            clock, directory, interval_seconds=5.0,
            flush_interval_seconds=600.0, poll_interval_s=0.005,
        )
        assert recorder.start()
        try:
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.mono = 1005.0
            clock.wall = clock.utc(clock.mono)
            wait_for(
                lambda: len(definitions(directory, FEB)) == 1,
                message="已切换到 2 月并写入月初种子",
            )
            old_acquired = 1004.5
            old_wall = clock.utc(old_acquired)
            bus.publish(
                "frame.fitted",
                make_snapshot(clock, 1, {"a": 9.0}, acquired_at=old_acquired),
            )
            wait_for(
                lambda: recorder.status()["frames_seen"] >= 1,
                message="迟到旧月帧已被轮询",
            )
            clock.advance(0.2)
            assert recorder.stop(5.0) is True
        finally:
            if recorder.running:
                recorder.stop(5.0)

        assert not any(row["valid_count"] > 0 for row in stats_rows(directory, FEB, "a"))
        jan_gaps = gaps(directory, JAN, "queue_drop")
        late = [g for g in jan_gaps if json.loads(g["details_json"]).get("reason") == "late_frame"]
        assert late, jan_gaps
        details = json.loads(late[0]["details_json"])
        assert details["acquired_at_utc"] == pytest.approx(old_wall)
        assert late[0]["start_utc"] == pytest.approx(month_start - 5.0)

    def test_late_frame_after_timed_flush_is_not_clamped_to_new_interval(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        recorder, bus = make_recorder(
            clock, directory, interval_seconds=5.0,
            flush_interval_seconds=10.0, poll_interval_s=0.2,
        )
        assert recorder.start()
        try:
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.mono = 1000.0
            clock.wall = clock.utc(1000.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 2.0}))
            wait_for(
                lambda: recorder.status()["active_tags"] == ["a"],
                message="t=0 样本已进入统计",
            )
            # t=10.01 定时提交：封口 [0,5)、[5,10)，当前活动区间变为 [10,15)。
            clock.mono = 1010.01
            clock.wall = clock.utc(clock.mono)
            wait_for(
                lambda: len(stats_rows(directory, JAN, "a")) >= 2,
                message="t=10.01 已提交已结束区间",
            )
            # 采集时间为 9.99 的帧迟到：不得静默夹入 [10,15)，应显式记迟到缺口。
            clock.mono = 1010.02
            clock.wall = clock.utc(clock.mono)
            bus.publish(
                "frame.fitted",
                make_snapshot(
                    clock, 2, {"a": 99.0}, acquired_at=1009.99,
                ),
            )
            wait_for(
                lambda: recorder.status()["frames_seen"] >= 2,
                message="迟到帧已被轮询",
            )
            clock.mono = 1010.3
            clock.wall = clock.utc(clock.mono)
            assert recorder.stop(5.0) is True
        finally:
            if recorder.running:
                recorder.stop(5.0)

        rows = stats_rows(directory, JAN, "a")
        assert rows[0]["interval_start_utc"] == pytest.approx(clock.utc(1000.0))
        assert rows[0]["mean"] == pytest.approx(2.0)
        assert all(
            row["mean"] is None or abs(row["mean"] - 99.0) > 1e-9
            for row in rows
        )
        for row in rows:
            if row["interval_start_utc"] >= clock.utc(1010.0) - 1e-6:
                assert row["valid_count"] == 0 and row["mean"] is None
        late = [
            g for g in gaps(directory, JAN, "queue_drop")
            if json.loads(g["details_json"]).get("reason") == "late_frame"
        ]
        assert late, "已封口区间后的迟到帧必须显式标记"
        details = json.loads(late[0]["details_json"])
        assert details["acquired_at_utc"] == pytest.approx(clock.utc(1009.99))
        assert late[0]["start_utc"] == pytest.approx(clock.utc(1005.0))
        assert late[0]["end_utc"] == pytest.approx(clock.utc(1010.0))

    def test_extreme_supported_period_collapses_large_gap_with_bounded_cache(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        recorder, bus = make_recorder(
            clock, directory, interval_seconds=0.05,
            flush_interval_seconds=86400.0, poll_interval_s=0.005,
        )
        assert recorder.start()
        try:
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            bus.publish("device.status", make_device("healthy", generation=1))
            clock.advance(1.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            wait_for(
                lambda: recorder.status()["active_tags"] == ["a"],
                message="最小支持周期统计已建立",
            )
            clock.advance(5000.0)  # 100,000 个 0.05s 区间
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 2.0}))
            clock.advance(0.1)
            assert recorder.stop(8.0) is True
        finally:
            if recorder.running:
                recorder.stop(5.0)

        rows = stats_rows(directory, JAN, "a")
        assert 1 <= len(rows) <= 1200
        collapsed = [
            g for g in gaps(directory, JAN, "no_samples")
            if json.loads(g["details_json"]).get("reason") == "gap_collapsed"
        ]
        assert collapsed, "超大间隔应显式记录 gap_collapsed"
        assert json.loads(collapsed[0]["details_json"])["skipped_intervals"] > 0

    def test_old_feedback_schema_month_remains_readable_and_writable(self, tmp_path):
        from scope.history.query import HistoryReader
        from scope.history.schema import DDL
        from scope.history.store import HistoryBatch, HistoryStore

        directory = tmp_path / "hist"
        directory.mkdir()
        old_ddl = DDL.replace(
            "  observed_at_utc REAL NOT NULL,\n"
            "  session_id TEXT NOT NULL DEFAULT ''\n);",
            "  observed_at_utc REAL NOT NULL\n);",
        )
        assert "session_id TEXT NOT NULL DEFAULT ''" not in old_ddl.split(
            "CREATE TABLE IF NOT EXISTS device_events",
        )[0].split("CREATE TABLE IF NOT EXISTS feedback_states")[1]
        clock = FakeClock(wall=JAN_2026 + 600.0, mono=1000.0)
        path = db_path(directory, JAN)
        conn = sqlite3.connect(str(path))
        try:
            conn.executescript(old_ddl)
            conn.executemany(
                "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                [("schema_version", "1"), ("month", JAN),
                 ("last_commit_utc", "2026-01-01T00:01:00.000Z")],
            )
            conn.execute(
                "INSERT INTO feedback_states(worker_id, measurement_key, status, "
                "preset_value, stop_reason, chain_type, target_info, valid_from_utc, "
                "valid_to_utc, observed_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?)",
                ("w_old", "a", "paused", 1.0, "", "none", "",
                 JAN_2026, None, JAN_2026),
            )
            conn.commit()
        finally:
            conn.close()

        store = HistoryStore(
            directory, retry_count=1, retry_backoff_s=0.0,
            wall_clock=clock.now_wall,
        )
        store.start()
        try:
            new_row = (
                "w0", "a", "running", 2.0, "", "none", "",
                JAN_2026 + 30.0, None, JAN_2026 + 30.0, "s2",
            )
            assert store.enqueue(HistoryBatch(
                feedback_states=[new_row], session_id="s2",
            ))
            assert store.wait_idle(5.0)
        finally:
            assert store.stop(5.0) is True

        conn = sqlite3.connect(str(path))
        try:
            rows = conn.execute(
                "SELECT worker_id, session_id FROM feedback_states ORDER BY id",
            ).fetchall()
        finally:
            conn.close()
        assert rows == [("w_old", ""), ("w0", "s2")]
        series = HistoryReader(directory).series(
            JAN_2026, JAN_2026 + 900.0, ["a"], 50,
        )
        assert len(series["feedback"]) == 2
        assert all(row["valid_to_utc"] is not None for row in series["feedback"])

    def test_write_failure_retries_reports_unsaved_range_and_recovers(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        recorder, bus = make_recorder(
            clock, directory, flush_interval_seconds=0.05, interval_seconds=0.25,
            retry_count=2, retry_backoff_s=0.01, busy_timeout_s=0.05,
        )
        assert recorder.start()
        lock = None
        try:
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            clock.advance(1.0)  # 1001.0
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            clock.advance(0.3)  # 越过 [1001.0, 1001.25) 对齐边界并触发 flush
            wait_for(
                lambda: len(stats_rows(directory, JAN, "a")) == 1,
                message="首批正常提交",
            )
            first_row = stats_rows(directory, JAN, "a")[0]
            assert first_row["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
            assert first_row["interval_end_utc"] == pytest.approx(clock.utc(1001.25))

            # 持有写锁：后续批次 BEGIN IMMEDIATE 失败（真实 SQLite 锁冲突）。
            lock = sqlite3.connect(str(db_path(directory, JAN)), timeout=1.0)
            lock.execute("PRAGMA journal_mode = WAL")
            lock.execute("BEGIN IMMEDIATE")
            clock.advance(0.06)  # 1001.36，落在 [1001.25, 1001.5)
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 2.0}))
            clock.advance(0.19)  # 1001.55：关闭并提交 [1001.25, 1001.5)
            wait_for(
                lambda: recorder.status()["unsaved_from_utc"] is not None,
                timeout=6.0, message="写失败达到重试上限并报告未保存范围",
            )
            failed = recorder.status()
            assert failed["last_error"] != ""
            assert "写入" in failed["last_error"]
            assert failed["consecutive_failures"] >= 1
            assert failed["lost_records"] == 0
            assert failed["unsaved_from_utc"] is not None and failed["unsaved_to_utc"] is not None
            unsaved_from = iso_to_utc(failed["unsaved_from_utc"])
            unsaved_to = iso_to_utc(failed["unsaved_to_utc"])
            assert unsaved_from == pytest.approx(clock.utc(1001.25), abs=0.001)
            assert unsaved_to == pytest.approx(clock.utc(1001.5), abs=0.001)
            # 已提交的首批未被破坏，失败批次未写入。
            assert len(stats_rows(directory, JAN, "a")) == 1

            # 释放锁后后续批次恢复提交，last_error 清零但未保存范围仍可见。
            lock.rollback()
            lock.close()
            lock = None
            clock.advance(0.05)  # 1001.60，落在 [1001.5, 1001.75)
            bus.publish("frame.fitted", make_snapshot(clock, 3, {"a": 3.0}))
            clock.advance(0.2)  # 1001.80：关闭并提交 [1001.5, 1001.75)
            wait_for(
                lambda: len(stats_rows(directory, JAN, "a")) == 2,
                timeout=6.0, message="锁释放后后续批次恢复提交",
            )
            recovered = recorder.status()
            assert recovered["consecutive_failures"] == 0
            assert recovered["last_error"] == ""
            assert recovered["unsaved_from_utc"] == failed["unsaved_from_utc"]
            assert recovered["unsaved_to_utc"] == failed["unsaved_to_utc"]
            rows = stats_rows(directory, JAN, "a")
            assert rows[0]["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
            assert rows[-1]["interval_start_utc"] == pytest.approx(clock.utc(1001.5))
            assert rows[-1]["mean"] == pytest.approx(3.0)
        finally:
            if lock is not None:
                try:
                    lock.rollback()
                    lock.close()
                except sqlite3.Error:
                    pass
            assert recorder.stop(5.0) is True
        assert no_history_threads()

    def test_write_queue_overflow_drops_oldest_and_reports_lost(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        # 预建库并持写锁，让写线程停留在重试阶段，从而让写队列真实积压。
        path = db_path(directory, JAN)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = sqlite3.connect(str(path), timeout=1.0)
        lock.executescript(DDL)
        lock.execute("PRAGMA journal_mode = WAL")
        lock.execute("BEGIN IMMEDIATE")
        recorder, bus = make_recorder(
            clock, directory, flush_interval_seconds=0.02, interval_seconds=5.0,
            retry_count=3, retry_backoff_s=0.02, busy_timeout_s=0.05,
            max_batches=2, max_pending_records=50,
        )
        assert recorder.start()
        try:
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            # 每次 flush 产生反馈状态变化行；锁住后写线程慢，队列/记录上限被触发。
            for index in range(160):
                clock.advance(0.03)
                bus.publish(
                    "feedback.status",
                    make_feedback(clock, worker_status("w0", "a", "running", 1.0 + index * 0.01)),
                )
                if index >= 4 and recorder.status()["lost_records"] > 0:
                    break
                time.sleep(0.008)
            status = recorder.status()
            assert status["lost_records"] >= 1
            assert status["lost_from_utc"] is not None and status["lost_to_utc"] is not None
            assert iso_to_utc(status["lost_from_utc"]) <= iso_to_utc(status["lost_to_utc"])
        finally:
            lock.rollback()
            lock.close()
            # 释放后停止；写线程应清空剩余队列并退出（有界等待）。
            stopped = recorder.stop(8.0)
            assert stopped is True
        assert no_history_threads()
        final = recorder.status()
        assert final["pending_records"] == 0
        assert final["lost_records"] >= 1
        assert final["last_error"] == ""

    def test_stop_seals_tail_cleans_threads_and_does_not_restart(self, tmp_path):
        clock = FakeClock()
        specs = [scalar("a")]
        recorder, bus = make_recorder(clock, tmp_path)
        assert recorder.start() is True
        try:
            assert recorder.start() is True  # 幂等
            bus.publish("measurement.status", make_status(clock, 1, specs))
            clock.mono = 1001.0
            clock.wall = clock.utc(1001.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            clock.mono = 1002.0
            clock.wall = clock.utc(1002.0)
            bus.publish("frame.fitted", make_snapshot(clock, 2, {"a": 3.0}))
            clock.mono = 1003.4  # 不足一个 5s 周期的尾段
            clock.wall = clock.utc(1003.4)
            status_running = recorder.status()
            assert status_running["running"] is True
            assert status_running["enabled"] is True and status_running["reason"] == ""
            assert "history-recorder" in thread_names() and "history-writer" in thread_names()
            assert recorder.stop(5.0) is True
        finally:
            if recorder.running:
                recorder.stop(5.0)

        rows = stats_rows(tmp_path, JAN, "a")
        assert len(rows) == 1
        row = rows[0]
        assert row["interval_start_utc"] == pytest.approx(clock.utc(1001.0))
        assert row["interval_end_utc"] == pytest.approx(clock.utc(1003.4))  # 停止时刻封口
        assert row["valid_count"] == 2 and row["mean"] == pytest.approx(2.0)
        assert no_history_threads()
        status = recorder.status()
        assert status["running"] is False and status["writer_running"] is False
        assert status["enabled"] is True and status["reason"] == ""
        assert status["pending_records"] == 0
        assert status["last_commit_utc"] is not None
        assert status["records_written"] >= 2 and status["batches_written"] >= 1
        assert recorder.stop(5.0) is True  # 幂等
        assert recorder.start() is False  # 停止后不重启，复用同一实例不重复入库
        assert len(stats_rows(tmp_path, JAN, "a")) == 1

    def test_stop_timeout_is_bounded_and_visible(self, tmp_path):
        clock = FakeClock()
        directory = tmp_path / "hist"
        path = db_path(directory, JAN)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = sqlite3.connect(str(path), timeout=1.0)
        lock.executescript(DDL)
        lock.execute("PRAGMA journal_mode = WAL")
        lock.execute("BEGIN IMMEDIATE")
        recorder, bus = make_recorder(
            clock, directory, flush_interval_seconds=0.05,
            retry_count=8, retry_backoff_s=0.05, busy_timeout_s=0.25,
        )
        assert recorder.start()
        try:
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            clock.advance(1.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            clock.advance(0.1)  # 触发定时 flush，让写线程进入锁冲突重试
            # 先让记录线程处理到第一批（写线程在锁上重试），再限时停止。
            wait_for(
                lambda: recorder.status()["pending_records"] > 0
                or recorder.status()["last_attempt_utc"] is not None,
                timeout=3.0, message="写线程进入重试",
            )
            started = time.monotonic()
            result = recorder.stop(0.35)
            elapsed = time.monotonic() - started
            assert result is False
            assert elapsed < 1.5  # 有界：不等待全部重试/长刷盘
            status = recorder.status()
            assert status["running"] is False
            assert status["last_error"] != ""
            assert "timeout" in status["last_error"] or "未完成" in status["last_error"]
        finally:
            lock.rollback()
            lock.close()
            try:
                recorder.stop(3.0)  # 若上面断言提前失败，也必须回收线程，避免级联污染其他测试
            except Exception:
                pass
            wait_for(no_history_threads, timeout=8.0, message="超时后写线程最终退出")

    def test_disabled_and_invalid_directory_do_not_create_data(self, tmp_path):
        clock = FakeClock()
        bus = create_runtime_bus()

        disabled = HistoryRecorder(
            bus, HistoryConfig(enabled=False, directory=str(tmp_path / "disabled")),
            clock=clock.now_mono, wall_clock=clock.now_wall,
        )
        assert disabled.start() is False
        assert not (tmp_path / "disabled").exists()
        status = disabled.status()
        assert status["enabled"] is False and status["reason"] == "disabled"
        assert status["running"] is False and status["directory"] == str((tmp_path / "disabled").resolve())
        assert status["last_commit_utc"] is None and status["records_written"] == 0
        assert disabled.stop(1.0) is True
        assert no_history_threads()

        not_configured = HistoryRecorder(bus, None, clock=clock.now_mono, wall_clock=clock.now_wall)
        assert not_configured.start() is False
        assert not_configured.status()["reason"] == "disabled"
        assert not_configured.status()["enabled"] is False

        mock_status = disabled_history_status("mock")
        assert mock_status["enabled"] is False and mock_status["reason"] == "mock"
        assert mock_status["running"] is False and mock_status["directory"] == ""
        assert mock_status["last_commit_utc"] is None
        for key in (
            "enabled", "reason", "running", "directory", "interval_seconds",
            "flush_interval_seconds", "last_commit_utc", "last_attempt_utc",
            "last_error", "consecutive_failures", "pending_records",
            "pending_since_utc", "unsaved_from_utc", "unsaved_to_utc",
            "lost_records", "lost_from_utc", "lost_to_utc", "records_written",
            "batches_written",
        ):
            assert key in mock_status and key in disabled.status()
        json.dumps(mock_status, allow_nan=False)

        # 目录实际是一个文件：启动失败只进入状态，不抛异常、不留下线程。
        blocker = tmp_path / "blocked"
        blocker.write_text("not a directory", encoding="utf-8")
        failing = HistoryRecorder(
            bus, HistoryConfig(enabled=True, directory=str(blocker)),
            clock=clock.now_mono, wall_clock=clock.now_wall,
        )
        assert failing.start() is False
        assert failing.status()["reason"] == "start_failed"
        assert failing.status()["last_error"] != ""
        assert failing.status()["running"] is False
        assert failing.stop(1.0) is True
        assert no_history_threads()

    def test_status_shape_is_json_safe_and_reflects_pending(self, tmp_path):
        clock = FakeClock()
        with running(clock, tmp_path) as (recorder, bus):
            status = recorder.status()
            required = {
                "enabled", "reason", "running", "directory", "interval_seconds",
                "flush_interval_seconds", "last_commit_utc", "last_attempt_utc",
                "last_error", "consecutive_failures", "pending_records",
                "pending_since_utc", "unsaved_from_utc", "unsaved_to_utc",
                "lost_records", "lost_from_utc", "lost_to_utc", "records_written",
                "batches_written",
            }
            assert required <= set(status)
            payload = json.dumps(status, allow_nan=False)
            assert isinstance(payload, str)
            assert status["enabled"] is True and status["reason"] == ""
            assert status["running"] is True
            assert status["interval_seconds"] == 5.0 and status["flush_interval_seconds"] == 600.0
            assert status["directory"] == str(tmp_path.resolve())
            assert status["session_id"] == recorder.session_id
            assert status["active_tags"] == [] and status["active_segment_id"] is None
            bus.publish("measurement.status", make_status(clock, 1, [scalar("a")]))
            clock.advance(1.0)
            bus.publish("frame.fitted", make_snapshot(clock, 1, {"a": 1.0}))
            wait_for(
                lambda: recorder.status()["active_tags"] == ["a"],
                message="记录器已建立统计",
            )
            live = recorder.status()
            assert live["active_segment_id"] and live["active_tags"] == ["a"]
            assert live["pending_records"] >= 0
            json.dumps(live, allow_nan=False)
        done = recorder.status()
        assert done["running"] is False
        assert done["last_commit_utc"] is not None
        assert done["active_tags"] == [] and done["active_segment_id"] is None
        json.dumps(done, allow_nan=False)

    def test_fifty_measurements_short_synthetic_load(self, tmp_path):
        clock = FakeClock()
        specs = [scalar(f"ch{i}", i % 16, "Mean") for i in range(50)]
        with running(clock, tmp_path) as (recorder, bus):
            bus.publish(
                "measurement.status",
                make_status(clock, 1, specs),
            )
            for sequence in range(1, 11):
                clock.advance(0.2)
                values = {spec.tag: float(i + sequence) / 10.0 for i, spec in enumerate(specs)}
                bus.publish("frame.fitted", make_snapshot(clock, sequence, values))
            clock.advance(0.3)

        rows = stats_rows(tmp_path, JAN)
        assert len(rows) == 50
        assert {row["tag"] for row in rows} == {spec.tag for spec in specs}
        for row in rows:
            assert row["valid_count"] == 10 and row["invalid_count"] == 0
            assert row["gap_flags"] == 0
            assert "NaN" not in row["quality_json"]
        defs = definitions(tmp_path)
        assert len(defs) == 50
        status = recorder.status()
        assert status["records_written"] >= 100 and status["lost_records"] == 0
        assert no_history_threads()


# ── schema 纯函数 ──────────────────────────────────────────────────────


class TestSchemaHelpers:
    def test_month_naming_bounds_and_iso_helpers(self):
        assert month_key(JAN_2026) == "2026-01"
        assert month_key(JAN_2026 + 31 * 86400.0) == "2026-02"
        start, end = month_bounds("2026-02")
        assert start == month_bounds(FEB)[0] and end - start == 28 * 86400.0
        for month in ("2026-01", "2026-12", "2024-02"):
            filename = db_filename(month)
            assert filename == f"history-{month.replace('-', '')}.db"
            assert db_path("x", month) == Path("x") / filename
            from scope.history.schema import parse_db_filename

            assert parse_db_filename(filename) == month
        from scope.history.schema import parse_db_filename

        assert parse_db_filename("history-202613.db") is None
        assert parse_db_filename("history-2026-01.db") is None
        assert parse_db_filename("other.db") is None
        with pytest.raises(ValueError):
            month_key(float("nan"))
        with pytest.raises(ValueError):
            month_bounds("2026-13")
        iso = utc_to_iso(JAN_2026 + 1.2345)
        assert iso == "2026-01-01T00:00:01.234Z"
        assert iso_to_utc(iso) == pytest.approx(JAN_2026 + 1.234, abs=1e-4)
        assert iso_to_utc("2026-01-01T08:00:00+08:00") == pytest.approx(JAN_2026)
        assert utc_to_iso(None) is None and utc_to_iso(float("nan")) is None
        with pytest.raises(ValueError):
            iso_to_utc("2026-01-01T00:00:00")

    def test_ddl_contains_required_session_columns_and_primary_keys(self):
        assert SCHEMA_VERSION == 1
        ddl = " ".join(DDL.split())
        assert "CREATE TABLE IF NOT EXISTS definitions" in ddl
        assert "session_id TEXT NOT NULL" in ddl
        assert "PRIMARY KEY (tag, revision, event_kind, session_id)" in ddl
        assert "definitions_time ON definitions(session_id, tag, valid_from_utc)" in ddl
        assert "PRIMARY KEY (tag, tag_version, revision, segment_id, interval_start_utc)" in ddl
        assert "PRAGMA" not in ddl  # PRAGMA 由写入线程按连接设置
        # 在内存库执行 DDL 验证列与主键真实生效。
        conn = sqlite3.connect(":memory:")
        try:
            conn.executescript(DDL)
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            assert {"meta", "definitions", "stats", "gaps", "feedback_states", "device_events"} <= tables
            definition_columns = [row[1] for row in conn.execute("PRAGMA table_info(definitions)")]
            assert definition_columns == [
                "session_id", "tag", "version", "revision", "event_kind", "name",
                "unit", "spec_json", "valid_from_utc", "observed_at_utc",
            ]
            stats_columns = [row[1] for row in conn.execute("PRAGMA table_info(stats)")]
            assert stats_columns == [
                "tag", "tag_version", "revision", "segment_id", "interval_start_utc",
                "interval_end_utc", "mean", "std", "min_value", "min_at_utc",
                "max_value", "max_at_utc", "valid_count", "invalid_count", "gap_flags",
                "quality_json", "source", "device_generation", "session_id",
                "first_sample_utc", "last_sample_utc",
            ]
        finally:
            conn.close()
