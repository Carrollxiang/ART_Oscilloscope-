"""共享反馈控制入口：编号和发布有序，调用方可非阻塞观察执行回执。"""

from __future__ import annotations

import logging
import threading
import uuid
from concurrent.futures import Future

from scope.runtime import BoundedQueue, EventBus
from .feedback_command import FeedbackCommand

logger = logging.getLogger(__name__)


class FeedbackControl:
    def __init__(self, event_bus: EventBus, consumer: BoundedQueue | None = None):
        self._consumer = consumer
        self._bus = event_bus
        self._lock = threading.RLock()
        self._change_id = 0
        self._closed = False
        self._pending: dict[str, FeedbackCommand] = {}

    def submit(self, action: str, worker_id: str, **kwargs) -> FeedbackCommand:
        """无阻塞入队；UI 不等待 Future，RPyC 线程可等待它。"""
        with self._lock:
            self._change_id += 1
            command = FeedbackCommand(
                action=action, worker_id=worker_id, change_id=self._change_id,
                request_id=uuid.uuid4().hex, completion=Future(), **kwargs,
            )
            command.completion.set_running_or_notify_cancel()
            self._pending[command.request_id] = command
            command.completion.add_done_callback(
                lambda future: self._finished(command.request_id, future)
            )
            if self._closed:
                command.complete({"ok": False, "error": "service_stopping"})
            elif not self._bus.publish("feedback.worker.command", command, confirm=self._consumer):
                command.complete({"ok": False, "error": "queue_full",
                                  "message": "command queue full or consumer unavailable"})
            return command

    def _finished(self, request_id: str, future: Future):
        with self._lock:
            self._pending.pop(request_id, None)
        result = future.result()
        if not result["ok"]:
            logger.warning("反馈命令失败: %s", result)

    def close(self):
        """阻止新提交；未完成调用收到退出结果，不能据此推断已发设备指令撤回。"""
        with self._lock:
            self._closed = True
            for command in list(self._pending.values()):
                command.complete({"ok": False, "error": "service_stopping"})
