"""MCP 调用方实测优化第五轮（2026-12-18）：意思唯一的入参写法自动归一。

模型常把期间写成「2026/11」「2026年11月」、日期写成「2026-11-1」、金额带千分位
或 ¥、粒度写「Q」、方向写「借」—— 意思没有歧义，却被打回去重试一轮。
归一只收**意思唯一**的写法；拿不准的原样放行，由下游给出带合法取值的报错。
"""
from __future__ import annotations

import pytest

from app.mcp.params import normalize_arg_value
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.mark.parametrize("raw, want", [
    ("2026/11", "2026-11"), ("202611", "2026-11"), ("2026年11月", "2026-11"),
    ("2026.1", "2026-01"), ("2026-11", "2026-11"), ("earliest", "earliest"),
    ("2026-13", "2026-13"), ("2026-00", "2026-00"), ("下个月", "下个月"),
])
def test_期间写法归一(raw, want):
    assert normalize_arg_value("ledger_balance", "period", raw) == want
    assert normalize_arg_value("ledger_balance", "from_period", raw) == want


@pytest.mark.parametrize("raw, want", [
    ("2026-11-1", "2026-11-01"), ("2026/11/01", "2026-11-01"), ("20261101", "2026-11-01"),
    ("2026年11月1日", "2026-11-01"), ("2026-02-30", "2026-02-30"), ("2026-11", "2026-11"),
])
def test_日期写法归一(raw, want):
    assert normalize_arg_value("search_vouchers", "from_date", raw) == want


@pytest.mark.parametrize("raw, want", [
    ("1,010.00", "1010.00"), ("¥1010", "1010"), ("￥1,010", "1010"), ("RMB 12,345.6", "12345.6"),
    ("1010元", "1010"), ("-1,010", "-1010"), ("1,01", "1,01"), ("12,34,567", "12,34,567"),
])
def test_金额写法归一(raw, want):
    assert normalize_arg_value("search_vouchers", "min_amount", raw) == want


def test_粒度与方向归一且不误伤其它取值():
    assert normalize_arg_value("income_expense_trend", "granularity", "Q") == "quarter"
    assert normalize_arg_value("income_expense_trend", "granularity", "按月") == "month"
    assert normalize_arg_value("income_expense_trend", "granularity", "week") == "week"
    assert normalize_arg_value("search_vouchers", "direction", "借") == "DEBIT"
    assert normalize_arg_value("search_vouchers", "direction", "credit") == "CREDIT"
    assert normalize_arg_value("get_fund_line", "direction", "IN") == "IN"
    # 非字符串、非目标参数一律不动
    assert normalize_arg_value("search_vouchers", "min_amount", 1010) == 1010
    assert normalize_arg_value("search_vouchers", "keyword", "2026/11") == "2026/11"


def test_经工具调用时归一生效(db, book, admin_user, make_voucher):
    make_voucher("2026-03-08", dr=[("1002", "1010.00", "收款")], cr=[("5001", "1010.00", "收入")])
    p = make_principal(user_id=admin_user.id)
    out = call_tool("search_vouchers", p, book=book.id, period="2026年3月",
                    min_amount="1,010.00", direction="借")
    assert out["total"] == 1
    trend = call_tool("income_expense_trend", p, book=book.id, granularity="Q")
    assert [s["period"] for s in trend["series"]][0].endswith("Q1")


def test_有歧义的写法仍然报错(db, book, admin_user):
    p = make_principal(user_id=admin_user.id)
    failure = call_tool_expect_error("search_vouchers", p, book=book.id, sort="date")
    assert failure.code == "bad_request"
