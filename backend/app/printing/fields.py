"""打印模板里 JSON 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


def object_of(value: Any) -> dict[str, Any]:
    """该是模板对象的地方若不是对象（历史脏数据），一律按空对象处理。"""
    return value if isinstance(value, dict) else {}
