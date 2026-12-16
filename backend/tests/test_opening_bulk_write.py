"""期初快照整批写入：不逐行经过 ORM，也不做无用的 RETURNING。"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import event, select

from app.accounting.periods import _refresh_opening, ensure_periods
from app.accounting.years import attach_openings, copy_chart, subjects_of
from app.core.db import engine
from app.models import Period, PeriodOpening


def _capture_statements(fn, *args, **kwargs):
    statements: list[tuple[str, bool]] = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, sql, params, context, executemany):  # noqa: ANN001
        statements.append((sql, executemany))

    try:
        result = fn(*args, **kwargs)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    return result, statements


def test_年度结转刷期初用一次批量插入且不回传主键(
        db, book, periods, subjects):
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    src = subjects_of(db, book.id, 2026)
    dst = subjects_of(db, book.id, 2027)
    fmap = {
        subject.id: SimpleNamespace(closing=Decimal(index + 1))
        for index, subject in enumerate(src)
    }
    first = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == 2027, Period.month == 1))
    assert first is not None

    count, statements = _capture_statements(
        _refresh_opening, db, book.id, first, fmap, src, dst)
    inserts = [sql for sql, _ in statements
               if "INSERT INTO period_opening" in sql]

    assert count == len(src)
    assert len(inserts) == 1, inserts
    assert "RETURNING" not in inserts[0].upper()
    rows = db.scalars(select(PeriodOpening).where(
        PeriodOpening.period_id == first.id)).all()
    assert len(rows) == len(src)
    dst_by_code = {subject.code: subject for subject in dst}
    assert {row.subject_id: row.amount for row in rows} == {
        dst_by_code[subject.code].id: fmap[subject.id].closing
        for subject in src
    }


def test_科目表导入搬期初合成一次批量写入(db, book):
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    subjects = subjects_of(db, book.id, 2027)
    by_code = {subject.code: subject for subject in subjects}
    first = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == 2027, Period.month == 1))
    assert first is not None
    chosen = subjects[:3]
    snapshots = [
        (first.id, subject.code, Decimal(index + 1))
        for index, subject in enumerate(chosen)
    ]

    written, statements = _capture_statements(
        attach_openings, db, book.id, snapshots, by_code)
    inserts = [sql for sql, _ in statements
               if "INSERT INTO period_opening" in sql]

    assert written == len(snapshots)
    assert len(inserts) == 1, inserts
    assert "RETURNING" not in inserts[0].upper()
    rows = db.scalars(select(PeriodOpening).where(
        PeriodOpening.period_id == first.id).order_by(PeriodOpening.subject_id)).all()
    assert len(rows) == len(snapshots)
    assert sum(row.amount for row in rows) == Decimal("6")


def test_期初校验失败时不删除旧快照且整批写入无RETURNING(
        client, auth, db, book, subjects):
    first_payload = [
        {"subject_id": subjects["1121"].id, "amount": "10.00"},
        {"subject_id": subjects["1122"].id, "amount": "-10.00"},
    ]
    response = client.post(
        f"/api/books/{book.id}/periods", headers=auth, json=first_payload)
    assert response.status_code == 200, response.text

    invalid, statements = _capture_statements(
        client.post,
        f"/api/books/{book.id}/periods",
        headers=auth,
        json=[
            {"subject_id": subjects["1121"].id, "amount": "100.00"},
            {"subject_id": subjects["1122"].id, "amount": "-99.00"},
        ],
    )
    assert invalid.status_code == 400, invalid.text
    assert not [sql for sql, _ in statements
                if sql.lstrip().upper().startswith("DELETE FROM PERIOD_OPENING")]
    db.expire_all()
    old = db.scalars(select(PeriodOpening).where(
        PeriodOpening.period_id == db.scalar(select(Period.id).where(
            Period.book_id == book.id, Period.year == 2026, Period.month == 1
        )))).all()
    first_period_id = old[0].period_id
    assert {row.subject_id: row.amount for row in old} == {
        subjects["1121"].id: Decimal("10.00"),
        subjects["1122"].id: Decimal("-10.00"),
    }

    valid, statements = _capture_statements(
        client.post,
        f"/api/books/{book.id}/periods",
        headers=auth,
        json=[
            {"subject_id": subjects["1121"].id, "amount": "100.00"},
            {"subject_id": subjects["1122"].id, "amount": "-30.00"},
            {"subject_id": subjects["4001"].id, "amount": "-70.00"},
        ],
    )
    assert valid.status_code == 200, valid.text
    deletes = [sql for sql, _ in statements
               if sql.lstrip().upper().startswith("DELETE FROM PERIOD_OPENING")]
    inserts = [sql for sql, _ in statements
               if "INSERT INTO period_opening" in sql]
    assert len(deletes) == 1, deletes
    assert len(inserts) == 1, inserts
    assert "RETURNING" not in inserts[0].upper()

    db.expire_all()
    rows = db.scalars(select(PeriodOpening).where(
        PeriodOpening.period_id == first_period_id)).all()
    assert {row.subject_id: row.amount for row in rows} == {
        subjects["1121"].id: Decimal("100.00"),
        subjects["1122"].id: Decimal("-30.00"),
        subjects["4001"].id: Decimal("-70.00"),
    }
