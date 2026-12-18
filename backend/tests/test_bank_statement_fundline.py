"""连续资金线、断点定位与资金流水导出。

这些用例直接造对账单行，不经过解析器：资金线要回答的是「已经落库的
流水能不能接成一条线」，与某一种银行模板长什么样是两件事。
"""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import openpyxl
import pytest
from sqlalchemy import select

from app.bankstatement import fundline
from app.models import BankStatement, BankStatementRow, BookYear, Subject


def test_流水号读取容错脏extra():
    assert fundline._serial_of(SimpleNamespace(extra=["坏"])) == ""


def _account(db, book):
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


def _statement(db, book, account, filename, start, end, rows, *,
               opening=None, closing=None, account_no="62220001"):
    statement = BankStatement(
        book_id=book.id,
        account_subject_id=account.id,
        account_subject_code=account.code,
        filename=filename,
        file_path=f"{book.id}/{filename}.xlsx",
        container_format="XLSX",
        bank_name="测试银行",
        account_no=account_no,
        account_name="基本户",
        period_start=start,
        period_end=end,
        opening_balance=opening,
        closing_balance=closing,
        row_count=len(rows),
        parse_status="OK",
        parse_message="",
        diagnosis={},
        uploaded_by="tester",
    )
    db.add(statement)
    db.flush()
    for index, row in enumerate(rows, start=1):
        db.add(BankStatementRow(
            statement_id=statement.id,
            book_id=book.id,
            seq=index,
            tx_date=row["date"],
            tx_time=row.get("time", ""),
            direction=row["direction"],
            amount=Decimal(str(row["amount"])),
            balance=Decimal(str(row["balance"])) if row.get("balance") is not None else None,
            summary=row.get("summary", ""),
            purpose=row.get("purpose", ""),
            counterparty_name=row.get("counterparty_name", ""),
            counterparty_account=row.get("counterparty_account", ""),
            extra=row.get("extra", {}),
            status=row.get("status", "OPEN"),
            problems=[],
        ))
    db.commit()
    db.refresh(statement)
    return statement


def _line(db, book, account, **kwargs):
    return fundline.account_line(db, book.id, account.id, **kwargs)


def test_跨对账单接成连续资金线(db, book):
    account = _account(db, book)
    _statement(db, book, account, "7月.xlsx", date(2026, 7, 1), date(2026, 7, 31), [
        {"date": date(2026, 7, 1), "direction": "IN", "amount": "100", "balance": "1100"},
        {"date": date(2026, 7, 2), "direction": "OUT", "amount": "50", "balance": "1050"},
    ], opening=Decimal("1000"), closing=Decimal("1050"))
    _statement(db, book, account, "8月.xlsx", date(2026, 8, 1), date(2026, 8, 31), [
        {"date": date(2026, 8, 1), "direction": "IN", "amount": "200", "balance": "1250"},
    ], opening=Decimal("1050"), closing=Decimal("1250"))

    line = _line(db, book, account)
    assert line["summary"]["chain_status"] == "OK"
    assert line["summary"]["transaction_count"] == 3
    assert line["summary"]["opening_balance"] == "1000.00"
    assert line["summary"]["income_total"] == "300.00"
    assert line["summary"]["expense_total"] == "50.00"
    assert line["summary"]["closing_balance"] == "1250.00"
    assert [txn["amount"] for txn in line["transactions"]] == ["100.00", "50.00", "200.00"]


def test_同一编码跨年度科目串成一条资金线(db, book):
    account_2026 = _account(db, book)
    _statement(db, book, account_2026, "2026年12月.xlsx",
               date(2026, 12, 1), date(2026, 12, 31), [
                   {"date": date(2026, 12, 31), "direction": "IN",
                    "amount": "100", "balance": "1100"},
               ], opening=Decimal("1000"), closing=Decimal("1100"))
    db.add(BookYear(book_id=book.id, year=2027))
    db.flush()
    account_2027 = Subject(
        book_id=book.id, year=2027, code="100201", name="基本户",
        parent_id=None, level=2, category="ASSET", direction="DEBIT",
        is_leaf=True, carry_forward=False, sort_no=1, active=True,
    )
    db.add(account_2027)
    db.commit()
    db.refresh(account_2027)
    _statement(db, book, account_2027, "2027年1月.xlsx",
               date(2027, 1, 1), date(2027, 1, 31), [
                   {"date": date(2027, 1, 1), "direction": "OUT",
                    "amount": "50", "balance": "1050"},
               ], opening=Decimal("1100"), closing=Decimal("1050"))

    line = _line(db, book, account_2026)
    assert line["summary"]["statement_count"] == 2
    assert line["summary"]["transaction_count"] == 2
    assert [txn["tx_date"] for txn in line["transactions"]] == [
        "2026-12-31", "2027-01-01"]
    assert _line(db, book, account_2027)["summary"]["transaction_count"] == 2


def test_日期过滤只保留范围内流水(db, book):
    account = _account(db, book)
    _statement(db, book, account, "7月.xlsx", date(2026, 7, 1), date(2026, 8, 31), [
        {"date": date(2026, 7, 31), "direction": "IN", "amount": "100", "balance": "1100"},
        {"date": date(2026, 8, 1), "direction": "IN", "amount": "200", "balance": "1300"},
    ], opening=Decimal("1000"), closing=Decimal("1300"))
    line = _line(db, book, account, from_date=date(2026, 8, 1), to_date=date(2026, 8, 31))
    assert [txn["tx_date"] for txn in line["transactions"]] == ["2026-08-01"]
    assert line["summary"]["opening_balance"] == "1100.00"
    assert line["summary"]["closing_balance"] == "1300.00"


def test_可证重复按来源合并并保留全部来源(db, book):
    account = _account(db, book)
    shared = {"date": date(2026, 7, 3), "time": "10:00:00", "direction": "IN",
              "amount": "100", "balance": "1100"}
    _statement(db, book, account, "7月.xlsx", date(2026, 7, 1), date(2026, 7, 31), [
        shared,
        {"date": date(2026, 7, 4), "direction": "OUT", "amount": "50", "balance": "1050"},
    ], opening=Decimal("1000"), closing=Decimal("1050"))
    _statement(db, book, account, "7月中至8月.xlsx", date(2026, 7, 15), date(2026, 8, 15), [
        shared,
        {"date": date(2026, 8, 1), "direction": "IN", "amount": "10", "balance": "1060"},
    ], opening=Decimal("1000"), closing=Decimal("1060"))
    line = _line(db, book, account)
    merged = next(txn for txn in line["transactions"] if txn["amount"] == "100.00")
    assert merged["source_count"] == 2
    assert len(merged["source_statement_ids"]) == 2
    assert line["summary"]["raw_row_count"] == 4
    assert line["summary"]["merged_source_count"] == 1


def test_有流水号时可跨文件去重且不吞掉金额冲突(db, book):
    account = _account(db, book)
    shared = {"date": date(2026, 7, 3), "direction": "IN", "amount": "100",
              "balance": "1100", "extra": {"extra": "SERIAL20260703001"}}
    _statement(db, book, account, "A.xlsx", date(2026, 7, 1), date(2026, 7, 31), [
        shared,
    ], opening=Decimal("1000"), closing=Decimal("1100"))
    _statement(db, book, account, "B.xlsx", date(2026, 7, 15), date(2026, 8, 15), [
        shared,
    ], opening=Decimal("1000"), closing=Decimal("1100"))
    conflicting = dict(shared, amount="200", balance="1200")
    _statement(db, book, account, "C.xlsx", date(2026, 7, 1), date(2026, 8, 31), [
        conflicting,
    ], opening=Decimal("1000"), closing=Decimal("1200"))

    line = _line(db, book, account)
    merged = next(txn for txn in line["transactions"]
                  if txn["amount"] == "100.00")
    assert merged["source_count"] == 2
    assert any(txn["amount"] == "200.00" for txn in line["transactions"])


def test_无时间无流水号的重叠同额不静默合并(db, book):
    account = _account(db, book)
    row = {"date": date(2026, 7, 3), "direction": "IN", "amount": "100", "balance": None}
    _statement(db, book, account, "A.xlsx", date(2026, 7, 1), date(2026, 7, 31), [row])
    _statement(db, book, account, "B.xlsx", date(2026, 7, 15), date(2026, 8, 15), [row])
    line = _line(db, book, account)
    assert line["summary"]["transaction_count"] == 2
    assert line["summary"]["chain_status"] == "UNVERIFIABLE"
    assert any(issue["kind"] == "AMBIGUOUS_OVERLAP" for issue in line["issues"])


def test_缺余额只报无法校验且不把后续误报成断点(db, book):
    account = _account(db, book)
    _statement(db, book, account, "缺余额.xlsx",
               date(2026, 7, 1), date(2026, 7, 31), [
                   {"date": date(2026, 7, 1), "direction": "IN",
                    "amount": "100", "balance": "1100"},
                   {"date": date(2026, 7, 2), "direction": "OUT",
                    "amount": "50", "balance": None},
                   {"date": date(2026, 7, 3), "direction": "OUT",
                    "amount": "10", "balance": "1040"},
               ], opening=Decimal("1000"))
    line = _line(db, book, account)
    kinds = {issue["kind"] for issue in line["issues"]}
    assert "MISSING_BALANCE" in kinds
    assert "BALANCE_GAP" not in kinds
    assert line["summary"]["chain_status"] == "UNVERIFIABLE"
    assert line["summary"]["closing_balance"] == "1040.00"


def test_余额断点定位到具体文件和行号(db, book):
    account = _account(db, book)
    st = _statement(db, book, account, "断点.xlsx",
                    date(2026, 7, 1), date(2026, 7, 31), [
        {"date": date(2026, 7, 1), "direction": "IN", "amount": "100", "balance": "1100"},
        {"date": date(2026, 7, 2), "direction": "OUT", "amount": "50", "balance": "900"},
    ], opening=Decimal("1000"), closing=Decimal("900"))
    line = _line(db, book, account)
    assert line["summary"]["chain_status"] == "BROKEN"
    gap = next(issue for issue in line["issues"] if issue["kind"] == "BALANCE_GAP")
    assert gap["statement_id"] == st.id
    assert gap["statement_filename"] == "断点.xlsx"
    assert gap["seq"] == 2
    assert gap["previous_balance"] == "1100.00"
    assert gap["expected_balance"] == "1050.00"
    assert gap["actual_balance"] == "900.00"
    assert gap["difference"] == "-150.00"


def test_文件首尾余额不符分别报出(db, book):
    account = _account(db, book)
    _statement(db, book, account, "首尾.xlsx",
               date(2026, 7, 1), date(2026, 7, 31), [
                   {"date": date(2026, 7, 1), "direction": "IN",
                    "amount": "100", "balance": "1100"},
               ], opening=Decimal("1000"), closing=Decimal("1200"))
    kinds = {issue["kind"] for issue in _line(db, book, account)["issues"]}
    assert "OPENING_MISMATCH" not in kinds
    assert "CLOSING_MISMATCH" in kinds


def test_对账单倒序导出时按时间识别首末笔(db, book):
    account = _account(db, book)
    _statement(db, book, account, "倒序.pdf",
               date(2026, 1, 1), date(2026, 1, 15), [
                   # 银行 PDF 常见：最新一笔在第 1 行，最早一笔在最后一行。
                   {"date": date(2026, 1, 2), "time": "10:00:00",
                    "direction": "IN", "amount": "100", "balance": "1100"},
                   {"date": date(2026, 1, 1), "time": "09:00:00",
                    "direction": "IN", "amount": "100", "balance": "1000"},
               ], opening=Decimal("900"), closing=Decimal("1100"))
    line = _line(db, book, account)
    assert line["summary"]["chain_status"] == "OK"
    assert [txn["balance"] for txn in line["transactions"]] == [
        "1000.00", "1100.00"]
    assert not any(issue["kind"] in {"OPENING_MISMATCH", "CLOSING_MISMATCH"}
                   for issue in line["issues"])


def test_相邻文件期初期末不衔接会定位到后一份文件(db, book):
    account = _account(db, book)
    _statement(db, book, account, "7月.xlsx", date(2026, 7, 1), date(2026, 7, 31), [
        {"date": date(2026, 7, 31), "direction": "IN", "amount": "100", "balance": "1100"},
    ], opening=Decimal("1000"), closing=Decimal("1100"))
    current = _statement(db, book, account, "8月.xlsx",
                         date(2026, 8, 1), date(2026, 8, 31), [
                             {"date": date(2026, 8, 1), "direction": "IN",
                              "amount": "100", "balance": "1200"},
                         ], opening=Decimal("1000"), closing=Decimal("1200"))
    issue = next(issue for issue in _line(db, book, account)["issues"]
                 if issue["kind"] == "BOUNDARY_GAP")
    assert issue["statement_id"] == current.id
    assert issue["statement_filename"] == "8月.xlsx"
    assert issue["difference"] == "-100.00"


def test_同一科目多个银行账号会单独提示(db, book):
    account = _account(db, book)
    _statement(db, book, account, "A.xlsx", date(2026, 7, 1), date(2026, 7, 31), [
        {"date": date(2026, 7, 1), "direction": "IN", "amount": "100", "balance": "1100"},
    ], opening=Decimal("1000"), closing=Decimal("1100"), account_no="A")
    _statement(db, book, account, "B.xlsx", date(2026, 8, 1), date(2026, 8, 31), [
        {"date": date(2026, 8, 1), "direction": "IN", "amount": "100", "balance": "1200"},
    ], opening=Decimal("1100"), closing=Decimal("1200"), account_no="B")
    line = _line(db, book, account)
    assert line["bank_account_nos"] == ["A", "B"]
    assert any(issue["kind"] == "ACCOUNT_CONFLICT" for issue in line["issues"])


def test_只允许1002末级银行账户(db, book, subjects):
    with pytest.raises(ValueError, match="1002"):
        fundline.account_line(db, book.id, subjects["1001"].id)
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    parent.is_leaf = False
    db.commit()
    with pytest.raises(ValueError, match="末级"):
        fundline.account_line(db, book.id, parent.id)


def test_资金线issues按账户返回(db, book):
    account = _account(db, book)
    _statement(db, book, account, "断点.xlsx",
               date(2026, 7, 1), date(2026, 7, 31), [
                   {"date": date(2026, 7, 1), "direction": "IN",
                    "amount": "100", "balance": "1100"},
                   {"date": date(2026, 7, 2), "direction": "OUT",
                    "amount": "50", "balance": "900"},
               ], opening=Decimal("1000"), closing=Decimal("900"))
    result = fundline.all_issues(db, book.id)
    item = next(account for account in result["accounts"] if account["account_code"] == "100201")
    assert any(issue["kind"] == "BALANCE_GAP" for issue in item["issues"])
    assert result["broken_total"] >= 1


def test_资金线全量异常同一对账单只进入所属账户一次(db, book, monkeypatch):
    """同一份对账单同时命中科目 id 与编码时，分组不得重复纳入。"""
    account = _account(db, book)
    statement = _statement(db, book, account, "断点.xlsx",
                           date(2026, 7, 1), date(2026, 7, 31), [
                               {"date": date(2026, 7, 1), "direction": "IN",
                                "amount": "100", "balance": "1100"},
                               {"date": date(2026, 7, 2), "direction": "OUT",
                                "amount": "50", "balance": "900"},
                           ], opening=Decimal("1000"), closing=Decimal("900"))
    seen: list[tuple[str, list[int]]] = []
    original = fundline._line_from_sources

    def spy(subject, sources, statements, from_date=None, to_date=None):
        seen.append((subject.code, [int(row.id) for row in statements]))
        return original(subject, sources, statements, from_date, to_date)

    monkeypatch.setattr(fundline, "_line_from_sources", spy)
    fundline.all_issues(db, book.id)

    assert [ids for code, ids in seen if code == account.code] == [[statement.id]]


def test_资金线全量异常查询数不随账户数增长(db, book):
    """all_issues 对每个账户各查一遍别名/对账单/流水会退化成 N+1。"""
    from sqlalchemy import event

    from app.core.db import engine

    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))

    def add_account(code: str, name: str) -> Subject:
        parent.is_leaf = False
        account = Subject(
            book_id=book.id, year=book.start_year, code=code, name=name,
            parent_id=parent.id, level=parent.level + 1, category="ASSET",
            direction="DEBIT", is_leaf=True, carry_forward=False, sort_no=1,
            active=True,
        )
        db.add(account)
        db.commit()
        db.refresh(account)
        return account

    def add_gap_statement(account: Subject, filename: str, account_no: str) -> None:
        _statement(db, book, account, filename,
                   date(2026, 7, 1), date(2026, 7, 31), [
                       {"date": date(2026, 7, 1), "direction": "IN",
                        "amount": "100", "balance": "1100"},
                       {"date": date(2026, 7, 2), "direction": "OUT",
                        "amount": "50", "balance": "900"},
                   ], opening=Decimal("1000"), closing=Decimal("900"),
                   account_no=account_no)

    def capture(fn):
        statements: list[str] = []

        def on_sql(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", on_sql)
        try:
            return fn(), statements
        finally:
            event.remove(engine, "before_cursor_execute", on_sql)

    first = add_account("100201", "一号户")
    add_gap_statement(first, "A.xlsx", "A")
    second = add_account("100202", "二号户")
    add_gap_statement(second, "B.xlsx", "B")

    db.expire_all()
    two_result, two_sql = capture(lambda: fundline.all_issues(db, book.id))
    assert {item["account_code"] for item in two_result["accounts"]} == {
        "100201", "100202"}

    third = add_account("100203", "三号户")
    add_gap_statement(third, "C.xlsx", "C")

    db.expire_all()
    three_result, three_sql = capture(lambda: fundline.all_issues(db, book.id))
    assert {item["account_code"] for item in three_result["accounts"]} == {
        "100201", "100202", "100203"}
    assert len(three_sql) == len(two_sql), (two_sql, three_sql)


def test_资金线流水只投影必要列(db, book):
    from sqlalchemy import event

    from app.core.db import engine

    account = _account(db, book)
    _statement(db, book, account, "7月.xlsx", date(2026, 7, 1), date(2026, 7, 31), [
        {
            "date": date(2026, 7, 1),
            "direction": "IN",
            "amount": "100",
            "balance": "1100",
            "summary": "投影探针",
            "extra": {
                "extra": "SERIAL20260701001",
                "不应读取": "完整流水扩展",
            },
        },
    ], opening=Decimal("1000"), closing=Decimal("1100"))
    db.expire_all()
    statements: list[str] = []

    def on_sql(conn, cursor, sql, params, context, executemany):  # noqa: ANN001
        statements.append(sql)

    event.listen(engine, "before_cursor_execute", on_sql)
    try:
        line = _line(db, book, account)
    finally:
        event.remove(engine, "before_cursor_execute", on_sql)

    assert line["summary"]["transaction_count"] == 1
    assert line["transactions"][0]["summary"] == "投影探针"
    row_scan = next(
        sql for sql in statements if "FROM bank_statement_row" in sql
    )
    assert "bank_statement_row.problems" not in row_scan
    assert "bank_statement_row.plan_status" not in row_scan
    assert "bank_statement_row.review_voucher_id" not in row_scan
    assert "AS extra_serial" in row_scan


def test_资金线Excel只含流水且保持文本公式为字符串(db, book, make_voucher, subjects):
    account = _account(db, book)
    _statement(db, book, account, "7月.xlsx", date(2026, 7, 1), date(2026, 7, 31), [
        {"date": date(2026, 7, 1), "direction": "IN", "amount": "100",
         "balance": "1100", "summary": "=1+1"},
    ], opening=Decimal("1000"), closing=Decimal("1100"))
    make_voucher(date(2026, 7, 1), dr=[("100201", 100, "收款")],
                 cr=[("560202", 100, "收款")])
    line = _line(db, book, account)
    from app.bankstatement.export import make_workbook
    data = make_workbook(line)
    workbook = openpyxl.load_workbook(io.BytesIO(data))
    assert workbook.sheetnames == ["资金流水"]
    assert workbook["资金流水"].cell(3, 1).value == "序号"
    assert workbook["资金流水"].cell(4, 9).value == "'=1+1"
    assert workbook["资金流水"].cell(4, 9).data_type == "s"
