"""账套口径备忘：给 book 加 accounting_notes 列。

Revision ID: 0071_book_accounting_notes
Revises: 0070_tax_declaration
Create Date: 2026-12-04

为每本账套沉淀专属核算口径与口语映射备忘（如「铺位口语 2#712 对应
云座2号 › 7层 › 712；同铺位换租户共用末级科目，单户押金/欠款需按分录摘要拆分」），
由 AI 通过 MCP ``update_book_notes`` 维护，并由 ``list_books``、
``accounting_context`` 与 ``global_search`` 主动透给后续会话，
把行业/账套特有约定留在配置里，不污染通用查询代码。

只加一列，默认空串，不影响任何已有数据；使用 ``IF NOT EXISTS`` 保证可重放。
"""
from __future__ import annotations

from alembic import op

revision = "0071_book_accounting_notes"
down_revision = "0070_tax_declaration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE book "
        "ADD COLUMN IF NOT EXISTS accounting_notes TEXT NOT NULL DEFAULT ''"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE book DROP COLUMN IF EXISTS accounting_notes"
    )
