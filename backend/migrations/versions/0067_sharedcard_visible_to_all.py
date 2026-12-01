"""共享卡：加「所有人可见」开关。

Revision ID: 0067_sharedcard_visible_to_all
Revises: 0066_mcp_hot_path_indexes
Create Date: 2026-12-01

**默认关闭，行为与从前一致**：卡仍然只对创建者可见。打开后，拥有这张卡
**全部成员账套**的其他用户也能看到它（只读）—— 判定在
``app/sharedcard/ctx.py`` 的数据层，按 ``UserBook`` 实时收窄，不落第二份名单。

只加一列，不动任何数据；降级删回这一列即可。

**必须能重放**：``test_migration_guardrails`` 会把结构打回旧形态、stamp 回
旧版本再升级到 head —— 那时这一列已经在库里了。所以用 ``IF NOT EXISTS``，
重跑不报 ``DuplicateColumn``。
"""
from __future__ import annotations

from alembic import op

revision = "0067_sharedcard_visible_to_all"
down_revision = "0066_mcp_hot_path_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE sharedcard_card "
        "ADD COLUMN IF NOT EXISTS visible_to_all BOOLEAN NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute(
        "ALTER TABLE sharedcard_card DROP COLUMN IF EXISTS visible_to_all")
