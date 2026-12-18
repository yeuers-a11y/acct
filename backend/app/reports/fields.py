"""报表模板里 JSON 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


def object_of(value: Any) -> dict[str, Any]:
    """该是对象的地方若不是对象（历史脏数据），一律按空对象处理。

    返回浅拷贝，确保复制、合并和快照不会与原对象共享可变字典。
    """
    return dict(value) if isinstance(value, dict) else {}
