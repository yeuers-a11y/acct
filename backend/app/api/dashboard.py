"""工作台：账套经营数据的一屏汇总。

**只读。** 这一层不写任何账务数据 —— 它把已有的账簿引擎摆成一个
「一页看完」的形状：收支趋势、构成、对比。

**口径固定为「只看已记账」**（``include_unposted=False``）。与账簿接口、
余额表、打印、导出同一口径 —— 工作台看的是账上已经认的数。
MCP 那侧默认含未记账，那是 MCP 的口径，不往这边搬。

口径写在返回体的 ``caliber`` 里随数一起给 —— 看板上的数会被截图转发，
脱离口径的数过两天没人说得清。

返回的金额**一律是两位小数的字符串**（``money_str``）—— 与账簿接口、
报表渲染同一套出口，理由见 ``api/ledger.py`` 的 ``_money`` 注释：
FastAPI 的 decimal_encoder 会把 18 位整数转成 float，屏幕与文件对不上。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.accounting import dashboard as svc
from app.accounting.years import resolve_year
from app.core.db import get_db
from app.core.deps import get_my_book
from app.core.money import money_str
from app.models import Book

router = APIRouter(prefix="/api/books/{book_id}/dashboard", tags=["工作台"])

ZERO = Decimal("0")

#: 出参里说明口径的那一句话。**跟数一起给**，而不是写在文档里 ——
#: 看板上的数会被截图转发，脱离口径的数过两天就没人说得清了。
CALIBER = "已记账凭证（POSTED）；损益取数排除结转凭证；金额单位元"


def _pct(current: Decimal, base: Decimal) -> Optional[str]:
    """变化百分比。**用 Decimal 算** —— 浮点会算出 13.999999999999998
    这种数，念出来就是错的。

    基数为 0 时给 None（而不是 0 或 100）：「从 0 涨到 8 万」没有百分比，
    硬给一个数就是把「不可比」说成「没变」。
    """
    if base == ZERO:
        return None
    value = ((current - base) / base * Decimal(100)).quantize(Decimal("0.01"))
    return f"{value:f}"


def _net_change(current: Decimal, base: Decimal) -> Optional[dict]:
    """净额的期间对比：**负数基期不给百分比**，改用文字。

    从亏损 1 万变成盈利 1 万，百分比是 ``(10000 − (−10000)) / (−10000)``
    = −200%。算术没错，方向是反的 —— 念出来是「暴跌两倍」，
    实际是扭亏。一个亏了钱的公司看到这个数会以为自己更糟了。

    所以基期为负时只给方向词。返回 ``{"text", "dir"}``，``dir`` 是
    1 变好 / -1 变差（前端的红涨绿跌按它着色）。
    """
    if base == ZERO:
        return None
    if base < ZERO:
        if current > ZERO:
            return {"text": "由亏转盈", "dir": 1}
        if current < base:
            return {"text": "亏损扩大", "dir": -1}
        return {"text": "亏损收窄", "dir": 1}
    if current < ZERO:
        return {"text": "由盈转亏", "dir": -1}
    pct = _pct(current, base)
    if pct is None:
        return None
    return {"text": f"{pct}%", "dir": 1 if current > base else -1 if current < base else 0}


def _row(row: dict) -> dict:
    """一行月度数据 → 出参形状。金额转两位小数字符串。"""
    return {
        "period": row["period"],
        "month": row["month"],
        "income": money_str(row["income"]),
        "expense": money_str(row["expense"]),
        "net": money_str(row["net"]),
        # 这一期有没有凭证。前端靠它把「一张凭证都没有」画成**空档**，
        # 而不是画成一个 0 的点 —— 一条线从 30 万直插到 0，
        # 读者读到的是「生意垮了」。
        "has_vouchers": bool(row.get("has_vouchers")),
    }


def _breakdown(data: dict) -> dict:
    rows = data["items"]
    total = data["total"]
    listed = sum((r["amount"] for r in rows), ZERO)
    rest = total - listed
    return {
        "items": [{
            "code": r["code"],
            "name": r["name"],
            "amount": money_str(r["amount"]),
            # 占比给百分比字符串（两位小数），前端不再自己算 ——
            # 占比是口径的一部分，不该由展示层推。
            "share": (r["share"] * 100).quantize(Decimal("0.01")).__format__("f"),
        } for r in rows],
        # 有发生额的科目数、以及前 N 名之外那一截的合计。
        # 页面把它并成一条「其他（N 项）」—— 只列前六名而不说
        # 还有多少，读者会以为前六名就是全部。
        "count": data["count"],
        "rest": money_str(rest),
        # 尾巴那一截的占比：**按全量算**，跟前面几条同一把尺。
        # 不给的话「其他」那条只剩金额与条长，读者得自己拿总去除 ——
        # 而条长是按最大项归一的，跟占比不是一回事。
        "rest_share": ((rest / total) * 100).quantize(Decimal("0.01")).__format__("f") if total else "0.00",
        "total": money_str(total),
    }


@router.get("")
def overview(book_id: int,
              book: Book = Depends(get_my_book),
              db: Session = Depends(get_db),
              year: Optional[int] = Query(None),
              level: int = Query(2, ge=1, le=3)) -> dict:
    """一屏看完：KPI、逐月收支、收入与费用构成、与上一年的同月对照。

    ``year`` 不传时取**这个账套当前在记的那一年**（不是服务器日历年 ——
    系统的会计年度是账套的属性，见 ``accounting.years.resolve_year``）。

    ``level`` 是构成的**科目层级**：1 是「管理费用 / 主营业务收入」这种
    粗口径，2 能拆到「物业成本 / 职工薪酬」乃至「星创空间 / 星悦荟商业」
    这种业务维度。默认 2 —— 一级往往只有一项占九成，看不出构成。
    """
    y = resolve_year(db, book, year)

    all_months = svc.monthly_series(db, book, y)
    notes: list[str] = []

    if not all_months:
        return {
            "book": {"id": book.id, "name": book.name,
                     "company_name": book.company_name},
            "year": y,
            "caliber": CALIBER,
            "months": [],
            "kpi": None,
            "yoy": {"basis": f"该账套 {y} 年没有会计期间", "months": []},
            "income_breakdown": [],
            "expense_breakdown": [],
            "notes": [f"该账套没有 {y} 年的会计期间 —— 这一年的收支是**未知**，不是 0。"],
        }

    # **末尾还没录账的期间不摆出来。** 账套 2026 年开好了 12 个月，
    # 但凭证只记到 10 月：11、12 月画出来是两根掉到 0 的线，
    # 读起来像「两个月没生意」。它们是**还没发生**，不是「没有」。
    #
    # 中间没凭证的月份**保留**（那是真的过去、真的没业务），
    # 由 ``has_vouchers`` 标志让前端画成空档。
    last_posted = max((i for i, m in enumerate(all_months) if m["has_vouchers"]),
                      default=len(all_months) - 1)
    months = all_months[:last_posted + 1]
    if last_posted + 1 < len(all_months):
        notes.append(
            f"{y} 年有 {len(all_months) - last_posted - 1} 个期间还没有凭证，"
            "未画在图上 —— 那几个月还没发生，不是「没有收入」。")

    # 「本期」= 本年**最后一个有凭证**的月份，而不是日历上的最后
    # 一个期间。末期还没结账、凭证没录时，拿它当本期，KPI 上是一排 0，
    # 看着像这门生意垮了。
    latest = svc.latest_with_data(db, book, y)
    idx = next((i for i, m in enumerate(months)
                if latest and m["period"] == latest["period"]), len(months) - 1)
    cur = months[idx]

    # 环比的基数：**上一个有数的月份**（跳过没凭证的空档）。
    # 上个月一张凭证都没有时，拿 0 当基数算出来的是「-100%」——
    # 那个百分比比的不是同一件事。
    prev = next((m for m in reversed(months[:idx]) if m["has_vouchers"]), None)

    ytd_income = sum((m["income"] for m in months[:idx + 1]), ZERO)
    ytd_expense = sum((m["expense"] for m in months[:idx + 1]), ZERO)

    yoy = svc.year_over_year(db, book, y)
    yoy_cur = next((m for m in yoy["months"] if m["month"] == cur["month"]), None)

    # 累计的对照只能是**上年同期累计** —— 累计值没有「环比」：
    # 它的上一期（上个月的累计）减出来正好是本月发生额，比的是同一件事。
    #
    # 而且必须**同口径**：只累加两年都有数的月份。上年只记到 9 月时，
    # 拿本年 1~10 月的累计去比上年 1~9 月的累计，那个百分比比的是
    # 两段长短不同的时间，却会被当成「涨了/跌了」直接写进汇报。
    common = yoy["months"]
    ytd_yoy = None
    if common:
        c_income = sum((m["income"] for m in common), ZERO)
        c_expense = sum((m["expense"] for m in common), ZERO)
        p_income = sum((m["prev_income"] for m in common), ZERO)
        p_expense = sum((m["prev_expense"] for m in common), ZERO)
        ytd_yoy = {
            "basis": yoy["basis"],
            "months": len(common),
            "income": _pct(c_income, p_income),
            "expense": _pct(c_expense, p_expense),
            "net": _net_change(c_income - c_expense, p_income - p_expense),
        }
        if len(common) < idx + 1:
            notes.append(
                f"累计同比只比了 {len(common)} 个月：{y - 1} 年缺 "
                f"{idx + 1 - len(common)} 个月的数据，两个累计覆盖的月份一样长才可比。")

    kpi = {
        "period": cur["period"],
        "month": cur["month"],
        "income": money_str(cur["income"]),
        "expense": money_str(cur["expense"]),
        "net": money_str(cur["net"]),
        "ytd": {
            "income": money_str(ytd_income),
            "expense": money_str(ytd_expense),
            "net": money_str(ytd_income - ytd_expense),
            # 本年累计对上年同期累计。基数为 0 或上年没有可比月份时是 None。
            "yoy": ytd_yoy,
        },
        # 环比：与本年上一期比
        "mom": None if prev is None else {
            "basis": f"{cur['period']} 对 {prev['period']}",
            "income": _pct(cur["income"], prev["income"]),
            "expense": _pct(cur["expense"], prev["expense"]),
            # 净额上一个期间为负时不给百分比（方向会反），给方向词。
            "net": _net_change(cur["net"], prev["net"]),
        },
        # 同比：与上一年**同月**比（不是上一期）
        "yoy": None if yoy_cur is None else {
            "basis": f"{cur['period']} 对 {yoy_cur['prev_period']}",
            "income": _pct(cur["income"], yoy_cur["prev_income"]),
            "expense": _pct(cur["expense"], yoy_cur["prev_expense"]),
            "net": _net_change(cur["net"], yoy_cur["prev_net"]),
        },
    }

    if prev is None:
        notes.append("本年只有一个有数的期间，给不出环比。")
    if yoy_cur is None:
        notes.append(f"上一年（{y - 1}）没有可比的同月数据，给不出同比。")

    # 构成：取哪一层由 ``level`` 决定。一级往往只有一项占九成
    # （费用里 99% 是管理费用），二级才看得出「钱花在哪」。
    income_top = svc.breakdown(db, book, y, side="income", level=level, top=6)
    expense_top = svc.breakdown(db, book, y, side="expense", level=level, top=6)

    # 近五年的净额（Hero 卡里的迷你柱）：看「这几年什么时候开始转盈的」。
    # 只统计到所选年度为止 —— 未来的年份没有数据，画出来是一排 0。
    years_net = svc.yearly_net(db, book, list(range(y - 4, y + 1)))

    # 期末资产负债：取「本期」（最后一个有数的期间）的期末，与余额表同一口径。
    balance = None
    if latest is not None:
        # 期间对象由 svc 一并带回来（它本来就是按账套查出来的），
        # 这里不按 id 再取一次 —— 那条写法不带账套约束，要单独核归属。
        b = svc.balance_summary(db, book, y, latest["period_obj"])
        balance = {
            "period": latest["period"],
            "assets": money_str(b["assets"]),
            "liabilities": money_str(b["liabilities"]),
            # 已结转的权益
            "equity": money_str(b["equity"]),
            # 含未记账的未结转损益（未记账凭证不参与结转）
            "unposted_pl": money_str(b["unposted_pl"]),
            # 能拿去和资产对的那个权益：已结转 + 未结转
            "equity_total": money_str(b["equity_total"]),
            "balanced": b["balanced"],
        }

    return {
        "book": {"id": book.id, "name": book.name,
                 "company_name": book.company_name},
        "year": y,
        "caliber": CALIBER,
        "months": [_row(m) for m in months],
        "kpi": kpi,
        "years_net": [{
            "year": r["year"],
            "net": money_str(r["net"]),
            "income": money_str(r["income"]),
            "expense": money_str(r["expense"]),
        } for r in years_net],
        "balance": balance,
        "yoy": {
            "basis": yoy["basis"],
            "months": [{
                "month": m["month"],
                "period": m["period"],
                "income": money_str(m["income"]),
                "expense": money_str(m["expense"]),
                "net": money_str(m["net"]),
                "prev_income": money_str(m["prev_income"]),
                "prev_expense": money_str(m["prev_expense"]),
                "prev_net": money_str(m["prev_net"]),
            } for m in yoy["months"]],
        },
        "income_breakdown": _breakdown(income_top),
        "expense_breakdown": _breakdown(expense_top),
        "notes": notes,
    }
