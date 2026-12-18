"""MCP v2 账套与总览工具：list_books、get_book_overview、update_book_notes。

``get_book_overview`` 将原先分散的 ``accounting_context`` + ``list_periods`` +
``list_fund_sources`` 合并为一次一站式调用（按 ``include`` 按需裁剪），同时提供
可复用的内部构造器给 MCP Resources（``cwq://books/{book_id}/*``）。
"""
from datetime import date as _date
from typing import Annotated, Any, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import and_, func, or_, select

from app.accounting.initialization import init_states
from app.bankstatement.caliber import BANK_ACCOUNT_PREFIXES
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import is_read_only, normalize_role
from app.mcp.auth import (
    accessible_books,
    is_readonly_all_books,
    require_book_access,
    require_write_capability,
)
from app.mcp.caliber import (
    CASH_SUBJECT_PREFIXES,
    all_periods,
    get_subject_catalogs,
    iso,
    period_dict,
    split_keywords_with_overflow,
    subject_counts_by_year,
)
from app.mcp.memo import session_memo
from app.mcp.errors import (
    McpBadRequest,
    McpForbiddenError,
    McpInternalError,
    McpNotFoundError,
    McpNotSupportedError,
)
from app.mcp.schemas import (
    BookOverviewResult,
    ListBooksResult,
    UpdateBookNotesResult,
)
from app.mcp.tools.base import (
    BookRef,
    LooseText,
    Year,
    _apply_statement_timeout,
    add_readonly_tool,
    add_write_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    require_book_with_link,
    resolve_book,
    resolve_book_with_link,
)
from app.mcp.years import checked_year
from app.models import (
    BankStatement,
    BankStatementRow,
    Book,
    InvoiceRecord,
    Period,
    ReportTemplate,
    Subject,
    SysUser,
    UserBook,
    Voucher,
)

_MAX_BOOK_NOTES_LEN = 1000
_AUTO_BRIEF_THRESHOLD = 10
_VALID_OVERVIEW_SECTIONS = ("context", "periods", "fund_sources")


# --------------------------------------------------------------------- 公共聚合助手

def _book_voucher_counts(db, book_id: int) -> dict[int, int]:
    """这本账**每一期**的凭证张数（``{period_id: n}``，没凭证的期不出现）。

    **同一次请求内只查一次。** 账套总览要的「各期凭证数」「各年凭证数」「当前在记
    期间」都是这一张表的不同汇总 —— 从前是三条查询。
    """
    rows = session_memo(db, ("book_voucher_counts", int(book_id)), lambda: db.execute(
        select(Voucher.period_id, func.count(Voucher.id))
        .where(Voucher.book_id == book_id)
        .group_by(Voucher.period_id)
    ).all())
    return {int(pid): int(n) for pid, n in rows}


def _voucher_counts(db, book_id: int, periods: list) -> dict[int, int]:
    if not periods:
        return {}
    counts = _book_voucher_counts(db, book_id)
    return {p.id: counts[p.id] for p in periods if p.id in counts}


def _carry_forward_voucher_counts(db, book_id: int, periods: list) -> dict[int, int]:
    from app.accounting.organize import carry_forward_clause

    if not periods:
        return {}
    from_ord = periods[0].ord
    to_ord = periods[-1].ord
    stmt = (
        select(Voucher.period_id, func.count(Voucher.id))
        .join(Period, Period.id == Voucher.period_id)
        .where(
            Voucher.book_id == book_id,
            carry_forward_clause(book_id, from_ord=from_ord, to_ord=to_ord),
            Period.ord >= from_ord,
            Period.ord <= to_ord,
        )
        .group_by(Voucher.period_id)
    )
    return {int(pid): int(n) for pid, n in db.execute(stmt).all()}


def _posting_progress(db, book_id: int, *, periods: list) -> dict[str, Any]:
    ordered = sorted(periods, key=lambda p: p.ord)
    closed_count = sum(1 for p in ordered if p.locked)
    streak = 0
    since = None
    for p in reversed(ordered):
        if p.locked:
            break
        streak += 1
        since = p
    code_of = {p.id: p.code for p in ordered}

    row = db.execute(
        select(Voucher.voucher_date, Voucher.period_id)
        .where(Voucher.book_id == book_id)
        .order_by(Voucher.voucher_date.desc(), Voucher.id.desc())
        .limit(1)
    ).first()
    any_date = row[0] if row is not None else None
    any_period = code_of.get(row[1]) if row is not None else None

    return {
        "periods_total": len(ordered),
        "periods_closed": closed_count,
        "periods_open": len(ordered) - closed_count,
        "unclosed_streak": streak,
        "unclosed_since": since.code if since is not None else None,
        "last_voucher_date": any_date.isoformat() if any_date else None,
        "last_voucher_period": any_period,
    }


def _available_templates(db, book_id: int) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(ReportTemplate)
        .where(or_(ReportTemplate.book_id.is_(None), ReportTemplate.book_id == book_id))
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
        for row in sorted(effective.values(), key=lambda item: (item.book_id is None, item.code))
    ]


def _year_progress_rows(year: int, total: int, closed: int, vouchers: int) -> dict:
    fully_closed = closed >= total
    return {
        "year": year,
        "total": total,
        "closed": closed,
        "vouchers": vouchers,
        "carried": fully_closed,
        "year_fully_closed": fully_closed,
    }


def _year_progress_of(periods: list, voucher_counts: dict[int, int]) -> list[dict]:
    """单本账的逐年进度，**从已经取到的期间表与各期凭证数现算**（零查询）。

    与 :func:`_year_progress`（多本账一次查，``list_books`` 用）同一形状、同一口径。
    """
    by_year: dict[int, list[int]] = {}
    for p in periods:
        acc = by_year.setdefault(int(p.year), [0, 0, 0])
        acc[0] += 1
        acc[1] += 1 if p.locked else 0
        acc[2] += voucher_counts.get(p.id, 0)
    return [_year_progress_rows(y, *acc) for y, acc in sorted(by_year.items())]


def _year_progress(db, book_ids: list[int]) -> dict[int, list[dict]]:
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
        (book_id, year): int(total or 0)
        for book_id, year, total in db.execute(
            select(Voucher.book_id, Period.year, func.count(Voucher.id))
            .join(Period, Period.id == Voucher.period_id)
            .where(Voucher.book_id.in_(book_ids))
            .group_by(Voucher.book_id, Period.year)
        ).all()
    }
    progress: dict[int, list[dict]] = {}
    for book_id, year, total_p, closed_p in period_rows:
        progress.setdefault(book_id, []).append(_year_progress_rows(
            year, int(total_p or 0), int(closed_p or 0), counts.get((book_id, year), 0)))
    return progress


def _pending_counts(db, book_id: int, periods: list) -> tuple[dict, dict, Optional[str]]:
    months = {(int(p.year), int(p.month)) for p in periods}
    if not months:
        return {}, {}, None
    lo = _date(min(y for y, _m in months), 1, 1)
    hi = _date(max(y for y, _m in months), 12, 31)

    pending_inv: dict[tuple[int, int], int] = {}
    for issue_date, count in db.execute(
        select(InvoiceRecord.issue_date, func.count(InvoiceRecord.id))
        .where(
            InvoiceRecord.book_id == book_id,
            InvoiceRecord.status == "READY",
            InvoiceRecord.issue_date.isnot(None),
            InvoiceRecord.issue_date >= lo,
            InvoiceRecord.issue_date <= hi,
        )
        .group_by(InvoiceRecord.issue_date)
    ).all():
        key = (int(issue_date.year), int(issue_date.month))
        if key in months:
            pending_inv[key] = pending_inv.get(key, 0) + int(count)

    unmatched_tx: dict[tuple[int, int], int] = {}
    for tx_date, count in db.execute(
        select(BankStatementRow.tx_date, func.count(BankStatementRow.id))
        .where(
            BankStatementRow.book_id == book_id,
            BankStatementRow.matched_voucher_id.is_(None),
            BankStatementRow.status != "IGNORED",
            BankStatementRow.tx_date.isnot(None),
            BankStatementRow.tx_date >= lo,
            BankStatementRow.tx_date <= hi,
        )
        .group_by(BankStatementRow.tx_date)
    ).all():
        key = (int(tx_date.year), int(tx_date.month))
        if key in months:
            unmatched_tx[key] = unmatched_tx.get(key, 0) + int(count)

    latest = db.scalar(
        select(func.max(BankStatement.period_end)).where(BankStatement.book_id == book_id)
    )
    return pending_inv, unmatched_tx, (latest.isoformat() if latest else None)


def _init_brief(state: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    if not state:
        return None
    return {
        "year": state.get("year"),
        "subjects_ready": bool(state.get("subjects_ready")),
        "openings_ready": bool(state.get("openings_ready")),
        "opening_count": state.get("opening_count") or 0,
        "subject_count": state.get("subject_count") or 0,
    }


def build_books_list_payload(
    db,
    principal,
    *,
    keyword: Optional[str] = None,
    brief: Optional[bool] = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """供 ``list_books`` 与 MCP Resource ``cwq://books`` 共用的账套清单构造器。

    **归档不做区分**（领导明确要求）：归档账套与普通账套**一模一样**地
    出现在这里，一本都不少、也不排在后面。
    """
    rows = accessible_books(db, principal)

    tokens, dropped_tokens = split_keywords_with_overflow(keyword)
    filtered_rows = []
    for book, role in rows:
        if tokens:
            hay = " ".join([
                book.name or "",
                book.company_name or "",
                getattr(book, "aliases", "") or "",
                getattr(book, "accounting_notes", "") or "",
            ]).casefold()
            if not all(t.casefold() in hay for t in tokens):
                continue
        filtered_rows.append((book, role))
    # 默认即最优解：<= 10 本账返回完整年度进度与初始化状态；超过阈值自动折叠历史年度避免撑爆上下文
    effective_brief = (len(filtered_rows) > _AUTO_BRIEF_THRESHOLD) if brief is None else bool(brief)
    books = [book for book, _role in filtered_rows]
    book_ids = [book.id for book in books]
    years_by_book = _year_progress(db, book_ids)
    active_year_of: dict[int, int] = {}
    for b in books:
        y_list = years_by_book.get(b.id, [])
        with_v = [y["year"] for y in y_list if (y.get("vouchers") or 0) > 0]
        active_year_of[b.id] = max(with_v) if with_v else int(b.start_year)

    inits = (
        {}
        if effective_brief
        else (init_states(db, books, years=active_year_of, include_write_checks=False) if books else {})
    )
    for state in inits.values():
        state.pop("step", None)

    items: list[dict[str, Any]] = []
    for book, role in filtered_rows:
        years = years_by_book.get(book.id, [])
        items.append({
            "id": book.id,
            "name": book.name,
            "company_name": book.company_name,
            "aliases": getattr(book, "aliases", "") or "",
            "accounting_notes": (getattr(book, "accounting_notes", "") or "").strip(),
            "role": role,
            "start_year": book.start_year,
            "latest_year": years[-1]["year"] if years else book.start_year,
            "current_year": active_year_of.get(book.id),
            "year_count": len(years),
            "years": [] if effective_brief else years,
            "current_year_progress": next(
                (y for y in years if y["year"] == active_year_of.get(book.id)), None
            ),
            "init": None if effective_brief else _init_brief(inits.get(book.id)),
        })

    notes: list[str] = []
    readonly_all = principal.is_readonly_all_books
    if readonly_all is None:
        readonly_all = is_readonly_all_books(db, principal.user_id)
    if readonly_all:
        notes.append("当前为全局只读查询账号：可见全部账套且均只读。")
    if tokens and not items:
        notes.append(
            f"keyword「{keyword}」未命中账套名/公司名/别名/备忘（不搜科目表）；"
            "若要按科目或铺位定位账套，请改调 find_subjects 或 global_search。"
        )
    if effective_brief and brief is None:
        notes.append(
            f"共 {len(items)} 本账（超过 {_AUTO_BRIEF_THRESHOLD} 本），已自动折叠历史逐年明细仅保留 current_year_progress；"
            "看单本账完整年度与期间请调 get_book_overview。"
        )
    if dropped_tokens:
        notes.append(f"keyword 超过 8 词上限，忽略：{'、'.join(dropped_tokens)}。")
    return items, notes


def build_fund_sources_section(tc, book) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """供 ``get_book_overview`` 与 MCP Resource 共用的资金源列表构造器。"""
    book_id = book.id
    code_ranges = [
        and_(
            Subject.code >= prefix,
            Subject.code < prefix[:-1] + chr(ord(prefix[-1]) + 1),
        )
        for prefix in BANK_ACCOUNT_PREFIXES
    ]
    subjects = list(tc.db.scalars(
        select(Subject)
        .where(Subject.book_id == book_id, or_(*code_ranges))
        .order_by(Subject.code, Subject.year.desc(), Subject.id.desc())
    ).all())
    stmt_rows = tc.db.execute(
        select(
            BankStatement.account_subject_id,
            BankStatement.account_subject_code,
            BankStatement.bank_name,
            BankStatement.account_no,
        ).where(BankStatement.book_id == book_id)
    ).all()
    stmts_by_subject: dict[int, list[tuple[int, Any]]] = {}
    stmts_by_code: dict[str, list[tuple[int, Any]]] = {}
    for index, row in enumerate(stmt_rows):
        if row[0] is not None:
            stmts_by_subject.setdefault(int(row[0]), []).append((index, row))
        if row[1]:
            stmts_by_code.setdefault(str(row[1]), []).append((index, row))

    by_id = {s.id: s for s in subjects}
    by_code: dict[str, list[Subject]] = {}
    by_parent_code_name: dict[tuple[str, str], list[Subject]] = {}
    for s in subjects:
        by_code.setdefault(s.code, []).append(s)
        parent = by_id.get(s.parent_id) if s.parent_id else None
        p_code = parent.code if parent is not None else ""
        if s.name:
            by_parent_code_name.setdefault((p_code, s.name), []).append(s)

    latest: dict[str, Subject] = {}
    for subject in subjects:
        latest.setdefault(subject.code, subject)

    sources: list[dict[str, Any]] = []
    handled: set[int] = set()
    cards = []
    cards_unavailable = False
    try:
        from app.mcp.tools.sharedcard import cards_for_book_mcp

        cards = cards_for_book_mcp(tc, book_id)
    except (McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError):
        cards_unavailable = True

    def enabled_members(card: dict) -> list[dict]:
        return [m for m in card.get("members") or [] if m.get("enabled", True)]

    hit_cards = [
        card for card in cards
        if any(int(m.get("book_id") or 0) == book_id for m in enabled_members(card))
    ]
    member_of: dict[str, dict] = {}
    for card in hit_cards:
        for member in enabled_members(card):
            if int(member.get("book_id") or 0) != book_id:
                continue
            code = (member.get("subject_code") or "").strip()
            if code:
                member_of.setdefault(code, card)

    for subject in sorted(latest.values(), key=lambda row: (-row.year, row.code)):
        if not subject.is_leaf:
            continue
        alias_objs = list(by_code.get(subject.code, []))
        parent = by_id.get(subject.parent_id) if subject.parent_id else None
        if parent is not None and subject.name:
            alias_objs.extend(by_parent_code_name.get((parent.code, subject.name), []))
        aliases = {row.id for row in alias_objs} or {subject.id}
        alias_codes = {row.code for row in alias_objs if row.code} | {subject.code}
        if aliases & handled:
            continue
        handled.update(aliases)
        if not subject.active or (subject.code or "").strip() in member_of:
            continue
        matched: dict[int, Any] = {}
        for subject_id in aliases:
            for index, row in stmts_by_subject.get(int(subject_id), ()):
                matched[index] = row
        for code in alias_codes:
            for index, row in stmts_by_code.get(str(code), ()):
                matched[index] = row
        account_statements = [matched[index] for index in sorted(matched)]
        bank_names = sorted({(row[2] or "").strip() for row in account_statements if (row[2] or "").strip()})
        account_nos = sorted({(row[3] or "").strip() for row in account_statements if (row[3] or "").strip()})
        sources.append({
            "id": f"account:{book_id}:{subject.id}",
            "kind": "ACCOUNT",
            "name": subject.name,
            "bank_name": "、".join(bank_names),
            "account_no": "、".join(account_nos),
            "book_id": book_id,
            "book_name": book.name,
            "subject_id": subject.id,
            "subject_code": subject.code,
            "subject_name": subject.name,
            "subject_year": subject.year,
            "member_book_count": 1,
            "has_statement": bool(account_statements),
            "statement_count": len(account_statements),
            "statement_note": "已导入对账单" if account_statements else "未导入对账单",
        })

    notes: list[str] = []
    for card in hit_cards:
        members = enabled_members(card)
        summary = card.get("summary") or {}
        has_statement = bool(summary.get("statement_id"))
        sources.append({
            "id": f"shared_card:{card.get('id')}",
            "kind": "SHARED_CARD",
            "name": card.get("name") or "",
            "bank_name": card.get("bank_name") or "",
            "account_no": card.get("account_no") or "",
            "member_book_count": len({m.get("book_id") for m in members if m.get("book_id") is not None}),
            "has_statement": has_statement,
            "statement_note": "已导入对账单" if has_statement else "未导入对账单",
            "members": members,
        })
    if cards_unavailable:
        notes.append("共享卡功能未启用或当前账号不可用，本次仅列出普通银行账户。")

    sources.sort(key=lambda item: (item["kind"], item["name"], item["id"]))
    ordinary_count = sum(1 for item in sources if item.get("kind") == "ACCOUNT")
    shared_count = sum(1 for item in sources if item.get("kind") == "SHARED_CARD")
    with_statement = sum(1 for item in sources if item.get("has_statement"))
    coverage = {
        "total": len(sources),
        "ordinary_accounts": ordinary_count,
        "shared_cards": shared_count,
        "with_statement": with_statement,
        "without_statement": len(sources) - with_statement,
    }
    return sources, coverage, notes


def build_book_overview_payload(
    tc,
    book,
    *,
    link=None,
    year: Optional[int] = None,
    include: Optional[list[str]] = None,
) -> dict[str, Any]:
    """构造一站式账套总览载荷（供 ``get_book_overview`` 与 MCP Resources 共用）。"""
    db = tc.db
    year = checked_year(year) if year is not None else None
    book_id = book.id
    if include is None:
        sections = list(_VALID_OVERVIEW_SECTIONS)
    else:
        sections = []
        for s in include:
            norm = str(s or "").strip().lower()
            if norm not in _VALID_OVERVIEW_SECTIONS:
                raise McpBadRequest(
                    f"include 只支持 {', '.join(_VALID_OVERVIEW_SECTIONS)}，收到 {s!r}"
                )
            if norm not in sections:
                sections.append(norm)
        if not sections:
            sections = list(_VALID_OVERVIEW_SECTIONS)

    book_notes = (getattr(book, "accounting_notes", "") or "").strip()
    book_brief = {
        "id": book.id,
        "name": book.name,
        "company_name": book.company_name,
        "aliases": getattr(book, "aliases", "") or "",
        "accounting_notes": book_notes,
        "role": link.role if link is not None else "",
        "start_year": book.start_year,
        "start_month": book.start_month,
        "subject_code_rule": book.subject_code_rule,
    }

    notes: list[str] = []
    if book_notes:
        notes.append(f"账套口径备忘：{book_notes}")

    all_periods_list = all_periods(db, book_id) if ("context" in sections or "periods" in sections) else []

    out: dict[str, Any] = {
        "book": book_brief,
        "included": sections,
        "years": [],
        "current_year": None,
        "current_period": None,
        "latest_closed_period": None,
        "posting_progress": None,
        "cash_subjects": [],
        "templates": [],
        "period_year_filter": int(year) if year is not None else None,
        "periods": [],
        "statement_coverage": None,
        "fund_sources": [],
        "fund_coverage": None,
    }

    if "context" in sections:
        subj_counts = subject_counts_by_year(db, book_id)
        years = sorted(subj_counts, reverse=True)
        book_counts = _book_voucher_counts(db, book_id)
        progress = {row["year"]: row for row in _year_progress_of(all_periods_list, book_counts)}
        year_rows: list[dict[str, Any]] = []
        for y in sorted(years):
            row = dict(progress.get(y) or {
                "year": y, "total": 0, "closed": 0, "vouchers": 0,
                "carried": False, "year_fully_closed": False,
            })
            row["subject_count"] = subj_counts.get(y, 0)
            year_rows.append(row)

        with_v_years = [y for y, info in progress.items() if (info.get("vouchers") or 0) > 0]
        cur_year = max(with_v_years) if with_v_years else int(book.start_year)
        # 「当前在记期间」= 最近一期有凭证的期间（与 ``caliber.current_period`` 同一
        # 口径）；各期凭证数已在手，不必再发一条 JOIN。
        with_v_periods = [p for p in all_periods_list if book_counts.get(p.id)]
        now = (with_v_periods[-1] if with_v_periods
               else (all_periods_list[-1] if all_periods_list else None))
        locked_periods = [p for p in all_periods_list if p.locked]
        closed = locked_periods[-1] if locked_periods else None

        cur_cat = get_subject_catalogs(db, [(book_id, cur_year)])[(book_id, cur_year)]
        cash_subjects = [
            {"id": s.id, "code": s.code, "name": s.name, "year": s.year,
             "is_leaf": bool(s.is_leaf), "active": bool(s.active)}
            for s in cur_cat.entries
            if s.code.startswith(CASH_SUBJECT_PREFIXES)
        ]

        out["years"] = year_rows
        out["current_year"] = cur_year
        out["current_period"] = (
            {"code": now.code, "id": now.id, "year": now.year,
             "month": now.month, "locked": bool(now.locked)}
            if now is not None else None
        )
        out["latest_closed_period"] = (
            {"code": closed.code, "id": closed.id,
             "locked": bool(closed.locked), "closed_at": iso(closed.closed_at)}
            if closed is not None else None
        )
        out["posting_progress"] = _posting_progress(db, book_id, periods=all_periods_list)
        out["cash_subjects"] = cash_subjects
        out["templates"] = _available_templates(db, book_id)

    if "periods" in sections:
        target_periods = (
            [p for p in all_periods_list if p.year == int(year)]
            if year is not None
            else list(all_periods_list)
        )
        totals = _voucher_counts(db, book_id, target_periods)
        carry_counts = _carry_forward_voucher_counts(db, book_id, target_periods)
        pending_inv, unmatched_tx, stmt_cover = _pending_counts(db, book_id, target_periods)
        period_items = []
        for p in target_periods:
            item = period_dict(p, vouchers=totals.get(p.id, 0))
            cf_count = carry_counts.get(p.id, 0)
            item["has_carry_forward"] = cf_count > 0
            item["carry_forward_vouchers"] = cf_count
            key = (int(p.year), int(p.month))
            item["pending_invoices"] = pending_inv.get(key, 0)
            item["unmatched_transactions"] = unmatched_tx.get(key, 0)
            period_items.append(item)
        out["periods"] = period_items
        out["statement_coverage"] = stmt_cover
        if stmt_cover:
            notes.append(f"银行对账单覆盖至 {stmt_cover}（不保证中间各月连续）。")

    if "fund_sources" in sections:
        sources, fund_cov, f_notes = build_fund_sources_section(tc, book)
        out["fund_sources"] = sources
        out["fund_coverage"] = fund_cov
        notes.extend(f_notes)

    out["notes"] = notes
    return out


# --------------------------------------------------------------------- MCP 工具

_DESC_LIST_BOOKS = (
    "items[] 列出当前账号已授权的账套清单（含进度与口径备忘 accounting_notes；账套较多时自动折叠历史逐年明细仅留当前年度进度）。"
    "多本账套共用同一段备忘时，原文只在顶层 shared_accounting_notes 给一次，行内以 accounting_notes_ref 引用。"
    "keyword 按账套名/公司名/别名/备忘模糊筛选（不搜科目表；按铺位或科目反查账套用 find_subjects/global_search）。"
    "year_fully_closed = 该年全部期间均已结账，与期间级 has_carry_forward（有无结转凭证）含义不同。"
    "账套名可能带序号前缀，干净公司名在 company_name；其他工具均支持直接传 book=id 或账套名。"
)

_DESC_BOOK_OVERVIEW = (
    "一站式查看指定账套的现状总览："
    "context 板块含 years[]、当前年度/期间、最近结账期、跨年结账进度 posting_progress、现金类科目、报表模板（优先 builtin=false 自定义模板）与口径备忘；"
    "periods[] 板块含会计期间、凭证数、损益结转张数、待转发票 pending_invoices、未关联流水 unmatched_transactions 与对账单覆盖截止日；"
    "fund_sources[] 板块含 1002 银行账户与所属跨账套共享卡（fund_sources[].id 可直接传 get_fund_line(source=...)）。"
    "默认全量返回三板块，可传 include 按需裁剪，periods 可按 year 筛单年。"
)

_DESC_UPDATE_BOOK_NOTES = (
    "维护指定账套的长期口径备忘（accounting_notes，最多 1000 字），当场落库无需二次审批，不动任何凭证/余额/报表。"
    "仅写入经核实或用户确认的长期通用约定（如铺位映射、共户拆户规则），禁止写入一次性余额或猜测。"
    "整体覆盖原值：先读当前值合并后写回，并传 expected_previous 做乐观锁防覆盖；只读账号与归档账套禁写。"
)


@mcp_tool(name="list_books", description=_DESC_LIST_BOOKS)
def list_books(
    ctx: Context,
    keyword: Annotated[LooseText, Field(description="按账套名/公司名/别名/备忘模糊筛选（空格 AND）")] = None,
) -> ListBooksResult:
    tc = current_tool_context(ctx)
    items, notes = build_books_list_payload(
        tc.db, tc.principal, keyword=keyword,
    )
    tc.count(len(items))
    return envelope(ListBooksResult, caliber="navigation", notes=notes, items=items, total=len(items))


@mcp_tool(name="get_book_overview", description=_DESC_BOOK_OVERVIEW)
def get_book_overview(
    ctx: Context,
    book: BookRef,
    year: Year = None,
    include: Annotated[Optional[list[str]], Field(
        description="按需选择板块：context / periods / fund_sources（不传返回全部三块）"
    )] = None,
) -> BookOverviewResult:
    tc = current_tool_context(ctx)
    resolved, link = resolve_book_with_link(tc, book)
    payload = build_book_overview_payload(tc, resolved, link=link, year=year, include=include)
    notes = payload.pop("notes")
    tc.count(len(payload["periods"]) or len(payload["fund_sources"]) or len(payload["years"]))
    return envelope(BookOverviewResult, caliber="book_overview", notes=notes, **payload)


@mcp_tool(name="update_book_notes", description=_DESC_UPDATE_BOOK_NOTES)
def update_book_notes(
    ctx: Context,
    book: BookRef,
    accounting_notes: Annotated[str, Field(description="最新完整口径备忘（最多 1000 字；空串=清空）")],
    expected_previous: Annotated[Optional[str], Field(description="乐观锁：此前读到的旧备忘原文")] = None,
) -> UpdateBookNotesResult:
    tc = current_tool_context(ctx)
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError("MCP 写入已被紧急关闭（总开关已打开），现在不能维护账套口径备忘")
    require_write_capability(tc.db, tc.principal, subject="维护账套口径备忘")

    resolved = resolve_book(tc, book)
    target_book_id = int(resolved.id)
    target_user_id = tc.principal.user_id
    tc.release_db()

    write_db = SessionLocal()
    try:
        _apply_statement_timeout(write_db)
        require_write_capability(write_db, tc.principal, subject="维护账套口径备忘")
        link = require_book_access(write_db, tc.principal, target_book_id)
        if getattr(link, "id", None) is not None:
            locked_link = write_db.scalar(
                select(UserBook)
                .where(UserBook.user_id == target_user_id, UserBook.book_id == target_book_id)
                .with_for_update(read=True)
            )
            if locked_link is None:
                raise McpForbiddenError("没有该账套的访问权限")
            link = locked_link
        role_norm = normalize_role(link.role if link is not None else None)
        if is_read_only(role_norm):
            if role_norm == "VIEWER":
                raise McpForbiddenError("只读成员（VIEWER）不能修改账套口径备忘")
            raise McpForbiddenError(
                f"当前账套角色「{role_norm or '空'}」不具备写权限，不能修改账套口径备忘"
            )

        cleaned = (accounting_notes or "").strip()
        if len(cleaned) > _MAX_BOOK_NOTES_LEN:
            raise McpBadRequest(
                f"accounting_notes 最多 {_MAX_BOOK_NOTES_LEN} 字，当前收到 {len(cleaned)} 字；请精简为长期口径要点。"
            )
        want_prev = expected_previous.strip() if expected_previous is not None else None

        user_row = write_db.get(SysUser, target_user_id)
        book_row = write_db.scalar(select(Book).where(Book.id == target_book_id).with_for_update())
        if book_row is None:
            raise McpNotFoundError("账套不存在")
        prev = (book_row.accounting_notes or "").strip()
        if want_prev is not None and prev != want_prev:
            raise McpBadRequest(
                "该账套的口径备忘在你读取之后已被更新（expected_previous 不一致），"
                "本次未覆盖；请先调用 get_book_overview 重读最新 accounting_notes 后合并再提交。"
            )
        changed = prev != cleaned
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
            "已更新该账套的口径备忘（当场落库，未改动任何凭证、科目或报表数据）。"
            if changed else "口径备忘内容与当前一致，未产生改动。"
        ],
        book_id=target_book_id,
        book_name=book_name,
        previous_notes=prev,
        accounting_notes=cleaned,
        updated=changed,
    )


def register(server) -> None:
    add_readonly_tool(server, list_books, name="list_books", title="列出账套")
    add_readonly_tool(server, get_book_overview, name="get_book_overview", title="账套一站式总览")
    add_write_tool(server, update_book_notes, name="update_book_notes", title="维护账套口径备忘")


__all__ = [
    "_available_templates",
    "_carry_forward_voucher_counts",
    "_pending_counts",
    "_posting_progress",
    "_voucher_counts",
    "_year_progress",
    "build_book_overview_payload",
    "build_books_list_payload",
    "build_fund_sources_section",
    "get_book_overview",
    "list_books",
    "register",
    "update_book_notes",
]
