"""**通道层参数包装**的回归用例（2026-11-19 Codex 桌面版实测缺陷）。

**缺陷是什么。** 有的 MCP 客户端发送工具参数时，对 schema 里**没有类型约束
的嵌套属性**（``operations`` 声明成 ``list[dict]``，schema 只有
``additionalProperties: true``）统一再包一层 ``{"item": X}``；单元素数组还
会先被压成标量。于是：

* ``operations[].entries`` / ``voucher_ids`` / ``cells`` 到达服务端时是
  ``{"item": [...]}`` ⇒ pydantic 报 ``Input should be a valid list``，**整个
  写入口不可用**；
* ``operations[].style`` 更糟：它不报错，而是把 ``item`` 当成一个样式键
  **逐键合并进库**，写进去一个假的样式键。

**这一组钉的是「两种形状都收」**：正常数组，与被通道包过（含单元素被压成
标量）的形状。用例打的是 HTTP 层的 ``tools/call``，与真实客户端同一条路。
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import McpToken, Voucher

from tests.test_mcp_auth import issue
from tests.test_mcp_self_service import call_tool


# --------------------------------------------------------------------- 夹具

@pytest.fixture
def proposals_on(monkeypatch):
    """打开提案与账务动作的全局开关，并配一个可信的审核站点地址。"""
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://books.example.com")


@pytest.fixture
def proposal_token(client, auth, admin_user, proposals_on) -> str:
    return issue(client, auth, admin_user.id, name="包装兼容 agent")


@pytest.fixture
def accounting_token(client, auth, admin_user, proposals_on) -> str:
    """一枚开了账务动作能力的令牌（该能力位默认关，这里显式打开）。"""
    token = issue(client, auth, admin_user.id, name="账务包装 agent")
    with SessionLocal() as s:
        row = s.scalar(select(McpToken).where(McpToken.user_id == admin_user.id,
                                              McpToken.name == "账务包装 agent"))
        assert row is not None
        row.can_propose_accounting_changes = True
        s.commit()
    return token


def _voucher_body(book, subjects) -> dict:
    """一份最小的「新增一张未记账凭证」提案载荷（两条分录）。"""
    return {
        "book_id": book.id,
        "period_code": "2026-03",
        "idempotency_key": f"wrap-{uuid.uuid4().hex[:10]}",
        "reason": "测试：通道层参数包装兼容",
        "operations": [{
            "action": "create_voucher",
            "voucher_date": "2026-03-08",
            "entries": [
                {"subject_id": subjects["560207"].id, "direction": "DEBIT",
                 "amount": "1200.00", "summary": "3月房租"},
                {"subject_id": subjects["1002"].id, "direction": "CREDIT",
                 "amount": "1200.00", "summary": "付3月房租"},
            ],
        }],
    }


# --------------------------------------------------------------------- 用例

def test_分录数组被包成item也能提交提案(client, proposal_token, book, subjects):
    """``entries`` 被包成 ``{"item": [...]}`` ⇒ 照样按两条分录落提案。"""
    body = _voucher_body(book, subjects)
    body["operations"][0]["entries"] = {"item": body["operations"][0]["entries"]}

    status, payload = call_tool(client, proposal_token, "propose_voucher_changes",
                                body)
    assert status == 200, status
    assert payload.get("error") is None, payload
    assert payload["proposal"]["status"] == "PENDING", payload["proposal"]
    operations = payload["proposal"]["operations"]
    assert len(operations[0]["after"]["entries"]) == 2, operations[0]


def test_双层包装也能提交提案(client, proposal_token, book, subjects):
    """agent 照抄报错里回显的 ``{"item": ...}`` 写法 ⇒ 通道再包一层。

    服务端收到的是 ``{"item": {"item": [...]}}``，**要一直剥到底**，否则
    剩下的那层会被当成一条分录，报出「缺字段」这种与真实原因无关的错误。
    """
    body = _voucher_body(book, subjects)
    body["operations"][0]["entries"] = {
        "item": {"item": body["operations"][0]["entries"]}}

    status, payload = call_tool(client, proposal_token, "propose_voucher_changes",
                                body)
    assert status == 200, status
    assert payload.get("error") is None, payload
    assert len(payload["proposal"]["operations"][0]["after"]["entries"]) == 2


def test_单张凭证id被压成标量再包装也能直接记账(
        client, accounting_token, book, subjects, db, make_voucher):
    """单元素 ``voucher_ids`` 会先被压成标量再包一层（``{"item": "999999"}``）。

    这里用真实的凭证 id，断言动作**真的执行了**（凭证已记账），而不是只
    「没报错」。
    """
    voucher = make_voucher("2026-01-15", dr=[("1001", "10.00", "借")],
                           cr=[("1002", "10.00", "贷")])
    status, payload = call_tool(client, accounting_token,
                                "propose_accounting_changes", {
        "book_id": book.id,
        "idempotency_key": f"wrap-{uuid.uuid4().hex[:10]}",
        "reason": "测试：单元素数组被压成标量",
        "operations": [{"action": "post_vouchers",
                        "voucher_ids": {"item": str(voucher.id)}}],
    })
    assert status == 200, status
    assert payload.get("error") is None, payload
    assert payload["proposal"]["executed_directly"] is True, payload
    db.expire_all()
    assert db.get(Voucher, voucher.id).status == "POSTED"


# --------------------------------------------------------- 同一类：数字样文本

def test_科目编码被客户端转成数字也能精确查科目(client, proposal_token, book):
    """``exact_code="1002"`` 会被客户端转成 JSON 数字 1002。

    纯 ``str`` 的入参在这一步就被类型校验拒掉，而 agent 写的本来就是**合法
    编码**、无从改起 —— 与金额、幂等键（``LooseText`` / ``Union[str, int]``）
    同一个成因，所以走同一层归一。
    """
    status, payload = call_tool(client, proposal_token, "find_subjects", {
        "book_id": book.id, "year": 2026, "exact_code": 1002})
    assert status == 200, status
    assert payload.get("error") is None, payload
    codes = [r["code"] for r in payload["items"]]
    assert codes == ["1002"], payload["items"]


def test_科目编码前缀被转成数字也能按月取数(client, proposal_token, book):
    """``code_prefix="1002"`` 同样会被转成数字；它不该把整次取数打成类型错。"""
    status, payload = call_tool(client, proposal_token, "query_ledger_detail", {
        "book_id": book.id, "period_code": "2026-03", "code_prefix": 1002})
    assert status == 200, status
    assert payload.get("error") is None, payload


@pytest.mark.parametrize("subject_code", [1002, 1002.0, "1002"])
def test_单科目编码被网关转成数字也能查明细账(client, proposal_token, book, subject_code):
    """``query_ledger_detail(subject_code=1002 / 1002.0)`` 端到端正常返回单科目明细。"""
    status, payload = call_tool(client, proposal_token, "query_ledger_detail", {
        "book": book.id, "period": "2026-03", "subject_code": subject_code})
    assert status == 200, status
    assert payload.get("error") is None, payload
    assert payload["subject"]["code"] == "1002"


def test_编码参数传入布尔值依然严格拒绝(client, proposal_token, book):
    """防呆只放行数值形态文本，绝不把 ``True``/``False`` 静默转成字符串或整数。"""
    status, payload = call_tool(client, proposal_token, "query_ledger_detail", {
        "book": book.id, "period": "2026-03", "subject_code": True})
    assert status == 200, status
    assert payload.get("error") is not None, payload
    assert payload["error"]["code"] == "bad_request"


def test_多编码前缀数组兼容浮点与整数并拒绝布尔(client, proposal_token, book):
    """``ledger_balance.code_prefixes`` 与 ``LooseText`` 口径统一：收数字、拒布尔。"""
    status, payload = call_tool(client, proposal_token, "ledger_balance", {
        "book": book.id, "period": "2026-03", "code_prefixes": [1001, 1002.0]})
    assert status == 200, status
    assert payload.get("error") is None, payload

    status_bad, payload_bad = call_tool(client, proposal_token, "ledger_balance", {
        "book": book.id, "period": "2026-03", "code_prefixes": [True]})
    assert status_bad == 200, status_bad
    assert payload_bad.get("error") is not None, payload_bad
    assert payload_bad["error"]["code"] == "bad_request"


def test_对外JSON_Schema同步放行数字防止网关转发前拦截():
    """``tools/list`` 导出的 ``input_schema`` 必须与 ``LooseText`` 运行时一致。

    否则 MCP 网关把 ``subject_code="122114"`` 强转成整数 ``122114`` 后，
    会在转发前直接按 ``inputSchema`` 报错 ``got integer``，请求到不了后端的
    ``BeforeValidator(input_text)``。
    """
    import asyncio
    import jsonschema
    from app.mcp.server import mcp_server

    tools = {t.name: t for t in asyncio.run(mcp_server.list_tools())}

    expected_optional_loose = [
        ("global_search", "query"),
        ("global_search", "book_keyword"),
        ("list_books", "keyword"),
        ("find_subjects", "keyword"),
        ("find_subjects", "exact_code"),
        ("find_subjects", "code_prefix"),
        ("find_subjects", "path_prefix"),
        ("find_subjects", "parent_code"),
        ("search_vouchers", "subject_keyword"),
        ("search_vouchers", "keyword"),
        ("search_vouchers", "any_keyword"),
        ("ledger_balance", "keyword"),
        ("ledger_balance", "code_prefix"),
        ("query_ledger_detail", "subject_code"),
        ("query_ledger_detail", "code_prefix"),
        ("query_ledger_detail", "keyword"),
        ("get_fund_line", "subject_code"),
        ("get_fund_line", "keyword"),
        ("get_shared_card_links", "tx_id"),
        ("get_shared_card_links", "voucher_no"),
        ("manage_shared_card_links", "note"),
        ("read_artifact", "keyword"),
    ]
    for tool_name, field in expected_optional_loose:
        prop = tools[tool_name].input_schema["properties"][field]
        assert prop.get("type") == ["string", "number", "null"], (
            f"{tool_name}.{field} schema 未对齐 LooseText：{prop}"
        )

    for tool_name, field in (
        ("ledger_balance", "code_prefixes"),
        ("manage_shared_card_links", "tx_ids"),
    ):
        prop = tools[tool_name].input_schema["properties"][field]
        assert prop["items"].get("type") == ["string", "number"], (
            f"{tool_name}.{field}[] schema 未对齐 RequiredLooseText：{prop}"
        )

    # 模拟网关按 JSON Schema 2020-12 校验：整数/浮点/字符串通过，布尔被拒
    validator = jsonschema.Draft202012Validator(tools["query_ledger_detail"].input_schema)
    for ok_args in (
        {"book": 1, "subject_code": "122114"},
        {"book": 1, "subject_code": 122114},
        {"book": 1, "subject_code": 122114.0},
        {"book": 1, "code_prefix": 5602},
        {"book": 1, "keyword": 122114},
    ):
        validator.validate(ok_args)
    with pytest.raises(jsonschema.ValidationError):
        validator.validate({"book": 1, "subject_code": True})
