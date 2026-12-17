"""同一笔零金额不能因负号写法不同而得到两份规范载荷。"""
from decimal import Decimal

import pytest

from app.accounting.util import amount_text


@pytest.mark.parametrize("raw", [
    0,
    -0.0,
    Decimal("0.00"),
    Decimal("-0.00"),
    "0",
    "-0",
    "0.00",
    "-0.00",
])
def test_negative_zero_normalizes_to_positive_zero(raw):
    assert amount_text(raw) == "0.00"


def test_negative_zero_does_not_change_idempotency_payload():
    assert amount_text("-0.00") == amount_text("0.00")
