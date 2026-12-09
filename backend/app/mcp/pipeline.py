"""一次工具调用在协议层要走的几步，**只写一份**。

顺序固定：

1. :func:`normalize_arguments` —— 同义参数归一（``book_id`` → ``book``……），
   未知参数与已移除的口径参数直接报错并给出改法；
2. :func:`validate_arguments` —— 按工具的入参模型校验，校验失败翻成中文提示
   （``AcctMCPServer.call_tool`` 这一步由 SDK 做，``batch_query`` 自己调）；
3. 执行工具（期间 :func:`compact_slot` 记下工具名、入参与账套名，供出口渲染）；
4. :func:`finish` —— 出口渲染成紧凑 JSON。

**为什么要收成一份。** 从前 ``batch_query`` 把 1、2、4 与「明细类默认 20 条」
各抄了一遍：入口改了归一规则、默认页长或渲染方式，批量子调用就悄悄变成另一种
行为。现在两处走的是同一组函数，默认页长写进了工具签名，不再需要任何一处注入。
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator, Optional

from pydantic import ValidationError

from app.core.config import settings

from app.mcp import params
from app.mcp.errors import McpBadRequest, _format_validation_error


def compact_enabled() -> bool:
    return getattr(settings, "mcp_response_format", "compact") == "compact"


def allowed_arguments(tool) -> set[str]:
    """工具发布出去的入参名（与 ``tools/list`` 的 ``inputSchema.properties`` 同一份）。"""
    props = (getattr(tool, "parameters", None) or {}).get("properties")
    return set(props) if isinstance(props, dict) else set()


def normalize_arguments(tool, name: str, arguments: Any) -> dict[str, Any]:
    """同义参数归一；有未知参数时抛 :class:`McpBadRequest`（带允许的参数与示例）。"""
    if not isinstance(arguments, dict):
        raise McpBadRequest("arguments 必须是对象字典")
    allowed = allowed_arguments(tool)
    call_args, hints = params.normalize_tool_arguments(name, arguments, allowed)
    if not hints:
        return call_args
    allowed_str = "、".join(sorted(allowed)) if allowed else "无"
    detail: dict[str, Any] = {"allowed": sorted(allowed)}
    example = {k: v for k, v in call_args.items() if k in allowed}
    if example:
        detail["example"] = example
    raise McpBadRequest(
        f"工具 {name} 不接受未知参数：{'、'.join(hints)}。允许的参数：{allowed_str}",
        detail=detail)


def validate_arguments(tool, arguments: dict[str, Any]) -> dict[str, Any]:
    """按工具入参模型校验并返回可直接 ``**`` 进工具函数的参数。

    与 SDK 的 ``Tool.run`` 同一套：先 ``pre_parse_json``（客户端把数组/对象
    序列化成字符串传进来时还原），再 ``arg_model`` 校验。只回调用方**显式给了**
    的键 —— 没给的交给函数签名的默认值，不能被模型的默认值覆盖成别的东西。
    """
    meta = getattr(tool, "fn_metadata", None)
    arg_model = getattr(meta, "arg_model", None)
    if arg_model is None:
        return dict(arguments)
    try:
        parsed = arg_model.model_validate(meta.pre_parse_json(arguments))
    except ValidationError as exc:
        raise McpBadRequest(_format_validation_error(exc)) from exc
    # ``model_dump_one_level`` 按别名出键（与 SDK 调工具时一致），子模型保持原样。
    dumped = parsed.model_dump_one_level()
    return {k: dumped[k] for k in arguments if k in dumped}


@contextmanager
def compact_slot(name: str, call_args: Optional[dict[str, Any]]) -> Iterator[Optional[dict]]:
    """在工具执行期间绑定渲染槽位（工具名、入参、解析到的账套名、预渲染文本）。

    不是紧凑格式时什么都不绑，``yield None``。
    """
    if not compact_enabled():
        yield None
        return
    from app.mcp.compact import bind_compact_slot, reset_compact_slot

    slot, token = bind_compact_slot(tool_name=name, call_args=call_args)
    try:
        yield slot
    finally:
        reset_compact_slot(token)


def finish(result: Any, *, name: str, call_args: Optional[dict[str, Any]],
           slot: Optional[dict] = None) -> Any:
    """出口：紧凑格式下把回执换成紧凑 JSON（溢出那一步已渲染过的直接复用）。"""
    if not compact_enabled():
        return result
    from app.mcp.compact import apply_compact_response

    return apply_compact_response(
        result,
        omit_structured=bool(getattr(settings, "mcp_compact_omit_structured", True)),
        pre_rendered=(slot or {}).get("text"),
        tool_name=name,
        call_args=call_args,
    )


__all__ = [
    "allowed_arguments", "compact_enabled", "compact_slot", "finish",
    "normalize_arguments", "validate_arguments",
]
