"""已记账凭证不能借由数据库写入变成空壳。"""
from __future__ import annotations

import uuid
from datetime import date

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.models import Entry, Period, Subject, Voucher


def _voucher(book_id: int, period_id: int, *, source: str = "MANUAL") -> Voucher:
    return Voucher(
        book_id=book_id,
        period_id=period_id,
        voucher_no=f"记{uuid.uuid4().hex[:8]}",
        voucher_date=date(2026, 1, 10),
        status="UNPOSTED",
        source=source,
        attachments=0,
        remark="",
        ext_attrs={},
    )


def test_数据库拒绝未记账空凭证改成已记账(db, book):
    period = db.scalar(select(Period).where(Period.book_id == book.id))
    voucher = _voucher(book.id, period.id)
    db.add(voucher)
    db.flush()

    voucher.status = "POSTED"
    with pytest.raises(DBAPIError, match="没有任何分录"):
        db.commit()
    db.rollback()


def test_结转凭证也不能删光已记账状态下的全部分录(db, book):
    period = db.scalar(select(Period).where(Period.book_id == book.id))
    subject = db.scalar(
        select(Subject).where(Subject.book_id == book.id, Subject.is_leaf.is_(True))
    )
    voucher = _voucher(book.id, period.id, source="CARRY_FORWARD")
    db.add(voucher)
    db.flush()
    entries = [
        Entry(
            voucher_id=voucher.id,
            line_no=1,
            subject_id=subject.id,
            direction="DEBIT",
            amount=10,
            summary="",
            aux_ref={},
        ),
        Entry(
            voucher_id=voucher.id,
            line_no=2,
            subject_id=subject.id,
            direction="CREDIT",
            amount=10,
            summary="",
            aux_ref={},
        ),
    ]
    db.add_all(entries)
    voucher.status = "POSTED"
    db.commit()

    for entry in entries:
        db.delete(entry)
    with pytest.raises(DBAPIError, match="没有任何分录"):
        db.commit()
    db.rollback()


def test_已记账凭证的分录不能改挂到别的凭证(db, book):
    period = db.scalar(select(Period).where(Period.book_id == book.id))
    subject = db.scalar(
        select(Subject).where(Subject.book_id == book.id, Subject.is_leaf.is_(True))
    )
    source = _voucher(book.id, period.id)
    target = _voucher(book.id, period.id)
    db.add_all([source, target])
    db.flush()
    db.add_all([
        Entry(
            voucher_id=source.id,
            line_no=1,
            subject_id=subject.id,
            direction="DEBIT",
            amount=10,
            summary="",
            aux_ref={},
        ),
        Entry(
            voucher_id=source.id,
            line_no=2,
            subject_id=subject.id,
            direction="CREDIT",
            amount=10,
            summary="",
            aux_ref={},
        ),
    ])
    db.flush()
    source.status = "POSTED"
    db.commit()

    with pytest.raises(DBAPIError, match="不能把它的分录改挂"):
        db.execute(
            text(
                "UPDATE entry SET voucher_id = :target "
                "WHERE voucher_id = :source"
            ),
            {"target": target.id, "source": source.id},
        )
    db.rollback()


def test_结转凭证的分录改挂后不能留下空壳(db, book):
    period = db.scalar(select(Period).where(Period.book_id == book.id))
    subject = db.scalar(
        select(Subject).where(Subject.book_id == book.id, Subject.is_leaf.is_(True))
    )
    source = _voucher(book.id, period.id, source="CARRY_FORWARD")
    target = _voucher(book.id, period.id)
    db.add_all([source, target])
    db.flush()
    db.add_all([
        Entry(
            voucher_id=source.id,
            line_no=1,
            subject_id=subject.id,
            direction="DEBIT",
            amount=10,
            summary="",
            aux_ref={},
        ),
        Entry(
            voucher_id=source.id,
            line_no=2,
            subject_id=subject.id,
            direction="CREDIT",
            amount=10,
            summary="",
            aux_ref={},
        ),
    ])
    db.flush()
    source.status = "POSTED"
    db.commit()

    db.execute(
        text(
            "UPDATE entry SET voucher_id = :target "
            "WHERE voucher_id = :source"
        ),
        {"target": target.id, "source": source.id},
    )
    with pytest.raises(DBAPIError, match="没有任何分录"):
        db.commit()
    db.rollback()
