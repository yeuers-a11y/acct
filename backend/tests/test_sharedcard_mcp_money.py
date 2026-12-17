"""共享卡 MCP 金额必须复用公共两位小数口径。"""
from app.mcp.tools.sharedcard import _money


def test_sharedcard_mcp_money_normalizes_negative_zero():
    assert _money("-0.004") == "0.00"
    assert _money("-1.005") == "-1.01"


def test_sharedcard_mcp_money_keeps_missing_and_invalid_behavior():
    assert _money(None) is None
    assert _money("") is None
    assert _money("不是金额") is None
