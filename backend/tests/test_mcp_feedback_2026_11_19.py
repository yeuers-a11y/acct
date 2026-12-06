"""MCP 外部使用者反馈（2026-11-19）里**已实施**的那几条。

反馈文档（``docs/MCP外部反馈_triage_20261119.md``）逐条判定了「成立 / 已修过 /
不成立 / 不建议做」。这一组只钉**本轮改了行为**的两条：

* **B1 分页自描述** —— 页长被上限夹住、返回体过大被截成预览时，调用方要能
  从返回体自己算出「还有几页」。以前只有 ``page_size`` 一个数：带
  ``include_entries`` 的页超过返回体阈值会被截成前 20 张预览，看起来像
  「页长悄悄变成了 20」，调用方按它估调用次数就会多算好几倍；
* **B3 被忽略的参数显式说** —— 科目登记在共享卡上时 ``get_fund_line`` 会自动
  改道成整张卡，此时 ``from_date/to_date`` 不生效。以前只有一句 ``notes``
  （人读得到、脚本读不到），现在同时进 ``ignored_params``。
"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models import Subject
from tests.mcp_helpers import call_tool, make_principal, period_rows_of, rows_of


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _vouchers(make_voucher, count: int) -> None:
    for day in range(1, count + 1):
        make_voucher(f"2026-10-{day:02d}",
                     dr=[("560207", "100.00", f"租金{day}")],
                     cr=[("1002", "100.00", "付款")], posted=True)


# ------------------------------------------------------------------ B1 分页自描述


def test_页长超上限要说清被夹住(db, book, make_voucher, principal):
    """``page_size=500`` ⇒ 实际页长是服务端上限，并标明是谁夹的。

    以前 schema 里只有一个「超限会被夹住」——没有上限数字，也没有回显，
    调用方只能按失败的页数去猜。
    """
    _vouchers(make_voucher, 1)

    out = call_tool("search_vouchers", principal, book_id=book.id,
                    year=2026, page_size=500)

    paging = out["paging"]
    assert paging["page_size_requested"] == 500
    assert paging["page_size_effective"] == settings.mcp_max_page_size
    assert paging["capped_by"] == "max_page_size"
    assert paging["returned"] == len(out["items"])
    assert paging["total"] == out["total"] == 1
    assert paging["has_more"] is False


def test_分页块能自己算出还有没有下一页(db, book, make_voucher, principal):
    """3 张凭证、页长 2 ⇒ 第 1 页 has_more=true，第 2 页 false。"""
    _vouchers(make_voucher, 3)

    first = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                      page_size=2, page=1)
    assert first["paging"] == {
        "page": 1, "page_size_requested": 2, "page_size_effective": 2,
        "returned": 2, "total": 3, "has_more": True, "capped_by": None,
        "truncated": False,
    }

    second = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                       page_size=2, page=2)
    assert second["paging"]["returned"] == 1
    assert second["paging"]["has_more"] is False


def test_余额与月度明细也带同一套分页块(db, book, make_voucher, principal):
    """分页块不是 search_vouchers 独有 —— 所有分页工具一个形状。"""
    _vouchers(make_voucher, 2)

    balance = call_tool("ledger_balance", principal, book_id=book.id,
                        period_code="2026-10", page_size=2)
    assert balance["paging"]["returned"] == len(rows_of(balance)) <= 2
    assert balance["paging"]["total"] == balance["total"]
    assert balance["paging"]["page_size_effective"] == 2

    detail = call_tool("query_ledger_detail", principal, book_id=book.id,
                       period_code="2026-10", code_prefix="5602", page_size=1)
    assert detail["paging"]["returned"] == len(rows_of(detail)) == 1
    assert detail["paging"]["total"] == 2
    assert detail["paging"]["has_more"] is True

    subjects = call_tool("find_subjects", principal, book_id=book.id,
                         year=2026, page_size=2)
    assert subjects["paging"]["returned"] == len(subjects["items"])
    assert subjects["paging"]["total"] == subjects["total"]


def test_账户账面线也带分页块(db, book, make_voucher, principal):
    _vouchers(make_voucher, 2)
    subject_id = db.scalar(select(Subject.id).where(
        Subject.book_id == book.id, Subject.year == 2026, Subject.code == "1002"))

    out = call_tool("query_ledger_detail", principal, book_id=book.id,
                    subject_id=subject_id, period_code="2026-10", page_size=1)

    assert out["paging"]["returned"] == len(rows_of(out)) == 1
    assert out["paging"]["total"] == 2
    assert out["paging"]["has_more"] is True


def test_结转默认值差异写在两个工具的说明里():
    """B4：默认值确实三套，但**不改默认**（会动既有调用方口径）。

    所以至少要在说明里写清「另一个工具默认相反」—— 同一笔收入两边数不一样
    时，agent 得先想到是这个差。
    """
    from app.mcp.tools import balance, ledger_detail

    assert "query_ledger_detail" in balance.ledger_balance.__doc__
    assert "相反" in balance.ledger_balance.__doc__
    assert "search_vouchers" in ledger_detail.query_ledger_detail.__doc__
    assert "相反" in ledger_detail.query_ledger_detail.__doc__
