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
from app.core.money import MONEY_ROUNDING, money_str_or_text
from app.ledger.engine import LedgerEngine
from app.models import Period, ReportCell, ReportCol, ReportRow, ReportTemplate, Subject, Voucher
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
from app.mcp.coverage import (
    COMPLETENESS_FULL,
    COMPLETENESS_NONE,
    COMPLETENESS_PARTIAL,
    POSTING_BOTH,
    POSTING_POSTED_ONLY,
    coverage_note,
    voucher_coverage,
)
from app.mcp.errors import (McpBadRequest, McpError, McpNotFoundError,
                            no_periods_error)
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
    "负数是红字（冲销），不是「少收了一笔」。"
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
    "成本类科目不计入，与内置利润表一致）。**模板覆盖全部损益科目时**，"
    "收入 − 费用等于利润表的净利润；模板漏画了部分损益科目时，差额见 "
    "render_report 的 uncovered_subjects（质量闸会点名差在哪些科目上）；"
    "已排除结转凭证，与总账『本期发生额』的差额即结转凭证金额；"
    "年度合计按区间逐期累加（不是「本年累计相减」—— 本年累计每年 1 月归零）。"
    "**totals.subjects_included 给出「这次把哪些科目算成了收入/费用」**（按一级科目拆开，"
    "含各自金额与参与的末级科目个数）。判据是**末级科目的自然方向**（贷方自然方向="
    "收入），不是科目类别 —— 账套自定义科目表上「电费净收益」这类名字也在这里，"
    "看得见才不会被说反。"
    "**返回体形状（键名以这里为准）**：逐期序列在 `series[]`，跨账套时每本的结果在 `books[]`。"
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
    "**单元格公式求值报错**、资产负债表不平、利润表净利润与同口径收支趋势对不上，"
    "这五种情况都会直接报错、不返回可能错误的数字；确认要拿降级结果"
    "（quality=DEGRADED）再传 allow_degraded=true。"
    "**平衡校验只在模板带「平衡校验」行时做**（自定义模板删掉该行就没有这项检查，"
    "checks.balanced 为 null，不等于「已校验通过」）。"
    "book_ids 是**附加账套**（跨账套查询）：必须同时传**共同的 period_code** 与**内置 "
    "template_code**，附加账套一律按**全局内置基线**渲染（不读各账套自己 fork 的副本）、逐本做质量校验，"
    "结果在 books[]（含每本的 status / quality / checks / notes 与失败原因）；"
    "顶层字段仍只属于 book_id 那本。跨账套**不合并报表行**，也拒绝模板、期间"
    "靠账套内 id（template_id / period_id）。"
    "**同一张表里两类列口径不同**：损益列（本期金额 / 本年累计等）已排除结转凭证，"
    "与总账、科目余额表的差额即本期结转凭证金额；期末 / 年初余额列走账簿口径"
    "（含结转），与总账、科目余额表逐分相同。"
    "**返回体形状（键名以这里为准）**：报表行在 `rows[]`，列定义在 `columns[]`，"
    "跨账套时每本的结果在 `books[]`。"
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


def _validate_categories(categories: Optional[list[str]]) -> None:
    """``categories`` 只认**科目类别**，不认科目名 —— 认错了当场报错。

    **为什么不给一张全 0 的表。** 实测子代理传
    ``categories=["主营业务收入"]``（那是**科目名**）—— 返回体里 income 与
    expense 全是 0.00，notes 提了一句「类别过滤把损益科目全部排除了」，但整张
    表看起来就是「这本账没有收入」。**一张全 0 的表比一条明确的参数错误危险
    得多**：它不会被当成「参数写错了」，只会被当成「账上没钱」。
    """
    if not categories:
        return
    legal = sorted({*CATEGORY_CN.keys(), *CATEGORY_CN.values()})
    legal_up = {x.upper() for x in legal}
    bad = [str(c) for c in categories
           if str(c).strip() and str(c).strip().upper() not in legal_up
           and str(c).strip() not in legal]
    if bad:
        raise McpBadRequest(
            f"categories 只接受**科目类别**：{'、'.join(legal)}；"
            f"收到 {'、'.join(bad)} —— 那是科目名，不是类别。"
            "本工具的口径是「收入 − 费用 == 利润表净利润」，成本类科目不参与汇总。"
            "要按科目拆收入构成，不传 categories，改读 totals.subjects_included。")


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


def _subject_buckets(db, book_id: int, year: int, subjects: list[Subject],
                     moves: dict[int, tuple[Decimal, Decimal]]) -> list[dict[str, Any]]:
    """这次收支汇总**按一级科目**拆开。

    **为什么要有它。** 收入/费用的判据是**末级科目的自然方向**（贷方自然方向
    记收入），不是科目类别。账套自定义科目表上「电费净收益」「停车费收入」
    这些名字，调用方只能靠反推 —— 而反推错了就会把收入与费用说反，
    数字看着仍然合理。
    """
    by_id = {s.id: s for s in subjects_of(db, book_id, year)}
    buckets: dict[int, dict[str, Any]] = {}
    for s in subjects:
        root = s
        guard: set[int] = set()
        while root.parent_id and root.parent_id not in guard:
            guard.add(root.parent_id)
            parent = by_id.get(root.parent_id)
            if parent is None:
                break
            root = parent
        bucket = buckets.setdefault(root.id, {
            "code": root.code, "name": root.name, "category": root.category or "",
            "income": ZERO, "expense": ZERO, "subject_count": 0,
        })
        bucket["subject_count"] += 1
        dr, cr = moves.get(s.id, (ZERO, ZERO))
        value = orient(dr - cr, credit_natural=(s.direction == "CREDIT"))
        if s.direction == "CREDIT":
            bucket["income"] += value
        else:
            bucket["expense"] += value
    out = [
        {
            "code": b["code"], "name": b["name"], "category": b["category"],
            "income": money_str(b["income"]), "expense": money_str(b["expense"]),
            "subject_count": b["subject_count"],
        }
        for b in buckets.values()
    ]
    out.sort(key=lambda b: (-Decimal(b["income"]), -Decimal(b["expense"]), b["code"]))
    return out


def _change_pct(current: Decimal, base: Decimal) -> Optional[str]:
    """同比变化百分比（显式 BANKER 舍入）。基数 <= 0 时返回 None 避免符号反转误导。"""
    if base <= 0:
        return None
    value = ((current - base) / base * Decimal(100)).quantize(
        Decimal("0.01"), rounding=MONEY_ROUNDING)
    return f"{value:f}"


def _span_codes(periods: list[Period]) -> str:
    """把一组期间格式化成区间标签：连续月份写成 start~end，不连续时列出各期编码。"""
    if not periods:
        return ""
    if len(periods) == 1:
        return f"{periods[0].code}~{periods[0].code}"
    contiguous = all(
        periods[i].ord == periods[i - 1].ord + 1 for i in range(1, len(periods))
    )
    if contiguous:
        return f"{periods[0].code}~{periods[-1].code}"
    return ",".join(p.code for p in periods)


def _year_period_voucher_stats(
    db, book_id: int, periods: list[Period], include_unposted: bool
) -> tuple[dict[str, Any], dict[int, int], Optional[int], dict[int, tuple[int, int]]]:
    """单条 SQL 同时算出年度覆盖度、每期凭证数与最后有数月份（替代 3 次独立扫描）。

    第 4 个返回值是**每期的 (已记账, 未记账) 张数** —— 「这个月的账记完了吗」
    要靠它，不能靠「这个月有没有凭证」（租金账 2026-11 有 3 张未记账凭证，
    按「有没有凭证」看是「有数」，按「记完了吗」看是「几乎没记」）。
    """
    if not periods:
        return {
            "posting": POSTING_BOTH if include_unposted else POSTING_POSTED_ONLY,
            "posted_vouchers": 0,
            "unposted_vouchers": 0,
            "excluded_unposted_vouchers": 0,
            "excluded_posted_vouchers": 0,
            "periods_with_data": 0,
            "periods_total": 0,
            "completeness": COMPLETENESS_NONE,
        }, {}, None, {}

    period_ids = [p.id for p in periods]
    month_of = {p.id: p.month for p in periods}
    rows = db.execute(
        select(
            Voucher.period_id,
            func.count(Voucher.id).filter(Voucher.status == "POSTED"),
            func.count(Voucher.id).filter(Voucher.status != "POSTED"),
        )
        .where(Voucher.book_id == book_id, Voucher.period_id.in_(period_ids))
        .group_by(Voucher.period_id)
    ).all()

    posted = 0
    unposted = 0
    periods_with_data = 0
    per_period_in_scope: dict[int, int] = {}
    per_period_status: dict[int, tuple[int, int]] = {}
    last_month: Optional[int] = None
    for pid, p_cnt, u_cnt in rows:
        p_cnt = int(p_cnt or 0)
        u_cnt = int(u_cnt or 0)
        per_period_status[int(pid)] = (p_cnt, u_cnt)
        if p_cnt + u_cnt > 0:
            periods_with_data += 1
        posted += p_cnt
        unposted += u_cnt
        in_scope = (p_cnt + u_cnt) if include_unposted else p_cnt
        per_period_in_scope[pid] = in_scope
        if in_scope > 0:
            m = month_of.get(pid)
            if m is not None and (last_month is None or m > last_month):
                last_month = m

    in_scope_posted = posted
    in_scope_unposted = unposted if include_unposted else 0
    excluded_unposted = 0 if include_unposted else unposted
    if posted + unposted == 0:
        completeness = COMPLETENESS_NONE
    elif excluded_unposted > 0:
        completeness = COMPLETENESS_PARTIAL
    else:
        completeness = COMPLETENESS_FULL

    coverage = {
        "posting": POSTING_BOTH if include_unposted else POSTING_POSTED_ONLY,
        "posted_vouchers": in_scope_posted,
        "unposted_vouchers": in_scope_unposted,
        "excluded_unposted_vouchers": excluded_unposted,
        "excluded_posted_vouchers": 0,
        "periods_with_data": periods_with_data,
        "periods_total": len(periods),
        "completeness": completeness,
    }
    return coverage, per_period_in_scope, last_month, per_period_status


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
    every = all_periods(tc.db, book_id)
    periods = [p for p in every if p.year == year]
    if not periods:
        if not every:
            # **整本账一个期间都没有** —— 与余额表/明细账同一个事实、同一个码
            # （见 ``errors.no_periods_error``）。从前这里报 bad_request，而
            # 文案还把「还没有会计期间」套进「现有期间：」的括号里，读起来像
            # 参数写错了。
            if not member:
                raise no_periods_error()
            message = "该账套还没有会计期间"
            return {"status": "NO_PERIOD", "series": [], "totals": None,
                    "yoy": None, "yoy_basis": None, "coverage": None, "year": year,
                    "notes": [f"{message} —— 这一年的收支是**未知**，不是 0。"],
                    "error": {"code": "no_period", "message": message}}
        # 有期间、但没有**这一年**的：这是「年度问错了」，现有期间就是可改的
        # 方向 —— 所以仍报 bad_request，并把区间给出来。
        span = f"{every[0].code} ~ {every[-1].code}"
        message = f"该账套没有 {year} 年的会计期间（现有期间：{span}）"
        if not member:
            raise McpBadRequest(message)
        return {"status": "NO_PERIOD", "series": [], "totals": None, "yoy": None,
                "yoy_basis": None, "coverage": None, "year": year,
                "notes": [f"该账套没有 {year} 年的会计期间（现有期间：{span}）—— "
                          "这一年的收支是**未知**，不是 0。"],
                "error": {"code": "no_period", "message": message}}

    subjects = _pl_subjects(tc.db, book_id, year, categories)
    if member and not subjects and not _pl_subjects(tc.db, book_id, year, None):
        message = (f"该账套 {year} 年的科目表里没有可参与损益汇总的末级科目"
                   "（年度初始化可能还没做完）")
        return {"status": "NO_CHART", "series": [], "totals": None, "yoy": None,
                "yoy_basis": None, "coverage": None, "year": year,
                "notes": [f"{message} —— 这一年的收支是**未知**，不是 0。"],
                "error": {"code": "no_chart", "message": message}}

    # 单次聚合同时拿到年度 coverage、每期凭证数与最后有数月份。
    coverage, per_period_vouchers, last_month, per_period_status = (
        _year_period_voucher_stats(tc.db, book_id, periods, include_unposted))

    # **本期里账还没记完的期间**（还压着未记账凭证的月）—— 「这个月算不算数」
    # 与「这个月有没有凭证」是两件事。
    incomplete_periods: list[dict[str, Any]] = []
    for p in periods:
        p_cnt, u_cnt = per_period_status.get(p.id, (0, 0))
        if u_cnt > 0:
            incomplete_periods.append({
                "period": p.code,
                "vouchers": p_cnt + u_cnt,
                "posted": p_cnt,
                "unposted": u_cnt,
                "locked": bool(p.locked),
            })
    # **可比区间**：本年最后一个「有凭证、且都已记账」的期间。
    comparable_period = None
    for p in reversed(periods):
        p_cnt, u_cnt = per_period_status.get(p.id, (0, 0))
        if p_cnt + u_cnt > 0 and u_cnt == 0:
            comparable_period = p.code
            break
    cov_note = coverage_note(coverage)

    # 「含未记账」由 coverage_note 在真有未记账凭证时说、并带张数；单位与
    # 红字约定写在工具说明里。notes 从空开始，只装这次调用特有的事实。
    notes: list[str] = []
    if not include_unposted:
        notes.insert(0, "本次**只统计已记账**（POSTED）凭证。")
    if cov_note:
        notes.insert(0, cov_note)
    if not subjects:
        unfiltered = _pl_subjects(tc.db, book_id, year, None)
        if unfiltered:
            labels = "、".join(str(c) for c in (categories or []))
            notes.append(
                f"categories={labels} 的类别过滤把 {year} 年的损益科目全部排除了"
                f"（账套实际有 {len(unfiltered)} 个可参与汇总的末级损益科目）；"
                "返回的数全为 0 是过滤造成的，不是账套没有损益科目。"
                "本工具的口径只含**损益类**科目（成本类不参与汇总）；"
                "要按科目拆收入构成，读 totals.subjects_included。")
        else:
            notes.append(
                f"该账套 {year} 年的科目表里没有可参与损益汇总的末级科目，返回的数全为 0。")

    series: list[dict[str, Any]] = []
    any_nonzero = False
    empty_year = coverage["completeness"] == "NONE"

    # 仅查询本年窗口并按期间分组，1 次遍历算出所有月份、所有分桶与年度合计（不再 14× 调用）。
    eng = LedgerEngine.for_report(tc.db, book_id, include_unposted)
    ids = [s.id for s in subjects]
    by_period = (
        eng.range_movements_by_period(ids, periods[0].ord, periods[-1].ord)
        if (ids and not empty_year) else {}
    )
    monthly_cur: dict[int, tuple[Decimal, Decimal]] = {}
    for p in periods:
        pmoves = by_period.get(p.ord)
        monthly_cur[p.month] = _split_totals(subjects, pmoves) if pmoves else (ZERO, ZERO)

    total_income = ZERO
    total_expense = ZERO
    for label, bucket in _buckets(periods, gran):
        income = sum((monthly_cur[p.month][0] for p in bucket), ZERO)
        expense = sum((monthly_cur[p.month][1] for p in bucket), ZERO)
        has_v = any(per_period_vouchers.get(p.id, 0) > 0 for p in bucket)
        total_income += income
        total_expense += expense
        series.append({
            "period": label,
            "income": money_str(income),
            "expense": money_str(expense),
            "net": money_str(income - expense),
            "has_vouchers": has_v,
        })
        if income != ZERO or expense != ZERO:
            any_nonzero = True

    totals = {
        "income": money_str(total_income),
        "expense": money_str(total_expense),
        "net": money_str(total_income - total_expense),
    }
    # 「这次把哪些科目算成了收入/费用」要看得见 —— 见 _subject_buckets 的说明。
    year_moves: dict[int, tuple[Decimal, Decimal]] = {}
    for pmoves in by_period.values():
        for sid, (mdr, mcr) in pmoves.items():
            d, c = year_moves.get(sid, (ZERO, ZERO))
            year_moves[sid] = (d + mdr, c + mcr)
    totals["subjects_included"] = _subject_buckets(
        tc.db, book_id, year, subjects, year_moves)

    if not empty_year and subjects and not any_nonzero:
        total_unposted = (coverage["unposted_vouchers"]
                          + coverage["excluded_unposted_vouchers"])
        if coverage["excluded_unposted_vouchers"]:
            # 这几张没进统计：不能说「不是账没记」—— 损益分录可能就在里面。
            notes.append(
                f"{year} 年这个区间里有 {coverage['posted_vouchers']} 张已记账、"
                f"{total_unposted} 张未记账凭证；已记账的没有一笔落在损益科目上，"
                f"但还有 {coverage['excluded_unposted_vouchers']} 张未记账凭证没有"
                "纳入本次统计 —— 收支为 0 可能只是它们还没记账，不能据此判断"
                "账上本来没有损益业务。")
        else:
            notes.append(
                f"{year} 年这个区间里有 {coverage['posted_vouchers']} 张已记账、"
                f"{total_unposted} 张未记账凭证，但**没有一笔落在损益科目上**"
                "（只做余额类/往来类调整的账就是这样）—— 收支全 0 是业务构成如此，"
                "不是账没记。")

    yoy: Optional[dict[str, Any]] = None
    yoy_basis: Optional[str] = None
    prev_year = year - 1
    prev_periods = [p for p in every if p.year == prev_year]
    prev_subjects = _pl_subjects(tc.db, book_id, prev_year, categories) if prev_periods else []
    cur_months = {p.month for p in periods
                  if last_month is None or p.month <= last_month}
    common = sorted(cur_months & {p.month for p in prev_periods})
    if not prev_periods:
        notes.append(f"上一年（{prev_year}）在本账套没有会计期间，无法计算同比。")
    elif not prev_subjects:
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
        yoy_basis = f"{_span_codes(cur_window)} vs {_span_codes(prev_window)}"
        if empty_year:
            # 空年度直接跳过上一年聚合查询与草稿扫描，省去全套无效 DB 往返。
            notes.append(
                f"本年（{year}）整个区间里一张凭证都没有，与上一年比出来的"
                "「同比 -100%」是把「账还没记」说成「收入归零」，"
                "因此本年不返回同比数字。")
        else:
            # 严格按 common 月份求和（非连续月份不再误含中间缺口月）。
            cur_income = sum((monthly_cur[m][0] for m in common), ZERO)
            cur_expense = sum((monthly_cur[m][1] for m in common), ZERO)
            prev_ids = [s.id for s in prev_subjects]
            prev_by_period = eng.range_movements_by_period(
                prev_ids, prev_window[0].ord, prev_window[-1].ord)
            prev_income = ZERO
            prev_expense = ZERO
            for p in prev_window:
                pmoves = prev_by_period.get(p.ord)
                if pmoves:
                    inc, exp = _split_totals(prev_subjects, pmoves)
                    prev_income += inc
                    prev_expense += exp

            if prev_income == 0 and prev_expense == 0:
                notes.append(f"上一年（{prev_year}）没有损益发生额，无法计算同比。")
            else:
                excluded = coverage["excluded_unposted_vouchers"]
                drafts = coverage["unposted_vouchers"]
                shaky = bool(excluded or drafts)
                # 单条 COUNT 查上一年同比窗口内的未记账草稿（无论 include_unposted 开关）。
                prev_unposted = int(tc.db.scalar(
                    select(func.count(Voucher.id)).where(
                        Voucher.book_id == book_id,
                        Voucher.period_id.in_([p.id for p in prev_window]),
                        Voucher.status != "POSTED",
                    )
                ) or 0)
                if prev_unposted:
                    if include_unposted:
                        notes.append(
                            f"同比的**上一年基数**里也有 {prev_unposted} 张未记账凭证"
                            "（已计入基数）—— 分母同样不是定稿数。")
                    else:
                        notes.append(
                            f"上一年同月区间还有 {prev_unposted} 张未记账凭证未被纳入"
                            "（本次只看已记账）—— 同比分母可能随上一年记账变化。")
                suppressed: list[str] = []
                neg_bases: list[str] = []
                income_pct = _change_pct(cur_income, prev_income)
                expense_pct = _change_pct(cur_expense, prev_expense)
                if prev_income < 0:
                    neg_bases.append("收入")
                if prev_expense < 0:
                    neg_bases.append("费用")
                if shaky and cur_income == 0 and prev_income != 0:
                    income_pct = None
                    suppressed.append("收入")
                if shaky and cur_expense == 0 and prev_expense != 0:
                    expense_pct = None
                    suppressed.append("费用")
                if suppressed:
                    side = "、".join(suppressed)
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
                if neg_bases:
                    notes.append(
                        f"上一年（{prev_year}）{'、'.join(neg_bases)}基数为负（红字/冲销），"
                        "同比百分比会发生符号反转误导，因此百分比返回 null，请直接看绝对差额与基数。")
                cur_net = cur_income - cur_expense
                prev_net = prev_income - prev_expense
                if income_pct is not None or expense_pct is not None or neg_bases:
                    yoy = {
                        "income_change_pct": income_pct,
                        "expense_change_pct": expense_pct,
                        "income_current": money_str(cur_income),
                        "income_previous": money_str(prev_income),
                        "income_delta": money_str(cur_income - prev_income),
                        "expense_current": money_str(cur_expense),
                        "expense_previous": money_str(prev_expense),
                        "expense_delta": money_str(cur_expense - prev_expense),
                        "net_current": money_str(cur_net),
                        "net_previous": money_str(prev_net),
                        "net_delta": money_str(cur_net - prev_net),
                    }
                if income_pct is None and "收入" not in suppressed and "收入" not in neg_bases:
                    notes.append(f"上一年（{prev_year}）收入为 0，无法计算收入同比。")
                if expense_pct is None and "费用" not in suppressed and "费用" not in neg_bases:
                    notes.append(f"上一年（{prev_year}）费用为 0，无法计算费用同比。")
    if yoy_basis and yoy is not None:
        notes.append(
            f"同比只比**同月区间**：{yoy_basis} —— 不是拿有数的这几个月去比"
            "上一年整整一年。")
    elif yoy_basis:
        notes.append(
            f"本次**没有**给同比数字（原因见上），本应比较的区间是 {yoy_basis}。")

    # **本期没记满的月份要自己说。** 同比区间里有「账还没记完」的月份时，
    # 那个百分比里混着「还没记」而不是「经营下滑」—— 实测租金账 2026-11 只入
    # 账 2,000 元（上年同月 890,731.88），直接报同比 -21.67% 会被当成经营降幅，
    # 实际可比的 1~10 月区间是 -14.25%。这里把没记满的月份与**可比口径**一起给出。
    if incomplete_periods:
        codes = "、".join(item["period"] for item in incomplete_periods)
        drafts = sum(item["unposted"] for item in incomplete_periods)
        msg = (f"本年 {codes} 还压着 {drafts} 张未记账凭证（账没记完）—— "
               "这些月份的数会随记账变化")
        if comparable_period:
            msg += (f"；**可比口径把区间截到 {comparable_period}**"
                    "（本年最后一个账已记满的月），照整个区间报同比，"
                    "会把「还没记」说成「经营下滑」")
        else:
            msg += "；本年还没有任何一个记满的月，同比不可比"
        notes.append(msg + "。")
    if yoy is not None and comparable_period:
        yoy["comparable_period"] = comparable_period

    return {"status": "OK", "series": series, "totals": totals, "yoy": yoy,
            "yoy_basis": yoy_basis, "coverage": coverage, "notes": notes,
            "incomplete_periods": incomplete_periods,
            "year": year, "error": None}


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
        description="按**科目类别**过滤（共 10 个取值：ASSET/LIABILITY/EQUITY/COST/PROFIT "
                    "与中文名 资产/负债/权益/成本/损益，以及「资产类」等）。"
                    "**但只有损益类参与汇总**：传其它类别不会报错，只会得到全 0"
                    "（并附一条说明）。传**科目名**（如「主营业务收入」）会直接报参数错误。"
                    "要按科目拆收入构成，不传这个参数，改读 totals.subjects_included")] = None,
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

    _validate_categories(categories)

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
            "incomplete_periods": item.get("incomplete_periods") or [],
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
        book_id=book.id,
        book_name=book.name,
        year=year,
        totals=anchor.get("totals"),
        series=anchor["series"],
        yoy=anchor["yoy"],
        yoy_basis=anchor["yoy_basis"],
        incomplete_periods=anchor.get("incomplete_periods") or [],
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
                      include_unposted: bool, *, eval_ctx=None) -> Decimal:
    """期末**还没结转**的净损益（账簿口径：含结转凭证）。复用求值上下文的科目与引擎。"""
    if eval_ctx is not None:
        all_subs = list(eval_ctx.subjects.values())
        profit_ids = {s.id for s in all_subs if s.category == "PROFIT"}
        roots = [s for s in all_subs if s.id in profit_ids and s.parent_id not in profit_ids]
    else:
        roots = _pl_roots(db, book_id, period.year)
    if not roots:
        return ZERO
    eng = eval_ctx.eng if eval_ctx is not None else LedgerEngine.for_ledger(db, book_id, include_unposted)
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
    认得的东西。但子串匹配会先撞上「净利润率」「上年净利润」——那是另一行，
    拿它去和趋势互验会报出不存在的差异。所以**先要完全等于「净利润」的**，
    再退回「含净利润、但不是率 / 上年 / 每股这类行」。找不到就不做这项校验
    （宁可少查一项，也不要查错一行）。
    """
    fallback = None
    for row in rows:
        label = (row.get("label") or "").strip().replace(" ", "")
        if label == "净利润":
            return row
        if ("净利润" in label
                and not any(k in label for k in ("率", "上年", "去年", "每股", "同比"))):
            fallback = row
    return fallback


def _profit_mismatch(db, book_id: int, period: Period, result: dict,
                      include_unposted: bool, *, eval_ctx=None,
                      year_periods: Optional[list[Period]] = None) -> Optional[Decimal]:
    """利润表「本年累计」的净利润 − 同口径（收支趋势）的净额。复用求值引擎避免二次全表扫描。"""
    row = _net_profit_row(result.get("rows") or [])
    if row is None:
        return None
    if eval_ctx is not None:
        all_subs = list(eval_ctx.subjects.values())
        child_ids = {s.parent_id for s in all_subs if s.parent_id is not None}
        subjects = [
            s for s in all_subs
            if s.id not in child_ids and (s.category or "") in PL_CATEGORIES
        ]
    else:
        subjects = _pl_subjects(db, book_id, period.year, None)
    if not subjects:
        return None
    if year_periods is None:
        year_periods = [p for p in all_periods(db, book_id) if p.year == period.year]
    if not year_periods:
        return None
    eng = eval_ctx.eng_pf if eval_ctx is not None else LedgerEngine.for_report(db, book_id, include_unposted)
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


def _report_caliber_label(include_unposted: bool, coverage: dict) -> str:
    """报表的口径标签：**直接读它**，不要自己推。

    「这张表能不能定稿」是业务问题，而表里有没有未记账凭证是取数事实 ——
    两者要在返回体里对上，而不是让调用方自己拼。含未记账时表里的数会随那些
    凭证变化（还能被改、被删），拿它当定稿是会出事的。
    """
    from app.mcp.caliber import posting_caliber_label
    return posting_caliber_label(include_unposted, coverage)


def _uncovered_profit_subjects(
    db, book_id: int, period: Period, result: dict, subjects: dict,
    include_unposted: bool, *, eval_ctx=None,
    year_periods: Optional[list[Period]] = None,
) -> tuple[list[dict[str, Any]], Decimal]:
    """本科目表里有、但这张模板**没画到**的损益科目（且本年累计有发生额）。

    **为什么要有它。** 内置利润表按固定科目编码取数。老街珠宝那本账的科目表
    里多出一对「台购」科目（5002 主营业务收入台购 / 5404 主营业务成本台购），
    模板照样算得出一张完整的表，只是净利润少了 947.18 元 —— 而**只报一个
    差额**，调用方无从知道差在哪个科目上（实测子代理为此绕了三轮：查科目表、
    逐月明细、比对趋势，才定位到台购这一对）。

    这里把科目、金额与对净利润的影响直接给出来，差额当场就能解释掉。

    **「没画到」的判据**：模板公式里引用了某个编码 ``ref``，则该编码**及其
    整棵子树**都被覆盖；只引用了子树里的某个末级，父级**不算**被覆盖。

    返回 ``(明细列表, 合计对净利润的影响)``。
    """
    refs: set[str] = set()
    for row in result.get("rows") or []:
        for cell in row.get("cells") or []:
            for code, _measure in subject_calls(cell.get("formula") or ""):
                refs.add(code)
    if not refs:
        return [], ZERO

    leaves = _pl_subjects(db, book_id, period.year, None)
    by_id = {int(s.id): s for s in subjects.values()}

    def _covered(code: str) -> bool:
        return any(code == ref or code.startswith(ref) for ref in refs)

    candidates = [s for s in leaves if not _covered(s.code)]
    if not candidates:
        return [], ZERO
    if year_periods is None:
        year_periods = [p for p in all_periods(db, book_id) if p.year == period.year]
    if not year_periods:
        return [], ZERO

    eng = (eval_ctx.eng_pf if eval_ctx is not None
           else LedgerEngine.for_report(db, book_id, include_unposted))
    moves = eng.range_movements([s.id for s in candidates],
                                year_periods[0].ord, period.ord)

    # 按**顶层损益科目**归组：5002 与它下面的末级合并成一行。
    groups: dict[int, dict[str, Any]] = {}
    for s in candidates:
        dr, cr = moves.get(s.id, (ZERO, ZERO))
        value = orient(dr - cr, credit_natural=(s.direction == "CREDIT"))
        if value == ZERO:
            continue
        top = s
        while True:
            parent = by_id.get(int(top.parent_id)) if top.parent_id else None
            if parent is None or (parent.category or "") not in PL_CATEGORIES:
                break
            top = parent
        g = groups.setdefault(int(top.id), {
            "code": top.code,
            "name": top.name,
            "category": top.category or "",
            "amount": ZERO,
            "net_effect": ZERO,
            "children": 0,
        })
        g["children"] += 1
        g["amount"] += value
        g["net_effect"] += value if s.direction == "CREDIT" else -value

    out: list[dict[str, Any]] = []
    total_effect = ZERO
    for g in sorted(groups.values(), key=lambda item: item["code"]):
        out.append({
            "code": g["code"],
            "name": g["name"],
            "category": g["category"],
            "ytd_amount": money_str(g["amount"]),
            "net_effect": money_str(g["net_effect"]),
            "children": g["children"],
        })
        total_effect += g["net_effect"]
    return out, total_effect


def _report_checks(db, book_id: int, template: ReportTemplate, result: dict,
                   period: Period, include_unposted: bool,
                   sides: dict[int, str], *, eval_ctx=None,
                   year_periods: Optional[list[Period]] = None
                   ) -> tuple[dict, list[str], list[dict[str, Any]]]:
    """报表质量校验。返回 ``(checks, reasons, 未覆盖科目明细)``。"""
    checks: dict[str, Any] = {
        "balanced": None,
        "difference": None,
        "difference_reason": None,
        "missing_subject_codes": [],
        "incompatible_subject_codes": [],
        "profit_difference": None,
        "uncovered_subject_codes": [],
        "uncovered_net_effect": None,
    }
    reasons: list[str] = []

    subjects = (eval_ctx.subjects if eval_ctx is not None
                else {s.code: s for s in subjects_of(db, book_id, period.year)})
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

    formula_errors = result.get("errors") or []
    if formula_errors:
        preview = "；".join(formula_errors[:3])
        extra = f"（另有 {len(formula_errors) - 3} 处）" if len(formula_errors) > 3 else ""
        reasons.append(
            f"报表有 {len(formula_errors)} 个单元格公式求值报错：{preview}{extra}。")

    # -- 平衡校验（模板自带的「平衡校验」行）--
    for row in result.get("rows") or []:
        style = row.get("style") or {}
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
        uncarried = _uncarried_profit(db, book_id, period, include_unposted, eval_ctx=eval_ctx)
        if abs(diff - uncarried) < Decimal("0.005"):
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
    uncovered: list[dict[str, Any]] = []
    if (template.type or "") == "INCOME_SHEET":
        diff = _profit_mismatch(
            db, book_id, period, result, include_unposted,
            eval_ctx=eval_ctx, year_periods=year_periods)
        if diff is not None:
            checks["profit_difference"] = money_str(diff)
            # **别名叫「与趋势的差」，再给一个布尔**：profit_difference 这
            # 个名字会被读成「利润差额」甚至「利润是 0」—— 差额为 0 的意思
            # 是「两个工具互验一致」。
            checks["profit_vs_trend_difference"] = money_str(diff)
            checks["profit_vs_trend_ok"] = (diff == 0)
            # **差额从哪来：把模板没画到的损益科目点名。** 只报一个差额，
            # 调用方无从知道差在哪个科目上 —— 实测子代理为此绕了三轮
            # （查科目表 → 逐月明细 → 比对趋势）才定位到「台购」那一对。
            uncovered, effect = _uncovered_profit_subjects(
                db, book_id, period, result, subjects, include_unposted,
                eval_ctx=eval_ctx, year_periods=year_periods)
            checks["uncovered_subject_codes"] = [u["code"] for u in uncovered]
            if uncovered:
                checks["uncovered_net_effect"] = money_str(effect)
            if diff != 0:
                explain = ""
                if uncovered:
                    explain = (
                        "差额来自**这张模板没画到的损益科目**："
                        + "、".join(
                            f"{u['code']} {u['name']} {u['net_effect']} 元"
                            for u in uncovered)
                        + f"（合计 {money_str(effect)} 元）—— "
                        "把这些数加到报表净利润上，就与同口径收支趋势对上了。"
                    )
                reasons.append(
                    f"这份利润表的本年累计净利润与**同口径**（排除结转凭证）的收支趋势净额"
                    f"相差 {money_str(diff)} 元 —— 内置利润表按固定科目编码取数，"
                    "本科目表与它对不上时，这份利润表没有覆盖本账的全部损益科目。"
                    "本工具不猜科目映射，所以这里只报差额、不改数。" + explain)
    return checks, reasons, uncovered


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
        raise no_periods_error()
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


def _load_template_data(db, template_id: int):
    """预加载模板的行/列/公式，跨账套渲染同一份内置模板时免去每账套重查 3 次。"""
    rows = list(
        db.scalars(
            select(ReportRow).where(ReportRow.template_id == template_id).order_by(ReportRow.row_no)
        ).all()
    )
    cols = list(
        db.scalars(
            select(ReportCol).where(ReportCol.template_id == template_id).order_by(ReportCol.col_no)
        ).all()
    )
    cells = list(
        db.scalars(select(ReportCell).where(ReportCell.template_id == template_id)).all()
    )
    return rows, cols, cells


def _render_one_book(tc, book, template: ReportTemplate, period: Period, *,
                     include_unposted: bool, include_formula: bool,
                     include_empty: bool, include_hidden: bool,
                     include_zero: bool = True,
                     allow_degraded: bool,
                     template_data=None) -> dict[str, Any]:
    """**一本账**的一张报表（求值 → 质量闸 → 整形）。单账套与跨账套共用这一份。"""
    book_id = book.id
    ctx_box: list[Any] = []
    result = evaluate(
        tc.db, template.id, book, period, include_unposted,
        template_data=template_data, out_ctx=ctx_box,
    )
    eval_ctx = ctx_box[0] if ctx_box else None

    cols = result.get("cols") or []
    cols_by_no = {int(c["col_no"]): c for c in cols}
    sides = _column_sides(cols)

    # 口径标识按**这张表实际用了哪套取数口径**给：
    # 有「本期金额 / 本年累计」这类损益列 ⇒ 报表口径（排除结转凭证）；
    # 只有期末 / 年初余额列 ⇒ 账簿口径（含结转凭证，与总账逐分相同）。
    caliber = "report" if any(c.get("excludes_carry_forward") for c in cols) else "ledger"

    all_book_periods = all_periods(tc.db, book_id)
    year_periods = [p for p in all_book_periods if p.year == period.year]
    if caliber == "report":
        coverage_periods = [p for p in year_periods if p.ord <= period.ord]
        scope = "本年 1 月至本期"
    else:
        coverage_periods = [p for p in all_book_periods if p.ord <= period.ord]
        scope = "账套首期至本期"
    coverage = voucher_coverage(tc.db, book_id, coverage_periods,
                                include_unposted=include_unposted)

    # -- 质量校验：复用 eval_ctx 的科目与已预热账簿引擎，避免二次全表聚合 --
    checks, reasons, uncovered = _report_checks(
        tc.db, book_id, template, result, period,
        include_unposted, sides, eval_ctx=eval_ctx, year_periods=year_periods)
    quality = QUALITY_OK if not reasons else QUALITY_DEGRADED
    if reasons and not allow_degraded:
        unposted = (coverage.get("unposted_vouchers") or 0)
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
    omitted_zero_rows = 0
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
                continue
            out = {"col_no": col_no, "value": value, "error": error}
            if include_formula:
                out["formula"] = item.get("formula")
            cells.append(out)
        if not include_zero and not bool(row.get("bold")) and cells:
            if all((c.get("error") is None and c.get("value") in (None, "0.00", "-0.00"))
                   for c in cells):
                omitted_zero_rows += 1
                continue
        rows.append({
            "row_no": row.get("row_no"),
            "label": row.get("label") or "",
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

    cov_note = coverage_note(coverage)
    unposted = int(coverage.get("unposted_vouchers") or 0)

    # **一条口径只说一次。** 从前这里最多会出三条说同一件事的 note：
    # 「本次含未记账凭证（与界面已记账报表差在草稿部分）」、
    # coverage_note 的「含未记账、数会变」、以及「这张表是草稿口径的预计报表
    # ——数会变」。同一个回包里同一条口径说三遍，agent 会照着复述，用户看到
    # 的就是一串「注意这是草稿」。
    notes: list[str] = []
    if include_unposted and unposted:
        notes.append(
            f"这张表含 {unposted} 张未记账凭证：金额是「草稿口径的预计报表」，"
            "与界面已记账报表的差就在草稿部分；它们记上账（或被改、被删）后"
            "这个数会变。只看已记账请传 include_unposted=false。")
    elif include_unposted:
        # 默认口径含未记账，但**这个区间里一张草稿都没有** —— 两边逐格一致，
        # 没有需要提醒的口径差。从前那句断言「差在草稿部分」在此时是假话；
        # 现在干脆不说 —— 「什么都没发生」不值得一条 note。
        pass
    else:
        notes.append("本次只含已记账凭证，与界面报表逐格一致 —— 两边数字应当完全相同。")
    # 含未记账且有草稿时，上面那句已经把 coverage_note 要说的说完（张数 + 数
    # 会变），不再叠一条；其余情形（只看已记账、区间里一张凭证都没有）照旧。
    if cov_note and not (include_unposted and unposted):
        notes.insert(0, cov_note)
    if not include_unposted and (coverage.get("excluded_unposted_vouchers") or 0):
        notes.append(
            "本次只看已记账：差额若全在未记账凭证里（比如模板没覆盖到的科目只在"
            "草稿上出现），这张表不会有任何信号 —— quality=OK 只说明按这个口径"
            "对得上，不代表模板覆盖了全部科目。")
    if reasons:
        notes.insert(0, "这份报表的质量校验没过（quality=DEGRADED），"
                        "下面的数字可能不完整或不对："
                        + "；".join(reasons))
    elif checks.get("difference_reason") == "未结转损益":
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
    carry = result.get("carry_forward_period_amount")
    carry = money_str(carry) if carry is not None else None
    if carry is not None:
        notes.append(f"本期结转凭证借方合计 {carry} 元。")
    if omitted_zero_rows:
        notes.append(
            f"省略了 {omitted_zero_rows} 行全为 0.00 的明细行（加粗合计行已保留）。")

    errors = result.get("errors") or []
    if errors:
        notes.append(f"有 {len(errors)} 个单元格的公式报错（见 errors），其余单元格照常算出。")

    return {
        "caliber": caliber,
        "notes": notes,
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
            "carry_forward_excluded": caliber == "report",
            "carry_forward_period_amount": carry,
            "notices": result.get("notices") or [],
            "errors": errors,
            "include_unposted": include_unposted,
            "caliber_label": _report_caliber_label(include_unposted, coverage),
            "uncovered_subjects": uncovered,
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
    include_zero: Annotated[bool, Field(
        description="是否保留全为 0.00 的非合计明细行；默认 true（完整报表结构），传 false 可压缩零行节省上下文")] = True,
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
      **单元格公式求值报错**、资产负债表不平、利润表净利润与同口径收支趋势
      对不上 —— 这五种情况都会让返回体「看起来完全正常、结论却是错的」。确认
      要拿降级结果（带 ``quality=DEGRADED``）再传 ``true``。平衡校验只在模板
      带「平衡校验」行时做，``checks.balanced=null`` 是「没校验」，不是「通过」。
    * ``book_ids`` —— 可选的**附加账套**（跨账套）：同一期间、一律按**全局
      内置基线**独立渲染（锚点则优先用本账套的副本），放在 ``books[]``；
      顶层字段仍是锚点。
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

    anchor_tpl_data = _load_template_data(tc.db, template.id)
    anchor = _render_one_book(
        tc, book, template, period,
        include_unposted=include_unposted, include_formula=include_formula,
        include_empty=include_empty, include_hidden=include_hidden,
        include_zero=include_zero, allow_degraded=allow_degraded,
        template_data=anchor_tpl_data)

    books: list[dict[str, Any]] = []
    # 跨账套附加成员只认同一份内置基线模板：循环外预查一次，避免每账套重复查 4 张模板表。
    builtin_tpl = None
    builtin_tpl_data = None
    builtin_tpl_error = None
    if members:
        if template.book_id is None and template.code == (template_code or "").strip():
            builtin_tpl = template
            builtin_tpl_data = anchor_tpl_data
        else:
            try:
                builtin_tpl = _find_template(
                    tc.db, book_id, template_code, None, builtin_only=True)
                builtin_tpl_data = _load_template_data(tc.db, builtin_tpl.id)
            except McpNotFoundError as exc:
                builtin_tpl_error = exc.message

    for member_id, member_book in members:
        try:
            member_period = find_period_by_code(tc.db, member_id, period_code)
        except McpPeriodError as exc:
            books.append(_failed_report_book(
                member_id, member_book, "NO_PERIOD", exc.message, code="no_period"))
            continue
        if builtin_tpl is None:
            books.append(_failed_report_book(
                member_id, member_book, "NO_TEMPLATE",
                builtin_tpl_error or f"内置报表模板不存在：{template_code}",
                code="no_template"))
            continue
        try:
            item = _render_one_book(
                tc, member_book, builtin_tpl, member_period,
                include_unposted=include_unposted, include_formula=include_formula,
                include_empty=include_empty, include_hidden=include_hidden,
                include_zero=include_zero, allow_degraded=allow_degraded,
                template_data=builtin_tpl_data)
        except McpBadRequest as exc:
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
        if template.book_id is not None:
            # 锚点用的是本账套自己的副本，成员用的是全局内置基线：行/列结构可能不同。
            notes.insert(1, (
                f"锚点账套用的是它自己的模板副本（{template.code}）；"
                "附加账套用的是**全局内置基线**，不是各账套自己的副本 —— "
                "两边的行列结构可能不同，按行名横向比对前先核对 columns[]。"))

    tc.count(len(anchor["fields"]["rows"]))
    return envelope(RenderReportResult,
        caliber=anchor["caliber"],
        notes=notes,
        book_id=book.id,
        book_name=book.name,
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
