"""**查询质量**用例：区间、分组、逐期、付款证据（2026-11-07 评估 P0-2 / P1-6 / P2）。

**这一组钉的是「答案不许骗人」。**

评估报告里最刺眼的三条，形态都是「**返回体看着完全正常**」：

* 显式跨年区间被年度窗口夹窄 → ``total=0``，用户读成「系统里没有数据」
  （P0-2：比报错危险得多，因为它是一次「成功返回」）；
* ``group_by`` 没有上限 → 250+ 组把要看的几组淹掉，而「一共多少组」看不见
  （P1-6）；
* 复合科目（「电费」命中「水电费」）里的钱被当成纯电费报出去 —— 服务端
  若替人「拆分」，拆出来的数是**编的**（P2）。

所以这里的断言不只是「有没有返回」，而是：

1. 区间**不能被悄悄夹窄** —— 要么照查，要么**明确报错**；
2. 分组**有上限但合计是全量**；
3. 逐期数字与「单独查那一期」**逐字一致**；
4. 付款证据**只报实际记的摘要**，不替记账的人拆分。
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.models import Subject
from tests.mcp_helpers import (call_tool, call_tool_expect_error, make_principal)


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _subject_id(db, book, code: str, year: int = 2026) -> int:
    subject = db.query(Subject).filter_by(
        book_id=book.id, year=year, code=code).one()
    return subject.id


# ===================================================================== P0-2


def test_跨年日期区间报错而不是夹成零条(db, book, make_voucher, principal):
    """**P0-2**：请求「2020-01-01 ~ 2026-11-07」不能变成「2026 年 0 条」。

    以前的形态：日期只是**叠在**年度窗口上的过滤条件，SQL 只查 2026 年，
    于是返回 ``total=0`` —— 看上去是一次成功查询，用户会读成「系统里没有
    数据」。所以这里必须**报错**，并且说清请求区间与该怎么改。
    """
    make_voucher("2026-03-15", dr=[("560207", "1000.00", "房租")],
                 cr=[("1002", "1000.00", "付款")], posted=True)

    failure = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id,
        date_from="2020-01-01", date_to="2026-11-07")

    assert failure.code == "bad_request", failure.message
    # 报错文案要说清：请求区间、本次年度窗口、以及怎么改
    assert "2020-01-01" in failure.message, failure.message
    assert "2026-11-07" in failure.message, failure.message
    assert "year" in failure.message, failure.message


def test_显式年度加超区间的日期也报错(db, book, make_voucher, principal):
    """**P0-2**：把年度钉死也不许把区间夹窄 —— 「年度」是硬边界。

    调用方已经说了「查 2026 年」，再补一个 2020 年的下界，它要的不是
    「2026 里 2020 之后的部分」，而是**一个矛盾的要求**。指出矛盾，
    比给一份看起来正常的答案好。
    """
    failure = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id, year=2026,
        date_from="2020-01-01")

    assert failure.code == "bad_request", failure.message
    assert "2026" in failure.message, failure.message


def test_年度内的日期区间照常查且顶层给出请求与实际区间(
        db, book, make_voucher, principal):
    """**P0-2**：年度内的区间**不受影响**，而且两个区间都在**顶层**。

    只写在 notes 里是不够的 —— notes 会被忽略，而返回体看着完全正常。
    """
    make_voucher("2026-03-15", dr=[("560207", "1000.00", "房租")],
                 cr=[("1002", "1000.00", "付款")], posted=True)
    make_voucher("2026-07-15", dr=[("560207", "500.00", "房租")],
                 cr=[("1002", "500.00", "付款")], posted=True)

    out = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                    date_from="2026-03-01", date_to="2026-06-30")

    assert out["total"] == 1, out
    assert out["requested_range"] == "2026-03-01 ~ 2026-06-30", out
    assert out["actual_range"] == "2026-03-01 ~ 2026-06-30", out

    # 不传日期时：requested 为空，实际区间是**这个账套这一年的窗口**
    whole = call_tool("search_vouchers", principal, book_id=book.id, year=2026)
    assert whole["requested_range"] is None, whole
    assert whole["actual_range"] == "2026-01-01 ~ 2026-12-31", whole
    assert whole["total"] == 2, whole


def test_倒置的日期区间报错(db, book, principal):
    """起始日期晚于结束日期是**矛盾的要求**，不能变成「0 条」。"""
    failure = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id, year=2026,
        date_from="2026-06-30", date_to="2026-01-01")

    assert failure.code == "bad_request", failure.message


def test_只传一端日期也不能被夹窄(db, book, make_voucher, principal):
    """**只传一端**：超出一端就报错，在年度内就照查。

    只传下界「2020-01-01」与传「2020-01-01 ~ 2026-11-07」是同一个问题：
    请求的是别的年度，而本工具一次只查一个年度 —— 半截区间一样会被夹窄。
    """
    failure = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id,
        date_from="2020-01-01")

    assert failure.code == "bad_request", failure.message
    assert "2020-01-01" in failure.message, failure.message

    failure = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id,
        date_to="2027-01-01")

    assert failure.code == "bad_request", failure.message


def test_跨年但不足十二个月同样报错(db, book, principal):
    """**跨年就是跨年** —— 不到 12 个月也一样。

    「2025-12-15 ~ 2026-03-15」只有 3 个月，但它跨了年界：按年度取数
    只能取到其中一段，另一段会**整段丢掉**。区间短不等于损失小。
    """
    failure = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id,
        date_from="2025-12-15", date_to="2026-03-15")

    assert failure.code == "bad_request", failure.message
    assert "2025-12-15" in failure.message, failure.message
    assert "2026-03-15" in failure.message, failure.message


# ===================================================================== P1-6


def test_分组有上限但合计是全量(db, book, make_voucher, principal):
    """**P1-6**：一次 250+ 组会把要看的几组淹掉，而「一共多少组」看不见。

    所以：**只有 ``groups[]`` 被截断**，``group_total`` 与 ``group_totals``
    仍然是**全部分组**的数 —— 截断是为了省 token，不是为了少算。
    """
    # 一张凭证里放 55 条不同摘要的分录 ⇒ 56 个分组（55 + 1 条对方分录）
    entries = [("560207", f"{i}.00", f"费用{i:02d}") for i in range(1, 56)]
    total = sum(Decimal(f"{i}.00") for i in range(1, 56))
    make_voucher("2026-03-15", dr=entries,
                 cr=[("1002", str(total), "付款")], posted=True)

    out = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                    group_by="summary")

    assert out["group_limit"] == 50, out
    assert len(out["groups"]) == 50, len(out["groups"])
    assert out["group_total"] == 56, out["group_total"]
    # **合计是全量的**：56 组的分录条数与金额一分不少
    assert out["group_totals"]["entries"] == 56, out["group_totals"]
    assert Decimal(out["group_totals"]["debit"]) == total, out["group_totals"]
    # 截断了就得说清楚，别让人以为「就这么多组」
    assert any("group_total" in n for n in out["notes"]), out["notes"]


def test_分组默认按净额绝对值降序且可翻页(db, book, make_voucher, principal):
    """**P1-6**：截断的前提是**顺序有意义** —— 默认按 |净额| 降序。

    按分组键截等于「随机丢掉几组」：被丢掉的可能是金额最大的那几组。
    并列时按分组键升序，保证两次调用顺序一样。
    """
    for amount in (100, 200, 300, 400):
        make_voucher("2026-03-15",
                     dr=[("560207", f"{amount}.00", f"费用{amount}")],
                     cr=[("1002", f"{amount}.00", "付款")], posted=True)

    page1 = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                      group_by="summary", group_limit=2)
    page2 = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                      group_by="summary", group_limit=2, group_page=2)

    assert page1["group_total"] == 5, page1
    assert len(page1["groups"]) == 2, page1["groups"]
    assert len(page2["groups"]) == 2, page2["groups"]
    # 页面之间不重叠，且合起来是按 |净额| 降序的前 4 组
    keys1 = [g["key"] for g in page1["groups"]]
    keys2 = [g["key"] for g in page2["groups"]]
    assert not set(keys1) & set(keys2), (keys1, keys2)
    # |净额| 降序：付款那组是净额合计（-1000），最大
    assert keys1[0] == "付款", keys1
    assert keys1[1] == "费用400", keys1
    assert keys2 == ["费用300", "费用200"], keys2
    # 合计仍是全量
    assert page1["group_totals"]["debit"] == "1000.00", page1["group_totals"]
    assert page2["group_totals"]["debit"] == "1000.00", page2["group_totals"]


def test_分组排序可以改成按分组键(db, book, make_voucher, principal):
    """按分组键排序时，**顺序稳定**（同样数据两次调用一样）。"""
    make_voucher("2026-03-15", dr=[("560207", "300.00", "乙")],
                 cr=[("1002", "300.00", "甲")], posted=True)

    out = call_tool("search_vouchers", principal, book_id=book.id, year=2026,
                    group_by="summary", group_sort="key")

    assert [g["key"] for g in out["groups"]] == ["乙", "甲"], out["groups"]


# ===================================================================== P2 付款


def test_复合科目的付款证据只报实际摘要不替人拆分(
        db, book, make_voucher, principal):
    """**P2**：「电费」命中的是「水电费」—— 金额里混着水费。

    服务端**不**把它拆成「电费多少、水费多少」：凭证上写的是两个摘要，
    按摘要报才是事实（``matched_summaries``）。拆分要靠记账的人把摘要写
    清楚，不是靠查询的人替他们猜。
    """
    make_voucher("2026-03-15",
                 dr=[("560206", "100.00", "电费"), ("560206", "20.00", "水费")],
                 cr=[("1002", "120.00", "付款")], posted=True)

    out = call_tool("check_period_payments", principal, book_id=book.id,
                    period_code="2026-03", subject_keyword="电费")

    assert out["paid"] is True, out
    assert out["paid_amount"] == "120.00", out
    # **摘要就是事实**：电费 100、水费 20，一分不差
    summaries = {s["summary"]: s for s in out["matched_summaries"]}
    assert summaries["电费"]["amount"] == "100.00", out["matched_summaries"]
    assert summaries["水费"]["amount"] == "20.00", out["matched_summaries"]
    assert summaries["电费"]["entries"] == 1, out["matched_summaries"]
    # **并提醒一句**：关键字命中的是「水电费」，名字比关键字长
    assert any("水电费" in n for n in out["notes"]), out["notes"]

    latest = call_tool("latest_payment", principal, book_id=book.id,
                       subject_keyword="电费")
    assert latest["found"] is True, latest
    assert {s["summary"] for s in latest["matched_summaries"]} == {"电费", "水费"}


def test_关键字没命中时给名字接近的科目(db, book, make_voucher, principal):
    """**P2**：「没有匹配的科目」等于让人自己猜，而库里有「房屋租赁费」。

    「房租」不��字面命中「房屋租赁费」，但显然是用户想找的那个 ——
    所以把名字接近的科目给出来。
    """
    make_voucher("2026-03-15", dr=[("560207", "1000.00", "房租")],
                 cr=[("1002", "1000.00", "付款")], posted=True)

    out = call_tool("check_period_payments", principal, book_id=book.id,
                    period_code="2026-03", subject_keyword="房租")

    # **近似匹配只给提示，不自动改查账科目** —— 所以「房租」没有命中
    # 「房屋租赁费」，这一期仍然是「没有记录」，而不是替用户改查了科目。
    assert out["paid"] is False, out
    nearby = {s["code"] for s in out["nearby_subjects"]}
    assert "560207" in nearby, out["nearby_subjects"]
    assert "560207" in out["note"], out["note"]


# ===================================================================== P2 逐期


def test_逐期金额与单独查那一期逐字一致(db, book, make_voucher, principal):
    """**P2**：「这个科目每个月进出多少」不用再按 12 次单期查询拼。

    逐期数字与**单独查那一期**必须逐字一致 —— 否则「拼出来的 12 次查询」
    与「一次拿到 12 期」会给出两个答案，而没人说得清哪个对。
    """
    make_voucher("2026-01-10", dr=[("1002", "1000.00", "存入")],
                 cr=[("560207", "1000.00", "收入")], posted=True)
    make_voucher("2026-02-10", dr=[("560207", "500.00", "费用")],
                 cr=[("1002", "500.00", "支出")], posted=True)
    make_voucher("2026-03-10", dr=[("1002", "200.00", "存入")],
                 cr=[("560207", "200.00", "收入")], posted=True)

    bank = _subject_id(db, book, "1002")
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-03", subject_ids=[bank],
                    group_by_period=True)

    assert out["group_by_period"] is True, out
    period_rows = [r for r in out["period_rows"] if r["code"] == "1002"]
    assert [r["period_code"] for r in period_rows] == \
        ["2026-01", "2026-02", "2026-03"], period_rows

    # **逐期与单期查询逐字一致**
    for row in period_rows:
        single = call_tool("ledger_balance", principal, book_id=book.id,
                           period_code=row["period_code"], subject_ids=[bank])
        one = single["rows"][0]
        assert row["debit"] == one["period_debit"], (row, one)
        assert row["credit"] == one["period_credit"], (row, one)
        assert row["closing"] == one["closing"], (row, one)

    # **逐期串起来自洽**：期初 + 借 − 贷 = 期末，且逐期接得上
    assert period_rows[0]["opening"] == "0.00", period_rows[0]
    assert period_rows[0]["debit"] == "1000.00", period_rows[0]
    assert period_rows[0]["closing"] == "1000.00", period_rows[0]
    assert period_rows[1]["opening"] == "1000.00", period_rows[1]
    assert period_rows[1]["credit"] == "500.00", period_rows[1]
    assert period_rows[1]["closing"] == "500.00", period_rows[1]
    assert period_rows[2]["opening"] == "500.00", period_rows[2]
    assert period_rows[2]["debit"] == "200.00", period_rows[2]
    assert period_rows[2]["closing"] == "700.00", period_rows[2]


def test_逐期展开的区间有界(db, book, make_voucher, principal):
    """**P2**：逐期展开是**有界**的 —— 一次展开几千行会把上下文吃光。

    不给 subject_ids / keyword 时（整本科目表 × 12 期）超过上限就报错，
    并说清怎么缩小。
    """
    make_voucher("2026-03-10", dr=[("1002", "200.00", "存入")],
                 cr=[("560207", "200.00", "收入")], posted=True)

    failure = call_tool_expect_error(
        "ledger_balance", principal, book_id=book.id, period_code="2026-03",
        group_by_period=True)

    assert failure.code == "bad_request", failure.message
    assert "subject_ids" in failure.message, failure.message
