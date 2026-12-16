"""为共享卡流水的复合外键补匹配索引。

Revision ID: 0092_sharedcard_alloc_row_index
Revises: 0091_reference_indexes
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

revision = "0092_sharedcard_alloc_row_index"
down_revision = "0091_reference_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_sharedcard_alloc_row_stmt "
        "ON sharedcard_alloc (row_id, stmt_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_sharedcard_alloc_row_stmt")
