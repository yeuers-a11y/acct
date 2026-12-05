"""银行行状态筛选只裁行，不改变完整资金线的余额、来源合并和异常。"""
import asyncio
from datetime import date
from decimal import Decimal

import pytest
from jsonschema import Draft202012Validator
from sqlalchemy import select

from app.mcp.server import INSTRUCTIONS, mcp_server
from app.mcp.tools import detail, sharedcard
from app.models import BankStatementRow
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal
from tests.test_mcp_client_e2e import _run_client, token  # noqa: F401
from tests.test_mcp_tools_fundline import _account, _statement


@pytest.fixture
def principal(admin_user):
    return make_principal(admin_user.id, admin_user.username)


@pytest.fixture
def bank(db, book, monkeypatch):
    monkeypatch.setattr(detail, "_shared_card_of_subject", lambda *args: None)
    account = _account(db, book)
    statement = _statement(db, book, account)
    rows = list(db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == statement.id).order_by(BankStatementRow.seq)))
    rows[0].status, rows[1].status = "OPEN", "POSTED"
    for seq, status in enumerate(["IGNORED", "REVIEW", "OPEN", "POSTED", "IGNORED", "REVIEW"], 3):
        db.add(BankStatementRow(
            statement_id=statement.id, book_id=book.id, seq=seq,
            tx_date=date(2026, 7, seq), tx_time="10:00:00", direction="IN",
            amount=Decimal("10"), balance=Decimal(900 + (seq - 2) * 10),
            summary=f"第{seq}笔", purpose="", counterparty_name="对方",
            counterparty_account="", extra={}, status=status, problems=[],
        ))
    statement.row_count = 8
    statement.closing_balance = Decimal("960")
    db.commit()
    return f"account:{book.id}:{account.id}"


@pytest.mark.parametrize("row_status", ["OPEN", "POSTED", "IGNORED", "REVIEW",
                                       ["OPEN", "REVIEW", "OPEN"]])
@pytest.mark.parametrize("order", ["asc", "desc"])
def test_筛选后多页不重不漏且保留全范围余额断点(bank, principal, row_status, order):
    baseline = call_tool("get_fund_line", principal, source_id=bank, order=order)
    statuses = {row_status} if isinstance(row_status, str) else set(row_status)
    expected = [row for row in baseline["rows"] if row["status"] in statuses]
    assert baseline["summary"]["transaction_count"] == 8
    assert baseline["issues"]  # 原夹具含真实余额断点，不能只验证空清单不变。
    actual = []
    for page in range(1, len(expected) + 2):
        result = call_tool("get_fund_line", principal, source_id=bank, row_status=row_status,
                           order=order, page=page, page_size=1)
        assert result["total"] == len(expected)
        assert result["page"] == page and result["page_size"] == 1
        assert result["summary"] == baseline["summary"]
        assert result["issues"] == baseline["issues"]
        actual.extend(result["rows"])
        if not result["rows"]:
            assert not any("没有已解析" in note for note in result["notes"])
    assert actual == expected  # 逐行比较余额、异常来源和所有原字段。
    assert len({row["id"] for row in actual}) == len(actual)


def test_日期范围与状态筛选分别生效(bank, principal):
    args = {"source_id": bank, "from_date": "2026-07-03", "to_date": "2026-07-06"}
    baseline = call_tool("get_fund_line", principal, **args)
    result = call_tool("get_fund_line", principal, row_status="OPEN", **args)
    assert baseline["summary"]["transaction_count"] == 4
    assert result["total"] == 1
    assert result["rows"] == [row for row in baseline["rows"] if row["status"] == "OPEN"]
    assert result["rows"][0]["tx_date"] == "2026-07-05"
    assert result["summary"] == baseline["summary"]
    assert result["issues"] == baseline["issues"]


def test_不传和显式空值保持原查询(bank, principal):
    before = call_tool("get_fund_line", principal, source_id=bank)
    after = call_tool("get_fund_line", principal, source_id=bank, row_status=None)
    assert after == before


def test_筛选为空不应声称没有银行流水(db, book, bank, principal):
    db.query(BankStatementRow).filter_by(book_id=book.id).update({"status": "OPEN"})
    db.commit()
    result = call_tool("get_fund_line", principal, source_id=bank, row_status="POSTED")
    assert result["rows"] == [] and result["total"] == 0
    assert result["summary"]["transaction_count"] == 8
    assert any("没有符合" in note and "状态" in note for note in result["notes"])
    assert not any("没有已解析" in note for note in result["notes"])


@pytest.mark.parametrize("invalid", ["", "ALL", "open", [], ["OPEN", ""], ["OPEN", 1],
                                      {}, 1, 1.5, True, [False]])
def test_非法状态返回明确参数错误(bank, principal, invalid):
    error = call_tool_expect_error("get_fund_line", principal, source_id=bank, row_status=invalid)
    assert error.code == "bad_request"
    assert "row_status" in error.message and "OPEN" in error.message


def test_先合并重复来源再按既有首来源状态筛选(db, book, principal, monkeypatch):
    monkeypatch.setattr(detail, "_shared_card_of_subject", lambda *args: None)
    account = _account(db, book)
    first = _statement(db, book, account)
    first.period_start, first.period_end = date(2026, 8, 1), date(2026, 8, 31)
    db.commit()
    second = _statement(db, book, account)
    for statement_id, statuses in [(second.id, ["OPEN", "REVIEW"]),
                                    (first.id, ["POSTED", "IGNORED"])]:
        rows = list(db.scalars(select(BankStatementRow).where(
            BankStatementRow.statement_id == statement_id).order_by(BankStatementRow.seq)))
        for row, status in zip(rows, statuses):
            row.status = status
    db.commit()
    args = {"source_id": f"account:{book.id}:{account.id}", "include_sources": True}
    baseline = call_tool("get_fund_line", principal, **args)
    assert baseline["total"] == 2 and baseline["summary"]["raw_row_count"] == 4
    result = call_tool("get_fund_line", principal, row_status=["OPEN", "OPEN"], **args)
    assert result["total"] == 1
    assert result["rows"] == [baseline["rows"][0]]
    assert result["rows"][0]["source_count"] == 2
    assert [source["status"] for source in result["rows"][0]["sources"]] == ["OPEN", "POSTED"]
    rejected = call_tool("get_fund_line", principal, row_status=["POSTED", "IGNORED"], **args)
    assert rejected["total"] == 0 and rejected["rows"] == []
    assert rejected["summary"] == baseline["summary"]
    assert rejected["issues"] == baseline["issues"]


@pytest.mark.parametrize("redirect", [False, True])
def test_共享卡直接查询与自动改道都拒绝过滤(db, book, principal, monkeypatch, redirect):
    calls = []
    account = _account(db, book)

    def cards(tc):
        calls.append("cards")
        return [{"id": 7, "name": "共享卡", "summary": {}, "members": [
            {"book_id": book.id, "subject_code": account.code}]}]

    # 不支持的筛选不应读取共享卡流水：真去读就打到 ``fund_line_of`` 上。
    monkeypatch.setattr(sharedcard, "cards_of", cards)
    monkeypatch.setattr(sharedcard, "fund_line_of",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该读卡流水")))
    source_id = f"account:{book.id}:{account.id}" if redirect else "shared_card:7"
    error = call_tool_expect_error("get_fund_line", principal, source_id=source_id, row_status="OPEN")
    assert error.code == "bad_request"
    assert "row_status" in error.message and "共享卡" in error.message
    assert calls == (["cards"] if redirect else [])


def test_状态筛选仍校验账套授权(db, book, plain_user):
    error = call_tool_expect_error("get_fund_line", make_principal(plain_user.id, plain_user.username),
                                   source_id=f"account:{book.id}:1", row_status="OPEN")
    assert error.code == "forbidden"


def test_状态筛选审计保留筛选条件():
    from app.mcp.audit import _safe_args

    assert _safe_args({"row_status": ["OPEN", "REVIEW"], "secret": "不记录"}) == {
        "row_status": ["OPEN", "REVIEW"]}


def test_状态输入契约只加可选参数且明确枚举():
    tools = asyncio.run(mcp_server.list_tools())
    schema = next(tool for tool in tools if tool.name == "get_fund_line").input_schema
    assert schema["required"] == ["source_id"]
    # **2026-12-05 第 2 轮加了两个可选参数**：format（json / tsv 紧凑表）
    # 与 fields（紧凑表裁剪列）—— 明细一多时靠 15 分钟就失效的临时链接
    # 给不了下游程序。两者都是可选的，required 仍是 source_id。
    assert set(schema["properties"]) == {
        "source_id", "from_date", "to_date", "month", "page", "page_size", "order",
        "row_status", "keyword", "direction", "min_amount", "max_amount",
        "include_sources", "format", "fields",
    }
    fmt_spec = schema["properties"]["format"]
    assert fmt_spec["default"] == "json"
    assert set(fmt_spec["enum"]) == {"json", "tsv"}
    assert "fields" in schema["properties"]
    spec = schema["properties"]["row_status"]
    assert spec["default"] is None
    enum_spec = next(branch for branch in spec["anyOf"] if branch.get("type") == "string")
    assert set(enum_spec["enum"]) == {"OPEN", "POSTED", "IGNORED", "REVIEW"}
    from app.mcp.schemas import FundLineResult, FundLineSummary

    assert "row_status" in FundLineResult.model_fields["total"].description
    assert "不随 row_status" in FundLineSummary.model_fields["transaction_count"].description
    validator = Draft202012Validator(spec)
    for value in (None, "OPEN", "POSTED", "IGNORED", "REVIEW", ["OPEN", "REVIEW"], ["OPEN", "OPEN"]):
        assert validator.is_valid(value), value
    for value in ("", "ALL", [], {}, 1, True, ["OPEN", "BAD"], [1]):
        assert not validator.is_valid(value), value
    text = next(tool for tool in tools if tool.name == "get_fund_line").description
    assert "row_status" in text and "get_shared_card_ledger_line" in text
    assert "共享卡对账工具" not in text and "候选匹配" not in text
    assert "row_status" in INSTRUCTIONS and "有效人工核对组" in INSTRUCTIONS


@pytest.mark.parametrize("status", ["POSTED", ["OPEN", "REVIEW", "OPEN"]])
def test_真实客户端可以筛选且汇总保持完整(token, bank, status):
    _, _, result = _run_client("http://testserver/api/mcp", token,
                               {"source_id": bank, "row_status": status, "page_size": 1},
                               tool_name="get_fund_line")
    assert not result.is_error, result.content
    body = result.structured_content
    expected = {status} if isinstance(status, str) else set(status)
    assert body["total"] == 2 * len(expected)
    assert len(body["rows"]) == 1 and body["rows"][0]["status"] in expected
    assert body["summary"]["transaction_count"] == 8
    assert body["summary"]["closing_balance"] == "960.00"


@pytest.mark.parametrize("invalid", ["", "BAD", [], {}, True, 1, ["OPEN", False]])
def test_真实客户端拒绝非法筛选(token, bank, invalid):
    _, _, result = _run_client("http://testserver/api/mcp", token,
                               {"source_id": bank, "row_status": invalid}, tool_name="get_fund_line")
    assert result.is_error
    assert "row_status" in result.content[0].text
