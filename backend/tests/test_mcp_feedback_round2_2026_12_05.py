"""2026-12-05 真实使用测试**第 2 轮**（3 个样本）驱动的 MCP 整改测试。

第 1 轮问的是「某个人还欠多少 / 押金退没退」这类**单点查询**；第 2 轮换成
**跨账套、跨口径**的三类问题（银行流水对账 / 今年赚了多少 / 两本账一共收多少），
三个子代理仍然**不给任何背景线索**。这一轮暴露出来的问题与修法：

1. **普通账户不能按月取流水**（``get_fund_line``）：``month`` 在共享卡上是必填、
   在普通账户上却直接报错 —— 同一个参数两套语义，调用方只能先撞一次错才知道。
   现在普通账户也支持 ``month``（等价于那一个月的日期区间）。
2. **银行侧数据止于哪天看不出来**：``summary`` 只给对账单**份数**，没有每份的
   起止日期与笔数 —— 子代理只能逐月调 11 次 ``get_fund_line`` 手工拼出
   「2025-12 ~ 2026-10 各 1 份」，才能确认 11/12 月没有对账单。
   现在 ``summary.statements`` 直接给这份覆盖清单。
3. **行上 ``status=POSTED`` 与凭证的 ``POSTED`` 同名异义**：前者只说明
   「已关联凭证」，那张凭证**记没记账**是另一件事 —— 现在行上给
   ``matched_voucher_status``。
4. **``check`` 合计的口径与说明矛盾**（``ledger_balance``）：说明写「按过滤后的
   全部科目算」，实测却是**全账簿**合计（子代理查损益类与查全部科目拿到的
   ``check.total_opening_debit`` 一字不差）。现在 ``check.scope`` 写明
   「不受本次任何过滤影响」，并补 ``check.filtered_totals``（本次过滤后的末级行
   合计）—— 要「我这次查到的这些科目一共多少」不必再手加行。
5. **余额行的字段名与分录表不一致**（``ledger_balance``）：分录那边叫
   ``subject_code`` / ``subject_name``，余额行只有 ``code`` / ``name`` ——
   按分录的命名去取余额行会拿到 undefined。现在余额行也给别名。
6. **``list_books`` 全量清单 76 KB**：账套多时返回体被截断，调用方只看到前半截。
   现在有 ``brief=true`` 摘要模式（实测 18.7 KB → 5.6 KB）。
7. **资金线明细被截成 20 行 + 15 分钟就失效的临时链接**：那条链接给人点可以，
   给下游程序消费不行。现在 ``get_fund_line`` 支持 ``format="tsv"`` 紧凑表。
8. **银行侧覆盖率看不出来**（``list_fund_sources``）：只能逐个
   ``has_statement`` 自己去数。现在给 ``statement_coverage``。
9. **``profit_difference`` 这个名字会被读成「利润是 0」**：差额为 0 的意思
   是「利润表与同口径收支趋势互验一致」。现在补 ``profit_vs_trend_difference``
   与 ``profit_vs_trend_ok``。
10. **损益工具不说自己把哪些科目算成收入/费用**（``income_expense_trend``）：
    子代理只能反推映射。现在 ``totals.subjects_included`` 按一级科目拆开给。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import BankStatement, BankStatementRow, Subject
from tests.mcp_helpers import (call_tool, call_tool_expect_error, error_of,
                                make_principal,
                               period_rows_of, rows_of)


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


# --------------------------------------------------------------------- 小工具


def _money(value) -> Decimal:
    return Decimal(str(value or 0))


def _account(db, book):
    """给账套造一个 1002 末级银行科目。"""
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    parent.is_leaf = False
    db.flush()
    account = Subject(
        book_id=book.id, year=book.start_year, code="100201", name="基本户",
        parent_id=parent.id, level=parent.level + 1, category="ASSET",
        direction="DEBIT", is_leaf=True, carry_forward=False, sort_no=1,
        active=True,
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def _statement(db, book, account):
    """造一份 2026-07 的对账单（两笔流水，余额链完整）。"""
    statement = BankStatement(
        book_id=book.id, account_subject_id=account.id,
        account_subject_code=account.code, filename="7月.xlsx",
        file_path=f"{book.id}/7月.xlsx", container_format="XLSX",
        bank_name="测试银行", account_no="62220001", account_name="基本户",
        period_start=date(2026, 7, 1), period_end=date(2026, 7, 31),
        opening_balance=Decimal("1000"), closing_balance=Decimal("900"),
        row_count=2, parse_status="OK", parse_message="", diagnosis={},
        uploaded_by="tester",
    )
    db.add(statement)
    db.flush()
    for seq, (direction, amount, balance) in enumerate(
            [("IN", "100", "1100"), ("OUT", "50", "900")], start=1):
        db.add(BankStatementRow(
            statement_id=statement.id, book_id=book.id, seq=seq,
            tx_date=date(2026, 7, seq), tx_time="10:00:00", direction=direction,
            amount=Decimal(amount), balance=Decimal(balance), summary=f"第{seq}笔",
            purpose="", counterparty_name="对方", counterparty_account="",
            extra={}, status="OPEN", problems=[],
        ))
    db.commit()
    return statement


# --------------------------------------------------------------------- 1. 月份


def test_普通账户资金线支持按月取(db, book, principal):
    """``month`` 对普通账户也是「那一个月」—— 不该只有共享卡能用。

    真实场景：子代理问「星悦荟基本户 10 月的流水」，按月取是最省事的形状。
    """
    account = _account(db, book)
    _statement(db, book, account)
    source_id = f"account:{book.id}:{account.id}"

    by_month = call_tool("get_fund_line", principal, source_id=source_id,
                         month="2026-07")
    by_range = call_tool("get_fund_line", principal, source_id=source_id,
                         from_date="2026-07-01", to_date="2026-07-31")

    assert by_month["total"] == 2
    assert rows_of(by_month) == rows_of(by_range), "month 与那一个月的日期区间要等价"
    assert by_month["from_date"] == "2026-07-01"
    assert by_month["to_date"] == "2026-07-31"


def test_月份与日期区间互斥(db, book, principal):
    """两个都传就是自相矛盾 —— 要报错，别悄悄按其中一个算。"""
    account = _account(db, book)
    _statement(db, book, account)
    failure = call_tool_expect_error(
        "get_fund_line", principal,
        source_id=f"account:{book.id}:{account.id}", month="2026-07",
        from_date="2026-07-01")
    assert failure.code == "bad_request"


# --------------------------------------------------------------------- 2. 覆盖


def test_资金线给出对账单覆盖清单(db, book, principal):
    """「银行侧数据止于哪天」不用逐月调 11 次手工拼。"""
    account = _account(db, book)
    _statement(db, book, account)
    out = call_tool("get_fund_line", principal,
                    source_id=f"account:{book.id}:{account.id}", month="2026-07")
    statements = out["summary"]["statements"]
    assert statements, "summary.statements 要给出本次窗口覆盖的对账单"
    first = statements[0]
    assert first["filename"] == "7月.xlsx"
    assert first["from_date"] == "2026-07-01"
    assert first["to_date"] == "2026-07-31"
    assert first["transaction_count"] == 2


def test_资金卡清单给对账单覆盖率(db, book, principal):
    """银行侧能查的范围就这么多 —— 不给这个数，只能逐个 has_statement 去数。"""
    account = _account(db, book)
    _statement(db, book, account)
    out = call_tool("list_fund_sources", principal, book_id=book.id)
    coverage = out["statement_coverage"]
    assert coverage["total"] == len(out["sources"])
    assert coverage["with_statement"] == 1
    assert coverage["without_statement"] == coverage["total"] - 1
    assert coverage["ordinary_accounts"] + coverage["shared_cards"] == coverage["total"]


# --------------------------------------------------------------------- 3. 状态


def test_资金线行给关联凭证的记账状态(db, book, make_voucher, principal):
    """行上 status=POSTED 只说明「已关联」—— 那张凭证记没记账是另一件事。"""
    account = _account(db, book)
    _statement(db, book, account)
    voucher = make_voucher("2026-07-05", dr=[("100201", "100.00", "收款")],
                            cr=[("5001", "100.00", "收入")], posted=False)
    # 手工把这笔流水关联到那张**未记账**凭证上
    row = db.scalar(select(BankStatementRow).where(
        BankStatementRow.book_id == book.id,
        BankStatementRow.direction == "IN"))
    row.matched_voucher_id = voucher.id
    db.commit()

    out = call_tool("get_fund_line", principal,
                    source_id=f"account:{book.id}:{account.id}", month="2026-07")
    hit = [r for r in rows_of(out) if r.get("matched_voucher_id") == voucher.id]
    assert hit, "关联上的那一行要能按凭证 id 找到"
    assert hit[0]["matched_voucher_status"] == "UNPOSTED", (
        "关联凭证没记账时要看得见 —— 行上的 status=POSTED 不代表已记账")


# --------------------------------------------------------------------- 4. 合计


def test_余额表合计口径写清并给过滤后合计(db, book, make_voucher, principal):
    """``check`` 是全账簿合计；「我这次查到的这些科目合计」看 filtered_totals。"""
    make_voucher("2026-03-08", dr=[("1002", "4000.00", "收款")],
                 cr=[("5001", "3000.00", "收入"), ("560207", "1000.00", "费用")],
                 posted=True)

    whole = call_tool("ledger_balance", principal, book_id=book.id,
                      period_code="2026-03")
    part = call_tool("ledger_balance", principal, book_id=book.id,
                     period_code="2026-03", code_prefixes=["5001"])

    assert "不受本次任何过滤影响" in whole["check"]["scope"]
    assert whole["check"]["scope"] == part["check"]["scope"], (
        "合计口径不随过滤变化 —— 这正是子代理踩的那一脚")
    assert whole["check"]["total_ytd_debit"] != part["filtered"]["ytd_debit"], (
        "全账簿合计与本次过滤后的合计必须不是一个数，否则没法区分")

    filtered = part["filtered"]
    assert filtered["row_count"] >= 1
    # 手加本次返回的末级行，必须与 filtered_totals 一致
    hand = sum((_money(r["ytd_credit"]) for r in rows_of(part)
                if r["included_in_totals"]), Decimal("0"))
    assert _money(filtered["ytd_credit"]) == hand, (
        f"filtered_totals={filtered['ytd_credit']} 手加={hand}")


def test_余额行给科目编码别名(db, book, make_voucher, principal):
    """分录表那边叫 subject_code/subject_name —— 余额行也给同样的别名。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=True)
    out = call_tool("ledger_balance", principal, book_id=book.id,
                    period_code="2026-03", code_prefixes=["5001"])
    assert rows_of(out), "要有行可查"
    row = rows_of(out)[0]
    assert row["subject_code"] == row["code"]
    assert row["subject_name"] == row["name"]


# --------------------------------------------------------------------- 5. 账套清单


def test_账套清单摘要模式体积更小(db, book, principal):
    """25 本账的全量清单会被截断 —— 摘要模式先给「有哪些账、在记哪一年」。"""
    full = call_tool("list_books", principal)
    brief = call_tool("list_books", principal, brief=True)

    assert len(brief["items"]) == len(full["items"])
    item = brief["items"][0]
    assert item["years"] == [], "摘要模式不带逐年进度"
    assert item["init"] is None
    assert item["current_year"] is not None
    assert item["year_count"] >= 1
    assert len(str(brief)) < len(str(full)), "摘要模式必须更小"


# --------------------------------------------------------------------- 6. 紧凑表


def test_资金线紧凑表给出全量明细(db, book, principal):
    """明细多时靠 15 分钟就失效的临时链接没法给下游程序消费 —— 紧凑表可以。"""
    account = _account(db, book)
    _statement(db, book, account)
    out = call_tool("get_fund_line", principal,
                    source_id=f"account:{book.id}:{account.id}", month="2026-07",
                    format="tsv")
    assert rows_of(out) == [], "tsv 模式下行数据在 table 里"
    lines = str(out["table"]).split("\n")
    assert lines[0].split("\t") == ["tx_date", "direction", "amount", "balance",
                                    "summary", "counterparty_name", "status"]
    assert len(lines) == 3, f"表头 + 两行流水：{lines}"
    assert out["total"] == 2
    assert any("tsv" in note for note in out["notes"]), out["notes"]


def test_资金线紧凑表可裁剪列(db, book, principal):
    account = _account(db, book)
    _statement(db, book, account)
    out = call_tool("get_fund_line", principal,
                    source_id=f"account:{book.id}:{account.id}", month="2026-07",
                    format="tsv", fields=["tx_date", "amount"])
    header = str(out["table"]).split("\n")[0].split("\t")
    assert header == ["tx_date", "amount"]


def test_资金线紧凑表拒绝不认识的列(db, book, principal):
    account = _account(db, book)
    _statement(db, book, account)
    failure = call_tool_expect_error(
        "get_fund_line", principal,
        source_id=f"account:{book.id}:{account.id}", month="2026-07",
        format="tsv", fields=["不存在的列"])
    assert failure.code == "bad_request"


# --------------------------------------------------------------------- 7. 报表校验


def test_利润表校验给互验一致标记(db, book, make_voucher, principal):
    """``profit_difference`` 会被读成「利润是 0」—— 差额为 0 其实是「互验一致」。"""
    db.add(Subject(book_id=book.id, year=2026, code="5999", name="其他收入（自定义）",
                    category="PROFIT", direction="CREDIT", is_leaf=True,
                    carry_forward=True))
    db.commit()
    make_voucher("2026-03-08", dr=[("1002", "5000.00", "收款")],
                 cr=[("5999", "5000.00", "收入")], posted=True)

    failure = call_tool_expect_error("render_report", principal, book_id=book.id,
                                     template_code="INCOME_SHEET",
                                     period_code="2026-03")
    detail = failure.result.structured_content["error"]["detail"]
    checks = detail["checks"]
    assert checks["profit_difference"] == "-5000.00"
    assert checks["profit_vs_trend_difference"] == "-5000.00", "别名要给同一个值"
    assert checks["profit_vs_trend_ok"] is False


# --------------------------------------------------------------------- 8. 趋势构成


def test_收支趋势给出科目构成(db, book, make_voucher, principal):
    """损益工具不说自己把哪些科目算成收入/费用 —— 调用方只能反推。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=True)
    out = call_tool("income_expense_trend", principal, book_id=book.id,
                    year=2026, granularity="year")
    buckets = out["totals"]["subjects_included"]
    assert buckets, "要给出科目构成"
    hit = [b for b in buckets if b["code"] == "5001"]
    assert hit, f"要能按科目编码看到收入构成：{buckets}"
    assert _money(hit[0]["income"]) == Decimal("3000.00")
    assert hit[0]["subject_count"] >= 1
