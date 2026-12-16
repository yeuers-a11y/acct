"""自动发号在同一瞬间被抢走时，应重算而不是把创建整笔失败。"""
from __future__ import annotations

from datetime import date

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.accounting.vouchers import VoucherNumberAllocator, create_voucher
from app.core.db import SessionLocal
from app.models import SysUser, Voucher


def _entries(subjects):
    return [
        {"subject_id": subjects["1001"].id, "direction": "DEBIT",
         "amount": "10.00", "summary": "并发发号"},
        {"subject_id": subjects["5001"].id, "direction": "CREDIT",
         "amount": "10.00", "summary": "并发发号"},
    ]


def test_自动发号撞上刚提交的同号凭证后重算并成功(
    db, book, subjects, admin_user,
):
    stolen: list[str] = []

    def steal_before_insert(session, flush_context, instances):
        if session is not db or stolen:
            return
        candidate = next((obj for obj in session.new if isinstance(obj, Voucher)), None)
        if candidate is None:
            return
        stolen.append(candidate.voucher_no)
        with SessionLocal() as other:
            other_user = other.get(SysUser, admin_user.id)
            create_voucher(
                other,
                book_id=book.id,
                user=other_user,
                voucher_date=date(2026, 1, 2),
                entries=_entries(subjects),
                voucher_no=candidate.voucher_no,
            )

    event.listen(Session, "before_flush", steal_before_insert)
    try:
        created = create_voucher(
            db,
            book_id=book.id,
            user=admin_user,
            voucher_date=date(2026, 1, 3),
            entries=_entries(subjects),
        )
    finally:
        event.remove(Session, "before_flush", steal_before_insert)

    numbers = db.scalars(
        select(Voucher.voucher_no).where(Voucher.book_id == book.id)
        .order_by(Voucher.voucher_no)
    ).all()
    assert stolen == ["记0001"]
    assert created.voucher_no == "记0002"
    assert numbers == ["记0001", "记0002"]


def test_批次发号器连续发号且只扫描一次最大号(
        db, book, subjects, admin_user):
    scans: list[str] = []

    def capture(conn, cursor, statement, params, context, executemany):
        if "substring" in statement:
            scans.append(statement)

    allocator = VoucherNumberAllocator(db)
    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", capture)
    try:
        created = [
            create_voucher(
                db,
                book_id=book.id,
                user=admin_user,
                voucher_date=date(2026, 1, day),
                entries=_entries(subjects),
                number_allocator=allocator,
            )
            for day in (2, 3, 4)
        ]
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    assert [voucher.voucher_no for voucher in created] == [
        "记0001", "记0002", "记0003"]
    assert len(scans) == 2, scans


def test_批次发号器撞上并发同号时刷新基准(
        db, book, subjects, admin_user):
    allocator = VoucherNumberAllocator(db)
    stolen: list[str] = []

    def steal_before_insert(session, flush_context, instances):
        if session is not db or stolen:
            return
        candidate = next((obj for obj in session.new if isinstance(obj, Voucher)), None)
        if candidate is None:
            return
        stolen.append(candidate.voucher_no)
        with SessionLocal() as other:
            create_voucher(
                other,
                book_id=book.id,
                user=other.get(SysUser, admin_user.id),
                voucher_date=date(2026, 1, 2),
                entries=_entries(subjects),
                voucher_no=candidate.voucher_no,
            )

    event.listen(Session, "before_flush", steal_before_insert)
    try:
        created = create_voucher(
            db,
            book_id=book.id,
            user=admin_user,
            voucher_date=date(2026, 1, 3),
            entries=_entries(subjects),
            number_allocator=allocator,
        )
    finally:
        event.remove(Session, "before_flush", steal_before_insert)

    assert stolen == ["记0001"]
    assert created.voucher_no == "记0002"


def test_插入凭证先锁期间再锁参照凭证(db, book, subjects, admin_user, make_voucher):
    anchor = make_voucher(
        "2026-01-10",
        dr=[("1001", 10, "原凭证")],
        cr=[("5001", 10, "原凭证")],
    )
    statements: list[str] = []

    def capture(conn, cursor, statement, params, context, executemany):
        statements.append(" ".join(statement.split()))

    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", capture)
    try:
        create_voucher(
            db,
            book_id=book.id,
            user=admin_user,
            voucher_date=date(2026, 1, 11),
            entries=_entries(subjects),
            insert_after_id=anchor.id,
            insert_position="before",
        )
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    period_locks = [
        i for i, sql in enumerate(statements)
        if "FROM period" in sql and "FOR UPDATE" in sql
    ]
    voucher_locks = [
        i for i, sql in enumerate(statements)
        if "FROM voucher" in sql and "FOR UPDATE" in sql
    ]
    assert period_locks and voucher_locks
    assert period_locks[0] < voucher_locks[0], (
        "插入凭证必须先锁期间，再锁参照凭证：\n" + "\n".join(statements))
