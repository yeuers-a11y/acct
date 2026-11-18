"""MCP 分析类工具：收支趋势、内置报表渲染。

**这一块为什么存在。**
前两类工具回答的是「看到了什么」（有哪些账套、哪些凭证、余额是多少），
这一类回答的是「算出了什么」——今年收入费用怎么变、利润表长什么样。
外部 agent 要回答「今年收入/费用变化」这类问题，只有明细没有口径，
就会自己拿明细去加，**加出来的数与界面上的利润表对不上**。

所以这一类的规矩只有一条：**不自写聚合**。
收入/费用怎么切、方向怎么取正、区间发生额怎么累加、报表怎么求值 ——
全部委托给账簿引擎（``LedgerEngine``）与报表求值器
（``app/reports/evaluate.py``），本模块只做「入参翻译 + 出参整形」。

**两个工具的分工。**

* ``income_expense_trend`` —— 按月给出收入、费用、净额，并按科目类别拆分。
* ``render_report`` —— 直接渲染资产负债表 / 利润表（内置基线或账套自己的副本）。

**为什么工具 8 的年度合计不能用「本年累计相减」。**
账簿引擎的 ``dr_cum / cr_cum`` 是**本年**累计，每年 1 月归零
（``ledger/engine.py`` 的「本年借方累计」注释）。拿它做区间相减，
跨年时相减的是「本年累计 − 上年累计」，得到的是差值而不是本年的发生额 ——
**而且不报错**，只是一个偏小的数。所以年度合计与同比一律用
``range_movements``（区间内逐期累加，跨多少年都对）。

**本模块刻意不写 ``from __future__ import annotations``。**
MCP SDK 解析工具注解时用的是**装饰器所在模块**（``base.py``）的全局命名空间，
而本模块的注解如果写成字符串，就会在那个命名空间里被求值 —— 报一个
看不懂的 ``NameError``。注解保持成对象就没有这个问题（``base.py`` 的
``mcp_tool`` docstring 里写了同一条纪律）。
"""
import logging
from decimal import Decimal
from typing import Annotated, Any, Optional

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import func, or_, select

from app.accounting.years import subjects_of
from app.core.config import settings
from app.core.money import money_str_or_text
from app.ledger.engine import LedgerEngine
from app.models import Period, ReportTemplate, Subject, Voucher
from app.mcp.caliber import (
    CATEGORY_CN,
    McpPeriodError,
    all_periods,
    current_period,
    find_period_by_code,
    money_str,
    money_value,
    orient,
    resolve_year,
)
from app.mcp.coverage import coverage_note, voucher_coverage
from app.mcp.errors import McpBadRequest, McpError, McpNotFoundError
from app.mcp.schemas import (
    IncomeExpenseTrendResult,
    RenderReportResult,
)
from app.mcp.tools.base import (
    BookId,
    IncludeUnposted,
    PeriodCode,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    require_book,
)
from app.reports.evaluate import evaluate
from app.reports.formula import subject_calls

log = logging.getLogger("cwq")

ZERO = Decimal("0")
#: 参与损益汇总的科目类别。
#:
#: **只有损益类进损益两方**，资产、负债、权益类一律不进 —— 它们只是收入或
#: 费用的**对手方**，本身不代表任何方向。
#:
#: **为什么成本类（COST）不进。** 内置利润表覆盖的是 5001/5051/5111/5301
#: （收入）与 5401/5402/5403/5601/5602/5603/5711/5801（费用）—— **全是损益类**。
#: 成本类科目（4001 生产成本 / 4101 制造费用 / 4301 研发支出 / 4401 工程施工 /
#: 4403 机械作业）**不在利润表的任何一行里**，把它们算进费用，工具报出的
#: 「今年费用」就会比老板在利润表上看到的费用大 —— 而这种错**看着还挺合理**，
#: 是最难被发现的一类。
#:
#: 这几个成本类科目在用友 4-2-2 科目表里是**末级**（``is_leaf`` 由「有没有
#: 子科目」推导，它们没有子科目），所以**真的能记账**，不是永远为 0 的摆设。
#:
#: 排除它们之后，本工具有一条好用的不变式：**收入 − 费用 == 利润表的净利润**。
PL_CATEGORIES = ("PROFIT",)

#: 工具 8 的口径标识。取数走 ``LedgerEngine.for_report``（排除结转凭证），
#: 与利润表的口径一致。
TREND_CALIBER = "report"

TREND_DESCRIPTION = (
    "按月（或按季 / 按年）给出某个账套某一会计年度的收入、费用与净额"
    "（损益口径，已排除结转凭证）。"
    "金额单位为元、两位小数，以字符串承载。"
    "默认已记账与未记账的都统计（当期通常还没结账，未记账凭证是常态）；"
    "只看已记账请传 include_unposted=false。"
    "同比只比**同月区间**（本年有数的那几个月 vs 上一年同样的那几个月），"
    "比较的两段区间写在 yoy_basis 里；比不了就不给数字。"
    "book_ids 是**附加账套**（跨账套查询）：每本用同一个年度、同一套口径各算一遍，"
    "结果在 books[]（含每本的 status / coverage / notes 与失败原因）；"
    "顶层 series / yoy / coverage 仍只属于 book_id 那本。"
    "**本工具不给跨账套合计** —— 各账套的覆盖与年度不同，不要把它们的数相加。"
    "口径细节：只统计**损益类**科目（收入＝营业收入＋投资收益＋营业外收入；"
    "费用＝营业成本＋税金及附加＋销售/管理/财务费用＋营业外支出＋所得税费用；"
    "成本类科目不计入，与内置利润表一致），因此**收入 − 费用 == 利润表的净利润**；"
    "已排除结转凭证，与总账『本期发生额』的差额即结转凭证金额；"
    "年度合计按区间逐期累加（不是「本年累计相减」—— 本年累计每年 1 月归零）。"
)

REPORT_DESCRIPTION = (
    "渲染某个账套的报表：内置基线（资产负债表 BALANCE_SHEET / 利润表 INCOME_SHEET）"
    "或该账套自己的模板副本。返回列定义（顶层 columns[]）、行与单元格、"
    "单元格级公式报错，以及口径标注。"
    "默认已记账与未记账的都统计（当期通常还没结账，未记账凭证是常态）；"
    "只看已记账请传 include_unposted=false。"
    "如果 accounting_context.templates 里有 builtin=false 的用户模板，优先传它的 "
    "template_id；不要继续使用同名的内置模板。"
    "默认紧凑返回：只给有值的单元格，列信息在 columns[] 里声明一次，不给隐藏行；"
    "include_empty=true 给全部单元格，include_hidden=true 给隐藏行，"
    "include_formula=true 给公式。"
    "**质量校验**：模板引用了本科目表里没有的科目、科目类别与模板用法矛盾、"
    "资产负债表不平、利润表净利润与同口径收支趋势对不上，这四种情况都会直接"
    "报错、不返回可能错误的数字；确认要拿降级结果（quality=DEGRADED）再传 "
    "allow_degraded=true。"
    "book_ids 是**附加账套**（跨账套查询）：必须同时传**共同的 period_code** 与**内置 "
    "template_code**，附加账套只按账套自己那份内置基线渲染、逐本做质量校验，"
    "结果在 books[]（含每本的 status / quality / checks / notes 与失败原因）；"
    "顶层字段仍只属于 book_id 那本。跨账套**不合并报表行**，也拒绝模板、期间"
    "靠账套内 id（template_id / period_id）。"
)

#: 趋势工具支持的粒度。
#:
#: **为什么列在这里而不是散在各处。** 非法值以前是抛异常，异常又被 MCP 的
#: 协议层翻成 ``-32602``，调用方看到的是「结构不匹配」而不是「粒度不合法」。
#: 现在非法值直接回一条**列出合法取值**的参数错误。
GRANULARITIES = ("month", "quarter", "year")


# --------------------------------------------------------------------- 损益两方


def _category_wanted(category: Optional[str], wanted: Optional[list[str]]) -> bool:
    """这个科目类别要不要参与汇总。

    ``categories`` 允许写英文类别码（``PROFIT``），也允许写界面上
    显示的中文名（``损益``）—— agent 手里的类别词往往是中文，
    只认英文码的话它会传一个空列表进来，然后拿到一个空序列还以为是账上没钱。

    **注意只有损益类参与汇总**（见 ``PL_CATEGORIES``），所以按「成本 / COST」
    过滤会得到空序列 —— 那是口径决定的，不是查错了。
    """
    if not wanted:
        return True
    keys = {str(c).strip().upper() for c in wanted if str(c).strip()}
    if not keys:
        return True
    code = (category or "").upper()
    cn = CATEGORY_CN.get(category or "", category or "")
    return code in keys or cn in keys


def _pl_subjects(db, book_id: int, year: int,
                 categories: Optional[list[str]]) -> list[Subject]:
    """某一会计年度里**参与损益汇总**的末级科目。

    **年度必须显式。** 科目表每个会计年度各有一份（迁移 0032），2026 的
    ``5001`` 与 2027 的 ``5001`` 是两行、两个 id。拿错年度的 id **会被挡下**
    （结构化 400，并指出该 id 属于哪一年），不会静默返回空 —— 那是最坏的一种
    错（计划 §8.2 R8）。

    **为什么只取末级。** 凭证分录只允许挂末级科目（写路径
    ``accounting/vouchers.py`` 的末级科目关口），而账簿引擎把发生额**上卷**
    到各级父科目。于是「末级相加」等于「父科目的引擎值」—— 与利润表模板里
    ``科目("5602", "本年累计")`` 那一格取到的是同一个数。反过来把父级和末级
    一起加，同一笔钱会被算两遍，而且两遍的数都「像那么回事」。

    末级的判据用 ``parent_id``（谁是谁的父），而不是 ``is_leaf`` 字段 ——
    引擎的上卷也是按 ``parent_id`` 走的，两边用同一套判据才不会分叉。
    """
    subjects = subjects_of(db, book_id, year)
    child_ids = {s.parent_id for s in subjects if s.parent_id is not None}
    out: list[Subject] = []
    for s in subjects:
        if (s.category or "") not in PL_CATEGORIES:
            continue
        if s.id in child_ids:
            continue          # 上级科目：它的数引擎已经上卷过了，再加就是重复
        if not _category_wanted(s.category, categories):
            continue
        out.append(s)
    return out


def _split_totals(subjects: list[Subject],
                  moves: dict[int, tuple[Decimal, Decimal]]
                  ) -> tuple[Decimal, Decimal]:
    """把区间发生额拆成「收入 / 费用」两方。

    **方向判据照抄 ``reports/evaluate.py`` 的 ``_orient``**（:274-279）：
    ``subject.direction == "CREDIT"`` ⇒ 取 ``-signed``（收入类取正），
    否则取 ``signed``（成本费用类取正）。这里调的是 ``caliber.orient``，
    它与那一条是同一个规则。

    为什么不能自己判方向：判错一次，收入和费用就**互换**了，而数字看着
    仍然合理 —— agent 会拿着一个「收入是费用」的结论去回答老板。

    **收入 / 费用的归属**：自然方向为贷的（PROFIT 类的收入科目）算收入，
    为借的（成本费用类）算费用。资产、负债、权益类不参与（见 ``PL_CATEGORIES``）。

    返回：``(收入合计, 费用合计)``。

    **为什么不再按科目类别分桶**（2026-11-18 瘦身）：参与汇总的科目**全是
    损益类**（``PL_CATEGORIES``），分出来的桶恒为「损益」一个键，值与顶层
    的 income / expense 逐字相同 —— 12 期各带一份，占整个响应的 32%，零信息。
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


def _change_pct(current: Decimal, base: Decimal) -> Optional[str]:
    """同比变化百分比。**用 Decimal 算** —— 浮点会算出 13.999999999999998
    这种数，agent 念出来就是错的。基数是 0 时无解（返回 None，由调用方在
    ``notes`` 里说明）。"""
    if base == 0:
        return None
    value = ((current - base) / base * Decimal(100)).quantize(Decimal("0.01"))
    return f"{value:f}"


def _last_data_month(db, book_id: int, year: int,
                     include_unposted: bool) -> Optional[int]:
    """这个年度**有数到哪个月**（月份号 1~12）；一年一张凭证都没有时是 None。

    **为什么同比要它。** 本年只有 1~9 月有数、上一年 12 个月都有数时，拿整年
    比整年是「9 个月比 12 个月」—— 得到的百分比看着精确，比的却不是同一件事
    （评估报告 P1-5）。所以同比只比**同月区间**。

    **口径跟着取数口径走**：默认**已记账与未记账都数**（未记账的那几个月也算
    「有数」）；只有 ``include_unposted=false`` 时才只数已记账凭证。
    """
    stmt = (
        select(func.max(Period.month))
        .join(Voucher, Voucher.period_id == Period.id)
        .where(Voucher.book_id == book_id, Period.year == year)
    )
    if not include_unposted:
        stmt = stmt.where(Voucher.status == "POSTED")
    month = db.scalar(stmt)
    return int(month) if month is not None else None


# --------------------------------------------------------------------- 工具 8


def _buckets(periods: list[Period], granularity: str) -> list[tuple[str, list[Period]]]:
    """把一年的期间按粒度分桶。

    返回 ``[(标签, 该桶的期间), ...]``，标签就是 ``series[].period``：

    * ``month``   → ``2026-03``
    * ``quarter`` → ``2026-Q2``
    * ``year``    → ``2026``

    **为什么按季 / 按年也要有。** 以前 ``granularity`` 只认 month，
    传 ``quarter`` 直接抛异常、又被协议层翻成 ``-32602``：调用方既拿不到
    想要的数据，也看不到「合法取值是什么」。
    """
    if granularity == "month":
        return [(p.code, [p]) for p in periods]
    if granularity == "quarter":
        out: list[tuple[str, list[Period]]] = []
        for p in periods:
            label = f"{p.year}-Q{(p.month - 1) // 3 + 1}"
            if out and out[-1][0] == label:
                out[-1][1].append(p)
            else:
                out.append((label, [p]))
        return out
    # year：一年只有一桶
    return [(str(periods[0].year), list(periods))]


# --------------------------------------------------------------------- 跨账套
#
# **跨账套只做「逐本给结果」，不做合计。**
# 合计要么是「未抵消汇总」，要么就是一个错数：各账套的期间覆盖、科目表
# 年度、模板、记账进度都可能不同，把它们的数直接相加，得到的不是任何
# 已定义的口径（方案 §P2-3 的合计前置条件、§0「不生成未经定义的集团合计」）。
# 所以这两个工具只把 `book_ids` 的账套各算一遍、放在 `books[]` 里，
# 顶层字段仍是锚点账套的含义 —— 旧调用一个字节都不变。


def _cross_book_members(tc, anchor_book_id: int,
                        book_ids: Optional[list[int]]) -> list[tuple[int, Any]]:
    """``book_ids`` → 真正要查的**附加账套**：去重、去掉锚点、限数量、逐个先鉴权。

    **为什么先全部鉴权**：任一账套没有权限时整次调用按既有授权错误返回，
    不返回其他账套的数 —— 否则一次 403 里夹着半份结果，等于把「哪些账套
    存在、查到了什么」漏给了没有权限的调用方（方案 §P2-3「权限与输入」）。
    """
    if book_ids is None:
        return []
    if not book_ids:
        raise McpBadRequest("book_ids 不要传空数组；查单账套请省略这个参数")
    ordered: list[int] = []
    for raw in book_ids:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise McpBadRequest(
                f"book_ids 里只能是账套 id（整数），收到的是 {raw!r}") from None
        if value <= 0:
            raise McpBadRequest(f"book_ids 里的账套 id 必须为正整数，收到的是 {value}")
        # 锚点已经在顶层算过一次；重复 id 不重复取数。
        if value == int(anchor_book_id) or value in ordered:
            continue
        ordered.append(value)
    limit = int(settings.mcp_max_cross_books)
    if len(ordered) > limit:
        raise McpBadRequest(
            f"这次带了 {len(ordered)} 个附加账套，超过单次上限 {limit} 个；"
            "请拆成多次查询")
    return [(book_id, require_book(tc, book_id)) for book_id in ordered]


def _trend_one_book(tc, book_id: int, year: int, gran: str,
                    categories: Optional[list[str]], include_unposted: bool,
                    *, member: bool = False) -> dict[str, Any]:
    """**一本账**的收支趋势。单账套与跨账套共用这一份。

    ``member=True``（附加账套）时：这个年度没有会计期间、或者有期间但
    该年没有可参与损益汇总的科目，都**不抛错** —— 返回 ``status``
    （``NO_PERIOD`` / ``NO_CHART``）与一条说明，让整次跨账套调用继续。
    这两种情况都是**未知，不是 0**：把「这本账还没建科目表」报成「收支为 0」
    是这张表最容易犯也最难发现的错。

    锚点（``member=False``）保持原来的行为：没有期间直接报参数错误。
    """
    periods = [p for p in all_periods(tc.db, book_id) if p.year == year]
    if not periods:
        every = all_periods(tc.db, book_id)
        span = (f"{every[0].code} ~ {every[-1].code}" if every else "（该账套还没有会计期间）")
        message = f"该账套没有 {year} 年的会计期间（现有期间：{span}）"
        if not member:
            raise McpBadRequest(message)
        return {"status": "NO_PERIOD", "series": [], "yoy": None, "yoy_basis": None,
                "coverage": None, "year": year,
                "notes": [f"该账套没有 {year} 年的会计期间（现有期间：{span}）—— "
                          "这一年的收支是**未知**，不是 0。"],
                "error": {"code": "no_period", "message": message}}

    subjects = _pl_subjects(tc.db, book_id, year, categories)
    if member and not subjects and not _pl_subjects(tc.db, book_id, year, None):
        message = (f"该账套 {year} 年的科目表里没有可参与损益汇总的末级科目"
                   "（年度初始化可能还没做完）")
        return {"status": "NO_CHART", "series": [], "yoy": None, "yoy_basis": None,
                "coverage": None, "year": year,
                "notes": [f"{message} —— 这一年的收支是**未知**，不是 0。"],
                "error": {"code": "no_chart", "message": message}}

    coverage = voucher_coverage(tc.db, book_id, periods,
                                 include_unposted=include_unposted)
    cov_note = coverage_note(coverage)

    # **口径定义放在工具描述里，不在这里复读** —— 这几条每次调用都一模一样，
    # 而描述只在连接时进一次上下文（2026-11-18 瘦身）。
    notes = [
        "本次口径：%s；金额单位元、两位小数，负数是红字（冲销）。" % (
            "已记账与未记账都统计" if include_unposted
            else "只统计**已记账**（POSTED）凭证"),
    ]
    if cov_note:
        # **放在最前面**：零值的解释比零值本身更重要。
        notes.insert(0, cov_note)
    if not subjects:
        unfiltered = _pl_subjects(tc.db, book_id, year, None)
        if unfiltered:
            labels = "、".join(str(c) for c in (categories or []))
            notes.append(
                f"categories={labels} 的类别过滤把 {year} 年的损益科目全部排除了"
                f"（账套实际有 {len(unfiltered)} 个可参与汇总的末级损益科目）；"
                "返回的数全为 0 是过滤造成的，不是账套没有损益科目。")
        else:
            notes.append(
                f"该账套 {year} 年的科目表里没有可参与损益汇总的末级科目，返回的数全为 0。")
    if coverage["completeness"] == "NONE":
        notes.insert(
            1, f"{year} 年这个区间里一张凭证都没有（连未记账的也没有）—— "
               f"下面的 0 是「没有业务」，不是「算错了」。")

    series: list[dict[str, Any]] = []
    any_nonzero = False

    # **报表口径**：排除结转凭证。与 ``for_ledger`` 的差额恰是结转凭证金额。
    # 引擎是只读的（实例内记忆化），本模块一次调用只建一个。
    eng = LedgerEngine.for_report(tc.db, book_id, include_unposted)
    ids = [s.id for s in subjects]

    if ids:
        # 先把整年的发生额算出来 —— 它覆盖的区间最大，引擎的聚合缓存命中它
        # 之后，各桶的那几次调用就不用再发 SQL 了。
        eng.range_movements(ids, periods[0].ord, periods[-1].ord)

    for label, bucket in _buckets(periods, gran):
        # 没有可汇总的科目时也要把这一段列出来（全 0）——
        # 空序列会让 agent 以为「这个月不存在」，而不是「这个月没有发生额」。
        moves = eng.range_movements(ids, bucket[0].ord, bucket[-1].ord) if ids else {}
        income, expense = _split_totals(subjects, moves)
        series.append({
            "period": label,
            "income": money_str(income),
            "expense": money_str(expense),
            "net": money_str(income - expense),
        })
        if income != ZERO or expense != ZERO:
            any_nonzero = True

    # **有凭证、收支却全 0**：只做余额类/往来类调整的账就是这样（实测：
    # 一本 28 张调账凭证的账，series 12 期全 0）。没有这句，agent 会把
    # 「收支全 0」读成「账没记」。
    #
    # **这段必须在 series 算完之后**：``any_nonzero`` 是上面那个循环里攒的。
    if coverage["completeness"] != "NONE" and subjects and not any_nonzero:
        notes.append(
            f"{year} 年这个区间里有 {coverage['posted_vouchers']} 张已记账、"
            f"{coverage['unposted_vouchers']} 张未记账凭证，但**没有一笔落在损益科目上**"
            "（只做余额类/往来类调整的账就是这样）—— 收支全 0 是业务构成如此，"
            "不是账没记。")

    # 同比：与**上一年同月区间**比。上一年用**它自己那一年的科目表** ——
    # 科目 id 跨年不通用，拿本年的 id 去查上年的分录只会静默返回 0。
    #
    # **为什么只比同月区间**（评估报告 P1-5）：本年只有 1~9 月有数、上一年
    # 12 个月都有数时，拿整年比整年是「9 个月比 12 个月」—— 得到的
    # 「同比 -58.61%」会被直接写进汇报，而它比的不是同一件事。所以同比比的是
    # **本年有数的那几个月 vs 上一年同样的那几个月**；上一年缺月份时，
    # 只比两年都有的月份（宁可少比，也不要拿不等长的两段凑一个百分比）。
    yoy: Optional[dict[str, Any]] = None
    yoy_basis: Optional[str] = None
    prev_year = year - 1
    prev_periods = [p for p in all_periods(tc.db, book_id) if p.year == prev_year]
    prev_subjects = _pl_subjects(tc.db, book_id, prev_year, categories)
    last_month = _last_data_month(tc.db, book_id, year, include_unposted)
    cur_months = {p.month for p in periods
                  if last_month is None or p.month <= last_month}
    common = sorted(cur_months & {p.month for p in prev_periods})
    if not prev_periods:
        notes.append(f"上一年（{prev_year}）在本账套没有会计期间，无法计算同比。")
    elif not prev_subjects:
        # **类别过滤可能把上一年排空** —— 那是调用方自己传的选择，不是
        # 「上一年没有科目表」（那句假事实会被 agent 直接念给会计）。
        if categories and _pl_subjects(tc.db, book_id, prev_year, None):
            labels = "、".join(str(c) for c in categories)
            notes.append(
                f"上一年（{prev_year}）的损益科目被你传的类别过滤（{labels}）"
                "全部排除了，无法计算同比。")
        else:
            notes.append(f"上一年（{prev_year}）在本账套没有科目表，无法计算同比。")
    elif not common:
        notes.append(
            f"上一年（{prev_year}）与本年（{year}）没有共同的会计月份，"
            "无法按同月区间比较，同比不给数字。")
    else:
        cur_window = [p for p in periods if p.month in common]
        prev_window = [p for p in prev_periods if p.month in common]
        yoy_basis = (f"{cur_window[0].code}~{cur_window[-1].code} vs "
                     f"{prev_window[0].code}~{prev_window[-1].code}")
        prev_ids = [s.id for s in prev_subjects]
        prev_moves = eng.range_movements(
            prev_ids, prev_window[0].ord, prev_window[-1].ord)
        prev_income, prev_expense = _split_totals(prev_subjects, prev_moves)
        # 本年**同一区间**的数：窗口外的月份不参与比较。
        cur_ids = [s.id for s in subjects]
        cur_moves = eng.range_movements(
            cur_ids, cur_window[0].ord, cur_window[-1].ord)
        cur_income, cur_expense = _split_totals(subjects, cur_moves)
        if prev_income == 0 and prev_expense == 0:
            notes.append(f"上一年（{prev_year}）没有损益发生额，无法计算同比。")
        else:
            excluded = coverage["excluded_unposted_vouchers"]
            # **「这一年还有未记账凭证」才是这条保护的判据**，不是「有被排除的
            # 一侧」—— 默认口径下 excluded 恒为 0，只按它判的话整段保护失效，
            # 「本年只录了一张未记账的资产负债表凭证、损益一张没录」就会裸给
            # 一个 -100%（把「账还没记」说成「收入归零」）。
            drafts = coverage["unposted_vouchers"]
            shaky = bool(excluded or drafts)
            # 上一年（同比的**分母**）也在同一个 include_unposted 口径下算。
            # 不说一句，agent 会把「由上年草稿算出来的基数」当成定稿数。
            prev_drafts = (voucher_coverage(
                tc.db, book_id, prev_window,
                include_unposted=include_unposted)["unposted_vouchers"] or 0)
            if prev_drafts:
                notes.append(
                    f"同比的**上一年基数**里也有 {prev_drafts} 张未记账凭证"
                    "（已计入基数）—— 分母同样不是定稿数。")
            suppressed = []
            income_pct = _change_pct(cur_income, prev_income)
            expense_pct = _change_pct(cur_expense, prev_expense)
            # **本年整个区间一张凭证都没有**（连未记账的也没有）：拿一个空
            # 区间与上一年比出来的 -100%，是把「账还没记」说成「收入归零」。
            # 期间是**整年预建**的，所以「今年刚开始记」与「今年真没业务」
            # 在这里长得一模一样 —— 这时最诚实的答案是「不给数字」。
            empty_year = coverage["completeness"] == "NONE"
            if empty_year:
                income_pct = None
                expense_pct = None
                notes.append(
                    f"本年（{year}）整个区间里一张凭证都没有，与上一年比出来的"
                    "「同比 -100%」是把「账还没记」说成「收入归零」，"
                    "因此本年不返回同比数字。")
            else:
                # 按侧保护：某一侧在**同比区间内**为 0（上一年那一侧有数）、
                # 而这一年还有未记账凭证时，那一侧的 -100% 是记账状态造成的
                # 假象；另一侧仍可正常给同比。
                if shaky and cur_income == 0 and prev_income != 0:
                    income_pct = None
                    suppressed.append("收入")
                if shaky and cur_expense == 0 and prev_expense != 0:
                    expense_pct = None
                    suppressed.append("费用")
                if suppressed:
                    side = "、".join(suppressed)
                    # 说「同比区间内」不说「本年」：这两个数只算两年公共月份的
                    # 那一段，账套启用月不是 1 月时，series 里是可能有数的。
                    if excluded:
                        notes.append(
                            f"{side}在同比区间内为 0，且该年还有 {excluded} 张未记账凭证"
                            f"没算进来 —— 此时的{side}「同比 -100%」是记账状态造成的假象，"
                            f"不是业务事实，因此不返回{side}同比数字。"
                            "要看含未记账的口径请传 include_unposted=true。")
                    else:
                        notes.append(
                            f"{side}在同比区间内为 0，而这一年还有 {drafts} 张凭证"
                            f"没记账（不限于损益类）—— 账可能还没记完，"
                            f"此时的{side}「同比 -100%」有可能是记账状态造成的假象"
                            f"（损益还没录全），不一定是业务事实，"
                            f"因此不返回{side}同比数字。")
            if income_pct is not None or expense_pct is not None:
                # **百分比连基数一起给**：只有百分比，agent 无法判断
                # -14.57% 是从 100 掉到 85，还是从 10000 掉到 8543。
                yoy = {"income_change_pct": income_pct,
                       "expense_change_pct": expense_pct,
                       "income_current": money_str(cur_income),
                       "income_previous": money_str(prev_income),
                       "expense_current": money_str(cur_expense),
                       "expense_previous": money_str(prev_expense)}
            if income_pct is None and "收入" not in suppressed and not empty_year:
                notes.append(f"上一年（{prev_year}）收入为 0，无法计算收入同比。")
            if expense_pct is None and "费用" not in suppressed and not empty_year:
                notes.append(f"上一年（{prev_year}）费用为 0，无法计算费用同比。")
    if yoy_basis and yoy is not None:
        notes.append(
            f"同比只比**同月区间**：{yoy_basis} —— 不是拿有数的这几个月去比"
            "上一年整整一年。")
    elif yoy_basis:
        # **没给数字时别再说「同比只比同月区间」** —— 那句话读起来像是一次
        # 已经发生的比较，而 yoy 是 null。区间仍然给出来（它是本应比较的那段）。
        notes.append(
            f"本次**没有**给同比数字（原因见上），本应比较的区间是 {yoy_basis}。")

    return {"status": "OK", "series": series, "yoy": yoy, "yoy_basis": yoy_basis,
            "coverage": coverage, "notes": notes, "year": year, "error": None}


@mcp_tool(name="income_expense_trend", description=TREND_DESCRIPTION)
def income_expense_trend(
    ctx: Context,
    book_id: BookId,
    year: Annotated[Optional[int], Field(
        description="会计年度；不传时取该账套**当前在记的那一年**（不是服务器日历年）")] = None,
    granularity: Annotated[str, Field(
        description="汇总粒度：month 按月 / quarter 按季 / year 按年",
        json_schema_extra={"enum": ["month", "quarter", "year"]})] = "month",
    categories: Annotated[Optional[list[str]], Field(
        description="只统计这些损益科目类别；可传英文码或中文名")] = None,
    include_unposted: IncludeUnposted = True,
    book_ids: Annotated[Optional[list[int]], Field(
        description="**附加账套**（跨账套查询）：book_id 仍是锚点且一起算。"
                    "每本的结果在 books[]，顶层 series / yoy / coverage 仍只属于锚点。"
                    "重复值去重、锚点可省；传空数组报参数错误。"
                    f"最多 {settings.mcp_max_cross_books} 个。"
                    "**本工具不给跨账套合计**，不要把各账套的数自行相加")] = None,
) -> IncomeExpenseTrendResult:
    """某一会计年度的收支趋势（按月 / 按季 / 按年）。

    入参：

    * ``book_id`` —— 账套 id（**必填**，可见性随令牌绑定用户的授权走）。
    * ``year`` —— 会计年度（不传时取该账套**当前在记的那一年**）。科目表每个
      年度各有一份，跨年请按年度显式指定。
    * ``granularity`` —— ``"month"``（默认）/ ``"quarter"`` / ``"year"``。
    * ``categories`` —— 可选的科目类别过滤（英文码或中文名）。
    * ``include_unposted`` —— 默认 ``true``（已记账与未记账都统计）。
      这一条以前没有，是「2026 年返回 12 期全 0、还给出同比 -100%」的
      直接原因（那一年的凭证一张都没记账）。现在**默认就把未记账的算进来**
      —— 当期通常还没结账，未记账凭证是常态，一次调用就该拿到完整事实，
      不必再补传参数重来一次；要退回只看已记账传 ``false``。无论开关如何，
      返回里都带 ``coverage`` 说明这次到底覆盖了多少张凭证 —— 零值不再
      是一句没有来由的话。
    * ``book_ids`` —— 可选的**附加账套**（跨账套）。每本用同一个 ``year``、
      同一套类别与记账口径各算一遍，放在 ``books[]``；顶层字段仍是锚点。
    """
    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)

    gran = (granularity or "").strip().lower()
    if gran not in GRANULARITIES:
        raise McpBadRequest(
            f"暂不支持的粒度「{granularity}」；可用取值：{'、'.join(GRANULARITIES)}")

    year = resolve_year(tc.db, book, year)

    anchor = _trend_one_book(tc, book_id, year, gran, categories, include_unposted)

    books: list[dict[str, Any]] = []
    for member_id, member_book in _cross_book_members(tc, book_id, book_ids):
        item = _trend_one_book(tc, member_id, year, gran, categories,
                               include_unposted, member=True)
        books.append({
            "book_id": member_id,
            "book_name": member_book.name,
            "status": item["status"],
            "year": item["year"],
            "coverage": item["coverage"],
            "series": item["series"],
            "yoy": item["yoy"],
            "yoy_basis": item["yoy_basis"],
            "notes": item["notes"],
            "error": item["error"],
        })

    notes = list(anchor["notes"])
    if books:
        notes.insert(0, (
            f"本次是**跨账套**查询：顶层 series / yoy / coverage 只属于锚点账套"
            f"（book_id={book_id}）；附加的 {len(books)} 本在 books[] 里，"
            "每本的口径说明只对那一本有效。本工具**不给跨账套合计** —— "
            "各账套的期间覆盖与科目表年度不同，把它们的数相加不是任何已定义的"
            "口径；不要把各账套的数自行相加当集团数报出去。"))

    tc.count(len(anchor["series"]))
    return envelope(IncomeExpenseTrendResult,
        caliber=TREND_CALIBER,
        notes=notes,
        year=year,
        series=anchor["series"],
        yoy=anchor["yoy"],
        yoy_basis=anchor["yoy_basis"],
        carry_forward_excluded=True,
        coverage=anchor["coverage"],
        books=books,
    )


# --------------------------------------------------------------------- 报表质量
#
# **为什么报表要有一道质量闸。**
# 报表最大的风险不是报错，是**算出一张看起来完全正常、结论却是错的表**：
#
# * 模板引用的科目在这本账里不存在 —— 引用它们的公式按 0 计算，合计照样算得出来；
# * 资产总计与负债和所有者权益总计对不上 —— 差几千万，返回体仍是一张格式完整的表；
# * 利润表净利润与同口径的收支趋势对不上 —— 两个工具给出两个净利润。
#
# 这三件事以前只以一条 warning 混在 ``notices[]`` 里，``errors`` 是空的 ——
# 不看 notices 的人会把错数当结论用（评估报告 P0-1）。
#
# **所以：校验不过就不给数字。** 默认直接报错（fail closed），调用方显式传
# ``allow_degraded=true`` 才拿得到降级结果（带 ``quality=DEGRADED`` 标记）。

#: 质量判定：全部校验通过。
QUALITY_OK = "OK"

#: 质量判定：有校验没过，**数字可能不完整或不对**。
QUALITY_DEGRADED = "DEGRADED"

#: 列口径 → 该列引用的科目**应当**是什么类别。
#:
#: **这是报表自己的业务语义，不是猜出来的映射**：损益列（本期金额/本年累计）
#: 里的科目只能是损益类；余额列（期末/年初）里的科目只能是资产/负债/权益类。
#: 科目表里同一个编码却是别的类别 ⇒ 模板在这本账上取到的是**另一个科目的数**
#: （「同码不同义」），而且**不报错**。
_COLUMN_CATEGORIES = {
    "PERIOD_AMOUNT": frozenset({"PROFIT"}),
    "YTD_AMOUNT": frozenset({"PROFIT"}),
    "BALANCE_CLOSING": frozenset({"ASSET", "LIABILITY", "EQUITY"}),
    "BALANCE_OPENING": frozenset({"ASSET", "LIABILITY", "EQUITY"}),
}

#: 双栏表（资产负债表）左栏只放资产类。
_LEFT_CATEGORIES = frozenset({"ASSET"})

#: 右栏（负债和所有者权益侧）只放负债类与权益类。
_RIGHT_CATEGORIES = frozenset({"LIABILITY", "EQUITY"})


def _column_sides(cols: list[dict]) -> dict[int, str]:
    """列号 → 侧别（LEFT 资产侧 / RIGHT 负债和所有者权益侧）。

    双栏表按 **STATIC 列**切成两半：第一个 STATIC 列起是左栏，第二个 STATIC
    列起是右栏。只有一张 STATIC 列的表（利润表）没有侧别，返回空字典。

    **为什么要有侧别。** 资产负债表的第 3 列与第 7 列**都叫「期末余额」**，
    光看列名分不出哪个是资产、哪个是负债。侧别 + 行的 ``right_label``
    合起来，agent 才知道右边那个数是什么。
    """
    starts = [i for i, c in enumerate(cols) if (c.get("kind") or "") == "STATIC"]
    if len(starts) < 2:
        return {}
    bounds = starts + [len(cols)]
    out: dict[int, str] = {}
    for n, side in enumerate(("LEFT", "RIGHT")):
        for c in cols[bounds[n]:bounds[n + 1]]:
            out[int(c["col_no"])] = side
    return out


def _cell_value(row: dict, kind: str) -> Optional[str]:
    """一行里某种口径（``BALANCE_CLOSING`` 等）那一格的值。"""
    for cell in row.get("cells") or []:
        if (cell.get("kind") or "") == kind:
            value = cell.get("value")
            return None if value is None else str(value)
    return None


def _pl_roots(db, book_id: int, year: int) -> list[Subject]:
    """损益类里**最顶层**的科目（父科目不是损益类，或没有父科目）。

    **为什么是顶层而不是末级。** 账簿引擎把分录与期初快照**上卷**到父科目
    （``ledger/engine.py::_query_movements``），而期初上卷的规则是
    「自身快照是基准、下级只补增量」—— 父科目身上的期初余额已经含着下级的数。
    末级相加与父科目的引擎值**不是同一个数**。这里要的是「账上还开着多少
    损益」，必须取顶层科目的引擎值。
    """
    subjects = subjects_of(db, book_id, year)
    profit_ids = {s.id for s in subjects if (s.category or "") in PL_CATEGORIES}
    return [s for s in subjects
            if s.id in profit_ids and s.parent_id not in profit_ids]


def _uncarried_profit(db, book_id: int, period: Period,
                      include_unposted: bool) -> Decimal:
    """期末**还没结转**的净损益（账簿口径：含结转凭证）。

    **为什么要有它。** 账没做期末结转时，资产比负债和所有者权益多出正好
    一份未结转的损益 —— 那**不是报表算错，是账还没关**。所以平衡校验的差额
    恰好等于它时，不能当成报表缺陷（否则每本没结转的账都渲染不出报表）。

    取**账簿口径**（``for_ledger``，含结转凭证）：结转过的损益科目余额是 0，
    没结转的才留着一份余额 —— 这正是「有没有结转」的判据。

    **符号。** 借贷相等的账里恒有：资产 − 负债与权益 = −（损益科目的**有符号**
    余额之和）。收入类记贷方（有符号余额为负）、费用类记借方（为正），
    整体取负之后正好是「净损益」。所以这里取有符号余额再取负 ——
    取正数会把费用算成收入（收入 + 费用 ≠ 净损益），差额的判据就废了。
    """
    roots = _pl_roots(db, book_id, period.year)
    if not roots:
        return ZERO
    eng = LedgerEngine.for_ledger(db, book_id, include_unposted)
    figures = eng.compute([s.id for s in roots], period.ord)
    total = ZERO
    for s in roots:
        f = figures.get(s.id)
        if f is None:
            continue
        total -= f.closing
    return total


def _net_profit_row(rows: list[dict]) -> Optional[dict]:
    """利润表里的「净利润」行。

    **按行名找，不按行号找**：行号会随模板改版变，「净利润」是这张表上真正
    认得的东西。找不到就不做这项校验（宁可少查一项，也不要查错一行）。
    """
    for row in rows:
        if "净利润" in (row.get("label") or ""):
            return row
    return None


def _profit_mismatch(db, book_id: int, period: Period, result: dict,
                      include_unposted: bool) -> Optional[Decimal]:
    """利润表「本年累计」的净利润 − 同口径（收支趋势）的净额。

    **为什么要比。** 内置利润表按**固定科目编码**取数（5001/5051/…），
    而收支趋势按**本科目表的损益类科目**汇总（``_pl_subjects``）。两者在
    标准科目表上相等；在**非标准科目表**上不相等 —— 那说明这份利润表没有
    覆盖本账的全部损益科目，净利润是错的（评估报告 P0-1 的验收 #2）。

    **返回的是差额**（不是布尔）：差多少要一起报出去，光说「对不上」没有用。
    """
    row = _net_profit_row(result.get("rows") or [])
    if row is None:
        return None
    subjects = _pl_subjects(db, book_id, period.year, None)
    if not subjects:
        return None
    year_periods = [p for p in all_periods(db, book_id) if p.year == period.year]
    if not year_periods:
        return None
    eng = LedgerEngine.for_report(db, book_id, include_unposted)
    ids = [s.id for s in subjects]
    moves = eng.range_movements(ids, year_periods[0].ord, period.ord)
    income, expense = _split_totals(subjects, moves)
    # 两边都按「两位小数」比：报表值已经舍入过，趋势净额要先舍入再比，
    # 否则 0.005 的尾差会被当成「对不上」。
    trend_net = money_value(money_str(income - expense))
    report_net = _cell_value(row, "YTD_AMOUNT")
    if report_net is None:
        return None
    return money_value(report_net) - trend_net


def _report_checks(db, book_id: int, template: ReportTemplate, result: dict,
                   period: Period, include_unposted: bool,
                   sides: dict[int, str]) -> tuple[dict, list[str]]:
    """报表质量校验。返回 ``(checks, reasons)``。

    **checks** 是给 agent 看的结构化判据（进 ``checks`` 字段）；
    **reasons** 是人话原因（一行一条），空列表＝全部通过。

    **哪些模板走哪些校验**（自定义模板不会被强制套用内置表的那一套）：

    * **缺科目 / 科目类别不符** —— 走**模板自己的结构**：公式引用了哪个编码、
      那个编码在本科目表里是什么类别、它被放在哪种口径的列上。这条与
      「这是不是内置表」无关，所以自定义模板同样适用。
    * **平衡校验** —— 只对**自己带「平衡校验」行**的模板生效（内置资产负债表
      有；没有这一行的自定义模板无从判断，不硬套）。
    * **利润表 vs 趋势** —— 只对**类型是利润表、且有「净利润」行**的模板生效。
    """
    checks: dict[str, Any] = {
        "balanced": None,
        "difference": None,
        "difference_reason": None,
        "missing_subject_codes": [],
        "incompatible_subject_codes": [],
        "profit_difference": None,
    }
    reasons: list[str] = []

    subjects = {s.code: s for s in subjects_of(db, book_id, period.year)}
    kind_of = {int(c["col_no"]): (c.get("kind") or "") for c in result.get("cols") or []}

    missing: list[str] = []
    incompatible: list[str] = []
    for row in result.get("rows") or []:
        for cell in row.get("cells") or []:
            col_no = int(cell.get("col_no") or 0)
            for code, _measure in subject_calls(cell.get("formula") or ""):
                subject = subjects.get(code)
                if subject is None:
                    # 模板引用了本科目表里没有的编码：引用它的公式按 0 计算。
                    if code not in missing:
                        missing.append(code)
                    continue
                allowed = _COLUMN_CATEGORIES.get(kind_of.get(col_no, ""))
                if not allowed:
                    continue
                if kind_of.get(col_no) in ("BALANCE_CLOSING", "BALANCE_OPENING"):
                    side = sides.get(col_no)
                    if side == "LEFT":
                        allowed = allowed & _LEFT_CATEGORIES
                    elif side == "RIGHT":
                        allowed = allowed & _RIGHT_CATEGORIES
                if (subject.category or "") not in allowed and code not in incompatible:
                    incompatible.append(code)

    checks["missing_subject_codes"] = missing
    checks["incompatible_subject_codes"] = incompatible
    if missing:
        reasons.append(
            f"模板引用了本科目表（{period.year} 年度）里不存在的 {len(missing)} 个科目编码"
            f"（{'、'.join(missing)}）—— 引用它们的公式按 0 计算，"
            "依赖这些科目的合计可能不对。")
    if incompatible:
        reasons.append(
            f"有 {len(incompatible)} 个科目编码的**类别**与模板用法矛盾"
            f"（{'、'.join(incompatible)}）—— 同一个编码在这本账里是另一个类别的科目，"
            "报表会静默取到另一个科目的数。")

    # -- 平衡校验（模板自带的「平衡校验」行）--
    for row in result.get("rows") or []:
        style = row.get("style") or {}
        # 「平衡校验」是**左半侧**的性质：安装双栏表时行级 kind 保持 ITEM，
        # 真正的标记在 ``kind_left``（见 ``seed/builtin_reports.py::_install_balance``）。
        if style.get("kind") != "CHECK" and style.get("kind_left") != "CHECK":
            continue
        raw = _cell_value(row, "BALANCE_CLOSING")
        if raw is None:
            break
        diff = money_value(raw)
        checks["difference"] = money_str(diff)
        if diff == 0:
            checks["balanced"] = True
            break
        uncarried = _uncarried_profit(db, book_id, period, include_unposted)
        if abs(diff - uncarried) < Decimal("0.005"):
            # 差额恰好是未结转的损益 —— 是**账还没关**，不是报表算错。
            checks["balanced"] = False
            checks["difference_reason"] = "未结转损益"
            break
        checks["balanced"] = False
        reasons.append(
            f"资产负债表不平：资产总计与负债和所有者权益（或股东权益）总计相差 "
            f"{money_str(diff)} 元，而且差额不是未结转损益造成的"
            f"（未结转损益 {money_str(uncarried)} 元）。"
            "差额可能来自**本模板没有覆盖的科目**（例如结转到了另一个"
            "「本年利润」科目），也可能来自账上本身的错账 —— 先核科目表再核账。")
        break

    # -- 利润表净利润 vs 同口径收支趋势 --
    if (template.type or "") == "INCOME_SHEET":
        diff = _profit_mismatch(db, book_id, period, result, include_unposted)
        if diff is not None:
            checks["profit_difference"] = money_str(diff)
            if diff != 0:
                reasons.append(
                    f"这份利润表的本年累计净利润与**同口径**（排除结转凭证）的收支趋势净额"
                    f"相差 {money_str(diff)} 元 —— 内置利润表按固定科目编码取数，"
                    "本科目表与它对不上时，这份利润表没有覆盖本账的全部损益科目。"
                    "本工具不猜科目映射，所以这里只报差额、不改数。")
    return checks, reasons


# --------------------------------------------------------------------- 工具 9


def _find_template(db, book_id: int, template_code: Optional[str],
                   template_id: Optional[int], *, builtin_only: bool = False) -> ReportTemplate:
    """找报表模板：**内置基线（book_id IS NULL）与该账套自己的副本都算数**。

    账套 fork 过模板之后，它的副本与内置基线**同一个 code** 两行
    （``report_template`` 上有两条唯一约束分别管这两种情况）。只查内置基线
    就查不到账套自己那份，只查账套自己的就查不到没 fork 过的账套 ——
    两个方向都会让 agent 拿到「模板不存在」。

    ``template_code`` 与 ``template_id`` 都给了以 **id** 为准（id 更精确）。

    ``builtin_only=True`` 只认内置基线 —— 跨账套查询的附加账套走这一支：
    自定义模板是**账套内**的东西，同一个 code 换个账套未必还有，而追加账套
    不该因为「它没 fork 过这张表」而失败。
    """
    if template_id is not None:
        tpl = db.get(ReportTemplate, template_id)
        if tpl is None or (tpl.book_id is not None and tpl.book_id != book_id):
            raise McpNotFoundError(f"报表模板不存在：{template_id}")
        return tpl

    code = (template_code or "").strip()
    if not code:
        raise McpBadRequest("必须指定 template_code（如 INCOME_SHEET）或 template_id")
    if builtin_only:
        tpl = db.scalar(
            select(ReportTemplate)
            .where(ReportTemplate.code == code, ReportTemplate.book_id.is_(None))
            .limit(1)
        )
        if tpl is None:
            raise McpNotFoundError(f"内置报表模板不存在：{code}")
        return tpl
    tpl = db.scalar(
        select(ReportTemplate)
        .where(
            ReportTemplate.code == code,
            or_(ReportTemplate.book_id.is_(None), ReportTemplate.book_id == book_id),
        )
        # 账套自己的副本优先：它才是这个账套在界面上看到的那一份。
        .order_by(ReportTemplate.book_id.is_(None))
        .limit(1)
    )
    if tpl is None:
        raise McpNotFoundError(f"报表模板不存在：{code}")
    return tpl


def _period_by_code(db, book_id: int, code: str) -> Period:
    """按 ``YYYY-MM`` 取期间。

    **口径以 caliber 为准**（它那条查询已经改成按 ``year`` / ``month`` 查了）。
    它的报错文案（「这个账套从 X 月起启用」）比「期间不存在」有用得多 ——
    agent 问 2026-01 而账套 2026-03 才启用，它需要知道是「没这个期间」
    还是「问错了年份」。

    ``caliber`` 抛的 ``McpPeriodError`` 由**错误层统一**翻成结构化 400
    （``errors.to_mcp_error`` 认它）—— 工具层不必各写一遍 try/except。
    """
    return find_period_by_code(db, book_id, code)


def _find_period(db, book_id: int, period_code: Optional[str],
                 period_id: Optional[int]) -> Period:
    """找会计期间。

    * 给了 ``period_id`` → 按主键找，**并核对是不是这个账套的** ——
      期间 id 是账套内连续的序号，拿别家账套的 id 来会被算成别的期间。
    * 给了 ``period_code`` → 按 ``YYYY-MM`` 找（找不到时 ``caliber`` 会说清
      「这个账套从哪个月起启用」）。
    * 都没给 → 取「当前在记的那一期」。

    两个都给了以 **id** 为准（id 更精确，不会歧义）。
    """
    if period_id is not None:
        period = db.get(Period, period_id)
        if period is None or period.book_id != book_id:
            raise McpNotFoundError(f"会计期间不存在：{period_id}")
        return period
    if period_code:
        return _period_by_code(db, book_id, period_code)
    period = current_period(db, book_id)
    if period is None:
        raise McpNotFoundError("该账套还没有会计期间")
    return period


def _cell_money(cell: dict) -> dict:
    """单元格的值统一成「两位小数的字符串」。

    报表求值器给出来的**已经是**两位小数的十进制字符串了（口径定在
    ``app/reports/evaluate.py``，审计 §3.26），这里再走一遍同一份实现，
    免得 MCP 变成「第三份口径」—— 界面、导出、MCP 三个出口必须是同一个数。

    公式留下的文本（不是金额）**原样带出去**，别把它改成 0 ——
    「这里有错」和「这里是零」是两件事。

    **舍入规则不在这里**：``money_str_or_text`` 是 ``app/core/money.py`` 里的
    唯一实现，报表通道（``app/reports/evaluate.py``）用的是同一份。
    """
    out = dict(cell)
    value = out.get("value")
    if value is None:
        return out
    out["value"] = money_str_or_text(value)
    return out


def _render_one_book(tc, book, template: ReportTemplate, period: Period, *,
                     include_unposted: bool, include_formula: bool,
                     include_empty: bool, include_hidden: bool,
                     allow_degraded: bool) -> dict[str, Any]:
    """**一本账**的一张报表（求值 → 质量闸 → 整形）。单账套与跨账套共用这一份。

    模板与期间由调用方先解析好：锚点照旧「账套副本优先」，附加账套只认
    内置基线（见 ``_find_template``）。质量闸不过时**照旧抛错**（
    ``constraint_violation``）—— 跨账套调用方接住它，把那本标成 DEGRADED。
    """
    book_id = book.id
    # **整张表都交给报表求值器** —— MCP 不自己算报表。
    # evaluate() 抛 HTTPException 时由 MCP 的错误层翻成结构化错误，
    # 这里**不要**自己 try/except 吞掉它。
    result = evaluate(tc.db, template.id, book, period, include_unposted)

    cols = result.get("cols") or []
    cols_by_no = {int(c["col_no"]): c for c in cols}
    sides = _column_sides(cols)

    # 口径标识按**这张表实际用了哪套取数口径**给：
    # 有「本期金额 / 本年累计」这类损益列 ⇒ 报表口径（排除结转凭证）；
    # 只有期末 / 年初余额列 ⇒ 账簿口径（含结转凭证，与总账逐分相同）。
    caliber = "report" if any(c.get("excludes_carry_forward") for c in cols) else "ledger"

    # 覆盖度**在质量闸之前就算好** —— 闸门拦下时回执里也要说得清「本次
    # 纳入了几张未记账凭证」，否则 agent 只看到「这张表不可信」，不知道
    # 差额是不是就来自那几张没记账的草稿。
    all_book_periods = all_periods(tc.db, book_id)
    if caliber == "report":
        coverage_periods = [p for p in all_book_periods
                            if p.year == period.year and p.ord <= period.ord]
        scope = "本年 1 月至本期"
    else:
        coverage_periods = [p for p in all_book_periods if p.ord <= period.ord]
        scope = "账套首期至本期"
    coverage = voucher_coverage(tc.db, book_id, coverage_periods,
                                include_unposted=include_unposted)

    # -- 质量校验：先判能不能给数，再整形 --
    checks, reasons = _report_checks(tc.db, book_id, template, result, period,
                                     include_unposted, sides)
    quality = QUALITY_OK if not reasons else QUALITY_DEGRADED
    if reasons and not allow_degraded:
        unposted = (coverage.get("unposted_vouchers") or 0)
        # **别把原因说死，也别给死路。** 差额常常来自「模板没覆盖的科目」
        # （某个自建科目、1901、成本类 4xxx），与这些凭证记没记账无关 ——
        # 同一张凭证记上账后报错一字不差。而「模板引用了不存在的科目 /
        # 科目类别矛盾」这两种结构性失败，换口径得到的是一字不差的同一个
        # 错误，那时再劝它传 include_unposted=false 就是空转。
        structural = bool(checks.get("missing_subject_codes")
                          or checks.get("incompatible_subject_codes"))
        hints = []
        if unposted:
            hints.append(
                f"本次含 {unposted} 张**未记账**凭证（还没入账，可能被改、被删）。")
        if not structural:
            hints.append("差额也可能来自**本模板没画到的科目**，与记账状态无关。")
            if unposted:
                hints.append("想先看已记账口径请传 include_unposted=false。")
        draft_hint = "".join(hints) + ("\n" if hints else "")
        raise McpBadRequest(
            "这份报表的质量校验没过，已拒绝返回可能错误的数字：\n"
            + "\n".join(f"{i}. {r}" for i, r in enumerate(reasons, start=1))
            + "\n" + draft_hint
            + "确认要拿降级结果（会带 quality=DEGRADED 标记）请传 allow_degraded=true；"
              "或者先修科目表 / 报表模板再问一次。",
            code="constraint_violation",
            detail={"quality": QUALITY_DEGRADED, "checks": checks,
                    "reasons": reasons, "coverage": coverage},
        )

    rows = []
    for row in result.get("rows") or []:
        if bool(row.get("hidden")) and not include_hidden:
            continue
        cells = []
        for cell in row.get("cells") or []:
            col_no = int(cell.get("col_no") or 0)
            col = cols_by_no.get(col_no) or {}
            if bool(col.get("hidden")) and not include_hidden:
                continue
            item = _cell_money(cell)
            value = item.get("value")
            error = item.get("error") or None
            if value is None and not error and not include_empty:
                # 空单元格不逐格重复：资产负债表 33 行 × 8 列里绝大多数格是空的，
                # 逐格返回一次是这张表变胖的主因。
                continue
            out = {"col_no": col_no, "value": value, "error": error}
            if include_formula:
                out["formula"] = item.get("formula")
            cells.append(out)
        rows.append({
            "row_no": row.get("row_no"),
            "label": row.get("label") or "",
            # 右半侧的行名（资产负债表的「负债和所有者权益」那一栏）。
            # 它只存在模板的 style 里 —— 以前整个 style 被丢掉，于是右半侧
            # 只有一串没有名字的数。
            "right_label": (row.get("style") or {}).get("label_right") or "",
            "indent": row.get("indent") or 0,
            "bold": bool(row.get("bold")),
            "hidden": bool(row.get("hidden")),
            "cells": cells,
        })

    columns = [{
        "col_no": int(c["col_no"]),
        "label": c.get("label") or "",
        "kind": c.get("kind") or "",
        "hidden": bool(c.get("hidden")),
        "side": sides.get(int(c["col_no"])),
    } for c in cols]

    # 口径标识与覆盖度在**质量闸之前**已经算好了（见上）—— 这里不再重算。
    cov_note = coverage_note(coverage)

    notes = [
        # **与界面比什么，取决于本次口径。** 写死成「差的就是未记账那部分」
        # 在 include_unposted=false 时就是假的（两边完全一样）。
        ("本表由报表求值器渲染，与界面上的报表**同一口径下**逐格一致 —— "
         "界面上的报表页只给已记账口径，本次含未记账，差的就是未记账凭证那部分。"
         if include_unposted else
         "本表由报表求值器渲染，与界面报表页（同样只给已记账口径）逐格一致 —— "
         "本次只含已记账凭证，两边数字应当完全相同。"),
        "金额单位为元、两位小数，以字符串承载；负数是红字（冲销），照原样保留符号。",
        "本次取数%s%s。"
        % ("包含" if include_unposted else "只含",
           "已记账与未记账凭证" if include_unposted else "已记账（POSTED）凭证"),
    ]
    if include_unposted and (coverage.get("unposted_vouchers") or 0) > 0:
        # **与 ledger_balance 的「预计余额」同一档定性。** 只写「包含未记账
        # 凭证」而不说这意味着什么，agent 会把这张表当正式报表报出去。
        # 但**不能说成整张表都是草稿**（只算有草稿的时候）：全已记账、已结账、
        # 空区间也这么写，会跟同一返回体的 coverage 打架。
        notes.append(
            "以上未记账凭证还没入账 —— 这张表里**含它们的金额**，是「草稿口径的"
            "预计报表」，不是已入账报表；它们记上账（或被改、被删）后这个数会变。"
            "只看已记账请传 include_unposted=false。")
    if cov_note:
        # **放在最前面**：口径解释比数字本身更重要 ——
        # 「数字和科目余额表对不上」的根因往往就在这里。
        notes.insert(0, cov_note)
    if not include_unposted and (coverage.get("excluded_unposted_vouchers") or 0):
        # **只看已记账会让「模板没覆盖到某个科目」变得看不见。** 质量闸比的是
        # 利润表与同口径趋势 —— 两边都只算已记账，草稿里的那个科目在两边都是
        # 0，闸门照样判 OK。不说一句，agent 会把「模板缺科目」当成「没有业务」。
        notes.append(
            "本次只看已记账：差额若全在未记账凭证里（比如模板没覆盖到的科目只在"
            "草稿上出现），这张表不会有任何信号 —— quality=OK 只说明按这个口径"
            "对得上，不代表模板覆盖了全部科目。")
    if reasons:
        # 降级结果（allow_degraded=true）必须**先说清它不可信**。
        notes.insert(0, "这份报表的质量校验没过（quality=DEGRADED），"
                        "下面的数字可能不完整或不对："
                        + "；".join(reasons))
    elif checks.get("difference_reason") == "未结转损益":
        # 差额恰好是未结转的损益 ⇒ 账还没关，不是报表算错。
        #
        # **但期间已结账时，这句话是错的**：已结账意味着结转跑过了，
        # 剩下的余额说明有些损益科目**根本没参与结转**（``carry_forward``
        # 被关掉，或历史脏标记）。照抄「结转之后两边就平了」会把人带去重复
        # 点「结转损益」—— 点多少次都不会变。2026-11-10 的 2026-08 就是这样。
        if period.locked:
            notes.insert(0, (
                f"这张表**不平**：资产总计与负债和所有者权益（或股东权益）总计相差 "
                f"{checks.get('difference')} 元，而差额恰好等于**未结转的损益**。"
                f"可是 {period.code} 已经结过账 —— 说明有损益科目的余额没被结转走，"
                "多半是科目表里有些损益科目没参与结转（「结转」标记是关的）。"
                "重复点「结转损益」不会变：要先把那些科目改成参与结转，"
                "反结账后重新结转，再结账。"))
        else:
            notes.insert(0, (
                f"这张表**不平**：资产总计与负债和所有者权益（或股东权益）总计相差 "
                f"{checks.get('difference')} 元，而差额恰好等于本期**未结转的损益** —— "
                "说明这本账还没做期末结转，结转之后两边就平了。"
                "表里的数按账上原样给出，不要把「不平」当成算错。"))
    if coverage_periods:
        notes.append(
            f"coverage 覆盖 {coverage_periods[0].code} ~ {coverage_periods[-1].code}"
            f"（{scope}）：这是本表数字实际依赖的取数区间，不只是当前期。")
    if caliber == "report":
        notes.append(
            "「本期金额」「本年累计」等损益列已排除结转凭证；"
            "这些列与总账 / 科目余额表的差额，即本期结转凭证金额。")
    else:
        notes.append("期末 / 年初余额列走账簿口径（含结转凭证），与总账、科目余额表逐分相同。")

    # 结转金额也是金额 ⇒ 统一成两位小数的字符串；本期没结转时保持 null
    # （null 与 0 是两件事：0 是「结转了一笔 0」，null 是「本期没有结转」）。
    carry = result.get("carry_forward_period_amount")
    carry = money_str(carry) if carry is not None else None
    if carry is not None:
        notes.append(f"本期结转凭证借方合计 {money_str(carry)} 元。")

    errors = result.get("errors") or []
    if errors:
        notes.append(f"有 {len(errors)} 个单元格的公式报错（见 errors），其余单元格照常算出。")
    if not include_formula:
        notes.append(
            "本次只返回报表数值与提示，不返回公式和样式；排查模板公式时请传 include_formula=true。")
    if not include_empty or not include_hidden:
        notes.append(
            "本次默认只返回**有值的单元格**，列信息在顶层 columns[] 声明一次；"
            "要全部单元格传 include_empty=true，要隐藏行（如平衡校验行）传 include_hidden=true。")
    if period.locked:
        notes.append("该期间已结账（locked=true），报表照读不误。")

    return {
        "caliber": caliber,
        "notes": notes,
        # DEGRADED 是「这张表本身不可信」，不是「调用失败」—— 调用方逐本报。
        "status": QUALITY_DEGRADED if quality == QUALITY_DEGRADED else QUALITY_OK,
        "fields": {
            "template": {
                "id": template.id,
                "code": template.code,
                "name": template.name,
                "type": template.type,
                "builtin": template.book_id is None,
            },
            "period": {
                "id": period.id,
                "code": period.code,
                "year": period.year,
                "month": period.month,
                "locked": bool(period.locked),
            },
            "quality": quality,
            "checks": checks,
            "columns": columns,
            "rows": rows,
            "carry_forward_excluded": bool(result.get("carry_forward_excluded")),
            "carry_forward_period_amount": carry,
            "notices": result.get("notices") or [],
            "errors": errors,
            "include_unposted": include_unposted,
            "coverage": coverage,
        },
    }


def _failed_report_book(member_id: int, member_book, status: str,
                        message: str, *, checks=None, coverage=None,
                        reasons=None, code: str = "") -> dict[str, Any]:
    """一个附加账套**没出表**时的 ``books[]`` 条目。

    原因分五类，**互不冒充**：``NO_PERIOD``（这本账没有这个期间）、
    ``NO_TEMPLATE``（没有这份内置模板）、``DEGRADED``（质量闸没过）、
    ``ERROR``（其他取数失败）。没有数的账套在这里**就是没有数**，
    不给 0 行、不给空表。
    """
    return {
        "book_id": member_id,
        "book_name": getattr(member_book, "name", "") or "",
        "status": status,
        "quality": QUALITY_DEGRADED if status == "DEGRADED" else None,
        "checks": checks,
        "coverage": coverage,
        "notes": list(reasons or ([message] if message else [])),
        "error": {"code": code or status.lower(), "message": message},
    }


@mcp_tool(name="render_report", description=REPORT_DESCRIPTION)
def render_report(
    ctx: Context,
    book_id: BookId,
    template_code: Annotated[Optional[str], Field(
        description="报表模板编码；内置为 BALANCE_SHEET/INCOME_SHEET，自定义模板请优先传 accounting_context.templates 里的 template_id")] = None,
    template_id: Annotated[Optional[int], Field(
        description="报表模板 id；优先使用它，可精确命中账套自定义模板")] = None,
    period_code: PeriodCode = None,
    period_id: Annotated[Optional[int], Field(
        description="期间 id；与 period_code 二选一，id 优先")] = None,
    include_unposted: IncludeUnposted = True,
    include_formula: Annotated[bool, Field(
        description="是否返回报表公式；默认 false，只返回行标题、列名和金额")] = False,
    include_empty: Annotated[bool, Field(
        description="是否返回没有数值的单元格；默认 false（紧凑输出：只返回有值的单元格）")] = False,
    include_hidden: Annotated[bool, Field(
        description="是否返回隐藏的行（如平衡校验行）与隐藏列；默认 false")] = False,
    allow_degraded: Annotated[bool, Field(
        description="质量校验没过时是否仍返回这张表；默认 false —— 校验不过直接报错，"
                    "不返回可能错误的数字。true 时返回的行带 quality=DEGRADED 标记")] = False,
    book_ids: Annotated[Optional[list[int]], Field(
        description="**附加账套**（跨账套查询）：book_id 仍是锚点且一起渲染。"
                    "跨账套时必须同时传共同的 period_code 与**内置** template_code，"
                    "并拒绝 template_id / period_id（那是账套内的 id）。"
                    "每本的结果在 books[]（独立渲染、不合并行），顶层仍只属于锚点。"
                    "重复值去重、锚点可省；传空数组报参数错误。"
                    f"最多 {settings.mcp_max_cross_books} 个")] = None,
) -> RenderReportResult:
    """渲染某个账套的报表。

    入参：

    * ``book_id`` —— 账套 id（**必填**）。
    * ``template_code`` / ``template_id`` —— 二选一。内置基线的 code 是
      ``BALANCE_SHEET``（资产负债表）与 ``INCOME_SHEET``（利润表）。
      如果 ``accounting_context.templates`` 里有 ``builtin=false`` 的用户模板，
      优先传它的 ``template_id``；同 code 时用户模板已经顶替内置模板。
    * ``period_code`` / ``period_id`` —— 二选一；都不传时取「当前在记的那一期」。
    * ``include_unposted`` —— 默认 ``true``（已记账与未记账都算，与总账、
      界面科目余额表的默认口径一致 —— 三处都含未记账）。这一条以前没有，
      于是「账还没记账」这件事
      在报表里看不出来：期初栏与期末栏会一起停在期初快照上、平衡校验照样
      是 0.00 —— 看着一切正常，其实整个数是记账状态决定的。现在**默认就
      含未记账**（当期还没结账，未记账凭证是常态），要退回只看已记账传
      ``false``；无论开关如何都带 ``coverage`` 说明覆盖度。
    * ``include_formula`` —— 默认 ``false``，只返回数值；排查模板时才传 ``true``。
    * ``include_empty`` / ``include_hidden`` —— 默认 ``false``：只返回**有值的
      单元格**，隐藏行（平衡校验行）与隐藏列不返回。列信息在顶层
      ``columns[]`` 声明一次，行里的单元格只带列号与值。
    * ``allow_degraded`` —— 默认 ``false``。**质量校验没过就不给数字**
      （直接报错）：模板引用了本科目表没有的科目、科目类别与模板用法矛盾、
      资产负债表不平、利润表净利润与同口径收支趋势对不上 —— 这四种情况都会
      让返回体「看起来完全正常、结论却是错的」。确认要拿降级结果（带
      ``quality=DEGRADED``）再传 ``true``。
    * ``book_ids`` —— 可选的**附加账套**（跨账套）：同一期间、各自内置基线
      独立渲染，放在 ``books[]``；顶层字段仍是锚点。
    """
    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)

    members = _cross_book_members(tc, book_id, book_ids)
    if members:
        # **跨账套必须是「同一张表、同一个期间」**，而这两样在账套之间只能用
        # 名字对齐：模板 id 与期间 id 都是账套内的序号（方案 §P2-4）。
        if template_id is not None:
            raise McpBadRequest(
                "跨账套查询不能用 template_id（它是账套内的 id）；"
                "请传内置 template_code")
        if period_id is not None:
            raise McpBadRequest(
                "跨账套查询不能用 period_id（它是账套内的 id）；"
                "请传共同的 period_code")
        if not (template_code or "").strip():
            raise McpBadRequest(
                "跨账套查询必须传内置 template_code（如 INCOME_SHEET）；"
                "自定义模板是账套自己的，不跨账套复用")
        if not (period_code or "").strip():
            raise McpBadRequest(
                "跨账套查询必须显式指定 period_code —— 各账套的「当前期」不同，"
                "不能用各自的当前期凑成同一个窗口")

    # 锚点照旧：账套自己的模板副本优先，期间按 id / code / 当前期解析。
    template = _find_template(tc.db, book_id, template_code, template_id)
    period = _find_period(tc.db, book_id, period_code, period_id)

    anchor = _render_one_book(
        tc, book, template, period,
        include_unposted=include_unposted, include_formula=include_formula,
        include_empty=include_empty, include_hidden=include_hidden,
        allow_degraded=allow_degraded)

    books: list[dict[str, Any]] = []
    for member_id, member_book in members:
        try:
            member_period = find_period_by_code(tc.db, member_id, period_code)
        except McpPeriodError as exc:
            books.append(_failed_report_book(
                member_id, member_book, "NO_PERIOD", exc.message, code="no_period"))
            continue
        try:
            # 附加账套**只认内置基线**：自定义模板与副本是账套自己的东西。
            member_template = _find_template(
                tc.db, member_id, template_code, None, builtin_only=True)
        except McpNotFoundError as exc:
            books.append(_failed_report_book(
                member_id, member_book, "NO_TEMPLATE", exc.message, code="no_template"))
            continue
        try:
            item = _render_one_book(
                tc, member_book, member_template, member_period,
                include_unposted=include_unposted, include_formula=include_formula,
                include_empty=include_empty, include_hidden=include_hidden,
                allow_degraded=allow_degraded)
        except McpBadRequest as exc:
            # 质量闸不过：这一本不给数字，但要把它自己的校验结论一起带出去 ——
            # 「为什么这本不可信」正是调用方要的。
            detail = exc.detail or {}
            books.append(_failed_report_book(
                member_id, member_book,
                "DEGRADED" if exc.code == "constraint_violation" else "ERROR",
                exc.message, checks=detail.get("checks"),
                coverage=detail.get("coverage"), reasons=detail.get("reasons"),
                code=exc.code))
            continue
        except McpError as exc:
            books.append(_failed_report_book(
                member_id, member_book, "ERROR", exc.message, code=exc.code))
            continue
        books.append({
            "book_id": member_id,
            "book_name": member_book.name,
            "status": item["status"],
            **item["fields"],
            "notes": item["notes"],
            "error": None,
        })

    notes = list(anchor["notes"])
    if books:
        notes.insert(0, (
            f"本次是**跨账套**查询：顶层 template / period / quality / columns / rows "
            f"只属于锚点账套（book_id={book_id}）；附加的 {len(books)} 本在 books[] 里，"
            "每本独立渲染、**没有合并报表行**，每本的口径说明只对那一本有效。"
            "**不要把各账套的行相加**当集团报表。"))

    tc.count(len(anchor["fields"]["rows"]))
    return envelope(RenderReportResult,
        caliber=anchor["caliber"],
        notes=notes,
        books=books,
        **anchor["fields"],
    )


# --------------------------------------------------------------------- 注册


def register(server) -> None:
    """把本模块的工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（``fn.__doc__``）—— 也就是装饰器上的
    那个常量。不在这里另写一份：写一份就会被 SDK 的「显式参数优先」规则
    静默覆盖，而覆盖掉的那份说明模型再也看不到。
    """
    add_readonly_tool(
        server, income_expense_trend, name="income_expense_trend",
        title="收支趋势")
    add_readonly_tool(
        server, render_report, name="render_report",
        title="渲染财务报表")


__all__ = ["income_expense_trend", "register", "render_report"]
