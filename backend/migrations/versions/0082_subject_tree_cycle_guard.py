"""科目父子关系不能成环（迁移 0082）

Revision ID: 0082_subject_tree_cycle_guard
Revises: 0081_posted_requires_entries
Create Date: 2026-12-15

应用写入会检查“父级是不是自己的后代”，但两个并发调整可以同时看到对方旧状态，
各自把对方设为父级。账簿上卷遇到环后只能截断递归，形成余额漏算。迁移先拒绝
已有的环，再装上带年度级串行锁的库层守卫；后到写入拿到锁后会看到先到者已提交
的父子关系，无法再补上环的最后一条边。
"""
from __future__ import annotations

from alembic import op

revision = "0082_subject_tree_cycle_guard"
down_revision = "0081_posted_requires_entries"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        DO $$
        DECLARE
            bad bigint;
        BEGIN
            WITH RECURSIVE walk(id, parent_id, book_id, year, seen, cyclic) AS (
                SELECT s.id, s.parent_id, s.book_id, s.year, ARRAY[s.id], false
                  FROM subject s
                 WHERE s.parent_id IS NOT NULL
                UNION ALL
                SELECT p.id, p.parent_id, w.book_id, w.year,
                       w.seen || p.id, p.id = ANY(w.seen)
                  FROM walk w
                  JOIN subject p ON p.id = w.parent_id
                 WHERE p.book_id = w.book_id
                   AND p.year = w.year
                   AND NOT w.cyclic
            )
            SELECT count(*) INTO bad FROM walk WHERE cyclic;
            IF bad > 0 THEN
                RAISE EXCEPTION '发现 % 条科目父子路径形成循环，迁移已中止', bad
                    USING ERRCODE = 'check_violation';
            END IF;
        END
        $$;
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_subject_cycle_guard() RETURNS trigger AS $$
        DECLARE
            v_cycle boolean;
        BEGIN
            IF NEW.parent_id IS NULL THEN
                RETURN NEW;
            END IF;
            IF TG_OP = 'UPDATE'
               AND NEW.parent_id IS NOT DISTINCT FROM OLD.parent_id THEN
                RETURN NEW;
            END IF;

            PERFORM pg_advisory_xact_lock(
                hashtextextended(
                    'subject-tree:' || NEW.book_id::text || ':' || NEW.year::text, 0
                )
            );

            IF NEW.parent_id = NEW.id THEN
                RAISE EXCEPTION '科目 % 不能把自己设为上级', NEW.id
                    USING ERRCODE = 'check_violation';
            END IF;

            WITH RECURSIVE ancestors(id, parent_id, seen) AS (
                SELECT p.id, p.parent_id, ARRAY[p.id]
                  FROM subject p
                 WHERE p.id = NEW.parent_id
                   AND p.book_id = NEW.book_id
                   AND p.year = NEW.year
                UNION ALL
                SELECT p.id, p.parent_id, a.seen || p.id
                  FROM ancestors a
                  JOIN subject p ON p.id = a.parent_id
                 WHERE p.book_id = NEW.book_id
                   AND p.year = NEW.year
                   AND NOT p.id = ANY(a.seen)
            )
            SELECT EXISTS (SELECT 1 FROM ancestors WHERE id = NEW.id) INTO v_cycle;

            IF v_cycle THEN
                RAISE EXCEPTION
                    '科目 % 不能挂到自己的下级 % 下面（会形成循环）',
                    NEW.id, NEW.parent_id USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_subject_cycle_guard ON subject")
    op.execute("""
        CREATE TRIGGER trg_subject_cycle_guard
            BEFORE INSERT OR UPDATE OF parent_id ON subject
            FOR EACH ROW EXECUTE FUNCTION fn_subject_cycle_guard()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_subject_cycle_guard ON subject")
    op.execute("DROP FUNCTION IF EXISTS fn_subject_cycle_guard()")
