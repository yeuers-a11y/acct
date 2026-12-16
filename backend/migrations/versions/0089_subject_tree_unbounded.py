"""科目子树守卫不再按固定层数截断（迁移 0089）

Revision ID: 0089_subject_tree_unbounded
Revises: 0088_bank_statement_sources
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

revision = "0089_subject_tree_unbounded"
down_revision = "0088_bank_statement_sources"
branch_labels = None
depends_on = None


UNBOUNDED_FUNCTION = """
    CREATE OR REPLACE FUNCTION fn_subject_guard() RETURNS trigger AS $$
    BEGIN
        IF TG_OP = 'UPDATE' AND NEW.code IS DISTINCT FROM OLD.code THEN
            IF EXISTS (
                WITH RECURSIVE sub AS (
                    SELECT s.id FROM subject s WHERE s.id = OLD.id
                    UNION
                    SELECT c.id
                    FROM subject c
                    JOIN sub ON c.parent_id = sub.id
                    WHERE c.book_id = OLD.book_id
                      AND c.year = OLD.year
                )
                SELECT 1 FROM entry e
                JOIN voucher v ON v.id = e.voucher_id
                JOIN period p ON p.book_id = e.book_id AND p.ord = e.period_ord
                WHERE e.book_id = OLD.book_id
                  AND e.subject_id IN (SELECT id FROM sub)
                  AND p.year = OLD.year
                  AND v.status = 'POSTED'
            ) OR EXISTS (
                WITH RECURSIVE sub AS (
                    SELECT s.id FROM subject s WHERE s.id = OLD.id
                    UNION
                    SELECT c.id
                    FROM subject c
                    JOIN sub ON c.parent_id = sub.id
                    WHERE c.book_id = OLD.book_id
                      AND c.year = OLD.year
                )
                SELECT 1 FROM period_opening po
                JOIN period p ON p.id = po.period_id
                WHERE po.book_id = OLD.book_id
                  AND po.subject_id IN (SELECT id FROM sub)
                  AND p.year = OLD.year
                  AND po.amount <> 0
            ) THEN
                RAISE EXCEPTION '科目 % 本年度已有余额或已记账凭证，不能修改编码', OLD.code
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;

        IF TG_OP = 'UPDATE'
           AND (NEW.direction IS DISTINCT FROM OLD.direction
             OR NEW.category IS DISTINCT FROM OLD.category) THEN
            IF EXISTS (
                WITH RECURSIVE sub AS (
                    SELECT s.id FROM subject s WHERE s.id = OLD.id
                    UNION
                    SELECT c.id
                    FROM subject c
                    JOIN sub ON c.parent_id = sub.id
                    WHERE c.book_id = OLD.book_id
                      AND c.year = OLD.year
                )
                SELECT 1 FROM entry WHERE subject_id IN (SELECT id FROM sub)
            ) OR EXISTS (
                WITH RECURSIVE sub AS (
                    SELECT s.id FROM subject s WHERE s.id = OLD.id
                    UNION
                    SELECT c.id
                    FROM subject c
                    JOIN sub ON c.parent_id = sub.id
                    WHERE c.book_id = OLD.book_id
                      AND c.year = OLD.year
                )
                SELECT 1 FROM period_opening
                WHERE subject_id IN (SELECT id FROM sub) AND amount <> 0
            ) THEN
                RAISE EXCEPTION
                    '科目 % 或其下级已被凭证使用、已有非零期初，不能修改类别/余额方向',
                    OLD.code
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        RETURN NEW;
    END; $$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.execute(UNBOUNDED_FUNCTION)


def downgrade() -> None:
    op.execute("""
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
                    SELECT 1 FROM entry e
                    JOIN voucher v ON v.id = e.voucher_id
                    JOIN period p ON p.book_id = e.book_id AND p.ord = e.period_ord
                    WHERE e.book_id = OLD.book_id
                      AND e.subject_id IN (SELECT id FROM sub)
                      AND p.year = OLD.year
                      AND v.status = 'POSTED'
                ) OR EXISTS (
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
                    SELECT 1 FROM period_opening po
                    JOIN period p ON p.id = po.period_id
                    WHERE po.book_id = OLD.book_id
                      AND po.subject_id IN (SELECT id FROM sub)
                      AND p.year = OLD.year
                      AND po.amount <> 0
                ) THEN
                    RAISE EXCEPTION '科目 % 本年度已有余额或已记账凭证，不能修改编码', OLD.code
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;

            IF TG_OP = 'UPDATE'
               AND (NEW.direction IS DISTINCT FROM OLD.direction
                 OR NEW.category IS DISTINCT FROM OLD.category) THEN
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
                    SELECT 1 FROM entry WHERE subject_id IN (SELECT id FROM sub)
                ) OR EXISTS (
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
                    SELECT 1 FROM period_opening
                    WHERE subject_id IN (SELECT id FROM sub) AND amount <> 0
                ) THEN
                    RAISE EXCEPTION
                        '科目 % 或其下级已被凭证使用、已有非零期初，不能修改类别/余额方向',
                        OLD.code
                        USING ERRCODE = 'check_violation';
                END IF;
            END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql
    """)
