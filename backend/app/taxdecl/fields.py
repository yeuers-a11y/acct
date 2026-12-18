"""税务申报记录里 JSONB 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


def object_of(value: Any) -> dict[str, Any]:
    """该是对象的地方若不是对象（历史脏数据），一律按空对象处理。"""
    return value if isinstance(value, dict) else {}


def text_list_of(value: Any) -> list[str]:
    """该是文本数组的地方，只保留可展示的文字。

    申报提醒正常是字符串数组。历史单条字符串按一条提醒保留，
    数组里的非字符串脏元素忽略，其它标量按空列表处理。
    """
    if isinstance(value, str):
        return [value] if value else []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]
