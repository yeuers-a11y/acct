"""发票自动制证配置加乐观并发版本号。

Revision ID: 0093_invoice_config_version
Revises: 0092_sharedcard_alloc_row_index
Create Date: 2026-12-25

保存配置是整包覆盖六个字段。两个页签/设备同时开着页面时，各自手里都是
打开时的旧快照，后保存的一方会把另一方刚改的字段写回旧值。加一列
``version``，每次保存 +1；前端把读到的版本随保存发回，不一致时后端回
409，不再静默覆盖。存量行从 1 开始。

只加一列，默认 1，不影响任何已有数据；使用 ``IF NOT EXISTS`` 保证可重放。
"""
from __future__ import annotations

from alembic import op

revision = "0093_invoice_config_version"
down_revision = "0092_sharedcard_alloc_row_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE invoice_config "
        "ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE invoice_config DROP COLUMN IF EXISTS version"
    )
