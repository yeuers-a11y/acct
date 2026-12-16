"""账套归属改为库级复合外键（迁移 0080）

Revision ID: 0080_book_scoped_links
Revises: 0079_bank_statement_rule_account
Create Date: 2026-12-15

凭证、分录、期初和科目父级原来分别引用一个全局 id。应用层可以检查两边
属于同一账套，但数据库只保证被引用的行存在，不能保证它属于同一个账套。
一旦某个新入口漏查，金额就可能挂在另一本账的期间或科目下，而且只要两边
恰好有相同的期间序号，分录仍能通过现有外键。

本迁移把关系改为带 ``book_id`` 的复合外键。升级前先检查存量错链，发现
错链就中止迁移，不替用户猜测应归哪一本账。
"""
from __future__ import annotations

from alembic import op

revision = "0080_book_scoped_links"
down_revision = "0079_bank_statement_rule_account"
branch_labels = None
depends_on = None


def _drop_single_fk(table: str, column: str) -> None:
    """按列找并删除单列外键，兼容历史上不同的自动命名。"""
    op.execute(f"""
        DO $$
        DECLARE
            r record;
        BEGIN
            FOR r IN
                SELECT c.conname
                  FROM pg_constraint c
                 WHERE c.conrelid = '{table}'::regclass
                   AND c.contype = 'f'
                   AND array_length(c.conkey, 1) = 1
                   AND c.conkey = ARRAY[
                       (SELECT a.attnum::smallint
                          FROM pg_attribute a
                         WHERE a.attrelid = c.conrelid
                           AND a.attname = '{column}'
                           AND a.attnum > 0
                           AND NOT a.attisdropped)
                   ]
            LOOP
                EXECUTE format(
                    'ALTER TABLE {table} DROP CONSTRAINT %I', r.conname
                );
            END LOOP;
        END
        $$;
    """)


def upgrade() -> None:
    op.execute("""
        DO $$
        DECLARE
            bad_bigint bigint;
        BEGIN
            SELECT count(*) INTO bad_bigint
              FROM voucher v
              JOIN period p ON p.id = v.period_id
             WHERE v.book_id <> p.book_id;
            IF bad_bigint > 0 THEN
                RAISE EXCEPTION '发现 % 张凭证挂在别的账套的期间下，迁移已中止', bad_bigint
                    USING ERRCODE = 'check_violation';
            END IF;

            SELECT count(*) INTO bad_bigint
              FROM period_opening po
              JOIN period p ON p.id = po.period_id
              JOIN subject s ON s.id = po.subject_id
             WHERE po.book_id <> p.book_id OR po.book_id <> s.book_id;
            IF bad_bigint > 0 THEN
                RAISE EXCEPTION '发现 % 条期初跨账套关联，迁移已中止', bad_bigint
                    USING ERRCODE = 'check_violation';
            END IF;

            SELECT count(*) INTO bad_bigint
              FROM entry e
              JOIN subject s ON s.id = e.subject_id
             WHERE e.book_id <> s.book_id;
            IF bad_bigint > 0 THEN
                RAISE EXCEPTION '发现 % 条分录挂了别账套的科目，迁移已中止', bad_bigint
                    USING ERRCODE = 'check_violation';
            END IF;

            SELECT count(*) INTO bad_bigint
              FROM subject child
              JOIN subject parent ON parent.id = child.parent_id
             WHERE child.book_id <> parent.book_id
                OR child.year <> parent.year;
            IF bad_bigint > 0 THEN
                RAISE EXCEPTION '发现 % 条科目父级跨账套或跨年度，迁移已中止', bad_bigint
                    USING ERRCODE = 'check_violation';
            END IF;
        END
        $$;
    """)

    # 仓库允许把版本号打回旧版后重放迁移；DDL 必须可以重复落一遍。
    for table, name in (
        ("subject", "fk_subject_parent_scope"),
        ("entry", "fk_entry_book_subject_scope"),
        ("period_opening", "fk_period_opening_book_period_scope"),
        ("voucher", "fk_voucher_book_period_scope"),
    ):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")
    for table, name in (
        ("subject", "uq_subject_book_year_id"),
        ("subject", "uq_subject_book_id"),
        ("period", "uq_period_book_id"),
    ):
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {name}")

    _drop_single_fk("voucher", "period_id")
    _drop_single_fk("period_opening", "period_id")
    _drop_single_fk("entry", "subject_id")
    _drop_single_fk("subject", "parent_id")

    op.execute("ALTER TABLE period ADD CONSTRAINT uq_period_book_id UNIQUE (book_id, id)")
    op.execute("ALTER TABLE subject ADD CONSTRAINT uq_subject_book_id UNIQUE (book_id, id)")
    op.execute(
        "ALTER TABLE subject ADD CONSTRAINT uq_subject_book_year_id "
        "UNIQUE (book_id, year, id)"
    )

    op.execute("""
        ALTER TABLE voucher
        ADD CONSTRAINT fk_voucher_book_period_scope
        FOREIGN KEY (book_id, period_id)
        REFERENCES period (book_id, id)
        DEFERRABLE INITIALLY DEFERRED
    """)
    op.execute("""
        ALTER TABLE period_opening
        ADD CONSTRAINT fk_period_opening_book_period_scope
        FOREIGN KEY (book_id, period_id)
        REFERENCES period (book_id, id)
        ON DELETE CASCADE
        DEFERRABLE INITIALLY DEFERRED
    """)
    op.execute("""
        ALTER TABLE entry
        ADD CONSTRAINT fk_entry_book_subject_scope
        FOREIGN KEY (book_id, subject_id)
        REFERENCES subject (book_id, id)
        DEFERRABLE INITIALLY DEFERRED
    """)
    op.execute("""
        ALTER TABLE subject
        ADD CONSTRAINT fk_subject_parent_scope
        FOREIGN KEY (book_id, year, parent_id)
        REFERENCES subject (book_id, year, id)
        DEFERRABLE INITIALLY DEFERRED
    """)
    # 期初科目保留原有的单列 RESTRICT 外键名；账套一致性由触发器补齐，
    # 不再往 subject_id 上叠第二条外键，避免改变该列的外键身份。
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_period_opening_book_guard()
        RETURNS trigger AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                  FROM subject s
                 WHERE s.id = NEW.subject_id
                   AND s.book_id = NEW.book_id
            ) THEN
                RAISE EXCEPTION
                    '期初科目 % 不属于账套 %，不能写入这条期初余额',
                    NEW.subject_id, NEW.book_id
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute(
        "DROP TRIGGER IF EXISTS trg_period_opening_book_guard ON period_opening"
    )
    op.execute("""
        CREATE TRIGGER trg_period_opening_book_guard
        BEFORE INSERT OR UPDATE ON period_opening
        FOR EACH ROW EXECUTE FUNCTION fn_period_opening_book_guard()
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE subject DROP CONSTRAINT IF EXISTS fk_subject_parent_scope")
    op.execute("ALTER TABLE entry DROP CONSTRAINT IF EXISTS fk_entry_book_subject_scope")
    op.execute(
        "DROP TRIGGER IF EXISTS trg_period_opening_book_guard ON period_opening"
    )
    op.execute("DROP FUNCTION IF EXISTS fn_period_opening_book_guard()")
    op.execute(
        "ALTER TABLE period_opening "
        "DROP CONSTRAINT IF EXISTS fk_period_opening_book_period_scope"
    )
    op.execute(
        "ALTER TABLE voucher DROP CONSTRAINT IF EXISTS fk_voucher_book_period_scope"
    )

    op.execute(
        "ALTER TABLE subject DROP CONSTRAINT IF EXISTS subject_parent_id_fkey; "
        "ALTER TABLE subject ADD CONSTRAINT subject_parent_id_fkey "
        "FOREIGN KEY (parent_id) REFERENCES subject (id)"
    )
    op.execute(
        "ALTER TABLE entry DROP CONSTRAINT IF EXISTS entry_subject_id_fkey; "
        "ALTER TABLE entry ADD CONSTRAINT entry_subject_id_fkey "
        "FOREIGN KEY (subject_id) REFERENCES subject (id)"
    )
    op.execute(
        "ALTER TABLE period_opening "
        "DROP CONSTRAINT IF EXISTS period_opening_period_id_fkey; "
        "ALTER TABLE period_opening ADD CONSTRAINT period_opening_period_id_fkey "
        "FOREIGN KEY (period_id) REFERENCES period (id) ON DELETE CASCADE"
    )
    op.execute(
        "ALTER TABLE voucher DROP CONSTRAINT IF EXISTS voucher_period_id_fkey; "
        "ALTER TABLE voucher ADD CONSTRAINT voucher_period_id_fkey "
        "FOREIGN KEY (period_id) REFERENCES period (id)"
    )

    op.execute(
        "ALTER TABLE subject DROP CONSTRAINT IF EXISTS uq_subject_book_year_id"
    )
    op.execute("ALTER TABLE subject DROP CONSTRAINT IF EXISTS uq_subject_book_id")
    op.execute("ALTER TABLE period DROP CONSTRAINT IF EXISTS uq_period_book_id")
