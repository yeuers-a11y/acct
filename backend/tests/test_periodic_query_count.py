"""周期记账批量执行：锁后复验不能重载整张规则/计划表。"""
from __future__ import annotations

from sqlalchemy import event, select

from app.core.db import engine
from app.models import Voucher
from app.models.periodic import PeriodicAmortPlan, PeriodicRule
from app.periodic import service
from app.periodic.access import grant_periodic_access
from app.periodic.ctx import Ctx


def _capture(fn):
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _on_sql(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)
    return result, statements


def test_执行多条周期规则锁后不复载整张规则表(
        db, book, subjects, admin_user):
    grant_periodic_access(db, admin_user.id, granted_by=admin_user.id)
    for index in range(6):
        db.add(PeriodicRule(
            book_id=book.id, name=f"批量规则{index}", day_of_month=1,
            amount="10.00", entries=[
                {"code": "560207", "direction": "DEBIT", "amount": "10.00"},
                {"code": "1002", "direction": "CREDIT", "amount": "10.00"},
            ],
            remark="", attachments=0, enabled=True,
            start_label="2026-01", end_label="", note="", sort_no=index,
        ))
    db.commit()

    result, statements = _capture(lambda: service._execute(
        Ctx(db, admin_user), book.id, 2026, 1, None, "manual"))

    rule_selects = [
        sql for sql in statements if "FROM periodic_rule" in sql
    ]
    subject_selects = [
        sql for sql in statements if "FROM subject" in sql
    ]
    assert len(result["created"]) == 6
    # 初始计划 1 次 + 每条规则锁后读取自身 6 次；旧实现每个规则还重载全表 1 次。
    assert len(rule_selects) == 7, rule_selects
    # 初始计划、每条规则锁后复验、每张凭证建单校验各一次，共 13 次；
    # 旧实现同样发 13 次，但初始计划与 6 次复验都会扫完整张年度科目表。
    assert len(subject_selects) == 13, subject_selects
    assert all("subject.code" in sql for sql in subject_selects), subject_selects
    assert db.scalar(select(Voucher.id).where(
        Voucher.book_id == book.id).limit(1)) is not None


def test_执行多条摊销计划锁后不复载整张计划表(
        db, book, subjects, admin_user):
    grant_periodic_access(db, admin_user.id, granted_by=admin_user.id)
    for index in range(6):
        db.add(PeriodicAmortPlan(
            book_id=book.id, name=f"批量摊销{index}", total_amount="1200.00",
            period_count=12, start_label="2026-01", day_of_month=1,
            debit_code="560207", credit_code="1002",
            summary="", remark="", attachments=0, enabled=True,
            note="", sort_no=index,
        ))
    db.commit()

    result, statements = _capture(lambda: service._execute_amort(
        Ctx(db, admin_user), book.id, 2026, 1, None, "manual"))

    plan_selects = [
        sql for sql in statements if "FROM periodic_amort_plan" in sql
    ]
    assert len(result["created"]) == 6
    assert len(plan_selects) == 7, plan_selects
    assert db.scalar(select(Voucher.id).where(
        Voucher.book_id == book.id).limit(1)) is not None
