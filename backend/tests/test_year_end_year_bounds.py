"""年度结转在会计年度上下界应返回明确结果。"""
from __future__ import annotations

import pytest

from app.accounting.periods import year_end_carry
from app.accounting.years import ensure_book_year
from app.models import Book, Period


def test_year_end_request_rejects_year_outside_global_bounds(client, auth, book):
    for field in ("from_year", "new_year"):
        for invalid_year in (1899, 10000):
            response = client.post(
                f"/api/books/{book.id}/year-end",
                headers=auth,
                json={field: invalid_year},
            )
            assert response.status_code == 422


def test_year_end_cannot_advance_beyond_max_year(db, admin_user):
    other = Book(
        company_name="年度上界测试",
        name="年度上界测试",
        start_year=9999,
        start_month=1,
    )
    db.add(other)
    db.flush()
    ensure_book_year(db, other, 9999)
    db.add(Period(
        book_id=other.id,
        year=9999,
        month=1,
        ord=1,
        locked=True,
    ))
    db.commit()

    with pytest.raises(ValueError, match="最后一个会计年度"):
        year_end_carry(db, other, admin_user, 9999, None)
