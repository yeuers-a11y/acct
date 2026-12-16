"""流水对账页与共享卡之间的那一座桥。

**同一个银行账户在两本账里记成两个科目**（A 账 100201、B 账 100203），它们
其实是**同一张卡**。卡只有一份对账单 —— 在流水对账页传过一次之后，B 账套
那一页和那张卡都不该再传第二遍。

所以这里只做三件事，全部交给共享卡自己判权限：

* 查「这个科目登记在哪张卡上」（``/cards`` 里的 ``members``）；
* 把已解析过的对账单原件**登记到那张卡**（``/cards/{id}/statements``）；
* 列出某本账在用的卡对账单，供流水对账页引用（``/cards/{id}/statements``）。

**共享卡不可用也不算错**：这个功能是共享卡提供的，缺了就退回「一本账一条
线」的老行为 —— 查卡返回 ``None``，登记返回 ``None``。

**它从前是「宿主代调插件」**（``app.plugins.call.call_plugin_route``）：宿主
在进程内调插件的路由，插件在**插件 ctx** 下算一遍，答案再序列化回来。共享卡
内化进宿主之后那条路没有了 —— 这里直接调 ``app.sharedcard.service`` 里的
函数，**同一份口径、同一套权限判据**，少一遍准入、少一遍序列化。
"""
from __future__ import annotations

import io
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from fastapi import HTTPException
from starlette.datastructures import Headers, UploadFile

from app.core.db import SessionLocal
from app.models.system import SysUser
from app.sharedcard import service
from app.sharedcard.access import require_sharedcard_access
from app.sharedcard.ctx import Ctx


@contextmanager
def _ctx(user_id: int, *, db=None, user: Optional[SysUser] = None) -> Iterator[Ctx]:
    """给一个用户造一份上下文。

    **会话自己开**：这个桥被流水对账页调用，而那里的请求会话正忙着别的事 ——
    这里读的是**卡自己的表**，与那次请求的事务无关。
    """
    owns_session = db is None
    session = SessionLocal() if owns_session else db
    try:
        current_user = user if user is not None else session.get(SysUser, int(user_id))
        if current_user is None or not current_user.active:
            raise HTTPException(404, "共享卡对账不可用")
        require_sharedcard_access(session, current_user)
        # 与 REST 的 ``ctx_dep`` 同一个事务口径：一次调用的多条写入要在
        # 同一个事务里提交，``_lock_card`` 的咨询锁才会一直持有到落库完成。
        # 用默认的 autocommit=True 时，对账单行先提交并释放卡锁，随后流水
        # 写失败会留下“有对账单记录、原件已删、没有流水”的半批数据。
        ctx = Ctx(session, current_user, autocommit=False)
        try:
            yield ctx
        except Exception:
            if owns_session:
                ctx.rollback()
            raise
        else:
            if owns_session:
                ctx.commit()
    finally:
        if owns_session:
            session.close()


def _cards(user_id: int) -> list[dict[str, Any]]:
    with _ctx(user_id) as ctx:
        payload = service.list_cards(ctx)
    return list(payload.get("cards") or [])


def cards_of_book(user_id: int, book_id: int) -> list[dict[str, Any]]:
    """这本账在用、且**本账**登记为成员的那些卡。"""
    out = []
    for card in _cards(user_id):
        members = [m for m in (card.get("members") or [])
                   if int(m.get("book_id") or 0) == int(book_id)
                   and m.get("enabled", True)]
        if members:
            out.append(dict(card, members=members))
    return out


def card_for_subject(user_id: int, book_id: int,
                     subject_code: str) -> Optional[dict[str, Any]]:
    """这个科目登记在哪张卡上（没登记就是 ``None``）。

    一个科目正常只挂一张卡；真挂了多张时取第一张 —— 归属本身就是用户自己
    声明的，宿主不替他在两张卡之间猜。
    """
    code = (subject_code or "").strip()
    if not code:
        return None
    for card in cards_of_book(user_id, book_id):
        if any((m.get("subject_code") or "").strip() == code
               for m in card.get("members") or []):
            return card
    return None


def card_statements(user_id: int, card_id: int) -> list[dict[str, Any]]:
    """这张卡已有的对账单清单（跨账套，按用户可访问的账套过滤）。"""
    with _ctx(user_id) as ctx:
        payload = service.list_statements(card_id, ctx)
    return list(payload.get("statements") or [])


def cards_in_book_with_statements(
    user_id: int,
    book_id: int,
    *,
    db=None,
    user: Optional[SysUser] = None,
) -> dict[str, Any]:
    """在指定会话快照内一次取齐某本账的共享卡与全部对账单。"""
    with _ctx(user_id, db=db, user=user) as ctx:
        return service.cards_for_book_with_statements(int(book_id), ctx)


def register_statement(user_id: int, card_id: int, *, book_id: int,
                       filename: str, data: bytes,
                       request_id: str = "-") -> dict[str, Any]:
    """把一份原件登记到这张卡上（解析与落库都走共享卡那一条路，口径仍是
    宿主那一份）。"""
    upload = UploadFile(
        io.BytesIO(data), filename=filename, size=len(data),
        headers=Headers({"content-type": "application/octet-stream"}))
    with _ctx(user_id) as ctx:
        return service.upload_statement(card_id, files=[upload],
                                        book_id=book_id, ctx=ctx)


__all__ = ["card_for_subject", "card_statements", "cards_in_book_with_statements",
           "cards_of_book", "register_statement"]
