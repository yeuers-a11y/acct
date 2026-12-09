"""MCP v2 服务本体：工具/资源/Prompt 注册表、参数归一中间件与子应用工厂。

**这一层做四件事**：
1. 构造 ``AcctMCPServer`` 并注册全部 12 个领域工具模块（20 工具）、MCP Resources 与 Prompts；
2. ``list_tools`` 按账号能力与写入开关动态裁剪写工具，并剥离冗余 schema 噪音；
3. ``call_tool`` 入口先过 ``params.normalize_tool_arguments`` 做统一参数别名归一与友好纠偏，
   出口过 ``compact.apply_compact_response`` 做高可读紧凑文本渲染；
4. 提供无状态 Streamable HTTP 子应用工厂（``build_app``），适配 4 worker 多进程部署。
"""
from __future__ import annotations

import logging
from typing import Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from app.core.config import mcp_allowed_host_list, settings

from app.mcp import params, prompts, resources, tools as mcp_tools
from app.mcp.asgi import MCP_INNER_PATH, MCP_PATH, build_mcp_asgi

log = logging.getLogger("cwq")

#: 精简版连接说明（~5.8 KB，较 v1 缩减 >75%）。完整口径/符号/格式手册按需读资源 ``cwq://guide/caliber``。
INSTRUCTIONS = """\
本服务是「财务记账系统」MCP v2 接口（20 工具：15 只读 + 5 写入；另提供 `cwq://` 资源与 6 个场景 Prompt）。完整口径/符号/格式手册见资源 `cwq://guide/caliber`。

## 快速路由（按场景选工具）

* 模糊寻踪 / 不知哪本账或哪一年 / 查发票是否已记账或取发票原件图片 → `global_search`（跨全部活跃账套一次搜科目/凭证/流水/发票/资金源，发票返回 `recorded`/关联凭证与原件 `image_urls`，传 `scopes=["invoices"]` 可专查发票）。
* 摸清账套现状 → `list_books`（清单）→ `get_book_overview`（一站式拿齐当前期、结账进度、待转发票/未对账流水、报表模板、资金源与口径备忘 `accounting_notes`）。
* 查科目 / 凭证 / 余额 / 明细 → `find_subjects`（支持不传 `book` 跨账套 + `include_balance`）、`search_vouchers`（检索/分组/反查金额）、`ledger_balance`（科目余额表/逐月趋势，支持 `books` 跨账套）、`query_ledger_detail`（传 `subject_code`/`subject_id` 自动走单科目滚动流水账与共户拆户；传 `code_prefix`/`subject_ids` 自动走多科目月明细与父级小计）。
* 银行流水与双侧对账 → `get_fund_line`（普通 1002 账户与共享卡统一入口，`side="bank"|"book"|"both"`）、`get_shared_card_links`（人工核对组）。
* 收支分析与报表 → `income_expense_trend`、`render_report`（支持 `books` 跨账套；质量闸默认严格拦截，禁止绕过）、`get_report_design`。
* 效率基础设施 → `batch_query`（单轮批量执行 ≤8 条只读查询，单条错不拖垮整批）；结果过大溢出到 `artifact` 时直接调 `read_artifact(artifact_id=...)` 分页/过滤剩余行，不必让用户手工下载。
* 只读资源（MCP Resources）→ `cwq://guide/caliber`、`cwq://books`、`cwq://books/{book_id}/{overview|notes|periods|fund-sources}`、`cwq://artifacts/{artifact_id}`。

## 统一参数语法

* `book`：所有单账套工具统一用 `book`，直接接受账套 ID、账套名、公司名、别名或唯一关键字（无需先调 `list_books` 查 ID）；跨账套附加列表统一用 `books`（每项同样支持 ID 或名称）。
* 时间参数全站统一：`period` / `from_period`（`YYYY-MM`，`from_period="earliest"` 自动定位首期，notes 中以 `earliest→YYYY-MM` 标注）、`from_date` / `to_date`（`YYYY-MM-DD`）。
* 常见同义参数名（如 `book_id`、`period_code`、`month`、`date_from`、`source_id`、`limit`）由网关自动透明归一；已废弃口径参数（`include_unposted` / `posted` / `search_vouchers.status`）会直接报错提示省略。

## 核心财务口径（必守红线）

* 不区分已记账/未记账财务口径：本系统中 `POSTED`/`UNPOSTED` 仅表示凭证是否锁定，财务意义完全等价，所有查询均统一纳入全部凭证，回答用户财务问题时不要区分或提醒「含未记账凭证」。仅 `search_vouchers` 返回项保留 `status` 供改删前判断是否需先反记账解锁。
* 结转口径：`income_expense_trend`、`render_report` 损益列与 `query_ledger_detail(code_prefix=...)` 默认剔除结转；`ledger_balance` 与 `search_vouchers` 默认含结转，统计损益请传 `exclude_carry_forward=true`。
* 严禁跨账套合计：`books` 跨账套结果逐本独立列在 `books[]`，顶层仅属锚点账套，不要把各账套的行相加当集团数报出。
* 共户防误判：按铺位/房号/公共户建树的末级科目余额 ≠ 单户余额，查个人押金/欠款必须用 `query_ledger_detail(subject_code=..., from_period="earliest", keyword=人名)` 按摘要拆户核对。
* 资金对账红线：银行侧与账面侧不能直接相减作错账结论（`comparison.closing_diff_book_minus_bank` 只是待查线索）；「银行有、账上没有」不等于漏记。
* 账套口径备忘：遇到 `accounting_notes` 必须遵循；仅经核实或用户确认的长期口径约定才可调 `update_book_notes` 维护（先读原值合并并传 `expected_previous`）。
* 先看 `coverage` 与 `notes[]`：`completeness=NONE` 时的 0 代表区间无业务，不是算错；未查到凭证不代表从未发生。

## 写入与安全边界

* 改账：免验证的直接做，要验证的给人看：
  - `propose_voucher_changes`（新增/改/删未记账凭证）一律生成待审提案（`status=PENDING` + `review_url`），人工复核确认后落库，保存的凭证默认为未锁定状态，且不触发实际付款；
  - `propose_accounting_changes`（记账/反记账/整理/结转/结账/科目维护/删凭证）由服务端密码策略决定当场执行（`status=APPLIED`, `executed_directly=true`）或生成待审提案（`PENDING` + `review_url`）；`get_change_proposal` 查状态与回执；
  - 网络重试复用同一 `idempotency_key` 防重复落库；提案过期/失效/驳回后同键重试拿回的仍是那张死提案，重提必须换一把新键。
* 直接落库（无二次审批）：`modify_report`（改前先调 `get_report_design` 并带 `expected_digests`；内置模板自动写时复制为本账套副本 `forked=true`）、`manage_shared_card_links(action="link"|"unlink")`（写核对记录不动凭证，不等额须填 `note` 容缺原因）、`update_book_notes`。

## 回复纪律与格式

* 只答用户直接问的那一项：单值问题 1～2 句直给结论不画表；多期/多项/明细对比再画表。严禁附带未问款项、后台排查过程或内部字段名/ID。金额向用户转述时保留两位小数。
* 发票原件图片（`image_urls`）：原件文件直接给用户。只有**用户明确提出打不开、格式不兼容、发不出来**这类问题时，才转成对方能收的格式；用户没提这类问题时，按原件给即可 —— 不主动转换，也不向用户交代图片格式。
* 默认响应为面向 LLM 的紧凑结构化 JSON：顶层恒含 `tool`、`caliber`、`unit="元"`、`sign="借正贷负"`、`total`、`returned`、`truncated`（恒显式布尔值），以及预聚合 `summary`、可选 `notes` 与可直接调用的 `next[]`（`{tool, arguments, why}`，与 `batch_query` 的 `calls[]` 同构；`next[].tool` 为裸名，经 `batch_query` 直接传裸名，若客户端为本服务加了前缀如 `mcp__Finance__` 请按客户端工具名补齐）。全站字段语义与缺失方式统一：无内容/不适用的可选字段直接省略（不输出 `null`），业务度量与布尔属性恒显式给 `0`/`false`（不用缺键表达零或否）；账套引用一律 `book:{id,name}`，期间范围用 `period.{from,to,current}`，日期范围用 `date_from`/`date_to`，行数组短键稳定（`vn` 凭证号、`dt` 日期、`pc` 期间、`sc`/`sn`/`sp` 科目编码/名称/全路径、`sm` 摘要、`dr` 方向 `D`/`C`、`amt` 裸数字金额、`bal` 借正贷负余额、`cp` 结构化对侧科目 `[{sc,sn?}]`）；多级科目全路径统一去重放在顶层 `subject_paths` 或首行 `sp`；明细类工具默认返回 20 条 + 全期 `summary`，`truncated=true` 时勿将预览当全量下结论。错误同样返回结构化 JSON（`error: {code, message, valid?, example?}`）。
"""


def transport_security() -> Optional[TransportSecuritySettings]:
    """按配置给出传输层的安全设置（配了 ``MCP_ALLOWED_HOSTS`` 开启 DNS 重绑定防护）。"""
    hosts = mcp_allowed_host_list(settings.mcp_allowed_hosts)
    if not hosts:
        return TransportSecuritySettings(enable_dns_rebinding_protection=False)
    origins = []
    for host in hosts:
        base = host[:-2] if host.endswith(":*") else host
        origins.append(f"http://{base}")
        origins.append(f"https://{base}")
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=origins,
    )


def register_tools(server: MCPServer) -> None:
    """把全部 MCP v2 工具模块、Resources 与 Prompts 注册到服务上（幂等）。"""
    if getattr(server, "_cwq_tools_registered", False):
        return
    mcp_tools.register_all(server)
    resources.register(server)
    prompts.register(server)
    try:
        server._cwq_tools_registered = True
    except AttributeError:  # pragma: no cover - 防御
        pass


def _strip_schema_titles(schema: object) -> None:
    """递归移除 Pydantic JSON Schema 里冗余的 title、2 分支 anyOf[T, null] 与 default: null。"""
    if isinstance(schema, dict):
        schema.pop("title", None)
        props = schema.get("properties")
        if isinstance(props, dict):
            for prop in props.values():
                if isinstance(prop, dict):
                    _strip_schema_titles(prop)
        defs = schema.get("$defs")
        if isinstance(defs, dict):
            for entry in defs.values():
                if isinstance(entry, dict):
                    _strip_schema_titles(entry)
        for key in ("items", "additionalProperties"):
            if isinstance(schema.get(key), dict):
                _strip_schema_titles(schema[key])
        for key in ("anyOf", "oneOf", "allOf"):
            seq = schema.get(key)
            if isinstance(seq, list):
                for item in seq:
                    _strip_schema_titles(item)
        # 折叠 Pydantic 为 Optional[T] / Union[int, str, None] 生成的纯基础类型 anyOf，
        # 转为紧凑 JSON Schema 2020-12 联合类型 type: [...] 并去掉冗余 default: null。
        any_of = schema.get("anyOf")
        if isinstance(any_of, list) and len(any_of) >= 2:
            if all(
                isinstance(b, dict)
                and isinstance(b.get("type"), str)
                and set(b.keys()) == {"type"}
                for b in any_of
            ):
                schema.pop("anyOf", None)
                schema["type"] = [b["type"] for b in any_of]
                if "default" in schema and schema["default"] is None:
                    schema.pop("default", None)
            elif len(any_of) == 2:
                null_idx = next(
                    (i for i, b in enumerate(any_of)
                     if isinstance(b, dict) and b == {"type": "null"}),
                    None,
                )
                if null_idx is not None:
                    other = any_of[1 - null_idx]
                    if isinstance(other, dict) and isinstance(other.get("type"), (str, list)):
                        schema.pop("anyOf", None)
                        for k, v in other.items():
                            if k == "type":
                                base_types = [v] if isinstance(v, str) else list(v)
                                if "null" not in base_types:
                                    base_types.append("null")
                                schema["type"] = base_types
                            elif k not in schema:
                                schema[k] = v
                        if "default" in schema and schema["default"] is None:
                            schema.pop("default", None)


def _hidden_write_tools() -> set[str]:
    """根据当前 HTTP 请求的账号能力与写入开关，决定 ``tools/list`` 应隐藏的写工具集合。

    * 非 HTTP 上下文（例如单测直接调 ``mcp_server.list_tools()``）一律返回空集，
      保证内省与全量 schema 回归测试始终看到全部 20 个工具；
    * 全局只读查询账号（``is_readonly_all_books=True``）自动隐藏全部 5 个写工具；
    * ``settings.mcp_hide_disabled_tools=True`` 时按各写入开关与总闸隐藏未启用写工具。
    """
    from app.mcp.asgi import current_request_capability
    from app.mcp.audit import WRITE_TOOLS

    cap = current_request_capability()
    if cap is None:
        return set()
    if cap.get("is_readonly_all_books"):
        return set(WRITE_TOOLS)
    if not getattr(settings, "mcp_hide_disabled_tools", True):
        return set()
    if settings.mcp_proposals_kill_switch:
        return set(WRITE_TOOLS)
    hidden: set[str] = set()
    if not settings.mcp_write_proposals_enabled:
        hidden.add("propose_voucher_changes")
    if not settings.mcp_accounting_proposals_enabled:
        hidden.add("propose_accounting_changes")
    if not settings.mcp_report_writes_enabled:
        hidden.add("modify_report")
    if not settings.mcp_sharedcard_writes_enabled:
        hidden.add("manage_shared_card_links")
    return hidden


class AcctMCPServer(MCPServer):
    """不对外发布 ``outputSchema``、动态裁剪写工具、统一参数别名归一与紧凑文本输出的 MCP v2 服务端。"""

    async def list_tools(self):
        hidden = frozenset(_hidden_write_tools())
        cache = getattr(self, "_tools_list_cache", None)
        if cache is None:
            cache = {}
            self._tools_list_cache = cache
        cached = cache.get(hidden)
        if cached is not None:
            return cached
        tools = await super().list_tools()
        visible = []
        for tool in tools:
            if hidden and tool.name in hidden:
                continue
            tool.output_schema = None
            if isinstance(tool.input_schema, dict):
                _strip_schema_titles(tool.input_schema)
            visible.append(tool)
        cache[hidden] = visible
        return visible

    async def call_tool(self, name: str, arguments: dict, context=None):
        from mcp.server.mcpserver.exceptions import ToolError
        from pydantic import ValidationError

        from app.mcp.errors import McpBadRequest, _format_validation_error
        from app.mcp.tools.base import _output_model_of

        is_compact = getattr(settings, "mcp_response_format", "compact") == "compact"
        tool = self._tool_manager.get_tool(name)
        result = None
        call_args = arguments
        if tool is not None and isinstance(arguments, dict):
            props = (tool.parameters or {}).get("properties")
            if isinstance(props, dict):
                allowed = set(props.keys())
                call_args, err_hints = params.normalize_tool_arguments(name, arguments, allowed)
                if err_hints:
                    allowed_str = "、".join(sorted(allowed)) if allowed else "无"
                    msg = f"工具 {name} 不接受未知参数：{'、'.join(err_hints)}。允许的参数：{allowed_str}"
                    example = {k: v for k, v in call_args.items() if k in allowed}
                    detail: dict = {"allowed": sorted(allowed)}
                    if example:
                        detail["example"] = example
                    result = McpBadRequest(msg, detail=detail).to_result(_output_model_of(tool.fn))
                elif (
                    is_compact
                    and name in ("query_ledger_detail", "search_vouchers", "find_subjects", "get_fund_line")
                    and "page_size" in allowed
                    and "page_size" not in call_args
                ):
                    # 分层默认返回策略：未显式指定 page_size 时默认 20 条 + 全期 summary，避免上下文膨胀
                    call_args = {**call_args, "page_size": 20}

        pre_rendered: Optional[str] = None
        if result is None:
            slot = None
            slot_token = None
            if is_compact:
                from app.mcp.compact import bind_compact_slot
                slot, slot_token = bind_compact_slot(
                    tool_name=name,
                    call_args=call_args if isinstance(call_args, dict) else None,
                )
            try:
                result = await super().call_tool(name, call_args, context)
            except ToolError as exc:
                if isinstance(exc.__cause__, ValidationError):
                    friendly = _format_validation_error(exc.__cause__)
                    if tool is not None:
                        result = McpBadRequest(friendly).to_result(
                            _output_model_of(tool.fn))
                    else:
                        raise ToolError(friendly) from exc.__cause__
                else:
                    raise
            finally:
                if slot_token is not None:
                    from app.mcp.compact import reset_compact_slot
                    reset_compact_slot(slot_token)
            if slot is not None:
                pre_rendered = slot.get("text")

        if is_compact:
            from app.mcp.compact import apply_compact_response

            result = apply_compact_response(
                result,
                omit_structured=bool(getattr(settings, "mcp_compact_omit_structured", True)),
                pre_rendered=pre_rendered,
                tool_name=name,
                call_args=call_args if isinstance(call_args, dict) else None,
            )
        return result


def _new_server() -> MCPServer:
    server = AcctMCPServer(
        name="cwq-accounting",
        version="2.0.0",
        instructions=INSTRUCTIONS,
    )
    register_tools(server)
    return server


#: 供内省与测试用的实例（``list_tools()`` 之类）。业务请求走 lifespan 里现建的实例。
mcp_server: MCPServer = _new_server()


def build_inner_app(server: MCPServer) -> Starlette:
    """MCP 的子应用（Streamable HTTP + stateless，适配多 worker 部署）。"""
    return server.streamable_http_app(
        streamable_http_path=MCP_INNER_PATH,
        stateless_http=True,
        json_response=False,
        transport_security=transport_security(),
    )


def build_app(server: Optional[MCPServer] = None) -> tuple[MCPServer, object]:
    """返回 ``(服务实例, 可挂载的 ASGI 应用)``（每次调用新建实例）。"""
    server = server or _new_server()
    inner = build_inner_app(server)
    return server, build_mcp_asgi(inner)


__all__ = [
    "INSTRUCTIONS", "MCP_INNER_PATH", "MCP_PATH", "build_app",
    "build_inner_app", "mcp_server", "register_tools", "transport_security",
]
