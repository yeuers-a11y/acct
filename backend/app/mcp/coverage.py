"""**数据覆盖度**：本次统计实际覆盖了多少张凭证与期间。

**为什么要有这一层。**

当工具返回「0」时，调用方需要区分「这个区间里确实一张凭证都没有（没有业务）」
与「区间里有凭证，但按当前科目/关键字筛选后没有命中」。所以涉及凭证统计的
工具会带上 ``coverage`` 块，标明区间内的总凭证张数、有凭证的期间数与期间总数。

**口径说明。**

在本系统的设计与实际使用中，凭证的「已记账 / 未记账」仅表示凭证是否已锁定
（能否直接修改或删除），在财务统计意义上完全等价。因此所有查询工具均统一纳入
全部凭证，不再区分已记账/未记账口径。

* ``vouchers`` —— 区间内的凭证总张数（按期间统计，不随科目/关键字过滤收窄）。
* ``periods_with_data`` / ``periods_total`` —— 有凭证的期间数 / 期间总数。
* ``completeness`` —— ``FULL``（区间内有凭证）/ ``NONE``（区间内一张凭证都没有）。
"""
from __future__ import annotations

from datetime import date
from typing import Optional, Sequence

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Period, Voucher

#: 区间内有凭证。
COMPLETENESS_FULL = "FULL"
#: 区间内一张凭证都没有。
COMPLETENESS_NONE = "NONE"


def voucher_coverage(db: Session, book_id: int,
                     periods: Sequence[Period], *,
                     date_from: Optional[date] = None,
                     date_to: Optional[date] = None,
                     ) -> dict:
    """这几个期间里，本次统计实际覆盖了多少张凭证。

    ``periods`` 是本次查询涉及的期间（可以跨年）。空列表 ⇒ 什么都没有，
    覆盖度是 ``NONE``。

    ``date_from`` / ``date_to`` 是**比期间更细的真实取数范围**
    （``search_vouchers`` 的日期区间可能切在某个月中间）。给了就按凭证
    日期再收一道，避免把区间外的凭证计入覆盖度。
    """
    if not periods:
        return {
            "vouchers": 0,
            "periods_with_data": 0,
            "periods_total": 0,
            "completeness": COMPLETENESS_NONE,
        }

    period_ids = [p.id for p in periods]
    scope = [Voucher.book_id == book_id, Voucher.period_id.in_(period_ids)]
    if date_from is not None:
        scope.append(Voucher.voucher_date >= date_from)
    if date_to is not None:
        scope.append(Voucher.voucher_date <= date_to)
    row = db.execute(
        select(
            func.count(Voucher.id),
            func.count(func.distinct(Voucher.period_id)),
        ).where(*scope)
    ).one()
    total_vouchers = int(row[0] or 0)
    periods_with_data = int(row[1] or 0)

    completeness = COMPLETENESS_NONE if total_vouchers == 0 else COMPLETENESS_FULL

    return {
        "vouchers": total_vouchers,
        "periods_with_data": periods_with_data,
        "periods_total": len(periods),
        "completeness": completeness,
    }


def coverage_note(coverage: dict) -> Optional[str]:
    """把覆盖度写成人话（一句话）。

    **只在区间完全无凭证时说话。** 有数据时不再赘述，避免稀释真正需要注意的提示。
    """
    if coverage.get("completeness") == COMPLETENESS_NONE:
        return ("本次统计的区间里一张凭证都没有 —— 这里的 0 是"
                "「没有业务」，不是「算错了」。")
    return None


__all__ = [
    "COMPLETENESS_FULL", "COMPLETENESS_NONE",
    "coverage_note", "voucher_coverage",
]
