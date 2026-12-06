"""MCP 提案类工具：把「想改账」交出去 —— 要复核的变成待审提案，免复核的直接落库。

**这一组是 MCP 里唯一会写库的工具**，写的是什么分两种：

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
import secrets
from typing import Annotated, Any, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field

from app.mcp.auth import (require_accounting_propose_capability,
                          require_propose_capability)
from app.mcp.schemas import ProposalResult
from app.mcp.tools.base import (BookId, add_proposal_tool, add_readonly_tool,
                                current_tool_context, envelope, mcp_tool,
                                require_book)

#: 「动作」的三种取值。**这是提案的载荷取值，不是写函数名** ——
#: 提案领域层按它区分「新增一张」「修改一张」与「删除一张」。
_ACTION_CREATE = "create_voucher"
_ACTION_UPDATE = "update_voucher"
_ACTION_DELETE = "delete_voucher"

#: 幂等键的入参注解。**类型是「字符串或数字」，可选（省略时由服务端自动生成）。**
IdempotencyKey = Annotated[Optional[Union[str, int]], Field(
    description="幂等键（可选，不传时由服务端自动生成）。**同一个请求重试要用同一个键** —— "
                "换键会被当成另一批业务（会真的落两次）。"
                "写成字符串（如 \"voucher-20260308-001\"）；"
                "纯数字的键服务端照样收，归一成同一把键。")]

_DESC_PROPOSE = (
    "提交一张**待人工审核**的凭证修改提案（新增未记账凭证 / 修改未记账凭证 / 删除未记账凭证，"
    "三类动作可在同一份提案中合并提交）。"
    "**不限制单月或单年**：year 与 period_code 均可省略，省略时每张凭证按自己的 "
    "voucher_date（或原凭证所在期间）自动落期，**可直接跨年度批量提交**；"
    "若显式传 year 或 period_code，则作为范围守卫限制所有动作必须落在该范围内。"
    "**提案只是提案**：返回时**尚未保存任何业务数据** —— 凭证、分录、"
    "凭证编号、发票与流水占用、科目余额**一个都没有变**，要到用户本人打开"
    "审核链接、复核密码确认之后才会落库。"
    "operations 是动作列表（最多 500 个，全部分录合计最多 5000 条），每个动作是一个对象："
    f"action 取「{_ACTION_CREATE}」（新增一张）、「{_ACTION_UPDATE}」（修改一张"
    f"**未记账**凭证）或「{_ACTION_DELETE}」（删除一张**未记账**凭证）；"
    f"「{_ACTION_CREATE}」和「{_ACTION_UPDATE}」必填 voucher_date（YYYY-MM-DD）与 "
    "entries 数组，每条 {subject_id, direction, amount, summary, aux_ref?}，"
    "subject_id 用 find_subjects（**only_leaf=true**）查到的**末级科目** id；"
    "direction 取 DEBIT（借）或 CREDIT（贷），amount 是**金额**"
    "（如 1200.00；字符串或数字都行，服务端一律归一成两位小数字符串；最多两位小数，"
    "不收千分位、货币符号与单位；单笔绝对值不超过 9999999999999.99 元）；"
    "summary 是摘要；aux_ref 是可选辅助核算字典（修改带辅助核算的凭证时不传会尝试自动继承原值，"
    "也可显式传回）；**remark 不给就沿用原值**（修改时），要显式清空才传空串；"
    f"「{_ACTION_UPDATE}」另需 voucher_id 与 expected_version；"
    f"「{_ACTION_DELETE}」只需 voucher_id 与 expected_version（不要传 voucher_date/entries/remark）。"
    "expected_version 来自 search_vouchers 返回的 version 或 unpost_vouchers 回执里的 version。"
    "不允许出现这些字段以外的任何字段。"
    "**历史补录与同批排序**：同批新增多张凭证会自动按日期升序发号；补录早于本期已有凭证日期的"
    "未记账凭证直接放行，并在 notes / order_warnings 里提示确认后记账/结账前执行 organize_vouchers 整理号序。"
    "reason 是你给出的变更依据（**你自己的说明，不是系统校验结论**）。"
    "idempotency_key 是可选幂等键：**同一个请求重试要用同一个键**，返回同一张提案；"
    "若原提案已过期/失效/驳回，要重新提交请**换一把新键**。"
    "返回里 review_url 是审核链接（只定位，不授权），status 是提案状态，can_confirm 说明此刻能不能确认，"
    "periods 是实际涉及的期间，operations[].before/after 是原值与拟保存值对照快照"
    "（超过 50 条时内联前 50 条，完整对照在审核页里）。"
    "跨月修改日期时按目标期间重新发号，after.voucher_no 为 null。"
    "提案**有效期 30 分钟**（expires_at）。"
    "**确认后保存的凭证默认为未锁定状态（可继续修改或删除；确认保存不会触发任何实际资金付款）。**"
    "**已记账（POSTED）的凭证已锁定，不能直接修改或删除**：先走 propose_accounting_changes 的 "
    "unpost_vouchers 反记账解锁（回执直接返回最新 version），再提交修改/删除。"
)

_DESC_GET = (
    "查提案的状态与回执，或列出本人近期提案。"
    "传 proposal_id 时查单张提案详情（包含状态、能不能确认、阻塞原因与执行回执）；"
    "不传 proposal_id 时按创建时间倒序列出本人近期提案摘要（可按 book_id、status 如 PENDING/APPLIED 筛选）。"
    "**摘要是粗判**：给出定位、状态与规模，其中 can_confirm 只看状态、功能开关、"
    "令牌与权限，不含「冻结依赖是否已过期」的复核 —— 要确认之前先带 proposal_id "
    "看一眼详情。"
    "**只能查本人名下的提案（受当前账套授权约束）**，别人的提案一律查不到。"
    "回执里要分清两件事：**还没执行**（PENDING，业务数据**未变**；"
    "REJECTED / STALE / EXPIRED / REVOKED 也是没执行）与**已经执行**"
    "（APPLIED）。已执行还要再分两种：**executed_directly=true** 是 AI 按"
    "服务端规则直接执行的，**业务数据已经变了**（不需要人确认）；"
    "executed_directly=false 是本人复核密码后执行的 —— 首期保存的是"
    "凭证变更（默认为未锁定状态，可继续修改或删除），第二期是记账、结转、结账这类动作，"
    "**已经记账（锁定）、已经结转、已经结账**。"
    "同一请求重试请用**同一个 idempotency_key**，不要换键重造一批。"
)


def _proposal_api():
    """取提案领域层（``app.accounting.mcp_proposals``）。

    **延迟导入**：提案领域层与 MCP 是并行的两块。延迟导入让「领域层还没
    落地」只影响提案入口，而不是让整个 MCP 服务（连同那 11 个只读工具）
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
    book_id: BookId,
    operations: Annotated[list[dict[str, Any]], Field(
        description=("动作列表（最多 500 个）。每个动作是一个对象："
                     f"action 取「{_ACTION_CREATE}」（新增一张）、「{_ACTION_UPDATE}」（修改一张未记账凭证）"
                     f"或「{_ACTION_DELETE}」（删除一张未记账凭证）；"
                     "新增/修改需 voucher_date（YYYY-MM-DD）与 entries 数组 "
                     "{subject_id, direction, amount, summary, aux_ref?}"
                     "（direction 取 DEBIT/CREDIT，amount 是金额，字符串或数字都行，"
                     "服务端归一成两位小数的字符串）；"
                     "**remark 不给就沿用原值**（修改时），要显式清空才传空串；"
                     f"「{_ACTION_UPDATE}」与「{_ACTION_DELETE}」另需 voucher_id 与 expected_version。"),
        max_length=500)],
    reason: Annotated[str, Field(
        description="变更依据（**你提供的说明，不是系统校验结论**）。",
        min_length=1, max_length=500)],
    idempotency_key: IdempotencyKey = None,
    year: Annotated[Optional[int], Field(
        description="会计年度（可选，如 2026）。不传时按每张凭证日期自动落期，可跨年度批量提交；"
                    "显式给出时作为范围守卫，限制所有动作必须落在该年度内。",
        ge=1900, le=9999)] = None,
    period_code: Annotated[Optional[str], Field(
        description="单个月（可选，格式 YYYY-MM，如 2026-11）。不传时按每张凭证日期自动落期；"
                    "显式给出时限制所有动作只覆盖这一个月。",
        min_length=4, max_length=7)] = None,
) -> ProposalResult:
    """提交一张待人工审核的凭证修改提案。

    对外说明见装饰器上的 ``_DESC_PROPOSE``（它才是发布给 agent 的那一份）。
    """
    tc = current_tool_context(ctx)
    require_book(tc, book_id)
    require_propose_capability(tc.db, tc.principal)
    api = _proposal_api()
    key = (str(idempotency_key) if idempotency_key is not None
           else f"auto-{secrets.token_urlsafe(12)}")
    payload = api.ProposalIn(
        book_id=book_id,
        year=year,
        period_code=period_code,
        idempotency_key=key,
        reason=reason,
        operations=operations,
    )
    proposal = api.create_proposal(tc.principal, payload)
    tc.count(len(operations))
    return envelope(ProposalResult, caliber="proposal",
                    notes=_notes(proposal), proposal=proposal)


@mcp_tool(name="get_change_proposal", description=_DESC_GET)
def get_change_proposal(
    ctx: Context,
    proposal_id: Annotated[Optional[str], Field(
        description="提案号（propose_voucher_changes / propose_accounting_changes 返回的那一串）。"
                    "不传时改为列出本人近期提案摘要。",
        min_length=1, max_length=128)] = None,
    book_id: Annotated[Optional[int], Field(
        description="仅列表查询时生效：按账套 id 筛选（不传则查本人有权限的全部账套）。",
        gt=0)] = None,
    status: Annotated[Optional[str], Field(
        description="仅列表查询时生效：按状态筛选（PENDING / APPLIED / REJECTED / STALE / EXPIRED / REVOKED / ALL）。")] = None,
    limit: Annotated[int, Field(
        description="仅列表查询时生效：最多返回多少条（默认 20，上限 50）。",
        ge=1, le=50)] = 20,
) -> ProposalResult:
    """查单张提案状态与回执，或列出本人近期提案摘要。

    对外说明见装饰器上的 ``_DESC_GET``（它才是发布给 agent 的那一份）。
    """
    tc = current_tool_context(ctx)
    api = _proposal_api()
    if proposal_id:
        proposal = api.read_proposal(tc.principal, proposal_id)
        return envelope(ProposalResult, caliber="proposal",
                        notes=_notes_for(proposal), proposal=proposal)
    items = api.list_my_proposals(
        tc.principal, book_id=book_id, status=status, limit=limit)
    tc.count(len(items))
    # 列表模式没有本次特有的事实：条数就是 items 的长度，排序与「摘要 vs 详情」
    # 的分工写在工具说明里。
    return envelope(ProposalResult, caliber="proposal", notes=[], items=items)


_DESC_ACCOUNTING = (
    "提交一笔账务变更（删除凭证、科目维护、记账/反记账、凭证整理、结转损益、"
    "结账/反结账）。**返回有两种结局，由服务端按密码策略决定，不是你能选的**："
    "免身份验证的动作（记账/反记账、结转损益、结账/反结账、科目创建/删除、"
    "无余额的科目改名、科目改编码、距今不超过 2 个月的凭证整理）"
    "**当场直接执行并落库**，返回 status=APPLIED "
    "与逐动作回执，**没有审核链接，也不需要用户确认**；"
    "需要身份验证的动作（删除凭证、有余额的科目改名、距今超过 2 个月的整理）"
    "只生成一张待审提案，**业务数据一个数都没变**，返回 status=PENDING 与 "
    "review_url，要令牌绑定的本人登录复核密码确认后才落库。"
    "operations 是动作列表（最多 20 个），**一份只能包含一种动作族**，每个动作是一个对象："
    "delete_voucher（voucher_ids）、"
    "create_subject（year, code, name, category, direction, parent_id, carry_forward；"
    "**category 五选一**：ASSET / LIABILITY / EQUITY / COST / PROFIT，"
    "direction 取 DEBIT（借）或 CREDIT（贷））、"
    "rename_subject / recode_subject / delete_subject（year, subject_id，改名带 name，"
    "改编码带 code；**code 写成字符串或数字都行**，服务端一律归一成字符串）、"
    "post_vouchers / unpost_vouchers（voucher_ids；**执行回执里的 vouchers[] 会直接返回最新 version**，"
    "反记账后可直接拿去修改凭证，不必再查一次 search_vouchers）、"
    "organize_vouchers（period_code；strategy 取 SORT_DATE 或 RENUM；"
    "**支持在同一份提案里传多个不同 period_code 批量整理**，含超 2 个月期间时只需一次确认）、"
    "carry_forward_profit（period_code）、"
    "close_period（period_code, auto_post；**auto_post=true 会把该期及其之前"
    "所有未结账期间的未记账凭证先记上账再结账**）、unclose_period（period_code）。"
    "科目动作必须显式给科目所属年度；整理、结转、结账/反结账必须显式给目标期间。"
    "未知动作或多余字段一律拒绝。"
    "返回里 requires_password 与 password_reason 由**服务端**计算：删除凭证、"
    "有余额的科目改名、与当前月份相差超过 2 个月的整理需要密码；改编码有余额或"
    "本年有已记账凭证时直接禁止（密码不能覆盖）；其余动作免密码、**直接执行**。"
    "**执行的是服务端冻结的预览，不是这份原始入参。**"
    "idempotency_key 是可选幂等键：同一个请求重试要用同一个键。"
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
    book_id: BookId,
    operations: Annotated[list[dict[str, Any]], Field(
        description=("动作列表（最多 20 个，且只能同属一个动作族）。"
                     "每个动作的 action 见工具说明；科目动作显式给 year，"
                     "整理/结转/结账/反结账显式给 period_code（整理支持多期间批量）。"
                     "科目编码 code 写成字符串或数字都行，服务端归一成字符串。"),
        min_length=1, max_length=20)],
    reason: Annotated[str, Field(
        description="变更依据（你提供的说明，不是系统校验结论）。",
        min_length=1, max_length=500)],
    idempotency_key: IdempotencyKey = None,
) -> ProposalResult:
    """提交一笔账务变更。

    免身份验证的动作**直接执行**；需要身份验证的动作生成一张待审提案。
    对外说明见装饰器上的 ``_DESC_ACCOUNTING``。
    """
    tc = current_tool_context(ctx)
    require_book(tc, book_id)
    require_accounting_propose_capability(tc.db, tc.principal)
    api = _accounting_api()
    key = (str(idempotency_key) if idempotency_key is not None
           else f"auto-{secrets.token_urlsafe(12)}")
    payload = api.AccountingProposalIn(
        book_id=book_id,
        idempotency_key=key,
        reason=reason,
        operations=operations,
    )
    proposal = api.create_accounting_proposal(tc.principal, payload)
    tc.count(len(operations))
    return envelope(ProposalResult, caliber="proposal",
                    notes=_notes_accounting(proposal), proposal=proposal)


def register(server) -> None:
    """把这一组工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（装饰器上的常量）—— 不在这里另写一份。
    """
    for fn, title in (
        (propose_voucher_changes, "提交凭证修改提案"),
        (propose_accounting_changes, "提交账务变更"),
    ):
        add_proposal_tool(server, fn, name=fn.__name__, title=title)
    # 查提案是纯读（只读提案行、按本人收敛），按只读注解注册。
    add_readonly_tool(server, get_change_proposal,
                      name=get_change_proposal.__name__, title="查提案状态")


__all__ = ["get_change_proposal", "propose_accounting_changes",
           "propose_voucher_changes", "register"]
