"""MCP 调用方实测优化（2026-12-18）回归。

以 agent 身份实测各只读工具后发现、并在本轮修掉的问题：

1. 多条 notes 拼接出「。；」粘连；
2. ``list_books`` 同一段口径备忘逐行重复（6 家民宿 × 约 200 字）；
3. ``get_book_overview`` 备忘原文在 ``book.accounting_notes`` 与 ``notes`` 各念一遍；
4. ``income_expense_trend.subjects_included[].cnt`` 实为末级科目个数，与全站
   ``cnt``=笔数同名异义；收支皆 0 的一级科目整行占位；
5. ``batch_query`` 子调用失败只剩 code/message，丢了候选账套与改好参数的 ``next``；
6. 工具说明里的字段名与紧凑回包不一致（``items[]``/``series[]``/``links[]``/
   ``carried``/``filtered`` 在回包里根本不存在）；
7. ``get_fund_line(side='both')`` 不传期间时银行侧覆盖全部对账单、账面侧只看
   当前期，两侧收付对比的不是同一段时间。
"""
from __future__ import annotations

import asyncio
import json

from app.mcp.compact import _join_notes, render_compact
from app.mcp.pipeline import compact_enabled
from app.mcp.server import mcp_server
from app.mcp.tools.fund_line import _statement_period_span


# ------------------------------------------------------------------ 1 notes 拼接

def test_notes_拼接不出现句号分号粘连():
    assert _join_notes(["第一句。", "第二句", "第三句"]) == "第一句。第二句；第三句"
    assert "。；" not in _join_notes(["A。", "B。", "C"])
    assert _join_notes(["", "  ", "仅一条"]) == "仅一条"


def test_紧凑回包的_notes_不再出现粘连():
    out = json.loads(render_compact({
        "caliber": "ledger_detail", "mode": "account", "book_id": 30,
        "notes": ["账面行的借贷方向是会计方向。", "该科目登记在共享卡上。"],
        "rows": [], "total": 0,
    }, tool_name="query_ledger_detail"))
    assert "。；" not in out.get("notes", "")


# ------------------------------------------------------------------ 2 list_books

_MEMO = "民宿收入记账口径：按渠道、周次逐条录入。"


def test_list_books_共用备忘只给一次():
    items = [
        {"id": 13, "name": "优舍", "accounting_notes": _MEMO},
        {"id": 14, "name": "优漫", "accounting_notes": _MEMO},
        {"id": 7, "name": "星悦荟", "accounting_notes": "独有口径"},
        {"id": 31, "name": "租金"},
    ]
    out = json.loads(render_compact({"caliber": "list_books", "items": items, "total": 4},
                                    tool_name="list_books"))
    text = json.dumps(out, ensure_ascii=False)
    assert text.count(_MEMO) == 1
    shared = out["shared_accounting_notes"]
    rows = {r["id"]: r for r in out["rows"]}
    ref = rows[13]["accounting_notes_ref"]
    assert rows[14]["accounting_notes_ref"] == ref and shared[ref] == _MEMO
    assert "accounting_notes" not in rows[13]
    # 只出现一次的备忘照旧放在行内
    assert rows[7]["accounting_notes"] == "独有口径" and "accounting_notes_ref" not in rows[7]
    assert "accounting_notes" not in rows[31] and "accounting_notes_ref" not in rows[31]


def test_list_books_无共用备忘时不加顶层块():
    out = json.loads(render_compact({"caliber": "list_books", "items": [
        {"id": 1, "name": "甲", "accounting_notes": "甲口径"},
        {"id": 2, "name": "乙", "accounting_notes": "乙口径"},
    ], "total": 2}, tool_name="list_books"))
    assert "shared_accounting_notes" not in out


# ------------------------------------------------------------------ 3 overview 备忘去重

def test_book_overview_备忘不在_notes_里重复():
    out = json.loads(render_compact({
        "caliber": "book_overview",
        "book": {"id": 13, "name": "优舍", "accounting_notes": _MEMO},
        "notes": [f"账套口径备忘：{_MEMO}", "其他提醒"],
    }, tool_name="get_book_overview"))
    assert out["book"]["accounting_notes"] == _MEMO
    assert _MEMO not in out.get("notes", "")
    assert "其他提醒" in out.get("notes", "")


# ------------------------------------------------------------------ 4 收支趋势科目构成

def test_收支趋势科目构成不与笔数同名且折叠全零行():
    out = json.loads(render_compact({
        "caliber": "report", "book_id": 30, "year": 2026,
        "totals": {"income": "1000.00", "expense": "200.00", "net": "800.00", "subjects_included": [
            {"code": "5002", "name": "电费净收益", "income": "1000.00", "expense": "0.00", "subject_count": 1},
            {"code": "5602", "name": "管理费用", "income": "0.00", "expense": "200.00", "subject_count": 40},
            {"code": "5006", "name": "多经收入", "income": "0.00", "expense": "0.00", "subject_count": 8},
        ]},
        "series": [{"period": "2026-01", "income": "1000.00", "expense": "200.00", "net": "800.00",
                    "has_vouchers": True}],
    }, tool_name="income_expense_trend"))
    inc = out["subjects_included"]
    assert [s["sc"] for s in inc] == ["5002", "5602"]
    assert all("cnt" not in s for s in inc)
    assert inc[0]["leaf_subjects"] == 1 and inc[1]["leaf_subjects"] == 40
    assert out["subjects_idle"] == ["5006 多经收入"]


# ------------------------------------------------------------------ 5 batch_query 失败纠偏

def test_batch_query_子调用失败保留候选账套与_next():
    cands = [{"id": 13, "name": "优舍"}, {"id": 14, "name": "优漫"}]
    out = json.loads(render_compact({
        "caliber": "batch_query", "total": 1, "succeeded": 0, "failed": 1,
        "results": [{
            "id": "a", "tool": "find_subjects", "ok": False,
            "error_code": "bad_request",
            "error_message": "账套关键词 '优' 匹配到多本账套，请改传精确的 book id。",
            "error_detail": {"query": "优", "candidates": cands},
            "arguments": {"book": "优", "keyword": "现金"},
        }],
    }, tool_name="batch_query"))
    r = out["results"][0]
    assert r["ok"] is False and r["error"]["code"] == "bad_request"
    assert [c["id"] for c in r["error"]["candidates"]] == [13, 14]
    assert r["next"][0] == {
        "tool": "find_subjects",
        "arguments": {"book": 13, "keyword": "现金"},
        "why": r["next"][0]["why"],
    }


def test_batch_query_旧回执无_detail_仍可渲染():
    out = json.loads(render_compact({
        "caliber": "batch_query", "total": 1, "succeeded": 0, "failed": 1,
        "results": [{"id": "1", "tool": "list_books", "ok": False,
                     "error_code": "forbidden", "error_message": "不允许"}],
    }, tool_name="batch_query"))
    assert out["results"][0]["error"] == {"code": "forbidden", "message": "不允许"}
    assert "next" not in out["results"][0]


# ------------------------------------------------------------------ 6 说明字段名与回包一致

def _descriptions() -> dict[str, str]:
    return {t.name: t.description or "" for t in asyncio.run(mcp_server.list_tools())}


def test_工具说明里的列表字段名与紧凑回包一致():
    if not compact_enabled():  # JSON 模式下说明本就按出参模型写
        return
    desc = _descriptions()
    assert "rows[]" in desc["find_subjects"] and "items[]" not in desc["find_subjects"]
    assert "rows[]" in desc["list_books"] and "items[]" not in desc["list_books"]
    assert "year_closed" in desc["list_books"] and "carried" not in desc["list_books"]
    assert "rows[]" in desc["income_expense_trend"] and "series[]" not in desc["income_expense_trend"]
    assert "rows[]" in desc["get_shared_card_links"] and "links[]" not in desc["get_shared_card_links"]
    # ledger_balance 的「过滤后合计」在紧凑回包里就是 summary
    assert "顶层 summary" in desc["ledger_balance"] and "顶层 filtered" not in desc["ledger_balance"]
    assert "pending_inv" in desc["get_book_overview"]
    assert "unmatched_tx" in desc["get_book_overview"]


# ------------------------------------------------------------------ 7 资金线双侧对齐

def test_双侧对齐取银行流水覆盖的会计期间():
    assert _statement_period_span({"tx_date_min": "2026-10-08", "tx_date_max": "2026-11-27"}) == (
        "2026-10", "2026-11")
    assert _statement_period_span({"tx_date_min": "2026-11-02", "tx_date_max": "2026-11-27"}) == (
        "2026-11", "2026-11")


def test_双侧对齐在无流水或跨度过大时不启用():
    assert _statement_period_span(None) is None
    assert _statement_period_span({"tx_date_min": None, "tx_date_max": None}) is None
    assert _statement_period_span({"tx_date_min": "2022-01-05", "tx_date_max": "2026-11-27"}) is None
    assert _statement_period_span({"tx_date_min": "bad", "tx_date_max": "2026-11-27"}) is None


def test_双侧不传期间时账面侧对齐到对账单月份(db, admin_user):
    """对账单只有 1 月，账套当前期是 2 月：账面侧应按 1 月比，而不是拿 2 月去比 1 月流水。"""
    from tests.mcp_helpers import call_tool, make_principal
    from tests.test_mcp_v2_infrastructure import _setup_ledger_book

    info = _setup_ledger_book(db, admin_user)
    info["p1"].locked = True  # 1 月结账，账套当前期落到 2 月
    db.commit()
    p = make_principal(user_id=admin_user.id)

    both = call_tool("get_fund_line", p, book="物业A", subject_code="100201", side="both")
    comp = both["comparison"]
    # 账面侧只含 1 月：借 5000、贷 800，期末 4200 —— 与银行 1 月流水同一段时间
    assert comp["book_debit"] == "5000.00" and comp["book_credit"] == "800.00"
    assert comp["book_closing"] == "4200.00" and comp["closing_diff_book_minus_bank"] == "0.00"
    notes = " ".join(both.get("notes") or [])
    assert "已对齐到银行流水覆盖的会计期间 2026-01" in notes
    assert "两侧时间范围不同" not in notes

    # 显式传期间时照旧按用户给的期间查，不做自动对齐
    feb = call_tool("get_fund_line", p, book="物业A", subject_code="100201", side="both", period="2026-02")
    assert feb["comparison"]["book_debit"] == "6000.00"
    assert "已对齐" not in " ".join(feb.get("notes") or [])
