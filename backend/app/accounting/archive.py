"""账套归档。

一本账被收起来之后，它不再出现在默认的账套列表里；要看它得先有会话，
会话有时间上限。

**三个量，三个地方。**

- **窗口与次数**（``ARCHIVE_WINDOW_SECONDS`` / ``ARCHIVE_HIT_LIMIT``）——
  排序变化攒够几次、隔多久算一次窗口。
- **会话时长**（``ARCHIVE_SESSION_SECONDS``）—— 一次会话能开多久。
- **手势**（``TAP_*``）—— 前端连点几次、点多快算成立。

**为什么阈值全在这一个模块里，而不在前端。** 前端是要发给浏览器的，
构建产物里能搜到每一个字面量。这几个数挪到服务端之后，
``frontend/dist`` 里就搜不到「两次/五次/十分钟」这些形状，
只剩一个要点的次数 —— 而那一个也由服务端下发。

**时间一律 aware UTC。** ``sys_user_book.archive_at`` 与
``sys_user.archive_until`` 都是 TIMESTAMPTZ，而连接会话时区被钉成 UTC
（``app/core/db.py``）。用 naive 的 ``utcnow()`` 与库里的值比，
差一次时区转换就是 8 小时 —— 窗口长度与会话时长都会凭空变形。
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.models import SysUser, UserBook

#: 排序变化攒够这么多次就收起来。
ARCHIVE_HIT_LIMIT = 5

#: 两次变化之间隔这么久就算换了一轮窗口（秒）。
ARCHIVE_WINDOW_SECONDS = 120

#: 一次会话能开多久（秒）。
ARCHIVE_SESSION_SECONDS = 600

#: 会话过期时回给客户端的错误码。**机器可读**，前端认它而不认文案。
ARCHIVE_EXPIRED_CODE = "ARCHIVE_SESSION_EXPIRED"

#: 手势：点几次、点多快算成立。
TAP_COUNT = 3
TAP_WINDOW_MS = 1500
TAP_MIN_GAP_MS = 120

#: 插件作用域里置位：**归档闸门不拦**。
#:
#: **为什么归档不是数据边界**：归档是**界面上的隐藏** —— 收起来的账套
#: 不出现在默认账套列表里，看它得先做那个手势、开会话。它挡的是「随手
#: 一点就翻到不想让人看见的那本账」，不是「系统内部不许碰这本账」。
#:
#: 而且收起来是**自动**发生的：账套排序攒够几次就收（``ARCHIVE_HIT_LIMIT``），
#: 用户自己未必察觉。跨账套的能力因此被挡在门外的话，用户没做错任何事，
#: 共享卡对账这类横跨好几本账的功能却整个打不开了 —— 那是「界面上的隐藏」
#: 变成了「数据边界」。
_cross_book_scope: ContextVar[bool] = ContextVar("cwq_archive_cross_book_scope", default=False)


@contextmanager
def cross_book_scope():
    """进入「跨账套作用域」：这一段里归档会话闸门不拦。

    **谁该开这个区间**：代替用户横跨账套读写的每一条路径 —— 眼下是共享卡
    （``app/accounting/capabilities.py``）。宿主自己按账套走的业务接口不在
    其中（那条路的闸门原样保留）。

    **授权不因此放松**：账套授权（``UserBook``）照查，没有授权照样 403。
    这里放行的只是「收着的账要不要先开会话」这一条。
    """
    token = _cross_book_scope.set(True)
    try:
        yield
    finally:
        _cross_book_scope.reset(token)


def utcnow() -> datetime:
    """当前 UTC 时间（aware）。"""
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    """把可能 naive 的时间当成 UTC —— 库里的列是 TIMESTAMPTZ，
    但手工塞进去的行未必带 tzinfo。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def tap_limits() -> dict:
    """下发给前端的手势阈值。"""
    return {
        "tap_count": TAP_COUNT,
        "tap_window_ms": TAP_WINDOW_MS,
        "tap_min_gap_ms": TAP_MIN_GAP_MS,
        "session_seconds": ARCHIVE_SESSION_SECONDS,
    }


# ---------------------------------------------------------------------------
# 归属判定
# ---------------------------------------------------------------------------


def attribute_move(current: Sequence[int], final: Sequence[int],
                    reported: Optional[int]) -> bool:
    """这次排序变化算不算在 ``reported`` 这本账头上。

    **为什么不能按「下标变了就算一次」来数。** 一次拖拽把第 1 本拖到第 10 本，
    被拖的那本挪了 9 格，中间 9 本各挪 1 格 —— 一次用户动作，10 本账套的
    下标全变了。按下标数，一次拖拽就把 9 本一起刷进来。

    所以只认**位移最大的那本**（相邻对调时两本并列最大，都算）：
    被拖的那本位移最大，被挤开的每本只挪一格。

    ``reported`` 是客户端报上来的「用户动的是哪一本」。服务端从置换里
    独立算一遍，只用它来**核对**，不轻信。

    判据不成立时只是不计数 —— 排序本身照常落库。
    """
    if reported is None:
        return False
    old = {book_id: i for i, book_id in enumerate(current)}
    new = {book_id: i for i, book_id in enumerate(final)}
    deltas = {
        book_id: new[book_id] - old[book_id]
        for book_id in new
        if book_id in old and new[book_id] != old[book_id]
    }
    if not deltas or reported not in deltas:
        return False
    best = max(abs(delta) for delta in deltas.values())
    return abs(deltas[reported]) == best


# ---------------------------------------------------------------------------
# 计数
# ---------------------------------------------------------------------------


def note_change(db: Session, user_id: int, book_id: int,
                now: Optional[datetime] = None) -> bool:
    """记一次排序变化。返回这本书现在是不是收起来了。

    **调用方负责 commit。** 计数与排序落库在同一个事务里 ——
    排序没存住时这一次变化就不该算数。

    **为什么锁行。** 读-改-写不锁的话，并发请求各读到同一个旧值、
    各写 ``+1``，只有最后一次生效。锁住之后每个人读到的都是上一个请求
    已经提交的值。

    ``populate_existing=True`` 是必须的：这一行在同一个 Session 里
    可能已经加载过了，ORM 默认**不会**用查询结果覆盖已加载实例的属性 ——
    不加它，``FOR UPDATE`` 只是把行锁住、拿到的却仍是陈旧旧值。
    """
    moment = now or utcnow()
    link = db.scalar(
        select(UserBook)
        .where(UserBook.user_id == user_id, UserBook.book_id == book_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None or link.archived:
        return bool(link.archived) if link is not None else False

    started = _aware(link.archive_at)
    if link.archive_hits <= 0 or started is None or \
            (moment - started).total_seconds() > ARCHIVE_WINDOW_SECONDS:
        link.archive_at = moment
        link.archive_hits = 1
    else:
        link.archive_hits += 1

    if link.archive_hits >= ARCHIVE_HIT_LIMIT:
        link.archived = True
    db.flush()
    return bool(link.archived)


# ---------------------------------------------------------------------------
# 会话
# ---------------------------------------------------------------------------


def session_until(db: Session, user_id: int) -> Optional[datetime]:
    """这个用户的会话到什么时候。"""
    value = db.scalar(select(SysUser.archive_until).where(SysUser.id == user_id))
    return _aware(value)


def session_active(db: Session, user_id: int,
                   now: Optional[datetime] = None) -> bool:
    moment = now or utcnow()
    until = session_until(db, user_id)
    return until is not None and until > moment


def open_session(db: Session, user_id: int,
                 now: Optional[datetime] = None) -> datetime:
    """开一个会话并**立刻 commit** —— 这是接口层的独立动作，
    不该跟着后面某个业务事务的回滚一起消失。"""
    moment = now or utcnow()
    until = moment + timedelta(seconds=ARCHIVE_SESSION_SECONDS)
    db.execute(
        update(SysUser).where(SysUser.id == user_id).values(archive_until=until)
    )
    db.commit()
    return until


def touch_session(db: Session, user_id: int,
                  now: Optional[datetime] = None) -> Optional[datetime]:
    """续期。**不 commit** —— 调用方决定这次刷新跟不跟别的写在一起。"""
    moment = now or utcnow()
    until = moment + timedelta(seconds=ARCHIVE_SESSION_SECONDS)
    db.execute(
        update(SysUser).where(SysUser.id == user_id).values(archive_until=until)
    )
    db.flush()
    return until


def close_session(db: Session, user_id: int) -> bool:
    """作废当前会话。返回原来是不是开着。

    **什么时候用**：用户切到了一本没收着的账 —— 回到公开账上之后，
    那边对收着的那些账的查看权就该立刻作废，不必再等它自己走完时限。
    """
    until = session_until(db, user_id)
    if until is None:
        return False
    db.execute(
        update(SysUser).where(SysUser.id == user_id).values(archive_until=None)
    )
    db.flush()
    return True


def clear_archive(db: Session, user_id: int, book_id: int) -> bool:
    """把一本账放回列表。返回原来是不是收着的。

    计数一并清零 —— 放回来之后要重新攒够次数才会再收起来，
    否则用户刚放回来就又被收走。
    """
    link = db.scalar(
        select(UserBook)
        .where(UserBook.user_id == user_id, UserBook.book_id == book_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if link is None:
        return False
    was = bool(link.archived)
    link.archived = False
    link.archive_hits = 0
    link.archive_at = None
    db.flush()
    return was


# ---------------------------------------------------------------------------
# 闸门
# ---------------------------------------------------------------------------


def can_access(db: Session, user_id: int, link: UserBook,
               now: Optional[datetime] = None) -> bool:
    """**只读判据**：这本书现在能不能看（不续期、不提交）。

    ``gate`` 会顺手续期并 ``commit()`` —— 那是 HTTP 依赖该做的事。但
    「确认提案」这类路径在**持有业务锁之后**还要再核一次归档授权，
    那时调用 ``gate`` 会隐式提交，把行锁和半个事务一起交出去。

    所以把判据单独抽出来，需要提交的那一侧继续包一层（见 ``gate``）。
    插件作用域照旧放行（归档是界面隐藏，不是数据边界）。
    """
    if not getattr(link, "archived", False):
        return True
    if _cross_book_scope.get():
        return True
    moment = now or utcnow()
    until = session_until(db, user_id)
    return until is not None and until > moment


def gate_readonly(db: Session, user_id: int, link: UserBook,
                  now: Optional[datetime] = None) -> None:
    """``gate`` 的**不提交**版本：只看当前会话，不续期。"""
    if not can_access(db, user_id, link, now):
        raise HTTPException(
            403,
            {
                "code": ARCHIVE_EXPIRED_CODE,
                "message": "会话已结束",
            },
        )


def gate(db: Session, user_id: int, link: UserBook,
         request=None) -> None:
    """这本书收着的话，会话没了就拒。

    会话还在就续期 —— 每一个指向这本书的请求都算「还在用它」。

    拒绝时回的是**机器可读**的错误码：前端要靠它认出「会话到期，
    退回公开列表」，而不是弹一条红色的「没有该账套的访问权限」。

    **跨账套作用域里不拦**（见 :func:`cross_book_scope`）：归档是界面上的隐藏，
    不是数据边界 —— 用户自己的后台流程照常读写这些账套，包括收起来的那几本。
    """
    if not getattr(link, "archived", False):
        return
    if _cross_book_scope.get():
        return
    now = utcnow()
    # 判据只有一份（``can_access``）；这里只管拒绝与续期两件事。
    gate_readonly(db, user_id, link, now)
    if request is not None and getattr(request.state, "_cwq_archive_touched", False):
        return
    touch_session(db, user_id, now)
    if request is not None:
        request.state._cwq_archive_touched = True
    db.commit()


__all__ = [
    "ARCHIVE_EXPIRED_CODE", "ARCHIVE_HIT_LIMIT", "ARCHIVE_SESSION_SECONDS",
    "ARCHIVE_WINDOW_SECONDS", "TAP_COUNT", "TAP_MIN_GAP_MS", "TAP_WINDOW_MS",
    "attribute_move", "can_access", "clear_archive", "close_session", "gate",
    "gate_readonly", "note_change", "open_session", "cross_book_scope",
    "session_active", "session_until", "tap_limits", "touch_session", "utcnow",
]
