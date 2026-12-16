"""附属表引用也必须属于同一账套，不能只靠入口记得检查。"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from app.accounting.periods import create_periods
from app.models import (
    BankStatement,
    BankStatementRow,
    BankStatementRowSubject,
    Book,
    InvoiceConfig,
    Period,
    ReportResult,
    ReportTemplate,
    Subject,
    UserBook,
)
from app.models.bankstatement import PLAN_MANUAL
from app.seed.chart_of_accounts import install_chart


@pytest.fixture
def other_book(db, admin_user):
    tag = uuid.uuid4().hex[:8]
    other = Book(
        company_name=f"别家公司{tag}",
        name=f"别家账套{tag}",
        start_year=2026,
        start_month=1,
    )
    db.add(other)
    db.flush()
    create_periods(db, other)
    install_chart(db, other.id)
    db.add(UserBook(user_id=admin_user.id, book_id=other.id, role="OWNER"))
    db.commit()
    db.refresh(other)
    return other


def _subject(db, book_id: int) -> Subject:
    return db.scalar(
        select(Subject)
        .where(Subject.book_id == book_id, Subject.year == 2026,
               Subject.is_leaf.is_(True))
        .order_by(Subject.id)
        .limit(1)
    )


def _first_period(db, book_id: int) -> Period:
    return db.scalar(select(Period).where(
        Period.book_id == book_id, Period.month == 1))


def test_发票默认科目不能引用别账套科目(db, book, other_book):
    foreign = _subject(db, other_book.id)
    db.add(InvoiceConfig(
        book_id=book.id,
        output_tax_subject_id=foreign.id,
    ))
    with pytest.raises(DBAPIError, match="不属于当前账套|check_violation"):
        db.flush()
    db.rollback()


def test_流水对方科目不能引用别账套科目(db, book, other_book):
    own = _subject(db, book.id)
    foreign = _subject(db, other_book.id)
    statement = BankStatement(
        book_id=book.id,
        account_subject_id=own.id,
        account_subject_code=own.code,
    )
    db.add(statement)
    db.flush()
    row = BankStatementRow(
        statement_id=statement.id,
        book_id=book.id,
        seq=1,
    )
    db.add(row)
    db.flush()
    db.add(BankStatementRowSubject(
        row_id=row.id,
        subject_id=foreign.id,
        amount=Decimal("10.00"),
        source=PLAN_MANUAL,
        sort_no=1,
    ))
    with pytest.raises(DBAPIError, match="不属于流水行所属账套|check_violation"):
        db.flush()
    db.rollback()


def test_报表结果不能用别账套的期间和模板(db, book, other_book):
    template = ReportTemplate(
        book_id=other_book.id,
        code=f"other-{uuid.uuid4().hex[:8]}",
        name="别家模板",
    )
    db.add(template)
    db.flush()
    db.add(ReportResult(
        template_id=template.id,
        book_id=book.id,
        period_id=_first_period(db, other_book.id).id,
        row_no=1,
        col_no=1,
    ))
    with pytest.raises(DBAPIError, match="不属于当前账套|check_violation"):
        db.flush()
    db.rollback()


def test_全局报表模板仍可被账套引用(db, book):
    template = ReportTemplate(
        book_id=None,
        code=f"builtin-{uuid.uuid4().hex[:8]}",
        name="全局模板",
        is_builtin=True,
    )
    db.add(template)
    db.flush()
    db.add(ReportResult(
        template_id=template.id,
        book_id=book.id,
        period_id=_first_period(db, book.id).id,
        row_no=1,
        col_no=1,
    ))
    db.flush()
    db.rollback()
