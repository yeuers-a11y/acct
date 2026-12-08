"""账套归档：改成**全局**语义 + 内置「内部账套分组」（迁移 0077）

Revision ID: 0077_global_archive
Revises: 0076_book_groups
Create Date: 2026-12-08

**这一版废弃旧的那套归档机制**（迁移 0050 引入）：

- ``sys_user_book.archived / archive_hits / archive_at`` —— 每人每账的
  「收起来」标记，连同「排序攒够 5 次就自动收起」的那套计数；
- ``sys_user.archive_until`` —— 连点手势开出来的 10 分钟会话；
- 后端那道 ``ARCHIVE_SESSION_EXPIRED`` 闸门与前端整套收起态。

**新语义（一句话）：归档是账套自己的属性，只管界面上的显示。**

· ``book.internal_group`` —— 这本账是不是在内置的「内部账套分组」里。
  **放进那个组 = 归档**：全局一份，甲收起的账乙那边也收起来了
  （旧机制是每人一份，领导不满意的就是这一条）。
  **只留这一个判据** —— 再挂一列 ``archived`` 就是两套口径，迟早对不上。
· **壳模式**下（exe 桌面壳打开，见 ``app/core/shellmode.py``）列表才带上
  归档账套与内部分组；普通浏览器里它们哪儿都不出现。
· **数据侧一律不做区分**：MCP、报表、数据调用对归档账套与普通账套一视同仁。

**为什么删掉旧列而不是留着。** 留着就有两套口径（「每人每账的 archived」
与「账套级的 archived」），迟早对不上；而旧列的唯一用途（收起态 + 会话）
已经整套没了 —— 留着只是让人以为它还有效。

**旧数据怎么办。** 旧机制下任何人把某本账收起来了，那本账在新机制里
也收起来（``internal_group = true``）—— 否则升级后这些账会突然冒出来，
比继续收着更糟。取「有人收起过」的并集，不看是谁收的。

**幂等。** 加列都带 ``IF NOT EXISTS``，删列都带 ``IF EXISTS``，重跑
``upgrade head`` 不会撞。
"""
from __future__ import annotations

from alembic import op

revision = "0077_global_archive"
down_revision = "0076_book_groups"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 账套级**一列**：放进内置的「内部账套分组」= 归档。
    op.execute(
        "ALTER TABLE book ADD COLUMN IF NOT EXISTS internal_group BOOLEAN NOT NULL DEFAULT false"
    )

    # 旧数据并入新口径：**有人收起过**的那本账，在新机制里也收起来。
    op.execute("""
        UPDATE book b
           SET internal_group = true
          FROM sys_user_book ub
         WHERE ub.book_id = b.id
           AND ub.archived IS TRUE
    """)

    # 旧的「每人每账」三列与「会话截止」一列整套废弃。
    op.execute("ALTER TABLE sys_user_book DROP COLUMN IF EXISTS archive_hits")
    op.execute("ALTER TABLE sys_user_book DROP COLUMN IF EXISTS archive_at")
    op.execute("ALTER TABLE sys_user_book DROP COLUMN IF EXISTS archived")
    op.execute("ALTER TABLE sys_user DROP COLUMN IF EXISTS archive_until")


def downgrade() -> None:
    # 回到旧机制：把列加回来，但没有「谁收起的」这一层信息 ——
    # 新机制是全局的，所以只能记成「每个人那一行都收起了」。
    op.execute(
        "ALTER TABLE sys_user_book ADD COLUMN IF NOT EXISTS archived BOOLEAN NOT NULL DEFAULT false"
    )
    op.execute(
        "ALTER TABLE sys_user_book ADD COLUMN IF NOT EXISTS archive_hits INTEGER NOT NULL DEFAULT 0"
    )
    op.execute(
        "ALTER TABLE sys_user_book ADD COLUMN IF NOT EXISTS archive_at TIMESTAMPTZ"
    )
    op.execute(
        "ALTER TABLE sys_user ADD COLUMN IF NOT EXISTS archive_until TIMESTAMPTZ"
    )
    op.execute("""
        UPDATE sys_user_book ub
           SET archived = true
          FROM book b
         WHERE b.id = ub.book_id
           AND b.internal_group IS TRUE
    """)
    op.execute("ALTER TABLE book DROP COLUMN IF EXISTS internal_group")
