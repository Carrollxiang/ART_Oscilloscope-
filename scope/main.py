"""数字示波器独立 Python 服务入口。

用法::

    python -m scope.main --mock
    python -m scope.main --mock --demo-30
    python -m scope.main --host 127.0.0.1 --port 8000

HTTP 服务仅允许回环监听。默认等待客户端显式提交 apply。仅 --mock --demo-30
在恢复演示任务后主动提交模拟采集命令。导入本模块不会启动服务。
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory

from scope.application import ScopeApplication
from scope.config.settings import SettingsStore
from scope.hardware.device_settings import DeviceSettings
from scope.history.config import load_history_config
from scope.io.feedback_rpyc_server import DEFAULT_RPYC_HOST, DEFAULT_RPYC_PORT
from scope.mock_demo import demo_simulator, prepare_demo

logger = logging.getLogger("scope")


def _normalize_loopback_host(value: str) -> str:
    """只接受回环监听地址；主机名仅允许 localhost 并固定到 IPv4 回环。"""
    host = value.strip()
    if not host:
        raise argparse.ArgumentTypeError("监听地址不能为空")
    candidate = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    if candidate.lower() == "localhost":
        return "127.0.0.1"
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"只允许回环监听地址（127.0.0.1、::1 或 localhost），收到 {value!r}"
        ) from None
    if not address.is_loopback:
        raise argparse.ArgumentTypeError(
            f"拒绝非回环监听地址 {value!r}；HTTP 服务仅允许绑定本机回环"
        )
    return candidate


def _port_number(value: str) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise argparse.ArgumentTypeError(f"端口必须是整数，收到 {value!r}") from None
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口应在 0..65535 范围内（0 表示由系统分配）")
    return port


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="digital-scope", description="多通道数字示波器独立服务",
    )
    parser.add_argument(
        "-m", "--mock",
        action="store_true",
        help="Mock 模式：允许显式应用并启动模拟器，不连接真实 ART 硬件",
    )
    parser.add_argument(
        "--demo-30", action="store_true",
        help="仅与 --mock 联用：使用临时配置启动模拟采集和 30 个无输出目标的反馈任务，关闭 RPyC",
    )
    parser.add_argument(
        "--no-auto-start", action="store_true",
        help="启动时不自动写入默认设备配置开始采集，保持等待手动 apply",
    )
    parser.add_argument("--no-rpyc", action="store_true", help="关闭默认开启的反馈 RPyC 服务")
    parser.add_argument(
        "--rpyc-host", default=DEFAULT_RPYC_HOST, help="反馈 RPyC 监听地址（默认 127.0.0.1）",
    )
    parser.add_argument(
        "--rpyc-port", type=_port_number, default=DEFAULT_RPYC_PORT,
        help="反馈 RPyC 监听端口（默认 18864）",
    )
    parser.add_argument(
        "--host", type=_normalize_loopback_host, default="127.0.0.1",
        help="HTTP 监听地址，仅允许回环地址（默认 127.0.0.1）",
    )
    parser.add_argument(
        "--port", type=_port_number, default=8000,
        help="HTTP 监听端口（默认 8000）",
    )
    return parser


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    # 抑制 artdaq 原生库的重复日志（每帧都会触发）。
    logging.getLogger("artdaq").setLevel(logging.WARNING)


def _log_startup_mode(args: argparse.Namespace) -> None:
    if args.demo_30:
        logger.info("30 路演示：自动模拟采集，无真实输出。保存的配置只在本次演示有效，退出后清除。")
    elif args.mock:
        if args.no_auto_start:
            logger.info("🟡 启动模式: mock (--no-auto-start) — 等待显式 apply 启动模拟器，不连接 ART 硬件")
        else:
            logger.info("🟡 启动模式: mock — 启动后自动应用默认配置开始模拟采集，不连接 ART 硬件")
    else:
        if args.no_auto_start:
            logger.info("🟢 启动模式: hardware (--no-auto-start) — 等待显式 apply 后连接 ART 采集卡")
        else:
            logger.info("🟢 启动模式: hardware — 启动后自动应用设备配置开始采集（真实反馈输出仍需人工放行）")


def main(argv: list[str] | None = None) -> int:
    """启动独立服务并阻塞到退出；返回进程退出码，导入本模块不调用它。"""
    _configure_logging()
    parser = build_argument_parser()
    try:
        args = parser.parse_args(argv)
        if args.demo_30 and not args.mock:
            parser.error("--demo-30 只能与 --mock 一起使用")
    except SystemExit as exc:
        # --help 返回 0；参数/非回环拒绝等 argparse 错误返回非零，便于进程入口统一处理。
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 1

    _log_startup_mode(args)
    if args.demo_30:
        try:
            with TemporaryDirectory(prefix="scope-demo-30-") as directory:
                settings, device = prepare_demo(Path(directory))
                return _serve(args, settings, demo=device)
        except (OSError, ValueError) as exc:
            logger.error("30 路演示临时配置不可用：%s", exc)
            return 1
    return _serve(args, SettingsStore())


def _serve(
    args: argparse.Namespace, settings: SettingsStore, *, demo: DeviceSettings | None = None,
) -> int:
    # 延迟导入 Web 层：缺少前端构建资源或 Web 依赖时在启动任何后台线程/设备前失败。
    try:
        from scope.web import create_web_app
        import uvicorn
    except Exception as exc:
        logger.error("Web 服务依赖不可用，未启动服务: %s", exc)
        return 1

    # 正式入口启动时读取一次历史配置；读取失败只禁用历史记录并记日志，
    # 不阻塞实时服务与既有启动恢复。--mock 不启用历史记录（零建库/零写入）。
    history_config = None
    history_config_error = ""
    if not args.mock:
        try:
            loaded = settings.load()
            document = None
            if isinstance(loaded, Mapping):
                document = loaded.get("config")
            if document is None:
                document = getattr(loaded, "config", None)
            history_config = load_history_config(
                document if isinstance(document, Mapping) else loaded,
            )
        except Exception as exc:
            history_config_error = str(exc) or type(exc).__name__
            logger.error(
                "读取历史记录配置失败，历史记录已禁用（不影响实时服务与启动恢复）: %s",
                exc,
            )
        else:
            logger.info(
                "历史记录配置: enabled=%s directory=%s interval_seconds=%s "
                "flush_interval_seconds=%s",
                history_config.enabled, history_config.directory,
                history_config.interval_seconds,
                history_config.flush_interval_seconds,
            )
    else:
        logger.info("模拟模式不记录历史测量数据（不创建/不更新历史库）")
    rpyc_enabled = not args.no_rpyc and demo is None
    application = ScopeApplication(
        mock=args.mock,
        simulator_factory=demo_simulator if demo else None,
        rpyc_enabled=rpyc_enabled,
        rpyc_host=args.rpyc_host,
        rpyc_port=args.rpyc_port,
        settings=settings,
        # 演示在 start() 后主动发起同一次启动恢复，拿到回执后才单独提交模拟 apply。
        restore_config_on_start=demo is None,
        auto_apply_device_on_start=demo is None and not args.no_auto_start,
        diagnostic_path=str(settings.user_path.with_name("hardware.jsonl")) if demo else "logs/hardware.jsonl",
        history_config=history_config,
        history_config_error=history_config_error,
    )
    try:
        web_app = create_web_app(application, settings=settings)
    except Exception as exc:
        # 缺前端构建资源（index.html）、静态目录不可用等必须在 start() 之前明确失败。
        logger.error("Web 服务初始化失败，未启动服务/采集: %s", exc)
        application.stop()
        return 1

    display_host = f"[{args.host}]" if ":" in args.host else args.host
    try:
        application.start()
        if demo is not None:
            _start_demo(application, demo)
        logger.info(
            "数字示波器服务已启动: http://%s:%s/ (instance=%s, RPyC=%s, %s)",
            display_host, args.port, application.instance_id,
            "开启" if rpyc_enabled else "关闭",
            "30 路演示，模拟采集已启动"
            if demo
            else (
                "已跳过自动采集（--no-auto-start）"
                if args.no_auto_start
                else "已自动应用默认设备配置开始采集，真实反馈输出仍需人工放行"
            ),
        )
        uvicorn.run(web_app, host=args.host, port=args.port, log_level="info")
    except KeyboardInterrupt:
        logger.info("收到退出信号，正在停止服务")
        return 0
    except SystemExit as exc:
        # 例如端口占用时 uvicorn 以非零码退出；finally 仍完成运行时清理。
        code = exc.code
        return code if isinstance(code, int) else 1
    except Exception:
        logger.exception("服务运行失败")
        return 1
    finally:
        application.stop()
    return 0


def _start_demo(application: ScopeApplication, device: DeviceSettings) -> None:
    """只在启动主线程等回执，不占用 Web、设备或反馈线程，也不重试未知结果。"""
    if not application.mock:
        raise RuntimeError("自动演示仅允许在模拟模式运行")
    restore = application.start_restore(source="startup")
    try:
        result = restore.completion.result(timeout=2 * application.restore_timeout_s + 1)
        if not result["ok"] or result["feedback"] is None:
            raise RuntimeError(f"演示任务恢复失败：{result['message']}")
        change = application.config_control.submit(device.params, device.config, action="apply")
        applied = change.completion.result(timeout=10)
    except TimeoutError as exc:
        raise RuntimeError("演示启动等待超时，结果未知，停止本次服务") from exc
    if applied.outcome != "applied":
        raise RuntimeError(f"演示模拟采集启动失败：{applied.message}")


if __name__ == "__main__":
    raise SystemExit(main())
