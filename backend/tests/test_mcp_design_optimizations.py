"""MCP 设计优化回归测试：验证本次修复与改进的各项契约。"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.mcp import artifacts
from app.mcp.schemas import (
    DesignCell,
    DesignCol,
    DesignRow,
    DesignTemplate,
    RenderReportResult,
    ReportCell,
    ReportColumn,
    ReportDesignResult,
    ReportPeriod,
    ReportRow,
    ReportTemplateRef,
    SharedCardBrief,
    SharedCardLedgerRow,
    SharedCardMember,
    UnifiedFundLineResult,
)
from app.mcp.tools import ledger_detail as detail, sharedcard
from app.models import AuditLog, McpToken, UserBook
from tests.mcp_helpers import call_tool, make_ctx, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def test_get_account_ledger_line_on_shared_card_preserves_summary(
        db, book, subjects, make_voucher, principal, monkeypatch):
    """科目登记在共享卡上时，账面 summary 不得被卡的 bank summary 覆盖。"""
    account = subjects["1002"]
    make_voucher("2026-03-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)

    monkeypatch.setattr(
        detail, "_shared_card_of_subject",
        lambda tc, bid, sid: {
            "id": 99,
            "name": "公用卡",
            "summary": {"statement_id": 12, "row_count": 5},
        },
    )

    out = call_tool("query_ledger_detail", principal, book_id=book.id,
                    subject_id=account.id, period_code="2026-03")
    assert out["bank_available"] is True
    assert out["summary"]["opening"] == "0.00"
    assert out["summary"]["debit"] == "1000.00"
    assert out["summary"]["credit"] == "0.00"
    assert out["summary"]["closing"] == "1000.00"
    assert out["summary"]["entry_count"] == 1
    assert any("共享卡" in n for n in out["notes"])


def test_paging_capped_by_consistent_across_tools(
        db, book, subjects, make_voucher, principal):
    """超过服务端上限时，各分页工具统一标出 capped_by=max_page_size。"""
    make_voucher("2026-03-08", dr=[("560207", "100.00", "房租")],
                 cr=[("1002", "100.00", "付款")], posted=True)
    big_page = settings.mcp_max_page_size + 50

    sub = call_tool("find_subjects", principal, book_id=book.id, year=2026,
                    page_size=big_page)
    assert sub["paging"]["capped_by"] == "max_page_size"
    assert sub["paging"]["page_size_effective"] == settings.mcp_max_page_size

    bal = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-03", page_size=big_page)
    assert bal["paging"]["capped_by"] == "max_page_size"

    mon = call_tool("query_ledger_detail", principal, book_id=book.id,
                    period_code="2026-03", code_prefix="5602", page_size=big_page)
    assert mon["paging"]["capped_by"] == "max_page_size"

    acc = call_tool("query_ledger_detail", principal, book_id=book.id,
                    subject_id=subjects["1002"].id, period_code="2026-03",
                    page_size=big_page)
    assert acc["paging"]["capped_by"] == "max_page_size"


def test_artifacts_preserve_structural_metadata_on_spill(tmp_path, monkeypatch):
    """大结果截断预览时，表头列定义与共享卡成员等元数据不被裁掉。"""
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 256)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 0)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")

    report = RenderReportResult(
        caliber="report",
        template=ReportTemplateRef(id=1, code="INCOME_SHEET", name="利润表",
                                   type="INCOME_SHEET", builtin=True),
        period=ReportPeriod(id=1, code="2026-03", year=2026, month=3, locked=False),
        columns=[
            ReportColumn(col_no=2, label="本期金额", kind="PERIOD_AMOUNT"),
            ReportColumn(col_no=3, label="本年累计", kind="YTD_AMOUNT"),
        ],
        rows=[
            ReportRow(row_no=i, label=f"项目{i}",
                      indent=0, bold=False, hidden=False,
                      cells=[ReportCell(col_no=2, value="100.00")])
            for i in range(1, 20)
        ],
        carry_forward_excluded=True,
    )
    spilled_report = artifacts.maybe_spill(report, ctx=make_ctx())
    assert spilled_report.artifact is not None
    assert spilled_report.rows == []
    assert len(spilled_report.columns) == 2

    design = ReportDesignResult(
        caliber="report_design",
        template=DesignTemplate(id=1, code="INCOME_SHEET", name="利润表",
                                type="INCOME_SHEET", is_builtin=True),
        rows=[DesignRow(row_no=i, label=f"行{i}") for i in range(1, 15)],
        cols=[DesignCol(col_no=2, letter="B", label="本期", kind="PERIOD_AMOUNT")],
        cells=[DesignCell(row_no=i, col_no=2, formula="=1") for i in range(1, 15)],
        structure_digest="abc",
        writable=True,
    )
    spilled_design = artifacts.maybe_spill(design, ctx=make_ctx())
    assert spilled_design.artifact is not None
    assert len(spilled_design.cols) == 1

    sc = UnifiedFundLineResult(
        caliber="shared_card_ledger_line",
        side="book",
        source_id="shared_card:1",
        kind="SHARED_CARD",
        card=SharedCardBrief(id=1, name="共享卡"),
        members=[SharedCardMember(book_id=1, book_name="甲", subject_code="1002")],
        book_rows=[SharedCardLedgerRow(id=i, summary=f"摘要{i}") for i in range(1, 15)],
        total=14,
    )
    spilled_sc = artifacts.maybe_spill(sc, ctx=make_ctx())
    assert spilled_sc.artifact is not None
    assert len(spilled_sc.members) == 1


def test_get_report_design_writable_true_when_book_archived(
        db, book, admin_user, client, auth):
    """**归档不再挡写。**

    归档只是界面上的隐藏 —— 数据侧与普通账套一模一样（领导要求）。
    不允许「归档了就不能改报表」：那又是一道数据边界。
    """
    from tests.test_mcp_auth import issue
    from tests.test_mcp_self_service import call_tool as http_call_tool

    token = issue(client, auth, admin_user.id, name="归档报表读")
    status, before = http_call_tool(client, token, "get_report_design", {
        "book_id": book.id, "template_code": "BALANCE_SHEET"})
    assert status == 200

    book.internal_group = True
    db.commit()

    status, after = http_call_tool(client, token, "get_report_design", {
        "book_id": book.id, "template_code": "BALANCE_SHEET"})
    assert status == 200
    # **归档不改变可写性**：它只是界面上的隐藏。
    assert after["writable"] == before["writable"]


def test_link_shared_card_vouchers_returns_group_and_persists_audit(
        db, book, admin_user, client, auth, monkeypatch):
    """建关联回执包含 group 详情，且共享卡写操作与审计一并持久化。"""
    from app.sharedcard.access import grant_sharedcard_access

    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    row = McpToken(user_id=admin_user.id, name="共享卡写回归",
                   token_hash=uuid.uuid4().hex + uuid.uuid4().hex)
    db.add(row)
    db.commit()
    db.refresh(row)

    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)

    def fake_link(card_id, payload, wctx):
        wctx.audit_write("sharedcard_group_confirmed")
        return {
            "id": -12345,
            "ok": True,
            "group": {
                "id": -12345,
                "direction": "OUT",
                "amount_cents": 12345,
                "entry_amount_cents": 10000,
                "diff_cents": 2345,
                "note": "次月补差",
                "bank": ["tx-1"],
                "entries": [101, 102],
            },
        }

    def fake_revoke(card_id, group_id, wctx):
        wctx.audit_write("sharedcard_group_revoked")
        return {
            "ok": True,
            "group": {
                "direction": "OUT",
                "amount_cents": 12345,
                "entry_amount_cents": 10000,
                "diff_cents": 2345,
                "note": "次月补差",
                "bank": ["tx-1"],
                "entries": [101, 102],
            },
        }

    monkeypatch.setattr(sharedcard.service, "link", fake_link)
    monkeypatch.setattr(sharedcard.service, "revoke", fake_revoke)

    p = make_principal(user_id=admin_user.id, username=admin_user.username,
                       token_id=row.id, token_name=row.name)
    ctx = make_ctx(p)
    created = sharedcard.manage_shared_card_links(
        ctx=ctx, card_id=7, action="link", tx_ids=["tx-1"], entry_ids=[101, 102], note="次月补差")
    assert created.ok is True
    assert created.group_id == -12345
    assert created.direction == "OUT"
    assert created.amount == "123.45"
    assert created.voucher_amount == "100.00"
    assert created.difference == "23.45"
    assert created.note == "次月补差"
    assert created.bank_ids == ["tx-1"]
    assert created.entry_ids == [101, 102]

    revoked = sharedcard.manage_shared_card_links(
        ctx=ctx, card_id=7, action="unlink", group_id=-12345)
    assert revoked.ok is True

    with SessionLocal() as s:
        actions = set(s.scalars(select(AuditLog.action).where(
            AuditLog.entity == "sharedcard",
            AuditLog.user_id == admin_user.id,
        )).all())
    assert "sharedcard.sharedcard_group_confirmed" in actions
    assert "sharedcard.sharedcard_group_revoked" in actions


def test_search_vouchers_direction_and_group_by_single_query(
        db, book, make_voucher, principal):
    """direction + group_by 只查一次库仍给出准确分页、分组与匹配分录数。"""
    make_voucher("2026-03-08", dr=[("560207", "300.00", "房租A")],
                 cr=[("1002", "300.00", "付款")], posted=True)
    make_voucher("2026-03-09", dr=[("560207", "200.00", "房租B")],
                 cr=[("1002", "200.00", "付款")], posted=True)

    out = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                    direction="DEBIT", group_by="subject",
                    include_entries=True, page=1, page_size=1)
    assert out["total"] == 2
    assert len(out["items"]) == 1
    assert out["matched_entries"] == 2
    assert all(e["direction"] == "DEBIT" for e in out["items"][0]["entries"])
    assert Decimal(out["group_totals"]["debit"]) == Decimal("500.00")


def test_audit_records_extended_args(db, book, make_voucher, client, auth, admin_user):
    """扩展后的 AUDITABLE_ARGS 会把 source_id / code_prefix 等关键查询维度落入审计。"""
    from tests.test_mcp_auth import issue
    from tests.test_mcp_self_service import call_tool as http_call_tool

    token = issue(client, auth, admin_user.id, name="审计参数测试")
    status, _ = http_call_tool(client, token, "query_ledger_detail", {
        "book_id": book.id, "period_code": "2026-03",
        "code_prefix": "5602", "exclude_carry_forward": False,
    })
    assert status == 200

    with SessionLocal() as s:
        row = s.scalar(select(AuditLog).where(
            AuditLog.action == "mcp.read",
            AuditLog.user_id == admin_user.id,
        ).order_by(AuditLog.id.desc()).limit(1))
    assert row is not None
    assert row.after["args"]["code_prefix"] == "5602"
    assert row.after["args"]["exclude_carry_forward"] is False
