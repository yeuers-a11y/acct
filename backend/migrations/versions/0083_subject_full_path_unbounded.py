"""科目全路径刷新不再按深度截断（迁移 0083）

Revision ID: 0083_subject_full_path_unbounded
Revises: 0082_subject_tree_cycle_guard
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

revision = "0083_subject_full_path_unbounded"
down_revision = "0082_subject_tree_cycle_guard"
branch_labels = None
depends_on = None

BACKFILL_SQL = r"""
DO $$
DECLARE
    changed integer;
BEGIN
    UPDATE subject
       SET full_path = COALESCE(name, '')
     WHERE parent_id IS NULL
       AND full_path IS DISTINCT FROM COALESCE(name, '');

    LOOP
        UPDATE subject child
           SET full_path = CASE
               WHEN COALESCE(NULLIF(parent.full_path, ''), parent.name, '') = ''
                   THEN COALESCE(child.name, '')
               ELSE COALESCE(NULLIF(parent.full_path, ''), parent.name, '')
                    || ' › ' || COALESCE(child.name, '')
           END
          FROM subject parent
         WHERE child.parent_id = parent.id
           AND child.full_path IS DISTINCT FROM CASE
               WHEN COALESCE(NULLIF(parent.full_path, ''), parent.name, '') = ''
                   THEN COALESCE(child.name, '')
               ELSE COALESCE(NULLIF(parent.full_path, ''), parent.name, '')
                    || ' › ' || COALESCE(child.name, '')
           END;
        GET DIAGNOSTICS changed = ROW_COUNT;
        EXIT WHEN changed = 0;
    END LOOP;
END $$;
"""


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_subject_full_path_cascade() RETURNS trigger AS $$
        BEGIN
            IF NEW.full_path IS DISTINCT FROM OLD.full_path THEN
                UPDATE subject
                   SET full_path = NEW.full_path || ' › ' || COALESCE(name, '')
                 WHERE parent_id = NEW.id
                   AND full_path IS DISTINCT FROM (NEW.full_path || ' › ' || COALESCE(name, ''));
            END IF;
            RETURN NULL;
        END; $$ LANGUAGE plpgsql
    """)
    op.execute(BACKFILL_SQL)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_subject_full_path_cascade() RETURNS trigger AS $$
        BEGIN
            IF pg_trigger_depth() < 16 AND NEW.full_path IS DISTINCT FROM OLD.full_path THEN
                UPDATE subject
                   SET full_path = NEW.full_path || ' › ' || COALESCE(name, '')
                 WHERE parent_id = NEW.id
                   AND full_path IS DISTINCT FROM (NEW.full_path || ' › ' || COALESCE(name, ''));
            END IF;
            RETURN NULL;
        END; $$ LANGUAGE plpgsql
    """)
