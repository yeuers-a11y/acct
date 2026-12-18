"""银行对账的日期窗口在上界不能溢出。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from app.bankstatement import matching, suspicious
from app.bankstatement.caliber import shift_date_clamped


def test_shift_date_clamped_stays_inside_date_range():
    assert shift_date_clamped(date.min, -1) == date.min
    assert shift_date_clamped(date.max, 1) == date.max


def test_clue_index_handles_max_date():
    rows = [
        SimpleNamespace(
            seq=1,
            tx_date=date.max,
            amount=Decimal("100.00"),
            direction="IN",
            summary="",
            counterparty_name="",
        ),
        SimpleNamespace(
            seq=2,
            tx_date=date.max,
            amount=Decimal("90.00"),
            direction="IN",
            summary="",
            counterparty_name="",
        ),
    ]
    entry = SimpleNamespace(amount=Decimal("100.00"), direction="DEBIT")

    clues = suspicious._ClueIndex(rows).clues(entry, date.max)

    assert [clue["kind"] for clue in clues] == ["AMOUNT", "DATE"]


def test_reclassify_candidates_handles_max_date(monkeypatch):
    row = SimpleNamespace(
        id=1,
        tx_date=date.max,
        amount=Decimal("100.00"),
        direction="IN",
    )
    entry = SimpleNamespace(
        id=2,
        voucher_id=3,
        voucher_no="记-0001",
        voucher_date=date.max,
        status="UNPOSTED",
        line_no=1,
        subject_id=4,
        code="1001",
        name="库存现金",
        amount=Decimal("100.00"),
        direction="DEBIT",
        summary="",
        year=9999,
        month=12,
        locked=False,
    )
    statement = SimpleNamespace(account_subject_id=4, account_subject_code="")
    db = SimpleNamespace(get=lambda *_args: SimpleNamespace(code="1002"))
    monkeypatch.setattr(
        matching, "_cash_entries", lambda *_args, **_kwargs: [entry])

    result = matching.reclassify_candidates(db, 1, statement, [row])

    assert result[1][0]["days_diff"] == 0
    assert result[1][0]["in_window"] is True
