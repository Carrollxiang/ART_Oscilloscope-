"""
Phase 4 — ArtDevice 硬件适配层测试

因实际 ART 硬件未就绪, 使用 unittest.mock 模拟 artdaq (NI-DAQmx) 库。
测试覆盖:
  - open/close 生命周期
  - start/stop 采集
  - read_chunk 数据格式
  - configure 配置
  - Watchdog 接口 (ping/reset/restore_state)
  - 超时异常 → TimeoutError 转换
  - make_analysis_result 组装
"""

import numpy as np
import pytest
from unittest.mock import patch, MagicMock, PropertyMock


# ── Mock 辅助 ─────────────────────────────────────────────────

@pytest.fixture
def mock_artdaq():
    """
    创建 mock artdaq 模块, 替换真实 artdaq.Task。

    mock_task.read() 默认返回 4 通道 × 100 样本的 float64 数据。
    """
    with patch.dict('sys.modules', {'artdaq': MagicMock()}):

        # 创建 mock 常量
        import sys
        from types import ModuleType

        # 构造 mock artdaq 模块树
        mock_artdaq_mod = ModuleType('artdaq')
        mock_artdaq_mod.Task = MagicMock()

        # Mock 常量
        mock_constants = ModuleType('artdaq.constants')
        mock_constants.AcquisitionType = MagicMock()
        mock_constants.AcquisitionType.FINITE = "finite"
        mock_constants.AcquisitionType.CONTINUOUS = "continuous"
        mock_constants.TerminalConfiguration = MagicMock()
        mock_constants.TerminalConfiguration.DEFAULT = -1
        mock_constants.TerminalConfiguration.RSE = 10083
        mock_constants.TerminalConfiguration.NRSE = 10078
        mock_constants.TerminalConfiguration.DIFFERENTIAL = 10106
        mock_constants.TerminalConfiguration.PSEUDODIFFERENTIAL = 12529
        mock_constants.Slope = MagicMock()
        mock_constants.Slope.RISING = 10280
        mock_constants.Slope.FALLING = 10171
        mock_constants.Edge = MagicMock()
        mock_constants.Edge.RISING = 10280
        mock_constants.Edge.FALLING = 10171
        mock_constants.WAIT_INFINITELY = -1.0

        sys.modules['artdaq.constants'] = mock_constants

        # 常量的快捷引用 — art_device.py 通过 self._xxx 访问
        mock_artdaq_mod.constants = mock_constants

        # Mock Task 实例
        mock_task = MagicMock()
        mock_task.ai_channels = MagicMock()
        mock_task.timing = MagicMock()
        mock_task.triggers = MagicMock()
        mock_task.triggers.start_trigger = MagicMock()

        # mock_task.read 默认返回 4 通道正弦波数据
        def default_read(number_of_samples_per_channel=100, timeout=5.0):
            t = np.linspace(0, 0.01, number_of_samples_per_channel)
            ch1 = np.sin(2 * np.pi * 1000 * t)          # CH1: 1kHz 正弦
            ch2 = np.sign(np.sin(2 * np.pi * 500 * t))   # CH2: 500Hz 方波
            ch3 = np.zeros(number_of_samples_per_channel) # CH3: 零
            ch4 = np.random.normal(0, 0.1, number_of_samples_per_channel)  # CH4: 噪声
            return [ch1.tolist(), ch2.tolist(), ch3.tolist(), ch4.tolist()]

        mock_task.read = MagicMock(side_effect=default_read)
        mock_artdaq_mod.Task.return_value = mock_task

        sys.modules['artdaq'] = mock_artdaq_mod

        yield mock_artdaq_mod, mock_task


@pytest.fixture
def device(mock_artdaq):
    """创建 ArtDevice 实例 (已 open)。"""
    from scope.hardware.art_device import ArtDevice
    dev = ArtDevice(
        device_name="Dev42",
        ai_channels="ai0:3",
        trigger_source="ai1",
        terminal_config="NRSE",
        min_val=-10.0,
        max_val=10.0,
    )
    assert dev.open(), "ArtDevice open() 应返回 True"
    try:
        yield dev
    finally:
        dev.close()


# ── open/close ────────────────────────────────────────────────

class TestArtDeviceLifecycle:
    def test_open_success(self, mock_artdaq):
        from scope.hardware.art_device import ArtDevice
        dev = ArtDevice()
        assert dev.open() is True
        dev.close()

    def test_open_fail_dll(self, monkeypatch):
        """导入失败保留原始异常，由管理器记录并管理一次重连。"""
        import sys
        from scope.hardware.art_device import ArtDevice
        monkeypatch.setitem(sys.modules, "artdaq", None)
        dev = ArtDevice()
        with pytest.raises(ImportError):
            dev.open()
        dev.close()


    def test_double_close(self, device):
        device.close()
        device.close()
        assert device._task is None and not device._running


# ── 采集生命周期 ──────────────────────────────────────────────

class TestArtDeviceAcquisition:

    def test_start_without_configure(self, device):
        """未 configure 就 start 应抛异常。"""
        with pytest.raises(RuntimeError, match="请先调用 configure"):
            device.start_acquisition()

    def test_read_after_start(self, device):
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=100)
        device.configure(config)
        device.start_acquisition()

        chunk = device.read_chunk()
        assert isinstance(chunk, np.ndarray)
        assert chunk.shape == (4, 100)  # 4 通道 × 100 样本
        assert chunk.dtype == np.float32
        device.stop_acquisition()

    def test_read_without_start(self, device):
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=100)
        device.configure(config)
        with pytest.raises(RuntimeError, match="采集未运行"):
            device.read_chunk()

    def test_read_returns_mock_data(self, device):
        """验证 mock 数据通过 read_chunk 正确返回。"""
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=500)
        device.configure(config)
        device.start_acquisition()

        chunk = device.read_chunk()
        # CH1 应是近似正弦波 (模拟)
        assert abs(np.max(chunk[0]) - 1.0) < 0.1
        assert abs(np.min(chunk[0]) + 1.0) < 0.1
        device.stop_acquisition()


# ── 配置 ──────────────────────────────────────────────────────

class TestArtDeviceConfig:
    def test_configure(self, device):
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=50000, record_length=1000)
        device.configure(config)
        assert device.get_config().sample_rate == 50000
        assert device.get_config().record_length == 1000

    def test_configure_channel_count(self, device):
        from scope.hardware import DeviceConfig
        config = DeviceConfig(channels_enabled=[0, 1])
        device.configure(config)
        assert len(device.get_config().channels_enabled) == 2


# ── Watchdog 接口 ─────────────────────────────────────────────

class TestArtDeviceWatchdog:
    def test_ping_success(self, device, mock_artdaq):
        """ping 应返回 True (mock 未设置异常)。"""
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=100)
        device.configure(config)
        device.start_acquisition()
        assert device.ping() is True
        device.stop_acquisition()

    def test_ping_failure(self, device, mock_artdaq):
        """task.read 抛异常时 ping 应返回 False。"""
        mock_artdaq_mod, mock_task = mock_artdaq
        mock_task.read.side_effect = RuntimeError("Device not found")
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=100)
        device.configure(config)
        device.start_acquisition()
        assert device.ping() is False
        device.stop_acquisition()


    def test_restore_state(self, device):
        """restore_state 应能重新启动采集。"""
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=100)
        device.configure(config)
        device.restore_state(config)
        chunk = device.read_chunk()
        assert chunk.shape[1] == 100
        device.stop_acquisition()

    def test_read_timeout(self, device, mock_artdaq, monkeypatch):
        """task.read 超时 → TimeoutError。"""
        mock_artdaq_mod, mock_task = mock_artdaq
        mock_task.read.side_effect = TimeoutError("timeout")
        monkeypatch.setattr(device, "_acquire_worker", lambda: None)
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=100)
        device.configure(config)
        device.start_acquisition()
        with pytest.raises(TimeoutError):
            device.read_chunk()
        device.stop_acquisition()


# ── make_analysis_result ──────────────────────────────────────

class TestArtDeviceAnalysisResult:
    """手动 read_chunk 测序号，用未触发 DONE 的 FINITE 防止后台并发取数。"""

    def test_make_analysis_result(self, device):
        """make_raw_frame() 能正确封装数据"""
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=500, acquisition_mode="finite")
        device.configure(config)
        device.start_acquisition()

        chunk = device.read_chunk()
        result = device.make_raw_frame(chunk)
        np.testing.assert_array_equal(result.data, chunk)

        assert result.sequence_num == 1
        assert result.n_channels == 4
        assert result.n_samples == 500
        assert result.sample_rate == 10000
        assert result.data.shape == (4, 500)

        device.stop_acquisition()

    def test_incremental_sequence(self, device):
        """每次 read_chunk → make_raw_frame 序号递增。"""
        from scope.hardware import DeviceConfig
        config = DeviceConfig(sample_rate=10000, record_length=100, acquisition_mode="finite")
        device.configure(config)
        device.start_acquisition()

        for i in range(1, 4):
            chunk = device.read_chunk()
            result = device.make_raw_frame(chunk)
            assert result.sequence_num == i

        device.stop_acquisition()


# ── rearm 失败恢复 / 资源清理 (v0.7.3) ─────────────────────────

class TestArtDeviceRecovery:
    """启动资源清理，以及正常 rearm 失败只报告一次。"""

    def test_start_failure_cleans_task(self, device, mock_artdaq):
        """start_acquisition 失败 → 已创建 Task 被清理 (无 -50103 泄漏)"""
        from scope.hardware import DeviceConfig
        _, mock_task = mock_artdaq
        config = DeviceConfig(sample_rate=10000, record_length=100)
        device.configure(config)
        mock_task.start.side_effect = RuntimeError("resource reserved")

        with pytest.raises(RuntimeError):
            device.start_acquisition()
        assert device._task is None, "失败后 Task 应被清理"
        assert device._running is False

    def test_rearm_failure_reports_once_without_local_retry(self, device, mock_artdaq, monkeypatch):
        from scope.hardware import DeviceConfig
        _, task = mock_artdaq
        monkeypatch.setattr(device, "_acquire_worker", lambda: None)
        device.configure(DeviceConfig())
        device.start_acquisition()
        task.start.side_effect = RuntimeError("resource reserved")
        events = []
        device.on_health_event = events.append
        device.rearm()
        device.rearm()
        assert task.start.call_count == 2  # 首次启动 + 失败的正常 rearm，恢复交给管理器
        assert not device._running and len(events) == 1
        assert events[0].state == "stopped" and "resource reserved" in events[0].details
        task.start.side_effect = None

    def test_successful_normal_rearm_does_not_report_recovery(self, device, mock_artdaq, monkeypatch):
        from scope.hardware import DeviceConfig
        monkeypatch.setattr(device, "_acquire_worker", lambda: None)
        device.configure(DeviceConfig(acquisition_mode="finite"))
        device.start_acquisition()
        events = []
        device.on_health_event = events.append
        device.rearm()
        assert device._running and not events


# ── 设备级重置 (ArtDAQ_ResetDevice) / 自动重连 (v0.7.5) ────────

def _install_mock_lib(monkeypatch, reset_ret=0):
    """在 mock artdaq 环境下安装 artdaq._lib.lib_importer 桩 (ArtDAQ_ResetDevice)。"""
    import sys
    import types
    from unittest.mock import MagicMock
    fake_lib = types.ModuleType("artdaq._lib")
    importer = MagicMock()
    importer.windll._library.ArtDAQ_ResetDevice.return_value = reset_ret
    fake_lib.lib_importer = importer
    monkeypatch.setitem(sys.modules, "artdaq._lib", fake_lib)
    return importer


class TestDeviceLevelReset:
    """reset() 应调用 DLL 的 ArtDAQ_ResetDevice (真正的设备级重置)"""

    def test_reset_calls_device_reset_api(self, device, monkeypatch):
        importer = _install_mock_lib(monkeypatch)
        assert device.reset() is True
        importer.windll._library.ArtDAQ_ResetDevice.assert_called_once_with(b"Dev42")

    def test_reset_failure_returns_false(self, device, monkeypatch):
        importer = _install_mock_lib(monkeypatch, reset_ret=1)
        assert device.reset() is False


# ── CONTINUOUS 模式 (v0.8): 一次性 Task + 软件触发帧化 ───────────

class TestContinuousMode:
    """CONTINUOUS 采集: 连续读取 + TriggerDetector 软件帧化"""

    def test_continuous_uses_continuous_timing(self, device, mock_artdaq):
        """acquisition_mode=continuous → cfg_samp_clk_timing 用 CONTINUOUS"""
        from scope.hardware import DeviceConfig
        _, mock_task = mock_artdaq
        config = DeviceConfig(
            sample_rate=10000, record_length=2000,
            acquisition_mode="continuous",
        )
        device.configure(config)
        device.start_acquisition()
        args, kwargs = mock_task.timing.cfg_samp_clk_timing.call_args
        assert kwargs.get("sample_mode") is device._AcquisitionType.CONTINUOUS
        # ART 驱动要求 samps_per_chan >= 2; 连续模式用作缓冲大小 (2 倍帧长)
        assert kwargs.get("samps_per_chan") == max(config.record_length * 4, 4096)
        device.stop_acquisition()

    def test_continuous_worker_produces_triggered_frames(self, device, mock_artdaq):
        """连续数据流 → 软件触发帧化 → 回调收到帧 (起点=沿)"""
        from unittest.mock import MagicMock
        from scope.hardware import DeviceConfig
        _, mock_task = mock_artdaq

        device._trigger_source = "ai12"  # 本例模拟 16 通道，其余用例默认 4 通道
        frame_len = 2000
        block = max(frame_len // 8, 1024)      # 1024 (与 _continuous_worker 一致)
        n_ch = 16
        total = 9000
        # ch12 方波: 0→1 上升沿在 0 和 4000 (电平 0.5)
        trig = np.zeros(total, dtype=np.float32)
        trig[0:2000] = 1.0
        trig[4000:6000] = 1.0
        data = np.zeros((n_ch, total), dtype=np.float32)
        data[12] = trig
        chunks = [data[:, s:s + block] for s in range(0, total, block)]

        calls = {"n": 0}
        def fake_read(number_of_samples_per_channel=None, timeout=None):
            if calls["n"] >= len(chunks):
                device._running = False        # 数据耗尽 → 停 worker
                raise RuntimeError("数据耗尽")
            c = chunks[calls["n"]]
            calls["n"] += 1
            return c.tolist()
        mock_task.read = MagicMock(side_effect=fake_read)

        config = DeviceConfig(
            sample_rate=10000, record_length=frame_len,
            acquisition_mode="continuous",
        )
        device.configure(config)
        received = []
        device.set_data_callback(lambda ch: received.append(device.make_raw_frame(ch)))
        device.start_acquisition()
        device._acquire_thread.join(timeout=10)

        assert len(received) == 2, f"应收到 2 帧 (沿在 0 与 4000), 实际 {len(received)}"
        assert [f.sequence_num for f in received] == [1, 2]
        for f in received:
            assert f.data.shape == (n_ch, frame_len), f"帧形状 {f.data.shape}"
        # 帧起点 = 沿: 第 0 帧从 trig[0]=1 开始, 第 1 帧从 trig[4000]=1 开始
        assert received[0].data[12, 0] == 1.0
        assert received[1].data[12, 0] == 1.0
        device.stop_acquisition()


def test_continuous_read_fault_drops_partial_frame_and_reports_recovery(device, monkeypatch):
    from scope.hardware import DeviceConfig
    device.configure(DeviceConfig(record_length=4, channels_enabled=[0]))
    device._trigger_level = 1.0
    parts = iter([np.array([[0, 2, 2]], dtype=np.float32), TimeoutError("read failed")])
    def read(_):
        part = next(parts)
        if isinstance(part, Exception):
            raise part
        return part
    read_mock = MagicMock(side_effect=read)
    monkeypatch.setattr(device, "_read_raw", read_mock)
    events, frames = [], []
    device.on_health_event = events.append
    device.set_data_callback(frames.append)
    device._running = True
    device._continuous_worker()
    assert read_mock.call_count == 2 and not frames and not device._running
    assert len(events) == 1 and events[0].state == "stopped"
    assert "read failed" in events[0].details

def test_finite_read_fault_revokes_output_until_good_read(device, monkeypatch):
    read = MagicMock(side_effect=TimeoutError("finite failed"))
    monkeypatch.setattr(device, "read_chunk", read)
    events = []
    device.on_health_event = events.append
    device._running = True
    device._done_event.set()
    device._finite_worker()
    assert read.call_count == 1 and not device._running
    assert len(events) == 1 and "finite failed" in events[0].details

def test_stop_prevents_rearm_from_restarting_task(device, mock_artdaq, monkeypatch):
    from scope.hardware import DeviceConfig
    _, task = mock_artdaq
    monkeypatch.setattr(device, "_acquire_worker", lambda: None)
    device.configure(DeviceConfig())
    device.start_acquisition()
    device.stop_acquisition()
    device.rearm()
    assert task.start.call_count == 1 and not device._running

def test_late_failure_after_stop_cannot_restart_task(device, mock_artdaq):
    _, task = mock_artdaq
    events = []
    device.on_health_event = events.append
    device.stop_acquisition()
    device._report_failure("late", RuntimeError("late failure"))
    assert not events
    task.start.assert_not_called()

def test_close_failure_keeps_task_handle_for_retry(device, mock_artdaq, monkeypatch):
    from scope.hardware import DeviceConfig

    _, task = mock_artdaq
    monkeypatch.setattr(device, "_acquire_worker", lambda: None)
    device.configure(DeviceConfig())
    device.start_acquisition()
    task.close.side_effect = [RuntimeError("busy"), None]
    with pytest.raises(RuntimeError, match="busy"):
        device.close()
    assert device._task is task
    device.close()
    assert device._task is None and task.close.call_count == 2


def test_nonzero_channel_range_uses_selected_ai_and_relative_trigger(mock_artdaq, monkeypatch):
    from scope.hardware import ArtDevice, DeviceConfig

    _, task = mock_artdaq
    dev = ArtDevice(ai_channels="ai4:5", trigger_source="ai5", read_timeout=1.5)
    monkeypatch.setattr(dev, "_acquire_worker", lambda: None)
    assert dev.open()
    dev.configure(DeviceConfig(channels_enabled=[4, 5]))
    try:
        dev.start_acquisition()
        calls = task.ai_channels.add_ai_voltage_chan.call_args_list
        assert [c.args[0] for c in calls] == ["Dev42/ai4", "Dev42/ai5"]
        assert dev._trigger_channel_index() == 1
        dev.read_chunk()
        assert task.read.call_args.kwargs["timeout"] == 1.5
    finally:
        dev.close()


def test_read_failure_survives_rearm_until_data_returns(device, monkeypatch):
    from scope.hardware import DeviceConfig
    device.configure(DeviceConfig(record_length=4, channels_enabled=[0]))
    read = MagicMock(side_effect=TimeoutError("persistent"))
    monkeypatch.setattr(device, "_read_raw", read)
    events = []
    device.on_health_event = events.append
    device._running = True
    device._continuous_worker()
    device._continuous_worker()
    assert read.call_count == 1 and len(events) == 1
    assert device._awaiting_read.is_set()

def test_finite_wait_does_not_read_before_done(device, monkeypatch):
    device.stream_progress = MagicMock()
    device._running = True
    checks = []

    def wait(timeout):
        checks.append(timeout)
        return len(checks) == 2

    def read():
        assert len(checks) == 2
        return np.ones((1, 2))

    monkeypatch.setattr(device._done_event, "wait", wait)
    monkeypatch.setattr(device, "read_chunk", read)
    monkeypatch.setattr(device, "rearm", device.stop_acquisition)
    health = []
    device.on_health_event = lambda ev: health.append(ev.state)
    device._finite_worker()
    assert not health and len(checks) == 2
    device.stream_progress.waiting_for_trigger.assert_called_once()


def test_unexpected_acquisition_exit_revokes_health_and_requests_reconnect(device, monkeypatch):
    device._running = True
    monkeypatch.setattr(device, "_continuous_worker", MagicMock(side_effect=RuntimeError("bad block")))
    events = []
    device.on_health_event = events.append
    device._acquire_worker()
    assert not device._running and [event.state for event in events] == ["stopped"]
    assert "bad block" in events[0].details

def test_empty_read_does_not_qualify_as_recovered(device, mock_artdaq):
    _, task = mock_artdaq
    device._task = task
    task.read.side_effect = lambda **kwargs: []
    with pytest.raises(RuntimeError, match="未读到有效"):
        device._read_raw(16)
    device.close()


@pytest.mark.parametrize("mode, trigger, reading, stalls", [
    ("continuous", "ai0", True, False),
    ("continuous", "", True, False),  # 连续模式始终在软件中寻找边沿
    ("continuous", "ai0", False, True),
    ("finite", "ai0", False, False),
    ("finite", "", False, True),
    ("finite", "ai0", True, True),
])
def test_watchdog_only_credits_expected_trigger_wait(mode, trigger, reading, stalls):
    from scope.hardware.stream_watchdog import StreamWatchdog
    from scope.runtime import ActiveConfig

    config = ActiveConfig("Dev42", "ai0", 10_000, 100, mode, read_timeout=1, trigger_source=trigger)
    now = 0.0
    progress = StreamWatchdog(config, lambda: now)
    for _ in range(10):
        now += 0.5
        if reading:
            progress.samples_read()
        else:
            progress.waiting_for_trigger()
    assert progress.expired() is stalls
    now += progress.timeout
    assert progress.expired()


@pytest.mark.parametrize("mode, rate, length, timeout, expected", [
    ("continuous", 100_000, 10, 0.1, 1.5),
    ("continuous", 128, 128, 1, 16),
    ("continuous", 1_000, 10_000, 5, 30),
    ("finite", 1_000, 1_000, 5, 6.5),
    ("finite", 1_000, 10_000, 5, 30),
])
def test_silence_timeout_budgets(mode, rate, length, timeout, expected):
    from scope.hardware.stream_watchdog import silence_timeout
    from scope.runtime import ActiveConfig

    cfg = ActiveConfig("Dev42", "ai0", rate, length, mode, read_timeout=timeout)
    assert silence_timeout(cfg) == expected


def test_silent_block_gap_discards_partial_trigger_frame(device, monkeypatch):
    from scope.hardware import DeviceConfig
    from scope.hardware.stream_watchdog import StreamWatchdog
    from scope.runtime import ActiveConfig

    now = 0.0
    cfg = ActiveConfig("Dev42", "ai0", 30000, 4, "continuous")
    device.stream_progress = StreamWatchdog(cfg, lambda: now)
    device.configure(DeviceConfig(record_length=4, channels_enabled=[0]))
    device._trigger_level = 1.0
    device._trigger_slope = "rising"
    monkeypatch.setattr(device, "_trigger_channel_index", lambda: 0)
    chunks = iter(([0, 2, 2], [0, 0], [0, 3, 3, 3, 3]))
    frames = []

    def read(_block):
        nonlocal now
        part = next(chunks, None)
        if part is None:
            device._running = False
            raise RuntimeError("test end")
        if len(part) == 2:
            now += device.stream_progress.timeout
        return np.array([part], dtype=np.float32)

    monkeypatch.setattr(device, "_read_raw", read)
    device.set_data_callback(frames.append)
    device._running = True
    device._continuous_worker()
    assert device.stream_progress.expired()
    assert len(frames) == 1
    np.testing.assert_array_equal(frames[0], [[3, 3, 3, 3]])
