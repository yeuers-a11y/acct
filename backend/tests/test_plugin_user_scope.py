"""插件表的**用户作用域**（``scope="user"``）：归属由宿主钉死。

**这一档为什么存在**

插件自有表原先只有两档：

* ``scope="global"`` —— 公司层面的配置（全局参数）。写入要管理员，读是所有
  进得了这个插件的用户都能读；
* ``scope="book"`` —— 跟着账套走（一行落在某本账里）。

但有一类东西**两头都不是**：比如「共享卡」—— 它横跨好几本账，却是**某个用户
自己建的**，别的用户不该看见也不该改。塞进全局表，就只能靠插件自己在每次
读写时过滤（**插件里的过滤不是安全边界**）；塞进账套表，就得硬绑到某一本账上。

所以有第三档，规矩与账套表对称，只是归属的维度是**人**：

* **读** —— 只读得到当前用户自己的行（范围由宿主过滤，插件改不掉）；
* **写** —— **不要求管理员**（这张表装的是用户自己的数据），归属由宿主盖上；
* **改与删** —— 只限本人的行；
* **不收** ``book_id``，也**没有**「跨用户读」这种参数。

这一组用例盯的就是上面每一条 —— **判据在宿主，不在插件**。
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app.core.db import SessionLocal
from app.plugins.errors import PluginError
from app.plugins.manifest import table_prefix, validate_manifest
from app.plugins.migrations import _backfill_user_scope
from tests.plugin_fixtures import plugin_env
from tests.plugin_helpers import package


def _user_scope_package(build, pid: str, name: str, code: bytes):
    """一个带**用户作用域表**的插件包。"""
    migration = f'''from alembic import op
import sqlalchemy as sa
revision = "0001_items"
down_revision = None

def upgrade():
    op.create_table("{name}", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("owner_user_id", sa.Integer, nullable=False),
        sa.Column("label", sa.String(120), nullable=False))

def downgrade():
    op.drop_table("{name}")
'''.encode()
    return build(
        plugin_id=pid,
        files={"backend/main.py": code,
               "frontend/index.js": b'export default host => ({render: () => host.h("div")});',
               "migrations/versions/0001_items.py": migration},
        edit=lambda m: m.update(
            permissions=["plugin_data:rw"],
            tables=[{"name": name, "schema": "public", "scope": "user",
                     "purpose": "user_data"}]))


@pytest.fixture
def user_scope_plugin(plugin_env, client, auth, plain_auth, plain_user, admin_user):
    """装一个用户作用域表的插件，返回 ``(路径, 表名, 插件 id)``。"""
    build, restart = plugin_env
    pid = "com.test.userscope"
    name = table_prefix(pid) + "items"
    code = f'''def register(registrar, ctx):
    def rows():
        return ctx.data.read("{name}")
    def insert(payload: dict):
        return ctx.data.insert("{name}", payload)
    def update(ident: int, payload: dict):
        return ctx.data.update("{name}", ident, payload)
    def remove(ident: int):
        return ctx.data.delete("{name}", ident)
    def count():
        return ctx.data.count("{name}")
    def rows_with_book(book_id: int):
        return ctx.data.read("{name}", book_id=book_id)
    def rows_across():
        return ctx.data.read("{name}", across_books=True)
    registrar.get("/rows", rows)
    registrar.post("/rows", insert)
    registrar.add("/rows/{{ident}}", update, ["PATCH"])
    registrar.add("/rows/{{ident}}", remove, ["DELETE"])
    registrar.get("/count", count)
    registrar.get("/rows-with-book", rows_with_book)
    registrar.get("/rows-across", rows_across)
'''.encode()
    raw, _manifest, _keys, _private = _user_scope_package(build, pid, name, code)
    assert client.post("/api/system/plugins/install",
                       files={"file": ("userscope.cwp", raw)}, headers=auth).status_code == 200
    restart()
    assert client.put(f"/api/system/plugins/{pid}/users", headers=auth,
                      json={"user_ids": [plain_user.id, admin_user.id]}).status_code == 200
    return f"/api/plugins/{pid}", name, pid


def test_读只给本人_写不要求管理员(user_scope_plugin, client, auth, plain_auth, plain_user,
                                 admin_user, db):
    """**归属由宿主盖上**：写的行归当前用户，读只读得到自己的行。

    注意「写不要求管理员」：全局表那条「写入要管理员」的规矩是给**公司层面的
    配置**的，套到用户自己的数据上只会逼着插件去申请管理员权限。
    """
    path, _name, _pid = user_scope_plugin

    # 普通账号（不是管理员）**能写**这张表。
    created = client.post(path + "/rows", json={"label": "我的东西"}, headers=plain_auth)
    assert created.status_code == 200, created.text
    ident = created.json()["id"]
    assert created.json()["owner_user_id"] == plain_user.id, created.json()

    # 他自己读得到。
    rows = client.get(path + "/rows", headers=plain_auth)
    assert rows.status_code == 200, rows.text
    assert [r["label"] for r in rows.json()] == ["我的东西"], rows.json()
    assert client.get(path + "/count", headers=plain_auth).json() == 1

    # 管理员**读不到**他的行 —— 表是按人隔离的，与是不是管理员无关。
    assert client.get(path + "/rows", headers=auth).json() == []
    assert client.get(path + "/count", headers=auth).json() == 0


def test_插件不能把行写给别的主人(user_scope_plugin, client, auth, plain_auth, plain_user,
                                admin_user):
    """插件给的归属**不作数**：写进去的行归**当前用户**。

    插件要是传了别人的 id，那是它算错了或者想越权 —— 直接拒掉，不静默改写
    （静默改写会让插件以为它写成功了）。
    """
    path, _name, _pid = user_scope_plugin
    denied = client.post(path + "/rows",
                         json={"label": "想写给管理员", "owner_user_id": admin_user.id},
                         headers=plain_auth)
    assert denied.status_code == 400, denied.text
    # 库里不能多出这一行。
    assert client.get(path + "/rows", headers=plain_auth).json() == []


def test_改与删只限本人的行(user_scope_plugin, client, auth, plain_auth, plain_user):
    """别人的行：改不动、删不掉 —— **影响行数是 0**，不是报错。

    报 0 而不是 404，是与账套表同一套口径：插件看的是「这次改动有没有生效」。
    """
    path, _name, _pid = user_scope_plugin
    ident = client.post(path + "/rows", json={"label": "我的东西"},
                        headers=plain_auth).json()["id"]

    # 管理员改不动、删不掉（管理员**有**插件授权，但不是这张行的主人）。
    assert client.patch(path + f"/rows/{ident}", json={"label": "管理员改的"},
                        headers=auth).json() == {"updated": 0}
    assert client.delete(path + f"/rows/{ident}", headers=auth).json() == {"deleted": 0}
    # 主人的行改得动。
    assert client.patch(path + f"/rows/{ident}", json={"label": "我改的"},
                        headers=plain_auth).json() == {"updated": 1}
    assert client.delete(path + f"/rows/{ident}", headers=plain_auth).json() == {"deleted": 1}


def test_归属列改不了(user_scope_plugin, client, plain_auth, plain_user):
    """**归属列不能改** —— 改了就是「把这一行送给别人」，那是越权。"""
    path, _name, _pid = user_scope_plugin
    ident = client.post(path + "/rows", json={"label": "我的东西"},
                        headers=plain_auth).json()["id"]
    denied = client.patch(path + f"/rows/{ident}", json={"owner_user_id": 999},
                          headers=plain_auth)
    assert denied.status_code == 400, denied.text


def test_用户作用域表不收账套范围(user_scope_plugin, client, plain_auth):
    """这张表里**没有账套这个维度** —— 给了 ``book_id`` 或「跨账套读」就是错。"""
    path, _name, _pid = user_scope_plugin
    assert client.get(path + "/rows-with-book", params={"book_id": 1},
                      headers=plain_auth).status_code == 400
    assert client.get(path + "/rows-across", headers=plain_auth).status_code == 400


def test_清单校验要求用户作用域声明用途():
    """``scope="user"`` 的表必须声明 ``purpose="user_data"``。

    为什么要有这一条：全局表那条「必须声明 configuration/reference」的规矩是
    为了防止有人拿全局表装业务数据。用户作用域表同样要说明白它装的是什么 ——
    不然「这张表归谁」这件事在清单上就说不清了。
    """
    base = {
        "format_version": 1, "id": "com.test.purpose", "name": "测试", "version": "1.0.0",
        "api_version": ">=1.0.0 <2.0.0", "permissions": ["plugin_data:rw"],
        "access": {"assignment": "admin_users", "default": "none"},
        "contributes": {"backend_entry": "backend/main.py",
                        "frontend_entry": "frontend/index.js",
                        "menu": {"module": "extensions", "title": "测试",
                                 "icon": "Grid", "route": "/plugin/com.test.purpose"}},
        # files 清单里必须**登记两个入口文件**，否则清单自身先被判无效，
        # 根本走不到「用途」那一条 —— 这条用例要盯的是用途，不是 files。
        "files": [{"path": "backend/main.py", "size": 1, "sha256": "0" * 64},
                  {"path": "frontend/index.js", "size": 1, "sha256": "1" * 64}],
        "signature": {"algo": "ed25519", "key_id": "k", "value": ""},
    }
    name = table_prefix("com.test.purpose") + "items"
    with pytest.raises(PluginError):
        validate_manifest({**base, "tables": [{"name": name, "scope": "user"}]})
    with pytest.raises(PluginError):
        validate_manifest({**base, "tables": [{"name": name, "scope": "user",
                                               "purpose": "configuration"}]})
    validate_manifest({**base, "tables": [{"name": name, "scope": "user",
                                           "purpose": "user_data"}]})


def test_用户作用域表必须有归属列(plugin_env, client, auth):
    """少一列归属列的表**装不上** —— 表的形状是宿主的契约，不是插件的偏好。"""
    build, _restart = plugin_env
    pid = "com.test.noowner"
    name = table_prefix(pid) + "items"
    migration = f'''from alembic import op
import sqlalchemy as sa
revision = "0001_items"
down_revision = None

def upgrade():
    op.create_table("{name}", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("label", sa.String(120), nullable=False))

def downgrade():
    op.drop_table("{name}")
'''.encode()
    code = b'def register(registrar, ctx):\n    def rows():\n        return ctx.data.read("' \
           + name.encode() + b'")\n    registrar.get("/rows", rows)\n'
    raw, _m, _k, _p = build(
        plugin_id=pid,
        files={"backend/main.py": code,
               "frontend/index.js": b'export default host => ({render: () => host.h("div")});',
               "migrations/versions/0001_items.py": migration},
        edit=lambda m: m.update(
            permissions=["plugin_data:rw"],
            tables=[{"name": name, "schema": "public", "scope": "user",
                     "purpose": "user_data"}]))
    response = client.post("/api/system/plugins/install",
                           files={"file": ("noowner.cwp", raw)}, headers=auth)
    assert response.status_code != 200, response.text
    assert "INVALID_TABLE_SCOPE" in response.text, response.text


def test_存量无主行归给最早的管理员(db, admin_user):
    """**回填的规则**：归给系统里最早的管理员，不归「谁点的安装」。

    这些行是旧版本留下的 —— 那时它们在全局表里，而全局表只有管理员能写，
    它们本来就属于管理员。而「谁点的安装」不该决定数据归谁：换个管理员升级
    一次，数据就换个人了。
    """
    from app.models.system import SysUser

    name = table_prefix("com.test.backfill") + "items"
    with SessionLocal.begin() as conn:
        conn.execute(text(f'CREATE TABLE "{name}" ('
                          "id serial primary key, owner_user_id integer, label text)"))
        conn.execute(text(f'INSERT INTO "{name}" (owner_user_id, label) '
                          'VALUES (NULL, :label)'), {"label": "无主"})
    try:
        with SessionLocal.begin() as conn:
            claimed = _backfill_user_scope(conn, {
                "tables": [{"name": name, "scope": "user", "purpose": "user_data"}]})
        assert claimed == [name], claimed
        with SessionLocal() as conn:
            owner = conn.execute(text(
                f'SELECT owner_user_id FROM "{name}" WHERE label = :label'),
                {"label": "无主"}).scalar()
        # 库里最早的启用管理员。
        with SessionLocal() as conn:
            first = conn.execute(text(
                "SELECT id FROM sys_user WHERE is_admin IS TRUE AND active IS TRUE "
                "ORDER BY id LIMIT 1")).scalar()
        assert owner == first, (owner, first)
    finally:
        with SessionLocal.begin() as conn:
            conn.execute(text(f'DROP TABLE IF EXISTS "{name}"'))
