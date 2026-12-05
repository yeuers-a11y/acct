"""端到端验收：外部 agent 用 MCP 答出计划里的三个示例问题。

计划 §4 给了三个问题，这一组把它们变成**可执行**的断言：

* **Q1** 「最近一笔租金是什么时候付出去的？」
* **Q2** 「有没有付过这个月的电费？」
* **Q3** 「今年收入/费用变化」

另外两条是计划 §6.2 的验收项：

* **可见性随用户同步**：撤销账套授权后，**不重启、不换令牌**，agent 下一次
  调用必须被 403 挡住；
* **多 worker 下会话不错乱**：连续 20 次调用都正常（stateless 模式）。

**为什么这些问题值得单独一组用例。**
它们是「这套东西到底有没有用」的判据 —— 工具能不能列出来不重要，agent
能不能**答对**才重要。而「答对」的判据是**数字与系统界面一致**，所以每条
断言都对着凭证的原始金额写死，而不是对着工具自己的输出写。
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import SysUser, UserBook
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


# --------------------------------------------------------------------- 造数

@pytest.fixture
def principal(admin_user):
    """默认主体：管理员本人（``book`` 夹具已把他授权成 OWNER）。"""
    return make_principal(user_id=admin_user.id, username=admin_user.username)


@pytest.fixture
def rent_voucher(make_voucher):
    """一笔**真付出去**的租金：借 房屋租赁费 / 贷 银行存款。"""
    return make_voucher("2026-09-05",
                        dr=[("560207", "12800.00", "9月房屋租金")],
                        cr=[("1002", "12800.00", "付9月租金")],
                        posted=True, remark="2026年9月租金")


@pytest.fixture
def older_rent_voucher(make_voucher):
    """更早的一笔，用来验「最近一笔」而不是「唯一一笔」。"""
    return make_voucher("2026-06-05",
                        dr=[("560207", "12800.00", "6月房屋租金")],
                        cr=[("1002", "12800.00", "付6月租金")],
                        posted=True, remark="2026年6月租金")


@pytest.fixture
def utility_voucher(make_voucher):
    """一笔 10 月的电费：借 水电费 / 贷 银行存款。"""
    return make_voucher("2026-10-08",
                        dr=[("560206", "3260.00", "10月电费")],
                        cr=[("1002", "3260.00", "付10月电费")],
                        posted=True, remark="2026年10月电费")


# --------------------------------------------------------------------- Q3

def test_Q3_今年收入费用变化(db, book, admin_user, principal, make_voucher):
    """Q3：agent 问今年的收支变化 —— 数字要与凭证对得上。

    造数：1 月收入 82000；3 月收入 50000 + 费用 12000。
    """
    make_voucher("2026-01-10", dr=[("1002", "82000.00", "1月收入")],
                 cr=[("5001", "82000.00", "营业收入")], posted=True)
    make_voucher("2026-03-10", dr=[("1002", "50000.00", "3月收入")],
                 cr=[("5001", "50000.00", "营业收入")], posted=True)
    make_voucher("2026-03-15", dr=[("560207", "12000.00", "3月租金")],
                 cr=[("1002", "12000.00", "付3月租金")], posted=True)

    trend = call_tool("income_expense_trend", principal, book_id=book.id,
                      year=2026)
    assert trend["caliber"] == "report"
    assert trend["carry_forward_excluded"] is True

    by_period = {row["period"]: row for row in trend["series"]}
    assert by_period["2026-01"]["income"] == "82000.00"
    assert by_period["2026-01"]["expense"] == "0.00"
    assert by_period["2026-03"]["income"] == "50000.00"
    assert by_period["2026-03"]["expense"] == "12000.00"
    assert by_period["2026-03"]["net"] == "38000.00"

    total_income = sum(float(row["income"]) for row in trend["series"])
    total_expense = sum(float(row["expense"]) for row in trend["series"])
    assert total_income == 132000.0
    assert total_expense == 12000.0

    # 口径说明必须在 —— agent 要知道这是「报表口径」（排除了结转凭证）。
    # 2026-11-18 起这句在**工具描述**里：notes 只留随本次调用变的信息，
    # 固定口径每次调用复读一遍只是占上下文。
    from app.mcp.tools import analysis as analysis_tool
    assert "排除结转凭证" in analysis_tool.TREND_DESCRIPTION


# --------------------------------------------------------------------- 可见性同步

def test_撤销账套授权后agent立刻被挡住(db, book, admin_user, principal):
    """可见性随用户同步：**不重启、不换令牌**，下一次调用就被 403 挡住。

    这是「令牌 = 绑定用户权限的只读镜像」这条语义的落点。
    """
    from app.mcp import auth as auth_mod

    staff = SysUser(username="mcp_acceptance_user", password_hash="x",
                    real_name="外部 agent 用户", active=True, is_admin=False)
    db.add(staff)
    db.flush()
    link = UserBook(user_id=staff.id, book_id=book.id, role="VIEWER")
    db.add(link)
    db.commit()

    who = make_principal(user_id=staff.id, username=staff.username)
    # 授权在 ⇒ 读得到
    assert call_tool("list_periods", who, book_id=book.id)["items"]

    # 撤销授权 ⇒ 立刻 403
    db.delete(link)
    db.commit()

    failure = call_tool_expect_error("list_periods", who, book_id=book.id)
    assert failure.code == "forbidden"
    assert failure.message == "没有该账套的访问权限"


def test_新增账套授权后agent立刻看得到(db, admin_user, principal):
    """反过来也一样：新增授权 ⇒ agent 立刻能看见。

    凭据的是 ``UserBook`` 那张表，不做任何跨请求缓存。
    """
    from app.models import Book

    staff = SysUser(username="mcp_acceptance_new", password_hash="x",
                    real_name="新增授权用户", active=True, is_admin=False)
    db.add(staff)
    db.flush()
    book = Book(company_name="临时公司", name="临时账套",
                start_year=2026, start_month=1)
    db.add(book)
    db.flush()
    db.commit()

    who = make_principal(user_id=staff.id, username=staff.username)
    failure = call_tool_expect_error("list_periods", who, book_id=book.id)
    assert failure.code == "forbidden"

    db.add(UserBook(user_id=staff.id, book_id=book.id, role="VIEWER"))
    db.commit()

    assert call_tool("list_periods", who, book_id=book.id)["book_id"] == book.id


# --------------------------------------------------------------------- 多 worker

def test_连续二十次调用都正常(client, auth, admin_user, book):
    """stateless 模式：连续 20 次调用不出现会话错乱。

    生产是 4 worker（``scripts/start_server.py``）—— 有状态的 MCP session
    会把 ``initialize`` 与后续调用分散到不同 worker 上，于是「刚初始化完
    就报 session not found」。stateless 模式下每个请求独立建传输。
    """
    from tests.test_mcp_auth import issue, mcp_post

    token = issue(client, auth, admin_user.id)
    for i in range(20):
        r = mcp_post(client, token, "tools/call",
                     {"name": "list_periods", "arguments": {"book_id": book.id}},
                     request_id=i + 1)
        assert r.status_code == 200, f"第 {i + 1} 次调用失败：{r.status_code} {r.text[:200]}"
        payload = json.loads(
            [line for line in r.text.splitlines() if line.startswith("data:")][0][5:])
        assert "result" in payload, f"第 {i + 1} 次调用没有回结果：{payload}"


# --------------------------------------------------------------------- 工具清单

def test_agent能拿到完整的工具清单(client, auth, admin_user, monkeypatch):
    """``tools/list`` 要给得出完整的 23 个工具（开启全部写入开关时）与参数 schema。

    agent 靠这份清单决定「先调哪个、传什么参数」—— 清单不全就等于有工具
    调不到。
    """
    from app.core.config import settings
    from tests.test_mcp_auth import issue, mcp_post

    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_report_writes_enabled", True)
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)

    token = issue(client, auth, admin_user.id)
    r = mcp_post(client, token, "tools/list")
    assert r.status_code == 200
    payload = json.loads(
        [line for line in r.text.splitlines() if line.startswith("data:")][0][5:])
    tools = payload["result"]["tools"]
    names = {t["name"] for t in tools}
    assert names == {
        "global_search",
        "list_books", "list_periods", "find_subjects", "search_vouchers",
        "ledger_balance", "monthly_detail",
        "get_fund_line", "income_expense_trend", "render_report", "accounting_context",
        "list_fund_sources", "get_shared_card_ledger_line",
        "get_account_ledger_line", "get_shared_card_voucher_links",
        "link_shared_card_vouchers", "unlink_shared_card_vouchers",
        "propose_voucher_changes", "propose_accounting_changes",
        "get_change_proposal",
        "get_report_design", "modify_report",
        "update_book_notes",
    }
    for tool in tools:
        assert tool.get("description"), f"工具 {tool['name']} 没有说明"
