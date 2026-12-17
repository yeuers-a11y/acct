"""共享卡扫描区间的日期只接受完整的 YYYY-MM-DD。"""
from datetime import date

import pytest
from fastapi import HTTPException

from app.accounting.capabilities import iso_day


@pytest.mark.parametrize("raw", [
    "20260101",
    "2026-W01-1",
    "2026-01-01T00:00:00",
    "2026-01-01junk",
])
def test_iso_day_rejects_values_that_only_have_a_valid_prefix(raw):
    with pytest.raises(HTTPException) as caught:
        iso_day(raw, "扫描区间起日")
    assert caught.value.status_code == 400


def test_iso_day_still_accepts_an_exact_date_and_surrounding_space():
    assert iso_day("2026-02-28", "扫描区间起日") == date(2026, 2, 28)
    assert iso_day(" 2026-02-28 ", "扫描区间起日") == date(2026, 2, 28)
