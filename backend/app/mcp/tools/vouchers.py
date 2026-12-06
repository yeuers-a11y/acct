"""MCP v2 凭证检索与透视分组工具：search_vouchers。"""
from calendar import monthrange
from datetime import date
from decimal import Decimal
import time
from typing import Annotated, Any, Iterable, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import String, and_, any_, case, cast, desc, func, literal, not_, or_, select, true, tuple_
from sqlalchemy.orm import selectinload

from app.accounting.organize import (
    carry_forward_clause,
    is_carry_forward,
)
from app.accounting.vouchers import (
    keyword_entry_exists,
    side_totals,
    split_keyword_tokens,
    version_token,
    voucher_selection,
)
from app.accounting.years import subjects_of
from app.core.config import settings
from app.core.voucher_no import seq_expr
from app.ledger.engine import display_side
from app.mcp.auth import accessible_books
from app.mcp.caliber import (
    CATEGORY_CN,
    all_periods,
    build_subject_paths,
    build_subject_paths_from_loaded,
    cash_flow_kind_of,
    check_enum,
    check_range,
    clamp_page,
    clamp_page_size,
    clause_ilike_expr,
    clause_matches_text,
    decompose_search_clauses,
    find_period_by_code,
    get_subject_catalogs,
    is_cash_code,
    iso,
    match_keyword,
    money_str,
    money_value,
    months_between,
    parse_date,
    resolve_year,
    split_keywords,
    split_keywords_with_overflow,
    subject_dict,
)
from app.mcp.coverage import coverage_note, voucher_coverage
from app.mcp.errors import McpBadRequest, McpNotFoundError
from app.mcp.schemas import SearchVouchersResult
from app.mcp.tools._detail_common import (
    MAX_SUBJECTS,
    MERGE_FETCH_LIMIT,
    _ZERO,
    _cross_year_subject_error,
    _leaf_ids,
    _max_merge_vouchers,
    _max_subjects,
    _money_param,
    _period_map,
    _subject_map,
    _subject_ref,
)
from app.mcp.tools.base import (
    BookRef,
    DateStr,
    LooseText,
    Page,
    Year,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    resolve_book,
)
from app.models import BankStatementRow, Entry, Period, Subject, UserBook, Voucher

_DESC_SEARCH = (
    "检索凭证并支持 5 维透视聚合（group_by=summary/subject/period/counterparty/direction），统一纳入全部凭证。"
    "status 仅表示是否锁定（POSTED 已锁定不可直接改删，改删前需解锁并带 version 乐观锁）。"
    "keyword 只搜凭证号/备注/摘要（不搜科目名）；按科目名用 subject_keyword（子串匹配）；拿不准用 any_keyword。"
    "min_amount/max_amount 筛单条分录金额（match_abs_amount=true 含红字），整张凭证合计反查用 voucher_total_min/max。"
    "默认查单年（跨年传 years 或 all_years=true）；0 命中时自动在 hints[] 给出跨年/跨账套/银行流水线索。"
    "付款判断：分录 counterparty_cash=true（对方 1001/1002/1012）为已付款，对方负债类仅计提，"
    "对方损益/权益类为内部抵消或结转不动钱；付款金额按整张凭证该科目分录合计。"
    "大复合凭证查明细请传 include_entries=true + entries_filter='match_only'（看 matched_tokens 判断分录命中）。"
    "exclude_carry_forward 默认 false（含结转，与 query_ledger_detail prefix 模式相反），统计损益请显式传 true。"
    "列表在 items[]（含 voucher_no / version / total_debit / total_credit），total 为凭证张数，分页看 paging。"
)



def _counterparty_cash(entry: Entry, entries, subjects) -> bool:
    """这条分录的**对方**（另一侧）里有没有现金类科目。

    对方＝同一张凭证里方向相反的那些分录。这张凭证里只要有一笔现金类科目
    落在对面，这笔分录就「碰到了钱」。
    """
    for other in entries:
        if other.direction == entry.direction:
            continue
        subject = subjects.get(other.subject_id)
        if subject is not None and is_cash_code(subject.code):
            return True
    return False


def _is_compound_cash_ambiguous(entry: Entry, entries, subjects) -> bool:
    """多借多贷复合凭证且对侧同时含现金类与非现金类科目时，按凭证判定的 counterparty_cash 存在歧义。"""
    same_side = 0
    opp_cash = False
    opp_non_cash = False
    for other in entries:
        if other.direction == entry.direction:
            same_side += 1
        else:
            subject = subjects.get(other.subject_id)
            if subject is not None and is_cash_code(subject.code):
                opp_cash = True
            else:
                opp_non_cash = True
    return same_side > 1 and opp_cash and opp_non_cash


def _fetch_all_matching(db, selection, *, sort, limit_hint="透视") -> list[Voucher]:
    """取**全部**命中的凭证（透视与方向过滤用），带上限闸门。

    **为什么不能只聚合当前这一页。** ``group_by`` 要回答的是
    「2025 年电费一共多少」——那是**整批**命中凭证的合计。拿当前页（默认
    50 张）去汇总，报出来的数就是错的，而且看着还挺正常。

    上限用 ``settings.mcp_max_merge_vouchers``（默认 2000 张），超了直接报错
    并说清怎么缩小范围 —— 宁可让调用方缩小区间，也不要给一份只算了前 2000 张
    的「合计」。
    """
    from app.accounting.vouchers import _apply_sort
    limit = _max_merge_vouchers()
    total = int(db.scalar(
        select(func.count()).select_from(selection.subquery())) or 0)
    if total > limit:
        raise McpBadRequest(
            f"这个区间里命中的凭证有 {total} 张，超过{limit_hint}上限 "
            f"{limit} 张；请缩小日期范围或加上科目过滤后重试")
    from sqlalchemy.orm import selectinload
    return list(db.scalars(
        _apply_sort(selection.join(Period, Voucher.period_id == Period.id), sort)
        .options(selectinload(Voucher.entries))
    ).unique().all())


def _group_vouchers(vouchers, group_by: str, db, entry_matches=None) -> tuple[list[dict], dict]:
    """按 ``group_by`` 把凭证的分录分桶汇总。

    **分桶的单位是「分录」，不是「凭证」。** 「2025 年电费一共多少」问的
    是那些摘要写着「电费」的**分录**的合计；一张凭证里可能还有水费、
    还有现金那一头。把凭证整张塞进一个桶，报出来的数就不是问的那个数。

    借方贷方合计与凭证合计**同一口径**（按列求和、负数照减，见
    ``accounting.vouchers.side_totals``）。
    """
    subject_of = _subject_map(
        db, [e.subject_id for v in vouchers for e in v.entries])
    period_of = _period_map(db, [v.period_id for v in vouchers])
    buckets: dict[str, dict[str, Any]] = {}
    for voucher in vouchers:
        period = period_of.get(voucher.period_id)
        for entry in voucher.entries:
            if entry_matches is not None and not entry_matches(entry, voucher):
                continue
            subject = subject_of.get(entry.subject_id)
            if group_by == "summary":
                key = (entry.summary or "").strip()
                label = key or "（空摘要）"
            elif group_by == "subject":
                key = subject.code if subject else ""
                label = f"{key} {subject.name}" if subject else key
            elif group_by == "period":
                key = period.code if period else ""
                label = key
            elif group_by == "counterparty":
                key, label = _counterparty_bucket(entry, voucher, subject_of)
            else:   # direction
                key = entry.direction
                label = "借方" if entry.direction == "DEBIT" else "贷方"
            bucket = buckets.setdefault(key, {
                "key": key, "label": label, "vouchers": set(), "entries": [],
            })
            bucket["vouchers"].add(voucher.id)
            bucket["entries"].append(
                {"amount": entry.amount, "direction": entry.direction})

    groups: list[dict[str, Any]] = []
    total_vouchers: set[int] = set()
    total_entries: list[dict] = []
    for key in sorted(buckets):
        bucket = buckets[key]
        debit, credit = side_totals(bucket["entries"])
        groups.append({
            "key": bucket["key"],
            "label": bucket["label"],
            "vouchers": len(bucket["vouchers"]),
            "entries": len(bucket["entries"]),
            "debit": money_str(debit),
            "credit": money_str(credit),
            "net": money_str(debit - credit),
        })
        total_vouchers |= bucket["vouchers"]
        total_entries.extend(bucket["entries"])
    t_debit, t_credit = side_totals(total_entries)
    totals = {
        "vouchers": len(total_vouchers),
        "entries": len(total_entries),
        "debit": money_str(t_debit),
        "credit": money_str(t_credit),
        "net": money_str(t_debit - t_credit),
    }
    return groups, totals


def _matching_entry_clause(subject_ids, keyword, any_keyword_tokens,
                           min_amount, max_amount, match_abs_amount, direction=None):
    filters = []
    if subject_ids:
        filters.append(Entry.subject_id.in_(subject_ids))
    amount = func.abs(Entry.amount) if match_abs_amount else Entry.amount
    bounds = []
    if min_amount is not None:
        bounds.append(amount >= min_amount)
    if max_amount is not None:
        bounds.append(amount <= max_amount)
    if bounds:
        filters.append(and_(*bounds))
    for token in split_keyword_tokens(keyword or ""):
        filters.append(or_(
            Voucher.voucher_no.ilike(f"%{token}%"),
            Voucher.remark.ilike(f"%{token}%"),
            Entry.summary.ilike(f"%{token}%"),
        ))
    for token, ids in any_keyword_tokens or []:
        filters.append(or_(
            Voucher.voucher_no.ilike(f"%{token}%"),
            Voucher.remark.ilike(f"%{token}%"),
            Entry.summary.ilike(f"%{token}%"),
            Entry.subject_id.in_(ids),
        ))
    match = or_(*filters) if filters else true()
    return and_(Entry.direction == direction, match) if direction else match


def _group_entries_sql(db, book_id, selected, group_by, entry_filter,
                       *, selected_ids: Optional[list[int]] = None,
                       subject_names: Optional[dict[str, str]] = None):
    """简单维度（摘要/科目/期间/方向）的分组汇总，整段在数据库里算完。

    ``entry_filter`` 决定范围：``true()`` 是命中凭证的**全部**分录（默认
    ``group_scope="voucher"``），命中分录那条判据则是 ``match_only``。
    """
    period_key = cast(Period.year, String) + "-" + func.lpad(
        cast(Period.month, String), 2, "0")
    key = {
        "summary": func.btrim(func.coalesce(Entry.summary, ""), " \t\r\n\v\f"),
        "subject": Subject.code,
        "period": period_key,
        "direction": Entry.direction,
    }[group_by]
    debit = func.coalesce(func.sum(case((Entry.direction == "DEBIT", Entry.amount), else_=0)), 0)
    credit = func.coalesce(func.sum(case((Entry.direction == "CREDIT", Entry.amount), else_=0)), 0)
    base = select(Entry.id).join(Voucher, Voucher.id == Entry.voucher_id)
    if group_by == "period":
        base = base.join(Period, Period.id == Voucher.period_id)
    if group_by == "subject":
        base = base.join(Subject, Subject.id == Entry.subject_id)
    if selected_ids is not None:
        if not selected_ids:
            return [], {"vouchers": 0, "entries": 0, "debit": "0.00", "credit": "0.00", "net": "0.00"}
        vid_pred = Entry.voucher_id == any_(selected_ids)
    else:
        selected_sq = selected.with_only_columns(Voucher.id).subquery()
        vid_pred = Voucher.id.in_(select(selected_sq.c.id))
    base = base.where(Entry.book_id == book_id, vid_pred, entry_filter)
    aggregate = [func.count(func.distinct(Voucher.id)), func.count(Entry.id), debit, credit]
    raw_rows = db.execute(
        base.with_only_columns(key, func.grouping(key), *aggregate)
        .group_by(func.grouping_sets(tuple_(key), tuple_()))
    ).all()
    grouped = []
    totals = (0, 0, _ZERO, _ZERO)
    for row in raw_rows:
        if row[1] == 1:
            totals = row[2:]
        else:
            grouped.append((row[0], *row[2:]))
    names = subject_names if subject_names is not None else {}
    if group_by == "subject" and grouped and subject_names is None:
        name_rows = db.execute(
            base.with_only_columns(Subject.code, Subject.name)
            .distinct(Subject.code)
            .order_by(Subject.code, Subject.year.desc(), Subject.id.desc())
        ).all()
        names = dict(name_rows)

    def row_dict(vouchers, entries, dr, cr):
        return {"vouchers": int(vouchers), "entries": int(entries),
                "debit": money_str(dr), "credit": money_str(cr), "net": money_str(dr - cr)}

    groups = []
    for group_key, vouchers, entries, dr, cr in grouped:
        k_str = str(group_key or "")
        label = k_str
        if group_by == "subject":
            label = f"{k_str} {names.get(group_key, '')}".strip()
        elif group_by == "summary":
            label = k_str or "（空摘要）"
        elif group_by == "direction":
            label = "借方" if group_key == "DEBIT" else "贷方"
        groups.append({"key": k_str, "label": label,
                       **row_dict(vouchers, entries, dr, cr)})
    return groups, row_dict(*totals)


def _counterparty_totals(entries, returned_directions, subjects, paths):
    buckets = {}
    for entry in entries:
        if not any(entry.direction != direction for direction in returned_directions):
            continue
        key = (entry.subject_id, entry.direction)
        bucket = buckets.setdefault(key, {"amount": _ZERO, "entries": 0})
        bucket["amount"] += entry.amount
        bucket["entries"] += 1
    result = []
    for (subject_id, direction), bucket in sorted(buckets.items()):
        subject = subjects.get(subject_id)
        result.append({
            "subject_id": subject_id,
            "subject_code": subject.code if subject else "",
            "subject_path": paths.get(subject_id, subject.name if subject else ""),
            "direction": direction, "amount": money_str(bucket["amount"]),
            "entries": bucket["entries"],
            "is_cash": bool(subject and is_cash_code(subject.code)),
        })
    return result


def _counterparty_bucket(entry, voucher, subject_of) -> tuple[str, str]:
    """这条分录的**对方科目** → ``(分桶键, 显示名)``。

    **对方是谁**：同一张凭证里**方向相反**的那些分录所涉及的科目。
    「借 560207 房屋租赁费 / 贷 1002 银行存款」这一张里，房屋租赁费那条的
    对方是银行存款，银行存款那条的对方是房屋租赁费 —— 所以
    ``group_by=counterparty`` 给出的是**对方视角**的分布：读「1002 银行存款」
    那个桶，就知道银行存款这一头对着的是哪些科目、各多少钱。

    **对方有多个时取金额最大的那一条。** 一张凭证里对方方向可能有好几条
    （借 A 100 / 借 B 50 / 贷 C 80 / 贷 D 70）：A 与 B 的对方都落在
    {C, D} 里，取金额最大的 C。**取「第一条」是不行的** —— 那取决于数据库
    返回分录的顺序，同一份数据换个次序答案就变了。「全列出来」也不行：
    分桶键必须是单个值。

    **并列时按科目编码取小的那个**，保证同一个键在任何一次调用里都稳定
    （金额并列的两条分录不该让结果随排序抖动）。

    对方方向一条分录都没有（单边凭证）⇒ 桶键为空，显示名写「（无对方分录）」
    —— 不静默地把这条分录算进某个桶里。
    """
    others = [e for e in voucher.entries if e.direction != entry.direction]
    if not others:
        return "", "（无对方分录）"
    # 按「金额从大到小、科目编码从小到大」取第一条。未知科目排在最后 ——
    # 一个查不到科目的分录不该抢走「对方是谁」的位置。
    others.sort(key=lambda e: (-abs(e.amount),
                               _subject_code(e, subject_of) == "",
                               _subject_code(e, subject_of)))
    best = others[0]
    code = _subject_code(best, subject_of)
    if not code:
        return "", "（对方科目未知）"
    subject = subject_of.get(best.subject_id)
    return code, f"{code} {subject.name}" if subject else code


def _subject_code(entry, subject_of) -> str:
    subject = subject_of.get(entry.subject_id)
    return subject.code if subject else ""


def _window_periods(db, book_id, from_period, to_period) -> list[Period]:
    """窗口内**真实存在**的期间（按 ord 升序）。"""
    return [p for p in all_periods(db, book_id)
            if from_period.ord <= p.ord <= to_period.ord]


def _matched_entry_count(db, book_id: int, selection, entry_filter,
                         *, selected_ids: Optional[list[int]] = None) -> int:
    """命中过滤条件的分录条数（跨全部分页，SQL 一次数完）。

    凭证由 ``selection`` 选出（凭证级条件），分录再按 ``entry_filter``
    （科目/金额/摘要任一命中，方向是硬条件）过滤 —— 与 ``_entry_matches``
    同一套判据，所以不会出现「凭证命中了但一条分录都没给」。
    """
    if selected_ids is not None:
        if not selected_ids:
            return 0
        vid_pred = Entry.voucher_id == any_(selected_ids)
    else:
        selected = selection.with_only_columns(Voucher.id).subquery()
        vid_pred = Voucher.id.in_(select(selected.c.id))
    stmt = (
        select(func.count(Entry.id))
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .where(
            Entry.book_id == book_id,
            vid_pred,
            entry_filter,
        )
    )
    return int(db.scalar(stmt) or 0)


def _signed_balance(amount, side: Optional[str]) -> Decimal:
    """余额表的「方向 + 绝对金额」→ 带符号金额（借正贷负）。

    余额表按**符号**判定方向（``ledger.engine.display_side``），展示的是
    绝对值。逐期展开要的是**一串能连起来的数**（期初 + 借 − 贷 = 期末），
    所以这里把方向还原成符号 —— 方向信息本来就在行里，不另算一遍。
    """
    if side == "借":
        return amount
    if side == "贷":
        return -amount
    return Decimal("0")


_ZERO = Decimal("0")


def _carry_forward_amounts(db, book_id: int, first_ord: int, last_ord: int,
                           subjects: Iterable[Subject],
                           ) -> dict[tuple[str, int], list[Decimal]]:
    """结转凭证在窗口内的发生额：``{(科目编码, 期间 ord): [借, 贷]}``。

    **按编码而不是科目 id，并且向上卷到所有上级科目。** 余额表可能同时列
    父科目行与子科目行，父行的数字就是下级的汇总；只按叶子 id 记，父行会
    留着结转没剔、``contains_carry_forward`` 也是 false —— 同一张表里两种
    口径。按编码还顺带解决了跨年区间（同一编码在两年是两个 id）。

    **一次聚合查询**，调用方按区间自己折。判据与 ``search_vouchers`` 的
    ``exclude_carry_forward`` 同一条（``organize.carry_forward_clause``），
    不在这里另写一份「什么是结转凭证」。统一纳入全部凭证，不区分记账状态。
    """
    stmt = (
        select(Subject.code, Entry.direction, Entry.period_ord,
               func.sum(Entry.amount))
        .join(Subject, Subject.id == Entry.subject_id)
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .where(
            Entry.book_id == book_id,
            Entry.period_ord >= first_ord,
            Entry.period_ord <= last_ord,
            Voucher.book_id == book_id,
            Subject.category == "PROFIT",
            carry_forward_clause(book_id, from_ord=first_ord, to_ord=last_ord),
        )
        .group_by(Subject.code, Entry.direction, Entry.period_ord))
    rows = db.execute(stmt).all()
    raw: dict[tuple[str, int], list[Decimal]] = {}
    for code, direction, ord_, amount in rows:
        slot = raw.setdefault((str(code), int(ord_)), [_ZERO, _ZERO])
        slot[0 if direction == "DEBIT" else 1] += amount or _ZERO

    by_id = {s.id: s for s in subjects}
    parent_code = {
        s.code: (by_id[s.parent_id].code if s.parent_id in by_id else None)
        for s in subjects
    }
    out: dict[tuple[str, int], list[Decimal]] = {}
    for (code, ord_), (debit, credit) in raw.items():
        current: Optional[str] = code
        seen: set[str] = set()
        while current is not None and current not in seen:
            seen.add(current)
            slot = out.setdefault((current, ord_), [_ZERO, _ZERO])
            slot[0] += debit
            slot[1] += credit
            current = parent_code.get(current)
    return out


def _fold_amounts(amounts: dict[tuple[str, int], list[Decimal]],
                  first_ord: int, last_ord: int) -> dict[str, list[Decimal]]:
    """逐期金额 → 按科目编码折合计数（区间 ``first_ord``~``last_ord``）。"""
    out: dict[str, list[Decimal]] = {}
    for (code, ord_), (debit, credit) in amounts.items():
        if first_ord <= ord_ <= last_ord:
            slot = out.setdefault(code, [_ZERO, _ZERO])
            slot[0] += debit
            slot[1] += credit
    return out


def _without_carry_forward(row: dict, debit: Decimal, credit: Decimal,
                           ytd_debit: Decimal, ytd_credit: Decimal) -> dict:
    """损益类行剔除结转后的样子（期末与 side 一起重算）。

    结转分录把损益余额搬到「本年利润」：一张收入科目上「贷 11,247.58 +
    借 11,247.58（结转）」，期末为 0。剔掉结转后，本期发生额与期末都回到
    结转前的账（贷方 11,247.58、期末 −11,247.58）—— 那才是「本月收入」。

    **本期减窗口内的结转，本年累计与期末减本年度的结转。** 期末余额装的是
    「到本期为止的一切」，所以减结转时必须减**本年度全部**结转 —— 只减窗口
    里的那些，9 月结转过的科目在 11 月查出来仍是一张「被结转冲平的账」，
    而返回的说明写着「期末不含结转」。
    """
    # 期末回到「假如本年度没有结转」的余额：带符号余额减去本年度结转的
    # 借方、加上结转的贷方。
    signed = (_signed_balance(row["closing"], row.get("direction"))
              - ytd_debit + ytd_credit)
    side, amount = display_side(None, signed)
    out = dict(row)
    out["period_debit"] = row["period_debit"] - debit
    out["period_credit"] = row["period_credit"] - credit
    out["ytd_debit"] = row["ytd_debit"] - ytd_debit
    out["ytd_credit"] = row["ytd_credit"] - ytd_credit
    out["closing"] = amount
    out["direction"] = side
    return out


def _has_amount(row: dict, keys: Iterable[str]) -> bool:
    """这些列里有没有一个不是 0（用来隐藏「全 0」的科目行）。"""
    return any(row.get(key) for key in keys)


def _sort_groups(groups: list[dict], mode: str) -> list[dict]:
    """分组排序。

    **默认按 |净额| 降序**：分组是要被**截断**的（group_limit），按分组键
    截等于「随机丢掉几组」—— 而「金额最大的那几组」正是要看的那几组。
    并列时按分组键升序，保证同一份数据每次调用的顺序都一样（不稳定的
    排序会让 agent 两次看到不同的前 N 组）。
    """
    ordered = sorted(groups, key=lambda g: g["key"])
    if mode != "key":
        # **默认降序**（amount_desc）：截断要留下的是「金额最大的那几组」。
        # Python 的排序是稳定的，reverse=True 也**不会**把并列项的相对
        # 顺序倒过来 —— 所以并列时仍然是分组键升序。
        ordered.sort(key=lambda g: abs(money_value(g["net"])),
                     reverse=(mode != "amount_asc"))
    return ordered


# --------------------------------------------------------------------- 凭证检索


def _leaf_ids_for_years(
    db,
    book_id: int,
    target_years: list[int],
    subject_ids: Iterable[int],
    *,
    map_by_code: bool = False,
) -> list[int]:
    """把传入科目展开到末级（支持跨多个年度科目表，按年度各自展开）。

    ``map_by_code=True`` 时会把传入科目 id 对应的编码自动映射到 ``target_years``
    所有目标年度的同编码科目，再按各年度各自展开末级 —— 避免跨年查同一科目时
    只传一个年度 id 而静默漏掉其他年度。
    """
    rows = list(db.scalars(
        select(Subject).where(
            Subject.book_id == book_id,
            Subject.year.in_(target_years),
        )
    ).all())
    children: dict[int, list[int]] = {}
    for subject in rows:
        if subject.parent_id is not None:
            children.setdefault(subject.parent_id, []).append(subject.id)
    seed_ids: set[int] = {int(s) for s in subject_ids}
    if map_by_code and seed_ids:
        seed_codes = {s.code for s in rows if s.id in seed_ids}
        if seed_codes:
            seed_ids |= {s.id for s in rows if s.code in seed_codes}
    out: set[int] = set(seed_ids)
    for sid in seed_ids:
        stack = [int(sid)]
        seen: set[int] = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            kids = children.get(current)
            if kids:
                stack.extend(kids)
            else:
                out.add(current)
    return sorted(out)


def _search_vouchers_zero_hints(
    tc,
    *,
    book_id: int,
    target_years: list[int],
    multi_year: bool,
    keyword: Optional[str],
    any_keyword: Optional[str],
    subject_keyword: Optional[str],
    min_amt: Optional[Decimal],
    max_amt: Optional[Decimal],
    match_abs_amount: bool,
    period_label: str,
    time_budget_seconds: float = 2.0,
) -> list[str]:
    """0 命中冷路径的智能指路探测（正常有结果时完全不执行，并受时间预算保护）。"""
    import time

    db = tc.db
    hints: list[str] = []
    deadline = time.perf_counter() + max(0.0, float(time_budget_seconds))
    kw_tokens = split_keywords(keyword)
    any_tokens = split_keywords(any_keyword)
    probe_tokens = any_tokens or kw_tokens

    # 1) 传了 keyword（且没传 any_keyword）→ 看是不是命中了本年科目名/编码
    if kw_tokens and not any_tokens:
        sub_conds = [
            Subject.book_id == book_id,
            Subject.year.in_(target_years),
        ]
        for tok in kw_tokens:
            like = f"%{tok}%"
            sub_conds.append(or_(Subject.code.ilike(like), Subject.name.ilike(like)))
        sub_hits = list(db.scalars(
            select(Subject).where(*sub_conds).order_by(Subject.code).limit(4)
        ).all())
        if sub_hits:
            preview = "、".join(f"{s.code} {s.name}" for s in sub_hits[:3])
            hints.append(
                f"关键词「{keyword}」在科目表里命中了科目（如 {preview}），但 keyword 不搜科目名；"
                "请改用 subject_keyword 或 any_keyword。")

    # 2) 单年查询 0 命中 → 查本账套其他年度是否有命中
    if (time.perf_counter() < deadline and not multi_year
            and (probe_tokens or min_amt is not None or max_amt is not None)):
        other_stmt = (
            select(Period.year)
            .join(Voucher, Voucher.period_id == Period.id)
            .where(
                Voucher.book_id == book_id,
                Period.book_id == book_id,
                Period.year.notin_(target_years),
            )
            .distinct()
        )
        for tok in probe_tokens:
            like = f"%{tok}%"
            other_stmt = other_stmt.where(or_(
                Voucher.voucher_no.ilike(like),
                Voucher.remark.ilike(like),
                keyword_entry_exists(book_id, tok),
            ))
        if min_amt is not None or max_amt is not None:
            amt_expr = func.abs(Entry.amount) if match_abs_amount else Entry.amount
            ac = [Entry.book_id == book_id]
            if min_amt is not None:
                ac.append(amt_expr >= (abs(min_amt) if match_abs_amount else min_amt))
            if max_amt is not None:
                ac.append(amt_expr <= (abs(max_amt) if match_abs_amount else max_amt))
            other_stmt = other_stmt.where(Voucher.id.in_(select(Entry.voucher_id).where(*ac)))
        other_years = sorted(int(y) for y in db.scalars(other_stmt.limit(6)).all())
        if other_years:
            years_txt = "、".join(str(y) for y in other_years)
            total_book_periods = len(all_periods(db, book_id))
            max_months = max(1, int(settings.mcp_max_range_months))
            if total_book_periods <= max_months:
                cross_tip = f"可指定 year={other_years[-1]} 或传 all_years=true 跨年检索。"
            else:
                sample_years = other_years[-max(1, max_months // 12):]
                cross_tip = (
                    f"可指定 year={other_years[-1]} 或传 years={sample_years}"
                    f"（该账套共 {total_book_periods} 期，超过单次 {max_months} 个月上限，不建议直接 all_years=true）。"
                )
            hints.append(
                f"本账套在 {period_label} 没有命中，但在 {years_txt} 年有匹配凭证；"
                + cross_tip)

    # 3) 金额查空（未开绝对值）→ 看红字负数或整张凭证合计是否命中
    if (time.perf_counter() < deadline
            and (min_amt is not None or max_amt is not None) and not match_abs_amount):
        lo_abs = abs(min_amt) if min_amt is not None else None
        hi_abs = abs(max_amt) if max_amt is not None else None
        if lo_abs is not None and hi_abs is not None and lo_abs > hi_abs:
            lo_abs, hi_abs = hi_abs, lo_abs
        neg_conds = [
            Entry.book_id == book_id,
            Entry.amount < 0,
            Period.year.in_(target_years),
        ]
        if lo_abs is not None:
            neg_conds.append(func.abs(Entry.amount) >= lo_abs)
        if hi_abs is not None:
            neg_conds.append(func.abs(Entry.amount) <= hi_abs)
        has_red = db.scalar(
            select(Entry.id)
            .join(Period, and_(Period.book_id == Entry.book_id, Period.ord == Entry.period_ord))
            .where(*neg_conds)
            .limit(1)
        ) is not None
        if has_red:
            hints.append("本账套存在对应金额的**红字（负数）分录**，请加传 match_abs_amount=true 检索。")

        tot_q = (
            select(Entry.voucher_id)
            .join(Period, and_(Period.book_id == Entry.book_id, Period.ord == Entry.period_ord))
            .where(
                Entry.book_id == book_id,
                Period.year.in_(target_years),
                Entry.direction == "DEBIT",
            )
            .group_by(Entry.voucher_id)
        )
        if min_amt is not None:
            tot_q = tot_q.having(func.sum(Entry.amount) >= min_amt)
        if max_amt is not None:
            tot_q = tot_q.having(func.sum(Entry.amount) <= max_amt)
        if db.scalar(tot_q.limit(1)) is not None:
            hints.append(
                "单条分录未命中该金额，但存在**整张凭证借方合计**符合该金额的凭证；"
                "请改用 voucher_total_min / voucher_total_max 反查。")

    # 4) 查本账套银行对账单里是否有对应流水（说明钱动了但账上未入凭证）
    if time.perf_counter() < deadline and (probe_tokens or min_amt is not None or max_amt is not None):
        b_conds = [BankStatementRow.book_id == book_id]
        for tok in probe_tokens:
            like = f"%{tok}%"
            b_conds.append(or_(
                BankStatementRow.summary.ilike(like),
                BankStatementRow.purpose.ilike(like),
                BankStatementRow.counterparty_name.ilike(like),
            ))
        if min_amt is not None:
            b_conds.append(func.abs(BankStatementRow.amount) >= abs(min_amt))
        if max_amt is not None:
            b_conds.append(func.abs(BankStatementRow.amount) <= abs(max_amt))
        bank_hit_cnt = int(db.scalar(
            select(func.count(BankStatementRow.id)).where(*b_conds)
        ) or 0)
        if bank_hit_cnt > 0:
            hints.append(
                f"账上未查到凭证，但本账套银行对账单里有 {bank_hit_cnt} 条匹配流水（可能尚未入账）；"
                "可调用 list_fund_sources 与 get_fund_line 核对银行侧。")

    # 5) 查其他有权限的活跃账套是否有命中 → 引导 global_search（最重，超预算直接跳过）
    if time.perf_counter() < deadline and (probe_tokens or min_amt is not None or max_amt is not None):
        auth_rows = accessible_books(db, tc.principal)
        other_books = {b.id: b for b, _role in auth_rows if b.id != book_id}
        if other_books:
            arch_ids = set(db.scalars(
                select(UserBook.book_id).where(
                    UserBook.user_id == tc.principal.user_id,
                    UserBook.book_id.in_(list(other_books.keys())),
                    UserBook.archived.is_(True),
                )
            ).all())
            candidate_ids = [bid for bid in other_books if bid not in arch_ids]
            if candidate_ids:
                from sqlalchemy.orm import aliased as _aliased
                ob_stmt = select(Voucher.book_id).where(Voucher.book_id.in_(candidate_ids)).distinct()
                for tok in probe_tokens:
                    like = f"%{tok}%"
                    ea = _aliased(Entry)
                    ob_stmt = ob_stmt.where(or_(
                        Voucher.voucher_no.ilike(like),
                        Voucher.remark.ilike(like),
                        select(ea.id).where(
                            ea.book_id == Voucher.book_id,
                            ea.voucher_id == Voucher.id,
                            ea.summary.ilike(like),
                        ).exists(),
                    ))
                if min_amt is not None or max_amt is not None:
                    ea2 = _aliased(Entry)
                    ac2 = [ea2.book_id == Voucher.book_id, ea2.voucher_id == Voucher.id]
                    if min_amt is not None:
                        ac2.append(func.abs(ea2.amount) >= abs(min_amt))
                    if max_amt is not None:
                        ac2.append(func.abs(ea2.amount) <= abs(max_amt))
                    ob_stmt = ob_stmt.where(select(ea2.id).where(*ac2).exists())
                hit_bids = list(db.scalars(ob_stmt.limit(4)).all())
                if hit_bids:
                    names = "、".join(
                        f"{other_books[bid].name}(book_id={bid})" for bid in hit_bids[:3]
                    )
                    hints.append(
                        f"当前账套无命中，但其他有权限账套（如 {names}）有匹配凭证；"
                        "可调用 global_search 跨账套一次定位。")

    return hints



@mcp_tool(name="search_vouchers", description=_DESC_SEARCH)
def search_vouchers(
    ctx: Context,
    book: BookRef,
    year: Year = None,
    years: Annotated[Optional[list[int]], Field(description="跨年检索年度列表（与 year/period 互斥）")] = None,
    all_years: Annotated[bool, Field(description="true=跨本账套全部年度检索")] = False,
    period: Annotated[Optional[str], Field(description="限定单期间 YYYY-MM")] = None,
    from_date: DateStr = None,
    to_date: DateStr = None,
    subject_ids: Annotated[Optional[list[int]], Field(
        max_length=settings.mcp_max_subjects,
        description=f"科目 id 列表（最多 {settings.mcp_max_subjects} 个，父科目自动展开末级）",
    )] = None,
    subject_keyword: Annotated[LooseText, Field(description="科目编码/名称子串（空格 AND）")] = None,
    keyword: Annotated[LooseText, Field(description="凭证号/备注/摘要关键词（空格 AND，不搜科目名）")] = None,
    any_keyword: Annotated[LooseText, Field(description="同时搜凭证文字与科目名/编码（空格 AND）")] = None,
    voucher_ids: Annotated[Optional[list[int]], Field(max_length=200, description="按凭证 id 批量精确反查（最多 200）")] = None,
    min_amount: Annotated[Optional[Union[str, Decimal]], Field(description="单条分录金额下界")] = None,
    max_amount: Annotated[Optional[Union[str, Decimal]], Field(description="单条分录金额上界")] = None,
    match_abs_amount: Annotated[bool, Field(description="true=按金额绝对值匹配（含红字）")] = False,
    voucher_total_min: Annotated[Optional[Union[str, Decimal]], Field(description="整张凭证借方合计下界")] = None,
    voucher_total_max: Annotated[Optional[Union[str, Decimal]], Field(description="整张凭证借方合计上界")] = None,
    direction: Annotated[Optional[str], Field(
        description="命中分录方向：DEBIT/CREDIT",
        json_schema_extra={"enum": ["DEBIT", "CREDIT", None]},
    )] = None,
    sort: Annotated[str, Field(
        description="排序：date_desc/date_asc/no_asc/no_desc",
        json_schema_extra={"enum": ["date_desc", "date_asc", "no_asc", "no_desc"]},
    )] = "date_desc",
    group_by: Annotated[Optional[str], Field(
        description="透视维度：summary/subject/period/counterparty/direction",
        json_schema_extra={"enum": ["summary", "subject", "period", "counterparty", "direction"]},
    )] = None,
    group_limit: Annotated[int, Field(description=f"分组返回条数上限（默认 50，最大 {settings.mcp_max_page_size}）")] = 50,
    group_page: Annotated[int, Field(description="分组页码（默认 1）")] = 1,
    group_sort: Annotated[str, Field(
        description="分组排序：amount_desc/amount_asc/key",
        json_schema_extra={"enum": ["amount_desc", "amount_asc", "key"]},
    )] = "amount_desc",
    group_scope: Annotated[str, Field(
        description="分组范围：voucher（全凭证分录）/ match_only（仅命中分录）",
        json_schema_extra={"enum": ["voucher", "match_only"]},
    )] = "voucher",
    exclude_carry_forward: Annotated[bool, Field(description="剔除损益结转凭证（默认 false；查损益建议 true）")] = False,
    include_entries: Annotated[bool, Field(description="是否返回分录明细（默认 false）")] = False,
    entries_filter: Annotated[str, Field(
        description="分录过滤：all（整张）/ match_only（仅命中分录）",
        json_schema_extra={"enum": ["all", "match_only"]},
    )] = "all",
    include_counterparty: Annotated[bool, Field(description="include_entries=true 时附带对侧科目汇总")] = False,
    page: Page = 1,
    page_size: Annotated[int, Field(description=f"每页凭证数（默认 50，最大 {settings.mcp_max_page_size}）")] = 50,
) -> SearchVouchersResult:
    tc = current_tool_context(ctx)
    book_obj = resolve_book(tc, book)
    book_id = book_obj.id
    book = book_obj
    date_from = from_date
    date_to = to_date
    period_code = period
    db = tc.db

    notes: list[str] = []
    d_from = parse_date(date_from)
    d_to = parse_date(date_to)
    target_period = find_period_by_code(db, book_id, period_code) if period_code else None
    periods = all_periods(db, book_id)

    multi_year = bool(all_years or years is not None)
    if multi_year and (year is not None or target_period is not None):
        raise McpBadRequest(
            "years / all_years 与单年参数 year / period_code 不能同时传入；"
            "查单年请只传 year 或 period_code，查跨年请只传 years 或 all_years=true。")
    if years is not None and all_years:
        raise McpBadRequest("years 与 all_years=true 二选一即可，不要同时传。")

    if multi_year:
        if all_years:
            avail_years = sorted({p.year for p in periods})
            target_years = avail_years if avail_years else [int(book.start_year)]
        else:
            if not years:
                raise McpBadRequest("years 不要传空数组；查单年请省略，查全部年度请传 all_years=true")
            parsed_years: list[int] = []
            for raw_y in years:
                try:
                    yv = int(raw_y)
                except (TypeError, ValueError):
                    raise McpBadRequest(f"years 里只能是整数年度，收到 {raw_y!r}") from None
                if yv < 1900 or yv > 2200:
                    raise McpBadRequest(f"years 包含不合法年度：{yv}")
                if yv not in parsed_years:
                    parsed_years.append(yv)
            target_years = sorted(parsed_years)
        resolved_year = target_years[-1]
        notes.append(
            f"本次为**跨年检索**，覆盖年度：{'、'.join(str(y) for y in target_years)}。")
    else:
        if year is None and target_period is not None:
            resolved_year = target_period.year
        elif year is None and d_from is not None and d_to is not None and d_from.year == d_to.year:
            resolved_year = d_from.year
            notes.append(f"未指定年度，按日期范围自动定位到 {resolved_year} 年度。")
        else:
            resolved_year = resolve_year(db, book, year)
            # 「不传 year 时取账套当前在记的那一年」写在工具说明里，年度本身
            # 也在返回体的 ``year`` 字段里 —— 不再每次复述一句。
        if target_period is not None and year is not None and target_period.year != int(year):
            raise McpBadRequest(
                f"period_code（{target_period.code}）与 year（{year}）不一致，请保持同一年度。")
        target_years = [resolved_year]

    # **字段含义只在「两个数真的不一样」时才解释。**
    #
    # ``matched_entries`` 是命中分录条数、``total`` 是命中凭证张数 —— 两者
    # 相等时那句「不是一回事」说的是一件本次没发生的事，纯噪音；而一旦
    # 一张凭证里有多条分录命中（复合凭证、共户拆户），这句话就是防止
    # agent 把分录条数当凭证张数报出去的唯一提示。所以它跟着实际数字走。
    # `entries_filter=match_only` 只在真正返回分录时说一句（下面那处），
    # 这里不再重复 —— 同一个回包里同一件事说两遍，agent 会读成「很重要」。
    sort = check_enum(sort, ("date_desc", "date_asc", "no_asc", "no_desc"), "sort")
    group_key = None
    group_scope = check_enum(group_scope, ("voucher", "match_only"), "group_scope")
    if include_counterparty and not include_entries:
        raise McpBadRequest("include_counterparty=true 需要同时传 include_entries=true")
    if group_by is not None and str(group_by).strip():
        group_key = check_enum(
            group_by, ("summary", "subject", "period", "counterparty", "direction"),
            "group_by")
        if group_scope != "match_only" and (
                subject_ids or (subject_keyword and str(subject_keyword).strip())):
            notes.append(
                "subject_ids / subject_keyword 只用于选凭证；group_by 的聚合范围是命中凭证的"
                "**全部分录**（包括对方现金/银行分录），不会只聚合指定科目的分录。")
        if group_key is not None and (
                (keyword and str(keyword).strip())
                or (any_keyword and str(any_keyword).strip())):
            # **关键词会命中一张凭证的借贷两腿。** 按「房屋租金」聚合时，
            # 收入腿与收款腿都在合计里 —— 那个数是「涉及这些科目的总额」，
            # 不是收入。实测子代理差点把 1,681 万当成收入报出去。
            notes.append(
                "keyword 搜的是凭证文字（摘要/备注），**一张凭证的借贷两腿都会命中** —— "
                "group_by 的合计里既有收入腿、也有资金腿，"
                "那是「这些凭证涉及这些科目」的总额，不是收入。"
                "要看收入金额：传 direction=CREDIT 按贷方取，或按科目过滤。")

    page = clamp_page(page)
    requested_size = page_size
    page_size = clamp_page_size(page_size)
    group_page = clamp_page(group_page)
    group_limit = clamp_page_size(group_limit)
    min_amt = _money_param(min_amount, "min_amount")
    max_amt = _money_param(max_amount, "max_amount")
    if min_amt is not None and max_amt is not None and min_amt > max_amt:
        raise McpBadRequest("min_amount 不能大于 max_amount")
    total_min = _money_param(voucher_total_min, "voucher_total_min")
    total_max = _money_param(voucher_total_max, "voucher_total_max")
    if total_min is not None and total_max is not None and total_min > total_max:
        raise McpBadRequest("voucher_total_min 不能大于 voucher_total_max")
    if match_abs_amount:
        neg_params = [
            name for name, val in (
                ("min_amount", min_amt),
                ("max_amount", max_amt),
                ("voucher_total_min", total_min),
                ("voucher_total_max", total_max),
            )
            if val is not None and val < 0
        ]
        if neg_params:
            raise McpBadRequest(
                f"match_abs_amount=true 时按绝对值比较，{', '.join(neg_params)} 请传非负数"
                "（例如 min_amount=500, max_amount=1000）；"
                "如需按带符号负数区间精确筛选，请保持 match_abs_amount=false。")
    entries_filter = check_enum(
        entries_filter, ("all", "match_only"), "entries_filter")
    if direction is not None:
        direction = str(direction).strip().upper()
        if direction not in ("DEBIT", "CREDIT"):
            raise McpBadRequest(
                "direction 只能是 DEBIT（借方）/ CREDIT（贷方）；不传＝不限方向。")
        notes.append(
            f"direction={direction}：本次只保留方向匹配"
            f"（{'借方' if direction == 'DEBIT' else '贷方'}）的**命中分录** —— "
            "凭证按「有没有这样的命中分录」来命中；include_entries 时也只列方向"
            "匹配的分录，凭证合计仍按整张算。")

    year_first = date(target_years[0], 1, 1)
    year_last = date(target_years[-1], 12, 31)
    if d_from is not None and d_to is not None and d_from > d_to:
        raise McpBadRequest(
            f"date_from（{d_from.isoformat()}）晚于 date_to"
            f"（{d_to.isoformat()}）")
    # **按目标年度集合判，不按首末年兜住的区间判**：years=[2024, 2026] 时
    # 2025 落在首末之间，但根本没查 —— 放行会把「没查」当成「没有数据」。
    target_year_set = set(target_years)
    out_of_window = (
        (d_from is not None and d_from.year not in target_year_set)
        or (d_to is not None and d_to.year not in target_year_set)
    )
    if out_of_window:
        req_from = d_from.isoformat() if d_from else "不限"
        req_to = d_to.isoformat() if d_to else "不限"
        scope_label = (
            f"{target_years[0]}~{target_years[-1]} 年"
            if multi_year else f"{resolved_year} 年"
        )
        raise McpBadRequest(
            f"请求区间 {req_from} ~ {req_to} 超出了本次查询的年度窗口 "
            f"{'、'.join(str(y) for y in target_years)} 年"
            f"（{scope_label}）：search_vouchers 默认一次只查一个会计年度，"
            "跨年区间会被悄悄夹窄，返回的 0 条会被读成「系统里没有数据」。"
            "请按 year 分段查询（例如 year=2020、2021…），或显式传 years=[...] / all_years=true，"
            "也可改用 global_search 跨年检索。")

    year_set = set(target_years)
    year_periods = [p for p in periods if p.year in year_set]
    if not year_periods:
        notes.append(
            f"该账套在 {'、'.join(str(y) for y in target_years)} 年没有会计期间，返回空结果。")
        return envelope(SearchVouchersResult,
            caliber="voucher", notes=notes, book_id=book_id,
            carry_forward_excluded=exclude_carry_forward,
            year=resolved_year,
            years_searched=(target_years if multi_year else []),
            total=0, page=page, page_size=page_size,
            paging=paging_block(page=page, requested=requested_size,
                                effective=page_size, returned=0, total=0,
                                capped_by=("max_page_size"
                                           if (requested_size or 0) > page_size else None)),
            items=[], groups=[], group_totals=None, matched_entries=0,
            group_total=0, group_page=group_page, group_limit=group_limit)
    if target_period is not None:
        effective_periods = [target_period]
        from_period = target_period
        to_period = target_period
    else:
        if d_from is not None or d_to is not None:
            effective_periods = []
            for p in year_periods:
                p_start = date(p.year, p.month, 1)
                p_end = date(p.year, p.month, monthrange(p.year, p.month)[1])
                if d_from is not None and p_end < d_from:
                    continue
                if d_to is not None and p_start > d_to:
                    continue
                effective_periods.append(p)
        else:
            effective_periods = list(year_periods)
        if not effective_periods:
            notes.append(
                f"请求日期不在 {'、'.join(str(y) for y in target_years)} 年的会计期间内，返回空结果。")
            return envelope(SearchVouchersResult,
                caliber="voucher", notes=notes, book_id=book_id,
                carry_forward_excluded=exclude_carry_forward,
                year=resolved_year,
                years_searched=(target_years if multi_year else []),
                total=0, page=page, page_size=page_size,
                paging=paging_block(page=page, requested=requested_size,
                                    effective=page_size, returned=0, total=0,
                                    capped_by=("max_page_size"
                                               if (requested_size or 0) > page_size else None)),
                items=[], groups=[], group_totals=None, matched_entries=0,
                group_total=0, group_page=group_page, group_limit=group_limit)
        from_period = effective_periods[0]
        to_period = effective_periods[-1]
    if multi_year:
        # **两条分支用同一把尺**：有缺口的期间条数比 ord 跨度小，
        # 只数期间条数会让「2020 + 2026」这种跨 84 个月的查询溜过 60 个月上限。
        max_months = max(1, int(settings.mcp_max_range_months))
        span = to_period.ord - from_period.ord + 1
        if span > max_months or len(effective_periods) > max_months:
            raise McpBadRequest(
                f"本次跨年查询覆盖 {span} 个月、{len(effective_periods)} 个期间，"
                f"超过单次上限 {max_months} 个月；"
                "请减少 years 数量或配合 date_from/date_to 缩小查询区间。")
    else:
        check_range(from_period, to_period)

    wanted_vids: Optional[list[int]] = None
    if voucher_ids is not None:
        wanted_vids = list(dict.fromkeys(int(v) for v in voucher_ids if v is not None))
        if len(wanted_vids) > 200:
            raise McpBadRequest("voucher_ids 单次最多传 200 个凭证 id")

    avail_first = target_period if target_period is not None else year_periods[0]
    avail_last = target_period if target_period is not None else year_periods[-1]
    win_start = date(avail_first.year, avail_first.month, 1)
    win_end = date(avail_last.year, avail_last.month,
                   monthrange(avail_last.year, avail_last.month)[1])
    requested_range = None
    if d_from is not None or d_to is not None:
        requested_range = (f"{(d_from or year_first).isoformat()} ~ "
                           f"{(d_to or year_last).isoformat()}")
    actual_range = (f"{max(d_from or win_start, win_start).isoformat()} ~ "
                    f"{min(d_to or win_end, win_end).isoformat()}")
    if win_start != year_first or win_end != year_last:
        scope_label = (
            f"{target_years[0]}~{target_years[-1]} 年"
            if multi_year else f"{resolved_year} 年"
        )
        notes.append(
            f"本次实际查询区间 {actual_range}：该账套 {scope_label}"
            f"只有 {avail_first.code} ~ {avail_last.code} 这些期间，"
            "更早/更晚的日期不在账里。")

    ids = [int(s) for s in (subject_ids or []) if s is not None]
    max_subjects = _max_subjects()
    if len(ids) > max_subjects:
        raise McpBadRequest(
            f"这次传了 {len(ids)} 个科目，超过单次上限 {max_subjects} 个；"
            "请改用 subject_keyword 缩小科目范围，或分几次查询")
    known = _subject_map(db, ids)
    for subject_id in ids:
        subject = known.get(subject_id)
        if subject is None or subject.book_id != book_id:
            raise McpBadRequest(
                f"科目 {subject_id} 不存在或不属于该账套")
        if subject.year not in year_set:
            raise _cross_year_subject_error(subject, target_years)

    scope_subjects: Optional[list[Subject]] = None
    if (subject_keyword and str(subject_keyword).strip()) or (any_keyword and str(any_keyword).strip()):
        if multi_year:
            scope_subjects = list(db.scalars(
                select(Subject).where(
                    Subject.book_id == book_id,
                    Subject.year.in_(target_years),
                ).order_by(Subject.year, Subject.code)
            ).all())
        else:
            scope_subjects = subjects_of(db, book_id, resolved_year)

    if subject_keyword and str(subject_keyword).strip():
        kw = str(subject_keyword).strip()
        _skw_tokens, dropped_skw = split_keywords_with_overflow(kw)
        if dropped_skw:
            notes.append(
                f"subject_keyword 超过单次上限 8 个词元，以下 {len(dropped_skw)} 个词未参与筛选："
                f"{'、'.join(dropped_skw)}。")
        matched = [s for s in (scope_subjects or []) if match_keyword(s, kw)]
        if not matched:
            if not ids:
                yr_desc = "、".join(str(y) for y in target_years)
                raise McpBadRequest(
                    f"subject_keyword「{kw}」在 {yr_desc} 年科目表里"
                    "没有命中任何科目；请先 find_subjects 确认科目名或编码")
            notes.append(
                f"subject_keyword「{kw}」在目标年度科目表里没有"
                "命中任何科目，本次只按 subject_ids 过滤。")
        else:
            ids = sorted(set(ids) | {s.id for s in matched})
            listed = ("" if len(matched) > 10 else
                      "：" + "、".join(f"{s.code} {s.name}" for s in matched))
            notes.append(
                f"subject_keyword「{kw}」命中 {len(matched)} 个科目，"
                f"已并入科目过滤{listed}。")

    if ids:
        leaves = (
            _leaf_ids_for_years(db, book_id, target_years, ids, map_by_code=True)
            if multi_year else _leaf_ids(db, book_id, resolved_year, ids)
        )
        if multi_year and set(leaves) != set(ids):
            notes.append(
                f"跨年科目筛选：已按科目编码自动映射至 {'、'.join(str(y) for y in target_years)} 年同编码科目"
                f"并展开非末级科目，共覆盖 {len(leaves)} 个末级科目。")
        elif len(leaves) != len(ids):
            notes.append(
                f"传入的 {len(ids)} 个科目里有非末级科目，已自动展开为 "
                f"{len(leaves)} 个末级科目（凭证只挂末级科目）。")
        ids = leaves

    any_tokens_resolved: list[tuple[str, list[int]]] = []
    if any_keyword and str(any_keyword).strip():
        raw_any_tokens, dropped_any = split_keywords_with_overflow(any_keyword)
        if dropped_any:
            notes.append(
                f"any_keyword 超过单次上限 8 个词元，以下 {len(dropped_any)} 个词未参与筛选："
                f"{'、'.join(dropped_any)}。")
        for tok in raw_any_tokens:
            seed_ids = [s.id for s in (scope_subjects or []) if match_keyword(s, tok)]
            expanded = (
                (_leaf_ids_for_years(db, book_id, target_years, seed_ids)
                 if multi_year else _leaf_ids(db, book_id, resolved_year, seed_ids))
                if seed_ids else []
            )
            any_tokens_resolved.append((tok, expanded))
        notes.append(
            f"any_keyword「{str(any_keyword).strip()}」同时检索凭证文字与科目编码/名称"
            + (f"（已按空格拆为 {len(raw_any_tokens)} 个 AND 词元）。"
               if len(raw_any_tokens) > 1 else "。"))

    id_set = set(ids)
    kw_tokens, dropped_kw = split_keywords_with_overflow(keyword) if keyword else ([], [])
    if dropped_kw:
        notes.append(
            f"keyword 超过单次上限 8 个词元，以下 {len(dropped_kw)} 个词未参与筛选："
            f"{'、'.join(dropped_kw)}。")

    kw_tokens_cf = [(t, t.casefold()) for t in kw_tokens]
    any_tokens_cf = [(t, t.casefold(), set(sids)) for t, sids in (any_tokens_resolved or [])]
    amt_lo = (abs(min_amt) if match_abs_amount else min_amt) if min_amt is not None else None
    amt_hi = (abs(max_amt) if match_abs_amount else max_amt) if max_amt is not None else None

    def _entry_matches(entry: Entry, voucher: Voucher) -> bool:
        """这条分录要不要在 match_only 下输出。"""
        if direction is not None and entry.direction != direction:
            return False
        vno_cf = (voucher.voucher_no or "").casefold()
        rem_cf = (voucher.remark or "").casefold()
        summ_cf = (entry.summary or "").casefold()
        if kw_tokens_cf:
            if any(tcf in vno_cf or tcf in rem_cf for _t, tcf in kw_tokens_cf):
                return True
        if any_tokens_cf:
            if any(tcf in vno_cf or tcf in rem_cf for _t, tcf, _sids in any_tokens_cf):
                return True
        hit = False
        if ids and entry.subject_id in id_set:
            hit = True
        if amt_lo is not None or amt_hi is not None:
            val = abs(entry.amount) if match_abs_amount else entry.amount
            if (amt_lo is None or val >= amt_lo) and (amt_hi is None or val <= amt_hi):
                hit = True
        if kw_tokens_cf and any(tcf in summ_cf for _t, tcf in kw_tokens_cf):
            hit = True
        if any_tokens_cf and any(
            (tcf in summ_cf or (sids and entry.subject_id in sids))
            for _t, tcf, sids in any_tokens_cf
        ):
            hit = True
        if not (ids or amt_lo is not None or amt_hi is not None or kw_tokens_cf or any_tokens_cf):
            return True
        return hit

    def _entry_matched_tokens(entry: Entry, voucher: Voucher) -> list[str]:
        """这条分录实际命中了哪几个关键词词元。"""
        if not (kw_tokens_cf or any_tokens_cf):
            return []
        vno_cf = (voucher.voucher_no or "").casefold()
        rem_cf = (voucher.remark or "").casefold()
        summ_cf = (entry.summary or "").casefold()
        hits: list[str] = []
        for t, tcf in kw_tokens_cf:
            if tcf in vno_cf or tcf in rem_cf or tcf in summ_cf:
                hits.append(t)
        for t, tcf, sids in any_tokens_cf:
            if (tcf in vno_cf or tcf in rem_cf or tcf in summ_cf
                    or (sids and entry.subject_id in sids)):
                hits.append(t)
        return hits

    hit_set: Optional[list[Voucher]] = None
    entry_filter = _matching_entry_clause(
        ids or None, keyword, any_tokens_resolved or None,
        min_amt, max_amt, match_abs_amount, direction)
    selection = voucher_selection(
        book_id, from_period=from_period, to_period=to_period,
        years=(target_years if multi_year else None),
        period_ids=[p.id for p in effective_periods],
        date_from=d_from, date_to=d_to, status=None,
        keyword=keyword, any_keyword_tokens=any_tokens_resolved or None,
        min_amount=min_amt, max_amount=max_amt,
        match_abs_amount=match_abs_amount, subject_ids=ids or None,
        voucher_total_min=total_min, voucher_total_max=total_max,
        exclude_carry_forward=exclude_carry_forward,
        voucher_ids=wanted_vids,
        entry_predicate=entry_filter if direction is not None else None,
    )
    from app.accounting.vouchers import _apply_sort
    from sqlalchemy.orm import selectinload
    _MATERIALIZE_CAP = 20000
    matched_vids = list(db.scalars(
        selection.with_only_columns(Voucher.id).limit(_MATERIALIZE_CAP + 1)
    ).all())
    if len(matched_vids) <= _MATERIALIZE_CAP:
        total = len(matched_vids)
        fast_ids: Optional[list[int]] = matched_vids
    else:
        total = int(db.scalar(select(func.count()).select_from(selection.subquery())) or 0)
        fast_ids = None
    start = (page - 1) * page_size
    if total == 0:
        rows = []
    else:
        page_base = (
            select(Voucher).where(Voucher.id == any_(fast_ids))
            if fast_ids is not None else selection
        )
        rows = list(db.scalars(
            _apply_sort(page_base.join(Period, Voucher.period_id == Period.id), sort)
            .offset(start).limit(page_size)
            .options(selectinload(Voucher.entries))
        ).unique().all())
    sql_group = group_key in ("summary", "subject", "period", "direction")
    if group_key is not None and not sql_group:
        hit_set = (_fetch_all_matching(
            db,
            select(Voucher).where(Voucher.id == any_(fast_ids)) if fast_ids is not None else selection,
            sort=sort, limit_hint="透视",
        ) if total else [])

    zero_hints: list[str] = []
    if total == 0:
        if ids:
            notes.append(
                "这些科目上在当前筛选条件下没有任何凭证；要按凭证摘要里的业务找，"
                "请改用 keyword 或 any_keyword 搜凭证文字。")
        if wanted_vids is None:
            zero_hints = _search_vouchers_zero_hints(
                tc,
                book_id=book_id,
                target_years=target_years,
                multi_year=multi_year,
                keyword=keyword,
                any_keyword=any_keyword,
                subject_keyword=subject_keyword,
                min_amt=min_amt,
                max_amt=max_amt,
                match_abs_amount=match_abs_amount,
                period_label=(target_period.code if target_period is not None
                              else str(target_years[0])),
            )
        else:
            # **按 id 反查时最危险的 0：id 属于别的年度。**
            # 这个工具默认只查一个会计年度；从别处拿来的 voucher_id 若是上一年
            # 的，静默返回 0 会被读成「这张凭证不存在」。这里只在真的 0 命中时
            # 多查一次（走 voucher 主键），直接告诉调用方该传哪一年。
            found = db.execute(
                select(Voucher.id, Period.year)
                .join(Period, Period.id == Voucher.period_id)
                .where(Voucher.book_id == book_id,
                       Voucher.id.in_(wanted_vids))
            ).all()
            found_ids = {int(vid) for vid, _year in found}
            window_set = set(target_years)
            by_year: dict[int, set[int]] = {}
            for vid, year in found:
                by_year.setdefault(int(year), set()).add(int(vid))
            # **两件事可以同时成立**：一部分 id 在别的年度、另一部分在本年度
            # 但被筛掉了。只报一件会让另一半继续静默。
            outside = sorted(y for y in by_year if y not in window_set)
            in_window = sorted(y for y in by_year if y in window_set)
            if outside:
                span = "、".join(str(y) for y in outside)
                count = sum(len(by_year[y]) for y in outside)
                window = ("、".join(str(y) for y in target_years)
                          if multi_year else str(resolved_year))
                zero_hints.append(
                    f"传的 voucher_id 里有 {count} 张在 {span} 年，"
                    f"不在本次年度窗口（{window}）：请传 year={outside[-1]}"
                    " 或对应的 years=[...] 再查。")
            if in_window:
                zero_hints.append(
                    "这些 voucher_id 在本年度存在，但没通过本次筛选"
                    "（status / 科目 / 金额 / 结转剔除等）—— 去掉多余筛选项再查。")
            missing = [vid for vid in wanted_vids if vid not in found_ids]
            if missing:
                zero_hints.append(
                    f"另有 {len(missing)} 个 voucher_id 在这本账的任何年度都"
                    "查不到 —— 可能属于别的账套，或已被删除。")
        if zero_hints:
            notes.append("0 命中排查线索：" + "；".join(zero_hints))

    period_of = {p.id: p for p in effective_periods}
    subject_of = _subject_map(
        db, [e.subject_id for v in rows for e in v.entries])
    subject_path_of = (
        build_subject_paths(db, subject_of.values())
        if ((include_entries or include_counterparty) and subject_of) else {}
    )

    matched_entries = (
        _matched_entry_count(db, book_id, selection, entry_filter, selected_ids=fast_ids)
        if total else 0)

    # **``matched_entries`` 与 ``total`` 不等时才解释这两个数的区别。**
    # 相等说明本次每张凭证恰好只有一条分录命中 —— 那句「两者不是一回事」
    # 讲的是没发生的事，只会占 token；一旦不等（复合凭证、共户拆户），
    # 这句就是防止 agent 把分录条数当凭证张数报出去的唯一提示。
    if total and matched_entries != total:
        notes.append(
            f"matched_entries（{matched_entries}）是**命中过滤条件的分录条数**，"
            f"与命中凭证张数 total（{total}）不是一回事：一张凭证里可能有多条分录命中。")

    items = []
    match_only = include_entries and entries_filter == "match_only"
    if match_only:
        notes.append(
            "entries_filter=match_only：每张凭证只列出命中科目/金额/摘要过滤的"
            "分录；total_debit/total_credit 与 counterparty_cash 仍按**整张凭证**算。")
    if include_counterparty:
        notes.append(
            "counterparty_totals 是本次输出分录在**同一张凭证内**按反方向科目汇总的金额，"
            "不是与某条命中分录一一核销，也不是付款证明；完整性看 items[].entries_complete。")

    has_ambiguous_compound = False
    for voucher in rows:
        entries = list(voucher.entries)
        debit, credit = side_totals([
            {"amount": e.amount, "direction": e.direction} for e in entries])
        period = period_of.get(voucher.period_id)
        entry_items = []
        entry_matches = []
        if include_entries:
            for entry in entries:
                # **方向过滤只留方向匹配的分录**：调用方问的是「借方有哪些 /
                # 贷方有哪些」，把对面那一侧也摆上来只会让人自己再滤一遍。
                # 凭证合计仍按整张算（与 entries_filter=match_only 同一套）。
                if direction is not None and entry.direction != direction:
                    continue
                if match_only and not _entry_matches(entry, voucher):
                    continue
                entry_matches.append(entry)
                entry_tokens = _entry_matched_tokens(entry, voucher)
                subject = subject_of.get(entry.subject_id)
                ambiguous = _is_compound_cash_ambiguous(entry, entries, subject_of)
                if ambiguous:
                    has_ambiguous_compound = True
                entry_row = {
                    # 提案的 entries 要的是 **subject_id**（科目编码还要另查
                    # find_subjects 才能换到 id）—— 一并给出去，改一张凭证
                    # 才不用来回查两遍。
                    "subject_id": entry.subject_id,
                    "subject_code": subject.code if subject else None,
                    "subject_name": subject.name if subject else None,
                    "subject_path": (
                        subject_path_of.get(int(subject.id), subject.name)
                        if subject is not None else None
                    ),
                    "direction": entry.direction,
                    "amount": money_str(entry.amount),
                    "summary": entry.summary or "",
                    # 这条分录实际命中了哪几个关键词词元（match_only 的关键判据）。
                    "matched_tokens": entry_tokens,
                    # 对方（同一张凭证里方向相反的那些分录）里有没有现金类科目。
                    "counterparty_cash": _counterparty_cash(entry, entries, subject_of),
                }
                if ambiguous:
                    entry_row["counterparty_cash_ambiguous"] = True
                if entry.aux_ref:
                    entry_row["aux_ref"] = dict(entry.aux_ref)
                entry_items.append(entry_row)
        summary_preview = ""
        if not include_entries:
            for e in entries:
                if (e.summary or "").strip():
                    summary_preview = e.summary.strip()
                    break
        items.append({
            "voucher_id": voucher.id,
            "voucher_no": voucher.voucher_no,
            "voucher_date": iso(voucher.voucher_date),
            "status": voucher.status,
            "source": voucher.source,
            "remark": voucher.remark or "",
            "summary_preview": summary_preview,
            "entry_count": len(entries),
            "attachments": voucher.attachments or 0,
            "version": version_token(voucher.updated_at),
            "period_code": period.code if period is not None else None,
            "total_debit": money_str(debit),
            "total_credit": money_str(credit),
            "entries": entry_items,
            "entries_returned": len(entry_items),
            "entries_complete": bool(include_entries and len(entry_items) == len(entries)),
            "counterparty_totals": (
                _counterparty_totals(
                    entries, {entry.direction for entry in entry_matches},
                    subject_of, subject_path_of)
                if include_counterparty else None),
            "is_carry_forward": is_carry_forward(voucher),
        })
    if has_ambiguous_compound:
        notes.append(
            "部分分录来自多借多贷复合凭证且对侧同时含现金类与非现金类科目"
            "（已标 counterparty_cash_ambiguous=true）：counterparty_cash 按整张凭证判定，"
            "请结合同凭证分录摘要核实该笔是否实际收付款。")

    groups: list[dict[str, Any]] = []
    group_totals = None
    group_total = 0
    if group_key is not None:
        if sql_group:
            subj_names_map: Optional[dict[str, str]] = None
            if group_key == "subject" and total:
                cats = get_subject_catalogs(db, [(book_id, y) for y in target_years])
                subj_names_map = {}
                for y in sorted(target_years):
                    for entry_s in cats[(book_id, y)].entries:
                        subj_names_map[entry_s.code] = entry_s.name
            groups, group_totals = _group_entries_sql(
                db, book_id, selection, group_key,
                entry_filter if group_scope == "match_only" else true(),
                selected_ids=fast_ids, subject_names=subj_names_map)
        else:
            groups, group_totals = _group_vouchers(
                hit_set or [], group_key, db,
                entry_matches=_entry_matches if group_scope == "match_only" else None)
        # **分组要截断**：一次 250+ 组能把真正要看的那几组淹掉，而
        # 「这次到底有多少组」必须仍然看得见 —— 所以 group_total 给全量
        # 组数、group_totals 给全量合计，**只有 groups[] 被截断**。
        group_total = len(groups)
        ordered = _sort_groups(groups, group_sort)
        start = (group_page - 1) * group_limit
        groups = ordered[start:start + group_limit]
        if group_total > len(groups):
            notes.append(
                f"共 {group_total} 组，本次按 group_sort（{group_sort}）"
                f"返回第 {group_page} 页的 {len(groups)} 组"
                f"（上限 group_limit={group_limit}）；"
                f"group_totals 与 group_total 覆盖全部 {group_total} 组，"
                "翻页用 group_page。")
    # 结转口径（默认含、传 true 剔除、影响 items 与 total）写在工具说明里；
    # 调用方传了什么自己知道，回包不再确认一遍。

    # **被分页省掉多少张，要说成人话。** 只写「第 1 页」时，调用方容易把
    # 这一页当成全部；而客户端自己加的「…N tokens truncated…」更像只丢了
    # 几个 token。这里明确指出「已省略 N 张」。
    if page * page_size < total:
        notes.append(
            f"本次返回第 {page} 页的 {len(items)} 张，**后面还有未返回凭证**"
            f"（total={total}，本页已省略 {total - len(items)} 张）；翻页用 page。")
        if group_key is not None:
            # **分组是对全部命中凭证算的**，不是本页这几张 —— 不说清楚，
            # 调用方会把「本页 50 张的分组」当成全量分组。
            notes.append(
                f"**分组是对全部 {total} 张命中凭证算的**（不是本页这 {len(items)} 张）—— "
                "group_total / group_totals 覆盖全部分组；"
                "items[] 里的凭证清单本身按页截断，要逐张看请翻页。")

    coverage = voucher_coverage(
        # **按真正查询的期间统计**：传了 period_code 时只查那一期，
        # 用整年统计会把「6 月空、同年别处有凭证」说成 FULL。
        db, book_id, effective_periods,
        date_from=d_from, date_to=d_to)
    cov_note = coverage_note(coverage)
    if cov_note:
        notes.insert(0, cov_note)

    return envelope(SearchVouchersResult,
        caliber="voucher", notes=notes, book_id=book_id, year=resolved_year,
        years_searched=(target_years if multi_year else []),
        hints=zero_hints,
        carry_forward_excluded=exclude_carry_forward,
        total=total, page=page, page_size=page_size, items=items,
        paging=paging_block(page=page, requested=requested_size,
                            effective=page_size, returned=len(items),
                            total=total,
                            capped_by=("max_page_size"
                                       if (requested_size or 0) > page_size else None)),
        groups=groups, group_totals=group_totals,
        group_total=group_total, group_page=group_page, group_limit=group_limit,
        group_scope=group_scope,
        requested_range=requested_range, actual_range=actual_range,
        matched_entries=matched_entries, coverage=coverage)


def register(server) -> None:
    add_readonly_tool(server, search_vouchers, name="search_vouchers", title="检索凭证")


__all__ = ["_DESC_SEARCH", "register", "search_vouchers"]
