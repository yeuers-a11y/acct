"""共享卡的宿主路由 —— 从前挂在 ``/api/plugins/com.cwq.sharedcard`` 之下。

**路径前缀变了**：插件时代是 ``/api/plugins/{插件 id}``，插件平台撤掉之后是
``/api/sharedcard``。子路径**一字未改**（``/cards/{id}/workspace`` 等）——
前端那套 ``host.api.get('/cards/3/workspace')`` 只换了个前缀就继续能用。

**与插件平台那个 Registrar 的差别只有一处**：请求体的分发。插件平台的
Registrar 顺手做了「POST 的 body 怎么按名字分发到形参」（见
``app/core/http_body.py``）—— 那一段与插件无关，宿主自己也要用，所以搬去了
公共模块，两边共用同一份实现。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.http_body import build_body_payload_wrapper
from app.models.system import SysUser
from app.sharedcard import service
from app.sharedcard.access import has_sharedcard_access

__all__ = ["router"]

#: 宿主的共享卡路由。前端打 ``/api/sharedcard/...``。
router = APIRouter(prefix="/api/sharedcard", tags=["共享卡对账"])


@router.get("/access")
def access(user: SysUser = Depends(get_current_user),
           db: Session = Depends(get_db)) -> dict:
    """这个用户有没有共享卡的授权。

    **只回答「你有没有」**：前端用它决定要不要在侧栏里摆这一项 —— 从前那是
    插件 manifest 的副作用（没授权的人压根看不到插件菜单）。

    **它不是数据边界**：没授权的人照样能调上面那 39 条路由，只是每一条都回
    404「共享卡对账不可用」。授权名单本身不给外人看。
    """
    return {"granted": has_sharedcard_access(db, user)}


class _Registrar:
    """把共享卡的路由挂到宿主 router 上。

    **为什么还要一层**：共享卡的业务代码从前是按插件 SDK 的形状写的 ——
    ``registrar.get(path, handler)``。保留这个形状，那份业务代码**一行都不用
    改**就能挂到宿主上；改的只有这一层「挂到哪、body 怎么分发」。
    """

    def __init__(self, router: APIRouter):
        self._router = router

    def get(self, path: str, endpoint):
        self.add(path, endpoint, ["GET"])

    def post(self, path: str, endpoint):
        self.add(path, endpoint, ["POST"])

    def add(self, path: str, endpoint, methods):
        self._router.add_api_route(
            path,
            build_body_payload_wrapper(endpoint, path, methods),
            methods=methods,
            name="sharedcard:%s" % path,
        )


service.register(_Registrar(router))
