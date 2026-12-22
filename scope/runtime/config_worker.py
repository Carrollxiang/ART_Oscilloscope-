"""专用线程顺序启动设备、处理 config.change 和关闭设备。"""

from __future__ import annotations

import logging
import threading
from collections import Counter

from scope.hardware import DeviceManager
from .config_change import ConfigChange
from .config_control import ConfigControl
from .event_bus import EventBus

logger = logging.getLogger(__name__)


class ConfigWorker:
    def __init__(self, event_bus: EventBus, manager: DeviceManager, *, auto_start: bool = True):
        self._bus = event_bus
        self._manager = manager
        # 默认保留旧入口（启动即初始化设备）的行为；服务化入口必须显式关闭，
        # 由第一次经 ConfigControl 的 apply 启动设备。
        self._auto_start = bool(auto_start)
        self._queue = event_bus.subscribe("config.change")
        self.control = ConfigControl(event_bus, self._queue)
        self._thread = threading.Thread(target=self._serve, name="scope-device", daemon=True)
        self._stopping = threading.Event()
        self._last_change_id = -1
        self._stats_lock = threading.Lock()
        self._received = 0
        self._outcomes = Counter()

    @property
    def is_alive(self) -> bool:
        return self._thread.is_alive()

    @property
    def metrics(self) -> dict:
        with self._stats_lock:
            return {
                "changes_received": self._received,
                "changes_applied": self._outcomes["applied"],
                "changes_skipped": self._outcomes["stale"],
                "changes_rejected": self.control.rejected,
                "outcomes": dict(self._outcomes),
                "queue_size": self._queue.qsize,
            }

    def start(self):
        if not self._stopping.is_set() and self._thread.ident is None:
            self._thread.start()

    def _serve(self):
        try:
            if self._auto_start:
                self._manager.start()
            while not self._stopping.is_set():
                change = self._queue.get(timeout=0.05)
                if change is not None:
                    self._handle(change)
                self._manager.service_recovery()
        finally:
            self.stop()
            self._manager.close()

    def _handle(self, change: ConfigChange):
        if not isinstance(change, ConfigChange):
            logger.error("忽略无效设备命令 %r", type(change))
            return
        with self._stats_lock:
            self._received += 1
        try:
            if self._stopping.is_set():
                result = change.result("shutdown", "退出期间未执行", self._manager.status)
            elif type(change.change_id) is not int or change.change_id < 0:
                result = change.result("invalid", "命令编号无效", self._manager.status)
            elif change.change_id <= self._last_change_id:
                result = change.result("stale", "过期或重复的命令编号", self._manager.status)
            else:
                self._last_change_id = change.change_id
                result = self._manager.execute(change)
        except Exception as exc:
            logger.exception("设备命令 #%s 执行异常", change.change_id)
            result = change.result("failed", f"设备命令异常，{exc}", self._manager.status)
        with self._stats_lock:
            self._outcomes[result.outcome] += 1
        self.control.finish(change, result)
        logger.log(logging.INFO if result.ok else logging.WARNING,
                   "设备命令 #%s %s %s", result.change_id, result.outcome, result.message)

    def stop(self):
        """关闭入口并立即撤销输出许可。退出时由工作线程回收正在执行的驱动操作。"""
        self.control.close()
        self._manager.request_stop()
        self._stopping.set()
        self._bus.unsubscribe("config.change", self._queue)
        for change in self._queue.dequeue_all():
            self._handle(change)

    def join(self, timeout: float = 2.0):
        if self._thread.ident is None:
            return
        self._thread.join(timeout=timeout)
        if self._thread.is_alive():
            logger.warning("设备线程仍在等待驱动退出")
