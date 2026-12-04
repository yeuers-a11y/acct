"""MCP 全局定位工具：跨账套、跨年度、跨实体的一站式只读搜索。

**这一块解决什么问题。**
真实用户提问往往语焉不详：「帮我查一下最近给张三付的 5 万块」「那个尾号 3756 的
卡最近进账是什么」「上个月美团的发票入账没」「物业费在哪个账套」。用户通常
既不说 ``book_id``、也不说年度，甚至分不清关键词写在科目名、凭证摘要、银行
流水还是发票里。

如果让 agent 先调 ``list_books`` 再逐本账套、逐个年度循环试探，一次模糊提问
就会耗掉 10~20 轮模型往返，极易漏查或误报「没查到」。

**本模块的设计原则（与全仓口径保持一致）**：

1. **先定位、再下钻**：返回按「账套×年度」分组的凭证分布概览 ``book_hits[]``
   以及各维度 Top-N 预览（自带 ``book_id`` / ``year`` / ``subject_id`` /
   ``voucher_id`` / ``source_id`` / ``invoice_id``），不把跨账套金额混成一个
   未定义的集团总额。
2. **单条批量 SQL 下推**：全部权限收窄都在 SQL 层通过 ``book_id = ANY(...)``
   完成，不在 Python 里按账套循环查询；默认跳过已收起归档的账套
   （``include_archived=false``），既降噪又提速。
3. **防呆容错**：
   * 支持空格多词 AND 分词（``"张三 租金"`` 拆成同时命中 ``张三`` 和 ``租金``）；
   * 凭证检索同时搜凭证号、备注、分录摘要 **以及科目编码/名称**；
   * 金额反查默认按**绝对值**匹配（兼容红字冲销负数），同时匹配单条分录、
     整张凭证合计、银行流水与发票价税合计；
   * 纯数字 ``query``（如 ``"12800"``）自动同步触发精确金额反查（OR 语义），
     同时仍按文本匹配编号/尾号。
4. **权限与安全闸门**：
   * 显式传入 ``book_id`` / ``book_ids`` 时逐个先鉴权，任一无权整次 403；
   * 共享卡严格复用 ``sharedcard.cards_of`` 的显式授权与可见性判据；
   * 强制至少提供一个过滤条件（关键词 / 金额 / 账套关键词 / 日期），拒绝无条件扫全库。

**本模块刻意不写 ``from __future__ import annotations``**（与其它工具模块一致，
保证 MCP SDK 在装饰器命名空间里拿到真实类型对象）。
"""
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import Numeric, and_, case, cast, exists, func, or_, select
from sqlalchemy.orm import aliased, selectinload

from app.accounting.vouchers import side_totals
from app.bankstatement.caliber import CASH_SUBJECT_PREFIXES
from app.invoice.search import _counterparty_clause, _item_clause
from app.invoice.service import counterparty as invoice_counterparty
from app.mcp.auth import accessible_books
from app.mcp.caliber import (
    CATEGORY_CN,
    SearchClause,
    build_subject_paths,
    clause_ilike_expr,
    clause_matches_text,
    decompose_search_clauses,
    is_cash_code,
    iso,
    money_str,
    money_value,
    parse_date,
    parse_loose_amount,
    split_keywords,
    split_keywords_with_overflow,
    subject_path_cte,
)
from app.mcp.errors import (
    McpBadRequest,
    McpForbiddenError,
    McpInternalError,
    McpNotFoundError,
    McpNotSupportedError,
)
from app.mcp.schemas import GlobalSearchResult
from app.mcp.tools.base import (
    IncludeUnposted,
    LooseText,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    require_book,
)
from app.models import (
    BankStatement,
    BankStatementRow,
    Book,
    Entry,
    InvoiceRecord,
    Period,
    Subject,
    UserBook,
    Voucher,
)
from app.models.sharedcard import SharedCardRow, SharedCardStmt

ALL_SCOPES = ("books", "subjects", "vouchers", "bank", "invoices")
MAX_GLOBAL_LIMIT = 50

_DESC_GLOBAL_SEARCH = (
    "跨账套、跨年度、跨实体的一站式模糊定位入口。**当用户没说清哪本账、哪一年、"
    "或不确定关键词/金额藏在科目、凭证摘要、银行流水还是发票里时，优先调这个工具**。"
    "不传 book_id 时自动扫描当前用户全部有权限的活跃账套（默认跳过已归档账套，"
    "传 include_archived=true 可包含归档账套）；也支持用 book_keyword 按账套名/公司名/别名/口径备忘收敛。"
    "query 支持空格分隔的多词 AND 匹配（如 '张三 租金'），并自动识别混合标识（如 '2#712'、'2#712黄晓楠'、"
    "'云座2号/712'）按楼栋变体与房号/人名联合匹配完整科目路径与凭证摘要；纯数字 query（如 '12800'）会自动同步按绝对值反查金额。"
    "amount / min_amount / max_amount 按**绝对值**反查（兼容红字负数），同时匹配单条分录、"
    "整张凭证合计、银行/共享卡流水与发票价税合计。"
    "原生支持跨年 date_from/date_to，不会被悄悄夹窄。"
    "返回体包含：book_hits[]（凭证命中按账套×年度分布，**不做跨账套金额合计**）、"
    "touched_subjects[]（命中凭证/摘要的分录最常落脚的科目及完整路径 path 与 subject_id，即使关键词只写在摘要里也能直接定位科目）、"
    "books[] / subjects[]（含完整 path）/ vouchers[] / fund_sources[] / bank_hits[] / invoices[] 各维度 Top-N 预览"
    "与 next_steps[] 精查指引（直接带出 book_id / year / subject_id / voucher_id / source_id）。"
)


def _money_opt(value: Any, name: str) -> Optional[Decimal]:
    if value in (None, ""):
        return None
    try:
        return abs(money_value(value))
    except (InvalidOperation, ArithmeticError, ValueError):
        raise McpBadRequest(f"{name} 不是合法金额：{value!r}") from None


def _normalize_scopes(scopes: Optional[list[str]], *, has_text: bool, has_amount: bool) -> list[str]:
    if scopes is None:
        if has_amount and not has_text:
            return ["vouchers", "bank", "invoices"]
        return list(ALL_SCOPES)
    if not scopes:
        raise McpBadRequest(
            f"scopes 不要传空数组；可选值：{'、'.join(ALL_SCOPES)}，不传表示全部维度")
    out: list[str] = []
    seen: set[str] = set()
    for raw in scopes:
        val = str(raw or "").strip().lower()
        if val not in ALL_SCOPES:
            raise McpBadRequest(
                f"scopes 包含不支持的维度 {raw!r}；可选：{'、'.join(ALL_SCOPES)}")
        if val not in seen:
            seen.add(val)
            out.append(val)
    return out


def _book_matches_tokens(book: Book, tokens: list[str]) -> bool:
    if not tokens:
        return True
    haystack = " ".join([
        book.name or "",
        book.company_name or "",
        getattr(book, "aliases", "") or "",
        getattr(book, "accounting_notes", "") or "",
    ]).casefold()
    return all(t.casefold() in haystack for t in tokens)


def _book_matches_clauses(book: Book, clauses: list[SearchClause]) -> bool:
    if not clauses:
        return True
    haystack = " ".join([
        book.name or "",
        book.company_name or "",
        getattr(book, "aliases", "") or "",
        getattr(book, "accounting_notes", "") or "",
    ])
    return all(clause_matches_text(haystack, c) for c in clauses)


def _invoice_abs_amount_expr(column_expr):
    return case(
        (column_expr.regexp_match(r"^-?\d+(\.\d+)?$"),
         func.abs(cast(column_expr, Numeric))),
        else_=None,
    )


def _search_subjects(
    db,
    book_ids: list[int],
    book_map: dict[int, Book],
    clauses: list[SearchClause],
    *,
    year: Optional[int],
    limit: int,
) -> tuple[int, list[dict[str, Any]]]:
    if not book_ids or not clauses:
        return 0, []
    scope_conds = [Subject.book_id.in_(book_ids)]
    if year is not None:
        scope_conds.append(Subject.year == int(year))
    scope_clause = and_(*scope_conds)
    p_cte = subject_path_cte(scope_clause, name="gs_subj_path")
    conds = [scope_clause]
    for clause in clauses:
        conds.append(or_(
            clause_ilike_expr(Subject.code, clause),
            clause_ilike_expr(p_cte.c.path, clause),
        ))
    total = int(db.scalar(
        select(func.count(Subject.id))
        .join(p_cte, p_cte.c.id == Subject.id)
        .where(*conds)
    ) or 0)
    if not total:
        return 0, []
    paired = db.execute(
        select(Subject, p_cte.c.path)
        .join(p_cte, p_cte.c.id == Subject.id)
        .where(*conds)
        .order_by(Subject.year.desc(), Subject.level.asc(), Subject.book_id.asc(), Subject.code.asc())
        .limit(limit)
    ).all()
    items = []
    for s, path in paired:
        b = book_map.get(s.book_id)
        items.append({
            "book_id": s.book_id,
            "book_name": b.name if b else "",
            "subject_id": s.id,
            "year": s.year,
            "code": s.code,
            "name": s.name,
            "path": str(path or s.name or ""),
            "category": s.category,
            "category_name": CATEGORY_CN.get(s.category or "", s.category),
            "direction": s.direction,
            "is_leaf": bool(s.is_leaf),
            "active": bool(s.active),
        })
    return total, items


def _resolve_subject_ids_by_clause(
    db,
    book_ids: list[int],
    clauses: list[SearchClause],
    *,
    year: Optional[int],
) -> dict[int, list[int]]:
    """按检索子句预先捞出命中的科目 id（含子孙末级展开），避免在 entry EXISTS 里 join subject。"""
    if not book_ids or not clauses:
        return {}
    or_conds = []
    for clause in clauses:
        or_conds.append(clause_ilike_expr(Subject.code, clause))
        or_conds.append(clause_ilike_expr(Subject.name, clause))
    seed_stmt = select(Subject).where(Subject.book_id.in_(book_ids), or_(*or_conds))
    if year is not None:
        seed_stmt = seed_stmt.where(Subject.year == int(year))
    seeds = list(db.scalars(seed_stmt).all())
    if not seeds:
        return {idx: [] for idx in range(len(clauses))}

    need_tree_keys = {(s.book_id, s.year) for s in seeds if not s.is_leaf}
    children_map: dict[int, list[int]] = {}
    if need_tree_keys:
        tree_books = sorted({k[0] for k in need_tree_keys})
        tree_years = sorted({k[1] for k in need_tree_keys})
        tree_rows = db.execute(
            select(Subject.id, Subject.parent_id).where(
                Subject.book_id.in_(tree_books),
                Subject.year.in_(tree_years),
                Subject.parent_id.is_not(None),
            )
        ).all()
        for sid, pid in tree_rows:
            children_map.setdefault(int(pid), []).append(int(sid))

    def _expand(root_ids: list[int]) -> list[int]:
        out: set[int] = set(root_ids)
        stack = list(root_ids)
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            for child in children_map.get(cur, ()):
                out.add(child)
                stack.append(child)
        return sorted(out)

    result: dict[int, list[int]] = {}
    for idx, clause in enumerate(clauses):
        matched_ids = [
            s.id for s in seeds
            if clause_matches_text(s.code or "", clause)
            or clause_matches_text(s.name or "", clause)
        ]
        result[idx] = _expand(matched_ids) if matched_ids else []
    return result


def _voucher_amount_clause(book_ids: list[int], lo: Optional[Decimal], hi: Optional[Decimal]):
    """金额条件（按绝对值，单条分录 OR 整张凭证借方合计任一命中）。"""
    e_amt = aliased(Entry)
    entry_conds = [
        e_amt.book_id == Voucher.book_id,
        e_amt.voucher_id == Voucher.id,
    ]
    if lo is not None:
        entry_conds.append(func.abs(e_amt.amount) >= lo)
    if hi is not None:
        entry_conds.append(func.abs(e_amt.amount) <= hi)
    entry_match = exists(select(e_amt.id).where(*entry_conds))

    e_tot = aliased(Entry)
    tot_q = (
        select(e_tot.voucher_id)
        .where(e_tot.book_id.in_(book_ids), e_tot.direction == "DEBIT")
        .group_by(e_tot.voucher_id)
    )
    if lo is not None:
        tot_q = tot_q.having(func.abs(func.sum(e_tot.amount)) >= lo)
    if hi is not None:
        tot_q = tot_q.having(func.abs(func.sum(e_tot.amount)) <= hi)
    total_match = Voucher.id.in_(tot_q)
    return or_(entry_match, total_match)


def _search_vouchers_global(
    db,
    book_ids: list[int],
    book_map: dict[int, Book],
    clauses: list[SearchClause],
    *,
    year: Optional[int],
    date_from,
    date_to,
    include_unposted: bool,
    explicit_lo: Optional[Decimal],
    explicit_hi: Optional[Decimal],
    auto_amount: Optional[Decimal],
    limit: int,
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    if not book_ids:
        return 0, [], [], []

    conds = [Voucher.book_id.in_(book_ids)]
    if year is not None:
        conds.append(Period.year == int(year))
    if date_from is not None:
        conds.append(Voucher.voucher_date >= date_from)
    if date_to is not None:
        conds.append(Voucher.voucher_date <= date_to)
    if not include_unposted:
        conds.append(Voucher.status == "POSTED")

    # 文本条件（支持多词 AND；每词可命中凭证号 / 备注 / 分录摘要 / 科目名或编码及父科目展开）
    text_clause = None
    subject_ids_by_idx = _resolve_subject_ids_by_clause(
        db, book_ids, clauses, year=year
    ) if clauses else {}
    if clauses:
        token_clauses = []
        for idx, clause in enumerate(clauses):
            e_alias = aliased(Entry)
            sids = subject_ids_by_idx.get(idx) or []
            entry_pred = (
                or_(clause_ilike_expr(e_alias.summary, clause), e_alias.subject_id.in_(sids))
                if sids else clause_ilike_expr(e_alias.summary, clause)
            )
            token_clauses.append(or_(
                clause_ilike_expr(Voucher.voucher_no, clause),
                clause_ilike_expr(Voucher.remark, clause),
                exists(select(e_alias.id).where(
                    e_alias.book_id == Voucher.book_id,
                    e_alias.voucher_id == Voucher.id,
                    entry_pred,
                )),
            ))
        text_clause = and_(*token_clauses)

    # 显式金额是 AND；从纯数字 query 自动识别的金额与文本是 OR（兼顾编号与金额）
    if explicit_lo is not None or explicit_hi is not None:
        if text_clause is not None:
            conds.append(text_clause)
        conds.append(_voucher_amount_clause(book_ids, explicit_lo, explicit_hi))
    elif auto_amount is not None and text_clause is not None:
        conds.append(or_(
            text_clause,
            _voucher_amount_clause(book_ids, auto_amount, auto_amount),
        ))
    elif text_clause is not None:
        conds.append(text_clause)

    # SQL 1：按 (book_id, year) 聚合命中分布，同时给出总数（省掉额外 COUNT 查询）
    agg_rows = db.execute(
        select(
            Voucher.book_id,
            Period.year,
            func.count(Voucher.id),
            func.min(Voucher.voucher_date),
            func.max(Voucher.voucher_date),
        )
        .join(Period, Period.id == Voucher.period_id)
        .where(*conds)
        .group_by(Voucher.book_id, Period.year)
        .order_by(func.count(Voucher.id).desc(), Period.year.desc(), Voucher.book_id.asc())
    ).all()

    total = sum(int(cnt or 0) for _bid, _yr, cnt, _mn, _mx in agg_rows)
    if not total:
        return 0, [], [], []

    book_hits = []
    for bid, yr, cnt, mn, mx in agg_rows:
        b = book_map.get(bid)
        book_hits.append({
            "book_id": int(bid),
            "book_name": b.name if b else "",
            "company_name": b.company_name if b else "",
            "year": int(yr),
            "vouchers": int(cnt),
            "earliest_date": iso(mn),
            "latest_date": iso(mx),
        })

    # SQL 2：取最新 Top-N 凭证预览
    v_rows = list(db.scalars(
        select(Voucher)
        .join(Period, Period.id == Voucher.period_id)
        .where(*conds)
        .order_by(Voucher.voucher_date.desc(), Voucher.id.desc())
        .limit(limit)
        .options(selectinload(Voucher.entries))
    ).unique().all())

    # SQL 3：聚合命中分录最常落脚的末级科目（含摘要命中分录所挂科目），
    # 让「关键词只写在摘要里、末级科目名只是房号」的场景也能一步拿到 subject_id 与完整 path。
    touched_subjects: list[dict[str, Any]] = []
    matched_v_subq = (
        select(Voucher.id.label("vid"), Period.year.label("yr"))
        .join(Period, Period.id == Voucher.period_id)
        .where(*conds)
        .subquery("gs_matched_v")
    )
    e_hit_conds = [Entry.book_id.in_(book_ids)]
    all_matched_sids: set[int] = set()
    for sids in subject_ids_by_idx.values():
        all_matched_sids.update(sids)
    if clauses:
        per_entry_or = [clause_ilike_expr(Entry.summary, c) for c in clauses]
        if all_matched_sids:
            per_entry_or.append(Entry.subject_id.in_(sorted(all_matched_sids)))
        if auto_amount is not None:
            per_entry_or.append(func.abs(Entry.amount) == auto_amount)
        e_hit_conds.append(or_(*per_entry_or))
    elif explicit_lo is not None or explicit_hi is not None:
        if explicit_lo is not None:
            e_hit_conds.append(func.abs(Entry.amount) >= explicit_lo)
        if explicit_hi is not None:
            e_hit_conds.append(func.abs(Entry.amount) <= explicit_hi)

    touched_rows = db.execute(
        select(
            Entry.book_id,
            matched_v_subq.c.yr,
            Entry.subject_id,
            func.count(Entry.id).label("hit_entries"),
            func.count(func.distinct(Entry.voucher_id)).label("hit_vouchers"),
        )
        .join(matched_v_subq, matched_v_subq.c.vid == Entry.voucher_id)
        .where(*e_hit_conds)
        .group_by(Entry.book_id, matched_v_subq.c.yr, Entry.subject_id)
        .order_by(
            func.count(Entry.id).desc(),
            func.count(func.distinct(Entry.voucher_id)).desc(),
            matched_v_subq.c.yr.desc(),
            Entry.subject_id.asc(),
        )
        .limit(limit)
    ).all()

    period_ids = {v.period_id for v in v_rows}
    period_map = {
        p.id: p for p in db.scalars(select(Period).where(Period.id.in_(period_ids))).all()
    } if period_ids else {}
    subj_ids = {e.subject_id for v in v_rows for e in v.entries}
    subj_ids.update(int(r[2]) for r in touched_rows if r[2] is not None)
    subj_map = {
        s.id: s for s in db.scalars(select(Subject).where(Subject.id.in_(subj_ids))).all()
    } if subj_ids else {}
    path_by_id = build_subject_paths(db, subj_map.values()) if subj_map else {}

    for bid, yr, sid, hit_e, hit_v in touched_rows:
        s = subj_map.get(int(sid))
        if s is None:
            continue
        b = book_map.get(int(bid))
        touched_subjects.append({
            "book_id": int(bid),
            "book_name": b.name if b else "",
            "year": int(yr),
            "subject_id": s.id,
            "code": s.code,
            "name": s.name,
            "path": path_by_id.get(int(s.id), s.name or ""),
            "category": s.category or "",
            "category_name": CATEGORY_CN.get(s.category or "", s.category or ""),
            "hit_entries": int(hit_e or 0),
            "hit_vouchers": int(hit_v or 0),
        })

    previews: list[dict[str, Any]] = []
    for v in v_rows:
        entries = list(v.entries)
        debit, _credit = side_totals([
            {"amount": e.amount, "direction": e.direction} for e in entries
        ])
        period = period_map.get(v.period_id)
        b = book_map.get(v.book_id)
        summary_preview = ""
        matched_subjects: list[str] = []
        seen_subj: set[str] = set()
        for e in entries:
            summ = (e.summary or "").strip()
            subj = subj_map.get(e.subject_id)
            subj_path = path_by_id.get(int(subj.id), subj.name or "") if subj else ""
            subj_label = f"{subj.code} {subj_path}" if subj else ""
            if clauses:
                summ_hit = bool(summ and any(clause_matches_text(summ, c) for c in clauses))
                subj_hit = bool(subj_label and any(clause_matches_text(subj_label, c) for c in clauses))
                if not summary_preview and summ_hit:
                    summary_preview = summ
                # 无论是科目名/路径命中，还是分录摘要命中，都把所挂科目（含完整路径）带出来
                if subj_label and subj_label not in seen_subj and (subj_hit or summ_hit):
                    seen_subj.add(subj_label)
                    matched_subjects.append(subj_label)
            elif explicit_lo is not None or explicit_hi is not None:
                amt_abs = abs(e.amount)
                ok_lo = explicit_lo is None or amt_abs >= explicit_lo
                ok_hi = explicit_hi is None or amt_abs <= explicit_hi
                if ok_lo and ok_hi and subj_label and subj_label not in seen_subj:
                    seen_subj.add(subj_label)
                    matched_subjects.append(subj_label)
        if not summary_preview:
            for e in entries:
                if (e.summary or "").strip():
                    summary_preview = e.summary.strip()
                    break
        previews.append({
            "book_id": v.book_id,
            "book_name": b.name if b else "",
            "year": period.year if period else v.voucher_date.year,
            "period_code": period.code if period else v.voucher_date.strftime("%Y-%m"),
            "voucher_id": v.id,
            "voucher_no": v.voucher_no,
            "voucher_date": iso(v.voucher_date),
            "status": v.status,
            "remark": v.remark or "",
            "summary_preview": summary_preview,
            "matched_subjects": matched_subjects[:8],
            "total_debit": money_str(debit),
            "entry_count": len(entries),
        })
    return total, book_hits, previews, touched_subjects


def _visible_shared_cards(tc, target_book_ids: set[int], *, filter_by_books: bool) -> list[dict]:
    """取当前用户可见的共享卡（复用 sharedcard.cards_of，与 list_fund_sources 同源鉴权）。"""
    if not target_book_ids:
        return []
    try:
        from app.mcp.tools.sharedcard import cards_of

        cards = cards_of(tc)
    except (McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError):
        return []
    out = []
    for card in cards:
        members = [m for m in (card.get("members") or []) if m.get("enabled", True)]
        member_book_ids = {
            int(m["book_id"]) for m in members if m.get("book_id") is not None
        }
        if filter_by_books and not (member_book_ids & target_book_ids):
            continue
        if not filter_by_books and target_book_ids and member_book_ids and not (member_book_ids & target_book_ids):
            continue
        out.append({
            "card": card,
            "member_book_ids": sorted(member_book_ids),
            "member_pairs": {
                (int(m["book_id"]), (m.get("subject_code") or "").strip())
                for m in members if m.get("book_id") is not None
            },
        })
    return out


def _search_bank_global(
    tc,
    book_ids: list[int],
    book_map: dict[int, Book],
    clauses: list[SearchClause],
    *,
    filter_cards_by_books: bool,
    year: Optional[int],
    date_from,
    date_to,
    explicit_lo: Optional[Decimal],
    explicit_hi: Optional[Decimal],
    auto_amount: Optional[Decimal],
    limit: int,
) -> tuple[list[dict[str, Any]], int, list[dict[str, Any]]]:
    db = tc.db
    target_set = set(book_ids)
    visible_cards = _visible_shared_cards(tc, target_set, filter_by_books=filter_cards_by_books)
    shared_member_pairs: set[tuple[int, str]] = set()
    for item in visible_cards:
        shared_member_pairs.update(item["member_pairs"])

    # 1) 资金卡/银行账户定位（仅在有文本词元时匹配）
    fund_sources: list[dict[str, Any]] = []
    if clauses:
        for item in visible_cards:
            card = item["card"]
            hay = " ".join([
                str(card.get("name") or ""),
                str(card.get("bank_name") or ""),
                str(card.get("account_no") or ""),
                str(card.get("note") or ""),
                " ".join(str(m.get("book_name") or "") for m in (card.get("members") or [])),
            ])
            if all(clause_matches_text(hay, c) for c in clauses):
                fund_sources.append({
                    "source_id": f"shared_card:{card.get('id')}",
                    "kind": "SHARED_CARD",
                    "name": card.get("name") or "",
                    "bank_name": card.get("bank_name") or "",
                    "account_no": card.get("account_no") or "",
                    "book_id": None,
                    "book_name": "",
                    "card_id": int(card.get("id")),
                    "subject_code": "",
                    "member_book_ids": item["member_book_ids"],
                })

        if book_ids:
            acct_subjects = list(db.scalars(
                select(Subject).where(
                    Subject.book_id.in_(book_ids),
                    Subject.is_leaf.is_(True),
                    Subject.active.is_(True),
                    or_(*[Subject.code.startswith(p) for p in CASH_SUBJECT_PREFIXES]),
                ).order_by(Subject.book_id.asc(), Subject.code.asc(), Subject.year.desc())
            ).all())
            latest_acct: dict[tuple[int, str], Subject] = {}
            for s in acct_subjects:
                latest_acct.setdefault((s.book_id, s.code), s)

            stmt_info = db.execute(
                select(
                    BankStatement.book_id,
                    BankStatement.account_subject_code,
                    BankStatement.bank_name,
                    BankStatement.account_no,
                    BankStatement.account_name,
                ).where(BankStatement.book_id.in_(book_ids))
            ).all()
            meta_by_key: dict[tuple[int, str], tuple[set[str], set[str], set[str]]] = {}
            for bid, scode, bname, ano, aname in stmt_info:
                slot = meta_by_key.setdefault((int(bid), (scode or "").strip()), (set(), set(), set()))
                if bname and bname.strip():
                    slot[0].add(bname.strip())
                if ano and ano.strip():
                    slot[1].add(ano.strip())
                if aname and aname.strip():
                    slot[2].add(aname.strip())

            for (bid, scode), subj in latest_acct.items():
                if (bid, scode) in shared_member_pairs:
                    continue
                b = book_map.get(bid)
                bnames, anos, anames = meta_by_key.get((bid, scode), (set(), set(), set()))
                hay = " ".join([
                    b.name if b else "",
                    b.company_name if b else "",
                    subj.code or "",
                    subj.name or "",
                    " ".join(bnames),
                    " ".join(anos),
                    " ".join(anames),
                ])
                if all(clause_matches_text(hay, c) for c in clauses):
                    fund_sources.append({
                        "source_id": f"account:{bid}:{subj.id}",
                        "kind": "ACCOUNT",
                        "name": subj.name,
                        "bank_name": "、".join(sorted(bnames)),
                        "account_no": "、".join(sorted(anos)),
                        "book_id": bid,
                        "book_name": b.name if b else "",
                        "card_id": None,
                        "subject_code": scode,
                        "member_book_ids": [],
                    })
        fund_sources = fund_sources[:limit]

    # 2) 普通账户银行流水检索
    total_bank = 0
    hits: list[dict[str, Any]] = []

    if book_ids:
        b_conds = [BankStatementRow.book_id.in_(book_ids)]
        if year is not None:
            b_conds.append(func.extract("year", BankStatementRow.tx_date) == int(year))
        if date_from is not None:
            b_conds.append(BankStatementRow.tx_date >= date_from)
        if date_to is not None:
            b_conds.append(BankStatementRow.tx_date <= date_to)

        text_clause = None
        if clauses:
            t_conds = []
            for clause in clauses:
                t_conds.append(or_(
                    clause_ilike_expr(BankStatementRow.summary, clause),
                    clause_ilike_expr(BankStatementRow.purpose, clause),
                    clause_ilike_expr(BankStatementRow.counterparty_name, clause),
                    clause_ilike_expr(BankStatementRow.counterparty_account, clause),
                    clause_ilike_expr(BankStatement.bank_name, clause),
                    clause_ilike_expr(BankStatement.account_no, clause),
                ))
            text_clause = and_(*t_conds)

        def _bank_amt(lo, hi):
            c = [BankStatementRow.amount.is_not(None)]
            if lo is not None:
                c.append(func.abs(BankStatementRow.amount) >= lo)
            if hi is not None:
                c.append(func.abs(BankStatementRow.amount) <= hi)
            return and_(*c)

        if explicit_lo is not None or explicit_hi is not None:
            if text_clause is not None:
                b_conds.append(text_clause)
            b_conds.append(_bank_amt(explicit_lo, explicit_hi))
        elif auto_amount is not None and text_clause is not None:
            b_conds.append(or_(text_clause, _bank_amt(auto_amount, auto_amount)))
        elif text_clause is not None:
            b_conds.append(text_clause)

        ord_total = int(db.scalar(
            select(func.count(BankStatementRow.id))
            .join(BankStatement, BankStatement.id == BankStatementRow.statement_id)
            .where(*b_conds)
        ) or 0)
        total_bank += ord_total
        if ord_total:
            ord_rows = db.execute(
                select(
                    BankStatementRow,
                    BankStatement.account_subject_id,
                    BankStatement.bank_name,
                    BankStatement.account_no,
                )
                .join(BankStatement, BankStatement.id == BankStatementRow.statement_id)
                .where(*b_conds)
                .order_by(BankStatementRow.tx_date.desc().nullslast(), BankStatementRow.id.desc())
                .limit(limit)
            ).all()
            for row, subj_id, bname, ano in ord_rows:
                b = book_map.get(row.book_id)
                hits.append({
                    "source_id": f"account:{row.book_id}:{subj_id}",
                    "source_kind": "ACCOUNT",
                    "source_name": " ".join(x for x in (bname, ano) if x).strip(),
                    "book_id": row.book_id,
                    "book_name": b.name if b else "",
                    "card_id": None,
                    "tx_date": iso(row.tx_date),
                    "direction": row.direction or "UNKNOWN",
                    "amount": money_str(row.amount) if row.amount is not None else None,
                    "counterparty_name": row.counterparty_name or "",
                    "summary": (row.summary or row.purpose or "").strip(),
                    "status": row.status or "",
                    "matched_voucher_id": row.matched_voucher_id,
                })

    # 3) 共享卡银行流水检索（严格按本次扫描的 book_ids 收窄，绝不越界返回范围外/归档/无权账套的流水行）
    visible_card_map = {int(item["card"]["id"]): item["card"] for item in visible_cards}
    if visible_card_map and book_ids:
        cids = sorted(visible_card_map.keys())
        sc_conds = [
            SharedCardStmt.card_id.in_(cids),
            SharedCardStmt.book_id.in_(book_ids),
            SharedCardRow.book_id.in_(book_ids),
        ]
        if year is not None:
            sc_conds.append(func.extract("year", SharedCardRow.tx_date) == int(year))
        if date_from is not None:
            sc_conds.append(SharedCardRow.tx_date >= date_from)
        if date_to is not None:
            sc_conds.append(SharedCardRow.tx_date <= date_to)

        sc_text = None
        if clauses:
            sc_t_conds = []
            for clause in clauses:
                sc_t_conds.append(or_(
                    clause_ilike_expr(SharedCardRow.summary, clause),
                    clause_ilike_expr(SharedCardRow.purpose, clause),
                    clause_ilike_expr(SharedCardRow.cp_name, clause),
                    clause_ilike_expr(SharedCardRow.cp_account, clause),
                ))
            sc_text = and_(*sc_t_conds)

        def _sc_amt(lo, hi):
            c = [SharedCardRow.amount.is_not(None)]
            if lo is not None:
                c.append(func.abs(SharedCardRow.amount) >= lo)
            if hi is not None:
                c.append(func.abs(SharedCardRow.amount) <= hi)
            return and_(*c)

        if explicit_lo is not None or explicit_hi is not None:
            if sc_text is not None:
                sc_conds.append(sc_text)
            sc_conds.append(_sc_amt(explicit_lo, explicit_hi))
        elif auto_amount is not None and sc_text is not None:
            sc_conds.append(or_(sc_text, _sc_amt(auto_amount, auto_amount)))
        elif sc_text is not None:
            sc_conds.append(sc_text)

        sc_total = int(db.scalar(
            select(func.count(SharedCardRow.id))
            .join(SharedCardStmt, SharedCardStmt.id == SharedCardRow.stmt_id)
            .where(*sc_conds)
        ) or 0)
        total_bank += sc_total
        if sc_total:
            sc_rows = db.execute(
                select(SharedCardRow, SharedCardStmt.card_id)
                .join(SharedCardStmt, SharedCardStmt.id == SharedCardRow.stmt_id)
                .where(*sc_conds)
                .order_by(SharedCardRow.tx_date.desc().nullslast(), SharedCardRow.id.desc())
                .limit(limit)
            ).all()
            for row, card_id in sc_rows:
                card = visible_card_map.get(int(card_id), {})
                b = book_map.get(row.book_id)
                hits.append({
                    "source_id": f"shared_card:{card_id}",
                    "source_kind": "SHARED_CARD",
                    "source_name": card.get("name") or card.get("bank_name") or f"共享卡#{card_id}",
                    "book_id": row.book_id,
                    "book_name": b.name if b else "",
                    "card_id": int(card_id),
                    "tx_date": iso(row.tx_date),
                    "direction": row.direction or "UNKNOWN",
                    "amount": money_str(row.amount) if row.amount is not None else None,
                    "counterparty_name": row.cp_name or "",
                    "summary": (row.summary or row.purpose or "").strip(),
                    "status": "",
                    "matched_voucher_id": None,
                })

    hits.sort(key=lambda r: (r.get("tx_date") or ""), reverse=True)
    return fund_sources, total_bank, hits[:limit]


def _search_invoices_global(
    db,
    book_ids: list[int],
    book_map: dict[int, Book],
    clauses: list[SearchClause],
    *,
    year: Optional[int],
    date_from,
    date_to,
    explicit_lo: Optional[Decimal],
    explicit_hi: Optional[Decimal],
    auto_amount: Optional[Decimal],
    limit: int,
) -> tuple[int, list[dict[str, Any]]]:
    if not book_ids:
        return 0, []

    conds = [InvoiceRecord.book_id.in_(book_ids)]
    if year is not None:
        conds.append(func.extract("year", InvoiceRecord.issue_date) == int(year))
    if date_from is not None:
        conds.append(InvoiceRecord.issue_date >= date_from)
    if date_to is not None:
        conds.append(InvoiceRecord.issue_date <= date_to)

    text_clause = None
    if clauses:
        t_conds = []
        for clause in clauses:
            v_alias = aliased(Voucher)
            t_conds.append(or_(
                clause_ilike_expr(InvoiceRecord.invoice_no, clause),
                or_(*[_counterparty_clause(v) for v in clause.variants]),
                or_(*[_item_clause(v) for v in clause.variants]),
                exists(select(v_alias.id).where(
                    v_alias.id == InvoiceRecord.voucher_id,
                    v_alias.book_id == InvoiceRecord.book_id,
                    clause_ilike_expr(v_alias.voucher_no, clause),
                )),
            ))
        text_clause = and_(*t_conds)

    def _inv_amt(lo, hi):
        expr1 = _invoice_abs_amount_expr(InvoiceRecord.payload["meta"]["total_incl_tax"].astext)
        expr2 = _invoice_abs_amount_expr(InvoiceRecord.payload["resolution"]["total"].astext)
        c1, c2 = [], []
        if lo is not None:
            c1.append(expr1 >= lo)
            c2.append(expr2 >= lo)
        if hi is not None:
            c1.append(expr1 <= hi)
            c2.append(expr2 <= hi)
        return or_(and_(*c1), and_(*c2))

    if explicit_lo is not None or explicit_hi is not None:
        if text_clause is not None:
            conds.append(text_clause)
        conds.append(_inv_amt(explicit_lo, explicit_hi))
    elif auto_amount is not None and text_clause is not None:
        conds.append(or_(text_clause, _inv_amt(auto_amount, auto_amount)))
    elif text_clause is not None:
        conds.append(text_clause)

    total = int(db.scalar(select(func.count(InvoiceRecord.id)).where(*conds)) or 0)
    if not total:
        return 0, []

    rows = list(db.scalars(
        select(InvoiceRecord)
        .where(*conds)
        .order_by(InvoiceRecord.issue_date.desc().nullslast(), InvoiceRecord.id.desc())
        .limit(limit)
    ).all())

    vids = {r.voucher_id for r in rows if r.voucher_id}
    vno_map = {
        v.id: v.voucher_no
        for v in db.scalars(select(Voucher).where(Voucher.id.in_(vids))).all()
    } if vids else {}

    items: list[dict[str, Any]] = []
    for r in rows:
        payload = r.payload if isinstance(r.payload, dict) else {}
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        lines = payload.get("lines") if isinstance(payload.get("lines"), list) else []
        item_preview = ""
        for ln in lines:
            if isinstance(ln, dict):
                cand = str(ln.get("display_name") or ln.get("name") or "").strip()
                if cand:
                    item_preview = cand
                    break
        b = book_map.get(r.book_id)
        items.append({
            "invoice_id": r.id,
            "book_id": r.book_id,
            "book_name": b.name if b else "",
            "invoice_no": r.invoice_no or str(meta.get("invoice_no") or "").strip(),
            "issue_date": iso(r.issue_date) or str(meta.get("issue_date") or "").strip(),
            "invoice_type": r.invoice_type or "UNKNOWN",
            "status": r.status or "",
            "counterparty": invoice_counterparty(meta, r.invoice_type),
            "total_incl_tax": str(meta.get("total_incl_tax") or "").strip(),
            "voucher_id": r.voucher_id,
            "voucher_no": vno_map.get(r.voucher_id, "") if r.voucher_id else "",
            "item_preview": item_preview,
        })
    return total, items


@mcp_tool(name="global_search", description=_DESC_GLOBAL_SEARCH)
def global_search(
    ctx: Context,
    query: Annotated[LooseText, Field(
        description="自由搜索词（支持空格多词 AND，如 '张三 租金'、'尾号3756'、'物业'）；"
                    "纯数字（如 '12800'）会自动同步按绝对值反查金额")] = None,
    amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="精确金额反查（元，字符串或数字都行；按绝对值匹配，兼容红字负数，"
                    "同时命中分录、凭证合计、银行流水与发票）")] = None,
    min_amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="金额下界（元，按绝对值匹配；与 amount 互斥）")] = None,
    max_amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="金额上界（元，按绝对值匹配；与 amount 互斥）")] = None,
    book_id: Annotated[Optional[int], Field(
        description="可选：限定单个账套 id；不传则扫描当前用户全部有权限的活跃账套")] = None,
    book_ids: Annotated[Optional[list[int]], Field(
        description="可选：限定多个账套 id；任一无权整次报 forbidden")] = None,
    book_keyword: Annotated[LooseText, Field(
        description="可选：按账套名、公司名或别名模糊缩小账套范围（支持空格多词 AND）")] = None,
    include_archived: Annotated[bool, Field(
        description="跨账套扫描时是否包含已收起归档的账套；默认 false（仅扫活跃账套，提速降噪）")] = False,
    year: Annotated[Optional[int], Field(
        description="可选：限定单个年度（凭证/科目按会计期间年度，发票按开票日期自然年，银行流水按交易日期自然年）；不传则跨全部年度扫描")] = None,
    date_from: Annotated[Optional[str], Field(
        description="可选：日期下界（YYYY-MM-DD，原生支持跨年）")] = None,
    date_to: Annotated[Optional[str], Field(
        description="可选：日期上界（YYYY-MM-DD，原生支持跨年）")] = None,
    scopes: Annotated[Optional[list[str]], Field(
        description="可选：指定扫描维度，支持 books / subjects / vouchers / bank / invoices；"
                    "不传表示全维度（仅查金额时自动聚焦 vouchers / bank / invoices）")] = None,
    include_unposted: IncludeUnposted = True,
    limit: Annotated[int, Field(
        description=f"每个维度最多返回多少条预览；默认 10，最多 {MAX_GLOBAL_LIMIT}"
                    "（凭证分布概览 book_hits 始终覆盖全部命中账套）")] = 10,
) -> GlobalSearchResult:
    """跨账套、跨年度、跨实体的一站式模糊定位。"""
    tc = current_tool_context(ctx)
    db = tc.db

    tokens, dropped_tokens = split_keywords_with_overflow(query)
    clauses, was_decomposed = decompose_search_clauses(tokens)
    book_tokens, dropped_book_tokens = split_keywords_with_overflow(book_keyword)
    amt_exact = _money_opt(amount, "amount")
    amt_min = _money_opt(min_amount, "min_amount")
    amt_max = _money_opt(max_amount, "max_amount")
    if amt_exact is not None and (amt_min is not None or amt_max is not None):
        raise McpBadRequest("amount 与 min_amount/max_amount 不能同时传；精确金额只传 amount，区间传 min_amount/max_amount")
    if amt_min is not None and amt_max is not None and amt_min > amt_max:
        raise McpBadRequest("min_amount 不能大于 max_amount")

    explicit_lo = amt_exact if amt_exact is not None else amt_min
    explicit_hi = amt_exact if amt_exact is not None else amt_max
    has_explicit_amount = explicit_lo is not None or explicit_hi is not None

    auto_amount = (
        parse_loose_amount(query)
        if (not has_explicit_amount and len(tokens) == 1)
        else None
    )

    d_from = parse_date(date_from)
    d_to = parse_date(date_to)
    if d_from is not None and d_to is not None and d_from > d_to:
        raise McpBadRequest(f"date_from（{d_from.isoformat()}）晚于 date_to（{d_to.isoformat()}）")

    # 强制至少有一个过滤条件，防止无条件拉空全库
    if not (tokens or has_explicit_amount or book_tokens or d_from or d_to or year is not None):
        raise McpBadRequest(
            "global_search 至少需要提供 query、amount、金额区间、book_keyword、year 或日期范围之一；"
            "若只需列出所有账套，请直接调用 list_books。")

    active_scopes = _normalize_scopes(
        scopes, has_text=bool(tokens), has_amount=has_explicit_amount
    )
    eff_limit = max(1, min(int(limit or 10), MAX_GLOBAL_LIMIT))

    # 权限与账套范围解析（单次查库，绝不泄露无权账套）
    explicit_ids: list[int] = []
    if book_id is not None:
        explicit_ids.append(int(book_id))
    if book_ids is not None:
        if not book_ids:
            raise McpBadRequest("book_ids 不要传空数组；不限定账套请省略该参数")
        for raw in book_ids:
            try:
                bid = int(raw)
            except (TypeError, ValueError):
                raise McpBadRequest(f"book_ids 里只能是账套 id（整数），收到 {raw!r}") from None
            if bid <= 0:
                raise McpBadRequest(f"book_ids 里的账套 id 必须为正整数，收到 {bid}")
            if bid not in explicit_ids:
                explicit_ids.append(bid)

    explicit_scoped = bool(explicit_ids)
    skipped_archived = 0
    all_auth_rows = accessible_books(db, tc.principal)
    all_auth_ids = [b.id for b, _role in all_auth_rows]
    archived_map = dict(db.execute(
        select(UserBook.book_id, UserBook.archived).where(
            UserBook.user_id == tc.principal.user_id,
            UserBook.book_id.in_(all_auth_ids),
        )
    ).all()) if all_auth_ids else {}

    if explicit_scoped:
        # 逐个显式鉴权：任一无权整次 403
        target_pairs: list[tuple[Book, str]] = []
        role_by_id = {b.id: role for b, role in all_auth_rows}
        for bid in explicit_ids:
            b = require_book(tc, bid)
            target_pairs.append((b, role_by_id.get(b.id, "")))
    else:
        target_pairs = []
        for b, role in all_auth_rows:
            is_arch = bool(archived_map.get(b.id, False))
            if is_arch and not include_archived:
                skipped_archived += 1
                continue
            target_pairs.append((b, role))

    archived_book_kw_matches = 0
    if book_tokens:
        if not explicit_scoped and not include_archived:
            archived_book_kw_matches = sum(
                1 for b, _r in all_auth_rows
                if bool(archived_map.get(b.id, False)) and _book_matches_tokens(b, book_tokens)
            )
        target_pairs = [(b, role) for b, role in target_pairs if _book_matches_tokens(b, book_tokens)]

    target_book_ids = [b.id for b, _role in target_pairs]
    book_map = {b.id: b for b, _role in target_pairs}
    role_map = {b.id: role for b, role in target_pairs}

    notes: list[str] = []
    if explicit_scoped:
        notes.append(f"本次限定扫描 {len(target_book_ids)} 本指定账套。")
    else:
        notes.append(
            f"本次跨全账套扫描了 {len(target_book_ids)} 本有权限的"
            + ("账套（含归档账套）。" if include_archived else "活跃账套")
            + (f"（已跳过 {skipped_archived} 本已归档账套；传 include_archived=true 可纳入）。"
               if (not include_archived and skipped_archived) else "。")
        )
    if was_decomposed:
        notes.append(
            "检测到混合标识，已按语义拆分为 "
            + " + ".join(c.label for c in clauses)
            + " 联合匹配科目全路径与凭证摘要。"
        )
    elif len(tokens) > 1:
        notes.append(f"关键词已按空格拆分为 {len(tokens)} 个 AND 词元：{' + '.join(tokens)}。")
    if dropped_tokens:
        notes.append(
            f"query 超过单次上限 8 个词元，以下 {len(dropped_tokens)} 个词未参与筛选："
            f"{'、'.join(dropped_tokens)}（请精简关键词以免漏筛）。")
    if dropped_book_tokens:
        notes.append(
            f"book_keyword 超过单次上限 8 个词元，以下 {len(dropped_book_tokens)} 个词未参与筛选："
            f"{'、'.join(dropped_book_tokens)}。")
    if year is not None and ("invoices" in active_scopes or "bank" in active_scopes):
        notes.append(
            f"年度口径提示（year={int(year)}）：凭证与科目按会计期间年度筛选，"
            "发票按开票日期自然年筛选、银行流水按交易日期自然年筛选（跨年开票/入账的记录可能落在相邻年度）。")
    if auto_amount is not None:
        notes.append(
            f"检测到纯数字 query，已同步按绝对值 {money_str(abs(auto_amount))} 反查分录、凭证合计、流水与发票（与文本匹配取并集）。")
    if has_explicit_amount:
        notes.append("金额反查按绝对值匹配（同时覆盖红字冲销负数）。")
    notes.append("凭证分布 book_hits[] 逐账套×年度统计，不提供跨账套金额合计。")

    books_out: list[dict[str, Any]] = []
    if "books" in active_scopes:
        matched_books = (
            [b for b, _r in target_pairs if _book_matches_clauses(b, clauses)]
            if clauses else [b for b, _r in target_pairs]
        )
        for b in matched_books[:eff_limit]:
            books_out.append({
                "book_id": b.id,
                "book_name": b.name,
                "company_name": b.company_name,
                "aliases": getattr(b, "aliases", "") or "",
                "accounting_notes": getattr(b, "accounting_notes", "") or "",
                "role": role_map.get(b.id, ""),
                "archived": bool(archived_map.get(b.id, False)),
                "start_year": b.start_year,
            })

    subject_total, subjects_out = (
        _search_subjects(db, target_book_ids, book_map, clauses, year=year, limit=eff_limit)
        if "subjects" in active_scopes else (0, [])
    )

    voucher_total, book_hits_out, vouchers_out, touched_subjects_out = (
        _search_vouchers_global(
            db, target_book_ids, book_map, clauses,
            year=year, date_from=d_from, date_to=d_to,
            include_unposted=include_unposted,
            explicit_lo=explicit_lo, explicit_hi=explicit_hi,
            auto_amount=abs(auto_amount) if auto_amount is not None else None,
            limit=eff_limit,
        )
        if "vouchers" in active_scopes else (0, [], [], [])
    )

    fund_sources_out, bank_total, bank_hits_out = (
        _search_bank_global(
            tc, target_book_ids, book_map, clauses,
            filter_cards_by_books=(explicit_scoped or bool(book_tokens)),
            year=year, date_from=d_from, date_to=d_to,
            explicit_lo=explicit_lo, explicit_hi=explicit_hi,
            auto_amount=abs(auto_amount) if auto_amount is not None else None,
            limit=eff_limit,
        )
        if "bank" in active_scopes else ([], 0, [])
    )

    invoice_total, invoices_out = (
        _search_invoices_global(
            db, target_book_ids, book_map, clauses,
            year=year, date_from=d_from, date_to=d_to,
            explicit_lo=explicit_lo, explicit_hi=explicit_hi,
            auto_amount=abs(auto_amount) if auto_amount is not None else None,
            limit=eff_limit,
        )
        if "invoices" in active_scopes else (0, [])
    )

    # 若命中账套配置了账套口径备忘，主动提示给 agent（最多 3 本，避免冗长）
    seen_note_books: set[int] = set()
    for bid in [h["book_id"] for h in book_hits_out] + [b["book_id"] for b in books_out]:
        if bid in seen_note_books or len(seen_note_books) >= 3:
            continue
        b_obj = book_map.get(bid)
        b_notes = (getattr(b_obj, "accounting_notes", "") or "").strip() if b_obj else ""
        if b_notes:
            seen_note_books.add(bid)
            notes.append(f"账套「{b_obj.name}」（book_id={bid}）口径备忘：{b_notes}")

    # 生成精查下一步建议
    next_steps: list[str] = []
    if book_hits_out:
        top = book_hits_out[0]
        kw_arg = f", keyword={query!r}" if (query and not was_decomposed) else ""
        next_steps.append(
            f"凭证命中最多在「{top['book_name']}」（book_id={top['book_id']}, {top['year']} 年，"
            f"{top['vouchers']} 张），可调用 search_vouchers(book_id={top['book_id']}, year={top['year']}{kw_arg}, "
            "include_entries=true, entries_filter='match_only') 深入查看命中分录（避免复合凭证返回大量无关分录）。")
    non_cash_touched = [ts for ts in touched_subjects_out if not is_cash_code(ts["code"])]
    if non_cash_touched:
        ts0 = non_cash_touched[0]
        next_steps.append(
            f"命中分录最常落脚在科目「{ts0['code']} {ts0['path']}」（book_id={ts0['book_id']}, {ts0['year']} 年，"
            f"subject_id={ts0['subject_id']}，命中 {ts0['hit_entries']} 条分录），"
            f"可调用 get_account_ledger_line(book_id={ts0['book_id']}, subject_code='{ts0['code']}', "
            "from_period_code='earliest') 查看完整明细账或加 keyword 按摘要拆户。")
    if subjects_out:
        s0 = subjects_out[0]
        next_steps.append(
            f"科目命中「{s0['code']} {s0['path']}」（book_id={s0['book_id']}, {s0['year']} 年），"
            f"可调用 ledger_balance(book_id={s0['book_id']}, subject_ids=[{s0['subject_id']}]) 查看余额。")
    if fund_sources_out:
        f0 = fund_sources_out[0]
        next_steps.append(
            f"资金卡命中「{f0['name']}」（source_id={f0['source_id']}），"
            f"可调用 get_fund_line(source_id='{f0['source_id']}') 查看银行流水。")
    elif bank_hits_out:
        b0 = bank_hits_out[0]
        next_steps.append(
            f"银行流水命中 {bank_total} 条（最新在 {b0['source_id']}），"
            f"可调用 get_fund_line(source_id='{b0['source_id']}') 核对资金线。")
    if invoices_out:
        unvouchered = sum(1 for inv in invoices_out if not inv.get("voucher_id"))
        if unvouchered:
            next_steps.append(
                f"命中 {invoice_total} 张发票（预览中有 {unvouchered} 张尚未生成凭证，voucher_id=null）。")

    total_hits = (
        len(books_out) + subject_total + voucher_total
        + len(fund_sources_out) + bank_total + invoice_total
    )
    if total_hits == 0:
        if was_decomposed and len(clauses) > 1:
            # 按区分度（非楼栋变体优先、长度更长优先）推荐单独试探的高熵词
            retry_terms = sorted(
                (c.raw for c in clauses if len(c.variants) == 1),
                key=lambda s: (any("\u4e00" <= ch <= "\u9fff" for ch in s), len(s)),
                reverse=True,
            )
            if retry_terms:
                next_steps.append(
                    f"组合条件未命中，可改用区分度更高的单词重试："
                    + " 或 ".join(f"query={t!r}" for t in retry_terms[:2]) + "。")
        if archived_book_kw_matches:
            next_steps.append(
                f"活跃账套未命中 book_keyword，但有 {archived_book_kw_matches} 本已归档账套名称匹配；"
                "请传 include_archived=true 重试。")
        elif not explicit_scoped and not include_archived and skipped_archived:
            next_steps.append(
                f"活跃账套未命中，已跳过 {skipped_archived} 本归档账套；可传 include_archived=true 扩展到归档账套再查。")
        if year is not None or d_from or d_to:
            next_steps.append("当前限定了年度或日期范围，可去掉 year / 日期限制重新定位历史记录。")

    tc.count(total_hits)
    return envelope(
        GlobalSearchResult,
        caliber="global_search",
        notes=notes,
        query=query,
        tokens=tokens,
        searched_book_count=len(target_book_ids),
        skipped_archived_count=skipped_archived,
        scopes=active_scopes,
        auto_amount_matched=(
            money_str(abs(auto_amount)) if auto_amount is not None else None
        ),
        books=books_out,
        book_hits=book_hits_out,
        subject_total=subject_total,
        subjects=subjects_out,
        touched_subjects=touched_subjects_out,
        voucher_total=voucher_total,
        vouchers=vouchers_out,
        fund_sources=fund_sources_out,
        bank_total=bank_total,
        bank_hits=bank_hits_out,
        invoice_total=invoice_total,
        invoices=invoices_out,
        next_steps=next_steps,
    )


def register(server) -> None:
    """注册全局定位工具。"""
    add_readonly_tool(
        server, global_search, name="global_search", title="跨账套全局定位")


__all__ = ["global_search", "register"]
