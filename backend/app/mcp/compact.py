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
* **符号与数字统一**：金额统一为裸 JSON 数字（由两位小数字符串精确转换，不经浮点运算），
  方向统一单字母 ``D`` / ``C``（银行侧 ``IN`` / ``OUT``），全站余额统一 ``借正贷负``；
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

log = logging.getLogger("cwq")

_ZERO = Decimal("0")

#: 两位小数金额字符串匹配（正负整数 + 恰好两位小数）。
_MONEY_RE = re.compile(r"^(-?\d+)\.(\d{2})$")

#: 不做数字转换的字段名（编码、编号、文本、公式、核对差额、时间戳等保持原样字符串）。
_NON_MONEY_KEYS = frozenset({
    "code", "sc", "subject_code", "parent_code", "parent", "account_code",
    "template_code", "period_code", "period", "pc", "month", "from", "to",
    "voucher_no", "vn", "invoice_no", "account_no", "bank_account_no", "acct",
    "id", "sid", "vid", "source_id", "artifact_id", "name", "sn", "path", "sp",
    "summary", "sm", "remark", "rmk", "note", "notes", "reason", "formula",
    "accounting_notes", "previous_notes", "aliases", "table", "period_table",
    "version", "ver", "query", "title", "label", "left_label", "right_label",
    "caliber", "company_name", "company", "book_name", "bank_name", "bank",
    "counterparty", "counterparty_name", "cp", "owner_name", "item_preview",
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
    re.compile(r"^未指定期间，取账套当前在记的那一期 \d{4}-\d{2}。?$"),
    re.compile(r"^过滤后共 \d+ 行余额，本次返回第 \d+ 页的 \d+ 行"),
    re.compile(r"^本次返回第 \d+ 页的 \d+ 张，\*\*后面还有未返回凭证\*\*"),
    re.compile(r"^matched_entries（\d+）是\*\*命中过滤条件的分录条数\*\*"),
    re.compile(r"^本次跨全账套扫描了 \d+ 本有权限的活跃账套。?$"),
)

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


def _dec_to_json_num(dec: Decimal) -> int | float | str:
    """将 ``Decimal`` 精确转为 JSON 裸数字（整数输出 int，小数经往返校验输出 float，绝不走浮点运算）。"""
    if dec == _ZERO:
        return 0
    norm = dec.normalize()
    sign, digits, exp = norm.as_tuple()
    if isinstance(exp, int) and exp >= 0:
        return int(norm)
    text = format(norm, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if not text or text == "-0":
        return 0
    if "." not in text:
        return int(text)
    fval = float(text)
    if str(fval) == text:
        return fval
    return text


def _money_num(val: Any, *, key: Optional[str] = None) -> Any:
    """将两位小数金额字符串安全转为 JSON 裸数字；非金额字段保持原值。"""
    if val is None or isinstance(val, bool):
        return val
    if key in _NON_MONEY_KEYS:
        return val
    if isinstance(val, (int, float)):
        if isinstance(val, float) and val.is_integer():
            return int(val)
        return val
    if isinstance(val, Decimal):
        return _dec_to_json_num(val)
    if isinstance(val, str):
        m = _MONEY_RE.match(val)
        if m:
            whole, frac = m.group(1), m.group(2)
            if frac == "00":
                return int(whole)
            trimmed = frac.rstrip("0")
            text = f"{whole}.{trimmed}"
            fval = float(text)
            return fval if str(fval) == text else text
    return val


def _signed_balance_num(amount: Any, side: Optional[str]) -> Any:
    """按「借正贷负」把非负余额 + 方向（借/贷/平）转为带符号裸数字。"""
    dec = _to_decimal(amount)
    if dec is None:
        return _money_num(amount)
    if side == "贷":
        return _dec_to_json_num(-abs(dec))
    if side == "借":
        return _dec_to_json_num(abs(dec))
    if side == "平":
        return 0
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

def _infer_tool_name(payload: dict[str, Any], explicit: Optional[str] = None) -> str:
    if explicit:
        return explicit
    cal = str(payload.get("caliber") or "")
    mapping = {
        "navigation": "list_books",
        "books": "list_books",
        "book_overview": "get_book_overview",
        "accounting_context": "get_book_overview",
        "subject": "find_subjects",
        "ledger": "ledger_balance",
        "ledger_balance": "ledger_balance",
        "ledger_detail": "query_ledger_detail",
        "account_ledger_line": "query_ledger_detail",
        "monthly_detail": "query_ledger_detail",
        "voucher": "search_vouchers",
        "global_search": "global_search",
        "fund_line": "get_fund_line",
        "shared_card_links": "get_shared_card_links",
        "report_design": "get_report_design",
        "report_modify": "modify_report",
        "book_notes": "update_book_notes",
        "batch_query": "batch_query",
        "artifact_slice": "read_artifact",
        "proposal": "get_change_proposal",
    }
    if cal in mapping:
        return mapping[cal]
    if cal == "report":
        if "series" in payload or "totals" in payload:
            return "income_expense_trend"
        return "render_report"
    if cal == "error" or payload.get("error"):
        return "error"
    return cal or "finance_mcp"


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
        if raw_book.get("archived"):
            out["archived"] = True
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
            return {"id": int(bid), "name": bname}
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


def _extract_period(payload: dict[str, Any], tool: str) -> Optional[dict[str, Any]]:
    p: dict[str, Any] = {}
    if payload.get("from_period"):
        p["from"] = payload["from_period"]
    elif payload.get("from_date"):
        p["from"] = payload["from_date"]
    if payload.get("to_period"):
        p["to"] = payload["to_period"]
    elif payload.get("to_date"):
        p["to"] = payload["to_date"]
    if payload.get("period"):
        cur = payload["period"]
        if "to" not in p and "from" in p:
            p["to"] = cur
        p["current"] = cur
    elif isinstance(payload.get("current_period"), dict) and payload["current_period"].get("code"):
        p["current"] = payload["current_period"]["code"]
    if payload.get("actual_range") and "from" not in p:
        parts = [s.strip() for s in str(payload["actual_range"]).split("~")]
        if len(parts) == 2:
            p["from"], p["to"] = parts[0], parts[1]
    if payload.get("year") is not None and (not p or tool in ("search_vouchers", "income_expense_trend", "find_subjects")):
        p["year"] = payload["year"]
    if payload.get("years_searched"):
        p["years"] = payload["years_searched"]
    return p or None


def _clean_notes(notes: Any, *, drop_zero_list: bool = True) -> Optional[str]:
    if not isinstance(notes, list):
        return str(notes).strip() or None if notes else None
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
        if text not in seen:
            seen.add(text)
            out.append(text)
    return "；".join(out) if out else None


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


def _compact_cp(cp: Any) -> Any:
    if not cp:
        return None
    if isinstance(cp, list):
        if len(cp) == 1:
            return cp[0]
        return cp
    return cp


def _strip_empty(d: dict[str, Any], *, keep_null: frozenset[str] = frozenset()) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if v is None:
            if k in keep_null:
                out[k] = None
            continue
        if v == "" and k not in ("accounting_notes", "previous_notes"):
            continue
        out[k] = v
    return out


def _generic_clean(obj: Any, *, key: Optional[str] = None) -> Any:
    """通用递归清理：金额转裸数字、方向转 D/C、去纯噪音字段。"""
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
        return [_generic_clean(x, key=key) for x in obj]
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if v is None and k not in ("before", "has_statement", "voucher_id", "matched_voucher_id", "has_vouchers"):
                continue
            if k in ("currency",) and v == "CNY":
                continue
            if k == "is_cash" and v is False:
                continue
            if k == "bank_available" and v is False:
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
        if isinstance(subj, dict):
            s_out = _strip_empty({
                "sid": subj.get("id") or subj.get("subject_id"),
                "code": subj.get("code"),
                "name": subj.get("name"),
                "path": subj.get("path"),
                "cat": subj.get("category_name") or subj.get("category"),
                "dr": _short_dir(subj.get("direction")),
                "leaf": subj.get("is_leaf"),
            })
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
                "cp": _compact_cp(r.get("counterparty_subjects")),
            })
            if r.get("counterparty_cash") is True:
                row_out["cash"] = True
            elif r.get("counterparty_cash") is False:
                row_out["cash"] = False
            if r.get("counterparty_cash_ambiguous"):
                row_out["ambig"] = True
            if r.get("reconciled"):
                row_out["rec"] = True
            compact_rows.append(row_out)
        body["rows"] = compact_rows

        # 智能下一步建议
        subj_code = (subj or {}).get("code") if isinstance(subj, dict) else None
        if bid is not None and subj_code:
            from_p = (call_args or {}).get("from_period")
            if not from_p and payload.get("from_period") == payload.get("to_period"):
                next_calls.append({
                    "tool": "query_ledger_detail",
                    "args": {"book": bid, "subject_code": subj_code, "from_period": "earliest"},
                    "why": "查看该科目自首期以来的完整滚动明细与历史往来",
                })
            if compact_rows and not (call_args or {}).get("include_counterparty") and not any("cp" in r for r in compact_rows):
                nc_args = {"book": bid, "subject_code": subj_code, "include_counterparty": True}
                if from_p:
                    nc_args["from_period"] = from_p
                if (call_args or {}).get("keyword"):
                    nc_args["keyword"] = call_args["keyword"]
                next_calls.append({
                    "tool": "query_ledger_detail",
                    "args": nc_args,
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
                "cnt": st.get("entries", 0),
            }
            if d_val != _ZERO:
                t_row["debit"] = _dec_to_json_num(d_val)
            if c_val != _ZERO:
                t_row["credit"] = _dec_to_json_num(c_val)
            if d_val != _ZERO and c_val != _ZERO:
                t_row["net"] = _dec_to_json_num(d_val - c_val)
            if st.get("subject_id"):
                t_row["sid"] = st["subject_id"]
            if is_sub:
                t_row["sub"] = True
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
                    "args": {"book": bid, "subject_code": first_leaf["sc"], "from_period": "earliest"},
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
            # 本期无变动且期初==期末时省略 open，零发生额列省略（按 0 理解）
            "open": open_num if (open_num != bal_num or p_dr or p_cr) else None,
            "p_dr": p_dr if p_dr else None,
            "p_cr": p_cr if p_cr else None,
            "ytd_dr": ytd_dr if ytd_dr else None,
            "ytd_cr": ytd_cr if ytd_cr else None,
            "bal": bal_num,
            "side": side,
        })
        if r.get("included_in_totals") is False:
            row["leaf"] = False
        if r.get("contains_carry_forward") is True:
            row["cf"] = True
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
        pr_seen: set[str] = set()
        body["period_rows"] = [
            _strip_empty({
                "pc": pr.get("period_code"),
                "sid": pr.get("subject_id"),
                "sc": pr.get("code"),
                "sn": pr.get("name"),
                "sp": _emit_sp(pr.get("path"), pr.get("name"), pr.get("code"), pr_seen),
                "open": _money_num(pr.get("opening")),
                "debit": _money_num(pr.get("debit")),
                "credit": _money_num(pr.get("credit")),
                "bal": _money_num(pr.get("closing")),
                "side": pr.get("side"),
                "cnt": pr.get("entries"),
                "cf": True if pr.get("contains_carry_forward") else None,
            })
            for pr in raw_pr if isinstance(pr, dict)
        ]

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
            b_item = _strip_empty({
                "book": {"id": b.get("book_id"), "name": b.get("book_name") or ""},
                "status": b.get("status"),
                "period": b.get("period"),
                "summary": _balance_summary_from_filtered(b.get("filtered")),
                "rows": _compact_balance_rows(b.get("rows") or [], seen_codes=b_seen),
                "total": b.get("total", 0),
                "notes": _clean_notes(b.get("notes")),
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
                "args": next_args,
                "why": "当前含损益结转分录，剔除结转后查看真实收入/费用发生额",
            })
        leaf_row = next((r for r in compact_rows if r.get("leaf", True) and r.get("sc")), None)
        if leaf_row:
            next_calls.append({
                "tool": "query_ledger_detail",
                "args": {"book": bid, "subject_code": leaf_row["sc"], "from_period": "earliest"},
                "why": f"查看「{leaf_row['sc']} {leaf_row.get('sn', '')}」逐笔滚动明细（共户可加 keyword 拆户）",
            })

    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    total = int(payload.get("total") if payload.get("total") is not None else len(compact_rows))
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
    seen_codes: set[str] = set()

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
        })
        if v.get("is_carry_forward"):
            v_row["cf"] = True
        if v.get("attachments"):
            v_row["att"] = v["attachments"]
        if has_entries:
            e_list = []
            for e in raw_entries:
                if not isinstance(e, dict):
                    continue
                sc = e.get("subject_code")
                sn = e.get("subject_name")
                e_out = _strip_empty({
                    "sid": e.get("subject_id"),
                    "sc": sc,
                    "sn": sn,
                    "sp": _emit_sp(e.get("subject_path"), sn, sc, seen_codes),
                    "dr": _short_dir(e.get("direction")),
                    "amt": _money_num(e.get("amount")),
                    "sm": e.get("summary"),
                })
                if e.get("matched_tokens"):
                    e_out["hit"] = e["matched_tokens"]
                if e.get("counterparty_cash") is True:
                    e_out["cash"] = True
                if e.get("counterparty_cash_ambiguous"):
                    e_out["ambig"] = True
                if e.get("aux_ref"):
                    e_out["aux"] = e["aux_ref"]
                e_list.append(e_out)
            v_row["entries"] = e_list
            if not v.get("entries_complete", True):
                v_row["entries_complete"] = False
                v_row["entries_returned"] = len(e_list)
                has_truncated_entries = True
        if v.get("counterparty_totals"):
            v_row["cp_totals"] = [
                _strip_empty({
                    "sid": c.get("subject_id"),
                    "sc": c.get("subject_code"),
                    "sp": c.get("subject_path"),
                    "dr": _short_dir(c.get("direction")),
                    "amt": _money_num(c.get("amount")),
                    "cnt": c.get("entries"),
                    "cash": True if c.get("is_cash") else None,
                })
                for c in v["counterparty_totals"] if isinstance(c, dict)
            ]
        compact_rows.append(v_row)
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
                "args": e_args,
                "why": "展开命中凭证的分录明细",
            })
        elif has_truncated_entries and base_args.get("entries_filter") != "match_only":
            next_calls.append({
                "tool": "search_vouchers",
                "args": {**base_args, "include_entries": True, "entries_filter": "match_only"},
                "why": "仅返回命中条件的分录，跳过复合凭证中的无关分录",
            })
        elif total == 0 and not base_args.get("all_years"):
            wider = {k: v for k, v in base_args.items() if k not in ("year", "years", "period")}
            wider["all_years"] = True
            next_calls.append({
                "tool": "search_vouchers",
                "args": wider,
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
            "book_id": r.get("book_id") if is_cross else None,
            "book_name": r.get("book_name") if is_cross else None,
            "sid": r.get("id") or r.get("subject_id"),
            "sc": code,
            "sn": name,
            "sp": _emit_sp(r.get("path"), name, f"{r.get('book_id', '')}:{code}", seen_codes),
            "lv": r.get("level"),
            "parent": r.get("parent_code") if r.get("parent_code") is not None else None,
            "cat": r.get("category_name") or r.get("category"),
            "dr": _short_dir(r.get("direction")),
            "leaf": r.get("is_leaf"),
            "cash": True if r.get("is_cash") else None,
            "active": False if r.get("active") is False else None,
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
            {"book_id": b.get("book_id"), "book_name": b.get("book_name"), "count": b.get("count")}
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
                "args": {**call_args, "include_balance": True},
                "why": "附带查询这些科目的最新期末余额",
            })
        leaf_hit = next((r for r in compact_rows if r.get("leaf") and r.get("sc")), None)
        if leaf_hit:
            target_book = leaf_hit.get("book_id") or (book["id"] if book else payload.get("book_id"))
            if target_book is not None:
                next_calls.append({
                    "tool": "query_ledger_detail",
                    "args": {"book": target_book, "subject_code": leaf_hit["sc"], "from_period": "earliest"},
                    "why": f"查看末级科目「{leaf_hit['sc']} {leaf_hit.get('sn', '')}」滚动明细与余额",
                })

    paging = payload.get("paging") if isinstance(payload.get("paging"), dict) else {}
    returned = len(compact_rows)
    truncated = bool(
        payload.get("artifact")
        or paging.get("has_more")
        or paging.get("truncated")
        or (total > returned)
    )
    return body, total, returned, truncated, next_calls


def _render_list_books(
    payload: dict[str, Any],
) -> tuple[dict[str, Any], int, int, bool, list[dict[str, Any]]]:
    raw_items = payload.get("items") or []
    compact_rows: list[dict[str, Any]] = []
    active_cnt = 0
    archived_cnt = 0
    for b in raw_items:
        if not isinstance(b, dict):
            continue
        if b.get("archived"):
            archived_cnt += 1
        else:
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
            row["accounting_notes"] = b["accounting_notes"]
        if b.get("archived"):
            row["archived"] = True
        sy = b.get("start_year")
        ly = b.get("latest_year")
        if sy is not None and ly is not None:
            row["years_span"] = f"{sy}~{ly}" if sy != ly else str(sy)
        if b.get("current_year") is not None:
            row["cur_year"] = b["current_year"]
        if cur_p:
            row["closed"] = f"{cur_p.get('closed', 0)}/{cur_p.get('total', 12)}"
            row["vouchers"] = cur_p.get("vouchers", 0)
            if cur_p.get("year_fully_closed"):
                row["year_closed"] = True
        if b.get("years"):
            row["years"] = [
                {
                    "year": y.get("year"),
                    "closed": f"{y.get('closed', 0)}/{y.get('total', 12)}",
                    "vouchers": y.get("vouchers", 0),
                    **({"fully_closed": True} if y.get("year_fully_closed") else {}),
                }
                for y in b["years"] if isinstance(y, dict)
            ]
        compact_rows.append(row)

    total = int(payload.get("total") if payload.get("total") is not None else len(compact_rows))
    returned = len(compact_rows)
    body: dict[str, Any] = {
        "summary": {"total": total, "active": active_cnt, "archived": archived_cnt},
        "rows": compact_rows,
    }
    next_calls: list[dict[str, Any]] = []
    if len(compact_rows) == 1 and compact_rows[0].get("id") is not None:
        next_calls.append({
            "tool": "get_book_overview",
            "args": {"book": compact_rows[0]["id"]},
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
                "fully_closed": True if y.get("year_fully_closed") else None,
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
                "builtin": True if t.get("builtin") else None,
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
                "vouchers": p.get("vouchers", 0),
                "cf": p.get("carry_forward_vouchers") if p.get("carry_forward_vouchers") else None,
                "pending_inv": p.get("pending_invoices") if p.get("pending_invoices") else None,
                "unmatched_tx": p.get("unmatched_transactions") if p.get("unmatched_transactions") else None,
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
                    "args": {"book": bid, "year": older_years[-1], "include": ["periods"]},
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
            }, keep_null=frozenset({"has_statement"}))
            for f in payload["fund_sources"] if isinstance(f, dict)
        ]

    total = periods_total or len(body.get("years") or [])
    returned = len(body.get("periods") or body.get("years") or [])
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
                "book_id": h.get("book_id"),
                "book_name": h.get("book_name"),
                "year": h.get("year"),
                "vouchers": h.get("vouchers"),
                "from": h.get("earliest_date"),
                "to": h.get("latest_date"),
            })
            for h in payload["book_hits"] if isinstance(h, dict)
        ]

    seen_codes: set[str] = set()
    if payload.get("touched_subjects"):
        body["touched_subjects"] = [
            _strip_empty({
                "book_id": t.get("book_id"),
                "book_name": t.get("book_name"),
                "year": t.get("year"),
                "sid": t.get("subject_id"),
                "sc": t.get("code"),
                "sn": t.get("name"),
                "sp": _emit_sp(t.get("path"), t.get("name"), f"{t.get('book_id')}:{t.get('code')}", seen_codes),
                "cat": t.get("category_name") or t.get("category"),
                "entries": t.get("hit_entries"),
                "vouchers": t.get("hit_vouchers"),
                "sampled": True if t.get("sampled") else None,
            })
            for t in payload["touched_subjects"] if isinstance(t, dict)
        ]

    if books_list:
        body["books"] = [
            _strip_empty({
                "book_id": b.get("book_id"),
                "book_name": b.get("book_name"),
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
                "book_id": s.get("book_id"),
                "book_name": s.get("book_name"),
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
        body["vouchers"] = [
            _strip_empty({
                "book_id": v.get("book_id"),
                "book_name": v.get("book_name"),
                "vid": v.get("voucher_id"),
                "vn": v.get("voucher_no"),
                "dt": v.get("voucher_date"),
                "pc": v.get("period_code"),
                "sm": v.get("summary_preview"),
                "hit_dr": _money_num(v.get("matched_debit")),
                "hit_cr": _money_num(v.get("matched_credit")),
                "total_dr": _money_num(v.get("total_debit")),
                "cnt": v.get("entry_count"),
                "subjects": v.get("matched_subjects") or None,
            })
            for v in voucher_list if isinstance(v, dict)
        ]

    if fs_list:
        body["fund_sources"] = [
            _strip_empty({
                "id": f.get("source_id"),
                "kind": f.get("kind"),
                "name": f.get("name"),
                "bank": f.get("bank_name"),
                "acct": f.get("account_no"),
                "book_id": f.get("book_id"),
                "book_name": f.get("book_name"),
                "sc": f.get("subject_code"),
            })
            for f in fs_list if isinstance(f, dict)
        ]

    if bank_list:
        body["bank_hits"] = [
            _strip_empty({
                "source": b.get("source_id"),
                "book_id": b.get("book_id"),
                "book_name": b.get("book_name"),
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
        body["invoices"] = [
            _strip_empty({
                "id": i.get("invoice_id"),
                "book_id": i.get("book_id"),
                "book_name": i.get("book_name"),
                "no": i.get("invoice_no"),
                "dt": i.get("issue_date"),
                "type": i.get("invoice_type"),
                "st": i.get("status"),
                "cp": i.get("counterparty"),
                "amt": _money_num(i.get("total_incl_tax")),
                "vid": i.get("voucher_id"),
                "vn": i.get("voucher_no"),
                "item": i.get("item_preview"),
            }, keep_null=frozenset({"vid"}))
            for i in inv_list if isinstance(i, dict)
        ]

    raw_actions = [
        {
            "tool": act["tool"],
            "args": dict(act.get("arguments") or {}),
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

    if isinstance(payload.get("summary"), dict) and payload["summary"]:
        s = payload["summary"]
        body["summary"] = _strip_empty({
            "tx_count": s.get("transaction_count"),
            "income": _money_num(s.get("income_total")),
            "expense": _money_num(s.get("expense_total")),
            "net": _money_num(s.get("net_change")),
            "opening": _money_num(s.get("opening_balance")),
            "closing": _money_num(s.get("closing_balance")),
            "chain": s.get("chain_status"),
            "issues": s.get("issue_count") if s.get("issue_count") else None,
            "statements": _generic_clean(s.get("statements")) if s.get("statements") else None,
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
        body["members"] = _generic_clean(payload["members"])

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
            "rec": r.get("reconciled"),
        }, keep_null=frozenset({"vid"}))
        for r in raw_rows if isinstance(r, dict)
    ]
    if compact_rows or payload.get("side") in ("bank", "both"):
        body["rows"] = compact_rows

    raw_book_rows = payload.get("book_rows") or []
    if raw_book_rows or payload.get("side") in ("book", "both"):
        body["book_rows"] = [
            _strip_empty({
                "vid": r.get("voucher_id"),
                "vn": r.get("voucher_no"),
                "dt": r.get("voucher_date"),
                "pc": r.get("period"),
                "book_id": r.get("book_id") if payload.get("kind") == "SHARED_CARD" else None,
                "book_name": r.get("book_name") if payload.get("kind") == "SHARED_CARD" else None,
                "sc": r.get("subject_code"),
                "sn": r.get("subject_name"),
                "sm": r.get("summary"),
                "dr": _short_dir(r.get("direction")),
                "amt": _money_num(r.get("amount")),
                "bal": _money_num(r.get("book_balance")),
                "rec": r.get("reconciled") if r.get("reconciled") else None,
            })
            for r in raw_book_rows if isinstance(r, dict)
        ]

    if payload.get("issues"):
        body["issues"] = _generic_clean(payload["issues"])

    if call_args and payload.get("side") == "bank":
        next_calls.append({
            "tool": "get_fund_line",
            "args": {**call_args, "side": "both"},
            "why": "同步拉取账面侧分录与余额，进行银企双侧对照",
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
        body["subjects_included"] = [
            _strip_empty({
                "sc": s.get("code"),
                "sn": s.get("name"),
                "income": _money_num(s.get("income")) or None,
                "expense": _money_num(s.get("expense")) or None,
                "cnt": s.get("subject_count"),
            })
            for s in totals["subjects_included"] if isinstance(s, dict)
        ]

    raw_series = payload.get("series") or []
    body["rows"] = [
        _strip_empty({
            "pc": pt.get("period"),
            "income": _money_num(pt.get("income")),
            "expense": _money_num(pt.get("expense")),
            "net": _money_num(pt.get("net")),
            # 仅无凭证月份显式标 false，区分真零发生与尚未录账期
            "has_vouchers": False if pt.get("has_vouchers") is False else None,
        })
        for pt in raw_series if isinstance(pt, dict)
    ]

    if "incomplete_periods" in payload and payload["incomplete_periods"] is not None:
        body["incomplete_periods"] = payload["incomplete_periods"]
    if payload.get("books"):
        body["books"] = _generic_clean(payload["books"])

    total = len(body["rows"])
    return body, total, total, bool(payload.get("artifact")), []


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
    if isinstance(payload.get("quality"), dict):
        body["summary"] = _generic_clean(payload["quality"])
    if payload.get("columns"):
        body["columns"] = _generic_clean(payload["columns"])
    raw_rows = payload.get("rows") or []
    body["rows"] = _generic_clean(raw_rows)
    if "checks" in payload and payload["checks"] is not None:
        body["checks"] = _generic_clean(payload["checks"])
    if payload.get("books"):
        body["books"] = _generic_clean(payload["books"])
    total = len(body["rows"])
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
            entry["error"] = _strip_empty({
                "code": item.get("error_code") or "error",
                "message": str(item.get("error_message") or item.get("summary") or "").strip(),
            })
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
            "args": {"artifact_id": artifact["id"], "offset": 0, "limit": 50},
            "why": "读取完整批量查询落盘结果",
        }]
    notes = _clean_notes(payload.get("notes"))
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
        body["proposal"] = cleaned
        pid = cleaned.get("id")
        if pid and cleaned.get("status") == "PENDING":
            next_calls.append({
                "tool": "get_change_proposal",
                "args": {"proposal_id": pid},
                "why": "查询用户复核状态与最终落库回执",
            })
        ops = cleaned.get("operations") or []
        trunc_ops = int(cleaned.get("operations_truncated") or 0)
        total = len(ops) + trunc_ops
        return body, total, len(ops), bool(trunc_ops > 0 or payload.get("artifact")), next_calls

    items = payload.get("items") or []
    body["rows"] = [_generic_clean(x) for x in items]
    total = len(items)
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
            for k in ("allowed", "valid", "valid_values", "example", "candidates", "available_books", "quality", "checks"):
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
    elif ("granularity" in message or "粒度" in message) and "valid" not in err_obj:
        err_obj["valid"] = ["month", "quarter", "year"]
        if call_args:
            err_obj["example"] = {**call_args, "granularity": "month"}
    elif "valid" not in err_obj:
        m_opts = re.search(r"(?:可用取值|只支持)[：:]\s*([^\n。；]+)", message)
        if m_opts:
            opts = [s.strip() for s in re.split(r"[、,/，]", m_opts.group(1)) if s.strip()]
            if opts:
                err_obj["valid"] = opts

    # 候选账套（book 名称多命中或未命中）→ 自动生成可直接调用的 next
    cands = err_obj.get("candidates") or err_obj.get("available_books")
    if isinstance(cands, list) and cands and tool and tool != "error":
        for c in cands[:3]:
            if isinstance(c, dict) and c.get("id") is not None:
                c_args = dict(call_args or {})
                c_args["book"] = c["id"]
                next_calls.append({
                    "tool": tool,
                    "args": c_args,
                    "why": f"改用明确账套「{c.get('name', c['id'])}」(id={c['id']})",
                })

    return err_obj, next_calls


def _render_error(
    payload: dict[str, Any],
    *,
    tool_name: Optional[str] = None,
    call_args: Optional[dict[str, Any]] = None,
) -> str:
    tool = _infer_tool_name(payload, tool_name)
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
        out["notes"] = "；".join(extra_notes)
    if next_calls:
        out["next"] = next_calls[:3]
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)


# --------------------------------------------------------------------- 主入口

def _append_paging_and_artifact_next(
    next_calls: list[dict[str, Any]],
    *,
    tool: str,
    call_args: Optional[dict[str, Any]],
    paging: dict[str, Any],
    artifact: Optional[dict[str, Any]],
    total: int,
) -> list[dict[str, Any]]:
    ordered: list[dict[str, Any]] = []
    if artifact and artifact.get("id"):
        ordered.append({
            "tool": "read_artifact",
            "args": {"artifact_id": artifact["id"], "offset": 0, "limit": 50},
            "why": "结果已落盘，分页读取完整数据",
        })
    if paging.get("has_more") and tool and call_args is not None:
        next_page = int(paging.get("page") or 1) + 1
        ordered.append({
            "tool": tool,
            "args": {**call_args, "page": next_page},
            "why": f"查看第 {next_page} 页（共 {total} 条）",
        })
    for item in next_calls:
        if item not in ordered:
            ordered.append(item)
    return ordered[:3]


def render_compact(
    payload: dict[str, Any],
    *,
    tool_name: Optional[str] = None,
    call_args: Optional[dict[str, Any]] = None,
) -> str:
    """将任意 MCP 工具出参 dict 无损渲染为面向 LLM 消费的紧凑结构化 JSON。"""
    if not isinstance(payload, dict):
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str)

    slot_tool, slot_args, book_names = _slot_context()
    eff_tool_hint = tool_name or slot_tool
    eff_args = call_args if call_args is not None else slot_args

    if payload.get("caliber") == "error" or payload.get("error"):
        return _render_error(payload, tool_name=eff_tool_hint, call_args=eff_args)

    if payload.get("caliber") == "batch_query" and isinstance(payload.get("results"), list):
        return _render_batch_query(payload)

    tool = _infer_tool_name(payload, eff_tool_hint)
    caliber = _human_caliber(payload, tool)
    book = _extract_book(payload, book_names)
    period = _extract_period(payload, tool)

    next_calls: list[dict[str, Any]] = []
    if tool == "query_ledger_detail":
        body, total, returned, truncated, next_calls = _render_query_ledger_detail(
            payload, book=book, period=period, call_args=eff_args
        )
    elif tool == "ledger_balance":
        body, total, returned, truncated, next_calls = _render_ledger_balance(
            payload, book=book, call_args=eff_args
        )
    elif tool == "search_vouchers":
        body, total, returned, truncated, next_calls = _render_search_vouchers(
            payload, book=book, call_args=eff_args
        )
    elif tool == "find_subjects":
        body, total, returned, truncated, next_calls = _render_find_subjects(
            payload, book=book, call_args=eff_args
        )
    elif tool == "list_books":
        body, total, returned, truncated, next_calls = _render_list_books(payload)
    elif tool == "get_book_overview":
        body, total, returned, truncated, next_calls = _render_book_overview(payload, book=book)
    elif tool == "global_search":
        body, total, returned, truncated, next_calls = _render_global_search(payload)
    elif tool == "get_fund_line":
        body, total, returned, truncated, next_calls = _render_fund_line(payload, call_args=eff_args)
    elif tool == "income_expense_trend":
        body, total, returned, truncated, next_calls = _render_income_expense_trend(payload)
    elif tool == "render_report":
        body, total, returned, truncated, next_calls = _render_report_result(payload)
    elif tool in ("propose_voucher_changes", "propose_accounting_changes", "get_change_proposal"):
        body, total, returned, truncated, next_calls = _render_proposal_result(payload, tool=tool)
    else:
        # 通用工具（get_shared_card_links / manage_shared_card_links / get_report_design /
        # modify_report / update_book_notes / read_artifact 等）
        skip = {
            "caliber", "notes", "currency", "error", "artifact", "coverage",
            "paging", "book_id", "book_name", "book", "page", "page_size",
        }
        body = {}
        for k, v in payload.items():
            if k in skip:
                continue
            if v is None and k not in ("before", "has_statement", "voucher_id", "matched_voucher_id"):
                continue
            if k in ("accounting_notes", "previous_notes", "table", "period_table"):
                body[k] = v
                continue
            body[k] = _generic_clean(v, key=k)
        # 推断 total / returned / truncated
        main_list = None
        for lk in ("rows", "items", "links", "applied", "sources"):
            if isinstance(body.get(lk), list):
                main_list = body[lk]
                break
        returned = len(main_list) if main_list is not None else 1
        total = int(payload.get("total")) if payload.get("total") is not None else returned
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
                "args": {**eff_args, "offset": next_off},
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

    # 业务主体（summary 在前，明细数组在后）
    for k, v in body.items():
        if k not in ("total", "returned", "truncated"):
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

    notes = _clean_notes(payload.get("notes"))
    if notes:
        envelope_out["notes"] = notes

    final_next = _append_paging_and_artifact_next(
        next_calls,
        tool=tool,
        call_args=eff_args,
        paging=paging,
        artifact=artifact,
        total=total,
    )
    if final_next:
        envelope_out["next"] = final_next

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
