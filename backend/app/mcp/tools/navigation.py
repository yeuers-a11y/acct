"""MCP 导航类工具：账套、期间、科目、上下文。

**这一块为什么存在。**
agent 回答「最近一笔租金是什么时候付出去的」，第一步不是查凭证，而是
**找到那本账、那一期、那个科目**。这一组工具只回答「去哪儿看」：有哪些
账套、记到哪个月了、「租金」对应哪个科目、这本账现在是什么状态。它们不碰
金额，因此也不碰账簿引擎与报表求值器。

**为什么导航类工具更要写死口径。**
最容易出错的不是金额，是**年度**。科目表每个会计年度各有一份（迁移 0032）：
2026 年的 1002 与 2027 年的 1002 是两行、两个 id。

**拿错年度的科目 id 会被挡下来**（四个带科目 id 的工具都走
``detail._cross_year_subject_error``）：回一条结构化 400，直接说明这个 id
属于哪一年、并让调用方按正确年度重取科目。它**不会静默返回空** —— 「空」
才是最坏的一种答法，agent 会把它读成「今年没有付过租金」。

所以这里凡涉及科目的出参都带着年份；不传年度时统一走 ``caliber.resolve_year``
（这个账套**当前在记的那一年**，不是服务器日历年），并在 ``notes[]`` 里写明
用的是哪一年。

**只读。**
本模块不写任何业务表，也不碰任何写路径（建凭证 / 结账 / 结转）。

**注解必须是真对象，不能是字符串。**
本模块**刻意不写** ``from __future__ import annotations``：MCP SDK 解析工具
注解时用的是**装饰器所在模块**（``base.py``）的全局命名空间，注解一旦变成
字符串就会解析到错的命名空间里去。
"""
from typing import Annotated, Any, Optional

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import func, or_, select

from app.accounting.initialization import init_states
from app.accounting.periods import current_accounting_year
from app.accounting.years import subjects_of
from app.api.books import _years_of
from app.mcp.auth import accessible_books
from app.mcp.caliber import (CATEGORY_CN, all_periods, clamp_page, clamp_page_size,
                              current_period, is_cash_code, iso, known_years,
                              latest_closed_period, match_keyword, period_dict,
                              resolve_year, subject_dict)
from app.mcp.errors import McpBadRequest
from app.mcp.schemas import (
    AccountingContextResult,
    FindSubjectsResult,
    ListBooksResult,
    ListPeriodsResult,
    ReportTemplateRef,
)
from app.mcp.tools.base import (
    BookId,
    LooseText,
    Page,
    PageSize,
    Year,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    require_book,
)
from app.models import Period, ReportTemplate, Subject, Voucher

#: 方向的中文别名。agent 有时给「借方」「贷方」，收下它们比回一句
#: 「参数不合法」有用 —— 它要的只是把那一边筛出来。
_DIRECTION_ALIASES = {
    "借": "DEBIT", "借方": "DEBIT",
    "贷": "CREDIT", "贷方": "CREDIT",
}


# --------------------------------------------------------------------- 入参归一

def _normalize_category(value: Optional[str]) -> Optional[str]:
    """把 agent 给的科目类别归一到那 5 个枚举值。

    英文枚举与中文名都收（agent 有时给「资产类」），但**出参里的
    ``category`` 永远是英文枚举** —— 中文名另有 ``category_name`` 字段。
    归一失败要报错而不是忽略：静默忽略会让 agent 以为筛过了。
    """
    if value is None or value == "":
        return None
    raw = str(value).strip()
    upper = raw.upper()
    if upper in CATEGORY_CN:
        return upper
    for code, cn in CATEGORY_CN.items():
        if raw in (cn, cn + "类"):
            return code
    raise McpBadRequest(
        "科目类别只能是 " + "、".join(f"{code}（{cn}）" for code, cn in CATEGORY_CN.items())
        + f"，收到的是 {raw!r}")


def _normalize_direction(value: Optional[str]) -> Optional[str]:
    """把 agent 给的科目方向归一到 DEBIT / CREDIT。"""
    if value is None or value == "":
        return None
    raw = str(value).strip()
    upper = raw.upper()
    if upper in ("DEBIT", "CREDIT"):
        return upper
    if raw in _DIRECTION_ALIASES:
        return _DIRECTION_ALIASES[raw]
    raise McpBadRequest(
        f"科目方向只能是 DEBIT（借）或 CREDIT（贷），收到的是 {raw!r}")


# --------------------------------------------------------------------- 计数

def _voucher_counts(db, book_id: int, periods: list) -> tuple[dict, dict]:
    """每个期间的凭证数与已记账数（按期间 id 索引）。

    一条按 ``period_id + status`` 分组的聚合，避免逐期各查两次。
    统计口径与凭证列表一致：不按来源或结转标记排除。
    """
    totals: dict[int, int] = {}
    posted: dict[int, int] = {}
    period_ids = [p.id for p in periods]
    if not period_ids:
        return totals, posted
    rows = db.execute(
        select(Voucher.period_id, Voucher.status, func.count(Voucher.id))
        .where(Voucher.book_id == book_id, Voucher.period_id.in_(period_ids))
        .group_by(Voucher.period_id, Voucher.status)
    ).all()
    for period_id, status, count in rows:
        totals[period_id] = totals.get(period_id, 0) + int(count)
        if status == "POSTED":
            posted[period_id] = int(count)
    return totals, posted


def _carry_forward_period_ids(db, book_id: int) -> set[int]:
    """哪些期间里有损益结转凭证（按期间 id）。

    **判据与 ``accounting.organize.is_carry_forward`` 同一套**：source 标记
    + 摘要/备注里的结转短语。之所以在 SQL 侧做而不是逐张凭证跑一遍那个
    函数：``list_periods`` 要的是**每个期间**的标志，一张张判就是
    「凭证数 × 一次 Python 调用」。

    **判据本身来自 ``organize.carry_forward_clause()``** —— 那是
    ``is_carry_forward`` 的 SQL 版本，与它同源。这里不再自己拼一遍：
    拼一遍就是两处判据各改各的，而它们只在「生产上有没有少剔几张」
    这种地方分家（导入账套的结转凭证标记只写在分录摘要上，漏掉那条
    判据就会静默少剔）。结转凭证不是可选信息 —— 它把损益余额搬到
    「本年利润」，多个工具的金额口径都受它影响（本次评估里「2025 年
    水电费」算错 48 万就是没剔它）。把它前置成显式字段，排查就不用靠猜。
    """
    from sqlalchemy import select

    from app.accounting.organize import carry_forward_clause
    from app.models import Voucher

    stmt = (
        select(Voucher.period_id)
        .where(Voucher.book_id == book_id, carry_forward_clause(book_id))
        .distinct()
    )
    return {row[0] for row in db.execute(stmt).all()}


def _available_templates(db, book_id: int) -> list[dict[str, Any]]:
    """这个账套实际可用的报表模板。

    账套副本与内置基线可能同 code；与 ``render_report`` 的解析规则一致，
    副本优先。只保留生效的那一条，避免 agent 拿到两个同 code 的 id 后犹豫。
    """
    rows = db.scalars(
        select(ReportTemplate)
        .where(or_(ReportTemplate.book_id.is_(None),
                   ReportTemplate.book_id == book_id))
        .order_by(ReportTemplate.code.asc(), ReportTemplate.book_id.is_(None))
    ).all()
    effective: dict[str, ReportTemplate] = {}
    for row in rows:
        if row.code not in effective or row.book_id is not None:
            effective[row.code] = row
    return [
        {
            "id": row.id,
            "code": row.code,
            "name": row.name,
            "type": row.type,
            "builtin": row.book_id is None,
        }
        for row in sorted(
            effective.values(),
            key=lambda item: (item.book_id is None, item.code),
        )
    ]


def _year_progress(db, book_ids: list[int]) -> dict[int, list[dict]]:
    """列表与上下文共用记账进度，批量统计，不能让模型默认值冒充实测零值。"""
    progress = _years_of(db, book_ids)
    counts = {
        (book_id, year): (total, posted)
        for book_id, year, total, posted in db.execute(
            select(Voucher.book_id, Period.year, func.count(Voucher.id),
                   func.count(Voucher.id).filter(Voucher.status == "POSTED"))
            .join(Period, Period.id == Voucher.period_id)
            .where(Voucher.book_id.in_(book_ids))
            .group_by(Voucher.book_id, Period.year)
        ).all()
    } if book_ids else {}
    for book_id, years in progress.items():
        for row in years:
            total, posted = counts.get((book_id, row["year"]), (0, 0))
            row["vouchers"] = total
            row["posted_vouchers"] = posted
            row["unposted_vouchers"] = total - posted
    return progress


def _init_brief(state: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """初始化进度只留 MCP 要用的五项（2026-11-18 瘦身）。

    HTTP 初始化向导的 UI 状态（两个时刻的时间戳、科目来源码、
    can_import_subjects / can_keep_chart）与「初始化完没完」这个问题无关 ——
    16 本账 × 4 个字段 ≈ 4,000 字，而 list_books 是几乎每次会话都要调的工具。
    """
    if not state:
        return None
    return {
        "year": state.get("year"),
        "subjects_ready": bool(state.get("subjects_ready")),
        "openings_ready": bool(state.get("openings_ready")),
        "opening_count": state.get("opening_count") or 0,
        "subject_count": state.get("subject_count") or 0,
    }


# --------------------------------------------------------------------- 工具
#
# **对外说明写在这里，不写在别处。**
#
# 每个工具的说明是「装饰器参数」与「注册时传给 add_readonly_tool 的那份」两
# 处文本的**同源副本** —— 两者必须是同一个常量。SDK 取说明时显式参数优先于
# docstring（``mcp/server/mcpserver/tools/base.py``），两边一旦不同步，注册处
# 那份会静默覆盖装饰器这份，而被覆盖掉的长说明**永远不会进模型上下文**。
# ``add_readonly_tool`` 现在会在两边不一致时直接报错，所以这里必须是常量引用
# 而不是字面量。

_DESC_LIST_BOOKS = (
    "列出当前令牌用户**有授权**的账套，以及每个账套的年度结账进度与初始化进度。"
    "years[] 里的 year 是会计年度、total 是该年的期间总数、closed 是已结账期数、"
    "vouchers 是凭证数，posted_vouchers / unposted_vouchers 是真实记账进度，"
    "carried 表示该年是否已全部结完；init 用 subjects_ready / openings_ready 标识初始化完成状态。"
)

_DESC_LIST_PERIODS = (
    "列出账套的**全部会计期间**（code 形如 2026-01），带每期的凭证数、"
    "已记账数与结账状态（locked）。已结账的期间照读不误。"
)

_DESC_FIND_SUBJECTS = (
    "按年度查科目表。keyword 同时模糊匹配**科目编码与科目名**"
    "（大小写不敏感），一次可命中多个（例：keyword='租赁' 命中「房屋租赁费」）；"
    "要精确取某一个科目（例如编码 1122 本身而不是它以 1122 开头的两百多个下级）"
    "请用 exact_code。"
    "不传 year 时取该账套**当前在记的那一年**（不是服务器日历年）。"
    "同一编码在不同年度是两个科目、两个 id，跨年请显式指定 year。"
    "结果强制分页，page_size 上限 200。"
)

_DESC_ACCOUNTING_CONTEXT = (
    "账套的「现在是什么情况」：当前在记的会计年度、当前期间、"
    "最近一期已结账的期间、当年的科目数与凭证数、现金类科目清单，"
    "以及这个账套有哪些年度的科目表。"
)


@mcp_tool(
    name="list_books",
    description=_DESC_LIST_BOOKS,
)
def list_books(ctx: Context) -> ListBooksResult:
    """列出当前主体有授权的账套。"""
    tc = current_tool_context(ctx)
    db = tc.db
    # 可见性 100% 来自用户-账套授权表，不搞第二套「令牌账套范围」。
    rows = accessible_books(db, tc.principal)
    books = [book for book, _role in rows]
    # 年度进度与初始化状态都是「一批账套一次算完」的形状 —— 直接复用 HTTP
    # 层那两份现成算法，别在这儿再写一份（同一个口径两份实现迟早对不上）。
    years_by_book = _year_progress(db, [book.id for book in books])
    inits = init_states(db, books)
    for state in inits.values():
        # HTTP 向导的 step=0 表示完成，不是进度；MCP 只保留两项明确的完成标记。
        state.pop("step", None)

    items: list[dict[str, Any]] = []
    for book, role in rows:
        years = years_by_book.get(book.id, [])
        items.append({
            "id": book.id,
            "name": book.name,
            "company_name": book.company_name,
            "role": role,
            "start_year": book.start_year,
            "latest_year": years[-1]["year"] if years else book.start_year,
            "years": years,
            "init": _init_brief(inits.get(book.id)),
        })
    tc.count(len(items))
    return envelope(ListBooksResult, 
        caliber="navigation",
        notes=[
            "只列出当前令牌绑定用户被授权的账套；授权每次调用都重新查，"
            "用户那边撤授权后，下一次调用就看不到这本账了。",
            "years[] 是该账各年度的结账进度（total 期间总数 / closed 已结账期数 / "
            "carried 是否已全部结完）；init 是当前在记那一年的初始化进度"
            "（subjects_ready 定科目 / openings_ready 录期初）。",
        ],
        items=items,
        total=len(items),
    )


@mcp_tool(
    name="list_periods",
    description=_DESC_LIST_PERIODS,
)
def list_periods(ctx: Context, book_id: BookId) -> ListPeriodsResult:
    """列出一个账套的全部会计期间。"""
    tc = current_tool_context(ctx)
    db = tc.db
    book = require_book(tc, book_id)
    periods = all_periods(db, book_id)
    totals, posted = _voucher_counts(db, book_id, periods)
    carry_periods = _carry_forward_period_ids(db, book_id)
    items = []
    for period in periods:
        item = period_dict(period, vouchers=totals.get(period.id, 0),
                           posted=posted.get(period.id, 0))
        item["has_carry_forward"] = period.id in carry_periods
        items.append(item)
    tc.count(len(items))
    return envelope(ListPeriodsResult, 
        caliber="period",
        notes=[
            "期间按账套内连续序号 ord 排序；code 形如 2026-01。",
            "vouchers 是该期凭证总数，posted 是其中已记账的，unposted = vouchers - posted。",
            "locked=true 表示该期已结账（封账后不能再写凭证，但账照读不误）。",
            "has_carry_forward=true 表示该期有损益结转凭证 —— 它把损益余额搬到"
            "「本年利润」，聚合收入/费用时通常要排除（多个工具的金额口径"
            "都受它影响）。",
        ],
        book_id=book.id,
        items=items,
        total=len(items),
    )


@mcp_tool(
    name="find_subjects",
    description=_DESC_FIND_SUBJECTS,
)
def find_subjects(
    ctx: Context,
    book_id: BookId,
    year: Year = None,
    keyword: Annotated[LooseText, Field(
        description="同时模糊匹配科目编码与科目名，大小写不敏感")] = None,
    exact_code: Annotated[LooseText, Field(
        description="按科目编码**精确**匹配（不做前缀/模糊）；取某个具体科目时用它，"
                    "避免 keyword='1122' 一下命中两百多个")] = None,
    category: Annotated[Optional[str], Field(
        description="科目类别：ASSET/LIABILITY/EQUITY/COST/PROFIT；也收中文名",
        json_schema_extra={"enum": [
            "ASSET", "LIABILITY", "EQUITY", "COST", "PROFIT",
            "资产", "负债", "权益", "成本", "损益",
            "资产类", "负债类", "权益类", "成本类", "损益类",
        ]})] = None,
    direction: Annotated[Optional[str], Field(
        description="科目自然方向：DEBIT 借 / CREDIT 贷",
        json_schema_extra={"enum": [
            "DEBIT", "CREDIT", "借", "贷", "借方", "贷方",
        ]})] = None,
    only_leaf: Annotated[bool, Field(
        description="只返回末级科目；凭证只能挂末级科目，拿 id 去查分录时通常应为 true")] = False,
    active_only: Annotated[bool, Field(
        description="只返回启用中的科目；默认包含停用科目")] = False,
    page: Page = 1,
    page_size: PageSize = None,
) -> FindSubjectsResult:
    """按年度查科目表，支持编码/名称模糊匹配与若干过滤。"""
    tc = current_tool_context(ctx)
    db = tc.db
    book = require_book(tc, book_id)
    # 年度必须显式化：不传就用这个账套当前在记的那一年（不是服务器日历年）。
    resolved_year = resolve_year(db, book, year)
    rows = subjects_of(db, book_id, resolved_year, include_inactive=True)
    code_by_id = {row.id: row.code for row in rows}
    want_category = _normalize_category(category)
    want_direction = _normalize_direction(direction)

    def _matches(row) -> bool:
        """命中判据（编码精确 + 关键字模糊匹配编码与科目名）。"""
        if exact_code and (row.code or "").strip() != exact_code.strip():
            return False
        return match_keyword(row, keyword)

    def _passes(row) -> bool:
        """命中 **+ 本次的其它过滤条件**。

        **查空提示必须按同一套判据复查别的年度**：只按关键字复查，
        会在只传 ``exact_code`` 时（keyword 为空，``match_keyword`` 恒真）
        说出「别的年度有」而其实没有，也会把被 only_leaf 等条件滤掉的行
        算成「存在」—— 提示反而把 agent 引向查不到的地方。
        """
        if not _matches(row):
            return False
        if want_category and row.category != want_category:
            return False
        if want_direction and row.direction != want_direction:
            return False
        if only_leaf and not row.is_leaf:
            return False
        if active_only and not row.active:
            return False
        return True

    matched = [row for row in rows if _passes(row)]

    total = len(matched)
    current_page = clamp_page(page)
    size = clamp_page_size(page_size)
    start = (current_page - 1) * size
    window = matched[start:start + size]
    items = [
        subject_dict(row, parent_code=code_by_id.get(row.parent_id))
        for row in window
    ]
    # 审计记的是**命中数**而不是本页行数：agent 问「有哪些租赁科目」，
    # 审计要能看出它一次牵出了多少个候选，而不是只看到翻了一页。
    tc.count(total)

    notes = [
        f"科目表按 {resolved_year} 年度取"
        + ("（未指定年度，取的是该账套当前在记的那一年）" if year is None
           else "（按入参指定）"),
        f"共命中 {total} 个科目，本次返回第 {current_page} 页（每页最多 {size} 个）。",
    ]
    if not rows:
        notes.append(
            f"该账套 {resolved_year} 年还没有科目表；"
            f"现有科目表的年度是 {known_years(db, book_id) or '（无）'}。")
    hint = None
    if not matched:
        # **查空时要说清「你可能查错了年度」。**
        # 科目表每个会计年度各有一份，同一编码在不同年度是两个 id ——
        # 漏传 year（或传了另一年）会拿到空结果，而空结果看起来与
        # 「这个科目不存在」一模一样。
        other = []
        for y in known_years(db, book_id):
            if y == resolved_year:
                continue
            for row in subjects_of(db, book_id, y, include_inactive=True):
                if _passes(row):
                    other.append(y)
                    break
        if other:
            # 文案按实际入参说「编码」还是「关键字」—— 只查 exact_code 时
            # 说「关键字」会让 agent 以为传错了参数。
            what = "编码" if exact_code else "关键字"
            hint = (f"本次查的是 {resolved_year} 年度科目表，没有命中；"
                    f"但同样的{what}在 {'、'.join(str(y) for y in other)} 年的"
                    f"科目表里存在 —— 科目表每个会计年度各有一份，请显式指定 year。")

    return envelope(FindSubjectsResult, 
        caliber="subject",
        notes=notes,
        book_id=book.id,
        year=resolved_year,
        total=total,
        page=current_page,
        page_size=size,
        paging=paging_block(page=current_page, requested=page_size,
                            effective=size, returned=len(items), total=total),
        items=items,
        hint=hint,
    )


@mcp_tool(
    name="accounting_context",
    description=_DESC_ACCOUNTING_CONTEXT,
)
def accounting_context(ctx: Context, book_id: BookId) -> AccountingContextResult:
    """回答「这个账套现在是什么情况」。"""
    tc = current_tool_context(ctx)
    db = tc.db
    book = require_book(tc, book_id)
    # 「有科目表」的年度 —— 期间是账套启用后自动铺的，科目表可能还没有。
    years = known_years(db, book_id)
    # 年度进度**直接复用 list_books 那一份**（``api/books.py::_years_of``）。
    #
    # 为什么要复用：年度进度是「期间总数 / 已结账期数 / 凭证数 / 是否已结完」
    # 这一组事实，HTTP 层与 MCP 层若各算一份，就是同一个口径两份实现 ——
    # 而这两个工具报的是**同一个事实**，字段名还不一样（一边 closed，一边
    # locked_periods），agent 对着看会以为它们是两回事。
    progress = {row["year"]: row
                for row in _year_progress(db, [book_id]).get(book_id, [])}
    # 各年度的科目数：**一次分组计数**，口径与 ``subjects_of`` 一致
    # （含停用科目 —— 它默认就不过滤 active）。
    counts: dict[int, int] = dict(db.execute(
        select(Subject.year, func.count(Subject.id))
        .where(Subject.book_id == book_id, Subject.year.in_(years))
        .group_by(Subject.year)
    ).all()) if years else {}
    year_rows: list[dict[str, Any]] = []
    # **按年度升序** —— 与 list_books 的 years[] 同一顺序（同一份实现算的，
    # 方向也要一样）：两个工具给同一组年度、方向相反，agent 对着看会以为
    # 数据对不上。
    for year in sorted(years):
        row = dict(progress.get(year) or {
            "year": year, "total": 0, "closed": 0, "vouchers": 0,
            "carried": False,
        })
        # 本工具额外多给一个科目数 —— agent 判断「这一年的账能不能查」
        # 需要知道这一年的科目表里有多少个科目。
        #
        # **一次分组计数，不是每年整表加载。** 原来每一年都
        # ``subjects_of`` 一遍，只为取长度：一本 5 个年度的账要实例化
        # ≈ 5,800 个 ORM 对象来数几个整数。口径不变 —— 同样含停用科目
        # （``subjects_of`` 默认 ``include_inactive=True``）。
        row["subject_count"] = counts.get(year, 0)
        year_rows.append(row)

    current_year = current_accounting_year(db, book)
    current_subjects = subjects_of(db, book_id, current_year)
    current_vouchers = progress.get(current_year, {}).get("vouchers", 0)

    now = current_period(db, book_id)
    now_out = None
    if now is not None:
        now_out = {"code": now.code, "id": now.id, "year": now.year,
                   "month": now.month, "locked": bool(now.locked)}

    closed = latest_closed_period(db, book_id)
    closed_out = None
    if closed is not None:
        closed_out = {"code": closed.code, "id": closed.id,
                      "locked": bool(closed.locked), "closed_at": iso(closed.closed_at)}

    cash_subjects = [
        {"id": s.id, "code": s.code, "name": s.name, "year": s.year}
        for s in current_subjects if is_cash_code(s.code)
    ]
    templates = _available_templates(db, book_id)

    # 出参是一个快照，不是一组行，所以「读了多少」要自己说：记当前年度的
    # 科目数（现金科目只是它的子集，拿子集当读量是误导）。
    tc.count(len(current_subjects))
    return envelope(AccountingContextResult, 
        caliber="context",
        notes=[
            "current_period 是当前在记的那一期（账上一张凭证都没有时取最后一个期间 —— "
            "「还没有凭证」不等于「没有当前期」）；latest_closed_period 是最近一期"
            "已结账的期间，还没结过账时为 null。",
            "years[] 里 posted_vouchers / unposted_vouchers 给出**记账进度**："
            "unposted_vouchers > 0 ⇒ 这一年的账还没记完；取数工具默认**已含**"
            "未记账凭证（要只看已记账传 include_unposted=false）。",
            "templates 按“用户模板优先”排序：builtin=false 的是账套自定义模板，"
            "应优先使用；调用 render_report 时优先传 template_id，"
            "不要只凭内置 template_code 猜。",
        ],
        book={
            "id": book.id,
            "name": book.name,
            "company_name": book.company_name,
            "start_year": book.start_year,
            "start_month": book.start_month,
            "subject_code_rule": book.subject_code_rule,
        },
        years=year_rows,
        current_accounting_year=current_year,
        current_period=now_out,
        latest_closed_period=closed_out,
        subject_count=len(current_subjects),
        voucher_count=current_vouchers,
        cash_subjects=cash_subjects,
        templates=templates,
    )


def register(server) -> None:
    """把本模块的工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（``fn.__doc__``）—— 也就是装饰器上的
    那个常量。不在这里另写一份：写一份就会被 SDK 的「显式参数优先」规则
    静默覆盖，而覆盖掉的那份说明模型再也看不到。
    """
    for fn, title in (
        (list_books, "列出账套"),
        (list_periods, "列出会计期间"),
        (find_subjects, "查找科目"),
        (accounting_context, "查看账套现状"),
    ):
        add_readonly_tool(
            server, fn, name=fn.__name__, title=title)


__all__ = [
    "accounting_context", "find_subjects", "list_books", "list_periods",
    "register",
]
