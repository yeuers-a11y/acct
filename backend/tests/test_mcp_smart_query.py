"""P1 测试：智能凭证检索（多词分词 / any_keyword / 红字绝对值 / 跨年检索 / 0 命中指路）
与 ``find_subjects`` 跨账套 + 可选最新期末余额。
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from app.accounting.periods import create_periods, ensure_periods
from app.accounting.years import copy_chart, ensure_book_year
from app.models import BankStatement, BankStatementRow, Book, Subject, UserBook
from app.seed.chart_of_accounts import install_chart
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _new_book(db, user, *, name: str):
    tag = uuid.uuid4().hex[:6]
    b = Book(company_name=f"{name}公司{tag}", name=f"{name}{tag}", start_year=2026, start_month=1)
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=user.id, book_id=b.id, role="OWNER"))
    db.commit()
    db.refresh(b)
    return b


def test_search_vouchers_multi_token_and_any_keyword(db, book, make_voucher, principal):
    """空格多词 AND 分词 + any_keyword 同时命中凭证摘要与科目名。"""
    v1 = make_voucher(
        "2026-03-12",
        dr=[("560207", "3000.00", "付李四3月门店费")],
        cr=[("1002", "3000.00", "网银转账")],
        posted=True,
    )
    make_voucher(
        "2026-03-15",
        dr=[("560206", "400.00", "付李四水电")],
        cr=[("1002", "400.00", "网银转账")],
        posted=True,
    )

    # keyword 空格多词 AND：不连续出现在摘要里也能命中
    multi = call_tool("search_vouchers", principal, book_id=book.id, year=2026, keyword="李四 门店")
    assert [i["voucher_id"] for i in multi["items"]] == [v1.id]

    # any_keyword：一词命中摘要（李四）、一词命中科目名（房屋租赁费）
    any_hit = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        any_keyword="李四 租赁", include_entries=True, entries_filter="match_only",
    )
    assert [i["voucher_id"] for i in any_hit["items"]] == [v1.id]
    assert any_hit["items"][0]["entries"]


def test_search_vouchers_match_abs_amount_for_red_ink(db, book, make_voucher, principal):
    """红字负数冲销分录：默认不命中正数金额，传 match_abs_amount=true 命中；0 命中时提示红字线索。"""
    v_red = make_voucher(
        "2026-04-08",
        dr=[("560207", "-2500.00", "红字冲销租金")],
        cr=[("1002", "-2500.00", "冲销付款")],
        posted=True,
    )

    miss = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        min_amount="2500.00", max_amount="2500.00",
    )
    assert miss["total"] == 0
    assert any("match_abs_amount=true" in h for h in miss.get("hints") or [])

    hit = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        min_amount="2500.00", max_amount="2500.00", match_abs_amount=True,
    )
    assert [i["voucher_id"] for i in hit["items"]] == [v_red.id]


def test_search_vouchers_cross_year_opt_in(db, book, make_voucher, principal):
    """显式传 years / all_years=true 支持跨年检索；不传时保持原有单年拦截护栏。"""
    v26 = make_voucher("2026-12-10", dr=[("560207", "1000.00", "年底房租")], cr=[("1002", "1000.00", "付")], posted=True)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    v27 = make_voucher("2027-01-12", dr=[("560207", "1200.00", "新年房租")], cr=[("1002", "1200.00", "付")], posted=True)

    # 不传 years/all_years，跨年日期仍报 bad_request（守住 P0-2 护栏）
    err = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id,
        date_from="2026-12-01", date_to="2027-01-31",
    )
    assert err.code == "bad_request"
    assert "all_years" in err.message

    # 传 all_years=true 跨年一次查全（且 subject_keyword 自动跨年解析两个年度的 560207）
    cross = call_tool(
        "search_vouchers", principal, book_id=book.id,
        all_years=True, subject_keyword="租赁",
        date_from="2026-12-01", date_to="2027-01-31",
    )
    assert cross["total"] == 2
    assert cross["years_searched"] == [2026, 2027]
    assert {i["voucher_id"] for i in cross["items"]} == {v26.id, v27.id}

    # 单年 0 命中时，自动提示其他年度有记录
    miss_2027 = call_tool("search_vouchers", principal, book_id=book.id, year=2027, keyword="年底房租")
    assert miss_2027["total"] == 0
    assert any("2026" in h for h in miss_2027.get("hints") or [])


def test_按凭证id反查跨年不静默回0(db, book, make_voucher, principal):
    """``voucher_ids`` 来自别的年度时，0 命中必须指路 —— 不能静默。

    这个工具默认只查一个会计年度。把上一年的 voucher_id 丢进来，原来会
    安安静静回 0 条；agent 只能读成「这张凭证不存在」。现在零命中时多查一次
    主键，直接说明它在哪一年、该传哪个 year。
    """
    v26 = make_voucher("2026-12-10", dr=[("560207", "1000.00", "年底房租")],
                       cr=[("1002", "1000.00", "付")], posted=True)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    miss = call_tool("search_vouchers", principal, book_id=book.id,
                     year=2027, voucher_ids=[v26.id])
    assert miss["total"] == 0, miss
    hints = " ".join(miss.get("hints") or [])
    assert "2026" in hints and "voucher_id" in hints, hints

    hit = call_tool("search_vouchers", principal, book_id=book.id,
                    year=2026, voucher_ids=[v26.id])
    assert hit["total"] == 1 and hit["items"][0]["voucher_id"] == v26.id

    ghost = call_tool("search_vouchers", principal, book_id=book.id,
                      year=2026, voucher_ids=[10 ** 9])
    assert ghost["total"] == 0
    assert any("任何年度都" in h for h in ghost.get("hints") or []), ghost


def test_按凭证id反查同时报跨年与被筛掉两类命中(
        db, book, make_voucher, principal):
    """一部分 id 在别的年度、另一部分在本年度但被筛掉 —— 两条线索都要给。

    先报「在别的年度」就 return 的实现会把「本年度那张只是没记账」藏起来，
    调用方补了 year 仍然 0 命中，还得再猜一轮。
    """
    v_26 = make_voucher("2026-12-10", dr=[("560207", "1000.00", "年底房租")],
                        cr=[("1002", "1000.00", "付")], posted=True)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    easy = make_voucher("2027-01-10", dr=[("560207", "500.00", "一月房租")],
                        cr=[("1002", "500.00", "付")], posted=False)
    db.commit()

    miss = call_tool("search_vouchers", principal, book_id=book.id,
                     year=2027, status="POSTED",
                     voucher_ids=[v_26.id, easy.id])
    assert miss["total"] == 0, miss
    hints = " ".join(miss.get("hints") or [])
    assert "2026" in hints, hints
    assert "本年度存在" in hints, hints


def test_search_vouchers_zero_hints_subject_bank_and_other_book(
    db, book, subjects, admin_user, make_voucher, principal
):
    """0 命中冷路径自动提示：科目名误传 keyword、银行流水已发生、其他账套有命中。"""
    # 1) keyword 传科目名「房屋租赁费」→ 提示改用 subject_keyword / any_keyword
    miss_sub = call_tool("search_vouchers", principal, book_id=book.id, year=2026, keyword="房屋租赁费")
    assert miss_sub["total"] == 0
    assert any("subject_keyword" in h for h in miss_sub.get("hints") or [])

    # 2) 本账套银行流水有「星巴克」，账上未入账 → 提示去对账单看
    acct = subjects["1002"]
    stmt = BankStatement(
        book_id=book.id, account_subject_id=acct.id, account_subject_code=acct.code,
        bank_name="工行", account_no="8888", filename="icbc.xlsx", file_path="icbc.xlsx",
        period_start=date(2026, 5, 1), period_end=date(2026, 5, 31), row_count=1,
    )
    db.add(stmt)
    db.flush()
    db.add(BankStatementRow(
        statement_id=stmt.id, book_id=book.id, seq=1, tx_date=date(2026, 5, 6),
        direction="OUT", amount=Decimal("88.00"), counterparty_name="星巴克咖啡",
        summary="招待咖啡", status="OPEN",
    ))

    # 3) 另一本账套有「专属跨账套词999」
    other = _new_book(db, admin_user, name="隔壁账套")
    make_other = build_voucher_factory(db, other, admin_user)
    make_other("2026-05-06", dr=[("560207", "500.00", "专属跨账套词999")], cr=[("1002", "500.00", "付")], posted=True)

    miss_bank = call_tool("search_vouchers", principal, book_id=book.id, year=2026, keyword="星巴克")
    assert miss_bank["total"] == 0
    assert any("银行对账单" in h for h in miss_bank.get("hints") or [])

    miss_other = call_tool("search_vouchers", principal, book_id=book.id, year=2026, keyword="专属跨账套词999")
    assert miss_other["total"] == 0
    assert any("global_search" in h and str(other.id) in h for h in miss_other.get("hints") or [])


def test_find_subjects_cross_book_and_include_balance(db, book, admin_user, make_voucher, principal):
    """find_subjects 支持不传 book_id 跨账套查找，且 include_balance=true 一次返回最新期末余额。"""
    other = _new_book(db, admin_user, name="贸易账套")
    # 给两本账各自记一笔 1002 银行存款
    make_voucher("2026-03-05", dr=[("1002", "15000.00", "收款A")], cr=[("5001", "15000.00", "收入A")], posted=True)
    make_other = build_voucher_factory(db, other, admin_user)
    make_other("2026-03-08", dr=[("1002", "23000.00", "收款B")], cr=[("5001", "23000.00", "收入B")], posted=True)

    # 跨账套查 1002 并附带余额
    cross = call_tool(
        "find_subjects", principal, exact_code="1002", include_balance=True,
    )
    assert cross["book_id"] is None
    by_book = {row["book_id"]: row for row in cross["items"]}
    assert book.id in by_book and other.id in by_book
    assert by_book[book.id]["closing"] == "15000.00"
    assert by_book[book.id]["side"] == "借"
    assert by_book[book.id]["balance_period"] == "2026-03"
    assert by_book[other.id]["closing"] == "23000.00"

    # 不传 book_id 且不传任何筛选条件 → 拒绝全库裸拖
    err = call_tool_expect_error("find_subjects", principal)
    assert err.code == "bad_request"

    # 单账套多词 AND + include_balance
    single = call_tool(
        "find_subjects", principal, book_id=book.id, keyword="银行 1002", include_balance=True,
    )
    assert single["total"] == 1
    assert single["items"][0]["closing"] == "15000.00"
    assert "book_id" not in single["items"][0]  # 单账套模式不输出冗余 book_id


def test_search_vouchers_non_contiguous_years_and_validation(db, book, make_voucher, principal):
    """审查 #2 & #14 回归：非连续 years=[2026, 2028] 绝不混入 2027，且覆盖 years 校验护栏。"""
    v26 = make_voucher("2026-06-10", dr=[("560207", "1000.00", "跳跃年度费")], cr=[("1002", "1000.00", "付")], posted=True)
    for yr in (2027, 2028):
        ensure_periods(db, book, yr)
        copy_chart(db, book.id, 2026, yr)
    db.commit()
    v27 = make_voucher("2027-06-10", dr=[("560207", "2000.00", "跳跃年度费")], cr=[("1002", "2000.00", "付")], posted=True)
    v28 = make_voucher("2028-06-10", dr=[("560207", "3000.00", "跳跃年度费")], cr=[("1002", "3000.00", "付")], posted=True)

    # 非连续 years=[2026, 2028]：2027 绝不能混入 items / total / coverage / groups
    res = call_tool(
        "search_vouchers", principal, book_id=book.id,
        years=[2026, 2028], keyword="跳跃年度费", group_by="period",
    )
    assert res["total"] == 2
    assert res["years_searched"] == [2026, 2028]
    assert {i["voucher_id"] for i in res["items"]} == {v26.id, v28.id}
    assert v27.id not in {i["voucher_id"] for i in res["items"]}
    assert res["coverage"]["posted_vouchers"] == 2
    assert {g["key"] for g in res["groups"]} == {"2026-06", "2028-06"}

    # 护栏：years=[]、years 与 year/all_years 互斥、非法年度
    assert call_tool_expect_error("search_vouchers", principal, book_id=book.id, years=[]).code == "bad_request"
    assert call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id, year=2026, years=[2026, 2027],
    ).code == "bad_request"
    assert call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id, all_years=True, years=[2026, 2027],
    ).code == "bad_request"
    assert call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id, years=[1800],
    ).code == "bad_request"


def test_search_vouchers_cross_year_subject_id_maps_by_code_and_error_hint(
    db, book, subjects, make_voucher, principal
):
    """审查 #3 & #10 回归：跨年传单年 subject_id 自动按编码映射至全部目标年度；错年报错给合法单年示例。"""
    v26 = make_voucher("2026-05-10", dr=[("560207", "1000.00", "跨年科目A")], cr=[("1002", "1000.00", "付")], posted=True)
    for yr in (2027, 2028):
        ensure_periods(db, book, yr)
        copy_chart(db, book.id, 2026, yr)
    db.commit()
    v27 = make_voucher("2027-05-10", dr=[("560207", "1500.00", "跨年科目B")], cr=[("1002", "1500.00", "付")], posted=True)

    # 只传 2026 年的 560207 id，跨 [2026, 2027] 查 → 自动映射 2027 同编码科目，2 张都命中
    sid_2026 = subjects["560207"].id
    cross = call_tool(
        "search_vouchers", principal, book_id=book.id,
        years=[2026, 2027], subject_ids=[sid_2026],
    )
    assert cross["total"] == 2
    assert {i["voucher_id"] for i in cross["items"]} == {v26.id, v27.id}
    assert any("自动映射" in n for n in cross["notes"])

    # 传 2027 年的科目 id 查 [2026, 2028] → 400 且报错文案不出现非法的 year=2026、2028
    sid_2027 = db.query(Subject).filter_by(book_id=book.id, year=2027, code="560207").one().id
    err = call_tool_expect_error(
        "search_vouchers", principal, book_id=book.id,
        years=[2026, 2028], subject_ids=[sid_2027],
    )
    assert err.code == "bad_request"
    assert "year=2026、2028" not in err.message
    assert "year=2026" in err.message


def test_find_subjects_include_balance_year_period_consistency(db, book, make_voucher, principal):
    """审查 #4 回归：find_subjects(include_balance=true) 拒绝 year 与 period_code 跨年冲突，省略 year 时按期间年度取科目。"""
    make_voucher("2026-03-05", dr=[("1002", "10000.00", "26年收款")], cr=[("5001", "10000.00", "收")], posted=True)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    make_voucher("2027-03-05", dr=[("1002", "50000.00", "27年收款")], cr=[("5001", "50000.00", "收")], posted=True)

    # 显式 year=2026 配 period_code=2027-03 → 拒绝跨年错挂
    err = call_tool_expect_error(
        "find_subjects", principal, book_id=book.id,
        year=2026, period_code="2027-03", exact_code="1002", include_balance=True,
    )
    assert err.code == "bad_request"

    # 省略 year 只传 period_code=2027-03 → 自动按 2027 年度科目表 + 2027-03 余额返回
    ok = call_tool(
        "find_subjects", principal, book_id=book.id,
        period_code="2027-03", exact_code="1002", include_balance=True,
    )
    assert ok["year"] == 2027
    assert ok["total"] == 1
    assert ok["items"][0]["year"] == 2027
    assert ok["items"][0]["balance_period"] == "2027-03"
    assert ok["items"][0]["closing"] == "50000.00"


def test_voucher_neighbour_aligns_with_multi_token_keyword(client, auth, book, make_voucher):
    """审查 #5 回归：Web 端凭证列表与「上一张/下一张」neighbour 对空格多词 AND 保持严格一致。"""
    v1 = make_voucher("2026-03-01", dr=[("560207", "1000.00", "张三3月租金")], cr=[("1002", "1000.00", "付")], posted=True)
    v2 = make_voucher("2026-03-02", dr=[("560207", "1100.00", "张三补缴租金")], cr=[("1002", "1100.00", "付")], posted=True)
    make_voucher("2026-03-03", dr=[("560206", "200.00", "张三水电")], cr=[("1002", "200.00", "付")], posted=True)

    r_list = client.get(
        f"/api/books/{book.id}/vouchers",
        headers=auth,
        params={"keyword": "张三 租金"},
    )
    assert r_list.status_code == 200
    assert r_list.json()["total"] == 2

    r_nb = client.get(
        f"/api/books/{book.id}/vouchers/{v1.id}/neighbour",
        headers=auth,
        params={"keyword": "张三 租金"},
    )
    assert r_nb.status_code == 200, r_nb.text
    body = r_nb.json()
    assert body["total"] == 2
    assert body["index"] >= 0
    assert {v1.id, v2.id} & {body.get("prev_id"), body.get("next_id")}


def test_search_vouchers_all_years_date_narrow_abs_negative_and_overflow(
    db, admin_user, principal
):
    """审查 #6 / #7 / #8 回归：超 60 期账套 all_years 配日期放行、0 命中不推荐必挂参数、红字负区间拦截、超 8 词提示。"""
    tag = uuid.uuid4().hex[:6]
    long_book = Book(company_name=f"长账套公司{tag}", name=f"长账套{tag}", start_year=2020, start_month=1)
    db.add(long_book)
    db.flush()
    create_periods(db, long_book)
    install_chart(db, long_book.id, year=2020)
    by = ensure_book_year(db, long_book, 2020)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    for yr in range(2021, 2027):
        ensure_periods(db, long_book, yr)
        copy_chart(db, long_book.id, 2020, yr)
    db.add(UserBook(user_id=admin_user.id, book_id=long_book.id, role="OWNER"))
    db.commit()

    make_long = build_voucher_factory(db, long_book, admin_user)
    make_long("2020-05-01", dr=[("560207", "500.00", "远古记录词")], cr=[("1002", "500.00", "付")], posted=True)
    v26 = make_long("2026-03-10", dr=[("560207", "900.00", "近期记录词")], cr=[("1002", "900.00", "付")], posted=True)

    # 84 个月裸调 all_years=True 仍触发 60 个月上限
    err_long = call_tool_expect_error(
        "search_vouchers", principal, book_id=long_book.id, all_years=True,
    )
    assert err_long.code == "bad_request"

    # 但配合 date_from/date_to 收窄到 1 个月后放行
    narrow = call_tool(
        "search_vouchers", principal, book_id=long_book.id, all_years=True,
        date_from="2026-03-01", date_to="2026-03-31",
    )
    assert [i["voucher_id"] for i in narrow["items"]] == [v26.id]

    # 单年 0 命中且他年有记录时，超过 60 期的账套 hints 推荐 years=[...] 而不是必挂的 all_years=true
    miss = call_tool(
        "search_vouchers", principal, book_id=long_book.id, year=2026, keyword="远古记录词",
    )
    assert miss["total"] == 0
    assert any("years=" in h for h in miss.get("hints") or [])
    assert not any("传 all_years=true" in h for h in miss.get("hints") or [])

    # #7：match_abs_amount=True 传负数区间直接 400（不静默倒置成恒空）
    err_neg = call_tool_expect_error(
        "search_vouchers", principal, book_id=long_book.id, year=2026,
        min_amount="-1000", max_amount="-500", match_abs_amount=True,
    )
    assert err_neg.code == "bad_request"

    # #8：超过 8 词在 notes 里显式告知被忽略词
    over = call_tool(
        "search_vouchers", principal, book_id=long_book.id, year=2026,
        keyword="w1 w2 w3 w4 w5 w6 w7 w8 漏掉的第九词",
    )
    assert any("漏掉的第九词" in n for n in over["notes"])


def test_跨账套余额附挂只取一次期间(db, book, admin_user, make_voucher, principal):
    """跨 N 本账挂余额时，期间用**一条** ``IN`` 取回，而不是每本账各查一次。

    余额口径必须与「逐本查」逐字一致：仍然取该年度内最近一期有凭证的期间，
    没有凭证时取该年最后一期。这里两本账都有 2026-03 的凭证，所以两边都该
    落在 2026-03。
    """
    from sqlalchemy import event

    from app.core.db import engine as app_engine

    other = _new_book(db, admin_user, name="批量账套")
    make_voucher("2026-03-05", dr=[("1002", "15000.00", "收款A")],
                 cr=[("5001", "15000.00", "收入A")], posted=True)
    make_other = build_voucher_factory(db, other, admin_user)
    make_other("2026-03-08", dr=[("1002", "23000.00", "收款B")],
               cr=[("5001", "23000.00", "收入B")], posted=True)

    # 只数「按账套集合取全部期间」这一种形状：全字段投影 + ``book_id IN (...)``
    # + 不带 JOIN/聚合。引擎内部按需读期间版本号（``period.ord`` 投影 + JOIN
    # ``period_data_version``）与当前期是另外的形状，不该算进来 —— 它们是引擎
    # 自己的缓存键与口径，不属于这条批量化的目标。
    bulk = {"n": 0}

    def before(conn, cursor, statement, params, context, executemany):
        flat = " ".join(statement.split())
        if (flat.startswith("SELECT period.id, period.book_id, period.year")
                and "period.book_id IN (" in flat
                and " JOIN " not in flat
                and "count(" not in flat):
            bulk["n"] += 1

    event.listen(app_engine, "before_cursor_execute", before)
    try:
        cross = call_tool("find_subjects", principal, exact_code="1002",
                          include_balance=True)
    finally:
        event.remove(app_engine, "before_cursor_execute", before)

    by_book = {row["book_id"]: row for row in cross["items"]}
    assert by_book[book.id]["balance_period"] == "2026-03"
    assert by_book[other.id]["balance_period"] == "2026-03"
    assert by_book[book.id]["closing"] == "15000.00"
    assert by_book[other.id]["closing"] == "23000.00"
    # 逐本查会是 2 条（每本账各一条全表期间查询）；批量取只该有 1 条。
    assert bulk["n"] == 1, (
        f"批量取期间发了 {bulk['n']} 条：应当用一条 IN 取回全部账套的期间")
