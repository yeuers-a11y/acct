"""共享卡子表的关系由数据库兜底，不靠删卡与改归属入口逐处记得。"""
from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.models.book import Book
from app.models.sharedcard import (
    SharedCardAlloc,
    SharedCardCard,
    SharedCardMember,
    SharedCardRecon,
    SharedCardRow,
    SharedCardStmt,
)


def _other_book(db):
    book = Book(
        company_name="另一家公司" + uuid.uuid4().hex[:8],
        name="另一本账" + uuid.uuid4().hex[:8],
        start_year=2026,
        start_month=1,
    )
    db.add(book)
    db.flush()
    return book


@pytest.fixture
def card_row_set(db, book, admin_user):
    card = SharedCardCard(name="关系约束卡", owner_user_id=admin_user.id)
    db.add(card)
    db.flush()
    stmt = SharedCardStmt(
        book_id=book.id,
        card_id=card.id,
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
        column_mapping={},
        meta={},
        diagnosis=[],
    )
    db.add(stmt)
    db.flush()
    row = SharedCardRow(
        book_id=book.id,
        stmt_id=stmt.id,
        seq=1,
        tx_date=date(2026, 1, 2),
        direction="IN",
        amount=Decimal("10.00"),
        summary="有效流水",
        extra={},
        problems=[],
    )
    db.add(row)
    db.flush()
    return card, stmt, row


def _rejected(db, record):
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.add(record)
            db.flush()


def test_成员不能挂到不存在的共享卡(db, book, card_row_set):
    card, _stmt, _row = card_row_set
    member = SharedCardMember(
        book_id=book.id,
        card_id=card.id + 999999,
        subject_code="1002",
        subject_name="银行存款",
    )
    _rejected(db, member)


def test_有成员时卡不能被直接删除(db, book, card_row_set):
    card, _stmt, _row = card_row_set
    db.add(SharedCardMember(
        book_id=book.id,
        card_id=card.id,
        subject_code="1002",
        subject_name="银行存款",
    ))
    db.flush()
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.delete(card)
            db.flush()


def test_流水必须属于同一本账的对账单(db, book, card_row_set):
    _card, stmt, _row = card_row_set
    other = _other_book(db)
    wrong = SharedCardRow(
        book_id=other.id,
        stmt_id=stmt.id,
        seq=2,
        tx_date=date(2026, 1, 3),
        direction="OUT",
        amount=Decimal("5.00"),
        summary="挂错账套",
        extra={},
        problems=[],
    )
    _rejected(db, wrong)


def test_归属不能引用另一份对账单的流水(db, book, card_row_set):
    card, stmt, _row = card_row_set
    other_stmt = SharedCardStmt(
        book_id=book.id,
        card_id=card.id,
        period_start=date(2026, 2, 1),
        period_end=date(2026, 2, 28),
        column_mapping={},
        meta={},
        diagnosis=[],
    )
    db.add(other_stmt)
    db.flush()
    other_row = SharedCardRow(
        book_id=book.id,
        stmt_id=other_stmt.id,
        seq=1,
        tx_date=date(2026, 2, 2),
        direction="IN",
        amount=Decimal("8.00"),
        summary="另一期流水",
        extra={},
        problems=[],
    )
    db.add(other_row)
    db.flush()
    alloc = SharedCardAlloc(
        book_id=book.id,
        card_id=card.id,
        stmt_id=stmt.id,
        row_id=other_row.id,
        seq=1,
        status="ALLOCATED",
        reason="错挂",
        cash_subject_code="1002",
        subject_code="",
        voucher_no="",
        error="",
    )
    _rejected(db, alloc)


def test_核对占用不能指向不存在的流水(db, book, card_row_set):
    card, _stmt, _row = card_row_set
    root = SharedCardRecon(
        id=-8800001,
        book_id=book.id,
        card_id=card.id,
        kind="GROUP",
        group_key=str(uuid.uuid4()),
        payload={},
    )
    db.add(root)
    db.flush()
    claim = SharedCardRecon(
        book_id=book.id,
        card_id=card.id,
        kind="CLAIM",
        group_key=root.group_key,
        root_id=root.id,
        bank_row_id=999999999,
        payload={},
    )
    _rejected(db, claim)
