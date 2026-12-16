"""批量依赖查找不能随对象数量退化为逐行查询。"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from sqlalchemy import event

from app.accounting import capabilities
from app.accounting.periods import carry_forward_status
from app.accounting.mcp_actions import _freeze_voucher_deps
from app.core.db import engine
from app.models.bankstatement import BankStatement


def _sql_during(fn):
    statements: list[str] = []

    def capture(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        return fn(), statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def test_冻结多期凭证只批量查一次期间(db, book, subjects, make_voucher):
    vouchers = [
        make_voucher(
            f"2026-0{month}-10",
            dr=[("1001", 10, "冻结")],
            cr=[("5001", 10, "冻结")],
        )
        for month in (1, 2, 3)
    ]
    deps = {"book_id": book.id, "vouchers": {}, "periods": {}}

    periods, statements = _sql_during(
        lambda: _freeze_voucher_deps(db, deps, [voucher.id for voucher in vouchers])
    )

    period_sql = [sql for sql in statements if "from period" in sql.lower()]
    assert len(period_sql) == 1, period_sql
    assert len(periods) == 3
    assert len(deps["periods"]) == 3


def test_对账单清单批量读取科目(db, book, subjects, admin_user):
    account = subjects["1002"]
    for month in (1, 2):
        db.add(BankStatement(
            book_id=book.id,
            account_subject_id=account.id,
            account_subject_code=account.code,
            filename=f"{month}.xlsx",
            file_path=f"{book.id}/{month}.xlsx",
            container_format="XLSX",
            bank_name="测试银行",
            account_no="62220001",
            period_start=date(2026, month, 1),
            period_end=date(2026, month, 28),
            opening_balance=Decimal("100.00"),
            closing_balance=Decimal("100.00"),
        ))
    db.commit()

    rows, statements = _sql_during(
        lambda: capabilities.statement_read(db, admin_user, book.id)
    )

    subject_sql = [
        sql for sql in statements
        if re.search(r"\bJOIN\s+subject\b", sql, re.I)
    ]
    assert len(subject_sql) == 1, subject_sql
    assert len(rows) == 2
    assert {row["account_subject_code"] for row in rows} == {account.code}


def test_结转状态一次预载本期全部凭证分录(
    db, book, periods, subjects, make_voucher,
):
    for day in (10, 11, 12):
        make_voucher(
            f"2026-01-{day}",
            dr=[("1001", 10, "结转")],
            cr=[("5001", 10, "结转")],
            source="CARRY_FORWARD",
        )
    db.expire_all()

    status, statements = _sql_during(
        lambda: carry_forward_status(db, periods[1])
    )

    entry_loads = [
        sql for sql in statements
        if "from entry" in sql.lower() and "voucher_id in" in sql.lower()
    ]
    assert len(status["imported_vouchers"]) == 3
    assert len(entry_loads) == 1, (
        "结转凭证的分录没有一次预载，退化成逐张查询：\n" + "\n".join(statements))
