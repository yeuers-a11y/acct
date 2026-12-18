"""发票记录 payload 的共享字段口径。"""
from __future__ import annotations

from typing import Any


def page_span_of(payload: Any) -> int:
    """这张发票在批次原件里占几页。

    ``page_span`` 是解析时写进快照的辅助字段。历史脏值不能把整张发票
    列表、原件预览或重新解析炸掉，所以缺失、非数字和小于 1 的值一律
    按 1 页处理 —— 与期间列表的 SQL 口径保持一致。
    """
    raw = payload.get("page_span") if isinstance(payload, dict) else None
    try:
        span = int(raw or 1)
    except (TypeError, ValueError, OverflowError):
        return 1
    return max(1, span)
