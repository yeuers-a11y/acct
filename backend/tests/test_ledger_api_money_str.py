"""账簿接口的金额必须是**两位小数字符串**（审查 F62）。

问题不是「显示不好看」：`/balance`、`/general`、`/detail` 原来直接返回
Decimal，FastAPI 的 decimal_encoder 把它转成 float —— 18 位整数在双精度里
已经不是原来那个数了（`999999999999999999.99` → `1e18`）。屏幕上的数与
Excel 导出/打印（后端 Decimal 两位小数）因此不是同一个数，且没有任何提示。

修法在**接口边界**：`api/ledger.py` 用 `core/money.py::money_str` 统一成
文本，`queries` 里仍是 Decimal —— 打印、Excel、MCP 各自的金额口径不受影响。

本文件分两段：
* 纯函数：`_money` / `_money_row`（**不连库，可随时跑**）；
* 接口回归：三个端点返回的金额字段都是十进制文本（需要 DB，按本阶段约定
  由收口阶段统一执行；这里补齐用例本身）。
"""
from __future__ import annotations

import re
from decimal import Decimal

from app.api.ledger import _CHECK_AMOUNT_FIELDS, _money, _money_row

MONEY_TEXT = re.compile(r"^-?\d+\.\d{2}$")


def _is_money_text(value) -> bool:
    return isinstance(value, str) and bool(MONEY_TEXT.match(value))


# --------------------------------------------------------------------- 纯函数（不连库）

def test_money_preserves_18_digit_precision():
    """18 位整数不能先过 float —— 末位 1 不能在接口上变成 0。"""
    assert _money(Decimal("90071992547409.91")) == "90071992547409.91"
    assert _money(Decimal("999999999999999999.99")) == "999999999999999999.99"


def test_money_keeps_null_and_quantizes_two_decimals():
    assert _money(None) is None, "总账的空金额仍是 null，不能写成 0.00"
    assert _money(Decimal("100")) == "100.00"
    assert _money(Decimal("0.005")) == "0.00"     # HALF_EVEN，与报表口径一致


def test_money_row_only_converts_the_named_fields():
    row = {"code": "1002", "debit": Decimal("1.5"),
           "credit": None, "balance": Decimal("2")}
    out = _money_row(row, ("debit", "credit", "balance"))
    assert out["code"] == "1002", "非金额字段被动了"
    assert out["debit"] == "1.50"
    assert out["credit"] is None
    assert out["balance"] == "2.00"
    assert row["debit"] == Decimal("1.5"), "不许改掉原行（queries 的结果还要给别人用）"


def test_check_amount_fields_are_exactly_the_eight_trial_balance_dims():
    """试算合计的八个金额维度都要转；漏一个就会退回 float。"""
    assert set(_CHECK_AMOUNT_FIELDS) == {
        "total_debit", "total_credit", "total_ytd_debit", "total_ytd_credit",
        "total_opening_debit", "total_opening_credit",
        "total_closing_debit", "total_closing_credit",
    }


# --------------------------------------------------------------------- 接口回归（需要 DB，本阶段未运行）

def _assert_row_money(rows, fields):
    for row in rows:
        for field in fields:
            value = row[field]
            assert value is None or _is_money_text(value), (
                f"{row.get('code') or row.get('summary')} 的 {field} "
                f"不是两位小数字符串：{value!r}")


def test_balance_endpoint_returns_decimal_strings(client, auth, db, book,
                                                   subjects, make_voucher, periods):
    """余额表的行与试算合计都是文本；金额最小的那一位不许被 float 改掉。"""
    make_voucher("2026-03-10",
                 dr=[("1001", "999999999999999999.99", "大额")],
                 cr=[("5001", "999999999999999999.99", "大额")], posted=True)

    r = client.get(f"/api/books/{book.id}/ledger/balance", headers=auth,
                   params={"period_id": periods[3].id, "include_unposted": True})
    assert r.status_code == 200, r.text
    body = r.json()
    row = next(x for x in body["rows"] if x["code"] == "1001")
    for field in ("opening", "period_debit", "period_credit",
                  "ytd_debit", "ytd_credit", "closing"):
        assert _is_money_text(row[field]), f"{field} 不是文本：{row[field]!r}"
    assert row["period_debit"] == "999999999999999999.99", row["period_debit"]
    for field in _CHECK_AMOUNT_FIELDS:
        assert _is_money_text(body["check"][field]), (
            f"试算合计 {field} 不是文本：{body['check'][field]!r}")
    # 布尔位不许被误转成字符串
    assert isinstance(body["check"]["closing_balanced"], bool)


def test_general_endpoint_returns_decimal_strings(client, auth, db, book,
                                                   subjects, make_voucher, periods):
    make_voucher("2026-03-10", dr=[("1001", "100", "x")],
                 cr=[("5001", "100", "x")], posted=True)
    r = client.get(f"/api/books/{book.id}/ledger/general", headers=auth,
                   params={"period_id": periods[3].id,
                           "subject_id": subjects["1001"].id})
    assert r.status_code == 200, r.text
    _assert_row_money(r.json()["rows"], ("debit", "credit", "balance"))


def test_detail_endpoint_returns_decimal_strings(client, auth, db, book,
                                                  subjects, make_voucher, periods):
    make_voucher("2026-03-10", dr=[("1001", "100", "x")],
                 cr=[("5001", "100", "x")], posted=True)
    r = client.get(f"/api/books/{book.id}/ledger/detail", headers=auth,
                   params={"period_id": periods[3].id,
                           "subject_id": subjects["1001"].id})
    assert r.status_code == 200, r.text
    _assert_row_money(r.json()["rows"], ("debit", "credit", "balance"))
