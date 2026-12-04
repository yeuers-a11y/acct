"""``caliber.all_periods`` 的请求内缓存：同一次请求只查一次，跨请求立刻生效。

**为什么需要它。** 一次工具调用里「这个账套有哪些期间」会被问好几遍：
``ledger_balance`` 先拿年度范围、算结转窗口时又要一次；``accounting_context``
同样两遍。实测 ``ledger_balance`` 一次调用发 19 条 SQL，其中 3 条是
``SELECT period.*`` —— 而期间表**在同一个事务快照里不可能变**。

**为什么按会话缓存是安全的。** 缓存的作用域是**会话**、不是时间，所以不引入
任何「读到旧值」的窗口。跨请求一律重查：加年度、结账、反结账必须立刻生效。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import event

from app.core.db import SessionLocal, engine as app_engine
from app.mcp import caliber
from app.models import Book, UserBook
from app.models.system import SysUser


@pytest.fixture
def member_book(db, admin_user):
    """一本 admin 有授权、铺了 12 个期间的账套。"""
    from app.accounting.periods import create_periods

    tag = uuid.uuid4().hex[:8]
    book = Book(company_name=f"期间缓存公司{tag}", name=f"期间缓存账套{tag}",
                start_year=2026, start_month=1)
    db.add(book)
    db.flush()
    create_periods(db, book)
    db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
    db.commit()
    db.refresh(book)
    return book


def _count_period_selects(fn):
    """跑 ``fn()``，数一数期间发了几条查 ``period`` 全列的 SELECT。"""
    seen = {"n": 0}

    def before(conn, cursor, statement, params, context, executemany):
        if "FROM period " in statement and "JOIN" not in statement:
            seen["n"] += 1

    event.listen(app_engine, "before_cursor_execute", before)
    try:
        fn()
    finally:
        event.remove(app_engine, "before_cursor_execute", before)
    return seen["n"]


def test_同一会话里问两遍只查一次库(member_book):
    """``ledger_balance`` 会在同一事务里把期间表问两遍 —— 第二遍不该重查。"""
    with SessionLocal() as s:
        first = caliber.all_periods(s, member_book.id)
        n = _count_period_selects(lambda: caliber.all_periods(s, member_book.id))
    assert n == 0, (
        f"同一会话里第二遍又发了 {n} 条查 period 的 SQL：应当按会话缓存")
    assert len(first) == 12
    assert [p.ord for p in first] == sorted(p.ord for p in first), "顺序须按 ord 升序"


def test_返回的是副本改不动缓存(member_book):
    """调用方拿到的是 list —— 原地改它不能污染缓存里那一份。"""
    with SessionLocal() as s:
        first = caliber.all_periods(s, member_book.id)
        first.clear()
        second = caliber.all_periods(s, member_book.id)
    assert len(second) == 12, "调用方清空自己那一份，缓存里的不能跟着空"


def test_按期间编码定位不再单独查库(member_book):
    """``find_period_by_code`` 走同一份期间清单，一次调用只该有一条 SELECT。

    ``ledger_balance`` / ``search_vouchers`` / ``monthly_detail`` 等都会先拿
    期间清单、再定位具体某期；定位若自己再查一遍库，就是同一次事务里把
    同一张只读表读两次。
    """
    with SessionLocal() as s:
        caliber.all_periods(s, member_book.id)
        n = _count_period_selects(
            lambda: caliber.find_period_by_code(s, member_book.id, "2026-07"))
    assert n == 0, f"期间清单已在会话里，定位又发了 {n} 条 SQL"


def test_按期间编码定位仍给出范围原因(member_book):
    """复用缓存不能让错误文案退化 —— 「启用之前 / 还没到」仍是两句话。"""
    with SessionLocal() as s:
        with pytest.raises(caliber.McpPeriodError, match="启用之前"):
            caliber.find_period_by_code(s, member_book.id, "2025-12")
        with pytest.raises(caliber.McpPeriodError, match="还没有到"):
            caliber.find_period_by_code(s, member_book.id, "2028-01")


def test_新加年度后下一次调用立刻看得到(member_book, db):
    """缓存不许跨请求 —— 加了一个年度之后，下一次调用必须立刻看到。"""
    with SessionLocal() as first:
        assert len(caliber.all_periods(first, member_book.id)) == 12

    from app.accounting.periods import ensure_periods

    ensure_periods(db, member_book, 2027)
    db.commit()

    with SessionLocal() as second:
        rows = caliber.all_periods(second, member_book.id)
    assert len(rows) == 24, "新加的年度必须立刻看得到，不能命中上一次请求的缓存"


def test_换账套不能命中别人的缓存(member_book, db, admin_user):
    """缓存键带 book_id —— 另一本账不能借前一本的期间清单。"""
    tag = uuid.uuid4().hex[:8]
    other = Book(company_name=f"另一家{tag}", name=f"另一本{tag}",
                 start_year=2025, start_month=1)
    db.add(other)
    db.flush()
    from app.accounting.periods import create_periods
    create_periods(db, other)
    db.commit()

    with SessionLocal() as s:
        mine = caliber.all_periods(s, member_book.id)
        theirs = caliber.all_periods(s, other.id)
    assert len(mine) == 12
    assert len(theirs) == 12
    assert {p.book_id for p in theirs} == {other.id}, "另一本账不能拿到前一本的期间"


def test_缓存不会随调用次数一直涨(member_book):
    """会话关掉之后它留下的条目必须被清掉 —— 否则这就是一个内存泄漏。

    **曾经的真缺陷。** 值里存的是会话本身（强引用），于是那个会话永远不会被
    GC：``_session_alive`` 恒为真、清理逻辑一次都不生效。实测连着调 120 次
    ``ledger_balance``，这个字典从 0 条涨到 120 条、**一个都没清掉**。
    改成弱引用之后会话一关就被回收，条目随之失效。
    """
    import gc

    caliber._ALL_PERIODS_CACHE.clear()
    for index in range(200):
        with SessionLocal() as s:
            caliber.all_periods(s, member_book.id)
        # 周期性回收：这条用例验的是「缓存不持有强引用」，不该依赖 CPython
        # 恰好在某一次 collect 里把几百个会话一起收掉。
        if index % 25 == 24:
            gc.collect()
    gc.collect()
    # 触发一次写入，让清理逻辑有机会跑（条目数超阈值才清）。
    with SessionLocal() as s:
        caliber.all_periods(s, member_book.id)
    gc.collect()
    left = len(caliber._ALL_PERIODS_CACHE)
    assert left < 64, (
        f"200 次调用之后还留着 {left} 条：会话关了却不清理，等于内存泄漏")
