"""共享卡：加「所有人可见」开关。

Revision ID: 0067_sharedcard_visible_to_all
Revises: 0066_mcp_hot_path_indexes
Create Date: 2026-12-01

**默认关闭，行为与从前一致**：卡仍然只对创建者可见。打开后，拥有这张卡
**全部成员账套**的其他用户也能看到它（只读）—— 判定在
``app/sharedcard/ctx.py`` 的数据层，按 ``UserBook`` 实时收窄，不落第二份名单。

只加一列，不动任何数据；降级删回这一列即可。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0067_sharedcard_visible_to_all"
down_revision = "0066_mcp_hot_path_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sharedcard_card",
        sa.Column("visible_to_all", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
    )


def downgrade() -> None:
    op.drop_column("sharedcard_card", "visible_to_all")
