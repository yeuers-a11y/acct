"""MCP Resources 与 Resource Templates（``cwq://...``）。

将低频查阅的完整口径手册与高频读取的账套静态上下文暴露为标准 MCP 资源：
* 静态资源（``resources/list``）：
  - ``cwq://guide/caliber`` —— 完整财务口径、余额符号约定、输出格式与写入安全手册
  - ``cwq://books``         —— 当前账号可见账套紧凑清单
* 动态资源模板（``resources/templates/list``）：
  - ``cwq://books/{book_id}/overview``     —— 账套一站式总览（context + periods + fund_sources）
  - ``cwq://books/{book_id}/notes``        —— 账套长期口径备忘原文（Markdown）
  - ``cwq://books/{book_id}/periods``      —— 账套会计期间、结转与待处理清单
  - ``cwq://books/{book_id}/fund-sources`` —— 账套资金源清单（1002 普通账户 + 所属共享卡）
  - ``cwq://artifacts/{artifact_id}``      —— 溢出大结果文件原文（强校验当前用户归属）

**权限守卫**：所有读取业务数据的资源均从 ``current_request_capability()`` 取当前 HTTP
已鉴权主体 ``principal``，并走与工具完全一致的 ``resolve_book_ref`` / ``require_book_access``
与 artifact 归属校验；未鉴权上下文直接拒绝。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any, Optional

from app.core.config import settings
from app.core.db import SessionLocal
from app.mcp import artifacts
from app.mcp.asgi import current_request_capability
from app.mcp.audit import Timer, enqueue_read_audit, write_read_audit_sync
from app.mcp.auth import McpPrincipal, require_book_access
from app.mcp.compact import render_compact
from app.mcp.errors import McpAuthError, McpError
from app.mcp.params import resolve_book_ref
from app.mcp.tools.base import _apply_statement_timeout
from app.mcp.tools.books import (
    build_book_overview_payload,
    build_books_list_payload,
    build_fund_sources_section,
)

#: 完整会计口径、符号约定、输出格式与写入安全参考手册（从 ``INSTRUCTIONS`` 迁出，按需读取）。
CALIBER_GUIDE_MD = """\
# 财务记账系统 MCP 完整口径与格式参考手册

## 1. 统一财务口径

* **金额与币种**：单位为元，两位小数字符串（避免浮点误差），默认 `currency="CNY"`。负数为红字冲销。
* **不区分已记账 / 未记账财务口径**：本系统中 `POSTED`（已记账）/ `UNPOSTED`（未记账）仅表示凭证是否锁定（不可直接改删），财务意义完全等价。所有查询、余额、明细、趋势、报表与对账工具均统一纳入全部凭证；不再接受 `include_unposted` / `posted` / `search_vouchers.status` 筛选。回答用户财务问题时也不要区分或提醒「含未记账凭证」。仅 `search_vouchers` 返回项保留 `status` 用于改删前判断是否需先反记账解锁。
* **结转口径差异**：
  - 损益类报表与 `income_expense_trend` 默认排除损益结转凭证（报表口径）；
  - 余额类与 `ledger_balance` / `search_vouchers` 默认含结转（账簿口径），统计损益时请显式传 `exclude_carry_forward=true`；
  - `query_ledger_detail(code_prefix=...)` 默认 `exclude_carry_forward=true`（剔结转）；
  - 两者差额恰为结转凭证金额，返回体 `notes[]` 会写明差额，勿将口径差异说成错误。
* **跨年度科目表**：每个会计年度各自有一份科目表，同一编码在不同年度是不同 `subject_id`。跨年查询需显式指定 `year` 或 `all_years=true`，传错年度 `subject_id` 会直接报 `bad_request` 并指明归属年度。
* **「今年」**：指该账套当前在记会计年度，而非服务器日历年。
* **严禁跨账套合计**：跨账套（`books=[...]`）结果在 `books[]` 中逐本独立展示，顶层仅属锚点账套，禁止把各账套金额相加当集团合计数报出。

## 2. 付款判定与共户拆户

* **钱到底付出去没有**：`counterparty_cash=true` 表示对方科目为现金类（1001/1002/1012），即已发生资金收付（按整张凭证该科目分录合计）；对方为负债类（如 2202）表示仅计提未付；对方为损益类（内部抵消）或权益类（结转本年利润）只动账面不动钱。多借多贷复合凭证若标 `counterparty_cash_ambiguous=true`，请结合摘要确认。
* **共户明细科目防误判**：按铺位/房号/部门/公共户建树的末级科目可能混有新老租户或多名往来主体，末级科目余额 ≠ 单户余额。查具体某人押金或欠款时，调用 `query_ledger_detail(book=..., subject_code=..., from_period="earliest", keyword=人名, include_counterparty=true)` 核对全科目余额（`summary`）与该对象摘要净额（`filtered_summary` / `filtered_balance`）。
* **复合凭证**：大凭证优先传 `entries_filter="match_only"`，减少无关分录噪音。

## 3. 资金卡与银行/账面双侧对账

* 普通 1002 银行账户（`account:<book_id>:<subject_id>`）与跨账套共享卡（`shared_card:<card_id>`）均统一由 `get_fund_line` 查询，支持 `side="bank"`（银行流水）/ `"book"`（账面分录）/ `"both"`（双侧并排对照）。
* **对账三条口径红线**：
  1. **两侧不能直接相减作错账结论**：`comparison.closing_diff_book_minus_bank` 只是待查线索（账面登记科目可能包含现金等非本卡业务，两侧区间与口径不同）。
  2. **银行有、账上没有 ≠ 漏记**：可能记在登记范围之外的科目，或非业务支出。
  3. **已关联状态**：资金行 `status=POSTED` 表示已关联凭证；`reconciled=true` 表示进入有效人工核对组，非余额相等标志；`OPEN` 或 `reconciled=false` 不证明未制证。
* **人工核对组写操作**：`manage_shared_card_links(action="link"|"unlink")` 当场落库、不改凭证；两侧不等额时须写明 `note` 容缺原因；`unlink` 撤销整组并释放流水与分录回待核对。

## 4. 写入、审批与安全边界

* **`propose_voucher_changes`（新增/改/删未记账凭证）**：生成待人工复核提案（`status=PENDING` + `review_url`），须用户在前端核验密码确认才落库；确认后凭证默认未锁定状态，且不会触发任何实际资金付款。
* **`propose_accounting_changes`（记账/反记账/整理/结转/结账/科目维护/删凭证）**：由服务端密码策略决定当场执行（`status=APPLIED`, `executed_directly=true`）还是生成待审提案（`status=PENDING`, `review_url`）。拿到 `executed_directly=true` 直接告知已执行；拿到 `PENDING` 明确告知业务数据未改动并给 `review_url`。
* **幂等键（`idempotency_key`）**：网络重试复用同一键防重复落库；若提案已过期/失效/驳回，同键重试仍返回死提案，重新提交必须换一把新键。
* **`modify_report`**：直接落库无二次审批；改前先读 `get_report_design` 获取行/列号与 `structure_digest`（填入 `expected_digests` 防并发覆盖）；内置模板首次修改会自动写时复制为账套副本（`forked=true`）。
* **`update_book_notes`**：直接更新账套长期口径备忘（≤1000 字），不动账务数据；先读原值合并后写回并传 `expected_previous`。

## 5. `coverage` 与大结果 `artifact`

* 凡取凭证金额的工具均返回 `coverage`：`vouchers`（区间总张数）、`periods_with_data / periods_total`、`completeness`（`FULL` 或 `NONE`）。`completeness=NONE` 时的 0 表示该区间无业务，不是算错。
* 返回体过大时服务端自动落盘完整结果并内联预览，同时在 `artifact` 与末尾 `[truncated]` 给出 `artifact_id` 与下载链接。**优先调用 `read_artifact(artifact_id=..., offset=..., limit=..., keyword=..., fields=...)` 分页或筛选剩余行**，无需让用户手工下载；向用户转述时切勿将预览当全量下结论。

## 6. 紧凑 JSON 响应格式与取值域对照

* 默认响应为面向 LLM 消费的紧凑结构化 JSON（单行无多余空白），所有接口统一含顶层元信息：`tool`、`caliber`、`book`（`{id, name}`）、`period`（期间用 `from`/`to`/`current`，日期用 `date_from`/`date_to`）、`unit="元"`、`sign="借正贷负"`、`summary`、`total`、`returned`、`truncated`（恒显式布尔值），以及可选 `subject_paths`（多级科目全路径去重映射）、`notes`（自然语言提醒，提及的字段名与实际响应键名严格对齐）与 `next`（最多 3 条可直接执行的 `{tool, arguments, why}`）。
* **缺失方式全局统一**：无内容或不适用的可选字段直接省略该键（全站绝不输出 `null`）；业务度量（如 `hit_dr`/`hit_cr`/`open`/`p_dr`/`p_cr`/`debit`/`credit`）与业务布尔属性（如 `cash`/`ambig`/`leaf`/`cf`/`rec`/`entries_complete`/`has_vouchers`）恒显式输出 `0`/`false`，不用缺键表达「零」或「否」。
* `next[].tool` 为本服务裸工具名（如 `query_ledger_detail`），`next[].arguments` 与 `batch_query` 的 `calls[].arguments` 同名同构、可直接复用于批量调用；`from_period="earliest"` 默认查至账套当前在记期，不与 `period` 无意义并列（仅历史停用科目或分段查询才显式限定 `period`）；若客户端为本服务工具加了服务前缀（如 `mcp__Finance__`），直调时请按客户端实际工具名补齐前缀。
* 明细类工具（`query_ledger_detail` / `search_vouchers` / `find_subjects` / `get_fund_line`）未传 `page_size` 时默认返回 20 条 + 全期 `summary`（在 `batch_query` 子调用中同样生效），避免上下文爆炸；`get_book_overview` 历史期间超 20 期时自动保留近期与未结账期间并在 `next` 中给出按年展开调用。
* 自由多行文本（`accounting_notes`、`previous_notes`、`table`）作为原生 JSON 字符串 100% 无损往返。

### 常用行字段短键表

| 短键 | 含义 | 说明 |
|---|---|---|
| `book` | 账套引用 | 全站统一 `{id, name}`（不再混用 `book_id` / `book_name`） |
| `vid` / `vn` | 凭证 id / 凭证号 | 如 `记0030` |
| `dt` / `pc` | 日期 / 会计期间 | `YYYY-MM-DD` / `YYYY-MM`；区间起止统一为期间 `from`/`to`、日期 `date_from`/`date_to` |
| `sid` / `sc` / `sn` | 科目 id / 编码 / 名称 | 顶层 `subject` 与明细行一律统一短键 |
| `sp` / `subject_paths` | 科目全路径 | 多级全路径按科目去重：凭证明细/对侧科目统一提升到顶层 `subject_paths[sc]`，余额/科目表仅首次出现输出 `sp` |
| `sm` | 摘要 | 原文 |
| `dr` | 方向 | `D`（借）/ `C`（贷）；银行侧为 `IN` / `OUT` |
| `amt` | 金额 | 两位小数字符串（无 `¥`、无千分位），红字冲销为负 |
| `bal` / `fbal` | 余额 / 拆户余额 | **全站统一借正贷负**（裸 JSON 数字）；`summary` 同时给 `closing`、`closing_abs` 与 `side` |
| `cp` / `cash` / `ambig` | 对侧科目 / 触及资金 / 复合凭证歧义 | `cp` 为结构化数组 `[{sc, sn?}]`（首现带 `sn`，后续同码仅给 `sc`，全路径见 `subject_paths`） |

### 余额类字段符号约定

* 紧凑 JSON 出口中，**所有工具的余额字段（`bal`、`open`、`closing`、`book_closing`）均统一为「借正贷负」两位小数字符串**，并与 `side`（`借`/`贷`/`平`）一致；`summary` 同时给 `closing`（带符号）、`closing_abs`（绝对值）与 `side`，彻底消除不同工具间符号口径混用。金额不输出 JSON 浮点数。
* 底层 `artifact` 完整 JSON 文件与内部 Pydantic 模型保持两位小数字符串（`currency="CNY"`）。

向用户转述金额时按两位小数呈现。
"""


@dataclass
class _ResourceToolContext:
    """供资源读取复用 ``books.py`` 构造器的最小上下文（无 HTTP request 依赖）。"""

    db: Any
    principal: McpPrincipal
    request: Any = None


def _require_principal() -> McpPrincipal:
    cap = current_request_capability()
    principal = cap.get("principal") if isinstance(cap, dict) else None
    if not isinstance(principal, McpPrincipal):
        raise McpAuthError("读取 MCP 资源需要有效的 Bearer 令牌鉴权上下文")
    return principal


def _open_readonly_db():
    db = SessionLocal()
    try:
        _apply_statement_timeout(db)
    except Exception:
        db.close()
        raise
    return db


def _audit_resource_read(
    principal: McpPrincipal,
    *,
    resource_name: str,
    book_id: Optional[int] = None,
    args: Optional[dict[str, Any]] = None,
    result_count: Optional[int] = None,
    elapsed_ms: int = 0,
    error_code: Optional[str] = None,
) -> None:
    """将 MCP Resource 读取写入与工具同一套的 ``audit_log``。"""
    if not settings.mcp_audit_reads:
        return
    payload = {
        "request_id": "-",
        "principal": principal,
        "tool": f"resource:{resource_name}",
        "book_id": book_id,
        "args": dict(args or {}),
        "result_count": result_count,
        "elapsed_ms": elapsed_ms,
        "error_code": error_code,
    }
    use_async = (
        bool(getattr(settings, "mcp_audit_reads_async", True))
        and not os.environ.get("PYTEST_CURRENT_TEST")
    )
    if use_async:
        enqueue_read_audit(payload)
    else:
        write_read_audit_sync(payload)


def _read_book_resource(book_id: str, sections: list[str], *, resource_name: str = "book_overview") -> str:
    principal = _require_principal()
    timer = Timer()
    db = _open_readonly_db()
    resolved_book_id: Optional[int] = None
    result_count: Optional[int] = None
    error_code: Optional[str] = None
    try:
        book = resolve_book_ref(db, principal, book_id)
        resolved_book_id = int(book.id)
        link = require_book_access(db, principal, book.id)
        tc = _ResourceToolContext(db=db, principal=principal)
        payload = build_book_overview_payload(tc, book, link=link, include=sections)
        payload["caliber"] = "book_overview"
        result_count = len(payload.get("periods") or []) or len(payload.get("fund_sources") or []) or len(payload.get("years") or [])
        return render_compact(payload, tool_name="get_book_overview")
    except McpError as exc:
        error_code = exc.code
        raise ValueError(f"[{exc.code}] {exc.message}") from exc
    finally:
        db.close()
        _audit_resource_read(
            principal,
            resource_name=resource_name,
            book_id=resolved_book_id,
            args={"book": book_id, "include": sections},
            result_count=result_count,
            elapsed_ms=timer.elapsed_ms,
            error_code=error_code,
        )


def read_caliber_guide() -> str:
    """读取完整会计口径、余额符号约定、输出格式与写入安全手册。"""
    return CALIBER_GUIDE_MD


def read_books_directory() -> str:
    """读取当前账号已授权账套的紧凑清单。"""
    principal = _require_principal()
    timer = Timer()
    db = _open_readonly_db()
    result_count: Optional[int] = None
    error_code: Optional[str] = None
    try:
        items, notes = build_books_list_payload(
            db, principal, keyword=None, brief=True,
        )
        result_count = len(items)
        return render_compact({
            "caliber": "navigation",
            "notes": notes,
            "items": items,
            "total": len(items),
        }, tool_name="list_books")
    except McpError as exc:
        error_code = exc.code
        raise ValueError(f"[{exc.code}] {exc.message}") from exc
    finally:
        db.close()
        _audit_resource_read(
            principal,
            resource_name="books_directory",
            result_count=result_count,
            elapsed_ms=timer.elapsed_ms,
            error_code=error_code,
        )


def read_book_overview_resource(book_id: str) -> str:
    """读取指定账套的一站式总览（context + periods + fund_sources）。"""
    return _read_book_resource(book_id, ["context", "periods", "fund_sources"], resource_name="book_overview")


def read_book_notes_resource(book_id: str) -> str:
    """读取指定账套的长期口径备忘原文（Markdown）。"""
    principal = _require_principal()
    timer = Timer()
    db = _open_readonly_db()
    resolved_book_id: Optional[int] = None
    error_code: Optional[str] = None
    try:
        book = resolve_book_ref(db, principal, book_id)
        resolved_book_id = int(book.id)
        notes_text = (getattr(book, "accounting_notes", "") or "").strip()
        header = f"# 账套口径备忘：{book.name}（book_id={book.id}）\n\n"
        if not notes_text:
            return header + "（当前尚未记录账套口径备忘）\n"
        return header + notes_text + "\n"
    except McpError as exc:
        error_code = exc.code
        raise ValueError(f"[{exc.code}] {exc.message}") from exc
    finally:
        db.close()
        _audit_resource_read(
            principal,
            resource_name="book_notes",
            book_id=resolved_book_id,
            args={"book": book_id},
            result_count=1 if error_code is None else None,
            elapsed_ms=timer.elapsed_ms,
            error_code=error_code,
        )


def read_book_periods_resource(book_id: str) -> str:
    """读取指定账套的会计期间、结转与待处理清单。"""
    return _read_book_resource(book_id, ["periods"], resource_name="book_periods")


def read_book_fund_sources_resource(book_id: str) -> str:
    """读取指定账套的资金源清单（1002 普通账户 + 所属跨账套共享卡）。"""
    principal = _require_principal()
    timer = Timer()
    db = _open_readonly_db()
    resolved_book_id: Optional[int] = None
    result_count: Optional[int] = None
    error_code: Optional[str] = None
    try:
        book = resolve_book_ref(db, principal, book_id)
        resolved_book_id = int(book.id)
        tc = _ResourceToolContext(db=db, principal=principal)
        sources, cov, notes = build_fund_sources_section(tc, book)
        result_count = len(sources)
        return render_compact({
            "caliber": "fund_sources",
            "book_id": book.id,
            "book_name": book.name,
            "notes": notes,
            "fund_sources": sources,
            "fund_coverage": cov,
        }, tool_name="fund_sources")
    except McpError as exc:
        error_code = exc.code
        raise ValueError(f"[{exc.code}] {exc.message}") from exc
    finally:
        db.close()
        _audit_resource_read(
            principal,
            resource_name="book_fund_sources",
            book_id=resolved_book_id,
            args={"book": book_id},
            result_count=result_count,
            elapsed_ms=timer.elapsed_ms,
            error_code=error_code,
        )


def read_artifact_resource(artifact_id: str) -> str:
    """按归属权限读取已落盘的大结果 JSON 原文。"""
    principal = _require_principal()
    timer = Timer()
    error_code: Optional[str] = None
    try:
        payload = artifacts.read_artifact_raw(artifact_id, owner_user_id=principal.user_id)
        return json.dumps(payload, ensure_ascii=False)
    except McpError as exc:
        error_code = exc.code
        raise ValueError(f"[{exc.code}] {exc.message}") from exc
    finally:
        _audit_resource_read(
            principal,
            resource_name="artifact_payload",
            args={"artifact_id": artifact_id},
            result_count=1 if error_code is None else None,
            elapsed_ms=timer.elapsed_ms,
            error_code=error_code,
        )


def register(server) -> None:
    """将全部 MCP Resources 与 Resource Templates 注册到服务实例（幂等）。"""
    if getattr(server, "_cwq_resources_registered", False):
        return

    server.resource(
        "cwq://guide/caliber",
        name="caliber_guide",
        title="财务口径与格式完整手册",
        description="完整会计口径、余额符号约定、输出形态对照表、对账红线与写入安全规则",
        mime_type="text/markdown",
    )(read_caliber_guide)

    server.resource(
        "cwq://books",
        name="books_directory",
        title="已授权账套清单",
        description="当前账号可见的全部账套摘要、当前年度进度与口径备忘",
        mime_type="text/plain",
    )(read_books_directory)

    server.resource(
        "cwq://books/{book_id}/overview",
        name="book_overview",
        title="账套一站式总览",
        description="指定账套（支持 ID 或名称）的上下文、期间清单与资金源总览",
        mime_type="text/plain",
    )(read_book_overview_resource)

    server.resource(
        "cwq://books/{book_id}/notes",
        name="book_notes",
        title="账套口径备忘原文",
        description="指定账套（支持 ID 或名称）的长期口径备忘（accounting_notes）原文",
        mime_type="text/markdown",
    )(read_book_notes_resource)

    server.resource(
        "cwq://books/{book_id}/periods",
        name="book_periods",
        title="账套会计期间清单",
        description="指定账套（支持 ID 或名称）的各期结账状态、结转张数与待处理单据数",
        mime_type="text/plain",
    )(read_book_periods_resource)

    server.resource(
        "cwq://books/{book_id}/fund-sources",
        name="book_fund_sources",
        title="账套资金源清单",
        description="指定账套（支持 ID 或名称）的 1002 普通银行账户与所属跨账套共享卡清单",
        mime_type="text/plain",
    )(read_book_fund_sources_resource)

    server.resource(
        "cwq://artifacts/{artifact_id}",
        name="artifact_payload",
        title="大结果产物原文",
        description="读取当前用户持有的溢出大结果完整 JSON（分页筛选建议改用 read_artifact 工具）",
        mime_type="application/json",
    )(read_artifact_resource)

    try:
        server._cwq_resources_registered = True
    except AttributeError:  # pragma: no cover
        pass


__all__ = [
    "CALIBER_GUIDE_MD",
    "read_artifact_resource",
    "read_book_fund_sources_resource",
    "read_book_notes_resource",
    "read_book_overview_resource",
    "read_book_periods_resource",
    "read_books_directory",
    "read_caliber_guide",
    "register",
]
