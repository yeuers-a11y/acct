"""MCP 提案类工具：把「想改账」交出去 —— 要复核的变成待审提案，免复核的直接落库。

写的是什么分两种：

* **要身份验证的动作**：写的是**提案元数据**（一行提案记录：谁、哪个账套、
  哪一期、想改什么、冻结的预览摘要）；**凭证、分录、编号、占用、余额一个都
  不动**。业务数据只在**令牌绑定的那个本人**于网页上复核密码确认之后才变 ——
  而那一步 MCP 做不到，也没有工具做得到。
* **免身份验证的动作**（2026-11-14 用户定的口径）：调用即落库。记账、
  反记账、结转损益、结账/反结账、科目创建/删除、无余额的科目改名、科目改编码、
  两个月以内的凭证整理 ——
  这些动作本来就不需要身份验证，于是也**不需要**用户点链接确认：提案行记成
  ``executed_directly``，返回里没有审核链接。**需要身份验证的动作（删除凭证、
  有余额的科目改名、两个月以外的整理）照旧走人工复核。**

**为什么不用只读工具的那条会话。** ``tool_context`` 的会话结束一律回滚，
它读不到的东西也不会写进去。提案要走**领域层自己的独立事务**（领域层
``create_proposal`` 内部开自己的 Session），所以这里只是**转调**：
校验入参 → 调领域层 → 把冻结好的提案快照包进出参。领域层自己重查权限与原值，
不复用这里的任何查询结果 —— 那是「提交提案的会话内重新校验来源权限与原值」
的要求（方案 §10 阶段 A）。

**说明文字只有一个来源**（函数自己的 docstring，即装饰器上的常量），
不在注册处另写 —— 理由见 ``tools/base.py::add_readonly_tool``。

**本模块刻意不写 ``from __future__ import annotations``**：MCP SDK 解析工具
注解时用的是装饰器所在模块的全局命名空间，注解一旦变成字符串就解析不到。
"""
import re
import secrets
from typing import Annotated, Any, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field

from app.core.accounting_years import (
    ACCOUNTING_YEAR_MAX,
    ACCOUNTING_YEAR_MIN,
)
from app.core.config import settings
from app.mcp.auth import (require_accounting_propose_capability,
                          require_propose_capability)
from app.mcp.errors import McpBadRequest, McpForbiddenError
from app.mcp.op_schemas import (accounting_operation_schema, items_override,
                                voucher_operation_schema)
from app.mcp.schemas import ProposalResult
from app.mcp.tools.base import (
    BookRef,
    OptionalBookRef,
    add_proposal_tool,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    resolve_book,
)

_PERIOD_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")

#: 「动作」的三种取值。**这是提案的载荷取值，不是写函数名** ——
#: 提案领域层按它区分「新增一张」「修改一张」与「删除一张」。
_ACTION_CREATE = "create_voucher"
_ACTION_UPDATE = "update_voucher"
_ACTION_DELETE = "delete_voucher"

#: 幂等键的入参注解。**类型是「字符串或数字」，可选（省略时由服务端自动生成）。**
IdempotencyKey = Annotated[Optional[Union[str, int]], Field(
    description="可选幂等键（同请求重试传同一把键防重落；失效后须换新键）。"
                "省略时按内容自动去重：10 分钟内同内容重提拿回同一张提案")]

#: 省略幂等键时「同内容算同一次请求」的时间窗。
#:
#: **为什么要自动去重。** 两个提案工具都标了 ``idempotentHint=true``，客户端据此
#: 可能自动重试；从前省略键时服务端每次发一把随机键，网络抖一下就落两张提案
#: （账务动作免验证时就是真执行两遍）。现在省略键时按「令牌 + 请求内容摘要」
#: 派生键：窗口内同内容重提拿回原来那张。
#:
#: **为什么要有窗口、而不是永久按内容去重。** 「结账 → 反结账 → 再结账」这种
#: 内容完全相同的合法重复，过了窗口就该真的再执行一次；窗口内撞上时回执的
#: notes 会明说「这是先前那次的结果」，要再执行一次就显式传一把新键。
AUTO_KEY_WINDOW_SECONDS = 600


def _auto_idempotency_key(tc, digest: str) -> tuple[str, bool]:
    """省略幂等键时派生一把：``(键, 是否沿用了窗口内的旧键)``。

    键形如 ``auto-<摘要前 40 位>-<秒级时间戳>-<6 位随机>``。窗口内找到同令牌、同摘要前缀
    的最近一张提案就沿用它的键（领域层随后按键拿回那张提案）；找不到或已过窗口
    就发一把新键 —— 时间戳加随机尾巴保证过窗后的重提不撞唯一约束（同一秒内
    也不撞）。
    """
    from datetime import datetime, timezone

    from sqlalchemy import select

    from app.models.mcp_proposal import McpProposal

    prefix = f"auto-{digest[:40]}-"
    now = datetime.now(timezone.utc)
    token_id = getattr(tc.principal, "token_id", None)
    if token_id is not None:
        row = tc.db.execute(
            select(McpProposal.idempotency_key, McpProposal.created_at)
            .where(McpProposal.source_token_id == token_id,
                   McpProposal.idempotency_key.like(f"{prefix}%"))
            .order_by(McpProposal.created_at.desc())
            .limit(1)).first()
        if row is not None and row.created_at is not None:
            created = row.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if (now - created).total_seconds() <= AUTO_KEY_WINDOW_SECONDS:
                return row.idempotency_key, True
    return f"{prefix}{int(now.timestamp())}-{secrets.token_hex(3)}", False


_REUSED_NOTE = (
    "未传 idempotency_key，且 10 分钟内已提交过内容完全相同的请求：这里返回的是**先前那次**的"
    "提案/回执，没有再生成或再执行一次。若确实要再提交一份相同内容，请显式传一把新的 idempotency_key。"
)

_DESC_PROPOSE = (
    "提交待人工审核的凭证变更提案（合并 create_voucher / update_voucher / delete_voucher，"
    "最多 500 个动作、最多 5000 条分录；支持跨年批量，year/period 可选作范围守卫）。"
    "返回时**尚未**保存任何业务数据，须本人复核密码确认；确认后保存为**未锁定**状态（不触发实际付款）。"
    "entries 每条 {subject_id(末级), direction(DEBIT/CREDIT), amount(两位小数字符串或数字), summary, aux_ref?}；"
    "修改时 remark 不给就**沿用原值**，update/delete 须带 voucher_id + expected_version；已锁定 POSTED 凭证须先反记账解锁。"
    "同请求重试用同一 idempotency_key，失效后换新键。"
)

_DESC_GET = (
    "查单张提案状态与回执（传 proposal_id）或列本人近期提案摘要（省略 proposal_id，可按 book/status 筛）。"
    "PENDING/REJECTED/EXPIRED/STALE 时业务数据**未变**；APPLIED 区分 executed_directly=true（免验证已直接落库）"
    "与 false（人工复核后落库）。本工具只读、不受幂等键约束；提交提案时网络不明才用原 idempotency_key 重提，提案已失效须换新键。"
)


def _proposal_api():
    """取提案领域层（``app.accounting.mcp_proposals``）。

    **延迟导入**：提案领域层与 MCP 是并行的两块。延迟导入让「领域层还没
    落地」只影响提案入口，而不是让整个 MCP 服务（连同只读工具）
    一起起不来。
    """
    from app.accounting import mcp_proposals

    return mcp_proposals


def _accounting_api():
    """取第二阶段动作领域层（``app.accounting.mcp_actions``）。延迟导入同上。"""
    from app.accounting import mcp_actions

    return mcp_actions


def _notes(proposal: dict) -> list[str]:
    """出参里的话。**核心是三件不能被误读的事。**

    1. 这张提案**执行了没有**（PENDING 才是「业务数据还没变」）；
    2. 确认后保存的凭证默认为未锁定状态（可继续修改或删除，且不触发实际付款）；
    3. 重试要用**同一个**幂等键（已过期/驳回/失效则必须换新键重提）。
    """
    status = str(proposal.get("status") or "")
    if status == "PENDING":
        if proposal.get("can_confirm") is False and proposal.get("blocked_reason"):
            notes = [
                f"这张待审提案当前**不可确认**（{proposal['blocked_reason']}），"
                "尚未保存任何业务数据。请解决阻塞原因后换一把新的 idempotency_key 重新提交。",
            ]
        else:
            notes = [
                "这是一张**待人工审核的提案**：**尚未保存任何业务数据** —— "
                "凭证、分录、凭证编号、占用与余额全都还是原样。",
                "请把 review_url 交给用户，由**令牌绑定的本人**登录后打开、"
                "左右对照原值与拟保存值、复核密码后确认；"
                "确认后凭证保存为未锁定状态（可继续修改或删除，且不会触发实际付款）。",
            ]
    elif status == "APPLIED":
        notes = [
            "这张提案**已经执行**：业务数据已保存（凭证为未锁定状态，可继续修改或删除），"
            "result 里是实际保存的凭证快照。",
        ]
    elif status == "REJECTED":
        notes = [
            "这张提案**已被本人驳回**，不可确认，业务数据未变。"
            "若要重新提交，请更换一个新的 idempotency_key。",
        ]
    else:
        notes = [
            f"这张提案当前状态是 {status or '未知'}，**不可执行**，业务数据未变。"
            "若要重新提交，请更换一个新的 idempotency_key（不要把这张失效链接再发给用户）。",
        ]
    for warning in (proposal.get("order_warnings") or []):
        notes.append(f"号序提醒：{warning}")
    # **只有这张提案还能用的时候，才说「用同一个键重试」。**
    #
    # 从前这句是无条件追加的，于是在 EXPIRED / REJECTED / STALE 这些状态下
    # 与**上面刚说过**的「请更换一个新的 idempotency_key」直接打架：agent
    # 两条都读了，不知道该用哪个键。实测同键重试一张过期提案，拿回来的仍是
    # 那张 EXPIRED 的老提案（status=EXPIRED、can_confirm=false）——
    # 照着「用同一个键」重试一百次也还是这张死提案。
    if status == "PENDING":
        notes.append(
            "同一个请求重试请**用同一个 idempotency_key**：它会返回同一张提案；"
            "换键会被当成另一批业务（会真的落两次）。")
    omitted = int(proposal.get("operations_truncated") or 0)
    if omitted:
        shown = len(proposal.get("operations") or [])
        notes.append(
            f"这份提案共 {shown + omitted} 个动作，这里只内联前 {shown} 条；"
            "完整的逐条对照在审核页里（review_url），不需要自己重算。")
    omitted_rows = int(proposal.get("result_truncated") or 0)
    if omitted_rows:
        notes.append(
            f"执行回执共 {len(proposal.get('result') or []) + omitted_rows} 条，"
            f"这里只内联前 {len(proposal.get('result') or [])} 条。")
    return notes


@mcp_tool(name="propose_voucher_changes", description=_DESC_PROPOSE)
def propose_voucher_changes(
    ctx: Context,
    book: BookRef,
    operations: Annotated[list[dict[str, Any]], Field(
        description=(
            f"动作列表（1~500 个），按 action 分支：{_ACTION_CREATE}/{_ACTION_UPDATE}/{_ACTION_DELETE}；"
            "amount 为两位小数（字符串或数字），subject_id 须为末级科目；修改时 remark 不给就沿用原值。"
        ),
        max_length=500,
        json_schema_extra=items_override(voucher_operation_schema),
    )],
    reason: Annotated[str, Field(description="变更依据（1~500 字）", min_length=1, max_length=500)],
    idempotency_key: IdempotencyKey = None,
    year: Annotated[Optional[int], Field(description="可选年度范围守卫", ge=1900, le=9999)] = None,
    period: Annotated[Optional[str], Field(description="可选单月范围守卫 YYYY-MM", min_length=7, max_length=7)] = None,
) -> ProposalResult:
    tc = current_tool_context(ctx)
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError("MCP 受控写入已被紧急关闭")
    if not settings.mcp_write_proposals_enabled:
        raise McpForbiddenError("MCP 受控写入功能已关闭")
    require_propose_capability(tc.db, tc.principal)
    if not operations:
        raise McpBadRequest("operations 至少包含 1 个动作")
    if period is not None:
        matched = _PERIOD_RE.match(period.strip())
        if (not matched
                or not ACCOUNTING_YEAR_MIN <= int(matched.group(1)) <= ACCOUNTING_YEAR_MAX):
            raise McpBadRequest(
                f"period 必须是 YYYY-MM，且在 {ACCOUNTING_YEAR_MIN} 到 "
                f"{ACCOUNTING_YEAR_MAX} 年之间（如 2026-08）")
    resolved_book = resolve_book(tc, book)
    book_id = resolved_book.id
    api = _proposal_api()
    payload = api.ProposalIn(
        book_id=book_id,
        year=year,
        period_code=(period.strip() if period is not None else None),
        idempotency_key=(str(idempotency_key) if idempotency_key is not None else "auto"),
        reason=reason,
        operations=operations,
    )
    reused = False
    if idempotency_key is None:
        key, reused = _auto_idempotency_key(tc, api._request_digest(payload))
        payload = payload.model_copy(update={"idempotency_key": key})
    tc.release_db()
    proposal = api.create_proposal(tc.principal, payload)
    tc.count(len(operations))
    notes = _notes(proposal)
    if reused:
        notes = [_REUSED_NOTE, *notes]
    return envelope(ProposalResult, caliber="proposal",
                    notes=notes, proposal=proposal)


@mcp_tool(name="get_change_proposal", description=_DESC_GET)
def get_change_proposal(
    ctx: Context,
    proposal_id: Annotated[Optional[str], Field(description="提案号（不传列出本人近期提案摘要）", min_length=1, max_length=128)] = None,
    book: OptionalBookRef = None,
    status: Annotated[Optional[str], Field(description="列表筛选状态：PENDING/APPLIED/REJECTED/STALE/EXPIRED/REVOKED/ALL")] = None,
    limit: Annotated[int, Field(description="列表最多返回条数（默认 20，上限 50）", ge=1, le=50)] = 20,
) -> ProposalResult:
    tc = current_tool_context(ctx)
    api = _proposal_api()
    if proposal_id:
        tc.release_db()
        proposal = api.read_proposal(tc.principal, proposal_id)
        return envelope(ProposalResult, caliber="proposal",
                        notes=_notes_for(proposal), proposal=proposal)
    book_id = resolve_book(tc, book).id if book is not None else None
    tc.release_db()
    items = api.list_my_proposals(
        tc.principal, book_id=book_id, status=status, limit=limit)
    tc.count(len(items))
    return envelope(ProposalResult, caliber="proposal", notes=[], items=items)


_DESC_ACCOUNTING = (
    "提交账务变更（最多 20 个同族动作）：delete_voucher / create_subject / rename_subject / recode_subject / "
    "delete_subject / post_vouchers / unpost_vouchers（回执带最新 version）/ organize_vouchers / "
    "carry_forward_profit / close_period / unclose_period。"
    "结局由服务端按密码策略决定（requires_password）：免验证动作当场**直接执行**并落库（status=APPLIED，无 review_url）；"
    "需验证动作（删凭证、有余额科目改名、超 2 个月整理）仅生成待审提案（status=PENDING + review_url，业务未变）。"
    "同请求重试传同一 idempotency_key。"
)


def _notes_accounting(proposal: dict) -> list[str]:
    status = str(proposal.get("status") or "")
    if proposal.get("executed_directly"):
        return [
            "这次改动**已经直接执行并落库**：该动作按服务端规则免身份验证，"
            "**没有等用户确认，也没有审核链接**。result 里是逐动作的实际回执。",
            "同一个请求重试请用同一个 idempotency_key（拿到的是同一份回执，"
            "不会执行第二次）。",
        ]
    if status == "PENDING":
        if proposal.get("can_confirm") is False and proposal.get("blocked_reason"):
            notes = [
                f"这张待审账务变更提案当前**不可确认**（{proposal['blocked_reason']}），"
                "尚未保存任何业务数据。请更换新的 idempotency_key 重新提交。",
            ]
        else:
            notes = [
                "这是一张**待人工审核的账务变更提案**：尚未保存任何业务数据。",
                "请把 review_url 交给用户本人登录后审核、复核当前密码后确认；"
                "确认后才会落库。",
            ]
    elif status == "APPLIED":
        notes = ["这张提案已经执行，result 里是逐动作的实际回执。"]
    elif status == "REJECTED":
        notes = [
            "这张提案已被本人驳回，不可确认，业务数据未变。"
            "若要重新提交，请更换一个新的 idempotency_key。",
        ]
    else:
        notes = [
            f"这张提案当前状态是 {status or '未知'}，不可执行，业务数据未变。"
            "若要重新提交，请更换一个新的 idempotency_key（不要把这张失效链接再发给用户）。",
        ]
    # **只有这张提案还能用的时候，才说「用同一个键重试」**（理由与
    # :func:`_notes` 同一份）：无条件追加会与上面刚说过的「换新键」直接打架。
    if status == "PENDING":
        notes.append("同一个请求重试请用同一个 idempotency_key。")
    return notes


def _notes_for(proposal: dict) -> list[str]:
    """按提案格式给话。

    **首期与第二阶段对「已执行」的说法完全不同**：首期保存的是**未记账**
    凭证，第二期可能已经**记账、结转、结账**了。拿错一套话就是在骗用户。
    """
    if int(proposal.get("format_version") or 1) >= 2:
        return _notes_accounting(proposal)
    return _notes(proposal)


@mcp_tool(name="propose_accounting_changes", description=_DESC_ACCOUNTING)
def propose_accounting_changes(
    ctx: Context,
    book: BookRef,
    operations: Annotated[list[dict[str, Any]], Field(
        description="同族动作列表（最多 20 个，按 action 分支；一份提案只能是同一族动作）。",
        min_length=1, max_length=20,
        json_schema_extra=items_override(accounting_operation_schema),
    )],
    reason: Annotated[str, Field(description="变更依据（1~500 字）", min_length=1, max_length=500)],
    idempotency_key: IdempotencyKey = None,
) -> ProposalResult:
    tc = current_tool_context(ctx)
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError("MCP 受控写入已被紧急关闭")
    if not settings.mcp_accounting_proposals_enabled:
        raise McpForbiddenError("MCP 账务变更提案功能已关闭")
    require_accounting_propose_capability(tc.db, tc.principal)
    resolved_book = resolve_book(tc, book)
    book_id = resolved_book.id
    api = _accounting_api()
    payload = api.AccountingProposalIn(
        book_id=book_id,
        idempotency_key=(str(idempotency_key) if idempotency_key is not None else "auto"),
        reason=reason,
        operations=operations,
    )
    reused = False
    if idempotency_key is None:
        key, reused = _auto_idempotency_key(tc, api.request_digest(payload))
        payload = payload.model_copy(update={"idempotency_key": key})
    tc.release_db()
    proposal = api.create_accounting_proposal(tc.principal, payload)
    tc.count(len(operations))
    notes = _notes_accounting(proposal)
    if reused:
        notes = [_REUSED_NOTE, *notes]
    return envelope(ProposalResult, caliber="proposal",
                    notes=notes, proposal=proposal)


def register(server) -> None:
    """把这一组工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（装饰器上的常量）—— 不在这里另写一份。
    """
    add_proposal_tool(
        server, propose_voucher_changes,
        name=propose_voucher_changes.__name__, title="提交凭证修改提案",
    )
    add_proposal_tool(
        server, propose_accounting_changes,
        name=propose_accounting_changes.__name__, title="提交账务变更",
    )
    # 查提案是纯读（只读提案行、按本人收敛），按只读注解注册。
    add_readonly_tool(server, get_change_proposal,
                      name=get_change_proposal.__name__, title="查提案状态")


__all__ = ["get_change_proposal", "propose_accounting_changes",
           "propose_voucher_changes", "register"]
