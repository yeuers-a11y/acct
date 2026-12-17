"""共享卡金额展示与比对键必须把负零规范成正零。"""
from decimal import Decimal

from app.sharedcard.service import _amount_key, _money


def test_sharedcard_money_and_comparison_key_normalize_negative_zero():
    assert _money(Decimal("-0.004")) == "0.00"
    assert _amount_key("-0.004") == _amount_key("0.00")


def test_sharedcard_money_keeps_missing_and_invalid_behavior():
    assert _money(None) == ""
    assert _money("不是金额") == ""
