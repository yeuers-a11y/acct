"""2026-12-05 真实使用测试第 1 轮（3 个样本）驱动的 MCP 整改测试。

本轮是**真实使用**：3 个问题（装修押金未退 / 某人还欠多少 / 某部门每月租金与管理费）
分别交给 3 个子代理，**不给任何背景线索**，让它们自己用 MCP 工具找答案。三份反馈里
反复出现、且能在代码与实测里复现的问题，这一轮就修：

1. **artifact 链接 404**（``app/mcp/artifacts.py`` + ``app/mcp/asgi.py``）：
   工具交给用户的下载链接是 ``/api/api/mcp/artifacts/…``，那个地址真的 404
   （见 ``tests/test_mcp_artifacts.py`` 里新加的两条）；
2. **合并凭证的命中金额看不见**（``global_search``）：一张凭证里几十个租户时，
   ``total_debit`` 是整张的合计，agent 会把几十万当成「这个租户的钱」；
   现在补 ``matched_debit`` / ``matched_credit``；
3. **出参数组键名没写在说明里**：``items[]`` / ``rows[]`` / ``sources[]`` 四套并存，
   三个子代理全部先读错键名、白跑一轮 —— 现在每个工具的说明里都写明自己的键名；
4. **科目主键字段名两套**（``id`` / ``subject_id``）：``find_subjects`` 给 ``id``，
   余额表给 ``subject_id`` —— 现在 ``find_subjects`` 也给 ``subject_id``（同一个值）；
5. **``entries_filter=match_only`` 的分录是「任一命中」**，会把同一张合并凭证里
   别的租户的分录带进来（凭证级才是 AND）—— 说明里写清了，每条分录还给出
   ``matched_tokens``（它实际命中了哪几个词元）；
6. **零余额行被静默省略**：只说「省略了 2 行」，分不清「余额是 0」还是「没查到」
   —— 现在点名是哪两个科目；
7. **跨年改名查不出来**：同一个科目在旧年度叫「应付账款装修押金」、新年份叫
   「应付账款押金」，用旧名查当年只会命中一个无关的遗留科目 —— 现在
   ``find_subjects`` 会把同一关键词在其它年度的命中数说出来。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.accounting.periods import create_periods, ensure_periods
from app.accounting.years import copy_chart, ensure_book_year
from app.models import Book, Subject, UserBook
from app.seed.chart_of_accounts import install_chart
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _book_2025(db, user):
    """造一本 2025 起账、跨到 2026 的账（科目表每年各一份）。"""
    tag = uuid.uuid4().hex[:6]
    b = Book(company_name=f"跨年公司{tag}", name=f"跨年账{tag}",
             start_year=2025, start_month=1)
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2025)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=user.id, book_id=b.id, role="OWNER", archived=False))
    db.flush()
    return b


def test_全局凭证预览给命中金额_不是整张合计(db, book, admin_user, make_voucher, principal):
    """合并凭证里一个租户的钱 ≠ 整张凭证的合计。

    真实场景：一张凭证里几十个租户的租金一起记。``total_debit`` 是整张的
    几十万，agent 只看它就会把别人的钱算进这个租户名下。
    """
    make_voucher(
        "2026-05-10",
        dr=[("1002", "3000.00", "收2026年5月房租")],
        cr=[("560207", "1000.00", "房租2026-05/陆三"),
            ("560207", "2000.00", "房租2026-05/李四")],
        posted=True,
    )
    out = call_tool("global_search", principal, query="李四", limit=5)
    assert out["voucher_total"] == 1
    hit = out["vouchers"][0]
    assert hit["total_debit"] == "3000.00", "整张凭证的借方合计是 3000"
    assert hit["matched_debit"] == "0.00"
    assert hit["matched_credit"] == "2000.00", "命中的是李四那一条 2000"


def test_find_subjects同时给id与subject_id(db, book, principal):
    """科目主键两个字段名都在（同一个值）—— 取哪个都不会读到 undefined。"""
    out = call_tool("find_subjects", principal, book_id=book.id, year=2026,
                    keyword="银行存款")
    assert out["total"] > 0
    for item in out["items"]:
        assert item["subject_id"] == item["id"]


def test_find_subjects跨年度关键词命中分布进说明(db, admin_user, principal):
    """同一个科目跨年改过名 —— 用旧名查当年时要说清「别的年度才有」。"""
    b = _book_2025(db, admin_user)
    s = db.scalar(select(Subject).where(
        Subject.book_id == b.id, Subject.year == 2025, Subject.code == "2202"))
    assert s is not None
    s.name = "应付账款装修押金"
    db.flush()
    ensure_periods(db, b, 2026)
    copy_chart(db, b.id, 2025, 2026)
    db.commit()

    out = call_tool("find_subjects", principal, book_id=b.id, year=2026,
                    keyword="装修押金")
    joined = " ".join(out["notes"])
    assert "2025" in joined, f"其它年度的命中数要出现在说明里：{out['notes']}"
    assert "装修押金" in joined or "改名" in joined


def test_余额表省略的零余额行要点名(db, book, principal):
    """省略了哪两个科目，要写出来 —— 分不清「余额 0」和「没查到」。"""
    out = call_tool("find_subjects", principal, book_id=book.id, year=2026,
                    code_prefix="2202", only_leaf=True, page_size=200)
    assert out["total"] > 0
    subject_id = out["items"][0]["subject_id"]
    code = out["items"][0]["code"]
    bal = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-03", subject_ids=[subject_id])
    joined = " ".join(bal["notes"])
    assert code in joined, f"被省略的零余额行要点名：{bal['notes']}"


def test_match_only分录带matched_tokens(db, book, admin_user, make_voucher, principal):
    """match_only 的分录是「任一命中」—— 每条要能看出自己命中了哪几个词元。"""
    make_voucher(
        "2026-06-10",
        dr=[("1002", "3000.00", "收租")],
        cr=[("560207", "1000.00", "装修押金/王五"),
            ("560207", "2000.00", "房租/张三")],
        posted=True,
    )
    out = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                    any_keyword="张三 装修", include_entries=True,
                    entries_filter="match_only")
    assert out["total"] == 1
    tokens_by_summary = {
        e["summary"]: e.get("matched_tokens") for e in out["items"][0]["entries"]
    }
    assert tokens_by_summary["装修押金/王五"] == ["装修"], "只命中一个词元，要说清楚"
    assert tokens_by_summary["房租/张三"] == ["张三"]


@pytest.mark.parametrize("tool,key", [
    ("list_books", "items[]"),
    ("list_periods", "items[]"),
    ("find_subjects", "items[]"),
    ("search_vouchers", "items[]"),
    ("ledger_balance", "rows[]"),
    ("monthly_detail", "rows[]"),
    ("list_fund_sources", "sources[]"),
    ("get_fund_line", "rows[]"),
    ("get_account_ledger_line", "rows[]"),
])
def test_工具说明写了出参数组键名(tool, key):
    """出参的数组键名必须写在说明里 —— agent 没有别的办法知道它叫什么。"""
    from tests.mcp_helpers import tool_fn
    doc = (tool_fn(tool).__doc__ or "")
    assert key in doc, f"{tool} 的说明里没有 {key}"


def test_每个查询工具都说了自己的数组键名():
    """清单级把关：出参里只要有一个数组，说明里就得点出它的键名。"""
    from app.mcp.schemas import (
        FindSubjectsResult,
        FundLineResult,
        FundSourceListResult,
        GlobalSearchResult,
        LedgerBalanceResult,
        ListBooksResult,
        ListPeriodsResult,
        MonthlyDetailResult,
        SearchVouchersResult,
    )
    from tests.mcp_helpers import tool_fn
    pairs = [
        ("list_books", ListBooksResult, "items"),
        ("list_periods", ListPeriodsResult, "items"),
        ("find_subjects", FindSubjectsResult, "items"),
        ("search_vouchers", SearchVouchersResult, "items"),
        ("ledger_balance", LedgerBalanceResult, "rows"),
        ("monthly_detail", MonthlyDetailResult, "rows"),
        ("list_fund_sources", FundSourceListResult, "sources"),
        ("get_fund_line", FundLineResult, "rows"),
    ]
    for name, model, key in pairs:
        doc = (tool_fn(name).__doc__ or "")
        assert f"{key}[]" in doc, f"{name} 的说明里没有 {key}[]"
