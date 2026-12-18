"""共享卡快照中的极端金额文本不能拖垮工作台与账簿投影。"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.sharedcard import service


@pytest.mark.parametrize("broken", ["1e999999", "1e200000", "Infinity", "不是金额"])
def test_cents_rejects_unrepresentable_snapshot_values(broken):
    assert service.cents(broken) is None


def test_cents_keeps_normal_cent_values():
    assert service.cents("12.34") == 1234
    assert service.cents("-0.05") == -5


@pytest.mark.parametrize("broken", [
    "1e999999",
    "1e999999999999999999",
    Decimal("1e999999999999999999"),
])
def test_money_rejects_unbounded_values(broken):
    assert service._money(broken) == ""


def test_money_rejects_excessive_integer():
    assert service._money(10 ** 5000) == ""


def test_row_signature_tolerates_unbounded_snapshot_amount():
    signature = service._row_signature({
        "tx_date": "2026-01-01",
        "tx_time": "08:00:00",
        "direction": "IN",
        "amount": "1e999999999999999999",
        "balance": "0.00",
        "summary": "",
        "purpose": "",
        "cp_name": "测试单位",
        "cp_account": "",
        "extra": {},
        "problems": [],
    })

    assert signature[3] == ""
    assert signature[4] == "0.00"


def test_build_model_tolerates_dirty_snapshot_amount():
    snapshot = {
        "cards": [{"id": 1, "currency": "CNY"}],
        "statements": [{
            "id": 1,
            "card_id": 1,
            "filename": "s.xlsx",
            "period_start": "2026-01-01",
            "period_end": "2026-01-31",
        }],
        "rows": [{
            "id": 1,
            "stmt_id": 1,
            "seq": 1,
            "tx_date": "2026-01-01",
            "tx_time": "08:00:00",
            "direction": "IN",
            "amount": "1e999999",
            "balance": "0.00",
            "summary": "",
            "purpose": "",
            "cp_name": "测试单位",
            "cp_account": "",
            "problems": [],
        }],
        "members": [],
        "books": [],
        "allocations": [],
        "entries": [],
        "ledger_anchors": [],
        "ledger_months": [],
    }

    model = service.build_model(snapshot, card_id=1)

    tx = model["transactions"][0]
    assert tx["amount_cents"] is None
    assert tx["amount"] is None
    assert any(issue["kind"] == "incomplete_row" for issue in model["issues"])


def test_build_ledger_line_marks_extreme_anchor_invalid():
    snapshot = {"ledger_anchors": [{
        "book_id": 1,
        "subject_code": "1001",
        "month": "2026-01",
        "status": "OK",
        "opening": "1e999999",
        "debit": "0.00",
        "credit": "0.00",
        "closing": "0.00",
    }]}
    members = [{"book_id": 1, "subject_code": "1001"}]
    books = {1: {"id": 1, "start_year": 2026, "start_month": 1}}

    result = service.build_ledger_line(snapshot, [], members, books)

    assert result["status"] == "REVIEW"
    assert result["months"][0]["complete"] is False
    assert any(issue["kind"] == "ledger_anchor_invalid"
               for issue in result["issues"])
