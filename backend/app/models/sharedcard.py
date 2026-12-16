"""共享卡对账的七张表，外加一张授权表。

**这个模块解决的是「一张卡被多个账套共用」**：用户有 10 个账套，用的其实是
同一张银行卡（科目编码还不一样），而这张卡只有一份对账单。宿主自己的流水
对账线处理不了这件事 —— 它的对账单绑在「账套 × 科目 × 期间」上，一张卡在
10 个账套各绑一次，每本账都会拿到一份完整的流水，同一笔钱被记 10 次。

**这七张表从前住在插件的表空间里**（``plugin_275b391c351a_*``），2026-11-22
起是宿主的一等公民（迁移 0061 改名）。**表名为什么改**：插件表的 ``cleanup``
端点按 ``plugin_<digest>_`` 前缀 DROP 表 —— 沿用旧名就等于给宿主数据留了一把
上了膛的枪（见 ``docs/共享卡内化与插件平台取舍_20261122.md`` 风险 6）。

**七张表分两层，与从前一模一样**：

* :class:`SharedCardCard`（**用户作用域**）—— 卡本身：名称、银行、账号尾号、
  允许承载它的现金科目族。它是跨账套的**配置**，归创建它的人所有。
* 其余六张都是**账套作用域**：一行落在某本账里。

**为什么流水行与对账单是账套表而不是全局表**：全局表不得含 ``book_id``，
也不该存账套业务数据。一份对账单与它的每一行都是**业务数据** —— 它们必须有
明确的归属账套（「这份对账单是替哪本账上传的」），这样账套级备份/导出才覆盖
得到它们。

**归属放在账套表里，账套即目标账套**：一行流水归到哪本账，那一行就落在
那本账的 ``alloc`` 表里。

**科目一律存编码不存 ``subject_id``**：科目表每个年度各有一份，跨账套、
跨年度的 id 根本不是一回事（迁移 0032）。存编码，各账套各自解析。

**授权表 :class:`SharedCardAccess` 是「保留显式授权」那条路的落点**：插件时代
共享卡是「管理员逐个授权」的（``access_default='none'``），插件平台一撤，
这道门得由宿主自己守 —— 语义不变，就不会有「突然多看到数据」的风险。
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = [
    "SharedCardCard", "SharedCardMember", "SharedCardRule", "SharedCardStmt",
    "SharedCardRow", "SharedCardAlloc", "SharedCardRecon", "SharedCardAccess",
    "RECON_KINDS", "ALLOCATED", "PRESCREENED", "LEGACY_VOUCHERED",
]

#: 核对记录的四种形态。
#:
#: * ``GROUP`` —— 一次确认留下的核对组（多对多）。
#: * ``CLAIM`` —— 组里的一笔占用（银行流水**或**分录，一行占一边）。
#: * ``HISTORY`` —— 撤销过的历史证据（只追加，不删）。
#: * ``OWNER`` —— 归属转移的留痕。
RECON_KINDS = ("GROUP", "HISTORY", "CLAIM", "OWNER")

#: 归属行的状态。
ALLOCATED = "ALLOCATED"        # 已归属（人工指定）
#: **初筛归属**：由「按金额初筛」自动写下的归属。
#:
#: **为什么单独一个状态而不是复用 ``ALLOCATED``**：人工指定的归属是**人的决定**，
#: 初筛的归属是**机器从账上找到的证据**。两者的可信度不同，用户复核时看的
#: 也不一样 —— 前者要问「对不对」，后者要问「准不准」。
PRESCREENED = "PRESCREENED"
#: **历史遗留状态**：1.0.0 的插件会制证，制成的行标成这个。1.1.0 起插件不再
#: 制证，但库里可能还有这种行 —— 它们的凭证在宿主那边**真的存在**，所以凡是
#: 会改变这些行归属或内容的动作都要先挡一下。这不是「另一套制证实现」，
#: 只是一道**安全闸**。
LEGACY_VOUCHERED = "VOUCHER_POSTED"


class SharedCardCard(Base, TimestampMixin):
    """一张共享卡 —— 跨账套的**配置**，归创建它的人所有。"""

    __tablename__ = "sharedcard_card"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    #: 只存尾号：完整账号没必要进这张表。
    account_no: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    currency: Mapped[str] = mapped_column(String(8), nullable=False, server_default="CNY")
    #: 现金科目族 —— 这张卡允许承载它的科目前缀。默认 1001（库存现金）与
    #: 1002（银行存款）。
    cash_prefixes: Mapped[str] = mapped_column(String(64), nullable=False, server_default="1001,1002")
    note: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ACTIVE")
    #: **所有人可见**。默认关闭 —— 卡归创建者，只有他能看见。
    #:
    #: 打开后，**拥有这张卡全部成员账套**的其他用户也能看到这张卡（只读）。
    #: 「拥有全部成员账套」由数据层按 ``UserBook`` 判定；少一本都看不见，
    #: 因为各账套合起来才是这张卡的完整数，缺一本的视角本身就是错的。
    visible_to_all: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false()")
    #: **归属用户**。卡归创建它的人所有 —— 只有本人能看见与改动。
    #:
    #: 迁移前这张列是插件迁移加的、宿主回填的；迁到宿主后仍是同一列、同一
    #: 语义（读按它过滤，写由宿主盖上，插件改不了）。
    owner_user_id: Mapped[int | None] = mapped_column(Integer)


class SharedCardMember(Base, TimestampMixin):
    """这张卡在**本账套**用哪个现金科目承载，以及没有规则指定时用哪个对方科目。"""

    __tablename__ = "sharedcard_member"
    __table_args__ = (
        UniqueConstraint("book_id", "card_id", "subject_code",
                         name="uq_sharedcard_member_book_card_subject"),
        Index("ix_sharedcard_member_card", "card_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    card_id: Mapped[int] = mapped_column(
        ForeignKey("sharedcard_card.id", name="fk_sharedcard_member_card",
                   ondelete="RESTRICT"),
        nullable=False,
    )
    subject_code: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_name: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    #: 默认对方科目：规则没指定对方科目时用它。为空表示「这条流水暂时没有
    #: 对方科目」—— 那就不制证，进待补队列，而不是拿一个猜的科目记账。
    counterparty_code: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true()")


class SharedCardRule(Base, TimestampMixin):
    """归属规则：一行 = 「命中即归到**本**账套」（``book_id`` 即目标账套）。

    **1.2.0 起整块下线** —— 这张表还在（迁移链不改），但业务不再读写它；
    遗留行由删卡时清理。
    """

    __tablename__ = "sharedcard_rule"
    __table_args__ = (Index("ix_sharedcard_rule_card", "card_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    card_id: Mapped[int] = mapped_column(
        ForeignKey("sharedcard_card.id", name="fk_sharedcard_rule_card",
                   ondelete="RESTRICT"),
        nullable=False,
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="100")
    match_field: Mapped[str] = mapped_column(String(16), nullable=False, server_default="cp_name")
    match_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="contains")
    pattern: Mapped[str] = mapped_column(String(200), nullable=False)
    cash_subject_code: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    target_subject_code: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true()")
    note: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")


class SharedCardStmt(Base, TimestampMixin):
    """对账单：一张卡一期的文件。``book_id`` 是「替哪本账上传的」。"""

    __tablename__ = "sharedcard_stmt"
    __table_args__ = (
        UniqueConstraint("id", "book_id", name="uq_sharedcard_stmt_id_book"),
        UniqueConstraint("id", "card_id", name="uq_sharedcard_stmt_id_card"),
        # 同一张卡同一期只能有一份对账单。PostgreSQL 把 NULL 视作互不相等，
        # 所以「解析不出期间」时这道约束不拦 —— 上传时自己再挡一次。
        UniqueConstraint("book_id", "card_id", "period_start", "period_end",
                         name="uq_sharedcard_stmt_book_card_period"),
        Index("ix_sharedcard_stmt_card", "card_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    card_id: Mapped[int] = mapped_column(
        ForeignKey("sharedcard_card.id", name="fk_sharedcard_stmt_card",
                   ondelete="RESTRICT"),
        nullable=False,
    )
    period_start: Mapped[date | None] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)
    filename: Mapped[str] = mapped_column(String(256), nullable=False, server_default="")
    container: Mapped[str] = mapped_column(String(8), nullable=False, server_default="")
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    #: 原件留在宿主的数据目录里（共享卡专用子目录），这里存相对路径。
    file_path: Mapped[str] = mapped_column(String(512), nullable=False, server_default="")
    #: 格式画像：共享卡跨账套，宿主那份画像按账套隔离用不上，映射自己存，
    #: 解析时交给宿主的解析器按映射重来一遍（口径仍只有宿主一份）。
    fingerprint: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    column_mapping: Mapped[dict] = mapped_column(JSON, nullable=False)
    meta: Mapped[dict] = mapped_column(JSON, nullable=False)
    diagnosis: Mapped[list] = mapped_column(JSON, nullable=False)
    opening_balance: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    closing_balance: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    income_total: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    expense_total: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    via_ocr: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false()")
    via_merge: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false()")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="PARSED")
    parse_message: Mapped[str] = mapped_column(String(400), nullable=False, server_default="")
    #: **匹配月份范围**（存字符串 ``"2026-08,2026-09"``）：空串 = 没声明 =
    #: 跟着这份对账单自己的月份走。
    match_months: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")


class SharedCardRow(Base):
    """流水行：解析出来的原始行，**未归属**。归属在 ``alloc`` 表里。"""

    __tablename__ = "sharedcard_row"
    __table_args__ = (
        UniqueConstraint("id", "stmt_id", name="uq_sharedcard_row_id_stmt"),
        ForeignKeyConstraint(
            ["stmt_id", "book_id"],
            ["sharedcard_stmt.id", "sharedcard_stmt.book_id"],
            name="fk_sharedcard_row_stmt_book",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("book_id", "stmt_id", "seq",
                         name="uq_sharedcard_row_book_stmt_seq"),
        Index("ix_sharedcard_row_stmt", "stmt_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    stmt_id: Mapped[int] = mapped_column(Integer, nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    tx_date: Mapped[date | None] = mapped_column(Date)
    tx_time: Mapped[str] = mapped_column(String(16), nullable=False, server_default="")
    direction: Mapped[str] = mapped_column(String(8), nullable=False, server_default="UNKNOWN")
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    balance: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    purpose: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    cp_name: Mapped[str] = mapped_column(String(128), nullable=False, server_default="")
    cp_account: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    extra: Mapped[dict] = mapped_column(JSON, nullable=False)
    problems: Mapped[list] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False)


class SharedCardAlloc(Base, TimestampMixin):
    """归属 + 制证台账（合一）：一行 = 「这行归本账套，且（也许）已经记了凭证」。

    唯一约束 ``(book_id, stmt_id, row_id)`` 是幂等的落脚点 —— 同一行重复制证
    会被数据库挡住，而不是靠先查后写（那在并发下会重复记账）。
    """

    __tablename__ = "sharedcard_alloc"
    __table_args__ = (
        ForeignKeyConstraint(
            ["stmt_id", "card_id"],
            ["sharedcard_stmt.id", "sharedcard_stmt.card_id"],
            name="fk_sharedcard_alloc_stmt_card",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["row_id", "stmt_id"],
            ["sharedcard_row.id", "sharedcard_row.stmt_id"],
            name="fk_sharedcard_alloc_row_stmt",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("book_id", "stmt_id", "row_id",
                         name="uq_sharedcard_alloc_book_stmt_row"),
        Index("ix_sharedcard_alloc_stmt", "stmt_id"),
        Index("ix_sharedcard_alloc_row_stmt", "row_id", "stmt_id"),
        Index("ix_sharedcard_alloc_card", "card_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    card_id: Mapped[int] = mapped_column(
        ForeignKey("sharedcard_card.id", name="fk_sharedcard_alloc_card",
                   ondelete="RESTRICT"),
        nullable=False,
    )
    stmt_id: Mapped[int] = mapped_column(Integer, nullable=False)
    row_id: Mapped[int] = mapped_column(Integer, nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ALLOCATED")
    #: 归属依据：命中了哪条规则、命中了哪个字段 —— 用户复核时要看的是它。
    reason: Mapped[str] = mapped_column(String(400), nullable=False, server_default="")
    rule_id: Mapped[int | None] = mapped_column(Integer)
    cash_subject_code: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    subject_code: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    voucher_id: Mapped[int | None] = mapped_column(Integer)
    voucher_no: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    #: 失败原因写**宿主的原话**（如「2026-09 不在本账套的会计期间范围内」）。
    error: Mapped[str] = mapped_column(String(600), nullable=False, server_default="")


class SharedCardRecon(Base):
    """核对记录：原子占用与只追加的确认证据。

    ``GROUP`` / ``HISTORY`` / ``CLAIM`` 三种行在一次写入里落库；删组时它的
    ``CLAIM`` 行在同一事务里级联删掉，``HISTORY`` 作为证据留着。银行侧与分录
    侧的占用唯一键挡住并发或跨卡的重复核对。
    """

    __tablename__ = "sharedcard_recon"
    __table_args__ = (
        UniqueConstraint("id", "book_id", name="uq_sharedcard_recon_scope"),
        UniqueConstraint("group_key", "kind", "bank_row_id", "entry_id",
                         name="uq_sharedcard_recon_claim"),
        ForeignKeyConstraint(["root_id", "book_id"], ["sharedcard_recon.id", "sharedcard_recon.book_id"],
                              name="fk_sharedcard_recon_root", ondelete="CASCADE"),
        CheckConstraint("kind IN ('GROUP','HISTORY','CLAIM','OWNER')",
                        name="ck_sharedcard_recon_kind"),
        CheckConstraint(
            "(kind = 'CLAIM' AND root_id IS NOT NULL AND ((bank_row_id IS NULL) <> (entry_id IS NULL)))"
            " OR (kind <> 'CLAIM' AND root_id IS NULL AND bank_row_id IS NULL AND entry_id IS NULL)",
            name="ck_sharedcard_recon_shape"),
        Index("ix_sharedcard_recon_card", "card_id", "book_id", "kind"),
        # 账套删除与跨卡按账套范围查询都以 book_id 开头。
        Index("ix_sharedcard_recon_book", "book_id"),
        # 删 GROUP 头会按 (root_id, book_id) 级联 CLAIM；撤销核对组也按它清占用。
        Index("ix_sharedcard_recon_root", "root_id", "book_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    card_id: Mapped[int] = mapped_column(
        ForeignKey("sharedcard_card.id", name="fk_sharedcard_recon_card",
                   ondelete="RESTRICT"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    group_key: Mapped[str] = mapped_column(String(36), nullable=False)
    root_id: Mapped[int | None] = mapped_column(BigInteger)
    bank_row_id: Mapped[int | None] = mapped_column(
        ForeignKey("sharedcard_row.id", name="fk_sharedcard_recon_bank_row",
                   ondelete="RESTRICT"),
        unique=True,
    )
    entry_id: Mapped[int | None] = mapped_column(Integer, unique=True)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False)


class SharedCardAccess(Base):
    """谁能用共享卡 —— **保留显式授权**那条路的落点。

    插件时代共享卡是「管理员逐个授权」的（``access_default='none'``）：装上
    插件不等于能用，要管理员显式点名。插件平台撤掉之后，这道门由宿主自己守。

    **为什么照搬插件的语义而不是改成「有那本账的权限就能看」**：改成账套角色
    等于**权限语义放宽** —— 有账套权限的人会突然看到全部 10 张卡（含卡 3 的
    2,263 行流水与 6,658 条核对记录）。插件平台消失不该顺手改产品口径。
    """

    __tablename__ = "sharedcard_access"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("sys_user.id", ondelete="CASCADE"), primary_key=True)
    granted_by: Mapped[int | None] = mapped_column(
        ForeignKey("sys_user.id", ondelete="SET NULL"))
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
