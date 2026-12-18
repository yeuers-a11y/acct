"""MCP 调用方实测优化第二轮（2026-12-18）回归。

1. ``render_report`` 没给模板 / 模板写错：报错带本账套可用模板与改好参数的 next；
   模板**名称**或小写编码唯一命中时直接用；
2. ``global_search`` 发票行：与 cp / 本账套同名的购销方、与 items[0] 相同的 item 不再重复；
3. ``global_search.touched_subjects`` 按（账套, 科目编码）跨年合并计数 —— 同一铺位
   科目每年一个新 id，按 id 计数会让多年持续挂账的科目输给某一年集中命中的旧科目。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from app.mcp.compact import render_compact
from app.models import Book, UserBook
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id)


# ------------------------------------------------------------------ 1 报表模板

def test_报表没给模板时列出可用模板(db, book, principal):
    failure = call_tool_expect_error("render_report", principal, book=book.id, period="2026-01")
    detail = (failure.result.structured_content or {}).get("error", {}).get("detail") or {}
    codes = {t["code"] for t in detail.get("templates", [])}
    assert {"INCOME_SHEET", "BALANCE_SHEET"} <= codes


def test_报表模板写错时紧凑错误给出改用_template_id_的_next(db, book, principal):
    failure = call_tool_expect_error("render_report", principal, book=book.id,
                                     template_code="NO_SUCH", period="2026-01")
    assert failure.code == "not_found"
    out = json.loads(render_compact(
        failure.result.structured_content, tool_name="render_report",
        call_args={"book": book.id, "template_code": "NO_SUCH", "period": "2026-01"}))
    assert out["error"]["templates"], out
    nxt = out["next"][0]
    assert nxt["tool"] == "render_report" and "template_id" in nxt["arguments"]
    assert "template_code" not in nxt["arguments"]


def test_报表模板按名称或小写编码识别(db, book, principal):
    by_lower = call_tool("render_report", principal, book=book.id,
                         template_code="income_sheet", period="2026-01")
    assert by_lower["template"]["code"] == "INCOME_SHEET"
    by_name = call_tool("render_report", principal, book=book.id,
                        template_code="利润表", period="2026-01")
    assert by_name["template"]["code"] == "INCOME_SHEET"


# ------------------------------------------------------------------ 2 发票行去冗余

def test_发票行不重复对方单位_本方与首个项目():
    out = json.loads(render_compact({
        "caliber": "global_search", "query": "电费",
        "invoices": [{
            "invoice_id": 1, "book_id": 7, "book_name": "星悦荟", "company_name": "泉州星悦荟有限公司",
            "invoice_no": "001", "invoice_type": "OUTPUT", "recorded": False,
            "counterparty": "某餐厅", "seller_name": "泉州星悦荟有限公司", "buyer_name": "某餐厅",
            "total_incl_tax": "100.00", "item_preview": "*供电*电费",
            "items": ["*供电*电费", "*水冰雪*水费"],
        }, {
            "invoice_id": 2, "book_id": 7, "book_name": "星悦荟", "company_name": "泉州星悦荟有限公司",
            "invoice_no": "002", "invoice_type": "INPUT", "recorded": False,
            "counterparty": "供电公司", "seller_name": "供电公司", "buyer_name": "代付方某公司",
            "total_incl_tax": "50.00", "item_preview": "*供电*电费", "items": ["*供电*电费"],
        }],
    }, tool_name="global_search"))
    a, b = out["invoices"]
    assert a["cp"] == "某餐厅" and "seller" not in a and "buyer" not in a
    assert "item" not in a and a["items"][0] == "*供电*电费"
    # 购方不是本账套、也不是 cp —— 这是额外信息，要留着
    assert "seller" not in b and b["buyer"] == "代付方某公司"
    assert b["item"] == "*供电*电费" and "items" not in b


# ------------------------------------------------------------------ 3 touched 跨年合并

def _two_year_book(db, admin_user):
    from app.accounting.periods import ensure_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart

    book = Book(company_name="跨年合并公司", name="跨年合并账套", start_year=2025, start_month=1)
    db.add(book)
    db.flush()
    for year in (2025, 2026):
        ensure_periods(db, book, year)
        install_chart(db, book.id, year)
        by = ensure_book_year(db, book, year)
        by.init_subjects_at = datetime.now(timezone.utc)
        by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
    db.commit()
    db.refresh(book)
    return book


def test_touched_subjects_同编码跨年合并计数(db, admin_user, principal):
    book = _two_year_book(db, admin_user)
    mk = build_voucher_factory(db, book, admin_user)
    # 1122：2025、2026 各 2 笔（合计 4）；2203：只在 2025 有 3 笔。
    for d in ("2025-03-01", "2025-04-01", "2026-03-01", "2026-04-01"):
        mk(d, dr=[("1122", "100.00", "应收王五铺租")], cr=[("1002", "100.00", "收款")])
    for d in ("2025-05-01", "2025-06-01", "2025-07-01"):
        mk(d, dr=[("1002", "50.00", "收款")], cr=[("2203", "50.00", "预收王五铺租")])

    out = call_tool("global_search", principal, query="王五", book=book.id, scopes=["vouchers"])
    top = out["touched_subjects"][0]
    assert top["code"] == "1122", out["touched_subjects"]
    assert top["hit_entries"] == 4 and top["hit_vouchers"] == 4
    assert top["year"] == 2026 and top["years"] == [2025, 2026]
    assert [t["code"] for t in out["touched_subjects"]].count("1122") == 1
