"""测试运行器的拦截规则，只调用钩子，不加载驱动或发出连接。"""

import pytest

from scripts.run_offline_tests import offline_guard


@pytest.mark.parametrize("event", ["socket.bind", "socket.connect", "socket.sendto"])
def test_offline_runner_only_allows_loopback_sockets(event):
    for host in ["localhost", "127.0.0.1", "::1"]:
        offline_guard(event, (None, (host, 0)))
    for host in ["0.0.0.0", "192.0.2.1", "::", "example.invalid"]:
        with pytest.raises(PermissionError):
            offline_guard(event, (None, (host, 0)))


def test_driver_and_remote_name_resolution_are_blocked():
    for name in ("artdaq", "artdaq._lib"):
        with pytest.raises(ImportError):
            offline_guard("import", (name,))
    offline_guard("import", ("scope.hardware.art_device",))
    with pytest.raises(PermissionError):
        offline_guard("socket.getaddrinfo", ("example.invalid", 80))
    offline_guard("socket.getaddrinfo", ("localhost", 80))



def test_groups_cover_each_test_module_once():
    from collections import Counter
    from pathlib import Path
    from scripts.run_offline_tests import TEST_GROUPS

    root = Path(__file__).resolve().parent
    assigned = Counter(name for files in TEST_GROUPS.values() for name in files)
    actual = {p.relative_to(root).as_posix() for p in root.rglob("test_*.py")}
    assert set(assigned) == actual
    assert all(count == 1 for count in assigned.values())


def test_groups_reflect_qt_removal_and_migrated_boundaries():
    from scripts.run_offline_tests import TEST_GROUPS

    assert "ui" not in TEST_GROUPS and "e2e-ui" not in TEST_GROUPS
    assert TEST_GROUPS["application"] == ("test_application.py",)
    assert TEST_GROUPS["web"] == ("test_web.py", "test_display_decimation.py")
    assert TEST_GROUPS["phase2"] == (
        "test_phase2_web.py", "test_phase2_restore.py",
    )
    assert TEST_GROUPS["history"] == (
        "test_history_recorder.py", "test_history_viewer.py",
        "test_history_integration.py", "test_history_e2e.py",
    )
    assert TEST_GROUPS["config"] == ("test_config_manager.py",)
    assert TEST_GROUPS["e2e-web"] == ("e2e/test_web_flow.py",)
    for stale in ("test_channel_panel.py", "test_measurement_panel.py",
                  "test_feedback_panel.py", "test_device_config_ui.py",
                  "e2e/test_scope_flow.py"):
        assert all(stale not in files for files in TEST_GROUPS.values())


def test_runner_thread_audit_covers_service_runtime_threads():
    from scripts.run_offline_tests import RUNTIME_THREADS

    assert {"scope-device", "sim-trigger", "measurement-processor",
            "async-worker", "feedback-rpyc", "art-acquire",
            "history-recorder", "history-writer"} <= RUNTIME_THREADS


def test_runner_requires_scope_and_rejects_mixed_full_selection():
    from scripts.run_offline_tests import select_targets

    for argv in [[], ["tests"], ["--full", "--group", "pid"],
                 ["--full", "--e2e"], ["--list", "--full"], ["scripts/run_offline_tests.py"],
                 ["--group", "ui"], ["--group", "e2e-ui"]]:
        with pytest.raises(SystemExit) as exc:
            select_targets(argv)
        assert exc.value.code == 2
    assert select_targets(["--full"]) == ["tests"]  # 仅解析，不执行全量
    assert select_targets(["--list"]) is None


def test_runner_selects_groups_and_nodes_without_duplicate_execution():
    from scripts.run_offline_tests import select_targets

    assert select_targets(["--group", "pid", "--group", "pid"]) == ["tests/test_pid_controller.py"]
    assert select_targets(["--group", "application"]) == ["tests/test_application.py"]
    assert select_targets(["--group", "web"]) == [
        "tests/test_web.py", "tests/test_display_decimation.py",
    ]
    assert select_targets(["--group", "phase2"]) == [
        "tests/test_phase2_web.py", "tests/test_phase2_restore.py",
    ]
    assert select_targets(["--group", "history"]) == [
        "tests/test_history_recorder.py", "tests/test_history_viewer.py",
        "tests/test_history_integration.py", "tests/test_history_e2e.py",
    ]
    assert select_targets(["--group", "e2e-web"]) == ["tests/e2e/test_web_flow.py"]
    node = "tests/test_offline_tests.py::test_driver_and_remote_name_resolution_are_blocked"
    assert select_targets([node]) == [node]
    assert select_targets(["--e2e"]) == ["tests/e2e/test_web_flow.py", "tests/e2e/test_art_acceptance.py"]
