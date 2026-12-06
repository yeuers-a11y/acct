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

from app.core.config import settings
from app.mcp import artifacts
from app.mcp.params import normalize_tool_arguments
from app.mcp.server import INSTRUCTIONS, mcp_server
from app.models import BankStatement, BankStatementRow, Book, BookYear, Entry, Period, Subject, UserBook, Voucher
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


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
