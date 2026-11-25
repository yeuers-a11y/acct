"""年度结转的凭证号：**「结转本年利润」永远是 12 月的最后一张**。

用户 2026-11-25 定的口径（前半句是月末结转的：「结转凭证应该在每个月的最后」）：
年末那笔「结转本年利润」是这一年的收尾凭证，必须落在 12 月号段的末尾 ——
从最后一张往前翻，先看到的就是它。

两条路都要成立：

1. **年度结转本身**：删旧「结转本年利润」→ 按当前顺序整理凭证号 → 生成新的
   （与月末结转同一套机制，见 ``periods.carry_forward_profit``）。
2. **事后重做 12 月的月末结转**：新生成的月末结转凭证要**插在年度结转前面**，
   年度结转那张跟着往后挪一格 —— 不能反过来把年度结转顶到倒数第二。

第 2 条靠 ``organize.carry_forward_rank`` 把结转凭证分成两层
（月末结转 1、年度结转 2），压紧号段时年度结转永远在最后。
"""
from __future__ import annotations

from sqlalchemy import select

from app.accounting import organize as svc_organize
from app.accounting.periods import (batch_unclose, carry_forward_profit,
                                    year_end_carry)
from app.models import Period, Voucher
from tests.accounting_helpers import close_any


def _period(db, period):
    """从库里重新取一次期间（事务里的对象可能已经过期）。"""
    return db.get(Period, period.id)


def _nos(db, period) -> list[str]:
    return sorted(v.voucher_no for v in db.scalars(
        select(Voucher).where(Voucher.period_id == period.id)).all())


def _year_end_voucher(db, period) -> Voucher:
    rows = [v for v in db.scalars(select(Voucher).where(
        Voucher.period_id == period.id)).all()
        if (v.remark or "").startswith(f"{period.year}年 结转本年利润")]
    assert len(rows) == 1, f"12 月应当正好有一张「结转本年利润」：{[v.voucher_no for v in rows]}"
    return rows[0]


def _close_year(db, book, periods, admin_user):
    """把 2026 全年按正常顺序结转 + 结账（空月份由 ``close_any`` 补中性凭证）。"""
    for month in range(1, 13):
        p = db.get(Period, periods[month].id)
        if p.locked:
            continue
        try:
            carry_forward_profit(db, book.id, p, admin_user)
        except ValueError:
            pass
        close_any(db, book, p, admin_user)


def test_年度结转凭证是12月最后一张(db, book, periods, subjects, admin_user,
                                make_voucher):
    """年度结转之后，12 月的最后一张必须是「结转本年利润」。"""
    make_voucher("2026-12-10", dr=[("1002", 500, "收款")], cr=[("5001", 500, "收入")])
    _close_year(db, book, periods, admin_user)

    out = year_end_carry(db, book, admin_user, 2026, 2027)
    assert out["new_year"] == 2027

    dec = _period(db, periods[12])
    year_end = _year_end_voucher(db, dec)
    nos = _nos(db, dec)
    assert nos[-1] == year_end.voucher_no, (
        f"「结转本年利润」不在 12 月最后：{nos}（它是 {year_end.voucher_no}）")
    # 月末结转那张紧挨在它前面（两张都在号段末尾，年度结转收尾）。
    month_end = [v for v in db.scalars(select(Voucher).where(
        Voucher.period_id == dec.id)).all()
        if (v.remark or "").startswith("2026-12 结转损益（")]
    assert month_end, "前置：12 月应当有一张月末结转凭证"
    assert nos[-2] in {v.voucher_no for v in month_end}, (_nos(db, dec), [v.voucher_no for v in month_end])


def test_重做12月月末结转_年度结转凭证仍然是最后一张(
        db, book, periods, subjects, admin_user, make_voucher):
    """年度结转之后又改了 12 月的账、重做月末结转 —— 年度结转还得在最后。

    这条是用户提的那半个问题：年末那张「结转本年利润」不能被新生成的
    月末结转凭证顶到倒数第二去。新的月末结转要**插在它前面**，
    它自己往后挪一格，仍然收尾。
    """
    make_voucher("2026-12-10", dr=[("1002", 500, "收款")], cr=[("5001", 500, "收入")])
    _close_year(db, book, periods, admin_user)
    year_end_carry(db, book, admin_user, 2026, 2027)

    dec = _period(db, periods[12])
    year_end_before = _year_end_voucher(db, dec).voucher_no

    # 反结账 12 月（凭证退回未记账），再补一张调整凭证 —— 财务最常走的那条路。
    batch_unclose(db, book.id, dec, admin_user, revert_posting=True)
    dec = _period(db, dec)
    make_voucher("2026-12-20", dr=[("560101", 100, "调整")],
                 cr=[("1002", 100, "付款")])
    # 调整凭证发在末尾，即年度结转那张**后面**
    assert _nos(db, dec)[-1] != year_end_before

    out = carry_forward_profit(db, book.id, dec, admin_user)
    assert out["renumbered"], "压紧号段应当把调整凭证与年度结转都挪过位置"

    dec = _period(db, dec)
    year_end = _year_end_voucher(db, dec)
    nos = _nos(db, dec)
    assert nos[-1] == year_end.voucher_no, (
        f"重做月末结转之后「结转本年利润」不在 12 月最后：{nos}"
        f"（它是 {year_end.voucher_no}）")
    # 新生成的月末结转凭证紧挨在它前面。
    assert set(out["vouchers"]) <= set(nos[:-1]), (out["vouchers"], nos)
    assert max(svc_organize.split_no(no)[1] for no in out["vouchers"]) + 1 == \
        svc_organize.split_no(year_end.voucher_no)[1], (
            f"月末结转与年度结转没有紧挨着：{out['vouchers']} / {year_end.voucher_no}")

    # 号段仍然连续、体检不判死（年度结转那张的挪位不能留下洞）。
    db.expire_all()
    rep = svc_organize.check_period(db, dec)
    assert rep["gaps"] == [], rep["gaps"]
    assert not rep["blocking"], rep["blocking"]


def test_整理凭证把年度结转排在月末结转之后(db, book, periods, subjects,
                                      admin_user, make_voucher):
    """用户点「整理凭证」重排时，年度结转也得排在月末结转**之后**。

    这条钉子钉的是 ``organize.carry_forward_rank`` 的分层：两张都是结转凭证，
    但「结转本年利润」是收尾的那一张。没有这一层的话，整理会按当前号排 ——
    谁在前谁就继续在前，年末那张可能被排到月末结转前面去。
    """
    dec = periods[12]
    # 故意造一个「反的」当前顺序：年度结转在前（记0001）、月末结转在后（记0002）。
    make_voucher("2026-12-31", dr=[("3103", 100, "结转本年利润")],
                 cr=[("310415", 100, "结转本年利润")],
                 source="CARRY_FORWARD", voucher_no="记0001",
                 remark="2026年 结转本年利润")
    make_voucher("2026-12-31", dr=[("5001", 100, "期间损益结转")],
                 cr=[("3103", 100, "期间损益结转")],
                 source="CARRY_FORWARD", voucher_no="记0002",
                 remark="2026-12 结转损益（收入类）")

    plan = svc_organize.plan_organize(
        db, book_id=book.id, period_id=dec.id, strategy="RENUM")[0]
    target = {c.old_no: c.new_no for c in plan.changes}
    assert target["记0001"] == "记0002", target   # 年度结转 → 挪到后面
    assert target["记0002"] == "记0001", target   # 月末结转 → 排到前面
