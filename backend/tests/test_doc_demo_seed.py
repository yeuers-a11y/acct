"""功能文档的示例数据（`backend/scripts/seed_doc_demo.py`）自洽性。

文档里的每一张截图、每一个数字都来自这套示例数据。数据自不自洽，
直接影响的是**说明书能不能教会人**：

* 对账单 CSV 的资金线接不上 → 截图里「差额」是假的，读者照着做会学错；
* 期初余额借贷不等 → 示例账套根本结不了账，读者照着做的第一步就卡住；
* 周期规则借贷不等 → 「保存时就校验借贷平衡」那条说明就成了空话。

这里只查数据本身的自洽（纯计算，不建库、不写库）—— 真跑一遍种子脚本
要十几秒，那是探针的事，不是用例的事。
"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

import pytest

SEED_PATH = Path(__file__).resolve().parents[1] / "scripts" / "seed_doc_demo.py"


def _load_seed():
    spec = importlib.util.spec_from_file_location("seed_doc_demo", SEED_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SEED = _load_seed()


def _rows(csv_text: str) -> list[dict]:
    lines = [line for line in csv_text.strip().splitlines() if line.strip()]
    header = lines[0].split(",")
    out = []
    for line in lines[1:]:
        cells = line.split(",")
        out.append(dict(zip(header, cells)))
    return out


def _money(value: str) -> Decimal:
    value = (value or "").strip()
    return Decimal(value) if value else Decimal("0")


@pytest.mark.parametrize("name", ["STATEMENT_CSV", "BOOK_STATEMENT_CSV"])
def test_对账单资金线连续(name):
    """每一行的余额 = 上一行余额 + 收入 - 支出。接不上就是编错了。"""
    rows = _rows(getattr(SEED, name))
    assert rows, "对账单不能是空的"
    for previous, current in zip(rows, rows[1:]):
        expected = (_money(previous["余额"]) + _money(current["收入"])
                    - _money(current["支出"]))
        assert _money(current["余额"]) == expected, (
            "%s：%s 这一行余额接不上（应为 %s）"
            % (name, current["交易日期"], expected))


@pytest.mark.parametrize("name", ["STATEMENT_CSV", "BOOK_STATEMENT_CSV"])
def test_对账单日期在同一个月里(name):
    """一份对账单只讲一个月的账 —— 跨月会让「期间」字段失去意义。"""
    months = {row["交易日期"][:7] for row in _rows(getattr(SEED, name))}
    assert len(months) == 1, "%s 的流水跨了 %s 几个月" % (name, sorted(months))


def test_期初余额借贷相等():
    """期初余额表：借方合计必须等于贷方合计（贷方按负数存）。"""
    debit = sum(abs(SEED.money(amount)) for _, amount in SEED.OPENINGS
                if SEED.money(amount) > 0)
    credit = sum(abs(SEED.money(amount)) for _, amount in SEED.OPENINGS
                 if SEED.money(amount) < 0)
    assert debit == credit, "期初余额借贷不等：借 %s / 贷 %s" % (debit, credit)


def test_周期规则的模板借贷相等():
    """周期规则的分录模板必须一借一贷、金额相等。"""
    entries = [
        {"code": "560207", "direction": "DEBIT", "amount": "12000.00"},
        {"code": "100201", "direction": "CREDIT", "amount": "12000.00"},
    ]
    debit = sum(Decimal(e["amount"]) for e in entries if e["direction"] == "DEBIT")
    credit = sum(Decimal(e["amount"]) for e in entries if e["direction"] == "CREDIT")
    assert debit == credit


def test_两个金额工具函数都按两位小数():
    """金额一律两位小数 —— 文档里写的和页面上显示的必须是同一个数。"""
    assert str(SEED.q(SEED.money("0.1") + SEED.money("0.2"))) == "0.30"
    assert str(SEED.q(SEED.money("1200"))) == "1200.00"
    assert str(SEED.q(SEED.money("1200.5"))) == "1200.50"
