"""MCP 调用方实测优化第四轮（2026-12-18）回归。

1. 写工具说明与报错不再引用回包里不存在的名字 / 内部环境变量 / 不适用的重试口径；
2. ``ledger_balance(group_by_period=true)`` 超出行数上限时，报错带两条**能直接跑通**
   的改法（收窄 from_period、subject_scope='top'），经通用 ``retry_with`` 转成 next。
"""
from __future__ import annotations

import asyncio
import json

from app.core.config import settings
from app.mcp.compact import render_compact
from app.mcp.server import mcp_server
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


def _descriptions() -> dict[str, str]:
    return {t.name: t.description or "" for t in asyncio.run(mcp_server.list_tools())}


def test_写工具说明不带内部名词与不适用口径():
    desc = _descriptions()
    assert "artifact.artifact_id（" not in desc["read_artifact"]
    assert "artifact.id" in desc["read_artifact"]
    if "manage_shared_card_links" in desc:
        assert "MCP_SHAREDCARD_WRITES_ENABLED" not in desc["manage_shared_card_links"]
    gp = desc["get_change_proposal"]
    assert "本工具只读" in gp and "换新键" in gp and "同请求重试用同一 idempotency_key" not in gp


def test_retry_with_合并进原入参生成_next():
    out = json.loads(render_compact({
        "caliber": "error",
        "error": {"code": "bad_request", "message": "超过单次上限",
                  "detail": {"retry_with": [
                      {"arguments": {"from_period": "2026-10"}, "why": "收窄"},
                      {"arguments": {"subject_scope": "top"}, "why": "只看一级"},
                      "坏项会被跳过",
                  ]}},
    }, tool_name="ledger_balance", call_args={"book": 1, "group_by_period": True}))
    assert "detail" not in out["error"]  # 已转成 next，不原样重复
    assert out["next"] == [
        {"tool": "ledger_balance", "arguments": {"book": 1, "group_by_period": True,
                                                 "from_period": "2026-10"}, "why": "收窄"},
        {"tool": "ledger_balance", "arguments": {"book": 1, "group_by_period": True,
                                                 "subject_scope": "top"}, "why": "只看一级"},
    ]


def test_逐期展开超限时给出能跑通的改法(db, book, admin_user, monkeypatch):
    p = make_principal(user_id=admin_user.id)
    base = {"book": book.id, "category": "ASSET", "include_zero": True, "period": "2026-12"}
    n_subjects = call_tool("ledger_balance", p, **base)["total"]
    assert n_subjects >= 2
    monkeypatch.setattr(settings, "mcp_max_page_size", n_subjects * 3)

    args = {**base, "group_by_period": True, "from_period": "2026-01"}
    failure = call_tool_expect_error("ledger_balance", p, **args)
    out = json.loads(render_compact(failure.result.structured_content,
                                    tool_name="ledger_balance", call_args=args))
    nxt = {json.dumps(n["arguments"], sort_keys=True): n for n in out["next"]}
    narrowed = [n for n in out["next"] if n["arguments"].get("from_period") == "2026-10"]
    assert narrowed, nxt
    assert any(n["arguments"].get("subject_scope") == "top" for n in out["next"]), out["next"]
    # 建议本身必须能跑通
    for n in out["next"]:
        ok = call_tool("ledger_balance", p, **n["arguments"])
        assert ok["group_by_period"] is True
