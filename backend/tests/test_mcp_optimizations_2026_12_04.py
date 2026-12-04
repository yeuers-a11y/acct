"""2026-12-04 审查发现的 MCP 返回体与下钻契约优化。"""
from __future__ import annotations

import inspect
import json

import pytest
from pydantic import BaseModel

from app.core.config import settings
from app.ledger.engine import LedgerEngine
from app.mcp import artifacts
from app.mcp.schemas import McpResult
from tests.mcp_helpers import call_tool, make_ctx, make_principal, tool_fn


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def test_group_scope_match_only只汇总命中分录(db, book, make_voucher, principal):
    make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )

    voucher_scope = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        subject_keyword="房屋租赁费", group_by="summary")
    assert voucher_scope["group_scope"] == "voucher"
    assert {g["key"] for g in voucher_scope["groups"]} == {"房租", "银行付款"}
    assert voucher_scope["group_totals"]["debit"] == "1000.00"
    assert voucher_scope["group_totals"]["credit"] == "1000.00"

    matched_scope = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        subject_keyword="房屋租赁费", group_by="summary",
        group_scope="match_only")
    assert matched_scope["group_scope"] == "match_only"
    assert [g["key"] for g in matched_scope["groups"]] == ["房租"]
    assert matched_scope["group_totals"] == {
        "vouchers": 1, "entries": 1,
        "debit": "1000.00", "credit": "0.00", "net": "1000.00",
    }


def test_match_only带出对侧科目汇总和完整性(db, book, make_voucher, principal):
    make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )

    out = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        subject_keyword="房屋租赁费", include_entries=True,
        entries_filter="match_only", include_counterparty=True)
    item = out["items"][0]
    assert item["entry_count"] == 2
    assert item["entries_returned"] == 1
    assert item["entries_complete"] is False
    assert item["counterparty_totals"] == [{
        "subject_id": item["counterparty_totals"][0]["subject_id"],
        "subject_code": "1002",
        "subject_path": "银行存款",
        "direction": "CREDIT",
        "amount": "1000.00",
        "entries": 1,
        "is_cash": True,
    }]
    assert item["total_debit"] == "1000.00"
    assert item["total_credit"] == "1000.00"


def test_global_search收敛动作原样重放条件且真的等价(db, book, make_voucher, principal):
    """收敛动作必须是 global_search 自己：翻译成 search_vouchers 会丢语义。

    守的是「按动作照做，命中集合与本次完全一致」—— 只断言参数里有某个字段
    是不够的。
    """
    hit = make_voucher(
        "2026-03-15",
        dr=[("560207", "12800.00", "房租")],
        cr=[("1002", "12800.00", "银行付款")],
        posted=True,
    )
    make_voucher(
        "2026-04-15",
        dr=[("560207", "900.00", "房租")],
        cr=[("1002", "900.00", "银行付款")],
        posted=True,
    )

    out = call_tool("global_search", principal, query="12800")
    assert out["voucher_total"] == 1
    scoped = [a for a in out["actions"] if a["tool"] == "global_search"]
    assert scoped, out["actions"]
    assert scoped[0]["arguments"]["book_id"] == book.id
    assert scoped[0]["arguments"]["year"] == 2026
    assert scoped[0]["arguments"]["query"] == "12800"

    replay = call_tool("global_search", principal, **scoped[0]["arguments"])
    assert replay["voucher_total"] == out["voucher_total"] == 1
    assert [v["voucher_id"] for v in replay["vouchers"]] == [hit.id]

    preview = [
        a for a in out["actions"]
        if a["arguments"].get("voucher_ids") == [hit.id]
    ]
    assert preview
    detail = call_tool("search_vouchers", principal, **preview[0]["arguments"])
    assert [i["voucher_id"] for i in detail["items"]] == [hit.id]
    assert detail["items"][0]["entries_complete"] is True

    for action in out["actions"]:
        parameters = inspect.signature(tool_fn(action["tool"])).parameters
        assert not (set(action["arguments"]) - set(parameters)), action


def test_global_search历史年度科目动作显式带期间(db, book, make_voucher, principal):
    make_voucher(
        "2026-03-15",
        dr=[("1002", "500.00", "收款")],
        cr=[("5001", "500.00", "收入")],
        posted=True,
    )
    out = call_tool(
        "global_search", principal, query="银行存款", scopes=["subjects"])
    balance = [a for a in out["actions"] if a["tool"] == "ledger_balance"]
    assert balance
    subject = out["subjects"][0]
    assert balance[0]["arguments"]["book_id"] == subject["book_id"]
    assert balance[0]["arguments"]["subject_ids"] == [subject["subject_id"]]
    # 该年度最后一期（账套把 2026 全年期间都建出来了），余额仍按 3 月那笔算。
    assert balance[0]["arguments"]["period_code"] == "2026-12"

    rows = call_tool("ledger_balance", principal, **balance[0]["arguments"])
    by_id = {r["subject_id"]: r for r in rows["rows"]}
    assert by_id[subject["subject_id"]]["closing"] == "500.00"


def test_find_subjects余额只算本页科目(db, book, monkeypatch, principal):
    calls = []
    original = LedgerEngine.compute

    def spy(self, subject_ids=None, up_to_ord=None, **kwargs):
        calls.append(list(subject_ids or []))
        return original(self, subject_ids, up_to_ord, **kwargs)

    monkeypatch.setattr(LedgerEngine, "compute", spy)
    out = call_tool(
        "find_subjects", principal, book_id=book.id,
        category="ASSET", page_size=1, include_balance=True)
    assert out["items"]
    assert calls == [[out["items"][0]["id"]]]


class _Child(BaseModel):
    n: int
    text: str


class _Parent(BaseModel):
    n: int
    children: list[_Child]


class _Nested(McpResult):
    items: list[_Parent] = []


def test_artifact预算覆盖嵌套列表并且真的落在阈值内(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 1800)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 20)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")
    result = _Nested(
        caliber="test",
        items=[_Parent(n=1, children=[
            _Child(n=i, text="分录" * 20) for i in range(400)
        ])],
    )

    out = artifacts.maybe_spill(result, ctx=make_ctx())

    assert out.artifact is not None
    assert len(out.items) == 1
    assert len(out.items[0].children) < 400
    assert any("children" in cut.field for cut in out.artifact.truncated)
    assert len(out.model_dump_json().encode("utf-8")) <= 1800

    saved = json.loads(
        artifacts.resolve(out.artifact.url.rsplit("/", 1)[-1]).read_text("utf-8"))
    assert len(saved["items"][0]["children"]) == 400


def test_简单维度聚合与方向过滤不受合并上限约束(db, book, make_voucher,
                                    principal, monkeypatch):
    """SQL 下推后，这两条路都不能再把整批凭证拉回内存。

    上限夹到 1 张：只要还在内存里合并，3 张命中就必然报错。
    """
    monkeypatch.setattr(settings, "mcp_max_merge_vouchers", 1)
    for day, amount in (("2026-03-01", "100.00"), ("2026-03-02", "200.00"),
                        ("2026-03-03", "300.00")):
        make_voucher(
            day,
            dr=[("560207", amount, "房租")],
            cr=[("1002", amount, "银行付款")],
            posted=True,
        )

    grouped = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        group_by="period")
    assert [g["key"] for g in grouped["groups"]] == ["2026-03"]
    assert grouped["group_totals"] == {
        "vouchers": 3, "entries": 6,
        "debit": "600.00", "credit": "600.00", "net": "0.00",
    }

    by_direction = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        direction="DEBIT", group_by="direction", group_scope="match_only")
    assert [g["key"] for g in by_direction["groups"]] == ["DEBIT"]
    assert by_direction["group_totals"]["debit"] == "600.00"
    assert by_direction["matched_entries"] == 3
    assert by_direction["total"] == 3


def test_红字与跨年分组口径不变(db, book, make_voucher, principal):
    """红字照减；跨年按期间分组只用命中的那两年。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    make_voucher(
        "2026-05-10",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )
    make_voucher(
        "2026-05-20",
        dr=[("560207", "-300.00", "冲销房租")],
        cr=[("1002", "-300.00", "退款")],
        posted=True,
    )
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    make_voucher(
        "2027-01-10",
        dr=[("560207", "500.00", "房租")],
        cr=[("1002", "500.00", "银行付款")],
        posted=True,
    )

    out = call_tool(
        "search_vouchers", principal, book_id=book.id, years=[2026, 2027],
        subject_keyword="房屋租赁费", group_by="period",
        group_scope="match_only")
    assert [g["key"] for g in out["groups"]] == ["2026-05", "2027-01"]
    by_period = {g["key"]: g for g in out["groups"]}
    assert by_period["2026-05"]["debit"] == "700.00"
    assert by_period["2026-05"]["credit"] == "0.00"
    assert by_period["2027-01"]["debit"] == "500.00"
    assert out["group_totals"]["net"] == "1200.00"


def test_voucher_ids仍受其它筛选约束(db, book, make_voucher, principal):
    """按 id 反查不是「无条件取回」：年度、状态、金额、科目照旧生效。"""
    in_scope = make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )
    draft = make_voucher(
        "2026-03-16",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=False,
    )
    ids = [in_scope.id, draft.id]

    only_posted = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        voucher_ids=ids, include_unposted=False)
    assert [i["voucher_id"] for i in only_posted["items"]] == [in_scope.id]

    too_small = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        voucher_ids=ids, min_amount="5000.00")
    assert too_small["total"] == 0

    other_year = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2025,
        voucher_ids=ids)
    assert other_year["total"] == 0


def test_artifact截断后分录完整性字段同步(tmp_path, monkeypatch, db, book,
                                make_voucher, principal):
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 2500)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 2)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")
    make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "房租"), ("560206", "50.00", "水电")],
        cr=[("1002", "1050.00", "银行付款")],
        posted=True,
    )

    out = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        include_entries=True)
    assert out["artifact"] is not None
    item = out["items"][0]
    assert item["entries_returned"] == len(item["entries"])
    assert item["entries_complete"] is (item["entries_returned"] == item["entry_count"])
    assert out["paging"]["truncated"] is True
