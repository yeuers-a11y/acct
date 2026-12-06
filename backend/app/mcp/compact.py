"""MCP 响应通用压缩中间件（方案 B：KV 元数据头 + 稳定列 Markdown 管道表）。

**定位与边界。**
本模块挂载在 ``AcctMCPServer.call_tool`` 协议出口层，把任意工具返回的结构化
载荷无损渲染为高可读性、低冗余的紧凑文本，替换 ``CallToolResult.content[0].text``：

* **零侵入工具本体**：23 个工具继续返回强类型 Pydantic ``BaseModel``，
  ``envelope()`` 校验与直接调用工具函数的单元测试零改动；
* **高可读且无损**：
  - 表格单元格一律直接输出可读原文，不再使用跨表 ``[dict]`` / ``@0`` 别名替换业务文本；
  - 自由多行文本（``accounting_notes`` / ``previous_notes``）与 TSV 原始表（``table`` / ``period_table``）
    原样输出在 ``[字段 raw] ... [/字段]`` / ``[字段 tsv] ... [/字段]`` 块内，逐字无损；
  - 列表单元格统一用 ``[a,b]``，嵌套对象/对象数组统一用紧凑 JSON ``{...}`` / ``[...]``，
    绝不退化为 Python ``repr``；
  - 语义空值（``before=null`` / ``has_statement=null`` / ``voucher_id=null`` 等）与语义空列表
    完整保留，不与「字段缺失」或 ``false`` 混淆；
* **列集合稳定 + 结构清晰**：
  - 核心标识、结构与业务数据列（如 ``id`` / ``code`` / ``name`` / ``path`` / ``level`` /
    ``parent_code`` / ``closing`` / ``side`` / ``summary`` / ``amount`` 等）永久钉在表格列中，
    绝不因分页或筛选条件巧合而被提升消失导致列位漂移；
  - 其余全表恒定的上下文元字段独立写在 ``const: ...`` 行，与 ``[表名 n=行数]`` 块头和
    Markdown 管道表头 ``| col1 | col2 |`` / ``| --- | --- |`` 彻底分离；
* **统一解包列式块**：自动识别 ``app/mcp/compress.py`` 的 ``full`` 与 ``columns`` 两档
  ``rows_compressed`` / ``periods_compressed`` / ``period_rows_compressed``，
  去除空占位同名块，并将行数守恒核对（``*_counts``）前置到返回体顶层；
* **显式截断尾注**：凡发生 artifact 落盘、预览条数截断（如 ``global_search`` 的 ``*_total`` > 返回条数）
  或分页 ``has_more=true``，均在返回体末尾显式输出 ``[truncated] ...`` 摘要。
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
from typing import Any, Optional

from mcp.types import CallToolResult, TextContent

log = logging.getLogger("cwq")

#: 金额字符串（两位小数）：去 ``.00`` 尾零，保留精确字符表示避免浮点误差。
_MONEY_RE = re.compile(r"^(-?\d+)\.(\d{2})$")

#: 不做金额尾零裁剪的字段名（编码、编号、文本、公式、核对差额等保持原样）。
_NON_MONEY_KEYS = frozenset({
    "code", "subject_code", "parent_code", "account_code", "template_code",
    "period_code", "voucher_no", "invoice_no", "account_no", "bank_account_no",
    "id", "source_id", "name", "path", "summary", "remark", "note", "reason",
    "formula", "accounting_notes", "previous_notes", "aliases", "table",
    "period_table", "version", "query", "title", "label", "left_label",
    "right_label", "caliber", "company_name", "book_name",
    "bank_name", "counterparty", "counterparty_name", "owner_name",
    "item_preview", "summary_preview", "description", "url", "expires_at",
    "created_at", "closed_at", "closed_by", "structure_digest",
    "profit_difference",
})

#: 全局约定默认省略字段（仅当值严格等于默认值时省略；偏离默认值必输出）。
#: 注意：与 ``server.py::INSTRUCTIONS`` 的「紧凑响应格式说明」严格一一对应。
_DEFAULT_OMIT: dict[str, Any] = {
    "currency": "CNY",
    "completeness": "FULL",
    "is_cash": False,
    "bank_available": False,
}

#: 仅当这些纯噪音字段为空列表时才省略；其余空列表一律显式保留，
#: 确保「查过且为空」与「没有这项」可明确区分。
_OMIT_EMPTY_LISTS = frozenset({
    "notes", "zero_period_runs", "ignored_params", "order_warnings",
})

#: 仅当这些内部包装字典为空时省略；其余显式空字典（如 ``arguments={}``）保留。
_OMIT_EMPTY_DICTS = frozenset({
    "subject_meta",
})

#: 具有独立业务语义的 null 字段，绝不裁剪（在输出中显式渲染为 ``null``）。
_KEEP_NULL_KEYS = frozenset({
    "before",
    "has_statement",
    "statement_coverage",
    "voucher_id",
    "matched_voucher_id",
    "has_vouchers",
})

#: 必须原样无损输出的自由多行文本字段（不替换换行与 ``|``）。
_VERBATIM_RAW_FIELDS = frozenset({
    "accounting_notes",
    "previous_notes",
})

#: TSV 原始表格字段（保留原始 ``\t`` 与 ``\n``）。
_TSV_RAW_FIELDS = frozenset({
    "table",
    "period_table",
})

_ALL_VERBATIM_FIELDS = _VERBATIM_RAW_FIELDS | _TSV_RAW_FIELDS

#: 列式压缩块字段名（与 ``app/mcp/artifacts.py::_COLUMNAR_FIELDS`` 对齐）。
_COLUMNAR_FIELD_NAMES = frozenset({
    "rows_compressed", "period_rows_compressed", "periods_compressed",
})

_COLUMNAR_ALLOWED_KEYS = frozenset({
    "rows", "counts", "subject_meta", "zero_period_runs",
})

#: 永久钉在表格列中的核心标识、结构与业务数据列（绝不因巧合全行相等而被提升到 ``const:``，
#: 彻底杜绝翻页或改过滤参数时列集合跳变、列位错位的问题）。
_PINNED_TABLE_COLS = frozenset({
    # 科目结构与余额核心列
    "id", "subject_id", "code", "subject_code", "name", "subject_name",
    "path", "subject_path", "level", "parent_code",
    "closing", "closing_abs", "side", "opening", "opening_side",
    "debit", "credit", "period_debit", "period_credit",
    "ytd_debit", "ytd_credit",
    # 凭证、明细账、资金流水核心数据列
    "voucher_id", "voucher_no", "voucher_date", "period", "period_code",
    "month", "tx_date", "summary", "summary_preview",
    "direction", "amount", "book_balance", "aggregate_balance",
    "filtered_balance", "total_debit", "total_credit",
    "entry_count", "entries", "count",
    # 检索、报表、提案核心数据列
    "row_no", "col_no", "label", "right_label", "value", "formula",
    "action", "before", "after", "impact", "status",
    "invoice_id", "invoice_no", "total_incl_tax",
    "matched_subjects", "matched_fields", "matched_amount",
    "matched_entry_count", "matched_tokens",
    "source_id", "kind", "has_statement",
})

#: ``find_subjects`` 表的固定核心列顺序（前部固定，可选余额列 ``closing`` / ``side`` 紧随其后，
#: 非常量元属性列若出现则追加在末尾，绝不挤动前部列位）。
_FIND_SUBJECTS_COL_ORDER: tuple[str, ...] = (
    "book_id", "book_name", "id", "code", "name", "path",
    "level", "parent_code", "closing", "side",
)

#: ``global_search`` 等接口的「总数键 ↔ 列表键」映射，用于在未触发 artifact 落盘时
#: 也能在末尾输出醒目的 ``[truncated]`` 尾注。
_COUNT_TRUNCATION_PAIRS: tuple[tuple[str, str], ...] = (
    ("voucher_total", "vouchers"),
    ("subject_total", "subjects"),
    ("bank_total", "bank_hits"),
    ("invoice_total", "invoices"),
)

#: 静态样板 notes 压缩规则：固定口径已在 INSTRUCTIONS 声明，返回体只留动态事实。
#: 替换值为 ``None`` 表示当对应结构字段已存在时可整条省略。
_STATIC_NOTE_RULES: tuple[tuple[re.Pattern[str], str | None], ...] = (
    (re.compile(r"^from_period(?:_code)?='earliest'：已自动定位到账套首期 (\d{4}-\d{2})。?$"),
     r"earliest→\1"),
)

#: 工具层写给 JSON 客户端的列式压缩说明，在紧凑模式自动解包后需改写避免自相矛盾。
_COLUMNAR_NOTE_RE = re.compile(
    r"^compress=(full|columns)：数据在 (?:rows_compressed|period_rows_compressed|periods_compressed)"
)


def _fmt_scalar_str(value: str, *, key: str | None = None) -> str:
    """对标量字符串执行无损枚举短码与安全的金额尾零精简（不做分隔符转义）。"""
    if key == "direction":
        if value == "DEBIT":
            return "D"
        if value == "CREDIT":
            return "C"

    if key not in _NON_MONEY_KEYS:
        m = _MONEY_RE.match(value)
        if m:
            whole, frac = m.group(1), m.group(2)
            if frac == "00":
                return whole
            if frac.endswith("0"):
                return f"{whole}.{frac[0]}"
    return value


def _escape_pipe_cell(text: str) -> str:
    """表格单元格无损转义：仅转义 ``\\`` / ``|`` / 换行，可 100% 逆还原。"""
    if "\\" in text:
        text = text.replace("\\", "\\\\")
    if "|" in text:
        text = text.replace("|", "\\|")
    if "\r" in text:
        text = text.replace("\r\n", "\\n").replace("\r", "\\r")
    if "\n" in text:
        text = text.replace("\n", "\\n")
    return text


def _needs_kv_quoting(text: str) -> bool:
    """判断 k=v 值是否需要 JSON 双引号以保证键值边界无歧义。"""
    if not text:
        return True
    for ch in text:
        if ch in (' ', '\t', '\n', '\r', '=', '|', '"', ']'):
            return True
    return False


def _needs_list_elem_quoting(text: str) -> bool:
    """判断 ``[a,b]`` 列表元素是否需要 JSON 双引号。"""
    if not text:
        return True
    for ch in text:
        if ch in (',', ']', '[', '|', '\\', '\n', '\r', '"'):
            return True
    return False


def _compact_json(value: Any, *, for_pipe_cell: bool = False) -> str:
    """将嵌套 dict / list[dict] 渲染为标准紧凑 JSON，绝不走 Python repr。"""
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    if for_pipe_cell and "|" in raw:
        # \u007c 是标准合法 JSON，同时保证管线表中未转义的 | 只作列分隔符。
        raw = raw.replace("|", "\\u007c")
    return raw


def _fmt_list_elem(
    elem: Any,
    *,
    key: str | None = None,
    for_pipe_cell: bool = False,
) -> str:
    if elem is None:
        return "null"
    if isinstance(elem, bool):
        return "true" if elem else "false"
    if isinstance(elem, (dict, list)):
        return _compact_json(elem, for_pipe_cell=for_pipe_cell)
    if isinstance(elem, str):
        s = _fmt_scalar_str(elem, key=key)
        if _needs_list_elem_quoting(s):
            return _compact_json(s, for_pipe_cell=for_pipe_cell)
        return s
    return str(elem)


def _fmt_kv_value(
    value: Any,
    *,
    key: str | None = None,
) -> str:
    """格式化 ``k=v``（顶层头、块级 k=v、``const:`` 行），保证边界无歧义。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, dict):
        return _compact_json(value)
    if isinstance(value, list):
        if not value:
            return "[]"
        if any(isinstance(x, (dict, list)) for x in value):
            return _compact_json(value)
        return "[" + ",".join(
            _fmt_list_elem(x, key=key) for x in value
        ) + "]"
    if isinstance(value, str):
        s = _fmt_scalar_str(value, key=key)
        if _needs_kv_quoting(s):
            return json.dumps(s, ensure_ascii=False)
        return s
    return str(value)


def _render_raw_block(tag: str, text: str, *, kind: str = "raw", attrs: str = "") -> str:
    """渲染未经任何转义的原始文本块（``accounting_notes`` / ``table`` 等）。"""
    close_tag = f"[/{tag}]"
    suffix = 0
    while close_tag in text:
        suffix += 1
        close_tag = f"[/{tag}#{suffix}]"
    header_parts = [tag]
    if attrs:
        header_parts.append(attrs)
    header_parts.append(kind)
    if suffix:
        header_parts.append(f"end={tag}#{suffix}")
    header = "[" + " ".join(header_parts) + "]"
    return f"{header}\n{text}\n{close_tag}"


def _is_columnar_block(value: Any) -> bool:
    """判断是否是 ``app/mcp/compress.py`` 产出的列式压缩块（兼容 ``full`` 与 ``columns``）。"""
    if not isinstance(value, dict):
        return False
    rows = value.get("rows")
    if not isinstance(rows, dict):
        return False
    return bool(value) and set(value.keys()) <= _COLUMNAR_ALLOWED_KEYS


def _unpack_columnar_rows(block: dict[str, Any]) -> list[dict[str, Any]]:
    """把列式压缩块里的 ``rows`` 解包回行列表，供统一 Markdown 管道表渲染。"""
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


def _prune_obj(obj: Any) -> Any:
    """递归裁剪无语义 None、全局默认值与纯噪音空容器。

    保留：
    * ``_KEEP_NULL_KEYS`` 中的显式 ``None``（如 ``before=null`` / ``has_statement=null``）；
    * 科目行中的 ``parent_code=None``（转为空串 ``""``，保证一级科目表也不丢失 ``parent_code`` 列）；
    * 非 ``_OMIT_EMPTY_LISTS`` 的空列表（区分「查过且为空」与「没有这项」）；
    * 原值即为空 dict 且不在 ``_OMIT_EMPTY_DICTS`` 中的字段（如 ``arguments={}``）；
    * ``category_name`` 与 ``name``（保留中文类别名与可读科目名）。
    """
    if isinstance(obj, dict):
        is_subject_row = ("code" in obj and "level" in obj)
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if v is None:
                if k in _KEEP_NULL_KEYS:
                    out[k] = None
                elif k == "parent_code" and is_subject_row:
                    out[k] = ""
                continue
            if k in _DEFAULT_OMIT and type(v) is type(_DEFAULT_OMIT[k]) and v == _DEFAULT_OMIT[k]:
                continue
            if isinstance(v, dict) and not v:
                if k not in _OMIT_EMPTY_DICTS:
                    out[k] = {}
                continue
            pv = _prune_obj(v)
            if pv == [] and k in _OMIT_EMPTY_LISTS:
                continue
            if isinstance(pv, dict) and not pv and k in _OMIT_EMPTY_DICTS:
                continue
            out[k] = pv

        # 同级主键别名消解（schemas.py 显式声明 subject_id 是 id 的别名）
        if "id" in out and out.get("subject_id") == out["id"]:
            out.pop("subject_id", None)
        return out
    if isinstance(obj, list):
        return [_prune_obj(x) for x in obj]
    return obj


def _compact_notes(
    notes: list[Any],
    *,
    unpacked_columnar_info: dict[str, bool],
) -> list[str]:
    """压缩静态样板提示，改写已解包的列式压缩说明，动态提示与告警原文保留。"""
    out: list[str] = []
    has_unpacked = bool(unpacked_columnar_info)
    for item in notes:
        if not isinstance(item, str):
            out.append(str(item))
            continue
        text = item.strip()
        if not text:
            continue
        # 列式块已由紧凑中间件解包为标准 Markdown 管道表，避免 note 仍教 agent 去读 rows_compressed
        if has_unpacked and _COLUMNAR_NOTE_RE.search(text):
            extras: list[str] = []
            if unpacked_columnar_info.get("has_counts"):
                extras.append("行数核对见顶层 *_counts")
            if unpacked_columnar_info.get("has_subjects"):
                extras.append("科目恒定属性在 *_subjects")
            if unpacked_columnar_info.get("has_zero_runs"):
                extras.append("连续零发生期在 *_zero_runs")
            if extras:
                out.append("当前紧凑文本传输层已展开为统一表格（" + "，".join(extras) + "）。")
            else:
                out.append("当前紧凑文本传输层已展开为统一表格。")
            continue

        drop = False
        for pattern, repl in _STATIC_NOTE_RULES:
            if pattern.search(text):
                if repl is None:
                    drop = True
                else:
                    text = pattern.sub(repl, text)
                break
        if not drop and text:
            out.append(text)
    return out


def _row_identifier_attr(row: dict[str, Any], index: int) -> str:
    """为表格中抽出的逐行原始块生成稳定行标识（如 ``id=2`` 或 ``book_id=2``）。"""
    for id_key in ("id", "book_id", "voucher_id", "subject_id", "source_id"):
        if id_key in row and row[id_key] is not None:
            return f"{id_key}={_fmt_kv_value(row[id_key], key=id_key)}"
    return f"row={index}"


def _is_pinned_col(col: str, *, caliber: str, table_name: str) -> bool:
    """判断一列是否应永久钉在表格列中（不被提升到 ``const:``）。"""
    # find_subjects 中的 direction 是科目类别自然方向，属于可提升的元属性；
    # 其余表格（分录/明细账/核对组）中的 direction 是业务借贷/收支方向，必须钉在列中。
    if caliber == "subject" and table_name == "items":
        if col == "direction":
            return False
        if col in ("book_id", "book_name"):
            return True
    return col in _PINNED_TABLE_COLS


def _order_active_cols(
    cols: list[str],
    *,
    caliber: str,
    table_name: str,
) -> list[str]:
    """按工具稳定列序重排活动列，防止不同页/参数下核心列位漂移。"""
    if caliber == "subject" and table_name == "items":
        col_set = set(cols)
        ordered = [c for c in _FIND_SUBJECTS_COL_ORDER if c in col_set]
        seen = set(ordered)
        ordered.extend(c for c in cols if c not in seen)
        return ordered
    return cols


def _prepare_table_plan(
    name: str,
    rows: list[dict[str, Any]],
    *,
    caliber: str = "",
    drop_opening_if_chained: Any = None,
) -> dict[str, Any]:
    """预先分析表结构（列集、主从嵌套、非核心常量提升、原始文本抽出、可推导 opening 省略）。"""
    plan: dict[str, Any] = {
        "name": name,
        "rows": rows,
        "kind": "empty",
        "extracted_raw": [],
    }
    if not rows:
        return plan

    cols: list[str] = []
    seen: set[str] = set()
    for r in rows:
        for k in r.keys():
            if k not in seen:
                seen.add(k)
                cols.append(k)

    # 表格中的自由多行文本字段（如 list_books.items[].accounting_notes）
    # 若任一行非空，则抽成表下逐行 raw 块，避免破坏管线表或丢失换行/竖线。
    extracted_raw: list[tuple[str, str, str, str]] = []
    remaining_cols: list[str] = []
    for c in cols:
        if c in _ALL_VERBATIM_FIELDS:
            non_empty = [
                (idx, r, r.get(c))
                for idx, r in enumerate(rows)
                if isinstance(r.get(c), str) and r.get(c)
            ]
            if non_empty:
                raw_kind = "tsv" if c in _TSV_RAW_FIELDS else "raw"
                for idx, r, text in non_empty:
                    extracted_raw.append((f"{name}.{c}", text, raw_kind, _row_identifier_attr(r, idx)))
                continue
        remaining_cols.append(c)
    cols = remaining_cols
    plan["extracted_raw"] = extracted_raw

    # 检测行内是否含嵌套对象数组（如 search_vouchers.items[].entries[]）
    nested_cols = [
        c for c in cols
        if any(isinstance(r.get(c), list) and r[c] and isinstance(r[c][0], dict) for r in rows)
    ]
    if nested_cols:
        parent_cols = [c for c in cols if c not in nested_cols]
        # 为每个同名子表计算全表统一列集与非核心恒定列，防止不同父行子表列漂移。
        sub_specs: dict[str, dict[str, Any]] = {}
        for nc in nested_cols:
            all_sub_rows: list[dict[str, Any]] = []
            u_cols: list[str] = []
            u_seen: set[str] = set()
            for r in rows:
                sub = r.get(nc)
                if isinstance(sub, list) and sub and isinstance(sub[0], dict):
                    for sr in sub:
                        if isinstance(sr, dict):
                            all_sub_rows.append(sr)
                            for sk in sr.keys():
                                if sk not in u_seen:
                                    u_seen.add(sk)
                                    u_cols.append(sk)
            sub_hoisted: list[tuple[str, Any]] = []
            sub_active_cols: list[str] = []
            for sc in u_cols:
                if (
                    len(all_sub_rows) >= 2
                    and sc not in _ALL_VERBATIM_FIELDS
                    and not _is_pinned_col(sc, caliber=caliber, table_name=nc)
                    and all(sc in sr for sr in all_sub_rows)
                ):
                    first = all_sub_rows[0][sc]
                    if (
                        (not isinstance(first, (list, dict)) or first == [])
                        and all(type(sr[sc]) is type(first) and sr[sc] == first for sr in all_sub_rows)
                    ):
                        sub_hoisted.append((sc, first))
                        continue
                sub_active_cols.append(sc)
            sub_specs[nc] = {
                "hoisted": sub_hoisted,
                "active_cols": sub_active_cols,
            }

        plan["kind"] = "master_detail"
        plan["parent_cols"] = parent_cols
        plan["nested_cols"] = nested_cols
        plan["sub_specs"] = sub_specs
        return plan

    # 平表：仅提升非核心常量元列（标量或统一空列表，且至少 2 行才有提升收益）
    hoisted: list[tuple[str, Any]] = []
    active_cols: list[str] = []
    for c in cols:
        if (
            len(rows) >= 2
            and not _is_pinned_col(c, caliber=caliber, table_name=name)
            and all(c in r for r in rows)
        ):
            first = rows[0][c]
            if (
                (not isinstance(first, (list, dict)) or first == [])
                and all(type(r[c]) is type(first) and r[c] == first for r in rows)
            ):
                hoisted.append((c, first))
                continue
        active_cols.append(c)

    # 逐期表可推导 opening 列省略（保留 closing 作为防 LLM 算错的余额锚点）
    if (
        drop_opening_if_chained is not None
        and "opening" in active_cols
        and "closing" in active_cols
        and _fmt_kv_value(rows[0].get("opening"), key="opening")
        == _fmt_kv_value(drop_opening_if_chained, key="opening")
        and all(
            _fmt_kv_value(rows[i].get("opening"), key="opening")
            == _fmt_kv_value(rows[i - 1].get("closing"), key="closing")
            for i in range(1, len(rows))
        )
    ):
        active_cols.remove("opening")

    active_cols = _order_active_cols(active_cols, caliber=caliber, table_name=name)

    plan["kind"] = "flat"
    plan["hoisted"] = hoisted
    plan["active_cols"] = active_cols
    return plan


def _format_cell(
    value: Any,
    *,
    key: str | None,
    key_present: bool = True,
) -> str:
    """把单元格值编码为无损紧凑原文（不做 ``@n`` 别名替换）。"""
    if not key_present:
        return ""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        s = _fmt_scalar_str(value, key=key)
        return _escape_pipe_cell(s)
    if isinstance(value, dict):
        return _compact_json(value, for_pipe_cell=True)
    if isinstance(value, list):
        if not value:
            return "[]"
        if any(isinstance(x, (dict, list)) for x in value):
            return _compact_json(value, for_pipe_cell=True)
        return "[" + ",".join(
            _fmt_list_elem(x, key=key, for_pipe_cell=True)
            for x in value
        ) + "]"
    return str(value)


def _md_row(cells: list[str], *, prefix: str = "") -> str:
    """渲染单行 Markdown 管道表行：``| c1 | c2 |``。"""
    return f"{prefix}| " + " | ".join(cells) + " |"


def _md_sep(col_count: int, *, prefix: str = "") -> str:
    """渲染 Markdown 管道表分隔行：``| --- | --- |``。"""
    return f"{prefix}| " + " | ".join("---" for _ in range(col_count)) + " |"


def _render_planned_table(plan: dict[str, Any]) -> list[str]:
    """将预规划好的表格渲染为结构分离的 Markdown 管道表（含表下抽出的原始文本块）。"""
    name = plan["name"]
    rows = plan["rows"]
    kind = plan["kind"]
    lines: list[str] = []

    if kind == "empty":
        lines.append(f"[{name} n=0]")
    elif kind == "flat":
        lines.append(f"[{name} n={len(rows)}]")
        if plan["hoisted"]:
            hoisted_strs = [
                f"{c}={_fmt_kv_value(val, key=c)}"
                for c, val in plan["hoisted"]
            ]
            lines.append("const: " + " ".join(hoisted_strs))
        active_cols = plan["active_cols"]
        if active_cols:
            lines.append(_md_row(active_cols))
            lines.append(_md_sep(len(active_cols)))
            for r in rows:
                lines.append(_md_row([
                    _format_cell(r.get(c), key=c, key_present=(c in r))
                    for c in active_cols
                ]))
    elif kind == "master_detail":
        parent_cols = plan["parent_cols"]
        nested_cols = plan["nested_cols"]
        sub_specs = plan["sub_specs"]
        lines.append(f"[{name} n={len(rows)}]")
        if parent_cols:
            lines.append(_md_row(parent_cols))
            lines.append(_md_sep(len(parent_cols)))
        for r in rows:
            p_vals = [
                _format_cell(r.get(c), key=c, key_present=(c in r))
                for c in parent_cols
            ]
            lines.append(_md_row(p_vals, prefix="> "))
            for nc in nested_cols:
                sub = r.get(nc)
                if isinstance(sub, list):
                    if not sub:
                        lines.append(f"  [{nc} n=0]")
                    elif isinstance(sub[0], dict):
                        spec = sub_specs[nc]
                        lines.append(f"  [{nc} n={len(sub)}]")
                        if spec["hoisted"]:
                            s_hoisted = [
                                f"{sc}={_fmt_kv_value(sv, key=sc)}"
                                for sc, sv in spec["hoisted"]
                            ]
                            lines.append("  const: " + " ".join(s_hoisted))
                        s_active = spec["active_cols"]
                        if s_active:
                            lines.append(_md_row(s_active, prefix="  "))
                            lines.append(_md_sep(len(s_active), prefix="  "))
                            for sr in sub:
                                lines.append(_md_row([
                                    _format_cell(
                                        sr.get(sc), key=sc, key_present=(sc in sr),
                                    )
                                    for sc in s_active
                                ], prefix="  "))
                    else:
                        lines.append(
                            f"  {nc}: " + _fmt_kv_value(sub, key=nc)
                        )

    if plan["extracted_raw"]:
        if lines:
            lines.append("")
        for idx, (rtag, rtext, rkind, rattrs) in enumerate(plan["extracted_raw"]):
            if idx > 0:
                lines.append("")
            lines.append(_render_raw_block(rtag, rtext, kind=rkind, attrs=rattrs))
    return lines


def _columnar_count_meta(counts: Any) -> list[str]:
    """提取列式块 ``counts`` 核对字段（保留 total_rows / zero_months / subjects / check）。"""
    if not isinstance(counts, dict):
        return []
    meta: list[str] = []
    for key in ("total_rows", "zero_months", "subjects", "check"):
        if key in counts and counts[key] is not None:
            meta.append(f"{key}={_fmt_kv_value(counts[key], key=key)}")
    return meta


def _build_truncated_footer(
    payload: dict[str, Any],
    plans: list[dict[str, Any]],
) -> Optional[str]:
    """在返回体末尾生成醒目的 ``[truncated]`` 标记（覆盖 artifact 落盘、预览条数截断与分页）。"""
    artifact = payload.get("artifact")
    paging = payload.get("paging")
    if isinstance(artifact, dict) and artifact.get("url"):
        cuts = artifact.get("truncated") or []
        cut_parts = [
            f"showing {c.get('returned', 0)} of {c.get('total', 0)} {c.get('field', 'items')}"
            for c in cuts
            if isinstance(c, dict)
        ]
        summary = ", ".join(cut_parts) if cut_parts else "response spilled to artifact"
        meta_bits: list[str] = []
        aid = artifact.get("artifact_id") or str(artifact["url"]).rstrip("/").rsplit("/", 1)[-1]
        if aid:
            meta_bits.append(f"artifact_id={aid}")
        if artifact.get("expires_at"):
            meta_bits.append(f"expires_at={artifact['expires_at']}")
        if artifact.get("bytes") is not None:
            meta_bits.append(f"bytes={artifact['bytes']}")
        meta_suffix = f" ({', '.join(meta_bits)})" if meta_bits else ""
        tail = (
            f"[truncated] {summary}; full data: {artifact['url']}{meta_suffix}"
            f"; call read_artifact(artifact_id=\"{aid}\") to inspect remaining rows"
        )
        if isinstance(paging, dict) and paging.get("has_more") is True:
            page_num = int(paging.get("page") or payload.get("page") or 1)
            tail += f"; has_more=true (request page={page_num + 1} for next page)"
        return tail

    # global_search 等多维预览的计数截断（如 voucher_total=105 但 vouchers 只返回 50 条）
    count_parts: list[str] = []
    for total_key, list_key in _COUNT_TRUNCATION_PAIRS:
        total_n = payload.get(total_key)
        rows_val = payload.get(list_key)
        if isinstance(total_n, int) and isinstance(rows_val, list) and total_n > len(rows_val):
            count_parts.append(f"showing {len(rows_val)} of {total_n} {list_key}")
    if count_parts:
        return (
            "[truncated] " + ", ".join(count_parts)
            + " (narrow filters or use specialized tools with pagination to fetch remaining records)"
        )

    # 分页仍有后续页
    book_paging = payload.get("book_paging")
    if isinstance(paging, dict) and paging.get("has_more") is True:
        page_num = int(paging.get("page") or payload.get("page") or 1)
        returned = paging.get("returned")
        total_n = payload.get("total")
        primary_name = "rows"
        for candidate in ("items", "rows", "links", "sources"):
            if any(p["name"] == candidate for p in plans):
                primary_name = candidate
                break
        if isinstance(returned, int) and isinstance(total_n, int) and total_n > returned:
            tail = (
                f"[truncated] page {page_num} showing {returned} of {total_n} {primary_name} "
                f"(has_more=true; request page={page_num + 1} for next page)"
            )
        else:
            tail = f"[truncated] page {page_num} has_more=true (request page={page_num + 1} for next page)"
        if isinstance(book_paging, dict) and book_paging.get("has_more") is True:
            b_ret = book_paging.get("returned", 0)
            b_tot = payload.get("book_total", book_paging.get("total", 0))
            tail += f"; book_rows showing {b_ret} of {b_tot} (book_has_more=true)"
        return tail

    if isinstance(book_paging, dict) and book_paging.get("has_more") is True:
        page_num = int(book_paging.get("page") or payload.get("page") or 1)
        b_ret = book_paging.get("returned", 0)
        b_tot = payload.get("book_total", book_paging.get("total", 0))
        return (
            f"[truncated] page {page_num} showing {b_ret} of {b_tot} book_rows "
            f"(book_has_more=true; request page={page_num + 1} for next page)"
        )

    return None


def _render_error(payload: dict[str, Any]) -> str:
    """错误回执极简渲染：保留 error.code / message / detail 与非重复 notes。"""
    err = payload.get("error") or {}
    code = err.get("code", "error")
    message = str(err.get("message") or "").strip()
    lines = [f"error: {code} | {message}"]
    detail = err.get("detail")
    if detail:
        lines.append(f"detail: {_compact_json(detail)}")
    notes = [
        str(n).strip() for n in (payload.get("notes") or [])
        if str(n).strip() and str(n).strip() != message
    ]
    if notes:
        lines.append("notes: " + " ; ".join(notes))
    return "\n".join(lines)


def _render_batch_query(payload: dict[str, Any]) -> str:
    """将 ``batch_query`` 的多子调用结果渲染为可读分段块，避免摘要被二次表格转义。"""
    header = (
        f"caliber=batch_query | total={payload.get('total', 0)} "
        f"| succeeded={payload.get('succeeded', 0)} | failed={payload.get('failed', 0)}"
    )
    sections = [header]
    notes = [str(n).strip() for n in (payload.get("notes") or []) if str(n).strip()]
    if notes:
        sections.append("notes: " + " ; ".join(notes))
    artifact = payload.get("artifact")
    if isinstance(artifact, dict) and artifact.get("url"):
        aid = artifact.get("artifact_id") or str(artifact["url"]).rstrip("/").rsplit("/", 1)[-1]
        parts: list[str] = []
        if aid:
            parts.append(f"artifact_id={aid}")
        parts.append(f"url={artifact['url']}")
        if artifact.get("expires_at"):
            parts.append(f"expires_at={artifact['expires_at']}")
        if artifact.get("bytes") is not None:
            parts.append(f"bytes={artifact['bytes']}")
        sections.append("artifact: " + " ".join(parts))
    for item in payload.get("results") or []:
        if not isinstance(item, dict):
            continue
        cid = item.get("id", "")
        tool_name = item.get("tool", "")
        if item.get("ok"):
            body = str(item.get("summary") or "").strip()
            sections.append(f"=== [{cid}] {tool_name} (OK) ===\n{body}")
        else:
            ecode = item.get("error_code") or "error"
            emsg = str(item.get("error_message") or item.get("summary") or "").strip()
            sections.append(f"=== [{cid}] {tool_name} (ERROR: {ecode}) ===\n{emsg}")
    truncated_footer = _build_truncated_footer(payload, [])
    if truncated_footer:
        sections.append(truncated_footer)
    return "\n\n".join(sections)


def render_compact(payload: dict[str, Any]) -> str:
    """将任意 MCP 工具出参 dict 无损渲染为高可读性紧凑文本。"""
    if not isinstance(payload, dict):
        return _fmt_kv_value(payload)

    if payload.get("caliber") == "error" or payload.get("error"):
        return _render_error(payload)

    if payload.get("caliber") == "batch_query" and isinstance(payload.get("results"), list):
        return _render_batch_query(payload)

    caliber = str(payload.get("caliber") or "")

    # 先识别并记录顶层列式块与 TSV 表，防止 _prune_obj 误删空的 rows={} 或造成同名双块
    raw_columnar: dict[str, dict[str, Any]] = {}
    superseded_lists: set[str] = set()
    for ck in _COLUMNAR_FIELD_NAMES:
        cv = payload.get(ck)
        if _is_columnar_block(cv):
            raw_columnar[ck] = cv
            superseded_lists.add(ck.removesuffix("_compressed"))

    if isinstance(payload.get("table"), str) and payload["table"]:
        superseded_lists.add("rows")
    if isinstance(payload.get("period_table"), str) and payload["period_table"]:
        superseded_lists.add("period_rows")

    # 裁剪除列式块外的普通字段（列式块内部行解包后单独裁剪，counts 原样保留）
    pruned_input = {
        k: v for k, v in payload.items()
        if k not in raw_columnar
    }
    data = _prune_obj(pruned_input)

    # 清除已被 *_compressed 或 table/period_table 替代的空占位列表（防同名双块）
    for s_key in superseded_lists:
        if data.get(s_key) == []:
            data.pop(s_key, None)

    # 解包列式块，并将行数守恒核对（*_counts）前置到顶层块
    unpacked_tables: list[tuple[str, list[dict[str, Any]]]] = []
    unpacked_columnar_info: dict[str, bool] = {}
    columnar_count_kvs: list[str] = []
    for ck, cv in raw_columnar.items():
        base_name = ck.removesuffix("_compressed")
        unpacked_rows = _prune_obj(_unpack_columnar_rows(cv))
        count_meta = _columnar_count_meta(cv.get("counts"))
        unpacked_columnar_info["unpacked"] = True
        if count_meta:
            unpacked_columnar_info["has_counts"] = True
            columnar_count_kvs.append(f"{base_name}_counts: " + " ".join(count_meta))
        unpacked_tables.append((base_name, unpacked_rows))

        smeta = cv.get("subject_meta")
        if isinstance(smeta, dict) and smeta:
            meta_rows = _prune_obj([
                {"subject_id": sid, **attrs}
                for sid, attrs in smeta.items()
                if isinstance(attrs, dict)
            ])
            if meta_rows:
                unpacked_columnar_info["has_subjects"] = True
                unpacked_tables.append((f"{base_name}_subjects", meta_rows))

        zruns = cv.get("zero_period_runs")
        if isinstance(zruns, list) and zruns:
            unpacked_columnar_info["has_zero_runs"] = True
            unpacked_tables.append((f"{base_name}_zero_runs", _prune_obj(zruns)))

    # 静态样板 notes 压缩与列式说明对齐
    if isinstance(data.get("notes"), list):
        notes = _compact_notes(
            data["notes"],
            unpacked_columnar_info=unpacked_columnar_info,
        )
        if notes:
            data["notes"] = notes
        else:
            data.pop("notes", None)

    # 未截断单页省略 page / page_size（兼容已解包的 rows_compressed）
    if data.get("page") == 1 and not data.get("artifact"):
        ps = data.get("page_size")
        main_list = None
        for key in ("rows", "items", "links", "sources"):
            if isinstance(data.get(key), list):
                main_list = data[key]
                break
        if main_list is None:
            for ut_name, ut_rows in unpacked_tables:
                if ut_name == "rows":
                    main_list = ut_rows
                    break
        if isinstance(ps, int) and isinstance(main_list, list) and len(main_list) < ps:
            data.pop("page", None)
            data.pop("page_size", None)

    header_scalars: list[str] = []
    block_kvs: list[str] = []
    raw_blocks: list[str] = []
    table_specs: list[tuple[str, list[dict[str, Any]]]] = []

    summary_obj = data.get("summary")
    summary_open = summary_obj.get("opening") if isinstance(summary_obj, dict) else None

    for k, v in data.items():
        if k in _ALL_VERBATIM_FIELDS and isinstance(v, str):
            if v:
                rkind = "tsv" if k in _TSV_RAW_FIELDS else "raw"
                raw_blocks.append(_render_raw_block(k, v, kind=rkind))
            else:
                header_scalars.append(f"{k}=\"\"")
            continue

        if isinstance(v, list) and (not v or isinstance(v[0], dict)):
            table_specs.append((k, v))
        elif isinstance(v, dict):
            if not v:
                header_scalars.append(f"{k}={{}}")
                continue
            sub_kv: list[str] = []
            for sk, sv in v.items():
                if k == "artifact" and sk == "truncated":
                    # artifact 截断详情已在末尾 [truncated] 醒目汇总，不再渲染冗余中段表
                    continue
                if sk in _ALL_VERBATIM_FIELDS and isinstance(sv, str):
                    if sv:
                        rkind = "tsv" if sk in _TSV_RAW_FIELDS else "raw"
                        raw_blocks.append(_render_raw_block(f"{k}.{sk}", sv, kind=rkind))
                    else:
                        sub_kv.append(f"{sk}=\"\"")
                elif isinstance(sv, list) and sv and isinstance(sv[0], dict):
                    table_specs.append((f"{k}.{sk}", sv))
                else:
                    sub_kv.append(f"{sk}={_fmt_kv_value(sv, key=sk)}")
            if sub_kv:
                block_kvs.append(f"{k}: " + " ".join(sub_kv))
        elif isinstance(v, list):
            if k == "notes":
                block_kvs.append("notes: " + " ; ".join(str(x).replace("\n", "\\n") for x in v))
            else:
                block_kvs.append(f"{k}: " + _fmt_kv_value(v, key=k))
        else:
            header_scalars.append(f"{k}={_fmt_kv_value(v, key=k)}")

    block_kvs.extend(columnar_count_kvs)
    table_specs.extend(unpacked_tables)

    plans = [
        _prepare_table_plan(
            tname,
            trows,
            caliber=caliber,
            drop_opening_if_chained=(summary_open if tname in ("periods", "period_rows") else None),
        )
        for tname, trows in table_specs
    ]

    sections: list[str] = []
    if header_scalars:
        sections.append(" | ".join(header_scalars))
    if block_kvs:
        sections.append("\n".join(block_kvs))
    if raw_blocks:
        sections.extend(raw_blocks)

    for plan in plans:
        tlines = _render_planned_table(plan)
        sections.append("\n".join(tlines))

    truncated_footer = _build_truncated_footer(payload, plans)
    if truncated_footer:
        sections.append(truncated_footer)

    return "\n\n".join(sections)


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


_COMPACT_SLOT: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar(
    "mcp_compact_slot", default=None
)


def bind_compact_slot() -> tuple[dict[str, Any], contextvars.Token]:
    """为单次 ``call_tool`` 绑定预渲染槽位，供 ``maybe_spill`` 与出口中间件共享单次渲染结果。"""
    slot: dict[str, Any] = {}
    return slot, _COMPACT_SLOT.set(slot)


def reset_compact_slot(token: contextvars.Token) -> None:
    _COMPACT_SLOT.reset(token)


def store_prerendered_compact(text: str) -> None:
    """在 ``maybe_spill`` 中记下已算好的紧凑文本，出口直接复用避免二次 ``render_compact``。"""
    slot = _COMPACT_SLOT.get()
    if slot is not None:
        slot["text"] = text


def apply_compact_response(
    result: Any,
    *,
    omit_structured: bool = False,
    pre_rendered: Optional[str] = None,
) -> Any:
    """在 ``AcctMCPServer.call_tool`` 出口把工具返回值替换为高可读性紧凑文本。

    兼容 MCP Python SDK 的两种返回形态：
    * ``CallToolResult`` 实例；
    * ``(content_blocks, structured_dict)`` 二元组。

    ``omit_structured=True`` 时成功与错误路径均一致省略 ``structuredContent``，
    面向纯 LLM 客户端避免重复发送 JSON；``omit_structured=False`` 时保留原值。
    遇到非 dict 或序列化异常时 fail-safe 原样返回，不阻断工具调用。
    """
    try:
        if isinstance(result, CallToolResult):
            if pre_rendered is not None and not result.is_error:
                compact_text = pre_rendered
            else:
                payload = _extract_dict_from_result(result.content, result.structured_content)
                if payload is None:
                    return result
                compact_text = render_compact(payload)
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
                compact_text = render_compact(payload)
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
    "store_prerendered_compact",
]
