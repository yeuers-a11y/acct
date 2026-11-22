"""「拓展功能」的可见性：管理员逐个点名，没点名的人连接口都打不开。

**判据不是这份管理接口，而是模块自己那张授权表**（``sharedcard_access`` /
``periodic_access``）：插件时代就是管理员逐个授权，平台撤掉之后语义不变。
这里要钉住的是三件事：
  1. 默认谁都没有 —— 装上/升级不会顺手把权限发出去；
  2. 点名之后用户那边真的看得见（``/access`` 判据翻转、菜单就用它）；
  3. 收回之后接口回到 404，且每一次变更都在审计里留了痕。
"""
from __future__ import annotations

from sqlalchemy import select

from app.models import AuditLog


def _extensions_of(client, auth, user_id: int) -> dict:
    users = client.get("/api/system/users", headers=auth).json()
    return next(u["extensions"] for u in users if u["id"] == user_id)


def _set(client, auth, user_id: int, **features):
    return client.put(f"/api/system/users/{user_id}/extensions", headers=auth,
                      json={"sharedcard": False, "periodic": False, **features})


def test_默认两项都没授权(client, auth, plain_user):
    assert _extensions_of(client, auth, plain_user.id) == {
        "sharedcard": False, "periodic": False}


def test_点名后用户看得见_收回后接口回到404(client, db, auth, plain_auth, plain_user):
    r = _set(client, auth, plain_user.id, sharedcard=True, periodic=True)
    assert r.status_code == 200, r.text
    assert r.json() == {"sharedcard": True, "periodic": True}
    assert _extensions_of(client, auth, plain_user.id) == {
        "sharedcard": True, "periodic": True}
    # 用户自己那边：菜单可见性用的就是这个判据
    assert client.get("/api/sharedcard/access", headers=plain_auth).json()["granted"] is True
    assert client.get("/api/periodic/access", headers=plain_auth).json()["granted"] is True

    r = _set(client, auth, plain_user.id)
    assert r.status_code == 200
    assert client.get("/api/sharedcard/access", headers=plain_auth).json()["granted"] is False
    assert client.get("/api/periodic/access", headers=plain_auth).json()["granted"] is False
    assert client.get("/api/sharedcard/cards", headers=plain_auth).status_code == 404
    assert client.get("/api/periodic/books", headers=plain_auth).status_code == 404

    # **收回后再勾上**：走的是 grant_* 里「行已存在」那条分支（撤销过的行
    # 不删，重新授权要清 revoked_at 并重写 granted_at）—— 最自然的用户动作，
    # 也曾经在这里 500 过（``db.func`` 不是 Session 的属性）。
    r = _set(client, auth, plain_user.id, sharedcard=True)
    assert r.status_code == 200
    assert client.get("/api/sharedcard/access", headers=plain_auth).json()["granted"] is True
    assert client.get("/api/sharedcard/cards", headers=plain_auth).status_code == 200
    assert _set(client, auth, plain_user.id).status_code == 200

    db.expire_all()
    rows = db.scalars(select(AuditLog).where(
        AuditLog.action == "UPDATE_EXTENSION_ACCESS",
        AuditLog.entity_id.in_([f"{plain_user.id}:sharedcard", f"{plain_user.id}:periodic"]),
    )).all()
    # 共享卡 一授一收一再授一收 = 4，周期记账 一授一收 = 2
    assert len(rows) == 6, [r.detail for r in rows]
    assert any("授予" in r.detail and "共享卡对账" in r.detail for r in rows)
    assert any("收回" in r.detail and "周期记账" in r.detail for r in rows)


def test_普通用户改不了(client, plain_auth, plain_user):
    r = _set(client, plain_auth, plain_user.id, sharedcard=True)
    assert r.status_code == 403


def test_字符串false不会把权限打开(client, auth, plain_user):
    r = client.put(f"/api/system/users/{plain_user.id}/extensions", headers=auth,
                   json={"sharedcard": "false"})
    assert r.status_code == 422
    assert _extensions_of(client, auth, plain_user.id)["sharedcard"] is False
