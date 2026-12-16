"""删除凭证时按 voucher_id 快速级联幂等占位。

Revision ID: 0090_idempotency_voucher_fk
Revises: 0089_subject_tree_unbounded
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

revision = "0090_idempotency_voucher_fk"
down_revision = "0089_subject_tree_unbounded"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_voucher_idempotency_voucher_id "
        "ON voucher_idempotency (voucher_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_voucher_idempotency_voucher_id")
