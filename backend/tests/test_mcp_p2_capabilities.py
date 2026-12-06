"""P2 测试：``ledger_balance`` 多前缀与跨账套、账套别名 ``aliases``、MCP 原生 Prompts。"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import pytest

from app.accounting.periods import create_periods, ensure_periods
from app.accounting.years import copy_chart, ensure_book_year
from app.mcp.server import mcp_server
from app.models import Book, UserBook
from app.seed.chart_of_accounts import install_chart
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal, period_rows_of, rows_of


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _new_book(db, user, *, name: str, aliases: str = "", with_access: bool = True):
    tag = uuid.uuid4().hex[:6]
    b = Book(
        company_name=f"{name}公司{tag}",
        name=f"{name}{tag}",
        aliases=aliases,
        start_year=2026,
        start_month=1,
    )
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    if with_access:
        db.add(UserBook(user_id=user.id, book_id=b.id, role="OWNER"))
    db.commit()
    db.refresh(b)
    return b


# --------------------------------------------------------------------- ledger_balance 多前缀 + 跨账套


def test_ledger_balance_code_prefixes_and_cross_book(db, book, admin_user, make_voucher, principal):
    """code_prefixes 一次查全货币资金；book_ids 逐本返回、顶层仍属锚点、不给跨账套合计。"""
    other = _new_book(db, admin_user, name="分店账套")
    hidden = _new_book(db, admin_user, name="无权账套", with_access=False)
    make_other = build_voucher_factory(db, other, admin_user)

    make_voucher("2026-03-05", dr=[("1001", "500.00", "现金收款"), ("1002", "8000.00", "银行收款")],
                 cr=[("5001", "8500.00", "收入")], posted=True)
    make_other("2026-03-06", dr=[("1002", "12000.00", "分店收款")],
               cr=[("5001", "12000.00", "分店收入")], posted=True)

    # 1) 单账套多前缀：同时命中 1001 和 1002，且不出现 books 键
    single = call_tool(
        "ledger_balance", principal,
        book_id=book.id, period_code="2026-03",
        code_prefixes=["1001", "1002", "1012"], subject_scope="leaf",
    )
    assert "books" not in single
    codes = {r["code"]: r["closing"] for r in rows_of(single)}
    assert codes["1001"] == "500.00"
    assert codes["1002"] == "8000.00"
    assert "5001" not in codes

    # 2) book_ids 仅含锚点 → 无 books 键（旧调用兼容）
    noop = call_tool(
        "ledger_balance", principal,
        book_id=book.id, book_ids=[book.id], period_code="2026-03",
        code_prefixes=["1001", "1002"], subject_scope="leaf",
    )
    assert "books" not in noop

    # 3) 跨账套：锚点顶层不变，附加账套在 books[] 里
    cross = call_tool(
        "ledger_balance", principal,
        book_id=book.id, book_ids=[other.id], period_code="2026-03",
        code_prefixes=["1001", "1002"], subject_scope="leaf",
    )
    assert rows_of(cross) == rows_of(single)
    assert len(cross["books"]) == 1
    m = cross["books"][0]
    assert m["book_id"] == other.id
    assert m["status"] == "OK"
    assert {r["code"]: r["closing"] for r in rows_of(m)} == {"1002": "12000.00"}
    assert any("不给跨账套合计" in n for n in cross["notes"])

    # 4) 附加账套缺期间 → NO_PERIOD（不是 0）
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    no_p = call_tool(
        "ledger_balance", principal,
        book_id=book.id, book_ids=[other.id], period_code="2027-01",
        code_prefixes=["1002"],
    )
    assert no_p["books"][0]["status"] == "NO_PERIOD"
    assert no_p["books"][0]["rows"] == []

    # 5) 拒绝路径：无权账套 403、缺 period_code 400、跨账套传 period_id/subject_ids 400、空 code_prefixes 400
    err_403 = call_tool_expect_error(
        "ledger_balance", principal,
        book_id=book.id, book_ids=[hidden.id], period_code="2026-03",
    )
    assert err_403.code == "forbidden"

    err_no_pc = call_tool_expect_error(
        "ledger_balance", principal,
        book_id=book.id, book_ids=[other.id],
    )
    assert err_no_pc.code == "bad_request" and "period" in err_no_pc.message

    from app.models import Period, Subject
    p_2026_03 = db.query(Period).filter_by(book_id=book.id, year=2026, month=3).one()
    s_1002 = db.query(Subject).filter_by(book_id=book.id, year=2026, code="1002").one()
    err_pid = call_tool_expect_error(
        "ledger_balance", principal,
        book_id=book.id, book_ids=[other.id], period_code="2026-03", period_id=p_2026_03.id,
    )
    assert err_pid.code == "bad_request" and "period_id" in err_pid.message

    err_sid = call_tool_expect_error(
        "ledger_balance", principal,
        book_id=book.id, book_ids=[other.id], period_code="2026-03", subject_ids=[s_1002.id],
    )
    assert err_sid.code == "bad_request" and "subject_ids" in err_sid.message

    err_empty = call_tool_expect_error(
        "ledger_balance", principal,
        book_id=book.id, period_code="2026-03", code_prefixes=[],
    )
    assert err_empty.code == "bad_request"


# --------------------------------------------------------------------- Book aliases


def test_book_aliases_http_and_mcp_discovery(client, auth, db, admin_user, principal):
    """账套 aliases 可经 HTTP 建/改，并被 list_books / accounting_context / global_search 识别。"""
    tag = uuid.uuid4().hex[:6]
    r_create = client.post(
        "/api/books",
        headers=auth,
        json={
            "company_name": f"周宇翔工作室{tag}",
            "name": f"经营账{tag}",
            "aliases": "民宿, 尾号3756, 莫干山",
            "start_year": 2026,
            "start_month": 1,
        },
    )
    assert r_create.status_code == 201, r_create.text
    bid = r_create.json()["id"]

    # list_books 按口语别名命中
    lb = call_tool("list_books", principal, keyword="莫干山")
    assert [row["id"] for row in lb["items"]] == [bid]
    assert "3756" in lb["items"][0]["aliases"]

    # accounting_context 透出 aliases
    ctx_out = call_tool("get_book_overview", principal, book_id=bid)
    assert "莫干山" in ctx_out["book"]["aliases"]

    # global_search 按别名直接定位账套
    gs = call_tool("global_search", principal, query="莫干山", scopes=["books"])
    assert [b["book_id"] for b in gs["books"]] == [bid]

    # HTTP PUT 更新别名
    r_upd = client.put(
        f"/api/books/{bid}",
        headers=auth,
        json={"aliases": "西湖民宿, 尾号9988"},
    )
    assert r_upd.status_code == 200, r_upd.text
    assert r_upd.json()["aliases"] == "西湖民宿, 尾号9988"

    lb2 = call_tool("list_books", principal, keyword="西湖民宿")
    assert [row["id"] for row in lb2["items"]] == [bid]

    # 单账套详情接口 GET /api/books/{id} 也必须返回 aliases（前端编辑弹窗依赖）
    r_detail = client.get(f"/api/books/{bid}", headers=auth)
    assert r_detail.status_code == 200, r_detail.text
    assert r_detail.json()["aliases"] == "西湖民宿, 尾号9988"


# --------------------------------------------------------------------- MCP Native Prompts


def test_mcp_prompts_registered_and_usable_e2e(client, auth, admin_user):
    """5 个内置场景 Prompts 注册齐全，且真实 MCP 客户端能 prompts/list 与 prompts/get。"""
    prompts = asyncio.run(mcp_server.list_prompts())
    names = {p.name for p in prompts}
    assert names == {
        "locate_anything",
        "cash_overview",
        "check_payment",
        "counterparty_balance",
        "boss_monthly_brief",
        "reconcile_bank",
    }

    res = asyncio.run(mcp_server.get_prompt("locate_anything", {"query": "张三房租"}))
    assert res.messages
    assert "global_search" in res.messages[0].content.text
    assert "张三房租" in res.messages[0].content.text

    # 审查 #13 回归：counterparty_balance 无参分支必须给出合法的 book_id + period_code 调用模板
    cp_res = asyncio.run(mcp_server.get_prompt("counterparty_balance", {}))
    cp_txt = cp_res.messages[0].content.text
    assert "book=" in cp_txt and "period=" in cp_txt

    # 真实 MCP SDK 客户端走 Streamable HTTP 端到端调用 prompts/list & prompts/get
    import anyio
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from app.main import app
    from tests.test_mcp_auth import issue

    token = issue(client, auth, admin_user.id)

    async def _run():
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://testserver",
            headers={"Authorization": f"Bearer {token}"},
        ) as http_client:
            async with streamable_http_client(
                "http://testserver/api/mcp", http_client=http_client,
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    listed = await session.list_prompts()
                    got = await session.get_prompt("check_payment", {"target": "电费"})
                    return listed, got

    listed, got = anyio.run(_run)
    assert {p.name for p in listed.prompts} == names
    assert got.messages and "counterparty_cash" in got.messages[0].content.text
