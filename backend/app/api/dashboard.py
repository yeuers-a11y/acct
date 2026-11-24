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


def _parse_period(period: Optional[str]) -> Optional[tuple[int, int]]:
    """``2026-03`` → ``(2026, 3)``。

    给不出来的（空、格式不对、月份越界）一律 None —— 退回「最后一个有凭证的
    期间」，不报 400：工作台的这一屏只是看数，顶栏传什么它都能给一屏数，
    比一个红框更像正常工作。
    """
    if not period:
        return None
    try:
        y, m = period.split("-")
        year, month = int(y), int(m)
    except (ValueError, AttributeError):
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
              year: Optional[int] = Query(None),
              period: Optional[str] = Query(None),
              level: int = Query(2, ge=1, le=3)) -> dict:
    """一屏看完：KPI、逐月收支、收入与费用构成、与上一年的同月对照。

    ``year`` 不传时取**这个账套当前在记的那一年**（不是服务器日历年 ——
    系统的会计年度是账套的属性，见 ``accounting.years.resolve_year``）。

    ``period``（``YYYY-MM``）是**顶栏选中的月份**，决定这一屏的「本期」：
    累计、构成、期末都截到它，环比与同比比的是它。不传时取本年最后一个
    有凭证的期间（看板打开时的默认视图）。

    **逐月趋势、利润柱与数据表永远是整年**，不受它影响 —— 那是形状，
    不是某一期的数。把趋势图也截断，就看不到全年走势了。

    ``level`` 是构成的**科目层级**：1 是「管理费用 / 主营业务收入」这种
    粗口径，2 能拆到「物业成本 / 职工薪酬」乃至「星创空间 / 星悦荟商业」
    这种业务维度。默认 2 —— 一级往往只有一项占九成，看不出构成。
    """
    picked = _parse_period(period)
    y = picked[0] if picked else resolve_year(db, book, year)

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

    # **「本期」由顶栏选中的月份决定**，没选时才是「本年最后一个有凭证的
    # 月份」。后者是不选时的兜底：末期还没结账、凭证没录时，拿它当本期，
    # KPI 上是一排 0，看着像这门生意垮了。
    #
    # 索引取在 ``all_months`` 上而不是 ``months`` 上：末尾还没录账的期间
    # 不在 ``months`` 里，但用户**可以选中它** —— 那时要给出这个月的数
    # （多半是 0），而不是悄悄换回上一个月，让顶栏写着 11 月、卡片写着 10 月。
    tip = svc.period_of(db, book, y, picked[1]) if picked else None
    if picked and tip is None:
        notes.append(f"{y} 年没有 {picked[1]} 月这个会计期间，"
                     "改按本年最后一个有凭证的期间给数。")
    if tip is None:
        tip = svc.latest_with_data(db, book, y)
    idx = next((i for i, m in enumerate(all_months)
                if tip and m["month"] == tip["month"]), len(all_months) - 1)
    cur = all_months[idx]
    has_data = cur["has_vouchers"]

    # **实际有数的那个月。** 选中月可能还没录凭证 —— 那时累积只到前一个
    # 有数的月，而卡片上不能写「截至选中的那个月」：那个月的数根本没参与
    # 计算，写上去就是把没覆盖的区间说成覆盖了。
    covered = next((m for m in reversed(all_months[:idx + 1]) if m["has_vouchers"]), None)
    end_month = covered["month"] if covered else cur["month"]

    # 环比的基数：本期内上一个有数的月份；1 月落到上一年 12 月。
    prior = svc.monthly_series(db, book, y - 1) if idx == 0 else []
    prev = _mom_base(all_months, idx, prior)

    ytd_income = sum((m["income"] for m in all_months[:idx + 1]), ZERO)
    ytd_expense = sum((m["expense"] for m in all_months[:idx + 1]), ZERO)

    yoy = svc.year_over_year(db, book, y)
    yoy_cur = next((m for m in yoy["months"] if m["month"] == cur["month"]), None)

    # 累计的对照只能是**上年同期累计** —— 累计值没有「环比」：
    # 它的上一期（上个月的累计）减出来正好是本月发生额，比的是同一件事。
    #
    # 而且必须**同口径**：只累加两年都有数、且**在选中月之前**的月份。
    # 不截到选中月的话，累计是「1~3 月」、同比是「1~10 月」，两个百分比
    # 比的是两段长短不同的时间，却会被当成同一件事直接写进汇报。
    #
    # **还要同月数**：基期只能取两年都有数的月份，上年缺一个月，可比的
    # 就少一个月。那种百分比不能挂在累计金额旁边 —— 5,000 的累计配一个
    # 「4,000 对 4,000」的同比，读者只会当成 5,000 的同比。宁可不给，
    # 把缺哪个月说出来。
    yoy_gap = None
    common = _months_through(yoy["months"], cur["month"])
    contributing = [m for m in all_months[:idx + 1] if m["has_vouchers"]]
    # 同一个响应里**只能有一个同比区间**：顶层那份同期的序列也截到选中月，
    # 否则 kpi 里写「1-3 月」、顶层写「1-10 月」，读哪个都对不上。
    common_basis = (f"{svc.span_label(y, [m['month'] for m in common])} 对 {y - 1}年同期"
                    if common else yoy["basis"])
    ytd_yoy = None
    if common and len(common) == len(contributing):
        c_income = sum((m["income"] for m in common), ZERO)
        c_expense = sum((m["expense"] for m in common), ZERO)
        p_income = sum((m["prev_income"] for m in common), ZERO)
        p_expense = sum((m["prev_expense"] for m in common), ZERO)
        ytd_yoy = {
            # 区间要跟着一起说：写「1-10 月」而数只到 3 月，是最难发现的那种错。
            # 同期的月份可能跳号，所以按实际比过的月份写，不是首尾拼区间。
            "basis": common_basis,
            "months": len(common),
            "income": _pct(c_income, p_income),
            "expense": _pct(c_expense, p_expense),
            "net": _net_change(c_income - c_expense, p_income - p_expense),
        }
    elif common:
        # 只描述「有对照但月数不够」这种。上年整个没有可比月份时，
        # 下面那条「没有可比的同期数据」已经说清楚了，不再重复一遍。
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
            # **累计实际覆盖到哪个月**。选中月还没录凭证时，这里是它前面
            # 那个有数的月 —— 卡片上的「截至」用它，不用 ``period``。
            "through": covered["period"] if covered else cur["period"],
            # 本年累计对上年同期累计。基数为 0 或上年没有可比月份时是 None。
            "yoy": ytd_yoy,
            # 有数但给不出同比时，**为什么**。页面不渲染 notes，卡片上要有一句。
            "yoy_gap": yoy_gap,
        },
        # 环比：与本年上一期比。**这一期没凭证就没有环比** —— 0 对上一个
        # 月算出来是 -100%，那不是「掉了」，是「还没录」。
        "mom": None if prev is None or not has_data else {
            "basis": f"{cur['period']} 对 {prev['period']}",
            # 基期的期间号单给一份：卡片上要把「环比的是哪个月」写出来，
            # 让人从 basis 那串字里切出来是在展示层解口径。
            "prev_period": prev["period"],
            "income": _pct(cur["income"], prev["income"]),
            "expense": _pct(cur["expense"], prev["expense"]),
            # 净额上一个期间为负时不给百分比（方向会反），给方向词。
            "net": _net_change(cur["net"], prev["net"]),
        },
        # 同比：与上一年**同期**比（不是上一期）
        "yoy": None if yoy_cur is None or not has_data else {
            "basis": f"{cur['period']} 对 {yoy_cur['prev_period']}",
            "income": _pct(cur["income"], yoy_cur["prev_income"]),
            "expense": _pct(cur["expense"], yoy_cur["prev_expense"]),
            "net": _net_change(cur["net"], yoy_cur["prev_net"]),
        },
    }

    if not has_data:
        # 「没有已记账凭证」而不是「没有凭证」：录了还没记账的凭证也走到这里，
        # 说成没有凭证，用户会以为录入丢了。
        notes.append(f"{cur['period']} 还没有已记账凭证 —— 这一期的收支是**未知**，不是 0。")
    elif prev is None:
        # 只有 1 月（本年第一个期间）才去上一年 12 月取基期，这里照实说。
        notes.append("上一期没有有数的月份（含上一年 12 月），给不出环比。"
                     if idx == 0 else "上一期没有有数的月份，给不出环比。")
    if has_data and yoy_cur is None:
        notes.append(f"上一年（{y - 1}）没有可比的同期数据，给不出同比。")

    # 构成：取哪一层由 ``level`` 决定。一级往往只有一项占九成
    # （费用里 99% 是管理费用），二级才看得出「钱花在哪」。
    # 区间与上面的累计一致 —— 截到选中月。
    income_top = svc.breakdown(db, book, y, side="income", level=level, top=6,
                               through_month=end_month)
    expense_top = svc.breakdown(db, book, y, side="expense", level=level, top=6,
                                through_month=end_month)

    # 近五年的净额（Hero 卡里的迷你柱）：看「这几年什么时候开始转盈的」。
    # 只统计到所选年度为止 —— 未来的年份没有数据，画出来是一排 0。
    # **每一年都截到同一个月**（实际有数的那个月）：本年只有前几个月、
    # 往年是整年的话，那排柱子比的是「3 个月 vs 12 个月」，看着像今年垮了。
    years_net = svc.yearly_net(db, book, list(range(y - 4, y + 1)),
                               through_month=end_month)
    years_rows = years_net["rows"]

    # 期末资产负债：取**本期实际记到的那个月**的期末，与余额表同一口径。
    #
    # 选中月还没记账时取它前面那个有数的月 —— 11 月一张凭证都没有，
    # 写「2026-11 期末」等于说这个月结过账了，而余额一分钱没动。
    # 金额本身两种取法一样（没发生额，余额不变），错的是那句话。
    balance = None
    if tip is not None:
        bal_tip = tip
        if covered is not None and covered["month"] != cur["month"]:
            # 期间对象由 svc 一并带回来（它本来就是按账套查出来的），
            # 这里不按 id 再取一次 —— 那条写法不带账套约束，要单独核归属。
            bal_tip = svc.period_of(db, book, y, covered["month"]) or tip
        b = svc.balance_summary(db, book, y, bal_tip["period_obj"])
        balance = {
            "period": bal_tip["period"],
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
        } for r in years_rows],
        # 迷你柱**实际比的月份区间**：各年都截到这个月末。选中月还没录凭证
        # 时它是前面那个有数的月 —— 图注照它写，才不会说「1-11 月」而实际
        # 只算到 10 月。
        "years_net_through": end_month,
        # **各年都从哪个月开始算**：账套首年从启用月起，图注要照它写，
        # 不能一律写「1-N 月」。
        "years_net_from": years_net["from_month"],
        # 收入/费用构成算的是哪一段：与累计同一个区间（年初到有数的那个月）。
        # 两个字幕不写区间的话，读者只能猜它是本月还是全年。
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
