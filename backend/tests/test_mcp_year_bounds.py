"""MCP 会计年度必须限制在可解释、可绑定数据库的范围内。"""
from __future__ import annotations

import pytest

from app.mcp.caliber import parse_year
from app.mcp.errors import McpBadRequest
from app.mcp.years import checked_year
from tests.mcp_helpers import call_tool_expect_error, make_principal


@pytest.fixture
def principal(admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def test_checked_year_boundaries():
    assert checked_year(1900) == 1900
    assert checked_year(9999) == 9999

    for bad in (1899, 10000):
        with pytest.raises(McpBadRequest):
            checked_year(bad)


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_checked_year_non_finite_rejects_as_bad_request(bad):
    with pytest.raises(McpBadRequest):
        checked_year(bad)


def test_parse_year_non_finite_rejects_as_period_error():
    from app.mcp.caliber import McpPeriodError

    with pytest.raises(McpPeriodError):
        parse_year(float("inf"))


@pytest.mark.parametrize(
    ("tool_name", "extra_args"),
    [
        ("search_vouchers", {}),
        ("find_subjects", {}),
        ("find_subjects", {"book": None, "keyword": "现金"}),
        ("global_search", {"query": "年度边界"}),
        ("get_book_overview", {"include": ["periods"]}),
        ("income_expense_trend", {}),
    ],
)
def test_year_parameter_rejects_huge_integer(
    principal, book, tool_name, extra_args
):
    args = dict(extra_args)
    if args.get("book", book.id) is not None:
        args.setdefault("book", book.id)

    err = call_tool_expect_error(
        tool_name, principal, year=10**30, **args
    )

    assert err.code == "bad_request"
    assert "会计年度" in err.message
    assert "1900" in err.message and "9999" in err.message
