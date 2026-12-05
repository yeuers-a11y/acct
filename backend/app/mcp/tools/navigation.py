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
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import is_read_only, normalize_role
from app.mcp.auth import (accessible_books, is_readonly_all_books,
                          require_book_access, require_write_capability)
from app.mcp.caliber import (CATEGORY_CN, SubjectCatalog, SubjectCatalogEntry,
                               all_periods, alt_path_prefix, clamp_page, clamp_page_size,
                               clause_ilike_expr, current_period,
                               decompose_search_clauses, find_period_by_code,
                               get_subject_catalogs, iso,
                               known_years, latest_closed_period,
                               money_str,
                               normalize_subject_path, path_prefix_matches,
                               path_prefix_sql_clause, period_dict,
                               resolve_year,
                               split_keywords_with_overflow, subject_dict)
from app.mcp.errors import McpBadRequest, McpForbiddenError, McpNotFoundError
from app.mcp.schemas import (
    AccountingContextResult,
    FindSubjectsResult,
    ListBooksResult,
    ListPeriodsResult,
    UpdateBookNotesResult,
)
from app.mcp.tools.base import (
    BookId,
    IncludeUnpostedNoCoverage,
    LooseText,
    Page,
    PageSize,
    Year,
    _apply_statement_timeout,
    add_readonly_tool,
    add_write_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    require_book,
    require_book_with_link,
)
from app.models import Book, BookYear, Period, ReportTemplate, Subject, SysUser, UserBook, Voucher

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


def _carry_forward_voucher_counts(db, book_id: int, periods: list) -> dict[int, int]:
    """每个期间的**损益结转凭证张数**（按期间 id 索引）。

    **为什么要张数，而不是「有没有」。** 实测「优雅」那本账 2026 年 48 张
    未记账凭证里，14 张是「期间损益结转」—— 报「还差 48 张要过账」把工作量
    虚高了一倍多，而真正要人工复核的业务凭证只有 34 张。
    """
    from sqlalchemy import select

    from app.accounting.organize import carry_forward_clause
    from app.models import Voucher

    if not periods:
        return {}
    from_ord = periods[0].ord
    to_ord = periods[-1].ord
    stmt = (
        select(Voucher.period_id, func.count(Voucher.id))
        .where(
            Voucher.book_id == book_id,
            carry_forward_clause(book_id, from_ord=from_ord, to_ord=to_ord),
        )
        .group_by(Voucher.period_id)
    )
    stmt = stmt.join(Period, Period.id == Voucher.period_id)
    if from_ord is not None:
        stmt = stmt.where(Period.ord >= from_ord)
    if to_ord is not None:
        stmt = stmt.where(Period.ord <= to_ord)
    return {int(pid): int(n) for pid, n in db.execute(stmt).all()}


def _posting_progress(db, book_id: int, *, periods: list,
                      year_progress: dict[int, dict],
                      subject_counts: dict[int, int]) -> dict[str, Any]:
    """这个账套「记到哪一步」的进度视图（一次给全，别让调用方三处拼）。"""
    ordered = sorted(periods, key=lambda p: p.ord)
    closed_count = sum(1 for p in ordered if p.locked)
    # **连续未结账**：从最近一期已结账期间之后一路数到现在。
    # 优雅那本账 2025-07 ~ 2026-12 连续 18 期没封账，这个事实从任何单个
    # 字段都读不出来，只能自己一期期数。
    streak = 0
    since = None
    for p in reversed(ordered):
        if p.locked:
            break
        streak += 1
        since = p
    code_of = {p.id: p.code for p in ordered}

    def _last_voucher(status: Optional[str]):
        stmt = select(Voucher.voucher_date, Voucher.period_id).where(
            Voucher.book_id == book_id)
        if status is not None:
            stmt = stmt.where(Voucher.status == status)
        row = db.execute(
            stmt.order_by(Voucher.voucher_date.desc(), Voucher.id.desc()).limit(1)
        ).first()
        if row is None:
            return None, None
        return row[0], code_of.get(row[1])

    posted_date, posted_period = _last_voucher("POSTED")
    any_date, any_period = _last_voucher(None)

    unposted_total = sum(int((row or {}).get("unposted_vouchers") or 0)
                          for row in year_progress.values())
    by_year = []
    for year in sorted(year_progress):
        row = dict(year_progress[year])
        row["subject_count"] = subject_counts.get(year, 0)
        by_year.append(row)
    return {
        "unposted_vouchers": unposted_total,
        "unposted_by_year": by_year,
        "periods_total": len(ordered),
        "periods_closed": closed_count,
        "periods_open": len(ordered) - closed_count,
        "unclosed_streak": streak,
        "unclosed_since": since.code if since is not None else None,
        "last_posted_date": posted_date.isoformat() if posted_date else None,
        "last_posted_period": posted_period,
        "last_voucher_date": any_date.isoformat() if any_date else None,
        "last_voucher_period": any_period,
    }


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
            # **别名叫「全年都结账了」**：carried 这个名字会被读成「做没做
            # 损益结转」，而它算的是「这一年的期间有没有全部封账」——
            # 与期间级的 has_carry_forward 正好是两件事。
            "year_fully_closed": int(closed_p or 0) >= int(total_p or 0),
        })
    return progress


def _pending_counts(db, book_id: int, periods: list) -> tuple[dict, dict, Optional[str]]:
    """每期「还没进账」的东西 + 银行侧对账单覆盖到哪天。

    **为什么要有它。** 「这一期记完了吗」不能只看凭证数：实测星悦荟
    2026-10 只有 5 张凭证，门外还站着 82 张没转的发票和 15 笔没关联凭证的
    银行流水 —— 只看凭证数会把「没记完」的规模低估一个数量级。

    两条分组聚合拿全（不逐期各查一遍）：发票按**开票月**归期、流水按
    **交易日**归期。
    """
    from datetime import date as _date

    from app.models import BankStatement, BankStatementRow, InvoiceRecord

    months = {(int(p.year), int(p.month)) for p in periods}
    if not months:
        return {}, {}, None
    lo = _date(min(y for y, _m in months), 1, 1)
    hi = _date(max(y for y, _m in months), 12, 31)

    pending_inv: dict[tuple[int, int], int] = {}
    for issue_date, count in db.execute(
            select(InvoiceRecord.issue_date, func.count(InvoiceRecord.id))
            .where(InvoiceRecord.book_id == book_id,
                   InvoiceRecord.status == "READY",
                   InvoiceRecord.issue_date.isnot(None),
                   InvoiceRecord.issue_date >= lo,
                   InvoiceRecord.issue_date <= hi)
            .group_by(InvoiceRecord.issue_date)
    ).all():
        key = (int(issue_date.year), int(issue_date.month))
        if key in months:
            pending_inv[key] = pending_inv.get(key, 0) + int(count)

    unmatched_tx: dict[tuple[int, int], int] = {}
    for tx_date, count in db.execute(
            select(BankStatementRow.tx_date, func.count(BankStatementRow.id))
            .where(BankStatementRow.book_id == book_id,
                   BankStatementRow.matched_voucher_id.is_(None),
                   BankStatementRow.status != "IGNORED",
                   BankStatementRow.tx_date.isnot(None),
                   BankStatementRow.tx_date >= lo,
                   BankStatementRow.tx_date <= hi)
            .group_by(BankStatementRow.tx_date)
    ).all():
        key = (int(tx_date.year), int(tx_date.month))
        if key in months:
            unmatched_tx[key] = unmatched_tx.get(key, 0) + int(count)

    latest = db.scalar(
        select(func.max(BankStatement.period_end)).where(BankStatement.book_id == book_id))
    return pending_inv, unmatched_tx, (latest.isoformat() if latest else None)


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
    "授权按调用实时判定：用户那边撤授权后，下一次调用就看不到这本账了。"
    "支持可选 keyword 按账套名/公司名/别名/口径备忘模糊筛选（空格多词 AND），"
    "以及 include_archived=false 只看未归档的活跃账套（默认 true 含归档，活跃账套排在前面）。"
    "years[] 里的 year 是会计年度、total 是该年的期间总数、closed 是已结账期数、"
    "vouchers 是凭证数，posted_vouchers / unposted_vouchers 是真实记账进度，"
    "carried（别名 year_fully_closed）表示该年是否已全部结完（**每一期都封账**）—— "
    "与期间级的 has_carry_forward「这一期有没有损益结转凭证」不是一回事，名字像、意思相反；"
    "init 用 subjects_ready / openings_ready 标识初始化完成状态。"
    "**账套多时先传 brief=true**：那时每项只给 id / name / company_name / aliases / "
    "accounting_notes / role / archived / start_year / "
    "latest_year / current_year / year_count / current_year_progress（years[] 与 init 为空，"
    "但**当前年度的记账进度仍带着**），返回体小一个量级 —— "
    "全量清单在 25 本账时能到 76 KB，会被截断。"
    "**账套名 name 可能带序号前缀**（如「6、优雅」），干净的公司名在 company_name —— "
    "按口语定位用 keyword 模糊匹配更稳，别按 name 精确匹配。"
    "**返回体形状（键名以这里为准）**：账套清单在 `items[]`，每项主键 `id` 是账套 id；各年的进度在该项的 `years[]` 里。"
)

_DESC_LIST_PERIODS = (
    "列出账套的**全部会计期间**（code 形如 2026-01），带每期的凭证数、"
    "已记账数与结账状态（locked）。已结账的期间照读不误。"
    "期间按账套内连续序号 ord 排序；vouchers 是该期凭证总数、posted 是其中"
    "已记账的、unposted = vouchers - posted。"
    "locked=true 表示该期已结账（封账后不能再写凭证，但账照读不误）。"
    "has_carry_forward=true 表示该期有损益结转凭证 —— 它把损益余额搬到"
    "「本年利润」，聚合收入/费用时通常要排除（多个工具的金额口径都受它影响）；"
    "**carry_forward_vouchers 是这些结转凭证的张数** —— 结转凭证不是业务单据，"
    "「还差多少张要过账」用它从 vouchers 里扣掉，才是真正要人工复核的工作量。**「这一期记完了吗」不能只看凭证数**：发票没转、银行流水没关联凭证，账上就是没记。每期还有 `pending_invoices`（该期待转凭证的发票数）与 `unmatched_transactions`（该期银行流水里没关联凭证的笔数）；`statement_coverage` 是银行侧对账单覆盖到哪天。**返回体形状（键名以这里为准）**：期间清单在 `items[]`，每项主键 `id` 是期间 id。"
)

_DESC_FIND_SUBJECTS = (
    "按年度查科目表（支持单账套，也支持不传 book_id 跨全部有权限的活跃账套查科目）。"
    "每个科目均返回完整层级路径 `path`（如「应付账款押金 › 云座2号 › 7层 › 712」），用于一眼区分同名末级科目。"
    "keyword 同时模糊匹配**科目编码与完整科目路径**（大小写不敏感，空格多词 AND，支持跨父子级联匹配如 '押金 2号 712' 或混合标识 '2#712'）；"
    "也支持 path_prefix 按路径前缀/分支过滤、parent_code 只看某父科目的直接下级、max_level 限制最大级次。"
    "按 code_prefix 查子树且未限制 only_leaf=true 时，优先按级次从浅到深返回（父级排在末级前，不被铺位明细挤出）。"
    "要精确取某一个科目（例如编码 1122 本身而不是它以 1122 开头的两百多个下级）请用 exact_code。"
    "不传 year 时取该账套**当前在记的那一年**（不是服务器日历年）。"
    "传了 period_code 且未传 year 时，取那个期间所在年度。"
    "同一编码在不同年度是两个科目、两个 id，跨年请显式指定 year。"
    "传 include_balance=true 时会顺带计算并返回每个命中科目的最新期末余额与借贷方向"
    "（走账簿引擎同一口径，且只计算本页返回的科目，不会为整张科目表算余额；"
    "回答「张三还欠多少钱」一次搞定）。**余额默认含未记账凭证**（与 ledger_balance "
    "的默认口径一致）；传 include_unposted=false 才只算已记账。"
    "结果强制分页，page_size 上限 200。**返回体形状（键名以这里为准）**：命中的科目在 `items[]`，每项主键 `id` 是科目 id（**年度专属**，同一编码跨年是两个 id）；`subject_id` 是同一个值的别名，两个字段都在，取哪个都行。"
)

_DESC_ACCOUNTING_CONTEXT = (
    "账套的「现在是什么情况」：当前在记的会计年度、当前期间、"
    "最近一期已结账的期间、当年的科目数与凭证数、现金类科目清单、"
    "账套口径备忘（accounting_notes），以及这个账套有哪些年度的科目表。"
    "current_period 是当前在记的那一期（账上一张凭证都没有时取最后一个期间 ——"
    "「还没有凭证」不等于「没有当前期」）；latest_closed_period 是最近一期已"
    "结账的期间，还没结过账时为 null。years[] 里 posted_vouchers / "
    "unposted_vouchers 给出记账进度：unposted_vouchers > 0 ⇒ 这一年的账还没记完。"
    "**posting_progress 是「记到哪一步了」的进度视图**（直接读它，不必再去 list_periods 逐期数）："
    "还欠多少张未记账凭证、还有多少期没结账、**连续未结账多少期**（unclosed_streak / unclosed_since）、"
    "以及账记到哪天了（last_posted_date 是最后一张**已记账**凭证的日期，last_voucher_date 是最后一张凭证"
    "（含未记账）的日期 —— 「今年每个月多少」答到哪个月，看它比看日历准）。"
    "templates 按「用户模板优先」排序：builtin=false 的是账套自定义模板，"
    "调用 render_report 时优先传它的 template_id，不要只凭内置 template_code 猜。**返回体形状（键名以这里为准）**：年度进度在 `years[]`、现金类科目在 `cash_subjects[]`、报表模板在 `templates[]`（每项主键 `id` 是模板 id）。"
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
    brief: Annotated[bool, Field(
        description="只给账套清单摘要（每项 id / name / company_name / role / archived / "
                    "latest_year / current_year / year_count / accounting_notes），"
                    "不带逐年进度与初始化明细；默认 false")] = False,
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
    # brief 模式不需要初始化明细 —— 不算它，白省一趟扫描。
    inits = ({} if brief else
             (init_states(db, books, years=active_year_of, include_write_checks=False)
              if books else {}))
    for state in inits.values():
        state.pop("step", None)

    items: list[dict[str, Any]] = []
    for book, role, is_arch in filtered_rows:
        years = years_by_book.get(book.id, [])
        # **brief 模式：把逐年进度与初始化明细收起来。** 25 本账的全量清单
        # 是 76 KB —— 会被截断，调用方只看到前半截，账套名都认不全。
        # 摘要模式给「有哪些账、在记哪一年」，明细再按需调 accounting_context。
        item = {
            "id": book.id,
            "name": book.name,
            "company_name": book.company_name,
            "aliases": getattr(book, "aliases", "") or "",
            "accounting_notes": (getattr(book, "accounting_notes", "") or "").strip(),
            "role": role,
            "archived": is_arch,
            "start_year": book.start_year,
            "latest_year": years[-1]["year"] if years else book.start_year,
            "current_year": active_year_of.get(book.id),
            "year_count": len(years),
            "years": [] if brief else years,
            # **brief 模式也带着当前年度的进度。** 摘要模式省掉的是「逐年
            # 明细」，不是「记到哪一步」这件事本身 —— 实测子代理查「两本账
            # 记到哪一步」时，brief 把 years[] 一抹掉，posted/unposted
            # 跟着一起没了，还得再调一次 list_periods 拼回来。
            "current_year_progress": next(
                (y for y in years if y["year"] == active_year_of.get(book.id)), None),
            "init": None if brief else _init_brief(inits.get(book.id)),
        }
        items.append(item)
    tc.count(len(items))
    notes: list[str] = []
    # **按账号类型说不同的话**：查询专用账号看到的本来就是全集，
    # 拿「撤授权后就看不见了」去解释它，是把一句不成立的话交给 agent ——
    # 它会拿这句话当结论报给用户。普通账号的授权口径写在工具说明里，
    # 不再每次回包复述。
    if is_readonly_all_books(db, tc.principal.user_id):
        notes.append("这个账号是「全局只读查询账号」：列出的是**全部**账套"
                     "（含以后新建的），它在每一本账上都只能读。")
    if skipped_archived:
        notes.append(f"已按 include_archived=false 隐藏 {skipped_archived} 本已归档账套。")
    if tokens and not items:
        # **keyword 只搜账套名，不搜科目表** —— 找铺位名（「云座2号」）时
        # 这里必然 0 条，指路到 find_subjects 才不会卡在「查不到账」上。
        notes.append(
            f"keyword「{keyword}」没有匹配到任何账套 —— keyword 只搜**账套名 / 公司名 / "
            "别名 / 口径备忘**，**不搜科目表**。你要找的若是科目名或铺位名"
            "（如「云座2号」「712」），请改用 find_subjects 跨账套搜科目，"
            "再从返回的 book_id 反查它在哪本账。")
    if not brief and len(items) >= 2:
        notes.append(
            f"本次是完整清单（每本账带逐年进度与初始化明细），共 {len(items)} 本账 —— "
            "账套一多返回体就会偏大甚至被截断；只想看「有哪些账、在记哪一年」"
            "传 brief=true（摘要模式，体积小一个量级）。")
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
    year: Annotated[Optional[int], Field(
        description="会计年度；**不传时返回全部年度的全部期间**（不是当前年度）。"
                    "只想看某一年时再传，如 2026")] = None,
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
    carry_counts = _carry_forward_voucher_counts(db, book_id, periods)
    pending_inv, unmatched_tx, statement_cover = _pending_counts(db, book.id, periods)
    items = []
    for period in periods:
        item = period_dict(period, vouchers=totals.get(period.id, 0),
                           posted=posted.get(period.id, 0))
        item["has_carry_forward"] = period.id in carry_periods
        item["carry_forward_vouchers"] = carry_counts.get(period.id, 0)
        key = (int(period.year), int(period.month))
        item["pending_invoices"] = pending_inv.get(key, 0)
        item["unmatched_transactions"] = unmatched_tx.get(key, 0)
        items.append(item)
    tc.count(len(items))
    notes: list[str] = []
    if statement_cover:
        notes.append(
            f"银行侧对账单覆盖到 {statement_cover}（**不保证中间连续**：某几个月"
            "可能根本没导入对账单）：更晚的月份**没有银行侧数据**，"
            "不代表那些月份没有收支。")
    return envelope(ListPeriodsResult, 
        caliber="period",
        # 字段含义是静态文档，写在工具说明里（每次会话只发一次）；
        # notes 只留「这次调用特有」的内容。
        notes=notes,
        book_id=book.id,
        items=items,
        total=len(items),
        statement_coverage=statement_cover,
    )


def _attach_subject_balances(
    db,
    items: list[dict[str, Any]],
    window: list[Subject],
    *,
    period_code: Optional[str],
    include_unposted: bool,
) -> None:
    """按 (book_id, year) 批量用 LedgerEngine 挂载最新期末余额（同一口径，不逐行重算）。

    **跨账套时每本账各自一个引擎实例**，但期间的取法与引擎构造是**同一套**
    —— 口径不会因为账套数变多而漂移。

    **这里刻意先批量把期间取全，再逐账套算。** 原实现对每本账各调一次
    ``all_periods``（逐本一条 SQL），N 本账就是 N 条形状完全相同的查询；
    现在改成一条 ``IN`` 取回全部账套的期间，按账套分好组再逐本用。
    余额口径一个字没变：仍然是「该年度内最近一期有凭证的期间，没凭证则取
    该年最后一期」。
    """
    if not items or not window:
        return
    from app.ledger.engine import LedgerEngine, display_side

    groups: dict[tuple[int, int], list[int]] = {}
    for idx, subj in enumerate(window):
        groups.setdefault((subj.book_id, subj.year), []).append(idx)

    # 一次取回本批涉及的**全部**账套的期间，按账套分好组。
    periods_by_book: dict[int, list[Any]] = {}
    # 「最近一期有凭证的期间」也一次批量取（同 current_period 的口径），
    # 不再每本账各查一次 —— 原来是 N 本账 N 条相同的查询。
    current_ord_by_book: dict[int, int] = {}
    if not period_code:
        for bid, _yr in groups:
            periods_by_book.setdefault(bid, [])
        if periods_by_book:
            for p in db.scalars(
                select(Period)
                .where(Period.book_id.in_(sorted(periods_by_book)))
                .order_by(Period.book_id, Period.ord)
            ).all():
                periods_by_book.setdefault(int(p.book_id), []).append(p)
            current_ord_by_book = {
                int(bid): int(ord_)
                for bid, ord_ in db.execute(
                    select(Period.book_id, func.max(Period.ord))
                    .join(Voucher, Period.id == Voucher.period_id)
                    .where(Period.book_id.in_(sorted(periods_by_book)))
                    .group_by(Period.book_id)
                ).all()
            }

    for (bid, yr), idxs in groups.items():
        if period_code:
            period = find_period_by_code(db, bid, period_code)
            if period.year != yr:
                raise McpBadRequest(
                    f"period_code（{period.code}，属 {period.year} 年度）与科目表年度 {yr} 不一致；"
                    "请保持二者同年度，或省略 year 自动按 period_code 所在年度查科目表。")
        else:
            # 取该年度内最近一期有凭证的期间；若该年无凭证则取该年最后一期
            year_periods = [p for p in periods_by_book.get(bid, []) if p.year == yr]
            if not year_periods:
                continue
            all_bid_periods = periods_by_book.get(bid) or []
            ord_ = current_ord_by_book.get(bid)
            if ord_ is not None:
                cur = next((p for p in all_bid_periods if p.ord == ord_), None)
            else:
                cur = all_bid_periods[-1] if all_bid_periods else None
            if cur is not None and cur.year == yr:
                period = cur
            else:
                period = year_periods[-1]
        eng = LedgerEngine.for_ledger(db, bid, include_unposted)
        figures = eng.compute([window[idx].id for idx in idxs], period.ord)
        for i in idxs:
            s = window[i]
            figure = figures.get(s.id)
            if figure is None:
                continue
            side, closing = display_side(None, figure.closing)
            items[i]["balance_period"] = period.code
            items[i]["closing"] = money_str(closing)
            items[i]["side"] = side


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
        description="按完整科目路径前缀或分支路径过滤（分隔符支持 › / > —，如 '应付账款押金 › 云座2号' 或 '云座2号/7层'；"
                    "**各段之间要用分隔符**，空格不是分隔符 —— 若按空格写却没命中，"
                    "工具会自动按空格分段再试一次并在 notes 里说明")] = None,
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
    period_code: Annotated[Optional[str], Field(
        description="会计期间，格式 YYYY-MM；**仅单账套模式（传了 book_id）可用**，"
                    "跨账套模式传它会直接报错")] = None,
    include_unposted: IncludeUnpostedNoCoverage = True,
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
    # 备用形态：用户用空格写路径各段时（「应付账款押金 云座2号」），
    # 主形态（按 › 等显式分隔符切）会一条都命中不了 —— 见 alt_path_prefix。
    alt_prefix = alt_path_prefix(path_prefix)
    alt_prefix_cf = alt_prefix.casefold() if alt_prefix else None
    if max_level is not None and int(max_level) < 1:
        raise McpBadRequest(f"max_level 必须是 ≥ 1 的整数，收到的是 {max_level!r}")
    kw_tokens, dropped_kw_tokens = split_keywords_with_overflow(keyword)
    kw_clauses, kw_decomposed = decompose_search_clauses(kw_tokens)
    kw_variants_cf = [tuple(v.casefold() for v in c.variants) for c in kw_clauses]
    clean_path_prefix_cf = clean_path_prefix.casefold() if clean_path_prefix else None
    max_lvl = int(max_level) if max_level is not None else None
    bfs_parent_first = bool(clean_prefix and not only_leaf and not clean_parent)

    def _filter_catalog(cat: SubjectCatalog,
                        prefix_cf: Optional[str] = None) -> list[SubjectCatalogEntry]:
        # ``prefix_cf`` 给的是**备用形态**（空格分段）：只在主形态一条都没
        # 命中时换它再试一遍（见 alt_path_prefix 的说明）。
        active_prefix_cf = (prefix_cf if prefix_cf is not None
                            else clean_path_prefix_cf)
        if not cat.entries:
            return []
        if clean_exact:
            sid = cat.id_by_code.get(clean_exact)
            candidates = (cat.by_id[sid],) if sid is not None else ()
        elif clean_parent:
            pid = cat.id_by_code.get(clean_parent)
            if pid is None:
                return []
            cids = cat.children_by_parent.get(pid, ())
            candidates = tuple(cat.by_id[cid] for cid in cids if cid in cat.by_id)
        else:
            candidates = cat.entries

        matched: list[SubjectCatalogEntry] = []
        for e in candidates:
            if clean_prefix and not e.code.startswith(clean_prefix):
                continue
            if clean_parent and e.parent_code != clean_parent:
                continue
            if max_lvl is not None and e.level > max_lvl:
                continue
            if want_category and e.category != want_category:
                continue
            if want_direction and e.direction != want_direction:
                continue
            if only_leaf and not e.is_leaf:
                continue
            if active_only and not e.active:
                continue
            if active_prefix_cf and not path_prefix_matches(e.path_cf, active_prefix_cf):
                continue
            if kw_variants_cf:
                ok = True
                for vs in kw_variants_cf:
                    if not any((v in e.code_cf or v in e.path_cf) for v in vs):
                        ok = False
                        break
                if not ok:
                    continue
            matched.append(e)
        return matched

    def _sql_other_year_filters(parent_scope_clause) -> list:
        """仅在单账套当年度 0 命中时用于探测历史年度（直查持久化列 Subject.full_path，无递归 CTE）。"""
        conds = []
        if clean_exact:
            conds.append(Subject.code == clean_exact)
        if clean_prefix:
            conds.append(Subject.code.startswith(clean_prefix))
        if clean_parent:
            parent_subq = select(Subject.id).where(parent_scope_clause, Subject.code == clean_parent)
            conds.append(Subject.parent_id.in_(parent_subq))
        if clean_path_prefix:
            conds.append(path_prefix_sql_clause(Subject.full_path, clean_path_prefix))
        for clause in kw_clauses:
            conds.append(or_(
                clause_ilike_expr(Subject.code, clause),
                clause_ilike_expr(Subject.full_path, clause),
            ))
        if max_lvl is not None:
            conds.append(Subject.level <= max_lvl)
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
            target_pairs = [(bid, int(year)) for bid in sorted(target_ids)]
        else:
            # 每本账按其「当前在记年度」查，通过 data_version 科目目录缓存零 CTE 完成筛选
            yprog = _year_progress(db, target_ids)
            target_pairs = []
            for b in sorted(target_books, key=lambda x: x.id):
                y_list = yprog.get(b.id, [])
                with_v = [y["year"] for y in y_list if (y.get("vouchers") or 0) > 0]
                cur_y = max(with_v) if with_v else int(b.start_year)
                target_pairs.append((b.id, cur_y))

        catalogs = get_subject_catalogs(db, target_pairs)
        all_matched: list[SubjectCatalogEntry] = []
        for pair in target_pairs:
            all_matched.extend(_filter_catalog(catalogs.get(pair, SubjectCatalog((), {}, {}, {}))))
        alt_used = False
        if not all_matched and alt_prefix_cf:
            all_matched = []
            for pair in target_pairs:
                all_matched.extend(_filter_catalog(
                    catalogs.get(pair, SubjectCatalog((), {}, {}, {})),
                    prefix_cf=alt_prefix_cf))
            alt_used = bool(all_matched)
        if bfs_parent_first:
            all_matched.sort(key=lambda e: (e.book_id, e.level, e.code))
        else:
            all_matched.sort(key=lambda e: (e.book_id, e.code))

        total = len(all_matched)
        window = all_matched[start:start + size]

        items = []
        for row in window:
            d = subject_dict(row, parent_code=row.parent_code, path=row.path)
            d["book_id"] = row.book_id
            d["book_name"] = book_map[row.book_id].name if row.book_id in book_map else ""
            items.append(d)

        if include_balance and items:
            _attach_subject_balances(
                db, items, window, period_code=None, include_unposted=include_unposted)

        # **命中科目的账套分布** —— 跨账套查科目时，命中动辄几百上千条
        # （实测「云座2号」641 条），只看总数不知道该去哪本账；
        # 而同名科目在不同账套可能是**不同性质**的科目（同名同码不同义）。
        by_book_counts: dict[int, int] = {}
        for entry in all_matched:
            bid = int(entry.book_id)
            by_book_counts[bid] = by_book_counts.get(bid, 0) + 1
        by_book = [{
            "book_id": bid,
            "book_name": book_map[bid].name if bid in book_map else "",
            "count": cnt,
        } for bid, cnt in sorted(by_book_counts.items(),
                                  key=lambda kv: (-kv[1], kv[0]))]

        tc.count(total)
        notes = [
            f"本次跨 {len(target_ids)} 本有权限的"
            + ("账套" if include_archived else "活跃账套")
            + ("查各自当前在记年度的科目表。" if year is None else f"查 {int(year)} 年度科目表。"),
            f"共命中 {total} 个科目，本次返回第 {current_page} 页（每页最多 {size} 个）。",
        ]
        if by_book:
            top = "、".join(
                f"{item['book_name'] or item['book_id']} {item['count']} 个"
                for item in by_book[:5])
            notes.append(
                f"命中分布（by_book）：{top}"
                + (" 等" if len(by_book) > 5 else "")
                + " —— 同名科目在不同账套可能是**不同性质**的科目（同名同码不同义），"
                "先看分布再挑账套，别只看总数。")
        if alt_used:
            notes.append(
                f"path_prefix 已按**空格分段**理解：{alt_prefix}（按 › 分隔没命中）。")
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
            by_book=by_book,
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
    single_cat = get_subject_catalogs(db, [(book_id, resolved_year)]).get(
        (book_id, resolved_year), SubjectCatalog((), {}, {}, {})
    )
    matched = _filter_catalog(single_cat)
    alt_used = False
    if not matched and alt_prefix_cf:
        # **按 › 分隔没命中，按空格分段再试一次**（用户口语常常这么写路径）。
        matched = _filter_catalog(single_cat, prefix_cf=alt_prefix_cf)
        alt_used = bool(matched)
    if bfs_parent_first:
        matched.sort(key=lambda e: (e.level, e.code))
    else:
        matched.sort(key=lambda e: e.code)

    total = len(matched)
    window = matched[start:start + size]
    items = [
        subject_dict(row, parent_code=row.parent_code, path=row.path)
        for row in window
    ]
    if include_balance and items:
        _attach_subject_balances(
            db, items, window, period_code=period_code, include_unposted=include_unposted)
    tc.count(total)

    # 年度（``year`` 字段）、命中总数与分页（``paging`` 块）、父级优先排序
    # （说明里写死的那条规则）都是**静态或已有字段**，不再逐次复述。
    notes: list[str] = []
    if alt_used:
        notes.append(
            f"path_prefix 已按**空格分段**理解：{alt_prefix}（按 › 分隔没命中）。")
    if kw_decomposed:
        notes.append("关键词含混合标识，已自动拆分并在完整科目路径上联合匹配："
                     + " + ".join(c.label for c in kw_clauses) + "。")
    if dropped_kw_tokens:
        notes.append(
            f"keyword 超过单次上限 8 个词元，以下 {len(dropped_kw_tokens)} 个词未参与筛选："
            f"{'、'.join(dropped_kw_tokens)}。")
    if include_balance:
        notes.append("附带余额" + ("含未记账凭证。" if include_unposted
                                  else "仅含已记账凭证。"))
    # **同一关键词在各年度的命中分布。** 科目表每个会计年度各有一份，同一个科目
    # **可能已经改名**（旧的「应付账款装修押金」在新年份叫「应付账款押金」）。
    # 当年度命中很少、别的年度命中很多时，只回当年度的结果会让调用方以为
    # 「这个业务根本没有科目」。这里把分布直接说出来，调用方一眼能看出
    # 「换个说法再查」。
    if (kw_clauses and not (clean_exact or clean_prefix or clean_parent)
            and total <= 20):
        # 年度清单走 book_year（**不是 subject**）：热缓存下这次探测不能扫
        # 科目表（见 tests/test_mcp_search_perf.py 的零 SQL 断言）。
        other_years = sorted(
            int(y) for y in db.scalars(
                select(BookYear.year).where(BookYear.book_id == book_id)
            ).all()
            if int(y) != resolved_year)
        if other_years:
            # 别的年度的科目树走**同一个目录缓存**（按 book.data_version 强一致），
            # 所以热缓存下这里不发 SQL。
            cats = get_subject_catalogs(db, [(book_id, y) for y in other_years])
            others = []
            for y in other_years:
                cat = cats.get((book_id, y))
                n = len(_filter_catalog(cat)) if cat is not None else 0
                if n:
                    others.append((y, n))
            if others:
                notes.append(
                    "同一关键词在其它会计年度的命中数："
                    + "、".join(f"{y} 年 {c} 个" for y, c in others)
                    + f"（本次 {resolved_year} 年命中 {total} 个）。"
                    + "科目表每个年度各有一份，**同一科目可能已改名**"
                    + "（例如旧的「应付账款装修押金」在新年份叫「应付账款押金」）—— "
                    + "命中数差很多时，换个说法再查一次。")

    hint = None
    if total == 0:
        if not single_cat.entries:
            notes.append(
                f"该账套 {resolved_year} 年还没有科目表；"
                f"现有科目表的年度是 {known_years(db, book_id) or '（无）'}。")
        # 单条 DISTINCT year SQL 直查持久化列 Subject.full_path（走 pg_trgm 索引，无递归 CTE）。
        other_scope = and_(Subject.book_id == book_id, Subject.year != resolved_year)
        other_conds = _sql_other_year_filters(other_scope)
        other_stmt = select(Subject.year).where(other_scope, *other_conds).distinct()
        other = sorted(int(y) for y in db.scalars(other_stmt).all())
        if other:
            what = "编码" if (clean_exact or clean_prefix or clean_parent) else "关键字"
            hint = (f"本次查的是 {resolved_year} 年度科目表，没有命中；"
                    f"但同样的{what}在 {'、'.join(str(y) for y in other)} 年的"
                    f"科目表里存在 —— 科目表每个会计年度各有一份，请显式指定 year。")
        elif clean_path_prefix:
            # **没命中时要说清是「写法」还是「真没有」**：path_prefix 的各段
            # 要用 › 分隔（空格不是分隔符；段名本身带空格时要原样写）。
            hint = ("path_prefix 没有命中。各段之间要用 › 分隔（如 "
                    "'应付账款押金 › 云座2号'），空格不是分隔符；"
                    "段名本身带空格时原样写即可。也可以改用 keyword="
                    "'押金 云座2号 712'（空格多词 AND）或 code_prefix 下钻。")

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
    # 账套与角色出自同一条 JOIN —— 下面的 ``role`` / ``archived`` 直接用它，
    # 不再单独查一次 ``sys_user_book``。
    book, link = require_book_with_link(tc, book_id)
    # 「有科目表」的年度 —— 期间是账套启用后自动铺的，科目表可能还没有。
    years = known_years(db, book_id)
    # 年度进度**用本文件的 ``_year_progress``**（与 list_books 同一份实现）。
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

    # **记账进度视图** —— 「记到哪一步了」这个问题横跨三个工具，原来只能
    # 三处拼（list_books 有张数没结账水位、accounting_context 有水位没张数、
    # list_periods 有逐期明细没汇总）。实测「优雅」连续 18 期没结账，
    # 这个事实从任何一个字段都读不出来。
    all_periods_list = all_periods(db, book_id)
    posting_out = _posting_progress(
        db, book_id,
        periods=all_periods_list,
        year_progress={y: row for y, row in progress.items()},
        subject_counts=counts,
    )

    # 字段含义写在工具说明里；notes 只放这次拿到的**账套口径备忘**（那是数据，
    # 每次不同，且 agent 必须照着它理解口语科目）。
    ctx_notes: list[str] = []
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
        posting_progress=posting_out,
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

    # 紧急停写总开关：与 modify_report / sharedcard / 提案共用同一道总闸。
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError("MCP 写入已被紧急关闭（总开关已打开），现在不能维护账套口径备忘")

    target_book_id = int(book_id)
    target_user_id = tc.principal.user_id
    # 先归还只读会话，再在独立写事务内完成权限锁定（sys_user_book FOR SHARE）与
    # book 行锁（FOR UPDATE），锁序固定为 sys_user_book → book。
    tc.release_db()

    write_db = SessionLocal()
    try:
        _apply_statement_timeout(write_db)
        require_write_capability(write_db, tc.principal, subject="维护账套口径备忘")
        link = require_book_access(write_db, tc.principal, target_book_id)
        if getattr(link, "id", None) is not None:
            # 锁住授权行（FOR SHARE）直至提交，防止提交窗口内并发降权/撤权/归档穿透。
            locked_link = write_db.scalar(
                select(UserBook)
                .where(
                    UserBook.user_id == target_user_id,
                    UserBook.book_id == target_book_id,
                )
                .with_for_update(read=True)
            )
            if locked_link is None:
                raise McpForbiddenError("没有该账套的访问权限")
            link = locked_link
        if getattr(link, "archived", False):
            raise McpForbiddenError("该账套已收起归档，不能修改口径备忘")
        role_norm = normalize_role(link.role if link is not None else None)
        # 与 HTTP 侧 core/deps.py::require_write 保持同一口径：按账套角色白名单判定，
        # 不给 is_admin 绕过 VIEWER 的例外。
        if is_read_only(role_norm):
            if role_norm == "VIEWER":
                raise McpForbiddenError("只读成员（VIEWER）不能修改账套口径备忘")
            raise McpForbiddenError(
                f"当前账套角色「{role_norm or '空'}」不具备写权限，不能修改账套口径备忘")

        cleaned = (accounting_notes or "").strip()
        if len(cleaned) > _MAX_BOOK_NOTES_LEN:
            raise McpBadRequest(
                f"accounting_notes 最多 {_MAX_BOOK_NOTES_LEN} 字，当前收到 {len(cleaned)} 字；请精简为长期口径要点。")
        want_prev = expected_previous.strip() if expected_previous is not None else None

        user_row = write_db.get(SysUser, target_user_id)
        book_row = write_db.scalar(
            select(Book).where(Book.id == target_book_id).with_for_update()
        )
        if book_row is None:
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
        else:
            write_db.rollback()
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
