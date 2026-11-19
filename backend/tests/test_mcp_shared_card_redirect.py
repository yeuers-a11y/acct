"""MCP：查一个登记在共享卡上的科目，要按整张卡对账，而不是按单账套单科目。

用户口径（2026-11-16）：「让 AI 对 A 账套 100201 科目和流水，AI 要自动知道
要去核对 100201 所属的共享卡的资金和账面，要一起核对 B 账套。」

这一组钉住：
  · ``get_fund_line(source_id="account:A:科目")`` 在这个科目登记于共享卡时
    **自动改道**成整张卡，并在 notes 里说明改了道；
  · ``list_fund_sources`` **不再单列**卡成员的科目（否则 agent 会挑那个 id）；
  · 插件不可用时**退回单科目口径**，不能因此查不到东西。
"""
from __future__ import annotations

import pytest
from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import BaseModel
from sqlalchemy import select
from starlette.requests import Request

from app.mcp.asgi import PRINCIPAL_KEY
from app.mcp.auth import McpPrincipal
from app.mcp.tools import detail, sharedcard
from app.models import Subject

CARD = {"id": 7, "name": "工行卡", "bank_name": "工行", "account_no": "6222",
        "members": [{"book_id": None, "subject_code": "100201", "enabled": True}]}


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
    result = fn(**kwargs)
    if isinstance(result, CallToolResult):
        from tests.mcp_helpers import error_of

        raise AssertionError(f"工具报错了：{error_of(result)}")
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


@pytest.fixture
def account(db, book):
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    parent.is_leaf = False
    db.flush()
    row = Subject(
        book_id=book.id, year=book.start_year, code="100201", name="基本户",
        parent_id=parent.id, level=parent.level + 1, category="ASSET",
        direction="DEBIT", is_leaf=True, carry_forward=False, sort_no=1,
        active=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _fake_plugin(book_id, *, cards_calls=None):
    """按路由名分派插件回包；``/cards`` 里的成员指向 ``book_id`` 的 100201。"""

    def _plugin(route, params=None):
        if cards_calls is not None:
            cards_calls.append(route)
        if route == "/cards":
            return {"cards": [dict(CARD, members=[dict(CARD["members"][0], book_id=book_id)])]}
        assert route == "/cards/7/fund-line", route
        return {
            "card": {"id": 7, "name": "工行卡", "bank_name": "工行", "account_no": "6222"},
            "members": [{"book_id": book_id, "book_name": "甲账套"}],
            "scope": {"from_date": "2026-07-01", "to_date": "2026-07-31"},
            "rows": [{"id": "1", "tx_date": "2026-07-03", "tx_time": "",
                      "direction": "IN", "amount": "100.00", "balance": "1100.00",
                      "summary": "货款", "purpose": "", "counterparty": "",
                      "ownership": "", "owner_name": ""}],
            "total": 1, "page": params.get("page") if params else 1, "page_size": 50,
            "totals": {"count": 1, "income": "100.00", "expense": "0.00",
                       "opening": "1000.00", "closing": "1100.00", "statement_count": 1},
            "chain": {"ok": True, "issues": []},
        }

    return _plugin


def test_科目在共享卡上时资金线改成整张卡(ctx, db, book, account, monkeypatch):
    monkeypatch.setattr(sharedcard, "_call", _fake_plugin(book.id))

    out = _call(detail.get_fund_line, ctx=ctx,
                source_id=f"account:{book.id}:{account.id}")

    assert out["source_kind"] == "SHARED_CARD"
    assert out["source_id"] == "shared_card:7"
    assert out["source_name"] == "工行卡"
    # 改道必须说出来，否则 agent 以为自己查的只是那一本账。
    assert "共享卡「工行卡」" in out["notes"][0]
    assert "get_shared_card_ledger_line" in out["notes"][0]


def test_改道时传的日期范围要说没用上(ctx, db, book, account, monkeypatch):
    monkeypatch.setattr(sharedcard, "_call", _fake_plugin(book.id))

    out = _call(detail.get_fund_line, ctx=ctx,
                source_id=f"account:{book.id}:{account.id}",
                from_date="2026-07-01", to_date="2026-07-31")

    assert "没有用上" in out["notes"][0]
    # 只写在 notes 里人读得到、脚本读不到 —— B3：静默失效最危险。
    assert out["ignored_params"] == ["from_date", "to_date"]


def test_只传一个日期时ignored_params只列那一个(ctx, db, book, account,
                                              monkeypatch):
    monkeypatch.setattr(sharedcard, "_call", _fake_plugin(book.id))

    out = _call(detail.get_fund_line, ctx=ctx,
                source_id=f"account:{book.id}:{account.id}",
                from_date="2026-07-01")

    assert out["ignored_params"] == ["from_date"]


def test_没传日期时返回体里没有ignored_params键(ctx, db, book, account,
                                          monkeypatch):
    """没参数被忽略时不出这个键 —— 每次调用白带一个空数组是噪音。"""
    monkeypatch.setattr(sharedcard, "_call", _fake_plugin(book.id))

    out = _call(detail.get_fund_line, ctx=ctx,
                source_id=f"account:{book.id}:{account.id}")

    assert "ignored_params" not in out


def test_科目不在卡上时照旧查单科目(ctx, db, book, account, monkeypatch):
    def _no_cards(route, params=None):
        if route == "/cards":
            return {"cards": [dict(CARD, members=[{"book_id": book.id,
                                                   "subject_code": "100299",
                                                   "enabled": True}])]}
        raise AssertionError(f"不该调 {route}")

    monkeypatch.setattr(sharedcard, "_call", _no_cards)

    out = _call(detail.get_fund_line, ctx=ctx,
                source_id=f"account:{book.id}:{account.id}")

    assert out["source_kind"] == "ACCOUNT"
    assert out["source_id"] == f"account:{book.id}:{account.id}"


def test_插件不可用时退回单科目口径(ctx, db, book, account, monkeypatch):
    from app.mcp.errors import McpNotSupportedError

    def _unavailable(route, params=None):
        # ``_call`` 会把插件异常翻成 MCP 错误，这里直接抛翻好的那一种。
        raise McpNotSupportedError("共享卡对账功能尚未在当前部署中启用")

    monkeypatch.setattr(sharedcard, "_call", _unavailable)

    out = _call(detail.get_fund_line, ctx=ctx,
                source_id=f"account:{book.id}:{account.id}")

    assert out["source_kind"] == "ACCOUNT"


def test_共享卡的has_statement由插件给出(ctx, db, book, account, monkeypatch):
    """共享卡的对账单状态**不是 null**：插件的 /cards 每张卡带 summary
    （最近一份对账单），agent 不用逐卡补查。"""
    def _plugin(route, params=None):
        assert route == "/cards", route
        card = dict(CARD, members=[dict(CARD["members"][0], book_id=book.id)])
        card["summary"] = {"statement_id": 3, "period_start": "2026-07-01",
                           "period_end": "2026-07-31", "row_count": 12,
                           "assigned": 12, "pending": 0}
        return {"cards": [card]}

    monkeypatch.setattr(sharedcard, "_call", _plugin)
    out = _call(detail.list_fund_sources, ctx=ctx, book_id=book.id)
    card = next(item for item in out["sources"] if item["kind"] == "SHARED_CARD")
    assert card["has_statement"] is True
    assert card["statement_note"] == "已导入对账单"


def test_共享卡没有对账单时说未导入(ctx, db, book, account, monkeypatch):
    def _plugin(route, params=None):
        assert route == "/cards", route
        card = dict(CARD, members=[dict(CARD["members"][0], book_id=book.id)])
        card["summary"] = {}
        return {"cards": [card]}

    monkeypatch.setattr(sharedcard, "_call", _plugin)
    out = _call(detail.list_fund_sources, ctx=ctx, book_id=book.id)
    card = next(item for item in out["sources"] if item["kind"] == "SHARED_CARD")
    assert card["has_statement"] is False
    assert card["statement_note"] == "未导入对账单"


def test_资金源清单不再单列卡成员的科目(ctx, db, book, account, monkeypatch):
    monkeypatch.setattr(sharedcard, "_call", _fake_plugin(book.id))

    out = _call(detail.list_fund_sources, ctx=ctx, book_id=book.id)
    sources = out["sources"]

    ids = {item["id"] for item in sources}
    assert f"account:{book.id}:{account.id}" not in ids
    assert "shared_card:7" in ids
