"""跨账套查询（``book_ids``）的契约测试。

**这一组要钉住什么。**
跨账套是**只加可选参数**的改动，所以最重的一条是「旧调用一个字节都不变」：
不传 ``book_ids`` 时返回体的键集合与以前逐字相同（``books`` 整个键不出现）。
其余钉的是：

* ``book_id`` 仍是**锚点**：顶层 series / yoy / coverage / template / rows
  与单账套调用完全一致，附加账套只在 ``books[]`` 里；
* **未知不是 0**：附加账套缺年度期间（``NO_PERIOD``）、有期间没科目表
  （``NO_CHART``）都标成未知并带原因，不给一串 0；
* 拒绝路径：空数组、未授权账套（整次拒绝）、超上限、跨账套传账套内 id；
* 审计白名单里记下实际成员集合。
"""
import uuid

import pytest

from app.core.config import settings
from app.mcp.audit import _safe_args
from app.mcp.errors import McpBadRequest
from app.mcp.schemas import IncomeExpenseTrendResult, RenderReportResult
from app.mcp.tools import analysis
from app.models import Book, UserBook
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal

#: 跨账套测试里「顶层字段」—— 这些必须与单账套调用逐字相同。
TREND_TOP_FIELDS = ("year", "series", "yoy", "yoy_basis", "coverage",
                    "carry_forward_excluded")
REPORT_TOP_FIELDS = ("template", "period", "quality", "checks", "columns", "rows",
                     "carry_forward_excluded", "carry_forward_period_amount",
                     "notices", "errors", "include_unposted", "coverage", "caliber")


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _new_book(db, admin_user, *, with_access=True, name="附加账套"):
    """造一本有期间、有标准科目表的账套（可选：给管理员授权）。"""
    from datetime import datetime, timezone

    from app.accounting.periods import create_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart

    tag = uuid.uuid4().hex[:8]
    b = Book(company_name=f"{name}{tag}", name=f"{name}{tag}",
             start_year=2026, start_month=1)
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    if with_access:
        db.add(UserBook(user_id=admin_user.id, book_id=b.id, role="OWNER"))
    db.commit()
    db.refresh(b)
    return b


@pytest.fixture
def other_book(db, admin_user):
    """第二本账（管理员有权限），用来验「逐本给结果」。"""
    return _new_book(db, admin_user)


@pytest.fixture
def other_make(other_book, db, admin_user):
    return build_voucher_factory(db, other_book, admin_user)


# --------------------------------------------------------------------- 契约兼容


def test_不传book_ids时返回体没有books键(db, book, principal):
    """旧调用一个字节都不变：``books`` 整个键不出现（不是空数组）。"""
    assert "books" not in IncomeExpenseTrendResult(
        caliber="report", year=2026, carry_forward_excluded=True).model_dump()
    assert "books" not in RenderReportResult(
        caliber="report", carry_forward_excluded=True,
        template={"id": 1, "code": "BALANCE_SHEET", "name": "表",
                  "type": "BALANCE_SHEET", "builtin": True},
        period={"id": 1, "code": "2026-12", "year": 2026, "month": 12,
                "locked": False}).model_dump()


def test_book_ids只含锚点时按单账套处理(db, book, principal):
    """``book_ids=[book_id]`` 是**空操作** —— 返回体与不传完全一致。"""
    plain = call_tool("income_expense_trend", principal, book_id=book.id, year=2026)
    same = call_tool("income_expense_trend", principal, book_id=book.id, year=2026,
                     book_ids=[book.id, book.id])
    assert same == plain
    assert "books" not in same


# --------------------------------------------------------------------- 趋势


def test_附加账套逐本给结果_顶层仍是锚点(db, book, other_book, make_voucher,
                                     other_make, principal):
    make_voucher("2026-03-08", dr=[("1002", "1000.00", "收")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    other_make("2026-03-09", dr=[("1002", "2000.00", "收")],
               cr=[("5001", "2000.00", "收入")], posted=True)

    anchor_only = call_tool("income_expense_trend", principal, book_id=book.id,
                            year=2026)
    out = call_tool("income_expense_trend", principal, book_id=book.id, year=2026,
                    book_ids=[other_book.id, book.id])

    # 顶层：锚点那本，逐字不变
    for field in TREND_TOP_FIELDS:
        assert out[field] == anchor_only[field], field
    # 附加账套：与它自己单账套调用逐字相同
    member_only = call_tool("income_expense_trend", principal,
                            book_id=other_book.id, year=2026)
    assert len(out["books"]) == 1
    member = out["books"][0]
    assert member["book_id"] == other_book.id
    assert member["status"] == "OK"
    assert member["series"] == member_only["series"]
    assert member["yoy"] == member_only["yoy"]
    assert member["coverage"] == member_only["coverage"]
    # 各本各的数：锚点 1000、附加 2000 —— 工具**不合并**
    assert out["series"][2]["income"] == "1000.00"
    assert member["series"][2]["income"] == "2000.00"
    # 口径说明必须说清「不给合计」
    assert any("跨账套" in n and "不给跨账套合计" in n for n in out["notes"])


def test_附加账套没有该年度期间时是未知不是零(db, book, other_book, principal):
    """锚点有 2027、附加账套只有 2026 ⇒ NO_PERIOD，**不是一串 0**。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    out = call_tool("income_expense_trend", principal, book_id=book.id, year=2027,
                    book_ids=[other_book.id])
    member = out["books"][0]
    assert member["status"] == "NO_PERIOD"
    assert member["series"] == []
    assert member["error"]["code"] == "no_period"
    assert any("未知" in n for n in member["notes"])


def test_附加账套有期间没科目表时是未知不是零(db, other_book, principal):
    """有 2027 的期间、但没装 2027 的科目表 ⇒ NO_CHART。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    # 锚点：2027 的期间 + 科目表都齐
    anchor = _new_book(db, principal_user(db, principal), name="锚点")
    ensure_periods(db, anchor, 2027)
    copy_chart(db, anchor.id, 2026, 2027)
    # 附加账套：只有期间，没有科目表
    ensure_periods(db, other_book, 2027)
    db.commit()

    result = call_tool("income_expense_trend", principal, book_id=anchor.id,
                       year=2027, book_ids=[other_book.id])
    member = result["books"][0]
    assert member["status"] == "NO_CHART"
    assert member["series"] == []
    assert member["error"]["code"] == "no_chart"


def principal_user(db, principal):
    from app.models import SysUser

    return db.get(SysUser, principal.user_id)


# --------------------------------------------------------------------- 趋势：拒绝路径


def test_book_ids空数组报参数错误(db, book, principal):
    failure = call_tool_expect_error("income_expense_trend", principal,
                                     book_id=book.id, year=2026, book_ids=[])
    assert failure.code == "bad_request"
    assert "空数组" in failure.message


def test_未授权的附加账套整次拒绝(db, admin_user, book, principal):
    """附加账套没授权 ⇒ 整次 403，**不返回锚点那半份结果**。"""
    hidden = _new_book(db, admin_user, with_access=False)
    failure = call_tool_expect_error("income_expense_trend", principal,
                                     book_id=book.id, year=2026,
                                     book_ids=[hidden.id])
    assert failure.code == "forbidden"


def test_附加账套超过上限报参数错误(db, other_book, book, principal, monkeypatch):
    monkeypatch.setattr(settings, "mcp_max_cross_books", 1)
    second = _new_book(db, principal_user(db, principal), name="第二本")
    failure = call_tool_expect_error("income_expense_trend", principal,
                                     book_id=book.id, year=2026,
                                     book_ids=[other_book.id, second.id])
    assert failure.code == "bad_request"
    assert "上限" in failure.message


# --------------------------------------------------------------------- 报表


def _render(principal, book_id, **kwargs):
    kwargs.setdefault("template_code", "INCOME_SHEET")
    kwargs.setdefault("period_code", "2026-06")
    return call_tool("render_report", principal, book_id=book_id, **kwargs)


def test_报表跨账套逐本独立渲染_不合并行(db, book, other_book, make_voucher,
                                   other_make, principal):
    make_voucher("2026-03-08", dr=[("1002", "1000.00", "收")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    other_make("2026-03-09", dr=[("1002", "2000.00", "收")],
               cr=[("5001", "2000.00", "收入")], posted=True)

    anchor_only = _render(principal, book.id)
    out = _render(principal, book.id, book_ids=[other_book.id])

    for field in REPORT_TOP_FIELDS:
        assert out[field] == anchor_only[field], field
    member = out["books"][0]
    assert member["status"] == "OK"
    assert member["template"]["builtin"] is True
    assert member["book_id"] == other_book.id
    # 两本账各自的表：行数与锚点相同，但数不同（没有相加）
    assert len(member["rows"]) == len(out["rows"])
    assert member["rows"] != out["rows"]
    assert any("跨账套" in n and "没有合并报表行" in n for n in out["notes"])


def test_报表跨账套拒绝账套内id与缺共同参数(db, book, other_book, principal):
    failure = call_tool_expect_error(
        "render_report", principal, book_id=book.id, template_code="INCOME_SHEET",
        period_code="2026-06", template_id=1, book_ids=[other_book.id])
    assert failure.code == "bad_request" and "template_id" in failure.message

    failure = call_tool_expect_error(
        "render_report", principal, book_id=book.id, template_code="INCOME_SHEET",
        period_code="2026-06", period_id=1, book_ids=[other_book.id])
    assert failure.code == "bad_request" and "period_id" in failure.message

    failure = call_tool_expect_error(
        "render_report", principal, book_id=book.id, template_code="INCOME_SHEET",
        book_ids=[other_book.id])
    assert failure.code == "bad_request" and "period_code" in failure.message

    failure = call_tool_expect_error(
        "render_report", principal, book_id=book.id, period_code="2026-06",
        book_ids=[other_book.id])
    assert failure.code == "bad_request" and "template_code" in failure.message


def test_附加账套没有该期间时报NO_PERIOD(db, book, other_book, principal):
    """锚点有 2027-06、附加账套只有 2026 ⇒ NO_PERIOD，不给空表。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    out = _render(principal, book.id, period_code="2027-06",
                  book_ids=[other_book.id])
    member = out["books"][0]
    assert member["status"] == "NO_PERIOD"
    assert member["rows"] == []
    assert member["error"]["code"] == "no_period"


def test_附加账套质量闸不过按DEGRADED逐本报(db, book, other_book, principal,
                                      monkeypatch):
    """一本不过闸不影响另一本 —— 也不给半张表。"""
    original = analysis._render_one_book

    def fake(tc, book_obj, template, period, **kwargs):
        if book_obj.id == other_book.id:
            raise McpBadRequest(
                "这份报表的质量校验没过", code="constraint_violation",
                detail={"checks": {"balanced": False},
                        "reasons": ["资产负债表不平"]})
        return original(tc, book_obj, template, period, **kwargs)

    monkeypatch.setattr(analysis, "_render_one_book", fake)

    out = _render(principal, book.id, book_ids=[other_book.id])
    assert out["quality"] == "OK"           # 锚点照旧
    member = out["books"][0]
    assert member["status"] == "DEGRADED"
    assert member["quality"] == "DEGRADED"
    assert member["rows"] == []             # 不给可能错的数
    assert member["checks"]["balanced"] is False
    assert "资产负债表不平" in member["notes"]


# --------------------------------------------------------------------- 审计


def test_审计白名单记下实际成员集合():
    """``book_ids`` 要进审计 —— 否则只看到锚点，看不出实际查了哪几本。"""
    assert _safe_args({"book_ids": [1, 2]}) == {"book_ids": ["1", "2"]}
    assert len(_safe_args({"book_ids": list(range(30))})["book_ids"]) == 20
