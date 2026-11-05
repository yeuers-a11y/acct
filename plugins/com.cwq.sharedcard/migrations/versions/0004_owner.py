"""共享卡表加一列：**归属用户**。

**为什么卡要归属到人**

共享卡是「一张卡被多个账套共用」这件事的载体。它横跨好几本账，于是它从前
住在**全局表**里 —— 而全局表有个规矩：**写入要管理员，读则是所有进得了这个
插件的用户都能读**。结果就是两个人的卡混在同一张列表里，谁也说不清哪张是
自己的，谁都能看见别人的卡（名字、银行、账号尾号、对账单期数）。

现在这张卡归**创建它的人**：只有他能看见、能改、能删。

**归属列由宿主钉死，插件改不了** —— 卡表改成 ``scope="user"`` 之后，宿主在
写入时把 ``owner_user_id`` 盖成当前用户，读取时按当前用户过滤，插件既不能
指定集合也不能改写它。这是权限边界，不是界面上的一个下拉框。

**存量行的归属由宿主回填，不在这个迁移里做**

插件迁移**跑不了 SQL** —— 宿主的扫描器拒掉 ``op.execute`` /
``op.get_bind`` / ``sa.text``（迁移那一档只开放 DDL 能力，见
``app.plugins.scan_policy``）。所以这个迁移只**加列**，回填由宿主在同一个
事务里做（``app.plugins.migrations._backfill_user_scope``）：规则是
「**归给系统里最早的管理员**」。

为什么是「最早的管理员」而不是「谁点的安装」：

* 这些行是旧版本留下的 —— 那时这张表是**全局表**，而全局表只有管理员能写。
  它们本来就属于管理员。
* 「谁点的安装」不该决定数据归谁 —— 换个管理员升级一次，数据就换个人了。

**为什么列可以是空的**：迁移加完列、宿主还没认领的那一小段时间里，行是
「没有主人」的。宿主认领之前它们对**谁**都不可见（读的时候按
``owner_user_id == 当前用户`` 过滤，NULL 匹配不上任何人）—— 这比随便挂给
一个人安全。
"""
from alembic import op
import sqlalchemy as sa

revision = "0004_owner"
down_revision = "0003_continuity"

CARD_TABLE = "plugin_275b391c351a_card"


def upgrade():
    # 只加列。**回填由宿主做**（理由见模块 docstring）：插件迁移这一档没有
    # 执行 SQL 的能力，自己写 UPDATE 过不了宿主的静态扫描。
    op.add_column(CARD_TABLE, sa.Column("owner_user_id", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column(CARD_TABLE, "owner_user_id")
