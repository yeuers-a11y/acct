"""F43 · 共享卡对账单的原件只增不减。

宿主补一条 ``statement:delete`` 能力（**只认** ``shared/<uuid>.<ext>`` 那个
形状，且要校验账套访问权），插件在重新解析/删除时回收自己落下的原件。

**纯函数用例直接跑**；带 DB 的端到端用例在最终串行收口的隔离库中真实执行。
"""
from __future__ import annotations

import importlib.util
import pathlib

import pytest
from fastapi import HTTPException

from app.plugins import public_api
from tests.plugin_fixtures import plugin_env  # noqa: F401  （插件夹具不是 conftest）

REPO = pathlib.Path(__file__).resolve().parents[2]
PLUGIN_ENTRY = REPO / "plugins" / "com.cwq.sharedcard" / "backend" / "main.py"

#: 本阶段禁跑数据库用例（F43 的端到端回归留给最终串行收口）。
#: 一条合法的 shared/ 原件路径（uuid + 扩展名）。
GOOD_PATH = "shared/0123456789abcdef0123456789abcdef.xlsx"


def _ctx(permissions=("statement:delete",)):
    manifest = {"id": "com.test.delete", "permissions": list(permissions), "tables": []}
    return public_api.context_for(manifest, plugin=True)


def _plugin_module():
    spec = importlib.util.spec_from_file_location("sharedcard_backend", PLUGIN_ENTRY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- 宿主侧：路径形状


def test_只认shared下的uuid文件():
    ctx = _ctx()
    for bad in ["", "shared/../secrets.txt", "shared/not-a-uuid.xlsx",
                "shared/0123456789abcdef0123456789abcdef.exe",
                "1/0123456789abcdef0123456789abcdef.xlsx",
                "shared/a/b/0123456789abcdef0123456789abcdef.xlsx"]:
        with pytest.raises(HTTPException) as exc:
            ctx.statement.delete(bad, book_id=1)
        assert exc.value.status_code == 400, bad


def test_路径不是字符串_也拒():
    ctx = _ctx()
    for bad in [None, 123, ["shared/x.xlsx"]]:
        with pytest.raises(HTTPException) as exc:
            ctx.statement.delete(bad, book_id=1)
        assert exc.value.status_code == 400, bad


def test_必须点名一本账套():
    ctx = _ctx()
    for bad in [None, "1", 1.0]:
        with pytest.raises(HTTPException) as exc:
            ctx.statement.delete(GOOD_PATH, book_id=bad)
        assert exc.value.status_code == 400, bad


def test_没有statement_delete权限_这条能力不挂出来():
    ctx = _ctx(permissions=("statement:parse",))
    assert not hasattr(ctx.statement, "delete"), \
        "没有 statement:delete 权限却挂出了删除能力"


# --------------------------------------------------------------------------- 插件侧：只删自己记着的路径


class _Statement:
    def __init__(self, boom=None):
        self.calls = []
        self.boom = boom

    def delete(self, path, book_id=None):
        self.calls.append((path, book_id))
        if self.boom is not None:
            raise self.boom


class _Ctx:
    def __init__(self, statement=None):
        self.statement = statement
        self.audits = []

    def audit_write(self, action, **kwargs):
        self.audits.append(action)


def test_只删shared开头的路径():
    module = _plugin_module()
    ctx = _Ctx(statement=_Statement())
    assert module._delete_original(ctx, "1/某账套/x.xlsx", 7) is False
    assert ctx.statement.calls == [], ctx.statement.calls


def test_删的时候带上账套():
    module = _plugin_module()
    ctx = _Ctx(statement=_Statement())
    assert module._delete_original(ctx, GOOD_PATH, 7) is True
    assert ctx.statement.calls == [(GOOD_PATH, 7)], ctx.statement.calls


def test_老宿主没有这条能力_保留文件不报错():
    """老宿主没有 ``statement.delete`` 时保留原件 —— 静默删掉台账之外的东西更糟。"""
    module = _plugin_module()
    ctx = _Ctx(statement=None)
    assert module._delete_original(ctx, GOOD_PATH, 7) is False


def test_删失败只记审计_不让已经做完的事回滚():
    module = _plugin_module()
    ctx = _Ctx(statement=_Statement(boom=HTTPException(400, "不能删除")))
    assert module._delete_original(ctx, GOOD_PATH, 7) is False
    assert ctx.audits == ["statement_original_cleanup_failed"], ctx.audits


# --------------------------------------------------------------------------- 端到端（本阶段不跑）


def test_插件通过网关删掉自己落下的原件(client, auth, plain_auth, plain_user, db, book,
                                     plugin_env):
    """能力挂在插件面上：路径形状与账套归属都在能力内部校验。"""
    from app.bankstatement import storage as bs_storage
    from app.models.system import UserBook

    build, restart = plugin_env
    pid = "com.test.stmtdelete"
    code = ("def register(registrar, ctx):\n"
            "    def rm(book_id: int, payload: dict):\n"
            "        return ctx.statement.delete(payload['path'], book_id=book_id)\n"
            "    registrar.post('/rm', rm)\n")
    raw, manifest, _, _ = build(
        plugin_id=pid,
        files={"backend/main.py": code.encode(),
               "frontend/index.js": b"export default host => ({render: () => host.h('div')});"},
        edit=lambda m: m.update(permissions=["statement:delete"]))
    assert client.post("/api/system/plugins/install",
                       files={"file": ("d.cwp", raw)}, headers=auth).status_code == 200
    restart()
    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="ACCOUNTANT"))
    db.commit()
    assert client.put(f"/api/system/plugins/{pid}/users", headers=auth,
                       json={"user_ids": [plain_user.id]}).status_code == 200

    path = bs_storage.store_shared("xlsx", b"hello")
    assert bs_storage.exists(path)
    r = client.post(f"/api/plugins/{pid}/rm", headers=plain_auth,
                    params={"book_id": book.id}, json={"path": path})
    assert r.status_code == 200, r.text
    assert not bs_storage.exists(path), "原件没被回收"
