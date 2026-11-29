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
from typing import Annotated, Any, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field

from app.mcp.auth import (require_accounting_propose_capability,
                          require_propose_capability)
from app.mcp.schemas import ProposalResult
from app.mcp.tools.base import (BookId, add_proposal_tool, current_tool_context,
                                envelope, mcp_tool, require_book)

#: 「动作」的两种取值。**这是提案的载荷取值，不是写函数名** ——
#: 提案领域层按它区分「新增一张」与「修改一张」。
_ACTION_CREATE = "create_voucher"
_ACTION_UPDATE = "update_voucher"

#: 幂等键的入参注解。**类型是「字符串或数字」。**
#:
#: **为什么不是纯字符串。** 客户端会把「能解析成数字的字符串」自动转成 JSON
#: 数字 —— 金额那次事故的**同一个成因**。纯数字的键（时间戳、计数）到了服务端
#: 就是 int；若这里只认字符串，那把键一路拒掉，而 agent 改不掉（它写的本来
#: 就是数字）。服务端把它归一成字符串（``1735689600`` 与 ``"1735689600"`` 是
#: **同一把键**），查重按归一后的键命中同一行；摘要只覆盖载荷内容，与本键运算
#: 无关（所以「同一把键 + 同一份载荷」必得同一张提案）。
#:
#: **长度为什么不在这里管。** 联合类型上挂不了 ``min_length`` —— pydantic 会拿
#: ``len(int)`` 去比，直接抛 TypeError（不是 ValidationError，SDK 那层接不住）。
#: 长度仍由领域层那份 ``ProposalIn`` 兜着（1~128 字符），校验并没有丢。
IdempotencyKey = Annotated[Union[str, int], Field(
    description="幂等键。**同一个请求重试要用同一个键** —— "
                "换键会被当成另一批业务（会真的落两次）。"
                "写成字符串（如 \"voucher-20260308-001\"）；"
                "纯数字的键服务端照样收，归一成同一把键。")]

_DESC_PROPOSE = (
    "提交一张**待人工审核**的凭证修改提案（新增未记账凭证 / 修改未记账凭证）。"
    "**一份提案覆盖一个账套的一个会计年度**：给 year 就把这一年度里各个月的凭证"
    "放进同一张提案（每张凭证按自己的 voucher_date 落期间）；只给 period_code "
    "就是单个月。这样几十个月的历史批量改动不必拆成几十个审核链接。"
    "**提案只是提案**：返回时**尚未保存任何业务数据** —— 凭证、分录、"
    "凭证编号、发票与流水占用、科目余额**一个都没有变**，要到用户本人打开"
    "审核链接、复核密码确认之后才会落库。"
    "operations 是动作列表（最多 500 个，全部分录合计最多 5000 条），每个动作是一个对象："
    f"action 取「{_ACTION_CREATE}」（新增一张）或「{_ACTION_UPDATE}」（修改一张"
    "**未记账**凭证）；voucher_date 是凭证日期 YYYY-MM-DD，必须落在 year "
    "（或 period_code）声明的范围内；entries 是分录数组，每条 "
    "{subject_id, direction, amount, summary}，"
    "subject_id 用 find_subjects（**only_leaf=true**）查到的**末级科目** id —— "
    "父科目 id 会在执行时被拒；"
    "direction 取 DEBIT（借）或 CREDIT（贷），amount 是**金额**"
    "（如 1200.00；写成字符串或数字都行，服务端一律归一成两位小数的字符串；"
    "最多两位小数，超过两位小数的写法会被拒，不会被静默改数；"
    "不收千分位、货币符号与单位；单笔绝对值不超过 9999999999999.99 元）；"
    "summary 是这条分录的摘要；"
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
    "periods 是这张提案实际涉及的期间，"
    "operations[].before/after 是原值与拟保存值的对照快照"
    "（动作多时这里只内联前 50 条，operations_truncated 写明省掉几条，"
    "完整对照在审核页里）。"
    "修改动作把日期改到另一个月时，凭证号由系统按**目标期间**重新发号，"
    "所以 after 里这张的 voucher_no 是 null —— 那不是「号被清空」。"
    "提案**有效期 30 分钟**（从创建起算，过期时刻在 expires_at 里）："
    "过期后确认会被拒，要重新提交就**换一把 idempotency_key** —— "
    "同一把键拿回的是同一张已过期的提案（同一把键配不同内容会被直接拒）。"
    "**确认后保存的是未记账凭证 —— 那不等于已记账，也不会触发任何付款。**"
    "**已记账（POSTED）的凭证不能修改**：提交时服务端就会用 bad_request 挡下并"
    "指明是哪一张。要改它，先走 propose_accounting_changes 的 unpost_vouchers "
    "反记账，再按重新查到的 version 提交修改 —— 别指望传一个旧 version 就能改。"
)

_DESC_GET = (
    "查一张提案现在的状态：提案还在不在、能不能确认、有没有被驳回或失效、"
    "执行回执是什么。"
    "提案号来自 propose_voucher_changes 或 propose_accounting_changes 的返回值；"
    "**只能查本令牌来源的提案**，别人的提案一律查不到。"
    "回执里要分清两件事：**还没执行**（PENDING，业务数据**未变**；"
    "REJECTED / STALE / EXPIRED / REVOKED 也是没执行）与**已经执行**"
    "（APPLIED）。已执行还要再分两种：**executed_directly=true** 是 AI 按"
    "服务端规则直接执行的，**业务数据已经变了**（不需要人确认）；"
    "executed_directly=false 是本人复核密码后执行的 —— 第一期保存的是"
    "**未记账**凭证（**不等于已记账**），第二期是记账、结转、结账这类动作，"
    "**已经记账、已经结转、已经结账**。"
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
    2. 确认后保存的是**未记账**凭证，不等于已记账；
    3. 重试要用**同一个**幂等键。
    """
    status = str(proposal.get("status") or "")
    # notes[0] 按状态说：一张**已经执行**的提案再说「尚未保存任何业务数据」，
    # 跟下一条「业务数据已保存」自相矛盾。
    if status == "PENDING":
        notes = [
            "这是一张**待人工审核的提案**：**尚未保存任何业务数据** —— "
            "凭证、分录、凭证编号、占用与余额全都还是原样。",
            "请把 review_url 交给用户，由**令牌绑定的本人**登录后打开、"
            "左右对照原值与拟保存值、复核密码后确认；"
            "确认后保存为**未记账**凭证（**不等于已记账**，也不会触发付款）。",
        ]
    elif status == "APPLIED":
        notes = [
            "这张提案**已经执行**：业务数据已保存为**未记账**凭证"
            "（**仍未记账**），result 里是实际保存的凭证快照。",
        ]
    elif status == "REJECTED":
        notes = ["这张提案**已被本人驳回**，业务数据未变。"]
    else:
        notes = [
            f"这张提案当前状态是 {status or '未知'}，**不可执行**，业务数据未变。",
        ]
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
    idempotency_key: IdempotencyKey,
    operations: Annotated[list[dict[str, Any]], Field(
        description=("动作列表（最多 500 个）。每个动作是一个对象："
                     f"action 取「{_ACTION_CREATE}」（新增一张）或"
                     f"「{_ACTION_UPDATE}」（修改一张未记账凭证）；"
                     "voucher_date 是 YYYY-MM-DD；"
                     "entries 是分录数组，每条 {subject_id, direction, amount, summary}"
                     "（direction 取 DEBIT/CREDIT，amount 是金额，字符串或数字"
                     "都行，服务端归一成两位小数的字符串）；"
                     "**remark 不给就沿用原值**（修改时），"
                     "要显式清空备注才传空串 —— "
                     "只改金额的提案不该顺手抹掉原来的备注；"
                     f"「{_ACTION_UPDATE}」另需 voucher_id 与 expected_version。"),
        max_length=500)],
    reason: Annotated[str, Field(
        description="变更依据（**你提供的说明，不是系统校验结论**）。",
        min_length=1, max_length=500)],
    year: Annotated[Optional[int], Field(
        description="会计年度（如 2026）。给出它时，一份提案可以包含这一年度"
                    "任何一个月的凭证 —— 每张凭证按 voucher_date 落各自的期间。"
                    "与 period_code 至少给一个。",
        ge=1900, le=9999)] = None,
    period_code: Annotated[Optional[str], Field(
        description="单个月，格式 YYYY-MM（如 2026-11）。只用它时提案只包含"
                    "这一期；同时给 year 时这一期必须属于该年度。"
                    "与 year 至少给一个（给 year 才能跨月批量）。",
        min_length=4, max_length=7)] = None,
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
        year=year,
        period_code=period_code,
        # 数字形态的键归一成字符串 —— 归一在查重之前，``1735689600`` 与
        # ``"1735689600"`` 是同一把键（摘要只覆盖载荷，不看键）。
        idempotency_key=str(idempotency_key),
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
                    notes=_notes_for(proposal), proposal=proposal)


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
    "operations 是动作列表，**一份只能包含一种动作族**，每个动作是一个对象："
    "delete_voucher（voucher_ids）、"
    "create_subject（year, code, name, category, direction, parent_id, carry_forward；"
    "**category 五选一**：ASSET / LIABILITY / EQUITY / COST / PROFIT，"
    "direction 取 DEBIT（借）或 CREDIT（贷））、"
    "rename_subject / recode_subject / delete_subject（year, subject_id，改名带 name，"
    "改编码带 code；**code 写成字符串或数字都行**，服务端一律归一成字符串）、"
    "post_vouchers / unpost_vouchers（voucher_ids）、"
    "organize_vouchers（period_code，单期；strategy 取 SORT_DATE 或 RENUM）、"
    "carry_forward_profit（period_code）、"
    "close_period（period_code, auto_post；**auto_post=true 会把该期及其之前"
    "所有未结账期间的未记账凭证先记上账再结账**）、unclose_period（period_code）。"
    "科目动作必须显式给科目所属年度；整理、结转、结账/反结账必须显式给目标期间。"
    "未知动作或多余字段一律拒绝。"
    "返回里 requires_password 与 password_reason 由**服务端**计算：删除凭证、"
    "有余额的科目改名、与当前月份相差超过 2 个月的整理需要密码；改编码有余额或"
    "本年有已记账凭证时直接禁止（密码不能覆盖）；其余动作免密码、**直接执行**。"
    "**执行的是服务端冻结的预览，不是这份原始入参。**"
    "idempotency_key 是幂等键：同一个请求重试要用同一个键。"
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
    # notes[0] 按状态说：已经执行的提案不能说「尚未保存任何业务数据」。
    if status == "PENDING":
        # PENDING 必然是要密码的：免身份验证的动作当场就执行了，不会留待审。
        notes = [
            "这是一张**待人工审核的账务变更提案**：尚未保存任何业务数据。",
            "请把 review_url 交给用户本人登录后审核、复核当前密码后确认；"
            "确认后才会落库。",
        ]
    elif status == "APPLIED":
        notes = ["这张提案已经执行，result 里是逐动作的实际回执。"]
    elif status == "REJECTED":
        notes = ["这张提案已被本人驳回，业务数据未变。"]
    else:
        notes = [f"这张提案当前状态是 {status or '未知'}，不可执行，业务数据未变。"]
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
    idempotency_key: IdempotencyKey,
    operations: Annotated[list[dict[str, Any]], Field(
        description=("动作列表（最多 20 个，且只能同属一个动作族）。"
                     "每个动作的 action 见工具说明；科目动作显式给 year，"
                     "整理/结转/结账/反结账显式给 period_code。"
                     "科目编码 code 写成字符串或数字都行，服务端归一成字符串。"),
        min_length=1, max_length=20)],
    reason: Annotated[str, Field(
        description="变更依据（你提供的说明，不是系统校验结论）。",
        min_length=1, max_length=500)],
) -> ProposalResult:
    """提交一笔账务变更。

    免身份验证的动作**直接执行**；需要身份验证的动作生成一张待审提案。
    对外说明见装饰器上的 ``_DESC_ACCOUNTING``。
    """
    tc = current_tool_context(ctx)
    require_book(tc, book_id)
    require_accounting_propose_capability(tc.db, tc.principal)
    api = _accounting_api()
    payload = api.AccountingProposalIn(
        book_id=book_id,
        # 数字形态的键归一成字符串（同一个客户端每次转法一样 ⇒ 同一把键）。
        idempotency_key=str(idempotency_key),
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
        (get_change_proposal, "查提案状态"),
    ):
        add_proposal_tool(server, fn, name=fn.__name__, title=title)


__all__ = ["get_change_proposal", "propose_accounting_changes",
           "propose_voucher_changes", "register"]
