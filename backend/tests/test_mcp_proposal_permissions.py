"""令牌「提出修改提案」能力位的测试（方案 §6.1）。

**这一组守的是「写入口给谁、什么时候收回」。**

提案能力位不是账套权限 —— 它只决定**这枚密钥能不能替本人起草改账方案**。
提案本身不改业务数据，但它是唯一一条通向「改账」的路，所以开关的每一条
规则都要钉住：

* **默认关闭**：新签发的密钥、升级后的既有密钥都是只读的 —— 上线不增权；
* **两侧都复核当前密码**：开启是给出写入口，关闭是收回写入口，都要密码，
  失败计数**必须提交**（不能随业务事务回滚消失，否则就是一台不限速的
  猜密码机）；
* **轮换显式继承**：换的是密钥，不是授权；进了宽限期的旧密钥**不能再提
  提案**（只保留查询）；
* **别人的密钥改不了**（404，不是 403 —— 403 会回答「这一枚存在」）。
"""
from __future__ import annotations

from sqlalchemy import select

from app.models import AuditLog, McpToken, SysUser

from tests.test_mcp_self_service import call_tool, grant_book, issue_self


def _patch(client, headers, token_id: int, *, enabled: bool, password: str):
    return client.patch(f"/api/mcp-tokens/{token_id}/proposal-permission",
                        json={"enabled": enabled, "password": password},
                        headers=headers)


# --------------------------------------------------------------------- 默认值

def test_新密钥默认关闭提案能力(client, plain_user, plain_auth):
    """**新签发默认关闭** —— 上线不增权。

    以前发出去的密钥全是只读的；新发的一枚不会因为「现在有这个功能了」
    就顺手多一条写路径。
    """
    body = issue_self(client, plain_auth)
    assert body["can_propose_changes"] is False
    # 全局开关也一并回给界面（默认未启用）
    assert body["proposals_enabled"] is False


def test_列表与单项都带能力位(client, plain_user, plain_auth):
    """列表里每一枚都带 ``can_propose_changes``，界面才能显示开关。"""
    body = issue_self(client, plain_auth)
    listed = client.get("/api/mcp-tokens", headers=plain_auth).json()
    assert isinstance(listed, list)
    row = next(t for t in listed if t["id"] == body["id"])
    assert row["can_propose_changes"] is False
    assert "proposals_enabled" in row


# --------------------------------------------------------------------- 密码闸

def test_开启要复核当前密码_失败计数要提交(client, plain_user, plain_auth, db):
    """错密码 ⇒ 400；能力**仍然关着**；失败计数**已经落库**。

    「密码没过却把开关打开」是最坏的一种；「密码没过但失败计数被回滚掉」
    则是把这道闸变成一台不限速的猜密码机。
    """
    body = issue_self(client, plain_auth)
    r = _patch(client, plain_auth, body["id"], enabled=True, password="不是我的密码")
    assert r.status_code == 400, r.text
    assert "当前密码不正确" in r.json()["detail"]

    db.expire_all()
    row = db.get(McpToken, body["id"])
    assert row is not None and row.can_propose_changes is False, "密码没过却开了能力"
    user = db.get(SysUser, plain_user.id)
    assert (user.failed_logins or 0) > 0 or (user.lock_level or 0) > 0, (
        "算错了却没计入失败计数 —— 失败计数被业务事务回滚掉了")


def test_开启成功并能立刻读到(client, plain_user, plain_auth, db):
    body = issue_self(client, plain_auth)
    r = _patch(client, plain_auth, body["id"], enabled=True, password="staff123")
    assert r.status_code == 200, r.text
    assert r.json()["can_propose_changes"] is True

    db.expire_all()
    assert db.get(McpToken, body["id"]).can_propose_changes is True
    listed = client.get("/api/mcp-tokens", headers=plain_auth).json()
    assert next(t for t in listed if t["id"] == body["id"])["can_propose_changes"] is True


def test_关闭也要复核密码(client, plain_user, plain_auth, db):
    """收回写入口同样要密码 —— 但**密码对了就一定能关掉**。"""
    body = issue_self(client, plain_auth)
    assert _patch(client, plain_auth, body["id"], enabled=True,
                  password="staff123").status_code == 200

    bad = _patch(client, plain_auth, body["id"], enabled=False, password="错的")
    assert bad.status_code == 400, bad.text
    db.expire_all()
    assert db.get(McpToken, body["id"]).can_propose_changes is True, (
        "密码没过却把能力关掉了")

    ok = _patch(client, plain_auth, body["id"], enabled=False, password="staff123")
    assert ok.status_code == 200, ok.text
    assert ok.json()["can_propose_changes"] is False


def test_开关动作写审计(client, plain_user, plain_auth, db):
    """**成功也留痕**：这是审计里唯一能回答「什么时候给了 AI 改账入口」的一行。"""
    body = issue_self(client, plain_auth)
    assert _patch(client, plain_auth, body["id"], enabled=True,
                  password="staff123").status_code == 200

    db.expire_all()
    rows = db.scalars(select(AuditLog).where(
        AuditLog.action == "mcp.token.proposal_permission")).all()
    assert rows, "开启提案能力却没有留痕"
    assert any(str(body["id"]) == r.entity_id for r in rows)


def test_密码没过也留痕(client, plain_user, plain_auth, db):
    body = issue_self(client, plain_auth)
    _patch(client, plain_auth, body["id"], enabled=True, password="错的")
    db.expire_all()
    rows = db.scalars(select(AuditLog).where(
        AuditLog.action == "mcp.token.proposal_permission_denied")).all()
    assert rows, "有人在试口令却没留痕"


# --------------------------------------------------------------------- 归属

def test_别人的密钥改不了(client, plain_user, plain_auth, auth):
    """别人的密钥 ⇒ **404**（不是 403：403 会回答「这一枚存在」）。"""
    body = issue_self(client, plain_auth)
    r = _patch(client, auth, body["id"], enabled=True, password="admin123")
    assert r.status_code == 404, r.text


def test_不存在的密钥是404(client, plain_auth):
    r = _patch(client, plain_auth, 99999999, enabled=True, password="staff123")
    assert r.status_code == 404


# --------------------------------------------------------------------- 失效态

def test_已吊销的密钥不能开启但可以关闭(client, plain_user, plain_auth, auth, db):
    """已吊销（含宽限期内）的密钥**不能开启**提案能力；**关闭永远允许**。"""
    body = issue_self(client, plain_auth)
    revoked = client.delete(f"/api/system/mcp-tokens/{body['id']}", headers=auth)
    assert revoked.status_code == 200, revoked.text

    r = _patch(client, plain_auth, body["id"], enabled=True, password="staff123")
    assert r.status_code == 400, r.text
    assert "吊销" in r.json()["detail"]

    off = _patch(client, plain_auth, body["id"], enabled=False, password="staff123")
    assert off.status_code == 200, off.text


# --------------------------------------------------------------------- 轮换

def test_轮换显式继承提案能力(client, plain_user, plain_auth, auth, db, book):
    """轮换换的是密钥，不是授权：**新密钥显式继承**旧密钥的能力位。

    同时钉住另一面：**旧密钥进了宽限期就不能再提提案**（只保留查询）。
    """
    grant_book(db, plain_user.id, book.id, role="OWNER")
    body = issue_self(client, plain_auth)
    assert _patch(client, plain_auth, body["id"], enabled=True,
                  password="staff123").status_code == 200

    rotated = client.post(f"/api/system/mcp-tokens/{body['id']}/rotate",
                          headers=auth)
    assert rotated.status_code == 200, rotated.text
    new = rotated.json()
    assert new["previous_token_id"] == body["id"]
    assert new["can_propose_changes"] is True, "轮换没有显式继承提案能力"

    db.expire_all()
    old = db.get(McpToken, body["id"])
    assert old.revoked_at is not None and old.grace_until is not None, (
        "旧密钥应当进入宽限期")

    # 旧密钥仍然**能查询**（宽限期只收回写能力，不断线）
    status, payload = call_tool(client, body["token"], "list_periods",
                                {"book_id": book.id})
    assert status == 200, status
    assert payload.get("caliber") == "period", payload

    # 但**不能提提案**
    status, payload = call_tool(client, body["token"], "propose_voucher_changes", {
        "book_id": book.id, "period_code": "2026-03",
        "idempotency_key": "grace-case", "reason": "宽限期测试",
        "operations": [],
    })
    assert status == 200, status
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "宽限" in error.get("message", ""), error
