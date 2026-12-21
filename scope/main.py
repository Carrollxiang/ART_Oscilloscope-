"""
数字示波器 — 主入口

模式:
  - 默认 (无参数)     → 连接 ART 硬件 (ArtDevice)
  - --mock / -m       → 模拟数据 (SimulatorDevice)，无硬件也可运行

采集生命周期由 ConfigWorker 和 DeviceManager 在专用线程管理。
"""

import argparse
import asyncio
import logging
import threading

from PyQt6.QtWidgets import QApplication

from scope.hardware import DeviceManager
from scope.io import FeedbackCommandWorker, FeedbackManager
from scope.ui import MainWindow
from scope.runtime import MeasurementConfigWorker, MeasurementProcessor, create_runtime_bus
from scope.runtime import RuntimeMetricsSnapshot
from scope.ui.ui_bridge import UIBridge
from scope.runtime.config_worker import ConfigWorker
from scope.config.settings import ConfigManager
from scope.io.feedback_rpyc_server import (
    FeedbackRpycServer, DEFAULT_RPYC_HOST, DEFAULT_RPYC_PORT,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("scope")

# 抑制 artdaq 原生库的重复日志（每帧都会触发）
logging.getLogger("artdaq").setLevel(logging.WARNING)


class ScopeApp:
    """装配示波器运行时，协调 UI 和后台服务启停。"""

    def __init__(
        self, mock: bool = False, rpyc_enabled: bool = True,
        rpyc_host: str = DEFAULT_RPYC_HOST, rpyc_port: int = DEFAULT_RPYC_PORT,
    ):
        self.main_win: MainWindow = None
        self._running = False
        self._async_loop = asyncio.new_event_loop()

        self._event_bus = create_runtime_bus()

        # MeasurementProcessor — 独立线程运行测量计算
        self._processor = MeasurementProcessor(self._event_bus, specs=[])
        self._measurement_config_worker = MeasurementConfigWorker(
            self._event_bus,
            self._processor,
        )

        # FeedbackManager — 内部持有 EventBus 订阅和分发协程
        # (Worker 通过 add_worker 添加)
        self.feedback_mgr = FeedbackManager(event_bus=self._event_bus)
        self._feedback_command_worker = FeedbackCommandWorker(
            self._event_bus,
            self.feedback_mgr,
        )
        self._feedback_control = self._feedback_command_worker.control
        self._rpyc_server = FeedbackRpycServer(
            self._feedback_control, self.feedback_mgr, self._async_loop,
            host=rpyc_host, port=rpyc_port,
        ) if rpyc_enabled else None

        self.device_manager = DeviceManager(self._event_bus, mock=mock)
        self._config_worker = ConfigWorker(self._event_bus, self.device_manager)
        self._ui_bridge = None

    def start(self):
        """先建立所有订阅，再启动异步服务和采集。"""
        self._running = True
        self.main_win = MainWindow(
            feedback_manager=self.feedback_mgr,
            async_loop=self._async_loop,
            event_bus=self._event_bus,
            feedback_control=self._feedback_control,
            config_control=self._config_worker.control,
            measurement_control=self._measurement_config_worker.control,
        )
        self._ui_bridge = UIBridge(self._event_bus)
        self.main_win.connect_ui_bridge(self._ui_bridge)
        self.main_win.showMaximized()
        self._processor.start()
        self._async_thread = threading.Thread(
            target=self._async_worker, daemon=True, name="async-worker",
        )
        self._async_thread.start()
        self._config_worker.start()
        self._auto_load_feedback_workers()

        from PyQt6.QtCore import QTimer
        QTimer.singleShot(2000, self._startup_rpyc_ping)

        logger.info("ScopeApp 已启动")

    def stop(self):
        """停止所有子系统，硬件清理由设备线程完成。"""
        if not self._running:
            return
        self._running = False
        self._config_worker.stop()

        # 先拒绝网络请求并完成待处理回执，再停止控制消费者和运行线程。
        if self._rpyc_server is not None:
            self._rpyc_server.stop()
        else:
            self._feedback_control.close()
        if self._ui_bridge is not None:
            self._ui_bridge.stop()

        self._measurement_config_worker.stop()
        self._processor.stop()

        # 停止 asyncio loop
        self._async_loop.call_soon_threadsafe(self._stop_async_runtime)
        if hasattr(self, "_async_thread"):
            self._async_thread.join(timeout=2.0)
            if self._async_thread.is_alive():
                logger.warning("反馈运行线程仍在完成退出")

        self._config_worker.join()
        logger.info("ScopeApp 已停止")

    def _stop_async_runtime(self):
        async def shutdown():
            self._feedback_command_worker.stop()
            await self.feedback_mgr.stop()
            current = asyncio.current_task()
            remaining = [t for t in asyncio.all_tasks() if t is not current]
            for task in remaining:
                task.cancel()
            await asyncio.gather(*remaining, return_exceptions=True)
            self._async_loop.stop()
        self._async_loop.create_task(shutdown())

    def _auto_load_feedback_workers(self):
        """启动时自动加载全部配置（channels + device + measurements + feedback_workers）。

        配置来源优先级:
          1. 用户目录配置 (~/.digital_scope/config.json)
          2. 项目默认配置 (config/default_config.json) — 用户配置不存在时回退
        反馈 Worker 段同样回退: 用户配置存在但无 feedback_workers 时,
        使用项目默认配置的 feedback_workers。
        """
        try:
            from pathlib import Path
            config_path = ConfigManager.default_filepath()
            if Path(config_path).exists():
                config = ConfigManager.load_json(config_path)
            else:
                # 回退: 用户配置不存在 → 项目默认配置
                config = ConfigManager.load_project_default_config()
                if config:
                    logger.info("用户配置不存在, 使用项目默认配置")
            if not config:
                return

            # 1. 通道配置（回填 UI）
            if 'channels' in config and hasattr(self.main_win, 'channel_panel'):
                self.main_win.channel_panel.set_config(config['channels'])

            # 2. 设备配置（回填 UI，不 apply 硬件 — 用户可能不在真实硬件环境）
            if 'device' in config and hasattr(self.main_win, 'device_panel'):
                self.main_win.device_panel.set_config(config['device'])

            # 3. 测量配置 — 关键！必须先加载测量项，反馈 Worker 才能匹配 measurement_key
            if 'measurements' in config and hasattr(self.main_win, 'measure_panel'):
                self.main_win.measure_panel.set_config(config['measurements'])
                logger.info("自动加载 %d 个测量项", len(config['measurements']))

            # 显式保存的空列表表示不加载任务。只有缺省字段才回退到项目配置。
            fw = (config["feedback_workers"] if "feedback_workers" in config else
                  ConfigManager.load_project_default_config().get("feedback_workers"))
            if fw is not None:
                self.main_win.restore_feedback(fw, source="_auto_")

        except Exception as e:
            logger.warning("自动加载配置跳过: %s", e)

    def _startup_rpyc_ping(self):
        """启动后探测目标设备的 rpyc 连通性。

        在 Qt 主线程(QTimer 回调)中被调用, 但实际连接改为调度到
        asyncio loop 的 executor 线程执行, 避免 rpyc.connect
        (最坏 3s × 6 次 ≈ 18s) 阻塞 UI。
        """
        if not self.device_manager.status.output_allowed:
            return
        try:
            import rpyc  # noqa: F401
        except ImportError:
            logger.warning("rpyc 未安装，跳过连通性探测")
            return
        self._async_loop.call_soon_threadsafe(
            lambda: self._async_loop.create_task(self._async_rpyc_ping())
        )

    async def _async_rpyc_ping(self):
        """在 asyncio loop 中执行 rpyc 连通性探测 (建连在 executor 线程)。"""
        loop = asyncio.get_running_loop()
        workers = list(self.feedback_mgr._workers.items())
        for wid, w in workers:
            if not self.device_manager.status.output_allowed:
                return
            if w.target is None:
                continue
            try:
                await loop.run_in_executor(None, self._ping_one_target, w)
            except Exception as e:
                logger.warning("rpyc 探测任务异常 %s: %s", wid, e)
        self.feedback_mgr._publish_status()

    def _ping_one_target(self, worker):
        """同步探测单个目标 (在 executor 线程中执行)。"""
        wid = worker.worker_id
        target = worker.target
        try:
            import rpyc
            conn = rpyc.connect(target.ip, target.port,
                                config={"sync_request_timeout": 2.0})
            conn.ping()
            conn.close()
            logger.info("rpyc ✓ %s → %s:%d", wid, target.ip, target.port)
            worker._sender_error = ""
        except Exception as e:
            worker._sender_error = f"rpyc 不可达: {e}"
            logger.warning("rpyc ✗ %s → %s:%d: %s", wid, target.ip, target.port, e)

    async def _metrics_publish_task(self):
        """周期发布 runtime.metrics 快照。"""
        while self._running:
            try:
                snapshot = RuntimeMetricsSnapshot(
                    device=self.device_manager.metrics,
                    measurement_processor=self._processor.metrics,
                    event_bus=self._event_bus.metrics(),
                    config_worker=self._config_worker.metrics,
                    measurement_config_worker=self._measurement_config_worker.metrics,
                    feedback_command_worker=self._feedback_command_worker.metrics,
                    ui_bridge=self._ui_bridge.metrics if self._ui_bridge else {},
                )
                self._event_bus.publish("runtime.metrics", snapshot)
            except Exception as e:
                logger.error(f"RuntimeMetrics publish error: {e}")
            await asyncio.sleep(1.0)

    def _async_worker(self):
        """在独立线程中运行 asyncio loop"""
        asyncio.set_event_loop(self._async_loop)
        self._async_loop.create_task(self.feedback_mgr.start())
        self._async_loop.create_task(self._measurement_config_worker.run())
        self._async_loop.create_task(self._feedback_command_worker.run())
        self._async_loop.create_task(self.device_manager.monitor_stream())
        self._async_loop.create_task(self._metrics_publish_task())
        if self._rpyc_server is not None:
            self._async_loop.call_soon(self._rpyc_server.start)
        try:
            self._async_loop.run_forever()
        finally:
            self._async_loop.close()


def build_argument_parser():
    parser = argparse.ArgumentParser(prog="digital-scope", description="多通道数字示波器")
    parser.add_argument(
        "-m", "--mock",
        action="store_true",
        help="Mock 模式: 使用模拟数据，不连接真实硬件"
    )
    parser.add_argument("--no-rpyc", action="store_true", help="关闭默认开启的反馈 RPyC 服务")
    parser.add_argument("--rpyc-host", default=DEFAULT_RPYC_HOST, help="反馈 RPyC 监听地址")
    parser.add_argument("--rpyc-port", type=int, default=DEFAULT_RPYC_PORT,
                        help="反馈 RPyC 监听端口（默认 18864）")
    return parser


def main():
    import sys

    args = build_argument_parser().parse_args()

    if args.mock:
        logger.info("🟡 启动模式: mock — 使用模拟数据，不连接硬件")
    else:
        logger.info("🟢 启动模式: hardware — 连接 ART 采集卡 (添加 --mock 使用模拟数据)")

    app = QApplication(sys.argv)
    scope_app = ScopeApp(
        mock=args.mock, rpyc_enabled=not args.no_rpyc,
        rpyc_host=args.rpyc_host, rpyc_port=args.rpyc_port,
    )
    scope_app.start()

    try:
        app.exec()
    finally:
        scope_app.stop()


if __name__ == "__main__":
    main()
