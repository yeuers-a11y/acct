"""MCP 深度优化回归测试集。

覆盖本轮全链路优化的核心修复与新增能力：
1. 协议层：未知参数拦截与中文提示、Schema 清理 title、校验错误中文化、token 写入节流、期间/日期边界校验；
2. 凭证与明细：金额上下界联动、period_code / voucher_ids / summary_preview、跨年逐期余额连续性、
   TSV 分页计数、monthly_detail voucher_id 与筛选并集、account_ledger_line 支持 subject_code 与倒序、
   fund_line 默认精简 sources 与多维筛选；
3. 导航工具：list_periods(year)、find_subjects(code_prefix)、accounting_context 现金科目状态与角色；
4. 分析与报表：负基数同比防反转与绝对差额、totals/has_vouchers、资产负债表 carry_forward_excluded 口径、
   include_zero、get_report_design(include_empty=False) 摘要一致性与 modify_report 返回 structure_digests；
5. 数据库迁移 0066：4 条高频只读路径复合索引到位。
"""
import asyncio
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.accounting.periods import ensure_periods
from app.accounting.years import copy_chart
from app.mcp import auth as mcp_auth
from app.mcp import caliber
from app.mcp.errors import McpBadRequest
from app.mcp.server import mcp_server
from app.models.bankstatement import BankStatement, BankStatementRow
from app.models.mcp import McpToken
from tests.mcp_helpers import call_tool, call_tool_expect_error, error_of, make_ctx, make_principal, period_rows_of, rows_of


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


# ------------------------------------------------------------------ 1. 协议与基础层


def test_list_tools_strips_redundant_pydantic_titles():
    tools = asyncio.run(mcp_server.list_tools())
    assert len(tools) == 20

    def _has_title(obj) -> bool:
        if isinstance(obj, dict):
            if "title" in obj:
                return True
            return any(_has_title(v) for v in obj.values())
        if isinstance(obj, list):
            return any(_has_title(item) for item in obj)
        return False

    for tool in tools:
        assert not _has_title(tool.input_schema), f"{tool.name} schema still contains title"


def test_unknown_argument_rejected_with_chinese_hint(book, principal):
    ctx = make_ctx(principal)
    # 拼写错误的参数给出近似参数建议
    res1 = asyncio.run(mcp_server.call_tool(
        "search_vouchers",
        {"book": book.id, "peroid": "2026-01"},
        context=ctx,
    ))
    assert res1.is_error is True
    text1 = res1.content[0].text
    assert "peroid" in text1 and "period" in text1

    # 未知参数在统一工具上也被中文报错拒绝
    res2 = asyncio.run(mcp_server.call_tool(
        "get_fund_line",
        {"card_id": 1, "unknown_flag": True},
        context=ctx,
    ))
    assert res2.is_error is True
    text2 = res2.content[0].text
    assert "unknown_flag" in text2


def test_validation_error_translated_to_chinese(book, principal):
    ctx = make_ctx(principal)
    result = asyncio.run(mcp_server.call_tool(
        "search_vouchers",
        {"book": book.id, "year": "not-an-int"},
        context=ctx,
    ))
    # 类型错误也走结构化错误信封（D-07）：只读 structuredContent 的客户端
    # 也能拿到 error.code，不再退化成一段纯文本 ToolError。
    assert result.is_error
    error = error_of(result)
    assert error["code"] == "bad_request"
    assert "year" in error["message"] and "整数" in error["message"]


def test_token_last_used_at_throttled(db, admin_user):
    tok, raw_secret = mcp_auth.issue_token(
        db, user=admin_user, name="throttle-test", created_by=admin_user.username
    )
    db.commit()

    # 首次鉴权：写入 last_used_at
    assert tok.last_used_at is None
    p1 = mcp_auth.verify_token(db, raw_secret)
    assert p1.user_id == admin_user.id
    db.commit()
    db.refresh(tok)
    first_ts = tok.last_used_at
    assert first_ts is not None

    # 60 秒内再次鉴权：跳过 UPDATE，session 保持干净且时间戳不变
    p2 = mcp_auth.verify_token(db, raw_secret)
    assert p2.user_id == admin_user.id
    assert not db.dirty
    assert tok.last_used_at == first_ts


def test_caliber_period_normalization_and_strict_date(db, book):
    p = caliber.find_period_by_code(db, book.id, "2026-3")
    assert p.year == 2026 and p.month == 3

    with pytest.raises(caliber.McpPeriodError):
        caliber.parse_date("2026-03-01garbage")


# ------------------------------------------------------------------ 2. 凭证、明细与资金线


def test_search_vouchers_amount_range_period_code_ids_and_preview(book, make_voucher, principal):
    v_small = make_voucher(
        "2026-03-05",
        dr=[("560207", "500.00", "小额办公费")],
        cr=[("1002", "500.00", "银行付款")],
        posted=True,
    )
    v_big = make_voucher(
        "2026-04-10",
        dr=[("560207", "2500.00", "大额租金")],
        cr=[("1002", "2500.00", "银行付款")],
        posted=True,
    )

    # 上下界联合筛选：命中 500，排除 2500（修复历史上的单边满足永真 bug）
    in_range = call_tool(
        "search_vouchers", principal,
        book_id=book.id, year=2026,
        min_amount="100.00", max_amount="1000.00",
    )
    assert [item["voucher_id"] for item in in_range["items"]] == [v_small.id]
    assert in_range["items"][0]["entry_count"] == 2
    assert "小额办公费" in in_range["items"][0]["summary_preview"]

    # 上下界颠倒报错
    err = call_tool_expect_error(
        "search_vouchers", principal,
        book_id=book.id, year=2026,
        min_amount="1000.00", max_amount="100.00",
    )
    assert err.code == "bad_request"

    # period_code 精准筛选单月
    mar = call_tool("search_vouchers", principal, book_id=book.id, period_code="2026-03")
    assert [item["voucher_id"] for item in mar["items"]] == [v_small.id]

    # voucher_ids 批量定向拉取
    by_ids = call_tool(
        "search_vouchers", principal,
        book_id=book.id, voucher_ids=[v_big.id],
    )
    assert [item["voucher_id"] for item in by_ids["items"]] == [v_big.id]


def test_ledger_balance_cross_year_group_by_period_and_tsv_paging(db, book, make_voucher, principal):
    # 2026-12 存入 1000，跨年到 2027-01 再存入 500
    make_voucher(
        "2026-12-15",
        dr=[("1002", "1000.00", "年底收款")],
        cr=[("5001", "1000.00", "主营收入")],
        posted=True,
    )
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    make_voucher(
        "2027-01-10",
        dr=[("1002", "500.00", "新年收款")],
        cr=[("5001", "500.00", "新年收入")],
        posted=True,
    )

    res = call_tool(
        "ledger_balance", principal,
        book_id=book.id,
        from_period_code="2026-12",
        period_code="2027-01",
        code_prefix="1002",
        group_by_period=True,
    )
    assert res["from_period"] == "2026-12"
    assert res["period"] == "2027-01"
    p_rows = {row["period_code"]: row for row in period_rows_of(res) if row["code"] == "1002"}
    assert p_rows["2026-12"]["closing"] == "1000.00"
    assert p_rows["2027-01"]["debit"] == "500.00"
    assert p_rows["2027-01"]["closing"] == "500.00"
    # 跨年逐期展开各自命中当年度科目 id，不串年归零
    assert p_rows["2027-01"]["subject_id"] != p_rows["2026-12"]["subject_id"]

    # paging.returned 必须反映本页实际行数（非 0）
    paged = call_tool(
        "ledger_balance", principal,
        book=book.id,
        period="2026-12",
        code_prefix="1002",
    )
    assert len(rows_of(paged)) == paged["paging"]["returned"]
    assert paged["paging"]["returned"] == paged["total"] and paged["total"] >= 1


def test_monthly_detail_voucher_id_and_account_ledger_line_by_code(book, make_voucher, principal):
    v1 = make_voucher(
        "2026-05-02",
        dr=[("1002", "300.00", "首笔收款")],
        cr=[("5001", "300.00", "收入1")],
        posted=True,
    )
    v2 = make_voucher(
        "2026-05-20",
        dr=[("1002", "700.00", "次笔收款")],
        cr=[("5001", "700.00", "收入2")],
        posted=True,
    )

    md = call_tool(
        "query_ledger_detail", principal,
        book_id=book.id, period_code="2026-05", code_prefix="1002",
    )
    assert md["total"] == 2
    assert {r["voucher_id"] for r in rows_of(md)} == {v1.id, v2.id}

    # 用 subject_code + order="desc" 直接查询普通账户账面线
    line = call_tool(
        "query_ledger_detail", principal,
        book_id=book.id, subject_code="1002",
        period_code="2026-05", order="desc",
    )
    assert line["total"] == 2
    assert rows_of(line)[0]["voucher_id"] == v2.id
    assert rows_of(line)[1]["voucher_id"] == v1.id
    assert all(row.get("id") is None for row in rows_of(line))


def test_get_fund_line_compact_sources_and_filters(db, book, subjects, principal):
    acct = subjects["1002"]
    stmt = BankStatement(
        book_id=book.id,
        account_subject_id=acct.id,
        account_subject_code=acct.code,
        filename="may.xlsx",
        file_path="may.xlsx",
        container_format="XLSX",
        bank_name="招商银行",
        account_no="62258888",
        account_name="基本户",
        period_start=date(2026, 5, 1),
        period_end=date(2026, 5, 31),
        row_count=2,
        parse_status="OK",
        parse_message="",
        diagnosis={},
        uploaded_by="admin",
    )
    db.add(stmt)
    db.flush()
    db.add_all([
        BankStatementRow(
            statement_id=stmt.id, book_id=book.id, seq=1,
            tx_date=date(2026, 5, 3), tx_time="09:00:00",
            direction="IN", amount=Decimal("1200.00"), balance=Decimal("1200.00"),
            summary="客户货款", purpose="", counterparty_name="星辰科技",
            counterparty_account="", extra={}, status="OPEN", problems=[],
        ),
        BankStatementRow(
            statement_id=stmt.id, book_id=book.id, seq=2,
            tx_date=date(2026, 5, 4), tx_time="15:00:00",
            direction="OUT", amount=Decimal("200.00"), balance=Decimal("1000.00"),
            summary="快递费", purpose="", counterparty_name="顺丰速运",
            counterparty_account="", extra={}, status="OPEN", problems=[],
        ),
    ])
    db.commit()

    sid = f"account:{book.id}:{acct.id}"
    # 默认 include_sources=False 省略 sources[]
    compact = call_tool("get_fund_line", principal, source_id=sid)
    assert compact["total"] == 2
    assert all(row["sources"] == [] for row in rows_of(compact))

    # 多维过滤：direction + keyword + min_amount + include_sources=True
    filtered = call_tool(
        "get_fund_line", principal, source_id=sid,
        direction="IN", keyword="星辰", min_amount="1000.00", include_sources=True,
    )
    assert filtered["total"] == 1
    assert rows_of(filtered)[0]["counterparty_name"] == "星辰科技"
    assert len(rows_of(filtered)[0]["sources"]) == 1
    # summary 保持全量口径
    assert filtered["summary"]["transaction_count"] == 2


# ------------------------------------------------------------------ 3. 导航工具


def test_navigation_enhancements(book, principal):
    periods = call_tool("get_book_overview", principal, book=book.id, include=["periods"], year=2026)
    assert periods["periods"] and all(p["year"] == 2026 for p in periods["periods"])

    subjs = call_tool("find_subjects", principal, book_id=book.id, year=2026, code_prefix="1002")
    assert subjs["items"] and all(s["code"].startswith("1002") for s in subjs["items"])

    ctx_res = call_tool("get_book_overview", principal, book_id=book.id)
    assert ctx_res["book"]["role"] == "OWNER"
    # **归档不再是数据侧的事** —— 输出里连字段都没有。
    assert "archived" not in ctx_res["book"]
    assert ctx_res["cash_subjects"]
    assert all("is_leaf" in s and "active" in s for s in ctx_res["cash_subjects"])


# ------------------------------------------------------------------ 4. 分析与报表


def test_income_expense_trend_totals_and_negative_base_yoy(db, book, make_voucher, principal):
    # 2026 收入为红字 -100（负基数），费用 50
    make_voucher(
        "2026-03-10",
        dr=[("5001", "100.00", "退货冲减收入"), ("560207", "50.00", "管理费用")],
        cr=[("1002", "150.00", "付款")],
        posted=True,
    )
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    # 2027 收入 200，费用 80
    make_voucher(
        "2027-03-10",
        dr=[("1002", "120.00", "净收款"), ("560207", "80.00", "管理费用")],
        cr=[("5001", "200.00", "主营收入")],
        posted=True,
    )

    res = call_tool("income_expense_trend", principal, book_id=book.id, year=2027)
    assert res["book_id"] == book.id
    assert res["book_name"] == book.name
    assert res["totals"]["income"] == "200.00"
    assert res["totals"]["expense"] == "80.00"
    assert res["totals"]["net"] == "120.00"
    mar = next(pt for pt in res["series"] if pt["period"] == "2027-03")
    jan = next(pt for pt in res["series"] if pt["period"] == "2027-01")
    assert mar["has_vouchers"] is True
    assert jan["has_vouchers"] is False
    # 负基数同比百分比必须为 None（避免符号反转），同时给出绝对差额
    assert res["yoy"]["income_change_pct"] is None
    assert res["yoy"]["income_delta"] == "300.00"
    assert res["yoy"]["expense_change_pct"] == "60.00"
    assert res["yoy"]["expense_delta"] == "30.00"


def test_render_report_balance_sheet_caliber_and_include_zero(book, make_voucher, principal):
    make_voucher(
        "2026-03-10",
        dr=[("1002", "1000.00", "收款")],
        cr=[("5001", "1000.00", "收入")],
        posted=True,
    )

    bs_full = call_tool(
        "render_report", principal,
        book_id=book.id, template_code="BALANCE_SHEET", period_code="2026-03",
    )
    assert bs_full["book_id"] == book.id
    assert bs_full["caliber"] == "ledger"
    assert bs_full["carry_forward_excluded"] is False

    bs_compact = call_tool(
        "render_report", principal,
        book_id=book.id, template_code="BALANCE_SHEET", period_code="2026-03",
        include_zero=False,
    )
    assert len(rows_of(bs_compact)) < len(rows_of(bs_full))


def test_report_design_compact_and_modify_returns_digests(db, book, admin_user, monkeypatch):
    from app.core.config import settings
    from app.mcp.tools import reports as mcp_reports

    monkeypatch.setattr(settings, "mcp_report_writes_enabled", True)
    tok, _raw = mcp_auth.issue_token(
        db, user=admin_user, name="report-design-test", created_by=admin_user.username
    )
    db.commit()
    p = make_principal(user_id=admin_user.id, username=admin_user.username, token_id=tok.id)
    ctx = make_ctx(p)

    compact = mcp_reports.get_report_design(
        ctx=ctx, book=book.id, template_code="INCOME_SHEET"
    ).model_dump()
    full = mcp_reports.get_report_design(
        ctx=ctx, book=book.id, template_code="INCOME_SHEET", include_empty=True
    ).model_dump()
    assert compact["structure_digest"] == full["structure_digest"]
    assert len(compact["cells"]) <= len(full["cells"])
    assert all((c.get("formula") or "").strip() for c in compact["cells"])

    # 修改一条行标题，检查返回体直接带上更新后的 structure_digests
    target_row = next(r for r in rows_of(compact) if r.get("label"))
    mod = mcp_reports.modify_report(
        ctx=ctx,
        book=book.id,
        expected_digests={"INCOME_SHEET": compact["structure_digest"]},
        operations=[{
            "action": "update_row",
            "template_code": "INCOME_SHEET",
            "row_no": target_row["row_no"],
            "label": target_row["label"] + "（调优）",
        }],
        reason="回归测试更新标题",
    ).model_dump()
    assert "INCOME_SHEET" in mod["structure_digests"]
    assert mod["structure_digests"]["INCOME_SHEET"] != compact["structure_digest"]


# ------------------------------------------------------------------ 5. 迁移 0066 索引


def test_migration_0066_composite_indexes_present(db):
    expected = {
        "ix_voucher_book_period_status",
        "ix_subject_book_code",
        "ix_bank_statement_book_subject_code",
        "ix_bank_statement_row_stmt_date_seq",
    }
    found = set(db.execute(text(
        "SELECT indexname FROM pg_indexes WHERE indexname = ANY(:names)"
    ), {"names": list(expected)}).scalars())
    assert expected <= found
