"""MCP 工具的**使用体感**整改（2026-11-18 使用者反馈）。

这一组钉的是「同一份账，少几次调用、少几页 0.00、少几种读错的方式」：

* 余额表默认不返回全 0 的科目；余额行带 ``subject_id``（不用再拿编码换 id）；
* 父科目传进 ``search_vouchers`` / ``ledger_balance`` 会展开到末级，
  **不是静默返回 0 条**；
* 损益类行的结转可见（``contains_carry_forward``）且可剔除；
* 金额可选数字、余额可选紧凑表；
* 新增 ``monthly_detail``：一次查出「某月某科目前缀下的逐笔明细」；
* ``subject_keyword`` / ``voucher_total_min|max`` / ``find_subjects(exact_code)``。
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import Period, Subject
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _subject_id(db, book, code: str, year: int = 2026) -> int:
    return db.scalar(select(Subject.id).where(
        Subject.book_id == book.id, Subject.year == year,
        Subject.code == code))


def _carry_forward(db, book, admin_user, code: str) -> None:
    from app.accounting.periods import carry_forward_profit
    from app.accounting.vouchers import post_vouchers
    from app.models import Voucher

    period = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == int(code[:4]),
        Period.month == int(code[5:])))
    carry_forward_profit(db, book.id, period, admin_user)
    ids = list(db.scalars(select(Voucher.id).where(
        Voucher.book_id == book.id,
        Voucher.source == "CARRY_FORWARD")).all())
    post_vouchers(db, book.id, ids, admin_user)
    db.commit()


# ------------------------------------------------------------------ 默认不返回全 0


def test_余额默认隐藏全零科目且合计不变(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    full = call_tool("ledger_balance", principal, book_id=book.id,
                     period_code="2026-10", include_zero=True,
                     page_size=200)
    slim = call_tool("ledger_balance", principal, book_id=book.id,
                     period_code="2026-10")

    assert slim["total"] < full["total"], "默认应当少返回全 0 科目"
    for row in slim["rows"]:
        assert any(Decimal(row[key]) != 0 for key in (
            "opening", "period_debit", "period_credit",
            "ytd_debit", "ytd_credit", "closing")), row
    # 合计按全部末级科目算，不随「只给非零行」变化
    assert slim["check"] == full["check"]
    assert any("已省略" in note and "0 的科目" in note for note in slim["notes"])


# ------------------------------------------------------------------ subject_id


def test_余额行带subject_id能直接喂给别的工具(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    row = next(r for r in call_tool(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-10")["rows"] if r["code"] == "560207")
    assert row["subject_id"] == _subject_id(db, book, "560207")

    by_id = call_tool("search_vouchers", principal, book_id=book.id,
                      subject_ids=[row["subject_id"]])
    assert by_id["total"] == 1


# ------------------------------------------------------------------ 父科目


def test_父科目自动展开到末级而不是静默零条(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    parent = _subject_id(db, book, "5602")
    child = _subject_id(db, book, "560207")

    by_parent = call_tool("search_vouchers", principal, book_id=book.id,
                          subject_ids=[parent])
    by_child = call_tool("search_vouchers", principal, book_id=book.id,
                         subject_ids=[child])
    assert by_parent["total"] == by_child["total"] == 1
    assert any("展开" in note for note in by_parent["notes"])

    balance = call_tool("ledger_balance", principal, book_id=book.id,
                        period_code="2026-10", subject_ids=[parent],
                        subject_scope="leaf")
    assert [r["code"] for r in balance["rows"]] == ["560207"]


# ------------------------------------------------------------------ 结转


def test_损益类结转可见且可剔除(db, book, make_voucher, admin_user, principal):
    make_voucher("2026-10-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    make_voucher("2026-10-09", dr=[("560206", "500.00", "水电")],
                 cr=[("1002", "500.00", "付款")], posted=True)
    _carry_forward(db, book, admin_user, "2026-10")

    rows = {r["code"]: r for r in call_tool(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-10", include_unposted=False)["rows"]}
    raw = rows["5001"]
    # 账簿口径：结转把贷方冲平 —— 借=贷=1000，期末 0
    assert raw["contains_carry_forward"] is True
    assert Decimal(raw["period_debit"]) == Decimal("1000.00")
    assert Decimal(raw["period_credit"]) == Decimal("1000.00")
    assert Decimal(raw["closing"]) == 0
    # 父科目行也要标出来（否则同一张表里父行含结转、子行不含）
    assert rows["5602"]["contains_carry_forward"] is True

    pure = {r["code"]: r for r in call_tool(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-10", include_unposted=False,
        exclude_carry_forward=True)["rows"]}
    assert Decimal(pure["5001"]["period_debit"]) == 0, "结转分录应被剔除"
    assert Decimal(pure["5001"]["period_credit"]) == Decimal("1000.00")
    # 期末回到结转前的账：贷方 1000（closing 是绝对值，方向在 side）
    assert Decimal(pure["5001"]["closing"]) == Decimal("1000.00")
    assert pure["5001"]["side"] == "贷"
    # 父科目行同样被剔除（结转额按编码向上卷）：费用被结转在贷方冲平，
    # 剔掉后只剩费用本身的借方 500。
    assert Decimal(pure["5602"]["period_debit"]) == Decimal("500.00")
    assert Decimal(pure["5602"]["period_credit"]) == 0


# ------------------------------------------------------------------ 金额与体积


def test_金额可选数字余额可选紧凑表(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    numeric = call_tool("ledger_balance", principal, book_id=book.id,
                        period_code="2026-10", numeric=True)
    assert isinstance(numeric["rows"][0]["closing"], float)

    table = call_tool("ledger_balance", principal, book_id=book.id,
                      period_code="2026-10", format="tsv",
                      fields=["code", "name", "closing"])
    lines = table["table"].splitlines()
    assert lines[0] == "code\tname\tclosing"
    assert len(lines) == table["total"] + 1
    assert table["rows"] == []

    failure = call_tool_expect_error(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-10", format="tsv", fields=["code", "不存在"])
    assert failure.code == "bad_request"


def test_分页说明写清已省略多少行(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "100.00", "房租")],
                 cr=[("1002", "100.00", "付款")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-10", page_size=1)
    assert any("已省略" in note for note in out["notes"])


# ------------------------------------------------------------------ 分录与凭证合计


def test_match_only只给命中科目那一条分录(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    sid = _subject_id(db, book, "560207")

    out = call_tool("search_vouchers", principal, book_id=book.id,
                    subject_ids=[sid], include_entries=True,
                    entries_filter="match_only")
    assert len(out["items"]) == 1
    entries = out["items"][0]["entries"]
    assert [e["subject_id"] for e in entries] == [sid]
    # 凭证合计仍按整张凭证算
    assert Decimal(out["items"][0]["total_debit"]) == Decimal("12800.00")


def test_按整张凭证合计反查(db, book, make_voucher, principal):
    """同一 500 元分录在两张大凭证里都出现，按凭证合计能挑出要的那张。"""
    make_voucher("2026-10-08", dr=[("560207", "500.00", "part")],
                 cr=[("1002", "500.00", "pay")], posted=True)
    make_voucher("2026-10-09", dr=[("560207", "500.00", "part"),
                                   ("560206", "1000.00", "水电")],
                 cr=[("1002", "1500.00", "pay")], posted=True)

    every = call_tool("search_vouchers", principal, book_id=book.id,
                      min_amount="500.00", max_amount="500.00")
    assert every["total"] == 2, "按单条分录筛，两张都能命中"

    only_big = call_tool("search_vouchers", principal, book_id=book.id,
                         voucher_total_min="1000.00")
    assert only_big["total"] == 1
    assert Decimal(only_big["items"][0]["total_debit"]) == Decimal("1500.00")


def test_subject_keyword按科目名找凭证(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    hit = call_tool("search_vouchers", principal, book_id=book.id,
                    subject_keyword="房屋租赁")
    assert hit["total"] == 1
    miss = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id,
        subject_keyword="不存在的科目名")
    assert miss.code == "bad_request", "查不到科目时不能退回整本账"


# ------------------------------------------------------------------ 月度明细


def test_monthly_detail一次拼出当月明细表(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "9月餐费")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    out = call_tool("monthly_detail", principal, book_id=book.id,
                    period_code="2026-10", code_prefix="5602")
    assert out["total"] == 1
    row = out["rows"][0]
    assert row["subject_code"] == "560207"
    assert row["subject_name"] == "房屋租赁费"
    assert row["date"] == "2026-10-08"
    assert row["voucher_no"]
    assert row["summary"] == "9月餐费"
    assert Decimal(row["debit"]) == Decimal("12800.00")
    assert Decimal(row["credit"]) == 0


def test_monthly_detail默认剔除结转(db, book, make_voucher, admin_user, principal):
    make_voucher("2026-10-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    _carry_forward(db, book, admin_user, "2026-10")

    rows = call_tool("monthly_detail", principal, book_id=book.id,
                     period_code="2026-10", code_prefix="50")["rows"]
    assert [r["summary"] for r in rows] == ["收入"], "结转凭证应当默认被剔除"


def test_monthly_detail要求圈定科目(db, book, principal):
    failure = call_tool_expect_error(
        "monthly_detail", principal, book_id=book.id, period_code="2026-10")
    assert failure.code == "bad_request"


# ------------------------------------------------------------------ 科目精确取


def test_find_subjects_exact_code只取那一个(db, book, principal):
    fuzzy = call_tool("find_subjects", principal, book_id=book.id,
                      keyword="5602", page_size=200)
    exact = call_tool("find_subjects", principal, book_id=book.id,
                      exact_code="5602")
    assert fuzzy["total"] > 1
    assert exact["total"] == 1
    assert exact["items"][0]["code"] == "5602"
