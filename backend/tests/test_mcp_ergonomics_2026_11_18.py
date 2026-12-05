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
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal, period_rows_of, rows_of


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _subject_id(db, book, code: str, year: int = 2026) -> int:
    return db.scalar(select(Subject.id).where(
        Subject.book_id == book.id, Subject.year == year,
        Subject.code == code))


def _carry_forward(db, book, admin_user, code: str, *, post: bool = True) -> None:
    from app.accounting.periods import carry_forward_profit
    from app.accounting.vouchers import post_vouchers
    from app.models import Voucher

    period = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == int(code[:4]),
        Period.month == int(code[5:])))
    carry_forward_profit(db, book.id, period, admin_user)
    if not post:
        return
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
    for row in rows_of(slim):
        assert any(Decimal(row[key]) != 0 for key in (
            "opening", "period_debit", "period_credit",
            "ytd_debit", "ytd_credit", "closing")), row
    # 合计按全部末级科目算，不随「只给非零行」变化
    assert slim["check"] == full["check"]
    assert any("省略" in note and "0 的科目" in note for note in slim["notes"])


# ------------------------------------------------------------------ subject_id


def test_余额行带subject_id能直接喂给别的工具(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    row = next(r for r in rows_of(call_tool(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-10")) if r["code"] == "560207")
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
    assert [r["code"] for r in rows_of(balance)] == ["560207"]


# ------------------------------------------------------------------ 结转


def test_损益类结转可见且可剔除(db, book, make_voucher, admin_user, principal):
    make_voucher("2026-10-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    make_voucher("2026-10-09", dr=[("560206", "500.00", "水电")],
                 cr=[("1002", "500.00", "付款")], posted=True)
    _carry_forward(db, book, admin_user, "2026-10")

    raw_out = call_tool("ledger_balance", principal, book_id=book.id,
                        period_code="2026-10", include_unposted=False)
    rows = {r["code"]: r for r in rows_of(raw_out)}
    # 口径回显：含结转/剔结转的数字都「看着正常」，光看数分不出用的是哪一份
    assert raw_out["carry_forward_excluded"] is False
    raw = rows["5001"]
    # 账簿口径：结转把贷方冲平 —— 借=贷=1000，期末 0
    assert raw["contains_carry_forward"] is True
    assert Decimal(raw["period_debit"]) == Decimal("1000.00")
    assert Decimal(raw["period_credit"]) == Decimal("1000.00")
    assert Decimal(raw["closing"]) == 0
    # 父科目行也要标出来（否则同一张表里父行含结转、子行不含）
    assert rows["5602"]["contains_carry_forward"] is True

    pure_out = call_tool("ledger_balance", principal, book_id=book.id,
                         period_code="2026-10", include_unposted=False,
                         exclude_carry_forward=True)
    assert pure_out["carry_forward_excluded"] is True
    pure = {r["code"]: r for r in rows_of(pure_out)}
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
    assert isinstance(rows_of(numeric)[0]["closing"], float)

    table = call_tool("ledger_balance", principal, book_id=book.id,
                      period_code="2026-10", format="tsv",
                      fields=["code", "name", "closing"])
    lines = table["table"].splitlines()
    assert lines[0] == "code\tname\tclosing"
    assert len(lines) == table["total"] + 1
    assert rows_of(table) == []

    failure = call_tool_expect_error(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-10", format="tsv", fields=["code", "不存在"])
    assert failure.code == "bad_request"


def test_分页说明写清已省略多少行(db, book, make_voucher, principal):
    make_voucher("2026-10-08", dr=[("560207", "100.00", "房租")],
                 cr=[("1002", "100.00", "付款")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-10", page_size=1)
    # 翻页那句要写清「还有多少行没返回」，不能让 agent 把这一页当全部。
    assert any("未返回" in note for note in out["notes"]), out["notes"]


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
    row = rows_of(out)[0]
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

    rows = rows_of(call_tool("monthly_detail", principal, book_id=book.id,
                     period_code="2026-10", code_prefix="50"))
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


# ------------------------------------------------------------------ 复审回归
#
# 下面这几条钉的是**复审发现的口径错**：每一条都会让 agent 拿到一个
# 「看起来自洽、其实错了」的数。


def test_未记账的结转不能被剔除逻辑再扣一次(db, book, make_voucher,
                                        admin_user, principal):
    """结转凭证**还没记账**时，「只看已记账」的口径里根本没有它。

    剔除逻辑若照样把结转减掉，本期借方会变成负数、期末余额凭空翻倍 ——
    而这一行看上去仍然是自洽的。
    """
    make_voucher("2026-10-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    _carry_forward(db, book, admin_user, "2026-10", post=False)

    row = next(r for r in rows_of(call_tool(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-10", include_unposted=False,
        exclude_carry_forward=True)) if r["code"] == "5001")
    assert Decimal(row["period_debit"]) == 0, "未记账的结转不该出现在这里"
    assert Decimal(row["period_credit"]) == Decimal("1000.00")
    assert Decimal(row["closing"]) == Decimal("1000.00")
    assert row["side"] == "贷"
    assert row["contains_carry_forward"] is False


def test_更早月份的结转在查后面的月份时要剔干净(db, book, make_voucher,
                                               admin_user, principal):
    """3 月结转过、5 月来查：本期是 0，但**本年累计**里仍带着 3 月那笔结转。

    剔除要减的是本年度**全部**结转，期末才回到结转前的样子。
    """
    make_voucher("2026-03-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    _carry_forward(db, book, admin_user, "2026-03")

    raw = next(r for r in rows_of(call_tool(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-05", include_unposted=False))
        if r["code"] == "5001")
    assert raw["contains_carry_forward"] is True, "本年累计里带着 3 月的结转"
    assert Decimal(raw["ytd_debit"]) == Decimal("1000.00")

    pure = next(r for r in rows_of(call_tool(
        "ledger_balance", principal, book_id=book.id,
        period_code="2026-05", include_unposted=False,
        exclude_carry_forward=True)) if r["code"] == "5001")
    assert Decimal(pure["ytd_debit"]) == 0
    assert Decimal(pure["ytd_credit"]) == Decimal("1000.00")
    assert Decimal(pure["closing"]) == Decimal("1000.00")
    assert pure["side"] == "贷"
    assert pure["contains_carry_forward"] is False


def test_挂在父科目上的历史分录仍查得到(db, book, admin_user, principal):
    """库里可以存在挂在**非末级**科目上的历史分录。

    父科目展开到末级时若把父科目自己丢掉，这条历史分录一条都匹配不到 ——
    而返回的是「0 条」，与「这个月没有发生额」长得一模一样。
    """
    from datetime import date

    from app.models import Entry, Voucher

    parent = _subject_id(db, book, "1101")
    cash = _subject_id(db, book, "1002")
    period = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == 2026, Period.month == 1))
    voucher = Voucher(
        book_id=book.id, period_id=period.id, voucher_no="记0001",
        voucher_date=date(2026, 1, 15), status="UNPOSTED", source="MANUAL",
        remark="老凭证", attachments=1,
        created_by=admin_user.username)
    db.add(voucher)
    db.flush()
    # 对方科目挂在**另一个**父科目下 —— 这样这张凭证只能靠那条挂在
    # 父科目上的分录命中，展开到末级时把它丢掉就再也找不到了。
    db.add(Entry(voucher_id=voucher.id, line_no=1, subject_id=parent,
                 direction="DEBIT", amount=Decimal("100.00"), summary="历史"))
    db.add(Entry(voucher_id=voucher.id, line_no=2, subject_id=cash,
                 direction="CREDIT", amount=Decimal("100.00"), summary="历史"))
    db.commit()

    out = call_tool("search_vouchers", principal, book_id=book.id,
                    subject_ids=[parent])
    assert out["total"] == 1, "挂在父科目上的历史分录不能被展开丢掉"


def test_match_only按大小写不敏感匹配摘要(db, book, make_voucher, principal):
    """SQL 侧是 ``ilike``（大小写不敏感），分录侧也得是 —— 否则
    「凭证命中了、entries 却空着」。"""
    make_voucher("2026-10-08", dr=[("560207", "100.00", "RENT")],
                 cr=[("1002", "100.00", "pay")], summary="无关", posted=True)

    out = call_tool("search_vouchers", principal, book_id=book.id,
                    keyword="rent", include_entries=True,
                    entries_filter="match_only")
    assert out["total"] == 1
    entries = out["items"][0]["entries"]
    assert [e["summary"] for e in entries] == ["RENT"]

    # 科目与关键字是「任一命中」，不是「同时命中」
    sid = _subject_id(db, book, "560207")
    both = call_tool("search_vouchers", principal, book_id=book.id,
                     subject_ids=[sid], keyword="rent", include_entries=True,
                     entries_filter="match_only")
    assert [e["subject_id"] for e in both["items"][0]["entries"]] == [sid]


def test_逐期行的科目id属于那一期自己的年度(db, book, make_voucher,
                                          admin_user, principal):
    """跨年区间里同一编码在两个年度是两行、两个 id。

    逐期行必须给**那一期所属年度**的 id —— 拿止期那年的 id 去查早一期的
    分录，会被「科目属于别的年度」挡下。
    """
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    sid_2026 = _subject_id(db, book, "1002", 2026)
    sid_2027 = _subject_id(db, book, "1002", 2027)

    make_voucher("2026-12-15", dr=[("1002", "1000.00", "收租")],
                 cr=[("5001", "1000.00", "租金收入")], posted=True)
    make_voucher("2027-03-15", dr=[("1002", "500.00", "收租")],
                 cr=[("5001", "500.00", "租金收入")], posted=True)

    out = call_tool("ledger_balance", principal, book_id=book.id,
                    from_period_code="2026-12", period_code="2027-03",
                    subject_ids=[sid_2026, sid_2027], group_by_period=True)
    got = {(r["period_code"], r["code"]): r["subject_id"]
           for r in period_rows_of(out)}
    assert got[("2026-12", "1002")] == sid_2026
    assert got[("2027-03", "1002")] == sid_2027
