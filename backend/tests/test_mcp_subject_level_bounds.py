"""科目级次上限不能把越界整数带进 PostgreSQL INTEGER 参数。"""
from __future__ import annotations

from app.accounting.periods import ensure_periods
from app.accounting.years import copy_chart
from tests.mcp_helpers import call_tool_expect_error, make_principal


def test_find_subjects_rejects_huge_max_level(db, book, admin_user):
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    principal = make_principal(
        user_id=admin_user.id, username=admin_user.username)

    err = call_tool_expect_error(
        "find_subjects",
        principal,
        book=book.id,
        year=2026,
        keyword="现金",
        max_level=10**30,
    )

    assert err.code == "bad_request"
    assert "max_level" in err.message
