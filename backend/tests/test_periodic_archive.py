"""周期记账与共享卡对「收起来的账套」照常读写。

**归档是界面上的隐藏，不是数据边界** —— 这条判据写在
``app/accounting/archive.py`` 里：收起来的账套只是从默认列表里收走，
没有授权的人照样进不去；但**宿主自己的后台流程**（每日 07:17 的周期记账
扫描、共享卡对账）该能碰到它。

2026-11-23 那次线上失败就是这么来的：``app/periodic/ctx.py`` 读自己那四张
表时直接调 ``get_my_book``，撞上了归档会话闸门；两本收着的账（租金、物业）
把整轮扫描拖成 FAILED，凭证一张也没记上。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models import Book, SysUser, UserBook, Voucher
from app.models.periodic import PeriodicRule, PeriodicRun
from app.periodic.ctx import Ctx
from app.periodic.service import monthly_posting


def _archive(db, user_id: int, book_id: int) -> None:
    """把这本账收起来，并让用户的归档会话过期（闸门的判据）。"""
    link = db.scalar(select(UserBook).where(
        UserBook.user_id == user_id, UserBook.book_id == book_id))
    link.archived = True
    link.archive_hits = 5
    link.archive_at = datetime.now(timezone.utc)
    user = db.get(SysUser, user_id)
    user.archive_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()


def _rule(book_id: int) -> PeriodicRule:
    """一条每月 1 号记 12000 元房租的规则。"""
    return PeriodicRule(
        book_id=book_id,
        name="办公室租金",
        day_of_month=1,
        amount="12000.00",
        entries=[
            {"code": "560207", "direction": "DEBIT",
             "amount": "12000.00", "summary": "房屋租赁费"},
            {"code": "1002", "direction": "CREDIT",
             "amount": "12000.00", "summary": ""},
        ],
        remark="", attachments=1, enabled=True,
        start_label="", end_label="", sort_no=0,
    )


def _other_book(db, user) -> Book:
    """另一个账号的账 —— 当前用户对它没有授权。"""
    tag = uuid.uuid4().hex[:8]
    other = Book(company_name=f"别家公司{tag}", name=f"别人的账套{tag}",
                 start_year=2026, start_month=1)
    db.add(other)
    db.flush()
    db.add(UserBook(user_id=user.id, book_id=other.id, role="OWNER"))
    db.commit()
    return other


def test_收起来的账套_定时扫描照样记上凭证(db, admin_user, book):
    # 2026-11-23 那次线上失败的原样复现与钉桩：收起来的账（会话已过期）
    # 不能把整轮扫描拖成 FAILED —— 收着只是界面上收走，这本账该记的账照样要记上。
    _archive(db, admin_user.id, book.id)
    db.add(_rule(book.id))
    db.commit()

    monthly_posting(Ctx(db, admin_user))

    vouchers = db.scalars(
        select(Voucher).where(Voucher.book_id == book.id)).all()
    assert len(vouchers) == 1, "收起来的账套也要记上凭证"
    runs = db.scalars(
        select(PeriodicRun).where(PeriodicRun.book_id == book.id)).all()
    assert len(runs) == 1, "执行台账也要留下这一期"


def test_没归档的账套_一样记上凭证(db, admin_user, book):
    # 对照：没收起来的账，这条路本来就通。
    db.add(_rule(book.id))
    db.commit()

    monthly_posting(Ctx(db, admin_user))

    assert db.scalar(select(Voucher).where(Voucher.book_id == book.id)) is not None


def test_收起来的账套_周期记账读得到自己的表(db, admin_user, book):
    _archive(db, admin_user.id, book.id)
    db.add(_rule(book.id))
    db.commit()

    ctx = Ctx(db, admin_user)
    rows = ctx.data.read("periodic_rule", book_id=book.id)
    assert [row["name"] for row in rows] == ["办公室租金"]

    ctx.data.update("periodic_rule", rows[0]["id"], {"remark": "改过了"},
                     book_id=book.id)
    assert db.get(PeriodicRule, rows[0]["id"]).remark == "改过了"


def test_收起来的账套_共享卡也读得到(db, admin_user, book):
    # 共享卡天生横跨好几本账 —— 其中一本被收着，不该让整张卡打不开。
    from app.sharedcard.ctx import Ctx as CardCtx

    _archive(db, admin_user.id, book.id)

    assert CardCtx(db, admin_user).data.read("sharedcard_row", book_id=book.id) == []


def test_没授权的账套_照样挡在外面(db, admin_user, plain_user):
    other = _other_book(db, plain_user)

    with pytest.raises(HTTPException) as exc:
        Ctx(db, admin_user).data.read("periodic_rule", book_id=other.id)
    assert exc.value.status_code == 403


def test_只读账号_写不进去(db, admin_user, book):
    # 归档闸门放行之后，写权限那道门必须还在。
    link = db.scalar(select(UserBook).where(
        UserBook.user_id == admin_user.id, UserBook.book_id == book.id))
    link.role = "VIEWER"
    db.commit()
    _archive(db, admin_user.id, book.id)

    ctx = Ctx(db, admin_user)
    with pytest.raises(HTTPException) as exc:
        ctx.data.insert("periodic_rule", dict(_rule(book.id).__dict__),
                        book_id=book.id)
    assert exc.value.status_code == 403
