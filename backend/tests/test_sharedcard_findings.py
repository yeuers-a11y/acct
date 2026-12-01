"""共享卡对账的两条发现：F47（链异常没有可读信息，MCP 没法定位）、
F75（只看一本账时，账面侧的金额与结论取的是合计口径）。

**纯函数用例**：直接喂合成的模型，不碰数据库。
"""
from __future__ import annotations

from app.sharedcard import service as plugin


def _tx(ident, date, book_id=7, amount="10.00"):
    return {"id": ident, "tx_date": date, "tx_time": "12:00:00", "direction": "CREDIT",
            "amount": amount, "balance": "100.00", "before_cents": 9000,
            "counterparty": "某行", "summary": "x", "purpose": "",
            "ownership": "MANUAL", "owner_book_id": book_id, "owner_name": "A",
            "sources": [{"row_id": 1, "statement_id": 1}]}


def _fund_model(issues):
    return {
        "card": {"id": 1, "name": "卡", "bank_name": "某行", "account_no": "6222", "currency": "CNY"},
        "members": [{"book_id": 7, "book_name": "A", "subject_code": "100203", "subject_name": "银行"}],
        "months": [{"month": "2026-08", "count": 1, "income": "10.00", "expense": "0.00",
                    "opening": "0.00", "closing": "10.00"}],
        "transactions": [_tx("tx-1", "2026-08-15")],
        "issues": issues,
        "summary": {"chain_ok": False, "transactions": 1, "raw_rows": 1, "statements": 1,
                    "reused_source_rows": 0, "opening_inferred": "0.00", "closing_observed": "10.00",
                    "income": "10.00", "expense": "0.00", "first_date": "2026-08-15",
                    "last_date": "2026-08-15"},
        "groups": [],
    }


# --------------------------------------------------------------------------- F47 · 链异常的可读契约


def test_链异常带人话与定位字段():
    """MCP 组按这个契约适配：``kind`` 保留、``message`` 是中文人话、
    ``transaction``/``tx_date``/``month``/``book_id`` 是实际可得的定位字段。"""
    issue = {"kind": "balance_gap", "transaction": "tx-1", "previous_balance": "100.00",
             "next_before_balance": "90.00", "difference": "10.00"}
    view = plugin._chain_issue_view(issue, {"tx-1": _tx("tx-1", "2026-08-15")}, {})
    assert view["kind"] == "balance_gap", view
    assert "余额断开" in view["message"], view
    assert view["transaction"] == "tx-1", view
    assert view["tx_date"] == "2026-08-15", view
    assert view["month"] == "2026-08", view
    assert view["book_id"] == 7, view
    # 原始字段一个都不能丢
    assert view["previous_balance"] == "100.00", view
    assert view["difference"] == "10.00", view


def test_链异常认行号反查交易():
    """异常只给了行号时，靠行→交易的映射反查出来。"""
    issue = {"kind": "account_conflict", "rows": [1]}
    view = plugin._chain_issue_view(issue, {"tx-1": _tx("tx-1", "2026-08-15")}, {1: "tx-1"})
    assert view["transaction"] == "tx-1", view
    assert view["tx_date"] == "2026-08-15", view
    assert "银行标识" in view["message"], view


def test_认不出的异常也不装懂():
    issue = {"kind": "something_new"}
    view = plugin._chain_issue_view(issue, {}, {})
    assert view["kind"] == "something_new", view
    assert view["message"], view
    assert view["tx_date"] == "" and view["month"] == "" and view["book_id"] is None, view


def test_资金线里的链异常带上了message():
    model = _fund_model([{"kind": "balance_gap", "transaction": "tx-1",
                          "previous_balance": "100.00", "next_before_balance": "90.00",
                          "difference": "10.00"}])
    view = plugin._fund_line_view(model)
    chain = view["chain"]
    assert chain["issue_count"] == 1, chain
    assert chain["issues"][0]["message"], chain
    assert chain["issues"][0]["tx_date"] == "2026-08-15", chain


def test_异常条数是全量_不是被截断后的50条():
    model = _fund_model([{"kind": "balance_gap", "transaction": "tx-1"} for _ in range(80)])
    view = plugin._fund_line_view(model)
    assert view["chain"]["issue_count"] == 80, view["chain"]["issue_count"]
    assert len(view["chain"]["issues"]) == 50, len(view["chain"]["issues"])


# --------------------------------------------------------------------------- F75 · 单账套视图


def _ledger_model():
    return {
        "card": {"id": 1, "name": "卡", "currency": "CNY"},
        "members": [{"book_id": 7, "book_name": "A", "subject_code": "100203", "subject_name": "银行"},
                    {"book_id": 8, "book_name": "B", "subject_code": "100203", "subject_name": "银行"}],
        "entries": [{"id": 1, "book_id": 7, "book_name": "A", "period": "2026-08",
                     "voucher_date": "2026-08-15", "voucher_no": "记0001", "voucher_status": "POSTED",
                     "subject_code": "100203", "subject_name": "银行", "summary": "x",
                     "direction": "CREDIT", "amount": "10.00",
                     "book_balance_cents": 1000, "aggregate_balance_cents": 2000}],
        "ledger": {
            "months": [{"month": "2026-08", "count": 1, "complete": False, "coverage": 1,
                        "expected": 2, "missing": [8], "unopened": [],
                        "books": [{"book_id": 7, "opening_cents": 100000, "debit_cents": 5000,
                                   "credit_cents": 1000, "closing_cents": 104000, "valid": True},
                                  {"book_id": 8, "opening_cents": 0, "debit_cents": 1000,
                                   "credit_cents": 0, "closing_cents": 1000, "valid": False}]}],
            "summary": {"issues": 2, "entry_count": 1, "chain_ok": False, "opening": "1000.00",
                        "closing": "1050.00", "debit": "60.00", "credit": "10.00",
                        "scope_opening": "50.00", "from_month": "2026-08", "to_month": "2026-08"},
            "issues": [{"kind": "balance_gap", "book_id": 7},
                       {"kind": "account_conflict", "book_id": 8}],
            "bridges": [{"book_id": 7, "amount_cents": 5000},
                        {"book_id": 8, "amount_cents": 1000}],
            "read_errors": [],
        },
        "groups": [],
    }


def test_单账套视图的金额取这一本账的():
    """只看一本账时，顶层四个金额永远是 null（那是合计口径）；
    金额本来就写在 books 里，要按该账套投影取值。"""
    view = plugin._ledger_line_view(_ledger_model(), book_id=7)
    row = view["periods"][0]
    assert row["opening"] == "1000.00", row
    assert row["debit"] == "50.00", row
    assert row["credit"] == "10.00", row
    assert row["closing"] == "1040.00", row
    assert row["complete"] is True, row
    assert row["coverage"] == 1 and row["expected"] == 1, row


def test_单账套视图的余额是元不是分():
    """余额是**分**，以前这里按元处理，金额被放大 100 倍。"""
    view = plugin._ledger_line_view(_ledger_model(), book_id=7)
    assert view["rows"][0]["book_balance"] == "10.00", view["rows"][0]
    assert view["rows"][0]["aggregate_balance"] == "10.00", view["rows"][0]


def test_单账套视图只报这一本账的链异常():
    view = plugin._ledger_line_view(_ledger_model(), book_id=7)
    assert view["summary"]["issue_count"] == 1, view["summary"]
    assert view["issues"][0]["book_id"] == 7, view["issues"]


def test_单账套视图不把合计口径异常算到这一本账上():
    """收口核验 D3：``ledger_aggregate_mismatch`` 没有 book_id，说的是
    「各账套加总对不上」，不是这一本账的断点。以前 ``None`` 被当成「所有
    账套都适用」，于是只看一本账也报 chain_ok=false、issue_count 偏大。"""
    model = _ledger_model()
    model["ledger"]["issues"].append({"kind": "ledger_aggregate_mismatch",
                                      "month": "2026-08"})
    model["ledger"]["summary"]["issues"] += 1
    view = plugin._ledger_line_view(model, book_id=7)
    assert view["summary"]["issue_count"] == 1, view["summary"]
    assert all(issue.get("book_id") == 7 for issue in view["issues"]), view["issues"]


def test_单账套视图的期初与合计只算这一本():
    view = plugin._ledger_line_view(_ledger_model(), book_id=7)
    assert view["summary"]["opening"] == "1000.00", view["summary"]
    assert view["summary"]["closing"] == "1040.00", view["summary"]
    assert view["summary"]["scope_opening"] == "50.00", view["summary"]


def test_合计视图仍然是合计口径():
    model = _ledger_model()
    view = plugin._ledger_line_view(model)
    assert view["summary"]["issue_count"] == 2, view["summary"]
    row = view["periods"][0]
    assert row["complete"] is False, row
    assert row["coverage"] == 1 and row["expected"] == 2, row


def test_部分成员账套缺失后续期间时账面资金线按已覆盖账套照常汇总():
    """部分成员账套已停账/无后续年度期间时，当月账面资金线仍按已覆盖账套加总，不整月置空。"""
    snapshot = {
        "ledger_anchors": [
            {"book_id": 1, "subject_code": "", "month": "2024-12", "status": "OK",
             "opening": "100.00", "debit": "50.00", "credit": "20.00", "closing": "130.00"},
            {"book_id": 2, "subject_code": "", "month": "2024-12", "status": "OK",
             "opening": "200.00", "debit": "0.00", "credit": "0.00", "closing": "200.00"},
            {"book_id": 1, "subject_code": "", "month": "2025-01", "status": "OK",
             "opening": "130.00", "debit": "10.00", "credit": "5.00", "closing": "135.00"},
            {"book_id": 2, "subject_code": "", "month": "2025-01", "status": "NO_PERIOD"},
        ],
    }
    entries = [
        {"id": 1, "book_id": 1, "period": "2024-12", "voucher_date": "2024-12-10",
         "voucher_no": "记-1", "line_no": 1, "subject_code": "1001", "direction": "DEBIT", "amount_cents": 5000},
        {"id": 2, "book_id": 1, "period": "2024-12", "voucher_date": "2024-12-12",
         "voucher_no": "记-2", "line_no": 1, "subject_code": "1001", "direction": "CREDIT", "amount_cents": 2000},
        {"id": 3, "book_id": 1, "period": "2025-01", "voucher_date": "2025-01-05",
         "voucher_no": "记-1", "line_no": 1, "subject_code": "1001", "direction": "DEBIT", "amount_cents": 1000},
        {"id": 4, "book_id": 1, "period": "2025-01", "voucher_date": "2025-01-06",
         "voucher_no": "记-2", "line_no": 1, "subject_code": "1001", "direction": "CREDIT", "amount_cents": 500},
    ]
    members = [
        {"book_id": 1, "subject_code": ""},
        {"book_id": 2, "subject_code": ""},
    ]
    books = {
        1: {"id": 1, "start_year": 2024, "start_month": 3},
        2: {"id": 2, "start_year": 2024, "start_month": 3},
    }
    result = plugin.build_ledger_line(snapshot, entries, members, books)
    by_month = {m["month"]: m for m in result["months"]}
    assert by_month["2024-12"]["complete"] is True
    assert by_month["2024-12"]["opening"] == "300.00"
    assert by_month["2024-12"]["closing"] == "330.00"
    # 2025-01 账套 2 缺失期间，但账套 1 仍有余额锚点，照常汇总展示
    m2501 = by_month["2025-01"]
    assert m2501["complete"] is False
    assert m2501["missing"] == [2]
    assert m2501["opening"] == "130.00"
    assert m2501["debit"] == "10.00"
    assert m2501["credit"] == "5.00"
    assert m2501["closing"] == "135.00"
    assert result["summary"]["debit"] == "60.00"
    assert result["summary"]["credit"] == "25.00"
