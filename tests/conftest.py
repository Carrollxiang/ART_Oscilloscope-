"""离线日志与将来现场运行记录隔离；保留显式注入路径的存储测试。"""
import pytest


@pytest.fixture(autouse=True)
def isolated_hardware_journal(tmp_path, monkeypatch):
    from scope.hardware.hardware_diagnostics import HardwareJournal

    original = HardwareJournal.__init__

    def initialize(journal, path="logs/hardware.jsonl"):
        if str(path).replace("\\", "/") == "logs/hardware.jsonl":
            path = tmp_path / "hardware.jsonl"
        original(journal, path)

    monkeypatch.setattr(HardwareJournal, "__init__", initialize)
