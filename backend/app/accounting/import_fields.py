"""凭证导入暂存包 JSON 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


def object_of(value: Any) -> dict[str, Any]:
    """该是对象的地方若不是对象，一律按空对象处理。"""
    return dict(value) if isinstance(value, dict) else {}


def object_list_of(value: Any) -> list[dict[str, Any]]:
    """该是对象数组的地方只保留对象项，标量和数组都按空列表处理。"""
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, dict)]


def text_list_of(value: Any) -> list[str]:
    """该是文本数组的地方只保留文字项。"""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def integer_of(value: Any) -> int:
    """该是整数的汇总字段无法转换时按 0 处理。"""
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (ArithmeticError, TypeError, ValueError):
        return 0
