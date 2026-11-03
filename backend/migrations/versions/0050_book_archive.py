"""账套归档：把一本账从列表里收起来，只在另一个入口里看得到。

Revision ID: 0050_book_archive
Revises: 0049_bank_statement_review_set
Create Date: 2026-11-03

``sys_user_book`` 增三列，``sys_user`` 增一列：

* ``archived`` —— 这本账对**这个用户**是不是收起来了；
* ``archive_hits`` —— 当前窗口内已计的排序变化次数；
* ``archive_at`` —— 当前窗口的起点；
* ``archive_until`` —— 这个用户当前会话的截止时刻。

**为什么挂在这两张表上。** ``sys_user_book`` 是「这个用户能看到哪些账套、
各自什么角色」的授权行，每本账对每个用户恰好一行 —— 排序（``sort_order``）
已经是同一性质（个人工作台布局）的列，所以归档也放这里，不必新开一张表。
会话截止时刻是**用户**级而不是账套级，所以放 ``sys_user``。

**为什么列类型是 ``TIMESTAMPTZ`` 而不是 ``TIMESTAMP``。**
窗口判定要拿「库里的时刻」和「此刻」比，而 ``db.py`` 把连接会话时区钉成
UTC —— 应用读回的时间戳一律带 UTC 偏移。用不带时区的 ``TIMESTAMP``
会在换机器/换部署时被当成当地时间，窗口长度凭空差 8 小时。

**为什么裸 SQL + IF NOT EXISTS。** 形状照抄 0015 / 0018 / 0019：这条 revision
会被重放（守卫栏用例把结构打回旧形态、stamp 回旧版再 upgrade 到 head），
到这儿列已经存在时 ``op.add_column`` 就是 DuplicateColumn。
"""
from __future__ import annotations

from alembic import op

revision = "0050_book_archive"
down_revision = "0049_bank_statement_review_set"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sys_user_book "
               "ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT false")
    op.execute("ALTER TABLE sys_user_book "
               "ADD COLUMN IF NOT EXISTS archive_hits INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE sys_user_book "
               "ADD COLUMN IF NOT EXISTS archive_at TIMESTAMPTZ")
    op.execute("ALTER TABLE sys_user "
               "ADD COLUMN IF NOT EXISTS archive_until TIMESTAMPTZ")


def downgrade() -> None:
    op.execute("ALTER TABLE sys_user_book DROP COLUMN IF EXISTS archive_at")
    op.execute("ALTER TABLE sys_user_book DROP COLUMN IF EXISTS archive_hits")
    op.execute("ALTER TABLE sys_user_book DROP COLUMN IF EXISTS archived")
    op.execute("ALTER TABLE sys_user DROP COLUMN IF EXISTS archive_until")
