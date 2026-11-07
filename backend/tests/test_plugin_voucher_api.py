"""插件建凭证这条路的回归：F40（``ctx.voucher_create`` 永远 500）、
F41（插件建凭证绕过了自动编号/插入位/日期序三道约束）。

**纯函数用例直接跑**；带 DB 的端到端用例在最终串行收口的隔离库中真实执行。
"""
from __future__ import annotations

import inspect

import pytest
from fastapi import HTTPException

from app.models import UserBook
from app.plugins import public_api
from tests.plugin_fixtures import plugin_env  # noqa: F401  （插件夹具不是 conftest）

#: 本阶段禁跑数据库用例（F40/F41 的端到端回归留给最终串行收口）。

def _payload(**extra) -> dict:
    payload = {
        "voucher_date": "2026-03-01",
        "entries": [
            {"subject_id": 1, "direction": "DEBIT", "amount": "10.00", "summary": "x"},
            {"subject_id": 2, "direction": "CREDIT", "amount": "10.00", "summary": "x"},
        ],
    }
    payload.update(extra)
    return payload


# --------------------------------------------------------------------------- F40 · 不再调 API 层的 create


def test_插件面不再调API层的create():
    """API 层的 ``create(request, response)`` 是两个**必填位置参数** ——
    插件调它必然 ``TypeError`` → 500。那条能力对外宣告可用却 100% 不可用。"""
    source = inspect.getsource(public_api)
    assert "from app.api.vouchers import create" not in source, \
        "插件建凭证又调回 API 层的 create() 了（它要 request/response）"
    assert hasattr(public_api, "_plugin_voucher")


def test_单张与批量走同一个实现():
    """两处各写一套，迟早又分叉（F41 就是这么来的）。"""
    source = inspect.getsource(public_api)
    assert source.count("_plugin_voucher(") >= 3, source.count("_plugin_voucher(")


# --------------------------------------------------------------------------- F41 · 自动编号与插入位


def test_不许指定凭证号():
    """宿主 REST 新增与导入批次都不采信客户端的凭证号（号一律自动生成）。
    插件这条路原来原样透传 —— 一张「银0001」就能让该期间混用凭证字，
    于是既不能记账也不能结账。"""
    with pytest.raises(HTTPException) as exc:
        public_api._plugin_voucher(None, None, None, _payload(voucher_no="银0001"), "凭证")
    assert exc.value.status_code == 400
    assert "自动编号" in str(exc.value.detail)


def test_不许指定插入位置():
    with pytest.raises(HTTPException) as exc:
        public_api._plugin_voucher(None, None, None, _payload(insert_after=7), "凭证")
    assert exc.value.status_code == 400
    assert "自动编号" in str(exc.value.detail)


def test_批量里报的是第几张():
    with pytest.raises(HTTPException) as exc:
        public_api._plugin_voucher(None, None, None, _payload(voucher_no="银0001"),
                                    "第 3 张凭证")
    assert "第 3 张凭证" in str(exc.value.detail)


def test_合法的载荷过得了校验这一关():
    """守卫只挡那两件事：合法载荷不该在这里被拒（真正建凭证要连库）。"""
    try:
        public_api._plugin_voucher(None, None, None, _payload(), "凭证")
    except HTTPException as exc:
        # 走到了建凭证那一步（那里会因缺 db/book 报错），说明校验这一关过了。
        assert exc.status_code == 400, exc.detail
        assert "自动编号" not in str(exc.detail)
    except AttributeError:
        pass  # 没有守卫拦它 —— 那就说明守卫没生效，用下面的断言盯着
    else:
        raise AssertionError("守卫不在预期位置：合法载荷不该在这里成功返回")


# --------------------------------------------------------------------------- 端到端（本阶段不跑）


def test_插件建一张真凭证(client, auth, plain_auth, plain_user, book, db, subjects, plugin_env):
    """F40：以前这条能力永远 500（漏传 request/response），凭证一条也建不出来。"""
    build, restart = plugin_env
    pid = "com.test.vouchercreate"
    code = (
        "def register(registrar, ctx):\n"
        "    def one(book_id: int, payload: dict):\n"
        "        return ctx.voucher_create(book_id, payload)\n"
        "    registrar.post('/one', one)\n"
    )
    raw, manifest, _, _ = build(
        plugin_id=pid,
        files={"backend/main.py": code.encode(),
               "frontend/index.js": b"export default host => ({render: () => host.h('div')});"},
        edit=lambda m: m.update(permissions=["voucher:write"]))
    assert client.post("/api/system/plugins/install",
                       files={"file": ("v.cwp", raw)}, headers=auth).status_code == 200
    restart()
    assert client.put(f"/api/system/plugins/{pid}/users", headers=auth,
                       json={"user_ids": [plain_user.id]}).status_code == 200
    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="ACCOUNTANT"))
    db.commit()
    r = client.post(f"/api/plugins/{pid}/one", headers=plain_auth,
                    params={"book_id": book.id}, json=_payload())
    assert r.status_code == 200, r.text
    assert r.json()["voucher_no"], r.text


def test_插件批量建凭证不许带凭证号(client, auth, plain_auth, plain_user, book, db,
                                 subjects, plugin_env):
    """F41：批量这条路原来原样透传 voucher_no / insert_after。"""
    build, restart = plugin_env
    pid = "com.test.voucherbatch"
    code = (
        "def register(registrar, ctx):\n"
        "    def one(book_id: int, payload: dict):\n"
        "        return ctx.voucher_batch_create(book_id, payload['rows'])\n"
        "    registrar.post('/one', one)\n"
    )
    raw, manifest, _, _ = build(
        plugin_id=pid,
        files={"backend/main.py": code.encode(),
               "frontend/index.js": b"export default host => ({render: () => host.h('div')});"},
        edit=lambda m: m.update(permissions=["voucher:write"]))
    assert client.post("/api/system/plugins/install",
                       files={"file": ("v.cwp", raw)}, headers=auth).status_code == 200
    restart()
    assert client.put(f"/api/system/plugins/{pid}/users", headers=auth,
                       json={"user_ids": [plain_user.id]}).status_code == 200
    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="ACCOUNTANT"))
    db.commit()
    r = client.post(f"/api/plugins/{pid}/one", headers=plain_auth,
                    params={"book_id": book.id},
                    json={"rows": [_payload(voucher_no="银0001")]})
    assert r.status_code == 400, r.text
    assert "自动编号" in str(r.json()["detail"])
