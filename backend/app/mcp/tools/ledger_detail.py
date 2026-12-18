"""MCP v2 统一明细账工具：query_ledger_detail。

合并原 ``get_account_ledger_line`` 与 ``monthly_detail``：
* ``mode="account"``（传 ``subject_id`` 或 ``subject_code``）：单末级科目滚动明细账，
  给出期初/每笔后余额 ``book_balance``、逐月汇总 ``periods``、摘要拆户 ``filtered_summary``
  与对侧科目 ``include_counterparty``；
* ``mode="prefix"``（传 ``code_prefix`` 或 ``subject_ids``）：单期间多科目/子树明细表，
  给出按编码汇总的逐科目与父级小计 ``subject_totals``（默认剔除损益结转凭证）。
"""
from decimal import Decimal
from typing import Annotated, Any, Literal, Optional

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import any_, func, not_, select

from app.accounting.organize import carry_forward_clause
from app.bankstatement import fundline
from app.core.config import settings
from app.core.deps import DB_INT_MAX
from app.core.voucher_no import seq_expr
from app.ledger.engine import display_side
from app.ledger.queries import detail_ledger
from app.mcp.caliber import (
    McpPeriodError,
    all_periods,
    build_subject_paths,
    check_enum,
    check_range,
    clamp_page,
    clamp_page_size,
    current_period,
    find_period_by_code,
    get_subject_catalogs,
    is_cash_code,
    iso,
    money_str,
    money_value,
    months_between,
    split_keywords_with_overflow,
    subject_dict,
)
from app.mcp.compress import columnar, compress_rows
from app.mcp.coverage import coverage_note, voucher_coverage
from app.mcp.errors import (
    McpBadRequest,
    McpForbiddenError,
    McpInternalError,
    McpNotFoundError,
    McpNotSupportedError,
    no_periods_error,
)
from app.mcp.schemas import LedgerDetailResult
from app.mcp.tools._detail_common import (
    _ZERO,
    _codes_with_descendants,
    _cross_year_subject_error,
    _max_subjects,
    _money_view,
    _resolve_period,
    _signed_balance,
    _subject_map,
)
from app.mcp.tools.base import (
    BookRef,
    DbId,
    FromPeriod,
    LooseText,
    Page,
    DETAIL_PAGE_SIZE,
    DetailPageSize,
    Period,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    resolve_book,
)
from app.models import BankStatement, Entry, SharedCardStmt, Subject, Voucher

_ACCOUNT_LEDGER_ROW_FIELDS = frozenset({
    "id", "voucher_id", "book_id", "book_name", "period",
    "voucher_date", "voucher_no", "subject_code", "subject_name",
    "summary", "direction", "amount", "book_balance", "aggregate_balance",
    "filtered_balance", "reconciled", "counterparty_cash",
    "counterparty_subjects", "counterparty_cash_ambiguous",
})


def _row_signed_balance(row: Optional[dict]) -> Decimal:
    if not row:
        return _ZERO
    return _signed_balance(money_value(row.get("balance")), row.get("direction"))


def _shared_card_of_subject(tc, book_id: int, subject_code: str) -> Optional[dict]:
    try:
        from app.mcp.tools.sharedcard import card_for_subject

        return card_for_subject(tc, book_id, subject_code)
    except (McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError):
        return None


def _finalize_subject_total(row: dict, numeric: bool) -> dict:
    return {
        "subject_id": row["subject_id"],
        "subject_code": row["subject_code"],
        "subject_name": row["subject_name"],
        "entries": row["entries"],
        "debit": _money_view(row["_debit"], numeric),
        "credit": _money_view(row["_credit"], numeric),
        "is_subtotal": bool(row.get("is_subtotal", False)),
        "level": int(row.get("level") or 1),
    }


def _with_parent_subtotals(db, leaf_totals: list[dict], numeric: bool, *, catalog=None) -> list[dict]:
    if not leaf_totals:
        return []
    ancestors: dict[int, dict] = {}
    if catalog is not None:
        by_id = catalog.by_id
        frontier = {row["parent_id"] for row in leaf_totals if row.get("parent_id")}
        while frontier:
            nxt: set[int] = set()
            for sid in frontier:
                s = by_id.get(sid)
                if s is None:
                    continue
                ancestors[s.id] = {
                    "subject_id": s.id, "subject_code": s.code, "subject_name": s.name,
                    "parent_id": s.parent_id, "level": s.level,
                }
                if s.parent_id and s.parent_id not in ancestors:
                    nxt.add(s.parent_id)
            frontier = nxt - set(ancestors.keys())
    else:
        frontier = {row["parent_id"] for row in leaf_totals if row.get("parent_id")}
        while frontier:
            rows = db.execute(
                select(Subject.id, Subject.code, Subject.name, Subject.parent_id, Subject.level)
                .where(Subject.id.in_(frontier))
            ).all()
            nxt = set()
            for sid, code, name, parent_id, level in rows:
                ancestors[int(sid)] = {
                    "subject_id": int(sid), "subject_code": code, "subject_name": name,
                    "parent_id": int(parent_id) if parent_id else None,
                    "level": int(level or 1),
                }
                if parent_id and int(parent_id) not in ancestors:
                    nxt.add(int(parent_id))
            frontier = nxt - set(ancestors.keys())

    subtotals: dict[int, dict] = {}
    for row in leaf_totals:
        pid = row.get("parent_id")
        seen: set[int] = set()
        while pid and pid not in seen:
            seen.add(pid)
            anc = ancestors.get(pid)
            if anc is None:
                break
            bucket = subtotals.setdefault(anc["subject_id"], {
                "subject_id": 0,
                "subject_code": anc["subject_code"],
                "subject_name": anc["subject_name"],
                "level": anc["level"],
                "entries": 0,
                "_debit": _ZERO,
                "_credit": _ZERO,
                "is_subtotal": True,
            })
            bucket["entries"] += row["entries"]
            bucket["_debit"] += row["_debit"]
            bucket["_credit"] += row["_credit"]
            pid = anc["parent_id"]

    out = [_finalize_subject_total(row, numeric) for row in leaf_totals]
    out += [_finalize_subject_total(bucket, numeric) for bucket in subtotals.values()]
    out.sort(key=lambda r: (r["subject_code"], not r["is_subtotal"]))
    return out


def run_account_ledger(
    tc,
    book,
    *,
    subject_id: Optional[int] = None,
    subject_code: Optional[str] = None,
    period: Optional[str] = None,
    from_period: Optional[str] = None,
    period_id: Optional[int] = None,
    keyword: Optional[str] = None,
    direction: Optional[str] = None,
    include_counterparty: bool = False,
    periods_mode: str = "auto",
    format: str = "json",
    fields: Optional[list[str]] = None,
    order: str = "asc",
    page: int = 1,
    page_size: Optional[int] = None,
    compress: str = "auto",
) -> dict[str, Any]:
    """执行单末级科目滚动明细账（供 ``query_ledger_detail`` 与 ``get_fund_line(side='book'|'both')`` 共用）。"""
    order = check_enum(order, ("asc", "desc"), "order")
    raw_periods_mode = check_enum(periods_mode, ("auto", "nonempty", "full", "none"), "periods_mode")
    fmt = check_enum(format, ("json", "tsv"), "format")
    selected_fields: Optional[list[str]] = None
    if fields is not None:
        cleaned_fields: list[str] = []
        seen_fields: set[str] = set()
        for col in fields:
            name = str(col).strip()
            if name and name not in seen_fields:
                seen_fields.add(name)
                cleaned_fields.append(name)
        if not cleaned_fields:
            raise McpBadRequest("fields 不能为空列表")
        unknown = [name for name in cleaned_fields if name not in _ACCOUNT_LEDGER_ROW_FIELDS]
        if unknown:
            raise McpBadRequest(
                f"fields 里有不认识的列：{'、'.join(unknown)}；"
                f"可用：{'、'.join(sorted(_ACCOUNT_LEDGER_ROW_FIELDS))}"
            )
        selected_fields = cleaned_fields

    db = tc.db
    book_id = book.id
    notes: list[str] = []
    book_periods = all_periods(db, book_id)

    target_period = _resolve_period(db, book_id, period, period_id)
    if target_period is None:
        target_period = current_period(db, book_id)
        if target_period is None:
            raise no_periods_error()

    start_period = target_period
    if from_period:
        raw_from = str(from_period).strip()
        if raw_from.lower() == "earliest":
            if not book_periods:
                raise no_periods_error()
            start_period = book_periods[0]
            limit = settings.mcp_max_range_months
            span = months_between(start_period, target_period)
            if span > limit:
                upto = [p for p in book_periods if p.ord <= target_period.ord]
                split_from = upto[-limit].code if len(upto) >= limit else start_period.code
                split_end = upto[-limit - 1].code if len(upto) > limit else start_period.code
                raise McpPeriodError(
                    f"from_period='earliest' 覆盖 {start_period.code} ~ {target_period.code}（共 {span} 个月），"
                    f"超过单次上限 {limit} 个月；请分两段查询："
                    f"先查 {start_period.code} ~ {split_end}，再查 {split_from} ~ {target_period.code}"
                )
            notes.append(f"from_period='earliest'：已自动定位到账套首期 {start_period.code}。")
        else:
            start_period = find_period_by_code(db, book_id, raw_from)
        check_range(start_period, target_period)

    if subject_id is not None:
        subject_id = int(subject_id)
        if not 1 <= subject_id <= DB_INT_MAX:
            raise McpBadRequest("科目编号超出数据库整数范围")
        subject = db.get(Subject, subject_id)
        if subject is None or subject.book_id != book_id:
            raise McpNotFoundError("科目不存在或不属于该账套；请先用 find_subjects 确认")
    elif subject_code and str(subject_code).strip():
        clean_code = str(subject_code).strip()
        subject = db.scalar(
            select(Subject).where(
                Subject.book_id == book_id,
                Subject.year == target_period.year,
                Subject.code == clean_code,
            )
        )
        if subject is None:
            raise McpNotFoundError(
                f"该账套 {target_period.year} 年度科目表里没有编码 {clean_code}；请用 find_subjects 确认"
            )
    else:
        raise McpBadRequest("单科目明细模式必须指定 subject_id 或 subject_code")

    if subject.year != target_period.year:
        raise _cross_year_subject_error(subject, [target_period.year])
    if not subject.is_leaf:
        raise McpBadRequest(
            f"{subject.code} {subject.name} 不是末级科目：查整棵子树请改传 code_prefix={subject.code!r}"
        )

    kw_tokens, dropped_kw_tokens = split_keywords_with_overflow(keyword)
    if dropped_kw_tokens:
        notes.append(f"keyword 超过 8 词上限，忽略：{'、'.join(dropped_kw_tokens)}。")

    effective_periods_mode = (
        ("none" if kw_tokens else "nonempty") if raw_periods_mode == "auto" else raw_periods_mode
    )

    detail = detail_ledger(db, book_id, int(subject.id), start_period, target_period, True)
    entries: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for row in detail["rows"]:
        if row.get("kind") != "ENTRY":
            continue
        debit = money_value(row.get("debit"))
        credit = money_value(row.get("credit"))
        signed = _row_signed_balance(row)
        month = row.get("period") or ""
        counts[month] = counts.get(month, 0) + 1
        entries.append({
            "id": None,
            "voucher_id": row.get("voucher_id"),
            "book_id": book_id,
            "book_name": book.name,
            "period": month,
            "voucher_date": row.get("voucher_date") or "",
            "voucher_no": row.get("voucher_no") or "",
            "subject_code": row.get("subject_code") or subject.code,
            "subject_name": row.get("subject_name") or subject.name,
            "summary": row.get("summary") or "",
            "direction": "DEBIT" if debit != 0 else "CREDIT",
            "amount": money_str(debit if debit != 0 else credit),
            "book_balance": money_str(signed),
            "aggregate_balance": money_str(signed),
            "reconciled": False,
        })

    opening_row = next((r for r in detail["rows"] if r.get("kind") == "OPENING"), None)
    opening = _row_signed_balance(opening_row)
    month_opening = opening
    all_periods_out: list[dict[str, Any]] = []
    for row in detail["rows"]:
        if row.get("kind") != "MONTH_TOTAL":
            continue
        month = row.get("period") or ""
        closing = _row_signed_balance(row)
        all_periods_out.append({
            "month": month,
            "opening": money_str(month_opening),
            "debit": money_str(row.get("debit")),
            "credit": money_str(row.get("credit")),
            "closing": money_str(closing),
            "count": counts.get(month, 0),
            "zero_activity": counts.get(month, 0) == 0,
        })
        month_opening = closing

    closing_val = money_value(all_periods_out[-1]["closing"] if all_periods_out else opening)
    summary = {
        "opening": money_str(opening),
        "debit": money_str(sum((money_value(p["debit"]) for p in all_periods_out), _ZERO)),
        "credit": money_str(sum((money_value(p["credit"]) for p in all_periods_out), _ZERO)),
        "closing": all_periods_out[-1]["closing"] if all_periods_out else money_str(opening),
        "closing_abs": money_str(abs(closing_val)),
        "entry_count": len(entries),
        "side": display_side(subject, closing_val)[0],
    }

    if effective_periods_mode == "none":
        periods_out: list[dict[str, Any]] = []
    elif effective_periods_mode == "nonempty":
        periods_out = [
            p for p in all_periods_out
            if p["count"] > 0 or money_value(p["debit"]) != 0 or money_value(p["credit"]) != 0
        ]
    else:
        periods_out = all_periods_out
    periods_total: Optional[int] = (
        len(all_periods_out) if effective_periods_mode != "full" else None
    )

    filtered_summary: Optional[dict[str, Any]] = None
    full_entry_count = len(entries)
    if kw_tokens:
        low_tokens = [t.casefold() for t in kw_tokens]
        entries = [
            e for e in entries
            if all(t in (e.get("summary") or "").casefold() for t in low_tokens)
        ]
        f_debit = _ZERO
        f_credit = _ZERO
        running_filtered = _ZERO
        for e in entries:
            amt = money_value(e["amount"])
            if e["direction"] == "DEBIT":
                f_debit += amt
                running_filtered += amt
            else:
                f_credit += amt
                running_filtered -= amt
            e["filtered_balance"] = money_str(running_filtered)
        f_net = f_debit - f_credit
        f_side, f_abs = display_side(subject, f_net)
        filtered_summary = {
            "keyword": str(keyword).strip(),
            "tokens": kw_tokens,
            "entry_count": len(entries),
            "debit": money_str(f_debit),
            "credit": money_str(f_credit),
            "net": money_str(f_net),
            "abs_net": money_str(f_abs),
            "side": f_side,
        }
        notes.append(
            f"已按摘要「{str(keyword).strip()}」拆户：命中 {len(entries)}/{full_entry_count} 笔；"
            "summary 与 book_balance 仍为全科目口径，单户小计看 filtered_summary / filtered_balance。"
        )
        if not entries and not from_period and start_period.id == target_period.id:
            # 「命中 0/0」最容易被读成「这个人在这个科目上没有往来」——其实只查了一个月。
            notes.append(
                f"本次只查了 {target_period.code} 一期（未传 from_period）；"
                "拆户查个人往来应传 from_period='earliest' 覆盖全部历史。"
            )

    is_cash_subj = is_cash_code(subject.code)
    bank_available = False
    card = None
    if is_cash_subj:
        aliases = {row.id for row in fundline._account_aliases(db, book_id, subject)}
        if aliases:
            bank_available = db.scalar(
                select(BankStatement.id)
                .where(BankStatement.book_id == book_id, BankStatement.account_subject_id.in_(aliases))
                .limit(1)
            ) is not None
        card = _shared_card_of_subject(tc, book_id, subject.code)
        if card is not None:
            summary_info = card.get("summary")
            if isinstance(summary_info, dict) and summary_info.get("statement_id") is not None:
                bank_available = True
            else:
                bank_available = db.scalar(
                    select(SharedCardStmt.id)
                    .where(SharedCardStmt.card_id == int(card["id"]))
                    .limit(1)
                ) is not None

    if is_cash_subj:
        notes.append("账面行的借贷方向是会计方向（借方=收钱 / 贷方=付钱），与银行方向相反。")
    if card is not None:
        notes.append(
            f"该科目登记在共享卡「{card.get('name') or card.get('id')}」上，银行流水与整卡账面请用 "
            f"get_fund_line(source=\"shared_card:{int(card['id'])}\", side=\"both\")。"
        )
    elif is_cash_subj and not bank_available:
        notes.append("该账户没有可读的对账单流水（银行侧为空），以上仅为账面明细。")

    want_dir = None
    if direction is not None and str(direction).strip():
        want_dir = check_enum(str(direction).strip().upper(), ("DEBIT", "CREDIT"), "direction")
    if want_dir is not None:
        entries = [e for e in entries if e.get("direction") == want_dir]
        notes.append(f"已按方向 direction={want_dir} 过滤账面分录（summary 仍为全科目汇总）。")

    total = len(entries)
    if order == "desc":
        entries = list(reversed(entries))
    current_page, size = clamp_page(page), clamp_page_size(page_size)
    begin = (current_page - 1) * size
    rows = entries[begin:begin + size]

    if include_counterparty and rows:
        page_vids = sorted({int(r["voucher_id"]) for r in rows if r.get("voucher_id") is not None})
        if page_vids:
            v_entries = list(db.scalars(
                select(Entry).where(Entry.book_id == book_id, Entry.voucher_id.in_(page_vids))
            ).all())
            entries_by_vid: dict[int, list[Entry]] = {}
            cp_sids: set[int] = set()
            for ve in v_entries:
                entries_by_vid.setdefault(int(ve.voucher_id), []).append(ve)
                cp_sids.add(int(ve.subject_id))
            cp_subj_map = _subject_map(db, cp_sids)
            cp_path_map = build_subject_paths(db, cp_subj_map.values()) if cp_subj_map else {}
            has_ambiguous_cp = False
            batch_rows = 0
            for r in rows:
                vid = r.get("voucher_id")
                ve_list = entries_by_vid.get(int(vid), []) if vid is not None else []
                row_dir = r.get("direction") or ""
                opp_entries = [ve for ve in ve_list if ve.direction != row_dir]
                same_entries = [ve for ve in ve_list if ve.direction == row_dir]
                opp_cash = False
                opp_non_cash = False
                cp_labels: list[str] = []
                seen_cp: set[str] = set()
                for oe in opp_entries:
                    s_obj = cp_subj_map.get(int(oe.subject_id))
                    if s_obj is not None:
                        if is_cash_code(s_obj.code):
                            opp_cash = True
                        else:
                            opp_non_cash = True
                        lbl = f"{s_obj.code} {cp_path_map.get(int(s_obj.id), s_obj.name or '')}"
                        if lbl not in seen_cp:
                            seen_cp.add(lbl)
                            cp_labels.append(lbl)
                is_comp_amb = len(same_entries) > 1 and opp_cash and opp_non_cash
                if is_comp_amb:
                    has_ambiguous_cp = True
                r["counterparty_cash"] = opp_cash
                r["counterparty_subjects"] = cp_labels[:5]
                r["counterparty_cash_ambiguous"] = is_comp_amb
                if len(cp_labels) >= 5:
                    batch_rows += 1
            if batch_rows:
                notes.append(f"有 {batch_rows} 行来自批量复合凭证，counterparty_subjects 为整张凭证对侧（最多 5 条）。")
            if has_ambiguous_cp:
                notes.append("部分行来自多借多贷复合凭证（counterparty_cash_ambiguous=true），请结合摘要核实收付款。")

    table: Optional[str] = None
    returned_count = len(rows)
    if fmt == "tsv":
        if selected_fields is not None:
            columns = selected_fields
        else:
            columns = ["voucher_date", "voucher_no", "summary", "direction", "amount", "book_balance"]
            if kw_tokens:
                columns.append("filtered_balance")
            if include_counterparty:
                columns.extend(["counterparty_cash", "counterparty_subjects"])
        lines = ["\t".join(columns)]
        for r in rows:
            cells = []
            for col_name in columns:
                val = r.get(col_name)
                if isinstance(val, bool):
                    val = "true" if val else "false"
                elif isinstance(val, list):
                    val = "; ".join(str(item) for item in val)
                cells.append("" if val is None else str(val).replace("\t", " ").replace("\n", " "))
            lines.append("\t".join(cells))
        table = "\n".join(lines)
        rows = []
        notes.append(f"format=tsv 列：{','.join(columns)}（数据在 table，rows 为空）。")
    elif selected_fields is not None:
        rows = [{k: r.get(k) for k in selected_fields} for r in rows]

    # compress=auto：紧凑模式下免无效列式往返
    rows_compressed = None
    periods_compressed = None
    zero_period_runs: list[dict[str, Any]] = []
    if effective_periods_mode == "nonempty" and all_periods_out:
        kept_months = {p["month"] for p in periods_out}
        zi = 0
        while zi < len(all_periods_out):
            if all_periods_out[zi]["month"] in kept_months:
                zi += 1
                continue
            zj = zi + 1
            while zj < len(all_periods_out) and all_periods_out[zj]["month"] not in kept_months:
                zj += 1
            run_slice = all_periods_out[zi:zj]
            zero_period_runs.append({
                "from": run_slice[0]["month"],
                "to": run_slice[-1]["month"],
                "months": len(run_slice),
                "zero_activity": True,
                "opening": run_slice[0]["opening"],
                "closing": run_slice[-1]["closing"],
            })
            zi = zj
    is_compact_wire = getattr(settings, "mcp_response_format", "compact") == "compact"
    eff_compress = ("none" if is_compact_wire else "full") if compress == "auto" else compress
    if fmt == "tsv":
        if compress not in ("auto", "none"):
            notes.append("format=tsv 时忽略 compress。")
    elif eff_compress != "none":
        rows_compressed = {
            "rows": columnar(rows),
            "counts": {"total_rows": len(rows), "row_count": len(rows), "check": True},
        }
        if periods_out:
            periods_compressed = compress_rows(
                periods_out, mode=eff_compress, subject_key="subject_id",
                period_key="month", amount_keys=("debit", "credit"),
            )
        rows = []
        periods_out = []

    window = [p for p in book_periods if p.ord <= target_period.ord]
    coverage = voucher_coverage(db, book_id, window)
    cov_note = coverage_note(coverage)
    if cov_note:
        notes.insert(0, cov_note)

    subj_parent_code = (
        db.scalar(select(Subject.code).where(Subject.id == subject.parent_id))
        if subject.parent_id is not None else None
    )
    subj_path = build_subject_paths(db, [subject]).get(int(subject.id), subject.name)

    return {
        "mode": "account",
        "book_id": book_id,
        "year": target_period.year,
        "period": target_period.code,
        "from_period": detail["from_period"],
        "to_period": detail["to_period"],
        "subject": subject_dict(subject, parent_code=subj_parent_code, path=subj_path),
        "bank_available": bank_available,
        "periods_mode": effective_periods_mode,
        "periods_total": periods_total,
        "summary": summary,
        "filtered_summary": filtered_summary,
        "periods": periods_out,
        "periods_compressed": periods_compressed,
        "zero_period_runs": zero_period_runs,
        "rows": rows,
        "rows_compressed": rows_compressed,
        "table": table,
        "selected_fields": (selected_fields if fmt == "json" else None),
        "total": total,
        "page": current_page,
        "page_size": size,
        "paging": paging_block(
            page=current_page, requested=page_size, effective=size,
            returned=returned_count, total=total,
        ),
        "coverage": coverage,
        "notes": notes,
    }


def _run_prefix_detail(
    tc,
    book,
    *,
    code_prefix: Optional[str] = None,
    subject_ids: Optional[list[int]] = None,
    period: Optional[str] = None,
    period_id: Optional[int] = None,
    exclude_carry_forward: bool = True,
    numeric: bool = False,
    page: int = 1,
    page_size: Optional[int] = None,
) -> dict[str, Any]:
    db = tc.db
    book_id = book.id
    notes: list[str] = []

    target_period = _resolve_period(db, book_id, period, period_id)
    if target_period is None:
        target_period = current_period(db, book_id)
        if target_period is None:
            raise no_periods_error()
        notes.append(f"未指定期间，取账套当前期 {target_period.code}。")

    ids = [int(v) for v in (subject_ids or []) if v is not None]
    for subject_id in ids:
        if not 1 <= subject_id <= DB_INT_MAX:
            raise McpBadRequest("科目编号超出数据库整数范围")
    if len(ids) > _max_subjects():
        raise McpBadRequest(f"传了 {len(ids)} 个科目，超过上限 {_max_subjects()}")

    catalog = get_subject_catalogs(db, [(book_id, target_period.year)])[(book_id, target_period.year)]
    subjects = catalog.entries
    roots = []
    if ids:
        known = catalog.by_id
        for sid in ids:
            subj = known.get(sid)
            if subj is None:
                other = db.get(Subject, sid)
                if other is not None and other.book_id == book_id:
                    raise _cross_year_subject_error(other, [target_period.year])
                raise McpBadRequest(f"科目 {sid} 不存在或不属于 {target_period.year} 年度")
        roots.extend(known[sid] for sid in ids)
    if code_prefix and str(code_prefix).strip():
        prefix = str(code_prefix).strip()
        pref_roots = [s for s in subjects if s.code.startswith(prefix)]
        if not pref_roots and not roots:
            raise McpBadRequest(f"编码前缀「{prefix}」在 {target_period.year} 年科目表中无命中")
        seen_root_ids = {s.id for s in roots}
        roots.extend(s for s in pref_roots if s.id not in seen_root_ids)

    covered_codes = _codes_with_descendants(subjects, roots)
    leaf_ids = [s.id for s in subjects if s.code in covered_codes and s.is_leaf]
    if not leaf_ids:
        leaf_ids = [s.id for s in subjects if s.code in covered_codes]

    current_page = clamp_page(page)
    size = clamp_page_size(page_size)
    conditions = [
        Entry.book_id == book_id,
        Voucher.book_id == book_id,
        Entry.period_ord == target_period.ord,
        Voucher.period_id == target_period.id,
        Entry.subject_id == any_(leaf_ids),
    ]
    if exclude_carry_forward:
        conditions.append(not_(carry_forward_clause(book_id, from_ord=target_period.ord, to_ord=target_period.ord)))

    selected = db.execute(
        select(
            Voucher.id, Entry.subject_id, Voucher.voucher_date,
            Voucher.voucher_no, Entry.summary, Entry.direction, Entry.amount,
        )
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(*conditions)
        .order_by(Subject.code, Voucher.voucher_date, seq_expr(Voucher.voucher_no), Entry.id)
        .offset((current_page - 1) * size)
        .limit(size)
    ).all()

    out_rows = []
    for vid, sid, vdate, vno, esummary, edir, eamount in selected:
        subj_entry = catalog.by_id[int(sid)]
        amount = eamount or _ZERO
        out_rows.append({
            "voucher_id": int(vid),
            "subject_id": subj_entry.id,
            "subject_code": subj_entry.code,
            "subject_name": subj_entry.name,
            "date": iso(vdate),
            "voucher_no": vno,
            "summary": esummary or "",
            "debit": _money_view(amount if edir == "DEBIT" else _ZERO, numeric),
            "credit": _money_view(amount if edir == "CREDIT" else _ZERO, numeric),
        })

    totals_stmt = (
        select(
            Subject.id, Subject.code, Subject.name, Subject.parent_id, Subject.level,
            func.count(Entry.id),
            func.sum(Entry.amount).filter(Entry.direction == "DEBIT"),
            func.sum(Entry.amount).filter(Entry.direction == "CREDIT"),
        )
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(*conditions)
        .group_by(Subject.id, Subject.code, Subject.name, Subject.parent_id, Subject.level)
        .order_by(Subject.code)
    )
    leaf_totals = [
        {
            "subject_id": int(sid),
            "subject_code": code,
            "subject_name": name,
            "parent_id": int(parent_id) if parent_id else None,
            "level": int(level or 1),
            "entries": int(entries),
            "_debit": debit or _ZERO,
            "_credit": credit or _ZERO,
        }
        for sid, code, name, parent_id, level, entries, debit, credit in db.execute(totals_stmt).all()
    ]
    total = sum(row["entries"] for row in leaf_totals)
    subject_totals = _with_parent_subtotals(db, leaf_totals, numeric, catalog=catalog)

    if not exclude_carry_forward:
        notes.append("本次含损益结转凭证，统计收入/费用可能被冲平或重复。")
    coverage = voucher_coverage(db, book_id, [target_period])
    cov_note = coverage_note(coverage)
    if cov_note:
        notes.insert(0, cov_note)

    return {
        "mode": "prefix",
        "book_id": book_id,
        "year": target_period.year,
        "period": target_period.code,
        "from_period": target_period.code,
        "to_period": target_period.code,
        "code_prefix": (str(code_prefix).strip() if code_prefix and str(code_prefix).strip() else None),
        "carry_forward_excluded": bool(exclude_carry_forward),
        "subject_totals": subject_totals,
        "rows": out_rows,
        "total": total,
        "page": current_page,
        "page_size": size,
        "paging": paging_block(
            page=current_page, requested=page_size, effective=size,
            returned=len(out_rows), total=total,
        ),
        "coverage": coverage,
        "notes": notes,
    }


_DESC_LEDGER_DETAIL = (
    "统一科目明细账（合并原单科目滚动明细账 + 月度科目前缀明细表；不传期间时取账套当前在记的那一期），按入参自动分流："
    "① 单末级科目模式（传 subject_code 或 subject_id，跨年首选 subject_code）：返回每笔后滚动余额 book_balance（带符号，借正贷负）、"
    "全科目 summary（含 closing_abs+side）、逐月 periods（含结转），支持 from_period='earliest'、"
    "keyword 摘要拆户（单户小计在 filtered_summary/filtered_balance，共户科目必用）与 include_counterparty；"
    "② 多科目/子树月度明细模式（传 code_prefix 或 subject_ids）：返回单期间逐笔明细与 subject_totals（含父级小计 is_subtotal=true，"
    "勿将小计与末级重复相加），exclude_carry_forward 默认 true（剔除损益结转，与 search_vouchers/ledger_balance 相反）。"
    "整本账自由检索用 search_vouchers；列表在 rows[]，分页看 paging。"
)


@mcp_tool(name="query_ledger_detail", description=_DESC_LEDGER_DETAIL)
def query_ledger_detail(
    ctx: Context,
    book: BookRef,
    subject_code: Annotated[LooseText, Field(description="单末级科目编码（跨年首选，自动进入单科目滚动明细模式）")] = None,
    subject_id: Annotated[Optional[DbId], Field(description="单末级科目 id（年度专属、不可跨年；跨年请传 subject_code）")] = None,
    code_prefix: Annotated[LooseText, Field(description="科目编码前缀（如 '5602'，自动进入多科目月度明细+父级小计模式）")] = None,
    subject_ids: Annotated[Optional[list[DbId]], Field(
        max_length=settings.mcp_max_subjects,
        description=f"多科目 id 列表（最多 {settings.mcp_max_subjects} 个，自动进入多科目月度明细模式）",
    )] = None,
    period: Period = None,
    from_period: FromPeriod = None,
    period_id: Annotated[Optional[DbId], Field(description="期间 id（与 period 二选一，id 优先）")] = None,
    keyword: Annotated[LooseText, Field(description="单科目模式下按摘要关键词拆户（空格 AND，如租户名）")] = None,
    exclude_carry_forward: Annotated[bool, Field(description="多科目模式下剔除损益结转（默认 true）")] = True,
    include_counterparty: Annotated[bool, Field(description="单科目模式下附带对侧科目与 counterparty_cash")] = False,
    order: Annotated[str, Field(
        description="单科目模式分录排序：asc/desc（默认 asc）",
        json_schema_extra={"enum": ["asc", "desc"]},
    )] = "asc",
    fields: Annotated[Optional[list[str]], Field(description="单科目模式可选列裁剪")] = None,
    page: Page = 1,
    page_size: DetailPageSize = DETAIL_PAGE_SIZE,
) -> LedgerDetailResult:
    tc = current_tool_context(ctx)
    resolved_book = resolve_book(tc, book)

    has_single = bool(subject_id is not None or (subject_code and str(subject_code).strip()))
    has_prefix = bool(subject_ids or (code_prefix and str(code_prefix).strip()))

    if has_single and has_prefix:
        raise McpBadRequest(
            "不能同时传单科目参数（subject_code/subject_id）与多科目参数（code_prefix/subject_ids），请二选一。"
        )
    if not has_single and not has_prefix:
        raise McpBadRequest(
            "请指定 subject_code / subject_id（单科目滚动明细）或 code_prefix / subject_ids（多科目月度明细）；"
            "整本账检索请用 search_vouchers。"
        )

    if has_single:
        data = run_account_ledger(
            tc, resolved_book,
            subject_id=subject_id, subject_code=subject_code,
            period=period, from_period=from_period, period_id=period_id,
            keyword=keyword, include_counterparty=include_counterparty,
            periods_mode="auto", format="json", fields=fields,
            order=order, page=page, page_size=page_size, compress="none",
        )
        notes = data.pop("notes")
        tc.count(data["total"])
        return envelope(LedgerDetailResult, caliber="ledger_detail", notes=notes, **data)

    bad_prefix_params: list[str] = []
    if from_period is not None and str(from_period).strip():
        bad_prefix_params.append("from_period")
    if keyword is not None and str(keyword).strip():
        bad_prefix_params.append("keyword")
    if include_counterparty:
        bad_prefix_params.append("include_counterparty")
    if order != "asc":
        bad_prefix_params.append("order")
    if fields is not None:
        bad_prefix_params.append("fields")
    if bad_prefix_params:
        raise McpBadRequest(
            f"多科目/前缀明细模式（code_prefix/subject_ids）仅支持单期间汇总，不支持：{'、'.join(bad_prefix_params)}；"
            "跨期、关键词或排序筛选请改用单科目 subject_code 或 search_vouchers。"
        )

    data = _run_prefix_detail(
        tc, resolved_book,
        code_prefix=code_prefix, subject_ids=subject_ids,
        period=period, period_id=period_id,
        exclude_carry_forward=exclude_carry_forward,
        numeric=False, page=page, page_size=page_size,
    )
    notes = data.pop("notes")
    tc.count(data["total"])
    return envelope(LedgerDetailResult, caliber="ledger_detail", notes=notes, **data)


def register(server) -> None:
    add_readonly_tool(server, query_ledger_detail, name="query_ledger_detail", title="查询科目明细账")


__all__ = ["_DESC_LEDGER_DETAIL", "query_ledger_detail", "register", "run_account_ledger"]
