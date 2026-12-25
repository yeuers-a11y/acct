"""连接说明随可见工具生成，列表结果带私有缓存提示（2026-12-09）。

* 只读账号或写开关关着时，写工具在 ``tools/list`` 里是隐藏的 —— 连接说明
  再讲它们的用法（还写死「20 工具：15 只读 + 5 写入」），agent 读到的说明就
  与实际清单对不上；
* MCP 2026-07-28 的列表结果带 ``ttlMs`` / ``cacheScope``。清单按令牌裁剪，
  所以必须是 ``private``：``public`` 会让共享缓存把甲令牌的清单发给乙。
"""
from __future__ import annotations

import re

import pytest

from app.core.config import settings
from app.mcp import registry
from app.mcp.asgi import _CURRENT_REQUEST_CAP
from app.mcp.server import CACHE_HINTS, INSTRUCTIONS, mcp_server, render_instructions

from tests.test_mcp_auth import issue
from tests.test_mcp_self_service import mcp_post, rpc_payload

_WRITE_NAMES = sorted(registry.WRITE_TOOLS)


def _mentions(text: str) -> set[str]:
    return {n for n in registry.TOOL_SPECS if re.search(rf"`{n}[`(]", text)}


def test_全量说明与工具总数一致():
    writes = len(registry.WRITE_TOOLS)
    total = len(registry.TOOL_SPECS)
    assert f"{total} 工具：{total - writes} 只读 + {writes} 写入" in INSTRUCTIONS
    assert render_instructions() == INSTRUCTIONS
    assert set(_WRITE_NAMES) <= _mentions(INSTRUCTIONS)


def test_写工具全藏时说明里不再出现写工具():
    text = render_instructions(frozenset(registry.WRITE_TOOLS))
    reads = len(registry.TOOL_SPECS) - len(registry.WRITE_TOOLS)
    assert f"{reads} 工具：{reads} 只读 + 0 写入" in text
    assert not (_mentions(text) & registry.WRITE_TOOLS), _mentions(text) & registry.WRITE_TOOLS
    assert "idempotency_key" not in text
    assert "本连接只读" in text
    # 只读部分的说明原样保留。
    for keep in ("## 快速路由", "不区分已记账/未记账财务口径", "## 回复纪律与格式",
                 "accounting_notes", "image_urls"):
        assert keep in text, keep


def test_部分写工具可见时只讲可见的那几个():
    hidden = frozenset({"propose_accounting_changes", "modify_report", "manage_shared_card_links"})
    text = render_instructions(hidden)
    assert not (_mentions(text) & hidden)
    assert {"propose_voucher_changes", "update_book_notes"} <= _mentions(text)
    assert "idempotency_key" in text, "还有提案工具时幂等键规则要保留"
    assert "本连接只读" not in text


def test_握手读到的说明跟着请求能力走(admin_user):
    from app.mcp.auth import McpPrincipal

    principal = McpPrincipal(user_id=admin_user.id, username=admin_user.username,
                             token_id=None, token_name="t")
    lowlevel = mcp_server._lowlevel_server
    assert lowlevel.instructions == INSTRUCTIONS, "无 HTTP 上下文时给全量"
    tok = _CURRENT_REQUEST_CAP.set({"principal": principal, "is_readonly_all_books": True})
    try:
        readonly = lowlevel.instructions
    finally:
        _CURRENT_REQUEST_CAP.reset(tok)
    assert not (_mentions(readonly) & registry.WRITE_TOOLS)


def test_缓存提示一律私有():
    for method in ("tools/list", "server/discover"):
        assert CACHE_HINTS[method].scope == "private", method
        assert CACHE_HINTS[method].ttl_ms > 0
    assert "resources/read" not in CACHE_HINTS, "账套数据不该被缓存"


def test_HTTP_握手与工具清单按令牌裁剪(client, auth, admin_user, monkeypatch):
    for flag in ("mcp_write_proposals_enabled", "mcp_accounting_proposals_enabled",
                 "mcp_report_writes_enabled", "mcp_sharedcard_writes_enabled",
                 "mcp_invoice_writes_enabled"):
        monkeypatch.setattr(settings, flag, False)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    token = issue(client, auth, admin_user.id, name="说明裁剪 agent")

    r = mcp_post(client, token, "initialize", {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"}})
    assert r.status_code == 200, r.text
    instructions = rpc_payload(r)["result"]["instructions"]
    # 写开关全关时只剩 update_book_notes（它不受单独开关管）。
    assert _mentions(instructions) & registry.WRITE_TOOLS == {"update_book_notes"}
    assert "propose_voucher_changes" not in instructions

    r = mcp_post(client, token, "tools/list", {}, request_id=2)
    assert r.status_code == 200, r.text
    names = {t["name"] for t in rpc_payload(r)["result"]["tools"]}
    assert names & registry.WRITE_TOOLS == {"update_book_notes"}


def test_HTTP_新协议工具清单带私有缓存提示(client, auth, admin_user):
    """2026-07-28 协议（无握手、每个请求自带版本）下 tools/list 回包带 ttlMs/cacheScope。"""
    token = issue(client, auth, admin_user.id, name="缓存提示 agent")
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "pytest", "version": "0"}}}}
    headers = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json", "Authorization": f"Bearer {token}",
               "Mcp-Method": "tools/list", "MCP-Protocol-Version": "2026-07-28"}
    r = client.post("/api/mcp", json=body, headers=headers)
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["cacheScope"] == "private"
    assert result["ttlMs"] == CACHE_HINTS["tools/list"].ttl_ms
    assert [t["name"] for t in result["tools"]][0] == "global_search", "清单顺序要固定"
