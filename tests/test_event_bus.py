"""
EventBus 订阅/退订单元测试
"""

import pytest

from scope.runtime.event_bus import DropStrategy, EventBus


@pytest.fixture
def bus():
    eb = EventBus()
    eb.register_topic("frame.fitted", maxsize=2, on_drop=DropStrategy.DROP_OLDEST)
    return eb


class TestSubscribe:

    def test_subscribe_unknown_topic_raises(self, bus):
        with pytest.raises(KeyError):
            bus.subscribe("no.such.topic")

    def test_two_subscribers_get_independent_queues(self, bus):
        q1 = bus.subscribe("frame.fitted")
        q2 = bus.subscribe("frame.fitted")
        assert q1 is not q2 and q1.maxsize == q2.maxsize == 2
        item = object()
        bus.publish("frame.fitted", item)
        assert q1.get_nowait() is item
        assert q2.get_nowait() is item


class TestUnsubscribe:

    def test_unsubscribe_keeps_other_subscribers(self, bus):
        q1 = bus.subscribe("frame.fitted")
        q2 = bus.subscribe("frame.fitted")
        bus.publish("frame.fitted", "before")
        assert [m.qsize for m in bus.metrics()["frame.fitted"]] == [1, 1]
        assert q1.get_nowait() == q2.get_nowait() == "before"
        bus.unsubscribe("frame.fitted", q1)
        bus.publish("frame.fitted", "after")
        assert q1.get_nowait() is None
        assert q2.get_nowait() == "after"
        assert len(bus.metrics()["frame.fitted"]) == 1
        bus.unsubscribe("frame.fitted", q2)
        assert bus.metrics()["frame.fitted"] == []

    def test_unsubscribe_unknown_queue_is_safe(self, bus):
        q1 = bus.subscribe("frame.fitted")
        other = bus.subscribe("frame.fitted")
        # 用一个从未注册过的 queue 对象退订 → 静默无副作用
        import types
        fake = types.SimpleNamespace()
        bus.unsubscribe("frame.fitted", fake)
        bus.unsubscribe("no.such.topic", None)
        bus.publish("frame.fitted", object())
        assert q1.get_nowait() is not None
        assert other.get_nowait() is not None

        # 未抛异常即通过


def test_publish_reports_nonblocking_admission():
    bus = EventBus()
    bus.register_topic("command", maxsize=1, on_drop=DropStrategy.BLOCK)
    assert bus.publish("command", 1) == 0
    queue = bus.subscribe("command")
    assert bus.publish("command", 1) == 1
    assert bus.publish("command", 2) == 0
    assert queue.get_nowait() == 1
