"""把「损益类 + carry_forward=False」的科目改回参与结转。

Revision ID: 0053_profit_carry_forward
Revises: 0052_invoice_taxpayer_ids
Create Date: 2026-11-10

**这一条修的是什么。**

新增科目的弹窗（``frontend/src/components/SubjectFormDialog.vue``）一直硬编码
``carry_forward: false``，而界面上**根本没有这个开关** —— 于是从界面上新增的
每一个损益科目都不参与结转损益。

后果不是「少结一个科目」：结转损益不搬它的余额，结账的损益结平校验又和结转
共用同一份集合（都只认 ``carry_forward=True``），两边**一起**看不见它，期间
照样结得掉。生产事故（账套 7「泉州星悦荟」2026-08）：9 张发票凭证
8014.86 元收入挂在 50010157~50010162 上没结走，资产负债表差 8014.86，
而 2026-08 已于 2026-11-10 18:38 结账成功。

代码侧的两道闸已同时补上（新增科目按类别派生该标记；结账校验改看**所有**
末级损益科目）。这一条负责存量：库里已有的错误标记必须改回来，否则
1) 那些科目仍然不会被结转，2) 结账校验会把它们拦下来 —— 而界面没有开关，
用户自己修不了。

**为什么连非末级一起改。** ``carry_forward`` 是科目自身的性质，
``is_leaf`` 才是派生值。非末级科目现在不参与结转（集合里滤掉了末级以外的），
但一旦下级被删空、它又变回末级，那个错误的标记就会重新生效。

**降级是空操作。** 改之前哪些是 false 没有被记下来 —— 而且
``carry_forward=False`` 的损益科目本来就是一个错误状态（``year_end_carry``
早就对它 fail closed）。降级时假装「恢复原状」，只会把这些账再带回
「结转搬不走、界面改不了」的境地。
"""
from __future__ import annotations

from alembic import op

revision = "0053_profit_carry_forward"
down_revision = "0052_invoice_taxpayer_ids"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE subject SET carry_forward = true "
               "WHERE category = 'PROFIT' AND NOT carry_forward")


def downgrade() -> None:
    pass
