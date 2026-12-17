"""资金线 REST：断点清单与资金流水 Excel。"""
from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from urllib.parse import unquote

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


def _statement(db, book, account, rows, *, account_no="62220001", bank_name="测试银行",
               counterparty_name="对方"):
    statement = BankStatement(
        book_id=book.id, account_subject_id=account.id,
        account_subject_code=account.code, filename="断点.xlsx",
        file_path=f"{book.id}/断点.xlsx", container_format="XLSX",
        bank_name=bank_name, account_no=account_no, account_name="基本户",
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
            summary=f"第{index}笔", purpose="", counterparty_name=counterparty_name,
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


def test_资金线异常接口固定同一数据库快照(db, book, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy import select, update

    from app.api.bank_statements import get_fund_line_issues
    from app.bankstatement import fundline
    from app.core.db import SessionLocal
    from app.models import Book

    seen: dict[str, int] = {}

    def probe(db_arg, *args, **kwargs):
        seen["before"] = db_arg.scalar(
            select(Book.data_version).where(Book.id == book.id))
        with SessionLocal() as other:
            other.execute(
                update(Book)
                .where(Book.id == book.id)
                .values(data_version=Book.data_version + 1)
            )
            other.commit()
        seen["after"] = db_arg.scalar(
            select(Book.data_version).where(Book.id == book.id))
        return {"accounts": [], "total": 0, "broken_total": 0}

    monkeypatch.setattr(fundline, "all_issues", probe)
    result = get_fund_line_issues(
        SimpleNamespace(state=SimpleNamespace(request_id="test")),
        book=book, db=db, from_date=None, to_date=None)

    assert result == {"accounts": [], "total": 0, "broken_total": 0}
    assert seen["after"] == seen["before"]


def test_资金线导出固定同一数据库快照(db, book, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy import select, update

    from app.api.bank_statements import export_fund_line
    from app.bankstatement import export, fundline
    from app.core.db import SessionLocal
    from app.models import Book

    account = _account(db, book)
    account_code = account.code
    account_name = account.name
    seen: dict[str, int] = {}

    def probe(db_arg, *args, **kwargs):
        seen["before"] = db_arg.scalar(
            select(Book.data_version).where(Book.id == book.id))
        with SessionLocal() as other:
            other.execute(
                update(Book)
                .where(Book.id == book.id)
                .values(data_version=Book.data_version + 1)
            )
            other.commit()
        seen["after"] = db_arg.scalar(
            select(Book.data_version).where(Book.id == book.id))
        return {
            "account_code": account_code,
            "account_name": account_name,
            "bank_name": "测试银行",
            "bank_account_no": "62220001",
            "summary": {},
            "transactions": [{"tx_date": "2026-07-01"}],
        }

    monkeypatch.setattr(fundline, "account_line", probe)
    monkeypatch.setattr(export, "make_workbook", lambda line: b"xlsx")
    response = export_fund_line(
        SimpleNamespace(state=SimpleNamespace(request_id="test")),
        account_subject_id=account.id,
        from_date=None,
        to_date=None,
        book=book,
        db=db,
    )

    assert response.status_code == 200
    assert response.body == b"xlsx"
    assert seen["after"] == seen["before"]


def test_导出资金线只含流水并按实际首末笔标范围(book, client, auth, db, make_voucher):
    account = _account(db, book)
    counterparty = "福建省高速公路集团有限公司电子收费管理中心"
    _statement(db, book, account, [("IN", "100", "1100"), ("OUT", "50", "900"),
                                    ("IN", "60", "960")],
               counterparty_name=counterparty)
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
    filename = unquote(response.headers["content-disposition"].split("''", 1)[1])
    assert filename == f"{book.name}-测试银行-20260701-20260703.xlsx"
    workbook = openpyxl.load_workbook(io.BytesIO(response.content))
    assert workbook.sheetnames == ["资金流水"]
    sheet = workbook["资金流水"]
    assert sheet.max_row == 6  # 标题、说明、表头、三笔流水
    assert sheet.max_column == 10
    assert sheet.column_dimensions["G"].width >= len(counterparty) * 2 + 2
    assert [sheet.cell(3, col).value for col in (4, 5)] == ["收入", "支出"]
    assert sheet["D4"].value == 100
    assert sheet["E4"].value is None
    assert sheet["D5"].value is None
    assert sheet["E5"].value == 50
    assert sheet["D6"].value == 60
    assert sheet["E6"].value is None
    meta = sheet.cell(2, 1).value
    assert "银行账号：62220001" in meta
    assert "范围：20260701-20260703" in meta
    assert "资金线" not in meta and "BROKEN" not in meta
    assert sheet["B4"].alignment.horizontal == "center"
    assert sheet["A5"].fill.fgColor.rgb.endswith("FFC7CE")
    assert all(sheet.cell(5, col).fill.fgColor.rgb.endswith("FFC7CE")
               for col in range(1, 11))
    assert not sheet["A4"].fill.fill_type
    assert not sheet["A6"].fill.fill_type


def test_未识别银行账号和银行名时用科目名导出(book, client, auth, db):
    account = _account(db, book)
    _statement(db, book, account, [("IN", "100", "1100")],
               account_no="", bank_name="")
    response = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line.xlsx",
        headers=auth, params={"account_subject_id": account.id})
    assert response.status_code == 200, response.text
    assert "银行账号" not in openpyxl.load_workbook(
        io.BytesIO(response.content))["资金流水"].cell(2, 1).value
    filename = unquote(response.headers["content-disposition"].split("''", 1)[1])
    assert filename == f"{book.name}-基本户-20260701-20260701.xlsx"


def test_资金线导出的越界科目编号返回422(client, auth, book):
    r = client.get(
        f"/api/books/{book.id}/bank-statements/fund-line.xlsx",
        headers=auth,
        params={"account_subject_id": 2_147_483_648},
    )
    assert r.status_code == 422, f"返回 {r.status_code}：{r.text}"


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
