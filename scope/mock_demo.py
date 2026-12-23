"""30 路桌面演示的独立配方。只提供配置，所有读数来自模拟采集与测量处理器。"""

from dataclasses import asdict
from pathlib import Path

from scope.config.settings import SettingsStore
from scope.hardware.device import DeviceConfig
from scope.hardware.device_settings import DeviceSettings, default_art_params
from scope.hardware.simulator import SimulatorDevice
from scope.runtime.pid_controller import PidConfig


# 按监控页顺序列出标签、面板通道（从 1 起）、窗口 ms、特征、设定值 V 和名称。
# 设定值对应模拟器各通道的波形量级，首行和第六行保留可观察的目标偏差。
_WINDOWS = (
    ("m18", 5, 96, 103, "Vmax", 1.025, "780 X- Local Raman"),
    ("m5", 5, 31, 39, "Vpp", 2.0, "780 X- EIT Cooling"),
    ("m12", 9, 31, 39, "Vmax", 1.0, "795 X+ SP Depump"),
    ("m4", 5, 21, 29, "Vmax", 1.0, "780 X- Det Cooling"),
    ("m3", 2, 21, 29, "Vpp", 3.3, "780 X+ Det Cooling"),
    ("m6", 5, 41, 49, "Vmax", 0.97, "780 X- Det Repump"),
    ("m7", 5, 51, 59, "Vmax", 1.0, "780 X- Pushout"),
    ("m8", 5, 61, 69, "Vpp", 2.0, "780 X- MOT Cooling"),
    ("m9", 5, 71, 79, "Vmax", 1.0, "780 X- MOT Repump"),
    ("m10", 7, 10, 200, "Vmax", 0.75, "780 Cooling TA 分光监控"),
    ("m11", 9, 21, 29, "Vpp", 2.0, "795 X+ GM Depump"),
    ("m14", 9, 41, 49, "Vmax", 1.0, "795 X+ SP Repump"),
    ("m13", 9, 51, 58, "Vmax", 1.0, "795 X+ GM Repump"),
    ("m15", 15, 61, 69, "Vpp", 1.5, "795 X- GM Depump"),
    ("m16", 15, 71, 79, "Vmax", 0.75, "795 X- Clock SP Depump"),
    ("m17", 15, 81, 89, "Vmax", 0.75, "795 X- Repump"),
    ("m19", 7, 110, 115, "Vpp", 1.5, "Raman A"),
    ("m20", 9, 116, 121, "Vmax", 1.0, "MOT A"),
    ("m21", 15, 122, 127, "Vmax", 0.75, "Probe A"),
    ("m22", 7, 128, 133, "Vpp", 1.5, "Lattice A"),
    ("m23", 9, 134, 139, "Vmax", 1.0, "Cooling A"),
    ("m24", 15, 140, 145, "Vmax", 0.75, "Repump A"),
    ("m25", 7, 146, 151, "Vpp", 1.5, "Raman B"),
    ("m26", 9, 152, 157, "Vmax", 1.0, "MOT B"),
    ("m27", 15, 158, 163, "Vmax", 0.75, "Probe B"),
    ("m28", 7, 164, 169, "Vpp", 1.5, "Lattice B"),
    ("m29", 9, 170, 175, "Vmax", 1.0, "Cooling B"),
    ("m30", 15, 176, 181, "Vmax", 0.75, "Repump B"),
)
_RATIOS = (
    ("m31", "m18", "m5", 0.5, "Raman / Cooling"),
    ("m32", "m20", "m21", 4 / 3, "MOT / Probe"),
)


def demo_simulator() -> SimulatorDevice:
    """多数电压窗仅有毫伏级变化，同时保留方波和三角波的可观察波动。"""
    return SimulatorDevice(amplitude_variation=0.0015)


def prepare_demo(directory: Path) -> tuple[SettingsStore, DeviceSettings]:
    """为本次演示建立独立草稿。启动恢复和 Web 共用它，不回退到实验配置。"""
    device = DeviceSettings(
        params={**default_art_params(), "device_name": "Mock-30"},
        config=DeviceConfig(sample_rate=60_000, record_length=12_000),
    )
    measurements = []
    workers = []

    def add(tag: str, name: str, preset: float, **spec) -> None:
        measurements.append({"tag": tag, "name": name, **spec})
        workers.append({
            "worker_id": f"w{len(workers)}",
            "measurement_key": tag,
            "pid_config": asdict(PidConfig(preset_value=preset, ki=0.005, deadband=0.001)),
            "target": None,
        })

    for tag, channel, start, end, feature, preset, name in _WINDOWS:
        add(tag, name, preset, feature=feature, channel=channel - 1,
            channel_name=f"CH{channel}", start_ms=start, end_ms=end)
    for tag, numerator, denominator, preset, name in _RATIOS:
        add(tag, name, preset, feature="Ratio", numerator_tag=numerator, denominator_tag=denominator)

    settings = SettingsStore(
        user_path=directory / "config.json",
        project_default_path=directory / "default_config.json",
    )
    settings.save({
        "device": asdict(device),
        "channels": [
            {"channel": i, "enabled": True, "min_v": device.config.channel_min_vals[i],
             "max_v": device.config.channel_max_vals[i]}
            for i in device.config.channels_enabled
        ],
        "measurements": measurements,
        "feedback_workers": workers,
    })
    return settings, device
