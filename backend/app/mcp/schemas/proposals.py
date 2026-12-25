"""受控写入提案与执行回执出参模型。"""
from __future__ import annotations
from typing import Any, Optional
from pydantic import Field, model_serializer
from app.mcp.schemas.common import McpResult, _Row


class ProposalOperationRow(_Row):
    """提案里的**一个动作**。

    ``before`` 是修改前的原值（新增时为 null —— 「尚不存在」不能画成空白），
    ``after`` 是拟保存的值。**两者都由服务端从库里读出来生成**，agent 不能
    自报「修改前」。
    """

    action: str = Field(default="", description="动作：create_voucher 新增 / update_voucher 修改 / "
                                                "delete_voucher / create_subject / rename_subject / "
                                                "recode_subject / delete_subject / post_vouchers / "
                                                "unpost_vouchers / organize_vouchers / "
                                                "carry_forward_profit / close_period / unclose_period")
    voucher_id: Optional[int] = Field(default=None, description="修改/删除凭证时是原凭证 id；其余为 null")
    before: Optional[dict[str, Any]] = Field(
        default=None, description="动作前的完整业务快照（新增时为 null）")
    after: Optional[dict[str, Any]] = Field(
        default=None, description="拟执行的完整业务快照（**尚未保存**）")
    impact: Optional[dict[str, Any]] = Field(
        default=None, description="该动作的完整影响范围（释放的占用、号段变化、期间链等）")

class ProposalView(_Row):
    """一张提案。

    **这不是一张凭证。** 它是「想改什么」的冻结快照 —— 要身份验证的动作，
    业务数据在用户本人于网页上确认之前**一个数都不会变**。
    **例外是 AI 直接执行的动作**（``executed_directly=true``）：那些动作
    免身份验证，调用即落库，**没有等任何人确认**。
    """

    id: str = Field(default="", description="提案号（高熵随机串，只用于定位，不是授权凭证）")
    idempotency_key: str = Field(
        default="", description="这张提案占用的幂等键：同键同内容重试会回到本张；"
                                 "同键异内容时服务端会自动换一把新键（见 rekeyed_from）")
    rekeyed_from: Optional[dict[str, Any]] = Field(
        default=None,
        description="仅在「你传的幂等键已用于另一份内容不同的提案、服务端已自动换键」时出现："
                    "{idempotency_key(你传的旧键), proposal_id(旧提案号), status(旧提案当前状态), "
                    "can_confirm, new_idempotency_key(以后重试请用的新键), created_new_proposal}。"
                    "不要再拿旧键重试")
    book_id: int = Field(default=0, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    company_name: str = Field(
        default="", description="公司主体名（与账套名不同：一本账挂在某个公司名下）")
    period_code: str = Field(
        default="", description="提案范围：单月为 YYYY-MM；年度提案为 YYYY；纯科目提案为空")
    periods: list[str] = Field(
        default_factory=list,
        description="实际覆盖的期间（YYYY-MM，按先后排）。年度提案只列真正有动作的月份")
    format_version: int = Field(
        default=1, description="提案格式：1 = 首期凭证提案（确认后保存为未锁定凭证，可继续修改或删除）；"
                                "2 = 第二阶段账务变更（记账/结转/结账等，可能已直接执行）")
    action_family: Optional[str] = Field(
        default=None, description="动作族：VOUCHER_EDIT / VOUCHER_DELETE / SUBJECT / "
                                  "VOUCHER_STATUS / ORGANIZE / CARRY_FORWARD / PERIOD_STATUS")
    requires_password: bool = Field(
        default=True, description="本次确认是否需要复核当前密码（由服务端计算，调用方不能指定）")
    password_reason: str = Field(
        default="", description="为什么需要/不需要复核密码（简短原因，绑定预览摘要）")
    token_name: str = Field(default="", description="来源 MCP 密钥名")
    status: str = Field(default="", description="提案状态：PENDING 待审核 / APPLIED 已执行 / "
                                                 "REJECTED 已驳回 / STALE 已失效 / EXPIRED 已过期 / "
                                                 "REVOKED 已撤销")
    can_confirm: bool = Field(default=False, description="此刻是否可以确认执行")
    blocked_reason: Optional[str] = Field(
        default=None, description="不能确认的原因（可确认时为 null）")
    preview_digest: str = Field(default="", description="预览摘要（确认时必须原样回传）")
    review_url: Optional[str] = Field(
        default=None, description="审核链接（**只定位，不授权**；要本人登录后复核密码才能执行）。"
                                  "AI 直接执行的动作没有链接（null）")
    executed_directly: bool = Field(
        default=False, description="这一份是否由 AI 直接执行（服务端判定免身份验证，"
                                   "没有等人确认就落库了）")
    created_at: Optional[str] = Field(default=None, description="创建时刻")
    expires_at: Optional[str] = Field(default=None, description="过期时刻（到期后不可执行）")
    reason: str = Field(default="", description="AI 提供的变更依据（**非系统校验结论**）")
    operations: list[ProposalOperationRow] = Field(
        default_factory=list, description="这张提案包含的动作")
    operations_truncated: int = Field(
        default=0, description="动作列表被省略的条数（大提案只内联前若干条，"
                               "完整对照请打开 review_url）")
    result: list[dict[str, Any]] = Field(
        default_factory=list, description="执行回执里的凭证快照（未执行时为空）")
    result_truncated: int = Field(
        default=0, description="执行回执被省略的条数（大提案只内联前若干条）")
    error: Optional[dict[str, Any]] = Field(
        default=None, description="提案自身的结构化错误（未出错时为 null）")
    similar_proposals: list[dict[str, Any]] = Field(
        default_factory=list, description="同账套内容相近的其它提案摘要（供用户分辨，不自动合并）")
    order_warnings: list[str] = Field(
        default_factory=list,
        description="日期倒序提醒（存在补录更早日期凭证时出现，提示确认后记账/结账前执行整理）")

    @model_serializer(mode="wrap")
    def _omit_optional_meta(self, handler):
        data = handler(self)
        if not data.get("order_warnings"):
            data.pop("order_warnings", None)
        if data.get("rekeyed_from") is None:
            data.pop("rekeyed_from", None)
        return data

class ProposalSummary(_Row):
    """列表里的一张提案：**够定位、够看清状态**，不含动作与回执明细。

    摘要与详情分工：摘要回答「我提的那几张现在怎么样了」—— 定位（id、账套、
    期间）、状态（status / can_confirm / blocked_reason）、规模
    （operation_count）与出处（reason / 时间）；要看某一行的前后对照、执行
    回执与相近提案提示，带 id 查详情。

    ``can_confirm`` 在这里是**粗判**：只看状态、功能开关、令牌与账套权限。
    「冻结依赖是否已过期」（余额、引用、期间被别的操作动过）要按当前库把
    整份预览重演一遍，几十行逐张做就是几十次预演 —— 那件事交给详情与确认接口，
    也正是它俩存在的意义。
    """

    id: str = Field(default="", description="提案号（高熵随机串，只用于定位，不是授权凭证）")
    book_id: int = Field(default=0, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    company_name: str = Field(default="", description="公司主体名")
    period_code: str = Field(
        default="", description="提案范围：单月为 YYYY-MM；年度提案为 YYYY；纯科目提案为空")
    periods: list[str] = Field(
        default_factory=list, description="实际覆盖的期间（YYYY-MM，按先后排）")
    action_family: Optional[str] = Field(
        default=None, description="动作族：VOUCHER_EDIT / VOUCHER_DELETE / SUBJECT / "
                                  "VOUCHER_STATUS / ORGANIZE / CARRY_FORWARD / PERIOD_STATUS")
    status: str = Field(default="", description="提案状态：PENDING / APPLIED / REJECTED / "
                                                "STALE / EXPIRED / REVOKED")
    can_confirm: bool = Field(
        default=False, description="此刻是否可以确认（**粗判**：只含状态、开关、令牌与权限，"
                                   "依赖是否过期以详情为准）")
    blocked_reason: Optional[str] = Field(
        default=None, description="不能确认的原因（可确认时省略）")
    executed_directly: bool = Field(
        default=False, description="是否由 AI 直接执行（免身份验证，没有等人确认就落库）")
    review_url: Optional[str] = Field(
        default=None, description="审核链接（只定位，不授权；直接执行的动作没有，省略）")
    created_at: Optional[str] = Field(default=None, description="创建时刻")
    expires_at: Optional[str] = Field(default=None, description="过期时刻")
    reason: str = Field(default="", description="AI 提供的变更依据（**非系统校验结论**）")
    operation_count: int = Field(default=0, description="动作总数")
    error: Optional[dict[str, Any]] = Field(
        default=None, description="提案自身的结构化错误（没出错时省略）")

    @model_serializer(mode="wrap")
    def _omit_absent(self, handler):
        data = handler(self)
        for key in ("blocked_reason", "review_url", "error"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

class ProposalResult(McpResult):
    """提案工具的出参。

    **单张提案放在 ``proposal`` 里**，列表查询（不传 ``proposal_id``）放在 ``items`` 里，
    均不铺到顶层 —— 顶层 ``error`` 是**工具自己的**结构化错误回执，提案自己的失败原因在
    ``proposal.error``，两件事不能抢同一个键。
    """

    proposal: Optional[ProposalView] = Field(default=None, description="单张提案快照（列表查询时为空）")
    items: list[ProposalSummary] = Field(
        default_factory=list, description="提案列表摘要（单张查询时省略）")

    @model_serializer(mode="wrap")
    def _omit_unused_branch(self, handler):
        data = handler(self)
        if data.get("proposal") is not None and not data.get("items"):
            data.pop("items", None)
        elif data.get("proposal") is None and "items" in data:
            data.pop("proposal", None)
        return data
