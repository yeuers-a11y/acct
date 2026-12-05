"""删掉「应交税费 / 应交增值税」两项科目设置。

Revision ID: 0074_taxdecl_drop_net_items
Revises: 0073_taxdecl_account_settings
Create Date: 2026-12-05

**为什么删。** 这两项只为「实缴 / 期末未交」那两行净额对比服务，而税额比对
现在只比**申报额与计提额** —— 不做净额对比，就不需要配这两个科目；
留着反而让人以为还要比实缴。

**只删数据，不改表结构。** ``taxdecl_account_setting`` 的表结构不变，
只是把这两项的行删掉。删掉后这两项回不到任何地方（代码里已没有这两项），
属于预期结果。

可重放：``DELETE`` 幂等。
"""
from __future__ import annotations

from alembic import op

revision = "0074_taxdecl_drop_net_items"
down_revision = "0073_taxdecl_account_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "DELETE FROM taxdecl_account_setting "
        "WHERE item IN ('tax_root', 'vat_flow')"
    )


def downgrade() -> None:
    # 删掉的数据回不来（各账套当年配的是什么，无从还原）；
    # 回退时这两项会回落到内置默认。
    pass
