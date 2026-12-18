"""MCP v2 基础设施超级工具：read_artifact（大结果切片读取）与 batch_query（单轮批量只读查询）。"""
from typing import Annotated, Any, Optional

from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import BaseModel, Field

from app.mcp import pipeline
from app.mcp.artifacts import read_artifact_slice
from app.mcp.compact import render_compact
from app.mcp.errors import McpBadRequest, to_mcp_error
from app.mcp.op_schemas import batch_call_schema, items_override
from app.mcp.registry import BATCHABLE_TOOLS, TOOL_SPECS
from app.mcp.schemas import ArtifactSliceResult, BatchQueryResult
from app.mcp.tools.base import (
    LooseText,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    shared_read_session,
)

MAX_BATCH_CALLS = 8

_DESC_READ_ARTIFACT = (
    "直接分页、按关键词过滤并按列裁剪读取已落盘的大结果文件（artifact），无需让用户手动下载 JSON，零数据库开销。"
    "传回包里的 artifact.id（JSON 格式下为 artifact.artifact_id，或 artifact.url 末段 32 位串）；省略 field 自动选主列表（items/rows/vouchers 等）；"
    "支持 keyword 空格多词 AND 筛选、fields 列投影与 offset/limit 翻页（每次最多 200 行）。"
    "严格校验归属权：仅允许读取当前令牌账号自己生成的产物。"
)

_DESC_BATCH_QUERY = (
    f"一次调用按顺序执行最多 {MAX_BATCH_CALLS} 条只读 MCP 查询，省掉多账套盘点、老板月报这类多轮工具往返。"
    "仅允许只读工具（写工具与嵌套 batch_query 一律拒绝），子调用与直接调用走同一套参数归一、校验与默认值，"
    "且错误隔离（单条失败不影响其余条）。"
    "传 calls=[{id?, tool, arguments}]，返回按顺序排列的 results[]（含 ok / summary / error_code）。"
)


@mcp_tool(name="read_artifact", description=_DESC_READ_ARTIFACT)
def read_artifact(
    ctx: Context,
    artifact_id: Annotated[str, Field(description="大结果文件 id（artifact.artifact_id 或 URL 末段 32 位串）")],
    field: Annotated[Optional[str], Field(description="要读取的列表字段名（如 items/rows/period_rows；不传自动选主列表）")] = None,
    offset: Annotated[int, Field(ge=0, description="起始行下标（从 0 起）")] = 0,
    limit: Annotated[int, Field(ge=1, le=200, description="本次返回行数（默认 50，上限 200）")] = 50,
    keyword: Annotated[LooseText, Field(description="按行内文本模糊过滤（空格多词 AND）")] = None,
    fields: Annotated[Optional[list[str]], Field(description="只保留指定列名（裁剪体积）")] = None,
) -> ArtifactSliceResult:
    tc = current_tool_context(ctx)
    owner_uid = tc.principal.user_id
    # 纯本地文件读取，提前归还数据库连接
    tc.release_db()
    data = read_artifact_slice(
        artifact_id,
        owner_user_id=owner_uid,
        field=field,
        offset=offset,
        limit=limit,
        keyword=keyword,
        fields=fields,
    )
    tc.count(data["returned"])
    notes: list[str] = []
    if data["has_more"]:
        nxt = data["offset"] + data["returned"]
        notes.append(f"还有更多行（共命中 {data['matched_total']} 行），继续读取请传 offset={nxt}。")
    return envelope(ArtifactSliceResult, caliber="artifact_slice", notes=notes, **data)


def _server_of(ctx: Context):
    """这次调用所在的服务实例（拿它的工具表）；单测直调时退回内省实例。"""
    try:
        return ctx.mcp_server
    except Exception:  # pragma: no cover - 非请求上下文
        from app.mcp.server import mcp_server
        return mcp_server


def _bare_tool_name(raw: str) -> str:
    """容忍客户端带服务前缀的工具名（``mcp__Finance__ledger_balance`` → ``ledger_balance``）。"""
    name = raw.strip()
    if name in TOOL_SPECS or "__" not in name:
        return name
    bare = name.rsplit("__", 1)[-1].strip()
    return bare if bare in TOOL_SPECS else name


def _failed(call_id: str, tool_name: str, code: str, message: str, *,
            detail: Optional[dict[str, Any]] = None,
            arguments: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """一条失败子调用的回执。

    ``error_detail`` / ``arguments`` 让批量里的失败与直接调用拿到**同样**的纠偏
    线索（候选账套、合法取值、改好参数的 ``next``）—— 否则 agent 只看到一句
    「匹配到多本账套」，还得再单独调一次才拿得到候选 id。
    """
    out: dict[str, Any] = {"id": call_id, "tool": tool_name, "ok": False, "error_code": code,
                           "error_message": message, "summary": None, "data": None}
    if detail:
        out["error_detail"] = {k: v for k, v in detail.items() if k != "exception"} or None
    if arguments:
        out["arguments"] = arguments
    return out


def _run_one(ctx: Context, server, idx: int, item: Any, include_raw: bool,
             request_id: str) -> dict[str, Any]:
    """执行一条子调用。任何失败都收成一条 ``ok=false`` 的结果，不往外抛。"""
    if not isinstance(item, dict):
        return _failed(str(idx + 1), "", "bad_request",
                       f"第 {idx + 1} 项必须是对象 {{tool, arguments}}")
    call_id = str(item.get("id") or (idx + 1))
    tool_name = _bare_tool_name(str(item.get("tool") or ""))
    if tool_name in TOOL_SPECS and tool_name not in BATCHABLE_TOOLS:
        return _failed(call_id, tool_name, "forbidden",
                       f"batch_query 仅允许调用只读查询工具，拒绝执行 {tool_name!r}")
    tool = server._tool_manager.get_tool(tool_name) if tool_name in BATCHABLE_TOOLS else None
    if tool is None:
        return _failed(call_id, tool_name, "bad_request",
                       f"未知只读工具 {tool_name!r}；可用：{', '.join(sorted(BATCHABLE_TOOLS))}")
    raw_args = item.get("arguments") if "arguments" in item else item.get("args")
    echo_args: Optional[dict[str, Any]] = raw_args if isinstance(raw_args, dict) else None
    try:
        call_args = pipeline.normalize_arguments(tool, tool_name, raw_args or {})
        echo_args = call_args if isinstance(call_args, dict) else echo_args
        kwargs = pipeline.validate_arguments(tool, call_args)
        with pipeline.compact_slot(tool_name, kwargs):
            sub_res = tool.fn(ctx=ctx, **kwargs)
            if isinstance(sub_res, CallToolResult) and sub_res.is_error:
                err = (sub_res.structured_content or {}).get("error") or {}
                return _failed(call_id, tool_name, err.get("code") or "error",
                               err.get("message") or (
                                   sub_res.content[0].text if sub_res.content else "调用失败"),
                               detail=err.get("detail") if isinstance(err.get("detail"), dict) else None,
                               arguments=echo_args)
            dumped = sub_res.model_dump(mode="json") if isinstance(sub_res, BaseModel) else (
                sub_res if isinstance(sub_res, dict) else {"value": sub_res})
            summary = render_compact(dumped, tool_name=tool_name, call_args=kwargs)
    except Exception as exc:
        err = to_mcp_error(exc, request_id=request_id)
        return _failed(call_id, tool_name, err.code, err.message,
                       detail=err.detail if isinstance(err.detail, dict) else None,
                       arguments=echo_args)
    return {"id": call_id, "tool": tool_name, "ok": True, "error_code": None,
            "error_message": None, "summary": summary,
            "data": dumped if include_raw else None}


@mcp_tool(name="batch_query", description=_DESC_BATCH_QUERY)
def batch_query(
    ctx: Context,
    calls: Annotated[list[dict[str, Any]], Field(
        min_length=1,
        max_length=MAX_BATCH_CALLS,
        description=f"要执行的只读调用列表（1~{MAX_BATCH_CALLS} 条）",
        json_schema_extra=items_override(batch_call_schema),
    )],
    include_raw: Annotated[bool, Field(
        description="是否在每项中附带原始结构化 data 字典（默认 false，仅返回高可读紧凑 summary 节省上下文）"
    )] = False,
) -> BatchQueryResult:
    tc = current_tool_context(ctx)
    if not isinstance(calls, list) or not calls:
        raise McpBadRequest(f"calls 必须是非空数组（1~{MAX_BATCH_CALLS} 条只读调用）")
    if len(calls) > MAX_BATCH_CALLS:
        raise McpBadRequest(f"batch_query 单次最多执行 {MAX_BATCH_CALLS} 条调用，本次收到 {len(calls)} 条")

    # 子调用**共用**外层这条只读会话（不嵌套占双连接，也不每条各开一条）：
    # 省掉每条的建连探测/BEGIN/SET/ROLLBACK，同一本账的授权、期间表等会话内
    # 记忆也在子调用之间沿用。失败的子调用会把它回滚，不拖累下一条。
    server = _server_of(ctx)
    with shared_read_session(tc.db):
        results = [_run_one(ctx, server, idx, item, include_raw, tc.request_id)
                   for idx, item in enumerate(calls)]
    succeeded = sum(1 for r in results if r["ok"])
    failed = len(results) - succeeded

    tc.count(len(results))
    notes = [f"批量执行 {len(results)} 条只读查询：成功 {succeeded}，失败 {failed}。"]
    return envelope(
        BatchQueryResult,
        caliber="batch_query",
        notes=notes,
        total=len(results),
        succeeded=succeeded,
        failed=failed,
        results=results,
    )


def register(server) -> None:
    add_readonly_tool(server, read_artifact, name="read_artifact", title="分页/过滤读取大结果文件")
    add_readonly_tool(server, batch_query, name="batch_query", title="批量只读查询")


__all__ = ["MAX_BATCH_CALLS", "batch_query", "read_artifact", "register"]
