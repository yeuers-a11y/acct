"""写工具 ``operations`` 与 ``batch_query.calls`` 对外发布的**强类型** JSON Schema。

**为什么要有这一层。** 两个提案工具的 ``operations`` 在函数签名上是
``list[dict]`` —— 真正的校验在领域层（``accounting/mcp_proposals.py`` 的
``ProposalOperationIn``、``accounting/mcp_actions.py`` 的 ``ActionOperation``），
那里有归一（数字金额 → 两位小数字符串、``{"item": [...]}`` 拆包）和中文报错，
签名一改成模型这些就全绕过去了。但签名是 ``list[dict]`` 时，``tools/list`` 里
发出去的 items 只有 ``{"type": "object", "additionalProperties": true}``：
每个动作该带哪些字段全靠说明文字，agent 首次调用常常要撞一次报错才填对。

所以**运行时校验不动**，只把发布出去的 schema 换成按 ``action`` 分支的
``oneOf``。分支**从领域模型推出来**（不手抄字段表），
``tests/test_mcp_op_schemas.py`` 再钉住「分支字段 == 模型字段」与「现有用例
的合法载荷都过得了发布的 schema」，两边不会悄悄分叉。

写工具默认在 ``tools/list`` 里是隐藏的（见 ``registry.hidden_tools``），所以
这些 schema 不会给只读场景增加上下文。
"""
from __future__ import annotations

import copy
import logging
from typing import Any, get_args

log = logging.getLogger("cwq")

#: 领域模型接受、但 Pydantic 生成的 schema 只写了 ``string`` 的字段。
#: 客户端会把数字样字符串转成 JSON 数字（``"1002"`` → ``1002``、
#: ``"1200.00"`` → ``1200``），领域层都会归一回来；schema 写死 ``string`` 会让
#: 做客户端校验的 agent 自己先把合法调用拒掉。
_NUMERIC_OK = {
    "code": ["string", "integer"],
    "amount": ["string", "number"],
}


def _simplify(schema: Any) -> Any:
    """去 title、把 ``anyOf[X, null]`` 折成 X、去掉 ``default: null``，递归。"""
    if isinstance(schema, list):
        return [_simplify(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {k: _simplify(v) for k, v in schema.items() if k != "title"}
    any_of = out.get("anyOf")
    if isinstance(any_of, list):
        non_null = [b for b in any_of if b != {"type": "null"}]
        if len(non_null) == 1 and len(non_null) < len(any_of):
            out.pop("anyOf")
            out = {**non_null[0], **out}
    if "default" in out and out["default"] is None:
        out.pop("default")
    return out


def _inline_refs(schema: Any, defs: dict) -> Any:
    if isinstance(schema, list):
        return [_inline_refs(item, defs) for item in schema]
    if not isinstance(schema, dict):
        return schema
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        inlined = copy.deepcopy(defs[ref.split("/")[-1]])
        inlined.pop("description", None)  # 模型 docstring 是写给人看的
        return _inline_refs(inlined, defs)
    return {k: _inline_refs(v, defs) for k, v in schema.items() if k != "$defs"}


def _model_schema(model) -> dict:
    raw = model.model_json_schema(mode="validation")
    schema = _simplify(_inline_refs(raw, raw.get("$defs", {})))
    schema.pop("description", None)
    _apply_numeric_ok(schema)
    return schema


def _apply_numeric_ok(schema: Any) -> None:
    if isinstance(schema, list):
        for item in schema:
            _apply_numeric_ok(item)
        return
    if not isinstance(schema, dict):
        return
    props = schema.get("properties")
    if isinstance(props, dict):
        for name, prop in props.items():
            if name in _NUMERIC_OK and isinstance(prop, dict) and prop.get("type") == "string":
                prop["type"] = list(_NUMERIC_OK[name])
    for value in schema.values():
        if isinstance(value, (dict, list)):
            _apply_numeric_ok(value)


# --------------------------------------------------------------------- 凭证提案

#: 三种凭证动作各自**必填**与**允许**的字段 —— 与
#: ``ProposalOperationIn._check_action_shape`` 的规则一一对应（那里是运行时
#: 校验的唯一来源，这里只负责让 agent 一眼看清）。
VOUCHER_ACTION_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # action: (必填, 可选)
    "create_voucher": (("voucher_date", "entries"), ("remark",)),
    "update_voucher": (("voucher_id", "expected_version", "voucher_date", "entries"),
                       ("remark",)),
    "delete_voucher": (("voucher_id", "expected_version"), ()),
}


def voucher_operation_schema() -> dict:
    """``propose_voucher_changes.operations[]`` 的 ``oneOf`` 分支 schema。"""
    from app.accounting.mcp_proposals import ProposalOperationIn

    base = _model_schema(ProposalOperationIn)
    props = base["properties"]
    entries = props["entries"]
    entries["minItems"] = 1
    entries["maxItems"] = 500
    props["remark"]["description"] = "修改时不给就沿用原值；传空串才是清空"
    branches = []
    for action, (required, optional) in VOUCHER_ACTION_FIELDS.items():
        branch_props: dict[str, Any] = {"action": {"const": action}}
        for name in (*required, *optional):
            branch_props[name] = copy.deepcopy(props[name])
        branches.append({
            "type": "object",
            "properties": branch_props,
            "required": ["action", *required],
            "additionalProperties": False,
        })
    return {"oneOf": branches}


# --------------------------------------------------------------------- 账务动作

def accounting_operation_schema() -> dict:
    """``propose_accounting_changes.operations[]`` 的 ``oneOf`` 分支 schema。

    分支逐个取自 ``mcp_actions.ActionOperation`` 这个判别联合的成员模型。
    """
    from app.accounting.mcp_actions import ActionOperation

    union = get_args(ActionOperation)[0]
    branches = []
    for model in get_args(union):
        schema = _model_schema(model)
        action = schema["properties"]["action"]
        schema["properties"]["action"] = {"const": action["const"]}
        branches.append(schema)
    return {"oneOf": branches}


# --------------------------------------------------------------------- batch_query

def batch_call_schema() -> dict:
    """``batch_query.calls[]`` 的单项 schema。

    ``tool`` **不发 enum**：客户端常给工具名加前缀（如 ``mcp__Finance__ledger_balance``），
    服务端会剥掉前缀再查，enum 会让做客户端校验的 agent 把这类合法调用先拒掉。
    可调工具清单写在说明里。
    """
    from app.mcp.registry import BATCHABLE_TOOLS

    names = "/".join(sorted(BATCHABLE_TOOLS))
    return {
        "type": "object",
        "properties": {
            "id": {"type": ["string", "integer"], "description": "可选，回显在 results[].id"},
            "tool": {"type": "string", "description": f"只读工具名（裸名或带客户端前缀）：{names}"},
            "arguments": {"type": "object", "description": "该工具的入参，与直接调用时相同"},
        },
        "required": ["tool"],
    }


def items_override(factory):
    """给 ``Field(json_schema_extra=...)`` 用：把数组字段的 ``items`` 换成 ``factory()``。"""

    def _apply(schema: dict) -> None:
        try:
            schema["items"] = factory()
        except Exception:  # pragma: no cover - 领域层导入失败时退回宽松 schema
            # 与 ``tools/proposals.py::_proposal_api`` 延迟导入同一个考虑：领域层
            # 出问题只该影响提案入口（调用时报错），不能让整个 MCP 服务起不来。
            log.exception("生成 %s 的强类型 schema 失败，退回宽松 object", factory.__name__)

    return _apply


__all__ = [
    "VOUCHER_ACTION_FIELDS", "accounting_operation_schema", "batch_call_schema",
    "items_override", "voucher_operation_schema",
]
