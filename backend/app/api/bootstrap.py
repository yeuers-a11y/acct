"""登录后一次性取得用户、账套、期间和当前上下文。"""
from __future__ import annotations

from time import perf_counter

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.books import _books_payload, list_periods
from app.core.db import get_db
from app.core.deps import get_current_user
from app.models import Book, SysUser, UserBook, UserBookGroup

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
    book_id: int | None = Query(None, ge=1),
    period_id: int | None = Query(None, ge=1),
    user: SysUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    started = perf_counter()
    all_rows = db.execute(
        select(Book, UserBook.role, UserBook.archived, UserBook.group_id)
        .join(UserBook, UserBook.book_id == Book.id)
        .where(UserBook.user_id == user.id)
        .order_by(UserBook.sort_order.asc().nulls_last(), Book.company_name, Book.name)
    ).all()
    active_rows = [(b, role, gid) for b, role, arch, gid in all_rows if not arch]
    # **分组也是**启动上下文的一部分：前端要按组分段渲染磁贴与顶栏下拉，
    # 而组名不在账套列表里 —— 分组是**每个人各自一份**的布局。
    groups = db.scalars(
        select(UserBookGroup)
        .where(UserBookGroup.user_id == user.id)
        .order_by(UserBookGroup.sort_order, UserBookGroup.id)
    ).all()
    archived_count = sum(1 for _b, _role, arch, _gid in all_rows if arch)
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
        # 收着的那一批有几本。前端拿它决定「这个手势要不要有反应」——
        # 没有就完全不动，连请求都不发。
        "archived_count": archived_count,
        "selected_book_id": selected_book.get("id") if selected_book else None,
        "selected_period_id": selected_period.get("id") if selected_period else None,
        "periods": periods,
    }
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Server-Timing"] = f"bootstrap;dur={(perf_counter() - started) * 1000:.1f}"
    return payload
