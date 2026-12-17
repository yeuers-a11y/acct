"""共享卡内部日期只接受完整的 ``YYYY-MM-DD``。"""
from datetime import date

import pytest

from app.sharedcard.service import _iso_date


@pytest.mark.parametrize("raw", [
    "20260831",
    "2026-W36-1",
    "2026-08-31T00:00:00",
    "2026-08-31junk",
])
def test_坏日期不能靠截取前10位变成有效日期(raw):
    assert _iso_date(raw) is None


def test_完整日期与首尾空白仍按同一天解析():
    assert _iso_date("2026-08-31") == date(2026, 8, 31)
    assert _iso_date(" 2026-08-31 ") == date(2026, 8, 31)
