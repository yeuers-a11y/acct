"""2026-12-04 真实押金查询评估（2#712 黄晓楠）驱动的 MCP 全套优化测试。

覆盖全部 P0/P1/P2 改动：
1. 科目完整路径 ``path``（``find_subjects`` / ``global_search`` / ``ledger_balance`` / ``search_vouchers`` / ``get_account_ledger_line``）；
2. ``find_subjects``：全路径多词 AND、``path_prefix``、``parent_code``、``max_level``、``code_prefix`` 父级优先（BFS）；
3. ``global_search``：摘要命中分录回传所挂科目（含 ``path``）与 ``touched_subjects[]``、混合标识拆分（``2#712`` / ``2#712黄晓楠`` / ``712黄晓楠``）及防误拆保护、0 命中退避建议；
4. ``get_account_ledger_line``：非现金科目不再误报银行侧空 note、``from_period_code="earliest"``、``keyword`` 按摘要拆户 + ``filtered_summary`` 双口径汇总、``include_counterparty=true``；
5. ``search_vouchers``：复合凭证 ``counterparty_cash_ambiguous`` 提示与 ``subject_path``；
6. ``Book.accounting_notes``：迁移列 + MCP ``update_book_notes`` 自主维护（无人工 HTTP 表单入口、行锁与白名单权限校验）+ ``list_books`` / ``accounting_context`` / ``global_search`` 主动透出。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from app.accounting.periods import create_periods, ensure_periods
from app.accounting.years import copy_chart, ensure_book_year
from app.mcp.caliber import decompose_search_clauses
from app.models import AuditLog, Book, Subject, UserBook
from app.seed.chart_of_accounts import install_chart
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal, period_rows_of, rows_of


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _add_child_subject(
    db, *, book_id: int, year: int, parent: Subject, code: str, name: str, is_leaf: bool = True
) -> Subject:
    if parent.is_leaf:
        parent.is_leaf = False
        db.flush()
    s = Subject(
        book_id=book_id,
        year=year,
        code=code,
        name=name,
        parent_id=parent.id,
        level=parent.level + 1,
        category=parent.category,
        direction=parent.direction,
        is_leaf=is_leaf,
        active=True,
    )
    db.add(s)
    db.flush()
    return s


def _build_rent_book_scenario(db, admin_user):
    """构造 2025-2026「租金」账套：4 级楼栋/楼层/铺位树 + 同铺位换租户（孟强+黄晓楠）+ 多同名 712。"""
    tag = uuid.uuid4().hex[:6]
    b = Book(
        company_name=f"云座商业管理{tag}",
        name=f"租金{tag}",
        aliases="云座租金, 押金账",
        accounting_notes="铺位口语 2#712 对应 云座2号 › 7层 › 712；同铺位换租户共用末级科目，单户押金须按摘要拆分。",
        start_year=2025,
        start_month=1,
    )
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2025)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=b.id, role="OWNER", archived=False))
    db.flush()

    def _get(code: str) -> Subject:
        return db.scalar(
            select(Subject).where(Subject.book_id == b.id, Subject.year == 2025, Subject.code == code)
        )

    # 重命名 2202 为「应付账款押金」，并挂 云座1号 / 云座2号 两栋楼
    s_2202 = _get("2202")
    s_2202.name = "应付账款押金"
    db.flush()

    # 云座1号 › 7层 › 712（干扰项：不同楼栋、同铺位号）
    b1 = _add_child_subject(db, book_id=b.id, year=2025, parent=s_2202, code="220201", name="云座1号", is_leaf=False)
    b1_f7 = _add_child_subject(db, book_id=b.id, year=2025, parent=b1, code="22020108", name="7层", is_leaf=False)
    _add_child_subject(db, book_id=b.id, year=2025, parent=b1_f7, code="220201080012", name="712", is_leaf=True)

    # 云座2号 › 1层..7层（1~6 层每层塞 10 个末级铺位，共 60 个末级，专门检验 code_prefix 不会被挤出！）
    b2 = _add_child_subject(db, book_id=b.id, year=2025, parent=s_2202, code="220204", name="云座2号", is_leaf=False)
    for fl in range(1, 7):
        f_node = _add_child_subject(
            db, book_id=b.id, year=2025, parent=b2,
            code=f"2202040{fl}", name=f"{fl}层", is_leaf=False,
        )
        for u in range(1, 11):
            _add_child_subject(
                db, book_id=b.id, year=2025, parent=f_node,
                code=f"2202040{fl}00{u:02d}", name=f"{fl}{u:02d}", is_leaf=True,
            )
    b2_f7 = _add_child_subject(db, book_id=b.id, year=2025, parent=b2, code="22020408", name="7层", is_leaf=False)
    _add_child_subject(db, book_id=b.id, year=2025, parent=b2_f7, code="220204080012", name="712", is_leaf=True)

    # 同名 712 挂在 2203（应付租金）与 5001（租金收入）
    s_2203 = _get("2203")
    s_2203.name = "应付租金"
    r2 = _add_child_subject(db, book_id=b.id, year=2025, parent=s_2203, code="220304", name="云座2号", is_leaf=False)
    r2_f7 = _add_child_subject(db, book_id=b.id, year=2025, parent=r2, code="22030408", name="7层", is_leaf=False)
    _add_child_subject(db, book_id=b.id, year=2025, parent=r2_f7, code="220304080012", name="712", is_leaf=True)

    s_5001 = _get("5001")
    s_5001.name = "租金收入"
    i2 = _add_child_subject(db, book_id=b.id, year=2025, parent=s_5001, code="500104", name="云座2号", is_leaf=False)
    i2_f3 = _add_child_subject(db, book_id=b.id, year=2025, parent=i2, code="50010404", name="3层", is_leaf=False)
    _add_child_subject(db, book_id=b.id, year=2025, parent=i2_f3, code="500104040005", name="311", is_leaf=True)
    i2_f7 = _add_child_subject(db, book_id=b.id, year=2025, parent=i2, code="50010408", name="7层", is_leaf=False)
    _add_child_subject(db, book_id=b.id, year=2025, parent=i2_f7, code="500104080012", name="712", is_leaf=True)

    # 微信收款科目 100203
    s_1002 = _get("1002")
    _add_child_subject(db, book_id=b.id, year=2025, parent=s_1002, code="100203", name="微信", is_leaf=True)
    db.commit()

    make_v = build_voucher_factory(db, b, admin_user)
    # 老租户孟强 2025-07 两笔押金共 6,600
    make_v("2025-07-05", dr=[("100203", "3300.00", "收押金/孟强")], cr=[("220204080012", "3300.00", "房屋押金/孟强")], posted=True)
    make_v("2025-07-18", dr=[("100203", "3300.00", "收押金/孟强")], cr=[("220204080012", "3300.00", "房屋押金/孟强")], posted=True)
    # 新租户黄晓楠 2025-12-15 复合凭证（含杜润星 311 租金）
    v_hxn = make_v(
        "2025-12-15",
        dr=[
            ("100203", "10260.00", "房屋租金2025-12-15-2026-02-14/黄晓楠"),
            ("100203", "1700.00", "房屋租金2025-12-15-2026-01-14/杜润星"),
        ],
        cr=[
            ("220204080012", "5130.00", "房屋押金/黄晓楠"),
            ("220304080012", "2565.00", "房屋租金2026-01-15-2026-02-14/黄晓楠"),
            ("500104040005", "1700.00", "房屋租金2025-12-15-2026-01-14/杜润星"),
            ("500104080012", "2565.00", "房屋租金2025-12-15-2026-01-14/黄晓楠"),
        ],
        posted=True,
    )
    # 摘要里字面写了 2#712 的佣金凭证
    v_comm = make_v(
        "2025-12-20",
        dr=[("560207", "800.00", "2#712成交佣金")],
        cr=[("100203", "800.00", "微信支付2#712成交佣金")],
        posted=True,
    )

    # 跨年到 2026，并在 2026-11 记一笔普通凭证让当前在记期间推进到 2026-11
    ensure_periods(db, b, 2026)
    copy_chart(db, b.id, 2025, 2026)
    db.commit()
    make_v(
        "2026-11-10",
        dr=[("100203", "2565.00", "2026年11月房屋租金/黄晓楠")],
        cr=[("500104080012", "2565.00", "2026年11月房屋租金/黄晓楠")],
        posted=True,
    )
    return b, v_hxn, v_comm


def test_黄晓楠押金两步直达_完整复现真实场景(db, admin_user, principal):
    """原 7 步查询 → 2 步直达：global_search 带出 touched_subjects(path) + get_account_ledger_line 拆户。"""
    b, v_hxn, _v_comm = _build_rent_book_scenario(db, admin_user)

    # Step 1: global_search("黄晓楠")
    gs = call_tool("global_search", principal, query="黄晓楠")
    assert gs["voucher_total"] == 2
    # 账套口径备忘主动透出到 notes
    assert any("同铺位换租户共用末级科目" in n for n in gs["notes"])
    # 即使「黄晓楠」只写在摘要里，vouchers[].matched_subjects 也要带出完整路径科目
    hxn_v = next(v for v in gs["vouchers"] if v["voucher_id"] == v_hxn.id)
    assert any("220204080012 应付账款押金 › 云座2号 › 7层 › 712" == s for s in hxn_v["matched_subjects"])
    # touched_subjects 直接暴露 220204080012 及完整 path 与 subject_id
    touched_by_code = {t["code"]: t for t in gs["touched_subjects"]}
    assert "220204080012" in touched_by_code
    assert touched_by_code["220204080012"]["path"] == "应付账款押金 › 云座2号 › 7层 › 712"
    # next_steps 如实说清 search_vouchers 的行为（整张凭证的全部分录），
    # 并引导 from_period_code='earliest' —— 不再承诺一个做不到的裁剪参数。
    assert any("返回整张凭证的全部分录" in s for s in gs["next_steps"])
    assert any("from_period_code='earliest'" in s for s in gs["next_steps"])

    # Step 2: 一次调用 get_account_ledger_line 跨年拉全 + 按黄晓楠拆户 + 带对侧现金核对
    line = call_tool(
        "get_account_ledger_line",
        principal,
        book_id=b.id,
        subject_code="220204080012",
        from_period_code="earliest",
        keyword="黄晓楠",
        include_counterparty=True,
    )
    assert line["from_period"] == "2025-01"
    assert line["to_period"] == "2026-11"
    assert line["subject"]["path"] == "应付账款押金 › 云座2号 › 7层 › 712"
    # 全科目余额仍是 11,730.00（贷）
    assert line["summary"]["closing"] == "-11730.00"
    assert line["summary"]["entry_count"] == 3
    # 按摘要拆出的黄晓楠押金小计为 5,130.00（贷）
    fs = line["filtered_summary"]
    assert fs["entry_count"] == 1
    assert fs["credit"] == "5130.00"
    assert fs["debit"] == "0.00"
    assert fs["net"] == "-5130.00"
    assert fs["abs_net"] == "5130.00"
    assert fs["side"] == "贷"
    # 对侧科目与现金核对一次带回
    assert len(rows_of(line)) == 1
    row0 = rows_of(line)[0]
    assert row0["counterparty_cash"] is True
    assert any("100203" in cp and "微信" in cp for cp in row0["counterparty_subjects"])
    assert row0["counterparty_cash_ambiguous"] is False
    # Bug 修复验证：非现金押金科目不再报「没有可读的对账单流水 / 银行侧是空的」
    assert not any("没有可读的对账单流水" in n for n in line["notes"])

    # 边界验证：keyword 查空时 filtered_summary 归零，但全科目 summary 仍完整保留
    line_miss = call_tool(
        "get_account_ledger_line",
        principal,
        book_id=b.id,
        subject_code="220204080012",
        from_period_code="earliest",
        keyword="不存在的租户名",
    )
    assert line_miss["total"] == 0
    assert line_miss["summary"]["closing"] == "-11730.00"
    assert line_miss["filtered_summary"]["entry_count"] == 0
    assert line_miss["filtered_summary"]["side"] == "平"
    assert line_miss["filtered_summary"]["abs_net"] == "0.00"


def test_find_subjects_全路径匹配_路径过滤_直接下级与父级优先(db, admin_user, principal):
    """覆盖 path 字段、跨父子级 keyword、path_prefix、parent_code、max_level 与 code_prefix BFS 排序。"""
    b, _v_hxn, _v_comm = _build_rent_book_scenario(db, admin_user)

    # 1) 同名「712」全部带完整 path，一眼区分 4 个同名科目
    by_712 = call_tool("find_subjects", principal, book_id=b.id, year=2026, keyword="712")
    paths = {item["code"]: item["path"] for item in by_712["items"]}
    assert paths["220204080012"] == "应付账款押金 › 云座2号 › 7层 › 712"
    assert paths["220201080012"] == "应付账款押金 › 云座1号 › 7层 › 712"
    assert paths["220304080012"] == "应付租金 › 云座2号 › 7层 › 712"
    assert paths["500104080012"] == "租金收入 › 云座2号 › 7层 › 712"

    # 2) 跨父子级多词 keyword 与混合标识 2#712：一次精准锁定云座2号押金 712
    hit_multi = call_tool("find_subjects", principal, book_id=b.id, year=2026, keyword="押金 2号 712", only_leaf=True)
    assert [i["code"] for i in hit_multi["items"]] == ["220204080012"]

    hit_hash = call_tool("find_subjects", principal, book_id=b.id, year=2026, keyword="押金 2#712", only_leaf=True)
    assert [i["code"] for i in hit_hash["items"]] == ["220204080012"]

    # 3) path_prefix 支持多种分隔符与中间分支（单账套 & 跨账套）
    by_pp1 = call_tool("find_subjects", principal, book_id=b.id, year=2026, path_prefix="应付账款押金/云座2号/7层")
    assert {i["code"] for i in by_pp1["items"]} == {"22020408", "220204080012"}
    by_pp2 = call_tool("find_subjects", principal, book_id=b.id, year=2026, path_prefix="云座2号 › 7层", only_leaf=True)
    assert {i["code"] for i in by_pp2["items"]} == {"220204080012", "220304080012", "500104080012"}
    by_pp_cross = call_tool("find_subjects", principal, path_prefix="应付账款押金 › 云座2号 › 7层", only_leaf=True)
    assert any(i["book_id"] == b.id and i["code"] == "220204080012" for i in by_pp_cross["items"])
    # 段边界护栏：「云座2」不得误命中「云座2号」
    by_pp_boundary = call_tool("find_subjects", principal, book_id=b.id, year=2026, path_prefix="应付账款押金 › 云座2")
    assert by_pp_boundary["total"] == 0
    # 超出末页的翻页仍返回准确 total（单次 CTE + 越界回退 COUNT）
    by_712_overflow = call_tool("find_subjects", principal, book_id=b.id, year=2026, keyword="712", page=99)
    assert by_712_overflow["total"] == 4
    assert by_712_overflow["items"] == []

    # 4) parent_code 只看直接下级（220204 下只有 7 个楼层父科目，不含 61 个末级铺位）
    direct = call_tool("find_subjects", principal, book_id=b.id, year=2026, parent_code="220204")
    assert direct["total"] == 7
    assert "22020408" in {i["code"] for i in direct["items"]}
    assert all(not i["is_leaf"] for i in direct["items"])

    # 5) code_prefix="220204" 即便 page_size=10，父级（220204 + 1~7层）全部排在末级前，不再挤出 22020408！
    bfs = call_tool("find_subjects", principal, book_id=b.id, year=2026, code_prefix="220204", page_size=10)
    top_codes = [i["code"] for i in bfs["items"]]
    assert top_codes[0] == "220204"
    assert "22020408" in top_codes[:8]
    assert [i["level"] for i in bfs["items"]] == sorted(i["level"] for i in bfs["items"])

    # 6) max_level 限制级次 & 非法值报错
    lvl3 = call_tool("find_subjects", principal, book_id=b.id, year=2026, code_prefix="220204", max_level=3)
    assert all(i["level"] <= 3 for i in lvl3["items"])
    assert "22020408" in {i["code"] for i in lvl3["items"]}
    assert "220204080012" not in {i["code"] for i in lvl3["items"]}

    err = call_tool_expect_error("find_subjects", principal, book_id=b.id, max_level=0)
    assert err.code == "bad_request"


def test_global_search_混合标识拆分与防误拆(db, admin_user, principal):
    """验证 2#712、2#712黄晓楠、712黄晓楠精准命中且不产生单数字噪音，常规词不被误拆。"""
    # 词法护栏单元测试
    for normal in ("记0019", "尾号3756", "3260元", "2026/03/01", "2026年度", "云座2号"):
        clauses, decomposed = decompose_search_clauses([normal])
        assert not decomposed, f"{normal!r} 不应被拆词，得到 {clauses}"
        assert len(clauses) == 1 and clauses[0].variants == (normal,)

    b, v_hxn, v_comm = _build_rent_book_scenario(db, admin_user)

    # 1) global_search("2#712")：命中云座2号全部 3 个 712 科目（排除云座1号 712），且同时命中押金凭证和字面 2#712 佣金凭证
    r_unit = call_tool("global_search", principal, query="2#712", book_id=b.id)
    subj_codes = {s["code"] for s in r_unit["subjects"]}
    assert {"220204080012", "220304080012", "500104080012"}.issubset(subj_codes)
    assert "220201080012" not in subj_codes
    assert all(s["path"] for s in r_unit["subjects"])
    v_ids = {v["voucher_id"] for v in r_unit["vouchers"]}
    assert v_hxn.id in v_ids
    assert v_comm.id in v_ids

    # 2) global_search("2#712黄晓楠")：精准命中黄晓楠的 2#712 凭证，排除孟强与佣金凭证；
    #    且 touched_subjects / vouchers[].matched_subjects 不被同楼栋无关分录（311 杜润星）污染
    r_combo = call_tool("global_search", principal, query="2#712黄晓楠", book_id=b.id)
    assert r_combo["voucher_total"] == 2
    assert v_hxn.id in {v["voucher_id"] for v in r_combo["vouchers"]}
    assert v_comm.id not in {v["voucher_id"] for v in r_combo["vouchers"]}
    assert any("检测到混合标识" in n for n in r_combo["notes"])
    combo_touched_codes = {t["code"] for t in r_combo["touched_subjects"]}
    assert {"220204080012", "220304080012", "500104080012"}.issubset(combo_touched_codes)
    assert "500104040005" not in combo_touched_codes
    hxn_combo_v = next(v for v in r_combo["vouchers"] if v["voucher_id"] == v_hxn.id)
    assert all("311" not in s and "500104040005" not in s for s in hxn_combo_v["matched_subjects"])
    assert any("220204080012" in s for s in hxn_combo_v["matched_subjects"])

    # 2.5) 文本 + 显式金额联合反查：touched_subjects 与 matched_subjects 精确收敛到 5130 的押金科目
    r_text_amt = call_tool("global_search", principal, query="黄晓楠", amount="5130", book_id=b.id)
    assert [t["code"] for t in r_text_amt["touched_subjects"]] == ["220204080012"]
    assert r_text_amt["vouchers"][0]["matched_subjects"] == ["220204080012 应付账款押金 › 云座2号 › 7层 › 712"]

    # 2.6) 仅查 subjects 维度命中时，也应主动透出该账套的口径备忘
    r_subj_only = call_tool("global_search", principal, query="2#712", scopes=["subjects"], book_id=b.id)
    assert r_subj_only["subject_total"] >= 3
    assert any("同铺位换租户共用末级科目" in n for n in r_subj_only["notes"])

    # 3) 房号+姓名无 # 号（712黄晓楠）同样命中
    r_rc = call_tool("global_search", principal, query="712黄晓楠", book_id=b.id)
    assert r_rc["voucher_total"] == 2

    # 4) 混合标识 0 命中时给出高熵单词重试建议
    r_zero = call_tool("global_search", principal, query="9#999不存在的租户", book_id=b.id)
    assert r_zero["voucher_total"] == 0
    assert any("不存在的租户" in s for s in r_zero["next_steps"])

    # 5) 纯金额反查同样通过 touched_subjects 带出 220204080012 完整路径
    r_amt = call_tool("global_search", principal, amount="5130", book_id=b.id)
    assert any(
        t["code"] == "220204080012" and t["path"] == "应付账款押金 › 云座2号 › 7层 › 712"
        for t in r_amt["touched_subjects"]
    )


def test_ledger_balance_path与全路径过滤_以及复合凭证现金歧义提醒(db, book, subjects, make_voucher, principal):
    """验证 ledger_balance 输出 path/tsv 支持，以及多借多贷混现金+非现金复合凭证标记。"""
    # 给 1122 建二级科目以测多级 path
    p_1122 = subjects["1122"]
    sub_a = _add_child_subject(db, book_id=book.id, year=2026, parent=p_1122, code="112201", name="甲客户", is_leaf=True)
    db.commit()

    # 构造多借多贷且对侧同时含现金(1002)与非现金(112201)的复合凭证
    make_voucher(
        "2026-04-10",
        dr=[
            ("1002", "5000.00", "实收A客户"),
            ("112201", "2000.00", "计提甲客户应收"),
        ],
        cr=[
            ("5001", "5000.00", "收入A"),
            ("5001", "2000.00", "收入甲客户"),
        ],
        posted=True,
    )

    # 1) search_vouchers 返回 subject_path 并标出 counterparty_cash_ambiguous
    sv = call_tool("search_vouchers", principal, book_id=book.id, period_code="2026-04", include_entries=True)
    entries = sv["items"][0]["entries"]
    cr_entries = [e for e in entries if e["direction"] == "CREDIT"]
    assert all(e["counterparty_cash"] is True for e in cr_entries)
    assert all(e.get("counterparty_cash_ambiguous") is True for e in cr_entries)
    e_112201 = next(e for e in entries if e["subject_code"] == "112201")
    assert " › 甲客户" in e_112201["subject_path"]
    assert any("counterparty_cash_ambiguous=true" in n for n in sv["notes"])

    # 1.5) get_account_ledger_line(include_counterparty=True) 对同一复合凭证也统一标出 counterparty_cash_ambiguous
    line_comp = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="5001", period_code="2026-04", include_counterparty=True,
    )
    assert len(rows_of(line_comp)) == 2
    assert all(r["counterparty_cash"] is True for r in rows_of(line_comp))
    assert all(r["counterparty_cash_ambiguous"] is True for r in rows_of(line_comp))
    assert any("counterparty_cash_ambiguous=true" in n for n in line_comp["notes"])

    # 2) ledger_balance 输出 path、支持跨祖先 keyword 过滤与 TSV path 列
    lb = call_tool("ledger_balance", principal, book_id=book.id, period_code="2026-04", keyword="应收 甲客户")
    assert len(rows_of(lb)) == 1
    assert rows_of(lb)[0]["code"] == "112201"
    assert " › 甲客户" in rows_of(lb)[0]["path"]

    lb_tsv = call_tool(
        "ledger_balance", principal, book_id=book.id, period_code="2026-04",
        subject_ids=[sub_a.id], format="tsv", fields=["code", "path", "closing"],
    )
    assert "code\tpath\tclosing" in lb_tsv["table"]
    assert " › 甲客户" in lb_tsv["table"]


def test_book_accounting_notes_由AI通过MCP自主维护且无人工表单入口(
    client, auth, db, admin_user, plain_user, book, monkeypatch
):
    """验证 Book.accounting_notes 去掉人工 HTTP 表单入口，完全由 AI 通过 update_book_notes 维护。"""
    from app.mcp.auth import issue_token
    from tests.test_mcp_auth import mcp_post

    # 1) 人工 HTTP 接口不再暴露或接受 accounting_notes
    r_get = client.get(f"/api/books/{book.id}", headers=auth)
    assert r_get.status_code == 200
    assert "accounting_notes" not in r_get.json()
    r_put = client.put(
        f"/api/books/{book.id}",
        json={"name": book.name, "accounting_notes": "人工不该写入"},
        headers=auth,
    )
    assert r_put.status_code == 200
    assert "accounting_notes" not in r_put.json()
    db.refresh(book)
    assert book.accounting_notes == ""

    # 2) AI 通过 MCP update_book_notes 自主写入（直落库，无需审批）
    row, raw_token = issue_token(
        db, user=admin_user, name="ai-notes-agent", created_by="test"
    )
    db.commit()
    p_ai = make_principal(
        user_id=admin_user.id, username=admin_user.username,
        token_id=row.id, token_name=row.name,
    )

    note_v1 = "铺位口语 2#712 对应 云座2号 › 7层 › 712；同铺位押金按摘要拆租户。"
    res1 = call_tool(
        "update_book_notes", p_ai,
        book_id=book.id, accounting_notes=note_v1, expected_previous="",
    )
    assert res1["caliber"] == "book_notes"
    assert res1["updated"] is True
    assert res1["previous_notes"] == ""
    assert res1["accounting_notes"] == note_v1
    audit_row = db.scalar(
        select(AuditLog)
        .where(AuditLog.entity == "book", AuditLog.entity_id == str(book.id), AuditLog.action == "UPDATE")
        .order_by(AuditLog.id.desc())
        .limit(1)
    )
    assert audit_row is not None
    assert audit_row.before == {"accounting_notes": ""}
    assert audit_row.after == {"accounting_notes": note_v1}

    # 3) 重复写入相同内容不报错且 updated=False
    res_same = call_tool(
        "update_book_notes", p_ai,
        book_id=book.id, accounting_notes=note_v1, expected_previous=note_v1,
    )
    assert res_same["updated"] is False

    # 4) 乐观锁：expected_previous 对不上则拒绝覆盖
    err_lock = call_tool_expect_error(
        "update_book_notes", p_ai,
        book_id=book.id, accounting_notes="并发覆盖", expected_previous="旧的错误值",
    )
    assert err_lock.code == "bad_request"
    assert "expected_previous" in err_lock.message

    # 5) 合并更新后，list_books / accounting_context 立即透出
    note_v2 = note_v1 + " 代收电费挂其他应付款，不计入收入。"
    res2 = call_tool(
        "update_book_notes", p_ai,
        book_id=book.id, accounting_notes=note_v2, expected_previous=note_v1,
    )
    assert res2["updated"] is True
    assert res2["previous_notes"] == note_v1
    assert res2["accounting_notes"] == note_v2

    lb = call_tool("list_books", p_ai, keyword="云座2号")
    hit = next((item for item in lb["items"] if item["id"] == book.id), None)
    assert hit is not None and hit["accounting_notes"] == note_v2

    ac = call_tool("accounting_context", p_ai, book_id=book.id)
    assert ac["book"]["accounting_notes"] == note_v2
    assert any(note_v2 in n for n in ac["notes"])

    # 6) 长度超 1000 字拒绝
    err_len = call_tool_expect_error(
        "update_book_notes", p_ai,
        book_id=book.id, accounting_notes="口" * 1001,
    )
    assert err_len.code == "bad_request"

    # 7) VIEWER 角色禁止写入；异常/未知角色白名单 fail-closed 拒绝；ACCOUNTANT 允许写入
    ub_plain = UserBook(user_id=plain_user.id, book_id=book.id, role="VIEWER", archived=False)
    db.add(ub_plain)
    v_row, _v_tok = issue_token(
        db, user=plain_user, name="viewer-agent", created_by="test"
    )
    db.commit()
    p_viewer = make_principal(
        user_id=plain_user.id, username=plain_user.username,
        token_id=v_row.id, token_name=v_row.name,
    )
    err_viewer = call_tool_expect_error(
        "update_book_notes", p_viewer,
        book_id=book.id, accounting_notes="VIEWER 不该写得进去",
    )
    assert err_viewer.code == "forbidden"
    assert "VIEWER" in err_viewer.message

    # 白名单 fail-closed：非 WRITE_ROLES 的未知角色必须拒绝
    from app.mcp.tools import navigation as nav_mod

    monkeypatch.setattr(
        nav_mod,
        "require_book_access",
        lambda _db, _principal, _bid: UserBook(
            user_id=plain_user.id, book_id=book.id, role="UNKNOWN_ROLE", archived=False
        ),
    )
    err_unknown = call_tool_expect_error(
        "update_book_notes", p_viewer,
        book_id=book.id, accounting_notes="未知角色不该写得进去",
    )
    assert err_unknown.code == "forbidden"
    monkeypatch.undo()

    # ACCOUNTANT 具备写权限，可正常维护口径备忘
    ub_plain.role = "ACCOUNTANT"
    db.commit()
    note_v3 = note_v2 + " 会计补充核实口径。"
    res_acc = call_tool(
        "update_book_notes", p_viewer,
        book_id=book.id, accounting_notes=note_v3, expected_previous=note_v2,
    )
    assert res_acc["updated"] is True
    assert res_acc["accounting_notes"] == note_v3

    # 7.5) 紧急停写总开关打开时，update_book_notes 同样被立刻拒绝
    from app.core.config import settings

    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", True)
    err_kill = call_tool_expect_error(
        "update_book_notes", p_ai,
        book_id=book.id, accounting_notes="总开关打开时不该写得进去",
    )
    assert err_kill.code == "forbidden"
    assert "总开关" in err_kill.message
    monkeypatch.undo()

    # 7.6) 管理员被授权为 VIEWER 时与 HTTP 侧一致同样禁止写入（不给 is_admin 绕过例外）
    ub_admin = db.scalar(
        select(UserBook).where(UserBook.user_id == admin_user.id, UserBook.book_id == book.id)
    )
    ub_admin.role = "VIEWER"
    db.commit()
    err_admin_viewer = call_tool_expect_error(
        "update_book_notes", p_ai,
        book_id=book.id, accounting_notes="管理员为VIEWER也不该写得进去",
    )
    assert err_admin_viewer.code == "forbidden"
    assert "VIEWER" in err_admin_viewer.message
    ub_admin.role = "OWNER"
    db.commit()

    # 8) 已归档账套禁止写入
    ub_admin.archived = True
    db.commit()
    err_arch = call_tool_expect_error(
        "update_book_notes", p_ai,
        book_id=book.id, accounting_notes="归档账套不该写得进去",
    )
    assert err_arch.code == "forbidden"
    assert "归档" in err_arch.message

    # 恢复非归档，验证空串清空与完整 HTTP MCP 调用链路
    ub_admin.archived = False
    db.commit()
    r_mcp = mcp_post(
        client, raw_token, "tools/call",
        {"name": "update_book_notes", "arguments": {"book_id": book.id, "accounting_notes": ""}},
    )
    assert r_mcp.status_code == 200
    ac_after = call_tool("accounting_context", p_ai, book_id=book.id)
    assert ac_after["book"]["accounting_notes"] == ""


def test_口径备忘没改动时不回两遍同一段文本(db, book, admin_user):
    """``updated=false`` 时省掉 ``previous_notes``。

    那时「旧值」与「现值」**逐字相同**，回两遍就是同一段最长 1000 字的文本
    加倍占上下文。真正会变的那一路（updated=true）两条都保留 —— 那才是对照。
    """
    from app.mcp.auth import issue_token

    row, _raw = issue_token(db, user=admin_user, name="notes-dedup", created_by="test")
    db.commit()
    p_ai = make_principal(user_id=admin_user.id, username=admin_user.username,
                          token_id=row.id, token_name=row.name)
    note = "同铺位押金按摘要拆租户；代收电费挂其他应付款。"

    first = call_tool("update_book_notes", p_ai, book_id=book.id,
                      accounting_notes=note, expected_previous="")
    assert first["updated"] is True
    assert first["previous_notes"] == "", first
    assert first["accounting_notes"] == note

    same = call_tool("update_book_notes", p_ai, book_id=book.id,
                     accounting_notes=note, expected_previous=note)
    assert same["updated"] is False
    assert "previous_notes" not in same, same
    assert same["accounting_notes"] == note, same
