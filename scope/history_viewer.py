"""独立只读历史回放入口（独立进程/回环端口/独立 history.html）。

用法::

    python -m scope.history_viewer --directory D:/OscilloscopeHistory --port 8001
    python -m scope.history_viewer --port 0

* 未给 ``--directory`` 时只读读取配置中的 ``history.directory``（缺省
  ``~/.digital_scope/history``），不会创建历史目录/库。
* 仅允许回环监听（``127.0.0.1``、``::1`` 或 ``localhost``）。
* 默认静态目录为仓库 ``frontend/dist``，要求存在 ``history.html``；缺失时在
  绑定端口前明确失败并返回非零退出码。
* 本模块只导入 ``scope.history.viewer`` / ``scope.config.settings`` 等只读依赖，
  不导入 ``ScopeApplication``、设备、反馈、RPyC 或实时 Web 模块。

导入本模块不会启动服务；``main(argv)`` 阻塞到退出并返回进程退出码。
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import socket
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scope.history.viewer import DEFAULT_STATIC_DIR, create_history_app

logger = logging.getLogger("scope.history_viewer")

DEFAULT_PORT = 8001
DEFAULT_HOST = "127.0.0.1"
DEFAULT_HISTORY_DIRNAME = "history"

__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DEFAULT_STATIC_DIR",
    "build_argument_parser",
    "default_history_directory",
    "main",
    "resolve_history_directory",
]


def default_history_directory() -> Path:
    """配置缺省的历史目录：``~/.digital_scope/history``（不创建）。

    若记录核心的配置模块已提供默认目录函数则以其为准，保持与运行时一致。
    """
    try:
        from scope.history.config import default_history_directory as config_default
    except Exception:  # pragma: no cover - 记录核心缺失时按同一契约回退
        config_default = None
    if callable(config_default):
        return Path(config_default())
    return Path.home() / ".digital_scope" / DEFAULT_HISTORY_DIRNAME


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
            f"拒绝非回环监听地址 {value!r}；历史回放服务仅允许绑定本机回环"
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
        prog="history-viewer",
        description="ART Oscilloscope 独立只读历史回放服务（只读已提交 SQLite 月库）",
    )
    parser.add_argument(
        "--directory", default=None,
        help="历史库目录（默认只读读取配置 history.directory；缺省 ~/.digital_scope/history）",
    )
    parser.add_argument(
        "--host", type=_normalize_loopback_host, default=DEFAULT_HOST,
        help="监听地址，仅允许回环（默认 127.0.0.1）",
    )
    parser.add_argument(
        "--port", type=_port_number, default=DEFAULT_PORT,
        help="监听端口（默认 8001；0 表示由系统分配）",
    )
    parser.add_argument(
        "--static-dir", default=None,
        help="回放前端构建目录（默认仓库 frontend/dist，必须包含 history.html）",
    )
    return parser


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _extract_history_segment(document: Any) -> Any:
    if not isinstance(document, Mapping):
        raise ValueError("配置文档必须是对象")
    return document.get("history")


def _directory_from_history_segment(segment: Any) -> Path:
    """从配置的 ``history`` 段解析目录；缺省/未写 directory 用用户默认目录。"""
    if segment is None:
        return default_history_directory()
    if not isinstance(segment, Mapping):
        raise ValueError("配置 history 段必须是对象")
    raw = segment.get("directory")
    if raw is None:
        return default_history_directory()
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("配置 history.directory 必须是非空字符串")
    return Path(raw).expanduser()


def resolve_history_directory(
    explicit: str | None = None,
    *,
    settings: Any = None,
) -> Path:
    """确定只读查看器的历史目录；只读配置，不创建目录/文件。

    * 显式 ``--directory`` 优先（相对路径按当前工作目录展开）。
    * 未指定时通过 ``SettingsStore().load()`` 读取用户配置（用户优先、缺省用项目
      默认配置），再取 ``history.directory``；配置缺省该键时用
      ``~/.digital_scope/history``。
    * 配置损坏或 ``history`` 段非法时抛出错误，由 CLI 明确失败并记录日志
      （查看器无法知道该读哪里，不静默退回错误目录）。
    """
    if explicit is not None:
        text = str(explicit).strip()
        if not text:
            raise ValueError("--directory 不能为空")
        return Path(text).expanduser()

    from scope.config.settings import SettingsStore

    store = settings if settings is not None else SettingsStore()
    result = store.load()
    document = None
    if isinstance(result, Mapping):
        document = result.get("config")
    if document is None:
        document = getattr(result, "config", None)
    if document is None:
        raise ValueError("配置加载结果缺少 config 文档")
    segment = _extract_history_segment(document)

    # 记录器配置模块（若已提供）负责与运行时一致的字段校验/默认值；查看器只取目录。
    try:
        from scope.history import config as history_config_module
    except Exception:  # pragma: no cover - 记录核心缺失时仍可按契约读取
        history_config_module = None
    if history_config_module is not None:
        parser = getattr(history_config_module, "history_config_from_document", None)
        if callable(parser):
            parsed = parser(document)  # 与运行时一致地校验 history 段与默认值
            raw_directory = (
                segment.get("directory") if isinstance(segment, Mapping) else None
            )
            if raw_directory is None:
                return default_history_directory()
            directory = getattr(parsed, "directory", None)
            if directory is not None:
                return Path(directory).expanduser()
    return _directory_from_history_segment(segment)


def _bind_socket(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)
        sock.setblocking(False)
    except BaseException:
        sock.close()
        raise
    return sock


def main(argv: list[str] | None = None) -> int:
    """启动独立只读回放服务并阻塞到退出；返回进程退出码。"""
    _configure_logging()
    parser = build_argument_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        if exc.code is None:
            return 0
        return exc.code if isinstance(exc.code, int) else 1

    try:
        directory = resolve_history_directory(args.directory)
    except Exception as exc:
        logger.error("历史回放目录配置不可用，未启动服务: %s", exc)
        return 1

    # 静态入口（history.html）缺失/不可用时在绑定端口前明确失败。
    try:
        application = create_history_app(directory, static_dir=args.static_dir)
    except Exception as exc:
        logger.error("历史回放服务初始化失败，未启动服务: %s", exc)
        return 1

    try:
        import uvicorn
    except Exception as exc:
        logger.error("历史回放服务依赖 uvicorn 不可用，未启动服务: %s", exc)
        return 1

    try:
        sock = _bind_socket(args.host, args.port)
    except OSError as exc:
        logger.error("历史回放服务端口绑定失败 %s:%s: %s", args.host, args.port, exc)
        return 1
    actual_port = int(sock.getsockname()[1])
    display_host = f"[{args.host}]" if ":" in args.host else args.host
    logger.info(
        "历史回放只读服务已启动: http://%s:%s/ (directory=%s, 仅显示已提交数据)",
        display_host, actual_port, directory,
    )
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host=args.host,
            port=actual_port,
            log_level="info",
            access_log=False,
        )
    )
    try:
        server.run(sockets=[sock])
    except KeyboardInterrupt:
        logger.info("收到退出信号，正在停止历史回放服务")
    except Exception:
        logger.exception("历史回放服务运行失败")
        return 1
    finally:
        try:
            sock.close()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
