"""申报数 vs 账面数：差异清单与一致性检查。

**这里只出数、不下结论。** 每一行都是「左边一个数、右边一个数、差多少」，
调不调账、调哪一笔，由会计看清单决定 —— 自动写调账凭证一旦算错，
错的是账本身。

推荐口径（全部来自用户的明确选择）：

* **各账套分别比对**，不做合计；
* 账面收入是**不含税**的（申报表的销售额本来也不含税，两边口径天然一致）；
* 税额出两项：**申报应纳 / 账上计提**，增值税与附加税分开比；
* **差额 ≠ 0 就算差异**，不设容差；
* 一致性查三层：同期跨表对齐、单份表内部自洽、年度表与季度表对齐。

**账面数只走 ``LedgerEngine``。** 全系统只有一处算余额（ARCHITECTURE §0），
这里不另写一套 SQL 求和 —— 那正是「报表和总账对不上」的来源。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.business_time import business_today
from app.ledger.engine import ZERO, LedgerEngine, orient
from app.models import Book, Subject, Voucher
from app.taxdecl import forms as F
from app.taxdecl import settings as S
from app.taxdecl.parser import FiledValue

#: 参与「申报 vs 账面」比对的**损益项**。
#:
#: 每一项看哪个科目**不是写死的** —— 用户在「科目设置」里自己定（见
#: :mod:`app.taxdecl.settings`）。默认科目与内置利润表同源（见
#: app/seed/builtin_reports.py）：年报的「研发费用」「其他收益」两项在小企业
#: 会计准则里没有独立编码，不参与比对 —— 硬把它们并进管理费用只会造出一行
#: 假的差异。
PL_ITEMS: tuple[str, ...] = (
    "revenue", "cost", "tax_surcharge", "selling", "admin", "finance",
    "invest", "non_op_income", "non_op_expense",
)

#: 税额项（增值税取科目余额，附加税取计提数，见 settings 模块）。
#:
#: 增值税与附加税**分开比** —— 账上它们记在不同的科目上，合成一个数去跟
#: 申报表的合计比，差在哪里就说不清了。
TAX_ITEMS: tuple[str, ...] = ("vat", "surcharge")

#: 增值税表的「申报销售额合计」由哪几行相加。
VAT_SALES_CODES = (
    "vat.sales.3pct", "vat.sales.5pct", "vat.sales.fixed",
    "vat.sales.exempt", "vat.sales.export",
)

#: 增值税的附加税费三项（申报表末段）
VAT_SURCHARGE_CODES = (
    "vat.surcharge.city", "vat.surcharge.education", "vat.surcharge.local",
)


# --------------------------------------------------------------------------
# 输入
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Filing:
    """一份**已归期**的申报表。

    ``quarter`` 为 ``None`` 表示全年（所得税年报）；否则是 1~4。
    """

    form: str
    filename: str
    year: int | None
    quarter: int | None
    values: dict[str, FiledValue]
    warnings: tuple[str, ...] = ()

    def value(self, code: str) -> Decimal | None:
        """按这张表自己的口径取数（增值税取本期、预缴表取累计、年报取全年）。"""
        item = self.values.get(code)
        if item is None:
            return None
        if self.form == F.VAT_SME:
            return item.current
        if self.form == F.CIT_PREPAY:
            return item.ytd
        return item.annual

    def ytd(self, code: str) -> Decimal | None:
        """这张表的**本年累计**口径。

        增值税表自己带「本年累计」列；所得税预缴表只有一列，那一列就是累计。
        两条线都用得上：增值税当期 vs 所得税当期，和增值税累计 vs 所得税累计。
        """
        item = self.values.get(code)
        return None if item is None else item.ytd

    def label(self) -> str:
        return period_label(self.year, self.quarter)


def period_label(year: int | None, quarter: int | None) -> str:
    if year is None:
        return "属期不明"
    if quarter is None:
        return f"{year} 年度"
    return f"{year} 年第 {quarter} 季度"


# --------------------------------------------------------------------------
# 输出
# --------------------------------------------------------------------------

#: 分组的展示顺序：先看账，再看表，最后看表内。
GROUP_ORDER = {
    "申报与账面": 1,
    "税额": 2,
    "申报表之间": 3,
    "年度与季度": 4,
    "表内勾稽": 5,
}


@dataclass
class DiffRow:
    """一行比对。

    ``left`` 与 ``right`` 的语义随分组而变（账面 vs 申报、申报表 A vs 申报表 B），
    标签由 ``left_label`` / ``right_label`` 说明，界面照原样显示。
    """

    group: str
    year: int | None
    quarter: int | None
    item: str
    left_label: str = ""
    left: Decimal | None = None
    right_label: str = ""
    right: Decimal | None = None
    note: str = ""

    @property
    def diff(self) -> Decimal | None:
        if self.left is None or self.right is None:
            return None
        return self.left - self.right

    @property
    def is_diff(self) -> bool:
        d = self.diff
        return d is not None and d != 0

    @property
    def is_gap(self) -> bool:
        """有一侧没读到金额。**缺数不是 0**，导「需核对」时必须一起带上。

        只有一侧有数的单边行缺的那一侧没有标签，本来就不参与差额，
        不算缺数 —— 与前端 ``rowState`` 的判据一致。
        """
        if self.diff is not None:
            return False
        if self.left is None and self.right is None:
            return True
        missing_label = self.left_label if self.left is None else self.right_label
        return bool(missing_label)

    @property
    def period(self) -> str:
        return period_label(self.year, self.quarter)


@dataclass
class CompareResult:
    book_id: int
    book_name: str
    book_start_year: int
    rows: list[DiffRow] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)
    #: 这本账里「已制证、未记账」的凭证张数 —— 账面数含它们，
    #: 而账簿页/报表页默认只看已记账，口径要写出来。
    unposted_vouchers: int = 0

    @property
    def diff_count(self) -> int:
        return sum(1 for r in self.rows if r.is_diff)


# --------------------------------------------------------------------------
# 账面取数
# --------------------------------------------------------------------------

class _BookView:
    """一本账在若干区间上的取数，带记忆化。

    一个季度的收入既可能被「增值税 vs 账」用到，也可能被「所得税 vs 账」
    用到；同一区间只查一次。
    """

    def __init__(self, db: Session, book: Book) -> None:
        self.db = db
        self.book = book
        # 损益口径排除结转凭证；税务科目走账簿口径（见 tax()）。
        #
        # **含未记账凭证（include_unposted=True）。** 申报表是按实际经营
        # 情况报的，账上「已制证、未记账」的凭证也是真实发生的 —— 把它
        # 排除，账面数会系统性地小于申报数，差出来的每一分都不是差异，
        # 是口径。
        #
        # **结转损益凭证照旧排除**（for_report 那条）：那是内部结转，
        # 计进损益等于把当月损益清零，一比就是个假的巨额差异。
        self.eng = LedgerEngine.for_report(db, book.id, include_unposted=True)
        periods = self.eng.periods()
        self._ord_of = {(p.year, p.month): p.ord for p in periods}
        self._subs_by_year: dict[int, dict[str, Subject]] = {}
        self._selected_subjects: dict[tuple[int, str], tuple[Subject, ...]] = {}
        self._amounts: dict[tuple, dict[str, Decimal]] = {}
        # 用户自己设的科目（哪一项比对该看哪个科目）。
        self._overrides = S.resolve(db, book.id)

    # -- 科目表 --

    def subjects(self, year: int) -> dict[str, Subject]:
        if year not in self._subs_by_year:
            rows = self.db.scalars(select(Subject).where(
                Subject.book_id == self.book.id, Subject.year == year)).all()
            self._subs_by_year[year] = {s.code: s for s in rows}
        return self._subs_by_year[year]

    def codes(self, year: int, item: str) -> tuple[str, ...]:
        """某年某项实际生效的科目编码（本年设置 → 通用设置 → 默认）。"""
        return S.codes_for(self._overrides, year, item)

    def missing_codes(self, year: int, item: str) -> tuple[str, ...]:
        """这一项配了、但这一年科目表里没有的编码 —— 要说出来，不能装作 0。"""
        subs = self.subjects(year)
        return tuple(c for c in self.codes(year, item) if c not in subs)

    def selected_subjects(self, year: int, item: str) -> tuple[Subject, ...]:
        """所配科目覆盖到的末级科目，同一科系重复选中只留一份。

        用户可能同时选「应交增值税」和它下面的「销项税额」。两者都取余额或
        发生额时，子科目的金额已经上卷到父科目，直接把两行相加会算两遍。
        这里先把每个选项展开成实际承载分录的末级科目，再按科目 id 去重；
        父科目只负责覆盖整棵子树，不再作为独立金额累加。
        """
        key = (year, item)
        cached = self._selected_subjects.get(key)
        if cached is not None:
            return cached

        subs = self.subjects(year)
        children: dict[int, list[Subject]] = {}
        for subject in subs.values():
            if subject.parent_id is not None:
                children.setdefault(subject.parent_id, []).append(subject)

        stack = [subs[code] for code in self.codes(year, item) if code in subs]
        seen: set[int] = set()
        leaves: dict[int, Subject] = {}
        while stack:
            subject = stack.pop()
            if subject.id in seen:
                continue
            seen.add(subject.id)
            descendants = children.get(subject.id)
            if descendants:
                stack.extend(descendants)
            else:
                leaves[subject.id] = subject

        out = tuple(leaves.values())
        self._selected_subjects[key] = out
        return out

    # -- 区间 --

    def range_ords(self, year: int, first_month: int, last_month: int
                   ) -> tuple[int, int, list[int]] | None:
        """区间 -> (起始 ord, 结束 ord, 账套里缺的月份)。整段都没有就返回 None。"""
        known = [self._ord_of[(year, m)]
                 for m in range(first_month, last_month + 1)
                 if (year, m) in self._ord_of]
        if not known:
            return None
        missing = [m for m in range(first_month, last_month + 1)
                   if (year, m) not in self._ord_of]
        return min(known), max(known), missing

    # -- 损益 --

    def quarter_amounts(self, year: int, quarter: int) -> dict[str, Decimal] | None:
        return self.amounts(year, quarter * 3 - 2, quarter * 3)

    def covers_quarter(self, year: int, quarter: int) -> bool:
        """账套在这一季有没有任何会计期间（只看期间，不取数）。"""
        return self.range_ords(year, quarter * 3 - 2, quarter * 3) is not None

    def ytd_amounts(self, year: int, quarter: int) -> dict[str, Decimal] | None:
        """本年 1 月到本季末 —— 所得税预缴表是累计口径，要跟累计比。"""
        return self.amounts(year, 1, quarter * 3)

    def annual_amounts(self, year: int) -> dict[str, Decimal] | None:
        return self.amounts(year, 1, 12)

    def amounts(self, year: int, first: int, last: int
                ) -> dict[str, Decimal] | None:
        """这一区间各损益口径的账面数；账套没这一段则返回 None。"""
        key = ("pl", year, first, last)
        if key in self._amounts:
            return self._amounts[key]
        rng = self.range_ords(year, first, last)
        if rng is None:
            self._amounts[key] = None
            return None
        from_ord, to_ord, _missing = rng

        pairs = [(name, subject) for name in PL_ITEMS
                 for subject in self.selected_subjects(year, name)]
        ids = [s.id for _name, s in pairs]
        moves = self.eng.range_movements(ids, from_ord, to_ord) if ids else {}

        out = {name: ZERO for name in PL_ITEMS}
        for name, subj in pairs:
            dr, cr = moves.get(subj.id, (ZERO, ZERO))
            out[name] += (cr - dr) if subj.direction == "CREDIT" else (dr - cr)
        out["profit"] = (
            out["revenue"] - out["cost"] - out["tax_surcharge"]
            - out["selling"] - out["admin"] - out["finance"]
            + out["invest"] + out["non_op_income"] - out["non_op_expense"]
        )
        self._amounts[key] = out
        return out

    # -- 税额（计提） --

    def accrual(self, year: int, first: int, last: int, item: str
                ) -> dict[str, Decimal] | None:
        """这一区间某一项的**计提数**；账套没这一段则返回 None。

        计提数 = 所配科目「计提那一侧」的**单边**发生额：

        * 应交类科目（direction=CREDIT）：本期**贷方**发生额 ——
          贷记是计提，借记是缴纳或转出（把销项转到未交增值税那一笔），
          都不是计提；
        * 损益类科目（direction=DEBIT）：本期**借方**发生额 ——
          计提附加税是借记税金及附加，结转那一笔是贷方，不算计提。

        **为什么不用净额。** 销项税额月底要转到未交增值税，借方那一笔是
        「转出」不是「计提」，按净额算会算成 0 —— 而申报表上的应纳税额
        明明有数。
        """
        key = ("accrual", year, first, last, item)
        if key in self._amounts:
            return self._amounts[key]
        rng = self.range_ords(year, first, last)
        if rng is None:
            self._amounts[key] = None
            return None
        from_ord, to_ord, _missing = rng

        pairs = self.selected_subjects(year, item)
        ids = [s.id for s in pairs]
        moves = self.eng.range_movements(ids, from_ord, to_ord) if ids else {}

        total = ZERO
        for subj in pairs:
            dr, cr = moves.get(subj.id, (ZERO, ZERO))
            total += cr if subj.direction == "CREDIT" else dr
        out = {item: total}
        self._amounts[key] = out
        return out

    def account_balance(self, year: int, first: int, last: int, item: str
                        ) -> dict[str, Decimal] | None:
        """所配科目在区间末的**科目余额**；账套没这一段则返回 None。

        增值税按用户要求取余额：包含期初余额和本期借贷方发生额，不再只取
        贷方。比较栏以「贷方余额为正、借方余额为负」展示，因此缴纳、转出
        等借方发生额会参与抵减，而不会凭空消失。
        """
        key = ("account_balance", year, first, last, item)
        if key in self._amounts:
            return self._amounts[key]
        rng = self.range_ords(year, first, last)
        if rng is None:
            self._amounts[key] = None
            return None
        _from_ord, to_ord, _missing = rng

        pairs = self.selected_subjects(year, item)
        ids = [s.id for s in pairs]
        figures = self.eng.compute(ids, to_ord) if ids else {}

        total = ZERO
        for subj in pairs:
            # Figures.closing 是借正贷负；税额比较栏要的是贷方为正。
            total += orient(figures[subj.id].closing, credit_natural=True)
        out = {item: total}
        self._amounts[key] = out
        return out

    # -- 未记账凭证 --

    def unposted_count(self) -> int:
        """这本账里「已制证、未记账」的凭证张数（只用于页面提示）。"""
        return int(self.db.scalar(
            select(func.count()).select_from(Voucher).where(
                Voucher.book_id == self.book.id,
                Voucher.status != "POSTED",
            )) or 0)


# --------------------------------------------------------------------------
# 比对
# --------------------------------------------------------------------------

def compare(db: Session, book: Book, filings: list[Filing]) -> CompareResult:
    """把若干份申报表与一本账比对，产出差异清单。"""
    view = _BookView(db, book)
    result = CompareResult(book_id=book.id, book_name=book.name,
                           book_start_year=book.start_year)

    unposted = view.unposted_count()
    result.unposted_vouchers = unposted
    for filing in filings:
        for w in filing.warnings:
            result.notices.append(f"{filing.filename}：{w}")

    # 键必须是 (年, 季)：只按季度建键会让后一年覆盖前一年，多年账套的
    # 税额、跨表、年度与季度三组会大面积缺行。
    vat = {(f.year, f.quarter): f for f in filings
           if f.form == F.VAT_SME and f.year is not None and f.quarter is not None}
    cit_q = {(f.year, f.quarter): f for f in filings
             if f.form == F.CIT_PREPAY and f.year is not None and f.quarter is not None}
    cit_y = {f.year: f for f in filings
             if f.form == F.CIT_ANNUAL and f.year is not None}

    for filing in sorted((f for f in filings if f.quarter is not None),
                         key=lambda f: (f.year or 0, f.quarter or 0, f.form)):
        _book_rows(view, filing, result,
                   has_annual_cit=filing.year in cit_y)
    for filing in sorted(cit_y.values(), key=lambda f: f.year or 0):
        _annual_rows(view, filing, result)

    _tax_rows(view, vat, result)
    _cross_form(vat, cit_q, result)
    _missing_filings(filings, vat, cit_q, cit_y, result, view)
    _annual_vs_quarter(vat, cit_q, cit_y, result)
    _self_checks(filings, result)
    _missing_subject_notices(
        view, result,
        {f.year for f in filings if f.year is not None})

    result.rows.sort(key=lambda r: (r.year or 0, r.quarter or 0,
                                    GROUP_ORDER.get(r.group, 9), r.item))
    return result


def _pct(values: list[Decimal | None]) -> Decimal | None:
    """求和；全是 None（本栏不适用）就还是 None，不当成 0。"""
    live = [v for v in values if v is not None]
    return sum(live, ZERO) if live else None


def _missing_subject_notices(view: _BookView, result: CompareResult,
                             years: set[int]) -> None:
    """配的科目在这一年的科目表里没有 —— 要说出来，不能让它按 0 静悄悄过去。

    「账面这一项按 0」与「账上真的是 0」在差异清单里长得一模一样，
    而前者是设置没配对，不是账实相符。
    """
    for year in sorted(years):
        for item in ("vat", "surcharge"):
            missing = view.missing_codes(year, item)
            if not missing:
                continue
            result.notices.append(
                f"{year} 年：{S.ITEM_BY_KEY[item].name}的科目 "
                f"{'、'.join(missing)} 不在这一年的科目表里，账面这一项按 0 计")


def _book_rows(view: _BookView, filing: Filing, result: CompareResult,
               *, has_annual_cit: bool = False) -> None:
    """申报表的收入 / 成本 vs 账面。"""
    if filing.year is None or filing.quarter is None:
        return
    if filing.form == F.VAT_SME:
        declared = _pct([filing.value(c) for c in VAT_SALES_CODES])
        book = view.quarter_amounts(filing.year, filing.quarter)
        if book is None:
            result.notices.append(
                f"{filing.label()}：账面没有这一段会计期间，收入未比对")
            return
        result.rows.append(DiffRow(
            "申报与账面", filing.year, filing.quarter,
            "增值税申报销售额 / 账面营业收入",
            "申报销售额", declared, "账面营业收入", book["revenue"],
        ))
        return
    if filing.form != F.CIT_PREPAY:
        return
    # 预缴表是本年累计口径，拿本年累计比本年累计。
    book = view.ytd_amounts(filing.year, filing.quarter)
    if book is None:
        result.notices.append(
            f"{filing.label()}：账面没有这一段会计期间，累计收入成本未比对")
        return
    # 同一年有年报时，第四季度预缴表不再与账面收入比：年报的全年营业收入
    # 已经单独与账面全年比过，Q4 累计再比一次只会重复一行。
    if not (filing.quarter == 4 and has_annual_cit):
        result.rows.append(DiffRow(
            "申报与账面", filing.year, filing.quarter,
            "所得税申报营业收入（累计）/ 账面营业收入（累计）",
            "申报本年累计", filing.value("cit.revenue"), "账面本年累计",
            book["revenue"],
        ))
    result.rows.append(DiffRow(
        "申报与账面", filing.year, filing.quarter,
        "所得税申报营业成本（累计）/ 账面营业成本（累计）",
        "申报本年累计", filing.value("cit.cost"), "账面本年累计", book["cost"],
    ))


def _annual_rows(view: _BookView, filing: Filing, result: CompareResult) -> None:
    """年报逐项 vs 账面全年。"""
    if filing.year is None:
        return
    book = view.annual_amounts(filing.year)
    if book is None:
        result.notices.append(f"{filing.label()}：账面没有这一段会计期间，年报未比对")
        return
    items = (
        ("cit.revenue", "revenue", "营业收入"),
        ("cit.cost", "cost", "营业成本"),
        ("cit.tax_surcharge", "tax_surcharge", "税金及附加"),
        ("cit.expense.selling", "selling", "销售费用"),
        ("cit.expense.admin", "admin", "管理费用"),
        ("cit.expense.finance", "finance", "财务费用"),
        ("cit.invest_income", "invest", "投资收益"),
        ("cit.non_operating_income", "non_op_income", "营业外收入"),
        ("cit.non_operating_expense", "non_op_expense", "营业外支出"),
    )
    for code, key, name in items:
        declared = filing.value(code)
        if declared is None and book[key] == 0:
            continue
        result.rows.append(DiffRow(
            "申报与账面", filing.year, None, f"年报{name} / 账面全年",
            "申报年报", declared, "账面全年", book[key],
        ))
    result.rows.append(DiffRow(
        "申报与账面", filing.year, None, "年报利润总额 / 账面全年",
        "申报年报", filing.value("cit.profit"), "账面全年", book["profit"],
    ))


def _tax_rows(view: _BookView, vat: dict[tuple[int, int], Filing],
              result: CompareResult) -> None:
    """每季度：增值税、附加税**分开**比。

    **为什么拆开。** 账上增值税记在销项（应交）增值税、附加税记在税金及
    附加，**是两个科目**。合成一个「申报应纳 vs 账上计提」去比，差出来
    的钱说不清是增值税差还是附加税差 —— 而这两样在申报表上也是分开报的。
    """
    for filing in sorted(vat.values(), key=lambda f: (f.year or 0, f.quarter or 0)):
        year, quarter = filing.year, filing.quarter

        # 增值税：申报表的「应纳税额合计」对账上配好的增值税科目余额。
        declared_vat = filing.value("vat.tax.total")
        book_vat = view.account_balance(
            year, quarter * 3 - 2, quarter * 3, "vat")
        result.rows.append(DiffRow(
            "税额", year, quarter,
            "申报增值税应纳 vs 账上增值税余额",
            "申报增值税应纳", declared_vat, "账上增值税余额",
            book_vat["vat"] if book_vat else None,
        ))

        # 附加税：城建税 + 教育费附加 + 地方教育附加，对账上附加税科目。
        declared_sur = _pct([filing.value(c) for c in VAT_SURCHARGE_CODES])
        book_sur = view.accrual(year, quarter * 3 - 2, quarter * 3, "surcharge")
        result.rows.append(DiffRow(
            "税额", year, quarter,
            "申报附加税 vs 账上附加税计提",
            "申报附加税", declared_sur, "账上附加税计提",
            book_sur["surcharge"] if book_sur else None,
        ))


def _cross_form(vat: dict[tuple[int, int], Filing],
                cit_q: dict[tuple[int, int], Filing],
                result: CompareResult) -> None:
    """同期两张表之间的对齐：增值税 vs 所得税。

    两条线，各管一段：

    * **本年累计**：增值税表自己带「本年累计」列，所得税预缴表那一列就是累计。
      两边直接比 —— 不依赖别的季度，上一季度的表缺了也照样比。
    * **当季**：所得税预缴表只有累计列，当季数要「本季累计 − 上季累计」倒推。
      上一季度的表不在，就推不出当季数。

    两条都要：用户盯的恰恰是「增值税申报 20 万、所得税当季 30 万」这种对不上，
    而它要靠倒推那条线才看得见；反过来，累计那条线在缺上一季度表时还在，
    比只看当季更不漏。
    """
    for (year, quarter), filing in sorted(vat.items()):
        other = cit_q.get((year, quarter))
        if other is None:
            continue
        result.rows.append(DiffRow(
            "申报表之间", filing.year, quarter,
            "同期累计：增值税本年累计 vs 所得税本年累计",
            "增值税本年累计", _pct([filing.ytd(c) for c in VAT_SALES_CODES]),
            "所得税本年累计", other.value("cit.revenue"),
        ))

        cumulative = other.value("cit.revenue")
        if quarter > 1:
            previous = cit_q.get((year, quarter - 1))
            if previous is None:
                continue  # 缺上一季度的表，推不出当季数（缺表另有提示）
            before = previous.value("cit.revenue")
            if cumulative is None or before is None:
                continue
            cumulative = cumulative - before
            if cumulative < 0:
                result.notices.append(
                    f"{filing.label()}：所得税本年累计比上一季度还小，"
                    "申报表本身可能填错了，当季收入不作比较")
                continue
        result.rows.append(DiffRow(
            "申报表之间", filing.year, quarter,
            "同期：增值税销售额 vs 所得税申报收入（当季）",
            "增值税申报销售额", _pct([filing.value(c) for c in VAT_SALES_CODES]),
            "所得税当季营业收入", cumulative,
            note="所得税当季数 = 本季累计 − 上季累计",
        ))


#: 季度结束后的申报宽限。20 天后才把「没上传」当成缺表，避免刚过季末
#: 就催一份可能还在申报期内的表；宁可晚报，不误报。
_FILING_GRACE_DAYS = 20


def _filing_due(year: int, quarter: int) -> date:
    """这一季的申报表最早从哪天起算「应该已经上传」。"""
    if year == date.max.year and quarter == 4:
        return date.max
    next_month = date(year, quarter * 3 + 1, 1) if quarter < 4 else date(year + 1, 1, 1)
    return next_month + timedelta(days=_FILING_GRACE_DAYS)


def _expected_quarters(year: int, today: date, covers) -> list[int]:
    """这一年**应该**有申报表的季度。

    两个上限，缺一不可：
    * **已过申报期**才算（第 4 季度要等到次年 1 月下旬）；
    * **账套没有会计期间的季度**不算（7 月开业的公司不用补 1、2 季度）。

    往年不给「已过申报期」额外放行：它们的到期日本来就都在过去，用同一条
    判据就行 —— 免得每年 1 月上旬，上一年的第 4 季度被提前报成缺表。
    """
    return [q for q in range(1, 5)
            if today >= _filing_due(year, q) and covers(year, q)]


def _missing_filings(filings: list[Filing],
                     vat: dict[tuple[int, int], Filing],
                     cit_q: dict[tuple[int, int], Filing],
                     cit_y: dict[int, Filing], result: CompareResult,
                     view: _BookView, today: date | None = None) -> None:
    """一年四季度、每季两张表（增值税 + 所得税预缴），缺哪张就说哪张。

    **年份是连续的**：从档案里最早的一年到最晚的一年逐年检查。中间某一年
    一份文件都没有（如 2022、2024 有、2023 空）也要报，不能因为那一年没有
    任何申报表就跳过 —— 那正是最该发现的缺口。往后**不猜**：账套还没开业
    的年份不报；但**今年要查**（今年一份都没传是最该被看见的情况）。
    四个季度都有上传（哪怕某一类缺）时，再要求一份整年度所得税年报；
    季度都没齐、或账套本来就没有完整四季时，不催年报。
    """
    today = today or business_today()
    if not filings:
        return
    years = {f.year for f in filings if f.year}
    if today.year >= result.book_start_year:
        years.add(today.year)   # 今年一份没传，也要说
    years = sorted(years)

    def covers(year: int, quarter: int) -> bool:
        """账套起始年之前不算「没有期间」。

        账套 2026 年才建，档案里却有一份 2025 年度年报 —— 那年的申报是历史
        账的事，账套没有 2025 年的会计期间才是常态。照「没期间就不查」办，
        那一年会被整年跳过，缺什么都不知道。
        """
        return (year < result.book_start_year
                or view.covers_quarter(year, quarter))

    for year in range(years[0], years[-1] + 1):
        expected = _expected_quarters(year, today, covers)
        if not expected:
            continue

        missing_vat = [q for q in expected if (year, q) not in vat]
        missing_cit = [q for q in expected if (year, q) not in cit_q]
        parts = []
        if missing_vat:
            parts.append(f"增值税第 {'、'.join(map(str, missing_vat))} 季度")
        if missing_cit:
            parts.append(f"所得税第 {'、'.join(map(str, missing_cit))} 季度")
        if parts:
            result.notices.append(f"{year} 年缺季度申报表：" + "；".join(parts))

        uploaded = {q for (y, q) in list(vat) + list(cit_q)
                    if y == year and q in expected}
        if len(expected) == 4 and uploaded == set(expected) and year not in cit_y:
            result.notices.append(
                f"{year} 年四个季度都有申报，但缺整年度所得税年报")


def _annual_vs_quarter(vat: dict[tuple[int, int], Filing],
                       cit_q: dict[tuple[int, int], Filing],
                       cit_y: dict[int, Filing], result: CompareResult) -> None:
    """年度表与季度表对齐：四个季度之和 vs 年报。"""
    for year, annual in sorted(cit_y.items()):
        quarters = {q: f for (y, q), f in vat.items() if y == year}
        if len(quarters) == 4:
            total = _pct([_pct([f.value(c) for c in VAT_SALES_CODES])
                          for f in quarters.values()])
            result.rows.append(DiffRow(
                "年度与季度", year, None, "四个季度增值税销售额之和 vs 年报营业收入",
                "四个季度销售额合计", total,
                "年报营业收入", annual.value("cit.revenue"),
            ))
        # 季度缺表由 _missing_filings 统一报，这里不再重复一条「未对齐」。
        last = cit_q.get((year, 4))
        if last is not None:
            result.rows.append(DiffRow(
                "年度与季度", year, None, "第 4 季度所得税累计 vs 年报营业收入",
                "第 4 季度本年累计", last.value("cit.revenue"),
                "年报营业收入", annual.value("cit.revenue"),
            ))


def _self_checks(filings: list[Filing], result: CompareResult) -> None:
    """单份表内部自洽（勾稽关系）。"""
    for filing in filings:
        checks = F.SELF_CHECKS.get(filing.form, ())
        for check in checks:
            right = filing.value(check.right)
            parts = [filing.value(c) for c in check.left]
            if check.subtract:
                subs = ((check.subtract,) if isinstance(check.subtract, str)
                        else check.subtract)
                parts += [(-v if v is not None else None) for v in
                          (filing.value(c) for c in subs)]
            left = _pct(parts)
            if left is None and right is None:
                continue
            result.rows.append(DiffRow(
                "表内勾稽", filing.year, filing.quarter,
                check.label,
                "按分项算", left, "表上填的", right,
                note=filing.filename,
            ))
