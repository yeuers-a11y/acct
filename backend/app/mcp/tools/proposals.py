"""MCP 提案类工具：把「想改账」变成一张**待人工审核**的提案。

**这一组是 MCP 里唯一会写库的两个工具，而它们写的不是业务数据。**

写的是**提案元数据**（一行提案记录：谁、哪个账套、哪一期、想改什么、冻结的
预览摘要）；**凭证、分录、编号、占用、余额一个都不动**。业务数据只在
**令牌绑定的那个本人**于网页上复核密码确认之后才变 —— 而那一步 MCP 做不到，
也没有工具做得到。

**因此这里没有、也不会有 approve / execute / confirm 工具。** 加一个能执行的
工具等于把「人工确认」这道闸拆掉，而那道闸是整个方案的全部意义。

**为什么不复用只读工具的那条会话。** ``tool_context`` 的会话结束一律回滚，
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
from typing import Annotated, Any

from mcp.server.mcpserver import Context
from pydantic import Field

from app.mcp.auth import require_propose_capability
from app.mcp.schemas import ProposalResult
from app.mcp.tools.base import (BookId, add_proposal_tool, current_tool_context,
                                envelope, mcp_tool, require_book)

#: 「动作」的两种取值。**这是提案的载荷取值，不是写函数名** ——
#: 提案领域层按它区分「新增一张」与「修改一张」。
_ACTION_CREATE = "create_voucher"
_ACTION_UPDATE = "update_voucher"

_DESC_PROPOSE = (
    "提交一张**待人工审核**的凭证修改提案（新增未记账凭证 / 修改未记账凭证）。"
    "**提案只是提案**：返回时**尚未保存任何业务数据** —— 凭证、分录、"
    "凭证编号、发票与流水占用、科目余额**一个都没有变**，要到用户本人打开"
    "审核链接、复核密码确认之后才会落库。"
    "operations 是动作列表（最多 20 个），每个动作是一个对象："
    f"action 取「{_ACTION_CREATE}」（新增一张）或「{_ACTION_UPDATE}」（修改一张"
    "**未记账**凭证）；voucher_date 是凭证日期 YYYY-MM-DD，必须落在 period_code "
    "这一期里；entries 是分录数组，每条 {subject_id, direction, amount, summary}，"
    "direction 取 DEBIT（借）或 CREDIT（贷），amount 是**两位小数的字符串**"
    "（如 1200.00，不是数字）；summary 是这条分录的摘要；"
    "**remark 不给就沿用原值**（修改时），要显式清空备注才传空串 —— "
    "只改金额的提案不该顺手抹掉原来的备注；"
    f"「{_ACTION_UPDATE}」另外必须带 voucher_id（要改的那张凭证 id）与 "
    "expected_version（那张凭证当前的 version 值，来自 search_vouchers 返回的 "
    "version 字段 —— 不带或带旧值都会被拒，**不会**按当前值重新解释）。"
    "不允许出现这些字段以外的任何字段。"
    "reason 是你给出的变更依据（**你自己的说明，不是系统校验结论**）。"
    "idempotency_key 是幂等键：**同一个请求重试要用同一个键**，"
    "返回的是同一张提案；换键会被当成另一批业务（那就会真的落两次）。"
    "返回里 review_url 是给用户打开的审核链接（只定位，不授权），"
    "status 是提案状态，can_confirm 说明此刻能不能确认，"
    "operations[].before/after 是原值与拟保存值的对照快照。"
    "**确认后保存的是未记账凭证 —— 那不等于已记账，也不会触发任何付款。**"
)

_DESC_GET = (
    "查一张提案现在的状态：提案还在不在、能不能确认、有没有被驳回或失效、"
    "执行回执是什么。"
    "提案号来自 propose_voucher_changes 的返回值；**只能查本令牌来源的提案**，"
    "别人的提案一律查不到。"
    "回执里要分清三件事：PENDING（还在等本人确认，**业务数据未变**）、"
    "APPLIED（已执行，保存为**未记账**凭证 —— 不等于已记账）、"
    "以及 REJECTED / STALE / EXPIRED / REVOKED（没执行，或已失效，"
    "**业务数据未变**）。"
    "同一请求重试请用**同一个 idempotency_key**，不要换键重造一批。"
)


def _proposal_api():
    """取提案领域层（``app.accounting.mcp_proposals``）。

    **延迟导入**：提案领域层与 MCP 是并行的两块。延迟导入让「领域层还没
    落地」只影响这两个工具，而不是让整个 MCP 服务（连同那 15 个只读工具）
    一起起不来。
    """
    from app.accounting import mcp_proposals

    return mcp_proposals


def _notes(proposal: dict) -> list[str]:
    """出参里的话。**核心是三件不能被误读的事。**

    1. 业务数据还没变（提案不是凭证）；
    2. 确认后保存的是**未记账**凭证，不等于已记账；
    3. 重试要用**同一个**幂等键。
    """
    status = str(proposal.get("status") or "")
    notes = [
        "这是一张**待人工审核的提案**：**尚未保存任何业务数据** —— "
        "凭证、分录、凭证编号、占用与余额全都还是原样。",
    ]
    if status == "PENDING":
        notes.append(
            "请把 review_url 交给用户，由**令牌绑定的本人**登录后打开、"
            "左右对照原值与拟保存值、复核密码后确认；"
            "确认后保存为**未记账**凭证（**不等于已记账**，也不会触发付款）。")
    elif status == "APPLIED":
        notes.append(
            "这张提案**已经执行**：业务数据已保存为**未记账**凭证"
            "（**仍未记账**），result 里是实际保存的凭证快照。")
    elif status == "REJECTED":
        notes.append("这张提案**已被本人驳回**，业务数据未变。")
    else:
        notes.append(
            f"这张提案当前状态是 {status or '未知'}，**不可执行**，业务数据未变。")
    notes.append(
        "同一个请求重试请**用同一个 idempotency_key**：它会返回同一张提案；"
        "换键会被当成另一批业务（会真的落两次）。")
    return notes


@mcp_tool(name="propose_voucher_changes", description=_DESC_PROPOSE)
def propose_voucher_changes(
    ctx: Context,
    book_id: BookId,
    period_code: Annotated[str, Field(
        description="会计期间，格式 YYYY-MM（如 2026-11）。"
                    "提案里所有凭证日期都必须落在这一期。",
        min_length=4, max_length=7)],
    idempotency_key: Annotated[str, Field(
        description="幂等键。**同一个请求重试要用同一个键** —— "
                    "换键会被当成另一批业务（会真的落两次）。",
        min_length=1, max_length=128)],
    operations: Annotated[list[dict[str, Any]], Field(
        description=("动作列表（最多 20 个）。每个动作是一个对象："
                     f"action 取「{_ACTION_CREATE}」（新增一张）或"
                     f"「{_ACTION_UPDATE}」（修改一张未记账凭证）；"
                     "voucher_date 是 YYYY-MM-DD；"
                     "entries 是分录数组，每条 {subject_id, direction, amount, summary}"
                     "（direction 取 DEBIT/CREDIT，amount 是两位小数字符串）；"
                     "**remark 不给就沿用原值**（修改时），"
                     "要显式清空备注才传空串 —— "
                     "只改金额的提案不该顺手抹掉原来的备注；"
                     f"「{_ACTION_UPDATE}」另需 voucher_id 与 expected_version。"),
        max_length=20)],
    reason: Annotated[str, Field(
        description="变更依据（**你提供的说明，不是系统校验结论**）。",
        min_length=1, max_length=500)],
) -> ProposalResult:
    """提交一张待人工审核的凭证修改提案。

    对外说明见装饰器上的 ``_DESC_PROPOSE``（它才是发布给 agent 的那一份）。
    """
    tc = current_tool_context(ctx)
    # 账套可见性先挡一道：与其它工具同一句文案（「没有该账套的访问权限」）。
    # **这只是前置快筛** —— 写角色、归档授权、期间可写性、版本一致性由
    # 领域层在自己的会话里重新判定，那一份才是权威的。
    require_book(tc, book_id)
    # 令牌能力位（fail-closed 前置筛）：吊销 / 轮换宽限期 / 未开启提案能力的
    # 密钥在链路最前面就被挡住。判据只有 ``require_propose_capability`` 一份。
    require_propose_capability(tc.db, tc.principal)
    api = _proposal_api()
    payload = api.ProposalIn(
        book_id=book_id,
        period_code=period_code,
        idempotency_key=idempotency_key,
        reason=reason,
        operations=operations,
    )
    proposal = api.create_proposal(tc.principal, payload)
    return envelope(ProposalResult, caliber="proposal",
                    notes=_notes(proposal), proposal=proposal)


@mcp_tool(name="get_change_proposal", description=_DESC_GET)
def get_change_proposal(
    ctx: Context,
    proposal_id: Annotated[str, Field(
        description="提案号（propose_voucher_changes 返回的那一串）。",
        min_length=1, max_length=128)],
) -> ProposalResult:
    """查一张提案的状态与回执。

    对外说明见装饰器上的 ``_DESC_GET``（它才是发布给 agent 的那一份）。
    """
    tc = current_tool_context(ctx)
    api = _proposal_api()
    proposal = api.read_proposal(tc.principal, proposal_id)
    return envelope(ProposalResult, caliber="proposal",
                    notes=_notes(proposal), proposal=proposal)


def register(server) -> None:
    """把这一组工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（装饰器上的常量）—— 不在这里另写一份。
    """
    for fn, title in (
        (propose_voucher_changes, "提交凭证修改提案"),
        (get_change_proposal, "查提案状态"),
    ):
        add_proposal_tool(server, fn, name=fn.__name__, title=title)


__all__ = ["get_change_proposal", "propose_voucher_changes", "register"]
