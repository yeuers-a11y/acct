"""2026-12-05 真实使用测试**第 4 轮**（3 个样本）驱动的 MCP 整改测试。

第 4 轮问的是三类**要结论、也要知道自己站在哪**的问题：老街珠宝今年每个月卖了
多少（口径与峰值）、优雅与优漫两本账记到哪一步（进度）、租金账今年比去年涨了
还是跌了（同比与可比区间）。三个子代理仍然**不给任何背景线索**。这一轮暴露
出来的问题与修法：

1. **「记到哪一步」没有任何一个工具能直接回答**（``accounting_context``）：进度散在
   list_books（年度张数）、accounting_context（结账水位）、list_periods（逐期明细）
   三处，调用方只能自己拼 —— 实测「优雅」连续 18 期没结账，这个事实从任何一个
   字段都读不出来。现在给 ``posting_progress`` 视图（待记账张数、待结账期数、
   连续未结账期数、账记到哪天了）；
2. **摘要模式把记账进度一起抹掉了**（``list_books``）：brief 省掉的是逐年明细，
   不是「记到哪一步」这件事本身 —— 现在 brief 仍带 ``current_year_progress``；
3. **carried 与 has_carry_forward 名字像、意思相反**：年度级 carried 是「全年结完
   没有」，期间级 has_carry_forward 是「这期有没有结转凭证」。现在给 carried 加
   别名 ``year_fully_closed``，两边说明都写清；
4. **「还差多少张要过账」把结转凭证算进去了**（``list_periods``）：实测优雅 48 张里
   14 张是结转凭证 —— 现在每期给 ``carry_forward_vouchers``；
5. **报表只报差额，不说差在哪**（``render_report``）：内置利润表按固定科目编码取数，
   老街珠宝那本账多出一对「台购」科目，净利润少 947.18 元 —— 只给差额，调用方绕了
   三轮才定位到。现在给 ``uncovered_subjects``（科目 + 金额 + 对净利润的影响）；
6. **类别过滤把科目名当类别，返回一张全 0 的表**（``income_expense_trend``）：
   现在当场报错并列出合法取值；
7. **同比区间里混着「还没记」的月份**（``income_expense_trend``）：实测租金账
   2026-11 只入账 2,000 元，照 -21.67% 报会被当成经营下滑。现在给
   ``incomplete_periods`` 与 ``yoy.comparable_period``（可比区间截到哪个月）；
8. **「这个月主营业务收入多少」要自己把小计加起来**（``monthly_detail``）：现在给
   父级小计行（``is_subtotal=true``）；
9. **余额表区间说明写着「每一期」**（``ledger_balance``）：改成按实际行为说
   「每一期」，并给出「零发生期照样出现、用 entries/zero_activity 分辨」的判据。
   （原说明写的「没有分录的期间整期不出现」是**假话** —— 过滤条件是
   「期初/期末/发生额有没有非零」，挂着余额的科目零发生期照样出现；
   第 5 轮之后复核时更正，用例也一并改成断言真实行为。）
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import Book, Subject, UserBook
from tests.mcp_helpers import (call_tool, call_tool_expect_error, error_of,
                               make_principal)


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _money(value) -> Decimal:
    return Decimal(str(value or 0))


def _add_profit_subject(db, book, code: str, name: str, *, year: int = 2026):
    """给账套加一个**顶层**损益科目（内置利润表模板没有引用它）。"""
    subject = Subject(
        book_id=book.id, year=year, code=code, name=name, parent_id=None, level=1,
        category="PROFIT", direction="CREDIT", is_leaf=True, carry_forward=True,
        sort_no=0, active=True,
    )
    db.add(subject)
    db.commit()
    db.refresh(subject)
    return subject


def _two_year_book(db, admin_user):
    """一本**有 2025 与 2026 两年**的账 —— 同比要两边的期间。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart

    book = Book(company_name="两年公司", name="两年账套",
                start_year=2025, start_month=1)
    db.add(book)
    db.flush()
    for year in (2025, 2026):
        ensure_periods(db, book, year)
        install_chart(db, book.id, year)
        by = ensure_book_year(db, book, year)
        by.init_subjects_at = datetime.now(timezone.utc)
        by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
    db.commit()
    db.refresh(book)
    return book


# --------------------------------------------------------------------- 1. 摘要模式


def test_账套摘要模式也带着当前年度的记账进度(db, book, make_voucher, principal, monkeypatch):
    """自动摘要模式省掉的是逐年明细，但仍带着当前年度的结账与总凭证进度（不再拆 posted/unposted）。"""
    from app.mcp.tools import books as mcp_books

    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=False)
    monkeypatch.setattr(mcp_books, "_AUTO_BRIEF_THRESHOLD", 0)
    out = call_tool("list_books", principal)
    row = next(item for item in out["items"] if item["id"] == book.id)
    assert row["years"] == [], "摘要模式确实把逐年明细收起来了"
    progress = row.get("current_year_progress")
    assert progress, "摘要模式也得带着当前年度的进度"
    assert progress["vouchers"] == 1, progress
    assert "unposted_vouchers" not in progress and "posted_vouchers" not in progress


def test_年度结完给了别名(db, book, principal):
    """carried 会被读成「做没做结转」—— 给一个说得清名字的别名。"""
    out = call_tool("list_books", principal)
    row = next(item for item in out["items"] if item["id"] == book.id)
    assert row["years"], "要有年度进度可查"
    for year_row in row["years"]:
        assert year_row["year_fully_closed"] == year_row["carried"]


# --------------------------------------------------------------------- 2. 期间结转凭证


def test_期间清单给出结转凭证张数(db, book, make_voucher, principal):
    """结转凭证不是业务单据 —— 「还差多少张要过账」得把它扣掉。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "期间损益结转")], posted=False)
    make_voucher("2026-04-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=False)
    out = call_tool("get_book_overview", principal, book=book.id, include=["periods"], year=2026)
    march = next(item for item in out["periods"] if item["code"] == "2026-03")
    april = next(item for item in out["periods"] if item["code"] == "2026-04")
    assert march["has_carry_forward"] is True
    assert march["carry_forward_vouchers"] == 1, march
    assert march["carry_forward_vouchers"] <= march["vouchers"]
    assert april["carry_forward_vouchers"] == 0, april


# --------------------------------------------------------------------- 3. 记账进度视图


def test_记账进度视图回答记到哪一步(db, book, make_voucher, principal):
    """「记到哪一步了」要能一次问到：欠多少张、多少期没结账、账记到哪天。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=True)
    make_voucher("2026-04-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=False)
    out = call_tool("get_book_overview", principal, book_id=book.id)
    progress = out.get("posting_progress")
    assert progress, "要有进度视图"
    assert "unposted_vouchers" not in progress
    assert "last_posted_date" not in progress and "last_posted_period" not in progress
    # **过账会自动封住之前的期间** —— 2026-03 那张过了账，1、2 月就封了。
    # 所以「开口的期数」是 10 而不是 12，连续未结账也从 2026-03 算起。
    assert progress["periods_open"] == 10, progress
    assert progress["unclosed_streak"] == 10, progress
    assert progress["unclosed_since"] == "2026-03", progress
    assert progress["last_voucher_date"] == "2026-04-08", progress
    assert progress["last_voucher_period"] == "2026-04", progress


# --------------------------------------------------------------------- 4. 报表未覆盖科目


def test_报表点名模板没画到的科目(db, book, make_voucher, principal):
    """只报一个差额，调用方不知道差在哪个科目上 —— 现在要点名。"""
    _add_profit_subject(db, book, "5002", "主营业务收入台购")
    make_voucher("2026-03-08", dr=[("1002", "9820.00", "收款")],
                 cr=[("5002", "9820.00", "台购收入")], posted=True)
    failure = call_tool_expect_error(
        "render_report", principal, book_id=book.id,
        template_code="INCOME_SHEET", period_code="2026-03")
    error = error_of(failure.result)
    assert "没画到" in error["message"], error["message"]
    assert "5002" in error["message"], error["message"]
    checks = error["detail"]["checks"]
    assert "5002" in checks["uncovered_subject_codes"], checks
    assert checks["uncovered_net_effect"] is not None, checks


# --------------------------------------------------------------------- 5. 趋势类别过滤


def test_趋势的类别参数只认类别不认科目名(db, book, principal):
    """传科目名当类别会得到一张全 0 的表 —— 那比报错危险得多。"""
    failure = call_tool_expect_error(
        "income_expense_trend", principal, book_id=book.id, year=2026,
        categories=["主营业务收入"])
    error = error_of(failure.result)
    assert error["code"] == "bad_request", error
    assert "类别" in error["message"], error["message"]
    assert "PROFIT" in error["message"], error["message"]


def test_趋势类别仍是合法类别时照常返回(db, book, make_voucher, principal):
    """合法的类别值不能被新校验误伤。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=True)
    out = call_tool("income_expense_trend", principal, book_id=book.id,
                    year=2026, categories=["PROFIT"])
    assert out["totals"]["income"] != "0.00", out["totals"]


# --------------------------------------------------------------------- 6. 同比可比区间


def test_趋势给出没记满的期间与可比区间(db, admin_user, principal):
    """统一口径下未记账凭证与已记账等价，不再产出 incomplete_periods / comparable_period。"""
    from tests.conftest import build_voucher_factory

    book = _two_year_book(db, admin_user)
    make = build_voucher_factory(db, book, admin_user)
    make("2025-03-08", dr=[("1002", "5000.00", "收款")],
         cr=[("5001", "5000.00", "收入")], posted=True)
    make("2026-03-08", dr=[("1002", "4000.00", "收款")],
         cr=[("5001", "4000.00", "收入")], posted=True)
    make("2026-10-08", dr=[("1002", "1000.00", "收款")],
         cr=[("5001", "1000.00", "收入")], posted=True)
    make("2026-11-08", dr=[("1002", "2000.00", "收款")],
         cr=[("5001", "2000.00", "收入")], posted=False)

    out = call_tool("income_expense_trend", principal, book_id=book.id, year=2026)
    assert "incomplete_periods" not in out
    assert out["yoy"] is not None, "有上一年就该给同比"
    assert "comparable_period" not in out["yoy"]
    assert not any("未记账" in note for note in out["notes"]), out["notes"]


# --------------------------------------------------------------------- 7. 父级小计


def test_月度明细给出父级小计(db, book, make_voucher, principal):
    """「这个月管理费用多少」要的是父级那个数，不该自己加。"""
    make_voucher("2026-03-08", dr=[("560201", "100.00", "费用一")],
                 cr=[("1002", "100.00", "付款")], posted=True)
    make_voucher("2026-03-09", dr=[("560202", "250.00", "费用二")],
                 cr=[("1002", "250.00", "付款")], posted=True)
    out = call_tool("query_ledger_detail", principal, book_id=book.id,
                    period_code="2026-03", code_prefix="5602")
    rows = out["subject_totals"]
    subtotal = next((r for r in rows if r["is_subtotal"]), None)
    assert subtotal, "要给父级小计行"
    assert subtotal["subject_code"] == "5602", subtotal
    assert _money(subtotal["debit"]) == Decimal("350.00"), subtotal
    # **分录条数只数末级** —— 小计行是末级的再归拢，加进去会翻倍。
    assert out["total"] == 2, out["total"]


# --------------------------------------------------------------------- 8. 区间说明


def test_余额表逐期说明说的是真话(db, book, make_voucher, principal):
    """逐期行的说明必须与实际行为一致。

    这条用例原来断言「没有分录的期间整期不出现」—— **那句话是假的**：
    过滤条件是「期初/期末/发生额有没有非零」，所以**挂着余额**的科目
    （押金、应收应付）零发生期照样整期出现（实测押金科目 12 行全在，
    数据逐字相同）。照那句说明，调用方会把「这一行出现了」读成「这期有业务」。

    现在改成断言真实行为与真实判据（``entries`` / ``zero_activity``）。
    """
    make_voucher("2026-03-08", dr=[("5001", "100.00", "收入")],
                 cr=[("1002", "100.00", "收款")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    from_period_code="2026-01", code_prefix="5001",
                    group_by_period=True)
    notes = out["notes"]
    # **不再说「整期不出现」** —— 那对挂着余额的科目是假话。
    assert not any("整期不出现" in note for note in notes), notes
    # 改说「零发生期照样出现」，并给出判据。
    assert any("零发生期照样出现" in note for note in notes), notes
    assert any("entries" in note and "zero_activity" in note
               for note in notes), notes
