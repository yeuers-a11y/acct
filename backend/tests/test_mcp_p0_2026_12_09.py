"""MCP P0 优化（2026-12-09）：提案工具**省略幂等键**时的自动去重，与大结果内联阈值。

两个提案工具都标了 ``idempotentHint=true``，客户端据此可能自动重试；从前
省略键时服务端每次发一把随机键，网络抖一下就落两张提案 —— 账务动作免验证
时就是**真执行两遍**。现在省略键时按「令牌 + 请求内容摘要」派生键：

* 窗口内（``AUTO_KEY_WINDOW_SECONDS``）同内容重提 ⇒ 拿回原来那张，notes 明说；
* 内容不同 ⇒ 各是各的；
* 过了窗口 ⇒ 当成新请求（「结账 → 反结账 → 再结账」这类合法重复要能再执行）；
* 显式传了键 ⇒ 行为与从前完全一样，不受影响。
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import McpProposal, McpToken
from app.mcp.tools import proposals as proposal_tools

from tests.test_mcp_auth import issue
from tests.test_mcp_proposal_tools import _payload
from tests.test_mcp_self_service import call_tool


@pytest.fixture
def token(client, auth, admin_user, monkeypatch) -> str:
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://books.example.com")
    plain = issue(client, auth, admin_user.id, name="自动幂等 agent")
    with SessionLocal() as s:
        row = s.scalar(select(McpToken).where(
            McpToken.user_id == admin_user.id, McpToken.name == "自动幂等 agent"))
        row.can_propose_changes = True
        row.can_propose_accounting_changes = True
        s.commit()
    return plain


def _no_key(book, subjects, **over) -> dict:
    body = _payload(book, subjects, **over)
    body.pop("idempotency_key")
    return body


def _propose(client, token, body) -> dict:
    status, out = call_tool(client, token, "propose_voucher_changes", body)
    assert status == 200, out
    assert not (out or {}).get("error"), out
    return out


def test_省略键时同内容重提拿回同一张且notes说明(client, book, subjects, token):
    body = _no_key(book, subjects)
    first = _propose(client, token, body)
    second = _propose(client, token, body)

    assert second["proposal"]["id"] == first["proposal"]["id"], "网络重试造出了第二张提案"
    assert "先前那次" not in "".join(first["notes"]), first["notes"]
    assert "先前那次" in "".join(second["notes"]), second["notes"]
    with SessionLocal() as s:
        row = s.get(McpProposal, first["proposal"]["id"])
        assert row.idempotency_key.startswith("auto-"), row.idempotency_key


def test_省略键时内容不同各是各的(client, book, subjects, token):
    first = _propose(client, token, _no_key(book, subjects))
    other = _propose(client, token, _no_key(book, subjects, reason="另一笔：4 月房租"))
    assert other["proposal"]["id"] != first["proposal"]["id"]
    assert "先前那次" not in "".join(other["notes"]), other["notes"]


def test_省略键时过了窗口当成新请求(client, book, subjects, token):
    body = _no_key(book, subjects)
    first = _propose(client, token, body)
    with SessionLocal() as s:
        row = s.get(McpProposal, first["proposal"]["id"])
        row.created_at = row.created_at - timedelta(
            seconds=proposal_tools.AUTO_KEY_WINDOW_SECONDS + 5)
        s.commit()

    again = _propose(client, token, body)
    assert again["proposal"]["id"] != first["proposal"]["id"], "过了窗口仍被当成重试"
    assert "先前那次" not in "".join(again["notes"]), again["notes"]
    # 过窗后的新键带时间戳，不会与旧键撞唯一约束；之后的重试又能命中新的这张。
    retry = _propose(client, token, body)
    assert retry["proposal"]["id"] == again["proposal"]["id"]


def test_显式传键行为不变(client, book, subjects, token):
    body = _payload(book, subjects)
    first = _propose(client, token, body)
    second = _propose(client, token, body)
    assert second["proposal"]["id"] == first["proposal"]["id"]
    # 显式键命中是调用方自己要的，不加「自动去重」的提示。
    assert "先前那次" not in "".join(second["notes"]), second["notes"]
    with SessionLocal() as s:
        row = s.get(McpProposal, first["proposal"]["id"])
        assert row.idempotency_key == body["idempotency_key"]


def test_账务动作省略键重试不会执行两遍(client, book, token):
    """免验证动作当场落库：随机键时代，重试第二遍会真的再建一次科目（撞重码报错）。"""
    body = {
        "book": book.id,
        "reason": "自动幂等：新增科目",
        "operations": [{"action": "create_subject", "year": 2026, "code": "9911",
                        "name": "自动幂等科目", "category": "ASSET"}],
    }
    status, first = call_tool(client, token, "propose_accounting_changes", body)
    assert status == 200 and not first.get("error"), first
    assert first["proposal"]["status"] == "APPLIED", first

    status, second = call_tool(client, token, "propose_accounting_changes", body)
    assert status == 200 and not second.get("error"), second
    assert second["proposal"]["id"] == first["proposal"]["id"]
    assert "先前那次" in "".join(second["notes"]), second["notes"]


def test_大结果内联阈值默认24KB():
    """内联体整份进 agent 上下文；64 KB 紧凑 JSON 约 2 万 token，会撞客户端告警。"""
    from app.core.config import Settings

    default = Settings.model_fields["mcp_artifact_threshold_bytes"].default
    assert default == 24576, default
