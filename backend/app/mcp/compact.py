"""MCP 响应通用压缩中间件（方案 B：KV 元数据头 + 净收益字典 + 管线表）。

**定位与边界。**
本模块挂载在 ``AcctMCPServer.call_tool`` 协议出口层，把任意工具返回的结构化
载荷无损渲染为高信息密度的紧凑文本，替换 ``CallToolResult.content[0].text``：

* **零侵入工具本体**：23 个工具继续返回强类型 Pydantic ``BaseModel``，
  ``envelope()`` 校验与直接调用工具函数的单元测试零改动；
* **无损且防算错**：
  - 字典引用使用 ``@0`` / ``@1`` 显式标记，绝不与真实数字同形，且不对纯数字/金额字符串建字典；
  - 自由多行文本（``accounting_notes`` / ``previous_notes``）与 TSV 原始表（``table`` / ``period_table``）
    原样输出在 ``[字段 raw] ... [/字段]`` / ``[字段 tsv] ... [/字段]`` 块内，逐字无损；
  - 列表单元格统一用 ``[a,b]``，嵌套对象/对象数组统一用紧凑 JSON ``{...}`` / ``[...]``，
    绝不退化为 Python ``repr``；
  - 语义空值（``before=null`` / ``has_statement=null`` / ``voucher_id=null`` 等）与语义空列表
    完整保留，不与「字段缺失」或 ``false`` 混淆；
* **严格净收益字典化**：先完成常量列提升与可推导列省略，再按真实渲染频次计算净收益，
  确保 ``[dict]`` 块字节净收益严格为正；
* **统一解包列式块**：自动识别 ``app/mcp/compress.py`` 的 ``full`` 与 ``columns`` 两档
  ``rows_compressed`` / ``periods_compressed`` / ``period_rows_compressed``，
  去除空占位同名块，并在表头保留 ``counts`` 核对字段。
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from typing import Any

from mcp.types import CallToolResult, TextContent

log = logging.getLogger("cwq")

#: 金额字符串（两位小数）：去 ``.00`` 尾零，保留精确字符表示避免浮点误差。
_MONEY_RE = re.compile(r"^(-?\d+)\.(\d{2})$")

#: 纯数字/金额字面量：绝不抽进 ``[dict]``，避免金额与数值被间接引用。
_NUMERIC_STR_RE = re.compile(r"^-?\d+(?:\.\d+)?$")

#: 形如 ``@0`` 的字典引用标记，用于避免与真实字面量撞车。
_DICT_REF_RE = re.compile(r"^@\d+$")

#: 不做金额尾零裁剪的字段名（编码、编号、文本、公式、核对差额等保持原样）。
_NON_MONEY_KEYS = frozenset({
    "code", "subject_code", "parent_code", "account_code", "template_code",
    "period_code", "voucher_no", "invoice_no", "account_no", "bank_account_no",
    "id", "source_id", "name", "path", "summary", "remark", "note", "reason",
    "formula", "accounting_notes", "previous_notes", "aliases", "table",
    "period_table", "version", "query", "title", "label", "left_label",
    "right_label", "caliber", "caliber_label", "company_name", "book_name",
    "bank_name", "counterparty", "counterparty_name", "owner_name",
    "item_preview", "summary_preview", "description", "url", "expires_at",
    "created_at", "closed_at", "closed_by", "structure_digest",
    "profit_difference",
})

#: 全局约定默认省略字段（仅当值严格等于默认值时省略；偏离默认值必输出）。
#: 注意：与 ``server.py::INSTRUCTIONS`` 的「紧凑响应格式说明」严格一一对应。
_DEFAULT_OMIT: dict[str, Any] = {
    "currency": "CNY",
    "excluded_unposted_vouchers": 0,
    "excluded_posted_vouchers": 0,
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

#: 必须原样无损输出的自由多行文本字段（不替换换行与 ``|``，不参与字典压缩）。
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

#: 静态样板 notes 压缩规则：固定口径已在 INSTRUCTIONS 声明，返回体只留动态事实。
#: 替换值为 ``None`` 表示当对应结构字段已存在时可整条省略。
_STATIC_NOTE_RULES: tuple[tuple[re.Pattern[str], str | None], ...] = (
    (re.compile(r"^本次口径含未记账：这个区间.*共有 \d+ 张未记账凭证"), None),
    (re.compile(r"^from_period_code='earliest'：已自动定位到账套首期 (\d{4}-\d{2})。?$"),
     r"earliest→\1"),
)

#: 工具层写给 JSON 客户端的列式压缩说明，在紧凑模式自动解包后需改写避免自相矛盾。
_COLUMNAR_NOTE_RE = re.compile(
    r"^compress=(full|columns)：数据在 (?:rows_compressed|period_rows_compressed|periods_compressed)"
)

#: 字典抽取阈值：单条至少 12 字节、渲染出现至少 2 次、净节省超过 16 字节。
_DICT_MIN_BYTES = 12
_DICT_MIN_FREQ = 2
_DICT_MIN_NET_SAVINGS = 16
_DICT_SECTION_OVERHEAD = len("[dict]\n\n")


def _fmt_scalar_str(value: str, *, key: str | None = None) -> str:
    """对标量字符串执行无损枚举短码与安全的金额尾零精简（不做分隔符转义）。"""
    if key == "direction":
        if value == "DEBIT":
            return "D"
        if value == "CREDIT":
            return "C"
    elif key == "posting":
        # 仅缩 POSTED_AND_UNPOSTED → ALL；POSTED_ONLY / UNPOSTED_ONLY 原样保留，
        # 绝不与凭证 status=POSTED / UNPOSTED 撞名。
        if value == "POSTED_AND_UNPOSTED":
            return "ALL"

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


def _needs_kv_quoting(text: str, *, has_dict: bool = False) -> bool:
    """判断 k=v 值是否需要 JSON 双引号以保证键值边界无歧义。"""
    if not text:
        return True
    if has_dict and _DICT_REF_RE.match(text):
        return True
    for ch in text:
        if ch in (' ', '\t', '\n', '\r', '=', '|', '"', ']'):
            return True
    return False


def _needs_list_elem_quoting(text: str, *, has_dict: bool = False) -> bool:
    """判断 ``[a,b]`` 列表元素是否需要 JSON 双引号。"""
    if not text:
        return True
    if has_dict and _DICT_REF_RE.match(text):
        return True
    for ch in text:
        if ch in (',', ']', '[', '|', '\n', '\r', '"'):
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
    shared_dict: dict[str, int] | None = None,
    for_pipe_cell: bool = False,
) -> str:
    if elem is None:
        return "null"
    if isinstance(elem, bool):
        return "true" if elem else "false"
    if isinstance(elem, (dict, list)):
        return _compact_json(elem, for_pipe_cell=for_pipe_cell)
    if isinstance(elem, str):
        if shared_dict and elem in shared_dict:
            return f"@{shared_dict[elem]}"
        s = _fmt_scalar_str(elem, key=key)
        if _needs_list_elem_quoting(s, has_dict=bool(shared_dict)):
            return _compact_json(s, for_pipe_cell=for_pipe_cell)
        return s
    return str(elem)


def _fmt_kv_value(
    value: Any,
    *,
    key: str | None = None,
    shared_dict: dict[str, int] | None = None,
) -> str:
    """格式化 ``k=v``（顶层头、块级 k=v、表头提升常量），保证边界无歧义。"""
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
            _fmt_list_elem(x, key=key, shared_dict=shared_dict) for x in value
        ) + "]"
    if isinstance(value, str):
        if shared_dict and value in shared_dict:
            return f"@{shared_dict[value]}"
        s = _fmt_scalar_str(value, key=key)
        if _needs_kv_quoting(s, has_dict=bool(shared_dict)):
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
    """把列式压缩块里的 ``rows`` 解包回行列表，供统一管线表渲染。"""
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
    * 非 ``_OMIT_EMPTY_LISTS`` 的空列表（区分「查过且为空」与「没有这项」）；
    * 原值即为空 dict 且不在 ``_OMIT_EMPTY_DICTS`` 中的字段（如 ``arguments={}``）；
    * ``category_name`` 与 ``name``（不再把中文类别名与可读科目名当冗余删掉）。
    """
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if v is None:
                if k in _KEEP_NULL_KEYS:
                    out[k] = None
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
    has_unposted_coverage: bool,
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
        # 列式块已由紧凑中间件解包为标准管线表，避免 note 仍教 agent 去读 rows_compressed
        if has_unpacked and _COLUMNAR_NOTE_RE.search(text):
            extras: list[str] = []
            if unpacked_columnar_info.get("has_subjects"):
                extras.append("科目恒定属性在 *_subjects")
            if unpacked_columnar_info.get("has_zero_runs"):
                extras.append("连续零发生期在 *_zero_runs")
            if unpacked_columnar_info.get("has_counts"):
                extras.append("行数核对在表头 total_rows/zero_months/check")
            if extras:
                out.append("列式块已展开为紧凑表：" + "，".join(extras) + "。")
            continue

        drop = False
        for pattern, repl in _STATIC_NOTE_RULES:
            if pattern.search(text):
                if repl is None:
                    if has_unposted_coverage:
                        drop = True
                else:
                    text = pattern.sub(repl, text)
                break
        if not drop and text:
            out.append(text)
    return out


def _is_dict_candidate(value: Any, *, key: str | None = None) -> bool:
    """判断单个字符串是否适合进入 ``[dict]``。"""
    if not isinstance(value, str):
        return False
    if key in _ALL_VERBATIM_FIELDS:
        return False
    if "\n" in value or "\r" in value:
        return False
    if _NUMERIC_STR_RE.match(value):
        return False
    return len(value.encode("utf-8")) >= _DICT_MIN_BYTES


def _row_identifier_attr(row: dict[str, Any], index: int) -> str:
    """为表格中抽出的逐行原始块生成稳定行标识（如 ``id=2`` 或 ``book_id=2``）。"""
    for id_key in ("id", "book_id", "voucher_id", "subject_id", "source_id"):
        if id_key in row and row[id_key] is not None:
            return f"{id_key}={_fmt_kv_value(row[id_key], key=id_key)}"
    return f"row={index}"


def _prepare_table_plan(
    name: str,
    rows: list[dict[str, Any]],
    *,
    drop_opening_if_chained: Any = None,
    extra_meta: list[str] | None = None,
) -> dict[str, Any]:
    """预先分析表结构（列集、主从嵌套、常量提升、原始文本抽出、可推导 opening 省略）。

    在建共享字典前完成规划，使字典频次统计 100% 匹配真实渲染出现次数，
    杜绝「行内计 3 次、提升到块头只剩 1 次」导致的负收益字典。
    """
    plan: dict[str, Any] = {
        "name": name,
        "rows": rows,
        "extra_meta": list(extra_meta or []),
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
        # 为每个同名子表计算全表统一列集与全表一致常量列，防止不同父行子表列漂移。
        sub_specs: dict[str, dict[str, Any]] = {}
        for nc in nested_cols:
            all_sub_rows: list[dict[str, Any]] = []
            nonempty_groups = 0
            u_cols: list[str] = []
            u_seen: set[str] = set()
            for r in rows:
                sub = r.get(nc)
                if isinstance(sub, list) and sub and isinstance(sub[0], dict):
                    nonempty_groups += 1
                    for sr in sub:
                        if isinstance(sr, dict):
                            all_sub_rows.append(sr)
                            for sk in sr.keys():
                                if sk not in u_seen:
                                    u_seen.add(sk)
                                    u_cols.append(sk)
            # 只有跨全部父行子表都恒定的标量列才统一提升，确保所有同名子表列集 100% 一致
            sub_hoisted: list[tuple[str, Any]] = []
            sub_active_cols: list[str] = []
            for sc in u_cols:
                if (
                    len(all_sub_rows) >= 2
                    and sc not in _ALL_VERBATIM_FIELDS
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
                "nonempty_groups": nonempty_groups,
            }

        plan["kind"] = "master_detail"
        plan["parent_cols"] = parent_cols
        plan["nested_cols"] = nested_cols
        plan["sub_specs"] = sub_specs
        return plan

    # 平表：常量列提升（标量或统一空列表，且至少 2 行才有提升收益）
    hoisted: list[tuple[str, Any]] = []
    active_cols: list[str] = []
    for c in cols:
        if len(rows) >= 2 and all(c in r for r in rows):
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

    plan["kind"] = "flat"
    plan["hoisted"] = hoisted
    plan["active_cols"] = active_cols
    return plan


def _collect_rendered_string_freqs(plans: list[dict[str, Any]]) -> Counter[str]:
    """按规划后的真实渲染出现次数统计候选字典字符串频次。"""
    freq: Counter[str] = Counter()

    def _count_val(val: Any, *, key: str, times: int = 1) -> None:
        if _is_dict_candidate(val, key=key):
            freq[val] += times
        elif isinstance(val, list) and val and not any(isinstance(x, (dict, list)) for x in val):
            for elem in val:
                if _is_dict_candidate(elem, key=key):
                    freq[elem] += times

    for plan in plans:
        kind = plan["kind"]
        if kind == "flat":
            for c, first in plan["hoisted"]:
                _count_val(first, key=c, times=1)
            active_cols = plan["active_cols"]
            for r in plan["rows"]:
                for c in active_cols:
                    if c in r:
                        _count_val(r[c], key=c, times=1)
        elif kind == "master_detail":
            parent_cols = plan["parent_cols"]
            nested_cols = plan["nested_cols"]
            sub_specs = plan["sub_specs"]
            for nc in nested_cols:
                spec = sub_specs[nc]
                groups = spec["nonempty_groups"]
                if groups > 0:
                    for sc, first in spec["hoisted"]:
                        _count_val(first, key=sc, times=groups)
            for r in plan["rows"]:
                for c in parent_cols:
                    if c in r:
                        _count_val(r[c], key=c, times=1)
                for nc in nested_cols:
                    sub = r.get(nc)
                    if isinstance(sub, list) and sub and isinstance(sub[0], dict):
                        s_active = sub_specs[nc]["active_cols"]
                        for sr in sub:
                            for sc in s_active:
                                if sc in sr:
                                    _count_val(sr[sc], key=sc, times=1)
                    elif isinstance(sub, list) and sub:
                        _count_val(sub, key=nc, times=1)
    return freq


def _build_shared_dict(plans: list[dict[str, Any]]) -> dict[str, int]:
    """按严格净收益构建响应级共享字符串字典（总收益必须超过字典块开销）。"""
    freq = _collect_rendered_string_freqs(plans)
    mapping: dict[str, int] = {}
    total_net_save = 0
    for text, count in freq.most_common():
        if count < _DICT_MIN_FREQ:
            continue
        idx = len(mapping)
        ref_len = len(f"@{idx}")
        byte_len = len(text.encode("utf-8"))
        # 字典声明行开销：f"@{idx}={text}\n" = ref_len + 1 + byte_len + 1
        # 引用替换开销：count * ref_len
        net_save = count * (byte_len - ref_len) - (byte_len + ref_len + 2)
        if net_save > _DICT_MIN_NET_SAVINGS:
            mapping[text] = idx
            total_net_save += net_save
    if not mapping or total_net_save <= _DICT_SECTION_OVERHEAD:
        return {}
    return mapping


def _format_cell(
    value: Any,
    *,
    key: str | None,
    shared_dict: dict[str, int],
    key_present: bool = True,
) -> str:
    """把单元格值编码为无损紧凑文本，命中字典则替换为 ``@下标``。"""
    if not key_present:
        return ""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        if shared_dict and value in shared_dict:
            return f"@{shared_dict[value]}"
        s = _fmt_scalar_str(value, key=key)
        if shared_dict and _DICT_REF_RE.match(s):
            return _compact_json(s, for_pipe_cell=True)
        return _escape_pipe_cell(s)
    if isinstance(value, dict):
        return _compact_json(value, for_pipe_cell=True)
    if isinstance(value, list):
        if not value:
            return "[]"
        if any(isinstance(x, (dict, list)) for x in value):
            return _compact_json(value, for_pipe_cell=True)
        return "[" + ",".join(
            _fmt_list_elem(x, key=key, shared_dict=shared_dict, for_pipe_cell=True)
            for x in value
        ) + "]"
    return str(value)


def _render_planned_table(
    plan: dict[str, Any],
    *,
    shared_dict: dict[str, int],
) -> list[str]:
    """将预规划好的表格渲染为文本行（含表下抽出的原始文本块）。"""
    name = plan["name"]
    rows = plan["rows"]
    extra_meta = plan["extra_meta"]
    kind = plan["kind"]
    lines: list[str] = []

    if kind == "empty":
        meta = " ".join([f"n=0", *extra_meta])
        lines.append(f"[{name} {meta}]")
    elif kind == "flat":
        hoisted_strs = [
            f"{c}={_fmt_kv_value(val, key=c, shared_dict=shared_dict)}"
            for c, val in plan["hoisted"]
        ]
        meta = " ".join([f"n={len(rows)}", *extra_meta, *hoisted_strs])
        active_cols = plan["active_cols"]
        if not active_cols:
            lines.append(f"[{name} {meta}]")
        else:
            lines.append(f"[{name} {meta}] " + "|".join(active_cols))
            for r in rows:
                lines.append("|".join(
                    _format_cell(r.get(c), key=c, shared_dict=shared_dict, key_present=(c in r))
                    for c in active_cols
                ))
    elif kind == "master_detail":
        parent_cols = plan["parent_cols"]
        nested_cols = plan["nested_cols"]
        sub_specs = plan["sub_specs"]
        meta = " ".join([f"n={len(rows)}", *extra_meta])
        lines.append(f"[{name} {meta}] > " + "|".join(parent_cols))
        for r in rows:
            p_vals = [
                _format_cell(r.get(c), key=c, shared_dict=shared_dict, key_present=(c in r))
                for c in parent_cols
            ]
            lines.append("> " + "|".join(p_vals))
            for nc in nested_cols:
                sub = r.get(nc)
                if isinstance(sub, list):
                    if not sub:
                        lines.append(f"  [{nc} n=0]")
                    elif isinstance(sub[0], dict):
                        spec = sub_specs[nc]
                        s_hoisted = [
                            f"{sc}={_fmt_kv_value(sv, key=sc, shared_dict=shared_dict)}"
                            for sc, sv in spec["hoisted"]
                        ]
                        s_meta = " ".join([f"n={len(sub)}", *s_hoisted])
                        s_active = spec["active_cols"]
                        if not s_active:
                            lines.append(f"  [{nc} {s_meta}]")
                        else:
                            lines.append(f"  [{nc} {s_meta}] " + "|".join(s_active))
                            for sr in sub:
                                lines.append("  " + "|".join(
                                    _format_cell(
                                        sr.get(sc), key=sc, shared_dict=shared_dict,
                                        key_present=(sc in sr),
                                    )
                                    for sc in s_active
                                ))
                    else:
                        lines.append(
                            f"  {nc}: " + _fmt_kv_value(sub, key=nc, shared_dict=shared_dict)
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
    """提取列式块 ``counts`` 核对字段写入表头（保留 total_rows / zero_months / subjects / check）。"""
    if not isinstance(counts, dict):
        return []
    meta: list[str] = []
    for key in ("total_rows", "zero_months", "subjects", "check"):
        if key in counts and counts[key] is not None:
            meta.append(f"{key}={_fmt_kv_value(counts[key], key=key)}")
    return meta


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


def render_compact(payload: dict[str, Any]) -> str:
    """将任意 MCP 工具出参 dict 无损渲染为方案 B 紧凑文本。"""
    if not isinstance(payload, dict):
        return _fmt_kv_value(payload)

    if payload.get("caliber") == "error" or payload.get("error"):
        return _render_error(payload)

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

    cov = data.get("coverage")
    has_unposted_cov = isinstance(cov, dict) and bool(cov.get("unposted_vouchers"))

    # 解包列式块并记录其附加信息（供 notes 同步改写）
    unpacked_tables: list[tuple[str, list[dict[str, Any]], list[str]]] = []
    unpacked_columnar_info: dict[str, bool] = {}
    for ck, cv in raw_columnar.items():
        base_name = ck.removesuffix("_compressed")
        unpacked_rows = _prune_obj(_unpack_columnar_rows(cv))
        count_meta = _columnar_count_meta(cv.get("counts"))
        unpacked_columnar_info["unpacked"] = True
        if count_meta:
            unpacked_columnar_info["has_counts"] = True
        unpacked_tables.append((base_name, unpacked_rows, count_meta))

        smeta = cv.get("subject_meta")
        if isinstance(smeta, dict) and smeta:
            meta_rows = _prune_obj([
                {"subject_id": sid, **attrs}
                for sid, attrs in smeta.items()
                if isinstance(attrs, dict)
            ])
            if meta_rows:
                unpacked_columnar_info["has_subjects"] = True
                unpacked_tables.append((f"{base_name}_subjects", meta_rows, []))

        zruns = cv.get("zero_period_runs")
        if isinstance(zruns, list) and zruns:
            unpacked_columnar_info["has_zero_runs"] = True
            unpacked_tables.append((f"{base_name}_zero_runs", _prune_obj(zruns), []))

    # 静态样板 notes 压缩与列式说明对齐
    if isinstance(data.get("notes"), list):
        notes = _compact_notes(
            data["notes"],
            has_unposted_coverage=has_unposted_cov,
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
            for ut_name, ut_rows, _ in unpacked_tables:
                if ut_name == "rows":
                    main_list = ut_rows
                    break
        if isinstance(ps, int) and isinstance(main_list, list) and len(main_list) < ps:
            data.pop("page", None)
            data.pop("page_size", None)

    header_scalars: list[str] = []
    block_kvs: list[str] = []
    raw_blocks: list[str] = []
    table_specs: list[tuple[str, list[dict[str, Any]], list[str]]] = []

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
            table_specs.append((k, v, []))
        elif isinstance(v, dict):
            if not v:
                header_scalars.append(f"{k}={{}}")
                continue
            sub_kv: list[str] = []
            for sk, sv in v.items():
                if sk in _ALL_VERBATIM_FIELDS and isinstance(sv, str):
                    if sv:
                        rkind = "tsv" if sk in _TSV_RAW_FIELDS else "raw"
                        raw_blocks.append(_render_raw_block(f"{k}.{sk}", sv, kind=rkind))
                    else:
                        sub_kv.append(f"{sk}=\"\"")
                elif isinstance(sv, list) and sv and isinstance(sv[0], dict):
                    table_specs.append((f"{k}.{sk}", sv, []))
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

    table_specs.extend(unpacked_tables)

    plans = [
        _prepare_table_plan(
            tname,
            trows,
            drop_opening_if_chained=(summary_open if tname in ("periods", "period_rows") else None),
            extra_meta=tmeta,
        )
        for tname, trows, tmeta in table_specs
    ]

    shared_dict = _build_shared_dict(plans)

    sections: list[str] = []
    if header_scalars:
        sections.append(" | ".join(header_scalars))
    if block_kvs:
        sections.append("\n".join(block_kvs))
    if raw_blocks:
        sections.extend(raw_blocks)

    if shared_dict:
        dict_lines = ["[dict]"] + [
            f"@{idx}={text}" for text, idx in shared_dict.items()
        ]
        sections.append("\n".join(dict_lines))

    for plan in plans:
        tlines = _render_planned_table(plan, shared_dict=shared_dict)
        sections.append("\n".join(tlines))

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


def apply_compact_response(
    result: Any,
    *,
    omit_structured: bool = False,
) -> Any:
    """在 ``AcctMCPServer.call_tool`` 出口把工具返回值替换为方案 B 紧凑文本。

    兼容 MCP Python SDK 的两种返回形态：
    * ``CallToolResult`` 实例；
    * ``(content_blocks, structured_dict)`` 二元组。

    ``omit_structured=True`` 时成功与错误路径均一致省略 ``structuredContent``，
    面向纯 LLM 客户端避免重复发送 JSON；``omit_structured=False`` 时保留原值。
    遇到非 dict 或序列化异常时 fail-safe 原样返回，不阻断工具调用。
    """
    try:
        if isinstance(result, CallToolResult):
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
    "render_compact",
]
