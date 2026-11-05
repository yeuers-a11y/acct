"""对账单表加一列：**匹配月份范围**。

**为什么是新增一列，而不是改别的表**：匹配月份范围是**这份对账单自己的
属性** —— 「这份 9 月的对账单去对 8 月（或 8 月和 9 月）的账」是用户对
**这一份**的认定，不是卡的属性（同一张卡的几份对账单可以各自认定不同），
也不是行的属性（整份对账单是一个口径，行是它的一部分）。所以它跟着对账单
走。

**存字符串**（``"2026-08,2026-09"``）而不是 JSON 数组：列类型在迁移里定死，
字符串读出来就是字符串 —— 少一个「驱动有没有把 JSON 反序列化」的不确定性。
空字符串 = **没声明** = 跟着这份对账单自己的月份走（1.3.0 的老行为）。

**为什么不能用 NOT NULL 的 JSON 列加默认值**：老行是 1.3.0 写进去的，
它们**没有**这个概念 —— 默认值只能是「没声明」。
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_match_months"
down_revision = "0001_tables"

STMT_TABLE = "plugin_275b391c351a_stmt"


def upgrade():
    op.add_column(
        STMT_TABLE,
        # 默认空串 = 没声明 = 跟着对账单自己的月份（老行为，一字不变）。
        sa.Column("match_months", sa.String(120), nullable=False, server_default=""),
    )


def downgrade():
    op.drop_column(STMT_TABLE, "match_months")
