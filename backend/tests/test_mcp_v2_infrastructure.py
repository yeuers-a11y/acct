"""MCP v2 基础设施全面回归测试。

覆盖本次深度重构的 10 大核心能力：
1. 智能 ``book`` / ``books`` 解析（ID、数字串、账套名、公司名、别名、唯一子串、歧义候选与未找到清单）；
2. 统一参数语法与透明别名归一（``book_id``→``book``、``period_code``/``month``→``period``、
   ``date_from``→``from_date``、``source_id``→``source``、拼写纠偏、废弃口径参数拒绝）；
3. ``get_book_overview`` 一站式总览（三板块合并 + ``include`` 裁剪 + ``year`` 筛选）；
4. ``query_ledger_detail`` 双模式统一（``mode="account"`` 滚动流水账/共户拆户 + ``mode="prefix"`` 科目前缀月明细/父级小计）；
5. ``get_fund_line`` 三侧统一（``side="bank"`` / ``"book"`` / ``"both"`` 含 ``comparison``，支持 ``book+subject_code`` 免查 ``source_id``）；
6. ``manage_shared_card_links`` 统一核对组写入口（``action="link"|"unlink"``）；
7. ``read_artifact`` 大结果切片、分页、关键字 AND 过滤、列投影与跨用户 403 隔离；
8. ``batch_query`` 单轮批量只读执行、单条错误隔离、拒绝写工具与嵌套调用、8 条上限；
9. 标准 MCP Resources & Resource Templates（静态 ``cwq://guide/caliber`` / ``cwq://books`` 与
   动态 ``cwq://books/{id}/*`` / ``cwq://artifacts/{id}``，经真实 MCP SDK 客户端端到端鉴权读取）；
10. 首包 Prompt + Schema 体积硬性预算红线（较 v1 的 134 KB 大幅压降）。
"""
from __future__ import annotations

import asyncio
import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.mcp import artifacts
from app.mcp.params import normalize_tool_arguments
from app.mcp.server import INSTRUCTIONS, mcp_server
from app.models import BankStatement, BankStatementRow, Book, BookYear, Entry, Period, Subject, UserBook, Voucher
from tests.mcp_helpers import call_tool, call_tool_expect_error, error_of, make_principal


def _setup_ledger_book(db, admin_user, *, name: str = "星辰物业账套",
                       company_name: str = "星辰物业管理有限公司",
                       aliases: str = "物业A",
                       notes: str = "2#712 铺位历任租户共用末级科目，查个人押金须拆摘要") -> dict:
    """创建一个带 2026-01/02 期间、银行存款、其他应付款、管理费用与凭证的测试账套。"""
    book = Book(
        name=name,
        company_name=company_name,
        aliases=aliases,
        accounting_notes=notes,
        start_year=2026,
        start_month=1,
        subject_code_rule="4-2-2",
    )
    db.add(book)
    db.flush()
    db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
    db.add(BookYear(book_id=book.id, year=2026))
    db.flush()

    p1 = Period(book_id=book.id, year=2026, month=1, ord=202601, locked=False)
    p2 = Period(book_id=book.id, year=2026, month=2, ord=202602, locked=False)
    db.add_all([p1, p2])
    db.flush()

    s_bank_root = Subject(
        book_id=book.id, year=2026, code="1002", name="银行存款",
        category="ASSET", direction="DEBIT", level=1, is_leaf=False, active=True,
    )
    s_dep_root = Subject(
        book_id=book.id, year=2026, code="2241", name="其他应付款",
        category="LIABILITY", direction="CREDIT", level=1, is_leaf=False, active=True,
    )
    s_exp_root = Subject(
        book_id=book.id, year=2026, code="5602", name="管理费用",
        category="PROFIT", direction="DEBIT", level=1, is_leaf=False, active=True,
    )
    db.add_all([s_bank_root, s_dep_root, s_exp_root])
    db.flush()

    s_bank = Subject(
        book_id=book.id, year=2026, code="100201", name="招行基本户",
        category="ASSET", direction="DEBIT", level=2, parent_id=s_bank_root.id, is_leaf=True, active=True,
    )
    s_dep = Subject(
        book_id=book.id, year=2026, code="224101", name="2#712押金",
        category="LIABILITY", direction="CREDIT", level=2, parent_id=s_dep_root.id, is_leaf=True, active=True,
    )
    s_exp = Subject(
        book_id=book.id, year=2026, code="560201", name="办公费",
        category="PROFIT", direction="DEBIT", level=2, parent_id=s_exp_root.id, is_leaf=True, active=True,
    )
    db.add_all([s_bank, s_dep, s_exp])
    db.flush()

    v1 = Voucher(
        book_id=book.id, period_id=p1.id, voucher_no="记-001", voucher_date=date(2026, 1, 10),
        status="UNPOSTED", created_by=admin_user.id,
    )
    v2 = Voucher(
        book_id=book.id, period_id=p1.id, voucher_no="记-002", voucher_date=date(2026, 1, 20),
        status="UNPOSTED", created_by=admin_user.id,
    )
    v3 = Voucher(
        book_id=book.id, period_id=p2.id, voucher_no="记-001", voucher_date=date(2026, 2, 5),
        status="UNPOSTED", created_by=admin_user.id,
    )
    db.add_all([v1, v2, v3])
    db.flush()

    db.add_all([
        Entry(voucher_id=v1.id, book_id=book.id, period_ord=202601, line_no=1, subject_id=s_bank.id, direction="DEBIT", amount=Decimal("5000.00"), summary="收张三2#712押金"),
        Entry(voucher_id=v1.id, book_id=book.id, period_ord=202601, line_no=2, subject_id=s_dep.id, direction="CREDIT", amount=Decimal("5000.00"), summary="收张三2#712押金"),
        Entry(voucher_id=v2.id, book_id=book.id, period_ord=202601, line_no=1, subject_id=s_exp.id, direction="DEBIT", amount=Decimal("800.00"), summary="付办公用品费"),
        Entry(voucher_id=v2.id, book_id=book.id, period_ord=202601, line_no=2, subject_id=s_bank.id, direction="CREDIT", amount=Decimal("800.00"), summary="付办公用品费"),
        Entry(voucher_id=v3.id, book_id=book.id, period_ord=202602, line_no=1, subject_id=s_bank.id, direction="DEBIT", amount=Decimal("6000.00"), summary="收李四2#712押金"),
        Entry(voucher_id=v3.id, book_id=book.id, period_ord=202602, line_no=2, subject_id=s_dep.id, direction="CREDIT", amount=Decimal("6000.00"), summary="收李四2#712押金"),
    ])
    db.flush()
    v1.status = "POSTED"
    v2.status = "POSTED"
    db.flush()

    stmt = BankStatement(
        book_id=book.id,
        account_subject_id=s_bank.id,
        account_subject_code=s_bank.code,
        bank_name="招商银行",
        account_no="622588880001",
        filename="cmb_202601.xlsx",
        file_path="/tmp/cmb_202601.xlsx",
        row_count=2,
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
        opening_balance=Decimal("0.00"),
        closing_balance=Decimal("4200.00"),
        parse_status="OK",
        uploaded_by=admin_user.id,
    )
    db.add(stmt)
    db.flush()
    db.add_all([
        BankStatementRow(
            statement_id=stmt.id, book_id=book.id, seq=1, tx_date=date(2026, 1, 10),
            direction="IN", amount=Decimal("5000.00"), balance=Decimal("5000.00"),
            counterparty_name="张三", summary="2#712押金", status="POSTED",
            matched_voucher_id=v1.id,
        ),
        BankStatementRow(
            statement_id=stmt.id, book_id=book.id, seq=2, tx_date=date(2026, 1, 20),
            direction="OUT", amount=Decimal("800.00"), balance=Decimal("4200.00"),
            counterparty_name="晨光文具", summary="办公费", status="OPEN",
        ),
    ])
    db.commit()
    return {
        "book": book,
        "p1": p1,
        "p2": p2,
        "s_bank": s_bank,
        "s_dep": s_dep,
        "s_exp": s_exp,
    }


# --------------------------------------------------------------------- 1. 智能 book 解析


def test_smart_book_resolution_by_id_name_alias_and_errors(db, admin_user):
    info = _setup_ledger_book(db, admin_user)
    book = info["book"]
    # 再建一本有共同前缀的账套测歧义
    b2 = Book(name="星辰商贸账套", company_name="星辰商贸有限公司", start_year=2026, start_month=1, subject_code_rule="4-2-2")
    db.add(b2)
    db.flush()
    db.add(UserBook(user_id=admin_user.id, book_id=b2.id, role="OWNER"))
    db.commit()

    p = make_principal(user_id=admin_user.id)

    # ID / 数字串 / 精确名 / 公司名 / 别名 / 唯一子串全部命中同一本账
    for ref in (book.id, str(book.id), "星辰物业账套", "星辰物业管理有限公司", "物业A", "物业"):
        out = call_tool("get_book_overview", p, book=ref, include=["context"])
        assert out["book"]["id"] == book.id

    # 歧义关键字：返回候选列表与清晰提示
    err_amb = call_tool_expect_error("get_book_overview", p, book="星辰")
    assert err_amb.code == "bad_request"
    assert "匹配到多本账套" in err_amb.message
    detail = (err_amb.result.structured_content or {}).get("error", {}).get("detail") or {}
    cand_ids = {c["id"] for c in detail.get("candidates", [])}
    assert {book.id, b2.id}.issubset(cand_ids)

    # 不存在的关键字：列出当前可用账套
    err_missing = call_tool_expect_error("get_book_overview", p, book="完全不存在的公司XYZ")
    assert err_missing.code == "not_found"
    detail = (err_missing.result.structured_content or {}).get("error", {}).get("detail") or {}
    assert any(c["id"] == book.id for c in detail.get("available_books", []))


# --------------------------------------------------------------------- 2. 参数别名归一与纠偏


def test_parameter_alias_normalization_and_rejected_caliber():
    allowed = {"book", "books", "period", "from_period", "from_date", "to_date", "page_size"}
    norm, err_hints = normalize_tool_arguments(
        "search_vouchers",
        {
            "book_id": 1,
            "book_ids": [2, "物业A"],
            "period_code": "2026-01",
            "date_from": "2026-01-01",
            "date_to": "2026-01-31",
            "limit": 20,
        },
        allowed,
    )
    assert err_hints == []
    assert norm == {
        "book": 1,
        "books": [2, "物业A"],
        "period": "2026-01",
        "from_date": "2026-01-01",
        "to_date": "2026-01-31",
        "page_size": 20,
    }

    # 废弃口径参数明确拒绝
    _, hints1 = normalize_tool_arguments("search_vouchers", {"book": 1, "include_unposted": True}, allowed)
    assert hints1 and "统一纳入全部凭证" in hints1[0]

    _, hints2 = normalize_tool_arguments("search_vouchers", {"book": 1, "status": "POSTED"}, allowed)
    assert hints2 and "不再按已记账/未记账筛选" in hints2[0]

    # 拼写错误给近似建议
    _, hints3 = normalize_tool_arguments("search_vouchers", {"book": 1, "peroid": "2026-01"}, allowed)
    assert hints3 and "period" in hints3[0]


# --------------------------------------------------------------------- 3. get_book_overview 一站式总览


def test_get_book_overview_all_and_selective_sections(db, admin_user):
    info = _setup_ledger_book(db, admin_user)
    p = make_principal(user_id=admin_user.id)

    full = call_tool("get_book_overview", p, book="物业A")
    assert full["caliber"] == "book_overview"
    assert full["included"] == ["context", "periods", "fund_sources"]
    assert full["book"]["id"] == info["book"].id
    assert "2#712" in full["book"]["accounting_notes"]
    assert full["current_year"] == 2026
    assert len(full["periods"]) == 2
    assert full["statement_coverage"] == "2026-01-31"
    assert any(s["kind"] == "ACCOUNT" and s["has_statement"] is True for s in full["fund_sources"])

    # 只取 periods 板块
    only_periods = call_tool("get_book_overview", p, book=info["book"].id, include=["periods"], year=2026)
    assert only_periods["included"] == ["periods"]
    assert len(only_periods["periods"]) == 2
    assert only_periods["fund_sources"] == []
    assert only_periods["cash_subjects"] == []


# --------------------------------------------------------------------- 4. query_ledger_detail 双模式统一


def test_query_ledger_detail_account_and_prefix_modes(db, admin_user):
    info = _setup_ledger_book(db, admin_user)
    p = make_principal(user_id=admin_user.id)

    # 自动分流为 account 模式：共户拆户（全科目余额 11000 贷方，张三仅 5000）
    acc = call_tool(
        "query_ledger_detail", p,
        book="物业A",
        subject_code="224101",
        from_period="earliest",
        period="2026-02",
        keyword="张三",
        include_counterparty=True,
    )
    assert acc["mode"] == "account"
    assert acc["summary"]["closing_abs"] == "11000.00"
    assert acc["summary"]["side"] == "贷"
    assert acc["filtered_summary"]["entry_count"] == 1
    assert acc["filtered_summary"]["credit"] == "5000.00"

    # 自动分流为 prefix 模式：按 5602 查 2026-01 费用明细 + 父级小计
    pref = call_tool(
        "query_ledger_detail", p,
        book="物业A",
        code_prefix="5602",
        period="2026-01",
    )
    assert pref["mode"] == "prefix"
    assert pref["carry_forward_excluded"] is True
    assert pref["total"] == 1
    assert any(t["subject_code"] == "5602" and t["is_subtotal"] is True and t["debit"] == "800.00"
               for t in pref["subject_totals"])


# --------------------------------------------------------------------- 5. get_fund_line 三侧统一


def test_get_fund_line_bank_book_and_both_by_subject_code(db, admin_user):
    info = _setup_ledger_book(db, admin_user)
    p = make_principal(user_id=admin_user.id)

    # 直接传 book + subject_code，免查 source_id，一次拉双侧对照
    both = call_tool(
        "get_fund_line", p,
        book="物业A",
        subject_code="100201",
        period="2026-01",
        side="both",
    )
    assert both["side"] == "both"
    assert both["kind"] == "ACCOUNT"
    assert both["bank_available"] is True
    assert len(both["rows"]) == 2
    assert len(both["book_rows"]) == 2
    comp = both["comparison"]
    assert comp is not None
    assert comp["bank_closing"] == "4200.00"
    assert comp["book_closing"] == "4200.00"
    assert comp["closing_diff_book_minus_bank"] == "0.00"

    # 只查账面侧
    book_only = call_tool(
        "get_fund_line", p,
        source=both["source_id"],
        period="2026-01",
        side="book",
    )
    assert book_only["side"] == "book"
    assert len(book_only["book_rows"]) == 2
    assert book_only["rows"] == []


# --------------------------------------------------------------------- 6. read_artifact 分页、过滤与权限隔离


def test_read_artifact_slice_filter_projection_and_owner_isolation(admin_user, monkeypatch):
    from app.mcp.schemas import BookSummary, ListBooksResult
    from tests.mcp_helpers import make_ctx

    p_owner = make_principal(user_id=admin_user.id)
    p_other = make_principal(user_id=admin_user.id + 999, username="intruder")

    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 100)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.com")
    model = ListBooksResult(
        caliber="navigation",
        notes=[],
        total=30,
        items=[
            BookSummary(
                id=i,
                name=f"物业费-{i}" if i % 2 == 0 else f"电费-{i}",
                company_name=f"公司-{i}",
                role="OWNER",
                start_year=2026,
                start_month=1,
                latest_year=2026,
            )
            for i in range(1, 31)
        ],
    )
    spilled = artifacts.maybe_spill(model, ctx=make_ctx(p_owner))
    assert spilled.artifact is not None
    art_id = spilled.artifact.artifact_id

    # 1) 分页切片 + 列投影
    page1 = call_tool("read_artifact", p_owner, artifact_id=art_id, field="items", offset=0, limit=5, fields=["id", "name"])
    assert page1["matched_total"] == 30
    assert page1["returned"] == 5
    assert page1["has_more"] is True
    assert list(page1["rows"][0].keys()) == ["id", "name"]

    # 2) 关键字过滤
    filtered = call_tool("read_artifact", p_owner, artifact_id=art_id, field="items", keyword="物业费", limit=50)
    assert filtered["matched_total"] == 15
    assert all("物业费" in r["name"] for r in filtered["rows"])

    # 3) 跨用户隔离（严防越权读取）
    err = call_tool_expect_error("read_artifact", p_other, artifact_id=art_id)
    assert err.code == "forbidden"


# --------------------------------------------------------------------- 7. batch_query 批量只读与安全边界


def test_batch_query_fanout_isolation_and_write_guard(db, admin_user):
    info = _setup_ledger_book(db, admin_user)
    p = make_principal(user_id=admin_user.id)

    out = call_tool(
        "batch_query", p,
        calls=[
            {"id": "ov", "tool": "get_book_overview", "arguments": {"book": "物业A", "include": ["context"]}},
            {"id": "bal", "tool": "ledger_balance", "arguments": {"book": info["book"].id, "period": "2026-01", "code_prefixes": ["1002"]}},
            {"id": "bad", "tool": "get_book_overview", "arguments": {"book": "不存在账套XYZ"}},
        ],
    )
    assert out["caliber"] == "batch_query"
    assert out["total"] == 3
    assert out["succeeded"] == 2
    assert out["failed"] == 1
    assert out["results"][0]["ok"] is True
    assert out["results"][1]["ok"] is True
    assert out["results"][2]["ok"] is False
    assert out["results"][2]["error_code"] == "not_found"

    # 写工具与嵌套 batch_query 在结果列表中被安全拒绝（单条隔离，不拖垮整批）
    out_w = call_tool(
        "batch_query", p,
        calls=[
            {"id": "w", "tool": "update_book_notes", "arguments": {"book": info["book"].id, "accounting_notes": "x"}},
            {"id": "nest", "tool": "batch_query", "arguments": {"calls": []}},
        ],
    )
    assert out_w["succeeded"] == 0
    assert out_w["failed"] == 2
    assert out_w["results"][0]["error_code"] == "forbidden"
    assert "只读" in out_w["results"][0]["error_message"]
    assert out_w["results"][1]["error_code"] == "forbidden"

    # 超过 8 条上限拒绝
    err_cap = call_tool_expect_error(
        "batch_query", p,
        calls=[{"tool": "list_books", "arguments": {}} for _ in range(9)],
    )
    assert err_cap.code == "bad_request"


# --------------------------------------------------------------------- 8. MCP Resources 端到端协议测试


def test_mcp_resources_and_templates_e2e(client, auth, db, admin_user):
    from tests.test_mcp_auth import issue
    import anyio
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from app.main import app

    info = _setup_ledger_book(db, admin_user)
    token = issue(client, auth, admin_user.id)

    async def _run():
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {token}"},
        ) as http_client:
            async with streamable_http_client("http://testserver/api/mcp", http_client=http_client) as (
                read_stream, write_stream,
            ):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    res_list = await session.list_resources()
                    tpl_list = await session.list_resource_templates()
                    guide = await session.read_resource("cwq://guide/caliber")
                    books_res = await session.read_resource("cwq://books")
                    notes_res = await session.read_resource(f"cwq://books/{info['book'].id}/notes")
                    ov_res = await session.read_resource(f"cwq://books/{info['book'].id}/overview")
                    return res_list, tpl_list, guide, books_res, notes_res, ov_res

    res_list, tpl_list, guide, books_res, notes_res, ov_res = anyio.run(_run)

    assert {str(r.uri) for r in res_list.resources} == {"cwq://guide/caliber", "cwq://books"}
    assert {t.uri_template for t in tpl_list.resource_templates} == {
        "cwq://books/{book_id}/overview",
        "cwq://books/{book_id}/notes",
        "cwq://books/{book_id}/periods",
        "cwq://books/{book_id}/fund-sources",
        "cwq://artifacts/{artifact_id}",
    }
    assert "余额类字段符号约定" in guide.contents[0].text
    assert "星辰物业账套" in books_res.contents[0].text
    assert "2#712" in notes_res.contents[0].text
    assert "book_overview" in ov_res.contents[0].text


# --------------------------------------------------------------------- 9. Schema & Prompt 体积硬性预算红线


def test_v2_schema_and_instructions_budget():
    tools = asyncio.run(mcp_server.list_tools())
    assert len(tools) == 20

    inst_bytes = len(INSTRUCTIONS.encode("utf-8"))
    desc_bytes = sum(len((t.description or "").encode("utf-8")) for t in tools)
    schema_bytes = sum(len(json.dumps(t.input_schema, ensure_ascii=False).encode("utf-8")) for t in tools)
    total = inst_bytes + desc_bytes + schema_bytes

    # 相比 v1 的 134,040 B，硬性守住 < 60,000 B（压降 > 55%）
    assert inst_bytes < 8_000, f"INSTRUCTIONS 过大：{inst_bytes} B"
    assert total < 60_000, f"首包总上下文过大：{total} B（上限 60,000 B）"


# --------------------------------------------------------------------- 10. 审查问题全量回归守卫


def test_cwq_artifact_resource_owner_isolation_and_audit(client, auth, db, admin_user, monkeypatch, tmp_path):
    """验证 cwq://artifacts/{artifact_id} 正常读取、跨用户拒绝、缺失 meta fail-closed 及 Resource 读取写审计。"""
    from tests.test_mcp_auth import issue
    import anyio
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from sqlalchemy import select as sa_select
    from app.main import app
    from app.mcp.schemas import BookSummary, ListBooksResult
    from app.models import AuditLog, SysUser
    from tests.mcp_helpers import make_ctx

    info = _setup_ledger_book(db, admin_user)
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 100)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.com")

    model = ListBooksResult(
        caliber="navigation",
        notes=[],
        total=20,
        items=[
            BookSummary(
                id=i, name=f"账套-{i}", company_name=f"公司-{i}",
                role="OWNER", start_year=2026, latest_year=2026,
            )
            for i in range(1, 21)
        ],
    )
    spilled = artifacts.maybe_spill(model, ctx=make_ctx(make_principal(user_id=admin_user.id)))
    assert spilled.artifact is not None
    aid = spilled.artifact.artifact_id

    # 造一个缺失 .meta.json 的孤立产物验证 fail-closed
    orphan_id = "A" * 32
    (tmp_path / f"{orphan_id}.json").write_text('{"items": [{"id": 1}]}', encoding="utf-8")

    # 另一个用户
    other_user = SysUser(username="mcp_res_other", password_hash="x", active=True)
    db.add(other_user)
    db.commit()

    token_owner = issue(client, auth, admin_user.id, name="res_owner")
    token_other = issue(client, auth, other_user.id, name="res_other")

    async def _read_res(tok: str, uri: str):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {tok}"},
        ) as http_client:
            async with streamable_http_client("http://testserver/api/mcp", http_client=http_client) as (r, w):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    return await session.read_resource(uri)

    # 1) 属主可读 artifact / periods / fund-sources
    art_res = anyio.run(_read_res, token_owner, f"cwq://artifacts/{aid}")
    assert len(json.loads(art_res.contents[0].text)["items"]) == 20
    per_res = anyio.run(_read_res, token_owner, f"cwq://books/{info['book'].id}/periods")
    assert "2026-01" in per_res.contents[0].text
    fs_res = anyio.run(_read_res, token_owner, f"cwq://books/{info['book'].id}/fund-sources")
    assert "100201" in fs_res.contents[0].text

    # 2) 他人读 artifact 失败 + 缺失 meta 的产物 fail-closed 拒绝（HTTP 端到端拒绝 + 函数精确报错消息）
    from app.mcp import resources as mcp_resources

    # 拒绝的**原因**要到达客户端：资源读取抛的必须是 SDK 认的 ``ResourceError``，
    # 否则客户端只拿到一句「Error creating resource from template …」。
    from mcp.server.mcpserver.exceptions import ResourceError

    def _read_error(tok: str, uri: str) -> str:
        """读一个应当被拒的资源，返回客户端拿到的全部错误文案（展开异常组）。"""
        try:
            anyio.run(_read_res, tok, uri)
        except BaseException as exc:  # noqa: BLE001 - anyio 把客户端异常包在 ExceptionGroup 里
            texts, stack = [], [exc]
            while stack:
                cur = stack.pop()
                texts.append(str(cur))
                stack.extend(getattr(cur, "exceptions", ()) or ())
            return " | ".join(texts)
        raise AssertionError(f"{uri} 本应被拒绝")

    assert "无权" in _read_error(token_other, f"cwq://artifacts/{aid}")
    assert "属主元信息" in _read_error(token_owner, f"cwq://artifacts/{orphan_id}")

    with monkeypatch.context() as m:
        m.setattr(mcp_resources, "current_request_capability", lambda: {"principal": make_principal(user_id=other_user.id)})
        with pytest.raises(ResourceError, match="无权"):
            mcp_resources.read_artifact_resource(aid)
        m.setattr(mcp_resources, "current_request_capability", lambda: {"principal": make_principal(user_id=admin_user.id)})
        with pytest.raises(ResourceError, match="属主元信息"):
            mcp_resources.read_artifact_resource(orphan_id)

    # 3) Resource 读取产生审计日志
    db.expire_all()
    audit_rows = list(db.scalars(
        sa_select(AuditLog).where(AuditLog.entity == "mcp_token")
    ).all())
    tools_logged = {(r.after or {}).get("tool") for r in audit_rows}
    assert "resource:artifact_payload" in tools_logged
    assert "resource:book_periods" in tools_logged
    assert "resource:book_fund_sources" in tools_logged


def test_resolve_book_ref_ignores_archive_and_survives_unicode_digit(db, admin_user):
    """resolve_book_ref **不再按归档过滤**，且不被 Unicode 数字 '²' 弄崩。

    归档只是界面上的隐藏（领导要求）：数据侧一律不区分。
    """
    from app.mcp.params import resolve_book_ref

    b_active = Book(name="华贸广场", company_name="华贸甲", start_year=2026, start_month=1, subject_code_rule="4-2-2")
    b_arch = Book(name="华贸广场旧", company_name="华贸乙", start_year=2025, start_month=1, subject_code_rule="4-2-2")
    db.add_all([b_active, b_arch])
    db.flush()
    db.add(UserBook(user_id=admin_user.id, book_id=b_active.id, role="OWNER"))
    db.add(UserBook(user_id=admin_user.id, book_id=b_arch.id, role="OWNER"))
    b_arch.internal_group = True
    db.commit()

    p = make_principal(user_id=admin_user.id)
    # 模糊词“华贸”同时命中两本：**归档的那本不再被自动归到一边**，
    # 两本同等、无法判断，所以报「匹配到多本」而不是猜一本。
    from app.mcp.errors import McpBadRequest, McpNotFoundError
    with pytest.raises(McpBadRequest):
        resolve_book_ref(db, p, "华贸")
    # 归档的那本照样命中（归档不再是数据边界）
    assert resolve_book_ref(db, p, "华贸广场旧").id == b_arch.id
    # Unicode 上标数字 "²" 不会触发 ValueError
    with pytest.raises(McpNotFoundError):
        resolve_book_ref(db, p, "²")


def test_resolve_book_ref_rejects_out_of_range_id(db, admin_user):
    from app.mcp.errors import McpBadRequest
    from app.mcp.params import resolve_book_ref

    p = make_principal(user_id=admin_user.id)
    for ref in (2147483648, "2147483648"):
        with pytest.raises(McpBadRequest):
            resolve_book_ref(db, p, ref)


def test_mcp_book_auth_rejects_out_of_range_id(db, admin_user):
    from app.mcp.auth import require_book, require_book_access
    from app.mcp.errors import McpBadRequest

    p = make_principal(user_id=admin_user.id)
    with pytest.raises(McpBadRequest):
        require_book(db, p, 2147483648)
    with pytest.raises(McpBadRequest):
        require_book_access(db, p, 2147483648)


def test_write_tools_fail_closed_before_book_lookup(client, auth, db, admin_user, monkeypatch):
    """写工具必须在校验写开关与写能力之后才解析 book，防止只读令牌探测账套清单。"""
    from app.models import McpToken, SysUser
    from tests.test_mcp_auth import issue

    _setup_ledger_book(db, admin_user)
    ro_user = SysUser(
        username="mcp_ro_probe", password_hash="x", active=True,
        is_readonly_all_books=True,
    )
    db.add(ro_user)
    db.commit()
    issue(client, auth, ro_user.id, name="ro_probe_tok")
    issue(client, auth, admin_user.id, name="owner_probe_tok")
    tok_ro = db.scalar(select(McpToken).where(McpToken.user_id == ro_user.id).order_by(McpToken.id.desc()).limit(1))
    tok_owner = db.scalar(select(McpToken).where(McpToken.user_id == admin_user.id).order_by(McpToken.id.desc()).limit(1))
    p_ro = make_principal(user_id=ro_user.id, username="mcp_ro_probe", token_id=tok_ro.id)
    p_owner = make_principal(user_id=admin_user.id, token_id=tok_owner.id)

    # 全局只读账号传未知账套名调用写工具：应直接 403 forbidden，不返回 available_books
    err_notes = call_tool_expect_error(
        "update_book_notes", p_ro, book="不存在的探针账套", accounting_notes="x",
    )
    assert err_notes.code == "forbidden"
    assert not (error_of(err_notes.result).get("detail") or {}).get("available_books")

    monkeypatch.setattr(settings, "mcp_report_writes_enabled", True)
    err_rep = call_tool_expect_error(
        "modify_report", p_ro, book="不存在的探针账套",
        operations=[{"action": "update_row", "template_code": "BALANCE_SHEET", "row_no": 1, "label": "x"}],
        reason="probe",
    )
    assert err_rep.code == "forbidden"

    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", False)
    err_prop = call_tool_expect_error(
        "propose_voucher_changes", p_owner, book="不存在的探针账套",
        operations=[{"action": "delete_voucher", "voucher_id": 1, "expected_version": "v1"}],
        reason="probe",
    )
    assert err_prop.code == "forbidden"


def test_get_fund_line_fixes_sharedcard_crossyear_and_both_paging(db, admin_user, monkeypatch):
    """覆盖 get_fund_line 共享卡空余额、book_issues、成员筛选 both、跨年账户、direction 与 book_paging。"""
    info = _setup_ledger_book(db, admin_user)
    p = make_principal(user_id=admin_user.id)

    # 1) 往 2025 年加一期与 100201 科目 + 分录，测试用 2026 source_id / subject_code 跨年查 2025-12
    db.add(BookYear(book_id=info["book"].id, year=2025))
    db.flush()
    p_2025 = Period(book_id=info["book"].id, year=2025, month=12, ord=202512, locked=False)
    s_2025_root = Subject(
        book_id=info["book"].id, year=2025, code="1002", name="银行存款",
        category="ASSET", direction="DEBIT", level=1, is_leaf=False, active=True,
    )
    db.add_all([p_2025, s_2025_root])
    db.flush()
    s_2025_bank = Subject(
        book_id=info["book"].id, year=2025, code="100201", name="招行基本户",
        category="ASSET", direction="DEBIT", level=2, parent_id=s_2025_root.id, is_leaf=True, active=True,
    )
    s_2025_dep = Subject(
        book_id=info["book"].id, year=2025, code="224101", name="押金",
        category="LIABILITY", direction="CREDIT", level=2, is_leaf=True, active=True,
    )
    db.add_all([s_2025_bank, s_2025_dep])
    db.flush()
    v2025 = Voucher(
        book_id=info["book"].id, period_id=p_2025.id, voucher_no="记-001",
        voucher_date=date(2025, 12, 15), status="UNPOSTED", created_by=admin_user.id,
    )
    db.add(v2025)
    db.flush()
    db.add_all([
        Entry(voucher_id=v2025.id, book_id=info["book"].id, period_ord=202512, line_no=1,
              subject_id=s_2025_bank.id, direction="DEBIT", amount=Decimal("3000.00"), summary="2025收款"),
        Entry(voucher_id=v2025.id, book_id=info["book"].id, period_ord=202512, line_no=2,
              subject_id=s_2025_dep.id, direction="CREDIT", amount=Decimal("3000.00"), summary="2025收款"),
    ])
    db.flush()
    v2025.status = "POSTED"
    p_2025.locked = True
    db.commit()

    # 传 2026 的 source_id 查 2025-12 side="both" 不报跨年 400
    cross_src = call_tool(
        "get_fund_line", p,
        source=f"account:{info['book'].id}:{info['s_bank'].id}",
        period="2025-12", side="both",
    )
    assert cross_src["book_summary"]["entry_count"] == 1
    assert cross_src["book_rows"][0]["summary"] == "2025收款"

    # 传 book + subject_code + from_date/to_date 查 2025 年也不报 400
    cross_dates = call_tool(
        "get_fund_line", p,
        book=info["book"].id, subject_code="100201",
        from_date="2025-12-01", to_date="2025-12-31", side="book",
    )
    assert cross_dates["book_summary"]["entry_count"] == 1

    # 2) 普通账户 side="book" direction 过滤生效 + side="both" book_paging 在 bank 行数为 0 时也能标记 has_more
    dir_out = call_tool(
        "get_fund_line", p,
        book=info["book"].id, subject_code="100201",
        period="2026-01", side="book", direction="CREDIT",
    )
    assert dir_out["total"] == 1
    assert all(r["direction"] == "CREDIT" for r in dir_out["book_rows"])

    both_paged = call_tool(
        "get_fund_line", p,
        book=info["book"].id, subject_code="100201",
        period="2026-01", side="both", page_size=1,
    )
    assert both_paged["book_total"] == 2
    assert both_paged["book_paging"]["has_more"] is True

    # 3) 共享卡 side="both" 遇空字符串 closing 不再抛 InvalidOperation，book_issues 不注入 16 个无关银行字段
    from app.mcp.tools import sharedcard as sc_tool
    from app.sharedcard.access import grant_sharedcard_access
    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    db.commit()
    monkeypatch.setattr(
        sc_tool, "fund_line_of",
        lambda *a, **k: {
            "card": {"id": 9, "name": "共享卡A", "bank_name": "招行", "account_no": "9999"},
            "members": [{"book_id": info["book"].id, "book_name": info["book"].name, "subject_code": "100201"}],
            "bank_available": True,
            "scope": {"from_date": "2026-01-01", "to_date": "2026-01-31"},
            "totals": {"count": 1, "income": "100.00", "expense": "", "opening": "", "closing": ""},
            "chain": {"ok": True, "issues": []},
            "rows": [{
                "id": "tx-1", "tx_date": "2026-01-10", "tx_time": "",
                "direction": "IN", "amount": "100.00",
                "counterparty": "", "summary": "", "purpose": "",
                "ownership": "UNOWNED", "owner_name": "",
            }],
            "total": 1, "page": 1, "page_size": 50,
        },
    )
    monkeypatch.setattr(
        sc_tool.service, "ledger_line",
        lambda *a, **k: {
            "card": {"id": 9, "name": "共享卡A"},
            "members": [{"book_id": info["book"].id, "book_name": info["book"].name, "subject_code": "100201"}],
            "bank_available": True,
            "periods": [],
            "summary": {"chain_ok": False, "issue_count": 1, "opening": "0.00", "closing": "-500.00", "debit": "0.00", "credit": "500.00", "entry_count": 1},
            "issues": [{"kind": "ledger_anchor_missing", "book_id": info["book"].id, "month": "2026-01"}],
            "rows": [],
            "total": 0, "page": 1, "page_size": 50,
        },
    )
    sc_both = call_tool("get_fund_line", p, source="shared_card:9", period="2026-01", side="both")
    assert sc_both["comparison"]["bank_closing"] is None
    assert sc_both["comparison"]["closing_diff_book_minus_bank"] is None
    assert sc_both["comparison"]["book_closing_abs"] == "500.00"
    assert sc_both["comparison"]["book_side"] == "贷"
    assert sc_both["book_issues"] == [{"kind": "ledger_anchor_missing", "book_id": info["book"].id, "month": "2026-01"}]

    # 共享卡同时传 book 过滤单成员 + side="both"：不拿单本减整卡
    sc_member_both = call_tool("get_fund_line", p, card_id=9, book=info["book"].id, period="2026-01", side="both")
    assert sc_member_both["comparison"]["closing_diff_book_minus_bank"] is None
    assert any("单" in n for n in sc_member_both["notes"])


def test_batch_query_compact_wire_spill_and_validation(client, auth, db, admin_user, monkeypatch, tmp_path):
    """验证 batch_query 经真实 MCP 端到端走 arg_model 校验、紧凑渲染、溢出 artifact 与槽位隔离。"""
    import anyio
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from app.main import app
    from tests.test_mcp_auth import issue

    info = _setup_ledger_book(db, admin_user)
    token = issue(client, auth, admin_user.id)

    async def _call(arguments: dict):
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport,
            base_url="http://testserver",
            headers={"Authorization": f"Bearer {token}"},
        ) as http_client:
            async with streamable_http_client("http://testserver/api/mcp", http_client=http_client) as (r, w):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    return await session.call_tool("batch_query", arguments)

    # 1) 子调用参数校验失败走 bad_request，不打 internal_error
    res_bad = anyio.run(_call, {
        "calls": [
            {"id": "ok1", "tool": "list_books", "arguments": {}},
            {"id": "bad_arg", "tool": "read_artifact", "arguments": {"artifact_id": "x" * 32, "limit": 999}},
        ],
    })
    txt_bad = res_bad.content[0].text
    bad_json = json.loads(txt_bad)
    assert bad_json["tool"] == "batch_query"
    assert bad_json["results"][0]["id"] == "ok1" and bad_json["results"][0]["ok"] is True
    assert isinstance(bad_json["results"][0]["data"], dict)
    assert bad_json["results"][1]["id"] == "bad_arg" and bad_json["results"][1]["error"]["code"] == "bad_request"

    # 2) 当 batch_query 触发 artifact 落盘时，紧凑输出仍包含 artifact 与 truncated=true
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 120)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 1)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.com")
    res_spill = anyio.run(_call, {
        "calls": [
            {"id": "c1", "tool": "get_book_overview", "arguments": {"book": info["book"].id}},
            {"id": "c2", "tool": "ledger_balance", "arguments": {"book": info["book"].id, "period": "2026-01"}},
        ],
    })
    spill_json = json.loads(res_spill.content[0].text)
    assert spill_json["tool"] == "batch_query"
    assert spill_json["artifact"]["url"] and spill_json["truncated"] is True


def test_ledger_balance_cross_book_earliest_and_red_reversal(db, admin_user):
    """覆盖 ledger_balance 跨账套 from_period='earliest'、父科目 entries>0 与红字冲销不被误折为零发生段。"""
    info1 = _setup_ledger_book(db, admin_user, name="主账套")
    info2 = _setup_ledger_book(db, admin_user, name="附加账套", aliases="附加B")
    p = make_principal(user_id=admin_user.id)

    # 给主账套 2026-02 增加管理费用一正一负红字冲销（净额 0，但有 2 条分录）
    p2 = db.scalar(select(Period).where(Period.book_id == info1["book"].id, Period.ord == 202602))
    v_red = Voucher(
        book_id=info1["book"].id, period_id=p2.id, voucher_no="记-099",
        voucher_date=date(2026, 2, 10), status="UNPOSTED", created_by=admin_user.id,
    )
    db.add(v_red)
    db.flush()
    db.add_all([
        Entry(voucher_id=v_red.id, book_id=info1["book"].id, period_ord=202602, line_no=1,
              subject_id=info1["s_exp"].id, direction="DEBIT", amount=Decimal("100.00"), summary="暂估办公费"),
        Entry(voucher_id=v_red.id, book_id=info1["book"].id, period_ord=202602, line_no=2,
              subject_id=info1["s_exp"].id, direction="DEBIT", amount=Decimal("-100.00"), summary="红字冲销办公费"),
    ])
    db.flush()
    v_red.status = "POSTED"
    db.commit()

    # 1) 跨账套 + from_period="earliest" 不再把附加账套报 NO_PERIOD
    cross = call_tool(
        "ledger_balance", p,
        book=info1["book"].id, books=[info2["book"].id],
        from_period="earliest", period="2026-02",
    )
    assert cross["books"][0]["status"] == "OK"
    assert cross["books"][0]["from_period"] == "2026-01"

    # 2) group_by_period=True：父科目 5602 与红字冲销 2026-02 均不能标成 zero_activity=True
    per_bal = call_tool(
        "ledger_balance", p,
        book=info1["book"].id, from_period="2026-01", period="2026-02",
        code_prefixes=["5602"], subject_scope="all", group_by_period=True,
    )
    prows = per_bal["period_rows"]
    assert prows, "红字冲销后有实发生期时应直接保留完整 period_rows，不误折叠"
    parent_jan = next(r for r in prows if r["code"] == "5602" and r["period_code"] == "2026-01")
    assert parent_jan["entries"] > 0 and parent_jan["zero_activity"] is False
    leaf_feb = next(r for r in prows if r["code"] == "560201" and r["period_code"] == "2026-02")
    assert leaf_feb["entries"] == 2 and leaf_feb["zero_activity"] is False


def test_query_ledger_detail_prefix_rejects_unsupported_and_group_by_null_schema(db, admin_user):
    """query_ledger_detail 前缀模式拒绝无效参数；search_vouchers.group_by 接受 null。"""
    from jsonschema import Draft202012Validator

    info = _setup_ledger_book(db, admin_user)
    p = make_principal(user_id=admin_user.id)

    err = call_tool_expect_error(
        "query_ledger_detail", p,
        book=info["book"].id, code_prefix="5602", period="2026-01",
        from_period="2026-01", keyword="办公",
    )
    assert err.code == "bad_request"
    assert "from_period" in err.message and "keyword" in err.message

    tools = asyncio.run(mcp_server.list_tools())
    sv_tool = next(t for t in tools if t.name == "search_vouchers")
    gb_schema = sv_tool.input_schema["properties"]["group_by"]
    validator = Draft202012Validator(gb_schema)
    assert validator.is_valid(None)
    assert validator.is_valid("summary")


def test_manage_shared_card_links_unlink_guard_and_bank_ids_alias(client, auth, db, admin_user, monkeypatch):
    """manage_shared_card_links(action='unlink') 拒绝局部参数，且 bank_ids 别名自动归一为 tx_ids。"""
    from app.mcp.tools import sharedcard as sc_tool
    from app.models import McpToken
    from app.sharedcard.access import grant_sharedcard_access
    from tests.test_mcp_auth import issue

    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    db.commit()
    issue(client, auth, admin_user.id, name="sc_write_tok")
    tok = db.scalar(select(McpToken).where(McpToken.user_id == admin_user.id).order_by(McpToken.id.desc()).limit(1))
    p = make_principal(user_id=admin_user.id, token_id=tok.id)

    err = call_tool_expect_error(
        "manage_shared_card_links", p,
        card_id=1, action="unlink", group_id=10, tx_ids=["tx-1"],
    )
    assert err.code == "bad_request"

    # bank_ids 别名应透传成 tx_ids
    captured = {}
    def _fake_link(cid, body, wctx):
        captured["body"] = body
        return {"id": 99, "ok": True, "group": {"bank": body["bank"], "entries": body["entries"], "direction": "OFFSET", "amount_cents": 0, "entry_amount_cents": 0, "diff_cents": 0}}
    monkeypatch.setattr(sc_tool.service, "link", _fake_link)
    res = call_tool(
        "manage_shared_card_links", p,
        card_id=1, action="link", bank_ids=["tx-1", "tx-2"], entry_ids=[10],
    )
    assert res["group_id"] == 99
    assert captured["body"]["bank"] == ["tx-1", "tx-2"]


def test_render_report_quality_gate_returns_uncovered_subjects(db, book, admin_user, make_voucher):
    """render_report 默认严格拦截触发 constraint_violation 时，detail 与顶层应回带 uncovered_subjects。"""
    from app.models import Subject as SubjModel

    p = make_principal(user_id=admin_user.id)
    # 找一个内置利润表未画到的顶层损益科目（如 5002）并记账
    parent_cash = db.scalar(select(SubjModel).where(SubjModel.book_id == book.id, SubjModel.code == "1001"))
    extra_rev = SubjModel(
        book_id=book.id, year=2026, code="5002", name="台购收入",
        category="PROFIT", direction="CREDIT", level=1,
        parent_id=None, is_leaf=True, carry_forward=True, sort_no=0, active=True,
    )
    db.add(extra_rev)
    db.commit()

    make_voucher(
        "2026-03-10",
        dr=[(parent_cash.code if parent_cash else "1001", "1234.00", "收台购")],
        cr=[("5002", "1234.00", "台购收入")],
        posted=True,
    )

    err = call_tool_expect_error(
        "render_report", p, book=book.id, template_code="INCOME_SHEET", period="2026-03",
    )
    assert err.code == "constraint_violation"
    err_detail = error_of(err.result).get("detail") or {}
    uncovered = err_detail.get("uncovered_subjects") or []
    assert any(u.get("code") == "5002" for u in uncovered)
    top_uncovered = (err.result.structured_content or {}).get("uncovered_subjects") or []
    assert any(u.get("code") == "5002" for u in top_uncovered)
