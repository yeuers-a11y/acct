"""周期记账的宿主路由 —— 从前挂在 ``/api/plugins/com.cwq.periodic`` 之下。

**路径前缀变了**：插件时代是 ``/api/plugins/{插件 id}``，平台撤掉之后是
``/api/periodic``。子路径**一字未改**（``/rules``、``/run``、``/amort/run`` …）
—— 前端换了个前缀就继续能用。

**与插件平台那个 Registrar 的差别只有一处**：请求体的分发。插件平台的
Registrar 顺手做了「POST 的 body 怎么按名字分发到形参」
（``app/core/http_body.py``）—— 那段与插件无关，宿主自己也要用，两边共用。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import get_current_user
from app.core.http_body import build_body_payload_wrapper
from app.models.system import SysUser
from app.periodic import service
from app.periodic.access import has_periodic_access
from app.periodic.ctx import Ctx, ctx_dep

__all__ = ["router"]

router = APIRouter(prefix="/api/periodic", tags=["周期记账"])


@router.get("/access")
def access(user: SysUser = Depends(get_current_user),
           db: Session = Depends(get_db)) -> dict:
    """这个用户有没有周期记账的授权 —— 前端用它决定要不要摆侧栏那一项。

    **它不是数据边界**：没授权的人照样能调下面的路由，只是每一条都回 404
    「周期记账不可用」。授权名单本身不给外人看。
    """
    return {"granted": has_periodic_access(db, user)}


@router.get("/books")
def books(ctx: Ctx = Depends(ctx_dep)) -> list[dict]:
    """这个用户能看到的账套（带 ``can_write``）—— 页面顶部那个账套下拉用它。

    从前这是插件宿主服务 ``host.services.books()``；内化之后由宿主自己的路由
    提供，判据与 ``ctx.book_list()`` 同一份（账套权限，不是周期记账授权）。
    """
    return ctx.book_list()


class _Registrar:
    """把周期记账的路由挂到宿主 router 上（保留插件 SDK 的注册形状）。"""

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
            name="periodic:%s" % path,
        )


service.register(_Registrar(router))
