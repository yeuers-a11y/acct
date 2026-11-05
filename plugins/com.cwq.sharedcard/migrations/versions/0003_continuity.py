"""Persistent reconciliation with atomic claims and append-only confirmation evidence.

GROUP, HISTORY and CLAIM rows are inserted in one statement. Deleting GROUP
cascades its CLAIM rows in the same transaction; HISTORY remains as evidence.
Unique bank/entry claims prevent concurrent or cross-card double reconciliation.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003_continuity"
down_revision = "0002_match_months"
TABLE = "plugin_275b391c351a_recon"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
        sa.Column("card_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("group_key", sa.String(36), nullable=False),
        sa.Column("root_id", sa.BigInteger(), nullable=True),
        sa.Column("bank_row_id", sa.Integer(), nullable=True, unique=True),
        sa.Column("entry_id", sa.Integer(), nullable=True, unique=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("id", "book_id", name="uq_plugin_275b391c351a_recon_scope"),
        sa.UniqueConstraint("group_key", "kind", "bank_row_id", "entry_id", name="uq_plugin_275b391c351a_recon_claim"),
        sa.ForeignKeyConstraint(["root_id", "book_id"], [TABLE + ".id", TABLE + ".book_id"],
                                name="fk_plugin_275b391c351a_recon_root", ondelete="CASCADE"),
        sa.CheckConstraint("kind IN ('GROUP','HISTORY','CLAIM','OWNER')", name="ck_plugin_275b391c351a_recon_kind"),
        sa.CheckConstraint("(kind = 'CLAIM' AND root_id IS NOT NULL AND ((bank_row_id IS NULL) <> (entry_id IS NULL))) OR (kind <> 'CLAIM' AND root_id IS NULL AND bank_row_id IS NULL AND entry_id IS NULL)", name="ck_plugin_275b391c351a_recon_shape"),
    )
    op.create_index("ix_plugin_275b391c351a_recon_card", TABLE, ["card_id", "book_id", "kind"])


def downgrade():
    op.drop_table(TABLE)
