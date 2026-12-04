"""``capabilities._book`` 的请求内缓存：同一次请求只查一次，跨请求立刻生效。

**为什么需要它。** 共享卡工作台对每个成员账套会连着调 ``period_list`` /
``subject_read`` / ``detail_ledger_read`` 三个能力，而这三个各自都要先过
「授权 + 取账套行」这道 —— 同一个账套于是被读 3~4 遍。实测一张 2 账套的卡
``get_shared_card_voucher_links`` 要发 45 条 SQL，其中 12 条是这道重复。

**为什么按会话缓存是安全的。** 授权与账套行在同一个事务快照里不可能变，
而缓存的作用域是**会话**、不是时间 —— 所以不引入任何「读到旧值」的窗口。
跨请求一律重查：撤授权、停用、改角色必须立刻生效。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete, event

from app.accounting import capabilities as caps
from app.core.db import SessionLocal, engine as app_engine
from app.models import Book, UserBook
from app.models.system import SysUser


@pytest.fixture
def member_book(db, admin_user):
    """一本 admin 有授权的账套。"""
    from app.accounting.periods import create_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart

    tag = uuid.uuid4().hex[:8]
    book = Book(company_name=f"缓存公司{tag}", name=f"缓存账套{tag}",
                start_year=2026, start_month=1)
    db.add(book)
    db.flush()
    create_periods(db, book)
    install_chart(db, book.id)
    by = ensure_book_year(db, book, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
    db.commit()
    db.refresh(book)
    return book


def test_同一次请求内只查一次授权(db, admin_user, member_book):
    """同一会话里连着调三个能力，授权查询只该发一次。"""
    seen = {"n": 0}

    def before(conn, cursor, statement, params, context, executemany):
        if "sys_user_book" in statement and "JOIN" not in statement.upper():
            seen["n"] += 1

    event.listen(app_engine, "before_cursor_execute", before)
    try:
        caps.period_list(db, admin_user, member_book.id)
        caps.subject_read(db, admin_user, member_book.id, 2026)
        caps.book_read(db, admin_user, member_book.id)
    finally:
        event.remove(app_engine, "before_cursor_execute", before)
    assert seen["n"] <= 1, (
        f"同一会话里把授权查了 {seen['n']} 次：应当按会话缓存")


def test_撤授权后下一次调用立刻被挡(db, admin_user, member_book):
    """缓存不许跨请求 —— 撤掉授权之后，下一次调用必须 403。"""
    from fastapi import HTTPException

    with SessionLocal() as first:
        assert caps._book(first, admin_user, member_book.id).id == member_book.id

    db.execute(delete(UserBook).where(
        UserBook.user_id == admin_user.id, UserBook.book_id == member_book.id))
    db.commit()

    with SessionLocal() as second:
        with pytest.raises(HTTPException) as exc:
            caps._book(second, admin_user, member_book.id)
    assert exc.value.status_code == 403, (
        "撤授权后下一次调用必须立刻被挡，不能命中上一次请求留下的缓存")


def test_换了用户不能命中别人的缓存(db, admin_user, member_book):
    """缓存键带用户 id —— 另一个用户不能借前一个用户的授权结果读到账套。"""
    from fastapi import HTTPException

    other = SysUser(username=f"other_{uuid.uuid4().hex[:8]}",
                    password_hash="x", real_name="另一个", active=True,
                    is_admin=False)
    db.add(other)
    db.commit()

    with SessionLocal() as s:
        assert caps._book(s, admin_user, member_book.id).id == member_book.id
        with pytest.raises(HTTPException) as exc:
            caps._book(s, other, member_book.id)
    assert exc.value.status_code == 403
