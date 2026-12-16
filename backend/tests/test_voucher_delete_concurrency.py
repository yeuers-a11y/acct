"""凭证删除与并发记账之间必须共享同一把期间锁。"""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest
from sqlalchemy import select, update

from app.accounting.vouchers import delete_vouchers
from app.core.db import SessionLocal
from app.models import Voucher


def _post_in_other_session(voucher_id: int) -> None:
    session = SessionLocal()
    try:
        session.execute(
            update(Voucher)
            .where(Voucher.id == voucher_id)
            .values(
                status="POSTED",
                posted_at=datetime.now(timezone.utc),
                posted_by="并发记账",
            )
        )
        session.commit()
    finally:
        session.close()


def test_并发记账提交后删除会在锁内重查断号并整批拒绝(
    db, book, admin_user, make_voucher,
):
    first = make_voucher(
        date(2026, 1, 1),
        dr=[("1001", 10, "一")],
        cr=[("5001", 10, "一")],
        voucher_no="记0001",
    )
    middle = make_voucher(
        date(2026, 1, 2),
        dr=[("1001", 20, "二")],
        cr=[("5001", 20, "二")],
        voucher_no="记0002",
    )
    last = make_voucher(
        date(2026, 1, 3),
        dr=[("1001", 30, "三")],
        cr=[("5001", 30, "三")],
        voucher_no="记0003",
    )
    assert last.status == "UNPOSTED"

    _post_in_other_session(last.id)

    with pytest.raises(ValueError, match="断在"):
        delete_vouchers(
            db, book.id, [middle.id], admin_user, commit=False,
        )
    db.rollback()

    assert db.get(Voucher, middle.id) is not None, "校验失败时不能先删掉目标凭证"
    assert db.get(Voucher, first.id) is not None
    assert db.scalar(
        select(Voucher.status).where(Voucher.id == last.id)
    ) == "POSTED"
