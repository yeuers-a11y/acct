"""银行对账记录里 JSONB 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


def object_of(value: Any) -> dict[str, Any]:
    """该是对象的地方若不是对象（历史脏数据），一律按空对象处理。"""
    return value if isinstance(value, dict) else {}


def text_list_of(value: Any) -> list[str]:
    """该是文本数组的地方，只保留可展示的文字。

    流水的问题列表正常是字符串数组。历史单条字符串按一条问题保留，
    数组里的非字符串脏元素忽略，其它标量按空列表处理。
    """
    if isinstance(value, str):
        return [value] if value else []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


def int_ids_of(value: Any) -> list[int]:
    """该是编号数组的地方，收成排序去重后的整数列表。

    判否凭证号按约定存一组整数，但历史单值整数或数字字符串也要能读；
    数组里的非整数脏元素直接忽略，不能让列表页、重解析或凭证联动 500。
    """
    items = value if isinstance(value, list) else [value]
    ids: set[int] = set()
    for item in items:
        if isinstance(item, bool):
            continue
        if isinstance(item, int):
            ids.add(item)
            continue
        if isinstance(item, str):
            try:
                ids.add(int(item))
            except ValueError:
                continue
    return sorted(ids)
