"""报表 / 趋势的**质量闸**回归测试（评估报告 P0-1、P1-2、P1-5、P1-7）。

**这一组钉住什么。**
报表最大的风险不是报错，是**算出一张看起来完全正常、结论却是错的表**：

* 模板引用的科目在这本账里不存在 —— 引用它们的公式按 0 计算，合计照样算得出来；
* 资产总计与负债和所有者权益总计对不上 —— 差几万，返回体仍是一张格式完整的表；
* 利润表的净利润与同口径的收支趋势对不上 —— 两个工具给出两个净利润。

这三件事以前只以一条 warning 混在 ``notices[]`` 里，``errors`` 是空的 ——
不看 notices 的人会把错数当结论用。所以这里钉的是**闸门本身**：

* 校验不过 ⇒ **默认不给数**（结构化错误），确认要降级结果才传
  ``allow_degraded=true``；
* 降级结果必须带 ``quality=DEGRADED`` 与机器可读的 ``checks``（差多少、缺哪几个科目）；
* **出错时的回执里不能出现 ``quality=OK`` 之类的成功默认值** ——
  客户端会把「占位值」当成「校验通过」。

另外三组钉的是输出形状：双栏表两侧都要有行名（P1-2）、同比只比同月区间
（P1-5）、报表默认紧凑（P1-7）。
"""
from decimal import Decimal

import pytest
from sqlalchemy import select

from tests.mcp_helpers import (call_tool, call_tool_expect_error, make_principal)


# --------------------------------------------------------------------- 夹具


@pytest.fixture
def principal(db, admin_user):
    """一个对测试账套**有授权**的主体（账套夹具把管理员设成了 OWNER）。"""
    return make_principal(user_id=admin_user.id, username=admin_user.username)


# --------------------------------------------------------------------- 小工具


def render(principal, book, template_code="BALANCE_SHEET", period="2026-03", **kw):
    """渲染一张报表。"""
    return call_tool("render_report", principal, book_id=book.id,
                     template_code=template_code, period_code=period, **kw)


def render_expect_error(principal, book, template_code="BALANCE_SHEET",
                        period="2026-03", **kw):
    """渲染一张报表并**期望**它被质量闸拦下（返回结构化错误）。"""
    return call_tool_expect_error("render_report", principal, book_id=book.id,
                                   template_code=template_code,
                                   period_code=period, **kw)


def error_detail(failure) -> dict:
    """错误回执里的 ``error.detail``（质量闸把判据放在这里）。"""
    payload = failure.result.structured_content
    return payload["error"]["detail"]


def first_period(db, book):
    """账套的第一个会计期间（期初快照挂在这儿）。"""
    from app.models import Period

    return db.scalar(
        select(Period)
        .where(Period.book_id == book.id)
        .order_by(Period.ord)
        .limit(1)
    )


# --------------------------------------------------------------------- P0-1 质量闸


def test_模板引用的科目不存在时默认不出数(db, book, subjects, principal):
    """模板引用的科目在这本账里不存在 ⇒ 引用它的公式按 0 计算 ⇒ 拒绝出数。

    这是「一张看起来完全正常的表」里最隐蔽的一种：数字都在，合计也��得出来，
    只是**少了一整行科目的数**。
    """
    db.delete(subjects["2232"])      # 应付利润：资产负债表右栏引用它
    db.commit()

    failure = render_expect_error(principal, book)

    assert failure.code == "constraint_violation"
    assert "2232" in failure.message
    detail = error_detail(failure)
    assert detail["quality"] == "DEGRADED"
    assert detail["checks"]["missing_subject_codes"] == ["2232"]
    # **顶层与 error.detail 说同一件事**（2026-11-18）：质量闸拦下时顶层
    # quality 与 checks 就是 detail 里那一份，不再是一份空占位
    # （以前顶层 checks 说「没发现问题」、detail 说「缺 2232」，互相矛盾）。
    payload = failure.result.structured_content
    assert payload["quality"] == "DEGRADED"
    assert payload["checks"]["missing_subject_codes"] == ["2232"]
    assert payload["rows"] == []


def test_确认要降级结果时返回带标记的表(db, book, subjects, principal):
    """``allow_degraded=true`` 才给降级结果，而且必须带 DEGRADED 标记与判据。"""
    db.delete(subjects["2232"])
    db.commit()

    out = render(principal, book, allow_degraded=True)

    assert out["quality"] == "DEGRADED"
    assert out["checks"]["missing_subject_codes"] == ["2232"]
    assert out["rows"], "降级结果仍然要给行，但必须带着「不可信」的标记"
    assert any("DEGRADED" in note for note in out["notes"]), out["notes"]


def test_科目类别与模板用法矛盾时拒绝出数(db, book, subjects, principal):
    """同一个编码在这本账里是**另一个类别** ⇒ 报表会静默取到另一个科目的数。

    这比「科目不存在」更危险：不存在只是这一格为 0，类别不符是这一格
    **取到了别的科目的数**，而且不报错。
    """
    subjects["1002"].category = "LIABILITY"   # 银行存款被挂成负债类
    db.commit()

    failure = render_expect_error(principal, book)

    assert failure.code == "constraint_violation"
    detail = error_detail(failure)
    assert detail["checks"]["incompatible_subject_codes"] == ["1002"]
    assert "1002" in failure.message


def test_资产负债表不平且不是未结转损益时拒绝出数(db, book, subjects, principal):
    """期初有银行存款、权益那边是空的 ⇒ 表不平，而且差额不是未结转损益造成的。

    这种情况下给数就是给一张**错的表**：agent 拿着「资产 10 万、负债权益 0」
    去汇报，结论是错的。
    """
    from app.models import PeriodOpening

    period = first_period(db, book)
    db.add(PeriodOpening(book_id=book.id, period_id=period.id,
                          subject_id=subjects["1002"].id,
                          amount=Decimal("10000.00")))
    db.commit()

    failure = render_expect_error(principal, book)

    assert failure.code == "constraint_violation"
    detail = error_detail(failure)
    assert detail["checks"]["balanced"] is False
    assert detail["checks"]["difference"] == "10000.00"
    assert "不平" in failure.message


def test_账没关账时表不平但差额是未结转损益_不算报表缺陷(db, book, make_voucher,
                                                     principal):
    """没做期末结转的账，差额恰好等于未结转的损益 ⇒ **不是报表算错**。

    否则每本没关账的账都渲染不出报表 —— 那等于把闸门焊死。
    """
    make_voucher("2026-03-08", dr=[("1002", "20000.00", "收租")],
                 cr=[("5001", "20000.00", "租金收入")], posted=True)

    out = render(principal, book)

    assert out["quality"] == "OK"
    assert out["checks"]["balanced"] is False
    assert out["checks"]["difference"] == "20000.00"
    assert out["checks"]["difference_reason"] == "未结转损益"
    assert any("未结转" in note for note in out["notes"]), out["notes"]


def test_利润表净利润与同口径趋势净额对不上时拒绝出数(db, book, make_voucher,
                                                  principal):
    """非标准科目表：利润表按**固定科目编码**取数，覆盖不了本账的全部损益科目。

    这时利润表给的净利润与同口径（排除结转凭证）的收支趋势净额**不是同一个数**。
    本工具**不猜**科目前缀、不自动映射利润表行 —— 只把差额报出来并拒绝出数。
    """
    from app.models import Subject

    # 一个模板里没有的损益科目（内置利润表按 5001/5051/… 这类固定编码取数）
    db.add(Subject(book_id=book.id, year=2026, code="5999", name="其他收入（自定义）",
                    category="PROFIT", direction="CREDIT", is_leaf=True,
                    carry_forward=True))
    db.commit()
    make_voucher("2026-03-08", dr=[("1002", "5000.00", "收款")],
                 cr=[("5999", "5000.00", "收入")], posted=True)

    failure = render_expect_error(principal, book, template_code="INCOME_SHEET")

    assert failure.code == "constraint_violation"
    detail = error_detail(failure)
    assert detail["checks"]["profit_difference"] == "-5000.00"
    # 差额要报出来，**并且**说清这不是「修好了」而是「修不了」
    assert "-5000.00" in failure.message
    assert "不猜" in failure.message


def test_自定义模板不硬套内置表的平衡与利润校验(db, book, principal):
    """自定义模板没有「平衡校验」行、类型也不是利润表 ⇒ 那两项校验不适用。

    但**缺科目**是按模板自己的结构算的（公式引用了哪个编码、那个编码在不在），
    所以自定义模板同样拦得住。
    """
    from app.models import ReportCell, ReportCol, ReportRow, ReportTemplate

    tpl = ReportTemplate(book_id=book.id, code="MY_REPORT", name="我的表",
                         type="CUSTOM")
    db.add(tpl)
    db.flush()
    db.add(ReportCol(template_id=tpl.id, col_no=1, label="项目", kind="STATIC"))
    db.add(ReportCol(template_id=tpl.id, col_no=2, label="期末余额",
                      kind="BALANCE_CLOSING"))
    db.add(ReportRow(template_id=tpl.id, row_no=1, label="银行存款"))
    db.add(ReportCell(template_id=tpl.id, row_no=1, col_no=2,
                       formula='科目("1002","期末余额",{{本期}})'))
    db.commit()

    out = render(principal, book, template_code="MY_REPORT")

    assert out["quality"] == "OK"
    # 没有平衡校验行 ⇒ 不判平衡；不是利润表 ⇒ 不比净利润
    assert out["checks"]["balanced"] is None
    assert out["checks"]["profit_difference"] is None


# --------------------------------------------------------------------- P1-2 双栏表


def test_草稿定性只在真有未记账凭证时出现(db, book, make_voucher, principal):
    """「这张表是草稿口径的预计报表」不能无条件加。

    全已记账 / 已结账 / 空区间也这么写，会与同一返回体的 coverage 打架 ——
    agent 会把一张定稿表说成「预计数」，反过来也会把「这次没给草稿定性」
    当成漏了。同时钉住：只看已记账时，第一条 note 不能说「差的就是未记账那部分」
    （那个口径下两边根本不该有差）。
    """
    make_voucher("2026-03-08", dr=[("1002", "20000.00", "收租")],
                 cr=[("5001", "20000.00", "租金收入")], posted=True)

    posted_only = render(principal, book, include_unposted=False)
    assert not any("预计报表" in n for n in posted_only["notes"]), posted_only["notes"]
    assert not any("差的就是未记账凭证那部分" in n for n in posted_only["notes"]), \
        posted_only["notes"]
    assert any("两边数字应当完全相同" in n for n in posted_only["notes"]), \
        posted_only["notes"]

    make_voucher("2026-03-09", dr=[("1002", "1000.00", "收租")],
                 cr=[("5001", "1000.00", "租金收入")], posted=False)
    default = render(principal, book)
    assert default["coverage"]["unposted_vouchers"] == 1
    assert any("预计报表" in n for n in default["notes"]), default["notes"]


def test_含未记账口径但区间里没有草稿时不说两边有差(
        db, book, make_voucher, principal):
    """**默认含未记账 ≠ 一定与界面报表有差** —— 区间里没有草稿时一个字都不提。

    ``include_unposted`` 默认是 true，所以从前每张表的第一条 note 都是
    「本次含未记账凭证（与界面已记账报表差在草稿部分）」。可当区间里**一张
    未记账凭证都没有**（早就记完账、或都已结账）时，那句话是一句**假话**：
    agent 会照着对用户说「这张表与界面不一致，差在草稿」，而用户打开界面看到的
    是同一个数。现在改成**不说**：没有口径差就没有需要提醒的事，回包里也不必
    再补一句「两边一致」来占上下文。
    """
    make_voucher("2026-03-08", dr=[("1002", "20000.00", "收租")],
                 cr=[("5001", "20000.00", "租金收入")], posted=True)

    out = render(principal, book)          # include_unposted 默认 true
    assert out["coverage"]["unposted_vouchers"] == 0, out["coverage"]
    text = "".join(out["notes"])
    assert "草稿" not in text, out["notes"]
    assert "逐格一致" not in text, out["notes"]
    assert "界面" not in text, out["notes"]
    # 有草稿时仍然要说出「差在草稿部分」——否则这条修法会把该说的话一起删掉。
    make_voucher("2026-03-09", dr=[("1002", "1000.00", "收租")],
                 cr=[("5001", "1000.00", "租金收入")], posted=False)
    draft = render(principal, book)
    assert draft["coverage"]["unposted_vouchers"] == 1
    assert "差就在草稿部分" in "".join(draft["notes"]), draft["notes"]


def test_未记账口径在同一个回包里只说一遍(db, book, make_voucher, principal):
    """**同一条口径说三遍，agent 就会照着复述三遍。**

    从前含草稿时有三条 note 在说同一件事：「本次含未记账凭证（差在草稿部分）」、
    coverage_note 的「含未记账…数会变」、以及「是草稿口径的预计报表…数会变」。
    现在合并成一条：张数、定性、差在哪、怎么回到已记账口径，一次说完。
    """
    make_voucher("2026-03-08", dr=[("1002", "20000.00", "收租")],
                 cr=[("5001", "20000.00", "租金收入")], posted=True)
    make_voucher("2026-03-09", dr=[("1002", "1000.00", "收租")],
                 cr=[("5001", "1000.00", "租金收入")], posted=False)

    notes = render(principal, book)["notes"]
    mentioning = [n for n in notes if "未记账" in n]
    assert len(mentioning) == 1, mentioning
    merged = mentioning[0]
    # 这一条要把四件事都说全，否则「合并」就变成了「删信息」。
    for piece in ("1 张", "预计报表", "差就在草稿部分", "include_unposted=false"):
        assert piece in merged, (piece, merged)


def test_双栏表左右两半都有行名_列标明左右(db, book, make_voucher, principal):
    """资产负债表的左右两半**同名**（「期末余额」有两列），光看列名分不出左右。

    所以：列上给 ``side``（LEFT/RIGHT），行上给 ``right_label`` ——
    否则右半边只是一串没有名字的数。
    """
    make_voucher("2026-03-08", dr=[("1002", "20000.00", "收租")],
                 cr=[("5001", "20000.00", "租金收入")], posted=True)

    out = render(principal, book)

    sides = {c["col_no"]: c["side"] for c in out["columns"]}
    assert "LEFT" in sides.values() and "RIGHT" in sides.values()
    # 右半侧的行名不是空的（至少「短期借款」这一行要有）
    right_labels = [r["right_label"] for r in out["rows"] if r["right_label"]]
    assert right_labels, out["rows"]
    assert "短期借款" in right_labels


# --------------------------------------------------------------------- P1-5 同比


def test_同比只比同月区间_不比一整年(db, book, make_voucher, principal):
    """本年只有 1 月有数、上一年 12 个月都有数时，比的是**同月区间**。

    拿整年比整年得到的是「1 个月比 12 个月」—— 百分比看着精确，比的却不是
    同一件事，而它会被直接写进汇报。
    """
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    # 上一年：1 月 1000、12 月 9000 ⇒ 整年 10000
    make_voucher("2026-01-15", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    make_voucher("2026-12-15", dr=[("1002", "9000.00", "收款")],
                 cr=[("5001", "9000.00", "收入")], posted=True)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    # 本年只有 1 月有数
    make_voucher("2027-01-15", dr=[("1002", "1500.00", "收款")],
                 cr=[("5001", "1500.00", "收入")], posted=True)

    out = call_tool("income_expense_trend", principal, book_id=book.id, year=2027)

    # 比的区间要写出来：2027-01 vs 2026-01
    assert out["yoy_basis"] == "2027-01~2027-01 vs 2026-01~2026-01"
    # 1500 vs 1000 ⇒ +50%；拿上一年整年（10000）比会是 -85%
    assert out["yoy"]["income_change_pct"] == "50.00"
    assert any("同月区间" in note for note in out["notes"]), out["notes"]


# --------------------------------------------------------------------- P1-7 紧凑输出


def test_报表默认紧凑_可按需取空单元格与隐藏行(db, book, make_voucher, principal):
    """默认只返回**有值的单元格**，列信息在顶层声明一次。

    资产负债表 33 行 × 8 列里绝大多数格是空的，逐格返回一次是这张表变胖的
    主因；而「列名/口径」逐格重复一遍，对 agent 没有任何新信息。
    """
    make_voucher("2026-03-08", dr=[("1002", "20000.00", "收租")],
                 cr=[("5001", "20000.00", "租金收入")], posted=True)

    compact = render(principal, book)

    cells = [c for row in compact["rows"] for c in row["cells"]]
    assert cells
    # 空单元格不返回
    assert all(c["value"] is not None or c["error"] for c in cells)
    # 隐藏行（平衡校验行）默认不返回
    assert all(not r["hidden"] for r in compact["rows"])
    # 列名与列口径**只在顶层声明一次**，单元格里不重复
    assert all(set(c) <= {"col_no", "value", "error", "formula"} for c in cells)
    col_nos = {c["col_no"] for c in compact["columns"]}
    assert col_nos
    assert all(c["col_no"] in col_nos for c in cells)

    full = render(principal, book, include_empty=True, include_hidden=True)

    assert len(full["rows"]) > len(compact["rows"])
    assert any(r["hidden"] for r in full["rows"])
    assert any(c["value"] is None
               for row in full["rows"] for c in row["cells"])
