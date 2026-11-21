"""年度结转时「利润没结转完」要重新生成结转本年利润（2026-11-21）。

「结转本年利润」的金额是按**本年利润科目的余额**算的，而那笔余额只包含
**已经结转过来**的损益。年末还有损益挂在损益科目上（没结到本年利润）时，
这张凭证就会少结那一块 —— 留存收益反映不出真实累计利润。

所以年度结转要先补一次结转损益，再重新生成「结转本年利润」。
判定口径与结转损益同一个 helper（``carry_forward_subjects``），
``carry_forward=False`` 的科目余额挂着是设计如此，不算「没结转完」。
"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select, update

from app.accounting.periods import carry_forward_profit, year_end_carry
from app.ledger.engine import LedgerEngine
from app.models import Period, PeriodOpening, Subject, Voucher
from tests.accounting_helpers import close_any


def _sid(subjects, code):
    return subjects[code].id


def _close_year_raw(db, book):
    """把 2026 全年标成已结账，**不走 close_period 的损益校验**。

    要构造的正是「已结账、但年末损益还挂着」的存量脏账（2026-11-10 生产事故
    的形态）。正常结账路径会拦住它，所以这里直接改 locked —— 与
    ``make_voucher(posted=True)`` 把前置期间标成已结账是同一种手法。
    """
    db.execute(
        update(Period)
        .where(Period.book_id == book.id, Period.year == 2026)
        .values(locked=True)
    )
    db.commit()


def _ord(db, book, year, month):
    return db.scalar(select(Period.ord).where(
        Period.book_id == book.id, Period.year == year, Period.month == month))


def _closing(db, book, subject_id, ord_):
    return LedgerEngine(db, book.id).figures(subject_id, ord_).closing


def _retained_opening_2027(db, book):
    """2027-01 期初里未分配利润（3104）的余额。按**编码**取。"""
    jan = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == 2027, Period.month == 1))
    subject_id = db.scalar(select(Subject.id).where(
        Subject.book_id == book.id, Subject.year == 2027, Subject.code == "3104"))
    o = db.scalar(select(PeriodOpening).where(
        PeriodOpening.period_id == jan.id, PeriodOpening.subject_id == subject_id))
    return None if o is None else o.amount


def test_年末损益没结转完_年度结转补结转并重新生成(
        db, book, periods, subjects, admin_user, make_voucher):
    """收入 1500 从未结转到本年利润：年度结转要把这块补上。"""
    # 3 月和 12 月各一笔收入，一笔都没做过结转损益
    make_voucher("2026-03-10", dr=[("1002", 1000, "x")],
                 cr=[("5001", 1000, "x")], posted=True)
    make_voucher("2026-12-10", dr=[("1002", 500, "x")],
                 cr=[("5001", 500, "x")], posted=True)
    _close_year_raw(db, book)

    income, profit = _sid(subjects, "5001"), _sid(subjects, "3103")
    dec = _ord(db, book, 2026, 12)
    assert _closing(db, book, income, dec) == Decimal("-1500"), "前置条件：收入还挂在损益科目上"

    result = year_end_carry(db, book, admin_user)

    # 补结转损益把收入冲平，结转本年利润把本年利润冲平
    assert _closing(db, book, income, dec) == Decimal("0"), "损益没被补结转掉"
    assert _closing(db, book, profit, dec) == Decimal("0"), "本年利润没被冲平"
    # 1500 的盈利进了留存收益（贷方为负）
    assert _retained_opening_2027(db, book) == Decimal("-1500")
    # 返回值要说清补了哪些科目 —— 界面上得告诉用户「多了一张结转凭证」
    assert [row["code"] for row in result["uncarried_profit"]] == ["5001"]
    assert Decimal(result["uncarried_profit"][0]["amount"]) == Decimal("-1500")


def test_补结转只补一次_再次年度结转不重复(
        db, book, periods, subjects, admin_user, make_voucher):
    """已经补过的年度再结一次：不叠第二张，本年利润仍然归零。"""
    make_voucher("2026-03-10", dr=[("1002", 1000, "x")],
                 cr=[("5001", 1000, "x")], posted=True)
    make_voucher("2026-12-10", dr=[("1002", 500, "x")],
                 cr=[("5001", 500, "x")], posted=True)
    _close_year_raw(db, book)
    year_end_carry(db, book, admin_user, from_year=2026)

    # 再结一次：第一次已经补完，年末损益是平的 → 不该再生成结转损益凭证
    before = db.scalar(select(func.count(Voucher.id)).where(
        Voucher.book_id == book.id, Voucher.source == "CARRY_FORWARD"))
    result = year_end_carry(db, book, admin_user, from_year=2026)
    after = db.scalar(select(func.count(Voucher.id)).where(
        Voucher.book_id == book.id, Voucher.source == "CARRY_FORWARD"))

    assert result["uncarried_profit"] == []
    assert after == before, "第二次年度结转又补了一遍结转损益"
    dec = _ord(db, book, 2026, 12)
    assert _closing(db, book, _sid(subjects, "5001"), dec) == Decimal("0")
    assert _closing(db, book, _sid(subjects, "3103"), dec) == Decimal("0")
    assert _retained_opening_2027(db, book) == Decimal("-1500")


def test_未记账的损益也算没结转完(
        db, book, periods, subjects, admin_user, make_voucher):
    """**含未记账**：结转损益本来就按含未记账的口径取余额，判定要跟它一致。

    只看已记账的话，一张还没记账的损益会被判成「年末是平的」→ 不补结转，
    而结转损益自己却会把那笔结进去 —— 两边口径一分叉，判定和执行就各说各话。
    """
    make_voucher("2026-12-10", dr=[("1002", 500, "x")],
                 cr=[("5001", 500, "x")], posted=False)
    _close_year_raw(db, book)

    result = year_end_carry(db, book, admin_user)

    assert [row["code"] for row in result["uncarried_profit"]] == ["5001"]
    dec = _ord(db, book, 2026, 12)
    assert _closing(db, book, _sid(subjects, "5001"), dec) == Decimal("0")
    assert _retained_opening_2027(db, book) == Decimal("-500")


def test_正常年份不做多余动作(
        db, book, periods, subjects, admin_user, make_voucher):
    """每月都结转过损益的年份：年末损益是平的，年度结转不补任何东西。"""
    make_voucher("2026-01-10", dr=[("1002", 1000, "x")],
                 cr=[("5001", 1000, "x")], posted=True)
    for m in range(1, 13):
        period = db.get(Period, periods[m].id)
        try:
            carry_forward_profit(db, book.id, period, admin_user)
        except ValueError:
            pass          # 该月没损益，跳过
        close_any(db, book, period, admin_user)

    result = year_end_carry(db, book, admin_user)

    assert result["uncarried_profit"] == []
    dec = _ord(db, book, 2026, 12)
    assert _closing(db, book, _sid(subjects, "3103"), dec) == Decimal("0")
    assert _retained_opening_2027(db, book) == Decimal("-1000")
