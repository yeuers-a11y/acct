"""提案能力位：**默认全开**（用户 2026-11-14 定的，页面上不再有这两个开关）。

能力位本身还在校验链里（`mcp_auth` 会读它），但**不再按密钥开关**：
签出来就能提提案；轮换换的是密钥、不是授权。

真正拦提案的是这三道，钉住它们就够：
* 服务端总开关关着 ⇒ 提不了（这里的用例显式打开它，见 ``_proposal_env``）；
* 进了宽限期的旧密钥 ⇒ 只能查询，不能提提案。
"""
from __future__ import annotations

import pytest

from app.core.config import settings
from tests.test_mcp_self_service import call_tool, grant_book, issue_self


@pytest.fixture(autouse=True)
def _proposal_env(monkeypatch):
    """显式打开受控写入总开关并给合法的审核链接基址。

    ``mcp_write_proposals_enabled`` 默认 false；本机 ``.env`` 里开着、CI 没有 ``.env``，
    不显式设的话这两条在 CI 上会先撞「MCP 受控写入功能已关闭」，测不到能力位和宽限期。
    """
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "http://localhost:5173")


def test_新密钥默认就能提提案(client, plain_user, plain_auth, db, book):
    """签发后不再需要「开通」这一步 —— 默认全开。"""
    body = issue_self(client, plain_auth)
    assert body["can_propose_changes"] is True
    assert body["can_propose_accounting_changes"] is True

    grant_book(db, plain_user.id, book.id, role="OWNER")
    status, payload = call_tool(client, body["token"], "propose_voucher_changes", {
        "book_id": book.id, "period_code": "2026-03",
        "idempotency_key": "default-on", "reason": "默认全开",
        "operations": [],
    })
    assert status == 200, status
    assert (payload.get("error") or {}).get("code") != "forbidden", payload


def test_轮换继承且宽限期旧密钥不能提案(client, plain_user, plain_auth, auth, db, book):
    """轮换换的是密钥，不是授权；旧密钥进宽限期后只剩查询。"""
    grant_book(db, plain_user.id, book.id, role="OWNER")
    body = issue_self(client, plain_auth)

    rotated = client.post(f"/api/system/mcp-tokens/{body['id']}/rotate", headers=auth)
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["can_propose_changes"] is True, "轮换没有继承提案能力"

    status, payload = call_tool(client, body["token"], "get_book_overview",
                                {"book": book.id, "include": ["periods"]})
    assert status == 200, status
    assert payload.get("caliber") == "book_overview", payload

    status, payload = call_tool(client, body["token"], "propose_voucher_changes", {
        "book_id": book.id, "period_code": "2026-03",
        "idempotency_key": "grace-case", "reason": "宽限期测试",
        "operations": [],
    })
    assert status == 200, status
    error = payload.get("error") or {}
    assert error.get("code") == "forbidden", payload
    assert "宽限" in error.get("message", ""), error
