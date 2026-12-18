"""MCP 参数基础设施：通道解包、跨工具统一参数归一、账套名/ID 智能解析。

1. ``unwrap_item`` / ``unwrap_item_list``：兼容部分客户端对无 schema 嵌套对象多包
   ``{"item": X}`` 的通道行为（被 ``accounting/mcp_proposals.py`` 与 ``mcp_actions.py`` 共用）。
2. ``normalize_tool_arguments``：在协议入口层透明归一高频跨工具同义参数
   （如 ``book_id`` → ``book``、``period_code`` / ``month`` → ``period``、
   ``date_from`` → ``from_date``），彻底消除因参数命名漂移导致的无效重试；
   同时对已移除的旧口径参数和真正未知参数给出可自愈的中文纠偏。
3. ``resolve_book_ref`` / ``resolve_book_refs``：支持直接传账套 ID 或中文名称/关键词
   （如 ``book="星悦荟"``），单命中直达、多命中返回候选清单、零命中返回可用账套。
"""
from __future__ import annotations

import difflib
import re
from typing import Any, Iterable, Optional, Union

from sqlalchemy.orm import Session

from app.core.deps import DB_INT_MAX
from app.mcp.auth import (McpPrincipal, accessible_books, require_book,
                          require_book_with_link)
from app.mcp.errors import McpBadRequest, McpNotFoundError

_ALIAS_SPLIT_RE = re.compile(r"[,，;；、\r\n\t]+")


def unwrap_item(value: Any) -> Any:
    """剥掉 ``{"item": X}`` 这一层；不是这个形状就原样返回。"""
    while isinstance(value, dict) and len(value) == 1 and "item" in value:
        value = value["item"]
    return value


def unwrap_item_list(value: Any) -> Any:
    """剥 ``{"item": X}``，并把被压成标量的单元素数组还原成 ``[X]``。"""
    value = unwrap_item(value)
    if value is None or isinstance(value, list):
        return value
    return [value]


#: 跨工具高频同义参数归一映射：``incoming_key -> tuple of preferred target keys``。
#: 仅当 ``incoming_key`` 不在当前工具允许参数集合内，且某个目标键在允许集合内
#: 且尚未传值时自动透明重写，做到「一次写对、零无效往返」。
_CANONICAL_ALIASES: dict[str, tuple[str, ...]] = {
    # 账套定位
    "book_id": ("book",),
    "book": ("book_id",),
    "book_ids": ("books",),
    "books": ("book_ids",),
    # 期间定位
    "period_code": ("period", "month"),
    "month": ("period", "period_code"),
    "period": ("period_code", "month"),
    "from_period_code": ("from_period",),
    "from_period": ("from_period_code",),
    "to_period_code": ("period", "period_code"),
    "to_period": ("period", "period_code"),
    # 日期区间
    "date_from": ("from_date",),
    "start_date": ("from_date", "date_from"),
    "from_date": ("date_from",),
    "date_to": ("to_date",),
    "end_date": ("to_date", "date_to"),
    "to_date": ("date_to",),
    # 资金源 / 科目
    "source_id": ("source",),
    "source": ("source_id",),
    "bank_ids": ("tx_ids",),
    "subject_code": ("subject_code", "exact_code", "code_prefix"),
    # 分页 / 排序
    "limit": ("page_size",),
    "page_size": ("limit",),
    "order": ("sort",),
    "sort": ("order",),
}

#: 已彻底移除的旧口径参数（绝不静默丢弃，必须给出清晰纠偏）。
_REMOVED_CALIBER_HINTS: dict[str, str] = {
    "include_unposted": "财务口径已统一纳入全部凭证，不再区分已记账/未记账，请省略该参数",
    "posted": "财务口径已统一纳入全部凭证，不再按记账状态筛选，请省略该参数",
    # 归档不再是数据侧的概念：归档账套与普通账套一模一样，一律纳入。
    "include_archived": "归档只影响界面显示，数据侧不再区分，请省略该参数",
}

#: 仅做报错纠偏、不做静默映射的易混参数。
_SUGGEST_ONLY_HINTS: dict[str, tuple[str, ...]] = {
    "offset": ("page",),
    "card_id": ("source", "card_id"),
    "template_id": ("template_code",),
}


# --------------------------------------------------------------------- 取值归一
#
# **只收「意思唯一」的写法**：模型常把期间写成「2026/11」「2026年11月」，
# 金额带千分位或货币符号，方向写「借」——意思没有任何歧义，却要被打回去
# 重试一轮。这里把它们改写成标准格式；拿不准的（「2026-13」「date」这种）
# 原样放行，由下游给出带合法取值的报错。

_PERIOD_KEYS = frozenset({"period", "from_period", "to_period"})
_DATE_KEYS = frozenset({"from_date", "to_date"})
_MONEY_KEYS = frozenset({"amount", "min_amount", "max_amount",
                         "voucher_total_min", "voucher_total_max"})
_PERIOD_RE = re.compile(r"^(\d{4})\s*(?:[-/.年]\s*)?(\d{1,2})\s*月?$")
_DATE_SEP_RE = re.compile(r"^(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?$")
_DATE_COMPACT_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
#: 千分位分组必须规整（1,010 / 12,345.60），「1,01」这类不当千分位处理。
_THOUSANDS_RE = re.compile(r"^-?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_GRANULARITY = {
    "month": "month", "m": "month", "monthly": "month", "月": "month", "月度": "month", "按月": "month",
    "quarter": "quarter", "q": "quarter", "quarterly": "quarter", "季": "quarter", "季度": "quarter",
    "按季": "quarter", "year": "year", "y": "year", "yearly": "year", "annual": "year",
    "年": "year", "年度": "year", "按年": "year",
}
_DIRECTION = {"借": "DEBIT", "借方": "DEBIT", "debit": "DEBIT", "d": "DEBIT",
              "贷": "CREDIT", "贷方": "CREDIT", "credit": "CREDIT", "c": "CREDIT"}


def normalize_direction(value: Any) -> Any:
    """借/贷方向的各种写法 → ``DEBIT``/``CREDIT``；认不出的原样返回。"""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.upper() in ("DEBIT", "CREDIT"):
        return text.upper()
    return _DIRECTION.get(text.lower(), value)


def _norm_period(text: str) -> str:
    m = _PERIOD_RE.match(text)
    if m and 1 <= int(m.group(2)) <= 12:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return text


def _norm_date(text: str) -> str:
    from datetime import date as _date

    m = _DATE_SEP_RE.match(text) or _DATE_COMPACT_RE.match(text)
    if not m:
        return text
    try:
        return _date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:  # 2026-02-30 之类：留给下游报错
        return text


def normalize_date(value: Any) -> Any:
    """``2026/03/08``、``20260308``、``2026.3.8`` 等 → ``2026-03-08``；认不出的原样返回。"""
    if not isinstance(value, str) or not value.strip():
        return value
    return _norm_date(value.strip())


def normalize_period(value: Any) -> Any:
    """``2026/09``、``202609``、``2026年9月`` → ``2026-09``；认不出的原样返回。"""
    if not isinstance(value, str) or not value.strip():
        return value
    return _norm_period(value.strip())


def _norm_money(text: str) -> str:
    t = text.strip()
    for prefix in ("¥", "￥", "RMB", "CNY"):
        if t.upper().startswith(prefix):
            t = t[len(prefix):].strip()
    if t.endswith("元"):
        t = t[:-1].strip()
    if _THOUSANDS_RE.match(t):
        t = t.replace(",", "")
    return t


def normalize_arg_value(tool_name: str, key: str, value: Any) -> Any:
    """把意思唯一的取值写法改写成标准格式；其它一律原样返回。"""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return value
    if key in _PERIOD_KEYS:
        return value if text.lower() == "earliest" else _norm_period(text)
    if key in _DATE_KEYS:
        return _norm_date(text)
    if key in _MONEY_KEYS:
        return _norm_money(text)
    if key == "granularity":
        return _GRANULARITY.get(text.lower(), value)
    if key == "direction":
        # 银行侧的 IN/OUT 不动；只把借/贷的各种写法归到 DEBIT/CREDIT。
        return _DIRECTION.get(text.lower(), value)
    return value


def normalize_tool_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    allowed: set[str],
) -> tuple[dict[str, Any], list[str]]:
    """对工具入参执行透明同义归一，并校验未知/已移除参数。

    返回 ``(normalized_args, unknown_error_hints)``：
    * ``unknown_error_hints`` 非空时调用方应立即返回结构化 ``McpBadRequest``；
    * 为空时 ``normalized_args`` 可直接进入工具执行。
    """
    normalized: dict[str, Any] = {}
    unknown: list[str] = []

    # 第一遍：保留已合法的原始参数
    for k, v in arguments.items():
        if k in allowed:
            normalized[k] = v

    # 第一遍半：意思明确的取值写法归一（「2026/11」「1,010.00」「借」……）
    for k in list(normalized):
        normalized[k] = normalize_arg_value(tool_name, k, normalized[k])

    # 第二遍：对不在 allowed 内的参数尝试同义归一
    for k, v in arguments.items():
        if k in allowed:
            continue
        if k in _REMOVED_CALIBER_HINTS or (k == "status" and tool_name == "search_vouchers"):
            unknown.append(k)
            continue
        mapped = None
        for target in _CANONICAL_ALIASES.get(k, ()):
            if target in allowed and target not in normalized:
                mapped = target
                break
        if mapped is not None:
            # sort <-> order 仅在取值明确为 asc/desc 时自动映射，避免语义错位
            if {k, mapped} == {"sort", "order"} and str(v).lower() not in ("asc", "desc"):
                unknown.append(k)
                continue
            normalized[mapped] = normalize_arg_value(tool_name, mapped, v)
        else:
            unknown.append(k)

    if not unknown:
        return normalized, []

    hints: list[str] = []
    sorted_allowed = sorted(allowed)
    for key in sorted(unknown):
        if key in _REMOVED_CALIBER_HINTS:
            hints.append(f"{key}（{_REMOVED_CALIBER_HINTS[key]}）")
            continue
        if key == "status" and tool_name == "search_vouchers":
            hints.append("status（查询已统一纳入全部凭证，不再按已记账/未记账筛选，请省略该参数）")
            continue
        cands = [
            c for c in (*_CANONICAL_ALIASES.get(key, ()), *_SUGGEST_ONLY_HINTS.get(key, ()))
            if c in allowed
        ]
        if not cands:
            cands = difflib.get_close_matches(key, sorted_allowed, n=2, cutoff=0.6)
        if cands:
            dedup = list(dict.fromkeys(cands))
            hints.append(f"{key}（可改用 {' / '.join(dedup)}）")
        else:
            hints.append(key)
    return normalized, hints


def _book_label_row(book: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"id": int(book.id), "name": book.name}
    company = getattr(book, "company_name", "") or ""
    if company and company != book.name:  # 与账套名相同就不再重复一遍
        row["company_name"] = company
    return row


def resolve_book_ref(
    db: Session,
    principal: McpPrincipal,
    book: Union[int, str],
) -> Any:
    """把账套 ID 或名称/关键词解析为已鉴权的 ``Book`` 对象。

    * 传整数（或纯数字字符串，如 ``30`` / ``"30"``）：直接走 ``require_book``，零额外查询；
    * 传名称/关键词（如 ``"星悦荟"`` / ``"租金"``）：在当前账号已授权账套中按
      「精确名/公司名/别名 → 唯一子串」解析；
      多命中或零命中均返回带候选清单的结构化错误，供 agent 一步纠偏。
    """
    book_id = _book_id_literal(book)
    if book_id is not None:
        return require_book(db, principal, book_id)
    raw = str(book).strip()

    # **不按归档过滤**：归档只管界面显示，数据侧一律纳入。
    rows = accessible_books(db, principal)
    needle = raw.casefold()

    exact: list[Any] = []
    partial: list[Any] = []
    names_of: dict[int, list[str]] = {}
    for b, _role in rows:
        raw_aliases = getattr(b, "aliases", None)
        if isinstance(raw_aliases, str):
            aliases = [a.strip() for a in _ALIAS_SPLIT_RE.split(raw_aliases) if a.strip()]
        elif isinstance(raw_aliases, (list, tuple)):
            aliases = [str(a).strip() for a in raw_aliases if str(a).strip()]
        else:
            aliases = []
        names = [b.name or "", getattr(b, "company_name", "") or "", *aliases]
        lowered = [n.casefold() for n in names if n]
        names_of[int(b.id)] = lowered
        if needle in lowered:
            exact.append(b)
        elif any(needle in n for n in lowered):
            partial.append(b)

    # 优先精确匹配，其次子串唯一命中
    for pool in (exact, partial):
        if len(pool) == 1:
            return pool[0]

    candidates_pool = exact or partial
    if candidates_pool:
        cands = [_book_label_row(b) for b in candidates_pool[:10]]
        names_preview = "、".join(f"{c['id']}:{c['name']}" for c in cands)
        raise McpBadRequest(
            f"账套关键词 {raw!r} 匹配到多本账套（{names_preview}），请改传精确的 book id。",
            detail={"query": raw, "candidates": cands},
        )

    # 零命中：按「最可能是哪本」排候选 —— 报错里的 next 直接取前 3 本，
    # 乱序列出等于让 agent 盲选。名称被查询词包含（「物业公司」⊃「物业」）
    # 排最前，其余按字面相似度。
    def _closeness(b: Any) -> tuple[int, float]:
        lowered = names_of.get(int(b.id), [])
        contained = any(len(n) >= 2 and n in needle for n in lowered)
        ratio = max((difflib.SequenceMatcher(None, needle, n).ratio() for n in lowered), default=0.0)
        return (1 if contained else 0, ratio)

    ranked = sorted((b for b, _role in rows), key=_closeness, reverse=True)
    avail = [_book_label_row(b) for b in ranked][:12]
    best = [b for b in ranked[:3] if _closeness(b) > (0, 0.34)]
    hint = ("最接近的是：" + "、".join(f"{int(b.id)}:{b.name}" for b in best) + "。") if best else ""
    raise McpNotFoundError(
        f"未找到名称匹配 {raw!r} 的已授权账套；{hint}请传正确的 book id（可先调 list_books 查看）。",
        detail={"query": raw, "available_books": avail},
    )


def _book_id_literal(book: Union[int, str]) -> Optional[int]:
    """``book`` 是账套 id（整数或纯 ASCII 数字串）时返回它，是名称关键词时返回 ``None``。

    ``bool`` 与空值直接报 400：``True`` 在 Python 里是 ``1``，不能被当成账套 1。
    """
    if isinstance(book, bool):
        raise McpBadRequest("book 必须是账套 id（整数）或账套名称关键词")
    if isinstance(book, int):
        if not 1 <= book <= DB_INT_MAX:
            raise McpBadRequest("账套编号超出数据库整数范围")
        return int(book)
    raw = str(book or "").strip()
    if not raw:
        raise McpBadRequest("book 不能为空：请传账套 id 或账套名称关键词")
    if raw.isascii() and raw.isdigit():
        digits = raw.lstrip("0")
        if len(digits) > 10:
            raise McpBadRequest("账套编号超出数据库整数范围")
        book_id = int(digits or "0")
        if not 1 <= book_id <= DB_INT_MAX:
            raise McpBadRequest("账套编号超出数据库整数范围")
        return book_id
    return None


def resolve_book_ref_with_link(
    db: Session,
    principal: McpPrincipal,
    book: Union[int, str],
) -> tuple[Any, Any]:
    """同 :func:`resolve_book_ref`，但把授权行（``role``）一并带回：``(book, link)``。

    按 id 引用时**一条 JOIN** 同时拿到账套与授权行（``require_book_with_link``）；
    按名称引用时先在已授权账套里解析出 id，再取授权行。
    """
    book_id = _book_id_literal(book)
    if book_id is None:
        book_id = int(resolve_book_ref(db, principal, book).id)
    return require_book_with_link(db, principal, book_id)


def resolve_book_refs(
    db: Session,
    principal: McpPrincipal,
    books: Optional[Iterable[Union[int, str]]],
) -> list[Any]:
    """批量解析多个账套引用并去重保序。"""
    if not books:
        return []
    out: list[Any] = []
    seen: set[int] = set()
    for ref in books:
        b = resolve_book_ref(db, principal, ref)
        if b.id not in seen:
            seen.add(b.id)
            out.append(b)
    return out


__all__ = [
    "normalize_tool_arguments",
    "resolve_book_ref",
    "resolve_book_ref_with_link",
    "resolve_book_refs",
    "unwrap_item",
    "unwrap_item_list",
]
