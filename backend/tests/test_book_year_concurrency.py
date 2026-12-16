"""并发登记年度账套：唯一约束兜底不能变成 500（真实 PostgreSQL 双会话）。"""
from __future__ import annotations

import threading

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.accounting.years import ensure_book_year
from app.core.db import SessionLocal
from app.models import Book, BookYear


def test_并发建年度撞唯一约束时返回已有年度行(db, book):
    year = 2099
    db.expire_all()

    first = SessionLocal()
    second = SessionLocal()
    done = threading.Event()
    errors: list[BaseException] = []
    result: dict[str, int] = {}

    def create_in_second():
        try:
            row = ensure_book_year(
                second, second.get(Book, book.id), year)
            result["id"] = row.id
            second.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            second.rollback()
        finally:
            second.close()
            done.set()

    try:
        created = ensure_book_year(
            first, first.get(Book, book.id), year)
        first.flush()
        created_id = created.id

        thread = threading.Thread(target=create_in_second, daemon=True)
        thread.start()
        assert not done.wait(0.5), (
            "第二个会话没有等待未提交的年度行，说明它绕过唯一约束直接返回了")

        first.commit()
        assert done.wait(10), "第一个事务提交后第二个会话仍未结束"
        thread.join(timeout=1)
    finally:
        first.close()

    assert not errors, errors
    assert result["id"] == created_id

    db.expire_all()
    rows = db.scalars(select(BookYear).where(
        BookYear.book_id == book.id, BookYear.year == year)).all()
    assert len(rows) == 1


def test_建年度不把其他完整性错误当作并发幂等(db, book, monkeypatch):
    from types import SimpleNamespace

    original_flush = db.flush

    def fail_book_year_flush(*args, **kwargs):
        if any(isinstance(obj, BookYear) for obj in db.new):
            orig = Exception("book_year insert failed")
            orig.diag = SimpleNamespace(constraint_name="fk_book_year_book")
            raise IntegrityError("INSERT INTO book_year", {}, orig)
        return original_flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", fail_book_year_flush)
    with pytest.raises(IntegrityError, match="book_year insert failed"):
        ensure_book_year(db, book, 2099)
    db.rollback()
