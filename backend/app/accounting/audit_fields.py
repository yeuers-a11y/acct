"""审计快照 JSONB 字段的共享读取口径。"""
from __future__ import annotations

from typing import Any


def snapshot_of(value: Any) -> dict[str, Any] | None:
    """快照只认对象，其他形状按缺失处理并返回副本。"""
    return dict(value) if isinstance(value, dict) else None
