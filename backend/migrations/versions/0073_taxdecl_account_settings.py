"""税务申报比对的科目设置：``taxdecl_account_setting``。

Revision ID: 0073_taxdecl_account_settings
Revises: 0072_subject_full_path_trgm
Create Date: 2026-12-05

**为什么要有这张表。** 税务申报比对原来把「哪一项比对看哪个科目」写死在
代码里（增值税看 22210106、附加税看 5403……）。每本账的科目表是各人自己的，
编码一换整块比不出来 —— 差出来的不是差异，是「压根没比」。用户自己设一次，
比系统去猜靠得住。

**一行 = 一个覆盖。** 没有行 = 用内置默认；清空某一项 = 删掉那些行 =
回到默认。这样「默认」永远有地方可退，不会被一条写错的设置永久盖住。

**year = 0 表示所有年度通用。** 科目表每个会计年度各有一份，同一编码在
2026 与 2027 是两行不同的记录；用 ``0`` 而不是 NULL 是因为 PG 的唯一约束
把 NULL 当互不相等（通用设置会插出重复行）。

DDL 全部 ``IF NOT EXISTS``，可重放。
"""
from __future__ import annotations

from alembic import op

revision = "0073_taxdecl_account_settings"
down_revision = "0072_subject_full_path_trgm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS taxdecl_account_setting (
            id            SERIAL PRIMARY KEY,
            book_id       INTEGER NOT NULL
                          REFERENCES book(id) ON DELETE CASCADE,
            year          INTEGER NOT NULL DEFAULT 0,
            item          VARCHAR(32) NOT NULL,
            subject_code  VARCHAR(32) NOT NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    # 唯一性用**约束**而不是唯一索引：模型那边写的是 UniqueConstraint，
    # 库里若只留一个唯一索引，autogenerate 会看成「多了一条索引、少了一条
    # 约束」（见 tests/test_migration_guardrails.py 的约束零差异那条）。
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = to_regclass('taxdecl_account_setting')
                  AND conname = 'uq_taxdecl_account_setting'
            ) THEN
                EXECUTE 'ALTER TABLE taxdecl_account_setting ADD CONSTRAINT '
                     || 'uq_taxdecl_account_setting '
                     || 'UNIQUE (book_id, year, item, subject_code)';
            END IF;
        END $$;
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_taxdecl_account_setting_book_year "
        "ON taxdecl_account_setting (book_id, year)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS taxdecl_account_setting")
