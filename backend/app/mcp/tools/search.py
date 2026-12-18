"""MCP 全局定位工具：跨账套、跨年度、跨实体的一站式只读搜索。

**这一块解决什么问题。**
真实用户提问往往语焉不详：「帮我查一下最近给张三付的 5 万块」「那个尾号 3756 的
卡最近进账是什么」「上个月美团的发票入账没」「物业费在哪个账套」。用户通常既不说 ``book``、也不说年度，甚至分不清关键词写在科目名、凭证摘要、银行
流水还是发票里。

如果让 agent 先调 ``list_books`` 再逐本账套、逐个年度循环试探，一次模糊提问
就会耗掉 10~20 轮模型往返，极易漏查或误报「没查到」。

**本模块的设计原则（与全仓口径保持一致）**：

1. **先定位、再下钻**：返回按「账套×年度」分组的凭证分布概览 ``book_hits[]``
   以及各维度 Top-N 预览（自带 ``book_id`` / ``year`` / ``subject_id`` /
   ``voucher_id`` / ``source_id`` / ``invoice_id``），不把跨账套金额混成一个
   未定义的集团总额。
2. **单条批量 SQL 下推**：全部权限收窄都在 SQL 层通过 ``book_id = ANY(...)``
   完成，不在 Python 里按账套循环查询；**归档不再是范围差异**（归档账套照常纳入，
   见 app/accounting/archive.py）。
3. **防呆容错**：
   * 支持空格多词 AND 分词（``"张三 租金"`` 拆成同时命中 ``张三`` 和 ``租金``）；
   * 凭证检索同时搜凭证号、备注、分录摘要 **以及科目编码/名称**；
   * 金额反查默认按**绝对值**匹配（兼容红字冲销负数），同时匹配单条分录、
     整张凭证合计、银行流水与发票价税合计；
   * 纯数字 ``query``（如 ``"12800"``）自动同步触发精确金额反查（OR 语义），
     同时仍按文本匹配编号/尾号。
4. **权限与安全闸门**：
   * 显式传入 ``book`` / ``books`` 时逐个先鉴权，任一无权整次 403；
   * 共享卡严格复用 ``sharedcard.cards_of`` 的显式授权与可见性判据；
   * 强制至少提供一个过滤条件（关键词 / 金额 / 账套关键词 / 日期），拒绝无条件扫全库。

**本模块刻意不写 ``from __future__ import annotations``**（与其它工具模块一致，
保证 MCP SDK 在装饰器命名空间里拿到真实类型对象）。
"""
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import and_, any_, case, column, exists, func, or_, select, union
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import aliased, selectinload

from app.accounting.vouchers import side_totals
from app.bankstatement.caliber import BANK_ACCOUNT_PREFIXES
from app.invoice import print_pages
from app.invoice.search import safe_numeric_text_expr
from app.invoice.service import counterparty as invoice_counterparty, effective_status as invoice_effective_status
from app.mcp.artifacts import link_base as artifact_link_base
from app.mcp.auth import accessible_books
from app.mcp.caliber import (
    CATEGORY_CN,
    SearchClause,
    build_subject_paths,
    clause_ilike_expr,
    clause_matches_text,
    current_period,
    decompose_search_clauses,
    expand_catalog_subtree,
    get_subject_catalogs,
    is_cash_code,
    iso,
    money_str,
    money_value,
    parse_date,
    parse_loose_amount,
    split_keywords,
    split_keywords_with_overflow,
)
from app.mcp.errors import (
    McpBadRequest,
    McpNotFoundError,
    McpNotSupportedError,
)
from app.mcp.schemas import GlobalSearchResult
from app.mcp.tools.base import (
    BookRefs,
    DateStr,
    LooseText,
    OptionalBookRef,
    Year,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    require_book,
    resolve_book,
    resolve_books,
)
from app.mcp.years import checked_year
from app.models import (
    BankStatement,
    BankStatementRow,
    Book,
    Entry,
    InvoiceBatch,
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
    "跨账套、跨年度、跨实体的一站式模糊定位入口（用户没说清账套/年度/来源时首选）。"
    "扫全部授权账套（**归档账套照常纳入，归档不再是范围差异**）；支持空格多词 AND、混合标识（如 '2#712'）联合匹配科目路径与摘要，"
    "纯数字 query 自动按绝对值同步反查金额；amount/min_amount/max_amount 按绝对值同时匹配分录、凭证合计、银行流水与发票。"
    "发票查询（scopes=['invoices'] 或全维度）支持按发票号/尾号、购销方名称/税号、项目名/规格、备注、开票人、来源文件名、凭证号及价税合计定位，"
    "每条命中直接返回是否已记账（recorded、recording_status 及关联凭证号/日期/期间）与发票原件图片链接（image_urls，分页票按页返回）。"
    "发票原件图片按原件给用户；只有用户明确提出打不开、格式不兼容、发不出来这类问题时，才转成对方能收的格式，"
    "否则不主动转换，也不向用户交代图片格式。"
    "返回 book_hits[]（账套×年度分布，不做集团合计）、touched_subjects[]（命中分录最常落脚的科目与 path）、"
    "books/subjects/vouchers/fund_sources/bank_hits/invoices 预览及可直接调用的 actions[]。"
    "注意：vouchers[].total_debit 是整张凭证合计，命中分录自身金额看 matched_debit/matched_credit。"
)

_INVOICE_UNRECORDED_LABELS: dict[str, str] = {
    "READY": "未记账（可生成凭证，待确认）",
    "PENDING": "未记账（待处理/存在异常）",
    "REJECTED": "未记账（已忽略）",
    "DISCARDED": "未记账（批次已作废）",
}


def _money_display(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        val = money_value(text)
    except (InvalidOperation, ArithmeticError, ValueError):
        return text
    return money_str(val) if val.is_finite() else text


def _parse_exact_iso_date(raw: str) -> Optional[date]:
    text = str(raw or "").strip()
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text)
        except ValueError:
            return None
    return None


def _money_opt(value: Any, name: str) -> Optional[Decimal]:
    if value in (None, ""):
        return None
    try:
        amount = abs(money_value(value))
    except (InvalidOperation, ArithmeticError, ValueError):
        raise McpBadRequest(f"{name} 不是合法金额：{value!r}") from None
    # Decimal 收 Infinity / NaN：条件恒不成立却静默回 0 命中，会被读成「没有这笔钱」。
    if not amount.is_finite():
        raise McpBadRequest(f"{name} 必须是有限金额，收到 {value!r}")
    return amount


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
    return func.abs(safe_numeric_text_expr(column_expr))


#: 单次凭证定位走内存轻投影合并 SQL 1/2/3 的上限（绝大多数精准查询远低于此值）。
#: touched_subjects 先按年度专属科目 id 取 limit×此倍数行，再按（账套, 编码）跨年合并后截回 limit。
_TOUCHED_FETCH_FACTOR = 5

#: 未超过此上限时 touched_subjects 按全量命中凭证精确统计；超过时按最近 _VOUCHER_IN_MEMORY_CAP 张采样并显式标注。
_VOUCHER_IN_MEMORY_CAP = 5000


#: 单个检索子句按科目 ID 枚举展开的上限（配合 PG ``= ANY(:sids)`` 单数组参数，
#: 可安全覆盖跨 25 本账数百个同类科目如「装修押金」而不退化为全表扫）。
_CLAUSE_SUBJECT_ENUM_CAP = 2000


def _year_date_bounds(year: int) -> Optional[tuple[date, date]]:
    """将整数年度转为可走日期索引的闭区间；越出 ``datetime.date`` 合法范围（1..9999）返回 ``None``。"""
    if year < 1 or year > 9999:
        return None
    return date(year, 1, 1), date(year, 12, 31)


def _clause_can_match_code(clause: SearchClause) -> bool:
    """科目编码仅含 ASCII 字符；含中文/非 ASCII 的子句不可能命中 Subject.code，省去多余 OR 让 GIN 索引直达 full_path。"""
    return any(v.isascii() for v in clause.variants)


def _subject_text_pred(subj_model, clause: SearchClause):
    """构造单子句匹配科目（code / full_path）的谓词：仅对纯 ASCII 变体匹配 Subject.code，
    避免对 ``2号`` / ``2栋`` / ``2座`` 生成不可能命中的 ``code ILIKE``。"""
    ascii_variants = tuple(v for v in clause.variants if v.isascii())
    path_pred = clause_ilike_expr(subj_model.full_path, clause)
    if not ascii_variants:
        return path_pred
    code_clause = SearchClause(raw=clause.raw, variants=ascii_variants, label=clause.label)
    return or_(clause_ilike_expr(subj_model.code, code_clause), path_pred)


def _search_subjects(
    db,
    book_ids: list[int],
    book_map: dict[int, Book],
    clauses: list[SearchClause],
    *,
    year: Optional[int],
    limit: int,
) -> tuple[int, list[dict[str, Any]]]:
    """跨账套、跨年度查科目：直查持久化列 ``Subject.full_path``（走 ``pg_trgm`` GIN 索引，零递归 CTE）。

    未指定 ``year`` 时按 ``(book_id, code)`` 取每本账每个编码命中的最新年度（``DISTINCT ON``）：
    既避免同编码历年副本挤满预览，也绝不在多账套下因 A 账最新年命中而静默丢弃 B 账的历史年度命中。
    """
    if not book_ids or not clauses:
        return 0, []

    clause_conds = [_subject_text_pred(Subject, c) for c in clauses]

    if year is not None:
        paired = db.execute(
            select(Subject, func.count().over().label("_total"))
            .where(Subject.book_id.in_(book_ids), Subject.year == int(year), *clause_conds)
            .order_by(Subject.year.desc(), Subject.level.asc(), Subject.book_id.asc(), Subject.code.asc())
            .limit(limit)
        ).all()
        if not paired:
            return 0, []
        total = int(paired[0][1] or 0)
        items = []
        for s, _t in paired:
            b = book_map.get(s.book_id)
            items.append({
                "book_id": s.book_id,
                "book_name": b.name if b else "",
                "subject_id": s.id,
                "year": s.year,
                "code": s.code,
                "name": s.name,
                "path": s.full_path or s.name or "",
                "category": s.category,
                "category_name": CATEGORY_CN.get(s.category or "", s.category),
                "direction": s.direction,
                "is_leaf": bool(s.is_leaf),
                "active": bool(s.active),
            })
        return total, items

    dedup_subq = (
        select(
            Subject.id.label("id"),
            Subject.book_id.label("book_id"),
            Subject.year.label("year"),
            Subject.code.label("code"),
            Subject.name.label("name"),
            Subject.full_path.label("full_path"),
            Subject.category.label("category"),
            Subject.direction.label("direction"),
            Subject.is_leaf.label("is_leaf"),
            Subject.active.label("active"),
            Subject.level.label("level"),
        )
        .distinct(Subject.book_id, Subject.code)
        .where(Subject.book_id.in_(book_ids), *clause_conds)
        .order_by(Subject.book_id.asc(), Subject.code.asc(), Subject.year.desc())
        .subquery("gs_subj_latest")
    )
    rows = db.execute(
        select(dedup_subq, func.count().over().label("_total"))
        .order_by(
            dedup_subq.c.year.desc(),
            dedup_subq.c.level.asc(),
            dedup_subq.c.book_id.asc(),
            dedup_subq.c.code.asc(),
        )
        .limit(limit)
    ).all()
    if not rows:
        return 0, []
    total = int(rows[0]._total or 0)
    items = []
    for r in rows:
        b = book_map.get(r.book_id)
        items.append({
            "book_id": r.book_id,
            "book_name": b.name if b else "",
            "subject_id": r.id,
            "year": r.year,
            "code": r.code,
            "name": r.name,
            "path": r.full_path or r.name or "",
            "category": r.category,
            "category_name": CATEGORY_CN.get(r.category or "", r.category),
            "direction": r.direction,
            "is_leaf": bool(r.is_leaf),
            "active": bool(r.active),
        })
    return total, items


def _resolve_single_clause_subject_ids(
    db,
    book_ids: list[int],
    clause: SearchClause,
    *,
    year: Optional[int],
) -> Optional[list[int]]:
    """探测单个检索子句命中的科目 id：
    * 命中 ≤ ``_CLAUSE_SUBJECT_ENUM_CAP`` 返回精确 id 列表；
    * 超过上限（如整栋楼/一级父科目）返回 ``None``，改由 SQL 层按主键查 ``Subject.full_path``。
    """
    scope_conds = [Subject.book_id == any_(book_ids)]
    if year is not None:
        scope_conds.append(Subject.year == int(year))

    text_pred = _subject_text_pred(Subject, clause)

    rows = db.execute(
        select(Subject.id, Subject.book_id, Subject.year, Subject.code, Subject.full_path, Subject.is_leaf)
        .where(*scope_conds, text_pred)
        .limit(_CLAUSE_SUBJECT_ENUM_CAP + 1)
    ).all()
    if not rows:
        return []
    if len(rows) > _CLAUSE_SUBJECT_ENUM_CAP:
        return None

    sids_acc: set[int] = set()
    code_only_parents: dict[tuple[int, int], list[int]] = {}
    variants_cf = tuple(v.casefold() for v in clause.variants)
    for sid, bid, yr, _code, full_path, is_leaf in rows:
        sid_i = int(sid)
        sids_acc.add(sid_i)
        if not is_leaf:
            path_cf = (full_path or "").casefold()
            if not any(v in path_cf for v in variants_cf):
                code_only_parents.setdefault((int(bid), int(yr)), []).append(sid_i)

    if code_only_parents:
        cats = get_subject_catalogs(db, code_only_parents.keys())
        for pair, roots in code_only_parents.items():
            cat = cats.get(pair)
            if cat is not None:
                sids_acc.update(expand_catalog_subtree(cat, roots))
    if len(sids_acc) > _CLAUSE_SUBJECT_ENUM_CAP:
        return None
    return sorted(sids_acc)


def _entry_clause_pred(e_model, clause: SearchClause, sids: Optional[list[int]], *, subj_model=None):
    """构造单条分录命中单个 ``SearchClause`` 的 SQL 谓词。

    * 传入已 JOIN 的 ``subj_model`` 时直接引用其列，避免在 ``WHERE`` / ``score`` / 窗口函数里
      反复触发 ``Subject`` 全表扫描 SubPlan；
    * 小/中集合 ``sids`` 使用 ``= ANY(:sids)`` 单数组参数。
    """
    if sids is None:
        if subj_model is not None:
            return or_(
                clause_ilike_expr(e_model.summary, clause),
                _subject_text_pred(subj_model, clause),
            )
        s_alias = aliased(Subject)
        return or_(
            clause_ilike_expr(e_model.summary, clause),
            exists(select(s_alias.id).where(
                s_alias.id == e_model.subject_id,
                _subject_text_pred(s_alias, clause),
            )),
        )
    if sids:
        return or_(
            clause_ilike_expr(e_model.summary, clause),
            e_model.subject_id == any_(sids),
        )
    return clause_ilike_expr(e_model.summary, clause)


def _voucher_amount_clause(book_ids: list[int], lo: Optional[Decimal],
                           hi: Optional[Decimal], *, year: Optional[int] = None,
                           date_from=None, date_to=None):
    """金额条件（按绝对值，单条分录 OR 整张凭证借方合计任一命中）。

    凭证合计子查询**必须带上年度 / 日期条件**：否则每次纯金额反查都会对这些
    账套全部年度的分录做一次全量分组聚合。
    """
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
    p_tot = aliased(Period)
    v_tot = aliased(Voucher)
    total_conds = [e_tot.book_id.in_(book_ids), e_tot.direction == "DEBIT"]
    if year is not None:
        total_conds.append(p_tot.year == int(year))
    if date_from is not None:
        total_conds.append(v_tot.voucher_date >= date_from)
    if date_to is not None:
        total_conds.append(v_tot.voucher_date <= date_to)
    tot_q = (
        select(e_tot.voucher_id)
        .join(p_tot, and_(p_tot.book_id == e_tot.book_id,
                          p_tot.ord == e_tot.period_ord))
        .join(v_tot, v_tot.id == e_tot.voucher_id)
        .where(*total_conds)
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
    explicit_lo: Optional[Decimal],
    explicit_hi: Optional[Decimal],
    auto_amount: Optional[Decimal],
    limit: int,
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], Optional[int]]:
    if not book_ids:
        return 0, [], [], [], None

    conds = [Voucher.book_id.in_(book_ids)]
    if year is not None:
        conds.append(Period.year == int(year))
    if date_from is not None:
        conds.append(Voucher.voucher_date >= date_from)
    if date_to is not None:
        conds.append(Voucher.voucher_date <= date_to)

    # 文本条件（支持多词 AND；每词可命中凭证号 / 备注 / 分录摘要 / 科目编码或全路径）。
    # 懒探测 + 选择性优先收窄：按区分度（单词无变体、含中文、词长更长优先）逐个尝试用最窄子句
    # 一次性收窄候选 voucher_id；一旦候选集已收窄到 ≤ 5000 张，其余子句直接按主键关联
    # Subject.full_path 判定，根本不必再扫描全库科目表。
    text_clause = None
    subject_ids_by_idx: dict[int, Optional[list[int]]] = {}
    narrowed_idx: Optional[int] = None
    if clauses and auto_amount is None:
        order_by_selectivity = sorted(
            range(len(clauses)),
            key=lambda i: (
                len(clauses[i].variants) > 1,
                not any("\u4e00" <= ch <= "\u9fff" for ch in clauses[i].raw),
                -len(clauses[i].raw),
            ),
        )
        for cand_idx in order_by_selectivity:
            best_clause = clauses[cand_idx]
            best_sids = _resolve_single_clause_subject_ids(db, book_ids, best_clause, year=year)
            subject_ids_by_idx[cand_idx] = best_sids
            if best_sids is None:
                continue
            # 3 路索引驱动 UNION（凭证头 UNION 分录摘要 ix_entry_summary_trgm UNION 分录科目 ix_entry_subject_voucher），
            # 彻底避免外层 OR 废掉 GIN/B-Tree 索引导致全表扫描 entry。
            v_branch = select(Voucher.id.label("vid")).where(*conds, or_(
                clause_ilike_expr(Voucher.voucher_no, best_clause),
                clause_ilike_expr(Voucher.remark, best_clause),
            ))
            if year is not None:
                v_branch = v_branch.join(Period, Period.id == Voucher.period_id)

            e_sum_branch = (
                select(Entry.voucher_id.label("vid"))
                .join(Voucher, Voucher.id == Entry.voucher_id)
                .where(
                    Entry.book_id == any_(book_ids),
                    clause_ilike_expr(Entry.summary, best_clause),
                    *conds,
                )
            )
            if year is not None:
                e_sum_branch = e_sum_branch.join(Period, Period.id == Voucher.period_id)

            branches = [v_branch, e_sum_branch]
            if best_sids:
                e_subj_branch = (
                    select(Entry.voucher_id.label("vid"))
                    .join(Voucher, Voucher.id == Entry.voucher_id)
                    .where(
                        Entry.book_id == any_(book_ids),
                        Entry.subject_id == any_(best_sids),
                        *conds,
                    )
                )
                if year is not None:
                    e_subj_branch = e_subj_branch.join(Period, Period.id == Voucher.period_id)
                branches.append(e_subj_branch)

            union_q = union(*branches).subquery("gs_narrow_u")
            cand_vids = sorted(
                int(x) for x in db.scalars(
                    select(union_q.c.vid).limit(_VOUCHER_IN_MEMORY_CAP + 1)
                ).all()
            )
            if not cand_vids:
                return 0, [], [], [], None
            if len(cand_vids) <= _VOUCHER_IN_MEMORY_CAP:
                conds.append(Voucher.id == any_(cand_vids))
                narrowed_idx = cand_idx
                break

    if clauses:
        # 若未能收窄候选集（如 auto_amount OR 模式或所有子句都很宽），补探测剩余子句；
        # 若已收窄候选集，未探测子句保持 None（直接按主键查 Subject.full_path，免扫全库科目）。
        if narrowed_idx is None:
            for idx, clause in enumerate(clauses):
                if idx not in subject_ids_by_idx:
                    subject_ids_by_idx[idx] = _resolve_single_clause_subject_ids(
                        db, book_ids, clause, year=year
                    )
        token_clauses = []
        for idx, clause in enumerate(clauses):
            if idx == narrowed_idx:
                continue
            e_alias = aliased(Entry)
            entry_pred = _entry_clause_pred(e_alias, clause, subject_ids_by_idx.get(idx))
            token_clauses.append(or_(
                clause_ilike_expr(Voucher.voucher_no, clause),
                clause_ilike_expr(Voucher.remark, clause),
                exists(select(e_alias.id).where(
                    e_alias.book_id == Voucher.book_id,
                    e_alias.voucher_id == Voucher.id,
                    entry_pred,
                )),
            ))
        if token_clauses:
            text_clause = and_(*token_clauses)

    # 显式金额是 AND；从纯数字 query 自动识别的金额与文本是 OR（兼顾编号与金额）
    if explicit_lo is not None or explicit_hi is not None:
        if text_clause is not None:
            conds.append(text_clause)
        conds.append(_voucher_amount_clause(
            book_ids, explicit_lo, explicit_hi,
            year=year, date_from=date_from, date_to=date_to))
    elif auto_amount is not None and text_clause is not None:
        conds.append(or_(
            text_clause,
            _voucher_amount_clause(
                book_ids, auto_amount, auto_amount,
                year=year, date_from=date_from, date_to=date_to),
        ))
    elif text_clause is not None:
        conds.append(text_clause)

    # 单次轻投影扫描（把原来重复跑 3 遍的 WHERE *conds 收敛为 1 遍）：
    # 命中 ≤ 5000 张时直接一次产出 book_hits、Top-N voucher_id 与 touched_subjects 的样本集；
    # 超过 5000 张时仅回退 SQL 聚合算精确 book_hits，仍复用 Top-N voucher_id 与最近 2000 张样本。
    matched_proj = db.execute(
        select(Voucher.id, Voucher.book_id, Period.year, Voucher.voucher_date)
        .join(Period, Period.id == Voucher.period_id)
        .where(*conds)
        .order_by(Voucher.voucher_date.desc(), Voucher.id.desc())
        .limit(_VOUCHER_IN_MEMORY_CAP + 1)
    ).all()

    if not matched_proj:
        return 0, [], [], [], None

    overflowed = len(matched_proj) > _VOUCHER_IN_MEMORY_CAP
    if overflowed:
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
    else:
        total = len(matched_proj)
        buckets: dict[tuple[int, int], list[Any]] = {}
        for _vid, bid, yr, vdate in matched_proj:
            key = (int(bid), int(yr))
            slot = buckets.get(key)
            if slot is None:
                buckets[key] = [1, vdate, vdate]
            else:
                slot[0] += 1
                if vdate < slot[1]:
                    slot[1] = vdate
                if vdate > slot[2]:
                    slot[2] = vdate
        sorted_buckets = sorted(
            buckets.items(),
            key=lambda kv: (-kv[1][0], -kv[0][1], kv[0][0]),
        )
        book_hits = []
        for (bid, yr), (cnt, mn, mx) in sorted_buckets:
            b = book_map.get(bid)
            book_hits.append({
                "book_id": bid,
                "book_name": b.name if b else "",
                "company_name": b.company_name if b else "",
                "year": yr,
                "vouchers": cnt,
                "earliest_date": iso(mn),
                "latest_date": iso(mx),
            })

    # 按主键回查 Top-N 凭证详情（走主键索引，不再重复扫描 *conds）
    top_vids = [int(row[0]) for row in matched_proj[:limit]]
    v_by_id = {
        v.id: v for v in db.scalars(
            select(Voucher)
            .where(Voucher.id.in_(top_vids))
            .options(selectinload(Voucher.entries))
        ).unique().all()
    }
    v_rows = [v_by_id[vid] for vid in top_vids if vid in v_by_id]

    # 聚合命中分录最常落脚的末级科目：直接用已命中的 voucher_id 集合走 ix_entry_voucher 索引，
    # 不再重跑整套 *conds 子查询，也不再 join voucher / period（年度直接取 Subject.year）。
    # 未溢出（≤ _VOUCHER_IN_MEMORY_CAP）时按全量命中凭证精确统计；仅真正溢出时按最新窗口采样并显式透出口径。
    touched_subjects: list[dict[str, Any]] = []
    if overflowed:
        sample_vids = [int(row[0]) for row in matched_proj[:_VOUCHER_IN_MEMORY_CAP]]
        touched_sample_count: Optional[int] = len(sample_vids) if total > len(sample_vids) else None
    else:
        sample_vids = [int(row[0]) for row in matched_proj]
        touched_sample_count = None
    has_explicit_amt = explicit_lo is not None or explicit_hi is not None
    amt_conds: list[Any] = []
    if explicit_lo is not None:
        amt_conds.append(func.abs(Entry.amount) >= explicit_lo)
    if explicit_hi is not None:
        amt_conds.append(func.abs(Entry.amount) <= explicit_hi)
    explicit_amt_expr = and_(*amt_conds) if amt_conds else None

    # 只要存在未枚举 subject_ids 的子句，就一次性 JOIN Subject 按主键取 full_path，
    # 彻底消除 WHERE + score + MAX(score) OVER 里的 3× Subject 全表扫描 SubPlan。
    need_subj_join = any(subject_ids_by_idx.get(idx) is None for idx in range(len(clauses)))
    e_hit_conds: list[Any] = [Entry.voucher_id == any_(sample_vids)]
    clause_exprs: list[Any] = [
        _entry_clause_pred(
            Entry, clause, subject_ids_by_idx.get(idx),
            subj_model=(Subject if need_subj_join else None),
        )
        for idx, clause in enumerate(clauses)
    ]

    score_terms: list[Any] = [case((expr, 1), else_=0) for expr in clause_exprs]
    if clauses:
        per_entry_or = list(clause_exprs)
        if auto_amount is not None:
            auto_expr = func.abs(Entry.amount) == auto_amount
            per_entry_or.append(auto_expr)
            score_terms.append(case((auto_expr, 1), else_=0))
        e_hit_conds.append(or_(*per_entry_or))
        if explicit_amt_expr is not None:
            score_terms.append(case((explicit_amt_expr, 1), else_=0))
    elif explicit_amt_expr is not None:
        e_hit_conds.append(explicit_amt_expr)

    if len(score_terms) > 1:
        entry_score = score_terms[0]
        for term in score_terms[1:]:
            entry_score = entry_score + term
        scored_stmt = select(
            Entry.book_id.label("book_id"),
            Entry.subject_id.label("subject_id"),
            Entry.id.label("entry_id"),
            Entry.voucher_id.label("voucher_id"),
            entry_score.label("score"),
            func.max(entry_score).over(partition_by=Entry.voucher_id).label("max_score"),
        )
        if need_subj_join:
            scored_stmt = scored_stmt.join(Subject, Subject.id == Entry.subject_id)
        scored_e = scored_stmt.where(*e_hit_conds).subquery("gs_scored_e")
        touched_rows = db.execute(
            select(
                scored_e.c.book_id,
                scored_e.c.subject_id,
                func.count(scored_e.c.entry_id).label("hit_entries"),
                func.count(func.distinct(scored_e.c.voucher_id)).label("hit_vouchers"),
            )
            .where(scored_e.c.score == scored_e.c.max_score)
            .group_by(scored_e.c.book_id, scored_e.c.subject_id)
            .order_by(
                func.count(scored_e.c.entry_id).desc(),
                func.count(func.distinct(scored_e.c.voucher_id)).desc(),
                scored_e.c.subject_id.asc(),
            )
            .limit(limit * _TOUCHED_FETCH_FACTOR)
        ).all()
    else:
        touched_stmt = select(
            Entry.book_id,
            Entry.subject_id,
            func.count(Entry.id).label("hit_entries"),
            func.count(func.distinct(Entry.voucher_id)).label("hit_vouchers"),
        )
        if need_subj_join:
            touched_stmt = touched_stmt.join(Subject, Subject.id == Entry.subject_id)
        touched_rows = db.execute(
            touched_stmt
            .where(*e_hit_conds)
            .group_by(Entry.book_id, Entry.subject_id)
            .order_by(
                func.count(Entry.id).desc(),
                func.count(func.distinct(Entry.voucher_id)).desc(),
                Entry.subject_id.asc(),
            )
            .limit(limit * _TOUCHED_FETCH_FACTOR)
        ).all()

    period_ids = {v.period_id for v in v_rows}
    period_map = {
        p.id: p for p in db.scalars(select(Period).where(Period.id.in_(period_ids))).all()
    } if period_ids else {}
    subj_ids = {e.subject_id for v in v_rows for e in v.entries}
    subj_ids.update(int(r[1]) for r in touched_rows if r[1] is not None)
    subj_map = {
        s.id: s for s in db.scalars(select(Subject).where(Subject.id.in_(subj_ids))).all()
    } if subj_ids else {}
    path_by_id = build_subject_paths(db, subj_map.values()) if subj_map else {}

    # **按（账套, 科目编码）跨年合并。** 科目 id 是年度专属的：同一个铺位科目
    # 每年都是一个新 id。按 id 计数会把「这个人五年都挂在 216-21 号铺」拆成
    # 每年一小份，反而输给某一年集中命中的旧铺位 —— 下一步建议于是指向错的科目。
    # 一张凭证只属一个年度，跨年相加的分录数与凭证数都是精确的。代表行取最新年度。
    merged: dict[tuple[int, str], dict[str, Any]] = {}
    for bid, sid, hit_e, hit_v in touched_rows:
        s = subj_map.get(int(sid))
        if s is None:
            continue
        key = (int(bid), str(s.code))
        slot = merged.get(key)
        if slot is None:
            merged[key] = slot = {"subject": s, "hit_entries": 0, "hit_vouchers": 0, "years": set()}
        elif int(s.year) > int(slot["subject"].year):
            slot["subject"] = s
        slot["hit_entries"] += int(hit_e or 0)
        slot["hit_vouchers"] += int(hit_v or 0)
        slot["years"].add(int(s.year))
    for (bid, _code), slot in merged.items():
        s = slot["subject"]
        b = book_map.get(bid)
        years = sorted(slot["years"])
        touched_subjects.append({
            "book_id": bid,
            "book_name": b.name if b else "",
            "year": int(s.year),
            "years": years,
            "subject_id": s.id,
            "code": s.code,
            "name": s.name,
            "path": path_by_id.get(int(s.id), s.name or ""),
            "category": s.category or "",
            "category_name": CATEGORY_CN.get(s.category or "", s.category or ""),
            "hit_entries": slot["hit_entries"],
            "hit_vouchers": slot["hit_vouchers"],
            # 采样口径要能程序化看见，别只写在 notes 里。
            "sampled": touched_sample_count is not None,
            "sample_vouchers": touched_sample_count,
        })
    touched_subjects.sort(
        key=lambda t: (-t["hit_entries"], -t["hit_vouchers"], -t["year"], t["subject_id"])
    )
    del touched_subjects[limit:]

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
        # 命中分录的借贷合计：**这张凭证里与查询条件对上的那些分录**。
        # 合并凭证（一张凭证里几十个租户）里 total_debit 是整张的几十万，
        # 不给这两个数，调用方只能把整张合计当成命中金额。
        matched_debit = Decimal("0")
        matched_credit = Decimal("0")
        if clauses or has_explicit_amt:
            scored_entries: list[tuple[int, bool, str, str, Any, str]] = []
            for e in entries:
                summ = (e.summary or "").strip()
                subj = subj_map.get(e.subject_id)
                subj_path = path_by_id.get(int(subj.id), subj.name or "") if subj else ""
                subj_label = f"{subj.code} {subj_path}" if subj else ""
                text_hits = 0
                summ_hit = False
                if clauses:
                    for c in clauses:
                        s_ok = bool(summ and clause_matches_text(summ, c))
                        p_ok = bool(subj_label and clause_matches_text(subj_label, c))
                        if s_ok:
                            summ_hit = True
                        if s_ok or p_ok:
                            text_hits += 1
                amt_hit = False
                if has_explicit_amt:
                    amt_abs = abs(e.amount)
                    ok_lo = explicit_lo is None or amt_abs >= explicit_lo
                    ok_hi = explicit_hi is None or amt_abs <= explicit_hi
                    amt_hit = ok_lo and ok_hi
                elif auto_amount is not None and abs(e.amount) == auto_amount:
                    amt_hit = True
                if clauses:
                    if text_hits == 0 and not (auto_amount is not None and amt_hit):
                        continue
                    score = text_hits + (1 if (has_explicit_amt and amt_hit) else 0)
                    if text_hits == 0 and auto_amount is not None and amt_hit:
                        score = 1
                else:
                    if not amt_hit:
                        continue
                    score = 1
                scored_entries.append(
                    (score, summ_hit, summ, subj_label, e.amount, e.direction))
            if scored_entries:
                best_score = max(item[0] for item in scored_entries)
                for score, summ_hit, summ, subj_label, _amt, _dir in scored_entries:
                    if score < best_score:
                        continue
                    if _dir == "CREDIT":
                        matched_credit += _amt
                    else:
                        matched_debit += _amt
                for score, summ_hit, summ, subj_label, _amt, _dir in scored_entries:
                    if score < best_score:
                        continue
                    if not summary_preview and summ_hit and summ:
                        summary_preview = summ
                    if subj_label and subj_label not in seen_subj:
                        seen_subj.add(subj_label)
                        matched_subjects.append(subj_label)
                if not summary_preview:
                    for _score, summ_hit, summ, _subj_label, _amt, _dir in scored_entries:
                        if summ_hit and summ:
                            summary_preview = summ
                            break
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
            "remark": v.remark or "",
            "summary_preview": summary_preview,
            "matched_subjects": matched_subjects[:8],
            "total_debit": money_str(debit),
            "matched_debit": money_str(matched_debit),
            "matched_credit": money_str(matched_credit),
            "entry_count": len(entries),
        })
    return total, book_hits, previews, touched_subjects, touched_sample_count


def _visible_shared_cards(tc, target_book_ids: set[int], *, filter_by_books: bool) -> list[dict]:
    """取当前用户可见的共享卡（复用 sharedcard.cards_of，与 get_book_overview 同源鉴权）。"""
    if not target_book_ids:
        return []
    try:
        from app.mcp.tools.sharedcard import cards_of

        # 只用卡与成员（按卡名/银行/账号/成员账套定位），不要「最近一份对账单」。
        cards = cards_of(tc, statements=False)
    except (McpNotFoundError, McpNotSupportedError):
        # 这两种才是「这个账号 / 这次部署没有共享卡」：空列表是事实。
        # 权限（403）、内部错误与超时不能吞 —— 吞掉就是「整片 bank 维度静默消失」。
        return []
    out = []
    for card in cards:
        members = [m for m in (card.get("members") or []) if m.get("enabled", True)]
        member_book_ids = {
            int(m["book_id"]) for m in members if m.get("book_id") is not None
        }
        if filter_by_books and not (member_book_ids & target_book_ids):
            continue
        # **没有任何启用成员的卡不参与检索**：它的账套范围是空的，
        # 放进来只会把无归属的流水塞进 bank_hits。
        if not filter_by_books and (not member_book_ids
                                    or not (member_book_ids & target_book_ids)):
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
            # 用 DISTINCT ON (book_id, code) 在 SQL 层直接取每本账每个 1002 末级科目的最新年度行，
            # 避免把历年重复科目 ORM 全量拉回 Python。
            acct_rows = db.execute(
                select(
                    Subject.id,
                    Subject.book_id,
                    Subject.code,
                    Subject.name,
                )
                .distinct(Subject.book_id, Subject.code)
                .where(
                    Subject.book_id.in_(book_ids),
                    Subject.is_leaf.is_(True),
                    Subject.active.is_(True),
                    or_(*[Subject.code.startswith(p) for p in BANK_ACCOUNT_PREFIXES]),
                )
                .order_by(Subject.book_id.asc(), Subject.code.asc(), Subject.year.desc())
            ).all()
            latest_acct: dict[tuple[int, str], tuple[int, str, str]] = {
                (int(bid), scode): (int(sid), scode, sname)
                for sid, bid, scode, sname in acct_rows
            }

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

            for (bid, scode), (subj_id, _code, subj_name) in latest_acct.items():
                if (bid, scode) in shared_member_pairs:
                    continue
                b = book_map.get(bid)
                bnames, anos, anames = meta_by_key.get((bid, scode), (set(), set(), set()))
                hay = " ".join([
                    b.name if b else "",
                    b.company_name if b else "",
                    scode or "",
                    subj_name or "",
                    " ".join(bnames),
                    " ".join(anos),
                    " ".join(anames),
                ])
                if all(clause_matches_text(hay, c) for c in clauses):
                    fund_sources.append({
                        "source_id": f"account:{bid}:{subj_id}",
                        "kind": "ACCOUNT",
                        "name": subj_name,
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

    year_bounds = _year_date_bounds(int(year)) if year is not None else None
    year_out_of_range = (year is not None and year_bounds is None)

    if book_ids and not year_out_of_range:
        b_conds = [BankStatementRow.book_id.in_(book_ids)]
        if year_bounds is not None:
            b_conds.append(BankStatementRow.tx_date >= year_bounds[0])
            b_conds.append(BankStatementRow.tx_date <= year_bounds[1])
        if date_from is not None:
            b_conds.append(BankStatementRow.tx_date >= date_from)
        if date_to is not None:
            b_conds.append(BankStatementRow.tx_date <= date_to)

        text_clause = None
        if clauses:
            # 先对小表 bank_statement 预匹配 statement_id，不命中时省略跨表列，让 PG 直接命中流水表 GIN 索引。
            stmt_meta_rows = db.execute(
                select(BankStatement.id, BankStatement.bank_name, BankStatement.account_no)
                .where(BankStatement.book_id == any_(book_ids))
            ).all()
            t_conds = []
            for clause in clauses:
                matched_stmt_ids = [
                    int(sid) for sid, bname, ano in stmt_meta_rows
                    if clause_matches_text(f"{bname or ''} {ano or ''}", clause)
                ]
                or_parts = [
                    clause_ilike_expr(BankStatementRow.summary, clause),
                    clause_ilike_expr(BankStatementRow.purpose, clause),
                    clause_ilike_expr(BankStatementRow.counterparty_name, clause),
                    clause_ilike_expr(BankStatementRow.counterparty_account, clause),
                ]
                if matched_stmt_ids:
                    or_parts.append(BankStatementRow.statement_id == any_(matched_stmt_ids))
                t_conds.append(or_(*or_parts))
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

        ord_rows = db.execute(
            select(
                BankStatementRow.book_id,
                BankStatementRow.tx_date,
                BankStatementRow.direction,
                BankStatementRow.amount,
                BankStatementRow.counterparty_name,
                BankStatementRow.summary,
                BankStatementRow.purpose,
                BankStatementRow.status,
                BankStatementRow.matched_voucher_id,
                BankStatement.account_subject_id,
                BankStatement.bank_name,
                BankStatement.account_no,
                func.count().over().label("_total"),
            )
            .join(BankStatement, BankStatement.id == BankStatementRow.statement_id)
            .where(*b_conds)
            .order_by(BankStatementRow.tx_date.desc().nullslast(), BankStatementRow.id.desc())
            .limit(limit)
        ).all()
        if ord_rows:
            total_bank += int(ord_rows[0][-1] or 0)
            for (
                book_id,
                tx_date,
                direction,
                amount,
                counterparty_name,
                summary,
                purpose,
                status,
                matched_voucher_id,
                subj_id,
                bname,
                ano,
                _total,
            ) in ord_rows:
                b = book_map.get(book_id)
                hits.append({
                    "source_id": f"account:{book_id}:{subj_id}",
                    "source_kind": "ACCOUNT",
                    "source_name": " ".join(x for x in (bname, ano) if x).strip(),
                    "book_id": book_id,
                    "book_name": b.name if b else "",
                    "card_id": None,
                    "tx_date": iso(tx_date),
                    "direction": direction or "UNKNOWN",
                    "amount": money_str(amount) if amount is not None else None,
                    "counterparty_name": counterparty_name or "",
                    "summary": (summary or purpose or "").strip(),
                    "status": status or "",
                    "matched_voucher_id": matched_voucher_id,
                })

    # 3) 共享卡银行流水检索（严格按本次扫描的 book_ids 收窄，绝不越界返回范围外/归档/无权账套的流水行）
    visible_card_map = {int(item["card"]["id"]): item["card"] for item in visible_cards}
    if visible_card_map and book_ids and not year_out_of_range:
        cids = sorted(visible_card_map.keys())
        sc_conds = [
            SharedCardStmt.card_id.in_(cids),
            SharedCardStmt.book_id.in_(book_ids),
            SharedCardRow.book_id.in_(book_ids),
        ]
        if year_bounds is not None:
            sc_conds.append(SharedCardRow.tx_date >= year_bounds[0])
            sc_conds.append(SharedCardRow.tx_date <= year_bounds[1])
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

        sc_rows = db.execute(
            select(
                SharedCardRow.book_id,
                SharedCardRow.tx_date,
                SharedCardRow.direction,
                SharedCardRow.amount,
                SharedCardRow.cp_name,
                SharedCardRow.summary,
                SharedCardRow.purpose,
                SharedCardStmt.card_id,
                func.count().over().label("_total"),
            )
            .join(SharedCardStmt, SharedCardStmt.id == SharedCardRow.stmt_id)
            .where(*sc_conds)
            .order_by(SharedCardRow.tx_date.desc().nullslast(), SharedCardRow.id.desc())
            .limit(limit)
        ).all()
        if sc_rows:
            total_bank += int(sc_rows[0][-1] or 0)
            for (
                book_id,
                tx_date,
                direction,
                amount,
                cp_name,
                summary,
                purpose,
                card_id,
                _total,
            ) in sc_rows:
                card = visible_card_map.get(int(card_id), {})
                b = book_map.get(book_id)
                hits.append({
                    "source_id": f"shared_card:{card_id}",
                    "source_kind": "SHARED_CARD",
                    "source_name": card.get("name") or card.get("bank_name") or f"共享卡#{card_id}",
                    "book_id": book_id,
                    "book_name": b.name if b else "",
                    "card_id": int(card_id),
                    "tx_date": iso(tx_date),
                    "direction": direction or "UNKNOWN",
                    "amount": money_str(amount) if amount is not None else None,
                    "counterparty_name": cp_name or "",
                    "summary": (summary or purpose or "").strip(),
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
    ctx: Optional[Context] = None,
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
        year_bounds = _year_date_bounds(int(year))
        if year_bounds is None:
            return 0, []
        conds.append(InvoiceRecord.issue_date >= year_bounds[0])
        conds.append(InvoiceRecord.issue_date <= year_bounds[1])
    if date_from is not None:
        conds.append(InvoiceRecord.issue_date >= date_from)
    if date_to is not None:
        conds.append(InvoiceRecord.issue_date <= date_to)

    v_join = aliased(Voucher)
    p_join = aliased(Period)
    b_join = aliased(InvoiceBatch)

    def _merged_item_clause(variants: tuple[str, ...]):
        lines = InvoiceRecord.payload["lines"]
        element = func.jsonb_array_elements(lines).table_valued(column("value", JSONB))
        line_ors = []
        for v in variants:
            like = f"%{v.strip()}%"
            line_ors.append(element.c.value["name"].astext.ilike(like))
            line_ors.append(element.c.value["display_name"].astext.ilike(like))
            line_ors.append(element.c.value["spec"].astext.ilike(like))
        return select(1).where(
            func.jsonb_typeof(lines) == "array",
            or_(*line_ors),
        ).exists()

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

    text_clause = None
    if clauses:
        meta_json = InvoiceRecord.payload["meta"]
        has_explicit_amt = explicit_lo is not None or explicit_hi is not None
        t_conds = []
        for clause in clauses:
            clause_ors: list[Any] = [
                clause_ilike_expr(InvoiceRecord.invoice_no, clause),
                clause_ilike_expr(meta_json["invoice_no"].astext, clause),
                clause_ilike_expr(meta_json["seller_name"].astext, clause),
                clause_ilike_expr(meta_json["buyer_name"].astext, clause),
                clause_ilike_expr(meta_json["seller_tax_id"].astext, clause),
                clause_ilike_expr(meta_json["buyer_tax_id"].astext, clause),
                clause_ilike_expr(meta_json["remark"].astext, clause),
                clause_ilike_expr(meta_json["issuer"].astext, clause),
                clause_ilike_expr(InvoiceRecord.payload["source_file"].astext, clause),
                clause_ilike_expr(b_join.filename, clause),
                _merged_item_clause(clause.variants),
                clause_ilike_expr(v_join.voucher_no, clause),
            ]
            # 多词自由查询中直接带金额（如「恒大物业 12800」）或开票日期（如「恒大物业 2026-06-04」）时精确匹配
            if auto_amount is None and not has_explicit_amt:
                tok_amt = parse_loose_amount(clause.raw)
                if tok_amt is not None:
                    tok_abs = abs(tok_amt)
                    clause_ors.append(_inv_amt(tok_abs, tok_abs))
            tok_date = _parse_exact_iso_date(clause.raw)
            if tok_date is not None:
                clause_ors.append(InvoiceRecord.issue_date == tok_date)
            t_conds.append(or_(*clause_ors))
        text_clause = and_(*t_conds)

    if explicit_lo is not None or explicit_hi is not None:
        if text_clause is not None:
            conds.append(text_clause)
        conds.append(_inv_amt(explicit_lo, explicit_hi))
    elif auto_amount is not None and text_clause is not None:
        conds.append(or_(text_clause, _inv_amt(auto_amount, auto_amount)))
    elif text_clause is not None:
        conds.append(text_clause)

    # 一次 LEFT JOIN 拿齐关联凭证（凭证号/日期/期间）与批次原件路径，避免 N+1。
    paired = db.execute(
        select(
            InvoiceRecord.id,
            InvoiceRecord.book_id,
            InvoiceRecord.batch_id,
            InvoiceRecord.page_index,
            InvoiceRecord.invoice_no,
            InvoiceRecord.issue_date,
            InvoiceRecord.invoice_type,
            InvoiceRecord.status,
            InvoiceRecord.payload["meta"],
            InvoiceRecord.payload["lines"],
            InvoiceRecord.payload["page_span"],
            v_join.id,
            v_join.voucher_no,
            v_join.voucher_date,
            p_join.year,
            p_join.month,
            b_join.file_path,
            func.count().over().label("_total"),
        )
        .outerjoin(
            v_join,
            and_(v_join.id == InvoiceRecord.voucher_id, v_join.book_id == InvoiceRecord.book_id),
        )
        .outerjoin(p_join, p_join.id == v_join.period_id)
        .outerjoin(
            b_join,
            and_(b_join.id == InvoiceRecord.batch_id, b_join.book_id == InvoiceRecord.book_id),
        )
        .where(*conds)
        .order_by(InvoiceRecord.issue_date.desc().nullslast(), InvoiceRecord.id.desc())
        .limit(limit)
    ).all()
    if not paired:
        return 0, []
    total = int(paired[0][-1] or 0)

    pdf_cache: dict[int, Optional[tuple[str, int]]] = {}
    resolved_link_base: Optional[str] = None
    items: list[dict[str, Any]] = []
    for (
        record_id,
        record_book_id,
        record_batch_id,
        record_page_index,
        record_invoice_no,
        record_issue_date,
        record_invoice_type,
        record_status,
        payload_meta,
        payload_lines,
        payload_page_span,
        v_id,
        v_no,
        v_date,
        p_year,
        p_month,
        batch_file_path,
        _t,
    ) in paired:
        meta = payload_meta if isinstance(payload_meta, dict) else {}
        lines = payload_lines if isinstance(payload_lines, list) else []
        item_names: list[str] = []
        for ln in lines:
            if isinstance(ln, dict):
                cand = str(ln.get("display_name") or ln.get("name") or "").strip()
                if cand:
                    item_names.append(cand)
        item_preview = item_names[0] if item_names else ""

        has_voucher = v_id is not None
        eff_status = invoice_effective_status(record_status or "", v_id)
        recording_status = (
            "已记账"
            if has_voucher
            else _INVOICE_UNRECORDED_LABELS.get(eff_status, "未记账")
        )
        if has_voucher and p_year is not None and p_month is not None:
            period_code = f"{int(p_year)}-{int(p_month):02d}"
        elif has_voucher and v_date is not None:
            period_code = v_date.strftime("%Y-%m")
        else:
            period_code = ""

        try:
            page_span = max(1, int(payload_page_span or 1))
        except (TypeError, ValueError):
            page_span = 1

        image_urls: list[str] = []
        if batch_file_path:
            if record_batch_id not in pdf_cache:
                pdf_cache[record_batch_id] = print_pages.batch_pdf_info(batch_file_path)
            pdf_info = pdf_cache[record_batch_id]
            if pdf_info is not None:
                digest, total_pages = pdf_info
                start_page = max(0, int(record_page_index or 0))
                for page_idx in range(start_page, min(start_page + page_span, total_pages)):
                    raw_url = print_pages.page_url(record_batch_id, page_idx, digest)
                    if raw_url.startswith("/"):
                        if resolved_link_base is None:
                            resolved_link_base = artifact_link_base(ctx)
                        image_urls.append(
                            f"{resolved_link_base}{raw_url}" if resolved_link_base else raw_url
                        )
                    else:
                        image_urls.append(raw_url)

        buyer_name = str(meta.get("buyer_name") or "").strip()
        seller_name = str(meta.get("seller_name") or "").strip()
        cp = invoice_counterparty(meta, record_invoice_type) or seller_name or buyer_name
        b = book_map.get(record_book_id)
        items.append({
            "invoice_id": record_id,
            "book_id": record_book_id,
            "book_name": b.name if b else "",
            "company_name": (b.company_name or "") if b else "",
            "invoice_no": record_invoice_no or str(meta.get("invoice_no") or "").strip(),
            "issue_date": iso(record_issue_date) or str(meta.get("issue_date") or "").strip(),
            "invoice_type": record_invoice_type or "UNKNOWN",
            "status": eff_status,
            "recorded": has_voucher,
            "recording_status": recording_status,
            "counterparty": cp,
            "buyer_name": buyer_name,
            "seller_name": seller_name,
            "total_excl_tax": _money_display(meta.get("total_excl_tax")),
            "total_tax": _money_display(meta.get("total_tax")),
            "total_incl_tax": _money_display(meta.get("total_incl_tax")),
            "voucher_id": int(v_id) if has_voucher else None,
            "voucher_no": (v_no or "") if has_voucher else "",
            "voucher_date": (iso(v_date) or "") if has_voucher else "",
            "period_code": period_code,
            "item_preview": item_preview,
            "items": item_names,
            "remark": str(meta.get("remark") or "").strip(),
            "page_span": page_span,
            "image_urls": image_urls,
        })
    return total, items


@mcp_tool(name="global_search", description=_DESC_GLOBAL_SEARCH)
def global_search(
    ctx: Context,
    query: Annotated[LooseText, Field(description="自由搜索词（空格 AND，支持 '2#712'；纯数字自动反查金额）")] = None,
    amount: Annotated[Optional[Union[str, Decimal]], Field(description="精确金额反查（绝对值，兼容红字）")] = None,
    min_amount: Annotated[Optional[Union[str, Decimal]], Field(description="金额下界（绝对值，与 amount 互斥）")] = None,
    max_amount: Annotated[Optional[Union[str, Decimal]], Field(description="金额上界（绝对值，与 amount 互斥）")] = None,
    book: OptionalBookRef = None,
    books: BookRefs = None,
    book_keyword: Annotated[LooseText, Field(description="按账套名/公司名/别名模糊收窄范围")] = None,
    year: Year = None,
    from_date: DateStr = None,
    to_date: DateStr = None,
    scopes: Annotated[Optional[list[str]], Field(description="扫描维度：books/subjects/vouchers/bank/invoices")] = None,
    limit: Annotated[int, Field(description=f"每维度预览条数（默认 10，上限 {MAX_GLOBAL_LIMIT}）")] = 10,
) -> GlobalSearchResult:
    """跨账套、跨年度、跨实体的一站式模糊定位。"""
    tc = current_tool_context(ctx)
    db = tc.db
    year = checked_year(year) if year is not None else None

    date_from = from_date
    date_to = to_date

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
        raise McpBadRequest(f"from_date（{d_from.isoformat()}）晚于 to_date（{d_to.isoformat()}）")

    # 强制至少有一个过滤条件，防止无条件拉空全库
    if not (tokens or has_explicit_amount or book_tokens or d_from or d_to or year is not None):
        raise McpBadRequest(
            "global_search 至少需要提供 query、amount、金额区间、book_keyword、year 或日期范围之一；"
            "若只需列出所有账套，请直接调用 list_books。")

    active_scopes = _normalize_scopes(
        scopes, has_text=bool(tokens), has_amount=has_explicit_amount
    )
    eff_limit = max(1, min(int(limit or 10), MAX_GLOBAL_LIMIT))

    # 权限与账套范围解析（支持 ID 或账套名/关键词，单次查库绝不泄露无权账套）
    explicit_books: list[Book] = []
    seen_explicit: set[int] = set()
    if book is not None:
        rb = resolve_book(tc, book)
        seen_explicit.add(rb.id)
        explicit_books.append(rb)
    if books is not None:
        if not books:
            raise McpBadRequest("books 不要传空数组；不限定账套请省略该参数")
        for rb in resolve_books(tc, books):
            if rb.id not in seen_explicit:
                seen_explicit.add(rb.id)
                explicit_books.append(rb)

    explicit_scoped = bool(explicit_books)
    # **不再按归档过滤**（领导明确要求）：归档账套与普通账套一模一样，
    # 跨账套扫描时一律纳入。
    all_auth_rows = accessible_books(db, tc.principal)

    if explicit_scoped:
        role_by_id = {b.id: role for b, role in all_auth_rows}
        target_pairs = [(b, role_by_id.get(b.id, "")) for b in explicit_books]
    else:
        target_pairs = list(all_auth_rows)

    if book_tokens:
        target_pairs = [(b, role) for b, role in target_pairs if _book_matches_tokens(b, book_tokens)]

    target_book_ids = [b.id for b, _role in target_pairs]
    book_map = {b.id: b for b, _role in target_pairs}
    role_map = {b.id: role for b, role in target_pairs}

    notes: list[str] = []
    if explicit_scoped:
        notes.append(f"本次限定扫描 {len(target_book_ids)} 本指定账套。")
    else:
        notes.append(
            f"本次跨全账套扫描了 {len(target_book_ids)} 本有权限的账套。"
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
                "start_year": b.start_year,
            })

    subject_total, subjects_out = (
        _search_subjects(db, target_book_ids, book_map, clauses, year=year, limit=eff_limit)
        if "subjects" in active_scopes else (0, [])
    )

    voucher_total, book_hits_out, vouchers_out, touched_subjects_out, touched_sample_count = (
        _search_vouchers_global(
            db, target_book_ids, book_map, clauses,
            year=year, date_from=d_from, date_to=d_to,
            explicit_lo=explicit_lo, explicit_hi=explicit_hi,
            auto_amount=abs(auto_amount) if auto_amount is not None else None,
            limit=eff_limit,
        )
        if "vouchers" in active_scopes else (0, [], [], [], None)
    )
    if touched_sample_count is not None:
        notes.append(
            f"命中凭证共 {voucher_total} 张，touched_subjects 仅基于最新 {touched_sample_count} 张"
            "命中凭证采样统计（非全量精确计数，更早年份出现的科目可能未计入；"
            "每项标有 sampled=true）；"
            "如需精确全量分布，请加 year / 日期范围或更窄关键词收敛。"
        )
    if (d_from is not None or d_to is not None) and "subjects" in active_scopes:
        notes.append(
            "subjects[] 只按**年度**统计，不随 from_date / to_date 收窄 —— "
            "带日期的查询里它仍可能包含区间外的命中。")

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
            ctx=ctx,
            year=year, date_from=d_from, date_to=d_to,
            explicit_lo=explicit_lo, explicit_hi=explicit_hi,
            auto_amount=abs(auto_amount) if auto_amount is not None else None,
            limit=eff_limit,
        )
        if "invoices" in active_scopes else (0, [])
    )

    # 若命中账套配置了账套口径备忘，主动提示给 agent（最多 3 本，避免冗长）
    seen_note_books: set[int] = set()
    for bid in (
        [h["book_id"] for h in book_hits_out]
        + [b["book_id"] for b in books_out]
        + [t["book_id"] for t in touched_subjects_out]
        + [s["book_id"] for s in subjects_out]
        + [i["book_id"] for i in invoices_out]
    ):
        if bid in seen_note_books or len(seen_note_books) >= 3:
            continue
        b_obj = book_map.get(bid)
        b_notes = (getattr(b_obj, "accounting_notes", "") or "").strip() if b_obj else ""
        if b_notes:
            seen_note_books.add(bid)
            notes.append(f"账套「{b_obj.name}」（book_id={bid}）口径备忘：{b_notes}")

    # 生成精查下一步建议
    next_steps: list[str] = []
    actions: list[dict[str, Any]] = []

    def scoped_args(target_book_id: Optional[int] = None,
                    target_year: Optional[int] = None) -> dict[str, Any]:
        """**原样重放**本次的查询条件（只把范围收敛到一本账 / 一年）。

        收敛动作不重新解释条件：``query`` 还是 ``query``、金额还是金额。
        ``global_search`` 的语义（科目全路径、纯数字文本 OR 金额、单条分录
        OR 凭证合计）只在这个工具里成立，翻译成 ``search_vouchers`` 的参数
        只会得到一个**悄悄变窄**的结果 —— 那比不给动作更糟。
        """
        args: dict[str, Any] = {}
        if scopes is not None:
            args["scopes"] = list(active_scopes)
        if target_book_id is not None:
            args["book"] = int(target_book_id)
        if target_year is not None:
            args["year"] = int(target_year)
        if query:
            args["query"] = query
        if amt_exact is not None:
            args["amount"] = money_str(amt_exact)
        if amt_min is not None:
            args["min_amount"] = money_str(amt_min)
        if amt_max is not None:
            args["max_amount"] = money_str(amt_max)
        if d_from is not None:
            args["from_date"] = d_from.isoformat()
        if d_to is not None:
            args["to_date"] = d_to.isoformat()
        return args

    def add_preview_actions(hit) -> None:
        args = {"book": hit["book_id"], "year": hit["year"],
                "voucher_ids": [hit["voucher_id"]], "include_entries": True}
        actions.append({
            "tool": "search_vouchers",
            "arguments": args,
            "description": "仅精查这一张预览凭证；它不继承本次的其他过滤条件",
        })

    if voucher_total > 0:
        for hit in book_hits_out[:3]:
            actions.append({
                "tool": "global_search",
                "arguments": scoped_args(hit["book_id"], hit["year"]),
                "description": (
                    f"原样重放本次全部条件，只把范围收敛到「{hit['book_name']}」"
                    f"{hit['year']} 年（{hit['vouchers']} 张命中）"),
            })
    for hit in vouchers_out[:2]:
        add_preview_actions(hit)
    if book_hits_out:
        top = book_hits_out[0]
        cond = f"query={query!r}" if query else "本次的金额/日期条件"
        if (amt_exact is not None or amt_min is not None or amt_max is not None):
            cond += " 与金额条件"
        next_steps.append(
            f"凭证命中最多在「{top['book_name']}」（book_id={top['book_id']}, {top['year']} 年，"
            f"{top['vouchers']} 张），用 actions[] 里的 global_search 收敛动作原样重放 {cond}（只收窄到这本账这一年）；"
            "要逐条分录就用 actions[] 里按 voucher_id 精查预览凭证的 search_vouchers"
            "（include_entries=true）—— 它返回整张凭证的全部分录，复合凭证可能很长，"
            "按需再按科目收窄。")
    non_cash_touched = [ts for ts in touched_subjects_out if not is_cash_code(ts["code"])]
    if non_cash_touched:
        ts0 = non_cash_touched[0]
        hit_desc = (
            f"在最新 {touched_sample_count} 张采样凭证中命中 {ts0['hit_entries']} 条分录"
            if touched_sample_count is not None
            else f"命中 {ts0['hit_entries']} 条分录"
        )
        next_steps.append(
            f"命中分录最常落脚在科目「{ts0['code']} {ts0['path']}」（book={ts0['book_id']}, {ts0['year']} 年，"
            f"subject_id={ts0['subject_id']}，{hit_desc}），"
            f"可调用 query_ledger_detail(book={ts0['book_id']}, subject_code='{ts0['code']}', "
            "from_period='earliest') 查看完整明细账或加 keyword 按摘要拆户。")
    last_period: dict[tuple[int, int], str] = {}
    need_period_books = sorted({
        *(s["book_id"] for s in subjects_out[:1]),
        *(t["book_id"] for t in touched_subjects_out[:1]),
    })
    if need_period_books:
        last_period = {
            (int(bid), int(yr)): f"{int(yr)}-{int(month):02d}"
            for bid, yr, month in db.execute(
                select(Period.book_id, Period.year, func.max(Period.month))
                .where(Period.book_id == any_(need_period_books))
                .group_by(Period.book_id, Period.year)
            ).all()
        }

    if subjects_out:
        s0 = subjects_out[0]
        s0_period = last_period.get((s0["book_id"], s0["year"]))
        next_steps.append(
            f"科目命中「{s0['code']} {s0['path']}」（book={s0['book_id']}, {s0['year']} 年），"
            + (f"可调用 ledger_balance(book={s0['book_id']}, subject_ids=[{s0['subject_id']}], "
               f"period='{s0_period}') 查看该年度最后一期余额。"
               if s0_period else
               f"该账套 {s0['year']} 年还没有会计期间，暂无余额可查。"))
        if s0_period:
            actions.append({
                "tool": "ledger_balance",
                "arguments": {
                    "book": s0["book_id"],
                    "subject_ids": [s0["subject_id"]],
                    "period": s0_period,
                },
                "description": f"{s0['year']} 年度最后一期的余额，不沿用当前在记年度",
            })
    if touched_subjects_out:
        t0 = touched_subjects_out[0]
        t0_bid = int(t0["book_id"])
        t0_period = last_period.get((t0_bid, t0["year"]))
        cur_p = current_period(db, t0_bid)
        exists_in_cur = cur_p is not None and (
            int(t0["year"]) == cur_p.year
            or db.scalar(
                select(Subject.id).where(
                    Subject.book_id == t0_bid,
                    Subject.year == cur_p.year,
                    Subject.code == t0["code"],
                    Subject.is_leaf.is_(True),
                ).limit(1)
            ) is not None
        )
        if exists_in_cur or t0_period:
            q_args: dict[str, Any] = {
                "book": t0_bid,
                "subject_code": t0["code"],
                "from_period": "earliest",
            }
            if not exists_in_cur and t0_period:
                # 该科目仅存在于历史年度、当前年度科目表已无此编码，须显式指定截止期间避免查不到
                q_args["period"] = t0_period
                scope_label = f"截至 {t0_period}（该科目最后存在年度）的完整明细账"
            else:
                scope_label = "完整明细账"
            if query and str(query).strip() and auto_amount is None:
                q_args["keyword"] = str(query).strip()
                desc = f"跨年查看 {t0['code']} {scope_label}并按「{q_args['keyword']}」拆户核对"
            else:
                desc = f"跨年查看 {t0['code']} 的{scope_label}"
            actions.append({
                "tool": "query_ledger_detail",
                "arguments": q_args,
                "description": desc,
            })
    if fund_sources_out:
        f0 = fund_sources_out[0]
        next_steps.append(
            f"资金卡命中「{f0['name']}」（source={f0['source_id']}），"
            f"可调用 get_fund_line(source='{f0['source_id']}') 查看银行流水或传 side='both' 对比双侧。")
    elif bank_hits_out:
        b0 = bank_hits_out[0]
        next_steps.append(
            f"银行流水命中 {bank_total} 条（最新在 {b0['source_id']}），"
            f"可调用 get_fund_line(source='{b0['source_id']}') 核对资金线。")
    if invoices_out:
        recorded_cnt = sum(1 for inv in invoices_out if inv.get("recorded"))
        unvouchered = len(invoices_out) - recorded_cnt
        if recorded_cnt and unvouchered:
            next_steps.append(
                f"命中 {invoice_total} 张发票（预览中 {recorded_cnt} 张已记账、{unvouchered} 张未记账）；"
                "已记账发票可按 voucher_id 调 search_vouchers 查分录，原件图片见 image_urls。")
        elif recorded_cnt:
            next_steps.append(
                f"命中 {invoice_total} 张发票（预览中 {recorded_cnt} 张均已记账）；"
                "可按 voucher_id 调 search_vouchers 查分录，原件图片见 image_urls。")
        else:
            next_steps.append(
                f"命中 {invoice_total} 张发票（预览中 {unvouchered} 张尚未生成凭证，recorded=false）；"
                "原件图片见 image_urls。")
        seen_preview_vids = {hit["voucher_id"] for hit in vouchers_out[:2]}
        added_inv_actions = 0
        for inv in invoices_out:
            vid = inv.get("voucher_id")
            if not vid or vid in seen_preview_vids or added_inv_actions >= 2:
                continue
            v_year = None
            pc = inv.get("period_code") or ""
            vdt = inv.get("voucher_date") or ""
            if len(pc) >= 4 and pc[:4].isdigit():
                v_year = int(pc[:4])
            elif len(vdt) >= 4 and vdt[:4].isdigit():
                v_year = int(vdt[:4])
            if v_year is None:
                continue
            seen_preview_vids.add(vid)
            added_inv_actions += 1
            inv_label = inv.get("invoice_no") or f"#{inv['invoice_id']}"
            actions.append({
                "tool": "search_vouchers",
                "arguments": {
                    "book": inv["book_id"],
                    "year": v_year,
                    "voucher_ids": [vid],
                    "include_entries": True,
                },
                "description": f"精查发票 {inv_label} 对应的已记账凭证 {inv.get('voucher_no') or vid}",
            })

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
                    "组合条件未命中，可改用区分度更高的单词重试："
                    + " 或 ".join(f"query={t!r}" for t in retry_terms[:2]) + "。")
        # 归档不再造成范围差异，因此没有「补查归档账套」这一步。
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
        actions=actions,
    )


def register(server) -> None:
    """注册全局定位工具。"""
    add_readonly_tool(
        server, global_search, name="global_search", title="跨账套全局定位")


__all__ = ["global_search", "register"]
