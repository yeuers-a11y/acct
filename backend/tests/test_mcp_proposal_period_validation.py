"""MCP 提案的范围年月必须遵守真实日历与会计年度边界。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.accounting import mcp_proposals as proposals


def _proposal(period_code: str):
    return proposals.ProposalIn(
        book_id=1,
        period_code=period_code,
        idempotency_key="period-boundary",
        operations=[{
            "action": "create_voucher",
            "voucher_date": "2026-01-15",
            "entries": [
                {"subject_id": 1, "direction": "DEBIT", "amount": "1.00"},
                {"subject_id": 2, "direction": "CREDIT", "amount": "1.00"},
            ],
        }],
    )


@pytest.mark.parametrize(
    "period_code",
    ["0000-01", "1899-12", "2026-00", "2026-13", "2026-1"],
)
def test_proposal_period_code_rejects_invalid_calendar(period_code):
    with pytest.raises(ValidationError):
        _proposal(period_code)


@pytest.mark.parametrize("period_code", ["1900-01", "9999-12"])
def test_proposal_period_code_accepts_year_bounds(period_code):
    assert _proposal(period_code).period_code == period_code


def test_direct_period_lookup_rejects_year_before_db():
    with pytest.raises(proposals.ProposalInvalid, match="年度必须在"):
        proposals._period_of(None, 1, "1899-12")
