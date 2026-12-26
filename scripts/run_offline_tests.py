"""在当前解释器中执行定向离线回归，拒绝加载 ART 驱动和非回环网络连接。"""

from __future__ import annotations

import argparse
import ipaddress
import os
from pathlib import Path
import sys
import threading
import uuid


RUNTIME_THREADS = frozenset({
    "scope-device", "art-acquire", "art-reconnect", "sim-trigger",
    "measurement-processor", "async-worker", "feedback-rpyc",
    "history-recorder", "history-writer",
})

# 每个测试模块只有一个主分类；跨模块影响按需选择多个组或具体节点。
TEST_GROUPS = {
    "foundation": ("test_phase0.py", "test_event_bus.py"),
    "hardware": ("test_trigger_detector.py", "test_art_device.py", "test_device_manager.py"),
    "measurement": ("test_measurement_control.py", "test_ratio_measurement.py", "test_plateau_measurement.py"),
    "pid": ("test_pid_controller.py",),
    "feedback": ("test_feedback_worker.py", "test_feedback_manager.py", "test_feedback_command_worker.py", "test_feedback_setpoint.py"),
    "feedback-safety": ("test_feedback_isolation.py", "test_feedback_safety.py"),
    "remote": ("test_rpyc_pool.py", "test_feedback_rpyc_server.py", "test_power_monitor_sim.py"),
    "outputs": ("test_ad9910_sender.py", "test_dac_sender.py", "test_rtmq_sender.py"),
    "config": ("test_config_manager.py",),
    "application": ("test_application.py",),
    "web": ("test_web.py", "test_display_decimation.py"),
    "phase2": ("test_phase2_web.py", "test_phase2_restore.py"),
    "history": (
        "test_history_recorder.py", "test_history_viewer.py",
        "test_history_integration.py", "test_history_e2e.py",
    ),
    "tooling": ("test_offline_tests.py",),
    "e2e-web": ("e2e/test_web_flow.py",),
    "e2e-art": ("e2e/test_art_acceptance.py",),
}


def select_targets(argv=None):
    """只解析范围；不加载 pytest、不安装审计钩子、不运行测试。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", action="append", choices=TEST_GROUPS, default=[], help="定向分类，可重复")
    parser.add_argument("--list", action="store_true", help="只列出分类，不执行测试")
    parser.add_argument("--e2e", action="store_true", help="独立端到端套件")
    parser.add_argument("--full", action="store_true", help="完整套件；运行前须取得用户明确授权")
    parser.add_argument("nodes", nargs="*", help="tests/ 下具体文件或 pytest node ID")
    args = parser.parse_args(argv)
    if args.list:
        if args.group or args.e2e or args.full or args.nodes:
            parser.error("--list 不能与执行范围合用")
        return None
    if args.full:
        if args.group or args.e2e or args.nodes:
            parser.error("--full 不能与定向范围合用")
        return ["tests"]
    selected = [f"tests/{name}" for group in args.group for name in TEST_GROUPS[group]]
    if args.e2e:
        selected.extend(f"tests/{name}" for group in ("e2e-web", "e2e-art") for name in TEST_GROUPS[group])
    root = Path(__file__).resolve().parents[1]
    for node in args.nodes:
        path, separator, suffix = node.partition("::")
        target = (root / path).resolve()
        try:
            relative = target.relative_to(root / "tests")
        except ValueError:
            parser.error("定向节点必须位于 tests/ 内")
        if not target.is_file() or target.suffix != ".py":
            parser.error("请指定测试文件/节点；完整回归使用经授权的 --full")
        selected.append("tests/" + relative.as_posix() + separator + suffix)
    if not selected:
        parser.error("须指定 --group 或测试节点；全量回归需先说明理由并取得用户授权，再使用 --full")
    return list(dict.fromkeys(selected))


def offline_guard(event, args):
    """限制测试进程的 Python 导入和网络 API。保留本机 RPyC、TLS 和 asyncio。"""
    if event == "import" and args[0].partition(".")[0] == "artdaq":
        raise ImportError("离线回归禁止加载 ART 驱动")
    if event in ("socket.bind", "socket.connect", "socket.sendto"):
        address = args[1]
        if not isinstance(address, tuple):  # 本机 socketpair
            return
        host = address[0]
    elif event == "socket.getaddrinfo":
        host = args[0]
    else:
        return
    if host == "localhost":
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise PermissionError(f"离线回归禁止非回环网络访问 {host!r}")


def main(argv=None):
    targets = select_targets(argv)
    if targets is None:
        for group, files in TEST_GROUPS.items():
            print(f"{group}: " + ", ".join(f"tests/{name}" for name in files))
        return 0
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    os.environ["PYTHONASYNCIODEBUG"] = "1"
    sys.modules["artdaq"] = None  # 拒绝动态导入，测试夹具用受控替身临时覆盖
    sys.addaudithook(offline_guard)

    import pytest

    result = pytest.main([
        "-q", "--tb=short", "-p", "no:cacheprovider", "--ignore=.pytest_cache",
        "-W", "error::RuntimeWarning", f"--basetemp=.venv/pytest-offline-{uuid.uuid4().hex}",
        *targets,
    ])
    live = [t.name for t in threading.enumerate() if t.name in RUNTIME_THREADS]
    if live:
        print(f"回归结束后仍有运行线程 {live}", file=sys.stderr)
        return 1
    return int(result)


if __name__ == "__main__":
    raise SystemExit(main())
