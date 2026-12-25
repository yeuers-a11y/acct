"""MCP 基础设施：注册表、统一调用管道、字段名对齐、紧凑产物、库内限流。

每一组钉的是一个「从前写在好几处、现在只剩一处」的不变量：

* 工具种类与写入开关只在 ``registry.TOOL_SPECS`` 写一次，注解、审计、
  ``tools/list`` 隐藏、``batch_query`` 白名单都从它推出来；
* 协议入口与 ``batch_query`` 走同一个 ``pipeline``（归一、校验、默认值）；
* notes 与工具说明里的出参字段名按同一张表换成紧凑名，漏网的由严格模式抓；
* 落盘大结果与内联同一套词汇，``read_artifact`` 续读拿到的键与内联一致；
* 每小时调用计数在库里，多 worker 共用一份。
"""
from __future__ import annotations

import asyncio
import json
import re

import pytest

from app.core.config import settings
from app.core.db import SessionLocal
from app.mcp import auth as mcp_auth
from app.mcp import compact, pipeline, registry
from app.mcp.errors import McpBadRequest, McpRateLimited
from tests.mcp_helpers import make_ctx, make_principal


def _server():
    from app.mcp.server import mcp_server
    return mcp_server


def _tools() -> dict:
    return {t.name: t for t in asyncio.run(_server().list_tools())}


# --------------------------------------------------------------------- 注册表

def test_注册的工具与注册表一一对应():
    registered = {t.name for t in _server()._tool_manager.list_tools()}
    assert registered == set(registry.TOOL_SPECS)


def test_注解审计与写工具集合都从种类推出():
    tools = _tools()
    for name, spec in registry.TOOL_SPECS.items():
        ann = tools[name].annotations
        assert ann.read_only_hint is (spec.kind is registry.ToolKind.READ), name
        assert ann.destructive_hint is (
            spec.kind in (registry.ToolKind.ACCOUNTING, registry.ToolKind.WRITE)), name
        assert ann.idempotent_hint is (spec.kind is not registry.ToolKind.WRITE), name
        assert registry.audit_action(name) == {
            registry.ToolKind.READ: "mcp.read",
            registry.ToolKind.PROPOSAL: "mcp.propose",
            registry.ToolKind.ACCOUNTING: "mcp.propose",
            registry.ToolKind.WRITE: "mcp.write",
        }[spec.kind]
    from app.mcp import audit
    assert audit.WRITE_TOOLS == registry.WRITE_TOOLS
    assert registry.BATCHABLE_TOOLS.isdisjoint(registry.WRITE_TOOLS)
    assert "batch_query" not in registry.BATCHABLE_TOOLS


def test_注册入口与注册表种类不一致时直接报错():
    from app.mcp.tools import base, books

    class _Stub:
        def add_tool(self, *a, **k):  # pragma: no cover - 不该走到
            raise AssertionError("不该注册上去")

    with pytest.raises(ValueError, match="write"):
        base.add_readonly_tool(_Stub(), books.update_book_notes,
                               name="update_book_notes", title="x")
    with pytest.raises(KeyError, match="TOOL_SPECS"):
        base.add_readonly_tool(_Stub(), books.list_books, name="没登记的工具", title="x")


def test_服务说明里的工具数与注册表一致():
    from app.mcp.server import INSTRUCTIONS

    total = len(registry.TOOL_SPECS)
    writes = len(registry.WRITE_TOOLS)
    assert f"{total} 工具：{total - writes} 只读 + {writes} 写入" in INSTRUCTIONS


@pytest.mark.parametrize("readonly_account, kill, hide, flags, expected", [
    (True, False, True, {}, registry.WRITE_TOOLS),
    (False, True, True, {"mcp_report_writes_enabled": True}, registry.WRITE_TOOLS),
    (False, False, False, {}, frozenset()),
    (False, False, True, {"mcp_report_writes_enabled": False,
                          "mcp_sharedcard_writes_enabled": True,
                          "mcp_write_proposals_enabled": True,
                          "mcp_accounting_proposals_enabled": True},
     frozenset({"modify_report", "manage_invoice_voucher_links"})),
])
def test_写工具隐藏规则(monkeypatch, readonly_account, kill, hide, flags, expected):
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", kill)
    monkeypatch.setattr(settings, "mcp_hide_disabled_tools", hide)
    for key, value in flags.items():
        monkeypatch.setattr(settings, key, value)
    assert registry.hidden_tools(readonly_account=readonly_account,
                                 settings=settings) == set(expected)


# --------------------------------------------------------------------- 管道

def test_未知参数在入口就报错并给出允许的参数():
    tool = _server()._tool_manager.get_tool("list_books")
    with pytest.raises(McpBadRequest) as exc:
        pipeline.normalize_arguments(tool, "list_books", {"no_such_arg": 1})
    assert "no_such_arg" in exc.value.message
    assert "keyword" in exc.value.detail["allowed"]


def test_同义参数归一后再按入参模型校验():
    tool = _server()._tool_manager.get_tool("read_artifact")
    args = pipeline.normalize_arguments(tool, "read_artifact",
                                        {"artifact_id": "x" * 32, "page_size": 10})
    assert args == {"artifact_id": "x" * 32, "limit": 10}
    with pytest.raises(McpBadRequest, match="limit"):
        pipeline.validate_arguments(tool, {"artifact_id": "x" * 32, "limit": 999})


def test_明细类工具的默认页长写在签名里():
    tools = _tools()
    for name in ("query_ledger_detail", "search_vouchers", "find_subjects", "get_fund_line"):
        prop = tools[name].input_schema["properties"]["page_size"]
        assert prop.get("default") == 20, name
        assert "默认 20" in prop["description"], name


def test_batch_query_白名单来自注册表(db, admin_user):
    from app.mcp.tools.infra import batch_query

    ctx = make_ctx(make_principal(user_id=admin_user.id, username=admin_user.username))
    out = batch_query(ctx=ctx, calls=[
        {"tool": "update_book_notes", "arguments": {}},
        {"tool": "mcp__Finance__list_books", "arguments": {}},
        {"tool": "batch_query", "arguments": {}},
        {"tool": "list_books", "arguments": {"bogus": 1}},
    ])
    codes = [(r.tool, r.ok, r.error_code) for r in out.results]
    assert codes[0] == ("update_book_notes", False, "forbidden")
    assert codes[1] == ("list_books", True, None), "带服务前缀的工具名要认得"
    assert codes[2] == ("batch_query", False, "forbidden")
    assert codes[3][1] is False and codes[3][2] == "bad_request"


# --------------------------------------------------------------------- 字段名对齐

def test_字段名映射不会改写同名的入参或枚举值():
    tools = _tools()
    for tool_name, mapping in compact._NOTE_FIELD_NAMES.items():
        targets = list(tools) if tool_name == "*" else [tool_name]
        for name in targets:
            props = tools[name].input_schema.get("properties") or {}
            enums = {v for p in props.values() for v in (p.get("enum") or []) if isinstance(v, str)}
            for key in {**compact._NOTE_FIELD_NAMES["*"], **mapping}:
                assert key not in props and key not in enums, (name, key)


def test_notes里的出参字段名换成紧凑名_漏映射的会被抓到(monkeypatch):
    payload = {
        "caliber": "ledger", "book_id": 30, "period": "2026-11", "total": 1,
        "rows": [{"subject_id": 1, "code": "5001", "name": "收入", "side": "平",
                  "opening": "0.00", "closing": "0.00", "period_debit": "1.00",
                  "period_credit": "0.00", "ytd_debit": "1.00", "ytd_credit": "0.00"}],
        "notes": ["看本年累计用 ytd_debit / ytd_credit。"],
    }
    monkeypatch.setattr(compact, "NOTE_FIELD_ORPHANS", [])
    out = json.loads(compact.render_compact(payload, tool_name="ledger_balance"))
    assert out["notes"] == "看本年累计用 ytd_dr / ytd_cr。"
    assert compact.NOTE_FIELD_ORPHANS == []

    trimmed = {k: v for k, v in compact._NOTE_FIELD_NAMES["ledger_balance"].items()
               if k != "ytd_debit"}
    monkeypatch.setitem(compact._NOTE_FIELD_NAMES, "ledger_balance", trimmed)
    monkeypatch.setattr(compact, "_NOTE_PATTERN_CACHE", {})
    compact.render_compact(payload, tool_name="ledger_balance")
    assert [o[1] for o in compact.NOTE_FIELD_ORPHANS] == ["ytd_debit"]
    compact.NOTE_FIELD_ORPHANS.clear()


def test_紧凑格式下工具说明用紧凑字段名(monkeypatch):
    monkeypatch.setattr(settings, "mcp_response_format", "compact")
    desc = _tools()["search_vouchers"].description
    assert "rows[]" in desc and "items[]" not in desc
    assert "entries[].cash" in desc
    monkeypatch.setattr(settings, "mcp_response_format", "json")
    desc_json = _tools()["search_vouchers"].description
    assert "items[]" in desc_json and "counterparty_cash" in desc_json


def test_按工具名分派渲染_不再从caliber反推():
    payload = {"caliber": "navigation", "items": [{"id": 1, "name": "A", "company_name": "A"}],
               "total": 1}
    assert json.loads(compact.render_compact(payload, tool_name="list_books"))["tool"] == "list_books"
    assert json.loads(compact.render_compact(payload))["tool"] == "unknown"


# --------------------------------------------------------------------- 紧凑产物

def test_截断报告用紧凑路径():
    from app.mcp.artifacts import compact_list_cuts

    full = {"rows": [{"vn": 1, "entries": [{"a": 1}, {"a": 2}]}, {"vn": 2}],
            "next": [{"tool": "x"}], "subject_paths": [{"sc": "1"}]}
    preview = {"rows": [{"vn": 1, "entries": [{"a": 1}]}]}
    assert compact_list_cuts(full, preview) == [("rows", 1, 2), ("rows[0].entries", 1, 2)]


@pytest.fixture
def spill_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 2500)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 2)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")
    monkeypatch.setattr(settings, "mcp_response_format", "compact")
    monkeypatch.setattr(settings, "mcp_compact_omit_structured", True)
    return tmp_path


def _call(name: str, principal, **arguments) -> dict:
    """与协议入口同一条路：归一 → 校验 → 执行（带渲染槽位）→ 出口渲染。"""
    server = _server()
    tool = server._tool_manager.get_tool(name)
    args = pipeline.normalize_arguments(tool, name, arguments)
    kwargs = pipeline.validate_arguments(tool, args)
    with pipeline.compact_slot(name, kwargs) as slot:
        raw = tool.fn(ctx=make_ctx(principal), **kwargs)
        result = tool.fn_metadata.convert_result(raw)
    out = pipeline.finish(result, name=name, call_args=kwargs, slot=slot)
    return json.loads(out.content[0].text)


def test_落盘产物与内联同一套词汇(spill_env, db, book, admin_user, make_voucher):
    for n in range(40):
        make_voucher(f"2026-03-{n % 28 + 1:02d}", dr=[("1002", "100.00", f"收房租第{n}笔")],
                     cr=[("5001", "100.00", f"房租收入第{n}笔")])
    principal = make_principal(user_id=admin_user.id, username=admin_user.username)

    out = _call("search_vouchers", principal, book=book.id, year=2026, page_size=50)
    assert out["artifact"]["id"]
    cut_fields = {c["field"] for c in out["artifact"]["cuts"]}
    assert "rows" in cut_fields and "items" not in cut_fields
    assert "items" not in out["notes"], out["notes"]
    inline_keys = set(out["rows"][0])

    sliced = _call("read_artifact", principal, artifact_id=out["artifact"]["id"],
                   offset=5, limit=3)
    assert sliced["field"] == "rows"
    assert len(sliced["rows"]) == 3
    assert set(sliced["rows"][0]) <= inline_keys | {"sp"}, "续读的行与内联用同一套键"
    assert "vn" in sliced["rows"][0] and "voucher_no" not in sliced["rows"][0]


def test_续读切片补上首次出现在别处的科目路径(tmp_path, monkeypatch):
    from app.mcp import artifacts

    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    aid = "a" * 32
    (tmp_path / f"{aid}.json").write_text(json.dumps({"rows": [
        {"sc": "1002", "sp": "资产 › 银行存款", "amt": 1},
        {"sc": "1002", "amt": 2},
        {"sc": "5001", "sp": "损益 › 收入", "amt": 3},
    ]}), encoding="utf-8")
    data = artifacts.read_artifact_slice(aid, offset=1, limit=1)
    assert data["rows"] == [{"sc": "1002", "amt": 2}]
    assert data["subject_paths"] == {"1002": "资产 › 银行存款"}
    assert artifacts.read_artifact_slice(aid, offset=0, limit=1)["subject_paths"] is None


# --------------------------------------------------------------------- 限流

def test_限流计数在库里_两条会话共用一份(admin_user):
    mcp_auth.reset_rate_limits()
    with SessionLocal() as worker_a:
        mcp_auth.check_rate_limit(admin_user.id, limit=2, db=worker_a)
        worker_a.commit()
    with SessionLocal() as worker_b:
        mcp_auth.check_rate_limit(admin_user.id, limit=2, db=worker_b)
        worker_b.commit()
    with SessionLocal() as worker_a, pytest.raises(McpRateLimited):
        try:
            mcp_auth.check_rate_limit(admin_user.id, limit=2, db=worker_a)
        finally:
            worker_a.commit()
    mcp_auth.reset_rate_limits()


def test_新的一小时计数从一重来(admin_user, monkeypatch):
    from datetime import datetime, timezone

    mcp_auth.reset_rate_limits()
    monkeypatch.setattr(mcp_auth, "now_utc",
                        lambda: datetime(2026, 12, 8, 9, 59, tzinfo=timezone.utc))
    mcp_auth.check_rate_limit(admin_user.id, limit=1)
    with pytest.raises(McpRateLimited):
        mcp_auth.check_rate_limit(admin_user.id, limit=1)
    monkeypatch.setattr(mcp_auth, "now_utc",
                        lambda: datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc))
    mcp_auth.check_rate_limit(admin_user.id, limit=1)
    mcp_auth.reset_rate_limits()


def test_限流表是UNLOGGED(db):
    from sqlalchemy import text

    persistence = db.execute(text(
        "SELECT relpersistence FROM pg_class WHERE relname = 'mcp_rate_bucket'")).scalar_one()
    assert persistence == "u"


def test_计数行数不随调用次数增长(admin_user, db):
    from sqlalchemy import text

    mcp_auth.reset_rate_limits()
    for _ in range(5):
        mcp_auth.check_rate_limit(admin_user.id, limit=100)
    rows = db.execute(text("SELECT count(*) FROM mcp_rate_bucket")).scalar_one()
    assert rows == 1
    mcp_auth.reset_rate_limits()


def test_没有残留的caliber反推或正则改写表():
    src = open(compact.__file__, encoding="utf-8").read()
    assert not re.search(r"def _infer_tool_name|_NOTE_COMPACT_REWRITES|_DIR_NOTE_RE", src)
