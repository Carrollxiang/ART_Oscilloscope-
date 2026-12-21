"""
FeedbackCommand — 反馈 Worker 控制命令

UI 发布命令到 feedback.worker.command，FeedbackCommandWorker 消费后调用
FeedbackManager。这样 UI 不直接依赖 manager 的 async 写入 API。
"""

from __future__ import annotations

import time
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass, field
from typing import Literal, Optional

from scope.runtime.pid_controller import PidConfig
from .feedback_worker import FeedbackConfig

FeedbackAction = Literal[
    "add", "pause", "resume", "remove", "update_pid", "update_target", "load_batch",
    "set_setpoint",
]


@dataclass
class FeedbackCommand:
    """反馈 Worker 控制命令。"""

    action: FeedbackAction
    worker_id: str
    change_id: int
    config: Optional[FeedbackConfig] = None
    pid_config: Optional[PidConfig] = None
    config_list: Optional[list[dict]] = None
    timestamp: float = field(default_factory=time.monotonic)
    setpoint: Optional[float] = None
    expected_pid_revision: Optional[int] = None
    request_id: str = ""
    completion: Optional[Future] = field(default=None, repr=False, compare=False)
    expected_measurement_revision: Optional[int] = None

    def complete(self, result: dict):
        """完成进程内回执；Future 不会通过 RPyC 暴露。"""
        if self.completion is not None and not self.completion.done():
            try:
                self.completion.set_result({
                    **result, "request_id": self.request_id, "worker_id": self.worker_id,
                })
            except InvalidStateError:
                # 应用退出与运行线程完成命令可能同时发生。
                pass
