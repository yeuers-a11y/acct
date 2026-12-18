"""税务申报比较在会计年度上界不能因日期推算溢出。"""
from __future__ import annotations

from datetime import date

from app.taxdecl.compare import _expected_quarters, _filing_due


def test_filing_due_saturates_at_date_max():
    assert _filing_due(9999, 3) < date.max
    assert _filing_due(9999, 4) == date.max


def test_expected_quarters_handles_max_year():
    assert _expected_quarters(
        9999, date(2026, 12, 31), lambda year, quarter: True
    ) == []
