"""科目编码守卫改为「已记账余额 / 本年 POSTED 凭证」判据。

Revision ID: 0056_subject_write_guards
Revises: 0055_mcp_proposals
Create Date: 2026-11-14

第二阶段（用户 2026-11-14 确认）把改编码禁令从「本年有非零发生额」改成：

* 本科目**所属年度**的整棵子树存在 **POSTED** 凭证（存在性，不按净额，
  零额/冲销后净额为 0 也算）；或
* 子树存在非零期初余额（没有 POSTED 时余额就等于期初）。

未记账的非零发生额不再单独构成改编码禁令 —— 它仍是真实引用，删除科目时
照样挡住。应用层判据同步在 ``app/accounting/subjects.py``。

**做法与 0005 / 0007 / 0010 / 0031 相同：重放 db_init.sql，不手抄触发器。**
手抄一份就会和 db_init.sql 分叉，而分叉正是 P1-9 / P2-33 的病根。
"""
from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0056_subject_write_guards"
down_revision = "0055_mcp_proposals"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "app" / "core" / "db_init.sql"

#: 0055 时代的守卫定义，只用于 downgrade。升级方向永远读 db_init.sql。
_OLD_FN_SUBJECT_GUARD = """
CREATE OR REPLACE FUNCTION fn_subject_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.code IS DISTINCT FROM OLD.code THEN
        IF EXISTS (
            WITH RECURSIVE sub AS (
                SELECT s.id, 0 AS depth
                FROM subject s
                WHERE s.id = OLD.id
                UNION ALL
                SELECT c.id, sub.depth + 1
                FROM subject c
                JOIN sub ON c.parent_id = sub.id
                WHERE c.book_id = OLD.book_id
                  AND c.year = OLD.year
                  AND sub.depth < 32
            )
            SELECT 1
            FROM entry e
            JOIN period p ON p.book_id = e.book_id AND p.ord = e.period_ord
            WHERE e.book_id = OLD.book_id
              AND e.subject_id IN (SELECT id FROM sub)
              AND e.amount <> 0
              AND p.year = OLD.year
        ) THEN
            RAISE EXCEPTION '科目 % 本年度已有发生额，不能修改编码', OLD.code
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    IF TG_OP = 'UPDATE'
       AND (NEW.direction IS DISTINCT FROM OLD.direction
         OR NEW.category IS DISTINCT FROM OLD.category) THEN
        IF EXISTS (SELECT 1 FROM entry WHERE subject_id = OLD.id) THEN
            RAISE EXCEPTION '科目 % 已被凭证使用，不能修改类别/余额方向', OLD.code
                USING ERRCODE = 'check_violation';
        END IF;
    END IF;
    RETURN NEW;
END; $$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    # db_init.sql 是 psql 风格 DDL（分号与 $$），不能走参数化通道。
    raw = op.get_bind().connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(SQL_FILE.read_text(encoding="utf-8"))


def downgrade() -> None:
    # 同样走裸 DBAPI 游标：函数体里的 ``%`` 会被参数化通道当成占位符。
    raw = op.get_bind().connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(_OLD_FN_SUBJECT_GUARD)
