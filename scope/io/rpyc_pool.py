"""
RpycConnectionPool — 按目标 (ip,port) 分组的共享 rpyc 连接池。

设计:
  - ConnectionPoolManager 单例管理全局池，引用计数自动回收
  - 每个 (ip,port) 一个 RpycConnectionPool 实例
  - asyncio 友好: acquire/release/close 均可 await
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from typing import Optional

import rpyc

logger = logging.getLogger(__name__)


@dataclass
class PoolConfig:
    """连接池配置"""
    min_size: int = 1                     # 最小保持连接数
    max_size: int = 4                     # 最大连接数
    acquire_timeout: float = 5.0          # 获取连接超时 (秒)
    idle_timeout: float = 60.0            # 空闲连接回收 (秒)
    connect_timeout: float = 3.0          # 新建连接超时 (秒)
    rpyc_config: Optional[dict] = None    # rpyc 连接 config 覆盖项 (默认注入 allow_* 标志)


class RpycConnectionPool:
    """
    单个 (ip, port) 目标的 rpyc 连接池。

    线程安全: threading.Lock + Condition 保护借还操作。
    健康检查: acquire 时 ping，死连接自动丢弃。
    """

    def __init__(self, ip: str, port: int, config: Optional[PoolConfig] = None):
        self._ip = ip
        self._port = port
        self._config = config or PoolConfig()
        self._rpyc_config_override = self._config.rpyc_config
        self._available: list[rpyc.Connection] = []
        self._in_use: set[int] = set()       # id(conn) 用于跟踪
        self._creating: int = 0              # 锁外建连中的数量 (防超限并发建连)
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._closed = False
        self._total_created = 0
        self._total_acquired = 0
        self._total_released = 0
        self._total_discarded = 0

    # ── 属性 ────────────────────────────────────────────────────

    @property
    def ip(self) -> str:
        return self._ip

    @property
    def port(self) -> int:
        return self._port

    @property
    def size(self) -> int:
        """当前池大小 (可用 + 在用)"""
        with self._lock:
            return len(self._available) + len(self._in_use)

    @property
    def metrics(self) -> dict:
        with self._lock:
            return {
                "ip": self._ip,
                "port": self._port,
                "available": len(self._available),
                "in_use": len(self._in_use),
                "total_created": self._total_created,
                "total_acquired": self._total_acquired,
                "total_released": self._total_released,
                "total_discarded": self._total_discarded,
            }

    # ── 核心操作 ─────────────────────────────────────────────────

    async def acquire(self) -> rpyc.Connection:
        """获取一个可用连接（asyncio 友好）。超时抛 TimeoutError。

        取消安全: rpyc.connect 在 executor 线程中执行, 无法被 asyncio
        取消中断。若调用方协程被取消 (如 manager 停止), 连接仍会建立;
        本方法会等待其完成后归还到池中, 避免连接泄漏。
        """
        loop = asyncio.get_running_loop()
        fut = loop.run_in_executor(None, self._acquire_sync)
        try:
            return await asyncio.shield(fut)
        except asyncio.CancelledError:
            async def _cleanup():
                try:
                    conn = await asyncio.shield(fut)
                    await self.release(conn)
                except BaseException:
                    pass
            loop.create_task(_cleanup())
            raise

    async def release(self, conn: rpyc.Connection):
        """在用连接由持有者归还，关闭池时不抢占正在执行的 RPC。"""
        with self._cond:
            if id(conn) not in self._in_use:
                logger.warning("release() called on unknown connection: %s", id(conn))
                return
            self._in_use.remove(id(conn))
            if not self._closed:
                self._available.append(conn)
                self._total_released += 1
                self._cond.notify()
                return
        await asyncio.to_thread(self._close_connection, conn)

    @staticmethod
    def _close_connection(conn):
        try:
            conn.close()
        except Exception:
            logger.debug("关闭 RPyC 连接失败", exc_info=True)

    async def close(self):
        with self._cond:
            self._closed = True
            available, self._available = self._available, []
            self._cond.notify_all()
        if available:
            await asyncio.gather(*(asyncio.to_thread(self._close_connection, c) for c in available))

    def _acquire_sync(self) -> rpyc.Connection:
        """锁内预留容量，锁外建连、ping 和关闭，避免阻塞其他 worker 的归还。"""
        deadline = time.monotonic() + self._config.acquire_timeout
        while True:
            with self._cond:
                if self._closed:
                    raise RuntimeError("连接池已关闭")
                if self._available:
                    conn = self._available.pop()
                elif len(self._in_use) + self._creating < self._config.max_size:
                    conn = None
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"连接池已满: {self._ip}:{self._port}")
                    self._cond.wait(remaining)
                    continue
                self._creating += 1  # 包括正在健康检查的连接

            reuse = conn is not None
            try:
                if reuse:
                    conn.ping()
                else:
                    conn = self._create_connection()
            except BaseException as exc:
                with self._cond:
                    self._creating -= 1
                    self._cond.notify_all()
                    if reuse:
                        self._total_discarded += 1
                if reuse:
                    self._close_connection(conn)
                    if isinstance(exc, Exception):
                        continue
                raise

            with self._cond:
                self._creating -= 1
                self._cond.notify_all()
                if not self._closed:
                    self._in_use.add(id(conn))
                    self._total_acquired += 1
                    return conn
            self._close_connection(conn)
            raise RuntimeError("连接池已关闭")

    def _create_connection(self) -> rpyc.Connection:
        """连接级超时，不修改进程共享的 socket 默认值。"""
        timeout = self._config.connect_timeout
        try:
            rpyc_cfg: dict = {
                "sync_request_timeout": timeout,
                "allow_public_attrs": True,
                "allow_pickle": True,
                "allow_all_attrs": True,
            }
            if self._rpyc_config_override:
                rpyc_cfg.update(self._rpyc_config_override)
            stream = rpyc.SocketStream.connect(self._ip, self._port, timeout=timeout)
            try:
                conn = rpyc.connect_stream(stream, config=rpyc_cfg)
            except BaseException:
                stream.close()
                raise
            self._total_created += 1
            # 注意: 此处不能访问需要持锁的属性 (如 size), 否则在
            # _acquire_sync 持锁调用的路径上会触发不可重入锁自死锁。
            logger.debug(
                "新连接 %s:%d (created=%d)",
                self._ip, self._port, self._total_created,
            )
            return conn
        except TimeoutError:
            logger.error("连接超时 %s:%d (%.1fs)", self._ip, self._port, timeout)
            raise
        except ConnectionRefusedError:
            logger.error("连接被拒绝 %s:%d — 服务器未运行？", self._ip, self._port)
            raise
        except OSError as e:
            logger.error("连接失败 %s:%d: %s", self._ip, self._port, e)
            raise


class ConnectionPoolManager:
    """
    全局连接池管理器（单例）。

    按 (ip, port) 分组合享连接池。引用计数管理：每个 worker 注册时
    acquire_pool()，销毁时 release_pool()。计数归零时自动关闭池。
    """

    _instance: Optional[ConnectionPoolManager] = None
    _pools: dict[tuple[str, int], RpycConnectionPool] = {}
    _refcount: dict[tuple[str, int], int] = {}
    _lock = threading.Lock()

    def __new__(cls) -> ConnectionPoolManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    @classmethod
    def acquire_pool(
        cls,
        ip: str,
        port: int,
        config: Optional[PoolConfig] = None,
    ) -> RpycConnectionPool:
        """获取或创建共享连接池（引用计数 +1）。"""
        key = (ip, port)
        with cls._lock:
            if key not in cls._pools:
                cls._pools[key] = RpycConnectionPool(ip, port, config)
                cls._refcount[key] = 0
            cls._refcount[key] += 1
            logger.debug(
                "acquire_pool %s:%d refcount=%d",
                ip, port, cls._refcount[key],
            )
            return cls._pools[key]

    @classmethod
    async def release_pool(cls, ip: str, port: int):
        """释放引用计数。归零时关闭池。"""
        key = (ip, port)
        with cls._lock:
            if key not in cls._refcount:
                return
            cls._refcount[key] -= 1
            logger.debug(
                "release_pool %s:%d refcount=%d",
                ip, port, cls._refcount[key],
            )
            if cls._refcount[key] > 0:
                return
            pool = cls._pools.pop(key, None)
            del cls._refcount[key]

        if pool:
            await pool.close()
            logger.info("连接池已关闭 %s:%d", ip, port)

    @classmethod
    async def close_all(cls):
        """关闭所有连接池。"""
        with cls._lock:
            keys = list(cls._pools.keys())
            pools = {k: cls._pools.pop(k) for k in keys}
            cls._refcount.clear()

        for (ip, port), pool in pools.items():
            await pool.close()
            logger.info("close_all: 连接池已关闭 %s:%d", ip, port)
