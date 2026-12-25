"""MCP 响应 LLM 原生紧凑 JSON 渲染中间件（v3）。

**定位与边界。**
本模块挂载在 ``AcctMCPServer.call_tool`` 协议出口层，将工具返回的强类型 Pydantic
载荷无损转换为**面向 LLM 消费的紧凑结构化 JSON**（替换 ``CallToolResult.content[0].text``）：

* **零侵入账务引擎与 Pydantic 契约**：内部模型、``structuredContent``、REST API 与
  ``ledger/engine.py`` 继续严格保持两位小数金额字符串；出口层仅做面向模型消费的无损
  序列化与口径自包含包装；
* **可解析优先**：所有行数据一律使用 JSON 数组，不再使用 Markdown 管道表、自定义
  ``k=v`` DSL 或 ``[dict]`` / ``@0`` 别名；自由多行文本（``accounting_notes`` /
  ``previous_notes`` / ``table``）作为原生 JSON 字符串 100% 无损往返；
* **顶层口径自包含**：统一输出 ``tool``、``caliber``、``book``、``period``、
  ``unit="元"``、``sign="借正贷负"``、``summary``、``total``、``returned``、
  ``truncated``（恒显式布尔值）、可选 ``notes``（自然语言）与 ``next``（可直接调用的
  结构化下一步参数）；
* **符号与数字统一**：金额统一为两位小数字符串，不经浮点转换；方向统一单字母
  ``D`` / ``C``（银行侧 ``IN`` / ``OUT``），全站余额统一 ``借正贷负``；
  科目全路径 ``sp`` 仅在每个科目首次出现时给出，后续行省略以节省 token；
* **错误可行动**：失败时同样输出合法 JSON，剥离内部 Python 栈帧噪音，附带合法值域、
  示例与可自愈的 ``next`` 建议。
"""
from __future__ import annotations

import contextvars
from decimal import Decimal, InvalidOperation
import json
import logging
import re
from typing import Any, Optional

from mcp.types import CallToolResult, TextContent

from app.accounting.entry_fields import aux_ref_of
from app.core.money import money_str

log = logging.getLogger("cwq")

_ZERO = Decimal("0")
_ZERO_MONEY = "0.00"

#: 两位小数金额字符串匹配（正负整数 + 恰好两位小数）。
_MONEY_RE = re.compile(r"^(-?\d+)\.(\d{2})$")

#: 不做数字转换的字段名（编码、编号、文本、公式、核对差额、时间戳等保持原样字符串）。
_NON_MONEY_KEYS = frozenset({
    "code", "sc", "subject_code", "parent_code", "parent", "account_code",
    "template_code", "period_code", "period", "pc", "month", "from", "to",
    "date_from", "date_to", "from_date", "to_date", "dt", "tx_date",
    "voucher_date", "issue_date", "period_start", "period_end",
    "voucher_no", "vn", "invoice_no", "account_no", "bank_account_no", "acct",
    "id", "sid", "vid", "eid", "source", "source_id", "artifact_id",
    "name", "sn", "path", "sp",
    "summary", "sm", "remark", "rmk", "note", "notes", "reason", "formula",
    "accounting_notes", "previous_notes", "aliases", "table", "period_table",
    "version", "ver", "query", "title", "label", "left_label", "right_label",
    "caliber", "company_name", "company", "book_name", "bank_name", "bank",
    "counterparty", "counterparty_name", "cp", "owner_name", "item_preview",
    "seller", "buyer", "seller_name", "buyer_name", "seller_tax_id", "buyer_tax_id",
    "rec_st", "recording_status", "vdt", "image_urls",
    "summary_preview", "description", "why", "url", "review_url", "expires_at",
    "created_at", "closed_at", "closed_by", "structure_digest", "preview_digest",
    "token_name", "password_reason", "blocked_reason", "statement_filename",
    "filename", "subject_code_rule", "yoy_basis", "income_change_pct",
    "expense_change_pct",
})

#: 列式压缩块字段名（与 ``app/mcp/artifacts.py::_COLUMNAR_FIELDS`` 对齐）。
_COLUMNAR_FIELD_NAMES = frozenset({
    "rows_compressed", "period_rows_compressed", "periods_compressed",
})

_COLUMNAR_ALLOWED_KEYS = frozenset({
    "rows", "counts", "subject_meta", "zero_period_runs",
})

#: ``global_search`` 多维预览的「总数键 ↔ 列表键」映射。
_COUNT_TRUNCATION_PAIRS: tuple[tuple[str, str], ...] = (
    ("voucher_total", "vouchers"),
    ("subject_total", "subjects"),
    ("bank_total", "bank_hits"),
    ("invoice_total", "invoices"),
)

#: 静态样板 notes 压缩/剔除规则（这些事实已由顶层结构化字段表达，无需散文复述）。
_NOTE_DROP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^compress=(full|columns)：数据在 (?:rows_compressed|period_rows_compressed|periods_compressed)"),
    re.compile(r"^未指定期间，取账套当前(?:在记的那一)?期 \d{4}-\d{2}。?$"),
    re.compile(r"^过滤后共 \d+ 行余额，本次返回第 \d+ 页的 \d+ 行"),
    re.compile(r"^本次返回第 \d+ 页的 \d+ 张，\*\*后面还有未返回凭证\*\*"),
    re.compile(r"^matched_entries（\d+）是\*\*命中过滤条件的分录条数\*\*"),
    re.compile(r"^本次跨全账套扫描了 \d+ 本有权限的活跃账套。?$"),
    re.compile(r"^批量执行 \d+ 条只读查询：成功 \d+，失败 \d+。?$"),
)

#: notes 里提到的**出参字段名 → 紧凑输出里的字段路径**，按工具分。
#:
#: 工具写 notes 时用的是出参模型的字段名（``json`` 格式与 ``structuredContent``
#: 里就是这些名字）；紧凑格式改了键名，notes 也要跟着改，否则 agent 会去找一个
#: 根本不存在的字段。**只替换整个标识符**（前后不能紧挨字母、数字、下划线），
#: 不碰周围的中文措辞 —— 改一句 note 的说法不会让映射失效，只要它提到的字段名
#: 在这张表里。表外的下划线字段名漏进紧凑 notes，由测试里的严格模式
#: （:func:`orphan_note_fields`）当场抓出来。
#:
#: ``"*"`` 对所有工具生效。
_NOTE_FIELD_NAMES: dict[str, dict[str, str]] = {
    "*": {"book_id": "book"},
    "list_books": {
        "current_year_progress": "rows[].cur_year/closed/vouchers",
        "items": "rows",
        "company_name": "company",
        "year_fully_closed": "year_closed",
    },
    "get_book_overview": {
        "posting_progress": "summary.periods_closed",
        "pending_invoices": "pending_inv",
        "unmatched_transactions": "unmatched_tx",
    },
    "get_shared_card_links": {"links": "rows"},
    "query_ledger_detail": {
        "book_balance": "rows[].bal",
        "filtered_balance": "rows[].fbal",
        "counterparty_subjects": "rows[].cp",
        "counterparty_cash_ambiguous": "rows[].ambig",
    },
    "get_fund_line": {"issue_count": "summary.issues"},
    "search_vouchers": {
        "counterparty_cash_ambiguous": "entries[].ambig",
        "counterparty_cash": "entries[].cash",
        "counterparty_totals": "rows[].cp_totals",
        "items": "rows",
        "group_totals": "group_summary",
        "group_total": "group_summary.group_total",
    },
    "ledger_balance": {
        "check": "trial_balance",
        "closing": "rows[].bal",
        "opening": "rows[].open",
        "included_in_totals": "rows[].leaf",
        "period_debit": "p_dr", "period_credit": "p_cr",
        "ytd_debit": "ytd_dr", "ytd_credit": "ytd_cr",
        "entries": "period_rows[].cnt",
        "filtered": "summary",
    },
    "income_expense_trend": {
        "totals.subjects_included": "subjects_included",
        "series": "rows",
    },
    "render_report": {"totals.subjects_included": "subjects_included"},
    "find_subjects": {"by_book": "summary.by_book", "items": "rows"},
}

_IDENT_EDGE_BEFORE = r"(?<![A-Za-z0-9_.])"
_IDENT_EDGE_AFTER = r"(?![A-Za-z0-9_])"


def _note_field_pattern(tool: Optional[str]) -> tuple[Optional[re.Pattern[str]], dict[str, str]]:
    mapping = {**_NOTE_FIELD_NAMES["*"], **_NOTE_FIELD_NAMES.get(tool or "", {})}
    cached = _NOTE_PATTERN_CACHE.get(tool or "")
    if cached is None:
        keys = sorted(mapping, key=len, reverse=True)
        cached = re.compile(
            _IDENT_EDGE_BEFORE + "(" + "|".join(re.escape(k) for k in keys) + ")" + _IDENT_EDGE_AFTER)
        _NOTE_PATTERN_CACHE[tool or ""] = cached
    return cached, mapping


_NOTE_PATTERN_CACHE: dict[str, re.Pattern[str]] = {}


def _rename_note_fields(text: str, tool: Optional[str]) -> str:
    pattern, mapping = _note_field_pattern(tool)
    return pattern.sub(lambda m: mapping[m.group(1)], text)


def rename_output_fields(text: str, tool: str) -> str:
    """把一段说明（工具 description）里的出参字段名换成紧凑输出里的名字。

    与 notes 用**同一张表**：工具说明和 notes 都是按出参模型的字段名写的，
    而默认发给 agent 的是紧凑格式 —— 说明里写 ``items[]`` / ``check`` /
    ``period_debit``，agent 拿到的却是 ``rows[]`` / ``trial_balance`` / ``p_dr``。
    """
    return _rename_note_fields(text, tool) if text else text


#: 严格模式（测试用）：渲染时把紧凑 notes 里「被紧凑格式改名或删掉」的字段名记下来。
STRICT_NOTE_FIELDS = False
NOTE_FIELD_ORPHANS: list[tuple[str, str, str]] = []

_SNAKE_IDENT_RE = re.compile(r"(?<![A-Za-z0-9_.\[])([A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+)(?![A-Za-z0-9_(])")
_QUOTED_RE = re.compile(r"'[^']*'|\"[^\"]*\"")


def _collect_keys(obj: Any, out: set[str], *, non_empty_only: bool = False) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not non_empty_only or v not in (None, "", [], {}):
                out.add(str(k))
            _collect_keys(v, out, non_empty_only=non_empty_only)
    elif isinstance(obj, list):
        for v in obj:
            _collect_keys(v, out, non_empty_only=non_empty_only)


def orphan_note_fields(envelope: dict[str, Any], payload: dict[str, Any],
                       known: frozenset[str] = frozenset()) -> list[str]:
    """紧凑 notes 里提到、却被紧凑格式改名或删掉的出参字段名。

    判据要准，不能把「这次恰好没有这一块」当成错：只报**工具出参里确实有值**、
    而紧凑输出里**没有这个键**的字段 —— 那正是 agent 会去找却找不到的名字。
    引号里的内容（产物 id、``source="shared_card:1"`` 这类入参示例）不算；
    ``known``（各工具的入参名、枚举值、工具名）不算。
    """
    notes = envelope.get("notes")
    if not isinstance(notes, str) or not notes:
        return []
    out_keys: set[str] = set()
    _collect_keys({k: v for k, v in envelope.items() if k != "notes"}, out_keys)
    payload_keys: set[str] = set()
    _collect_keys({k: v for k, v in payload.items() if k != "notes"}, payload_keys,
                  non_empty_only=True)
    return sorted({
        ident for ident in _SNAKE_IDENT_RE.findall(_QUOTED_RE.sub("", notes))
        if ident in payload_keys and ident not in out_keys and ident not in known
    })


_KNOWN_IDENTS: Optional[frozenset[str]] = None


def _known_identifiers() -> frozenset[str]:
    """严格模式下放过的标识符：工具名、全部工具的入参名与枚举取值
    （notes 常让 agent「改传某参数」，那是入参，不是出参字段）。"""
    global _KNOWN_IDENTS
    if _KNOWN_IDENTS is None:
        from app.mcp.registry import TOOL_SPECS
        from app.mcp.server import mcp_server

        known = set(TOOL_SPECS)
        for spec in mcp_server._tool_manager.list_tools():
            for name, prop in ((spec.parameters or {}).get("properties") or {}).items():
                known.add(name)
                for value in (prop or {}).get("enum") or []:
                    if isinstance(value, str):
                        known.add(value)
        _KNOWN_IDENTS = frozenset(known)
    return _KNOWN_IDENTS


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_EARLIEST_NOTE_RE = re.compile(
    r"^from_period(?:_code)?='earliest'：已自动定位到账套首期 (\d{4}-\d{2})。?$"
)
_ZERO_OMIT_NOTE_RE = re.compile(
    r"^省略了 (\d+) 行全为 0 的科目.*$"
)
_PERIOD_DATE_RE = re.compile(r"\d{4}-\d{2}")

_OVERVIEW_MAX_PERIODS = 20
_OVERVIEW_RECENT_PERIODS = 15

# --------------------------------------------------------------------- 槽位上下文

_COMPACT_SLOT: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "mcp_compact_slot", default=None
)


def bind_compact_slot(
    *,
    tool_name: Optional[str] = None,
    call_args: Optional[dict[str, Any]] = None,
) -> tuple[dict[str, Any], contextvars.Token]:
    """为单次 ``call_tool`` 绑定预渲染与上下文槽位。"""
    slot: dict[str, Any] = {
        "tool_name": tool_name,
        "call_args": dict(call_args) if isinstance(call_args, dict) else None,
        "book_names": {},
    }
    return slot, _COMPACT_SLOT.set(slot)


def reset_compact_slot(token: contextvars.Token) -> None:
    _COMPACT_SLOT.reset(token)


def store_compact_book(book_id: int, book_name: str) -> None:
    """在 ``resolve_book`` 解析完账套后记下名称，供出口层补齐 ``book: {id, name}``。"""
    slot = _COMPACT_SLOT.get()
    if slot is not None and book_id is not None and book_name:
        books = slot.setdefault("book_names", {})
        books[int(book_id)] = str(book_name)


def store_prerendered_compact(text: str) -> None:
    """在 ``maybe_spill`` 中记下已算好的紧凑文本，出口直接复用避免二次渲染。"""
    slot = _COMPACT_SLOT.get()
    if slot is not None:
        slot["text"] = text


def _slot_context() -> tuple[Optional[str], Optional[dict[str, Any]], dict[int, str]]:
    slot = _COMPACT_SLOT.get()
    if not isinstance(slot, dict):
        return None, None, {}
    return (
        slot.get("tool_name"),
        slot.get("call_args"),
        slot.get("book_names") or {},
    )


# --------------------------------------------------------------------- 金额与数值精确转换

def _to_decimal(val: Any) -> Optional[Decimal]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, Decimal):
        return val
    if isinstance(val, int):
        return Decimal(val)
    if isinstance(val, float):
        return Decimal(str(val))
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            return Decimal(s)
        except InvalidOperation:
            return None
    return None


def _dec_to_json_num(dec: Decimal) -> str:
    """金额统一输出两位小数的字符串，不生成 JSON 浮点数。

    函数名保留是为了不改动几十处金额字段的调用形状；它已经不产生裸数字。
    """
    return money_str(dec)


def _money_num(val: Any, *, key: Optional[str] = None) -> Any:
    """把金额字段规范成两位小数字符串；非金额字段保持原值。"""
    if val is None or isinstance(val, bool):
        return val
    if key in _NON_MONEY_KEYS:
        return val
    if isinstance(val, (int, float, Decimal)):
        dec = _to_decimal(val)
        return _dec_to_json_num(dec) if dec is not None else val
    if isinstance(val, str):
        m = _MONEY_RE.match(val)
        if m:
            return _dec_to_json_num(Decimal(val))
    return val


def _signed_balance_num(amount: Any, side: Optional[str]) -> Any:
    """按「借正贷负」把非负余额 + 方向转成带符号的两位小数金额字符串。"""
    dec = _to_decimal(amount)
    if dec is None:
        return _money_num(amount)
    if side == "贷":
        return _dec_to_json_num(-abs(dec))
    if side == "借":
        return _dec_to_json_num(abs(dec))
    if side == "平":
        return _ZERO_MONEY
    return _dec_to_json_num(dec)


def _side_of_dec(dec: Decimal) -> str:
    if dec > _ZERO:
        return "借"
    if dec < _ZERO:
        return "贷"
    return "平"


def _short_dir(val: Any) -> Any:
    if val == "DEBIT":
        return "D"
    if val == "CREDIT":
        return "C"
    return val


# --------------------------------------------------------------------- 列式块解包

def _is_columnar_block(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    rows = value.get("rows")
    if not isinstance(rows, dict):
        return False
    return bool(value) and set(value.keys()) <= _COLUMNAR_ALLOWED_KEYS


def _unpack_columnar_rows(block: dict[str, Any]) -> list[dict[str, Any]]:
    cols = block.get("rows") or {}
    if not isinstance(cols, dict) or not cols:
        return []
    counts = block.get("counts") or {}
    row_count = counts.get("row_count") if isinstance(counts, dict) else None
    if row_count is None:
        row_count = max(
            (len(v) for v in cols.values() if isinstance(v, list)),
            default=1,
        )
    row_count = int(row_count or 0)
    if row_count <= 0:
        return []
    return [
        {k: (v[i] if isinstance(v, list) and i < len(v) else v)
         for k, v in cols.items()}
        for i in range(row_count)
    ]


# --------------------------------------------------------------------- 元信息推导

def _human_caliber(payload: dict[str, Any], tool: str) -> str:
    raw_cal = str(payload.get("caliber") or "")
    if raw_cal == "error" or payload.get("error"):
        return "错误"
    cf_excl = payload.get("carry_forward_excluded")
    if tool == "query_ledger_detail":
        mode = payload.get("mode")
        if mode == "prefix" or raw_cal == "monthly_detail":
            return "多科目明细·不含结转" if cf_excl is not False else "多科目明细·含结转"
        return "单科目明细·含结转"
    if tool == "ledger_balance":
        base = "逐期科目余额" if payload.get("group_by_period") else "科目余额"
        return f"{base}·不含结转" if cf_excl else f"{base}·含结转"
    if tool == "search_vouchers":
        return "凭证检索·不含结转" if cf_excl else "凭证检索·含结转"
    if tool == "find_subjects":
        return "跨账套科目表" if payload.get("book_id") is None else "科目表"
    if tool == "list_books":
        return "账套清单"
    if tool == "get_book_overview":
        return "账套概览"
    if tool == "fund_sources":
        return "资金源清单"
    if tool == "global_search":
        return "跨账套全局定位"
    if tool == "get_fund_line":
        side = payload.get("side") or "bank"
        side_label = {"bank": "银行侧", "book": "账面侧", "both": "双侧对照"}.get(side, str(side))
        return f"资金流水·{side_label}"
    if tool == "get_shared_card_links":
        return "共享卡核对组"
    if tool == "manage_shared_card_links":
        return "共享卡核对操作"
    if tool == "manage_invoice_voucher_links":
        return "发票关联凭证操作"
    if tool == "income_expense_trend":
        return "收支趋势·不含结转"
    if tool == "render_report":
        return "财务报表·不含结转"
    if tool == "get_report_design":
        return "报表模板设计"
    if tool == "modify_report":
        return "报表模板修改"
    if tool == "update_book_notes":
        return "账套口径备忘"
    if tool in ("propose_voucher_changes", "propose_accounting_changes", "get_change_proposal"):
        return "账务变更提案"
    if tool == "read_artifact":
        return "落盘产物切片"
    if tool == "batch_query":
        return "批量查询"
    return raw_cal or tool


def _extract_book(payload: dict[str, Any], book_names: dict[int, str]) -> Optional[dict[str, Any]]:
    raw_book = payload.get("book")
    if isinstance(raw_book, dict) and raw_book.get("id") is not None:
        bid = int(raw_book["id"])
        bname = raw_book.get("name") or book_names.get(bid) or ""
        out: dict[str, Any] = {"id": bid, "name": bname}
        comp = raw_book.get("company_name")
        if comp and comp != bname:
            out["company"] = comp
        if raw_book.get("aliases"):
            out["aliases"] = raw_book["aliases"]
        if raw_book.get("accounting_notes"):
            out["accounting_notes"] = raw_book["accounting_notes"]

        if raw_book.get("start_year") is not None:
            sy = raw_book["start_year"]
            sm = raw_book.get("start_month") or 1
            out["start"] = f"{sy}-{int(sm):02d}"
        if raw_book.get("subject_code_rule"):
            out["code_rule"] = raw_book["subject_code_rule"]
        return out

    bid = payload.get("book_id")
    if bid is None:
        prop = payload.get("proposal")
        if isinstance(prop, dict) and prop.get("book_id"):
            bid = prop.get("book_id")
            bname = prop.get("book_name") or book_names.get(int(bid), "")
            return _book_ref(bid, bname)
        tpl = payload.get("template")
        if isinstance(tpl, dict) and tpl.get("book_id"):
            bid = tpl.get("book_id")
            return _book_ref(bid, book_names.get(int(bid), ""))
        src_id = payload.get("source_id")
        if isinstance(src_id, str) and src_id.startswith("account:"):
            parts = src_id.split(":")
            if len(parts) >= 2 and parts[1].isdigit():
                bid = int(parts[1])
                return _book_ref(bid, book_names.get(bid, ""))
        return None

    bid_int = int(bid)
    bname = payload.get("book_name") or book_names.get(bid_int) or ""
    if not bname:
        for list_key in ("rows", "items", "book_rows"):
            lst = payload.get(list_key)
            if isinstance(lst, list) and lst and isinstance(lst[0], dict):
                cand = lst[0].get("book_name")
                if cand:
                    bname = str(cand)
                    break
    return {"id": bid_int, "name": bname} if bname else {"id": bid_int}


def _book_ref(book_id: Any, book_name: Any = None) -> Optional[dict[str, Any]]:
    """统一账套引用对象：``{"id": int, "name": str}``（无 id 时返回 None）。"""
    if book_id is None:
        return None
    bid = int(book_id)
    bname = str(book_name or "").strip()
    return {"id": bid, "name": bname} if bname else {"id": bid}


def _extract_period(payload: dict[str, Any], tool: str) -> Optional[dict[str, Any]]:
    """提取顶层期间/日期范围：期间统一用 ``from/to/current``（YYYY-MM），日期统一用 ``date_from/date_to``（YYYY-MM-DD）。"""
    p: dict[str, Any] = {}
    if payload.get("from_period"):
        p["from"] = payload["from_period"]
    if payload.get("to_period"):
        p["to"] = payload["to_period"]
    if payload.get("from_date"):
        p["date_from"] = payload["from_date"]
    if payload.get("to_date"):
        p["date_to"] = payload["to_date"]

    raw_period = payload.get("period")
    if isinstance(raw_period, dict):
        cur = raw_period.get("code")
        if cur:
            if "to" not in p and "from" in p:
                p["to"] = cur
            p["current"] = cur
        if raw_period.get("locked") is not None:
            p["locked"] = bool(raw_period["locked"])
    elif raw_period:
        cur = str(raw_period)
        if "to" not in p and "from" in p:
            p["to"] = cur
        p["current"] = cur
    elif isinstance(payload.get("current_period"), dict) and payload["current_period"].get("code"):
        p["current"] = payload["current_period"]["code"]

    if payload.get("actual_range") and "date_from" not in p and "from" not in p:
        parts = [s.strip() for s in str(payload["actual_range"]).split("~")]
        if len(parts) == 2:
            if _ISO_DATE_RE.match(parts[0]) and _ISO_DATE_RE.match(parts[1]):
                p["date_from"], p["date_to"] = parts[0], parts[1]
            else:
                p["from"], p["to"] = parts[0], parts[1]
    if payload.get("year") is not None and (not p or tool in ("search_vouchers", "income_expense_trend", "find_subjects")):
        p["year"] = payload["year"]
    if payload.get("years_searched"):
        p["years"] = payload["years_searched"]
    return p or None


#: 句末已经有终止标点时，再补「；」会拼出「。；」这种粘连。
_NOTE_SENTENCE_END = ("。", "！", "？", "；", "!", "?", ";")


def _join_notes(parts: list[str]) -> str:
    """把多条提醒拼成一段：上一条已以句末标点收尾就直接接，不再插「；」。"""
    out = ""
    for part in parts:
        text = part.strip()
        if not text:
            continue
        if out and not out.endswith(_NOTE_SENTENCE_END):
            out += "；"
        out += text
    return out


def _clean_notes(
    notes: Any,
    *,
    drop_zero_list: bool = True,
    tool: Optional[str] = None,
) -> Optional[str]:
    if not isinstance(notes, list):
        text = str(notes).strip() if notes else ""
        return _rename_note_fields(text, tool) if text else None
    out: list[str] = []
    seen: set[str] = set()
    for item in notes:
        text = str(item or "").strip()
        if not text:
            continue
        if any(pat.search(text) for pat in _NOTE_DROP_PATTERNS):
            continue
        m_early = _EARLIEST_NOTE_RE.match(text)
        if m_early:
            text = f"earliest→{m_early.group(1)}"
        elif drop_zero_list:
            m_zero = _ZERO_OMIT_NOTE_RE.match(text)
            if m_zero:
                text = f"已隐藏 {m_zero.group(1)} 个全零科目（查看请传 include_zero=true）"
        text = _rename_note_fields(text, tool)
        if text not in seen:
            seen.add(text)
            out.append(text)
    return _join_notes(out) if out else None


def _compact_artifact(artifact: Any) -> Optional[dict[str, Any]]:
    if not isinstance(artifact, dict) or not artifact.get("url"):
        return None
    aid = artifact.get("artifact_id") or str(artifact["url"]).rstrip("/").rsplit("/", 1)[-1]
    out: dict[str, Any] = {"id": aid, "url": artifact["url"]}
    if artifact.get("bytes") is not None:
        out["bytes"] = artifact["bytes"]
    if artifact.get("expires_at"):
        out["expires_at"] = artifact["expires_at"]
    cuts = artifact.get("truncated")
    if isinstance(cuts, list) and cuts:
        out["cuts"] = [
            {"field": c.get("field"), "returned": c.get("returned", 0), "total": c.get("total", 0)}
            for c in cuts if isinstance(c, dict)
        ]
    return out


def _compact_coverage(cov: Any) -> Optional[dict[str, Any]]:
    if not isinstance(cov, dict):
        return None
    comp = cov.get("completeness", "FULL")
    out: dict[str, Any] = {
        "vouchers": cov.get("vouchers", 0),
        "periods": f"{cov.get('periods_with_data', 0)}/{cov.get('periods_total', 0)}",
    }
    if comp != "FULL":
        out["completeness"] = comp
    return out


# --------------------------------------------------------------------- 通用行精简工具

def _emit_sp(path: Optional[str], name: Optional[str], code: Optional[str], seen_codes: set[str]) -> Optional[str]:
    """科目全路径仅在每个科目编码首次出现且与科目名不同时输出。"""
    if not path or path == name:
        return None
    key = str(code or path)
    if key in seen_codes:
        return None
    seen_codes.add(key)
    return path


def _parse_code_path(label: Any) -> tuple[str, str, Optional[str]]:
    """把 '220205010004 应付账款押金 › 紫欣研发楼 › 1层 › 商铺216-21、22' 拆为 ``(sc, sn, sp)``。"""
    text = str(label or "").strip()
    if not text:
        return "", "", None
    if " " not in text:
        return text, "", None
    sc, rest = text.split(" ", 1)
    rest = rest.strip()
    if not rest:
        return sc, "", None
    sn = rest.rsplit(" › ", 1)[-1].strip()
    sp = rest if rest != sn else None
    return sc, sn, sp


def _register_sp(
    subject_paths: dict[str, str],
    code: Optional[str],
    path: Optional[str],
    name: Optional[str],
) -> None:
    """将多级科目全路径登记到顶层去重映射（仅当 path 与末级名 sn 不同时登记）。"""
    if not code or not path or path == name:
        return
    subject_paths.setdefault(str(code), str(path))


def _compact_subject_obj(subj: Any) -> Optional[dict[str, Any]]:
    """统一科目对象短键：``sid/sc/sn/sp/cat/dr/leaf``。"""
    if not isinstance(subj, dict):
        return None
    name = subj.get("name")
    path = subj.get("path")
    return _strip_empty({
        "sid": subj.get("id") or subj.get("subject_id"),
        "sc": subj.get("code"),
        "sn": name,
        "sp": path if (path and path != name) else None,
        "cat": subj.get("category_name") or subj.get("category"),
        "dr": _short_dir(subj.get("direction")),
        "leaf": subj.get("is_leaf"),
    })


def _compact_cp_list(
    cp: Any,
    *,
    seen_cp_codes: set[str],
    subject_paths: dict[str, str],
) -> Optional[list[dict[str, str]]]:
    """将对侧科目列表结构化为 ``[{sc, sn?}]``：首现给 ``sc+sn``，后续同码仅给 ``sc``，全路径进顶层 ``subject_paths``。"""
    if not cp:
        return None
    items = cp if isinstance(cp, list) else [cp]
    out: list[dict[str, str]] = []
    for raw in items:
        if isinstance(raw, dict):
            sc = str(raw.get("sc") or raw.get("code") or "").strip()
            sn = str(raw.get("sn") or raw.get("name") or "").strip()
            sp = raw.get("sp") or raw.get("path")
        else:
            sc, sn, sp = _parse_code_path(raw)
        if not sc:
            continue
        _register_sp(subject_paths, sc, sp, sn)
        if sc not in seen_cp_codes:
            seen_cp_codes.add(sc)
            out.append({"sc": sc, "sn": sn} if sn else {"sc": sc})
        else:
            out.append({"sc": sc})
    return out or None


def _strip_empty(d: dict[str, Any]) -> dict[str, Any]:
    """省略 ``None`` 与空字符串（保留自由文本字段及 ``0``/``False``）。"""
    out: dict[str, Any] = {}
    for k, v in d.items():
        if v is None:
            continue
        if v == "" and k not in ("accounting_notes", "previous_notes", "table", "period_table"):
            continue
        out[k] = v
    return out


def _generic_clean(obj: Any, *, key: Optional[str] = None) -> Any:
    """通用递归清理：金额保留两位小数字符串、方向转 D/C、省略空值。"""
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, (int, float)):
        if isinstance(obj, float) and obj.is_integer():
            return int(obj)
        return obj
    if isinstance(obj, str):
        if key == "direction":
            return _short_dir(obj)
        return _money_num(obj, key=key)
    if isinstance(obj, list):
        return [_generic_clean(x, key=key) for x in obj if x is not None]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if v is None:
                continue
            if v == "" and k not in ("accounting_notes", "previous_notes", "table", "period_table"):
                continue
            if k == "currency" and v == "CNY":
                continue
            if k == "completeness" and v == "FULL":
                continue
            out[k] = _generic_clean(v, key=k)
        return out
    return obj


# --------------------------------------------------------------------- 各工具专属结构化渲染

def _render_query_ledger_detail(
    payload: dict[str, Any],
    *,
    book: Optional[dict[str, Any]],
    period: Optional[dict[str, Any]],
    call_args: Optional[dict[str, Any]],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    mode = payload.get("mode") or ("prefix" if payload.get("code_prefix") or payload.get("subject_totals") else "account")
    body: dict[str, Any] = {}
    next_calls: list[dict[str, Any]] = []
    bid = book["id"] if book else payload.get("book_id")

    # 解包可能存在的列式压缩块
    raw_rows = payload.get("rows") or []
    if not raw_rows and _is_columnar_block(payload.get("rows_compressed")):
        raw_rows = _unpack_columnar_rows(payload["rows_compressed"])
    raw_periods = payload.get("periods") or []
    if not raw_periods and _is_columnar_block(payload.get("periods_compressed")):
        raw_periods = _unpack_columnar_rows(payload["periods_compressed"])

    if mode == "account":
        subj = payload.get("subject")
        s_out = _compact_subject_obj(subj)
        if s_out:
            body["subject"] = s_out

        raw_sum = payload.get("summary")
        if isinstance(raw_sum, dict) and raw_sum:
            closing_dec = _to_decimal(raw_sum.get("closing")) or _ZERO
            closing_abs = _to_decimal(raw_sum.get("closing_abs"))
            if closing_abs is None:
                closing_abs = abs(closing_dec)
            side = raw_sum.get("side") or _side_of_dec(closing_dec)
            body["summary"] = _strip_empty({
                "opening": _money_num(raw_sum.get("opening")),
                "debit": _money_num(raw_sum.get("debit")),
                "credit": _money_num(raw_sum.get("credit")),
                "closing": _dec_to_json_num(closing_dec),
                "closing_abs": _dec_to_json_num(closing_abs),
                "side": side,
                "entry_count": raw_sum.get("entry_count"),
            })

        f_sum = payload.get("filtered_summary")
        if isinstance(f_sum, dict) and f_sum:
            net_dec = _to_decimal(f_sum.get("net")) or _ZERO
            abs_dec = _to_decimal(f_sum.get("abs_net"))
            if abs_dec is None:
                abs_dec = abs(net_dec)
            body["filtered_summary"] = _strip_empty({
                "keyword": f_sum.get("keyword"),
                "debit": _money_num(f_sum.get("debit")),
                "credit": _money_num(f_sum.get("credit")),
                "net": _dec_to_json_num(net_dec),
                "net_abs": _dec_to_json_num(abs_dec),
                "side": f_sum.get("side") or _side_of_dec(net_dec),
                "entry_count": f_sum.get("entry_count"),
            })

        if raw_periods:
            body["periods"] = [
                _strip_empty({
                    "pc": pr.get("month") or pr.get("period"),
                    "debit": _money_num(pr.get("debit")),
                    "credit": _money_num(pr.get("credit")),
                    "bal": _money_num(pr.get("closing")),
                    "cnt": pr.get("count"),
                })
                for pr in raw_periods if isinstance(pr, dict)
            ]

        zruns = payload.get("zero_period_runs")
        if isinstance(zruns, list) and zruns:
            body["zero_runs"] = [
                _strip_empty({
                    "from": z.get("from"),
                    "to": z.get("to"),
                    "months": z.get("months"),
                    "bal": _money_num(z.get("closing")),
                })
                for z in zruns if isinstance(z, dict)
            ]

        subj_code_top = (subj or {}).get("code") if isinstance(subj, dict) else None
        subj_name_top = (subj or {}).get("name") if isinstance(subj, dict) else None
        seen_cp_codes: set[str] = set()
        subject_paths: dict[str, str] = {}
        compact_rows: list[dict[str, Any]] = []
        for r in raw_rows:
            if not isinstance(r, dict):
                continue
            r_sc = r.get("subject_code")
            r_sn = r.get("subject_name")
            row_out: dict[str, Any] = _strip_empty({
                "vid": r.get("voucher_id"),
                "vn": r.get("voucher_no"),
                "dt": r.get("voucher_date") or r.get("date"),
                "pc": r.get("period"),
                "sc": r_sc if r_sc != subj_code_top else None,
                "sn": r_sn if r_sn != subj_name_top else None,
                "sm": r.get("summary"),
                "dr": _short_dir(r.get("direction")),
                "amt": _money_num(r.get("amount")),
                "bal": _money_num(r.get("book_balance")),
                "fbal": _money_num(r.get("filtered_balance")),
                "cp": _compact_cp_list(
                    r.get("counterparty_subjects"),
                    seen_cp_codes=seen_cp_codes,
                    subject_paths=subject_paths,
                ),
            })
            if r.get("counterparty_cash") is not None:
                row_out["cash"] = bool(r["counterparty_cash"])
                row_out["ambig"] = bool(r.get("counterparty_cash_ambiguous"))
            elif r.get("counterparty_cash_ambiguous") is not None:
                row_out["ambig"] = bool(r["counterparty_cash_ambiguous"])
            if r.get("reconciled") is not None:
                row_out["rec"] = bool(r["reconciled"])
            compact_rows.append(row_out)
        if subject_paths:
            body["subject_paths"] = subject_paths
        body["rows"] = compact_rows

        # 智能下一步建议
        subj_code = (subj or {}).get("code") if isinstance(subj, dict) else None
        if bid is not None and subj_code:
            from_p = (call_args or {}).get("from_period")
            if not from_p and payload.get("from_period") == payload.get("to_period"):
                kw_arg = (call_args or {}).get("keyword")
                e_args: dict[str, Any] = {"book": bid, "subject_code": subj_code, "from_period": "earliest"}
                if kw_arg:
                    # 拆户时保留 keyword：要的是「这个人的全部历史」，不是整个共户科目
                    e_args["keyword"] = kw_arg
                next_calls.append({
                    "tool": "query_ledger_detail",
                    "arguments": e_args,
                    "why": (f"按摘要「{kw_arg}」查该科目自首期以来的全部往来" if kw_arg
                            else "查看该科目自首期以来的完整滚动明细与历史往来"),
                })
            if compact_rows and not (call_args or {}).get("include_counterparty") and not any("cp" in r for r in compact_rows):
                nc_args: dict[str, Any] = {"book": bid, "subject_code": subj_code, "include_counterparty": True}
                for keep_k in ("from_period", "period", "keyword", "direction"):
                    if (call_args or {}).get(keep_k):
                        nc_args[keep_k] = call_args[keep_k]
                next_calls.append({
                    "tool": "query_ledger_detail",
                    "arguments": nc_args,
                    "why": "附带对侧科目与是否触及资金（核实实际收付款）",
                })
    else:
        # mode == "prefix"
        if payload.get("code_prefix"):
            body["code_prefix"] = payload["code_prefix"]
        raw_totals = payload.get("subject_totals") or []
        sum_dr = _ZERO
        sum_cr = _ZERO
        sum_cnt = 0
        leaf_cnt = 0
        compact_totals: list[dict[str, Any]] = []
        for st in raw_totals:
            if not isinstance(st, dict):
                continue
            d_val = _to_decimal(st.get("debit")) or _ZERO
            c_val = _to_decimal(st.get("credit")) or _ZERO
            is_sub = bool(st.get("is_subtotal"))
            if not is_sub:
                sum_dr += d_val
                sum_cr += c_val
                sum_cnt += int(st.get("entries") or 0)
                leaf_cnt += 1
            t_row: dict[str, Any] = {
                "sc": st.get("subject_code"),
                "sn": st.get("subject_name"),
                "cnt": int(st.get("entries") or 0),
                "debit": _dec_to_json_num(d_val),
                "credit": _dec_to_json_num(c_val),
                "net": _dec_to_json_num(d_val - c_val),
                "sub": is_sub,
            }
            if st.get("subject_id"):
                t_row["sid"] = st["subject_id"]
            compact_totals.append(t_row)

        net_dec = sum_dr - sum_cr
        body["summary"] = {
            "debit": _dec_to_json_num(sum_dr),
            "credit": _dec_to_json_num(sum_cr),
            "net": _dec_to_json_num(net_dec),
            "net_abs": _dec_to_json_num(abs(net_dec)),
            "side": _side_of_dec(net_dec),
            "entry_count": sum_cnt or int(payload.get("total") or 0),
            "leaf_subjects": leaf_cnt,
        }
        if compact_totals:
            body["subject_totals"] = compact_totals

        compact_rows = []
        seen_prefix_codes: set[str] = set()
        for r in raw_rows:
            if not isinstance(r, dict):
                continue
            d_val = _to_decimal(r.get("debit")) or _ZERO
            c_val = _to_decimal(r.get("credit")) or _ZERO
            r_sc = r.get("subject_code")
            r_sn = r.get("subject_name")
            show_sn = None
            if r_sc and r_sc not in seen_prefix_codes:
                seen_prefix_codes.add(r_sc)
                show_sn = r_sn
            elif not r_sc:
                show_sn = r_sn
            row_out = _strip_empty({
                "vid": r.get("voucher_id"),
                "vn": r.get("voucher_no"),
                "dt": r.get("date") or r.get("voucher_date"),
                "sc": r_sc,
                "sn": show_sn,
                "sm": r.get("summary"),
            })
            if d_val != _ZERO and c_val == _ZERO:
                row_out["dr"] = "D"
                row_out["amt"] = _dec_to_json_num(d_val)
            elif c_val != _ZERO and d_val == _ZERO:
                row_out["dr"] = "C"
                row_out["amt"] = _dec_to_json_num(c_val)
            else:
                row_out["debit"] = _dec_to_json_num(d_val)
                row_out["credit"] = _dec_to_json_num(c_val)
            compact_rows.append(row_out)
        body["rows"] = compact_rows

        if bid is not None and compact_totals:
            first_leaf = next((t for t in compact_totals if not t.get("sub") and t.get("sc")), None)
            if first_leaf:
                next_calls.append({
                    "tool": "query_ledger_detail",
                    "arguments": {"book": bid, "subject_code": first_leaf["sc"], "from_period": "earliest"},
                    "why": f"下钻「{first_leaf['sc']} {first_leaf['sn']}」跨期滚动明细",
                })

    if isinstance(payload.get("table"), str) and payload["table"]:
        body["table"] = payload["table"]

    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    total = int(payload.get("total") if payload.get("total") is not None else len(body.get("rows") or []))
    returned = len(body.get("rows") or [])
    truncated = bool(
        payload.get("artifact")
        or paging.get("has_more")
        or paging.get("truncated")
        or (total > returned)
    )
    return body, total, returned, truncated, next_calls


def _hoist_row_defaults(rows: list[dict[str, Any]], keys: tuple[str, ...]) -> dict[str, Any]:
    """当多行表格中某些静态属性全行一致时，提升到顶层 ``row_defaults`` 减少重复键开销。"""
    if len(rows) < 2:
        return {}
    defaults: dict[str, Any] = {}
    for k in keys:
        if all(k in r for r in rows):
            first = rows[0][k]
            if not isinstance(first, (dict, list)) and all(type(r[k]) is type(first) and r[k] == first for r in rows):
                defaults[k] = first
                for r in rows:
                    r.pop(k, None)
    return defaults


def _compact_balance_rows(raw_rows: list[Any], *, seen_codes: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        code = r.get("code") or r.get("subject_code")
        name = r.get("name") or r.get("subject_name")
        side = r.get("side")
        open_side = r.get("opening_side")
        open_num = _signed_balance_num(r.get("opening"), open_side)
        bal_num = _signed_balance_num(r.get("closing"), side)
        p_dr = _money_num(r.get("period_debit"))
        p_cr = _money_num(r.get("period_credit"))
        ytd_dr = _money_num(r.get("ytd_debit"))
        ytd_cr = _money_num(r.get("ytd_credit"))
        row: dict[str, Any] = _strip_empty({
            "sid": r.get("subject_id"),
            "sc": code,
            "sn": name,
            "sp": _emit_sp(r.get("path"), name, code, seen_codes),
            "cat": r.get("category_name") or r.get("category"),
            "dr": _short_dir(r.get("direction")),
            "open": open_num if open_num is not None else _ZERO_MONEY,
            "p_dr": p_dr if p_dr is not None else _ZERO_MONEY,
            "p_cr": p_cr if p_cr is not None else _ZERO_MONEY,
            "ytd_dr": ytd_dr if ytd_dr is not None else _ZERO_MONEY,
            "ytd_cr": ytd_cr if ytd_cr is not None else _ZERO_MONEY,
            "bal": bal_num if bal_num is not None else _ZERO_MONEY,
            "side": side,
            "leaf": bool(r.get("included_in_totals", True)),
            "cf": bool(r.get("contains_carry_forward")),
        })
        out.append(row)
    return out


def _balance_summary_from_filtered(filtered: Any) -> Optional[dict[str, Any]]:
    if not isinstance(filtered, dict):
        return None
    cd = _to_decimal(filtered.get("closing_debit")) or _ZERO
    cc = _to_decimal(filtered.get("closing_credit")) or _ZERO
    od = _to_decimal(filtered.get("opening_debit")) or _ZERO
    oc = _to_decimal(filtered.get("opening_credit")) or _ZERO
    closing_net = cd - cc
    opening_net = od - oc
    return {
        "leaf_count": int(filtered.get("row_count") or 0),
        "opening": _dec_to_json_num(opening_net),
        "period_debit": _money_num(filtered.get("period_debit")),
        "period_credit": _money_num(filtered.get("period_credit")),
        "ytd_debit": _money_num(filtered.get("ytd_debit")),
        "ytd_credit": _money_num(filtered.get("ytd_credit")),
        "closing_debit": _dec_to_json_num(cd),
        "closing_credit": _dec_to_json_num(cc),
        "closing": _dec_to_json_num(closing_net),
        "closing_abs": _dec_to_json_num(abs(closing_net)),
        "side": _side_of_dec(closing_net),
    }


def _compact_trial_balance(check: Any) -> Optional[dict[str, Any]]:
    if not isinstance(check, dict):
        return None
    balanced = bool(
        check.get("opening_balanced", True)
        and check.get("period_balanced", True)
        and check.get("closing_balanced", True)
    )
    out: dict[str, Any] = {
        "balanced": balanced,
        "opening_debit": _money_num(check.get("total_opening_debit")),
        "opening_credit": _money_num(check.get("total_opening_credit")),
        "period_debit": _money_num(check.get("total_debit")),
        "period_credit": _money_num(check.get("total_credit")),
        "closing_debit": _money_num(check.get("total_closing_debit")),
        "closing_credit": _money_num(check.get("total_closing_credit")),
    }
    if not balanced:
        out["opening_balanced"] = bool(check.get("opening_balanced"))
        out["period_balanced"] = bool(check.get("period_balanced"))
        out["closing_balanced"] = bool(check.get("closing_balanced"))
    return out


def _keyword_zero_hit_next(
    tool: str,
    book_id: Any,
    call_args: Optional[dict[str, Any]],
) -> list[dict[str, Any]]:
    """科目关键词零命中时的下一步：多词拆开单查，再改到凭证/流水/发票里全局找。

    ``keyword`` 只匹配科目编码与全路径。人名、铺位号常常只出现在**摘要**里，
    多个词也常常不在同一条科目路径上 —— 0 行不等于「账上没有」。
    """
    kw = str((call_args or {}).get("keyword") or "").strip()
    if not kw:
        return []
    out: list[dict[str, Any]] = []
    tokens = [t for t in kw.split() if t]
    if len(tokens) > 1:
        for tok in tokens[:2]:
            args = {k: v for k, v in (call_args or {}).items() if k not in ("keyword", "page")}
            args["keyword"] = tok
            out.append({"tool": tool, "arguments": args,
                        "why": f"多个词要同时出现在一条科目路径上；单独查「{tok}」"})
    g_args: dict[str, Any] = {"query": kw}
    if book_id is not None:
        g_args["book"] = book_id
    out.append({"tool": "global_search", "arguments": g_args,
                "why": "keyword 只匹配科目编码/路径；改在凭证摘要、银行流水、发票里定位"})
    return out


def _render_ledger_balance(
    payload: dict[str, Any],
    *,
    book: Optional[dict[str, Any]],
    call_args: Optional[dict[str, Any]],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    next_calls: list[dict[str, Any]] = []
    bid = book["id"] if book else payload.get("book_id")
    seen_codes: set[str] = set()

    summary = _balance_summary_from_filtered(payload.get("filtered"))
    if summary is not None:
        body["summary"] = summary
    tb = _compact_trial_balance(payload.get("check"))
    if tb is not None:
        body["trial_balance"] = tb

    raw_rows = payload.get("rows") or []
    rows_counts = None
    if not raw_rows and _is_columnar_block(payload.get("rows_compressed")):
        rc = payload["rows_compressed"]
        raw_rows = _unpack_columnar_rows(rc)
        rows_counts = rc.get("counts")
    compact_rows = _compact_balance_rows(raw_rows, seen_codes=seen_codes)
    r_defaults = _hoist_row_defaults(compact_rows, ("cat", "dr"))
    if r_defaults:
        body["row_defaults"] = r_defaults
    body["rows"] = compact_rows
    if isinstance(rows_counts, dict) and rows_counts:
        body["rows_counts"] = _generic_clean(rows_counts)

    # 逐期展开行（group_by_period=true）
    raw_pr = payload.get("period_rows") or []
    pr_block = payload.get("period_rows_compressed")
    if not raw_pr and _is_columnar_block(pr_block):
        raw_pr = _unpack_columnar_rows(pr_block)
        if isinstance(pr_block.get("subject_meta"), dict) and pr_block["subject_meta"]:
            smeta = pr_block["subject_meta"]
            for row in raw_pr:
                sid = str(row.get("subject_id"))
                if sid in smeta and isinstance(smeta[sid], dict):
                    for mk, mv in smeta[sid].items():
                        row.setdefault(mk, mv)
        if isinstance(pr_block.get("zero_period_runs"), list) and pr_block["zero_period_runs"]:
            body["zero_runs"] = _generic_clean(pr_block["zero_period_runs"])
        if isinstance(pr_block.get("counts"), dict) and pr_block["counts"]:
            body["period_counts"] = _generic_clean(pr_block["counts"])

    if raw_pr:
        # 复用 rows 的 seen_codes；已在 rows 出现的科目编码在 period_rows 中省去重复 sid/sn/sp
        rows_codes = {str(r["sc"]) for r in compact_rows if r.get("sc")}
        pr_seen_sn: set[str] = set(rows_codes)
        pr_rows_out: list[dict[str, Any]] = []
        for pr in raw_pr:
            if not isinstance(pr, dict):
                continue
            pr_sc = pr.get("code")
            pr_sn = pr.get("name")
            pr_sc_key = str(pr_sc) if pr_sc else ""
            show_meta = not pr_sc_key or pr_sc_key not in pr_seen_sn
            if pr_sc_key:
                pr_seen_sn.add(pr_sc_key)
            pr_open = _money_num(pr.get("opening"))
            pr_dr = _money_num(pr.get("debit"))
            pr_cr = _money_num(pr.get("credit"))
            pr_bal = _money_num(pr.get("closing"))
            pr_rows_out.append(_strip_empty({
                "pc": pr.get("period_code"),
                "sid": pr.get("subject_id") if show_meta else None,
                "sc": pr_sc,
                "sn": pr_sn if show_meta else None,
                "sp": _emit_sp(pr.get("path"), pr_sn, pr_sc, seen_codes),
                "open": pr_open if pr_open is not None else _ZERO_MONEY,
                "debit": pr_dr if pr_dr is not None else _ZERO_MONEY,
                "credit": pr_cr if pr_cr is not None else _ZERO_MONEY,
                "bal": pr_bal if pr_bal is not None else _ZERO_MONEY,
                "side": pr.get("side"),
                "cnt": int(pr.get("entries") or 0),
                "cf": bool(pr.get("contains_carry_forward")),
            }))
        body["period_rows"] = pr_rows_out

    if isinstance(payload.get("table"), str) and payload["table"]:
        body["table"] = payload["table"]
    if isinstance(payload.get("period_table"), str) and payload["period_table"]:
        body["period_table"] = payload["period_table"]

    # 跨账套结果（严禁合并合计，逐本独立输出）
    if isinstance(payload.get("books"), list) and payload["books"]:
        compact_books = []
        for b in payload["books"]:
            if not isinstance(b, dict):
                continue
            b_seen: set[str] = set()
            b_rows = _compact_balance_rows(b.get("rows") or [], seen_codes=b_seen)
            b_defaults = _hoist_row_defaults(b_rows, ("cat", "dr"))
            b_item = _strip_empty({
                "book": _book_ref(b.get("book_id"), b.get("book_name")),
                "status": b.get("status"),
                "period": b.get("period"),
                "summary": _balance_summary_from_filtered(b.get("filtered")),
                "row_defaults": b_defaults or None,
                "rows": b_rows,
                "total": b.get("total", 0),
                "notes": _clean_notes(b.get("notes"), tool="ledger_balance"),
                "error": b.get("error"),
            })
            compact_books.append(b_item)
        body["books"] = compact_books

    # 智能下一步
    if bid is not None:
        if not payload.get("carry_forward_excluded") and any(r.get("cf") for r in compact_rows):
            next_args = dict(call_args or {"book": bid})
            next_args["exclude_carry_forward"] = True
            next_calls.append({
                "tool": "ledger_balance",
                "arguments": next_args,
                "why": "当前含损益结转分录，剔除结转后查看真实收入/费用发生额",
            })
        leaf_row = next((r for r in compact_rows if r.get("leaf", True) and r.get("sc")), None)
        if leaf_row:
            next_calls.append({
                "tool": "query_ledger_detail",
                "arguments": {"book": bid, "subject_code": leaf_row["sc"], "from_period": "earliest"},
                "why": f"查看「{leaf_row['sc']} {leaf_row.get('sn', '')}」逐笔滚动明细（共户可加 keyword 拆户）",
            })

    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    total = int(payload.get("total") if payload.get("total") is not None else len(compact_rows))
    if not total:
        next_calls.extend(_keyword_zero_hit_next(
            "ledger_balance", book["id"] if book else payload.get("book_id"), call_args))
    returned = len(compact_rows)
    truncated = bool(
        payload.get("artifact")
        or paging.get("has_more")
        or paging.get("truncated")
        or (total > returned)
    )
    return body, total, returned, truncated, next_calls


def _render_search_vouchers(
    payload: dict[str, Any],
    *,
    book: Optional[dict[str, Any]],
    call_args: Optional[dict[str, Any]],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    next_calls: list[dict[str, Any]] = []
    bid = book["id"] if book else payload.get("book_id")
    subject_paths: dict[str, str] = {}

    total = int(payload.get("total") or 0)
    matched_entries = int(payload.get("matched_entries") or 0)
    sum_block: dict[str, Any] = {
        "vouchers": total,
        "entries": matched_entries,
    }
    raw_msum = payload.get("summary")
    if isinstance(raw_msum, dict):
        for k in ("debit", "credit", "net"):
            if raw_msum.get(k) is not None:
                sum_block[k] = _money_num(raw_msum[k])
    body["summary"] = sum_block

    raw_items = payload.get("items") or []
    has_truncated_entries = False
    compact_rows: list[dict[str, Any]] = []
    for v in raw_items:
        if not isinstance(v, dict):
            continue
        raw_entries = v.get("entries")
        has_entries = isinstance(raw_entries, list) and bool(raw_entries)
        t_dr = _money_num(v.get("total_debit"))
        t_cr = _money_num(v.get("total_credit"))
        v_row: dict[str, Any] = _strip_empty({
            "vid": v.get("voucher_id"),
            "vn": v.get("voucher_no"),
            "dt": v.get("voucher_date"),
            "pc": v.get("period_code"),
            "status": v.get("status"),
            "rmk": v.get("remark"),
            "sm": v.get("summary_preview"),
            "cnt": v.get("entry_count"),
            "amt": t_dr if t_dr == t_cr else None,
            "debit": t_dr if t_dr != t_cr else None,
            "credit": t_cr if t_dr != t_cr else None,
            # 仅展开分录（准备核对/修改凭证）时附带乐观锁 version，纯列表浏览省去 ~52B/行
            "ver": v.get("version") if has_entries else None,
            "cf": bool(v.get("is_carry_forward")),
        })
        if v.get("attachments"):
            v_row["att"] = v["attachments"]
        if has_entries:
            e_list = []
            for e in raw_entries:
                if not isinstance(e, dict):
                    continue
                sc = e.get("subject_code")
                sn = e.get("subject_name")
                _register_sp(subject_paths, sc, e.get("subject_path"), sn)
                e_out = _strip_empty({
                    "sid": e.get("subject_id"),
                    "sc": sc,
                    "sn": sn,
                    "dr": _short_dir(e.get("direction")),
                    "amt": _money_num(e.get("amount")),
                    "sm": e.get("summary"),
                })
                if e.get("matched_tokens"):
                    e_out["hit"] = e["matched_tokens"]
                if e.get("counterparty_cash") is not None:
                    e_out["cash"] = bool(e["counterparty_cash"])
                    e_out["ambig"] = bool(e.get("counterparty_cash_ambiguous"))
                elif e.get("counterparty_cash_ambiguous") is not None:
                    e_out["ambig"] = bool(e["counterparty_cash_ambiguous"])
                aux = aux_ref_of(e.get("aux_ref"))
                if aux:
                    e_out["aux"] = aux
                e_list.append(e_out)
            v_row["entries"] = e_list
            is_complete = bool(v.get("entries_complete", True))
            v_row["entries_complete"] = is_complete
            if not is_complete:
                v_row["entries_returned"] = len(e_list)
                has_truncated_entries = True
        if v.get("counterparty_totals"):
            cp_totals_out: list[dict[str, Any]] = []
            for c in v["counterparty_totals"]:
                if not isinstance(c, dict):
                    continue
                c_sc = c.get("subject_code")
                c_path = str(c.get("subject_path") or "").strip()
                c_sn = c_path.rsplit(" › ", 1)[-1].strip() if c_path else None
                _register_sp(subject_paths, c_sc, c_path, c_sn)
                cp_totals_out.append(_strip_empty({
                    "sid": c.get("subject_id"),
                    "sc": c_sc,
                    "sn": c_sn,
                    "dr": _short_dir(c.get("direction")),
                    "amt": _money_num(c.get("amount")),
                    "cnt": int(c.get("entries") or 0),
                    "cash": bool(c.get("is_cash")),
                }))
            v_row["cp_totals"] = cp_totals_out
        compact_rows.append(v_row)
    if subject_paths:
        body["subject_paths"] = subject_paths
    body["rows"] = compact_rows

    if payload.get("groups") or payload.get("group_totals"):
        if isinstance(payload.get("group_totals"), dict):
            gt = payload["group_totals"]
            body["group_summary"] = {
                "vouchers": gt.get("vouchers", 0),
                "entries": gt.get("entries", 0),
                "debit": _money_num(gt.get("debit")),
                "credit": _money_num(gt.get("credit")),
                "net": _money_num(gt.get("net")),
                "group_total": payload.get("group_total", 0),
            }
        body["groups"] = [
            _strip_empty({
                "key": g.get("key"),
                "label": g.get("label") if g.get("label") != g.get("key") else None,
                "vouchers": g.get("vouchers"),
                "entries": g.get("entries"),
                "debit": _money_num(g.get("debit")),
                "credit": _money_num(g.get("credit")),
                "net": _money_num(g.get("net")),
            })
            for g in (payload.get("groups") or []) if isinstance(g, dict)
        ]

    if payload.get("hints"):
        body["hints"] = payload["hints"]

    # 智能下一步
    if bid is not None:
        base_args = dict(call_args or {"book": bid})
        if total > 0 and not base_args.get("include_entries"):
            e_args = {**base_args, "include_entries": True}
            if base_args.get("keyword") or base_args.get("any_keyword") or base_args.get("subject_keyword"):
                e_args["entries_filter"] = "match_only"
            next_calls.append({
                "tool": "search_vouchers",
                "arguments": e_args,
                "why": "展开命中凭证的分录明细",
            })
        elif has_truncated_entries and base_args.get("entries_filter") != "match_only":
            next_calls.append({
                "tool": "search_vouchers",
                "arguments": {**base_args, "include_entries": True, "entries_filter": "match_only"},
                "why": "仅返回命中条件的分录，跳过复合凭证中的无关分录",
            })
        elif total == 0 and not base_args.get("all_years") and not base_args.get("from_date") and not base_args.get("to_date"):
            wider = {k: v for k, v in base_args.items() if k not in ("year", "years", "period")}
            wider["all_years"] = True
            next_calls.append({
                "tool": "search_vouchers",
                "arguments": wider,
                "why": "当前年度无命中，跨本账套全部年度扩大检索",
            })

    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    returned = len(compact_rows)
    truncated = bool(
        payload.get("artifact")
        or paging.get("has_more")
        or paging.get("truncated")
        or has_truncated_entries
        or (total > returned)
    )
    return body, total, returned, truncated, next_calls


def _render_find_subjects(
    payload: dict[str, Any],
    *,
    book: Optional[dict[str, Any]],
    call_args: Optional[dict[str, Any]],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    next_calls: list[dict[str, Any]] = []
    raw_items = payload.get("items") or []
    is_cross = payload.get("book_id") is None
    has_bal = any(isinstance(r, dict) and r.get("closing") is not None for r in raw_items)
    seen_codes: set[str] = set()

    bal_period = None
    leaf_on_page = 0
    compact_rows: list[dict[str, Any]] = []
    for r in raw_items:
        if not isinstance(r, dict):
            continue
        code = r.get("code")
        name = r.get("name")
        if r.get("is_leaf"):
            leaf_on_page += 1
        if not bal_period and r.get("balance_period"):
            bal_period = r["balance_period"]
        row: dict[str, Any] = _strip_empty({
            "book": _book_ref(r.get("book_id"), r.get("book_name")) if is_cross else None,
            "sid": r.get("id") or r.get("subject_id"),
            "sc": code,
            "sn": name,
            "sp": _emit_sp(r.get("path"), name, f"{r.get('book_id', '')}:{code}", seen_codes),
            "lv": r.get("level"),
            "parent": r.get("parent_code") if r.get("parent_code") is not None else None,
            "cat": r.get("category_name") or r.get("category"),
            "dr": _short_dir(r.get("direction")),
            "leaf": bool(r.get("is_leaf")),
            "cash": bool(r.get("is_cash")),
            "active": bool(r.get("active", True)),
        })
        if r.get("closing") is not None:
            row["bal"] = _signed_balance_num(r.get("closing"), r.get("side"))
            row["side"] = r.get("side")
        compact_rows.append(row)

    total = int(payload.get("total") if payload.get("total") is not None else len(compact_rows))
    summary: dict[str, Any] = {
        "total": total,
        "returned": len(compact_rows),
        "leaf_on_page": leaf_on_page,
    }
    if bal_period:
        summary["balance_period"] = bal_period
    if payload.get("by_book"):
        summary["by_book"] = [
            _strip_empty({
                "book": _book_ref(b.get("book_id"), b.get("book_name")),
                "count": b.get("count"),
            })
            for b in payload["by_book"] if isinstance(b, dict)
        ]
    body["summary"] = summary
    fs_defaults = _hoist_row_defaults(compact_rows, ("cat", "dr"))
    if fs_defaults:
        body["row_defaults"] = fs_defaults
    body["rows"] = compact_rows
    if payload.get("hint"):
        body["hint"] = payload["hint"]

    # 智能下一步
    if compact_rows:
        if not has_bal and call_args is not None:
            next_calls.append({
                "tool": "find_subjects",
                "arguments": {**call_args, "include_balance": True},
                "why": "附带查询这些科目的最新期末余额",
            })
        leaf_hit = next((r for r in compact_rows if r.get("leaf") and r.get("sc")), None)
        if leaf_hit:
            target_book = (leaf_hit.get("book") or {}).get("id") or (book["id"] if book else payload.get("book_id"))
            if target_book is not None:
                next_calls.append({
                    "tool": "query_ledger_detail",
                    "arguments": {"book": target_book, "subject_code": leaf_hit["sc"], "from_period": "earliest"},
                    "why": f"查看末级科目「{leaf_hit['sc']} {leaf_hit.get('sn', '')}」滚动明细与余额",
                })

    if not total:
        next_calls.extend(_keyword_zero_hit_next(
            "find_subjects", book["id"] if book else payload.get("book_id"), call_args))

    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    returned = len(compact_rows)
    truncated = bool(
        payload.get("artifact")
        or paging.get("has_more")
        or paging.get("truncated")
        or (total > returned)
    )
    return body, total, returned, truncated, next_calls


def _shared_note_ref(idx: int) -> str:
    """共用备忘的引用键：N1、N2……（短、稳定、不会与账套 id 混淆）。"""
    return f"N{idx + 1}"


def _render_list_books(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    raw_items = payload.get("items") or []
    compact_rows: list[dict[str, Any]] = []
    active_cnt = 0
    # 同一段口径备忘常被一组账套共用（如 6 家民宿同一条收入口径），逐行重复
    # 既占上下文又让人以为是 6 条不同约定：出现 ≥2 次的只在顶层给一次。
    note_counts: dict[str, int] = {}
    for b in raw_items:
        if isinstance(b, dict) and b.get("accounting_notes"):
            key = str(b["accounting_notes"])
            note_counts[key] = note_counts.get(key, 0) + 1
    shared_refs: dict[str, str] = {}
    for text, n in note_counts.items():
        if n >= 2:
            shared_refs[text] = _shared_note_ref(len(shared_refs))
    for b in raw_items:
        if not isinstance(b, dict):
            continue
        active_cnt += 1
        name = b.get("name") or ""
        comp = b.get("company_name") or ""
        cur_p = b.get("current_year_progress") if isinstance(b.get("current_year_progress"), dict) else None
        row: dict[str, Any] = {
            "id": b.get("id"),
            "name": name,
        }
        if comp and comp != name:
            row["company"] = comp
        if b.get("aliases"):
            row["aliases"] = b["aliases"]
        if b.get("accounting_notes"):
            ref = shared_refs.get(str(b["accounting_notes"]))
            if ref:
                row["accounting_notes_ref"] = ref
            else:
                row["accounting_notes"] = b["accounting_notes"]
        sy = b.get("start_year")
        ly = b.get("latest_year")
        if sy is not None and ly is not None:
            row["years_span"] = f"{sy}~{ly}" if sy != ly else str(sy)
        if b.get("current_year") is not None:
            row["cur_year"] = b["current_year"]
        if cur_p:
            row["closed"] = f"{cur_p.get('closed', 0)}/{cur_p.get('total', 12)}"
            row["vouchers"] = cur_p.get("vouchers", 0)
            row["year_closed"] = bool(cur_p.get("year_fully_closed"))
        if b.get("years"):
            row["years"] = [
                {
                    "year": y.get("year"),
                    "closed": f"{y.get('closed', 0)}/{y.get('total', 12)}",
                    "vouchers": y.get("vouchers", 0),
                    "fully_closed": bool(y.get("year_fully_closed")),
                }
                for y in b["years"] if isinstance(y, dict)
            ]
        compact_rows.append(row)

    total = int(payload.get("total") if payload.get("total") is not None else len(compact_rows))
    returned = len(compact_rows)
    body: dict[str, Any] = {
        "summary": {"total": total, "active": active_cnt},
    }
    if shared_refs:
        body["shared_accounting_notes"] = {ref: text for text, ref in shared_refs.items()}
    body["rows"] = compact_rows
    next_calls: list[dict[str, Any]] = []
    if len(compact_rows) == 1 and compact_rows[0].get("id") is not None:
        next_calls.append({
            "tool": "get_book_overview",
            "arguments": {"book": compact_rows[0]["id"]},
            "why": f"查看「{compact_rows[0]['name']}」当前期间、资金源与报表模板",
        })
    truncated = bool(payload.get("artifact") or total > returned)
    return body, total, returned, truncated, next_calls


def _render_book_overview(
    payload: dict[str, Any],
    *,
    book: Optional[dict[str, Any]],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    next_calls: list[dict[str, Any]] = []
    bid = book["id"] if book else None

    pp = payload.get("posting_progress") if isinstance(payload.get("posting_progress"), dict) else {}
    cur_p = payload.get("current_period") if isinstance(payload.get("current_period"), dict) else {}
    last_c = payload.get("latest_closed_period") if isinstance(payload.get("latest_closed_period"), dict) else {}
    fc = payload.get("fund_coverage") if isinstance(payload.get("fund_coverage"), dict) else {}

    summary = _strip_empty({
        "current_year": payload.get("current_year"),
        "current_period": cur_p.get("code"),
        "latest_closed": last_c.get("code"),
        "periods_closed": f"{pp.get('periods_closed', 0)}/{pp.get('periods_total', 0)}" if pp else None,
        "unclosed_since": pp.get("unclosed_since"),
        "last_voucher_date": pp.get("last_voucher_date"),
        "statement_coverage": payload.get("statement_coverage"),
        "fund_sources": fc.get("total"),
        "with_statement": fc.get("with_statement"),
    })
    if summary:
        body["summary"] = summary

    if payload.get("years"):
        body["years"] = [
            _strip_empty({
                "year": y.get("year"),
                "closed": f"{y.get('closed', 0)}/{y.get('total', 12)}",
                "vouchers": y.get("vouchers", 0),
                "subjects": y.get("subject_count"),
                "fully_closed": bool(y.get("year_fully_closed")),
            })
            for y in payload["years"] if isinstance(y, dict)
        ]

    if payload.get("templates"):
        body["templates"] = [
            _strip_empty({
                "id": t.get("id"),
                "code": t.get("code"),
                "name": t.get("name"),
                "type": t.get("type"),
                "builtin": bool(t.get("builtin")),
            })
            for t in payload["templates"] if isinstance(t, dict)
        ]

    if payload.get("cash_subjects"):
        body["cash_subjects"] = [
            _strip_empty({
                "sid": c.get("id"),
                "sc": c.get("code"),
                "sn": c.get("name"),
                "leaf": c.get("is_leaf"),
            })
            for c in payload["cash_subjects"] if isinstance(c, dict)
        ]

    # 期间列表：若未筛选年度且超过 20 期，默认只保留最近 15 期 + 所有未结账/有待办期间，避免上下文爆炸
    raw_periods = payload.get("periods") or []
    periods_total = len(raw_periods)
    periods_folded = False
    if raw_periods:
        selected = raw_periods
        if payload.get("period_year_filter") is None and len(raw_periods) > _OVERVIEW_MAX_PERIODS:
            tail = raw_periods[-_OVERVIEW_RECENT_PERIODS:]
            tail_ids = {id(x) for x in tail}
            actionable = [
                p for p in raw_periods[:-_OVERVIEW_RECENT_PERIODS]
                if isinstance(p, dict) and (
                    not p.get("locked")
                    or (p.get("pending_invoices") or 0) > 0
                    or (p.get("unmatched_transactions") or 0) > 0
                )
            ]
            selected = actionable + [p for p in tail if id(p) in tail_ids]
            periods_folded = len(selected) < len(raw_periods)

        body["periods"] = [
            _strip_empty({
                "pc": p.get("code"),
                "locked": bool(p.get("locked")),
                "vouchers": int(p.get("vouchers") or 0),
                "cf_vouchers": int(p.get("carry_forward_vouchers") or 0),
                "pending_inv": int(p.get("pending_invoices") or 0),
                "unmatched_tx": int(p.get("unmatched_transactions") or 0),
            })
            for p in selected if isinstance(p, dict)
        ]
        if periods_folded:
            body["periods_total"] = periods_total
            years_avail = sorted({p.get("year") for p in raw_periods if isinstance(p, dict) and p.get("year")})
            older_years = [y for y in years_avail if y != payload.get("current_year")]
            if bid is not None and older_years:
                next_calls.append({
                    "tool": "get_book_overview",
                    "arguments": {"book": bid, "year": older_years[-1], "include": ["periods"]},
                    "why": f"已折叠历史期间（显示 {len(selected)}/{periods_total} 期）；查看 {older_years[-1]} 年全部期间",
                })

    if payload.get("fund_sources"):
        body["fund_sources"] = [
            _strip_empty({
                "id": f.get("id"),
                "kind": f.get("kind"),
                "name": f.get("name"),
                "bank": f.get("bank_name"),
                "acct": f.get("account_no"),
                "sc": f.get("subject_code"),
                "has_statement": f.get("has_statement"),
                "stmts": f.get("statement_count"),
                "members": f.get("member_book_count") if f.get("kind") == "SHARED_CARD" else None,
            })
            for f in payload["fund_sources"] if isinstance(f, dict)
        ]

    if periods_total:
        total = periods_total
        returned = len(body.get("periods") or [])
    elif body.get("years"):
        total = len(body["years"])
        returned = total
    elif body.get("fund_sources"):
        total = len(body["fund_sources"])
        returned = total
    else:
        total = 0
        returned = 0
    truncated = bool(payload.get("artifact") or periods_folded)
    return body, total, returned, truncated, next_calls


def _render_global_search(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    if payload.get("query") is not None:
        body["query"] = payload["query"]
    if payload.get("tokens"):
        body["tokens"] = payload["tokens"]
    if payload.get("auto_amount_matched"):
        body["auto_amount"] = _money_num(payload["auto_amount_matched"])

    books_list = payload.get("books") or []
    subj_list = payload.get("subjects") or []
    voucher_list = payload.get("vouchers") or []
    bank_list = payload.get("bank_hits") or []
    inv_list = payload.get("invoices") or []
    fs_list = payload.get("fund_sources") or []

    subj_total = int(payload.get("subject_total") or len(subj_list))
    voucher_total = int(payload.get("voucher_total") or len(voucher_list))
    bank_total = int(payload.get("bank_total") or len(bank_list))
    inv_total = int(payload.get("invoice_total") or len(inv_list))

    body["summary"] = {
        "searched_books": int(payload.get("searched_book_count") or 0),
        "books": len(books_list),
        "subjects": subj_total,
        "vouchers": voucher_total,
        "fund_sources": len(fs_list),
        "bank": bank_total,
        "invoices": inv_total,
    }

    if payload.get("book_hits"):
        body["book_hits"] = [
            _strip_empty({
                "book": _book_ref(h.get("book_id"), h.get("book_name")),
                "year": h.get("year"),
                "vouchers": h.get("vouchers"),
                "date_from": h.get("earliest_date"),
                "date_to": h.get("latest_date"),
            })
            for h in payload["book_hits"] if isinstance(h, dict)
        ]

    seen_codes: set[str] = set()
    if payload.get("touched_subjects"):
        body["touched_subjects"] = [
            _strip_empty({
                "book": _book_ref(t.get("book_id"), t.get("book_name")),
                "year": t.get("year"),
                # 同编码跨年合并时给出覆盖年度（sid/year 取最新年度那一份）
                "years": (f"{t['years'][0]}~{t['years'][-1]}"
                          if isinstance(t.get("years"), list) and len(t["years"]) > 1 else None),
                "sid": t.get("subject_id"),
                "sc": t.get("code"),
                "sn": t.get("name"),
                "sp": _emit_sp(t.get("path"), t.get("name"), f"{t.get('book_id')}:{t.get('code')}", seen_codes),
                "cat": t.get("category_name") or t.get("category"),
                "entries": t.get("hit_entries"),
                "vouchers": t.get("hit_vouchers"),
                "sampled": bool(t.get("sampled")),
            })
            for t in payload["touched_subjects"] if isinstance(t, dict)
        ]

    if books_list:
        body["books"] = [
            _strip_empty({
                "id": b.get("book_id"),
                "name": b.get("book_name"),
                "company": b.get("company_name") if b.get("company_name") != b.get("book_name") else None,
                "aliases": b.get("aliases"),
                "accounting_notes": b.get("accounting_notes"),
                "start_year": b.get("start_year"),
            })
            for b in books_list if isinstance(b, dict)
        ]

    if subj_list:
        body["subjects"] = [
            _strip_empty({
                "book": _book_ref(s.get("book_id"), s.get("book_name")),
                "year": s.get("year"),
                "sid": s.get("subject_id"),
                "sc": s.get("code"),
                "sn": s.get("name"),
                "sp": _emit_sp(s.get("path"), s.get("name"), f"{s.get('book_id')}:{s.get('code')}", seen_codes),
                "cat": s.get("category_name") or s.get("category"),
                "dr": _short_dir(s.get("direction")),
                "leaf": s.get("is_leaf"),
            })
            for s in subj_list if isinstance(s, dict)
        ]

    if voucher_list:
        uncovered_sp: list[tuple[Any, str, str]] = []
        vouchers_out: list[dict[str, Any]] = []
        for v in voucher_list:
            if not isinstance(v, dict):
                continue
            v_bid = v.get("book_id")
            raw_subjs = v.get("matched_subjects") or []
            struct_subjs: list[dict[str, str]] = []
            for raw_lbl in raw_subjs:
                if isinstance(raw_lbl, dict):
                    sc = str(raw_lbl.get("sc") or raw_lbl.get("code") or "").strip()
                    sn = str(raw_lbl.get("sn") or raw_lbl.get("name") or "").strip()
                    sp = raw_lbl.get("sp") or raw_lbl.get("path")
                else:
                    sc, sn, sp = _parse_code_path(raw_lbl)
                if not sc:
                    continue
                struct_subjs.append({"sc": sc, "sn": sn} if sn else {"sc": sc})
                if sp and f"{v_bid}:{sc}" not in seen_codes:
                    seen_codes.add(f"{v_bid}:{sc}")
                    uncovered_sp.append((v_bid, sc, sp))
            hit_dr = _money_num(v.get("matched_debit"))
            hit_cr = _money_num(v.get("matched_credit"))
            vouchers_out.append(_strip_empty({
                "book": _book_ref(v_bid, v.get("book_name")),
                "vid": v.get("voucher_id"),
                "vn": v.get("voucher_no"),
                "dt": v.get("voucher_date"),
                "pc": v.get("period_code"),
                "sm": v.get("summary_preview"),
                "hit_dr": hit_dr if hit_dr is not None else _ZERO_MONEY,
                "hit_cr": hit_cr if hit_cr is not None else _ZERO_MONEY,
                "total_dr": _money_num(v.get("total_debit")),
                "cnt": v.get("entry_count"),
                "subjects": struct_subjs or None,
            }))
        if uncovered_sp:
            # 跨账套下仅在同编码不同路径冲突时附加 book_id 前缀，否则直接用 sc
            by_sc: dict[str, set[str]] = {}
            for _bid, _sc, _sp in uncovered_sp:
                by_sc.setdefault(_sc, set()).add(_sp)
            sp_map: dict[str, str] = {}
            for _bid, _sc, _sp in uncovered_sp:
                key = f"{_bid}:{_sc}" if len(by_sc[_sc]) > 1 and _bid is not None else _sc
                sp_map.setdefault(key, _sp)
            body["subject_paths"] = sp_map
        body["vouchers"] = vouchers_out

    if fs_list:
        body["fund_sources"] = [
            _strip_empty({
                "id": f.get("source_id"),
                "kind": f.get("kind"),
                "name": f.get("name"),
                "bank": f.get("bank_name"),
                "acct": f.get("account_no"),
                "book": _book_ref(f.get("book_id"), f.get("book_name")),
                "sc": f.get("subject_code"),
            })
            for f in fs_list if isinstance(f, dict)
        ]

    if bank_list:
        body["bank_hits"] = [
            _strip_empty({
                "source": b.get("source_id"),
                "book": _book_ref(b.get("book_id"), b.get("book_name")),
                "dt": b.get("tx_date"),
                "dr": b.get("direction"),
                "amt": _money_num(b.get("amount")),
                "cp": b.get("counterparty_name"),
                "sm": b.get("summary"),
                "st": b.get("status"),
                "vid": b.get("matched_voucher_id"),
            })
            for b in bank_list if isinstance(b, dict)
        ]

    if inv_list:
        inv_rows: list[dict[str, Any]] = []
        for i in inv_list:
            if not isinstance(i, dict):
                continue
            vid = i.get("voucher_id")
            recorded = i.get("recorded")
            if recorded is None:
                recorded = vid is not None
            raw_items = i.get("items") or []
            items_extra = raw_items if (isinstance(raw_items, list) and len(raw_items) > 1) else None
            item_preview = i.get("item_preview")
            if items_extra and item_preview == items_extra[0]:
                item_preview = None  # items[0] 就是它
            # cp 必是购销方之一（进项=销方、销项=购方）；另一方常就是本账套自己。
            # 与 cp 或账套名相同的那一方不再重复给，只留真正多出来的信息。
            cp_name = i.get("counterparty")
            own_names = {n for n in (i.get("book_name"), i.get("company_name")) if n}
            seller = i.get("seller_name")
            buyer = i.get("buyer_name")
            if seller and (seller == cp_name or seller in own_names):
                seller = None
            if buyer and (buyer == cp_name or buyer in own_names):
                buyer = None
            inv_rows.append(_strip_empty({
                "id": i.get("invoice_id"),
                "book": _book_ref(i.get("book_id"), i.get("book_name")),
                "no": i.get("invoice_no"),
                "dt": i.get("issue_date"),
                "type": i.get("invoice_type"),
                "recorded": bool(recorded),
                "st": i.get("status"),
                "rec_st": i.get("recording_status"),
                "cp": i.get("counterparty"),
                "seller": seller,
                "buyer": buyer,
                "excl_tax": _money_num(i.get("total_excl_tax")),
                "tax": _money_num(i.get("total_tax")),
                "amt": _money_num(i.get("total_incl_tax")),
                "vid": vid,
                "vn": i.get("voucher_no"),
                "vdt": i.get("voucher_date"),
                "pc": i.get("period_code"),
                "item": item_preview,
                "items": items_extra,
                "rmk": i.get("remark"),
                "image_urls": i.get("image_urls") or None,
            }))
        body["invoices"] = inv_rows

    raw_actions = [
        {
            "tool": act["tool"],
            "arguments": dict(act.get("arguments") or {}),
            "why": act.get("description") or "",
        }
        for act in (payload.get("actions") or [])
        if isinstance(act, dict) and act.get("tool")
    ]
    # 按价值排序：优先放直接下钻（query_ledger_detail / get_fund_line / ledger_balance），其次收敛搜索与凭证精查
    _prio = {"query_ledger_detail": 0, "get_fund_line": 1, "ledger_balance": 2, "global_search": 3, "search_vouchers": 4}
    next_calls: list[dict[str, Any]] = []
    seen_tools: dict[str, int] = {}
    for item in sorted(raw_actions, key=lambda a: _prio.get(a["tool"], 5)):
        t = item["tool"]
        if seen_tools.get(t, 0) >= 2:
            continue
        seen_tools[t] = seen_tools.get(t, 0) + 1
        next_calls.append(item)

    total = len(books_list) + subj_total + voucher_total + len(fs_list) + bank_total + inv_total
    tokens = payload.get("tokens") if isinstance(payload.get("tokens"), list) else []
    if not total and len(tokens) > 1:
        # 多词是 AND：任一个词对不上就整体 0。拆开单查，看是哪个词拖了后腿。
        for tok in tokens[:3]:
            next_calls.append({
                "tool": "global_search",
                "arguments": {"query": tok},
                "why": f"多个词须同时命中；单独查「{tok}」",
            })
    returned = len(books_list) + len(subj_list) + len(voucher_list) + len(fs_list) + len(bank_list) + len(inv_list)
    count_cut = any(
        isinstance(payload.get(tk), int) and isinstance(payload.get(lk), list) and payload[tk] > len(payload[lk])
        for tk, lk in _COUNT_TRUNCATION_PAIRS
    )
    truncated = bool(payload.get("artifact") or count_cut or total > returned)
    return body, total, returned, truncated, next_calls


def _render_fund_line(
    payload: dict[str, Any],
    *,
    call_args: Optional[dict[str, Any]],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    next_calls: list[dict[str, Any]] = []
    body["source"] = _strip_empty({
        "id": payload.get("source_id"),
        "kind": payload.get("kind"),
        "name": payload.get("name"),
        "bank": payload.get("bank_name"),
        "acct": payload.get("bank_account_no"),
        "bank_available": bool(payload.get("bank_available")),
    })
    if payload.get("side"):
        body["side"] = payload["side"]
    subj_obj = _compact_subject_obj(payload.get("subject"))
    if subj_obj:
        body["subject"] = subj_obj

    if isinstance(payload.get("summary"), dict) and payload["summary"]:
        s = payload["summary"]
        raw_stmts = s.get("statements") or []
        compact_stmts = [
            _strip_empty({
                "id": st.get("statement_id"),
                "filename": st.get("filename"),
                "date_from": st.get("from_date"),
                "date_to": st.get("to_date"),
                "tx_count": st.get("transaction_count"),
            })
            for st in raw_stmts if isinstance(st, dict)
        ] or None
        body["summary"] = _strip_empty({
            "tx_count": s.get("transaction_count"),
            "income": _money_num(s.get("income_total")),
            "expense": _money_num(s.get("expense_total")),
            "net": _money_num(s.get("net_change")),
            "opening": _money_num(s.get("opening_balance")),
            "closing": _money_num(s.get("closing_balance")),
            "chain": s.get("chain_status"),
            "issues": int(s.get("issue_count") or 0),
            "statements": compact_stmts,
        })

    if isinstance(payload.get("book_summary"), dict) and payload["book_summary"]:
        bs = payload["book_summary"]
        bc = _to_decimal(bs.get("closing")) or _ZERO
        body["book_summary"] = _strip_empty({
            "opening": _money_num(bs.get("opening")),
            "debit": _money_num(bs.get("debit")),
            "credit": _money_num(bs.get("credit")),
            "closing": _dec_to_json_num(bc),
            "closing_abs": _dec_to_json_num(abs(bc)),
            "side": bs.get("side") or _side_of_dec(bc),
            "entry_count": bs.get("entry_count"),
        })

    if isinstance(payload.get("comparison"), dict) and payload["comparison"]:
        body["comparison"] = _generic_clean(payload["comparison"])

    if payload.get("members"):
        body["members"] = [
            _strip_empty({
                "book": _book_ref(m.get("book_id"), m.get("book_name")),
                "sc": m.get("subject_code"),
                "sn": m.get("subject_name"),
            })
            for m in payload["members"] if isinstance(m, dict)
        ]

    if payload.get("book_periods"):
        body["book_periods"] = [
            _strip_empty({
                "pc": bp.get("month") or bp.get("period"),
                "debit": _money_num(bp.get("debit")),
                "credit": _money_num(bp.get("credit")),
                "bal": _money_num(bp.get("closing")),
                "cnt": int(bp.get("count") or 0),
                "complete": bool(bp.get("complete", True)),
            })
            for bp in payload["book_periods"] if isinstance(bp, dict)
        ]

    raw_rows = payload.get("rows") or []
    compact_rows = [
        _strip_empty({
            "id": r.get("id"),
            "dt": r.get("tx_date") or r.get("date"),
            "dr": r.get("direction"),
            "amt": _money_num(r.get("amount")),
            "bal": _money_num(r.get("balance")),
            "cp": r.get("counterparty_name"),
            "sm": r.get("summary") or r.get("purpose"),
            "st": r.get("status"),
            "vid": r.get("matched_voucher_id"),
            "owner": r.get("owner_name"),
            "rec": bool(r["reconciled"]) if r.get("reconciled") is not None else None,
        })
        for r in raw_rows if isinstance(r, dict)
    ]
    if compact_rows or payload.get("side") in ("bank", "both"):
        body["rows"] = compact_rows

    raw_book_rows = payload.get("book_rows") or []
    if raw_book_rows or payload.get("side") in ("book", "both"):
        is_shared = payload.get("kind") == "SHARED_CARD"
        body["book_rows"] = [
            _strip_empty({
                "eid": r.get("id"),
                "vid": r.get("voucher_id"),
                "vn": r.get("voucher_no"),
                "dt": r.get("voucher_date"),
                "pc": r.get("period"),
                "book": _book_ref(r.get("book_id"), r.get("book_name")) if is_shared else None,
                "sc": r.get("subject_code"),
                "sn": r.get("subject_name"),
                "sm": r.get("summary"),
                "dr": _short_dir(r.get("direction")),
                "amt": _money_num(r.get("amount")),
                "bal": _money_num(r.get("book_balance")),
                "rec": bool(r["reconciled"]) if r.get("reconciled") is not None else None,
            })
            for r in raw_book_rows if isinstance(r, dict)
        ]

    if payload.get("issues"):
        body["issues"] = _generic_clean(payload["issues"])
    if payload.get("book_issues"):
        body["book_issues"] = _generic_clean(payload["book_issues"])
    if payload.get("ignored_params"):
        body["ignored_params"] = payload["ignored_params"]

    if call_args and payload.get("side") == "bank":
        next_calls.append({
            "tool": "get_fund_line",
            "arguments": {**call_args, "side": "both"},
            "why": "同步拉取账面侧分录与余额，进行银企双侧对照",
        })
    elif call_args and payload.get("side") == "book" and payload.get("bank_available"):
        next_calls.append({
            "tool": "get_fund_line",
            "arguments": {**call_args, "side": "both"},
            "why": "该资金源有银行对账单，切至双侧对照核对银企差异",
        })

    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    bpaging = payload.get("book_paging") if isinstance(payload.get("book_paging"), dict) else {}
    if payload.get("side") == "book":
        total = int(payload.get("book_total") if payload.get("book_total") is not None else len(body.get("book_rows") or []))
        returned = len(body.get("book_rows") or [])
    else:
        total = int(payload.get("total") if payload.get("total") is not None else len(compact_rows))
        returned = len(compact_rows)
    truncated = bool(
        payload.get("artifact")
        or paging.get("has_more")
        or paging.get("truncated")
        or bpaging.get("has_more")
        or bpaging.get("truncated")
        or (total > returned)
    )
    return body, total, returned, truncated, next_calls


def _compact_trend_rows(raw_series: Any) -> list[dict[str, Any]]:
    return [
        _strip_empty({
            "pc": pt.get("period"),
            "income": _money_num(pt.get("income")),
            "expense": _money_num(pt.get("expense")),
            "net": _money_num(pt.get("net")),
            "has_vouchers": bool(pt["has_vouchers"]) if pt.get("has_vouchers") is not None else None,
        })
        for pt in (raw_series or []) if isinstance(pt, dict)
    ]


def _render_income_expense_trend(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    totals = payload.get("totals") if isinstance(payload.get("totals"), dict) else {}
    summary = _strip_empty({
        "income": _money_num(totals.get("income")),
        "expense": _money_num(totals.get("expense")),
        "net": _money_num(totals.get("net")),
    })
    if payload.get("yoy_basis"):
        summary["yoy_basis"] = payload["yoy_basis"]
    if isinstance(payload.get("yoy"), dict) and payload["yoy"]:
        summary["yoy"] = _generic_clean(payload["yoy"])
    if summary:
        body["summary"] = summary

    if isinstance(totals.get("subjects_included"), list) and totals["subjects_included"]:
        # ``leaf_subjects`` 是这个一级科目下纳入统计的**末级科目个数**，不是分录笔数
        # —— 全站 ``cnt`` 都指笔数，同名会让「电费净收益 cnt=1」被读成「只有 1 笔」。
        # 收入、费用都为 0 的一级科目只列编码名称，不占整行。
        active_buckets: list[dict[str, Any]] = []
        idle_buckets: list[str] = []
        for s in totals["subjects_included"]:
            if not isinstance(s, dict):
                continue
            income = _money_num(s.get("income")) if s.get("income") is not None else _ZERO_MONEY
            expense = _money_num(s.get("expense")) if s.get("expense") is not None else _ZERO_MONEY
            if income == _ZERO_MONEY and expense == _ZERO_MONEY:
                idle_buckets.append(f"{s.get('code') or ''} {s.get('name') or ''}".strip())
                continue
            active_buckets.append(_strip_empty({
                "sc": s.get("code"),
                "sn": s.get("name"),
                "income": income,
                "expense": expense,
                "leaf_subjects": int(s.get("subject_count") or 0),
            }))
        if active_buckets:
            body["subjects_included"] = active_buckets
        if idle_buckets:
            body["subjects_idle"] = idle_buckets

    body["rows"] = _compact_trend_rows(payload.get("series"))

    if "incomplete_periods" in payload and payload["incomplete_periods"] is not None:
        body["incomplete_periods"] = payload["incomplete_periods"]
    if isinstance(payload.get("books"), list) and payload["books"]:
        body["books"] = [
            _strip_empty({
                "book": _book_ref(b.get("book_id"), b.get("book_name")),
                "status": b.get("status"),
                "year": b.get("year"),
                "yoy_basis": b.get("yoy_basis"),
                "yoy": _generic_clean(b.get("yoy")) if isinstance(b.get("yoy"), dict) and b.get("yoy") else None,
                "rows": _compact_trend_rows(b.get("series")),
                "coverage": _compact_coverage(b.get("coverage")),
                "notes": _clean_notes(b.get("notes"), tool="income_expense_trend"),
                "error": _generic_clean(b.get("error")) if b.get("error") else None,
            })
            for b in payload["books"] if isinstance(b, dict)
        ]

    total = len(body["rows"])
    return body, total, total, bool(payload.get("artifact")), []


def _compact_report_columns(raw_cols: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in (raw_cols or []):
        if not isinstance(c, dict):
            continue
        out.append(_strip_empty({
            "col_no": c.get("col_no"),
            "label": c.get("label"),
            "kind": c.get("kind"),
            "side": c.get("side"),
            "hidden": True if c.get("hidden") else None,
        }))
    return out


def _compact_report_rows(raw_rows: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for r in (raw_rows or []):
        if not isinstance(r, dict):
            continue
        cells_out = [
            _strip_empty({
                "col_no": cell.get("col_no"),
                "value": _money_num(cell.get("value")),
                "formula": cell.get("formula"),
                "error": cell.get("error"),
            })
            for cell in (r.get("cells") or []) if isinstance(cell, dict)
        ]
        out.append(_strip_empty({
            "row_no": r.get("row_no"),
            "label": r.get("label"),
            "right_label": r.get("right_label"),
            "indent": r.get("indent") if r.get("indent") else None,
            "bold": True if r.get("bold") else None,
            "hidden": True if r.get("hidden") else None,
            "cells": cells_out,
        }))
    return out


def _compact_uncovered_subjects(raw_list: Any) -> list[dict[str, Any]]:
    return [
        _strip_empty({
            "sc": u.get("code"),
            "sn": u.get("name"),
            "cat": u.get("category"),
            "ytd": _money_num(u.get("ytd_amount")),
            "net_effect": _money_num(u.get("net_effect")),
            "children": u.get("children") if u.get("children") else None,
        })
        for u in (raw_list or []) if isinstance(u, dict)
    ]


def _render_report_result(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    tpl = payload.get("template")
    if isinstance(tpl, dict):
        body["template"] = _strip_empty({
            "code": tpl.get("code"),
            "name": tpl.get("name"),
            "type": tpl.get("type"),
        })

    checks = payload.get("checks") if isinstance(payload.get("checks"), dict) else {}
    errors = payload.get("errors") or []
    uncovered = payload.get("uncovered_subjects") or []
    raw_q = payload.get("quality")
    if isinstance(raw_q, dict):
        summary: dict[str, Any] = _generic_clean(raw_q)
    else:
        summary = _strip_empty({
            "quality": raw_q,
            "balanced": checks.get("balanced"),
            "profit_vs_trend_ok": checks.get("profit_vs_trend_ok"),
            "carry_forward_amount": _money_num(payload.get("carry_forward_period_amount")),
            "errors": len(errors),
            "uncovered": len(uncovered),
        })
    if summary:
        body["summary"] = summary

    if payload.get("columns"):
        body["columns"] = _compact_report_columns(payload["columns"])
    raw_rows = payload.get("rows") or []
    body["rows"] = _compact_report_rows(raw_rows)
    if checks:
        cleaned_checks = _generic_clean(checks)
        # 剔除空数组噪声，保留核心校验结论与非空异常清单
        cleaned_checks = {
            k: v for k, v in cleaned_checks.items()
            if not (isinstance(v, list) and not v)
        }
        if cleaned_checks:
            body["checks"] = cleaned_checks
    if uncovered:
        body["uncovered_subjects"] = _compact_uncovered_subjects(uncovered)
    if errors:
        body["errors"] = errors
    warn_notices = [
        _strip_empty({
            "code": n.get("code"),
            "text": n.get("text"),
            "codes": n.get("codes") or None,
            "amount": _money_num(n.get("amount")),
        })
        for n in (payload.get("notices") or [])
        if isinstance(n, dict) and n.get("level") == "warning"
    ]
    if warn_notices:
        body["warnings"] = warn_notices
    if isinstance(payload.get("books"), list) and payload["books"]:
        compact_books: list[dict[str, Any]] = []
        for b in payload["books"]:
            if not isinstance(b, dict):
                continue
            bp = b.get("period")
            bp_code = bp.get("code") if isinstance(bp, dict) else bp
            btpl = b.get("template")
            bchecks = b.get("checks") if isinstance(b.get("checks"), dict) else {}
            bchecks_clean = {
                k: v for k, v in _generic_clean(bchecks).items()
                if not (isinstance(v, list) and not v)
            } if bchecks else None
            compact_books.append(_strip_empty({
                "book": _book_ref(b.get("book_id"), b.get("book_name")),
                "status": b.get("status"),
                "period": bp_code,
                "quality": b.get("quality"),
                "template": _strip_empty({
                    "code": btpl.get("code"),
                    "name": btpl.get("name"),
                    "type": btpl.get("type"),
                }) if isinstance(btpl, dict) else None,
                "columns": _compact_report_columns(b.get("columns")) or None,
                "rows": _compact_report_rows(b.get("rows")),
                "checks": bchecks_clean or None,
                "uncovered_subjects": _compact_uncovered_subjects(b.get("uncovered_subjects")) or None,
                "errors": b.get("errors") or None,
                "coverage": _compact_coverage(b.get("coverage")),
                "notes": _clean_notes(b.get("notes"), tool="render_report"),
                "error": _generic_clean(b.get("error")) if b.get("error") else None,
            }))
        body["books"] = compact_books
    total = len(body["rows"])
    return body, total, total, bool(payload.get("artifact")), []


def _render_shared_card_links(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    card = payload.get("card")
    if isinstance(card, dict):
        body["card"] = _strip_empty({
            "id": card.get("id"),
            "name": card.get("name"),
            "bank": card.get("bank_name"),
            "acct": card.get("account_no"),
        })
    if payload.get("members"):
        body["members"] = [
            _strip_empty({
                "book": _book_ref(m.get("book_id"), m.get("book_name")),
                "sc": m.get("subject_code"),
                "sn": m.get("subject_name"),
            })
            for m in payload["members"] if isinstance(m, dict)
        ]
    counts = payload.get("counts")
    if isinstance(counts, dict) and counts:
        body["summary"] = _generic_clean(counts)
    raw_links = payload.get("links") or []
    compact_rows: list[dict[str, Any]] = []
    for lk in raw_links:
        if not isinstance(lk, dict):
            continue
        amt = _money_num(lk.get("amount"))
        v_amt = _money_num(lk.get("voucher_amount"))
        diff = _money_num(lk.get("difference"))
        row: dict[str, Any] = _strip_empty({
            "id": lk.get("id"),
            "dr": lk.get("direction"),
            "amt": amt,
            "v_amt": v_amt if v_amt is not None else _ZERO_MONEY,
            "diff": diff if diff is not None else _ZERO_MONEY,
            "note": lk.get("note"),
            "created_at": lk.get("created_at"),
        })
        if lk.get("books"):
            row["books"] = [
                _strip_empty({
                    "book": _book_ref(b.get("book_id"), b.get("book_name")),
                    "amt": _money_num(b.get("amount")),
                })
                for b in lk["books"] if isinstance(b, dict)
            ]
        if lk.get("bank"):
            row["bank"] = [
                _strip_empty({
                    "id": b.get("id"),
                    "dt": b.get("tx_date"),
                    "dr": b.get("direction"),
                    "amt": _money_num(b.get("amount")),
                    "cp": b.get("counterparty"),
                    "sm": b.get("summary") or b.get("purpose"),
                    "owner": b.get("owner_name"),
                })
                for b in lk["bank"] if isinstance(b, dict)
            ]
        if lk.get("vouchers"):
            row["vouchers"] = [
                _strip_empty({
                    "eid": v.get("entry_id"),
                    "book": _book_ref(v.get("book_id"), v.get("book_name")),
                    "vid": v.get("voucher_id"),
                    "vn": v.get("voucher_no"),
                    "dt": v.get("voucher_date"),
                    "pc": v.get("period"),
                    "sc": v.get("subject_code"),
                    "sm": v.get("summary"),
                    "dr": _short_dir(v.get("direction")),
                    "amt": _money_num(v.get("amount")),
                })
                for v in lk["vouchers"] if isinstance(v, dict)
            ]
        compact_rows.append(row)
    body["rows"] = compact_rows
    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    total = int(payload.get("total") if payload.get("total") is not None else len(compact_rows))
    returned = len(compact_rows)
    truncated = bool(
        payload.get("artifact")
        or paging.get("has_more")
        or paging.get("truncated")
        or (total > returned)
    )
    return body, total, returned, truncated, []


def _render_fund_sources_resource(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    fc = payload.get("fund_coverage")
    if isinstance(fc, dict) and fc:
        body["summary"] = _generic_clean(fc)
    raw = payload.get("fund_sources") or []
    rows = [
        _strip_empty({
            "id": f.get("id"),
            "kind": f.get("kind"),
            "name": f.get("name"),
            "bank": f.get("bank_name"),
            "acct": f.get("account_no"),
            "sc": f.get("subject_code"),
            "has_statement": f.get("has_statement"),
            "stmts": f.get("statement_count"),
            "members": f.get("member_book_count") if f.get("kind") == "SHARED_CARD" else None,
        })
        for f in raw if isinstance(f, dict)
    ]
    body["rows"] = rows
    total = len(rows)
    return body, total, total, bool(payload.get("artifact")), []


def _render_batch_query(payload: dict[str, Any]) -> str:
    results_out: list[dict[str, Any]] = []
    for item in payload.get("results") or []:
        if not isinstance(item, dict):
            continue
        entry: dict[str, Any] = {
            "id": item.get("id", ""),
            "tool": item.get("tool", ""),
            "ok": bool(item.get("ok")),
        }
        if item.get("ok"):
            raw_sum = item.get("summary")
            if isinstance(raw_sum, str) and raw_sum.lstrip().startswith("{"):
                try:
                    entry["data"] = json.loads(raw_sum)
                except ValueError:
                    entry["data"] = raw_sum
            else:
                entry["data"] = raw_sum
        else:
            sub_tool = str(item.get("tool") or "")
            sub_args = item.get("arguments") if isinstance(item.get("arguments"), dict) else None
            err_obj, err_next = _enrich_error(
                str(item.get("error_code") or "error"),
                str(item.get("error_message") or item.get("summary") or "").strip(),
                item.get("error_detail"),
                tool=sub_tool or "error",
                call_args=sub_args,
            )
            entry["error"] = _strip_empty(err_obj)
            if err_next:
                entry["next"] = [_normalize_next_item(n) for n in err_next[:3]]
        results_out.append(entry)

    total = int(payload.get("total") or len(results_out))
    returned = len(results_out)
    artifact = _compact_artifact(payload.get("artifact"))
    out: dict[str, Any] = {
        "tool": "batch_query",
        "caliber": "批量查询",
        "summary": {
            "total": total,
            "succeeded": int(payload.get("succeeded") or 0),
            "failed": int(payload.get("failed") or 0),
        },
        "results": results_out,
        "total": total,
        "returned": returned,
        "truncated": bool(artifact or total > returned),
    }
    if artifact:
        out["artifact"] = artifact
        out["next"] = [{
            "tool": "read_artifact",
            "arguments": {"artifact_id": artifact["id"], "offset": 0, "limit": 50},
            "why": "读取完整批量查询落盘结果",
        }]
    notes = _clean_notes(payload.get("notes"), tool="batch_query")
    if notes:
        out["notes"] = notes
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)


def _render_proposal_result(
    payload: dict[str, Any],
    *,
    tool: str,
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    body: dict[str, Any] = {}
    next_calls: list[dict[str, Any]] = []
    prop = payload.get("proposal")
    if isinstance(prop, dict):
        cleaned = _generic_clean(prop)
        if cleaned.get("book_id"):
            cleaned.pop("book_id", None)
            cleaned.pop("book_name", None)
        body["proposal"] = cleaned
        pid = cleaned.get("id")
        if pid and cleaned.get("status") == "PENDING":
            next_calls.append({
                "tool": "get_change_proposal",
                "arguments": {"proposal_id": pid},
                "why": "查询用户复核状态与最终落库回执",
            })
        ops = cleaned.get("operations") or []
        trunc_ops = int(cleaned.get("operations_truncated") or 0)
        total = len(ops) + trunc_ops
        return body, total, len(ops), bool(trunc_ops > 0 or payload.get("artifact")), next_calls

    items = payload.get("items") or []
    rows_out: list[dict[str, Any]] = []
    for x in items:
        if not isinstance(x, dict):
            continue
        cleaned_x = _generic_clean(x)
        bid = cleaned_x.pop("book_id", None)
        bname = cleaned_x.pop("book_name", None)
        bref = _book_ref(bid, bname)
        if bref is not None:
            cleaned_x = {"book": bref, **cleaned_x}
        rows_out.append(cleaned_x)
    body["rows"] = rows_out
    total = len(rows_out)
    return body, total, total, bool(payload.get("artifact")), next_calls


# --------------------------------------------------------------------- 可行动错误渲染

def _enrich_error(
    code: str,
    message: str,
    detail: Any,
    *,
    tool: str,
    call_args: Optional[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    err_obj: dict[str, Any] = {"code": code, "message": message}
    next_calls: list[dict[str, Any]] = []

    # 剥离内部 Python 栈帧，保留业务结构化线索
    if isinstance(detail, dict):
        clean_detail: dict[str, Any] = {}
        for k, v in detail.items():
            if k == "exception":
                continue
            clean_detail[k] = _generic_clean(v, key=k)
        if clean_detail:
            for k in ("allowed", "valid", "valid_values", "example", "candidates", "available_books",
                      "templates", "quality", "checks"):
                if k in clean_detail:
                    err_obj[k] = clean_detail.pop(k)
            if clean_detail:
                err_obj["detail"] = clean_detail

    # 根据常见错误类型自动补充合法值域与直接可用的示例/下一步
    if "YYYY-MM" in message and "valid" not in err_obj:
        err_obj["valid"] = "YYYY-MM（如 '2026-11'），from_period 还支持 'earliest'"
        if call_args:
            ex = dict(call_args)
            for pk in ("period", "from_period"):
                if pk in ex and not re.match(r"^(\d{4}-\d{2}|earliest)$", str(ex[pk])):
                    ex[pk] = "2026-11"
            err_obj["example"] = ex
    elif "YYYY-MM-DD" in message and "valid" not in err_obj:
        err_obj["valid"] = "YYYY-MM-DD（如 '2026-11-01'）"
        if call_args:
            ex = dict(call_args)
            for dk in ("from_date", "to_date"):
                if dk in ex and not _ISO_DATE_RE.match(str(ex[dk])):
                    ex[dk] = "2026-11-01"
            err_obj["example"] = ex
    elif ("granularity" in message or "粒度" in message) and "valid" not in err_obj:
        err_obj["valid"] = ["month", "quarter", "year"]
        if call_args:
            err_obj["example"] = {**call_args, "granularity": "month"}
    elif ("account:" in message and "shared_card:" in message) and "valid" not in err_obj:
        err_obj["valid"] = "account:<book_id>:<subject_id> 或 shared_card:<card_id>"
    elif ("side" in message and "bank" in message and "both" in message) and "valid" not in err_obj:
        err_obj["valid"] = ["bank", "book", "both"]
        if call_args:
            err_obj["example"] = {**call_args, "side": "both"}
    elif "valid" not in err_obj:
        m_opts = re.search(r"(?:可用取值|只支持)[：:]\s*([^\n。；]+)", message)
        if m_opts:
            opts = [s.strip() for s in re.split(r"[、,/，]", m_opts.group(1)) if s.strip()]
            if opts:
                err_obj["valid"] = opts

    # 区间超 60 个月上限（如「请分两段查询：先查 2021-09 ~ 2021-12，再查 2022-01 ~ 2026-12」）→ 自动生成可直接调用的分段 next
    if tool and tool != "error" and "分两段查询" in message:
        seg_pairs = re.findall(r"(\d{4}-\d{2})\s*~\s*(\d{4}-\d{2})", message)
        # 首对通常是全区间（覆盖 X ~ Y），后续为各分段
        segs = seg_pairs[1:] if len(seg_pairs) >= 3 else seg_pairs
        for idx_s, (p_from, p_to) in enumerate(segs[:3], 1):
            s_args = dict(call_args or {})
            s_args["from_period"] = p_from
            s_args["period"] = p_to
            next_calls.append({
                "tool": tool,
                "arguments": s_args,
                "why": f"分段 {idx_s}：查询 {p_from} ~ {p_to}",
            })

    # 候选账套（book 名称多命中或未命中）→ 自动生成可直接调用的 next
    cands = err_obj.get("candidates") or err_obj.get("available_books")
    if isinstance(cands, list) and cands and tool and tool != "error":
        for c in cands[:3]:
            if isinstance(c, dict) and c.get("id") is not None:
                c_args = dict(call_args or {})
                c_args["book"] = c["id"]
                next_calls.append({
                    "tool": tool,
                    "arguments": c_args,
                    "why": f"改用明确账套「{c.get('name', c['id'])}」(id={c['id']})",
                })

    # 工具自己给出的「改这几个参数就能跑通」→ 合并进原入参，生成可直接调用的 next
    retry_with = detail.get("retry_with") if isinstance(detail, dict) else None
    # 工具自己给出的「先调别的工具查一下」→ 原样作为 next
    tool_next = detail.get("next") if isinstance(detail, dict) else None
    shown_detail = err_obj.get("detail")
    if isinstance(shown_detail, dict):
        shown_detail.pop("retry_with", None)  # 已经转成 next，不再原样重复
        shown_detail.pop("next", None)
        if not shown_detail:
            err_obj.pop("detail")
    if isinstance(tool_next, list):
        for call in tool_next[:3]:
            if (isinstance(call, dict) and isinstance(call.get("tool"), str)
                    and isinstance(call.get("arguments"), dict)):
                next_calls.append({"tool": call["tool"], "arguments": dict(call["arguments"]),
                                   "why": str(call.get("why") or "先查清再重试")})

    # 凭证提案挂到了非末级科目 → 直接给出查它下面末级科目的调用
    if tool == "propose_voucher_changes" and "不是末级科目" in message:
        book_arg = (call_args or {}).get("book", (call_args or {}).get("book_id"))
        tail = message.split("请改到末级科目：", 1)[-1]
        for label in tail.split("、")[:3]:
            code = label.strip().split(" ", 1)[0]
            if code and book_arg is not None:
                next_calls.append({
                    "tool": "find_subjects",
                    "arguments": {"book": book_arg, "code_prefix": code, "only_leaf": True},
                    "why": f"列出 {label.strip()} 下的末级科目，改挂到其中一个",
                })
    if isinstance(retry_with, list) and tool and tool != "error":
        for patch in retry_with[:3]:
            if not isinstance(patch, dict) or not isinstance(patch.get("arguments"), dict):
                continue
            next_calls.append({
                "tool": tool,
                "arguments": {**(call_args or {}), **patch["arguments"]},
                "why": str(patch.get("why") or "按建议改参数重试"),
            })

    # 报表模板没给或给错 → 列出可用模板（自定义优先），并给出改用 template_id 的 next
    tpls = err_obj.get("templates")
    if isinstance(tpls, list) and tpls:
        err_obj["templates"] = [
            _strip_empty({"id": t.get("id"), "code": t.get("code"), "name": t.get("name"),
                          "type": t.get("type"), "builtin": bool(t.get("builtin"))})
            for t in tpls if isinstance(t, dict)
        ]
        if tool and tool != "error" and not next_calls:
            for t in err_obj["templates"][:3]:
                if t.get("id") is None:
                    continue
                t_args = {k: v for k, v in (call_args or {}).items() if k != "template_code"}
                t_args["template_id"] = t["id"]
                next_calls.append({
                    "tool": tool,
                    "arguments": t_args,
                    "why": f"改用模板「{t.get('name') or t.get('code')}」",
                })

    return err_obj, next_calls


def _render_error(
    payload: dict[str, Any],
    *,
    tool_name: Optional[str] = None,
    call_args: Optional[dict[str, Any]] = None,
) -> str:
    tool = tool_name or "error"
    err = payload.get("error") if isinstance(payload.get("error"), dict) else {}
    code = str(err.get("code") or "error")
    message = str(err.get("message") or "").strip()
    detail = err.get("detail")
    err_obj, next_calls = _enrich_error(code, message, detail, tool=tool, call_args=call_args)

    out: dict[str, Any] = {
        "tool": tool,
        "caliber": "错误",
        "error": err_obj,
        "total": 0,
        "returned": 0,
        "truncated": False,
    }
    # 保留 render_report 质量闸等挂在顶层的诊断对象
    for diag_key in ("quality", "checks", "coverage"):
        val = payload.get(diag_key)
        if val and diag_key not in err_obj:
            out[diag_key] = _generic_clean(val)
    extra_notes = [
        str(n).strip() for n in (payload.get("notes") or [])
        if str(n).strip() and str(n).strip() != message
    ]
    if extra_notes:
        out["notes"] = _join_notes(extra_notes)
    if next_calls:
        out["next"] = next_calls[:3]
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)


# --------------------------------------------------------------------- 主入口

def _normalize_next_item(
    item: dict[str, Any],
    *,
    current_period_code: Optional[str] = None,
) -> dict[str, Any]:
    """清理 ``next[]`` 中的冗余/冲突参数：``from_period='earliest'`` 默认查至当前期，不与 ``period`` 无意义并列。"""
    args = dict(item.get("arguments") or {})
    why = str(item.get("why") or "")
    if (
        item.get("tool") == "query_ledger_detail"
        and str(args.get("from_period") or "").strip().lower() == "earliest"
        and "period" in args
    ):
        explicit_cutoff = any(tok in why for tok in ("截至", "分段", "~"))
        if not explicit_cutoff or (current_period_code and args.get("period") == current_period_code):
            args.pop("period", None)
    return {**item, "arguments": args}


def _append_paging_and_artifact_next(
    next_calls: list[dict[str, Any]],
    *,
    tool: str,
    call_args: Optional[dict[str, Any]],
    paging: dict[str, Any],
    artifact: Optional[dict[str, Any]],
    total: int,
    current_period_code: Optional[str] = None,
) -> list[dict[str, Any]]:
    ordered: list[dict[str, Any]] = []
    if artifact and artifact.get("id"):
        ordered.append({
            "tool": "read_artifact",
            "arguments": {"artifact_id": artifact["id"], "offset": 0, "limit": 50},
            "why": "结果已落盘，分页读取完整数据",
        })
    if paging.get("has_more") and tool and call_args is not None:
        next_page = int(paging.get("page") or 1) + 1
        ordered.append({
            "tool": tool,
            "arguments": {**call_args, "page": next_page},
            "why": f"查看第 {next_page} 页（共 {total} 条）",
        })
    for raw_item in next_calls:
        item = _normalize_next_item(raw_item, current_period_code=current_period_code)
        if item not in ordered:
            ordered.append(item)
    return ordered[:3]


#: 工具名 → 主体渲染器。**按工具名分派**，不再从 ``caliber`` 反推是哪个工具：
#: 协议入口、``batch_query``、大结果溢出与资源读取都知道自己在渲染哪个工具，
#: 反推只会在改 caliber 或加工具时悄悄走错分支。表外的工具走通用渲染。
#: ``fund_sources`` 不是工具，是资源 ``cwq://books/{id}/fund-sources`` 的渲染名。
_BODY_RENDERERS: dict[str, Any] = {
    "query_ledger_detail": lambda p, *, tool, book, period, call_args:
        _render_query_ledger_detail(p, book=book, period=period, call_args=call_args),
    "ledger_balance": lambda p, *, tool, book, period, call_args:
        _render_ledger_balance(p, book=book, call_args=call_args),
    "search_vouchers": lambda p, *, tool, book, period, call_args:
        _render_search_vouchers(p, book=book, call_args=call_args),
    "find_subjects": lambda p, *, tool, book, period, call_args:
        _render_find_subjects(p, book=book, call_args=call_args),
    "list_books": lambda p, *, tool, book, period, call_args: _render_list_books(p),
    "get_book_overview": lambda p, *, tool, book, period, call_args:
        _render_book_overview(p, book=book),
    "global_search": lambda p, *, tool, book, period, call_args: _render_global_search(p),
    "get_fund_line": lambda p, *, tool, book, period, call_args:
        _render_fund_line(p, call_args=call_args),
    "get_shared_card_links": lambda p, *, tool, book, period, call_args:
        _render_shared_card_links(p),
    "fund_sources": lambda p, *, tool, book, period, call_args:
        _render_fund_sources_resource(p),
    "income_expense_trend": lambda p, *, tool, book, period, call_args:
        _render_income_expense_trend(p),
    "render_report": lambda p, *, tool, book, period, call_args: _render_report_result(p),
    "propose_voucher_changes": lambda p, *, tool, book, period, call_args:
        _render_proposal_result(p, tool=tool),
    "propose_accounting_changes": lambda p, *, tool, book, period, call_args:
        _render_proposal_result(p, tool=tool),
    "get_change_proposal": lambda p, *, tool, book, period, call_args:
        _render_proposal_result(p, tool=tool),
}


def render_compact(
    payload: dict[str, Any],
    *,
    tool_name: Optional[str] = None,
    call_args: Optional[dict[str, Any]] = None,
    check_notes: bool = True,
) -> str:
    """将任意 MCP 工具出参 dict 无损渲染为面向 LLM 消费的紧凑结构化 JSON。

    ``check_notes=False``：只用来量字节的中间渲染（大结果溢出收敛时），不发给
    agent，严格模式下不检查 notes 字段名。
    """
    if not isinstance(payload, dict):
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)

    slot_tool, slot_args, book_names = _slot_context()
    eff_tool_hint = tool_name or slot_tool
    eff_args = call_args if call_args is not None else slot_args

    if payload.get("caliber") == "error" or payload.get("error"):
        return _render_error(payload, tool_name=eff_tool_hint, call_args=eff_args)

    if payload.get("caliber") == "batch_query" and isinstance(payload.get("results"), list):
        return _render_batch_query(payload)

    tool = eff_tool_hint or "unknown"
    caliber = _human_caliber(payload, tool)
    book = _extract_book(payload, book_names)
    period = _extract_period(payload, tool)

    next_calls: list[dict[str, Any]] = []
    renderer = _BODY_RENDERERS.get(tool)
    if renderer is not None:
        body, total, returned, truncated, next_calls = renderer(
            payload, tool=tool, book=book, period=period, call_args=eff_args)
    else:
        # 通用工具（manage_shared_card_links / get_report_design /
        # modify_report / update_book_notes / read_artifact 等）
        skip = {
            "caliber", "notes", "currency", "error", "artifact", "coverage",
            "paging", "book_id", "book_name", "book", "page", "page_size",
        }
        body = {}
        for k, v in payload.items():
            if k in skip or v is None:
                continue
            if k in ("accounting_notes", "previous_notes", "table", "period_table"):
                body[k] = v
                continue
            if v == "":
                continue
            body[k] = _generic_clean(v, key=k)
        # get_report_design 去掉列上的默认 hidden=false、行上的空 style={}/indent=0 与冗余 template.book_id/remark
        if tool == "get_report_design":
            if isinstance(body.get("template"), dict):
                body["template"].pop("book_id", None)
                if body["template"].get("remark") == "":
                    body["template"].pop("remark", None)
            if isinstance(body.get("cols"), list):
                for c in body["cols"]:
                    if isinstance(c, dict) and c.get("hidden") is False:
                        c.pop("hidden", None)
            if isinstance(body.get("rows"), list):
                for r in body["rows"]:
                    if isinstance(r, dict):
                        if r.get("style") == {}:
                            r.pop("style", None)
                        if r.get("indent") == 0:
                            r.pop("indent", None)
        # 推断 total / returned / truncated
        main_list = None
        for lk in ("rows", "items", "links", "applied", "sources", "fund_sources"):
            if isinstance(body.get(lk), list):
                main_list = body[lk]
                break
        returned = len(main_list) if main_list is not None else 1
        if tool == "read_artifact" and payload.get("matched_total") is not None:
            total = int(payload["matched_total"])
        elif payload.get("total") is not None:
            total = int(payload["total"])
        else:
            total = returned
        paging_raw = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
        truncated = bool(
            payload.get("artifact")
            or payload.get("has_more")
            or paging_raw.get("has_more")
            or paging_raw.get("truncated")
            or (total > returned)
        )
        if tool == "read_artifact" and payload.get("has_more") and eff_args:
            next_off = int(payload.get("offset") or 0) + int(payload.get("returned") or 0)
            next_calls.append({
                "tool": "read_artifact",
                "arguments": {**eff_args, "offset": next_off},
                "why": f"继续读取产物下一批（已读 {next_off}/{total}）",
            })

    # 组装统一顶层信封（固定字段顺序，模型扫一眼即得答案）
    envelope_out: dict[str, Any] = {
        "tool": tool,
        "caliber": caliber,
    }
    if book is not None:
        envelope_out["book"] = book
    if period is not None:
        envelope_out["period"] = period
    envelope_out["unit"] = "元"
    envelope_out["sign"] = "借正贷负"

    # 业务主体（summary 在前，明细数组在后；可选空字段一律省略，绝不输出 null）
    for k, v in body.items():
        if k not in ("total", "returned", "truncated") and v is not None:
            envelope_out[k] = v

    cov = _compact_coverage(payload.get("coverage"))
    if cov is not None and (cov.get("completeness") == "NONE" or tool in ("ledger_balance", "query_ledger_detail", "search_vouchers", "income_expense_trend", "render_report")):
        envelope_out["coverage"] = cov

    envelope_out["total"] = total
    envelope_out["returned"] = returned
    envelope_out["truncated"] = bool(truncated)

    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    if truncated or int(paging.get("page") or 1) > 1:
        if paging:
            envelope_out["paging"] = _strip_empty({
                "page": paging.get("page", 1),
                "page_size": paging.get("page_size_effective") or paging.get("page_size_requested"),
                "has_more": bool(paging.get("has_more")),
            })

    artifact = _compact_artifact(payload.get("artifact"))
    if artifact is not None:
        envelope_out["artifact"] = artifact

    raw_notes = payload.get("notes")
    book_memo = book.get("accounting_notes") if isinstance(book, dict) else None
    if book_memo and isinstance(raw_notes, list):
        # 备忘原文已在 book.accounting_notes 里，notes 再念一遍只是重复。
        memo_note = f"账套口径备忘：{book_memo}"
        raw_notes = [n for n in raw_notes if str(n or "").strip() != memo_note]
    notes = _clean_notes(raw_notes, tool=tool)
    if notes:
        envelope_out["notes"] = notes

    cur_p_code = period.get("current") if isinstance(period, dict) else None
    final_next = _append_paging_and_artifact_next(
        next_calls,
        tool=tool,
        call_args=eff_args,
        paging=paging,
        artifact=artifact,
        total=total,
        current_period_code=cur_p_code,
    )
    if final_next:
        envelope_out["next"] = final_next

    if STRICT_NOTE_FIELDS and check_notes:
        for ident in orphan_note_fields(envelope_out, payload, _known_identifiers()):
            NOTE_FIELD_ORPHANS.append((tool, ident, str(envelope_out.get("notes"))))

    return json.dumps(envelope_out, ensure_ascii=False, separators=(",", ":"), default=str)


def _extract_dict_from_result(
    content: Any,
    structured: Any,
) -> dict[str, Any] | None:
    if isinstance(structured, dict):
        return structured
    if isinstance(content, (list, tuple)) and content:
        first = content[0]
        raw_text = getattr(first, "text", None)
        if isinstance(raw_text, str) and raw_text.lstrip().startswith("{"):
            try:
                parsed = json.loads(raw_text)
                if isinstance(parsed, dict):
                    return parsed
            except (ValueError, TypeError):
                return None
    return None


def apply_compact_response(
    result: Any,
    *,
    omit_structured: bool = False,
    pre_rendered: Optional[str] = None,
    tool_name: Optional[str] = None,
    call_args: Optional[dict[str, Any]] = None,
) -> Any:
    """在 ``AcctMCPServer.call_tool`` 出口把工具返回值替换为 LLM 原生紧凑 JSON。"""
    try:
        if isinstance(result, CallToolResult):
            if pre_rendered is not None and not result.is_error:
                compact_text = pre_rendered
            else:
                payload = _extract_dict_from_result(result.content, result.structured_content)
                if payload is None:
                    return result
                compact_text = render_compact(payload, tool_name=tool_name, call_args=call_args)
            return CallToolResult(
                content=[TextContent(type="text", text=compact_text)],
                structured_content=(
                    None if omit_structured else result.structured_content
                ),
                is_error=result.is_error,
            )

        if isinstance(result, tuple) and len(result) == 2:
            content, structured = result
            if pre_rendered is not None:
                compact_text = pre_rendered
            else:
                payload = _extract_dict_from_result(content, structured)
                if payload is None:
                    return result
                compact_text = render_compact(payload, tool_name=tool_name, call_args=call_args)
            new_content = [TextContent(type="text", text=compact_text)]
            if omit_structured:
                return CallToolResult(content=new_content, structured_content=None)
            return (new_content, structured)
    except Exception:  # pragma: no cover - 防御：压缩失败绝不拖垮工具调用
        log.warning("MCP 响应紧凑化失败，回退原始输出", exc_info=True)
    return result


__all__ = [
    "apply_compact_response",
    "bind_compact_slot",
    "render_compact",
    "reset_compact_slot",
    "store_compact_book",
    "store_prerendered_compact",
]
