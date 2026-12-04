"""出参契约：**产出的键必须被出参模型声明过**。

`_Row` 的配置是 `extra="allow"` —— 那是给「模型加字段之前先保证不炸」留的余量，
代价是**没有人会发现漏声明**：字符串照常进 `structuredContent`，客户端照常能读到，
只有 `tools/list` 里那份 `outputSchema` 少一个键。于是：
调 `get_change_proposal` 拿到的 `company_name` 一直没有声明（2026-12-05 体检
发现），严格按 schema 生成类型/提示的客户端看不到它，写文档的人也不知道它存在。

所以这里逐个把只读工具**真调一遍**，把实际顶层键与出参模型的 `model_fields`
对账；提案列表的 `items[]` 走的是另一份模型（`ProposalSummary`），单独对一次。

**为什么钉顶层就够。** 嵌套结构由 pydantic 校验兜住（类型不对会抛），
而 `extra="allow"` 的漏声明只会发生在「整个键没写」这一层。
"""
from __future__ import annotations

import pytest
from pydantic import BaseModel

from app.core.config import settings
from app.mcp.schemas import ProposalSummary
from app.mcp.tools import (analysis, detail, navigation, proposals, reports,
                           search, sharedcard)

from tests.test_mcp_auth import issue
from tests.test_mcp_self_service import call_tool

MODULES = (navigation, search, detail, analysis, reports, proposals, sharedcard)


@pytest.fixture
def proposals_on(monkeypatch):
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://books.example.com")


@pytest.fixture
def token(client, auth, admin_user, proposals_on):
    return issue(client, auth, admin_user.id, name="契约体检")


def _output_models() -> dict[str, type[BaseModel]]:
    """工具名 → 它声明的出参模型（取自函数返回注解）。"""
    out: dict[str, type[BaseModel]] = {}
    for mod in MODULES:
        for var, val in vars(mod).items():
            fn = getattr(val, "__wrapped__", val)
            ret = getattr(fn, "__annotations__", {}).get("return")
            if isinstance(ret, type) and issubclass(ret, BaseModel):
                out[getattr(val, "name", var)] = ret
    return out


def test_产出的每个顶层键都在出参模型里声明过(
        client, db, book, subjects, admin_user, make_voucher, token):
    make_voucher("2026-03-09", dr=[("560207", "1000.00", "房租")],
                 cr=[("1002", "1000.00", "付款")])

    code, made = call_tool(client, token, "propose_voucher_changes", {
        "book_id": book.id, "reason": "契约体检", "idempotency_key": "contract-1",
        "operations": [{"action": "create_voucher", "voucher_date": "2026-03-10",
                        "entries": [
                            {"subject_id": subjects["560207"].id, "direction": "DEBIT",
                             "amount": "1.00", "summary": "房租"},
                            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
                             "amount": "1.00", "summary": "付款"}]}]})
    assert code == 200 and made.get("proposal"), made

    calls = {
        "accounting_context": {"book_id": book.id},
        "list_periods": {"book_id": book.id},
        "find_subjects": {"book_id": book.id, "keyword": "银行"},
        "list_books": {},
        "ledger_balance": {"book_id": book.id, "period_code": "2026-03"},
        "search_vouchers": {"book_id": book.id, "year": 2026, "include_entries": True},
        "monthly_detail": {"book_id": book.id, "period_code": "2026-03",
                           "code_prefix": "5602"},
        "income_expense_trend": {"book_id": book.id, "year": 2026},
        "render_report": {"book_id": book.id, "period_code": "2026-03",
                          "template_code": "INCOME_SHEET"},
        "get_report_design": {"book_id": book.id, "template_code": "INCOME_SHEET"},
        "global_search": {"book_id": book.id, "query": "房租"},
        "list_fund_sources": {"book_id": book.id},
        "get_account_ledger_line": {"book_id": book.id, "subject_code": "1002",
                                    "period_code": "2026-03"},
        "get_change_proposal": {"proposal_id": made["proposal"]["id"]},
    }
    models = _output_models()
    undeclared: dict[str, list[str]] = {}
    for name, args in calls.items():
        code, out = call_tool(client, token, name, args)
        assert code == 200, (name, out)
        extra = sorted(set(out) - set(models[name].model_fields))
        if extra:
            undeclared[name] = extra

    # 列表分支走另一份模型
    _, listed = call_tool(client, token, "get_change_proposal", {"limit": 5})
    assert listed["items"], listed
    for item in listed["items"]:
        extra = sorted(set(item) - set(ProposalSummary.model_fields))
        if extra:
            undeclared["get_change_proposal.items"] = extra

    assert not undeclared, f"这些键在出参模型里没有声明：{undeclared}"
