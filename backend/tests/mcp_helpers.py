"""MCP 工具的测试助手。

**为什么要有这一层。**
MCP 工具是**同步函数**，由 SDK 在工作线程里调用。测试要直接调它们，就得
自己拼出 SDK 注入的那两样东西：

1. 一个真的 ``Context``（SDK 按**类型标注**找它，不是按参数名）；
2. 挂在请求 scope 上的**主体**（鉴权中间件放进去的）。

拼错了会得到一个很有迷惑性的失败：``ctx`` 是 ``None``、或主体取不到，
于是每个用例都报「令牌无效」—— 而真正的问题在测试夹具里。

所以这里把拼装过程收成一处，测试只管调。
"""
from __future__ import annotations

from typing import Any, Optional

from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import BaseModel
from starlette.requests import Request

from app.mcp.asgi import PRINCIPAL_KEY
from app.mcp.auth import McpPrincipal


def make_principal(user_id: int = 1, username: str = "mcp_tester",
                   token_id: int = 1, token_name: str = "测试 agent") -> McpPrincipal:
    """造一个主体。"""
    return McpPrincipal(user_id=user_id, username=username,
                        token_id=token_id, token_name=token_name)


def make_ctx(principal: Optional[McpPrincipal] = None, *,
             request_id: str = "mcp-test-req") -> Context:
    """造一个真的 MCP ``Context``，其请求 scope 上挂着主体。"""
    scope: dict[str, Any] = {
        "type": "http",
        "method": "POST",
        "path": "/api/mcp",
        "raw_path": b"/api/mcp",
        "query_string": b"",
        "root_path": "",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 12345),
        "headers": [],
        "state": {},
    }
    scope["state"][PRINCIPAL_KEY] = principal
    scope["state"]["request_id"] = request_id
    request = Request(scope)
    return Context(request_context=ServerRequestContext(
        session=None,           # type: ignore[arg-type]
        lifespan_context=None,  # type: ignore[arg-type]
        protocol_version="2025-06-18",
        method="tools/call",
        request=request,
    ))


def tool_fn(name: str):
    """按名字取到已注册的工具函数。

    工具是模块级函数（``@mcp_tool`` 装饰过），装饰器保留了原函数的名字，
    所以可以直接按名字找。
    """
    from app.mcp.tools import TOOL_MODULES

    for module in TOOL_MODULES:
        fn = getattr(module, name, None)
        if fn is not None:
            return fn
    raise KeyError(f"没有名为 {name!r} 的工具")


def _normalize_call_args(name: str, fn, args: dict[str, Any]) -> dict[str, Any]:
    """与 ``AcctMCPServer.call_tool`` 对齐：统一走 ``normalize_tool_arguments`` 归一别名参数。"""
    import inspect
    from app.mcp.errors import McpBadRequest
    from app.mcp.params import normalize_tool_arguments

    sig = inspect.signature(fn)
    allowed = {k for k in sig.parameters if k != "ctx"}
    normalized, err_hints = normalize_tool_arguments(name, args, allowed)
    if err_hints:
        allowed_str = "、".join(sorted(allowed)) if allowed else "无"
        raise McpBadRequest(
            f"工具 {name} 不接受未知参数：{'、'.join(err_hints)}。允许的参数：{allowed_str}"
        )
    return normalized


def call_tool(name: str, principal: Optional[McpPrincipal] = None, **args):
    """调用一个工具，返回它的出参。

    **出参现在是一个 Pydantic 模型**（``app/mcp/schemas/``）—— 助手在这里
    把它摊成字典再返回，这样用例读起来还是 ``result["caliber"]``。

    出错时（工具返回了 ``is_error`` 的 ``CallToolResult``）**抛**
    ``McpToolFailure``，让用例里的断言读起来像普通异常而不是一堆字典取值。
    """
    from app.mcp.errors import McpBadRequest
    from app.mcp.tools.base import _output_model_of

    fn = tool_fn(name)
    ctx = make_ctx(principal)
    try:
        call_args = _normalize_call_args(name, fn, args)
    except McpBadRequest as exc:
        raise McpToolFailure(name, exc.to_result(_output_model_of(fn)))
    result = fn(ctx=ctx, **call_args)
    # **顺序要紧**：``CallToolResult`` 自己也是 Pydantic 模型，先判它。
    if isinstance(result, CallToolResult):
        if result.is_error:
            raise McpToolFailure(name, result)
        return result
    if isinstance(result, BaseModel):
        return result.model_dump()
    return result


class McpToolFailure(AssertionError):
    """工具返回了结构化错误。"""

    def __init__(self, tool: str, result: CallToolResult):
        payload = result.structured_content or {}
        # **原始回执**：用例要断言「结构体符合 outputSchema」「文本段里有
        # 原始异常」时需要它 —— 以前拿不到，只能看拼好的那一句。
        self.result = result
        self.tool = tool
        # 错误码在 ``error`` 里（``McpResult.error = {code, message, detail}``）。
        # 顶层**没有** ``code`` 字段 —— 那是旧形状，出错时回的是
        # ``{"code","message"}``，形状对不上工具自己声明的 outputSchema，
        # 客户端会抛协议错 -32602（见 app/mcp/errors.py 的说明）。
        error = payload.get("error") or {}
        self.code = error.get("code", "") or payload.get("code", "")
        self.message = error.get("message", "") or payload.get("message", "") \
            or (result.content[0].text if result.content else "")
        super().__init__(f"工具 {tool} 返回错误：[{self.code}] {self.message}")


def error_of(result: CallToolResult) -> dict:
    """取出结构化错误回执里的 ``error`` 段。

    **错误码与消息在 ``error`` 里**（``{code, message, detail}``），顶层
    **没有** ``code``/``message`` 字段 —— 那是旧形状，出错时回的是
    ``{"code","message"}``，四个必填字段全缺，形状对不上工具自己声明的
    ``outputSchema``，客户端会抛协议错 ``-32602``，真正的异常一个都露不出来
    （评估报告 P0-2）。

    用例要断言错误码/文案时走这里，别直接取顶层 —— 那样会把「回执形状」
    悄悄退回到旧契约上。
    """
    payload = result.structured_content or {}
    error = payload.get("error")
    assert error, f"回执里没有 error 段：{payload}"
    return error


def call_tool_expect_error(name: str, principal: Optional[McpPrincipal] = None,
                            **args) -> McpToolFailure:
    """调用一个工具并**期望**它返回结构化错误。"""
    from app.mcp.errors import McpBadRequest
    from app.mcp.tools.base import _output_model_of

    fn = tool_fn(name)
    ctx = make_ctx(principal)
    try:
        call_args = _normalize_call_args(name, fn, args)
    except McpBadRequest as exc:
        return McpToolFailure(name, exc.to_result(_output_model_of(fn)))
    result = fn(ctx=ctx, **call_args)
    assert isinstance(result, CallToolResult) and result.is_error, (
        f"工具 {name} 本应报错，却返回了 {result!r}")
    return McpToolFailure(name, result)


__all__ = [
    "McpToolFailure", "call_tool", "call_tool_expect_error", "error_of",
    "make_ctx", "make_principal", "tool_fn",
    "rows_of", "period_rows_of",
]

def _month_codes(from_code: str, to_code: str) -> list[str]:
    """闭区间期间的编码列表（2026-01 → 2026-03 = 三个）。"""
    y1, m1 = (int(x) for x in str(from_code).split("-"))
    y2, m2 = (int(x) for x in str(to_code).split("-"))
    out: list[str] = []
    while (y1, m1) <= (y2, m2):
        out.append(f"{y1:04d}-{m1:02d}")
        m1 += 1
        if m1 > 12:
            m1 = 1
            y1 += 1
    return out


def rows_of(out: dict, key: str = "rows") -> list:
    """把返回体里的行数组取出来 —— **压缩档位下也能用**。

    默认 ``compress=full`` 时，行在 ``rows_compressed.rows`` 里是**列式**
    （每列要么是标量、要么是长度=行数的数组）。这个函数把它还原成行数组，
    这样用例的断言写法不用跟着返回体形状变 —— 断言逐字不变。
    """
    rows = out.get(key)
    if rows:
        return rows
    block = out.get(f"{key}_compressed") or {}
    cols = block.get("rows") or {}
    if not cols:
        return []
    # **行数优先取 counts.row_count** —— 单行时所有列都折叠成标量，
    # 光看列长度会数出 0 行。
    count = (block.get("counts") or {}).get("row_count")
    if count is None:
        count = max((len(v) for v in cols.values() if isinstance(v, list)), default=0)
    if not count:
        count = 1
    return [
        {k: (v[i] if isinstance(v, list) else v) for k, v in cols.items()}
        for i in range(count)
    ]


def period_rows_of(out: dict, key: str = "period_rows") -> list:
    """把逐期行还原成行数组 —— 含压缩档位下被合并成段的零发生期。

    ``full`` 档会把连续的零发生期压成 ``zero_period_runs``（一行说完
    「这几个月没动」），这个函数把它展开回逐期行，让「逐期金额与单独查
    那一期逐字一致」这类断言仍能按行比对。
    """
    rows = out.get(key)
    if rows:
        return rows
    block = out.get(f"{key}_compressed") or {}
    cols = block.get("rows") or {}
    meta_by_sid = block.get("subject_meta") or {}
    count = (block.get("counts") or {}).get("row_count")
    if count is None:
        count = max((len(v) for v in cols.values() if isinstance(v, list)), default=0)
    rebuilt: list[dict] = []
    for i in range(count):
        row = {k: (v[i] if isinstance(v, list) else v) for k, v in cols.items()}
        meta = meta_by_sid.get(str(row.get("subject_id"))) or {}
        for key, value in meta.items():
            row.setdefault(key, value)
        rebuilt.append(row)
    for run in block.get("zero_period_runs") or []:
        meta = meta_by_sid.get(str(run.get("subject_id"))) or {}
        for code in _month_codes(run.get("from"), run.get("to")):
            row = {
                "period_code": code,
                "subject_id": run.get("subject_id"),
                "opening": run.get("opening"),
                "debit": "0.00",
                "credit": "0.00",
                "closing": run.get("closing"),
                "side": run.get("side"),
                "contains_carry_forward": False,
                "entries": 0,
                "zero_activity": True,
            }
            for key, value in meta.items():
                row.setdefault(key, value)
            rebuilt.append(row)
    return sorted(rebuilt, key=lambda r: (r.get("subject_id"),
                                          str(r.get("period_code"))))

