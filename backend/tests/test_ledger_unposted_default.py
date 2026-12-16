"""账簿页面及打印、导出的 REST 默认值必须与已确认口径一致。"""
from __future__ import annotations

from inspect import signature

from app.api import ledger, printing


def _query_default(function) -> object:
    parameter = signature(function).parameters["include_unposted"]
    return getattr(parameter.default, "default", parameter.default)


def test_账簿接口默认包含未记账凭证():
    functions = {
        "balance": ledger.balance,
        "general": ledger.general,
        "detail": ledger.detail,
    }
    assert {
        name: _query_default(function)
        for name, function in functions.items()
    } == {name: True for name in functions}


def test_账簿打印与导出默认包含未记账凭证():
    functions = {
        "print_balance": printing.print_balance,
        "print_general": printing.print_general,
        "print_detail": printing.print_detail,
        "export_balance": printing.export_balance,
        "export_general": printing.export_general,
        "export_detail_ledger": printing.export_detail_ledger,
    }
    assert {
        name: _query_default(function)
        for name, function in functions.items()
    } == {name: True for name in functions}
