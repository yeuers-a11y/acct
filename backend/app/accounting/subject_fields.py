"""科目 JSONB 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


def ext_attrs_of(value: Any) -> dict[str, Any]:
    """扩展属性只认对象，其他形状按空对象处理并返回副本。"""
    return dict(value) if isinstance(value, dict) else {}
