"""税务申报表存档表：``tax_declaration``。

Revision ID: 0070_tax_declaration
Revises: 0069_readonly_all_books
Create Date: 2026-12-03

扩展功能「税务申报比对」的落库部分。**一张表**：申报文件的存档信息 +
解析出来的行次数（JSONB）。不另建明细表 —— 明细只按 ``code`` 取名次，
从来没有按行次反查的需求，拆成子表只是多一次 join。

**金额在 JSONB 里是字符串。** JSON 没有十进制，39,883.05 过一趟浮点会
变成 39883.049999999996；本系统金额一律以字符串进出（ARCHITECTURE §2），
这一列也照办。

**去重靠 (book_id, sha256, form)。** 同一份文件在同一本账里只入一行；
更正申报是另一份文件，哈希不同，照常入库。

DDL 全部 ``IF NOT EXISTS`` / ``IF EXISTS``，可重放。
"""
from __future__ import annotations

from alembic import op

revision = "0070_tax_declaration"
down_revision = "0069_readonly_all_books"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tax_declaration (
            id            SERIAL PRIMARY KEY,
            book_id       INTEGER NOT NULL
                          REFERENCES book(id) ON DELETE CASCADE,
            form          VARCHAR(24) NOT NULL,
            year          INTEGER NOT NULL,
            quarter       SMALLINT,
            period_start  DATE,
            period_end    DATE,
            filename      VARCHAR(255) NOT NULL,
            stored_name   VARCHAR(255) NOT NULL,
            sha256        VARCHAR(64) NOT NULL,
            taxpayer      VARCHAR(128),
            tax_no        VARCHAR(32),
            payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
            warnings      JSONB NOT NULL DEFAULT '[]'::jsonb,
            uploaded_by   INTEGER REFERENCES sys_user(id) ON DELETE SET NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    # 唯一性用**约束**而不是唯一索引：模型那边写的是 UniqueConstraint，
    # 库里若只留一个唯一索引，autogenerate 会看成「多了一条索引、少了一条
    # 约束」（见 tests/test_migration_guardrails.py 的约束零差异那条）。
    # PG 给 UNIQUE 约束自动建同名索引，所以索引名与约束名相同。
    #
    # ADD CONSTRAINT 没有 IF NOT EXISTS，所以先问 pg_constraint 再加 ——
    # 迁移链的测试会把 alembic_version 打回旧版再重跑整条链。
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conrelid = to_regclass('tax_declaration')
                  AND conname = 'uq_tax_declaration_book_sha_form'
            ) THEN
                EXECUTE 'ALTER TABLE tax_declaration ADD CONSTRAINT '
                     || 'uq_tax_declaration_book_sha_form UNIQUE (book_id, sha256, form)';
            END IF;
        END $$;
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_tax_declaration_book_period "
        "ON tax_declaration (book_id, form, year, quarter)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tax_declaration")
