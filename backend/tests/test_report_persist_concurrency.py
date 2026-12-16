"""报表结果落库：同一账套同一期间的并发覆盖必须串行完成。"""
from __future__ import annotations

import threading

from sqlalchemy import select

from app.api.reports import persist
from app.core.db import SessionLocal
from app.models import Book, Period, ReportResult, ReportTemplate


def test_并发保存同一份报表结果时后一份完整覆盖旧结果(db, book, periods):
    template = db.scalar(select(ReportTemplate).where(
        ReportTemplate.code == "BALANCE_SHEET",
        ReportTemplate.book_id.is_(None),
    ))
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
        racer.commit()

        assert done.wait(10), "持有锁的事务提交后报表结果保存仍未完成"
        thread.join(timeout=1)
    finally:
        racer.close()

    assert not errors, errors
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
