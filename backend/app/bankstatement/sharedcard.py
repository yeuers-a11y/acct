"""流水对账与「共享卡对账」插件之间的那一座桥。

**为什么要有**：同一个银行账户在两本账里记成两个科目（A 账 100201、
B 账 100203），它们其实是**同一张卡**。卡只有一份对账单 —— 在流水对账页
传过一次之后，B 账套那一页和那张卡都不该再传第二遍。

所以这里只做三件事，全部交给插件自己判权限：

* 查「这个科目登记在哪张卡上」（``/cards`` 里的 ``members``）；
* 把已解析过的对账单原件**登记到那张卡**（``/cards/{id}/statements``）；
* 列出某本账在用的卡对账单，供流水对账页引用（``/cards/{id}/statements``）。

**插件没装 / 没启用 / 没授权都不算错**：这个功能是插件提供的，缺了就退回
「一本账一条线」的老行为 —— 查卡返回 ``None``，登记返回 ``None``。
"""
from __future__ import annotations

from typing import Any, Optional
from uuid import uuid4

from app.plugins.call import call_plugin_route, call_plugin_write

#: 共享卡对账插件的 id。与 MCP 那一组工具同一个常量值 —— 插件 id 由插件
#: 自己声明，两边各写一份会漂，所以这里也照抄 MCP 的那一个。
PLUGIN_ID = "com.cwq.sharedcard"


def _cards(user_id: int) -> list[dict[str, Any]]:
    payload = call_plugin_route(PLUGIN_ID, "/cards", user_id=user_id)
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
    """这张卡已有的对账单清单（跨账套，插件按用户可访问的账套过滤）。"""
    payload = call_plugin_route(PLUGIN_ID, f"/cards/{int(card_id)}/statements",
                               user_id=user_id)
    return list(payload.get("statements") or [])


def overlapping_statement(user_id: int, card_id: int,
                          period_start, period_end) -> Optional[dict[str, Any]]:
    """这张卡在这一期（或与之重叠的期间）已有的那份对账单。"""
    if period_start is None or period_end is None:
        return None
    for item in card_statements(user_id, card_id):
        try:
            start = _as_date(item.get("period_start"))
            end = _as_date(item.get("period_end"))
        except ValueError:
            continue
        if start is None or end is None:
            continue
        if start <= period_end and period_start <= end:
            return item
    return None


def _as_date(value):
    from datetime import date

    text = (value or "").strip()[:10]
    if not text:
        return None
    return date.fromisoformat(text)


def register_statement(user_id: int, card_id: int, *, book_id: int,
                       filename: str, data: bytes,
                       request_id: str = "-") -> dict[str, Any]:
    """把一份原件登记到这张卡上（解析与落库都交给插件，口径仍是宿主那一份）。"""
    boundary = uuid4().hex
    chunk = [f"--{boundary}\r\n".encode()]
    chunk.append(
        f'Content-Disposition: form-data; name="book_id"\r\n\r\n{int(book_id)}\r\n'.encode())
    chunk.append(f"--{boundary}\r\n".encode())
    chunk.append(
        (f'Content-Disposition: form-data; name="files"; filename="{_quote(filename)}"\r\n'
         "Content-Type: application/octet-stream\r\n\r\n").encode("utf-8"))
    chunk.append(data)
    chunk.append(f"\r\n--{boundary}--\r\n".encode())
    return call_plugin_write(
        PLUGIN_ID, f"/cards/{int(card_id)}/statements", user_id=user_id,
        body=b"".join(chunk),
        content_type=f"multipart/form-data; boundary={boundary}",
        request_id=request_id)


def _quote(filename: str) -> str:
    """multipart 的 filename 只用 ASCII 安全字符 —— 中文名由插件自己的库再处理。"""
    return (filename or "statement").replace('"', "").replace("\r", "").replace("\n", "")


__all__ = ["PLUGIN_ID", "card_for_subject", "card_statements", "cards_of_book",
           "overlapping_statement", "register_statement"]
