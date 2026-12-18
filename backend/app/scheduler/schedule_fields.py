"""计划任务 schedule JSONB 的结构读取口径。"""
from __future__ import annotations

import math
from datetime import timedelta
from typing import Any

from croniter import croniter


def schedule_of(value: Any) -> dict[str, Any] | None:
    """只返回可调度的对象副本；形状或取值不合法时返回 None。"""
    if not isinstance(value, dict):
        return None
    kind = value.get("type")
    if kind == "interval":
        minutes = value.get("minutes")
        if (isinstance(minutes, bool)
                or not isinstance(minutes, (int, float))
                or not math.isfinite(minutes)
                or minutes <= 0):
            return None
        try:
            timedelta(minutes=minutes)
        except OverflowError:
            return None
        return dict(value)
    if kind == "cron":
        expression = value.get("expression")
        if not isinstance(expression, str) or not croniter.is_valid(expression):
            return None
        return dict(value)
    return None
