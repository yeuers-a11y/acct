"""MCP 受控写入提案：AI 只提提案，网页本人确认后才落业务数据。

**这张表存的是「一份被冻结的预览」，不是业务数据。**

MCP 令牌只能**创建**提案（``PENDING``），永远不能执行。执行入口只有 Web：
本人登录 + 当前密码复核 + 单事务提交。所以这张表的生命周期必须自己持久化
（多进程、重启、超时恢复都要靠它），而**提案本身一个格子都不许碰凭证**。

状态机（终态一经写入不可回退，也不允许原地改载荷）::

    PENDING ──► APPLIED      确认成功（业务变更 + 提案消费 + 审计同一个 commit）
            ├─► REJECTED     本人网页驳回（不改业务数据）
            ├─► STALE        确认时依赖变了（凭证/科目/期间/权限），必须重提
            └─► REVOKED      来源令牌失效、能力关闭、或恢复备份

``EXPIRED`` 不是写入的状态：是否过期由每次读/确认**直接按 ``expires_at``
判断**（见 ``accounting/mcp_proposals.py``）。留一个定时任务去改状态，等于
让「过期」在任务没跑的那几分钟里不成立。

**来源令牌只存整数 id + 名称快照，不做外键。** 令牌是本人可随时物理删除的
私人凭据（``api/mcp_tokens.py``），而提案是已经发生的账务审核履历 —— 删密钥
不该连带抹掉「谁提过什么、确认过没有」。``source_token_name`` 是删除之后
仍然可读的名称快照；令牌是否仍有效由执行时的强谓词现场查。
（``owner_user_id`` 同理：与 ``audit_log.user_id`` 一样不挂外键。）

**``id`` 是高熵随机串而不是自增整数。** 审核链接里只放它，它**只定位对象、
不授权**（执行仍然要登录 + 本人 + 密码）。自增 id 可枚举，会平白多一个
「猜别人的提案号」的面。
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (Boolean, CheckConstraint, DateTime, ForeignKey, Index,
                        Integer, String, Text, UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

STATUS_PENDING = "PENDING"
STATUS_APPLIED = "APPLIED"
STATUS_REJECTED = "REJECTED"
STATUS_STALE = "STALE"
STATUS_EXPIRED = "EXPIRED"
STATUS_REVOKED = "REVOKED"

#: 持久化允许的取值。``EXPIRED`` 只出现在读接口的口径里，永远不写库。
PROPOSAL_STATUSES = (
    STATUS_PENDING, STATUS_APPLIED, STATUS_REJECTED,
    STATUS_STALE, STATUS_EXPIRED, STATUS_REVOKED,
)

#: 当前冻结载荷的格式版本。载荷结构变了就 +1，旧提案仍按旧版本读。
PROPOSAL_FORMAT_VERSION = 1
#: 第二阶段动作提案的格式版本（严格动作联合、服务端密码策略）。
ACCOUNTING_PROPOSAL_FORMAT_VERSION = 2


class McpProposal(Base, TimestampMixin):
    __tablename__ = "mcp_proposal"
    __table_args__ = (
        # 幂等边界：同一枚令牌 + 同一个 idempotency_key 只允许一份提案。
        UniqueConstraint("source_token_id", "idempotency_key",
                         name="uq_mcp_proposal_token_key"),
        # 与库层同名同义（模型 == 库）。
        CheckConstraint(
            "status IN ('PENDING','APPLIED','REJECTED','STALE','EXPIRED','REVOKED')",
            name="ck_mcp_proposal_status",
        ),
        # 本人待审列表：按账套 + 本人取，新到旧。
        Index("ix_mcp_proposal_book_owner", "book_id", "owner_user_id", "created_at"),
        # 恢复备份要按状态批量作废；过期清理将来也会按它扫。
        Index("ix_mcp_proposal_status", "status"),
    )

    #: 审核链接里携带的不可枚举标识（``secrets.token_urlsafe(24)``，32 字符）。
    id: Mapped[str] = mapped_column(String(40), primary_key=True)

    book_id: Mapped[int] = mapped_column(
        ForeignKey("book.id", ondelete="CASCADE"), nullable=False)
    #: 提案归属人。**普通整数，不是外键** —— 与 ``audit_log.user_id`` 同理：
    #: 审核履历要能在「用户行已经不在了」时照样读出来，而且单账套备份恢复
    #: 不会因为目标库还没建这些用户而撞外键。有效性在创建时现场校验。
    owner_user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 来源令牌。同样是普通整数（理由同上）；令牌是否仍有效由强谓词现查。
    source_token_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    #: 令牌名称快照。令牌删了也要能回答「这是哪个 agent 提的」。
    source_token_name: Mapped[str] = mapped_column(
        String(64), default="", nullable=False)

    period_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("period.id", ondelete="CASCADE"), nullable=True)
    #: ``YYYY-MM``。冗余在提案行上，列表/详情不必再 join period。
    #: 纯科目提案没有单一期间，这里为空串。
    #: 只有 ORM 侧的 ``default``：库里的列（0055）没写过 server_default，
    #: 在这里声明一个只存在于模型里的默认值，会让模型与迁移出来的库对不上。
    period_code: Mapped[str] = mapped_column(String(16), default="", nullable=False)
    #: 动作族（第二阶段）；首期凭证新增/修改为 ``VOUCHER_EDIT`` / NULL。
    action_family: Mapped[Optional[str]] = mapped_column(String(32))
    #: 第二阶段由服务端计算的密码复核要求；首期行迁移后默认 TRUE。
    requires_password: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, server_default="true")
    #: 为什么需要密码（纯文本，绑定预览摘要）。
    password_reason: Mapped[str] = mapped_column(
        Text, default="", nullable=False, server_default="")

    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    #: 规范化请求的 SHA-256（不含 idempotency_key 本身）。同键不同载荷据此触发自动换键兜底。
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    format_version: Mapped[int] = mapped_column(
        Integer, default=PROPOSAL_FORMAT_VERSION, nullable=False,
        server_default=str(PROPOSAL_FORMAT_VERSION))

    #: AI 给出的业务理由。**纯文本展示**，不当作校验结论。
    reason: Mapped[str] = mapped_column(Text, default="", nullable=False)

    #: 冻结的操作列表：action / voucher_id / expected_version / before / after。
    #: ``after`` 是**服务端规范化后的拟保存值**，执行时只认它，不认原始 AI 输入。
    operations: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    #: 冻结的依赖快照（科目编码/名称/年度/状态、期间、凭证版本）。
    dependencies: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    #: 覆盖操作、前后值、依赖与影响说明的 SHA-256。确认请求必须原样带回。
    preview_digest: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(
        String(16), default=STATUS_PENDING, nullable=False,
        server_default=STATUS_PENDING)
    #: 执行成功后的**实际**业务快照列表（含正式凭证号）。
    result: Mapped[Optional[list]] = mapped_column(JSONB, nullable=True)
    #: 结构化失败原因（``{code, message}``），供审核页解释为什么失效。
    error: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False)
    #: 进入终态的时刻（APPLIED / REJECTED / STALE / REVOKED）。
    decided_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True)
    #: 实际确认人（快照）。首期只会是 owner 本人。
    confirmed_by: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    confirmed_user_id: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    #: 这一份是**AI 直接执行**的：服务端判定该动作免身份验证，没有等人确认
    #: 就落库了。回答「这笔改动谁拍板」时看它 —— TRUE = AI 直接执行，
    #: FALSE = 本人复核密码后确认。
    executed_directly: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, server_default="false")
