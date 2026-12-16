"""按实际引用查询补齐索引：科目引用与账套范围清理。

Revision ID: 0091_reference_indexes
Revises: 0090_idempotency_voucher_fk
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

revision = "0091_reference_indexes"
down_revision = "0090_idempotency_voucher_fk"
branch_labels = None
depends_on = None

_INDEXES = (
    ("ix_period_opening_subject", "period_opening", "subject_id"),
    ("ix_bank_statement_account_subject", "bank_statement", "account_subject_id"),
    (
        "ix_bank_statement_row_subject_subject",
        "bank_statement_row_subject",
        "subject_id",
    ),
    ("ix_bank_statement_rule_subject", "bank_statement_rule", "subject_id"),
    ("ix_invoice_rule_subject", "invoice_rule", "subject_id"),
    ("ix_report_result_book", "report_result", "book_id"),
    ("ix_sharedcard_recon_book", "sharedcard_recon", "book_id"),
    ("ix_sharedcard_recon_root", "sharedcard_recon", "root_id, book_id"),
    ("ix_sys_user_book_book", "sys_user_book", "book_id"),
)


def upgrade() -> None:
    for name, table, column in _INDEXES:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({column})"
        )


def downgrade() -> None:
    for name, _table, _column in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
