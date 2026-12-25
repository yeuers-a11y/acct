"""MCP v2 服务本体：工具/资源/Prompt 注册表、参数归一中间件与子应用工厂。

**这一层做四件事**：
1. 构造 ``AcctMCPServer`` 并注册全部工具模块、MCP Resources 与 Prompts；注册完与
   ``registry.TOOL_SPECS`` 对账，表里有而没注册（或反过来）直接报错；
2. ``list_tools`` 按账号能力与写入开关动态裁剪写工具（规则见 ``registry.hidden_tools``），
   剥离冗余 schema 噪音，紧凑格式下把说明里的出参字段名换成紧凑名；
3. ``call_tool`` 走 ``pipeline``：参数归一 → 执行 → 紧凑渲染（``batch_query`` 走同一套）；
4. 提供无状态 Streamable HTTP 子应用工厂（``build_app``），适配多 worker 多进程部署。
"""
from __future__ import annotations

import copy
import logging
from typing import Optional

from mcp.server.caching import CacheHint
from mcp.server.lowlevel.server import Server as LowlevelServer
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from app.core.config import mcp_allowed_host_list, settings

from app.mcp import pipeline, prompts, registry, resources, tools as mcp_tools
from app.mcp.asgi import MCP_INNER_PATH, MCP_PATH, build_mcp_asgi

log = logging.getLogger("cwq")

#: 连接说明的**全量**版本（全部工具可见时）。实际下发的是 :func:`render_instructions`
#: 按本次请求可见的工具裁出来的一份 —— 只读账号或写开关关着时，写工具在
#: ``tools/list`` 里是隐藏的，说明里再讲它们的用法就与清单对不上。
#: 完整口径/符号/格式手册按需读资源 ``cwq://guide/caliber``。
_HEAD_REST = "；另提供 `cwq://` 资源与 6 个场景 Prompt）。完整口径/符号/格式手册见资源 `cwq://guide/caliber`。"

_BODY_BEFORE_NOTES = """\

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
* 资金对账红线：银行侧与账面侧不能直接相减作错账结论（`comparison.closing_diff_book_minus_bank` 只是待查线索）；「银行有、账上没有」不等于漏记。"""

_NOTES_WITH_WRITE = '* 账套口径备忘：遇到 `accounting_notes` 必须遵循；仅经核实或用户确认的长期口径约定才可调 `update_book_notes` 维护（先读原值合并并传 `expected_previous`）。'
_NOTES_READONLY = "* 账套口径备忘：遇到 `accounting_notes` 必须遵循。"

_BODY_AFTER_NOTES = """\
* 先看 `coverage` 与 `notes[]`：`completeness=NONE` 时的 0 代表区间无业务，不是算错；未查到凭证不代表从未发生。
"""

_WRITE_PROPOSAL_LINES = {
    "propose_voucher_changes": '  - `propose_voucher_changes`（新增/改/删未记账凭证）一律生成待审提案（`status=PENDING` + `review_url`），人工复核确认后落库，保存的凭证默认为未锁定状态，且不触发实际付款；',
    "propose_accounting_changes": '  - `propose_accounting_changes`（记账/反记账/整理/结转/结账/科目维护/删凭证）由服务端密码策略决定当场执行（`status=APPLIED`, `executed_directly=true`）或生成待审提案（`PENDING` + `review_url`）；`get_change_proposal` 查状态与回执；',
}
_WRITE_IDEMPOTENCY_LINE = '  - 网络重试复用同一 `idempotency_key` 防重复落库；提案过期/失效/驳回后同键重试拿回的仍是那张死提案，重提必须换一把新键。若同一把键配了另一份内容不同的请求，服务端会自动按新内容换一把新键并新建提案（回执 `rekeyed_from` 与 `notes` 给出新键和旧提案状态），不要再用旧键重试。'

#: 直接落库的三个工具各自的一段（顺序即输出顺序）。
_DIRECT_WRITE_PARTS = {
    "modify_report": "`modify_report`（改前先调 `get_report_design` 并带 `expected_digests`；内置模板自动写时复制为本账套副本 `forked=true`）",
    "manage_shared_card_links": "`manage_shared_card_links(action=\"link\"|\"unlink\")`（写核对记录不动凭证，不等额须填 `note` 容缺原因）",
    "update_book_notes": "`update_book_notes`",
    "manage_invoice_voucher_links": "`manage_invoice_voucher_links(action=\"link\"|\"unlink\")`（把未入账发票关联到已有凭证或取消关联，不改凭证分录；只认本账套手工/导入凭证）",
}

_NO_WRITE_SECTION = "* 本连接只读：没有可用的写入工具。用户要改账时，请其到系统网页里操作。"

_REPLY = """\
## 回复纪律与格式

* 只答用户直接问的那一项：单值问题 1～2 句直给结论不画表；多期/多项/明细对比再画表。严禁附带未问款项、后台排查过程或内部字段名/ID。金额向用户转述时保留两位小数。
* 发票原件图片（`image_urls`）：原件文件直接给用户。只有用户明确提出打不开、格式不兼容、发不出来这类问题时，才转成对方能收的格式；用户没提这类问题时，按原件给即可 —— 不主动转换，也不向用户交代图片格式。
* 默认响应为面向 LLM 的紧凑结构化 JSON：顶层恒含 `tool`、`caliber`、`unit="元"`、`sign="借正贷负"`、`total`、`returned`、`truncated`（恒显式布尔值），以及预聚合 `summary`、可选 `notes` 与可直接调用的 `next[]`（`{tool, arguments, why}`，与 `batch_query` 的 `calls[]` 同构；`next[].tool` 为裸名，经 `batch_query` 直接传裸名，若客户端为本服务加了前缀如 `mcp__Finance__` 请按客户端工具名补齐）。全站字段语义与缺失方式统一：无内容/不适用的可选字段直接省略（不输出 `null`），业务数量与布尔属性恒显式给 `0`/`false`（不用缺键表达零或否）；金额统一为两位小数字符串（如 `"120.00"`），不使用 JSON 浮点数字。账套引用一律 `book:{id,name}`，期间范围用 `period.{from,to,current}`，日期范围用 `date_from`/`date_to`，行数组短键稳定（`vn` 凭证号、`dt` 日期、`pc` 期间、`sc`/`sn`/`sp` 科目编码/名称/全路径、`sm` 摘要、`dr` 方向 `D`/`C`、`amt` 金额字符串、`bal` 借正贷负余额字符串、`cp` 结构化对侧科目 `[{sc,sn?}]`）；多级科目全路径统一去重放在顶层 `subject_paths` 或首行 `sp`；明细类工具默认返回 20 条 + 全期 `summary`，`truncated=true` 时勿将预览当全量下结论。错误同样返回结构化 JSON（`error: {code, message, valid?, example?}`）。
"""


def render_instructions(hidden: frozenset[str] = frozenset()) -> str:
    """按本次可见的工具生成连接说明（``hidden`` = ``tools/list`` 藏起来的工具）。"""
    visible = [n for n in registry.TOOL_SPECS if n not in hidden]
    writes = sum(1 for n in visible if registry.TOOL_SPECS[n].writes)
    total = len(visible)
    head = (f"本服务是「财务记账系统」MCP v2 接口（{total} 工具：{total - writes} 只读 + "
            f"{writes} 写入{_HEAD_REST}")
    notes = _NOTES_WITH_WRITE if "update_book_notes" not in hidden else _NOTES_READONLY

    write_lines = ["## 写入与安全边界", ""]
    proposals = [line for name, line in _WRITE_PROPOSAL_LINES.items() if name not in hidden]
    if proposals:
        write_lines.append("* 改账：免验证的直接做，要验证的给人看：")
        write_lines.extend(proposals)
        write_lines.append(_WRITE_IDEMPOTENCY_LINE)
    direct = [part for name, part in _DIRECT_WRITE_PARTS.items() if name not in hidden]
    if direct:
        write_lines.append("* 直接落库（无二次审批）：" + "、".join(direct) + "。")
    if not proposals and not direct:
        write_lines.append(_NO_WRITE_SECTION)

    return "\n".join([
        head, _BODY_BEFORE_NOTES, notes, _BODY_AFTER_NOTES,
        *write_lines, "", _REPLY,
    ])


#: 全量版本（全部工具可见）。内省与测试用；线上按请求现算。
INSTRUCTIONS = render_instructions()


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
    registered = {t.name for t in server._tool_manager.list_tools()}
    if registered != set(registry.TOOL_SPECS):
        raise RuntimeError(
            "注册的工具与 app/mcp/registry.py 的 TOOL_SPECS 对不上："
            f"未注册 {sorted(set(registry.TOOL_SPECS) - registered)}，"
            f"未声明 {sorted(registered - set(registry.TOOL_SPECS))}")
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

    非 HTTP 上下文（例如单测直接调 ``mcp_server.list_tools()``）一律返回空集，
    保证内省与全量 schema 回归测试始终看到全部工具；其余规则见
    ``registry.hidden_tools``。
    """
    from app.mcp.asgi import current_request_capability

    cap = current_request_capability()
    if cap is None:
        return set()
    return registry.hidden_tools(
        readonly_account=bool(cap.get("is_readonly_all_books")), settings=settings)


class AcctMCPServer(MCPServer):
    """不对外发布 ``outputSchema``、动态裁剪写工具、统一参数别名归一与紧凑文本输出的 MCP v2 服务端。"""

    async def list_tools(self):
        hidden = frozenset(_hidden_write_tools())
        key = (hidden, pipeline.compact_enabled())
        cache = getattr(self, "_tools_list_cache", None)
        if cache is None:
            cache = {}
            self._tools_list_cache = cache
        cached = cache.get(key)
        if cached is not None:
            return cached
        tools = await super().list_tools()
        compact = pipeline.compact_enabled()
        visible = []
        for tool in tools:
            if hidden and tool.name in hidden:
                continue
            tool.output_schema = None
            if isinstance(tool.input_schema, dict):
                # **先深拷贝再裁剪。** SDK 构造 ``MCPTool`` 时只浅拷贝了顶层：
                # 嵌套的属性字典仍是工具注册表里 ``Tool.parameters`` 的同一批对象，
                # 原地裁剪会顺手改掉注册表（``allowed_arguments``、``batch_query``
                # 的校验都读它）。每个缓存键只做一次，代价可以忽略。
                tool.input_schema = copy.deepcopy(tool.input_schema)
                _strip_schema_titles(tool.input_schema)
            if compact and tool.description:
                # 说明是按出参模型字段名写的；默认发出去的是紧凑格式，名字跟着换
                # （与 notes 同一张表，见 ``compact._NOTE_FIELD_NAMES``）。
                from app.mcp.compact import rename_output_fields
                tool.description = rename_output_fields(tool.description, tool.name)
            visible.append(tool)
        cache[key] = visible
        return visible

    async def call_tool(self, name: str, arguments: dict, context=None):
        """协议入口：归一参数 → 执行 → 出口渲染（步骤见 ``app/mcp/pipeline.py``）。"""
        from mcp.server.mcpserver.exceptions import ToolError
        from pydantic import ValidationError

        from app.mcp.errors import McpBadRequest, McpError, _format_validation_error
        from app.mcp.tools.base import _output_model_of

        tool = self._tool_manager.get_tool(name)
        if tool is None:
            # 未知工具：交给 SDK 报它自己的协议错误。
            return await super().call_tool(name, arguments, context)

        output_model = _output_model_of(tool.fn)
        try:
            call_args = pipeline.normalize_arguments(tool, name, arguments)
        except McpError as err:
            return pipeline.finish(err.to_result(output_model), name=name,
                                   call_args=arguments if isinstance(arguments, dict) else None)

        with pipeline.compact_slot(name, call_args) as slot:
            try:
                result = await super().call_tool(name, call_args, context)
            except ToolError as exc:
                if not isinstance(exc.__cause__, ValidationError):
                    raise
                friendly = _format_validation_error(exc.__cause__)
                result = McpBadRequest(friendly).to_result(output_model)
        return pipeline.finish(result, name=name, call_args=call_args, slot=slot)


#: 列表类结果的缓存提示（MCP 2026-07-28，SEP-2549：``ttlMs`` / ``cacheScope``）。
#:
#: **一律 ``private``。** ``tools/list`` 与连接说明都按令牌裁剪（只读账号看不到
#: 写工具），同一个端点对不同令牌给的是不同的清单 —— 标 ``public`` 会让共享
#: 缓存把甲令牌的清单发给乙。
#:
#: **TTL 5 分钟。** 写开关与紧急总闸都是启动期配置（改了要重启），清单在进程
#: 生命周期内不变；客户端缓存过期前即使清单变了也无妨 —— 被关掉的写工具在
#: 调用时照样被拒（``registry.write_enabled`` 在调用处现读）。
#: ``resources/list`` / ``resources/read`` 是账套数据，保持 SDK 默认（立即过期）。
LIST_CACHE_TTL_MS = 300_000
CACHE_HINTS = {
    method: CacheHint(ttl_ms=LIST_CACHE_TTL_MS, scope="private")
    for method in ("tools/list", "prompts/list", "resources/templates/list", "server/discover")
}


class _PerRequestInstructionsServer(LowlevelServer):
    """``instructions`` 按本次请求可见的工具现算（``initialize`` 与 ``server/discover`` 都读它）。

    SDK 在每次握手/发现时读 ``server.instructions`` 现拼回执（流式 HTTP 不预存
    ``init_options``），所以把它做成属性就能按请求裁剪，不必改 SDK 的握手流程。
    非 HTTP 上下文（单测直调）没有请求能力，给全量版本。
    """

    @property
    def instructions(self) -> str:
        return render_instructions(frozenset(_hidden_write_tools()))

    @instructions.setter
    def instructions(self, value) -> None:  # SDK 构造时会赋一次，忽略即可
        pass


def _new_server() -> MCPServer:
    server = AcctMCPServer(
        name="cwq-accounting",
        version="2.0.0",
        instructions=INSTRUCTIONS,
        cache_hints=CACHE_HINTS,
    )
    server._lowlevel_server.__class__ = _PerRequestInstructionsServer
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
    "CACHE_HINTS", "INSTRUCTIONS", "MCP_INNER_PATH", "MCP_PATH", "build_app",
    "build_inner_app", "mcp_server", "register_tools", "render_instructions",
    "transport_security",
]
