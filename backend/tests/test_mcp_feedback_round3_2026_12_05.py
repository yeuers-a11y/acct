"""2026-12-05 真实使用测试**第 3 轮**（3 个样本）驱动的 MCP 整改测试。

第 3 轮问的是三类**跨口径**的问题：铺位押金还压着多少（拆户 + 跨账套 + 期初无发生额）、
今年的账结完了吗（结账进度 vs 未入账来源）、利润表现在能不能直接用（草稿口径 vs 定稿）。
三个子代理仍然**不给任何背景线索**。这一轮暴露出来的问题与修法：

1. **「这一期记完了吗」不能只看凭证数**（``list_periods``）：实测星悦荟 2026-10 只有
   5 张凭证，门外还站着 82 张没转的发票和 16 笔没关联凭证的银行流水 —— 只看凭证数
   把「没记完」的规模低估一个数量级。现在每期给 ``pending_invoices`` /
   ``unmatched_transactions``，另给 ``statement_coverage``（对账单覆盖到哪天）；
2. **利润表的「草稿口径」没有显式标签**（``render_report``）：默认含未记账，
   只有 notes 里提一句 —— 业务上很容易把默认那张当定稿。现在给 ``caliber_label``；
3. **结转口径只在说明里**（``monthly_detail``）：本工具默认**剔除**结转，与
   ledger_balance / render_report 默认**含**相反。现在返回体给
   ``carry_forward_excluded``，口径在数据里看得见；
4. **``path_prefix`` 空格分段不生效**（``find_subjects``）：用户口语写
   「应付账款押金 云座2号」，路径里真正的分隔符是「 › 」，于是查不到任何东西。
   现在按 › 分隔没命中时，会**按空格分段再试一次**并在 notes 里说明；
5. **明细账的余额带符号，方向要自己推**（``get_account_ledger_line``）：
   贷方余额是 -11,730.00，余额表那边却是绝对值 + side —— 只看带符号的数容易把方向
   读反。现在 summary 给 ``side``；
6. **流水行的日期字段名**：``tx_date`` 之外补 ``date`` 别名；
7. **账套清单全量太大**：notes 里点名 ``brief=true``；
8. **余额表 ``subject_ids`` 的说明与实际行为矛盾**：说明写着「可跨年传同一编码的
   多个 id」，实际混传会被拒 —— 现在说明与行为对齐。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import BankStatement, BankStatementRow, Subject
from tests.mcp_helpers import (call_tool, call_tool_expect_error, make_principal)


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _money(value) -> Decimal:
    return Decimal(str(value or 0))


def _bank_account(db, book):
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


def _statement_with_row(db, book, account, *, tx_date):
    """一份对账单 + 一行**没关联凭证**的流水。"""
    statement = BankStatement(
        book_id=book.id, account_subject_id=account.id,
        account_subject_code=account.code, filename="3月.xlsx",
        file_path=f"{book.id}/3月.xlsx", container_format="XLSX",
        bank_name="测试银行", account_no="62220001", account_name="基本户",
        period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
        opening_balance=Decimal("1000"), closing_balance=Decimal("900"),
        row_count=1, parse_status="OK", parse_message="", diagnosis={},
        uploaded_by="tester",
    )
    db.add(statement)
    db.flush()
    db.add(BankStatementRow(
        statement_id=statement.id, book_id=book.id, seq=1,
        tx_date=tx_date, tx_time="10:00:00", direction="OUT",
        amount=Decimal("100"), balance=Decimal("900"), summary="还没入账的一笔",
        purpose="", counterparty_name="对方", counterparty_account="",
        extra={}, status="OPEN", problems=[],
    ))
    db.commit()
    return statement


def _ready_invoice(db, book, *, issue_date):
    """一张还没生成凭证的发票（status=READY）。"""
    from app.models import InvoiceBatch, InvoiceRecord

    batch = InvoiceBatch(book_id=book.id, filename="3月发票.pdf",
                         file_path="test/3月发票.pdf", status="PENDING", total=1,
                         created_by="tester")
    db.add(batch)
    db.flush()
    record = InvoiceRecord(batch_id=batch.id, book_id=book.id, page_index=1,
                            invoice_no=f"INV-{issue_date:%Y%m%d}",
                            issue_date=issue_date, status="READY",
                            invoice_type="OUTPUT")
    db.add(record)
    db.commit()
    return record


# --------------------------------------------------------------------- 1. 期间


def test_期间清单给出还没进账的来源与对账单覆盖(db, book, principal):
    """「这一期记完了吗」不能只看凭证数。"""
    account = _bank_account(db, book)
    _statement_with_row(db, book, account, tx_date=date(2026, 3, 8))
    _ready_invoice(db, book, issue_date=date(2026, 3, 20))

    out = call_tool("get_book_overview", principal, book=book.id, include=["periods"], year=2026)
    march = next(item for item in out["periods"] if item["code"] == "2026-03")
    assert march["pending_invoices"] == 1, "3 月还有一张发票没转凭证"
    assert march["unmatched_transactions"] == 1, "3 月有一笔流水没关联凭证"
    assert out["statement_coverage"] == "2026-03-31"
    assert any("银行对账单覆盖至 2026-03-31" in note for note in out["notes"]), out["notes"]


# --------------------------------------------------------------------- 2. 报表口径


def test_报表给出口径标签(db, book, make_voucher, principal):
    """统一口径下报表纳入全部凭证，不再输出草稿/已记账 caliber_label 或 include_unposted 字段。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=False)
    report = call_tool("render_report", principal, book_id=book.id,
                       template_code="INCOME_SHEET", period_code="2026-03")
    assert "caliber_label" not in report
    assert "include_unposted" not in report
    assert report["coverage"]["vouchers"] == 1
    assert not any("草稿口径" in n or "未记账" in n for n in report["notes"]), report["notes"]


# --------------------------------------------------------------------- 3. 结转口径


def test_月度明细给结转口径字段(db, book, make_voucher, principal):
    """``monthly_detail`` 默认剔除结转 —— 这个口径要在返回体里看得见。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("5001", "3000.00", "收入")], posted=True)
    default = call_tool("query_ledger_detail", principal, book_id=book.id,
                         period_code="2026-03", code_prefix="5001")
    assert default["carry_forward_excluded"] is True
    with_cf = call_tool("query_ledger_detail", principal, book_id=book.id,
                        period_code="2026-03", code_prefix="5001",
                        exclude_carry_forward=False)
    assert with_cf["carry_forward_excluded"] is False


# --------------------------------------------------------------------- 4. 路径分段


def test_科目路径按空格分段也能命中(db, book, principal):
    """用户口语写「押金 租金」时，路径里的分隔符其实是「 › 」。"""
    found = call_tool("find_subjects", principal, book_id=book.id, year=2026,
                      max_level=2, page_size=200)
    deep = next((item["path"] for item in found["items"]
                 if " › " in item["path"]), None)
    assert deep, "科目表里得有带层级的路径才能测这个"
    head, tail = deep.split(" › ")[0], deep.split(" › ")[1]
    spaced = call_tool("find_subjects", principal, book_id=book.id, year=2026,
                       path_prefix=f"{head} {tail}")
    assert spaced["total"] > 0, "空格写法也要能查到"
    assert any("空格" in note for note in spaced["notes"]), spaced["notes"]


def test_路径前缀没命中时说明写法(db, book, principal):
    """0 命中要分得清「写法不对」与「真没有」。"""
    out = call_tool("find_subjects", principal, book=book.id, year=2026,
                    path_prefix="压根不存在的科目 前缀")
    assert out["total"] == 0
    assert out["hint"], "0 命中要给提示"
    assert "›" in out["hint"], out["hint"]


# --------------------------------------------------------------------- 5. 明细账方向


def test_明细账汇总给余额方向(db, book, make_voucher, principal):
    """贷方余额带负号，光看数字会把方向读反。"""
    make_voucher("2026-03-08", dr=[("1002", "3000.00", "收款")],
                 cr=[("2202", "3000.00", "欠供应商")], posted=True)
    out = call_tool("query_ledger_detail", principal, book_id=book.id,
                    subject_code="2202", from_period_code="earliest")
    assert out["summary"]["side"] == "贷", out["summary"]
    assert _money(out["summary"]["closing"]) < 0, "贷方余额是负数（借正贷负）"


# --------------------------------------------------------------------- 6. 日期别名


def test_流水行给日期别名(db, book, principal):
    """行上的日期字段既叫 tx_date 也叫 date —— 取哪个都不会拿到 undefined。"""
    account = _bank_account(db, book)
    _statement_with_row(db, book, account, tx_date=date(2026, 3, 8))
    out = call_tool("get_fund_line", principal,
                    source_id=f"account:{book.id}:{account.id}", month="2026-03")
    row = out["rows"][0]
    assert row["date"] == row["tx_date"] == "2026-03-08"


# --------------------------------------------------------------------- 7. 账套清单


def test_账套清单超阈值自动摘要并说明(db, book, admin_user, principal, monkeypatch):
    """账套数量超过阈值时自动折叠历史逐年进度并在 notes 中说明，无需手动传 brief。"""
    import uuid

    from app.accounting.periods import create_periods
    from app.mcp.tools import books as mcp_books
    from app.models import Book, UserBook
    from app.seed.chart_of_accounts import install_chart

    tag = uuid.uuid4().hex[:6]
    other = Book(company_name=f"另一家公司{tag}", name=f"另一本账{tag}",
                 start_year=2026, start_month=1)
    db.add(other)
    db.flush()
    create_periods(db, other)
    install_chart(db, other.id)
    db.add(UserBook(user_id=admin_user.id, book_id=other.id, role="OWNER",
                  archived=False))
    db.commit()

    monkeypatch.setattr(mcp_books, "_AUTO_BRIEF_THRESHOLD", 1)
    out = call_tool("list_books", principal)
    assert all(item["years"] == [] for item in out["items"])
    assert any("已自动折叠历史逐年明细" in note for note in out["notes"]), out["notes"]


# --------------------------------------------------------------------- 8. 跨年科目


def test_余额表跨年科目id被拒且说得清(db, book, principal):
    """说明写着「不能跨年」，行为也要一致 —— 别再让调用方撞一次。"""
    from app.accounting.years import copy_chart

    copy_chart(db, book.id, 2026, 2025)
    db.commit()
    old = call_tool("find_subjects", principal, book_id=book.id, year=2025,
                    keyword="银行存款", only_leaf=True, page_size=5)
    assert old["items"], "2025 年度也要有银行存款科目"
    old_id = old["items"][0]["id"]
    failure = call_tool_expect_error("ledger_balance", principal,
                                     book_id=book.id, period_code="2026-03",
                                     subject_ids=[old_id])
    assert failure.code == "bad_request"
    assert "年度" in failure.message, failure.message
