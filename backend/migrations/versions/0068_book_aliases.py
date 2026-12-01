"""账套别名/口语标签：给 book 加 aliases 列。

Revision ID: 0068_book_aliases
Revises: 0067_sharedcard_visible_to_all
Create Date: 2026-12-01

允许用户给账套标注口语简称、业务标签或银行卡尾号（如「民宿, 尾号3756, 周宇翔」），
供 ``list_books`` 与 ``global_search`` 模糊定位，降低用户口语提问找不到账套的概率。

只加一列，默认空串，不影响任何已有数据；使用 ``IF NOT EXISTS`` 保证可重放。
"""
from __future__ import annotations

from alembic import op

revision = "0068_book_aliases"
down_revision = "0067_sharedcard_visible_to_all"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE book "
        "ADD COLUMN IF NOT EXISTS aliases VARCHAR(256) NOT NULL DEFAULT ''"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE book DROP COLUMN IF EXISTS aliases"
    )
