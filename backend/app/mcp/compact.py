"""MCP 响应通用压缩中间件（方案 B：KV 元数据头 + 净收益字典 + 管线表）。

**定位与边界。**
本模块挂载在 ``AcctMCPServer.call_tool`` 协议出口层，把任意工具返回的结构化
载荷无损渲染为高信息密度的紧凑文本，替换 ``CallToolResult.content[0].text``：

* **零侵入工具本体**：23 个工具继续返回强类型 Pydantic ``BaseModel``，
  ``envelope()`` 校验与直接调用工具函数的单元测试零改动；
* **无损且防算错**：只消除结构性冗余（重复键、重复长串、默认值、可推导期初），
  保留 ``summary`` / ``closing`` / ``book_balance`` 等预计算锚点；
* **净收益驱动字典化**：仅当高频长字符串抽字典的净节省 > 16 字节时才建
  ``[dict]``，避免小样本上字典头开销大于收益；
* **无缝兼容现有列式块**：自动识别 ``app/mcp/compress.py`` 产出的
  ``rows_compressed`` / ``periods_compressed`` / ``period_rows_compressed``，
  解包为统一管线表，避免双重编码。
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

#: 高频枚举短码（在 server.INSTRUCTIONS 中统一声明）。
_ENUM_SHORT: dict[str, str] = {
    "DEBIT": "D",
    "CREDIT": "C",
    "POSTED_AND_UNPOSTED": "ALL",
    "POSTED_ONLY": "POSTED",
    "UNPOSTED_ONLY": "UNPOSTED",
}

#: 全局约定默认省略字段（仅当值严格等于默认值时省略；偏离默认值必输出）。
_DEFAULT_OMIT: dict[str, Any] = {
    "currency": "CNY",
    "excluded_unposted_vouchers": 0,
    "excluded_posted_vouchers": 0,
    "completeness": "FULL",
    "is_cash": False,
    "bank_available": False,
}

#: 主结果集列表即使为空也必须显式保留（如 ``[rows n=0]``），避免模型误判成字段缺失。
_KEEP_EMPTY_LISTS = frozenset({
    "items", "rows", "periods", "books", "sources", "links", "entries",
    "series", "records", "applied", "period_rows",
})

#: 列式压缩块字段名（与 ``app/mcp/artifacts.py::_COLUMNAR_FIELDS`` 对齐）。
_COLUMNAR_FIELD_NAMES = frozenset({
    "rows_compressed", "period_rows_compressed", "periods_compressed",
})

#: 静态样板 notes 压缩规则：固定口径已在 INSTRUCTIONS 声明，返回体只留动态事实。
#: 替换值为 ``None`` 表示当对应结构字段已存在时可整条省略。
_STATIC_NOTE_RULES: tuple[tuple[re.Pattern[str], str | None], ...] = (
    (re.compile(r"^本次口径含未记账：这个区间.*共有 \d+ 张未记账凭证"), None),
    (re.compile(r"^from_period_code='earliest'：已自动定位到账套首期 (\d{4}-\d{2})。?$"),
     r"earliest→\1"),
)

#: 字典抽取阈值：单条至少 12 字节、出现至少 2 次、净节省超过 16 字节。
_DICT_MIN_BYTES = 12
_DICT_MIN_FREQ = 2
_DICT_MIN_NET_SAVINGS = 16


def _fmt_scalar(value: Any) -> str:
    """标量紧凑格式化，并转义管线表分隔符与换行符。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        if value in _ENUM_SHORT:
            return _ENUM_SHORT[value]
        m = _MONEY_RE.match(value)
        if m:
            whole, frac = m.group(1), m.group(2)
            if frac == "00":
                return whole
            if frac.endswith("0"):
                return f"{whole}.{frac[0]}"
            return value
        return value.replace("\r\n", " ").replace("\n", " ").replace("|", "¦")
    return str(value)


def _fmt_inline_dict(d: dict[str, Any]) -> str:
    """把嵌套的小字典压成 ``k=v,k2=v2`` 单格形式。"""
    parts: list[str] = []
    for k, v in d.items():
        if v is None:
            continue
        if isinstance(v, dict):
            parts.append(f"{k}={{{_fmt_inline_dict(v)}}}")
        elif isinstance(v, list):
            parts.append(f"{k}=[{','.join(_fmt_scalar(x) for x in v)}]")
        else:
            parts.append(f"{k}={_fmt_scalar(v)}")
    return ",".join(parts)


def _is_columnar_block(value: Any) -> bool:
    """判断是否是 ``app/mcp/compress.py`` 产出的列式压缩块。"""
    if not isinstance(value, dict):
        return False
    rows = value.get("rows")
    return isinstance(rows, dict) and (
        "counts" in value or "subject_meta" in value or "zero_period_runs" in value
    )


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
    """递归裁剪 None、全局默认值、非主数据空容器以及同级同义重复键。"""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if v is None:
                continue
            if k in _DEFAULT_OMIT and v == _DEFAULT_OMIT[k]:
                continue
            pv = _prune_obj(v)
            if pv == [] and k not in _KEEP_EMPTY_LISTS:
                continue
            if pv == {}:
                continue
            out[k] = pv

        # 同级重复字段消解（无信息损失）
        if "id" in out and out.get("subject_id") == out["id"]:
            out.pop("subject_id", None)
        if "category" in out and "category_name" in out:
            out.pop("category_name", None)
        if isinstance(out.get("path"), str) and isinstance(out.get("name"), str):
            path_str = out["path"]
            name_str = out["name"]
            if path_str == name_str or path_str.endswith(f"› {name_str}") or path_str.endswith(f"›{name_str}"):
                out.pop("name", None)
        return out
    if isinstance(obj, list):
        return [_prune_obj(x) for x in obj]
    return obj


def _compact_notes(notes: list[Any], *, has_unposted_coverage: bool) -> list[str]:
    """压缩静态样板提示，动态提示与告警原文保留。"""
    out: list[str] = []
    for item in notes:
        if not isinstance(item, str):
            out.append(_fmt_scalar(item))
            continue
        text = item.strip()
        if not text:
            continue
        drop = False
        for pattern, repl in _STATIC_NOTE_RULES:
            if pattern.search(text):
                if repl is None:
                    # 只有当 coverage 已经带出未记账张数时才折叠样板说明
                    if has_unposted_coverage:
                        drop = True
                else:
                    text = pattern.sub(repl, text)
                break
        if not drop and text:
            out.append(text)
    return out


def _collect_string_freqs(
    tables: list[tuple[str, list[dict[str, Any]]]],
) -> Counter[str]:
    """跨全部表格统计长字符串出现频次（含嵌套子表与 list[str] 单元格）。"""
    freq: Counter[str] = Counter()

    def _scan_rows(rows: list[dict[str, Any]]) -> None:
        for r in rows:
            for v in r.values():
                if isinstance(v, str):
                    if len(v.encode("utf-8")) >= _DICT_MIN_BYTES:
                        freq[v] += 1
                elif isinstance(v, list):
                    for elem in v:
                        if isinstance(elem, str):
                            if len(elem.encode("utf-8")) >= _DICT_MIN_BYTES:
                                freq[elem] += 1
                        elif isinstance(elem, dict):
                            _scan_rows([elem])

    for _name, rows in tables:
        _scan_rows(rows)
    return freq


def _build_shared_dict(
    tables: list[tuple[str, list[dict[str, Any]]]],
) -> dict[str, int]:
    """按精确净收益构建响应级共享字符串字典。"""
    freq = _collect_string_freqs(tables)
    mapping: dict[str, int] = {}
    for text, count in freq.most_common():
        if count < _DICT_MIN_FREQ:
            continue
        idx = len(mapping)
        byte_len = len(text.encode("utf-8"))
        # 字典声明行开销：f"{idx}={text}\n" ≈ byte_len + len(str(idx)) + 2
        # 引用替换开销：count * len(str(idx))
        net_save = count * byte_len - (byte_len + len(str(idx)) + 2 + count * len(str(idx)))
        if net_save > _DICT_MIN_NET_SAVINGS:
            mapping[text] = idx
    return mapping


def _format_cell(value: Any, shared_dict: dict[str, int]) -> str:
    """把单元格值编码为紧凑文本，命中字典则替换为短索引。"""
    if value is None:
        return ""
    if isinstance(value, str):
        if value in shared_dict:
            return str(shared_dict[value])
        return _fmt_scalar(value)
    if isinstance(value, list):
        parts: list[str] = []
        for elem in value:
            if isinstance(elem, str) and elem in shared_dict:
                parts.append(str(shared_dict[elem]))
            elif isinstance(elem, dict):
                parts.append("{" + _fmt_inline_dict(elem) + "}")
            else:
                parts.append(_fmt_scalar(elem))
        return ",".join(parts)
    if isinstance(value, dict):
        return "{" + _fmt_inline_dict(value) + "}"
    return _fmt_scalar(value)


def _render_table(
    name: str,
    rows: list[dict[str, Any]],
    *,
    shared_dict: dict[str, int],
    drop_opening_if_chained: Any = None,
) -> list[str]:
    if not rows:
        return [f"[{name} n=0]"]

    cols: list[str] = []
    seen: set[str] = set()
    for r in rows:
        for k in r.keys():
            if k not in seen:
                seen.add(k)
                cols.append(k)

    # 检测行内是否含嵌套对象数组（如 search_vouchers.items[].entries[]）
    nested_cols = [
        c for c in cols
        if any(isinstance(r.get(c), list) and r[c] and isinstance(r[c][0], dict) for r in rows)
    ]
    if nested_cols:
        return _render_master_detail(name, rows, cols, nested_cols, shared_dict)

    # 常量列提升（只对标量列执行，且至少 2 行才有提升收益）
    hoisted: list[str] = []
    active_cols: list[str] = []
    for c in cols:
        vals = [r.get(c) for r in rows]
        first = vals[0]
        if (
            len(rows) >= 2
            and not isinstance(first, (list, dict))
            and all(v == first for v in vals)
        ):
            if first is not None:
                hoisted.append(f"{c}={_format_cell(first, shared_dict)}")
        else:
            active_cols.append(c)

    # 逐期表可推导 opening 列省略（保留 closing 作为防 LLM 算错的余额锚点）
    if (
        drop_opening_if_chained is not None
        and "opening" in active_cols
        and "closing" in active_cols
        and _fmt_scalar(rows[0].get("opening")) == _fmt_scalar(drop_opening_if_chained)
        and all(
            _fmt_scalar(rows[i].get("opening")) == _fmt_scalar(rows[i - 1].get("closing"))
            for i in range(1, len(rows))
        )
    ):
        active_cols.remove("opening")

    meta = " ".join([f"n={len(rows)}", *hoisted])
    if not active_cols:
        return [f"[{name} {meta}]"]
    lines = [f"[{name} {meta}] " + "|".join(active_cols)]
    for r in rows:
        lines.append("|".join(_format_cell(r.get(c), shared_dict) for c in active_cols))
    return lines


def _render_master_detail(
    name: str,
    rows: list[dict[str, Any]],
    cols: list[str],
    nested_cols: list[str],
    shared_dict: dict[str, int],
) -> list[str]:
    """主从嵌套表：主行以 ``> `` 开头，子表缩进两格。"""
    parent_cols = [c for c in cols if c not in nested_cols]
    lines = [f"[{name} n={len(rows)}] > " + "|".join(parent_cols)]
    for r in rows:
        p_vals = [_format_cell(r.get(c), shared_dict) for c in parent_cols]
        lines.append("> " + "|".join(p_vals))
        for nc in nested_cols:
            sub = r.get(nc)
            if isinstance(sub, list) and sub:
                if isinstance(sub[0], dict):
                    sub_lines = _render_table(nc, sub, shared_dict=shared_dict)
                    lines.extend("  " + ln for ln in sub_lines)
                else:
                    lines.append(f"  {nc}: " + ",".join(_format_cell(x, shared_dict) for x in sub))
    return lines


def _render_error(payload: dict[str, Any]) -> str:
    """错误回执极简渲染：保留 error.code / message / detail 与非重复 notes。"""
    err = payload.get("error") or {}
    code = err.get("code", "error")
    message = str(err.get("message") or "").strip()
    lines = [f"error: {code} | {message}"]
    detail = err.get("detail")
    if detail:
        lines.append(f"detail: {json.dumps(detail, ensure_ascii=False, separators=(',', ':'), default=str)}")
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
        return _fmt_scalar(payload)

    if payload.get("caliber") == "error" or payload.get("error"):
        return _render_error(payload)

    data = _prune_obj(payload)

    cov = data.get("coverage")
    has_unposted_cov = isinstance(cov, dict) and bool(cov.get("unposted_vouchers"))

    # 顶层 periods_total 与 coverage.periods_total 去重
    if isinstance(cov, dict) and data.get("periods_total") == cov.get("periods_total"):
        data.pop("periods_total", None)

    # 静态样板 notes 压缩
    if isinstance(data.get("notes"), list):
        notes = _compact_notes(data["notes"], has_unposted_coverage=has_unposted_cov)
        if notes:
            data["notes"] = notes
        else:
            data.pop("notes", None)

    # 未截断单页省略 page / page_size
    if data.get("page") == 1 and not data.get("artifact"):
        ps = data.get("page_size")
        main_list = data.get("rows") or data.get("items") or data.get("links") or data.get("sources")
        if isinstance(ps, int) and isinstance(main_list, list) and len(main_list) < ps:
            data.pop("page", None)
            data.pop("page_size", None)

    header_scalars: list[str] = []
    block_kvs: list[str] = []
    tables: list[tuple[str, list[dict[str, Any]]]] = []

    summary_obj = data.get("summary")
    summary_open = summary_obj.get("opening") if isinstance(summary_obj, dict) else None

    for k, v in data.items():
        # 列式压缩块（来自 app/mcp/compress.py）自动解包为管线表 + 附属元表
        if k in _COLUMNAR_FIELD_NAMES and _is_columnar_block(v):
            base_name = k.removesuffix("_compressed")
            unpacked = _unpack_columnar_rows(v)
            tables.append((base_name, unpacked))
            smeta = v.get("subject_meta")
            if isinstance(smeta, dict) and smeta:
                meta_rows = [
                    {"subject_id": sid, **attrs}
                    for sid, attrs in smeta.items()
                    if isinstance(attrs, dict)
                ]
                if meta_rows:
                    tables.append((f"{base_name}_subjects", meta_rows))
            zruns = v.get("zero_period_runs")
            if isinstance(zruns, list) and zruns:
                tables.append((f"{base_name}_zero_runs", zruns))
            continue

        if isinstance(v, list) and (not v or isinstance(v[0], dict)):
            tables.append((k, v))
        elif isinstance(v, dict):
            # 深层嵌套 dict 含对象数组时拆成子表，否则单行 k=v
            sub_kv: list[str] = []
            for sk, sv in v.items():
                if isinstance(sv, list) and sv and isinstance(sv[0], dict):
                    tables.append((f"{k}.{sk}", sv))
                elif isinstance(sv, list):
                    sub_kv.append(f"{sk}=[{','.join(_fmt_scalar(x) for x in sv)}]")
                elif isinstance(sv, dict):
                    sub_kv.append(f"{sk}={{{_fmt_inline_dict(sv)}}}")
                else:
                    sub_kv.append(f"{sk}={_fmt_scalar(sv)}")
            if sub_kv:
                block_kvs.append(f"{k}: " + " ".join(sub_kv))
        elif isinstance(v, list):
            block_kvs.append(f"{k}: " + " ; ".join(_fmt_scalar(x) for x in v))
        else:
            header_scalars.append(f"{k}={_fmt_scalar(v)}")

    shared_dict = _build_shared_dict(tables)

    sections: list[str] = []
    if header_scalars:
        sections.append(" | ".join(header_scalars))
    if block_kvs:
        sections.append("\n".join(block_kvs))

    if shared_dict:
        dict_lines = ["[dict]"] + [
            f"{idx}={_fmt_scalar(text)}" for text, idx in shared_dict.items()
        ]
        sections.append("\n".join(dict_lines))

    for tname, trows in tables:
        chained_open = summary_open if tname in ("periods", "period_rows") else None
        tlines = _render_table(
            tname,
            trows,
            shared_dict=shared_dict,
            drop_opening_if_chained=chained_open,
        )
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
                    None if (omit_structured and not result.is_error)
                    else result.structured_content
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
