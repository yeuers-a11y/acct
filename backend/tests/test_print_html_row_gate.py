"""HTML 打印的行数闸必须在**渲染之前**（审计 F09）。

原症状：总账/明细账的 ``total_rows`` 闸放在整册 ``docs`` 拼完之后。十几万行
的明细账会先拼出几百 MB 的 HTML 字符串，闸才说「超限了」—— 它想防的内存
吃光照样发生。Excel 通道早就是「边算边卡」了。

本文件是纯用例：把取数换成假数据、把渲染函数换成哨兵，
**证明超限时渲染函数一次都没被调用**。不需要数据库。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.api.printing as printing
import app.ledger.queries as ledger_queries
from app.ledger.engine import LedgerEngine
from app.printing import excel as xl


def _rows(n: int) -> list[dict]:
    # 非空行：_ledger_book_is_empty 只认借/贷与余额，空字典会被当成「无发生额」
    # 而跳过，那样行数闸根本不会触发。
    return [{"period": "2026-01", "debit": 1}] * n


@pytest.fixture
def fake_ledger(monkeypatch):
    """总账：科目、取数、引擎都换成假的；渲染函数换成记录调用的哨兵。"""
    calls: list[tuple] = []
    period = SimpleNamespace(code="2026-01", year=2026)
    monkeypatch.setattr(printing, "_ledger_book_subjects",
                        lambda *a, **k: [SimpleNamespace(name="现金", code="1001")])
    monkeypatch.setattr(ledger_queries, "general_ledger",
                        lambda *a, **k: {"rows": _rows(xl.MAX_EXPORT_ROWS + 1)})
    monkeypatch.setattr(LedgerEngine, "for_ledger",
                        classmethod(lambda cls, *a, **k: None))
    monkeypatch.setattr(printing, "render_ledger_book_page",
                        lambda *a, **k: calls.append(a) or "<html/>")
    return SimpleNamespace(period=period, calls=calls,
                           book=SimpleNamespace(id=1))


def test_总账_超限立即413且没有开始渲染(fake_ledger):
    with pytest.raises(xl.ExportTooLarge) as err:
        printing._render_ledger_book(
            object(), fake_ledger.book, {}, fake_ledger.period,
            fake_ledger.period, False, None)
    assert "总账" in str(err.value)
    assert fake_ledger.calls == [], "超限后仍在渲染页面"


@pytest.fixture
def fake_detail(monkeypatch):
    calls: list[tuple] = []
    period = SimpleNamespace(code="2026-01", year=2026)
    monkeypatch.setattr(printing, "_detail_book_groups",
                        lambda *a, **k: [{"code": "1001", "name": "现金"}])
    monkeypatch.setattr(
        printing, "_detail_book_payload",
        lambda *a, **k: [{"code": "1001", "name": "现金",
                          "rows": _rows(xl.MAX_EXPORT_ROWS + 1)}])
    monkeypatch.setattr(LedgerEngine, "for_ledger",
                        classmethod(lambda cls, *a, **k: None))
    monkeypatch.setattr(printing, "render_ledger_book_page",
                        lambda *a, **k: calls.append(a) or "<html/>")
    return SimpleNamespace(period=period, calls=calls,
                           book=SimpleNamespace(id=1))


def test_明细账_超限立即413且没有开始渲染(fake_detail):
    with pytest.raises(xl.ExportTooLarge) as err:
        printing._render_detail_ledger_book(
            object(), fake_detail.book, {}, fake_detail.period,
            fake_detail.period, False, None)
    assert "明细账" in str(err.value)
    assert fake_detail.calls == [], "超限后仍在渲染页面"
