"""登录后一次性取得用户、账套、期间和当前上下文。"""
from __future__ import annotations

from time import perf_counter

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounting import archive
from app.api.books import _books_payload, list_periods
from app.core import shellmode
from app.core.db import get_db
from app.core.deps import get_current_user
from app.models import SysUser, UserBookGroup

router = APIRouter(prefix="/api/bootstrap", tags=["启动上下文"])


def _select_book(books: list[dict], requested: int | None) -> dict | None:
    if requested:
        for book in books:
            if book.get("id") == requested:
                return book
    return books[0] if books else None


def _select_period(periods: list[dict], requested: int | None) -> dict | None:
    if requested:
        for period in periods:
            if period.get("id") == requested:
                return period
    open_period = next((period for period in periods if not period.get("locked")), None)
    return open_period or (periods[-1] if periods else None)


@router.get("")
def bootstrap(
    response: Response,
    request: Request,
    book_id: int | None = Query(None, ge=1),
    period_id: int | None = Query(None, ge=1),
    user: SysUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    started = perf_counter()
    # **归档账套带不带进来，由壳模式决定**（见 ``core/shellmode.py``）：
    # 普通浏览器里它们哪儿都不出现，壳里正常显示。
    shell_mode = shellmode.is_shell_request(request)
    # **口径只有一份**（app/accounting/archive.py::visible_books）：
    # 列表接口与启动上下文走同一条查询 —— 以前这里自己写了一遍 SELECT，
    # 两处迟早对不上（曾经就差在「分组」那一列上：列表给的是个人分组，
    # 这里给的是空）。
    active_rows = archive.visible_books(db, user.id, shell_mode=shell_mode)
    # **分组也是**启动上下文的一部分：前端要按组分段渲染磁贴与顶栏下拉，
    # 而组名不在账套列表里 —— 分组是**每个人各自一份**的布局。
    groups = db.scalars(
        select(UserBookGroup)
        .where(UserBookGroup.user_id == user.id)
        .order_by(UserBookGroup.sort_order, UserBookGroup.id)
    ).all()
    books = _books_payload(db, active_rows)
    books_by_id = {b.id: b for b, _role, _gid in active_rows}
    selected_book = _select_book(books, book_id)
    periods: list[dict] = []
    selected_period = None
    if selected_book:
        book = books_by_id.get(selected_book["id"])
        if book is not None:
            periods = list_periods(book=book, db=db)
            selected_period = _select_period(periods, period_id)

    # Keep the user shape identical to /auth/me while avoiding a second DB query.
    payload = {
        "user": {
            "id": user.id,
            "username": user.username,
            "real_name": user.real_name,
            "is_admin": user.is_admin,
            "books": [{"id": book["id"], "role": book["role"]} for book in books],
        },
        "books": books,
        # 这个人的分组（按组序）。前端拿它把磁贴与顶栏下拉按组分段。
        "groups": [{"id": g.id, "name": g.name, "sort_order": g.sort_order}
                   for g in groups],
        # **是不是从桌面壳打开的**。前端要靠它决定「归入/移出内部账套分组」
        # 这个入口出不出（领导定的：只在壳里可见可按）。
        #
        # **判据只有服务端这一份**（core/shellmode.py）—— 前端不再自己判 UA，
        # 两处各判一遍迟早对不上。前端只管照着渲染。
        "shell_mode": shell_mode,
        "selected_book_id": selected_book.get("id") if selected_book else None,
        "selected_period_id": selected_period.get("id") if selected_period else None,
        "periods": periods,
    }
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Server-Timing"] = f"bootstrap;dur={(perf_counter() - started) * 1000:.1f}"
    return payload
