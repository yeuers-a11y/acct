"""P0 测试：``global_search`` 跨账套全局定位与 ``list_books`` 过滤增强。"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.accounting.periods import create_periods, ensure_periods
from app.accounting.years import copy_chart, ensure_book_year
from app.mcp.tools import sharedcard
from app.models import (
    BankStatement,
    BankStatementRow,
    Book,
    InvoiceBatch,
    InvoiceRecord,
    Subject,
    UserBook,
)
from app.models.sharedcard import SharedCardCard, SharedCardMember, SharedCardRow, SharedCardStmt
from app.seed.chart_of_accounts import install_chart
from app.sharedcard.access import grant_sharedcard_access
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _new_book(db, user, *, name: str, company: str = "", with_access: bool = True, archived: bool = False):
    tag = uuid.uuid4().hex[:6]
    b = Book(
        company_name=company or f"{name}公司{tag}",
        name=f"{name}{tag}",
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
        db.add(UserBook(user_id=user.id, book_id=b.id, role="OWNER", archived=archived))
    db.commit()
    db.refresh(b)
    return b


def test_global_search_cross_book_and_permission_isolation(db, book, admin_user, make_voucher, principal):
    """不传 book_id 跨全授权账套定位：按账套×年度汇总，绝不泄露无权账套。"""
    book_b = _new_book(db, admin_user, name="民宿运营账", company="启明民宿")
    hidden = _new_book(db, admin_user, name="隐藏账套", company="私密公司", with_access=False)

    make_b = build_voucher_factory(db, book_b, admin_user)
    make_hidden = build_voucher_factory(db, hidden, admin_user)

    make_voucher(
        "2026-03-10",
        dr=[("560207", "8800.00", "付张三3月房租")],
        cr=[("1002", "8800.00", "银行付款")],
        posted=True,
    )
    make_b(
        "2026-04-15",
        dr=[("560207", "9200.00", "付张三4月民宿租金")],
        cr=[("1002", "9200.00", "银行付款")],
        posted=True,
    )
    make_hidden(
        "2026-05-01",
        dr=[("560207", "9999.00", "付张三私密租金")],
        cr=[("1002", "9999.00", "银行付款")],
        posted=True,
    )

    out = call_tool("global_search", principal, query="张三")
    assert out["caliber"] == "global_search"
    assert out["voucher_total"] == 2
    hit_book_ids = {h["book_id"] for h in out["book_hits"]}
    assert hit_book_ids == {book.id, book_b.id}
    assert hidden.id not in hit_book_ids
    assert all(v["book_id"] != hidden.id for v in out["vouchers"])
    assert out["next_steps"]

    # 显式传无权账套 → 整次 403
    err = call_tool_expect_error("global_search", principal, query="张三", book_ids=[book.id, hidden.id])
    assert err.code == "forbidden"


def test_global_search_multi_token_and_subject_plus_summary(db, book, make_voucher, principal):
    """空格多词 AND：一个词命中科目名（房屋租赁费）、另一个词命中摘要（张三），也能一次找到。"""
    v1 = make_voucher(
        "2026-05-08",
        dr=[("560207", "6000.00", "付张三五月费用")],
        cr=[("1002", "6000.00", "付款")],
        posted=True,
    )
    make_voucher(
        "2026-05-09",
        dr=[("560206", "500.00", "付张三水电")],
        cr=[("1002", "500.00", "付款")],
        posted=True,
    )

    out = call_tool("global_search", principal, query="张三 租赁", book_id=book.id)
    assert out["tokens"] == ["张三", "租赁"]
    assert out["voucher_total"] == 1
    assert out["vouchers"][0]["voucher_id"] == v1.id
    assert any("560207" in s for s in out["vouchers"][0]["matched_subjects"])


def test_global_search_amount_red_ink_bank_and_invoice(db, book, subjects, make_voucher, principal):
    """金额反查（及纯数字 query 自动反查）：兼容红字负数、银行流水与发票价税合计。"""
    # 红字凭证 -12800.00
    v_red = make_voucher(
        "2026-06-02",
        dr=[("560207", "-12800.00", "红字冲销租金")],
        cr=[("1002", "-12800.00", "冲销付款")],
        posted=True,
    )
    # 普通账户银行流水 12800.00
    acct = subjects["1002"]
    stmt = BankStatement(
        book_id=book.id,
        account_subject_id=acct.id,
        account_subject_code=acct.code,
        bank_name="招商银行",
        account_no="6225****3756",
        filename="cmb.xlsx",
        file_path="cmb.xlsx",
        period_start=date(2026, 6, 1),
        period_end=date(2026, 6, 30),
        row_count=1,
    )
    db.add(stmt)
    db.flush()
    db.add(BankStatementRow(
        statement_id=stmt.id,
        book_id=book.id,
        seq=1,
        tx_date=date(2026, 6, 3),
        direction="OUT",
        amount=Decimal("12800.00"),
        counterparty_name="恒大物业有限公司",
        summary="6月房租转账",
        status="OPEN",
    ))
    # 发票 12800.00（未生成凭证）
    batch = InvoiceBatch(book_id=book.id, filename="inv.pdf", file_path="inv.pdf", status="PENDING")
    db.add(batch)
    db.flush()
    db.add(InvoiceRecord(
        batch_id=batch.id,
        book_id=book.id,
        page_index=1,
        invoice_no="88001234",
        issue_date=date(2026, 6, 4),
        invoice_type="INPUT",
        status="READY",
        payload={
            "meta": {
                "invoice_no": "88001234",
                "issue_date": "2026-06-04",
                "seller_name": "恒大物业有限公司",
                "total_incl_tax": "12800.00",
            },
            "lines": [{"name": "*经营租赁*房屋租赁费", "display_name": "房屋租赁费", "amount": "12190.48"}],
        },
    ))
    db.commit()

    # 1) 纯数字 query="12800" 自动同步触发金额绝对值反查
    by_num = call_tool("global_search", principal, query="12800", book_id=book.id)
    assert by_num["auto_amount_matched"] == "12800.00"
    assert any(v["voucher_id"] == v_red.id for v in by_num["vouchers"])
    assert by_num["bank_total"] == 1
    assert by_num["bank_hits"][0]["counterparty_name"] == "恒大物业有限公司"
    assert by_num["invoice_total"] == 1
    assert by_num["invoices"][0]["invoice_no"] == "88001234"
    assert by_num["invoices"][0]["voucher_id"] is None

    # 2) 按银行尾号找资金卡
    by_tail = call_tool("global_search", principal, query="3756", book_id=book.id)
    assert any(fs["source_id"] == f"account:{book.id}:{acct.id}" for fs in by_tail["fund_sources"])

    # 3) 前导零编号（037569）不误当成金额
    by_zero = call_tool("global_search", principal, query="037569", book_id=book.id)
    assert by_zero["auto_amount_matched"] is None


def test_global_search_shared_card_hits_and_cross_year(db, book, admin_user, make_voucher, principal):
    """共享卡流水与跨年日期范围均可一次定位。"""
    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    card = SharedCardCard(
        name="公用民生卡",
        bank_name="民生银行",
        account_no="9988",
        owner_user_id=admin_user.id,
    )
    db.add(card)
    db.flush()
    db.add(SharedCardMember(book_id=book.id, card_id=card.id, subject_code="1002", enabled=True))
    sc_stmt = SharedCardStmt(
        book_id=book.id,
        card_id=card.id,
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        column_mapping={},
        meta={},
        diagnosis=[],
        row_count=1,
    )
    db.add(sc_stmt)
    db.flush()
    db.add(SharedCardRow(
        book_id=book.id,
        stmt_id=sc_stmt.id,
        seq=1,
        tx_date=date(2026, 7, 5),
        direction="IN",
        amount=Decimal("4321.00"),
        cp_name="美团点评结算",
        summary="民宿房费结算",
        extra={},
        problems=[],
    ))

    # 跨年凭证：2026-12 与 2027-01
    make_voucher("2026-12-20", dr=[("1002", "1000.00", "美团年底结算")], cr=[("5001", "1000.00", "收入")], posted=True)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    make_voucher("2027-01-10", dr=[("1002", "1500.00", "美团新年结算")], cr=[("5001", "1500.00", "收入")], posted=True)

    out = call_tool(
        "global_search",
        principal,
        query="美团",
        date_from="2026-07-01",
        date_to="2027-02-01",
    )
    assert out["voucher_total"] == 2
    assert {h["year"] for h in out["book_hits"]} == {2026, 2027}
    assert out["bank_total"] == 1
    assert out["bank_hits"][0]["source_id"] == f"shared_card:{card.id}"


def test_global_search_archived_skip_and_guardrails(db, admin_user, principal):
    """默认跳过归档账套并给恢复提示；无条件扫全库直接报 bad_request。"""
    arch = _new_book(db, admin_user, name="老历史归档账", archived=True)
    make_arch = build_voucher_factory(db, arch, admin_user)
    make_arch("2026-02-10", dr=[("560207", "777.00", "独家归档词XYZ")], cr=[("1002", "777.00", "付")], posted=True)

    # 默认不搜归档
    miss = call_tool("global_search", principal, query="独家归档词XYZ")
    assert miss["voucher_total"] == 0
    assert miss["skipped_archived_count"] >= 1
    assert any("include_archived=true" in s for s in miss["next_steps"])

    # 打开 include_archived=true 命中
    hit = call_tool("global_search", principal, query="独家归档词XYZ", include_archived=True)
    assert hit["voucher_total"] == 1
    assert hit["book_hits"][0]["book_id"] == arch.id

    # 无任何过滤条件 → 拒绝裸扫
    err = call_tool_expect_error("global_search", principal)
    assert err.code == "bad_request"


def test_list_books_keyword_and_archived_filter(db, book, admin_user, principal):
    """list_books 支持 keyword 过滤、include_archived=false 与活跃优先排序。"""
    arch = _new_book(db, admin_user, name="旧民宿归档", archived=True)
    active = _new_book(db, admin_user, name="新民宿活跃", archived=False)

    all_res = call_tool("list_books", principal)
    ids = [row["id"] for row in all_res["items"]]
    assert active.id in ids and arch.id in ids
    # 活跃账套排在归档账套前面
    assert ids.index(active.id) < ids.index(arch.id)

    only_active = call_tool("list_books", principal, include_archived=False)
    active_ids = {row["id"] for row in only_active["items"]}
    assert active.id in active_ids and arch.id not in active_ids

    by_kw = call_tool("list_books", principal, keyword="民宿 活跃")
    assert [row["id"] for row in by_kw["items"]] == [active.id]
