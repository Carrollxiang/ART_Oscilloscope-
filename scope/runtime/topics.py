"""桌面应用与采集验收工具共用的进程内 topic 注册表。"""

from .event_bus import DropStrategy, EventBus


def create_runtime_bus() -> EventBus:
    bus = EventBus()
    bus.register_topic("device.status", maxsize=1)
    bus.register_topic("frame.raw", maxsize=2)
    bus.register_topic("frame.fitted", maxsize=2)
    bus.register_topic("config.change", maxsize=8, on_drop=DropStrategy.BLOCK)
    bus.register_topic("config.result", maxsize=32)
    bus.register_topic("measurement.remove", maxsize=8)
    bus.register_topic("measurement.result", maxsize=32)
    bus.register_topic("measurement.status", maxsize=1)
    bus.register_topic("measurement.specs.changed", maxsize=4)
    bus.register_topic("feedback.worker.command", maxsize=32, on_drop=DropStrategy.BLOCK)
    bus.register_topic("feedback.status", maxsize=2)
    bus.register_topic("runtime.metrics", maxsize=2)
    return bus
