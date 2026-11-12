"""给 ``subject.parent_id`` 建单列索引。

Revision ID: 0054_subject_parent_index
Revises: 0053_profit_carry_forward
Create Date: 2026-11-12

**这一条修的是什么。**

``subject`` 的索引只有一条复合的 ``ix_subject_book_year_tree (book_id, year,
parent_id, sort_no)`` —— ``parent_id`` 排在**第三位**，所以「只按 parent_id
查」的语句**用不上它**。而这恰恰是系统里最频繁的一类查询：

* ``fn_subject_leaf_guard``：``subject`` 表上的 BEFORE INSERT OR UPDATE
  **行级**触发器，每插入/更新一个科目就跑一次它的 EXISTS；
* ``api/subjects.py``：改父级、删科目、重算叶子标记那几处的 N+1 式子查询
  （每层循环一次）。

生产实测（25 天累计，``pg_stat_*`` 从未 reset）：

    subject.seq_scan   46,264
    subject.n_tup_ins  39,114      ← 科目导入 + 年结复制
    subject.n_tup_upd  11,642

末级科目占 88.4%，39,114 × 88.4% ≈ 34,566，再加 UPDATE 的 11,642，
合计 46,208 —— 与 46,264 几乎一一对应。也就是说这 46k 次全表扫
（按今天的 22,962 行算，约 **1.0 G 行**）**基本上全来自这个触发器**，
而不是读请求。

EXPLAIN 实测（同一条 EXISTS）::

    Seq Scan on subject c  (cost=0.00..986.03 rows=6 width=4)
      Filter: (parent_id = 12345)
      Rows Removed by Filter: 22962
      Execution Time: 5.769 ms

**为什么是加索引，而不是改触发器的查询条件。** 一度想把 EXISTS 改成
「同账套同年度」（``c.book_id = NEW.book_id AND c.year = NEW.year``）——
那样能走 ``ix_subject_book_year_tree`` 的 Index Only Scan（1.64 ms、0 堆行），
语义上也站得住（父子同年度由 ``fn_subject_parent_year_guard`` 保证）。

但那条路走不通：``db_init.sql`` 那个触发器总装脚本**也会跑在没有 ``year``
列的 schema 上**（迁移 0032 之前的库）。PL/pgSQL 的函数体在 CREATE 时
**不检查列**，所以改完之后不报语法错，而是**运行时**才炸 ——
``column c.year does not exist``（迁移 0031 的 scratch 用例就是这么挂的）。
**触发器逻辑一个字都不动、只加索引，没有这个面。**

**语义零风险**：索引只改变「怎么找到行」，不改变「找到哪些行」。

**降级**是删索引 —— 触发器逻辑本来就没被改过。
"""
from __future__ import annotations

from alembic import op

revision = "0054_subject_parent_index"
down_revision = "0053_profit_carry_forward"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_subject_parent ON subject (parent_id)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_subject_parent")
