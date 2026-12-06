"""MCP v2 科目表查询工具：find_subjects（单账套或跨活跃账套全路径检索、树导航与按需余额挂载）。"""
from typing import Annotated, Any, Optional

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import and_, exists as sa_exists, func, or_, select

from app.mcp.auth import accessible_books
from app.mcp.caliber import (
    CATEGORY_CN,
    SubjectCatalog,
    SubjectCatalogEntry,
    alt_path_prefix,
    clamp_page,
    clamp_page_size,
    clause_ilike_expr,
    decompose_search_clauses,
    find_period_by_code,
    get_subject_catalogs,
    known_years,
    money_str,
    normalize_subject_path,
    path_prefix_matches,
    path_prefix_sql_clause,
    resolve_year,
    split_keywords_with_overflow,
    subject_dict,
)
from app.mcp.errors import McpBadRequest
from app.mcp.schemas import FindSubjectsResult
from app.mcp.tools.base import (
    LooseText,
    OptionalBookRef,
    Page,
    PageSize,
    Period,
    Year,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    resolve_book,
)
from app.models import BookYear, Period as PeriodModel, Subject, UserBook, Voucher

_DIRECTION_ALIASES = {
    "借": "DEBIT", "借方": "DEBIT",
    "贷": "CREDIT", "贷方": "CREDIT",
}


def _normalize_category(value: Optional[str]) -> Optional[str]:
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
        "科目类别只能是 "
        + "、".join(f"{code}（{cn}）" for code, cn in CATEGORY_CN.items())
        + f"，收到 {raw!r}"
    )


def _normalize_direction(value: Optional[str]) -> Optional[str]:
    if value is None or value == "":
        return None
    raw = str(value).strip()
    upper = raw.upper()
    if upper in ("DEBIT", "CREDIT"):
        return upper
    if raw in _DIRECTION_ALIASES:
        return _DIRECTION_ALIASES[raw]
    raise McpBadRequest(f"科目方向只能是 DEBIT（借）或 CREDIT（贷），收到 {raw!r}")


def _attach_subject_balances(
    db,
    items: list[dict[str, Any]],
    window: list[Any],
    *,
    period: Optional[str],
) -> None:
    """按 (book_id, year) 批量用 LedgerEngine 挂载最新期末余额（只算本页返回科目）。"""
    if not items or not window:
        return
    from app.ledger.engine import LedgerEngine, display_side

    groups: dict[tuple[int, int], list[int]] = {}
    for idx, subj in enumerate(window):
        groups.setdefault((subj.book_id, subj.year), []).append(idx)

    periods_by_book: dict[int, list[Any]] = {}
    current_ord_by_book: dict[int, int] = {}
    if not period:
        for bid, _yr in groups:
            periods_by_book.setdefault(bid, [])
        if periods_by_book:
            for p in db.scalars(
                select(PeriodModel)
                .where(PeriodModel.book_id.in_(sorted(periods_by_book)))
                .order_by(PeriodModel.book_id, PeriodModel.ord)
            ).all():
                periods_by_book.setdefault(int(p.book_id), []).append(p)
            current_ord_by_book = {
                int(bid): int(ord_)
                for bid, ord_ in db.execute(
                    select(PeriodModel.book_id, func.max(PeriodModel.ord))
                    .join(Voucher, PeriodModel.id == Voucher.period_id)
                    .where(PeriodModel.book_id.in_(sorted(periods_by_book)))
                    .group_by(PeriodModel.book_id)
                ).all()
            }

    for (bid, yr), idxs in groups.items():
        if period:
            target_p = find_period_by_code(db, bid, period)
            if target_p.year != yr:
                raise McpBadRequest(
                    f"period（{target_p.code}，属 {target_p.year} 年）与科目表年度 {yr} 不一致；"
                    "请保持同年度，或省略 year 自动按 period 所在年度查科目表。"
                )
        else:
            year_periods = [p for p in periods_by_book.get(bid, []) if p.year == yr]
            if not year_periods:
                continue
            all_bid_periods = periods_by_book.get(bid) or []
            ord_ = current_ord_by_book.get(bid)
            cur = (
                next((p for p in all_bid_periods if p.ord == ord_), None)
                if ord_ is not None
                else (all_bid_periods[-1] if all_bid_periods else None)
            )
            target_p = cur if (cur is not None and cur.year == yr) else year_periods[-1]
        eng = LedgerEngine.for_ledger(db, bid, True)
        figures = eng.compute([window[idx].id for idx in idxs], target_p.ord)
        for i in idxs:
            s = window[i]
            figure = figures.get(s.id)
            if figure is None:
                continue
            side, closing = display_side(None, figure.closing)
            items[i]["balance_period"] = target_p.code
            items[i]["closing"] = money_str(closing)
            items[i]["side"] = side


_DESC_FIND_SUBJECTS = (
    "按年度查科目表（单账套或省略 book 跨全部活跃账套查找），每条带完整层级 path 与年度专属 id。"
    "keyword 模糊匹配编码+全路径（空格 AND，支持 '2#712' 混合标识）；exact_code 精确查单编码；"
    "code_prefix 默认父级优先（要末级传 only_leaf=true）；path_prefix/parent_code/max_level 按树下钻。"
    "同一编码在不同年度是两个 id，跨年查明细请优先传 code（subject_code）。"
    "include_balance=true 顺带算本页科目最新期末余额（closing 非负 + side 借/贷/平），跨账套同时给 by_book 命中分布。"
    "结果强制分页（page_size 上限 200），列表在 items[]。"
)


@mcp_tool(name="find_subjects", description=_DESC_FIND_SUBJECTS)
def find_subjects(
    ctx: Context,
    book: OptionalBookRef = None,
    year: Year = None,
    keyword: Annotated[LooseText, Field(description="编码/全路径模糊词（空格 AND，支持 '2#712'）")] = None,
    exact_code: Annotated[LooseText, Field(description="精确匹配单个科目编码")] = None,
    code_prefix: Annotated[LooseText, Field(description="编码前缀（未设 only_leaf 时父级优先）")] = None,
    path_prefix: Annotated[LooseText, Field(description="完整路径前缀/分支（分隔符 › / > —）")] = None,
    parent_code: Annotated[LooseText, Field(description="只查该父编码的直接下级")] = None,
    max_level: Annotated[Optional[int], Field(description="最大级次（≥1）")] = None,
    category: Annotated[Optional[str], Field(
        description="科目类别：ASSET/LIABILITY/EQUITY/COST/PROFIT 或中文（资产/负债/权益/成本/损益）",
    )] = None,
    direction: Annotated[Optional[str], Field(
        description="自然方向：DEBIT/CREDIT 或 借/贷",
    )] = None,
    only_leaf: Annotated[bool, Field(description="只看末级科目（默认 false）")] = False,
    active_only: Annotated[bool, Field(description="只看启用科目（默认 false）")] = False,
    include_archived: Annotated[bool, Field(description="跨账套模式下是否含归档账套（默认 false）")] = False,
    include_balance: Annotated[bool, Field(description="顺带返回本页科目最新期末余额（默认 false）")] = False,
    period: Period = None,
    page: Page = 1,
    page_size: PageSize = None,
) -> FindSubjectsResult:
    tc = current_tool_context(ctx)
    db = tc.db
    want_category = _normalize_category(category)
    want_direction = _normalize_direction(direction)
    clean_exact = exact_code.strip() if exact_code and exact_code.strip() else None
    clean_prefix = code_prefix.strip() if code_prefix and code_prefix.strip() else None
    clean_parent = parent_code.strip() if parent_code and parent_code.strip() else None
    clean_path_prefix = normalize_subject_path(path_prefix) or None
    alt_prefix = alt_path_prefix(path_prefix)
    alt_prefix_cf = alt_prefix.casefold() if alt_prefix else None
    if max_level is not None and int(max_level) < 1:
        raise McpBadRequest(f"max_level 必须是 ≥ 1 的整数，收到 {max_level!r}")
    kw_tokens, dropped_kw_tokens = split_keywords_with_overflow(keyword)
    kw_clauses, kw_decomposed = decompose_search_clauses(kw_tokens)
    kw_variants_cf = [tuple(v.casefold() for v in c.variants) for c in kw_clauses]
    clean_path_prefix_cf = clean_path_prefix.casefold() if clean_path_prefix else None
    max_lvl = int(max_level) if max_level is not None else None
    bfs_parent_first = bool(clean_prefix and not only_leaf and not clean_parent)

    def _filter_catalog(
        cat: SubjectCatalog,
        prefix_cf: Optional[str] = None,
    ) -> list[SubjectCatalogEntry]:
        active_prefix_cf = prefix_cf if prefix_cf is not None else clean_path_prefix_cf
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
                if not all(any((v in e.code_cf or v in e.path_cf) for v in vs) for vs in kw_variants_cf):
                    continue
            matched.append(e)
        return matched

    def _sql_other_year_filters(parent_scope_clause) -> list:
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

    if book is None:
        if not (
            clean_exact or clean_prefix or clean_parent or clean_path_prefix
            or kw_clauses or want_category or want_direction
        ):
            raise McpBadRequest(
                "不传 book 跨账套查科目时，至少需提供 keyword / exact_code / code_prefix / "
                "path_prefix / parent_code / category / direction 之一；查看单本账全表请传 book。"
            )
        if period:
            raise McpBadRequest("跨账套查科目不支持单账套 period；请省略 period 或指定 book")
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
            max_v_year = dict(db.execute(
                select(PeriodModel.book_id, func.max(PeriodModel.year))
                .where(
                    PeriodModel.book_id.in_(target_ids),
                    sa_exists(
                        select(1).where(
                            Voucher.book_id == PeriodModel.book_id,
                            Voucher.period_id == PeriodModel.id,
                        )
                    ),
                )
                .group_by(PeriodModel.book_id)
            ).all())
            target_pairs = [
                (b.id, int(max_v_year[b.id]) if max_v_year.get(b.id) is not None else int(b.start_year))
                for b in sorted(target_books, key=lambda x: x.id)
            ]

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
                    prefix_cf=alt_prefix_cf,
                ))
            alt_used = bool(all_matched)
        all_matched.sort(key=(lambda e: (e.book_id, e.level, e.code)) if bfs_parent_first else (lambda e: (e.book_id, e.code)))

        total = len(all_matched)
        window = all_matched[start:start + size]
        items = []
        for row in window:
            d = subject_dict(row, parent_code=row.parent_code, path=row.path)
            d["book_id"] = row.book_id
            d["book_name"] = book_map[row.book_id].name if row.book_id in book_map else ""
            items.append(d)

        if include_balance and items:
            _attach_subject_balances(db, items, window, period=None)

        by_book_counts: dict[int, int] = {}
        for entry in all_matched:
            bid = int(entry.book_id)
            by_book_counts[bid] = by_book_counts.get(bid, 0) + 1
        by_book = [
            {"book_id": bid, "book_name": book_map[bid].name if bid in book_map else "", "count": cnt}
            for bid, cnt in sorted(by_book_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]

        tc.count(total)
        notes = [
            f"跨 {len(target_ids)} 本" + ("账套" if include_archived else "活跃账套")
            + ("查各自当前年度" if year is None else f"查 {int(year)} 年")
            + f"，共命中 {total} 个科目。",
        ]
        if by_book:
            top = "、".join(f"{x['book_name'] or x['book_id']} {x['count']}" for x in by_book[:5])
            notes.append(f"分布（by_book）：{top}" + (" 等" if len(by_book) > 5 else "") + "；同名科目在不同账套可能不同义。")
        if alt_used:
            notes.append(f"path_prefix 已按空格分段匹配：{alt_prefix}。")
        if kw_decomposed:
            notes.append("混合标识已拆分匹配：" + " + ".join(c.label for c in kw_clauses) + "。")
        if dropped_kw_tokens:
            notes.append(f"keyword 超过 8 词上限，忽略：{'、'.join(dropped_kw_tokens)}。")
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

    resolved_book = resolve_book(tc, book)
    book_id = resolved_book.id
    target_period = find_period_by_code(db, book_id, period) if period else None
    if target_period is not None and year is not None and target_period.year != int(year):
        raise McpBadRequest(
            f"period（{target_period.code}，属 {target_period.year} 年）与 year={int(year)} 不同年度；"
            "请保持同年度或省略 year。"
        )
    resolved_year = (
        target_period.year if (year is None and target_period is not None)
        else resolve_year(db, resolved_book, year)
    )
    single_cat = get_subject_catalogs(db, [(book_id, resolved_year)]).get(
        (book_id, resolved_year), SubjectCatalog((), {}, {}, {})
    )
    matched = _filter_catalog(single_cat)
    alt_used = False
    if not matched and alt_prefix_cf:
        matched = _filter_catalog(single_cat, prefix_cf=alt_prefix_cf)
        alt_used = bool(matched)
    matched.sort(key=(lambda e: (e.level, e.code)) if bfs_parent_first else (lambda e: e.code))

    total = len(matched)
    window = matched[start:start + size]
    items = [subject_dict(row, parent_code=row.parent_code, path=row.path) for row in window]
    if include_balance and items:
        _attach_subject_balances(db, items, window, period=period)
    tc.count(total)

    notes: list[str] = []
    if alt_used:
        notes.append(f"path_prefix 已按空格分段匹配：{alt_prefix}。")
    if kw_decomposed:
        notes.append("混合标识已拆分匹配：" + " + ".join(c.label for c in kw_clauses) + "。")
    if dropped_kw_tokens:
        notes.append(f"keyword 超过 8 词上限，忽略：{'、'.join(dropped_kw_tokens)}。")

    probed_other_years: Optional[list[int]] = None
    if kw_clauses and not (clean_exact or clean_prefix or clean_parent) and total <= 20:
        other_years = sorted(
            int(y) for y in db.scalars(select(BookYear.year).where(BookYear.book_id == book_id)).all()
            if int(y) != resolved_year
        )
        probed_other_years = []
        if other_years:
            cats = get_subject_catalogs(db, [(book_id, y) for y in other_years])
            others = []
            for y in other_years:
                cat = cats.get((book_id, y))
                n = len(_filter_catalog(cat)) if cat is not None else 0
                if n:
                    others.append((y, n))
                    probed_other_years.append(y)
            if others:
                notes.append(
                    "其他年度同词命中："
                    + "、".join(f"{y}年 {c}个" for y, c in others)
                    + f"（本年 {resolved_year} 命中 {total} 个；科目跨年可能已改名）。"
                )

    hint = None
    if total == 0:
        if not single_cat.entries:
            notes.append(
                f"该账套 {resolved_year} 年暂无科目表；现有年度：{known_years(db, book_id) or '无'}。"
            )
        if probed_other_years is not None:
            other = probed_other_years
        else:
            other_scope = and_(Subject.book_id == book_id, Subject.year != resolved_year)
            other_conds = _sql_other_year_filters(other_scope)
            other = sorted(int(y) for y in db.scalars(select(Subject.year).where(other_scope, *other_conds).distinct()).all())
        if other:
            what = "编码" if (clean_exact or clean_prefix or clean_parent) else "关键字"
            hint = (
                f"{resolved_year} 年未命中，但该{what}存在于 {'、'.join(str(y) for y in other)} 年科目表，"
                "请显式传 year。"
            )
        elif clean_path_prefix:
            hint = "path_prefix 未命中：各段请用 › 分隔（如 '应付账款押金 › 云座2号'），或改用 keyword 空格多词 AND。"

    return envelope(
        FindSubjectsResult,
        caliber="subject",
        notes=notes,
        book_id=book_id,
        year=resolved_year,
        total=total,
        page=current_page,
        page_size=size,
        paging=paging_block(page=current_page, requested=page_size,
                            effective=size, returned=len(items), total=total),
        items=items,
        hint=hint,
    )


def register(server) -> None:
    add_readonly_tool(server, find_subjects, name="find_subjects", title="查找科目")


__all__ = ["_normalize_category", "_normalize_direction", "find_subjects", "register"]
