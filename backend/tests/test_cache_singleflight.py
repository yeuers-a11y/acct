"""读路径缓存的并发合并与窄范围复用。"""
from __future__ import annotations

import concurrent.futures
import threading
import time
import uuid
from contextlib import contextmanager

import sqlalchemy

from app.core.db import engine as app_engine
from app.core.version_cache import cached_response
from app.ledger.cache import BoundedTTLCache, cache_for, clear_all
from app.ledger.engine import LedgerEngine


@contextmanager
def _statements():
    stmts: list[str] = []
    handler = lambda conn, cursor, statement, params, ctx, many: stmts.append(statement)
    sqlalchemy.event.listen(app_engine, "before_cursor_execute", handler)
    try:
        yield stmts
    finally:
        sqlalchemy.event.remove(app_engine, "before_cursor_execute", handler)


def _entry_aggregates(stmts: list[str]) -> list[str]:
    return [s for s in stmts if "FROM entry" in s and "GROUP BY" in s]


def _wait_for(condition, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.002)
    raise AssertionError("等待并发条件超时")


def test_同键并发只计算一次并共享结果():
    cache = BoundedTTLCache(maxsize=8, ttl_seconds=60)
    calls = 0
    barrier = threading.Barrier(8)

    def produce():
        nonlocal calls
        calls += 1
        _wait_for(lambda: cache.stats()["coalesced"] >= 1)
        return {"value": 42}

    def run():
        barrier.wait()
        return cache.get_or_set(("same",), produce)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: run(), range(8)))

    assert calls == 1, f"同键并发计算了 {calls} 次"
    assert all(r == {"value": 42} for r in results)
    assert cache.stats()["coalesced"] >= 1


def test_生产失败不烧键且并发等待者拿到同一次失败():
    cache = BoundedTTLCache(maxsize=8, ttl_seconds=60)
    calls = 0
    barrier = threading.Barrier(4)

    def fail():
        nonlocal calls
        calls += 1
        _wait_for(lambda: cache.stats()["coalesced"] >= 1)
        raise RuntimeError("database temporarily unavailable")

    def run():
        barrier.wait()
        return cache.get_or_set(("retry",), fail)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(run) for _ in range(4)]
        errors = []
        for future in futures:
            try:
                future.result()
            except RuntimeError as exc:
                errors.append(str(exc))

    assert errors == ["database temporarily unavailable"] * 4
    assert calls == 1
    assert cache.get_or_set(("retry",), lambda: "ok") == "ok"


def test_清空缓存后迟到结果不会回写():
    cache = BoundedTTLCache(maxsize=8, ttl_seconds=60)
    started = threading.Event()
    release = threading.Event()

    def produce():
        started.set()
        release.wait(2)
        return "old-result"

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(cache.get_or_set, ("key",), produce)
        assert started.wait(2)
        cache.clear()
        release.set()
        assert future.result() == "old-result"

    assert len(cache) == 0, "清空之后，旧的在途计算又把结果写回了缓存"
    assert cache.get_or_set(("key",), lambda: "new-result") == "new-result"


def test_清空缓存后新请求不加入清理前的旧计算():
    cache = BoundedTTLCache(maxsize=8, ttl_seconds=60)
    old_started = threading.Event()
    release_old = threading.Event()
    new_started = threading.Event()

    def produce_old():
        old_started.set()
        release_old.wait(2)
        return "old-result"

    def produce_new():
        new_started.set()
        return "new-result"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        old = pool.submit(cache.get_or_set, ("key",), produce_old)
        assert old_started.wait(2)
        cache.clear()
        new = pool.submit(cache.get_or_set, ("key",), produce_new)
        try:
            assert new_started.wait(1), "清理后的新请求仍在等待清理前的旧计算"
            assert new.result(timeout=1) == "new-result"
        finally:
            release_old.set()
        assert old.result(timeout=2) == "old-result"


def test_响应缓存同键并发只序列化一次():
    name = f"singleflight-test-{uuid.uuid4().hex}"
    key = ("response",)
    calls = 0
    barrier = threading.Barrier(6)

    def producer():
        nonlocal calls
        calls += 1
        _wait_for(lambda: cache_for(name, maxsize=8).stats()["coalesced"] >= 1)
        return {"amount": "100.00"}

    def run():
        barrier.wait()
        return cached_response(name, key, producer)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: run(), range(6)))

    assert calls == 1, f"同一响应并发过期计算了 {calls} 次"
    assert all(r == {"amount": "100.00"} for r in results)


def test_响应计算期间清缓存后旧结果不会回写():
    name = f"response-clear-{uuid.uuid4().hex}"
    cache = cache_for(name, maxsize=8)
    started = threading.Event()
    release = threading.Event()

    def old_producer():
        started.set()
        release.wait(2)
        return {"value": "old"}

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        old = pool.submit(cached_response, name, ("same",), old_producer)
        assert started.wait(2)
        cache.clear()
        assert cached_response(
            name, ("same",), lambda: {"value": "new"}) == {"value": "new"}
        release.set()
        assert old.result(timeout=2) == {"value": "old"}

    assert cache.get(("same",)) == b'{"value":"new"}', (
        "清理前开始的旧计算在完成后覆盖了清理后写入的新结果")


def test_窄科目发生额跨请求命中缓存(db, book, periods, subjects, make_voucher):
    make_voucher("2026-01-10", dr=[("1001", 100, "收")], cr=[("5001", 100, "收")],
                 posted=True)
    clear_all()
    sid = subjects["1001"].id
    top = periods[12].ord

    first = LedgerEngine.for_ledger(db, book.id, include_unposted=False)
    with _statements() as stmts:
        first._cum_movements(top, [sid], from_ord=1, exact_ancestors=False)
    assert len(_entry_aggregates(stmts)) == 1

    second = LedgerEngine.for_ledger(db, book.id, include_unposted=False)
    with _statements() as stmts:
        second._cum_movements(top, [sid], from_ord=1, exact_ancestors=False)
    assert not _entry_aggregates(stmts), "窄科目查询第二次仍打了发生额聚合，范围缓存没有写入"


def test_窄科目缓存写入后立即失效(db, book, periods, subjects, make_voucher):
    make_voucher("2026-01-10", dr=[("1001", 100, "收")], cr=[("5001", 100, "收")],
                 posted=True)
    clear_all()
    sid = subjects["1001"].id
    top = periods[12].ord

    before = LedgerEngine.for_ledger(db, book.id, include_unposted=False)
    before._cum_movements(top, [sid], from_ord=1, exact_ancestors=False)
    assert before.compute([sid], top)[sid].closing == 100

    make_voucher("2026-02-10", dr=[("1001", 50, "再收")], cr=[("5001", 50, "再收")],
                 posted=True)

    after = LedgerEngine.for_ledger(db, book.id, include_unposted=False)
    assert after.compute([sid], top)[sid].closing == 150, "写入后仍读到了窄范围缓存的旧值"
