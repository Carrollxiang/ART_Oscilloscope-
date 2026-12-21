"""通道配置恢复的可观察行为，不限制实现中的 return。"""

from PyQt6.QtWidgets import QApplication

from scope.ui.panels.channel_panel import ChannelPanel


def test_channel_panel_restores_all_channels_and_skips_unknown_indices():
    qt = QApplication.instance() or QApplication([])
    panel = ChannelPanel(channel_count=3)
    config = [
        {"channel": -1, "enabled": False},
        {"channel": 0, "enabled": False, "min_v": -2, "max_v": 3},
        {"channel": 99, "enabled": False},
        {"channel": 2, "enabled": True, "min_v": -4, "max_v": 5},
    ]
    try:
        middle = panel.get_config()[1]
        panel.set_config(config)
        assert panel.get_config() == [config[1], middle, config[3]]
        assert not panel.is_channel_enabled(0)
        assert panel.get_channel_min_val(2) == -4
        assert panel.get_channel_max_val(2) == 5
    finally:
        panel.close()
        panel.deleteLater()
        qt.processEvents()
