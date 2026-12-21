"""测量规格命令、逐请求终态与运行中的规格版本。"""

from __future__ import annotations

import time
import uuid
from concurrent.futures import Future, InvalidStateError
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

from .measurement_spec import MeasurementSpec


@dataclass(frozen=True)
class MeasurementStatus:
    """每个 tag 最后改变定义的版本，允许订阅者跳过中间状态后直接对齐。"""

    revision: int
    tag_versions: Mapping[str, int]

    def __post_init__(self):
        object.__setattr__(self, "tag_versions", MappingProxyType(dict(self.tag_versions)))


@dataclass(frozen=True)
class MeasurementResult:
    change_id: int
    request_id: str
    action: str
    outcome: str
    message: str
    status: MeasurementStatus | None
    removed_tag: str = ""
    skipped_tags: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.outcome == "applied"


@dataclass(frozen=True)
class MeasurementSpecsChanged:
    """替换和单行删除都携带操作后的完整快照，跨 topic 使用同一编号序列。"""

    specs: tuple[MeasurementSpec, ...]
    change_id: int
    source: str = "ui"
    timestamp: float = field(default_factory=time.monotonic)
    removed_tag: str = ""
    skipped_tags: tuple[str, ...] = ()
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    completion: Future[MeasurementResult] = field(default_factory=Future, init=False, repr=False, compare=False)

    def __post_init__(self):
        object.__setattr__(self, "specs", tuple(self.specs))
        object.__setattr__(self, "skipped_tags", tuple(self.skipped_tags))
        # asyncio.wait_for 取消等待者时不能取消已经托付给控制面的业务命令。
        self.completion.set_running_or_notify_cancel()

    @property
    def action(self) -> str:
        return "remove" if self.removed_tag else "replace"

    @property
    def topic(self) -> str:
        return "measurement.remove" if self.removed_tag else "measurement.specs.changed"

    def complete(self, outcome: str, message: str,
                 status: MeasurementStatus | None = None) -> MeasurementResult | None:
        result = MeasurementResult(
            self.change_id, self.request_id, self.action, outcome, message,
            status, self.removed_tag, self.skipped_tags,
        )
        try:
            self.completion.set_result(result)
            return result
        except InvalidStateError:
            return None  # 同一请求被重复投递，只产生一个终态。
