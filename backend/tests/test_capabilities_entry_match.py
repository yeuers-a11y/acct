"""宿主分录初筛：只投影配对所需列，不水化整行 ORM 实体。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import event

from app.accounting import capabilities
from app.core.db import engine


def _sql_during(fn):
    statements: list[str] = []

    def capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        return fn(), statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def test_流水初筛只取配对所需列且结果不变(
        db, book, subjects, admin_user, make_voucher):
    voucher = make_voucher(
        "2026-09-10",
        dr=[("1002", "2829.58", "收货款")],
        cr=[("5001", "2829.58", "收货款")],
    )
    db.expire_all()

    result, statements = _sql_during(lambda: capabilities.entry_match(
        db, admin_user, book.id, ["1002"],
        [{"id": 1, "tx_date": "2026-09-11", "amount": "2829.58", "direction": "IN"}],
    ))

    assert result["unmatched_row_ids"] == []
    assert len(result["pairs"]) == 1
    pair = result["pairs"][0]
    assert pair["row_id"] == 1
    assert pair["voucher_id"] == voucher.id
    assert pair["subject_code"] == "1002"
    assert pair["in_primary"] is True

    entry_sql = [
        sql for sql in statements
        if "from entry" in sql.lower() and "join voucher" in sql.lower()
    ]
    assert len(entry_sql) == 1, entry_sql
    lowered = entry_sql[0].lower()
    assert "entry.aux_ref" not in lowered
    assert "entry.summary" not in lowered
    assert "voucher.remark" not in lowered


def test_流水初筛在最大日期仍按窗口查询(db, book, admin_user):
    result = capabilities.entry_match(
        db, admin_user, book.id, ["1002"],
        [{"id": 1, "tx_date": "9999-12-31", "amount": "100.00",
          "direction": "IN"}],
    )

    assert result == {"pairs": [], "unmatched_row_ids": [1]}


def test_流水初筛把非有限金额视为无可配对金额(db, book, admin_user):
    result = capabilities.entry_match(
        db, admin_user, book.id, ["1002"],
        [{"id": 1, "tx_date": "9999-12-31", "amount": "NaN",
          "direction": "IN", "seq": float("inf")}],
    )

    assert result == {"pairs": [], "unmatched_row_ids": [1]}


def test_流水初筛拒绝无穷行编号(db, book, admin_user):
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as caught:
        capabilities.entry_match(
            db, admin_user, book.id, ["1002"],
            [{"id": float("inf"), "tx_date": "2026-09-01",
              "amount": "100.00", "direction": "IN"}],
        )

    assert caught.value.status_code == 400


def test_能力层科目读取只投影输出字段(db, book, admin_user):
    result, statements = _sql_during(
        lambda: capabilities.subject_read(db, admin_user, book.id))

    subject_sql = [
        sql for sql in statements
        if sql.lstrip().upper().startswith("SELECT") and "FROM subject" in sql
    ]
    assert len(subject_sql) == 1, subject_sql
    assert "subject.code" in subject_sql[0]
    assert "subject.level" in subject_sql[0]
    assert "subject.full_path" not in subject_sql[0]
    assert "subject.ext_attrs" not in subject_sql[0]
    assert result
    assert set(result[0]) == {
        "id", "code", "name", "level", "category", "direction",
        "is_leaf", "active", "year",
    }

    coded, statements = _sql_during(lambda: capabilities.subject_read_codes(
        db, admin_user, book.id, None, ["1002"]))
    assert [row["code"] for row in coded] == ["1002"]
    coded_sql = next(sql for sql in statements if "FROM subject" in sql)
    assert "subject.full_path" not in coded_sql
    assert "subject.ext_attrs" not in coded_sql


@pytest.mark.parametrize("bad_year", [float("inf"), float("nan"), "不是年度", True])
def test_能力层科目读取拒绝无效年度(db, book, admin_user, bad_year):
    from fastapi import HTTPException

    for read in (
        lambda: capabilities.subject_read(db, admin_user, book.id, bad_year),
        lambda: capabilities.subject_read_codes(
            db, admin_user, book.id, bad_year, ["1002"]),
    ):
        with pytest.raises(HTTPException) as caught:
            read()
        assert caught.value.status_code == 400


def test_能力层期间读取只投影期间摘要字段(db, book, admin_user):
    periods, statements = _sql_during(
        lambda: capabilities.period_list(db, admin_user, book.id))

    period_sql = [
        sql for sql in statements
        if sql.lstrip().upper().startswith("SELECT") and "FROM period" in sql
    ]
    assert len(period_sql) == 1, period_sql
    assert "period.ord" in period_sql[0]
    assert "period.version" not in period_sql[0]
    assert "period.closed_by" not in period_sql[0]
    assert periods and set(periods[0]) == {
        "id", "year", "month", "ord", "locked", "closed_at",
    }


def test_能力层对账单清单只投影清单所需字段(db, book, admin_user, subjects):
    from app.models.bankstatement import BankStatement

    live = subjects["1002"]
    db.add(BankStatement(
        book_id=book.id,
        account_subject_id=live.id,
        account_subject_code="旧编码",
        filename="九月.csv",
        file_path="1/large-original.csv",
        diagnosis={"notes": ["不该被读出的诊断"]},
        period_start=date(2026, 9, 1),
        period_end=date(2026, 9, 30),
        closing_balance=Decimal("100.00"),
        row_count=3,
        parse_status="OK",
    ))
    db.commit()

    result, statements = _sql_during(
        lambda: capabilities.statement_read(db, admin_user, book.id))

    statement_sql = [
        sql for sql in statements
        if sql.lstrip().upper().startswith("SELECT") and "FROM bank_statement" in sql
    ]
    assert len(statement_sql) == 1, statement_sql
    assert "LEFT OUTER JOIN subject" in statement_sql[0]
    assert "bank_statement.diagnosis" not in statement_sql[0]
    assert "bank_statement.file_path" not in statement_sql[0]
    assert len(result) == 1
    assert result[0]["account_subject_code"] == live.code
    assert result[0]["closing_balance"] == "100.00"
