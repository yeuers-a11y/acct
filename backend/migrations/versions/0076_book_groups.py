"""账套磁贴的**分组**（每人一份）

Revision ID: 0076_book_groups
Revises: 0075_mcp_perf_indexes
Create Date: 2026-12-08

**分组是什么。** 账套磁贴的工作台布局里，除了「谁在谁前面」（那一列是
`sys_user_book.sort_order`），还有「这本账归哪一组」。分组同样是
**每个人各自一份**的布局：甲把星悦荟那几本放进「自营」，乙根本没这个组。
所以它落在**用户维度**上，不落在 `book` 上 —— 写进 book 就成了
「甲分一下，乙的页面跟着变」。

**为什么是一张新表，而不是授权行上一个 `group_name` 文本列。**
分组有名字、有先后、能改名也能删掉；组内序号又要求分组是一个**实体**
（序号是「这一组里的第几本」）。文本列撑不起这四件事，所以单开一张
`sys_user_book_group`，而「这本账归哪一组」落在授权行的
`group_id` 上 —— 与 `sort_order` 同源。

**删组时账套怎么办。** 外键 `ON DELETE SET NULL`：组没了，
组里的账套回到「未分组」，一本都不少。删组不是删账。

**幂等。** 建表与建索引都带 `IF NOT EXISTS`，加列与加外键都写成
「先看有没有、没有才加」—— 运维重跑 `upgrade head` 不会撞
DuplicateTable，也不会在 `sys_user_book` 上多出第二份结构
（见 tests/test_migration_guardrails.py 里「重复 upgrade head 两次结构不变」）。

**没有改 `db_init.sql`。** 这里交付的是一张**新表**与一条普通外键，
不是一条护栏；那份文件从头到尾只装触发器与约束，重放它的收益为零。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0076_book_groups"
down_revision = "0075_mcp_perf_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sys_user_book_group",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        # 与模型 models/system.py::UserBookGroup 逐列对齐（组名上限 64，
        # 与 sys_user.real_name 同一档：超长时接口回 422，而不是让数据库
        # 截断后回一句 500）。
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["user_id"], ["sys_user.id"],
                                name="fk_sys_user_book_group_user",
                                ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "name", name="uq_user_book_group_name"),
        if_not_exists=True,
    )
    op.create_index("ix_user_book_group_user", "sys_user_book_group",
                    ["user_id"], unique=False, if_not_exists=True)

    op.execute(
        "ALTER TABLE sys_user_book ADD COLUMN IF NOT EXISTS group_id INTEGER"
    )
    # 外键单独加，且先看有没有 —— 表可能已经建好（重放），这时约束也在了。
    op.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE conname = 'fk_sys_user_book_group'
                  AND conrelid = 'sys_user_book'::regclass
            ) THEN
                ALTER TABLE sys_user_book
                    ADD CONSTRAINT fk_sys_user_book_group
                    FOREIGN KEY (group_id)
                    REFERENCES sys_user_book_group(id) ON DELETE SET NULL;
            END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE sys_user_book
            DROP CONSTRAINT IF EXISTS fk_sys_user_book_group
    """)
    op.execute("ALTER TABLE sys_user_book DROP COLUMN IF EXISTS group_id")
    op.drop_index("ix_user_book_group_user", table_name="sys_user_book_group",
                  if_exists=True)
    op.drop_table("sys_user_book_group", if_exists=True)
