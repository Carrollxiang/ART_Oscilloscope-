"""硬件故障记录。回调只入内存队列，设备线程负责有界轮转文件 I/O。"""
from collections import deque
from datetime import datetime, timezone
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import threading
import time

logger = logging.getLogger(__name__)


class _FileHandler(RotatingFileHandler):
    def handleError(self, record):
        raise OSError("写入硬件诊断日志失败")


class HardwareJournal:
    def __init__(self, path="logs/hardware.jsonl"):
        self.path = Path(path)
        self._records = deque(maxlen=256)
        self._lock = threading.Lock()
        self.error = ""
        self._retry_after = 0.0

    def record(self, **fields):
        fields["time"] = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._records.append(fields)

    def flush(self):
        """由设备线程调用；文件不可写时仍允许恢复，缓存最近 256 条并限流重试。"""
        if time.monotonic() < self._retry_after:
            return
        with self._lock:
            if not self._records:
                return
            records = list(self._records)
            self._records.clear()
        handler = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handler = _FileHandler(self.path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
            for fields in records:
                message = json.dumps(fields, ensure_ascii=False, allow_nan=False)
                handler.handle(logging.LogRecord(logger.name, logging.ERROR, __file__, 0, message, (), None))
            self.error = ""
        except (OSError, ValueError, TypeError) as exc:
            self.error = str(exc)
            self._retry_after = time.monotonic() + 5
            with self._lock:
                self._records = deque([*records, *self._records], maxlen=256)
            logger.exception("硬件诊断日志不可写，保留内存记录并继续处理故障")
        finally:
            if handler is not None:
                handler.close()
