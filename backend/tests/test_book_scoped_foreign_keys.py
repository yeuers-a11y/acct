"""账套归属由数据库约束，不依赖每个写入口记得核对。"""
from __future__ import annotations

import uuid
from datetime import date

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.accounting.periods import create_periods
from app.models import Book, Entry, Period, PeriodOpening, Subject, UserBook, Voucher
from app.seed.chart_of_accounts import install_chart


@pytest.fixture
def other_book(db, admin_user):
    tag = uuid.uuid4().hex[:8]
    other = Book(
        company_name=f"别家公司{tag}",
        name=f"别家账套{tag}",
        start_year=2026,
        start_month=1,
    )
    db.add(other)
    db.flush()
    create_periods(db, other)
    install_chart(db, other.id)
    db.add(UserBook(user_id=admin_user.id, book_id=other.id, role="OWNER"))
    db.commit()
    db.refresh(other)
    return other


def _period(db, book_id: int, month: int = 1) -> Period:
    return db.scalar(
        select(Period).where(Period.book_id == book_id, Period.month == month)
    )


def _subject(db, book_id: int, year: int = 2026) -> Subject:
    return db.scalar(
        select(Subject)
        .where(Subject.book_id == book_id, Subject.year == year, Subject.is_leaf.is_(True))
        .order_by(Subject.id)
        .limit(1)
    )


def test_凭证不能挂别账套的期间(db, book, other_book):
    voucher = Voucher(
        book_id=book.id,
        period_id=_period(db, other_book.id).id,
        voucher_no="记0001",
        voucher_date=date(2026, 1, 10),
        status="UNPOSTED",
        source="MANUAL",
        attachments=0,
        remark="",
        ext_attrs={},
    )
    db.add(voucher)
    db.flush()

    with pytest.raises(DBAPIError):
        db.execute(text("SET CONSTRAINTS fk_voucher_book_period_scope IMMEDIATE"))


def test_分录科目不能属于别账套(db, book, other_book):
    voucher = Voucher(
        book_id=book.id,
        period_id=_period(db, book.id).id,
        voucher_no="记0001",
        voucher_date=date(2026, 1, 10),
        status="UNPOSTED",
        source="MANUAL",
        attachments=0,
        remark="",
        ext_attrs={},
    )
    db.add(voucher)
    db.flush()
    db.add(
        Entry(
            voucher_id=voucher.id,
            line_no=1,
            subject_id=_subject(db, other_book.id).id,
            direction="DEBIT",
            amount=10,
            summary="",
            aux_ref={},
        )
    )

    db.flush()
    with pytest.raises(DBAPIError):
        db.execute(text("SET CONSTRAINTS fk_entry_book_subject_scope IMMEDIATE"))


def test_期初科目不能属于别账套(db, book, other_book):
    db.add(
        PeriodOpening(
            book_id=book.id,
            period_id=_period(db, book.id).id,
            subject_id=_subject(db, other_book.id).id,
            amount=10,
        )
    )

    with pytest.raises(DBAPIError):
        db.flush()


def test_科目父级不能属于别账套(db, book, other_book):
    db.add(
        Subject(
            book_id=book.id,
            year=2026,
            code="199901",
            name="错挂父级",
            parent_id=_subject(db, other_book.id).id,
            level=2,
            category="ASSET",
            direction="DEBIT",
            is_leaf=True,
            ext_attrs={},
        )
    )

    db.flush()
    with pytest.raises(DBAPIError):
        db.execute(text("SET CONSTRAINTS fk_subject_parent_scope IMMEDIATE"))
