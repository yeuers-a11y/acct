"""银行对账单保留每个上传原件（迁移 0088）

Revision ID: 0088_bank_statement_sources
Revises: 0087_sharedcard_links
Create Date: 2026-12-15

同一账户同一期间补传文件时，流水会并到原对账单上，但表里只有一个
``file_path``。后一次上传覆盖它以后，先前那些行的原件没有库记录可引用：
重解析只读最后一份文件，删账也只清理最后一份，其余文件永远留在磁盘上。

这里建立逐份上传的清单，并把历史对账单当前指向的文件补成第一条来源。
"""
from __future__ import annotations

from alembic import op

revision = "0088_bank_statement_sources"
down_revision = "0087_sharedcard_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS bank_statement_source (
            id SERIAL PRIMARY KEY,
            book_id INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
            statement_id INTEGER NOT NULL
                REFERENCES bank_statement(id) ON DELETE CASCADE,
            filename VARCHAR(256) NOT NULL DEFAULT '',
            file_path VARCHAR(512) NOT NULL,
            container_format VARCHAR(8) NOT NULL DEFAULT '',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_bank_statement_source_statement
            ON bank_statement_source (statement_id, id)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_bank_statement_source_book
            ON bank_statement_source (book_id, id)
    """)
    op.execute("""
        INSERT INTO bank_statement_source
            (book_id, statement_id, filename, file_path, container_format)
        SELECT s.book_id, s.id, s.filename, s.file_path, s.container_format
          FROM bank_statement s
         WHERE s.file_path <> ''
           AND NOT EXISTS (
               SELECT 1
                 FROM bank_statement_source src
                WHERE src.statement_id = s.id
           )
    """)
    op.execute("""
        DROP TRIGGER IF EXISTS trg_bank_statement_source_statement_book
            ON bank_statement_source
    """)
    op.execute("""
        CREATE TRIGGER trg_bank_statement_source_statement_book
        BEFORE INSERT OR UPDATE OF book_id, statement_id ON bank_statement_source
        FOR EACH ROW
        EXECUTE FUNCTION fn_book_scoped_ref_guard('bank_statement', 'statement_id')
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS bank_statement_source")
