"""使用者评估：导航进度、账户完整性、资金线排序与错误的客户端可读性。"""
import json

import pytest
from fastapi import HTTPException
from mcp.types import CallToolResult

from app.mcp.schemas import FundLineRow
from app.mcp.tools import fund_line as detail, sharedcard
from tests.mcp_helpers import call_tool, make_ctx, make_principal
from tests.test_mcp_tools_fundline import _account, _statement
from tests.test_mcp_client_e2e import _run_client, token  # noqa: F401


@pytest.fixture
def principal(admin_user):
    return make_principal(admin_user.id, admin_user.username)


def test_list_books_posting_counts_match_context(book, principal, make_voucher):
    make_voucher("2026-07-01", dr=[("1122", 100, "应收")],
                 cr=[("1002", 100, "收款")], posted=True)
    make_voucher("2026-07-02", dr=[("1122", 200, "应收")],
                 cr=[("1002", 200, "收款")], posted=False)
    listing = call_tool("list_books", principal)
    row = next(item for item in listing["items"] if item["id"] == book.id)
    year = row["years"][0]
    context = call_tool("get_book_overview", principal, book_id=book.id)
    assert year["vouchers"] == 2
    assert "posted_vouchers" not in year and "unposted_vouchers" not in year
    assert year["vouchers"] == context["years"][0]["vouchers"]
    assert "posted_vouchers" not in context["years"][0]
    assert "unposted_vouchers" not in context["years"][0]
    assert "step" not in row["init"]
    assert row["init"]["subjects_ready"] is True


def test_fund_sources_include_accounts_without_statements(db, book, principal, monkeypatch):
    account = _account(db, book)
    # 导航不能为了列账户把所有流水加载、去重和对账一遍。
    monkeypatch.setattr(detail.fundline, "account_line", lambda *a, **k: pytest.fail("扫描了资金线"))
    result = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])
    source = next(row for row in result["fund_sources"] if row["subject_id"] == account.id)
    assert source["subject_name"] == "基本户"
    assert source["has_statement"] is False
    assert source["statement_note"] == "未导入对账单"
    assert source["account_no"] == ""
    account.active = False
    db.commit()
    result = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])
    assert all(row["subject_id"] != account.id for row in result["fund_sources"])


def test_fund_sources_keep_statement_after_cross_year_rename(db, book, principal):
    from sqlalchemy import select
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart
    from app.models import Subject

    account = _account(db, book)
    _statement(db, book, account)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    new_account = db.scalar(select(Subject).where(Subject.book_id == book.id,
                                                  Subject.year == 2027, Subject.code == account.code))
    new_account.code = "100299"
    db.commit()
    sources = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])["fund_sources"]
    bank = [row for row in sources if row["kind"] == "ACCOUNT" and row["book_id"] == book.id]
    assert len(bank) == 1
    assert bank[0]["subject_id"] == new_account.id
    assert bank[0]["subject_year"] == 2027
    assert bank[0]["has_statement"] is True
    assert bank[0]["account_no"] == "62220001"
    new_account.active = False
    db.commit()
    sources = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])["fund_sources"]
    assert not [row for row in sources if row["kind"] == "ACCOUNT" and row["book_id"] == book.id]


def test_fund_sources_metadata_and_descending_page(db, book, principal):
    account = _account(db, book)
    _statement(db, book, account)
    sources = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])["fund_sources"]
    source = next(row for row in sources if row["subject_id"] == account.id)
    assert source["has_statement"] is True
    assert source["subject_name"] == "基本户"
    assert source["account_no"] == "62220001"
    args = dict(source_id=source["id"], page_size=1)
    asc = call_tool("get_fund_line", principal, **args)
    desc = call_tool("get_fund_line", principal, order="desc", **args)
    assert asc["rows"][0]["tx_date"] == "2026-07-01"
    assert desc["rows"][0]["tx_date"] == "2026-07-02"
    assert desc["rows"][0]["balance"] == "900.00"
    assert desc["bank_account_no"] == "62220001"
    assert desc["summary"] == asc["summary"]
    # 流水行 status 说明已关联凭证含义，不混淆为凭证记账状态
    status_doc = FundLineRow.model_fields["status"].description
    assert "已关联凭证" in status_doc
    assert "matched_voucher_status" not in desc["rows"][0]
    assert not {"ownership", "owner_name", "owner_book_id", "reconciled"} & desc["rows"][0].keys()


def test_fund_sources_statement_count_dedupes_id_and_code_match(db, book, principal):
    account = _account(db, book)
    _statement(db, book, account)

    sources = call_tool(
        "get_book_overview", principal, book=book.id, include=["fund_sources"])[
            "fund_sources"]
    source = next(row for row in sources if row["subject_id"] == account.id)

    assert source["has_statement"] is True
    assert source["statement_count"] == 1


@pytest.mark.parametrize("page, expected", [(1, [5, 4]), (2, [3, 2]), (3, [1]), (4, [])])
@pytest.mark.parametrize("requested_size", [2, 3])
def test_shared_bank_line_descending_pages(book, principal, monkeypatch, page, expected, requested_size):
    rows = [{"id": str(i), "tx_date": f"2026-07-{i:02d}", "tx_time": "", "direction": "IN",
             "amount": "1.00", "balance": str(i), "summary": "", "purpose": "",
             "counterparty": "", "ownership": "", "owner_name": ""} for i in range(1, 6)]

    def fund_line(tc, card_id, *, month=None, page=1, page_size=50, order="asc", **_):
        size = min(page_size, 2)
        start = (page - 1) * size
        # 顺序由 service 负责（工具层只透传 order），桩里照着实现倒序分页。
        ordered = rows[::-1] if order == "desc" else rows
        return {"rows": ordered[start:start + size], "total": 5,
                "page": page, "page_size": size,
                "chain": {"ok": True}, "totals": {"income": "5.00"}}

    monkeypatch.setattr(sharedcard, "fund_line_of", fund_line)
    result = call_tool("get_fund_line", principal, source_id="shared_card:1",
                       order="desc", page=page, page_size=requested_size)
    assert [int(row["id"]) for row in result["rows"]] == expected
    assert result["summary"]["income_total"] == "5.00"
    assert result["page"] == page and result["total"] == 5


def test_shared_ownership_false_is_not_omitted():
    row = FundLineRow(reconciled=False, owner_book_id=12, owner_name="公司", ownership="MANUAL")
    assert row.model_dump()["reconciled"] is False
    assert row.model_dump()["owner_book_id"] == 12


def test_missing_shared_capability_returns_not_supported(db, principal, monkeypatch):
    from app.sharedcard.access import grant_sharedcard_access

    # 先过授权这道门，才轮得到「能力不可用」那条 —— 没授权是 404，不是这里。
    grant_sharedcard_access(db, principal.user_id, granted_by=principal.user_id)

    def unavailable(*args, **kwargs):
        raise HTTPException(503, "请升级到 2.4.0")
    # 503 由 ``_host_error`` 翻成 not_supported，并换成宿主自己的话。
    monkeypatch.setattr(sharedcard.service, "ledger_line", unavailable)
    result = detail.get_fund_line(ctx=make_ctx(principal), card_id=1, side="book")
    assert isinstance(result, CallToolResult) and result.is_error
    payload = result.structured_content
    assert payload["error"]["code"] == "not_supported"
    assert payload["error"]["message"] == "共享卡对账功能尚未在当前部署中启用，请联系管理员。"
    assert "2.4.0" not in json.dumps(payload, ensure_ascii=False)
    assert json.loads(result.content[0].text) == payload


def test_sdk_client_cross_year_subject_id_gets_structured_error(token, book, db, subjects):
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    _, _, result = _run_client("http://testserver/api/mcp", token,
                               {"book_id": book.id, "year": 2027,
                                "subject_ids": [subjects["1002"].id]},
                               tool_name="search_vouchers")
    assert result.is_error
    payload = result.structured_content
    assert payload["error"]["code"] == "bad_request"
    assert "2026" in payload["error"]["message"] and "2027" in payload["error"]["message"]
    err_data = json.loads(result.content[0].text)
    assert err_data["error"]["code"] == "bad_request"
    assert "2026" in err_data["error"]["message"] and "2027" in err_data["error"]["message"]


def test_shared_permission_and_card_not_found_stay_distinct():
    denied = sharedcard._host_error(HTTPException(403, "无权限"))
    private = sharedcard._host_error(HTTPException(404, "不存在或不属于你"))
    assert denied.code == "forbidden"
    assert private.code == "not_found"


def test_sdk_client_invalid_granularity_gets_structured_error(token, book):
    _, _, result = _run_client("http://testserver/api/mcp", token,
                               {"book_id": book.id, "year": 2026, "granularity": "week"},
                               tool_name="income_expense_trend")
    assert result.is_error
    assert result.structured_content["caliber"] == "error"
    assert result.structured_content["error"]["code"] == "bad_request"
    assert "month" in result.structured_content["error"]["message"]
    err_data = json.loads(result.content[0].text)
    assert err_data["error"]["code"] == "bad_request"
    assert "month" in err_data["error"]["message"]
    assert "month" in (err_data["error"].get("valid") or [])
