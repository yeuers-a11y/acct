"""MCP v2 基础设施超级工具：read_artifact（大结果切片读取）与 batch_query（单轮批量只读查询）。"""
import inspect
from typing import Annotated, Any, Optional

from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import BaseModel, Field, ValidationError

from app.core.config import settings
from app.mcp.artifacts import read_artifact_slice
from app.mcp.audit import WRITE_TOOLS
from app.mcp.compact import bind_compact_slot, render_compact, reset_compact_slot
from app.mcp.errors import McpBadRequest, McpForbiddenError, _format_validation_error, to_mcp_error
from app.mcp.params import normalize_tool_arguments
from app.mcp.schemas import ArtifactSliceResult, BatchQueryResult
from app.mcp.tools.base import (
    LooseText,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
)

MAX_BATCH_CALLS = 8

_DESC_READ_ARTIFACT = (
    "直接分页、按关键词过滤并按列裁剪读取已落盘的大结果文件（artifact），无需让用户手动下载 JSON，零数据库开销。"
    "传 artifact.artifact_id（或 artifact.url 末段 32 位串）；省略 field 自动选主列表（items/rows/vouchers 等）；"
    "支持 keyword 空格多词 AND 筛选、fields 列投影与 offset/limit 翻页（每次最多 200 行）。"
    "严格校验归属权：仅允许读取当前令牌账号自己生成的产物。"
)

_DESC_BATCH_QUERY = (
    f"单轮并发/连续执行最多 {MAX_BATCH_CALLS} 条只读 MCP 查询，大幅消除多账套盘点、老板月报等多轮工具往返。"
    "仅允许只读工具（严禁写工具或嵌套 batch_query），每条子调用共享同一次鉴权与参数智能归一，"
    "且错误完全隔离（单条失败不影响其余条）。"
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


def _readonly_tool_registry() -> dict[str, Any]:
    """懒加载全部只读工具函数映射（排除写工具与 batch_query 自身防递归）。"""
    from app.mcp.tools import (
        analysis,
        balance,
        books,
        fund_line,
        ledger_detail,
        proposals,
        reports,
        search,
        sharedcard,
        subjects,
        vouchers,
    )

    candidates = (
        books.list_books,
        books.get_book_overview,
        subjects.find_subjects,
        search.global_search,
        vouchers.search_vouchers,
        balance.ledger_balance,
        ledger_detail.query_ledger_detail,
        fund_line.get_fund_line,
        sharedcard.get_shared_card_links,
        analysis.income_expense_trend,
        analysis.render_report,
        reports.get_report_design,
        proposals.get_change_proposal,
        read_artifact,
    )
    return {
        fn.__name__: fn
        for fn in candidates
        if fn.__name__ not in WRITE_TOOLS and fn.__name__ != "batch_query"
    }


@mcp_tool(name="batch_query", description=_DESC_BATCH_QUERY)
def batch_query(
    ctx: Context,
    calls: Annotated[list[dict[str, Any]], Field(
        min_length=1,
        max_length=MAX_BATCH_CALLS,
        description=f"要执行的只读调用列表（1~{MAX_BATCH_CALLS} 条）：每项 {{id?: str, tool: str, arguments?: dict}}",
    )],
    include_raw: Annotated[bool, Field(
        description="是否在每项中附带原始结构化 data 字典（默认 false，仅返回高可读紧凑 summary 节省上下文）"
    )] = False,
) -> BatchQueryResult:
    tc = current_tool_context(ctx)
    if not isinstance(calls, list) or not calls:
        raise McpBadRequest("calls 必须是非空数组（1~8 条只读调用）")
    if len(calls) > MAX_BATCH_CALLS:
        raise McpBadRequest(f"batch_query 单次最多执行 {MAX_BATCH_CALLS} 条调用，本次收到 {len(calls)} 条")

    # 释放外层只读连接，避免与子工具各自的 tool_context 嵌套占双连接
    tc.release_db()

    from app.mcp.server import mcp_server

    registry = _readonly_tool_registry()
    results: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0

    for idx, item in enumerate(calls):
        if not isinstance(item, dict):
            failed += 1
            results.append({
                "id": str(idx + 1),
                "tool": "",
                "ok": False,
                "error_code": "bad_request",
                "error_message": f"第 {idx + 1} 项必须是对象 {{tool, arguments}}",
                "summary": None,
                "data": None,
            })
            continue
        call_id = str(item.get("id") or (idx + 1))
        raw_tool_name = str(item.get("tool") or "").strip()
        tool_name = raw_tool_name
        # 容忍客户端带服务前缀的工具名（如 mcp__Finance__ledger_balance → ledger_balance），
        # 但写工具与 batch_query 自身无论是否带前缀一律严格拦截。
        if tool_name not in registry and tool_name not in WRITE_TOOLS and tool_name != "batch_query" and "__" in tool_name:
            bare_candidate = tool_name.rsplit("__", 1)[-1].strip()
            if bare_candidate in registry or bare_candidate in WRITE_TOOLS or bare_candidate == "batch_query":
                tool_name = bare_candidate
        raw_args = item.get("arguments") if "arguments" in item else item.get("args")
        if raw_args is None:
            raw_args = {}
        if not isinstance(raw_args, dict):
            failed += 1
            results.append({
                "id": call_id,
                "tool": tool_name,
                "ok": False,
                "error_code": "bad_request",
                "error_message": "arguments 必须是对象字典",
                "summary": None,
                "data": None,
            })
            continue

        if tool_name in WRITE_TOOLS or tool_name == "batch_query":
            failed += 1
            results.append({
                "id": call_id,
                "tool": tool_name,
                "ok": False,
                "error_code": "forbidden",
                "error_message": f"batch_query 仅允许调用只读查询工具，拒绝执行 {tool_name!r}",
                "summary": None,
                "data": None,
            })
            continue

        fn = registry.get(tool_name)
        if fn is None:
            failed += 1
            results.append({
                "id": call_id,
                "tool": tool_name,
                "ok": False,
                "error_code": "bad_request",
                "error_message": f"未知只读工具 {tool_name!r}；可用：{', '.join(sorted(registry))}",
                "summary": None,
                "data": None,
            })
            continue

        sig = inspect.signature(fn)
        allowed = {p for p in sig.parameters if p != "ctx"}
        norm_args, err_hints = normalize_tool_arguments(tool_name, raw_args, allowed)
        if err_hints:
            failed += 1
            results.append({
                "id": call_id,
                "tool": tool_name,
                "ok": False,
                "error_code": "bad_request",
                "error_message": f"未知或非法参数：{'、'.join(err_hints)}",
                "summary": None,
                "data": None,
            })
            continue

        # 与 AcctMCPServer.call_tool 保持一致：紧凑模式下明细/检索类工具未传 page_size 时默认 20 条
        if (
            getattr(settings, "mcp_response_format", "compact") == "compact"
            and tool_name in ("query_ledger_detail", "search_vouchers", "find_subjects", "get_fund_line")
            and "page_size" in allowed
            and "page_size" not in norm_args
        ):
            norm_args = {**norm_args, "page_size": 20}

        call_kwargs = norm_args
        tool_meta = mcp_server._tool_manager.get_tool(tool_name)
        arg_model = getattr(getattr(tool_meta, "fn_metadata", None), "arg_model", None)
        if arg_model is not None:
            try:
                parsed = arg_model.model_validate(norm_args)
            except ValidationError as exc:
                failed += 1
                results.append({
                    "id": call_id,
                    "tool": tool_name,
                    "ok": False,
                    "error_code": "bad_request",
                    "error_message": _format_validation_error(exc),
                    "summary": None,
                    "data": None,
                })
                continue
            call_kwargs = {
                k: getattr(parsed, k)
                for k in norm_args
                if k in type(parsed).model_fields
            }

        try:
            _, sub_slot_token = bind_compact_slot(tool_name=tool_name, call_args=call_kwargs)
            try:
                sub_res = fn(ctx=ctx, **call_kwargs)
                if isinstance(sub_res, CallToolResult) and sub_res.is_error:
                    err_payload = (sub_res.structured_content or {}).get("error") or {}
                    failed += 1
                    results.append({
                        "id": call_id,
                        "tool": tool_name,
                        "ok": False,
                        "error_code": err_payload.get("code") or "error",
                        "error_message": err_payload.get("message") or (
                            sub_res.content[0].text if sub_res.content else "调用失败"
                        ),
                        "summary": None,
                        "data": None,
                    })
                    continue
                dumped = sub_res.model_dump(mode="json") if isinstance(sub_res, BaseModel) else (
                    sub_res if isinstance(sub_res, dict) else {"value": sub_res}
                )
                sub_summary = render_compact(dumped, tool_name=tool_name, call_args=call_kwargs)
            finally:
                reset_compact_slot(sub_slot_token)
            succeeded += 1
            results.append({
                "id": call_id,
                "tool": tool_name,
                "ok": True,
                "error_code": None,
                "error_message": None,
                "summary": sub_summary,
                "data": dumped if include_raw else None,
            })
        except Exception as exc:
            err = to_mcp_error(exc, request_id=tc.request_id)
            failed += 1
            results.append({
                "id": call_id,
                "tool": tool_name,
                "ok": False,
                "error_code": err.code,
                "error_message": err.message,
                "summary": None,
                "data": None,
            })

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
