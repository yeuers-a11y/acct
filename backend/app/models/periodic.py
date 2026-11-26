"""周期记账的四张表，外加一张授权表。

**这四张表从前住在插件的表空间里**（``plugin_769c8e79a72c_*``），2026-11-22
起是宿主的一等公民（迁移 0062 改名）。表名改掉的理由与共享卡一样：插件表的
``cleanup`` 端点按 ``plugin_<digest>_`` 前缀 DROP 表，沿用旧名就是给宿主数据
留了一把上了膛的枪。

**两类东西，四张表**：

* **周期规则**（:class:`PeriodicRule`）与它的**执行台账**
  （:class:`PeriodicRun`）—— 每月一笔固定支出（房租、管理费、社保…）。
* **跨期摊销**（:class:`PeriodicAmortPlan`）与它的**逐期台账**
  （:class:`PeriodicAmortRun`）—— 一笔总额分 N 期摊完。

两张台账都是**幂等的落脚点**：``(book_id, 规则/计划 id, 年, 月)`` 的唯一约束
就是闸门，「先占台账、再建凭证」这条顺序让手动执行、每日任务与结账钩子同时
命中同一期时只有第一个真的生成凭证。这条约束不能动 —— 它是「不会重复记账」
的唯一凭据。

**科目一律存编码不存 ``subject_id``**：科目表每个会计年度各有一份，存 id 会把
规则钉死在一本账、一个年度上。

**授权表 :class:`PeriodicAccess` 与共享卡同一条路**：插件时代周期记账也是
「管理员逐个授权」的（``access_default='none'``），平台撤掉之后这道门由宿主
自己守，语义不变。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin

__all__ = ["PeriodicRule", "PeriodicRun", "PeriodicAmortPlan", "PeriodicAmortRun",
           "PeriodicAccess"]


class PeriodicRule(Base, TimestampMixin):
    """一条周期规则 = 一个账套里的一项每月固定支出。

    ``entries`` 是分录模板的 JSON：每条分录各自带科目编码、方向、摘要、金额
    （摘要里可以有 ``{本月区间}`` 这类按月取值的变量）。
    """

    __tablename__ = "periodic_rule"
    __table_args__ = (
        UniqueConstraint("book_id", "name", name="uq_periodic_rule_book_name"),
        # 台账要用 (book_id, rule_id) 复合外键指向规则，所以先有同形状的唯一键：
        # 账套表之间的外键必须同时含 book_id，否则 A 账套的台账能引用 B 账套的规则。
        UniqueConstraint("book_id", "id", name="uq_periodic_rule_book_id"),
        # 原来的 ``ix_periodic_rule_book (book_id)`` 在迁移 0065 删掉了：
        # 它是上面两条唯一键的最左列，单列查询走唯一索引的等值前缀即可。
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    day_of_month: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    amount: Mapped[str] = mapped_column(String(32), nullable=False, server_default="0")
    entries: Mapped[list] = mapped_column(JSON, nullable=False)
    remark: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    attachments: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    # 起止用 ``YYYY-MM`` 字面量而不是期间序号：年月是用户自己填、宿主凭证校验
    # 必然接受的月份，零填充定长，字典序即时间序。
    start_label: Mapped[str] = mapped_column(String(7), nullable=False, server_default="")
    end_label: Mapped[str] = mapped_column(String(7), nullable=False, server_default="")
    note: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class PeriodicRun(Base):
    """执行台账：生成过一张凭证就落一行，作为「这个月已经记过」的凭据。

    凭证被用户删掉后台账仍在 —— 页面上的「撤销记账记录」才让它重新生成，
    而不是悄悄自动重记（自动重记会在用户手动删错凭证后把账又填回去）。
    """

    __tablename__ = "periodic_run"
    __table_args__ = (
        UniqueConstraint("book_id", "rule_id", "period_year", "period_month",
                         name="uq_periodic_run_period"),
        ForeignKeyConstraint(["book_id", "rule_id"],
                             ["periodic_rule.book_id", "periodic_rule.id"],
                             name="fk_periodic_run_rule", ondelete="CASCADE"),
        Index("ix_periodic_run_book_period", "book_id", "period_year", "period_month"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    rule_id: Mapped[int] = mapped_column(Integer, nullable=False)
    period_year: Mapped[int] = mapped_column(Integer, nullable=False)
    period_month: Mapped[int] = mapped_column(Integer, nullable=False)
    voucher_id: Mapped[int | None] = mapped_column(Integer)
    voucher_no: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    voucher_date: Mapped[str] = mapped_column(String(10), nullable=False, server_default="")
    amount: Mapped[str] = mapped_column(String(32), nullable=False, server_default="0")
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")
    remark: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)


class PeriodicAmortPlan(Base, TimestampMixin):
    """一条摊销计划 = 一个账套里的一笔待摊（或长期待摊），按期摊完。

    **不存「已摊」**：已摊是台账金额的和。存两份就一定会有一份是错的，而错的
    那份会算出错的摊销金额 —— 已摊在页面上现算。
    """

    __tablename__ = "periodic_amort_plan"
    __table_args__ = (
        UniqueConstraint("book_id", "name", name="uq_periodic_amort_plan_book_name"),
        UniqueConstraint("book_id", "id", name="uq_periodic_amort_plan_book_id"),
        # 原来的 ``ix_periodic_amort_plan_book (book_id)`` 在迁移 0065 删掉了
        # （同上：唯一键的最左列已经覆盖）。
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # 金额存字符串：与既有列一致，过一遍 JSON 也不会变成浮点。
    total_amount: Mapped[str] = mapped_column(String(32), nullable=False, server_default="0")
    period_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    start_label: Mapped[str] = mapped_column(String(7), nullable=False, server_default="")
    day_of_month: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    debit_code: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    credit_code: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    summary: Mapped[str] = mapped_column(String(256), nullable=False, server_default="")
    remark: Mapped[str] = mapped_column(String(120), nullable=False, server_default="")
    attachments: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    note: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    sort_no: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


class PeriodicAmortRun(Base):
    """摊销台账：每一期一行，是「这一期摊过了」的落脚点，也是幂等的闸门。"""

    __tablename__ = "periodic_amort_run"
    __table_args__ = (
        UniqueConstraint("book_id", "plan_id", "period_year", "period_month",
                         name="uq_periodic_amort_run_period"),
        ForeignKeyConstraint(["book_id", "plan_id"],
                             ["periodic_amort_plan.book_id", "periodic_amort_plan.id"],
                             name="fk_periodic_amort_run_plan", ondelete="CASCADE"),
        Index("ix_periodic_amort_run_book_period", "book_id", "period_year", "period_month"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("book.id"), nullable=False)
    plan_id: Mapped[int] = mapped_column(Integer, nullable=False)
    period_year: Mapped[int] = mapped_column(Integer, nullable=False)
    period_month: Mapped[int] = mapped_column(Integer, nullable=False)
    voucher_id: Mapped[int | None] = mapped_column(Integer)
    voucher_no: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    voucher_date: Mapped[str] = mapped_column(String(10), nullable=False, server_default="")
    amount: Mapped[str] = mapped_column(String(32), nullable=False, server_default="0")
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")
    remark: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False)


class PeriodicAccess(Base):
    """谁能用周期记账 —— 与共享卡同一个口径：**保留显式授权**。

    插件时代这里是 ``plugin_user_access``；平台撤掉之后由宿主自己守。授权名单
    由迁移 0062 照搬（含已撤销的），管理员在「系统管理 → 用户与授权」里仍能
    逐个点名（``PUT /api/system/users/{id}/extensions``）。
    """

    __tablename__ = "periodic_access"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("sys_user.id", ondelete="CASCADE"), primary_key=True)
    granted_by: Mapped[int | None] = mapped_column(
        ForeignKey("sys_user.id", ondelete="SET NULL"))
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default="now()", nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
