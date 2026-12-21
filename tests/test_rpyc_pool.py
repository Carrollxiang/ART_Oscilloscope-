"""
RpycConnectionPool 单元测试

使用 mock 避免真实 rpyc 连接。策略：通过池实例的 _create_connection 方法注入 mock。
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from scope.io.rpyc_pool import PoolConfig, RpycConnectionPool, ConnectionPoolManager


def make_mock_conn(ping_ok=True):
    """创建模拟 rpyc.Connection，默认 ping 成功"""
    conn = MagicMock()
    conn.ping.return_value = None
    return conn


@pytest.fixture
def pool():
    """创建测试用池（min=0, max=4, 超时 1s），_create_connection 返回 mock"""
    cfg = PoolConfig(min_size=0, max_size=4, acquire_timeout=1.0)
    p = RpycConnectionPool("127.0.0.1", 9999, cfg)
    mock_conn = make_mock_conn()
    # mock _create_connection 并保持 _total_created 计数
    def _mock_create():
        p._total_created += 1
        return mock_conn
    p._create_connection = _mock_create
    p._mock_conn = mock_conn
    yield p
    asyncio.run(p.close())


# ── 初始化 ─────────────────────────────────────────────────────


# ── acquire / release ──────────────────────────────────────────

class TestAcquireRelease:

    async def test_acquire_reuse(self, pool):
        """release 后 acquire 复用连接"""
        assert pool.size == 0
        conn1 = await pool.acquire()
        assert conn1 is pool._mock_conn and pool._total_acquired == 1
        assert pool.size == 1

        await pool.release(conn1)
        assert pool.size == 1
        assert len(pool._available) == 1

        conn2 = await pool.acquire()
        assert conn2 is conn1  # 复用同一连接
        assert pool._total_created == 1  # 没有新建

    async def test_acquire_discard_dead(self, pool):
        """acquire 时 ping 失败则丢弃死连接"""
        pool._available.append(pool._mock_conn)  # 将当前 mock 放入 available
        pool._mock_conn.ping.side_effect = Exception("dead")

        new_mock = make_mock_conn()
        def _new_create():
            pool._total_created += 1
            return new_mock
        pool._create_connection = _new_create

        conn = await pool.acquire()
        assert conn is new_mock  # 死连接被丢弃，拿到新建的
        assert pool._total_discarded == 1
        assert pool._total_created == 1  # 创建了新的

    async def test_acquire_max_size_timeout(self):
        """池满时等待，超时抛 TimeoutError"""
        cfg = PoolConfig(min_size=0, max_size=1, acquire_timeout=0.5)
        p = RpycConnectionPool("127.0.0.1", 9999, cfg)
        mock_conn = make_mock_conn()
        def _create():
            p._total_created += 1
            return mock_conn
        p._create_connection = _create

        conn = await p.acquire()  # 占满单槽
        with pytest.raises(TimeoutError):
            await p.acquire()  # 超时
        await p.release(conn)
        await p.close()

    async def test_release_unknown(self, pool):
        """release 未知连接不崩溃"""
        unknown = MagicMock()
        before = pool.metrics.copy()
        await pool.release(unknown)
        assert pool.metrics == before
        unknown.close.assert_not_called()

    async def test_acquire_connection_failure(self):
        """连接失败抛异常"""
        p = RpycConnectionPool("10.0.0.1", 9999)
        p._create_connection = MagicMock(side_effect=Exception("connection refused"))
        with pytest.raises(Exception, match="connection refused"):
            await p.acquire()
        assert p.size == 0 and not p._in_use
        await p.close()

    async def test_metrics(self, pool):
        """metrics 返回正确统计"""
        await pool.acquire()
        m = pool.metrics
        assert m["ip"] == "127.0.0.1"
        assert m["port"] == 9999
        assert m["total_created"] == 1
        assert m["total_acquired"] == 1


# ── ConnectionPoolManager ──────────────────────────────────────

class TestConnectionPoolManager:
    def setup_method(self):
        ConnectionPoolManager._pools.clear()
        ConnectionPoolManager._refcount.clear()


    @pytest.mark.asyncio
    async def test_acquire_release_refcount(self):
        first = ConnectionPoolManager.acquire_pool("10.0.0.1", 3251)
        second = ConnectionPoolManager.acquire_pool("10.0.0.1", 3251)
        assert first is second
        assert ConnectionPoolManager._refcount[("10.0.0.1", 3251)] == 2

        await ConnectionPoolManager.release_pool("10.0.0.1", 3251)
        assert ConnectionPoolManager._refcount[("10.0.0.1", 3251)] == 1
        assert ("10.0.0.1", 3251) in ConnectionPoolManager._pools
        with patch.object(first, "close", new_callable=AsyncMock) as close:
            await ConnectionPoolManager.release_pool("10.0.0.1", 3251)
            close.assert_awaited_once()
        assert ("10.0.0.1", 3251) not in ConnectionPoolManager._pools


    @pytest.mark.asyncio
    async def test_release_pool_unknown(self):
        live = ConnectionPoolManager.acquire_pool("10.0.0.1", 3251)
        await ConnectionPoolManager.release_pool("no-such", 1234)
        assert ConnectionPoolManager._pools == {("10.0.0.1", 3251): live}
        assert ConnectionPoolManager._refcount == {("10.0.0.1", 3251): 1}
        await ConnectionPoolManager.close_all()

    @pytest.mark.asyncio
    async def test_close_all(self):
        ConnectionPoolManager.acquire_pool("10.0.0.1", 3251)
        ConnectionPoolManager.acquire_pool("10.0.0.2", 18861)
        await ConnectionPoolManager.close_all()
        assert len(ConnectionPoolManager._pools) == 0


# ── 并发安全回归 (自死锁 / 取消安全) ────────────────────────────


async def test_ping_outside_pool_lock_and_closed_borrower_releases_once():
    import threading

    pool = RpycConnectionPool("127.0.0.1", 7777)
    conn = make_mock_conn()
    pool._available.append(conn)
    entered, finish = threading.Event(), threading.Event()

    def ping():
        entered.set()
        assert finish.wait(3)

    conn.ping.side_effect = ping
    task = asyncio.create_task(pool.acquire())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert not pool._lock.locked(), "ping 不能阻塞其他 worker 归还连接"
    finally:
        finish.set()
    assert await task is conn
    await pool.close()
    conn.close.assert_not_called()
    await pool.release(conn)
    conn.close.assert_called_once()
    assert pool.size == 0


async def test_close_idle_connections_once_off_event_loop():
    import threading

    pool = RpycConnectionPool("127.0.0.1", 7777)
    main = threading.get_ident()
    calls = []
    conn = make_mock_conn()
    conn.close.side_effect = lambda: calls.append(threading.get_ident())
    pool._available.append(conn)
    await pool.close()
    await pool.close()
    assert len(calls) == 1 and calls[0] != main


async def test_acquire_real_loopback_connection_does_not_deadlock():
    import threading
    import rpyc
    from rpyc.utils.server import ThreadedServer

    class Service(rpyc.Service):
        def exposed_ping(self):
            return "pool-connected"

    server = ThreadedServer(Service, hostname="127.0.0.1", port=0, auto_register=False)
    server._listen()
    thread = threading.Thread(target=server.start, daemon=True)
    thread.start()
    pool = RpycConnectionPool("127.0.0.1", server.port, PoolConfig(connect_timeout=2, acquire_timeout=2))
    try:
        conn = await asyncio.wait_for(pool.acquire(), 3)
        assert await asyncio.to_thread(conn.root.ping) == "pool-connected"
        await pool.release(conn)
        assert pool.metrics["available"] == 1
    finally:
        await pool.close()
        server.close()
        thread.join(timeout=3)
        assert not thread.is_alive()


async def test_cancel_during_connection_creation_releases_once_and_pool_remains_usable(pool):
    import threading
    entered, finish = threading.Event(), threading.Event()
    original = pool._create_connection

    def create():
        entered.set()
        assert finish.wait(3)
        return original()

    pool._create_connection = create
    task = asyncio.create_task(pool.acquire())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        finish.set()

    async def released():
        while pool.metrics["total_released"] != 1:
            await asyncio.sleep(0.002)

    await asyncio.wait_for(released(), 2)
    assert pool.metrics["available"] == 1 and pool.metrics["in_use"] == 0
    conn = await pool.acquire()
    assert conn is pool._mock_conn and pool.metrics["total_created"] == 1
    await pool.release(conn)
    assert pool.metrics["available"] == 1 and pool.metrics["total_released"] == 2
