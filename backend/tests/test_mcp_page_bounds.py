"""MCP 页码必须夹在数据库可绑定的范围内。"""
from __future__ import annotations

from app.core.deps import DB_INT_MAX
from app.mcp.caliber import clamp_page
from tests.mcp_helpers import call_tool, make_principal


def test_clamp_page_upper_bound():
    assert clamp_page(None) == 1
    assert clamp_page(0) == 1
    assert clamp_page(5) == 5
    assert clamp_page(10**30) == DB_INT_MAX


def test_search_vouchers_huge_page_clamps_instead_of_db_overflow(
    db, book, admin_user, make_voucher
):
    make_voucher(
        "2026-01-15",
        dr=[("560207", "100.00", "页码边界测试")],
        cr=[("1002", "100.00", "银行")],
        posted=True,
    )
    principal = make_principal(
        user_id=admin_user.id, username=admin_user.username)

    out = call_tool(
        "search_vouchers", principal, book=book.id, page=10**30)

    assert out["total"] == 1
    assert out["page"] == DB_INT_MAX
    assert out["items"] == []
