"""跨期移动凭证不能绕开原期间的死断号校验。"""
from __future__ import annotations

from datetime import date

import pytest

from app.accounting.vouchers import update_voucher
from app.models import Voucher


def test_搬走凭证留下补不上的断号时拒绝换期(
    db, book, admin_user, make_voucher,
):
    leaving = make_voucher(
        date(2026, 1, 1),
        dr=[("1001", 10, "一")],
        cr=[("5001", 10, "一")],
        voucher_no="记0001",
    )
    make_voucher(
        date(2026, 1, 2),
        dr=[("1001", 20, "二")],
        cr=[("5001", 20, "二")],
        voucher_no="记0002",
        posted=True,
    )
    source_period_id = leaving.period_id

    with pytest.raises(ValueError, match="整理凭证.*补不上"):
        update_voucher(
            db, leaving, admin_user, {"voucher_date": date(2026, 2, 5)},
        )
    db.rollback()

    db.expire_all()
    stored = db.get(Voucher, leaving.id)
    assert stored is not None
    assert stored.period_id == source_period_id
    assert stored.voucher_date == date(2026, 1, 1)
