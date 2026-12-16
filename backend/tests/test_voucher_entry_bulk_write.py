"""凭证分录整批写入：一次 INSERT、不回传主键，且行为与原逐行写入一致。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import event, select

from app.accounting.vouchers import create_voucher, split_voucher
from app.core.db import engine
from app.models import Entry


def _capture(fn):
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, sql, params, context, executemany):  # noqa: ANN001
        statements.append(sql)

    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    return result, statements


def test_新建凭证的全部分录一次批量写入且不回传主键(
        db, book, periods, subjects, admin_user):
    entries = [
        {"subject_id": subjects["1121"].id, "direction": "DEBIT",
         "amount": str(index + 1), "summary": f"借方{index}\x00"}
        for index in range(1, 16)
    ]
    entries.append({
        "subject_id": subjects["1122"].id,
        "direction": "CREDIT",
        "amount": str(sum(range(2, 17))),
        "summary": "贷方",
    })

    voucher, statements = _capture(lambda: create_voucher(
        db,
        book_id=book.id,
        user=admin_user,
        voucher_date=date(2026, 1, 10),
        entries=entries,
        commit=False,
    ))
    inserts = [sql for sql in statements if "INSERT INTO entry" in sql]

    assert len(inserts) == 1, inserts
    assert "RETURNING" not in inserts[0].upper()
    rows = db.scalars(select(Entry).where(
        Entry.voucher_id == voucher.id).order_by(Entry.line_no)).all()
    assert len(rows) == len(entries)
    assert [row.line_no for row in rows] == list(range(1, len(entries) + 1))
    assert [row.amount for row in rows] == [
        Decimal(str(index + 1)) for index in range(1, 16)
    ] + [Decimal(str(sum(range(2, 17))))]
    assert [row.summary for row in rows] == [
        f"借方{index}" for index in range(1, 16)
    ] + ["贷方"]
    assert all(row.book_id == book.id and row.period_ord == periods[1].ord
               for row in rows)


def test_拆分凭证的后半段分录一次批量写入(
        db, book, periods, subjects, admin_user):
    original = create_voucher(
        db,
        book_id=book.id,
        user=admin_user,
        voucher_date=date(2026, 1, 10),
        entries=[
            {"subject_id": subjects["1121"].id, "direction": "DEBIT",
             "amount": "10.00", "summary": "第一笔"},
            {"subject_id": subjects["1122"].id, "direction": "CREDIT",
             "amount": "10.00", "summary": "第一笔"},
            {"subject_id": subjects["1121"].id, "direction": "DEBIT",
             "amount": "20.00", "summary": "第二笔"},
            {"subject_id": subjects["1122"].id, "direction": "CREDIT",
             "amount": "20.00", "summary": "第二笔"},
        ],
        commit=True,
    )

    result, statements = _capture(
        lambda: split_voucher(db, original, admin_user, at_line=2))
    inserts = [sql for sql in statements if "INSERT INTO entry" in sql]

    assert len(inserts) == 1, inserts
    assert "RETURNING" not in inserts[0].upper()
    created_id = result["created"].id
    rows = db.scalars(select(Entry).where(
        Entry.voucher_id == created_id).order_by(Entry.line_no)).all()
    assert [(row.line_no, row.direction, row.amount, row.summary) for row in rows] == [
        (1, "DEBIT", Decimal("20.00"), "第二笔"),
        (2, "CREDIT", Decimal("20.00"), "第二笔"),
    ]
