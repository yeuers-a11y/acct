"""业务日历时区。

数据库和接口时间戳仍用 UTC；这里只回答“公司日历上的今天是哪一天”。
业务日不能取进程本地日期：容器以 UTC 运行时，北京时间月初的前八小时会得到
上个月，凭证默认期间、打印日期和周期任务都可能因此落到错误月份。
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

# 中国自 1991 年起不实行夏令时。固定偏移不依赖精简镜像里的 tzdata。
BUSINESS_TZ = timezone(timedelta(hours=8))


def business_now() -> datetime:
    return datetime.now(BUSINESS_TZ)


def business_today() -> date:
    return business_now().date()


__all__ = ["BUSINESS_TZ", "business_now", "business_today"]
