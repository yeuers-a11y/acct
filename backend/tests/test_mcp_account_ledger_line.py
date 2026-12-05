"""普通账户账面逐笔线（``get_account_ledger_line``）的契约测试。

**这一组要钉住什么。**
共享卡账面侧（``get_shared_card_ledger_line``）已经有一份「逐笔 + 每一笔
之后的余额」的视图；普通账户这一份必须与它**同一套字段、同一个口径**，
否则 agent 拿两种资金卡对账时要写两套代码。所以最重的两条是：

* **字段集合逐字相同**（含 ``reconciled``），余额**带符号**（借正贷负）；
* **逐笔之后的余额与 ``ledger_balance`` 的期末逐分相同** —— 两边都取自
  宿主账簿引擎，对不上就说明其中一边自己又滚了一遍余额。

其余钉的是拒绝路径（非末级、跨年 id、不存在的科目）、分页不改变汇总，
以及「没有对账单」这句实话。
"""
import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.mcp.schemas import AccountLedgerRow, SharedCardLedgerRow
from app.models import BankStatement, Subject
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal, period_rows_of, rows_of


@pytest.fixture
def principal(db, admin_user):
    """一个对测试账套**有授权**的主体（账套夹具把管理员设成了 OWNER）。"""
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _parent_subject(db, book, subjects):
    """账套里**有下级**的一个科目（用来验「非末级」的拒绝路径）。"""
    child_ids = set(db.scalars(
        select(Subject.parent_id).where(
            Subject.book_id == book.id, Subject.parent_id.is_not(None))
    ).all())
    return next(s for s in subjects.values() if s.id in child_ids)


def test_逐笔行带符号余额且与余额表期末逐分相同(db, book, subjects, make_voucher,
                                              principal):
    """两笔之后余额 700.00；与 ``ledger_balance`` 的期末是同一个数。"""
    account = subjects["1002"]
    make_voucher("2026-03-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    make_voucher("2026-03-09", dr=[("560207", "300.00", "房租")],
                 cr=[("1002", "300.00", "付房租")], posted=True)

    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id, period_code="2026-03")

    assert out["caliber"] == "account_ledger_line"
    assert out["total"] == 2
    first, second = rows_of(out)
    assert first["direction"] == "DEBIT"
    assert first["amount"] == "1000.00"
    assert first["book_balance"] == "1000.00"
    assert second["direction"] == "CREDIT"
    assert second["amount"] == "300.00"
    assert second["book_balance"] == "700.00"
    # 单成员账套：加总余额就是本账余额
    assert second["aggregate_balance"] == second["book_balance"]
    # 宿主明细账不暴露分录主键 —— 序列化时省略 id，避免每行 null 占位（模型字段仍与共享卡对齐）
    # 压缩档位下 id 是一列常量 None（键还在、值为 None）——
    # 两种形状的共同点是「没有暴露分录主键」。
    assert first.get("id") is None
    # 普通账户没有人工核对组：恒 false，且**字段说明**里说清它不表示「从未核对」
    # （notes 不再复读这条 —— 它在工具描述与字段说明里，重复只会稀释真正的提醒）
    assert first["reconciled"] is False
    assert "没有人工核对组" in AccountLedgerRow.model_fields["reconciled"].description

    assert period_rows_of(out, "periods") == [{
        "month": "2026-03", "opening": "0.00", "debit": "1000.00",
        "credit": "300.00", "closing": "700.00", "count": 2,
        # **zero_activity**：这一期该科目有没有分录（判据是真实条数）——
        # 这期有 2 笔，所以是 False。
        "zero_activity": False,
    }]
    assert out["summary"]["closing"] == "700.00"
    assert out["summary"]["entry_count"] == 2

    balance = call_tool("ledger_balance", principal, book_id=book.id,
                        period_code="2026-03", subject_ids=[account.id])
    row = next(r for r in rows_of(balance) if r["code"] == "1002")
    assert Decimal(out["summary"]["closing"]) == Decimal(row["closing"])


def test_行字段与共享卡账面侧是同一套():
    """两边的行模型字段集合**逐字相同** —— 否则就是又立了一套口径。"""
    assert set(AccountLedgerRow.model_fields) == set(SharedCardLedgerRow.model_fields)


def test_分页只影响rows_汇总仍覆盖整个区间(db, book, subjects, make_voucher,
                                         principal):
    """分页是「这一页给几笔」，不是「只查这几笔」。"""
    account = subjects["1002"]
    for month in ("01", "02", "03"):
        make_voucher(f"2026-{month}-05", dr=[("1002", "100.00", "收款")],
                     cr=[("5001", "100.00", "收入")], posted=True)

    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id, from_period_code="2026-01",
                    period_code="2026-03", page=2, page_size=1)

    assert out["total"] == 3
    assert len(rows_of(out)) == 1
    assert rows_of(out)[0]["period"] == "2026-02"
    # 汇总与逐期不随分页变化
    assert out["summary"]["entry_count"] == 3
    assert out["summary"]["closing"] == "300.00"
    assert [p["month"] for p in period_rows_of(out, "periods")] == ["2026-01", "2026-02", "2026-03"]
    # 跨月连续：每月的期初接上个月的期末
    assert period_rows_of(out, "periods")[1]["opening"] == period_rows_of(out, "periods")[0]["closing"]
    assert period_rows_of(out, "periods")[2]["opening"] == period_rows_of(out, "periods")[1]["closing"]


def test_未记账分录默认在线上_只看已记账时不在(db, book, subjects, make_voucher,
                                          principal):
    account = subjects["1002"]
    make_voucher("2026-04-05", dr=[("1002", "500.00", "收款")],
                 cr=[("5001", "500.00", "收入")], posted=True)
    make_voucher("2026-04-06", dr=[("1002", "200.00", "草稿收款")],
                 cr=[("5001", "200.00", "收入")], posted=False)

    both = call_tool("get_account_ledger_line", principal, book_id=book.id,
                     subject_id=account.id, period_code="2026-04")
    assert both["total"] == 2
    assert {r["posted"] for r in rows_of(both)} == {True, False}
    assert both["summary"]["closing"] == "700.00"

    posted_only = call_tool("get_account_ledger_line", principal, book_id=book.id,
                            subject_id=account.id, period_code="2026-04",
                            include_unposted=False)
    assert posted_only["total"] == 1
    assert posted_only["summary"]["closing"] == "500.00"
    assert any("只含已记账" in n for n in posted_only["notes"])


def test_账面线带覆盖度_分得清没有分录与被口径排除(db, book, subjects,
                                                  make_voucher, principal):
    """**有草稿但被口径排除**与**真的没有分录**必须分得开。

    窗口取「账套首期至本期」—— 期初/期末本来就依赖这之外的更早发生额，
    只看本期会把早期草稿藏掉，报出一个错误的 FULL。
    """
    account = subjects["1002"]
    make_voucher("2026-05-05", dr=[("1002", "100.00", "收款")],
                 cr=[("5001", "100.00", "收入")], posted=False)

    both = call_tool("get_account_ledger_line", principal, book_id=book.id,
                     subject_id=account.id, period_code="2026-05")
    assert both["total"] == 1
    assert both["coverage"]["unposted_vouchers"] == 1

    posted_only = call_tool("get_account_ledger_line", principal, book_id=book.id,
                            subject_id=account.id, period_code="2026-05",
                            include_unposted=False)
    assert posted_only["total"] == 0
    assert posted_only["coverage"]["excluded_unposted_vouchers"] == 1
    assert posted_only["coverage"]["completeness"] == "PARTIAL"
    assert any("没有算进来" in n for n in posted_only["notes"])


def test_没有对账单时说清银行侧是空的(db, book, subjects, principal):
    account = subjects["1002"]
    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id, period_code="2026-05")
    assert out["bank_available"] is False
    assert any("没有可读的对账单流水" in n for n in out["notes"])


def test_有对账单时bank_available为真(db, book, subjects, principal):
    account = subjects["1002"]
    db.add(BankStatement(book_id=book.id, account_subject_id=account.id,
                         account_subject_code=account.code))
    db.commit()
    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id, period_code="2026-05")
    assert out["bank_available"] is True
    assert not any("没有可读的对账单流水" in n for n in out["notes"])


def test_不传期间时取当前在记的那一期(db, book, subjects, make_voucher, principal):
    account = subjects["1002"]
    make_voucher("2026-07-05", dr=[("1002", "100.00", "收款")],
                 cr=[("5001", "100.00", "收入")], posted=True)
    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id)
    assert out["to_period"] == "2026-07"
    # 取了哪一期由 ``to_period`` 证明；「不传就取当前在记的那一期」写在工具说明里。
    from app.mcp.tools.detail import _DESC_ACCOUNT_LEDGER
    assert "不传期间时取账套当前在记的那一期" in _DESC_ACCOUNT_LEDGER
    assert out["total"] == 1


def test_非末级科目明确拒绝(db, book, subjects, principal):
    parent = _parent_subject(db, book, subjects)
    failure = call_tool_expect_error("get_account_ledger_line", principal,
                                     book_id=book.id, subject_id=parent.id,
                                     period_code="2026-03")
    assert failure.code == "bad_request"
    assert "不是末级科目" in failure.message


def test_跨年科目id明确拒绝(db, book, subjects, principal):
    """科目表每个年度各有一份：拿 2026 年的 id 查 2027 年的账要报错。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    account = subjects["1002"]
    failure = call_tool_expect_error("get_account_ledger_line", principal,
                                     book_id=book.id, subject_id=account.id,
                                     period_code="2027-03")
    assert failure.code == "bad_request"
    assert "科目表" in failure.message


def test_不存在的科目返回404(db, book, principal):
    failure = call_tool_expect_error("get_account_ledger_line", principal,
                                     book_id=book.id, subject_id=999999,
                                     period_code="2026-03")
    assert failure.code == "not_found"


def test_没有权限的账套整次拒绝(db, plain_user, book, subjects):
    outsider = make_principal(user_id=plain_user.id, username=plain_user.username)
    failure = call_tool_expect_error("get_account_ledger_line", outsider,
                                     book_id=book.id,
                                     subject_id=subjects["1002"].id,
                                     period_code="2026-03")
    assert failure.code == "forbidden"


def test_期间格式不合法报参数错误(db, book, subjects, principal):
    failure = call_tool_expect_error("get_account_ledger_line", principal,
                                     book_id=book.id,
                                     subject_id=subjects["1002"].id,
                                     period_code="2026/03")
    assert failure.code == "bad_request"


def test_periods_mode_按需精简与拆户自动降级(db, book, subjects, make_voucher, principal):
    """默认 auto：普通查询只返回有发生额期间（nonempty），拆户传 keyword 自动降级为 none；显式 full 保留空月。"""
    import json

    # 12 个月里只有 01 月与 10 月有发生额，其余 10 个月为空期间
    make_voucher("2026-01-10", dr=[("1002", "5000.00", "收押金/黄文力")],
                 cr=[("2202", "5000.00", "收押金/黄文力")], posted=True)
    make_voucher("2026-01-15", dr=[("1002", "3000.00", "收押金/李四")],
                 cr=[("2202", "3000.00", "收押金/李四")], posted=True)
    make_voucher("2026-10-20", dr=[("2202", "2000.00", "退部分押金/黄文力")],
                 cr=[("1002", "2000.00", "退部分押金/黄文力")], posted=True)

    # 1) 默认 auto（无 keyword）=> nonempty：只输出 2 个非空月，summary 仍覆盖全区间
    auto_out = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        from_period_code="2026-01", period_code="2026-12",
    )
    assert auto_out["periods_mode"] == "nonempty"
    assert auto_out["periods_total"] == 12
    assert [p["month"] for p in period_rows_of(auto_out, "periods")] == ["2026-01", "2026-10"]
    assert auto_out["summary"]["closing"] == "-6000.00"
    assert auto_out["summary"]["entry_count"] == 3

    # 2) 显式 full => 返回全部 12 个月
    full_out = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        from_period_code="2026-01", period_code="2026-12",
        periods_mode="full",
    )
    assert full_out["periods_mode"] == "full"
    assert "periods_total" not in full_out
    assert len(period_rows_of(full_out, "periods")) == 12

    # 3) 显式 none => periods 为空
    none_out = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        from_period_code="2026-01", period_code="2026-12",
        periods_mode="none",
    )
    assert none_out["periods_mode"] == "none"
    assert period_rows_of(none_out, "periods") == []
    assert none_out["periods_total"] == 12

    # 4) 拆户传 keyword + 默认 auto => 自动降级为 none，且给出每行滚动 filtered_balance
    kw_out = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        from_period_code="earliest", period_code="2026-12",
        keyword="黄文力", include_counterparty=True,
    )
    assert kw_out["periods_mode"] == "none"
    assert period_rows_of(kw_out, "periods") == []
    assert kw_out["periods_total"] == 12
    assert kw_out["summary"]["closing"] == "-6000.00"
    assert kw_out["filtered_summary"]["net"] == "-3000.00"
    assert [r["filtered_balance"] for r in rows_of(kw_out)] == ["-5000.00", "-3000.00"]
    # book_balance 仍是全科目余额（中间混着李四 3000）
    assert [r["book_balance"] for r in rows_of(kw_out)] == ["-5000.00", "-6000.00"]
    # 倒序时每行 filtered_balance 仍按正序滚动
    kw_desc = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        from_period_code="earliest", period_code="2026-12",
        keyword="黄文力", order="desc",
    )
    assert [r["filtered_balance"] for r in rows_of(kw_desc)] == ["-3000.00", "-5000.00"]

    # 5) 拆户显著瘦身：与 full 模式相比响应字节明显下降
    kw_full = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        from_period_code="earliest", period_code="2026-12",
        keyword="黄文力", include_counterparty=True, periods_mode="full",
    )
    assert len(json.dumps(kw_out, ensure_ascii=False)) < len(json.dumps(kw_full, ensure_ascii=False))
    assert any("periods" in n for n in kw_full["notes"])

    # 6) 非法 periods_mode 报错
    bad = call_tool_expect_error(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        period_code="2026-12", periods_mode="compact",
    )
    assert bad.code == "bad_request"


def test_fields与tsv紧凑表裁剪分录列(db, book, subjects, make_voucher, principal):
    """支持 format=tsv 与 fields 列裁剪，与 ledger_balance 保持一致。"""
    make_voucher("2026-03-08", dr=[("1002", "1000.00", "收押金/黄文力")],
                 cr=[("2202", "1000.00", "收押金/黄文力")], posted=True)
    make_voucher("2026-03-10", dr=[("2202", "400.00", "退押金/黄文力")],
                 cr=[("1002", "400.00", "退押金/黄文力")], posted=True)

    # 1) format=tsv 默认列（拆户自动含 filtered_balance，含对侧科目时自动附带对侧列）
    tsv = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        period_code="2026-03", keyword="黄文力",
        include_counterparty=True, format="tsv",
    )
    assert rows_of(tsv) == []
    assert tsv["total"] == 2
    assert tsv["paging"]["returned"] == 2
    lines = tsv["table"].splitlines()
    assert len(lines) == 3
    header = lines[0].split("\t")
    assert header == [
        "voucher_date", "voucher_no", "summary", "direction",
        "amount", "book_balance", "filtered_balance",
        "counterparty_cash", "counterparty_subjects",
    ]
    assert "true" in lines[1]

    # 2) format=json + fields 精确裁剪每行键集合
    slim_json = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        period_code="2026-03", keyword="黄文力",
        fields=["voucher_date", "summary", "direction", "amount", "filtered_balance"],
    )
    assert "table" not in slim_json
    assert len(rows_of(slim_json)) == 2
    assert set(rows_of(slim_json)[0].keys()) == {
        "voucher_date", "summary", "direction", "amount", "filtered_balance",
    }

    # 3) 非法列名与空 fields 明确报错
    bad_col = call_tool_expect_error(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        period_code="2026-03", fields=["voucher_date", "not_a_col"],
    )
    assert bad_col.code == "bad_request"
    bad_empty = call_tool_expect_error(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        period_code="2026-03", fields=[],
    )
    assert bad_empty.code == "bad_request"


def test_非现金科目notes去重且不误导银行方向(db, book, subjects, make_voucher, principal):
    """非现金科目不再输出「与银行方向相反（收钱=借方）」；earliest/单页/含未记账不再重复刷屏。"""
    make_voucher("2026-02-05", dr=[("1002", "500.00", "收押金/张三")],
                 cr=[("2202", "500.00", "收押金/张三")], posted=False)

    dep = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        from_period_code="earliest", period_code="2026-02",
        keyword="张三",
    )
    assert not any("与银行方向相反" in n for n in dep["notes"])
    assert not any("未记账的分录也在这条线上" in n for n in dep["notes"])
    assert not any("不只是本次区间" in n for n in dep["notes"])
    assert not any("每页最多" in n for n in dep["notes"])
    assert any("本次口径含未记账" in n for n in dep["notes"])

    # 现金科目仍保留银行方向提示
    cash = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="1002",
        period_code="2026-02",
    )
    assert any("与银行方向相反" in n for n in cash["notes"])


def test_earliest超出跨月上限时给出精确分段建议(db, book, subjects, principal, monkeypatch):
    """账套跨月超出 mcp_max_range_months 时，earliest 给出可直接照抄的分段建议。"""
    from app.core.config import settings

    monkeypatch.setattr(settings, "mcp_max_range_months", 6)
    failure = call_tool_expect_error(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202",
        from_period_code="earliest", period_code="2026-12",
    )
    assert failure.code == "bad_request"
    assert "2026-01 ~ 2026-06" in failure.message
    assert "2026-07 ~ 2026-12" in failure.message


def test_大结果截断时periods也能一起裁剪(tmp_path, monkeypatch):
    """periods 已模型化为 LedgerPeriodRow，触发 artifact 阈值时会与 rows 同步裁剪。"""
    from app.core.config import settings
    from app.mcp import artifacts
    from app.mcp.schemas import AccountLedgerLineResult, LedgerPeriodRow, SubjectRow
    from tests.mcp_helpers import make_ctx

    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 512)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 3)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")

    res = AccountLedgerLineResult(
        caliber="account_ledger_line",
        book_id=1,
        book_name="测试账套",
        subject=SubjectRow(
            id=1, code="2202", name="应付账款",
            category="LIABILITY", category_name="负债",
            direction="CREDIT", level=1, is_leaf=True,
            is_cash=False, active=True, year=2026,
        ),
        from_period="2022-01",
        to_period="2026-11",
        periods_mode="full",
        periods=[
            LedgerPeriodRow(
                month=f"202{2 + i // 12}-{1 + i % 12:02d}",
                opening="0.00", debit="0.00", credit="0.00", closing="0.00", count=0,
            )
            for i in range(59)
        ],
        rows=[AccountLedgerRow(voucher_id=i, summary=f"摘要{i}") for i in range(10)],
        total=10,
    )
    spilled = artifacts.maybe_spill(res, ctx=make_ctx())
    assert spilled.artifact is not None
    cut_fields = {c.field: (c.returned, c.total) for c in spilled.artifact.truncated}
    # preview_rows 只是**行数**上限；预算按实际序列化字节收敛，所以内联可能更少。
    assert period_rows_of(cut_fields, "periods")[1] == 59
    assert rows_of(cut_fields)[1] == 10
    assert period_rows_of(cut_fields, "periods")[0] <= 3 and rows_of(cut_fields)[0] <= 3
    assert len(spilled.periods) == period_rows_of(cut_fields, "periods")[0]
    assert len(spilled.rows) == rows_of(cut_fields)[0]
    body = spilled.model_dump_json().encode("utf-8")
    assert len(body) <= settings.mcp_artifact_threshold_bytes or any(
        "超过预算" in n for n in spilled.notes)

    saved = json.loads(
        artifacts.resolve(spilled.artifact.url.rsplit("/", 1)[-1]).read_text("utf-8"))
    assert len(period_rows_of(saved, "periods")) == 59 and len(rows_of(saved)) == 10
