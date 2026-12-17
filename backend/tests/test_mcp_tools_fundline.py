"""MCP 资金线工具：金额字符串、分页、断点和权限。"""
from __future__ import annotations

import asyncio
from datetime import date
from decimal import Decimal

import pytest
from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import BaseModel
from sqlalchemy import select
from starlette.requests import Request

from app.mcp.asgi import PRINCIPAL_KEY
from app.mcp.auth import McpPrincipal
from app.mcp.tools import books, fund_line as detail
from app.models import BankStatement, BankStatementRow, Subject
from tests.mcp_helpers import error_of


def _ctx(principal: McpPrincipal) -> Context:
    request = Request({
        "type": "http", "method": "POST", "path": "/api/mcp", "headers": [],
        "state": {PRINCIPAL_KEY: principal},
    })
    req_ctx = ServerRequestContext(
        session=None, lifespan_context=None, protocol_version="2025-06-18",
        method="tools/call", request=request,
    )
    return Context(request_context=req_ctx)


def _call(fn, **kwargs):
    from tests.mcp_helpers import _normalize_call_args
    ctx_val = kwargs.pop("ctx", None)
    call_args = _normalize_call_args(fn.__name__, fn, kwargs)
    if ctx_val is not None:
        call_args["ctx"] = ctx_val
    result = fn(**call_args)
    if isinstance(result, CallToolResult):
        return result
    if isinstance(result, BaseModel):
        return result.model_dump()
    return result


@pytest.fixture
def principal(admin_user):
    return McpPrincipal(user_id=admin_user.id, username=admin_user.username,
                        token_id=0, token_name="test")


@pytest.fixture
def ctx(principal):
    return _ctx(principal)


def _account(db, book):
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    parent.is_leaf = False
    db.flush()
    account = Subject(
        book_id=book.id, year=book.start_year, code="100201", name="基本户",
        parent_id=parent.id, level=parent.level + 1, category="ASSET",
        direction="DEBIT", is_leaf=True, carry_forward=False, sort_no=1,
        active=True,
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def _statement(db, book, account):
    statement = BankStatement(
        book_id=book.id, account_subject_id=account.id,
        account_subject_code=account.code, filename="7月.xlsx",
        file_path=f"{book.id}/7月.xlsx", container_format="XLSX",
        bank_name="测试银行", account_no="62220001", account_name="基本户",
        period_start=date(2026, 7, 1), period_end=date(2026, 7, 31),
        opening_balance=Decimal("1000"), closing_balance=Decimal("900"),
        row_count=2, parse_status="OK", parse_message="", diagnosis={},
        uploaded_by="tester",
    )
    db.add(statement)
    db.flush()
    for seq, (direction, amount, balance) in enumerate(
            [("IN", "100", "1100"), ("OUT", "50", "900")], start=1):
        db.add(BankStatementRow(
            statement_id=statement.id, book_id=book.id, seq=seq,
            tx_date=date(2026, 7, seq), tx_time="10:00:00", direction=direction,
            amount=Decimal(amount), balance=Decimal(balance), summary=f"第{seq}笔",
            purpose="", counterparty_name="对方", counterparty_account="",
            extra={}, status="OPEN", problems=[],
        ))
    db.commit()
    return statement


def test_get_fund_line返回银行侧汇总断点和分页口径(db, book, ctx):
    account = _account(db, book)
    _statement(db, book, account)
    sources = _call(books.get_book_overview, ctx=ctx, book=book.id, include=["fund_sources"])
    assert f"account:{book.id}:{account.id}" in [item["id"] for item in sources["fund_sources"]]
    compact = _call(detail.get_fund_line, ctx=ctx,
                    source_id=f"account:{book.id}:{account.id}", page=1, page_size=1)
    assert compact["rows"][0]["sources"] == []
    result = _call(detail.get_fund_line, ctx=ctx,
                   source_id=f"account:{book.id}:{account.id}",
                   page=1, page_size=1, include_sources=True)
    assert result["total"] == 2
    assert result["page_size"] == 1
    assert len(result["rows"]) == 1
    assert result["rows"][0]["amount"] == "100.00"
    assert result["currency"] == "CNY"
    assert result["rows"][0]["sources"][0]["status"] == "OPEN"
    assert result["summary"]["transaction_count"] == 2
    assert result["summary"]["chain_status"] == "BROKEN"
    assert result["summary"]["closing_balance"] == "900.00"
    assert any(issue["kind"] == "BALANCE_GAP" for issue in result["issues"])
    assert result["caliber"] == "bank_statement_line"
    # 「这里是银行侧、账面侧去哪看」写在**工具描述**里（notes 不再复读它）
    assert "账面侧" in detail._DESC_FUND_LINE


def test_空结果分清从未导入与窗口内没有(db, book, ctx):
    """**两种空长得一模一样**：从没导入过对账单 vs 导入过但这个窗口里没有。

    前者被读成「这个账户没有收支」就错了 —— 它是「没有可对的对象」。
    """
    account = _account(db, book)
    never = _call(detail.get_fund_line, ctx=ctx,
                  source_id=f"account:{book.id}:{account.id}")
    assert never["total"] == 0
    assert any("从未导入过对账单" in note for note in never["notes"])

    _statement(db, book, account)
    window = _call(detail.get_fund_line, ctx=ctx,
                   source_id=f"account:{book.id}:{account.id}",
                   from_date="2026-01-01", to_date="2026-01-31")
    assert window["total"] == 0
    assert any("导入过对账单" in note and "窗口内没有" in note
               for note in window["notes"])


def test_get_fund_line拒绝非1002账户(db, book, ctx, subjects):
    result = _call(detail.get_fund_line, ctx=ctx,
                   source_id=f"account:{book.id}:{subjects['1001'].id}")
    assert isinstance(result, CallToolResult)
    assert result.is_error
    assert "1002" in error_of(result)["message"]


def test_get_fund_line无授权是结构化错误(db, book, plain_user):
    ctx = _ctx(McpPrincipal(user_id=plain_user.id, username=plain_user.username,
                            token_id=0, token_name="test"))
    result = _call(detail.get_fund_line, ctx=ctx,
                   source_id=f"account:{book.id}:1")
    assert isinstance(result, CallToolResult)
    assert result.is_error
    assert error_of(result)["code"] == "forbidden"


def test_get_fund_line拒绝越界资金源编号(db, book, ctx):
    """卡、共享卡 source、账户 source 中的科目编号越界都返回入参错误。"""
    results = [
        _call(detail.get_fund_line, ctx=ctx, card_id=2147483648),
        _call(detail.get_fund_line, ctx=ctx,
              source="shared_card:2147483648"),
        _call(detail.get_fund_line, ctx=ctx,
              source=f"account:{book.id}:2147483648"),
    ]
    for result in results:
        assert isinstance(result, CallToolResult) and result.is_error
        assert error_of(result)["code"] == "bad_request"


def test_get_fund_line已注册():
    from app.mcp.server import mcp_server, register_tools
    register_tools(mcp_server)
    names = {tool.name for tool in asyncio.run(mcp_server.list_tools())}
    assert "get_fund_line" in names
