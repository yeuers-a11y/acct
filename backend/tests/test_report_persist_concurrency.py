"""报表结果落库：同一账套同一期间的并发覆盖必须串行完成。"""
from __future__ import annotations

import threading

from sqlalchemy import event, select

from app.api.reports import persist
from app.core.db import SessionLocal, engine
from app.models import Book, Period, ReportResult, ReportTemplate


def test_并发保存同一份报表结果时后一份完整覆盖旧结果(
        db, book, periods, monkeypatch):
    from app.reports import evaluate as evaluate_module

    template = db.scalar(select(ReportTemplate).where(
        ReportTemplate.code == "BALANCE_SHEET",
        ReportTemplate.book_id.is_(None),
    ))
    original_evaluate = evaluate_module.evaluate
    evaluation_started = threading.Event()

    def _tracked_evaluate(*args, **kwargs):
        evaluation_started.set()
        return original_evaluate(*args, **kwargs)

    monkeypatch.setattr(evaluate_module, "evaluate", _tracked_evaluate)
    assert template is not None
    period = periods[1]
    racer = SessionLocal()
    saver = SessionLocal()
    errors: list[BaseException] = []
    done = threading.Event()

    def persist_later() -> None:
        try:
            local_book = saver.get(Book, book.id)
            persist(template.id, book.id, period.id, db=saver, book=local_book)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            saver.rollback()
        finally:
            saver.close()
            done.set()

    try:
        racer.execute(select(Period).where(
            Period.id == period.id).with_for_update())
        racer.add(ReportResult(
            template_id=template.id,
            book_id=book.id,
            period_id=period.id,
            row_no=9999,
            col_no=1,
            formula="",
            error="并发保存留下的旧结果",
        ))
        thread = threading.Thread(target=persist_later, daemon=True)
        thread.start()
        assert not done.wait(1), "报表结果保存没有等待同一期间的覆盖事务"
        assert not evaluation_started.is_set(), (
            "报表结果在拿到期间锁之前就开始求值，可能用旧账面覆盖新结果")
        racer.commit()

        assert done.wait(10), "持有锁的事务提交后报表结果保存仍未完成"
        thread.join(timeout=1)
    finally:
        racer.close()

    assert not errors, errors
    assert evaluation_started.is_set()
    db.expire_all()
    stale = db.scalar(select(ReportResult.id).where(
        ReportResult.template_id == template.id,
        ReportResult.book_id == book.id,
        ReportResult.period_id == period.id,
        ReportResult.row_no == 9999,
    ))
    assert stale is None
    assert db.scalar(select(ReportResult.id).where(
        ReportResult.template_id == template.id,
        ReportResult.book_id == book.id,
        ReportResult.period_id == period.id,
    )) is not None


def test_报表结果快照用Core批量写入且保留数据库时间戳(
        db, book, periods, monkeypatch):
    from app.reports import evaluate as evaluate_module

    template = db.scalar(select(ReportTemplate).where(
        ReportTemplate.code == "BALANCE_SHEET",
        ReportTemplate.book_id.is_(None),
    ))
    assert template is not None
    data = {
        "rows": [
            {"row_no": 1, "label": "资产", "cells": [
                {"value": "1.20", "formula": "=1002", "error": ""},
                {"value": "", "formula": "", "error": ""},
            ]},
            {"row_no": 2, "label": "负债", "cells": [
                {"value": "3.40", "formula": "=2202", "error": ""},
                {"value": "", "formula": "=0/0", "error": "不能除以 0"},
            ]},
        ],
        "cols": [{"col_no": 1}, {"col_no": 2}],
        "errors": ["不能除以 0"],
    }
    monkeypatch.setattr(evaluate_module, "evaluate", lambda *args, **kwargs: data)
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, sql, params, context, executemany):  # noqa: ANN001
        if sql.lstrip().upper().startswith("INSERT INTO REPORT_RESULT"):
            statements.append(sql)

    try:
        result = persist(
            template.id, book.id, periods[1].id, db=db, book=book)
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert result["saved"] is True
    assert statements and all("RETURNING" not in sql.upper() for sql in statements)
    db.expire_all()
    rows = db.scalars(select(ReportResult).where(
        ReportResult.template_id == template.id,
        ReportResult.book_id == book.id,
        ReportResult.period_id == periods[1].id,
    ).order_by(ReportResult.row_no, ReportResult.col_no)).all()
    assert len(rows) == 4
    assert str(rows[0].value) == "1.20"
    assert rows[-1].error == "不能除以 0"
    assert all(row.created_at is not None and row.updated_at is not None for row in rows)
