"""2026-12-05 MCP 优化清单回归测试集（OPT-01 ~ OPT-13）。"""
import asyncio
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import event, select

from app.accounting.periods import ensure_periods
from app.accounting.years import copy_chart
from app.core.config import settings
from app.mcp import artifacts as mcp_artifacts
from app.mcp import audit as mcp_audit
from app.mcp.asgi import _CURRENT_REQUEST_CAP
from app.mcp.compress import columnar
from app.mcp.schemas import LedgerBalanceResult
from app.mcp.server import mcp_server
from app.mcp.tools import analysis as mcp_analysis
from app.mcp.tools import ledger_detail, vouchers
from app.models import AuditLog, Subject, SysUser
from app.models.sharedcard import SharedCardCard, SharedCardMember
from app.sharedcard.ctx import Ctx
from tests.mcp_helpers import (
    call_tool,
    call_tool_expect_error,
    make_ctx,
    make_principal,
    period_rows_of,
)


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def test_opt01_list_periods_single_carry_forward_query(db, book, make_voucher, principal):
    """OPT-01: list_periods 只发一次结转统计 SQL，has_carry_forward 与 carry_forward_vouchers 同源。"""
    make_voucher(
        "2026-03-31",
        dr=[("5001", "100.00", "结转本月损益")],
        cr=[("3103", "100.00", "结转本月损益")],
        posted=True,
        remark="期间损益结转",
    )
    cf_sqls: list[str] = []

    def _on_sql(_conn, _cursor, statement, params, _ctx, _executemany):
        combined = statement + " " + str(params)
        if "结转" in combined or "CARRY_FORWARD" in combined:
            cf_sqls.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", _on_sql)
    try:
        res = call_tool("get_book_overview", principal, book=book.id, include=["periods"], year=2026)
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)

    assert len(cf_sqls) == 1, f"期望只查 1 次结转 SQL，实际 {len(cf_sqls)} 次"
    mar = next(p for p in res["periods"] if p["code"] == "2026-03")
    jan = next(p for p in res["periods"] if p["code"] == "2026-01")
    assert mar["has_carry_forward"] is True
    assert mar["carry_forward_vouchers"] == 1
    assert jan["has_carry_forward"] is False
    assert jan["carry_forward_vouchers"] == 0


def test_opt02_money_param_rejects_non_finite(book, principal):
    """OPT-02: _money_param 显式拒绝 Infinity / -Infinity / NaN，不再静默落库返回 0 命中。"""
    for bad in ("Infinity", "-Infinity", "NaN", "nan"):
        err = call_tool_expect_error(
            "search_vouchers",
            principal,
            book_id=book.id,
            year=2026,
            min_amount=bad,
        )
        assert err.code == "bad_request"
        assert "有限金额" in err.message


def test_opt03_account_ledger_line_default_clean_rows(book, make_voucher, principal):
    """OPT-03（默认即最优解）：query_ledger_detail 默认直接返回干净行数组，传输层自动紧凑编码，零心智负担。"""
    make_voucher(
        "2026-03-10",
        dr=[("1002", "200.00", "收款1")],
        cr=[("5001", "200.00", "收入1")],
        posted=True,
    )
    res = call_tool(
        "query_ledger_detail",
        principal,
        book=book.id,
        subject_code="1002",
        period="2026-03",
    )
    assert res["total"] == 1
    assert len(res["rows"]) == 1
    assert not res.get("rows_compressed")
    assert res["rows"][0]["amount"] == "200.00"


def test_opt04_profit_mismatch_uses_parent_topology(db, book, make_voucher):
    """OPT-04: _profit_mismatch 复用 eval_ctx 时按 parent_id 拓扑判末级，不轻信陈旧 is_leaf。"""
    from types import SimpleNamespace
    from app.ledger.engine import LedgerEngine
    from app.models import Period

    make_voucher(
        "2026-03-10",
        dr=[("1002", "500.00", "收款")],
        cr=[("5001", "500.00", "收入")],
        posted=True,
    )
    period = db.scalar(select(Period).where(Period.book_id == book.id, Period.year == 2026, Period.month == 3))
    subs = list(db.scalars(select(Subject).where(Subject.book_id == book.id, Subject.year == 2026)).all())
    # 找一个有子科目的损益父科目（如 5602），人为在内存中构造 stale is_leaf=True 测试拓扑判据
    parent_pl = next((s for s in subs if s.category == "PROFIT" and not s.is_leaf), None)
    assert parent_pl is not None
    fake_parent = SimpleNamespace(
        id=parent_pl.id,
        parent_id=parent_pl.parent_id,
        code=parent_pl.code,
        name=parent_pl.name,
        category=parent_pl.category,
        direction=parent_pl.direction,
        is_leaf=True,  # 模拟脏元数据
    )
    subj_map = {s.code: (fake_parent if s.id == parent_pl.id else s) for s in subs}
    eval_ctx = SimpleNamespace(
        subjects=subj_map,
        eng_pf=LedgerEngine.for_report(db, book.id, True),
    )
    report_result = {
        "rows": [{
            "label": "净利润",
            "cells": [{"kind": "YTD_AMOUNT", "value": "500.00"}],
        }]
    }
    diff = mcp_analysis._profit_mismatch(
        db, book.id, period, report_result, eval_ctx=eval_ctx
    )
    assert diff == Decimal("0.00")


def test_opt05_list_tools_dynamic_filtering(monkeypatch, principal):
    """OPT-05: 全局只读账号自动隐藏写工具；开启 mcp_hide_disabled_tools 按开关过滤；单测直调仍见 21 个。"""
    # 1) 无 HTTP 请求上下文：保持全量 21 个（15 只读 + 6 写入）
    assert len(asyncio.run(mcp_server.list_tools())) == 21

    # 2) 全局只读账号：自动隐藏 6 个写工具
    tok = _CURRENT_REQUEST_CAP.set({"principal": principal, "is_readonly_all_books": True})
    try:
        ro_names = {t.name for t in asyncio.run(mcp_server.list_tools())}
    finally:
        _CURRENT_REQUEST_CAP.reset(tok)
    assert len(ro_names) == 15
    assert not (ro_names & mcp_audit.WRITE_TOOLS)

    # 3) 普通账号 + 默认 mcp_hide_disabled_tools=True：按写入开关隐藏未开启的写工具
    assert settings.mcp_hide_disabled_tools is True
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", False)
    monkeypatch.setattr(settings, "mcp_report_writes_enabled", False)
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", False)
    monkeypatch.setattr(settings, "mcp_invoice_writes_enabled", False)
    tok = _CURRENT_REQUEST_CAP.set({"principal": principal, "is_readonly_all_books": False})
    try:
        filtered_names = {t.name for t in asyncio.run(mcp_server.list_tools())}
    finally:
        _CURRENT_REQUEST_CAP.reset(tok)
    assert "propose_voucher_changes" in filtered_names
    assert "update_book_notes" in filtered_names
    assert "propose_accounting_changes" not in filtered_names
    assert "modify_report" not in filtered_names
    assert "manage_shared_card_links" not in filtered_names
    assert "manage_invoice_voucher_links" not in filtered_names


def test_opt07_maybe_spill_columnar_and_fast_convergence(monkeypatch, tmp_path):
    """OPT-07: maybe_spill 支持 rows_compressed 列式压缩块截断，并在极少轮次内快速收敛。"""
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 3000)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 100)
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.com")

    raw_rows = [
        {
            "subject_id": i,
            "code": f"1002{i:04d}",
            "name": f"测试银行存款账户名称很长很长_{i:04d}",
            "closing": f"{i * 100}.00",
        }
        for i in range(1, 151)
    ]
    res = LedgerBalanceResult(
        caliber="ledger",
        notes=[],
        book_id=1,
        year=2026,
        period="2026-03",
        total=len(raw_rows),
        page=1,
        page_size=200,
        rows=[],
        check={
            "opening_balanced": True,
            "period_balanced": True,
            "closing_balanced": True,
            "total_opening_debit": "0.00",
            "total_opening_credit": "0.00",
            "total_debit": "0.00",
            "total_credit": "0.00",
            "total_ytd_debit": "0.00",
            "total_ytd_credit": "0.00",
            "total_closing_debit": "0.00",
            "total_closing_credit": "0.00",
        },
        rows_compressed={
            "rows": columnar(raw_rows),
            "counts": {"total_rows": len(raw_rows), "row_count": len(raw_rows), "check": True},
        },
    )

    dumps = 0
    orig_dump = LedgerBalanceResult.model_dump_json

    def _counting_dump(self, *args, **kwargs):
        nonlocal dumps
        dumps += 1
        return orig_dump(self, *args, **kwargs)

    monkeypatch.setattr(LedgerBalanceResult, "model_dump_json", _counting_dump)
    out = mcp_artifacts.maybe_spill(res, tool_name="ledger_balance")
    assert out.artifact is not None
    # 紧凑格式把列式块展开成 rows[]，截断报告用 agent 看得到的名字。
    assert any(c.field == "rows" for c in out.artifact.truncated)
    assert out.rows_compressed["counts"]["row_count"] < len(raw_rows)
    assert out.rows_compressed["counts"]["check"] is False
    assert dumps <= 10, f"期望快速收敛（<=10 次序列化），实际 {dumps} 次"


def test_opt08_async_batched_read_audit(db, book, admin_user):
    """OPT-08: 异步批量读取审计落库，且同批包含无效 book_id 时退回逐条不丢正常记录。"""
    p = make_principal(user_id=admin_user.id, username=admin_user.username)
    before_ids = set(db.scalars(
        select(AuditLog.id).where(AuditLog.action == "mcp.read", AuditLog.user_id == admin_user.id)
    ).all())

    mcp_audit.enqueue_read_audit({
        "request_id": "opt08-ok",
        "principal": p,
        "tool": "list_books",
        "book_id": book.id,
        "args": {"book_id": book.id},
        "result_count": 1,
        "elapsed_ms": 5,
        "error_code": None,
    })
    mcp_audit.enqueue_read_audit({
        "request_id": "opt08-bad-fk",
        "principal": p,
        "tool": "list_periods",
        "book_id": 999999999,  # 故意撞外键
        "args": {"book_id": 999999999},
        "result_count": 0,
        "elapsed_ms": 3,
        "error_code": "not_found",
    })
    mcp_audit.flush_read_audit(timeout=5.0)

    db.expire_all()
    new_rows = list(db.scalars(
        select(AuditLog).where(
            AuditLog.action == "mcp.read",
            AuditLog.user_id == admin_user.id,
            AuditLog.id.notin_(before_ids) if before_ids else True,
        )
    ).all())
    tools_logged = {r.after.get("tool") for r in new_rows if isinstance(r.after, dict)}
    assert {"list_books", "list_periods"} <= tools_logged
    bad_fk_row = next(r for r in new_rows if (r.after or {}).get("tool") == "list_periods")
    assert bad_fk_row.book_id is None


def test_opt10_ledger_balance_group_by_period_prefiltered(book, make_voucher, principal):
    """OPT-10: group_by_period=true 预过滤科目子集，结果与单期查询逐分一致。"""
    make_voucher(
        "2026-01-10",
        dr=[("1002", "100.00", "一月收款")],
        cr=[("5001", "100.00", "一月收入")],
        posted=True,
    )
    make_voucher(
        "2026-02-15",
        dr=[("1002", "250.00", "二月收款")],
        cr=[("5001", "250.00", "二月收入")],
        posted=True,
    )
    res = call_tool(
        "ledger_balance",
        principal,
        book_id=book.id,
        from_period_code="2026-01",
        period_code="2026-02",
        code_prefix="1002",
        group_by_period=True,
    )
    by_p = {r["period_code"]: r for r in period_rows_of(res) if r["code"] == "1002"}
    assert by_p["2026-01"]["closing"] == "100.00"
    assert by_p["2026-02"]["opening"] == "100.00"
    assert by_p["2026-02"]["debit"] == "250.00"
    assert by_p["2026-02"]["closing"] == "350.00"


def test_opt11_zero_hints_time_budget(db, book, principal):
    """OPT-11: _search_vouchers_zero_hints 超过时间预算时跳过后续重探测。"""
    from types import SimpleNamespace

    tc = SimpleNamespace(db=db, principal=principal)
    hints = vouchers._search_vouchers_zero_hints(
        tc,
        book_id=book.id,
        target_years=[2026],
        multi_year=False,
        keyword="不存在的词",
        any_keyword=None,
        subject_keyword=None,
        min_amt=None,
        max_amt=None,
        match_abs_amount=False,
        period_label="2026",
        time_budget_seconds=0.0,
    )
    assert hints == []


def test_opt12_global_search_bank_dedup_latest_year(db, book, principal):
    """OPT-12: global_search bank 维度使用 SQL DISTINCT ON 去重历年 1002 科目。"""
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    res = call_tool(
        "global_search",
        principal,
        query="银行存款",
        book_id=book.id,
        scopes=["bank"],
    )
    acct_sources = [s for s in res["fund_sources"] if s["kind"] == "ACCOUNT" and s["subject_code"] == "1002"]
    assert len(acct_sources) == 1


def test_opt13_sharedcard_global_readonly_across_books(db, book, admin_user):
    """OPT-13: 全局只读查询账号（UserBook 零行）在共享卡 across_books=True 读作用域可见成员行。"""
    ro_user = SysUser(
        username="mcp_opt13_ro_all",
        password_hash="x",
        real_name="全局只读账号",
        active=True,
        is_admin=False,
        is_readonly_all_books=True,
    )
    db.add(ro_user)
    db.flush()

    card = SharedCardCard(
        owner_user_id=admin_user.id,
        name="OPT13共享卡",
        bank_name="测试银行",
        account_no="6222000013",
        visible_to_all=True,
    )
    db.add(card)
    db.flush()
    member = SharedCardMember(
        card_id=card.id,
        book_id=book.id,
        subject_code="1002",
        enabled=True,
    )
    db.add(member)
    db.commit()

    ro_ctx = Ctx(db, ro_user)
    cards = ro_ctx.data.read("sharedcard_card")
    assert any(c["id"] == card.id for c in cards)
    members = ro_ctx.data.read("sharedcard_member", across_books=True, where={"card_id": card.id})
    assert len(members) == 1
    assert members[0]["book_id"] == book.id
