"""用户看得见的提示 —— 统一留痕。

**为什么要有这个文件**：界面上的红字提示全都没有出处。
后端抛的「会计期间不存在」被前端弹成一条红字，页面上其它一切照常，
于是它既不在审计表里，也不在日志里 —— 下次再遇到只能靠回忆。

这里给**每一条**用户看得到的提示记一行，字段固定、可 grep。

**记在哪**：应用日志的 **stderr 那一路** —— 也就是
``backend/logs/api.err.log``（生产机真实路径见 ``deploy/tuning.md`` 十二节），
**不记审计表**。
审计表答的是「谁改了什么」；提示答的是「系统当时说了什么」。
混在一起，审计表会被提示淹没 —— 而日志有轮转，正适合「事后查」这种用途。

**行长什么样**::

    2026-11-24 09:31:02,884 WARNING [cwq] 用户提示 类型=接口拒绝 来源=后端
    请求号=3f2a 场景=GET /api/reports/7/render 用户=huang(3)
    说明="会计期间不存在"

生产上查（真实路径见 ``deploy/tuning.md`` 十二节）::

    grep "用户提示" /www/wwwroot/acct.xins.live/backend/logs/api.err.log

**三样东西必须齐**（用户提的要求）：时间、情景、什么情况下触发的。
时间由日志格式的 ``%(asctime)s`` 给；情景是「哪个接口 / 哪个页面 + 谁 + 哪本账」；
触发条件是「说明」那句用户看得到的话，外加调用方补的 ``触发=``。
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("cwq")

#: 日志里的固定标记。生产上 grep 它就能把所有「用户看到的提示」捞出来。
TAG = "用户提示"

#: 单条说明的最长字数。超过就截断 —— 日志是给人读的，不是数据库。
MAX_DETAIL = 300


def _quote(value: Any) -> str:
    """把值写成一行日志里的一个字段。

    带空格或引号的值要加引号，否则一行日志会被切得看不出字段边界
    （``说明=会计 期间不存在`` 到底是两句还是一句）。
    """
    text = str(value)
    if text == "":
        return '""'
    if any(ch in text for ch in ' \t"'):
        return '"' + text.replace('"', "'") + '"'
    return text


def format_detail(detail: Any) -> str:
    """把接口的 ``detail`` 压成一句人能读的话。

    后端的 ``detail`` 有三种形态（见 ``frontend/src/utils/errorText.js``）：
    纯字符串、结构化 ``{code, message}``、FastAPI 的 422 数组
    ``[{loc, msg}]``。日志里要的是**用户当时看到的那句话**，
    所以结构化取 ``message``、数组把每条的 ``msg`` 连起来。
    """
    if detail is None:
        return ""
    if isinstance(detail, str):
        return detail
    if isinstance(detail, dict):
        for key in ("message", "msg", "detail", "code"):
            value = detail.get(key)
            if isinstance(value, str) and value:
                return value
        return str(detail)
    if isinstance(detail, (list, tuple)):
        parts = []
        for item in detail:
            if isinstance(item, dict):
                msg = item.get("msg") or item.get("message")
                if msg:
                    parts.append(str(msg))
            elif item:
                parts.append(str(item))
        return "；".join(parts)
    return str(detail)


def _actor(request: Any) -> tuple[str, str]:
    """(显示名, id)。取不到就空着 —— 匿名请求（登录失败）本来就没有。"""
    if request is None:
        return "", ""
    state = getattr(request, "state", None)
    payload = getattr(state, "auth_payload", None) if state is not None else None
    if not isinstance(payload, dict):
        return "", ""
    username = str(payload.get("username") or "")
    sub = str(payload.get("sub") or "")
    if not username and not sub:
        return "", ""
    return username, sub


def log_notice(*, kind: str, detail: Any, source: str,
               request: Any = None, scene: str = "", book: Any = None,
               user: str = "", ip: str = "", trigger: str = "") -> None:
    """记一条「用户看到了这句提示」。

    :param kind: 分类（``接口拒绝`` / ``参数不合规`` / ``前端提示`` …）。
    :param detail: 用户看到的那句话（字符串、结构化 detail、422 数组都行）。
    :param source: ``后端`` 或 ``前端`` —— 用来一眼分辨这条是谁说的。
    :param request: 有就带上请求号、方法、路径、用户；没有（前端上报）就只带别的。
    :param scene: 情景。接口来的用「方法 路径」，前端来的用页面路由。
    :param book: 涉及的账套号（知道就填）。
    :param user: 触发的人（前端上报时用；不给就从 request 里取）。
    :param ip: 客户端地址（前端上报且没登录时用）。
    :param trigger: 触发条件的一句话（不知道就留空，说明里通常已经够了）。
    """
    text = format_detail(detail)
    if len(text) > MAX_DETAIL:
        text = text[:MAX_DETAIL] + "…"

    parts: list[str] = [TAG, f"类型={_quote(kind)}", f"来源={_quote(source)}"]

    if request is not None:
        state = getattr(request, "state", None)
        rid = getattr(state, "request_id", "-") if state is not None else "-"
        parts.append(f"请求号={_quote(rid)}")
        # 情景：前端上报时给的是**页面路由**，比「POST /api/warnings」有用得多，
        # 所以页面给了就不再用请求路径顶掉它。
        if not scene:
            method = getattr(request, "method", "")
            path = ""
            try:
                path = request.url.path
            except Exception:  # noqa: BLE001 —— 取路径失败不该让日志本身失败
                path = ""
            if method or path:
                parts.append(f"场景={_quote(f'{method} {path}'.strip())}")
        if not user:
            username, uid = _actor(request)
            user = username + "(" + uid + ")" if uid else username

    if user:
        parts.append(f"用户={_quote(user)}")
    if ip:
        parts.append(f"来源地址={_quote(ip)}")
    if scene:
        parts.append(f"页面={_quote(scene)}")
    if book not in (None, "", 0, "0"):
        parts.append(f"账套={_quote(book)}")
    if text:
        parts.append(f"说明={_quote(text)}")
    if trigger:
        parts.append(f"触发={_quote(trigger)}")

    log.warning(" ".join(parts))


def log_notice_safe(*args, **kwargs) -> None:
    """写日志失败绝不能把主流程带挂。

    日志是**观测组件**：写不进去的时候，恰恰是系统最不对劲的时候，
    那时更不能让它变成第二个故障源。所以整段包起来。
    """
    try:
        log_notice(*args, **kwargs)
    except Exception:  # noqa: BLE001
        try:
            log.exception("用户提示留痕失败（已忽略，不影响主流程）")
        except Exception:  # noqa: BLE001
            pass
