"""打印模板里 JSON 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


MAX_ROW_INDENT = 6


def object_of(value: Any) -> dict[str, Any]:
    """该是模板对象的地方若不是对象（历史脏数据），一律按空对象处理。"""
    return value if isinstance(value, dict) else {}


def indent_of(value: Any) -> int:
    """把行/列缩进夹到报表设计器允许的层级。

    缩进既可能来自行字段，也可能来自模板 JSONB 里的 ``style.indent_right``。
    历史数据、导入模板和手工 JSON 都可能带着非数值、无穷值或超大整数；后者
    直接参与字符串乘法或 CSS 拼接时，会让整张报表打印/导出失败。这里统一
    落到 ``0..6``，与结构编辑接口的缩进口径一致。
    """
    try:
        depth = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, min(MAX_ROW_INDENT, depth))
