"""
FeedbackCommand — 反馈 Worker 控制命令

UI 发布命令到 feedback.worker.command，FeedbackCommandWorker 消费后调用
FeedbackManager。这样 UI 不直接依赖 manager 的 async 写入 API。
"""

from __future__ import annotations

import time
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass, field
from typing import Any, Literal, Mapping, Optional

from scope.runtime.pid_controller import PidConfig
from .feedback_worker import FeedbackConfig

FeedbackAction = Literal[
    "add", "pause", "resume", "remove", "update_pid", "update_target", "load_batch",
    "set_setpoint",
]

# ``update_target`` 需要区分“未提供目标”与“显式移除目标（target=null）”。
TARGET_UNSET: Any = object()

_ERROR_MESSAGES: dict[str, str] = {
    "service_stopping": "反馈服务正在停止，命令未执行",
    "queue_full": "反馈命令队列已满，命令未入队，请稍后重试",
    "stale_command": "反馈命令已过期，未执行",
    "worker_not_found": "反馈任务不存在或已被移除",
    "invalid_value": "反馈参数无效，命令未执行",
    "execution_failed": "反馈命令执行失败，未生效",
}


def command_result_dto(command: "FeedbackCommand", result: Mapping[str, Any]) -> dict[str, Any]:
    """把 FeedbackControl/Future 的原始回执归一为 HTTP 层的统一反馈响应。

    核心回执沿用 ``{"ok": bool, "error": code, "message": str}`` 形状；HTTP 对外
    固定为 ``{ok, action, worker_id, request_id, change_id, error_code, message}``。
    ``error_code`` 在成功时为 ``None``。
    """
    ok = bool(result.get("ok"))
    message = result.get("message")
    error_code: Optional[str] = None
    if ok:
        if not isinstance(message, str) or not message:
            message = "反馈命令已应用"
    else:
        raw_code = result.get("error_code") or result.get("error") or "execution_failed"
        error_code = str(raw_code)
        if not isinstance(message, str) or not message or error_code in ("queue_full", "service_stopping"):
            message = _ERROR_MESSAGES.get(error_code, "反馈命令执行失败，未生效")
    return {
        "ok": ok,
        "action": command.action,
        "worker_id": command.worker_id,
        "request_id": command.request_id,
        "change_id": command.change_id,
        "error_code": error_code,
        "message": message,
    }


def command_timeout_dto(command: "FeedbackCommand") -> dict[str, Any]:
    """等待 completion 超时：结果未知，绝不推断成功或失败。"""
    dto = command_result_dto(command, {
        "ok": False,
        "error_code": "wait_timeout",
        "message": (
            "等待反馈命令完成回执超时；核心仍在后台执行或结果尚未回执，结果未知。"
            "请重新读取当前反馈状态，不要自动重试。"
        ),
    })
    dto["outcome"] = "unknown"
    return dto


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
    # update_target：原始目标（dict 或目标对象）或显式 None；未提供时为 TARGET_UNSET。
    # 兼容旧调用方：未提供时回退到 ``config.target``。
    target: Any = TARGET_UNSET
    # add：由 Manager 权威校验的原始配置文档（Web 不复制业务校验）。
    raw_config: Optional[dict] = None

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
