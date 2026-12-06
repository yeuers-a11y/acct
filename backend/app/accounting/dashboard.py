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

from sqlalchemy import any_, select
from sqlalchemy.orm import Session

from app.accounting.years import subjects_of
from app.ledger.catalog import BookYearCatalog, get_year_catalog, get_year_catalogs_batch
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


class _DashboardContext:
    """单次看板请求内共用的只读上下文：共用版本、期间表、科目目录、凭证标记与两个口径引擎。"""

    def __init__(self, db: Session, book: Book, years: list[int]) -> None:
        self.db = db
        self.book = book
        self.eng_report = LedgerEngine.for_report(db, book.id, False)
        self.eng_ledger = LedgerEngine.for_ledger(
            db, book.id, False, versions_from=self.eng_report
        )
        self.periods_by_year: dict[int, list[Period]] = {}
        for p in self.eng_report.periods():
            self.periods_by_year.setdefault(p.year, []).append(p)

        wanted_years = sorted({int(y) for y in years if int(y) in self.periods_by_year})
        self.catalogs: dict[tuple[int, int], BookYearCatalog] = (
            get_year_catalogs_batch(
                db,
                [(book.id, y) for y in wanted_years],
                versions={book.id: self.eng_report._data_version},
            )
            if wanted_years
            else {}
        )
        # 一次性预热所有目标年份的发生额切片（1 条聚合 SQL），后续逐月、构成、
        # 同比、近 6 年净额全部命中实例缓存，不再发分录查询。
        all_ords = [
            p.ord for y in wanted_years for p in self.periods_by_year.get(y, ())
        ]
        if all_ords:
            self.eng_report._cum_movements(
                max(all_ords), None, from_ord=min(all_ords), exact_ancestors=False
            )
        self._vouchers_by_year: dict[int, set[int]] = {}
        self._series_cache: dict[int, list[dict]] = {}

    def periods_of_year(self, year: int) -> list[Period]:
        return self.periods_by_year.get(int(year), [])

    def catalog_of(self, year: int) -> BookYearCatalog:
        key = (self.book.id, int(year))
        cat = self.catalogs.get(key)
        if cat is None:
            cat = get_year_catalog(
                self.db, self.book.id, int(year),
                data_version=self.eng_report._data_version,
            )
            self.catalogs[key] = cat
        return cat

    def prefetch_vouchers_years(self, years: list[int]) -> None:
        missing_years = [int(y) for y in years if int(y) not in self._vouchers_by_year]
        if not missing_years:
            return
        pids = [p.id for y in missing_years for p in self.periods_of_year(y)]
        found: set[int] = set()
        if pids:
            found = set(self.db.scalars(
                select(Voucher.period_id).where(
                    Voucher.book_id == self.book.id,
                    Voucher.status == "POSTED",
                    Voucher.period_id == any_(pids),
                ).distinct()
            ).all())
        for y in missing_years:
            y_pids = {p.id for p in self.periods_of_year(y)}
            self._vouchers_by_year[y] = y_pids & found

    def periods_with_vouchers(self, year: int) -> set[int]:
        self.prefetch_vouchers_years([year])
        return self._vouchers_by_year.get(int(year), set())


def _periods_of_year(db: Session, book_id: int, year: int) -> list[Period]:
    """某一会计年度实际存在的期间，按顺序排。"""
    return list(db.scalars(
        select(Period)
        .where(Period.book_id == book_id, Period.year == year)
        .order_by(Period.ord)
    ).all())


def _leaf_subjects(db: Session, book_id: int, year: int,
                   categories=PL_CATEGORIES, *,
                   ctx: Optional[_DashboardContext] = None) -> list[Any]:
    """参与汇总的**末级**科目。"""
    if ctx is not None and categories == PL_CATEGORIES:
        return list(ctx.catalog_of(year).profit_true_leaves)
    subjects = (
        ctx.catalog_of(year).items
        if ctx is not None
        else get_year_catalog(db, book_id, year).items
    )
    child_ids = {s.parent_id for s in subjects if s.parent_id is not None}
    return [s for s in subjects
            if (s.category or "") in categories and s.id not in child_ids]


def _split_totals(subjects: list[Any],
                  moves: dict[int, tuple[Decimal, Decimal]],
                  ) -> tuple[Decimal, Decimal]:
    """把区间发生额拆成「收入 / 费用」两方。"""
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


def monthly_series(db: Session, book: Book, year: int, *,
                   ctx: Optional[_DashboardContext] = None) -> list[dict]:
    """某一会计年度的**逐月收支**。"""
    if ctx is not None and int(year) in ctx._series_cache:
        return ctx._series_cache[int(year)]
    periods = ctx.periods_of_year(year) if ctx is not None else _periods_of_year(db, book.id, year)
    if not periods:
        return []
    subjects = _leaf_subjects(db, book.id, year, ctx=ctx)
    ids = [s.id for s in subjects]
    eng = ctx.eng_report if ctx is not None else LedgerEngine.for_report(db, book.id, False)
    if ids and ctx is None:
        eng._cum_movements(periods[-1].ord, None, from_ord=periods[0].ord, exact_ancestors=False)
    with_vouchers = (
        ctx.periods_with_vouchers(year)
        if ctx is not None
        else _periods_with_vouchers(db, book, [p.id for p in periods])
    )
    slices = eng._inst_full_slices
    out: list[dict] = []
    for p in periods:
        if ids and p.ord in slices:
            sl = slices[p.ord]
            income = ZERO
            expense = ZERO
            for s in subjects:
                dr, cr = sl.get((s.id, p.ord), (ZERO, ZERO))
                value = orient(dr - cr, credit_natural=(s.direction == "CREDIT"))
                if s.direction == "CREDIT":
                    income += value
                else:
                    expense += value
        else:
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
    if ctx is not None:
        ctx._series_cache[int(year)] = out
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
            Voucher.period_id == any_(period_ids),
        ).distinct()
    ).all())


def breakdown(db: Session, book: Book, year: int, *,
              side: str, level: int = 1, top: int = 6,
              through_month: Optional[int] = None,
              ctx: Optional[_DashboardContext] = None) -> dict:
    """收入或费用**按科目**的构成（年度累计）。"""
    periods = ctx.periods_of_year(year) if ctx is not None else _periods_of_year(db, book.id, year)
    if not periods:
        return {"items": [], "count": 0, "total": ZERO}
    all_subjects = (
        ctx.catalog_of(year).items
        if ctx is not None
        else get_year_catalog(db, book.id, year).items
    )
    wanted = [s for s in all_subjects
              if (s.category or "") in PL_CATEGORIES
              and s.level == level
              and ((s.direction == "CREDIT") == (side == "income"))]
    if not wanted:
        return {"items": [], "count": 0, "total": ZERO}
    eng = ctx.eng_report if ctx is not None else LedgerEngine.for_report(db, book.id, False)
    end = periods[-1]
    if through_month is not None:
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


def year_over_year(db: Session, book: Book, year: int, *,
                   ctx: Optional[_DashboardContext] = None) -> dict:
    """与**上一年同期**的对照。"""
    current = monthly_series(db, book, year, ctx=ctx)
    previous = monthly_series(db, book, year - 1, ctx=ctx)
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
                    period: Period, *,
                    ctx: Optional[_DashboardContext] = None) -> dict:
    """期末的资产 / 负债 / 所有者权益，以及**试算是否平**。"""
    subjects = list(
        ctx.catalog_of(year).items_by_category_code
        if ctx is not None
        else get_year_catalog(db, book.id, year).items_by_category_code
    )
    eng = ctx.eng_ledger if ctx is not None else LedgerEngine.for_ledger(db, book.id, False)
    rows, check = balance_sheet_of_accounts(
        db, book.id, subjects, period, include_unposted=False, eng=eng)
    top = [r for r in rows if r["level"] == 1]
    figures = eng.compute([r["subject_id"] for r in top], period.ord) if top else {}
    totals = {"ASSET": ZERO, "LIABILITY": ZERO, "EQUITY": ZERO}
    for r in top:
        cat = r["category"]
        if cat not in totals:
            continue
        closing = figures[r["subject_id"]].closing
        totals[cat] += closing if cat == "ASSET" else -closing

    pl_subjects = _leaf_subjects(db, book.id, year, ctx=ctx)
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
        "balanced": abs(totals["ASSET"] - totals["LIABILITY"] - equity_total) < Decimal("0.01"),
    }


def yearly_net(db: Session, book: Book, years: list[int],
               through_month: Optional[int] = None, *,
               ctx: Optional[_DashboardContext] = None) -> list[dict]:
    """各年的**年度净额**（收入 − 费用）。"""
    eng = ctx.eng_report if ctx is not None else LedgerEngine.for_report(db, book.id, False)
    out: list[dict] = []
    for y in years:
        periods = ctx.periods_of_year(y) if ctx is not None else _periods_of_year(db, book.id, y)
        if through_month is not None:
            periods = [p for p in periods if p.month <= through_month]
        if not periods:
            continue
        subjects = _leaf_subjects(db, book.id, y, ctx=ctx)
        ids = [s.id for s in subjects]
        moves = eng.range_movements(ids, periods[0].ord, periods[-1].ord) if ids else {}
        income, expense = _split_totals(subjects, moves)
        out.append({
            "year": y,
            "income": income,
            "expense": expense,
            "net": income - expense,
        })
    return out


def period_of(db: Session, book: Book, year: int, month: int, *,
              ctx: Optional[_DashboardContext] = None) -> Optional[dict]:
    """某一年的某个月份（存在才返回），形状与 ``latest_with_data`` 一致。"""
    periods = ctx.periods_of_year(year) if ctx is not None else _periods_of_year(db, book.id, year)
    if not periods:
        return None
    wanted = next((p for p in periods if p.month == month), None)
    if wanted is None:
        return None
    with_vouchers = (
        ctx.periods_with_vouchers(year)
        if ctx is not None
        else _periods_with_vouchers(db, book, [p.id for p in periods])
    )
    return {"period": wanted.code, "month": wanted.month, "period_id": wanted.id,
            "period_obj": wanted, "has_vouchers": wanted.id in with_vouchers}


def latest_with_data(db: Session, book: Book, year: int, *,
                     ctx: Optional[_DashboardContext] = None) -> Optional[dict]:
    """本年**最后一个有数**的月份。"""
    periods = ctx.periods_of_year(year) if ctx is not None else _periods_of_year(db, book.id, year)
    if not periods:
        return None
    with_vouchers = (
        ctx.periods_with_vouchers(year)
        if ctx is not None
        else _periods_with_vouchers(db, book, [p.id for p in periods])
    )
    for p in reversed(periods):
        if p.id in with_vouchers:
            return {"period": p.code, "month": p.month, "period_id": p.id,
                    "period_obj": p}
    return None
