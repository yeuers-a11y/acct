"""2026-12-05 真实使用测试**第 5 轮**（3 个样本）驱动的 MCP 整改测试。

第 5 轮问的是三类**跨口径、跨账套**的问题：云座2号 8 层与 9 层东今年各收了多少租金、
星悦荟商管今年的现金余额与去年年底比是多了还是少了、老街珠宝今年卖的金银首饰里
按克算与按件算各占多少。三个子代理仍然**不给任何背景线索**。这一轮暴露出来的
问题与修法：

1. **「今年的现金余额」没有定稿这件事没人说**（``ledger_balance``）：报表有
   ``caliber_label``，余额表没有 —— 而余额表才是问现金时第一个调的工具。现在两边
   共用同一份口径文案；
2. **期初余额被当成年初余额**（``ledger_balance``）：opening 是**本次区间第一期的
   期初**（= 上一期期末），查 2026-12 拿到的是 2026-11 月末的数。现在说明写死；
3. **含结转口径下，收入科目的期末余额是 0.00**（``ledger_balance``）：那是
   「期间损益结转」把它冲掉了，不是「没有收入」。现在 notes 里点名；
4. **逐期行的 closing 带符号、行上的 closing 不带**（``ledger_balance``）：同一个
   返回体里两种含义，方向要自己推。现在逐期行也给 ``side``；
5. **账套名搜不到就卡住**（``list_books``）：keyword 只搜账套名/公司名/别名/口径备忘，
   **不搜科目表** —— 找「云座2号」必然 0 条。现在 notes 指路 ``find_subjects``；
6. **跨账套查科目只给一坨扁平列表**（``find_subjects``）：实测「云座2号」命中 641 条、
   分属多本账，只看总数不知道该去哪本账。现在给 ``by_book`` 命中分布；
7. **分组查询的分页提示会误导**（``search_vouchers``）：分组是对**全部命中凭证**算的，
   不是本页这 50 张 —— 不说清楚会被当成全量样本。现在 notes 点破；
8. **批量凭证的对侧科目是整张的**（``get_account_ledger_line``）：实测租金账的月租凭证
   一张几十个租户，某一行的「对侧科目」列出来的却是别人的租户。现在说明这一点。
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import Subject
from tests.mcp_helpers import call_tool, make_principal, period_rows_of, rows_of


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _money(value) -> Decimal:
    return Decimal(str(value or 0))


def _leaf_id(db, book, code: str, year: int = 2026) -> int:
    subject = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == year, Subject.code == code))
    assert subject is not None, f"科目表里没有 {code}"
    return subject.id


def _leaf_codes(db, book, codes: list[str], year: int = 2026) -> list[str]:
    """确认这几个编码在科目表里是**末级**（凭证只能挂末级科目）。"""
    rows = db.scalars(select(Subject).where(
        Subject.book_id == book.id, Subject.year == year,
        Subject.code.in_(codes))).all()
    found = {r.code for r in rows}
    missing = [c for c in codes if c not in found]
    assert not missing, f"科目表里没有 {missing}"
    return list(codes)


# --------------------------------------------------------------------- 1~4. 余额表


def test_余额表给口径标签(db, book, make_voucher, principal):
    """「今年的现金余额」能不能定稿，要在返回体里看得见。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=False)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-03")
    assert "草稿口径" in out["caliber_label"], out["caliber_label"]
    assert "未记账" in out["caliber_label"], out["caliber_label"]

    final = call_tool("ledger_balance", principal, book_id=book.id,
                      period_code="2026-03", include_unposted=False)
    assert "已记账口径" in final["caliber_label"], final["caliber_label"]


def test_余额表说清期初不是年初():
    """opening 是区间第一期的期初 —— 不说清就会被当年初余额用。

    **这是静态口径，写在工具说明里**（一条口径只说一次：静态事实进说明，
    本次调用特有的事实进 notes）—— 所以这里查说明，不查回包。
    """
    from tests.mcp_helpers import tool_fn
    desc = tool_fn("ledger_balance").__doc__ or ""
    assert "不是年初余额" in desc, desc[:400]


def test_余额表点名结转冲平(db, book, make_voucher, principal):
    """含结转口径下收入科目的期末余额是 0.00 —— 那不是「没有收入」。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=True)
    make_voucher("2026-03-31", dr=[("5001", "3000.00", "期间损益结转")],
                 cr=[("3103", "3000.00", "期间损益结转")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-03", subject_ids=[_leaf_id(db, book, "5001")])
    row = rows_of(out)[0]
    assert row["contains_carry_forward"] is True, row
    assert any("含结转" in note and "冲平" in note for note in out["notes"]), \
        out["notes"]


def test_逐期行也给方向(db, book, make_voucher, principal):
    """逐期行的 closing 带符号 —— 方向要看得见，不能自己推。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    from_period_code="2026-01", code_prefix="5001",
                    group_by_period=True)
    assert period_rows_of(out), out
    for row in period_rows_of(out):
        assert row.get("side") in ("借", "贷", "平"), row


# --------------------------------------------------------------------- 5~6. 定位


def test_账套清单搜不到时指路到科目表(db, book, principal):
    """keyword 不搜科目表 —— 找铺位名时这里必然 0 条，要指路。"""
    out = call_tool("list_books", principal, keyword="压根不存在的铺位")
    assert out["total"] == 0
    assert any("find_subjects" in note for note in out["notes"]), out["notes"]


def test_跨账套查科目给账套分布(db, book, principal):
    """命中几百条时，先要知道它们分属哪几本账。"""
    out = call_tool("find_subjects", principal, keyword="费用", page_size=5)
    by_book = out.get("by_book")
    assert by_book, "跨账套查科目要给账套分布"
    assert any(item["book_id"] == book.id for item in by_book), by_book
    assert all("count" in item and item["count"] > 0 for item in by_book), by_book
    assert any("命中分布" in note for note in out["notes"]), out["notes"]


# --------------------------------------------------------------------- 7. 分组查询


def test_分组查询说明分组覆盖全部命中凭证(db, book, make_voucher, principal):
    """分组是对全部命中凭证算的 —— 不说清楚会被当成本页样本。"""
    make_voucher("2026-03-08", dr=[("1002", "100.00", "收款一")],
                 cr=[("5001", "100.00", "收入一")], posted=True)
    make_voucher("2026-03-09", dr=[("1002", "200.00", "收款二")],
                 cr=[("5001", "200.00", "收入二")], posted=True)
    out = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                    group_by="subject", page_size=1)
    assert any("分组是对全部" in note for note in out["notes"]), out["notes"]


# --------------------------------------------------------------------- 8. 批量凭证


def test_批量凭证的对侧科目是整张的(db, book, make_voucher, principal):
    """一张几十个租户的凭证，对侧科目不是这一行专属的。"""
    codes = _leaf_codes(db, book, ["560201", "560202", "560203", "560204",
                                    "560205", "560206"])
    make_voucher("2026-03-08",
                 dr=[(code, "100.00", f"对手{idx}") for idx, code in enumerate(codes)],
                 cr=[("5001", "600.00", "批量租金")], posted=True)
    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_code="5001", from_period_code="2026-01",
                    include_counterparty=True)
    assert rows_of(out), out
    assert any("批量凭证" in note for note in out["notes"]), out["notes"]
