"""前端警告上报 —— 把「界面上弹出来的提示」记到服务端日志里。

**为什么要有这个接口**：后端自己产生的提示（接口 4xx、校验失败）
在服务端就能记全；但**前端本地生成的提示**（「请先结账 2026-11
再给 2026-12 结转损益」这一类）只有浏览器知道 —— 而浏览器的
console 在用户那边，下一次复现时已经没了。这个接口让前端把那句
提示原样送上来，服务端记成同一行格式的日志。

**它只写日志，不碰任何业务数据** —— 所以没有写权限要求，
只读账号也要能报（不然只读用户看到的提示就永远查不到）。

**为什么允许匿名**：登录页上的提示（「账号或密码不对」）发生在拿到
令牌之前。匿名的部分按**来源地址**限流，写进去的每一段文字都做了
清洗（去掉换行与控制字符、限长），所以它只能是一条日志，
不能变成往日志里灌东西的口子。
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.core import warnlog
from app.core.security import decode_access_token

router = APIRouter()


class WarningIn(BaseModel):
    """前端报上来的一条提示。

    字段都限了长：这是**写日志**，不是收业务数据，写进来的东西
    越短越好 —— 一条日志超过几百字就没法读了。
    """

    kind: str = Field(default="前端提示", max_length=64)
    message: str = Field(min_length=1, max_length=500)
    page: str = Field(default="", max_length=200)
    book_id: Optional[int] = None
    trigger: str = Field(default="", max_length=200)


#: 每人每分钟最多记多少条。超了只累加计数，不再一条条记。
MAX_PER_MINUTE = 60

#: 计数窗口（秒）。
WINDOW = 60.0

#: key → 这一分钟内的到达时刻。匿名用户用来源地址当 key。
_hits: dict[str, list[float]] = defaultdict(list)
#: key → 被限流挡下的条数（下一个窗口结算时写一行汇总）。
_dropped: dict[str, int] = defaultdict(int)


def _clean(text: str, limit: int) -> str:
    """去掉换行与控制字符，并截断。

    **为什么必须洗**：这段文字是用户能控制的，直接拼进日志行，
    就能伪造出一整行「用户提示」记录来误导排查（往日志里注入）。
    换行尤其危险 —— 它能把一条日志变成两条。
    """
    text = re.sub(r"[\r\n\t]+", " ", text or "")
    text = "".join(ch for ch in text if ch.isprintable() or ch == " ")
    text = text.strip()
    return text[:limit]


def _prune(now: float) -> None:
    """把过期的键清掉。

    键是「用户 id 或来源地址」—— 用户数有上限，但来源地址没有
    （公网上每个 IP 都可能来试一次）。不清的话这个字典只增不减。
    """
    if len(_hits) < 1000:
        return
    cutoff = now - WINDOW
    for key in [k for k, v in _hits.items() if not v or v[-1] < cutoff]:
        _hits.pop(key, None)
        _dropped.pop(key, None)


def _allow(key: str, now: float, user: str) -> bool:
    """这一条要不要记。超配额时只累加计数。

    **窗口翻页时结算上一窗口**（被挡下多少条，写一行汇总）——
    一个窗口一行，不是每挡下一条就写一行（那样日志照样会被淹掉）。
    """
    bucket = _hits[key]
    cutoff = now - WINDOW
    while bucket and bucket[0] < cutoff:
        bucket.pop(0)
    if not bucket:
        # 窗口空了 = 上一窗口过去了，把它的账结掉。
        _flush_dropped(key, user)
    if len(bucket) >= MAX_PER_MINUTE:
        _dropped[key] += 1
        return False
    bucket.append(now)
    return True


def _flush_dropped(key: str, user: str) -> None:
    """把上一个窗口被挡下的条数写一行汇总（一个窗口一行，不是每条一行）。"""
    dropped = _dropped.get(key, 0)
    if not dropped:
        return
    _dropped[key] = 0
    warnlog.log_notice_safe(
        kind="限流汇总", detail=f"这一分钟有 {dropped} 条前端提示被限流挡下，未记入",
        source="前端", user=user, trigger="前端提示上报超过每分钟上限")


@router.post("/api/warnings")
def report_warning(payload: WarningIn, request: Request) -> dict:
    """记一条前端提示。**永远返回 200** —— 记日志失败不该影响界面。"""
    now = time.monotonic()
    _prune(now)
    message = _clean(payload.message, 500)
    if not message:
        return {"ok": False}

    username, uid = _actor_of(request)
    # 两套口径，与登录失败留痕同一个道理（见 ``api/auth.py::_throttle_ip``）：
    # 记进日志的求「信息尽量多」，当限流键的求「伪造不了」。
    from app.api.auth import _client_ip, _throttle_ip

    ip = _client_ip(request)
    key = uid or _throttle_ip(request)
    # 与后端那一行同一个写法（名字( id)），两行放一起看才不别扭。
    user = f"{username}({uid})" if username and uid else (username or uid)

    if not _allow(key, now, user):
        return {"ok": True, "dropped": True}

    warnlog.log_notice_safe(
        kind=_clean(payload.kind, 64) or "前端提示",
        detail=message,
        source="前端",
        scene=_clean(payload.page, 200),
        book=payload.book_id,
        user=user,
        ip="" if uid else ip,
        trigger=_clean(payload.trigger, 200),
    )
    return {"ok": True}


def _actor_of(request: Request) -> tuple[str, str]:
    """从请求头里认人。**认不出就算匿名** —— 这个接口不因令牌问题失败。

    刻意不去查库：这是一个纯日志端点，令牌过期不该让它报错；
    名字认不出来也不影响日志的价值（来源地址与时间都在）。
    """
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("bearer "):
        return "", ""
    try:
        payload = decode_access_token(header[7:].strip())
    except Exception:  # noqa: BLE001 —— 令牌坏了就当匿名
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    username = str(payload.get("username") or "")
    sub = str(payload.get("sub") or "")
    return username, sub
