"""P1 测试：智能凭证检索（多词分词 / any_keyword / 红字绝对值 / 跨年检索 / 0 命中指路）
与 ``find_subjects`` 跨账套 + 可选最新期末余额。
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from app.accounting.periods import create_periods, ensure_periods
from app.accounting.years import copy_chart, ensure_book_year
from app.models import BankStatement, BankStatementRow, Book, Subject, UserBook
from app.seed.chart_of_accounts import install_chart
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _new_book(db, user, *, name: str):
    tag = uuid.uuid4().hex[:6]
    b = Book(company_name=f"{name}公司{tag}", name=f"{name}{tag}", start_year=2026, start_month=1)
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=user.id, book_id=b.id, role="OWNER"))
    db.commit()
    db.refresh(b)
    return b


def test_search_vouchers_multi_token_and_any_keyword(db, book, make_voucher, principal):
    """空格多词 AND 分词 + any_keyword 同时命中凭证摘要与科目名。"""
    v1 = make_voucher(
        "2026-03-12",
        dr=[("560207", "3000.00", "付李四3月门店费")],
        cr=[("1002", "3000.00", "网银转账")],
        posted=True,
    )
    make_voucher(
        "2026-03-15",
        dr=[("560206", "400.00", "付李四水电")],
        cr=[("1002", "400.00", "网银转账")],
        posted=True,
    )

    # keyword 空格多词 AND：不连续出现在摘要里也能命中
    multi = call_tool("search_vouchers", principal, book_id=book.id, year=2026, keyword="李四 门店")
    assert [i["voucher_id"] for i in multi["items"]] == [v1.id]

    # any_keyword：一词命中摘要（李四）、一词命中科目名（房屋租赁费）
    any_hit = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        any_keyword="李四 租赁", include_entries=True, entries_filter="match_only",
    )
    assert [i["voucher_id"] for i in any_hit["items"]] == [v1.id]
    assert any_hit["items"][0]["entries"]


def test_search_vouchers_match_abs_amount_for_red_ink(db, book, make_voucher, principal):
    """红字负数冲销分录：默认不命中正数金额，传 match_abs_amount=true 命中；0 命中时提示红字线索。"""
    v_red = make_voucher(
        "2026-04-08",
        dr=[("560207", "-2500.00", "红字冲销租金")],
        cr=[("1002", "-2500.00", "冲销付款")],
        posted=True,
    )

    miss = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        min_amount="2500.00", max_amount="2500.00",
    )
    assert miss["total"] == 0
    assert any("match_abs_amount=true" in h for h in miss.get("hints") or [])

    hit = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        min_amount="2500.00", max_amount="2500.00", match_abs_amount=True,
    )
    assert [i["voucher_id"] for i in hit["items"]] == [v_red.id]


def test_search_vouchers_cross_year_opt_in(db, book, make_voucher, principal):
    """显式传 years / all_years=true 支持跨年检索；不传时保持原有单年拦截护栏。"""
    v26 = make_voucher("2026-12-10", dr=[("560207", "1000.00", "年底房租")], cr=[("1002", "1000.00", "付")], posted=True)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    v27 = make_voucher("2027-01-12", dr=[("560207", "1200.00", "新年房租")], cr=[("1002", "1200.00", "付")], posted=True)

    # 不传 years/all_years，跨年日期仍报 bad_request（守住 P0-2 护栏）
    err = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id,
        date_from="2026-12-01", date_to="2027-01-31",
    )
    assert err.code == "bad_request"
    assert "all_years" in err.message

    # 传 all_years=true 跨年一次查全（且 subject_keyword 自动跨年解析两个年度的 560207）
    cross = call_tool(
        "search_vouchers", principal, book_id=book.id,
        all_years=True, subject_keyword="租赁",
        date_from="2026-12-01", date_to="2027-01-31",
    )
    assert cross["total"] == 2
    assert cross["years_searched"] == [2026, 2027]
    assert {i["voucher_id"] for i in cross["items"]} == {v26.id, v27.id}

    # 单年 0 命中时，自动提示其他年度有记录
    miss_2027 = call_tool("search_vouchers", principal, book_id=book.id, year=2027, keyword="年底房租")
    assert miss_2027["total"] == 0
    assert any("2026" in h for h in miss_2027.get("hints") or [])


def test_search_vouchers_zero_hints_subject_bank_and_other_book(
    db, book, subjects, admin_user, make_voucher, principal
):
    """0 命中冷路径自动提示：科目名误传 keyword、银行流水已发生、其他账套有命中。"""
    # 1) keyword 传科目名「房屋租赁费」→ 提示改用 subject_keyword / any_keyword
    miss_sub = call_tool("search_vouchers", principal, book_id=book.id, year=2026, keyword="房屋租赁费")
    assert miss_sub["total"] == 0
    assert any("subject_keyword" in h for h in miss_sub.get("hints") or [])

    # 2) 本账套银行流水有「星巴克」，账上未入账 → 提示去对账单看
    acct = subjects["1002"]
    stmt = BankStatement(
        book_id=book.id, account_subject_id=acct.id, account_subject_code=acct.code,
        bank_name="工行", account_no="8888", filename="icbc.xlsx", file_path="icbc.xlsx",
        period_start=date(2026, 5, 1), period_end=date(2026, 5, 31), row_count=1,
    )
    db.add(stmt)
    db.flush()
    db.add(BankStatementRow(
        statement_id=stmt.id, book_id=book.id, seq=1, tx_date=date(2026, 5, 6),
        direction="OUT", amount=Decimal("88.00"), counterparty_name="星巴克咖啡",
        summary="招待咖啡", status="OPEN",
    ))

    # 3) 另一本账套有「专属跨账套词999」
    other = _new_book(db, admin_user, name="隔壁账套")
    make_other = build_voucher_factory(db, other, admin_user)
    make_other("2026-05-06", dr=[("560207", "500.00", "专属跨账套词999")], cr=[("1002", "500.00", "付")], posted=True)

    miss_bank = call_tool("search_vouchers", principal, book_id=book.id, year=2026, keyword="星巴克")
    assert miss_bank["total"] == 0
    assert any("银行对账单" in h for h in miss_bank.get("hints") or [])

    miss_other = call_tool("search_vouchers", principal, book_id=book.id, year=2026, keyword="专属跨账套词999")
    assert miss_other["total"] == 0
    assert any("global_search" in h and str(other.id) in h for h in miss_other.get("hints") or [])


def test_find_subjects_cross_book_and_include_balance(db, book, admin_user, make_voucher, principal):
    """find_subjects 支持不传 book_id 跨账套查找，且 include_balance=true 一次返回最新期末余额。"""
    other = _new_book(db, admin_user, name="贸易账套")
    # 给两本账各自记一笔 1002 银行存款
    make_voucher("2026-03-05", dr=[("1002", "15000.00", "收款A")], cr=[("5001", "15000.00", "收入A")], posted=True)
    make_other = build_voucher_factory(db, other, admin_user)
    make_other("2026-03-08", dr=[("1002", "23000.00", "收款B")], cr=[("5001", "23000.00", "收入B")], posted=True)

    # 跨账套查 1002 并附带余额
    cross = call_tool(
        "find_subjects", principal, exact_code="1002", include_balance=True,
    )
    assert cross["book_id"] is None
    by_book = {row["book_id"]: row for row in cross["items"]}
    assert book.id in by_book and other.id in by_book
    assert by_book[book.id]["closing"] == "15000.00"
    assert by_book[book.id]["side"] == "借"
    assert by_book[book.id]["balance_period"] == "2026-03"
    assert by_book[other.id]["closing"] == "23000.00"

    # 不传 book_id 且不传任何筛选条件 → 拒绝全库裸拖
    err = call_tool_expect_error("find_subjects", principal)
    assert err.code == "bad_request"

    # 单账套多词 AND + include_balance
    single = call_tool(
        "find_subjects", principal, book_id=book.id, keyword="银行 1002", include_balance=True,
    )
    assert single["total"] == 1
    assert single["items"][0]["closing"] == "15000.00"
    assert "book_id" not in single["items"][0]  # 单账套模式不输出冗余 book_id
