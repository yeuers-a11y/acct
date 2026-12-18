"""MCP v2 统一资金线工具：get_fund_line（覆盖普通账户与跨账套共享卡，支持 side=bank|book|both）。"""
from calendar import monthrange
from decimal import Decimal
from typing import Annotated, Any, Literal, Optional, Union, get_args

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import func, or_, select

from app.bankstatement import fundline
from app.core.deps import DB_INT_MAX
from app.mcp.caliber import (
    McpPeriodError,
    check_enum,
    clamp_page,
    clamp_page_size,
    current_period,
    money_str,
    money_value,
)
from app.mcp.errors import (
    McpBadRequest,
    McpError,
    McpForbiddenError,
    McpInternalError,
    McpNotFoundError,
    McpNotSupportedError,
)
from app.mcp.schemas import UnifiedFundLineResult
from app.mcp.tools._detail_common import _money_param
from app.mcp.tools.base import (
    DateStr,
    DbId,
    LooseText,
    OptionalBookRef,
    Page,
    DETAIL_PAGE_SIZE,
    DetailPageSize,
    Period,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    require_book,
    resolve_book,
)
from app.models import BankStatement, Subject

FundRowStatus = Literal["OPEN", "POSTED", "IGNORED", "REVIEW"]

_FUND_LINE_DEFAULT_FIELDS = [
    "tx_date", "direction", "amount", "balance", "summary", "counterparty_name", "status",
]
_FUND_LINE_ALL_FIELDS = {
    "id", "tx_date", "date", "tx_time", "direction", "amount", "balance",
    "summary", "purpose", "counterparty_name", "counterparty_account",
    "status", "before_balance", "matched_voucher_id", "matched_voucher_status",
    "source_count", "ownership", "owner_book_id", "owner_name", "reconciled",
}


def _shared_issue_kind(issue: dict) -> str:
    return str(issue.get("kind") or "SHARED_CARD_ISSUE").upper()


def _shared_issue_message(issue: dict, kind: str, row: Optional[dict]) -> str:
    message = str(issue.get("message") or "").strip()
    if message:
        return message
    parts: list[str] = []
    if row and row.get("tx_date"):
        parts.append("交易 " + " ".join(
            str(row.get(key) or "") for key in ("tx_date", "tx_time")
        ).strip())
    tx_id = issue.get("transaction")
    if tx_id:
        parts.append(f"交易 {tx_id}")
    for key, label in (
        ("transactions", "相关交易"),
        ("rows", "相关行"),
        ("month", "月份"),
        ("book_id", "账套"),
        ("previous_balance", "上笔余额"),
        ("next_before_balance", "本笔发生前余额"),
        ("difference", "差额"),
    ):
        value = issue.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, (list, tuple)):
            value = "、".join(str(item) for item in list(value)[:5])
        parts.append(f"{label} {value}")
    return f"共享卡资金线异常 {kind}" + ("：" + "，".join(parts) if parts else "")


def _shared_issue_view(issue: dict, row: Optional[dict]) -> dict:
    kind = _shared_issue_kind(issue)

    def text(value) -> str:
        return "" if value is None else str(value)

    def opt_text(value) -> Optional[str]:
        return None if value is None else str(value)

    amount = (row or {}).get("amount")
    if amount is None:
        amount = issue.get("amount")
    return {
        "kind": kind,
        "severity": "error" if kind in fundline._CHAIN_BREAK_KINDS else "warning",
        "message": _shared_issue_message(issue, kind, row),
        "tx_date": text((row or {}).get("tx_date") or issue.get("tx_date")),
        "tx_time": text((row or {}).get("tx_time") or issue.get("tx_time")),
        "statement_filename": text(issue.get("statement_filename")),
        "direction": text((row or {}).get("direction") or issue.get("direction")),
        "amount": opt_text(amount),
        "previous_balance": opt_text(issue.get("previous_balance")),
        "expected_balance": opt_text(issue.get("expected_balance")),
        "actual_balance": opt_text(issue.get("actual_balance") or issue.get("next_before_balance")),
        "difference": opt_text(issue.get("difference")),
    }


def _shared_chain_issues(issues: list[dict], rows: list[dict]) -> tuple[list[dict], int, int]:
    rows_by_id = {str(row.get("id")): row for row in rows}
    views: list[dict] = []
    broken = unverifiable = 0
    for raw in issues:
        issue = raw if isinstance(raw, dict) else {"kind": str(raw)}
        tx_id = issue.get("transaction")
        if tx_id is None:
            tx_ids = issue.get("transactions") or []
            if isinstance(tx_ids, (list, tuple)) and tx_ids:
                tx_id = tx_ids[0]
        row = rows_by_id.get(str(tx_id)) if tx_id is not None else None
        view = _shared_issue_view(issue, row)
        views.append(view)
        if view["kind"] in fundline._CHAIN_BREAK_KINDS:
            broken += 1
        if view["kind"] in fundline._UNVERIFIABLE_KINDS:
            unverifiable += 1
    return views, broken, unverifiable


def _shared_card_of_subject(tc, book_id: int, subject_code: Optional[str]) -> Optional[dict]:
    """这个科目是否登记在某张共享卡上。

    ``subject_code`` 由 ``_resolve_fund_target`` 带回（科目不属于该账套时为 ``None``）
    —— 那一步已经把科目行读出来了，这里不再按 id 回库查一遍编码。
    """
    if not subject_code:
        return None
    try:
        from app.mcp.tools.sharedcard import card_for_subject

        return card_for_subject(tc, book_id, subject_code)
    except (McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError):
        return None


def _fund_line_columns(fields: Optional[list[str]]) -> list[str]:
    if not fields:
        return list(_FUND_LINE_DEFAULT_FIELDS)
    cols: list[str] = []
    for raw in fields:
        name = str(raw or "").strip()
        if not name:
            continue
        if name not in _FUND_LINE_ALL_FIELDS:
            raise McpBadRequest(
                f"fields 不支持 {name!r}；可选：{', '.join(sorted(_FUND_LINE_ALL_FIELDS))}"
            )
        if name not in cols:
            cols.append(name)
    if not cols:
        raise McpBadRequest("fields 不能为空")
    return cols


def _fund_line_tsv(rows: list[dict], fields: Optional[list[str]]) -> str:
    cols = _fund_line_columns(fields)
    lines = ["\t".join(cols)]
    for r in rows:
        vals = []
        for col in cols:
            v = r.get(col)
            if isinstance(v, bool):
                v = "true" if v else "false"
            vals.append("" if v is None else str(v).replace("\t", " ").replace("\n", " "))
        lines.append("\t".join(vals))
    return "\n".join(lines)


def _validate_period_str(period: str) -> tuple[int, int]:
    m = str(period).strip()
    if len(m) != 7 or m[4] != "-" or not m[:4].isdigit() or not m[5:].isdigit():
        raise McpBadRequest(f"period 须为 YYYY-MM，收到 {period!r}")
    y, mo = int(m[:4]), int(m[5:])
    if not (1 <= mo <= 12) or y < 1900:
        raise McpBadRequest(f"period 须为 YYYY-MM，收到 {period!r}")
    return y, mo


def _resolve_fund_target(
    tc,
    *,
    source: Optional[str],
    book: Optional[Union[int, str]],
    subject_code: Optional[str],
    card_id: Optional[int],
    period: Optional[str],
    from_date: Optional[str] = None,
    to_date: Optional[str] = None,
) -> tuple[str, dict[str, Any]]:
    """解析资金线目标，返回 ``('SHARED_CARD', {'card_id': ...})`` 或 ``('ACCOUNT', {'book': ..., 'subject_id': ..., 'subject_code': ...})``。"""
    if card_id is not None:
        if not 1 <= int(card_id) <= DB_INT_MAX:
            raise McpBadRequest("共享卡编号超出数据库整数范围")
        return "SHARED_CARD", {"card_id": int(card_id)}

    if source and str(source).strip():
        raw = str(source).strip()
        if raw.startswith("shared_card:"):
            try:
                cid = int(raw.removeprefix("shared_card:"))
            except ValueError as exc:
                raise McpBadRequest("source 无效（期望 shared_card:<数字>）") from exc
            if not 1 <= cid <= DB_INT_MAX:
                raise McpBadRequest("共享卡编号超出数据库整数范围")
            return "SHARED_CARD", {"card_id": cid}
        if raw.startswith("account:"):
            try:
                _k, raw_bid, raw_sid = raw.split(":", 2)
                bid, sid = int(raw_bid), int(raw_sid)
            except ValueError as exc:
                raise McpBadRequest("source 无效（期望 account:<book_id>:<subject_id>）") from exc
            if not 1 <= sid <= DB_INT_MAX:
                raise McpBadRequest("科目编号超出数据库整数范围")
            book_obj = require_book(tc, bid)
            subj = tc.db.get(Subject, sid)
            s_code = subj.code if (subj is not None and int(subj.book_id) == int(book_obj.id)) else None
            return "ACCOUNT", {"book": book_obj, "subject_id": sid, "subject_code": s_code}
        raise McpBadRequest("source 须为 account:<book_id>:<subject_id> 或 shared_card:<card_id>")

    if book is not None and subject_code and str(subject_code).strip():
        book_obj = resolve_book(tc, book)
        code = str(subject_code).strip()
        target_year = None
        if period:
            target_year, _ = _validate_period_str(period)
        elif from_date or to_date:
            try:
                d_start, d_end = fundline.parse_date_range(from_date, to_date)
            except ValueError as exc:
                raise McpBadRequest(str(exc)) from exc
            anchor = d_end or d_start
            if anchor is not None:
                target_year = anchor.year
        if target_year is None:
            cur = current_period(tc.db, book_obj.id)
            target_year = cur.year if cur is not None else int(book_obj.start_year)
        subj = tc.db.scalar(
            select(Subject).where(
                Subject.book_id == book_obj.id,
                Subject.year == target_year,
                Subject.code == code,
            )
        )
        if subj is None:
            subj = tc.db.scalar(
                select(Subject)
                .where(Subject.book_id == book_obj.id, Subject.code == code)
                .order_by(Subject.year.desc())
                .limit(1)
            )
        if subj is None:
            raise McpNotFoundError(f"账套「{book_obj.name}」中未找到科目编码 {code}")
        return "ACCOUNT", {"book": book_obj, "subject_id": int(subj.id), "subject_code": subj.code}

    raise McpBadRequest(
        "请指定资金源：传 source（如 'account:31:45811' / 'shared_card:3'）、"
        "card_id，或同时传 book + subject_code（如 book='星悦荟', subject_code='100201'）。"
    )


def _run_shared_card_bank(
    tc,
    card_id: int,
    *,
    period: Optional[str],
    page: int,
    page_size: Optional[int],
    order: str,
    kw: str,
    want_dir: Optional[str],
    min_amt: Optional[Decimal],
    max_amt: Optional[Decimal],
    fmt: str,
    fields: Optional[list[str]],
    ignored_params: list[str],
    redirected: bool = False,
) -> dict[str, Any]:
    from app.mcp.tools.sharedcard import fund_line_of

    current_page, size = clamp_page(page), clamp_page_size(page_size)
    payload = fund_line_of(
        tc, int(card_id), month=period, page=current_page, page_size=size,
        order=order, keyword=kw or None, direction=want_dir,
        min_amount=min_amt, max_amount=max_amt,
    )
    size = int(payload.get("page_size") or size)
    raw_rows = list(payload.get("rows") or [])
    card = payload.get("card") or {}
    totals = payload.get("totals") or {}
    chain = payload.get("chain") or {}
    rows = [{
        "id": row.get("id"), "tx_date": row.get("tx_date"), "date": row.get("tx_date"),
        "tx_time": row.get("tx_time"), "direction": row.get("direction"),
        "amount": row.get("amount"), "balance": row.get("balance"),
        "summary": row.get("summary"), "purpose": row.get("purpose"),
        "counterparty_name": row.get("counterparty"), "counterparty_account": "",
        "source_count": row.get("source_count") or 0,
        "ownership": row.get("ownership"), "owner_book_id": row.get("owner_book_id"),
        "owner_name": row.get("owner_name"), "reconciled": row.get("reconciled"),
        "before_balance": row.get("before_balance"),
    } for row in raw_rows]
    total = int(payload.get("total") or 0)
    chain_issues = list(chain.get("issues") or [])
    issue_views, preview_broken, preview_unverifiable = _shared_chain_issues(chain_issues, rows)
    issue_total = int(chain.get("issue_count") or len(chain_issues))
    broken_count = int(chain["broken_count"]) if chain.get("broken_count") is not None else preview_broken
    unverifiable_count = int(chain["unverifiable_count"]) if chain.get("unverifiable_count") is not None else preview_unverifiable
    chain_status = "BROKEN" if broken_count else ("OK" if chain.get("ok") else "UNVERIFIABLE")
    bank_available = payload.get("bank_available") is not False

    notes: list[str] = []
    if not bank_available:
        notes.append("该共享卡没有可读的对账单流水（银行侧为空）。")
    if redirected or ignored_params:
        extra = f"，以下参数没有用上（已忽略）：{', '.join(ignored_params)}" if ignored_params else ""
        notes.append(
            f"该科目属于共享卡「{card.get('name') or card_id}」，已自动按整张共享卡口径查询{extra}；"
            "查账面侧或双侧对照可传 side='book' 或 side='both'。"
        )
    if issue_total > len(chain_issues):
        notes.append(f"仅返回前 {len(chain_issues)} 条余额链异常（issue_count={issue_total}）。")

    table = None
    returned_rows = len(rows)
    if fmt == "tsv":
        table = _fund_line_tsv(rows, fields)
        notes.append(f"format=tsv：数据在 table（列 {','.join(_fund_line_columns(fields))}），rows 为空。")
        rows = []

    income_str = totals.get("income") or "0.00"
    expense_str = totals.get("expense") or "0.00"
    return {
        "source_id": f"shared_card:{card_id}",
        "kind": "SHARED_CARD",
        "name": card.get("name") or "",
        "bank_name": card.get("bank_name") or "",
        "bank_account_no": card.get("account_no") or "",
        "card": card,
        "members": payload.get("members") or [],
        "bank_available": bank_available,
        "from_date": (payload.get("scope") or {}).get("from_date") or "",
        "to_date": (payload.get("scope") or {}).get("to_date") or "",
        "summary": {
            "transaction_count": int(totals.get("count") or total),
            "raw_row_count": int(totals.get("raw_row_count") or total),
            "merged_source_count": int(totals.get("merged_source_count") or 0),
            "statement_count": int(totals.get("statement_count") or 0),
            "income_total": income_str,
            "expense_total": expense_str,
            "net_change": money_str(money_value(income_str) - money_value(expense_str)),
            "opening_balance": (totals.get("opening") or None),
            "closing_balance": (totals.get("closing") or None),
            "chain_status": chain_status,
            "issue_count": issue_total,
            "broken_count": broken_count,
            "unverifiable_count": unverifiable_count,
        },
        "rows": rows,
        "issues": issue_views,
        "ignored_params": ignored_params,
        "table": table,
        "total": total,
        "page": int(payload.get("page") or current_page),
        "page_size": size,
        "returned": returned_rows,
        "notes": notes,
    }


def _tx_date_bound(transactions: list[dict[str, Any]], pick) -> Optional[str]:
    dates = [str(t.get("tx_date"))[:10] for t in transactions if t.get("tx_date")]
    return pick(dates) if dates else None


#: 账面侧自动对齐时最多展开的会计期间数：对账单跨年太久时宁可退回旧口径，
#: 也不要一次把几十期明细拉出来。
_ALIGN_MAX_PERIODS = 24


def _statement_period_span(bank_data: Optional[dict[str, Any]]) -> Optional[tuple[str, str]]:
    """银行侧实际流水覆盖的会计期间 ``(起, 止)``（``YYYY-MM``）；没有流水或跨度过大返回 ``None``。"""
    if not bank_data:
        return None
    lo, hi = bank_data.get("tx_date_min"), bank_data.get("tx_date_max")
    if not lo or not hi:
        return None
    try:
        y1, m1 = int(lo[:4]), int(lo[5:7])
        y2, m2 = int(hi[:4]), int(hi[5:7])
    except (TypeError, ValueError):
        return None
    span = (y2 * 12 + m2) - (y1 * 12 + m1) + 1
    if not 1 <= span <= _ALIGN_MAX_PERIODS:
        return None
    return lo[:7], hi[:7]


def _run_account_bank(
    tc,
    book,
    subject_id: int,
    *,
    period: Optional[str],
    from_date: Optional[str],
    to_date: Optional[str],
    statuses: Optional[set[str]],
    want_dir: Optional[str],
    kw: str,
    min_amt: Optional[Decimal],
    max_amt: Optional[Decimal],
    include_sources: bool,
    order: str,
    fmt: str,
    fields: Optional[list[str]],
    page: int,
    page_size: Optional[int],
) -> dict[str, Any]:
    book_id = book.id
    eff_from, eff_to = from_date, to_date
    if period is not None:
        y, mo = _validate_period_str(period)
        eff_from = f"{y:04d}-{mo:02d}-01"
        eff_to = f"{y:04d}-{mo:02d}-{monthrange(y, mo)[1]:02d}"
    try:
        start, end = fundline.parse_date_range(eff_from, eff_to)
        line = fundline.account_line(tc.db, book_id, subject_id, start, end)
    except ValueError as exc:
        raise McpBadRequest(str(exc)) from exc

    transactions = line["transactions"]
    if statuses is not None:
        transactions = [row for row in transactions if row["status"] in statuses]
    if want_dir is not None:
        transactions = [row for row in transactions if row.get("direction") == want_dir]
    if kw:
        transactions = [
            row for row in transactions
            if kw in (row.get("summary") or "").casefold()
            or kw in (row.get("purpose") or "").casefold()
            or kw in (row.get("counterparty_name") or "").casefold()
        ]
    if min_amt is not None or max_amt is not None:
        filtered = []
        for row in transactions:
            amt = money_value(row.get("amount"))
            if min_amt is not None and amt < min_amt:
                continue
            if max_amt is not None and amt > max_amt:
                continue
            filtered.append(row)
        transactions = filtered

    total = len(transactions)
    current_page, size = clamp_page(page), clamp_page_size(page_size)
    begin = (current_page - 1) * size
    if order == "desc":
        transactions = list(reversed(transactions))
    rows = []
    for row in transactions[begin:begin + size]:
        item = dict(row, id=str(row.get("id")), date=row.get("tx_date"))
        if not include_sources:
            item["sources"] = []
        rows.append(item)

    notes: list[str] = []
    broken = int(line["summary"].get("broken_count") or 0)
    unverifiable = int(line["summary"].get("unverifiable_count") or 0)
    if broken or unverifiable:
        notes.append(f"余额链有 {broken} 处断点、{unverifiable} 处无法校验（见 issues）。")

    bank_available = bool(line["transactions"]) or int(line["summary"].get("statement_count") or 0) > 0
    if not total and not line["transactions"]:
        subj = tc.db.get(Subject, int(subject_id))
        ever = 0
        if subj is not None:
            aliases = [row.id for row in fundline._account_aliases(tc.db, book_id, subj)]
            code_cond = [BankStatement.account_subject_code == subj.code] if subj.code else []
            id_cond = [BankStatement.account_subject_id.in_(aliases)] if aliases else []
            if code_cond or id_cond:
                ever = int(tc.db.scalar(
                    select(func.count(BankStatement.id)).where(
                        BankStatement.book_id == book_id, or_(*(id_cond + code_cond)),
                    )
                ) or 0)
        in_window = int(line["summary"].get("statement_count") or 0)
        if ever == 0:
            bank_available = False
            notes.append("该账户从未导入过对账单（银行侧为空，不代表无收支）。")
        elif in_window == 0:
            notes.append(f"该账户共导入过对账单（{ever} 份），但本次日期窗口内没有对账单。")
        else:
            notes.append("本次窗口内的对账单未解析出流水行。")
    elif not total:
        if statuses is not None:
            notes.append("完整范围内有银行流水，但没有符合当前状态筛选条件的记录。")
        else:
            notes.append("完整范围内有银行流水，但没有符合筛选条件的记录。")

    table = None
    returned_rows = len(rows)
    if fmt == "tsv":
        table = _fund_line_tsv(rows, fields)
        notes.append(f"format=tsv：数据在 table（列 {','.join(_fund_line_columns(fields))}），rows 为空。")
        rows = []

    return {
        "source_id": f"account:{book_id}:{line['account_subject_id']}",
        "kind": "ACCOUNT",
        "name": line["account_name"],
        "bank_name": line.get("bank_name") or "",
        "bank_account_no": line.get("bank_account_no") or "",
        "bank_available": bank_available,
        "from_date": line["from_date"],
        "to_date": line["to_date"],
        # 银行侧**实际有流水**的首末日期（不受筛选影响）：side='both' 不传期间时
        # 账面侧按它对齐会计期间，两侧才在比同一段时间。
        "tx_date_min": _tx_date_bound(line["transactions"], min),
        "tx_date_max": _tx_date_bound(line["transactions"], max),
        "summary": line["summary"],
        "rows": rows,
        "issues": line["issues"],
        "ignored_params": [],
        "table": table,
        "total": total,
        "page": current_page,
        "page_size": size,
        "returned": returned_rows,
        "notes": notes,
    }


def _build_comparison(
    bank_summary: Optional[dict],
    book_summary: Optional[dict],
    bank_available: bool,
    *,
    skip_diff: bool = False,
) -> dict[str, Any]:
    raw_bank_closing = (bank_summary or {}).get("closing_balance") if bank_available else None
    bank_closing = raw_bank_closing if raw_bank_closing not in (None, "") else None
    raw_book_closing = (book_summary or {}).get("closing")
    book_closing = raw_book_closing if raw_book_closing not in (None, "") else None
    diff = None
    if not skip_diff and bank_closing is not None and book_closing is not None:
        diff = money_str(money_value(book_closing) - money_value(bank_closing))
    raw_inflow = (bank_summary or {}).get("income_total") if bank_available else None
    raw_outflow = (bank_summary or {}).get("expense_total") if bank_available else None
    return {
        "bank_available": bank_available,
        "bank_closing": bank_closing,
        "book_closing": book_closing,
        "book_closing_abs": (book_summary or {}).get("closing_abs"),
        "book_side": (book_summary or {}).get("side"),
        "closing_diff_book_minus_bank": diff,
        "bank_inflow": raw_inflow if raw_inflow not in (None, "") else None,
        "bank_outflow": raw_outflow if raw_outflow not in (None, "") else None,
        "book_debit": (book_summary or {}).get("debit"),
        "book_credit": (book_summary or {}).get("credit"),
        "bank_tx_count": int((bank_summary or {}).get("transaction_count") or 0) if bank_available else 0,
        "book_entry_count": int((book_summary or {}).get("entry_count") or 0),
    }


_DESC_FUND_LINE = (
    "统一读取银行账户或跨账套共享卡的资金线，支持 side='bank'（银行流水 rows[]，默认）/ 'book'（账面明细 book_rows[]）/ 'both'（一次返回双侧汇总与原始差额对照）。"
    "资金源支持三种传法：source（'account:<book_id>:<subject_id>' 或 'shared_card:<card_id>'）、card_id，或 book + subject_code。"
    "若普通账户科目登记在共享卡上，自动按整张共享卡口径改道（被忽略参数列在 ignored_params）。"
    "期间统一用 period（YYYY-MM），普通账户也支持 from_date/to_date（与 period 互斥）。"
    "银行侧 direction=IN/OUT、status=POSTED 仅表已关联凭证；余额链断点看 chain_status=BROKEN 与 issues[]。"
    "账面侧 direction=DEBIT/CREDIT（收钱=借方，与银行相反）、reconciled=是否进入有效核对组；"
    "side='both' 给出的 comparison.closing_diff_book_minus_bank 仅是待查线索，不等于错账结论（共享卡登记科目可能含现金或跨账业务）。"
)


@mcp_tool(name="get_fund_line", description=_DESC_FUND_LINE)
def get_fund_line(
    ctx: Context,
    source: Annotated[Optional[str], Field(description="资金源 id：account:<book_id>:<subject_id> 或 shared_card:<card_id>")] = None,
    book: OptionalBookRef = None,
    subject_code: Annotated[LooseText, Field(description="银行科目编码（与 book 配合免查 source_id，如 '100201'）")] = None,
    card_id: Annotated[Optional[DbId], Field(description="共享卡 id（等价 source='shared_card:<id>'）")] = None,
    side: Annotated[Literal["bank", "book", "both"], Field(
        description="查询侧：bank（银行流水，默认）/ book（账面明细）/ both（双侧并排对照）",
    )] = "bank",
    period: Period = None,
    from_date: DateStr = None,
    to_date: DateStr = None,
    row_status: Annotated[Optional[Union[FundRowStatus, Annotated[list[FundRowStatus], Field(min_length=1)]]], Field(
        description="仅普通账户银行侧：OPEN/POSTED/IGNORED/REVIEW 单值或数组（仅筛 rows，不动 summary）"
    )] = None,
    reconciled: Annotated[Optional[bool], Field(description="仅共享卡账面侧：按是否已核对筛选")] = None,
    keyword: Annotated[LooseText, Field(description="按摘要/附言/对方户名模糊筛选")] = None,
    direction: Annotated[Optional[str], Field(description="银行侧 IN/OUT，账面侧 DEBIT/CREDIT")] = None,
    min_amount: Annotated[Optional[Union[str, Decimal]], Field(description="金额下界（银行侧）")] = None,
    max_amount: Annotated[Optional[Union[str, Decimal]], Field(description="金额上界（银行侧）")] = None,
    include_sources: Annotated[bool, Field(description="是否返回每笔银行流水的原始对账单来源 sources[]")] = False,
    order: Annotated[str, Field(
        description="排序：asc（默认）/ desc",
        json_schema_extra={"enum": ["asc", "desc"]},
    )] = "asc",
    page: Page = 1,
    page_size: DetailPageSize = DETAIL_PAGE_SIZE,
) -> UnifiedFundLineResult:
    side_mode = check_enum(side, ("bank", "book", "both"), "side")
    order = check_enum(order, ("asc", "desc"), "order")
    fmt = "json"
    fields = None
    periods_mode = "auto"
    min_amt = _money_param(min_amount, "min_amount")
    max_amt = _money_param(max_amount, "max_amount")
    if min_amt is not None and max_amt is not None and min_amt > max_amt:
        raise McpBadRequest("min_amount 不能大于 max_amount")
    kw = str(keyword).strip().casefold() if keyword and str(keyword).strip() else ""

    statuses = None
    if row_status is not None:
        values = [row_status] if isinstance(row_status, str) else row_status
        if not isinstance(values, list) or not values or any(
            not isinstance(v, str) or v not in get_args(FundRowStatus) for v in values
        ):
            raise McpBadRequest("row_status 请传 OPEN / POSTED / IGNORED / REVIEW 单值或非空数组")
        statuses = set(values)

    if period is not None and (from_date or to_date):
        raise McpBadRequest("period 与 from_date / to_date 互斥，请二选一。")

    want_bank_dir = None
    want_book_dir = None
    if direction is not None and str(direction).strip():
        d_up = str(direction).strip().upper()
        if side_mode == "bank":
            want_bank_dir = check_enum(d_up, ("IN", "OUT"), "direction")
        elif side_mode == "book":
            want_book_dir = check_enum(d_up, ("DEBIT", "CREDIT"), "direction")
        else:
            if d_up in ("IN", "OUT"):
                want_bank_dir = d_up
            elif d_up in ("DEBIT", "CREDIT"):
                want_book_dir = d_up
            else:
                raise McpBadRequest("direction 请传 IN/OUT（银行侧）或 DEBIT/CREDIT（账面侧）")

    tc = current_tool_context(ctx)
    kind, target = _resolve_fund_target(
        tc, source=source, book=book, subject_code=subject_code, card_id=card_id,
        period=period, from_date=from_date, to_date=to_date,
    )

    # 检查普通账户是否登记在共享卡上 → 自动改道至共享卡
    ignored_params: list[str] = []
    redirected = False
    redirected_card_name: Optional[str] = None
    if kind == "ACCOUNT":
        card = _shared_card_of_subject(tc, target["book"].id, target.get("subject_code"))
        if card is not None:
            if statuses is not None:
                raise McpBadRequest("该科目属于共享卡，整张卡不支持 row_status 筛选，请省略该参数。")
            ignored_params = [n for n, g in (("from_date", from_date), ("to_date", to_date)) if g]
            redirected = True
            redirected_card_name = str(card.get("name") or card["id"])
            kind = "SHARED_CARD"
            target = {"card_id": int(card["id"])}

    if kind == "SHARED_CARD":
        cid = target["card_id"]
        if statuses is not None:
            raise McpBadRequest("共享卡不支持 row_status 筛选，请省略该参数。")
        if (from_date or to_date) and not ignored_params:
            raise McpBadRequest("共享卡请使用 period（YYYY-MM），不支持 from_date / to_date。")

        member_book_id = resolve_book(tc, book).id if (book is not None and (source or card_id is not None)) else None
        bank_data = None
        book_data = None
        notes: list[str] = []

        if side_mode in ("bank", "both"):
            bank_data = _run_shared_card_bank(
                tc, cid, period=period, page=page, page_size=page_size, order=order,
                kw=kw, want_dir=want_bank_dir, min_amt=min_amt, max_amt=max_amt,
                fmt=(fmt if side_mode == "bank" else "json"), fields=fields,
                ignored_params=ignored_params,
                redirected=redirected,
            )
            notes.extend(bank_data["notes"])

        if side_mode in ("book", "both"):
            from app.mcp.tools.sharedcard import run_shared_card_ledger_line

            if side_mode == "book" and (redirected or ignored_params):
                extra = f"，以下参数没有用上（已忽略）：{', '.join(ignored_params)}" if ignored_params else ""
                notes.append(
                    f"该科目属于共享卡「{redirected_card_name or cid}」，已自动按整张共享卡口径查询{extra}。"
                )

            book_data = run_shared_card_ledger_line(
                tc, cid, book_id=member_book_id, period=period,
                reconciled=reconciled, direction=want_book_dir,
                keyword=keyword, order=order,
                periods_mode=periods_mode, page=page, page_size=page_size,
            )
            notes.extend(book_data["notes"])

        comparison = None
        if side_mode == "both" and bank_data and book_data:
            comparison = _build_comparison(
                bank_data["summary"],
                book_data["summary"],
                bank_data["bank_available"],
                skip_diff=(member_book_id is not None),
            )
            if member_book_id is not None:
                notes.append(
                    "双侧对比口径提醒：账面侧仅筛选单个成员账套，银行侧仍为整张共享卡，"
                    "两侧范围不对等，未直接计算 closing_diff_book_minus_bank。"
                )
            else:
                notes.append("双侧对比口径提醒：账面侧为各成员登记科目合计（可能含非本卡业务），差额仅为待查线索，不等于错账。")

        primary_total = (bank_data["total"] if bank_data else 0) if side_mode != "book" else (book_data["total"] if book_data else 0)
        primary_page = (bank_data["page"] if bank_data else book_data["page"])
        primary_size = (bank_data["page_size"] if bank_data else book_data["page_size"])
        primary_ret = (bank_data["returned"] if bank_data else len(book_data["rows"]))
        tc.count(primary_total)
        primary_paging = paging_block(
            page=primary_page, requested=page_size, effective=primary_size,
            returned=primary_ret, total=primary_total,
        )
        book_total = book_data["total"] if (side_mode == "both" and book_data is not None) else None
        book_paging = (
            paging_block(
                page=book_data["page"],
                requested=page_size,
                effective=book_data["page_size"],
                returned=len(book_data["rows"]),
                total=book_data["total"],
            )
            if (side_mode == "both" and book_data is not None)
            else None
        )
        if book_paging and book_paging["has_more"] and not primary_paging["has_more"]:
            notes.append(
                f"账面侧 book_rows 共 {book_total} 条，本页仅返回前 {len(book_data['rows'])} 条；请翻页（page={book_data['page'] + 1}）查看剩余账面分录。"
            )

        card_meta = (bank_data or book_data)["card"]
        members = (bank_data or book_data)["members"]
        return envelope(
            UnifiedFundLineResult,
            caliber=("fund_line_both" if side_mode == "both" else ("bank_statement_line" if side_mode == "bank" else "shared_card_ledger_line")),
            notes=notes,
            side=side_mode,
            source_id=f"shared_card:{cid}",
            kind="SHARED_CARD",
            name=(card_meta or {}).get("name") or "",
            bank_name=(card_meta or {}).get("bank_name") or "",
            bank_account_no=(card_meta or {}).get("account_no") or "",
            period=period,
            from_date=(bank_data or {}).get("from_date"),
            to_date=(bank_data or {}).get("to_date"),
            bank_available=(bank_data["bank_available"] if bank_data is not None else book_data["bank_available"]),
            summary=(bank_data or {}).get("summary"),
            rows=(bank_data or {}).get("rows", []),
            issues=(bank_data or {}).get("issues", []),
            ignored_params=ignored_params,
            card=card_meta,
            members=members,
            book_summary=(book_data or {}).get("summary"),
            book_periods=(book_data or {}).get("periods", []),
            book_rows=(book_data or {}).get("rows", []),
            book_issues=(book_data or {}).get("issues", []),
            book_total=book_total,
            book_paging=book_paging,
            comparison=comparison,
            table=(bank_data or {}).get("table"),
            total=primary_total,
            page=primary_page,
            page_size=primary_size,
            paging=primary_paging,
        )

    # 普通账户路径（ACCOUNT）
    book_obj = target["book"]
    subject_id = target["subject_id"]
    target_subject_code = target.get("subject_code")
    if from_date or to_date:
        try:
            fundline.parse_date_range(from_date, to_date)
        except ValueError as exc:
            raise McpBadRequest(str(exc)) from exc

    bank_data = None
    book_data = None
    notes = []

    if side_mode in ("bank", "both"):
        bank_data = _run_account_bank(
            tc, book_obj, subject_id,
            period=period, from_date=from_date, to_date=to_date,
            statuses=statuses, want_dir=want_bank_dir, kw=kw,
            min_amt=min_amt, max_amt=max_amt, include_sources=include_sources,
            order=order, fmt=(fmt if side_mode == "bank" else "json"),
            fields=fields, page=page, page_size=page_size,
        )
        notes.extend(bank_data["notes"])

    aligned_span: Optional[tuple[str, str]] = None
    if side_mode in ("book", "both"):
        from app.mcp.tools.ledger_detail import run_account_ledger

        inferred_period = period
        inferred_from_period = None
        if not inferred_period and (from_date or to_date):
            if to_date and len(to_date) >= 7:
                inferred_period = to_date[:7]
            if from_date and len(from_date) >= 7:
                inferred_from_period = from_date[:7]
        ledger_subj_kwargs: dict[str, Any] = (
            {"subject_code": target_subject_code}
            if target_subject_code
            else {"subject_id": subject_id}
        )
        ledger_kwargs: dict[str, Any] = dict(
            keyword=keyword,
            direction=want_book_dir,
            periods_mode=periods_mode,
            format=(fmt if side_mode == "book" else "json"),
            fields=(fields if side_mode == "book" else None),
            order=order, page=page, page_size=page_size, compress="none",
        )
        if side_mode == "both" and period is None and not from_date and not to_date:
            aligned_span = _statement_period_span(bank_data)
        if aligned_span is not None:
            try:
                book_data = run_account_ledger(
                    tc, book_obj, **ledger_subj_kwargs,
                    period=aligned_span[1], from_period=aligned_span[0], **ledger_kwargs,
                )
            except (McpError, McpPeriodError):
                # 对账单早于建账期等：退回「账面只看当前期」的旧口径，提醒照旧给。
                aligned_span = None
        if book_data is None:
            book_data = run_account_ledger(
                tc, book_obj, **ledger_subj_kwargs,
                period=inferred_period, from_period=inferred_from_period, **ledger_kwargs,
            )
        notes.extend(book_data["notes"])

    comparison = None
    if side_mode == "both" and bank_data and book_data:
        comparison = _build_comparison(bank_data["summary"], book_data["summary"], bank_data["bank_available"])
        if aligned_span is not None:
            span_txt = aligned_span[0] if aligned_span[0] == aligned_span[1] else f"{aligned_span[0]}~{aligned_span[1]}"
            notes.append(
                f"双侧对比口径提醒：未指定期间/日期，账面侧已对齐到银行流水覆盖的会计期间 {span_txt}"
                f"（银行侧按实际流水日期 {bank_data.get('tx_date_min')}~{bank_data.get('tx_date_max')}，账面侧按整月汇总，月初月末可能有时间性差异）。"
            )
        elif period is None and not from_date and not to_date:
            notes.append(
                f"双侧对比口径提醒：未指定期间/日期时，银行侧覆盖全部已导入对账单，账面侧默认仅查当前期间（{book_data.get('period') or ''}），"
                "两侧时间范围不同，closing_diff_book_minus_bank 仅供参考。"
            )
        elif from_date or to_date:
            is_partial = False
            if from_date:
                is_partial = is_partial or not from_date.strip().endswith("-01")
            if to_date:
                ty, tm = _validate_period_str(to_date.strip()[:7])
                eom = f"{ty:04d}-{tm:02d}-{monthrange(ty, tm)[1]:02d}"
                is_partial = is_partial or (to_date.strip() != eom)
            if is_partial:
                notes.append(
                    "双侧对比口径提醒：银行侧按精确起止日期筛选，账面侧按完整会计期间汇总，"
                    "两侧时间截止点不同，closing_diff_book_minus_bank 仅供参考。"
                )
        notes.append("双侧对比口径提醒：closing_diff_book_minus_bank 仅是待查线索（可能来自未入账流水或时间性差异），需逐笔核对。")

    primary_total = (bank_data["total"] if bank_data else 0) if side_mode != "book" else (book_data["total"] if book_data else 0)
    primary_page = (bank_data["page"] if bank_data else book_data["page"])
    primary_size = (bank_data["page_size"] if bank_data else book_data["page_size"])
    primary_ret = (bank_data["returned"] if bank_data else book_data["paging"]["returned"])
    tc.count(primary_total)
    primary_paging = paging_block(
        page=primary_page, requested=page_size, effective=primary_size,
        returned=primary_ret, total=primary_total,
    )
    book_total = book_data["total"] if (side_mode == "both" and book_data is not None) else None
    book_paging = (
        paging_block(
            page=book_data["page"],
            requested=page_size,
            effective=book_data["page_size"],
            returned=len(book_data["rows"]),
            total=book_data["total"],
        )
        if (side_mode == "both" and book_data is not None)
        else None
    )
    if book_paging and book_paging["has_more"] and not primary_paging["has_more"]:
        notes.append(
            f"账面侧 book_rows 共 {book_total} 条，本页仅返回前 {len(book_data['rows'])} 条；请翻页（page={book_data['page'] + 1}）查看剩余账面分录。"
        )

    return envelope(
        UnifiedFundLineResult,
        caliber=("fund_line_both" if side_mode == "both" else ("bank_statement_line" if side_mode == "bank" else "account_ledger_line")),
        notes=notes,
        side=side_mode,
        source_id=(bank_data["source_id"] if bank_data else f"account:{book_obj.id}:{subject_id}"),
        kind="ACCOUNT",
        name=(bank_data["name"] if bank_data else (book_data["subject"] or {}).get("name", "")),
        bank_name=(bank_data or {}).get("bank_name") or "",
        bank_account_no=(bank_data or {}).get("bank_account_no") or "",
        period=period or (book_data or {}).get("period"),
        from_date=(bank_data or {}).get("from_date"),
        to_date=(bank_data or {}).get("to_date"),
        bank_available=(bank_data["bank_available"] if bank_data is not None else bool((book_data or {}).get("bank_available"))),
        summary=(bank_data or {}).get("summary"),
        rows=(bank_data or {}).get("rows", []),
        issues=(bank_data or {}).get("issues", []),
        ignored_params=[],
        subject=(book_data or {}).get("subject"),
        book_summary=(book_data or {}).get("summary"),
        book_periods=(book_data or {}).get("periods", []),
        book_rows=(book_data or {}).get("rows", []),
        book_total=book_total,
        book_paging=book_paging,
        comparison=comparison,
        table=(bank_data["table"] if bank_data else (book_data or {}).get("table")),
        total=primary_total,
        page=primary_page,
        page_size=primary_size,
        paging=primary_paging,
        coverage=(book_data or {}).get("coverage"),
    )


def register(server) -> None:
    add_readonly_tool(server, get_fund_line, name="get_fund_line", title="统一资金线（银行/账面/双侧对比）")


__all__ = ["_DESC_FUND_LINE", "get_fund_line", "register"]
