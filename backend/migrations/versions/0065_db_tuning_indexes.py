"""索引调优：调度器标记的局部索引、删 4 条冗余索引、补 3 条外键索引。

Revision ID: 0065_db_tuning_indexes
Revises: 0064_report_baseline_template
Create Date: 2026-11-26

**这一条只动索引，不动任何数据与表结构。** 降级是逐项反向执行，
无损（被删的索引由 downgrade 重建）。

## 1. ``ix_audit_task_marker`` —— 调度器幂等标记

``scheduler/service.py::claim_system_task`` 每个触发点查一次
「这个幂等键是不是已经被别的 worker 占过」：:

    WHERE action = 'SCHEDULER_SYSTEM_TASK'
      AND entity = 'scheduled_task_run'
      AND entity_id = <sha256 前缀>

``audit_log`` 是全库增长最快的表（每一次业务写都落一行），此前这条查询
没有任何索引 —— 每小时一次全表扫。代价不只是那几百毫秒：整张日志表会被
灌进 ``shared_buffers``，把 period / subject / voucher 的热页挤出去。

局部索引只覆盖调度器标记那几行（一年约 8,760 条 × 任务数），体积可忽略。
谓词里两个字面量必须与 ``scheduler/service.py`` 的常量逐字一致 ——
``tests/test_scheduler_audit_index.py`` 钉住这一点。

## 2. 删 4 条冗余索引

前缀重复：每一条都被同一张表上另一条**唯一索引的最左若干列**完全覆盖。
留着只是多维护一棵 btree（写放大 + WAL + 缓存）：

| 删掉的 | 被谁覆盖 |
|---|---|
| ``ix_entry_voucher (voucher_id)`` | ``uq_entry_voucher_line_no (voucher_id, line_no)`` |
| ``ix_bank_statement_book_subject (book_id, account_subject_id)`` | ``uq_bank_statement_book_subject_period (book_id, account_subject_id, …)`` |
| ``ix_periodic_rule_book (book_id)`` | ``uq_periodic_rule_book_id (book_id, id)`` / ``…_name (book_id, name)`` |
| ``ix_periodic_amort_plan_book (book_id)`` | ``uq_periodic_amort_plan_book_id (book_id, id)`` |

``entry`` 是全库最大的表，第一条的收益最大；其余三条是刚建出来就重复的，
早删便宜。**语义零风险**：索引只改变「怎么找到行」，不改变「找到哪些行」，
而纯前缀查询走唯一索引的等值前缀后计划不变。

## 3. 补 ``bank_statement_row`` 三条外键索引

``matched_voucher_id`` / ``matched_invoice_record_id`` / ``review_voucher_id``
都是 ``ON DELETE SET NULL`` 的外键。删一张凭证或发票记录时，PostgreSQL 要
反向找「谁引用了我」—— 没有索引就是全表扫。凭证删除是日常操作，每次扫一遍
对账单行不划算。

## 关于建索引的方式

这几条都是普通 ``CREATE INDEX``，没有用 ``CONCURRENTLY``：

* 表都不大（``audit_log`` 是本轮唯一有量的表，生产上百万行，建这条局部索引
  是一次几十秒级的扫描）；
* 普通 ``CREATE INDEX`` 持 SHARE 锁 —— **挡写不挡读**。本轮改动的另外两处
  正是 ``migrations/env.py`` 上 ``lock_timeout`` 与 ``statement_timeout``，
  所以即使排队等锁也会快速失败而不是挂住；
* ``CONCURRENTLY`` 不能在事务里跑，而恢复补跑那条路径
  （``app/core/schema_version.py::upgrade_to_head``）把连接包在外部事务里，
  Alembic 的 ``autocommit_block()`` 在那里不可用。给一条只在某条路径上能用的
  迁移，比不用它更危险。

顺带订正一条写反的注释（迁移 0037 里「CREATE INDEX 不阻塞并发写」）：
普通 ``CREATE INDEX`` **会**挡写。0037 的原文保留，只在旁边加一句更正。
"""
from __future__ import annotations

from alembic import op

revision = "0065_db_tuning_indexes"
down_revision = "0064_report_baseline_template"
branch_labels = None
depends_on = None


#: 调度器幂等标记的谓词。必须与 ``app/scheduler/service.py`` 的
#: ``SYSTEM_TASK_MARK_ACTION`` 与 ``entity="scheduled_task_run"`` 一致。
_MARKER_PREDICATE = "action = 'SCHEDULER_SYSTEM_TASK' AND entity = 'scheduled_task_run'"

_REDUNDANT = (
    "ix_entry_voucher",
    "ix_bank_statement_book_subject",
    "ix_periodic_rule_book",
    "ix_periodic_amort_plan_book",
)

_FK_INDEXES = (
    ("ix_bank_statement_row_matched_voucher", "matched_voucher_id"),
    ("ix_bank_statement_row_matched_invoice", "matched_invoice_record_id"),
    ("ix_bank_statement_row_review_voucher", "review_voucher_id"),
)


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_audit_task_marker ON audit_log (entity_id) "
        f"WHERE {_MARKER_PREDICATE}"
    )
    for name in _REDUNDANT:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    for name, column in _FK_INDEXES:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {name} ON bank_statement_row ({column})"
        )


def downgrade() -> None:
    for name, _column in _FK_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
    # 冗余索引按原声明重建 —— 回到 0064 的库形状。
    op.execute("CREATE INDEX IF NOT EXISTS ix_periodic_amort_plan_book "
               "ON periodic_amort_plan (book_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_periodic_rule_book "
               "ON periodic_rule (book_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_bank_statement_book_subject "
               "ON bank_statement (book_id, account_subject_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_entry_voucher ON entry (voucher_id)")
    op.execute("DROP INDEX IF EXISTS ix_audit_task_marker")
