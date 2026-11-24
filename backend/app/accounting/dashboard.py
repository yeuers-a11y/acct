"""工作台的账务取数：按月收支、科目构成、与上一年的同期比较。

**这一层只管「数是什么」，不管「数怎么显示」。** 显示口径（金额排版、
坐标、颜色）全在前端；前端**不做任何口径计算** —— 同一个数在看板、
在报表页、在导出的 Excel 里必须是同一个数，各处各算一次就会漂。

**口径三条，写在这里免得各处重复解释：**

1. **只看已记账**（``include_unposted=False``）。与账簿接口、余额表、
   打印与导出同一口径；MCP 那侧默认含未记账，那是 MCP 的口径，
   不往这边搬。工作台看的是**账上已经认的数**，不是「打算认的数」。
2. **报表口径**（``LedgerEngine.for_report``）：损益**排除结转凭证**。
   不排除的话，月度结转之后损益类本期净额恒为 0，图上是一条死平的线。
3. **金额出口是两位小数的字符串**（``money_str``）。不是 float、不是裸
   Decimal —— 见 ``api/ledger.py`` 的 ``_money`` 注释：FastAPI 的
   decimal_encoder 会把 18 位整数变成 float，屏幕与文件就对不上了。

**依赖方向**是 ``api → accounting → ledger → models``（与 ``api/subjects.py``
同一条链）。**不 import ``app.mcp.*``** —— MCP 是这套数据的消费者，
从它那里 import 是反向依赖；该抄的是规则，不是代码。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounting.years import subjects_of
from app.ledger.engine import LedgerEngine, orient
from app.ledger.queries import balance_sheet_of_accounts
from app.models import Book, Period, Subject, Voucher

ZERO = Decimal("0")

#: 参与损益汇总的科目类别。
#:
#: **只有 PROFIT。** 分类表里另有 COST（成本），但本项目的实际科目表里
#: 没有成本类科目 —— 主营业务成本（5401）在本仓里也是 PROFIT/DEBIT。
#: 若哪天真的用上了成本类，口径要重画：成本是费用的一部分还是另一类，
#: 不能想当然（见 ``_split_totals`` 里「只统计 PROFIT」那句）。
PL_CATEGORIES = ("PROFIT",)


def span_label(year: int, months: list[int]) -> str:
    """这些月份怎么写成人话：连续写区间，跳号逐个列出来。

    同期的月份可能**中间跳号**（上年那个月没凭证就不比），写成「1-5 月」
    会让人以为 5 个月都比了，实际只比了 3 个。
    """
    if not months:
        return f"{year}年"
    first, last = months[0], months[-1]
    if len(months) == last - first + 1:
        return f"{year}年{first}月" if first == last else f"{year}年{first}-{last}月"
    return f"{year}年" + "、".join(f"{m}月" for m in months)


def _periods_of_year(db: Session, book_id: int, year: int) -> list[Period]:
    """某一会计年度实际存在的期间，按顺序排。"""
    return list(db.scalars(
        select(Period)
        .where(Period.book_id == book_id, Period.year == year)
        .order_by(Period.ord)
    ).all())


def _leaf_subjects(db: Session, book_id: int, year: int,
                   categories=PL_CATEGORIES) -> list[Subject]:
    """参与汇总的**末级**科目。

    **只取末级**：凭证分录只允许挂末级科目（写路径的末级关口），
    而账簿引擎会把发生额**上卷**到各级父科目。所以「末级相加」等于
    「父科目的引擎值」—— 与利润表模板取到的是同一个数。反过来把父级与
    末级一起加，同一笔钱算两遍，而且两遍的数都「像那么回事」。

    末级的判据用 ``parent_id``（谁是谁的父），不是 ``is_leaf`` 字段 ——
    引擎的上卷也按 ``parent_id`` 走，两边用同一套判据才不会分叉。
    """
    subjects = subjects_of(db, book_id, year)
    child_ids = {s.parent_id for s in subjects if s.parent_id is not None}
    return [s for s in subjects
            if (s.category or "") in categories and s.id not in child_ids]


def _split_totals(subjects: list[Subject],
                  moves: dict[int, tuple[Decimal, Decimal]],
                  ) -> tuple[Decimal, Decimal]:
    """把区间发生额拆成「收入 / 费用」两方。

    **方向判据**（``subject.direction == "CREDIT"`` ⇒ 收入）取自
    ``ledger.engine.orient``，与 ``reports/evaluate.py``、``mcp/caliber.py``
    是同一份规则。判错一次收入和费用就**互换**了，而数字看着仍然合理。

    返回：``(收入合计, 费用合计)``。
    """
    income = ZERO
    expense = ZERO
    for s in subjects:
        dr, cr = moves.get(s.id, (ZERO, ZERO))
        value = orient(dr - cr, credit_natural=(s.direction == "CREDIT"))
        if s.direction == "CREDIT":
            income += value
        else:
            expense += value
    return income, expense


def monthly_series(db: Session, book: Book, year: int) -> list[dict]:
    """某一会计年度的**逐月收支**。

    返回按月排好的一列，每项含 ``period`` / ``month`` / ``income`` /
    ``expense`` / ``net``（后三个是 ``Decimal``）与 ``posted``。

    **只有实际存在的期间才在列** —— 账套 2024 年 3 月启用的话，
    1 月与 2 月**不存在**，画出来是「这两个月收了 0」，而真相是
    「这两个月不在账里」。前者会让同比与环比全错。

    ``has_vouchers`` 标出**这一期有没有凭证**。它是 0 时，收入费用多半
    是 0 —— 但那是「这个月还没记」或「这个月一张凭证都没有」，**不是**
    「业务归零」。图上这两种不能画成同一个点：一条线从 30 万直插到 0，
    读者读到的是「生意垮了」，而真相可能只是还没录凭证。

    **先预热整年再逐月切片**（见下）：引擎按「科目范围 + 上界」记忆化，
    先把整年的聚合查回来，后面的逐月切片就都是缓存命中，不再发 SQL。
    """
    periods = _periods_of_year(db, book.id, year)
    if not periods:
        return []
    subjects = _leaf_subjects(db, book.id, year)
    ids = [s.id for s in subjects]
    eng = LedgerEngine.for_report(db, book.id, False)
    if ids:
        eng.range_movements(ids, periods[0].ord, periods[-1].ord)
    with_vouchers = _periods_with_vouchers(db, book, [p.id for p in periods])
    out: list[dict] = []
    for p in periods:
        moves = eng.range_movements(ids, p.ord, p.ord) if ids else {}
        income, expense = _split_totals(subjects, moves)
        out.append({
            "period": p.code,
            "month": p.month,
            "income": income,
            "expense": expense,
            "net": income - expense,
            "has_vouchers": p.id in with_vouchers,
        })
    return out


def _periods_with_vouchers(db: Session, book: Book,
                            period_ids: list[int]) -> set[int]:
    """这些期间里，哪几个**有已记账凭证**。"""
    if not period_ids:
        return set()
    return set(db.scalars(
        select(Voucher.period_id).where(
            Voucher.book_id == book.id,
            Voucher.status == "POSTED",
            Voucher.period_id.in_(period_ids),
        )
    ).all())


def breakdown(db: Session, book: Book, year: int, *,
              side: str, level: int = 1, top: int = 6,
              through_month: Optional[int] = None) -> dict:
    """收入或费用**按科目**的构成（年度累计）。

    ``side='income'`` 取自然方向为贷的科目，``'expense'`` 取借的。

    ``through_month`` 把累计截到某个月末 —— 看的是「1 月到 X 月」的构成，
    与同一屏上的累计 KPI 是同一段区间。不传时取整年。

    **取哪一级由 ``level`` 决定**：一级是「管理费用 / 主营业务收入」这种
    粗口径；二级能拆到「物业成本 / 职工薪酬 / 折旧」甚至「星创空间 /
    星悦荟商业」这种业务维度。父科目的数由引擎上卷给出，**不要**再把
    子科目加起来 —— 那笔钱会被算两遍。

    返回 ``{"items": [...最多 top 条], "count": 有发生额的科目数,
    "total": 合计}``。

    **``count`` 与被截掉的那一截要一起给。** 只给前六名的话，读者会以为
    前六名就是全部 —— 排第六之后的科目不是不存在，是没被列出来。
    页面把尾巴并成一条「其他（N 项）」，占比按全量算。

    ``share`` 按**全量**算（不是前六名内部的比例）：前六名占八成还是
    占六成，读者要的是这个。
    """
    periods = _periods_of_year(db, book.id, year)
    if not periods:
        return {"items": [], "count": 0, "total": ZERO}
    all_subjects = subjects_of(db, book.id, year)
    wanted = [s for s in all_subjects
              if (s.category or "") in PL_CATEGORIES
              and s.level == level
              and ((s.direction == "CREDIT") == (side == "income"))]
    if not wanted:
        return {"items": [], "count": 0, "total": ZERO}
    eng = LedgerEngine.for_report(db, book.id, False)
    end = periods[-1]
    if through_month is not None:
        # 选中月不是这一年的期间时（不该发生：顶栏的月份来自期间列表）
        # 退回整年，而不是把累计截到空 —— 空区间的构成是「什么都没有」，
        # 那会被读成「这个月一笔支出都没有」。
        end = next((p for p in periods if p.month == through_month), end)
    moves = eng.range_movements([s.id for s in wanted], periods[0].ord, end.ord)
    rows = []
    for s in wanted:
        dr, cr = moves.get(s.id, (ZERO, ZERO))
        value = orient(dr - cr, credit_natural=(s.direction == "CREDIT"))
        if value == ZERO:
            continue
        rows.append({
            "subject_id": s.id,
            "code": s.code,
            "name": s.name,
            "amount": value,
        })
    rows.sort(key=lambda r: r["amount"], reverse=True)
    total = sum((r["amount"] for r in rows), ZERO)
    for r in rows:
        r["share"] = (r["amount"] / total) if total else ZERO
    return {"items": rows[:top], "count": len(rows), "total": total}


def year_over_year(db: Session, book: Book, year: int) -> dict:
    """与**上一年同期**的对照。

    **只比两年都有数、且本年确实有数的月份。** 上一年 12 个月都有数、
    本年只记到 9 月时，拿整年比整年得到的是「9 个月比 12 个月」——
    那个百分比会被直接写进汇报，而它比的不是同一件事。上一年缺月份时，
    宁可少比几个月，也不拿不等长的两段凑一个百分比。

    本年那两个月「有账但没数」也算**没数**（``posted`` 为 0）——
    一张凭证都没有的月份，发生的额是 0，拿 0 去同比就是「-100%」，
    而真相是那个月根本没录。

    上一年用**它自己那一年的科目表**：科目 id 跨年不通用（迁移 0032），
    拿本年的 id 去查上年的分录只会静默返回 0。

    返回 ``{"months": [...], "basis": "…"}``；上一年没有可比月份时
    ``months`` 为空、``basis`` 说明原因。
    """
    current = monthly_series(db, book, year)
    previous = monthly_series(db, book, year - 1)
    # 本年有数的月份：这一期有凭证。
    cur_months = {row["month"] for row in current if row.get("has_vouchers")}
    prev_by_month = {row["month"]: row for row in previous if row.get("has_vouchers")}
    months: list[dict] = []
    for row in current:
        if row["month"] not in cur_months:
            continue
        prev = prev_by_month.get(row["month"])
        if prev is None:
            continue
        months.append({
            "month": row["month"],
            "period": row["period"],
            "prev_period": prev["period"],
            "income": row["income"],
            "expense": row["expense"],
            "net": row["net"],
            "prev_income": prev["income"],
            "prev_expense": prev["expense"],
            "prev_net": prev["net"],
        })
    if not previous:
        basis = f"{year - 1} 年在本账套没有会计期间，无法计算同比"
    elif not months:
        basis = f"{year} 年与 {year - 1} 年没有共同的会计月份，无法按同期区间比较"
    else:
        basis = f"{span_label(year, [m['month'] for m in months])} 对 {year - 1}年同期"
    return {"months": months, "basis": basis}


def balance_summary(db: Session, book: Book, year: int,
                    period: Period) -> dict:
    """期末的资产 / 负债 / 所有者权益，以及**试算是否平**。

    **口径是账簿口径（含结转凭证）**，与界面上的**科目余额表**逐分相同
    —— 不是报表口径。这三个数直接取自 ``balance_sheet_of_accounts``
    （余额表自己那份实现），不是另算一遍。
    口径一致才谈得上「看板上的资产总计 = 余额表上的资产总计」。

    **余额按科目自然方向取正**：资产类取借方余额（正），负债与权益类取
    贷方余额（正）。所有者权益在累计亏损时因此是**负数** —— 绝不能取
    绝对值，那会把「亏了 436 万」显示成「权益 436 万」，一个亏损的公司
    看起来像个有钱的。

    平衡关系是 ``资产 = 负债 + 权益``（权益为负时照样成立）。

    **权益要加上「未结转损益」。** 损益是**期末才结转**的：末期还没结账时，
    这一年已记账的损益还挂在损益科目上 —— 资产那边已经含了这笔钱，
    权益那边没含，恒等式就差一块。所以权益分两段给：
    ``equity`` 是已结转的部分，``unposted_pl`` 是**尚未结转**的损益，
    ``equity_total = equity + unposted_pl`` 才是能拿去和资产对的那个数。

    返回：``{"assets", "liabilities", "equity", "unposted_pl",
    "equity_total", "balanced"}``；``balanced`` 是**资产 = 负债 +
    权益合计**的自算结果（不是试算平衡 —— 试算平不等于恒等式成立）。
    """
    subjects = subjects_of(db, book.id, year)
    rows, check = balance_sheet_of_accounts(
        db, book.id, subjects, period, include_unposted=False)
    top = [r for r in rows if r["level"] == 1]
    # 一级科目要**带符号**的期末余额：rows 里的 closing 是绝对值
    # （display_side 把符号换成了「借/贷」两个字），而权益为负时
    # 绝对值会把亏损显示成正数。这里另算一份带符号的。
    #
    # 取正规则**按类别定，不按科目属性**：资产类取借方余额为正，
    # 负债与权益取贷方余额为正。不能拿 ``subject.direction`` 判 ——
    # 累计折旧这类**备抵科目**是资产类、自然方向却是贷，按属性取正
    # 会把折旧加进资产里，资产凭空变大。
    eng = LedgerEngine.for_ledger(db, book.id, False)
    figures = eng.compute([r["subject_id"] for r in top], period.ord) if top else {}
    totals = {"ASSET": ZERO, "LIABILITY": ZERO, "EQUITY": ZERO}
    for r in top:
        cat = r["category"]
        if cat not in totals:
            continue
        closing = figures[r["subject_id"]].closing
        totals[cat] += closing if cat == "ASSET" else -closing

    # 未结转损益：**已记账但还没结转**的损益还挂在损益科目上。
    # 资产那边已经含了这笔，权益那边没含，恒等式就差一块 ——
    # 末期没结账时正好会差。所以权益分两段给。
    #
    # 收入与费用要**分开算再相减**：``orient`` 把两边都变成正的金额
    # （费用 1.6 万就是正的 1.6 万），直接加起来得到的是总额不是净额。
    pl_subjects = _leaf_subjects(db, book.id, year)
    pl_ids = [s.id for s in pl_subjects]
    unposted_income = ZERO
    unposted_expense = ZERO
    if pl_ids:
        pl_fig = eng.compute(pl_ids, period.ord)
        for s in pl_subjects:
            value = orient(pl_fig[s.id].closing, credit_natural=(s.direction == "CREDIT"))
            if s.direction == "CREDIT":
                unposted_income += value
            else:
                unposted_expense += value
    unposted_pl = unposted_income - unposted_expense

    equity_total = totals["EQUITY"] + unposted_pl
    return {
        "assets": totals["ASSET"],
        "liabilities": totals["LIABILITY"],
        "equity": totals["EQUITY"],
        "unposted_pl": unposted_pl,
        "equity_total": equity_total,
        # 平衡自检用**恒等式**（资产 = 负债 + 权益合计），不是试算平衡：
        # 试算平只说明借贷相等，含未记账时它照样平，而恒等式可能差一块。
        "balanced": abs(totals["ASSET"] - totals["LIABILITY"] - equity_total) < Decimal("0.01"),
    }


def yearly_net(db: Session, book: Book, years: list[int],
               through_month: Optional[int] = None) -> dict:
    """各年的**年度净额**（收入 − 费用）。

    跨年看形状用（比如「这五年什么时候开始转盈的」）。每年用**自己那一年的
    科目表** —— 科目 id 跨年不通用，拿一年的 id 去查另一年只会静默返回 0。

    ``through_month`` 让**每一年都截到同一个月**。不截的话，本年只有前几个月、
    往年是整年，那排柱子比的是「3 个月 vs 12 个月」—— 看着像今年垮了，
    而真相只是今年还没过完。这与 ``year_over_year`` 里「只比两年都有数的
    月份」是同一条道理：不等长的两段不放在一起比。

    **开头也要对齐**：账套首年从**启用月**开始铺期间（2024-03 起账的账套，
    2024 年只有 3–12 月），往后各年都是 1 月起。只截末尾的话，首年那根
    柱子是 8 个月、其余是 10 个月 —— 一样是「不等长的两段」。

    返回 ``{"from_month": 起月, "rows": [...]}``：起月要跟着图注一起说，
    否则图注写「各年 1-10 月」，而首年其实只算了 3-10 月。

    **一个引擎跑多年**：引擎的缓存键里带着科目范围与期间上界，
    不同年份的 scope 不同，不会互相串；而引擎本身按账套缓存，跨年复用
    反而比每年重建一个快。
    """
    spans: dict[int, list[Period]] = {}
    for y in years:
        periods = _periods_of_year(db, book.id, y)
        if through_month is not None:
            periods = [p for p in periods if p.month <= through_month]
        if periods:
            spans[y] = periods
    if not spans:
        return {"from_month": None, "rows": []}
    from_month = max(p[0].month for p in spans.values())

    eng = LedgerEngine.for_report(db, book.id, False)
    out: list[dict] = []
    for y, periods in spans.items():
        periods = [p for p in periods if p.month >= from_month]
        if not periods:
            continue
        subjects = _leaf_subjects(db, book.id, y)
        ids = [s.id for s in subjects]
        moves = eng.range_movements(ids, periods[0].ord, periods[-1].ord) if ids else {}
        income, expense = _split_totals(subjects, moves)
        out.append({
            "year": y,
            "income": income,
            "expense": expense,
            "net": income - expense,
        })
    return {"from_month": from_month, "rows": out}


def period_of(db: Session, book: Book, year: int, month: int) -> Optional[dict]:
    """某一年的某个月份（存在才返回），形状与 ``latest_with_data`` 一致。

    调用方按「顶栏选中的月份」取本期时用它。**按账套查**，与
    ``latest_with_data`` 同一条路 —— 期间 id 不跨账套通用。
    """
    periods = _periods_of_year(db, book.id, year)
    if not periods:
        return None
    wanted = next((p for p in periods if p.month == month), None)
    if wanted is None:
        return None
    with_vouchers = _periods_with_vouchers(db, book, [p.id for p in periods])
    return {"period": wanted.code, "month": wanted.month, "period_id": wanted.id,
            "period_obj": wanted, "has_vouchers": wanted.id in with_vouchers}


def latest_with_data(db: Session, book: Book, year: int) -> Optional[dict]:
    """本年**最后一个有数**的月份。

    「有数」= 这一期有**已记账**凭证（全模块同一口径，未记账不算）。末期一张都没有时，
    拿它当「本期」展示，KPI 卡上会是一排 0，看着像这门生意垮了。
    """
    periods = _periods_of_year(db, book.id, year)
    if not periods:
        return None
    # 「有数」= 这一期有**已记账**凭证。末期一张都没有时，拿它当「本期」
    # 展示，KPI 卡上会是一排 0，看着像这门生意垮了。
    with_vouchers = _periods_with_vouchers(db, book, [p.id for p in periods])
    for p in reversed(periods):
        if p.id in with_vouchers:
            # **期间对象一并带回去**：调用方要拿它算期末资产负债。
            # 让调用方自己按 id 再取一次，就得写 `db.get(Period, …)` ——
            # 那是「不带账套约束」的写法，护栏
            # （tests/test_period_ownership_guard.py）要求每个这样的调用点
            # 都要核 book_id 或登记例外；这里顺手省掉一次数据库往返。
            return {"period": p.code, "month": p.month, "period_id": p.id,
                    "period_obj": p}
    return None
