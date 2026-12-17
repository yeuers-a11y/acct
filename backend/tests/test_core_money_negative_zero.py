"""四舍五入到分后为零时，公共金额出口不能保留负零符号。"""
from decimal import Decimal

import pytest

from app.core.money import money_str, money_str_or_text, quantize_money


@pytest.mark.parametrize("raw", [
    Decimal("-0.00"),
    Decimal("-0.004"),
    "-0",
    "-0.00",
    "-0.004",
])
def test_money_outputs_normalize_rounded_negative_zero(raw):
    assert quantize_money(raw).is_signed() is False
    assert money_str(raw) == "0.00"
    assert money_str_or_text(raw) == "0.00"
