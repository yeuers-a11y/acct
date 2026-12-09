"""写工具 ``operations`` 与 ``batch_query.calls`` 发布的强类型 schema（2026-12-09）。

运行时校验仍在领域层；这里钉三件事：

1. 发布的分支**从领域模型推出**，字段集合与模型逐一相等（加字段不会漏发）；
2. 现有合法载荷（含客户端把金额/编码转成数字的形态）**过得了**发布的 schema
   —— 否则做客户端校验的 agent 会先把合法调用拒掉；
3. 明显错的载荷（缺必填、多字段、动作名拼错）**过不了**。
"""
from __future__ import annotations

import asyncio
from typing import get_args

import jsonschema
import pytest

from app.accounting.mcp_actions import ActionOperation
from app.accounting.mcp_proposals import ProposalOperationIn
from app.mcp.op_schemas import VOUCHER_ACTION_FIELDS
from app.mcp.server import mcp_server


@pytest.fixture(scope="module")
def schemas() -> dict:
    tools = asyncio.run(mcp_server.list_tools())
    return {t.name: t.input_schema for t in tools}


def _items(schemas, tool: str, field: str) -> dict:
    return schemas[tool]["properties"][field]["items"]


def _valid(schema: dict, value) -> bool:
    try:
        jsonschema.validate(value, schema)
    except jsonschema.ValidationError:
        return False
    return True


# --------------------------------------------------------------------- 与模型同源

def test_账务动作分支与判别联合成员逐一对应(schemas):
    branches = _items(schemas, "propose_accounting_changes", "operations")["oneOf"]
    models = get_args(get_args(ActionOperation)[0])
    assert len(branches) == len(models)
    for branch, model in zip(branches, models):
        assert set(branch["properties"]) == set(model.model_fields), model.__name__
        assert branch["additionalProperties"] is False


def test_凭证动作分支字段覆盖模型且规则与领域校验一致(schemas):
    branches = _items(schemas, "propose_voucher_changes", "operations")["oneOf"]
    published = {b["properties"]["action"]["const"]: b for b in branches}
    assert set(published) == set(VOUCHER_ACTION_FIELDS)
    union = set().union(*(b["properties"] for b in branches))
    assert union == set(ProposalOperationIn.model_fields)

    sample = {"voucher_id": 1, "expected_version": "v1", "voucher_date": "2026-03-08",
              "entries": [{"subject_id": 1, "direction": "DEBIT", "amount": "1.00"}]}
    for action, (required, _optional) in VOUCHER_ACTION_FIELDS.items():
        ok = {"action": action, **{k: sample[k] for k in required}}
        ProposalOperationIn.model_validate(ok)          # 只给必填，领域层也收
        for missing in required:                        # 少任一必填，领域层也拒
            with pytest.raises(ValueError):
                ProposalOperationIn.model_validate(
                    {k: v for k, v in ok.items() if k != missing})


# --------------------------------------------------------------------- 合法载荷能过

def test_凭证提案合法载荷能过发布的schema(schemas):
    items = _items(schemas, "propose_voucher_changes", "operations")
    create = {
        "action": "create_voucher", "voucher_date": "2026-03-08", "remark": "提案测试",
        "entries": [
            {"subject_id": 11, "direction": "DEBIT", "amount": "1200.00", "summary": "3月房租"},
            {"subject_id": 12, "direction": "CREDIT", "amount": 1200, "summary": "付3月房租",
             "aux_ref": {"customer_id": 3}},
        ],
    }
    assert _valid(items, create)
    assert _valid(items, {"action": "delete_voucher", "voucher_id": 5, "expected_version": "abc"})
    assert _valid(items, {**create, "action": "update_voucher",
                          "voucher_id": 5, "expected_version": "abc"})


def test_账务动作合法载荷能过发布的schema(schemas):
    items = _items(schemas, "propose_accounting_changes", "operations")
    for op in (
        {"action": "create_subject", "year": 2026, "code": "9901", "name": "AI 新增科目",
         "category": "ASSET"},
        {"action": "create_subject", "year": 2026, "code": 9901, "name": "编码被转成数字",
         "category": "ASSET"},
        {"action": "post_vouchers", "voucher_ids": [1, 2]},
        {"action": "close_period", "period_code": "2026-03"},
        {"action": "organize_vouchers", "period_code": "2026-03", "strategy": "RENUM"},
    ):
        assert _valid(items, op), op


def test_batch_query调用项接受带前缀的工具名(schemas):
    items = _items(schemas, "batch_query", "calls")
    assert _valid(items, {"tool": "list_books"})
    assert _valid(items, {"id": "a", "tool": "mcp__Finance__ledger_balance",
                          "arguments": {"book": 30}})
    assert not _valid(items, {"arguments": {}}), "缺 tool 应当过不了"


# --------------------------------------------------------------------- 错的载荷过不了

@pytest.mark.parametrize("op", [
    {"action": "create_voucher", "voucher_date": "2026-03-08"},                 # 缺 entries
    {"action": "delete_voucher", "voucher_id": 5},                               # 缺 expected_version
    {"action": "delete_voucher", "voucher_id": 5, "expected_version": "v",
     "remark": "删除不能带备注"},                                                # 多字段
    {"action": "create_vouchers", "voucher_date": "2026-03-08",
     "entries": [{"subject_id": 1, "direction": "DEBIT", "amount": "1"}]},      # 动作名拼错
    {"action": "create_voucher", "voucher_date": "2026-03-08",
     "entries": [{"subject_id": 1, "direction": "借", "amount": "1"}]},         # 方向不是枚举
])
def test_凭证提案错误载荷过不了发布的schema(schemas, op):
    assert not _valid(_items(schemas, "propose_voucher_changes", "operations"), op)


def test_账务动作错误载荷过不了发布的schema(schemas):
    items = _items(schemas, "propose_accounting_changes", "operations")
    assert not _valid(items, {"action": "close_period"})                         # 缺 period_code
    assert not _valid(items, {"action": "post_vouchers", "voucher_ids": [1], "year": 2026})
    assert not _valid(items, {"action": "drop_table"})
