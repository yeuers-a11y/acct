"""宿主代用户调用插件的**只读**路由。

为什么要有这一层
----------------
MCP 这条线上，agent 要读的东西有一部分是**插件算出来的**，不是宿主自己的表：
共享卡的两条资金线（银行侧连续流水、账面侧逐笔台账）是插件的产物，口径
只有插件里那一份。宿主再实现一遍就是**第二份口径** —— 两份口径迟早漂，
而漂了以后没人说得清该信哪一份。

所以这里做的是「**换一条路进插件**」，不是「在宿主里再算一遍」：

* **身份是真的**：调用者是一个**用户 id**，插件的每一条路由都在**那个用户**
  的身份下跑（``current_principal``），于是插件自己的权限判断一条不少地
  生效 —— 账套授权、共享卡归属，都是插件那边判的。宿主不替插件放宽任何
  一条，也不替插件多加一条。
* **隔离档位不变**：进程内档直接跑本进程里的处理器，worker 档走 IPC 转发，
  两条路对调用方是同一个形状。宿主不需要知道插件跑在哪。
* **只读**：只放行 GET。写操作留在插件自己的路由里、由浏览器那条路走 ——
  MCP 那一侧是只读接口，不因为多了一个调用方就多出写能力。

**为什么不经 HTTP 自调**：插件的路由挂在 ``/api/plugins/{id}/...``，而那道
网关的鉴权读的是 **Authorization 头里的应用令牌**。MCP 令牌不是应用令牌，
让它去换一张应用令牌等于给只读接口开一把万能钥匙。这里直接落到网关
**后面**那一层：身份由宿主按 MCP 已经验过的主体来定，不重新发令牌。
"""
from __future__ import annotations

import asyncio
import json
import logging
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import Any, Optional
from urllib.parse import urlencode


from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from packaging.version import InvalidVersion, Version

from app.plugins.errors import PluginError
from app.plugins.public_api import current_principal, current_request_id, principal_scope

log = logging.getLogger("cwq")

#: 一次插件只读调用的超时（秒）。
#:
#: **为什么要有**：插件的路由可能很重（共享卡那条工作台一次要读十几本账），
#: 而 MCP 的调用方是外部 agent —— 它不按就会一直占着宿主的一条工作线程。
#: 超时后这次调用算失败，不留半截状态（只读路由没有状态可留）。
DEFAULT_TIMEOUT = 60.0

#: 宿主事件循环的登记处。由 :func:`app.plugins.loader.startup` 在 lifespan 里
#: 填上 —— 那时正跑在事件循环里。
_loop: Optional[asyncio.AbstractEventLoop] = None


def set_event_loop(loop: Optional[asyncio.AbstractEventLoop]) -> None:
    """登记本进程的事件循环。"""
    global _loop
    _loop = loop


def current_event_loop() -> Optional[asyncio.AbstractEventLoop]:
    """本进程的事件循环（没登记就是 None）。"""
    return _loop


def _runtime():
    """插件运行时（没起就是 None）。"""
    from app.plugins.hooks import current_runtime

    return current_runtime()


def _scope(path: str, params: Optional[dict]) -> dict:
    """造一条最小的 ASGI scope —— **GET，没有请求体**。"""
    query = urlencode({k: v for k, v in (params or {}).items() if v is not None})
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": query.encode("utf-8"),
        "root_path": "",
        "headers": [(b"host", b"localhost"), (b"accept", b"application/json")],
        "client": ("127.0.0.1", 0),
        "server": ("localhost", 80),
        "state": {},
    }


def plugin_path(plugin_id: str, route: str) -> str:
    """插件路由的**完整**路径。

    插件的路由挂在 ``/api/plugins/{插件 id}`` 之下（见 ``loader.Registrar.add``），
    那是宿主定的形状 —— 调用方只给插件自己那段（``/cards/3/fund-line``），
    别让它自己拼前缀。
    """
    if not route.startswith("/"):
        route = "/" + route
    return "/api/plugins/" + plugin_id + route


async def _invoke(plugin_id: str, path: str, *, user_id: int,
                  params: Optional[dict], request_id: str) -> dict:
    """在插件的处理器上跑一次 GET，把 JSON 收回来。

    **身份是这里唯一的关键**：`current_principal` 设成
    ``(插件 id, 用户 id, 代次)``，插件的每一条能力调用都会用这个身份去解析
    调用者 —— 解析出来的就是**那个用户**，插件拿到的账套范围、共享卡归属
    都是按他判的。
    """
    runtime = _runtime()
    if runtime is None:
        raise PluginError("PLUGIN_UNAVAILABLE", "插件平台尚未就绪", 503)
    handler = runtime.handlers.get(plugin_id)
    if handler is None:
        raise PluginError("PLUGIN_UNAVAILABLE", "插件尚未就绪，请联系管理员", 503)

    scope = _scope(path, params)
    body = bytearray()
    status = 500
    delivered = False

    async def receive():
        # GET 没有请求体：第一次给一个空的消息，之后报断开。
        # 处理器不会去读它，但 Starlette 的中间件可能会问「连接还在吗」。
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status
        if message["type"] == "http.response.start":
            status = int(message.get("status") or 500)
        elif message["type"] == "http.response.body":
            body.extend(message.get("body") or b"")

    token = current_principal.set((plugin_id, int(user_id), runtime.generation))
    request_token = current_request_id.set(request_id)
    try:
        try:
            with principal_scope():
                await handler(scope, receive, send)
        except HTTPException as exc:
            # **与网关同一套错误形状**（``loader.PluginGateway`` 做的正是这件事）：
            # 插件自己抛的 ``HTTPException`` 变成一份 ``{"detail": ...}`` 的 JSON
            # 响应，而不是穿出宿主。
            #
            # 为什么必须补：这条调用路径**不进网关**（它不是一次 HTTP 请求），
            # 而网关正是那个把插件的错误翻成响应的地方。不补的话，插件那句
            # 「这张共享卡不存在，或不属于你」会以**异常**的形式抛出来 ——
            # 到了 agent 那里就成了「服务内部错误」之类的话，插件自己写的
            # 业务提示白写了。
            status = int(exc.status_code or 500)
            body.extend(json.dumps({"detail": exc.detail},
                                   ensure_ascii=False, default=str).encode("utf-8"))
        except RequestValidationError as exc:
            # 入参不合法（网关也是这么翻的，见 ``loader.PluginGateway``）。
            status = 422
            body.extend(json.dumps({"detail": exc.errors()},
                                   ensure_ascii=False, default=str).encode("utf-8"))
    finally:
        current_principal.reset(token)
        current_request_id.reset(request_token)

    text = bytes(body).decode("utf-8", "replace")
    if status >= 400:
        raise _plugin_failure(status, text)
    if not text:
        return {}
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise PluginError("PLUGIN_BAD_RESPONSE", "插件返回了无法解析的内容", 502) from exc
    if not isinstance(payload, dict):
        raise PluginError("PLUGIN_BAD_RESPONSE", "插件返回的内容形状不对", 502)
    return payload


def _plugin_failure(status: int, text: str) -> PluginError:
    """把插件的失败翻成宿主这边的错误 —— **保留它自己的话**。

    插件抛的 ``HTTPException`` 的 detail 是 ``{"code": ..., "message": ...}``
    （见 ``app.plugins.errors``）。那句话是写给**用户**看的（插件自己写的
    业务提示），换掉它就等于把「为什么不行」这条信息丢了。
    """
    detail: Any = None
    try:
        payload = json.loads(text) if text else {}
        detail = payload.get("detail") if isinstance(payload, dict) else None
    except ValueError:
        detail = None
    if isinstance(detail, dict):
        code = str(detail.get("code") or "PLUGIN_ERROR")
        message = str(detail.get("message") or "插件操作失败")
        return PluginError(code, message, status)
    if isinstance(detail, str):
        return PluginError("PLUGIN_ERROR", detail, status)
    return PluginError("PLUGIN_ERROR", "插件操作失败", status)


def _require_access(plugin_id: str, user_id: int,
                    *, minimum_version: Optional[str] = None) -> None:
    """这个用户能不能用这个插件 —— **网关那道闸，在这里补上**。

    **为什么不能省**：插件路由挂在一个网关后面（``loader.PluginGateway``），
    网关先验令牌与插件授权，再把身份交给插件。而这条调用路径**不进网关**
    （它不是一次 HTTP 请求），于是网关的判据要在这里原样再做一遍 ——
    否则「有 MCP 令牌」就等于「能用插件」，插件的授权模型就漏了一个口子。

    判据与网关**逐字同一份**（``app.plugins.access.require_plugin_access``），
    不另写一套：两份判据迟早漂，漂了以后没人说得清哪个才是真的。
    """
    from fastapi import HTTPException

    from app.core.db import SessionLocal
    from app.models.system import SysUser
    from app.plugins.access import require_plugin_access

    runtime = _runtime()
    with SessionLocal() as db:
        user = db.get(SysUser, user_id)
        if user is None:
            raise PluginError("PLUGIN_NOT_FOUND_OR_UNAVAILABLE", "用户不存在", 404)
        try:
            plugin = require_plugin_access(
                db, plugin_id, user,
                generation=runtime.generation if runtime else None)
            if minimum_version is not None:
                try:
                    installed = Version(plugin.version)
                    required = Version(minimum_version)
                except InvalidVersion as exc:
                    raise PluginError(
                        "PLUGIN_CAPABILITY_UNAVAILABLE",
                        "插件版本信息无效，请联系管理员",
                        503,
                    ) from exc
                if installed < required:
                    raise PluginError(
                        "PLUGIN_CAPABILITY_UNAVAILABLE",
                        f"当前插件版本不支持这项能力，请升级到 {required} 或更高版本",
                        503,
                    )
        except HTTPException as exc:
            detail = exc.detail if isinstance(exc.detail, dict) else {}
            raise PluginError(str(detail.get("code") or "PLUGIN_NOT_FOUND_OR_UNAVAILABLE"),
                              str(detail.get("message") or "插件不存在或不可用"),
                              exc.status_code) from exc


def call_plugin_route(plugin_id: str, route: str, *, user_id: int,
                      params: Optional[dict] = None,
                      request_id: str = "-",
                      timeout: float = DEFAULT_TIMEOUT,
                      minimum_version: Optional[str] = None) -> dict:
    """同步调用插件的一条只读路由。

    ``route`` 是**插件自己那段**路径（``/cards/3/fund-line``），完整前缀由
    宿主拼（:func:`plugin_path`）—— 调用方不该自己知道那个约定。

    **为什么要同步**：MCP 的工具函数是同步的（SDK 在工作线程里跑它们），
    而插件的处理器是 ASGI 应用、只能 await。这里的桥是「把协程送回事件
    循环去跑，然后在这儿等它回来」—— 等的时候这条工作线程被占着，与
    插件自己那条 HTTP 路由在 FastAPI 的线程池里跑是同一件事。

    * 有应用事件循环且它正在跑（生产）⇒ 送回那个循环执行；
    * 没有（测试直接调工具、宿主没起 MCP）⇒ 在当前线程短暂运行自己的循环；
      **不碰调用方的循环**（调用方可能正跑在某个循环里，阻塞它就是死锁）。
    """
    _require_access(plugin_id, user_id, minimum_version=minimum_version)
    path = plugin_path(plugin_id, route)

    async def invoke_with_timeout():
        try:
            return await asyncio.wait_for(
                _invoke(plugin_id, path, user_id=user_id,
                        params=params, request_id=request_id),
                timeout,
            )
        except asyncio.TimeoutError as exc:
            raise PluginError("PLUGIN_TIMEOUT", "插件调用超时，请稍后重试", 504) from exc

    loop = current_event_loop()
    if loop is None or not loop.is_running():
        return asyncio.run(invoke_with_timeout())
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        raise PluginError("PLUGIN_CALL_CONTEXT_INVALID",
                          "插件同步调用不能直接运行在宿主事件循环线程", 500)

    future = asyncio.run_coroutine_threadsafe(invoke_with_timeout(), loop)
    try:
        return future.result(timeout + 0.1)
    except FutureTimeoutError as exc:
        future.cancel()
        raise PluginError("PLUGIN_TIMEOUT", "插件调用超时，请稍后重试", 504) from exc


__all__ = ["DEFAULT_TIMEOUT", "call_plugin_route", "current_event_loop",
           "plugin_path", "set_event_loop"]
