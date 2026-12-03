"""
FeedbackManager — 反馈管理器（简化调度器）

职责:
  - 持有唯一的 EventBus 订阅
  - 管理 worker 生命周期
  - 并发分发数据给所有 worker
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from typing import Optional

from scope.model.enums import SlotStatus
from scope.runtime import EventBus
from scope.runtime import FeedbackStatusSnapshot, FeedbackWorkerStatus
from scope.runtime.pid_controller import PidConfig
from .feedback_worker import (
    Ad9910Target,
    DACTarget,
    FeedbackConfig,
    FeedbackWorker,
    RtmqTarget,
    target_from_dict,
    target_to_dict,
)

logger = logging.getLogger(__name__)

# 反馈状态发布节流: 分发循环每帧触发, 全量快照最多 10Hz 发布,
# 避免高频 feedback.status 快照在 UI 主线程产生不必要的刷新压力。
STATUS_PUBLISH_INTERVAL_S: float = 0.1


class FeedbackManager:
    """反馈管理器 — 数据分发 + 生命周期管理"""

    def __init__(self, event_bus: Optional[EventBus] = None):
        self._event_bus = event_bus
        self._workers: dict[str, FeedbackWorker] = {}
        self._queue = None
        self._lock = asyncio.Lock()
        self._running = False
        self._dispatch_task = None
        self._last_status_ts: float = 0.0

    # ── 生命周期 ───────────────────────────────────────────────

    async def start(self):
        """启动管理器（开始分发协程）"""
        if self._running:
            return

        self._running = True
        if self._event_bus and self._queue is None:
            self._queue = self._event_bus.subscribe("frame.fitted")
        self._dispatch_task = asyncio.create_task(self._dispatch_loop())
        logger.info("FeedbackManager started")

    async def stop(self):
        """停止管理器"""
        self._running = False
        await self.stop_all_workers()
        if self._dispatch_task:
            self._dispatch_task.cancel()
            self._dispatch_task = None
        if self._event_bus and self._queue is not None:
            self._event_bus.unsubscribe("frame.fitted", self._queue)
            self._queue = None
        logger.info("FeedbackManager stopped")

    # ── Worker 管理 ───────────────────────────────────────────

    async def add_worker(
        self,
        config: FeedbackConfig,
        publish: bool = True,
    ) -> str:
        """添加反馈 worker"""
        if config.worker_id in self._workers:
            raise KeyError(f'worker_id "{config.worker_id}" already exists')

        worker = FeedbackWorker(config)

        async with self._lock:
            self._workers[config.worker_id] = worker

        await worker.start()
        logger.info(f'FeedbackWorker "{config.worker_id}" added (measurement={config.measurement_key})')
        if publish:
            self._publish_status()
        return config.worker_id

    async def remove_worker(self, worker_id: str) -> Optional[FeedbackWorker]:
        """移除反馈 worker"""
        async with self._lock:
            worker = self._workers.pop(worker_id, None)

        if worker:
            await worker.stop()
            logger.info(f'FeedbackWorker "{worker_id}" removed')
            self._publish_status()
        return worker

    async def pause_worker(self, worker_id: str):
        """暂停指定 worker"""
        async with self._lock:
            worker = self._workers.get(worker_id)
        if worker:
            await worker.pause()
            self._publish_status()

    async def resume_worker(self, worker_id: str):
        """恢复指定 worker"""
        async with self._lock:
            worker = self._workers.get(worker_id)
        if worker:
            await worker.resume()
            self._publish_status()

    async def stop_all_workers(self):
        """停止所有 worker"""
        async with self._lock:
            workers = list(self._workers.values())
        for worker in workers:
            await worker.stop()

    async def update_worker_pid(
        self, worker_id: str, pid_config: PidConfig, expected_pid_revision=None,
    ):
        """更新指定 worker 的 PID 参数"""
        async with self._lock:
            worker = self._workers.get(worker_id)
        if worker:
            if expected_pid_revision is not None and expected_pid_revision != worker.pid_revision:
                raise ValueError("PID configuration changed; reopen the editor")
            worker.update_pid_config(pid_config)
            self._publish_status()
        else:
            raise KeyError(f'worker_id "{worker_id}" not found')

    async def set_worker_setpoint(self, worker_id: str, value: float) -> dict:
        async with self._lock:
            worker = self._workers.get(worker_id)
            if worker is None:
                raise KeyError(f'worker_id "{worker_id}" not found')
            result = worker.set_setpoint(value)
            self._publish_status()
            return result

    def feedback_worker_snapshot(self, worker_id: Optional[str] = None):
        """仅在运行线程调用，返回无运行对象引用的独立数据。"""
        workers = dataclasses.asdict(self._build_status_snapshot())["workers"]
        if worker_id is None:
            return workers
        for worker in workers:
            if worker["worker_id"] == worker_id:
                return worker
        raise KeyError(f'worker_id "{worker_id}" not found')

    async def update_worker_target(self, worker_id: str, target):
        """更新指定 worker 的目标设备（停止→更新→重建 sender）。

        注意: 不调用 worker.start() —— start() 内部会再次 _create_sender()
        覆盖此处新建的 sender, 导致旧 sender 及其连接池引用泄漏。
        此处仅创建一次 sender 并恢复 RUNNING (保留 PID 状态)。
        """
        async with self._lock:
            worker = self._workers.get(worker_id)
        if not worker:
            raise KeyError(f'worker_id "{worker_id}" not found')

        await worker.stop()
        worker._target = target
        worker._sender = worker._create_sender()
        worker._sender_error = ""
        worker._first_send_logged = False
        # 对齐 resume(): 清除自动暂停原因/趋势窗口/失败冷却, 换目标后全新开始
        worker._stop_reason = ""
        worker._trend_errors.clear()
        worker._next_retry_ts = 0.0
        worker._status = SlotStatus.RUNNING
        logger.info(
            'FeedbackWorker "%s" target updated to %s (sender %s)',
            worker_id,
            type(target).__name__ if target else "none",
            "OK" if worker._sender or target is None else "FAILED",
        )
        self._publish_status()

    # ── 配置管理 ───────────────────────────────────────────────

    def get_config(self) -> list[dict]:
        """导出所有 worker 配置（用于保存）"""
        return [
            {
                "worker_id": w.worker_id,
                "measurement_key": w.measurement_key,
                "pid_config": dataclasses.asdict(w.pid_config),
                "target": target_to_dict(w.target),
            }
            for w in self._workers.values()
        ]

    async def load_config(self, config_list: list[dict]):
        """加载配置（重建所有 worker）"""
        # 清空现有 worker
        await self.stop_all_workers()
        async with self._lock:
            self._workers.clear()

        # 重新创建
        for item in config_list:
            pid_config = PidConfig(**item["pid_config"])
            worker_config = FeedbackConfig(
                worker_id=item["worker_id"],
                measurement_key=item["measurement_key"],
                pid_config=pid_config,
                target=target_from_dict(item.get("target")),
            )
            await self.add_worker(worker_config, publish=False)

        self._publish_status()

    # ── 数据分发 ───────────────────────────────────────────────

    async def _dispatch_snapshot(self, snapshot):
        """把一帧测量快照分发给所有非 IDLE worker。

        无效测量项 (如比值分母接近 0) 不走 PID: 直接让对应 worker
        自动暂停并记录原因, 避免用无效值计算 delta。
        """
        flat = snapshot.as_flat_dict()
        invalid_reasons = getattr(snapshot, "invalid_reasons", None) or {}

        tasks = []
        async with self._lock:
            for worker in self._workers.values():
                # RUNNING/PAUSED 都接收帧: PAUSED 在 process() 内
                # 只刷新订阅值 (last_value/last_error), 不执行
                # PID 计算与发送; IDLE (已停止) 不接收, 停止即停订阅。
                if worker.status == SlotStatus.IDLE:
                    continue
                key = worker.measurement_key
                reason = invalid_reasons.get(key)
                if reason:
                    worker.report_invalid(reason)
                    continue
                value = flat.get(key)
                if value is not None:
                    tasks.append(worker.process(value))

        if tasks:
            # 注意: 不能对 process 施加帧级 wait_for 超时。
            # rpyc 建连/调用最坏可达 18s (3s × 6 次退避重试),
            # 取消无法中断 executor 线程中的同步调用, 只会导致
            # 连接泄漏与业务调用静默丢失。网络超时由连接池自身
            # (connect_timeout / acquire_timeout) 兜底, 并发
            # 堆积由 FeedbackWorker 的 in-flight 标志防重叠。
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _dispatch_loop(self):
        """分发协程：订阅 → 提取 → 并发分发"""
        if not self._queue:
            logger.warning("FeedbackManager dispatch loop: no queue (event_bus not set)")
            return

        while self._running:
            try:
                snapshot = self._queue.get_nowait()
                if snapshot is not None:
                    await self._dispatch_snapshot(snapshot)

                    # 状态发布节流 (最多 10Hz): 状态快照是给 UI 的,
                    # 帧级频率发布徒增主线程压力, 且 UIBridge 本身丢旧留新。
                    now = time.monotonic()
                    if now - self._last_status_ts >= STATUS_PUBLISH_INTERVAL_S:
                        self._publish_status()
                        self._last_status_ts = now
                    await asyncio.sleep(0)  # 有数据 → 让出控制权，不延后批处理
                else:
                    await asyncio.sleep(0.01)  # 空队列 → 休眠 10ms 避免忙等

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"FeedbackManager dispatch error: {e}")
                await asyncio.sleep(0.1)

    # ── 状态发布 ───────────────────────────────────────────────

    def _publish_status(self):
        """发布当前 worker 状态快照到 feedback.status topic。"""
        if not self._event_bus:
            return
        snapshot = self._build_status_snapshot()
        self._event_bus.publish("feedback.status", snapshot)

    def _build_status_snapshot(self) -> FeedbackStatusSnapshot:
        """构建当前全部 worker 状态快照。"""
        workers = list(self._workers.values())
        worker_statuses = []
        running_count = 0
        for w in workers:
            if w.status == SlotStatus.RUNNING:
                running_count += 1
            chain_type, target_info = _extract_target_info(w.target)
            worker_statuses.append(FeedbackWorkerStatus(
                worker_id=w.worker_id,
                status=w.status.value,
                measurement_key=w.measurement_key,
                last_value=w.last_value,
                last_error=w.last_error,
                errors_std=w._pid.errors_std,
                errors_count=w._pid.errors_count,
                frames_processed=w.frames_processed,
                preset_value=w.pid_config.preset_value,
                deadband=w.pid_config.deadband,
                kp=w.pid_config.kp,
                ki=w.pid_config.ki,
                kd=w.pid_config.kd,
                output_limit=w.pid_config.output_limit,
                i_limit=w.pid_config.i_limit,
                window_size=w.pid_config.window_size,
                max_error_ratio=w.pid_config.max_error_ratio,
                trend_window=w.pid_config.trend_window,
                chain_type=chain_type,
                target_info=target_info,
                sender_error=w._sender_error,
                stop_reason=w.stop_reason,
                frames_skipped=w.frames_skipped,
                pid_revision=w.pid_revision,
            ))
        return FeedbackStatusSnapshot(
            workers=worker_statuses,
            running_count=running_count,
            total_count=len(workers),
        )

    # ── 状态查询 ───────────────────────────────────────────────

    def list_workers(self) -> list[dict]:
        """列出所有 worker 状态（含运行时数据）"""
        return [
            {
                "worker_id": w.worker_id,
                "status": w.status.value,
                "measurement_key": w.measurement_key,
                "preset_value": w.pid_config.preset_value,
                "deadband": w.pid_config.deadband,
                "last_value": w.last_value,
                "last_error": w.last_error,
                "errors_std": w._pid.errors_std,
                "errors_count": w._pid.errors_count,
                "frames_processed": w.frames_processed,
                "kp": w.pid_config.kp,
                "ki": w.pid_config.ki,
                "kd": w.pid_config.kd,
                "output_limit": w.pid_config.output_limit,
                "i_limit": w.pid_config.i_limit,
                "window_size": w.pid_config.window_size,
            }
            for w in self._workers.values()
        ]

    def get_active_count(self) -> tuple[int, int]:
        """返回 (running_count, total_count)"""
        running = sum(
            1 for w in self._workers.values()
            if w.status == SlotStatus.RUNNING
        )
        return running, len(self._workers)

    def get_worker_target(self, worker_id: str):
        """获取指定 worker 的 target config（UI 编辑用）。"""
        worker = self._workers.get(worker_id)
        return worker.target if worker else None


# ── 辅助函数 ─────────────────────────────────────────────────

def _extract_target_info(target) -> tuple[str, str]:
    """从 TargetConfig 提取 (chain_type, target_info)"""
    if target is None:
        return ("none", "")
    if isinstance(target, Ad9910Target):
        return ("ad9910", f"{target.ip}:{target.port}")
    if isinstance(target, RtmqTarget):
        return ("rtmq", f"{target.ip}:{target.port}")
    if isinstance(target, DACTarget):
        return ("dac", f"{target.ip}:{target.port}")
    return ("unknown", "")
