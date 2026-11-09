"""发票配置的「单位税号」列放宽：一个账套可以填多个本方税号。

Revision ID: 0052_invoice_taxpayer_ids
Revises: 0051_period_data_version
Create Date: 2026-11-09

``invoice_config.taxpayer_id`` 从 ``VARCHAR(32)`` 放宽到 ``VARCHAR(128)``。

**为什么。** 这一列原来只放得下一个 18 位统一社会信用代码（连分隔符一起
32 位）。但方向判定改成「本方税号可以配多个」之后（关联公司、母子公司
共用一本账），两个税号加一个逗号是 18 + 1 + 18 = **37 位 —— 存不进去**，
用户填了就是一条 ``value too long for type character varying(32)``。

列不改，功能就是死的：代码认得多个税号，库只让填一个。

**为什么用裸 SQL + IF NOT EXISTS 式的幂等写法。** 这条 revision 会被重放
（守卫栏用例把结构打回旧形态、stamp 回旧版再 upgrade 到 head）。
``ALTER COLUMN ... TYPE`` 本身幂等，重复执行不报错。

**为什么不新开一列。** 一个配置项拆成「主税号 + 附加税号」两列，就得
在保存配置、读配置、判方向三处各写一遍合并逻辑；列放宽则只改一行。

**放宽不会改已有的值。** ``varchar`` 加长是纯粹的放宽，存量数据一个字节
都不动；``downgrade`` 收窄回去时若超长会报错 —— 那正是「有人在用多个税号」
的信号，不要静默截断。
"""
from __future__ import annotations

from alembic import op

revision = "0052_invoice_taxpayer_ids"
down_revision = "0051_period_data_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE invoice_config "
               "ALTER COLUMN taxpayer_id TYPE VARCHAR(128)")


def downgrade() -> None:
    op.execute("ALTER TABLE invoice_config "
               "ALTER COLUMN taxpayer_id TYPE VARCHAR(32)")
