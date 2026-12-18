"""MCP 调用方实测优化第六轮（2026-12-18）：零命中时给出可执行的线索。

1. find_subjects / ledger_balance 按 keyword 零命中：多词拆开单查 + 改去全局定位；
2. global_search 多词零命中：拆词单查；
3. query_ledger_detail 拆户零命中且只查了一期：提醒传 from_period='earliest'，
   下一步保留 keyword（要的是这个人的全部历史，不是整个共户科目）。
"""
from __future__ import annotations

import json

from app.mcp.compact import render_compact
from tests.mcp_helpers import call_tool, make_principal


def _compact(tool, out, args):
    return json.loads(render_compact(out, tool_name=tool, call_args=args))


def test_科目关键词多词零命中_拆词并改全局定位(db, book, admin_user):
    p = make_principal(user_id=admin_user.id)
    args = {"book": book.id, "keyword": "停车 不存在的词"}
    out = _compact("find_subjects", call_tool("find_subjects", p, **args), args)
    assert out["total"] == 0
    tools = [(n["tool"], n["arguments"].get("keyword") or n["arguments"].get("query")) for n in out["next"]]
    assert ("find_subjects", "停车") in tools and ("find_subjects", "不存在的词") in tools
    assert ("global_search", "停车 不存在的词") in tools


def test_余额表关键词零命中_建议全局定位(db, book, admin_user):
    p = make_principal(user_id=admin_user.id)
    args = {"book": book.id, "keyword": "张三"}
    out = _compact("ledger_balance", call_tool("ledger_balance", p, **args), args)
    assert out["total"] == 0
    assert out["next"][-1] == {"tool": "global_search", "arguments": {"query": "张三", "book": book.id},
                               "why": out["next"][-1]["why"]}


def test_有命中时不加零命中建议(db, book, admin_user):
    p = make_principal(user_id=admin_user.id)
    args = {"book": book.id, "keyword": "银行"}
    out = _compact("find_subjects", call_tool("find_subjects", p, **args), args)
    assert out["total"] > 0
    assert all(n["tool"] != "global_search" for n in out.get("next", []))


def test_全局搜索多词零命中_拆词单查(db, book, admin_user):
    p = make_principal(user_id=admin_user.id)
    args = {"query": "甲乙丙丁 戊己庚辛"}
    out = _compact("global_search", call_tool("global_search", p, **args), args)
    assert out["total"] == 0
    assert [n["arguments"]["query"] for n in out["next"]] == ["甲乙丙丁", "戊己庚辛"]


def test_拆户零命中只查一期时提醒并保留_keyword(db, book, admin_user, make_voucher):
    make_voucher("2026-01-10", dr=[("1002", "500.00", "收押金/王五")],
                 cr=[("2241", "500.00", "收押金/王五")])
    p = make_principal(user_id=admin_user.id)
    args = {"book": book.id, "subject_code": "2241", "keyword": "王五", "period": "2026-03"}
    raw = call_tool("query_ledger_detail", p, **args)
    out = _compact("query_ledger_detail", raw, args)
    assert out["total"] == 0
    assert "from_period='earliest'" in out["notes"]
    e = next(n for n in out["next"] if n["arguments"].get("from_period") == "earliest")
    assert e["arguments"]["keyword"] == "王五"
    # 照建议跑一遍，确实能找到
    again = call_tool("query_ledger_detail", p, **e["arguments"])
    assert again["filtered_summary"]["entry_count"] == 1
