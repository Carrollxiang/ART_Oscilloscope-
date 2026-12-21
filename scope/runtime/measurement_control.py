"""共享测量命令入口。只在内存中排队，所有路径都有逐请求终态。"""

from __future__ import annotations

import threading
from collections import Counter
from typing import Iterable

from .event_bus import BoundedQueue, DropStrategy, EventBus
from .measurement_change import MeasurementSpecsChanged, MeasurementStatus
from .measurement_spec import MeasurementSpec


class MeasurementControl:
    def __init__(self, event_bus: EventBus, consumers: dict[str, BoundedQueue] | None = None):
        self._bus = event_bus
        self._consumers = consumers or {}
        self._lock = threading.RLock()
        self._closed = False
        self._next_id = 0
        self._outcomes = Counter()
        for queue in self._consumers.values():
            if queue.drop_strategy == DropStrategy.DROP_OLDEST:
                queue.set_drop_callback(self._superseded)

    def submit(self, specs: Iterable[MeasurementSpec], *, removed_tag: str = "",
               skipped_tags: Iterable[str] = (), source: str = "ui") -> MeasurementSpecsChanged:
        with self._lock:
            self._next_id += 1
            change = MeasurementSpecsChanged(
                tuple(specs), self._next_id, source=source,
                removed_tag=removed_tag, skipped_tags=tuple(skipped_tags),
            )
            queue = self._consumers.get(change.topic)
            if self._closed:
                outcome, message = "shutdown", "正在退出，测量命令未入队"
            elif queue is None:
                # 旁听订阅没有执行职责，缺少绑定的 worker 时不能把广播计作投递。
                outcome, message = "unavailable", "测量服务不可用，未应用"
            elif self._bus.publish(change.topic, change, confirm=queue):
                return change
            else:
                outcome, message = "queue_full", "测量命令未入队，请重试"
        self.finish(change, outcome, message)
        return change

    def _superseded(self, change):
        if isinstance(change, MeasurementSpecsChanged):
            self.finish(change, "superseded", "队列已满，后续完整规格取代了本次请求")

    def finish(self, change: MeasurementSpecsChanged, outcome: str, message: str,
               status: MeasurementStatus | None = None):
        result = change.complete(outcome, message, status)
        if result is not None:
            with self._lock:
                self._outcomes[outcome] += 1
            self._bus.publish("measurement.result", result)

    @property
    def outcomes(self) -> dict[str, int]:
        with self._lock:
            return dict(self._outcomes)

    def close(self):
        with self._lock:
            self._closed = True
