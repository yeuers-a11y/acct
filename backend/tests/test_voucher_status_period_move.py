"""记账锁定的期间必须覆盖锁后重读时凭证真正所在的期间。"""
from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import event, text

from app.accounting.vouchers import _lock_status_targets
from app.core.db import SessionLocal


def test_凭证在加锁途中换期时不按旧期间继续记账(
    db, book, make_voucher,
):
    january = make_voucher(
        date(2026, 1, 5),
        dr=[("1001", 100, "一月")],
        cr=[("5001", 100, "一月")],
    )
    february_id = db.scalar(
        text(
            "SELECT id FROM period "
            "WHERE book_id = :book_id AND year = 2026 AND month = 2"
        ),
        {"book_id": book.id},
    )
    moved = False

    def move_after_period_was_read(conn, cursor, statement, *args):
        nonlocal moved
        normalized = " ".join(statement.split())
        if moved or "SELECT voucher.period_id" not in normalized:
            return
        moved = True
        with SessionLocal() as other:
            other.execute(
                text(
                    "UPDATE voucher SET period_id = :period_id, "
                    "voucher_date = :voucher_date WHERE id = :voucher_id"
                ),
                {
                    "period_id": february_id,
                    "voucher_date": date(2026, 2, 5),
                    "voucher_id": january.id,
                },
            )
            other.commit()

    bind = db.get_bind()
    event.listen(bind, "after_cursor_execute", move_after_period_was_read)
    try:
        with pytest.raises(ValueError, match="所属期间刚刚发生变化"):
            _lock_status_targets(db, book.id, [january.id])
    finally:
        event.remove(bind, "after_cursor_execute", move_after_period_was_read)
        db.rollback()

    assert moved
