"""发票记录 payload 的共享字段口径。"""
from __future__ import annotations

from typing import Any


def object_of(value: Any) -> dict[str, Any]:
    """快照里该是对象的地方，若不是对象（历史脏数据），一律当空对象。

    JSONB 列没有对象形状约束。一条坏记录不该让整批发票打不开、导出失败
    或预览 500 —— 各读取出口统一走这里，别在每个出口再写一份判断。
    """
    return value if isinstance(value, dict) else {}


def objects_of(value: Any, *, keep_index: bool = False) -> list[dict[str, Any]]:
    """快照里的对象数组；不是数组按空数组，数组里的脏元素也要收住。

    ``lines`` 与 ``line_resolution`` 按位置一一对应，所以 ``keep_index=True``
    时坏元素保留一个空对象占位，合法元素的原始下标不会前移；``entries``
    没有位置含义，默认直接丢掉坏元素即可。
    """
    if not isinstance(value, list):
        return []
    if keep_index:
        return [item if isinstance(item, dict) else {} for item in value]
    return [item for item in value if isinstance(item, dict)]


def text_list_of(value: Any) -> list[str]:
    """快照里该是文本数组的地方，只保留可展示的文字。

    发票的错误原因存在 JSONB 列里。历史单条字符串按一条错误保留，不能
    被 ``list(...)`` 拆成逐字；混入的 null、数字或对象一律忽略，避免
    批次详情或导出在拼接文本时 500。
    """
    if isinstance(value, str):
        return [value] if value else []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str)]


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
