"""提案能力默认全开：不再按令牌开关，建表默认值改成 TRUE 并把既有行补上。

Revision ID: 0059_mcp_propose_default_on
Revises: 0058_mcp_direct_execution
Create Date: 2026-11-14

用户 2026-11-14 定的：**「凭证提案」「账务变更提案」这两个每枚密钥各自的开关
不需要了，默认全开。** 服务端两个总开关（``MCP_WRITE_PROPOSALS_ENABLED`` /
``MCP_ACCOUNTING_PROPOSALS_ENABLED``）仍然是总闸，关掉时一律提不了。

* 列还在（校验链照样读它），只是默认值改成 ``TRUE``；
* 既有行一并补成 ``TRUE`` —— 界面已经没有开关了，留着 ``FALSE`` 的令牌会
  变成一扇**页面上打不开的门**。

升级幂等：``SET DEFAULT`` 与整表 ``UPDATE`` 都能重复执行。
"""
from __future__ import annotations

from alembic import op

revision = "0059_mcp_propose_default_on"
down_revision = "0058_mcp_direct_execution"
branch_labels = None
depends_on = None

COLUMNS = ("can_propose_changes", "can_propose_accounting_changes")


def upgrade() -> None:
    for column in COLUMNS:
        op.execute(f"ALTER TABLE mcp_token ALTER COLUMN {column} SET DEFAULT TRUE")
    # 只改动真需要改的行：表上有 ``trg_updated_at``，整表 UPDATE 会把每枚令牌的
    # updated_at 刷成迁移时刻（复核 2026-11-14 指出）。
    op.execute("UPDATE mcp_token SET " + ", ".join(f"{c} = TRUE" for c in COLUMNS)
               + " WHERE NOT (" + " AND ".join(f"{c} = TRUE" for c in COLUMNS) + ")")


def downgrade() -> None:
    # 回滚**一律关**（fail-closed）：升级把所有人补成了 TRUE，原值已经不在了，
    # 猜哪些行原本是 TRUE 只会更难解释；而且本次改动删掉了按密钥关闭的那个
    # PATCH 端点 —— 不关回去的话，回滚后这些能力没有任何界面能关掉。
    for column in COLUMNS:
        op.execute(f"ALTER TABLE mcp_token ALTER COLUMN {column} SET DEFAULT FALSE")
    op.execute("UPDATE mcp_token SET " + ", ".join(f"{c} = FALSE" for c in COLUMNS)
               + " WHERE " + " OR ".join(f"{c} = TRUE" for c in COLUMNS))
