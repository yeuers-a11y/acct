"""第二阶段账务提案的期间年月必须遵守真实日历与年度边界。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.accounting import mcp_actions as actions


def _proposal(period_code: str):
    return actions.AccountingProposalIn(
        book_id=1,
        idempotency_key="period-boundary",
        operations=[{
            "action": "close_period",
            "period_code": period_code,
        }],
    )


@pytest.mark.parametrize(
    "period_code",
    ["0000-01", "1899-12", "2026-00", "2026-13", "2026-1"],
)
def test_accounting_proposal_rejects_invalid_period(period_code):
    with pytest.raises(ValidationError):
        _proposal(period_code)


@pytest.mark.parametrize("period_code", ["1900-01", "9999-12"])
def test_accounting_proposal_accepts_year_bounds(period_code):
    proposal = _proposal(period_code)
    assert proposal.operations[0].period_code == period_code


def test_direct_accounting_period_lookup_rejects_year_before_db():
    with pytest.raises(actions.ProposalInvalid, match="年度必须在"):
        actions._period_by_code(None, 1, "1899-12")
