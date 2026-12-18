"""MCP 页码必须夹在数据库可绑定的范围内。"""
from __future__ import annotations

import pytest

from app.core.deps import DB_INT_MAX
from app.mcp.caliber import clamp_page, clamp_page_size
from app.mcp.tools.base import paging_block
from tests.mcp_helpers import call_tool, make_principal


def test_clamp_page_upper_bound():
    assert clamp_page(None) == 1
    assert clamp_page(0) == 1
    assert clamp_page(5) == 5
    assert clamp_page(10**30) == DB_INT_MAX


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_页码辅助函数容错非有限值(bad):
    assert clamp_page(bad) == 1
    assert 1 <= clamp_page_size(bad) <= 50


def test_分页描述容错非有限请求页长():
    block = paging_block(
        page=1, requested=float("inf"), effective=50, returned=1, total=100)

    assert block["page_size_requested"] == 50
    assert block["has_more"] is True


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
