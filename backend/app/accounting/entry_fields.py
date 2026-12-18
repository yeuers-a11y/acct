"""凭证分录 JSONB 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


def aux_ref_of(value: Any) -> dict[str, Any]:
    """辅助核算引用只认对象，其他形状按空对象处理并返回副本。"""
    return dict(value) if isinstance(value, dict) else {}
