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
from sqlalchemy import and_, func, or_, select

from app.accounting.initialization import init_states
from app.accounting.periods import current_accounting_year
from app.accounting.years import subjects_of
from app.api.books import _years_of
from app.core.db import SessionLocal
from app.core.deps import normalize_role
from app.mcp.auth import accessible_books, is_readonly_all_books, require_write_capability
from app.mcp.caliber import (CATEGORY_CN, SUBJECT_PATH_SEP, all_periods,
                               build_subject_paths, clamp_page, clamp_page_size,
                               clause_ilike_expr, current_period,
                               decompose_search_clauses, find_period_by_code,
                               is_cash_code, iso, known_years,
                               latest_closed_period, match_keyword, money_str,
                               normalize_subject_path, period_dict, resolve_year,
                               split_keywords, split_keywords_with_overflow,
                               subject_dict, subject_path_cte)
from app.mcp.errors import McpBadRequest, McpForbiddenError, McpNotFoundError
from app.mcp.schemas import (
    AccountingContextResult,
    FindSubjectsResult,
    ListBooksResult,
    ListPeriodsResult,
    ReportTemplateRef,
    UpdateBookNotesResult,
)
from app.mcp.tools.base import (
    BookId,
    IncludeUnposted,
    LooseText,
    Page,
    PageSize,
    PeriodCode,
    Year,
    _apply_statement_timeout,
    add_readonly_tool,
    add_write_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    require_book,
    require_book_access,
)
from app.models import Book, Period, ReportTemplate, Subject, SysUser, Voucher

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


def _carry_forward_period_ids(
    db, book_id: int, *, from_ord: Optional[int] = None, to_ord: Optional[int] = None
) -> set[int]:
    """哪些期间里有损益结转凭证（按期间 id）；传入期间边界时收窄结转扫描范围。"""
    from sqlalchemy import select

    from app.accounting.organize import carry_forward_clause
    from app.models import Voucher

    stmt = (
        select(Voucher.period_id)
        .where(
            Voucher.book_id == book_id,
            carry_forward_clause(book_id, from_ord=from_ord, to_ord=to_ord),
        )
        .distinct()
    )
    if from_ord is not None or to_ord is not None:
        stmt = stmt.join(Period, Period.id == Voucher.period_id)
        if from_ord is not None:
            stmt = stmt.where(Period.ord >= from_ord)
        if to_ord is not None:
            stmt = stmt.where(Period.ord <= to_ord)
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
    """列表与上下文共用记账进度：2 条分组查询拿全（去掉对 Voucher 的重复扫描）。"""
    if not book_ids:
        return {}
    period_rows = db.execute(
        select(
            Period.book_id,
            Period.year,
            func.count(Period.id),
            func.count(Period.id).filter(Period.locked.is_(True)),
        )
        .where(Period.book_id.in_(book_ids))
        .group_by(Period.book_id, Period.year)
        .order_by(Period.book_id, Period.year)
    ).all()
    counts = {
        (book_id, year): (int(total or 0), int(posted or 0))
        for book_id, year, total, posted in db.execute(
            select(Voucher.book_id, Period.year, func.count(Voucher.id),
                   func.count(Voucher.id).filter(Voucher.status == "POSTED"))
            .join(Period, Period.id == Voucher.period_id)
            .where(Voucher.book_id.in_(book_ids))
            .group_by(Voucher.book_id, Period.year)
        ).all()
    }
    progress: dict[int, list[dict]] = {}
    for book_id, year, total_p, closed_p in period_rows:
        total_v, posted_v = counts.get((book_id, year), (0, 0))
        progress.setdefault(book_id, []).append({
            "year": year,
            "total": int(total_p or 0),
            "closed": int(closed_p or 0),
            "vouchers": total_v,
            "posted_vouchers": posted_v,
            "unposted_vouchers": total_v - posted_v,
            "carried": int(closed_p or 0) >= int(total_p or 0),
        })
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
    "列出当前令牌用户**有授权**的账套，以及每个账套的年度结账进度、初始化进度与账套口径备忘（accounting_notes）。"
    "支持可选 keyword 按账套名/公司名/别名/口径备忘模糊筛选（空格多词 AND），"
    "以及 include_archived=false 只看未归档的活跃账套（默认 true 含归档，活跃账套排在前面）。"
    "years[] 里的 year 是会计年度、total 是该年的期间总数、closed 是已结账期数、"
    "vouchers 是凭证数，posted_vouchers / unposted_vouchers 是真实记账进度，"
    "carried 表示该年是否已全部结完；init 用 subjects_ready / openings_ready 标识初始化完成状态。"
)

_DESC_LIST_PERIODS = (
    "列出账套的**全部会计期间**（code 形如 2026-01），带每期的凭证数、"
    "已记账数与结账状态（locked）。已结账的期间照读不误。"
)

_DESC_FIND_SUBJECTS = (
    "按年度查科目表（支持单账套，也支持不传 book_id 跨全部有权限的活跃账套查科目）。"
    "每个科目均返回完整层级路径 `path`（如「应付账款押金 › 云座2号 › 7层 › 712」），用于一眼区分同名末级科目。"
    "keyword 同时模糊匹配**科目编码与完整科目路径**（大小写不敏感，空格多词 AND，支持跨父子级联匹配如 '押金 2号 712' 或混合标识 '2#712'）；"
    "也支持 path_prefix 按路径前缀/分支过滤、parent_code 只看某父科目的直接下级、max_level 限制最大级次。"
    "按 code_prefix 查子树且未限制 only_leaf=true 时，优先按级次从浅到深返回（父级排在末级前，不被铺位明细挤出）。"
    "要精确取某一个科目（例如编码 1122 本身而不是它以 1122 开头的两百多个下级）请用 exact_code。"
    "不传 year 时取该账套**当前在记的那一年**（不是服务器日历年）。"
    "同一编码在不同年度是两个科目、两个 id，跨年请显式指定 year。"
    "传 include_balance=true 时会顺带计算并返回每个命中科目的最新期末余额与借贷方向"
    "（走账簿引擎同一口径，回答「张三还欠多少钱」一次搞定）。"
    "结果强制分页，page_size 上限 200。"
)

_DESC_ACCOUNTING_CONTEXT = (
    "账套的「现在是什么情况」：当前在记的会计年度、当前期间、"
    "最近一期已结账的期间、当年的科目数与凭证数、现金类科目清单、"
    "账套口径备忘（accounting_notes），以及这个账套有哪些年度的科目表。"
)

_MAX_BOOK_NOTES_LEN = 1000

_DESC_UPDATE_BOOK_NOTES = (
    "由 AI 自主维护指定账套的长期口径备忘（accounting_notes），**当场落库、不需要二次审批**，"
    "只写账套元数据的备注文本，**不动任何凭证、分录、科目、余额或报表**。"
    "写入后会在 list_books / accounting_context / global_search 中自动透出，供后续会话复用。"
    "**什么该写**：查账过程中经事实核实、或经用户明确确认的**长期通用约定**"
    "（例如：铺位口语 2#712 对应 云座2号 › 7层 › 712；同铺位换租户共用末级科目，单户押金需按分录摘要拆分）。"
    "**什么不要写**：不要在查账前自动生成草稿，不要写入一次性查询结论、具体余额数字、临时草稿状态或未经核实的猜测。"
    "accounting_notes 会整体覆盖原值（最多 1000 字，传空串表示清空）：更新前请先读当前 accounting_notes，"
    "合并既有有效约定后整段写回，并尽量把读到的旧值传给 expected_previous 防并发覆盖。"
    "全局只读查询账号、只读成员（VIEWER）及已归档账套禁止写入。"
)


@mcp_tool(
    name="list_books",
    description=_DESC_LIST_BOOKS,
)
def list_books(
    ctx: Context,
    keyword: Annotated[LooseText, Field(
        description="可选：按账套名、公司名或别名模糊筛选（支持空格多词 AND）")] = None,
    include_archived: Annotated[bool, Field(
        description="是否包含已收起归档的账套；默认 true（活跃账套排在前面），传 false 只看活跃账套")] = True,
) -> ListBooksResult:
    """列出当前主体有授权的账套。"""
    tc = current_tool_context(ctx)
    db = tc.db
    # 可见性 100% 来自用户-账套授权表，不搞第二套「令牌账套范围」。
    rows = accessible_books(db, tc.principal)
    all_ids = [book.id for book, _role in rows]

    from app.models import UserBook
    archived_map = dict(db.execute(
        select(UserBook.book_id, UserBook.archived).where(
            UserBook.user_id == tc.principal.user_id,
            UserBook.book_id.in_(all_ids),
        )
    ).all()) if all_ids else {}

    tokens, dropped_tokens = split_keywords_with_overflow(keyword)
    filtered_rows = []
    skipped_archived = 0
    for book, role in rows:
        is_arch = bool(archived_map.get(book.id, False))
        if is_arch and not include_archived:
            skipped_archived += 1
            continue
        if tokens:
            hay = " ".join([
                book.name or "",
                book.company_name or "",
                getattr(book, "aliases", "") or "",
                getattr(book, "accounting_notes", "") or "",
            ]).casefold()
            if not all(t.casefold() in hay for t in tokens):
                continue
        filtered_rows.append((book, role, is_arch))

    # 活跃账套优先排在前面，组内保持原有顺序
    filtered_rows.sort(key=lambda item: (item[2],))

    books = [book for book, _role, _arch in filtered_rows]
    book_ids = [book.id for book in books]
    years_by_book = _year_progress(db, book_ids)
    # 由 _year_progress 直接推出每本账「当前在记年度」，避免 init_states 再扫一次 Voucher & Entry。
    active_year_of: dict[int, int] = {}
    for b in books:
        y_list = years_by_book.get(b.id, [])
        with_v = [y["year"] for y in y_list if (y.get("vouchers") or 0) > 0]
        active_year_of[b.id] = max(with_v) if with_v else int(b.start_year)
    inits = init_states(db, books, years=active_year_of, include_write_checks=False) if books else {}
    for state in inits.values():
        state.pop("step", None)

    items: list[dict[str, Any]] = []
    for book, role, is_arch in filtered_rows:
        years = years_by_book.get(book.id, [])
        items.append({
            "id": book.id,
            "name": book.name,
            "company_name": book.company_name,
            "aliases": getattr(book, "aliases", "") or "",
            "accounting_notes": getattr(book, "accounting_notes", "") or "",
            "role": role,
            "archived": is_arch,
            "start_year": book.start_year,
            "latest_year": years[-1]["year"] if years else book.start_year,
            "years": years,
            "init": _init_brief(inits.get(book.id)),
        })
    tc.count(len(items))
    notes = [
        # **按账号类型说不同的话**：查询专用账号看到的本来就是全集，
        # 拿「撤授权后就看不见了」去解释它，是把一句不成立的话交给 agent ——
        # 它会拿这句话当结论报给用户。
        ("这个账号是「全局只读查询账号」：列出的是**全部**账套"
         "（含以后新建的），它在每一本账上都只能读。"
         if is_readonly_all_books(db, tc.principal.user_id) else
         "只列出当前令牌绑定用户被授权的账套；授权每次调用都重新查，"
         "用户那边撤授权后，下一次调用就看不到这本账了。"),
        "years[] 是该账各年度的结账进度（total 期间总数 / closed 已结账期数 / "
        "carried 是否已全部结完）；init 是当前在记那一年的初始化进度"
        "（subjects_ready 定科目 / openings_ready 录期初）。",
    ]
    if skipped_archived:
        notes.append(f"已按 include_archived=false 隐藏 {skipped_archived} 本已归档账套。")
    if dropped_tokens:
        notes.append(
            f"keyword 超过单次上限 8 个词元，以下 {len(dropped_tokens)} 个词未参与筛选："
            f"{'、'.join(dropped_tokens)}。")
    return envelope(ListBooksResult,
        caliber="navigation",
        notes=notes,
        items=items,
        total=len(items),
    )


@mcp_tool(
    name="list_periods",
    description=_DESC_LIST_PERIODS,
)
def list_periods(
    ctx: Context,
    book_id: BookId,
    year: Year = None,
) -> ListPeriodsResult:
    """列出一个账套的全部会计期间（可按 year 筛选单年）。"""
    tc = current_tool_context(ctx)
    db = tc.db
    book = require_book(tc, book_id)
    periods = all_periods(db, book_id)
    if year is not None:
        periods = [p for p in periods if p.year == int(year)]
    totals, posted = _voucher_counts(db, book_id, periods)
    from_ord = periods[0].ord if periods else None
    to_ord = periods[-1].ord if periods else None
    carry_periods = (
        _carry_forward_period_ids(db, book_id, from_ord=from_ord, to_ord=to_ord)
        if periods else set()
    )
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


def _attach_subject_balances(
    db,
    items: list[dict[str, Any]],
    window: list[Subject],
    *,
    period_code: Optional[str],
    include_unposted: bool,
) -> None:
    """按 (book_id, year) 批量用 LedgerEngine 挂载最新期末余额（同一口径，不逐行重算）。"""
    if not items or not window:
        return
    from app.ledger.engine import LedgerEngine
    from app.ledger.queries import balance_sheet_of_accounts, subjects_for_periods

    groups: dict[tuple[int, int], list[int]] = {}
    for idx, subj in enumerate(window):
        groups.setdefault((subj.book_id, subj.year), []).append(idx)

    for (bid, yr), idxs in groups.items():
        if period_code:
            period = find_period_by_code(db, bid, period_code)
            if period.year != yr:
                raise McpBadRequest(
                    f"period_code（{period.code}，属 {period.year} 年度）与科目表年度 {yr} 不一致；"
                    "请保持二者同年度，或省略 year 自动按 period_code 所在年度查科目表。")
        else:
            # 取该年度内最近一期有凭证的期间；若该年无凭证则取该年最后一期
            year_periods = [p for p in all_periods(db, bid) if p.year == yr]
            if not year_periods:
                continue
            cur = current_period(db, bid)
            if cur is not None and cur.year == yr:
                period = cur
            else:
                period = year_periods[-1]
        eng = LedgerEngine.for_ledger(db, bid, include_unposted)
        subjs = subjects_for_periods(db, bid, [period])
        rows, _check = balance_sheet_of_accounts(
            db, bid, subjs, period, include_unposted, eng=eng)
        by_sid = {r["subject_id"]: r for r in rows}
        for i in idxs:
            s = window[i]
            brow = by_sid.get(s.id)
            if brow is None:
                continue
            items[i]["balance_period"] = period.code
            items[i]["closing"] = money_str(brow["closing"])
            items[i]["side"] = brow["direction"]


@mcp_tool(
    name="find_subjects",
    description=_DESC_FIND_SUBJECTS,
)
def find_subjects(
    ctx: Context,
    book_id: Annotated[Optional[int], Field(
        description="账套 id（从 list_books 获取）；不传时跨全部有权限的活跃账套查科目"
                    "（需至少提供一个筛选条件）")] = None,
    year: Year = None,
    keyword: Annotated[LooseText, Field(
        description="同时模糊匹配科目编码与完整科目路径（支持空格多词 AND、跨父子级匹配如 '押金 云座2号 712'，也支持 '2#712'）")] = None,
    exact_code: Annotated[LooseText, Field(
        description="按科目编码**精确**匹配（不做前缀/模糊）；取某个具体科目时用它，"
                    "避免 keyword='1122' 一下命中两百多个")] = None,
    code_prefix: Annotated[LooseText, Field(
        description="按科目编码前缀匹配（如 '1002' 只命中 1002 及其下级；未设 only_leaf=true 时按级次从浅到深返回，父级优先）")] = None,
    path_prefix: Annotated[LooseText, Field(
        description="按完整科目路径前缀或分支路径过滤（分隔符支持 › / > —，如 '应付账款押金 › 云座2号' 或 '云座2号/7层'）")] = None,
    parent_code: Annotated[LooseText, Field(
        description="只返回该编码科目的**直接下级**（如传 '220204' 只看云座2号下面的各楼层，不被更深层的末级明细挤出）")] = None,
    max_level: Annotated[Optional[int], Field(
        description="只返回级次 ≤ max_level 的科目（如 max_level=3 看前三级科目树结构）")] = None,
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
    include_archived: Annotated[bool, Field(
        description="跨账套模式（未传 book_id）下是否包含已归档账套；默认 false")] = False,
    include_balance: Annotated[bool, Field(
        description="是否顺带计算每个命中科目的最新期末余额（balance_period / closing / side，含未记账口径）；默认 false")] = False,
    period_code: PeriodCode = None,
    include_unposted: IncludeUnposted = True,
    page: Page = 1,
    page_size: PageSize = None,
) -> FindSubjectsResult:
    """按年度查科目表，支持单账套或跨授权账套全路径匹配、树导航与可选余额挂载。"""
    tc = current_tool_context(ctx)
    db = tc.db
    want_category = _normalize_category(category)
    want_direction = _normalize_direction(direction)
    clean_exact = exact_code.strip() if exact_code and exact_code.strip() else None
    clean_prefix = code_prefix.strip() if code_prefix and code_prefix.strip() else None
    clean_parent = parent_code.strip() if parent_code and parent_code.strip() else None
    clean_path_prefix = normalize_subject_path(path_prefix) or None
    if max_level is not None and int(max_level) < 1:
        raise McpBadRequest(f"max_level 必须是 ≥ 1 的整数，收到的是 {max_level!r}")
    kw_tokens, dropped_kw_tokens = split_keywords_with_overflow(keyword)
    kw_clauses, kw_decomposed = decompose_search_clauses(kw_tokens)
    need_path_filter = bool(kw_clauses or clean_path_prefix)
    bfs_parent_first = bool(clean_prefix and not only_leaf and not clean_parent)

    def _common_filters(path_col=None, parent_scope_clause=None) -> list:
        conds = []
        if clean_exact:
            conds.append(Subject.code == clean_exact)
        if clean_prefix:
            conds.append(Subject.code.startswith(clean_prefix))
        if clean_parent and parent_scope_clause is not None:
            parent_subq = select(Subject.id).where(parent_scope_clause, Subject.code == clean_parent)
            conds.append(Subject.parent_id.in_(parent_subq))
        if clean_path_prefix and path_col is not None:
            conds.append(or_(
                path_col.ilike(f"{clean_path_prefix}%"),
                path_col.ilike(f"%{SUBJECT_PATH_SEP}{clean_path_prefix}%"),
            ))
        for clause in kw_clauses:
            if path_col is not None:
                conds.append(or_(
                    clause_ilike_expr(Subject.code, clause),
                    clause_ilike_expr(path_col, clause),
                ))
            else:
                conds.append(or_(
                    clause_ilike_expr(Subject.code, clause),
                    clause_ilike_expr(Subject.name, clause),
                ))
        if max_level is not None:
            conds.append(Subject.level <= int(max_level))
        if want_category:
            conds.append(Subject.category == want_category)
        if want_direction:
            conds.append(Subject.direction == want_direction)
        if only_leaf:
            conds.append(Subject.is_leaf.is_(True))
        if active_only:
            conds.append(Subject.active.is_(True))
        return conds

    current_page = clamp_page(page)
    size = clamp_page_size(page_size)
    start = (current_page - 1) * size

    if book_id is None:
        # 跨账套科目查询模式：必须至少带一个筛选条件，防无条件拖出全库 2.8 万科目
        if not (
            clean_exact or clean_prefix or clean_parent or clean_path_prefix
            or kw_clauses or want_category or want_direction
        ):
            raise McpBadRequest(
                "不传 book_id 跨账套查科目时，至少需提供 keyword、exact_code、code_prefix、"
                "path_prefix、parent_code、category 或 direction 之一；若要看单本账完整科目表，请传入 book_id。")
        if period_code:
            raise McpBadRequest("跨账套查科目不支持单账套 period_code；请省略 period_code 或指定 book_id")
        from app.models import UserBook
        auth_rows = accessible_books(db, tc.principal)
        auth_ids = [b.id for b, _role in auth_rows]
        arch_map = dict(db.execute(
            select(UserBook.book_id, UserBook.archived).where(
                UserBook.user_id == tc.principal.user_id,
                UserBook.book_id.in_(auth_ids),
            )
        ).all()) if auth_ids else {}
        target_books = [
            b for b, _role in auth_rows
            if include_archived or not bool(arch_map.get(b.id, False))
        ]
        book_map = {b.id: b for b in target_books}
        target_ids = list(book_map.keys())
        if not target_ids:
            return envelope(
                FindSubjectsResult, caliber="subject",
                notes=["当前没有可扫描的授权账套。"],
                book_id=None, year=int(year) if year is not None else None,
                total=0, page=current_page, page_size=size,
                paging=paging_block(page=current_page, requested=page_size,
                                    effective=size, returned=0, total=0),
                items=[], hint=None,
            )
        if year is not None:
            scope_clause = and_(Subject.book_id.in_(target_ids), Subject.year == int(year))
        else:
            # 每本账按其「当前在记年度」查，单条 OR 组合下推
            yprog = _year_progress(db, target_ids)
            pair_clauses = []
            for b in target_books:
                y_list = yprog.get(b.id, [])
                with_v = [y["year"] for y in y_list if (y.get("vouchers") or 0) > 0]
                cur_y = max(with_v) if with_v else int(b.start_year)
                pair_clauses.append(and_(Subject.book_id == b.id, Subject.year == cur_y))
            scope_clause = or_(*pair_clauses)

        order_cols = (
            (Subject.book_id.asc(), Subject.level.asc(), Subject.code.asc())
            if bfs_parent_first else (Subject.book_id.asc(), Subject.code.asc())
        )
        path_by_id: dict[int, str] = {}
        if need_path_filter:
            p_cte = subject_path_cte(scope_clause, name="fs_cross_path")
            common = _common_filters(path_col=p_cte.c.path, parent_scope_clause=scope_clause)
            total = int(db.scalar(
                select(func.count(Subject.id))
                .join(p_cte, p_cte.c.id == Subject.id)
                .where(scope_clause, *common)
            ) or 0)
            paired = list(db.execute(
                select(Subject, p_cte.c.path)
                .join(p_cte, p_cte.c.id == Subject.id)
                .where(scope_clause, *common)
                .order_by(*order_cols)
                .offset(start)
                .limit(size)
            ).all()) if total else []
            window = [s for s, _p in paired]
            path_by_id = {int(s.id): str(p or s.name or "") for s, p in paired}
        else:
            common = _common_filters(parent_scope_clause=scope_clause)
            total = int(db.scalar(
                select(func.count(Subject.id)).where(scope_clause, *common)
            ) or 0)
            window = list(db.scalars(
                select(Subject)
                .where(scope_clause, *common)
                .order_by(*order_cols)
                .offset(start)
                .limit(size)
            ).all()) if total else []
            path_by_id = build_subject_paths(db, window) if window else {}

        parent_ids = {row.parent_id for row in window if row.parent_id is not None}
        code_by_id = dict(db.execute(
            select(Subject.id, Subject.code).where(Subject.id.in_(parent_ids))
        ).all()) if parent_ids else {}

        items = []
        for row in window:
            d = subject_dict(
                row,
                parent_code=code_by_id.get(row.parent_id),
                path=path_by_id.get(int(row.id)),
            )
            d["book_id"] = row.book_id
            d["book_name"] = book_map[row.book_id].name if row.book_id in book_map else ""
            items.append(d)

        if include_balance and items:
            _attach_subject_balances(
                db, items, window, period_code=None, include_unposted=include_unposted)

        tc.count(total)
        notes = [
            f"本次跨 {len(target_ids)} 本有权限的"
            + ("账套" if include_archived else "活跃账套")
            + ("查各自当前在记年度的科目表。" if year is None else f"查 {int(year)} 年度科目表。"),
            f"共命中 {total} 个科目，本次返回第 {current_page} 页（每页最多 {size} 个）。",
        ]
        if bfs_parent_first:
            notes.append("按 code_prefix 查询且未限定末级：已按级次从浅到深排序（父级优先），避免父科目被末级明细挤出。")
        if kw_decomposed:
            notes.append("关键词含混合标识，已自动拆分并在完整科目路径上联合匹配："
                         + " + ".join(c.label for c in kw_clauses) + "。")
        if include_balance:
            notes.append(
                "已附带各科目最新期间的期末余额（balance_period / closing / side，按账簿引擎口径；"
                + ("含未记账凭证）。" if include_unposted else "仅含已记账凭证）。")
            )
        if dropped_kw_tokens:
            notes.append(
                f"keyword 超过单次上限 8 个词元，以下 {len(dropped_kw_tokens)} 个词未参与筛选："
                f"{'、'.join(dropped_kw_tokens)}。")
        return envelope(
            FindSubjectsResult,
            caliber="subject",
            notes=notes,
            book_id=None,
            year=int(year) if year is not None else None,
            total=total,
            page=current_page,
            page_size=size,
            paging=paging_block(page=current_page, requested=page_size,
                                effective=size, returned=len(items), total=total),
            items=items,
            hint=None,
        )

    book = require_book(tc, book_id)
    target_period = find_period_by_code(db, book_id, period_code) if period_code else None
    if target_period is not None and year is not None and target_period.year != int(year):
        raise McpBadRequest(
            f"period_code（{target_period.code}，属 {target_period.year} 年度）与 year={int(year)} "
            "不属于同一会计年度；请保持二者同年度，或省略 year 自动按 period_code 所在年度取科目表。")
    # 年度必须显式化：传了 period_code 且未传 year 时取期间所在年度，否则取账套当前在记年度。
    resolved_year = (
        target_period.year if (year is None and target_period is not None)
        else resolve_year(db, book, year)
    )
    single_scope = and_(Subject.book_id == book_id, Subject.year == resolved_year)
    order_cols = (Subject.level.asc(), Subject.code.asc()) if bfs_parent_first else (Subject.code.asc(),)
    path_by_id = {}
    if need_path_filter:
        p_cte = subject_path_cte(single_scope, name="fs_single_path")
        conds = [single_scope, *_common_filters(path_col=p_cte.c.path, parent_scope_clause=single_scope)]
        total = int(db.scalar(
            select(func.count(Subject.id))
            .join(p_cte, p_cte.c.id == Subject.id)
            .where(*conds)
        ) or 0)
        paired = list(db.execute(
            select(Subject, p_cte.c.path)
            .join(p_cte, p_cte.c.id == Subject.id)
            .where(*conds)
            .order_by(*order_cols)
            .offset(start)
            .limit(size)
        ).all()) if total else []
        window = [s for s, _p in paired]
        path_by_id = {int(s.id): str(p or s.name or "") for s, p in paired}
    else:
        conds = [single_scope, *_common_filters(parent_scope_clause=single_scope)]
        total = int(db.scalar(
            select(func.count(Subject.id)).where(*conds)
        ) or 0)
        window = list(db.scalars(
            select(Subject)
            .where(*conds)
            .order_by(*order_cols)
            .offset(start)
            .limit(size)
        ).all()) if total else []
        path_by_id = build_subject_paths(db, window) if window else {}

    parent_ids = {row.parent_id for row in window if row.parent_id is not None}
    code_by_id = dict(db.execute(
        select(Subject.id, Subject.code).where(Subject.id.in_(parent_ids))
    ).all()) if parent_ids else {}

    items = [
        subject_dict(
            row,
            parent_code=code_by_id.get(row.parent_id),
            path=path_by_id.get(int(row.id)),
        )
        for row in window
    ]
    if include_balance and items:
        _attach_subject_balances(
            db, items, window, period_code=period_code, include_unposted=include_unposted)
    tc.count(total)

    notes = [
        f"科目表按 {resolved_year} 年度取"
        + ("（按 period_code 所在年度自动确定）" if (year is None and target_period is not None)
           else ("（未指定年度，取的是该账套当前在记的那一年）" if year is None
                 else "（按入参指定）")),
        f"共命中 {total} 个科目，本次返回第 {current_page} 页（每页最多 {size} 个）。",
    ]
    if bfs_parent_first:
        notes.append("按 code_prefix 查询且未限定末级：已按级次从浅到深排序（父级优先），避免父科目被末级明细挤出。")
    if kw_decomposed:
        notes.append("关键词含混合标识，已自动拆分并在完整科目路径上联合匹配："
                     + " + ".join(c.label for c in kw_clauses) + "。")
    if dropped_kw_tokens:
        notes.append(
            f"keyword 超过单次上限 8 个词元，以下 {len(dropped_kw_tokens)} 个词未参与筛选："
            f"{'、'.join(dropped_kw_tokens)}。")
    if include_balance:
        notes.append(
            "已附带各科目期末余额（balance_period / closing / side，按账簿引擎口径；"
            + ("含未记账凭证）。" if include_unposted else "仅含已记账凭证）。")
        )
    hint = None
    if total == 0:
        has_any_in_year = db.scalar(
            select(Subject.id)
            .where(Subject.book_id == book_id, Subject.year == resolved_year)
            .limit(1)
        ) is not None
        if not has_any_in_year:
            notes.append(
                f"该账套 {resolved_year} 年还没有科目表；"
                f"现有科目表的年度是 {known_years(db, book_id) or '（无）'}。")
        # 单条 DISTINCT year SQL 查其他年度是否有同一筛选命中（取代全量加载历年科目表）。
        other_scope = and_(Subject.book_id == book_id, Subject.year != resolved_year)
        if need_path_filter:
            other_cte = subject_path_cte(other_scope, name="fs_other_year_path")
            other_conds = _common_filters(path_col=other_cte.c.path, parent_scope_clause=other_scope)
            other_stmt = (
                select(Subject.year)
                .join(other_cte, other_cte.c.id == Subject.id)
                .where(other_scope, *other_conds)
                .distinct()
            )
        else:
            other_conds = _common_filters(parent_scope_clause=other_scope)
            other_stmt = select(Subject.year).where(other_scope, *other_conds).distinct()
        other = sorted(int(y) for y in db.scalars(other_stmt).all())
        if other:
            what = "编码" if (clean_exact or clean_prefix or clean_parent) else "关键字"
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
            "posted_vouchers": 0, "unposted_vouchers": 0, "carried": False,
        })
        row["subject_count"] = counts.get(year, 0)
        year_rows.append(row)

    # 从 progress 推当前在记年度（有凭证的最大年度，否则启用年度），避免再扫一次 Voucher。
    with_v_years = [y for y, info in progress.items() if (info.get("vouchers") or 0) > 0]
    current_year = max(with_v_years) if with_v_years else int(book.start_year)
    current_subject_count = counts.get(current_year, 0)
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

    # SQL 直接过滤现金类科目，避免水化整张年度 1,000+ 科目 ORM 对象。
    from app.mcp.caliber import CASH_SUBJECT_PREFIXES
    cash_rows = db.scalars(
        select(Subject)
        .where(
            Subject.book_id == book_id,
            Subject.year == current_year,
            or_(*[Subject.code.startswith(p) for p in CASH_SUBJECT_PREFIXES]),
        )
        .order_by(Subject.code)
    ).all()
    cash_subjects = [
        {"id": s.id, "code": s.code, "name": s.name, "year": s.year,
         "is_leaf": bool(s.is_leaf), "active": bool(s.active)}
        for s in cash_rows
    ]
    templates = _available_templates(db, book_id)

    # **角色取自同一条查询**（``auth.require_book_access``）：它是「这个主体在
    # 这个账套上是什么角色」的**唯一**实现。手工查授权表的话，查询专用账号
    # 拿到的是 None，角色就成了空串 —— 读起来像「没有权限」，而事实是
    # 「全部账套都能读」。
    link = require_book_access(db, tc.principal, book_id)

    ctx_notes = [
        "current_period 是当前在记的那一期（账上一张凭证都没有时取最后一个期间 —— "
        "「还没有凭证」不等于「没有当前期」）；latest_closed_period 是最近一期"
        "已结账的期间，还没结过账时为 null。",
        "years[] 里 posted_vouchers / unposted_vouchers 给出**记账进度**："
        "unposted_vouchers > 0 ⇒ 这一年的账还没记完；取数工具默认**已含**"
        "未记账凭证（要只看已记账传 include_unposted=false）。",
        "templates 按“用户模板优先”排序：builtin=false 的是账套自定义模板，"
        "应优先使用；调用 render_report 时优先传 template_id，"
        "不要只凭内置 template_code 猜。",
    ]
    book_notes = (getattr(book, "accounting_notes", "") or "").strip()
    if book_notes:
        ctx_notes.insert(0, f"账套口径备忘：{book_notes}")

    tc.count(current_subject_count)
    return envelope(AccountingContextResult,
        caliber="context",
        notes=ctx_notes,
        book={
            "id": book.id,
            "name": book.name,
            "company_name": book.company_name,
            "aliases": getattr(book, "aliases", "") or "",
            "accounting_notes": book_notes,
            "role": link.role if link is not None else "",
            "archived": bool(getattr(link, "archived", False)),
            "start_year": book.start_year,
            "start_month": book.start_month,
            "subject_code_rule": book.subject_code_rule,
        },
        years=year_rows,
        current_accounting_year=current_year,
        current_period=now_out,
        latest_closed_period=closed_out,
        subject_count=current_subject_count,
        voucher_count=current_vouchers,
        cash_subjects=cash_subjects,
        templates=templates,
    )


@mcp_tool(
    name="update_book_notes",
    description=_DESC_UPDATE_BOOK_NOTES,
)
def update_book_notes(
    ctx: Context,
    book_id: BookId,
    accounting_notes: Annotated[str, Field(
        description="最新的完整账套口径备忘（最多 1000 字；传空串表示清空）。会整体覆盖原值，请合并既有有效约定后写入")],
    expected_previous: Annotated[Optional[str], Field(
        description="可选乐观锁：你此前读到的旧口径备忘；若与当前库里不一致则拒绝覆盖，防止并发丢改动")] = None,
) -> UpdateBookNotesResult:
    """由 AI 维护账套的长期口径备忘（直接落库，不动账务数字）。"""
    tc = current_tool_context(ctx)
    db = tc.db

    require_write_capability(db, tc.principal, subject="维护账套口径备忘")
    book = require_book(tc, book_id)
    link = require_book_access(db, tc.principal, book_id)
    if getattr(link, "archived", False):
        raise McpForbiddenError("该账套已收起归档，不能修改口径备忘")
    user = db.get(SysUser, tc.principal.user_id)
    is_admin = bool(user is not None and user.is_admin)
    if not is_admin and normalize_role(link.role if link is not None else None) == "VIEWER":
        raise McpForbiddenError("只读成员（VIEWER）不能修改账套口径备忘")

    cleaned = (accounting_notes or "").strip()
    if len(cleaned) > _MAX_BOOK_NOTES_LEN:
        raise McpBadRequest(
            f"accounting_notes 最多 {_MAX_BOOK_NOTES_LEN} 字，当前收到 {len(cleaned)} 字；请精简为长期口径要点。")
    want_prev = expected_previous.strip() if expected_previous is not None else None

    target_book_id = book.id
    target_user_id = tc.principal.user_id
    tc.release_db()

    write_db = SessionLocal()
    try:
        _apply_statement_timeout(write_db)
        book_row = write_db.get(Book, target_book_id)
        user_row = write_db.get(SysUser, target_user_id)
        if book_row is None:  # pragma: no cover - 防御
            raise McpNotFoundError("账套不存在")
        prev = (book_row.accounting_notes or "").strip()
        if want_prev is not None and prev != want_prev:
            raise McpBadRequest(
                "该账套的口径备忘在你读取之后已被更新（expected_previous 不一致），"
                "本次未覆盖；请先调用 accounting_context 重读最新 accounting_notes 后合并再提交。")
        changed = (prev != cleaned)
        book_name = book_row.name
        if changed:
            book_row.accounting_notes = cleaned
            write_db.flush()
            from app.accounting.audit_helper import log as audit_log

            audit_log(
                write_db,
                action="UPDATE",
                entity="book",
                entity_id=book_row.id,
                user=user_row,
                book_id=book_row.id,
                detail="AI 维护账套口径备忘",
                before={"accounting_notes": prev},
                after={"accounting_notes": cleaned},
            )
            write_db.commit()
    except Exception:
        write_db.rollback()
        raise
    finally:
        write_db.close()

    tc.count(1 if changed else 0)
    return envelope(
        UpdateBookNotesResult,
        caliber="book_notes",
        notes=[
            ("已更新该账套的口径备忘（当场落库，未改动任何凭证、科目或报表数据）。"
             if changed else "口径备忘内容与当前一致，未产生改动。"),
            "后续 list_books / accounting_context / global_search 会自动带出这份口径备忘。",
        ],
        book_id=target_book_id,
        book_name=book_name,
        previous_notes=prev,
        accounting_notes=cleaned,
        updated=changed,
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
    add_write_tool(
        server, update_book_notes, name=update_book_notes.__name__,
        title="维护账套口径备忘")


__all__ = [
    "accounting_context", "find_subjects", "list_books", "list_periods",
    "register", "update_book_notes",
]
