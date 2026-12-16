from __future__ import annotations

from datetime import date, datetime, timezone

from sqlalchemy import select

from app.accounting.periods import ensure_periods
from app.core import business_time
from app.models import Period


def test_业务日期在北京时间月初不受进程时区影响(monkeypatch):
    moment = datetime(2026, 12, 31, 16, 30, tzinfo=timezone.utc)

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

    monkeypatch.setattr(business_time, "datetime", FixedDatetime)

    assert business_time.business_today() == date(2027, 1, 1)


def test_凭证默认期间按业务日期选取(client, auth, db, book, monkeypatch):
    ensure_periods(db, book, 2027)
    db.commit()
    jan = db.scalar(
        select(Period).where(
            Period.book_id == book.id,
            Period.year == 2027,
            Period.month == 1,
        )
    )
    monkeypatch.setattr(
        "app.api.vouchers.business_today",
        lambda: date(2027, 1, 1),
    )

    response = client.get(
        f"/api/books/{book.id}/vouchers/next",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    assert response.json()["period_id"] == jan.id
