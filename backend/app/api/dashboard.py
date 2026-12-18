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

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.accounting import dashboard as svc
from app.accounting.years import resolve_year
from app.api.schemas import YearInt
from app.core.accounting_years import ACCOUNTING_YEAR_MAX, ACCOUNTING_YEAR_MIN
from app.core.db import begin_repeatable_read, get_db
from app.core.deps import get_my_book
from app.core.money import MONEY_ROUNDING, money_str
from app.core.version_cache import book_version_stamp, cached_response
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
    value = ((current - base) / base * Decimal(100)).quantize(
        Decimal("0.01"), rounding=MONEY_ROUNDING)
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
            "share": (r["share"] * 100).quantize(
                Decimal("0.01"), rounding=MONEY_ROUNDING).__format__("f"),
        } for r in rows],
        # 有发生额的科目数、以及前 N 名之外那一截的合计。
        # 页面把它并成一条「其他（N 项）」—— 只列前六名而不说
        # 还有多少，读者会以为前六名就是全部。
        "count": data["count"],
        "rest": money_str(rest),
        # 尾巴那一截的占比：**按全量算**，跟前面几条同一把尺。
        # 不给的话「其他」那条只剩金额与条长，读者得自己拿总去除 ——
        # 而条长是按最大项归一的，跟占比不是一回事。
        "rest_share": ((rest / total) * 100).quantize(
            Decimal("0.01"), rounding=MONEY_ROUNDING).__format__("f") if total else "0.00",
        "total": money_str(total),
    }


def _parse_period(period: Optional[str]) -> Optional[tuple[int, int]]:
    """``2026-03`` → ``(2026, 3)``。

    给不出来的（空、格式不对、月份越界）一律 None —— 退回「最后一个有凭证的
    期间」，不报 400：工作台的这一屏只是看数，顶栏传什么它都能给一屏数，
    比一个红框更像正常工作。

    年度也走同一套账务边界；否则 ``10000-01`` 会被当成一个真的年度去查，
    工作台反而给出一张没有会计期间的空白页。
    """
    if not period:
        return None
    try:
        y, m = period.split("-")
        year, month = int(y), int(m)
    except (ValueError, AttributeError):
        return None
    if not (ACCOUNTING_YEAR_MIN <= year <= ACCOUNTING_YEAR_MAX):
        return None
    return (year, month) if 1 <= month <= 12 else None


def _span_label(year: int, first: int, last: int) -> str:
    """区间怎么写成人话：``2026年1-8月``（一个月时只写那个月）。

    写成这样是为了跟页面上其它地方一致 —— 「2026 年 1~8 月」在
    小字里空得多、也占地方。
    """
    return svc.span_label(year, list(range(first, last + 1)))


def _months_through(rows: list[dict], month: int) -> list[dict]:
    """把一串月度行截到 ``month`` 为止（含）。

    累计同比只比到选中月。不截的话，选 3 月看到的是「累计 1~3 月」对
    「上年同期 1~10 月」—— 两个百分比比的是两段长短不同的时间，
    却会被当成同一件事写进汇报。
    """
    return [r for r in rows if r["month"] <= month]


def _mom_base(months: list[dict], idx: int, prior: Optional[list[dict]] = None) -> Optional[dict]:
    """环比的基期：**本期内上一个有数的月份**。

    跳过没凭证的空档 —— 上个月一张凭证都没有时，拿 0 当基数算出来的是
    「-100%」，那个百分比比的不是同一件事。

    本期内一个都没有（``idx == 0``，也就是 1 月或这一年的第一个期间）时，
    落到**上一年最后一个月**：日历上它明明有上一期，12 月的账就在隔壁
    那一年里。只看本年的话，每年 1 月的环比永远是空的。

    ``prior`` 是上一年的逐月行（调用方按需取，取不到就传空）。
    """
    prev = next((m for m in reversed(months[:idx]) if m["has_vouchers"]), None)
    if prev is None and idx == 0:
        prev = next((m for m in reversed(prior or []) if m["has_vouchers"]), None)
    return prev


@router.get("")
def overview(book_id: int,
              book: Book = Depends(get_my_book),
              db: Session = Depends(get_db),
              year: Optional[YearInt] = Query(None),
              period: Optional[str] = Query(None),
              level: int = Query(2, ge=1, le=3),
              request: Request = None):
    """一屏看完：KPI、逐月收支、收入与费用构成、与上一年的同月对照。"""
    # 版本戳和后面几张图必须来自同一个数据库快照：否则并发提交可以落在
    # 两次查询之间，让同一屏的累计、构成和五年柱各来自不同时点。
    begin_repeatable_read(db)
    picked = _parse_period(period)
    stamp = book_version_stamp(db, book.id)
    cache_key = (
        book.id, book.name, book.company_name,
        picked, year if picked is None else None, level, stamp,
    )

    def _produce() -> dict:
        return _compute_overview(book, db, picked, year, level)

    return cached_response(
        "api_dashboard_overview",
        cache_key,
        _produce,
        request=request,
        verify_key=lambda: (
            book.id, book.name, book.company_name,
            picked, year if picked is None else None, level,
            book_version_stamp(db, book.id),
        ),
    )


def _compute_overview(
    book: Book,
    db: Session,
    picked: Optional[tuple[int, int]],
    year: Optional[int],
    level: int,
) -> dict:
    y = picked[0] if picked else resolve_year(db, book, year)
    ctx = svc._DashboardContext(db, book, list(range(y - 5, y + 1)))
    ctx.prefetch_vouchers_years([y, y - 1])

    all_months = svc.monthly_series(db, book, y, ctx=ctx)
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

    last_posted = max((i for i, m in enumerate(all_months) if m["has_vouchers"]),
                      default=len(all_months) - 1)
    months = all_months[:last_posted + 1]
    if last_posted + 1 < len(all_months):
        notes.append(
            f"{y} 年有 {len(all_months) - last_posted - 1} 个期间还没有凭证，"
            "未画在图上 —— 那几个月还没发生，不是「没有收入」。")

    tip = svc.period_of(db, book, y, picked[1], ctx=ctx) if picked else None
    if picked and tip is None:
        notes.append(f"{y} 年没有 {picked[1]} 月这个会计期间，"
                     "改按本年最后一个有凭证的期间给数。")
    if tip is None:
        tip = svc.latest_with_data(db, book, y, ctx=ctx)
    idx = next((i for i, m in enumerate(all_months)
                if tip and m["month"] == tip["month"]), len(all_months) - 1)
    cur = all_months[idx]
    has_data = cur["has_vouchers"]

    covered = next((m for m in reversed(all_months[:idx + 1]) if m["has_vouchers"]), None)
    end_month = covered["month"] if covered else cur["month"]

    prior = svc.monthly_series(db, book, y - 1, ctx=ctx) if idx == 0 else []
    prev = _mom_base(all_months, idx, prior)

    ytd_income = sum((m["income"] for m in all_months[:idx + 1]), ZERO)
    ytd_expense = sum((m["expense"] for m in all_months[:idx + 1]), ZERO)

    yoy = svc.year_over_year(db, book, y, ctx=ctx)
    yoy_cur = next((m for m in yoy["months"] if m["month"] == cur["month"]), None)

    yoy_gap = None
    common = _months_through(yoy["months"], cur["month"])
    contributing = [m for m in all_months[:idx + 1] if m["has_vouchers"]]
    common_basis = (f"{svc.span_label(y, [m['month'] for m in common])} 对 {y - 1}年同期"
                    if common else yoy["basis"])
    ytd_yoy = None
    if common and len(common) == len(contributing):
        c_income = sum((m["income"] for m in common), ZERO)
        c_expense = sum((m["expense"] for m in common), ZERO)
        p_income = sum((m["prev_income"] for m in common), ZERO)
        p_expense = sum((m["prev_expense"] for m in common), ZERO)
        ytd_yoy = {
            "basis": common_basis,
            "months": len(common),
            "income": _pct(c_income, p_income),
            "expense": _pct(c_expense, p_expense),
            "net": _net_change(c_income - c_expense, p_income - p_expense),
        }
    elif common:
        compared = {m["month"] for m in common}
        gap = [m["month"] for m in contributing if m["month"] not in compared]
        yoy_gap = f"同比缺 {svc.span_label(y - 1, gap)}"
        notes.append(
            f"累计同比不给：{svc.span_label(y - 1, gap)} 没有已记账凭证，"
            f"累计的 {len(contributing)} 个月凑不出同月数的上年对照。")

    kpi = {
        "period": cur["period"],
        "month": cur["month"],
        "has_vouchers": has_data,
        "income": money_str(cur["income"]),
        "expense": money_str(cur["expense"]),
        "net": money_str(cur["net"]),
        "ytd": {
            "income": money_str(ytd_income),
            "expense": money_str(ytd_expense),
            "net": money_str(ytd_income - ytd_expense),
            "through": covered["period"] if covered else cur["period"],
            "yoy": ytd_yoy,
            "yoy_gap": yoy_gap,
        },
        "mom": None if prev is None or not has_data else {
            "basis": f"{cur['period']} 对 {prev['period']}",
            "prev_period": prev["period"],
            "income": _pct(cur["income"], prev["income"]),
            "expense": _pct(cur["expense"], prev["expense"]),
            "net": _net_change(cur["net"], prev["net"]),
        },
        "yoy": None if yoy_cur is None or not has_data else {
            "basis": f"{cur['period']} 对 {yoy_cur['prev_period']}",
            "income": _pct(cur["income"], yoy_cur["prev_income"]),
            "expense": _pct(cur["expense"], yoy_cur["prev_expense"]),
            "net": _net_change(cur["net"], yoy_cur["prev_net"]),
        },
    }

    if not has_data:
        notes.append(f"{cur['period']} 还没有已记账凭证 —— 这一期的收支是**未知**，不是 0。")
    elif prev is None:
        notes.append("上一期没有有数的月份（含上一年 12 月），给不出环比。"
                     if idx == 0 else "上一期没有有数的月份，给不出环比。")
    if has_data and yoy_cur is None:
        notes.append(f"上一年（{y - 1}）没有可比的同期数据，给不出同比。")

    income_top = svc.breakdown(db, book, y, side="income", level=level, top=6,
                               through_month=end_month, ctx=ctx)
    expense_top = svc.breakdown(db, book, y, side="expense", level=level, top=6,
                                through_month=end_month, ctx=ctx)

    years_rows = svc.yearly_net(db, book, list(range(y - 5, y + 1)),
                                through_month=end_month, ctx=ctx)

    balance = None
    if tip is not None:
        bal_tip = tip
        if covered is not None and covered["month"] != cur["month"]:
            bal_tip = svc.period_of(db, book, y, covered["month"], ctx=ctx) or tip
        b = svc.balance_summary(db, book, y, bal_tip["period_obj"], ctx=ctx)
        balance = {
            "period": bal_tip["period"],
            "assets": money_str(b["assets"]),
            "liabilities": money_str(b["liabilities"]),
            "equity": money_str(b["equity"]),
            "unposted_pl": money_str(b["unposted_pl"]),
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
        } for r in years_rows],
        "years_net_through": end_month,
        "breakdown_period": _span_label(y, all_months[0]["month"], end_month),
        "balance": balance,
        "yoy": {
            "basis": common_basis,
            "months": [{
                "month": m["month"],
                "period": m["period"],
                "income": money_str(m["income"]),
                "expense": money_str(m["expense"]),
                "net": money_str(m["net"]),
                "prev_income": money_str(m["prev_income"]),
                "prev_expense": money_str(m["prev_expense"]),
                "prev_net": money_str(m["prev_net"]),
            } for m in common],
        },
        "income_breakdown": _breakdown(income_top),
        "expense_breakdown": _breakdown(expense_top),
        "notes": notes,
    }
