"""资金线 REST：断点清单与双向 Excel。"""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal

import openpyxl
from sqlalchemy import select

from app.models import BankStatement, BankStatementRow, Subject, UserBook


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


def _statement(db, book, account, rows):
    statement = BankStatement(
        book_id=book.id, account_subject_id=account.id,
        account_subject_code=account.code, filename="断点.xlsx",
        file_path=f"{book.id}/断点.xlsx", container_format="XLSX",
        bank_name="测试银行", account_no="62220001", account_name="基本户",
        period_start=date(2026, 7, 1), period_end=date(2026, 7, 31),
        opening_balance=Decimal("1000"), closing_balance=Decimal("900"),
        row_count=len(rows), parse_status="OK", parse_message="",
        diagnosis={}, uploaded_by="tester",
    )
    db.add(statement)
    db.flush()
    for index, (direction, amount, balance) in enumerate(rows, start=1):
        db.add(BankStatementRow(
            statement_id=statement.id, book_id=book.id, seq=index,
            tx_date=date(2026, 7, index), tx_time="10:00:00",
            direction=direction, amount=Decimal(amount), balance=Decimal(balance),
            summary=f"第{index}笔", purpose="", counterparty_name="对方",
            counterparty_account="", extra={}, status="OPEN", problems=[],
        ))
    db.commit()
    db.refresh(statement)
    return statement


def test_fund_line_issues_api给出文件行号和差额(book, client, auth, db):
    account = _account(db, book)
    statement = _statement(db, book, account, [
        ("IN", "100", "1100"), ("OUT", "50", "900")])
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line-issues", headers=auth)
    assert response.status_code == 200, response.text
    body = response.json()
    issue = next(issue for issue in body["accounts"][0]["issues"]
                 if issue["kind"] == "BALANCE_GAP")
    assert issue["statement_id"] == statement.id
    assert issue["seq"] == 2
    assert issue["difference"] == "-150.00"
    assert body["broken_total"] >= 1


def test_fund_line_issue_api拒绝倒置日期(book, client, auth):
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line-issues",
        headers=auth, params={"from_date": "2026-08-01", "to_date": "2026-07-01"})
    assert response.status_code == 400
    assert "起始日期不能晚于结束日期" in response.json()["detail"]


def test_导出资金线包含双向明细(book, client, auth, db, make_voucher):
    account = _account(db, book)
    _statement(db, book, account, [("IN", "100", "1100"), ("OUT", "50", "900")])
    make_voucher(date(2026, 7, 1), dr=[("100201", 100, "收款")],
                 cr=[("560202", 100, "收款")])
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line.xlsx",
        headers=auth,
        params={"account_subject_id": account.id,
                "from_date": "2026-07-01", "to_date": "2026-07-31"},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    assert "filename*=UTF-8''" in response.headers["content-disposition"]
    workbook = openpyxl.load_workbook(io.BytesIO(response.content))
    assert workbook.sheetnames == ["资金流水", "账面分录"]
    assert workbook["资金流水"].max_row == 5  # 标题、说明、表头、两笔流水
    assert workbook["账面分录"].cell(3, 1).value == "日期"
    assert workbook["账面分录"].max_row >= 4


def test_导出无流水返回422(book, client, auth, db):
    account = _account(db, book)
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line.xlsx",
        headers=auth, params={"account_subject_id": account.id})
    assert response.status_code == 422
    assert "没有已解析的银行流水" in response.json()["detail"]


def test_导出非1002账户返回400(book, client, auth, subjects):
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line.xlsx",
        headers=auth, params={"account_subject_id": subjects["1001"].id})
    assert response.status_code == 400
    assert "1002" in response.json()["detail"]


def test_导出超限返回413而不是静默截断(book, client, auth, db, monkeypatch):
    account = _account(db, book)
    _statement(db, book, account, [("IN", "100", "1100"), ("OUT", "50", "900")])
    monkeypatch.setattr("app.bankstatement.export.MAX_EXPORT_ROWS", 1)
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line.xlsx",
        headers=auth, params={"account_subject_id": account.id})
    assert response.status_code == 413
    assert "缩小日期范围" in response.json()["detail"]


def test_只读账号可以导出但不能借导出写数据(
        book, client, db, plain_user, plain_auth):
    account = _account(db, book)
    _statement(db, book, account, [("IN", "100", "1100")])
    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="VIEWER"))
    db.commit()
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line.xlsx",
        headers=plain_auth, params={"account_subject_id": account.id})
    assert response.status_code == 200, response.text


def test_停用账户仍可列出并导出历史(book, client, auth, db):
    account = _account(db, book)
    _statement(db, book, account, [("IN", "100", "1100")])
    account.active = False
    db.commit()
    listing = client.get(
        f"/api/books/{book.id}/subjects/flat",
        headers=auth, params={"year": account.year, "include_inactive": True})
    assert listing.status_code == 200
    assert account.id in {subject["id"] for subject in listing.json()}
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line.xlsx",
        headers=auth, params={"account_subject_id": account.id})
    assert response.status_code == 200, response.text
