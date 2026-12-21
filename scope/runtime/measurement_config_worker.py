"""合并有序的测量替换与删除命令，向处理器提交完整规格。"""

from __future__ import annotations

import asyncio
import logging
import math
import threading

from .event_bus import EventBus
from .measurement_change import MeasurementSpecsChanged
from .measurement_control import MeasurementControl
from .measurement_processor import MeasurementProcessor
from .measurement_spec import MeasurementSpec

logger = logging.getLogger(__name__)


class MeasurementConfigWorker:
    def __init__(self, event_bus: EventBus, processor: MeasurementProcessor):
        self._bus = event_bus
        self._queues = {"measurement.specs.changed": event_bus.subscribe("measurement.specs.changed")}
        if "measurement.remove" in event_bus.topics:
            self._queues["measurement.remove"] = event_bus.subscribe("measurement.remove")
        self.control = MeasurementControl(event_bus, self._queues)
        self._processor = processor
        self._closed = threading.Event()
        self._last_change_id = 0
        self._changes_received = 0
        self._changes_skipped = 0

    @property
    def metrics(self) -> dict:
        outcomes = self.control.outcomes
        return {
            "changes_received": self._changes_received,
            "changes_applied": outcomes.get("applied", 0),
            "changes_skipped": self._changes_skipped,
            "outcomes": outcomes,
            "queue_size": sum(q.qsize for q in self._queues.values()),
        }

    async def run(self):
        try:
            while not self._closed.is_set():
                self._consume()
                await asyncio.sleep(0.02)
        finally:
            self.stop()

    def _consume(self):
        batch = []
        for topic, queue in self._queues.items():
            for change in queue.dequeue_all():
                self._changes_received += 1
                if not isinstance(change, MeasurementSpecsChanged):
                    logger.warning("忽略无回执地址的测量命令 %s", topic)
                    self._changes_skipped += 1
                elif change.topic != topic or type(change.change_id) is not int or change.change_id < 1:
                    self.control.finish(change, "invalid", "测量命令的主题或序号无效")
                else:
                    batch.append(change)
        # 读取两个队列之间可能又有新请求，下一轮仍用全局序号阻止回滚。
        for change in sorted(batch, key=lambda command: command.change_id):
            self._apply_change(change)

    @staticmethod
    def _validate(change: MeasurementSpecsChanged):
        markers = change.skipped_tags
        if not isinstance(change.removed_tag, str):
            raise ValueError("移除标识必须是字符串")
        if change.removed_tag:
            markers = (*markers, change.removed_tag)
        if any(not isinstance(tag, str) or not tag.strip() for tag in markers):
            raise ValueError("移除或跳过的标识无效")
        tags = set()
        for spec in change.specs:
            if not isinstance(spec, MeasurementSpec):
                raise ValueError("需要 MeasurementSpec")
            if not isinstance(spec.tag, str) or not spec.tag.strip():
                raise ValueError("测量标识为空")
            if spec.tag in tags:
                raise ValueError(f"测量标识 {spec.tag} 重复")
            if spec.feature.lower() not in ("vpp", "vmax", "vmin", "mean", "ratio"):
                raise ValueError(f"{spec.tag} 的测量类型无效")
            if type(spec.channel) is not int or not all(map(math.isfinite, (spec.start_ms, spec.end_ms))):
                raise ValueError(f"{spec.tag} 的通道或时间窗无效")
            if not isinstance(spec.numerator_tag, str) or not isinstance(spec.denominator_tag, str):
                raise ValueError(f"{spec.tag} 的比值来源无效")
            tags.add(spec.tag)
        if tags.intersection(markers):
            raise ValueError("移除或跳过的标识仍包含在规格中")

    def _apply_change(self, change: MeasurementSpecsChanged):
        if change.completion.done():
            self._changes_skipped += 1
            return
        if self._closed.is_set():
            self.control.finish(change, "shutdown", "正在退出，测量规格未应用")
            return
        if change.change_id <= self._last_change_id:
            self._changes_skipped += 1
            self.control.finish(change, "stale", "命令序号已过期")
            return
        self._last_change_id = change.change_id
        try:
            self._validate(change)
        except (TypeError, ValueError, OverflowError) as exc:
            self.control.finish(change, "invalid", f"测量规格无效，{exc}")
            return
        try:
            status = self._processor.set_specs(list(change.specs))
        except Exception as exc:
            logger.exception("应用测量规格失败")
            self.control.finish(change, "failed", f"测量规格应用失败，{exc}")
            return
        message = f"已应用 {len(change.specs)} 项"
        if change.removed_tag:
            message += f"，已移除 {change.removed_tag}"
        if change.skipped_tags:
            message += f"，跳过 {len(change.skipped_tags)} 项草稿"
        self.control.finish(change, "applied", message, status)

    def stop(self):
        self.control.close()
        self._closed.set()
        for topic, queue in self._queues.items():
            self._bus.unsubscribe(topic, queue)
            for change in queue.dequeue_all():
                if isinstance(change, MeasurementSpecsChanged):
                    self.control.finish(change, "shutdown", "正在退出，测量规格未应用")
