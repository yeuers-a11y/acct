"""MCP 会计年度的公共边界与入口校验。"""
from __future__ import annotations

from typing import Any

from app.core.accounting_years import ACCOUNTING_YEAR_MAX, ACCOUNTING_YEAR_MIN
from app.mcp.errors import McpBadRequest

#: 与建账入口的起始年度、提案年度范围及 ``datetime.date`` 的年份上限保持一致。
YEAR_MIN = ACCOUNTING_YEAR_MIN
YEAR_MAX = ACCOUNTING_YEAR_MAX


def checked_year(value: Any, *, field: str = "year") -> int:
    """把年度校验并转换成数据库可安全绑定的整数。"""
    try:
        year = int(value)
    except (TypeError, ValueError, OverflowError):
        raise McpBadRequest(
            f"{field} 必须是 {YEAR_MIN} 到 {YEAR_MAX} 之间的会计年度，收到 {value!r}"
        ) from None
    if year < YEAR_MIN or year > YEAR_MAX:
        raise McpBadRequest(
            f"{field} 必须是 {YEAR_MIN} 到 {YEAR_MAX} 之间的会计年度，收到 {value!r}"
        )
    return year
