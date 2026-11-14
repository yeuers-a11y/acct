"""第二阶段补一条：免身份验证的动作由 AI 直接执行（提案行记下这件事）。

Revision ID: 0058_mcp_direct_execution
Revises: 0057_mcp_accounting_proposals
Create Date: 2026-11-14

* ``mcp_proposal.executed_directly`` —— 默认 ``FALSE``：既有提案全是「本人
  复核密码后确认」的。改这一列才能回答「这笔改动谁拍板」。

**只扩提案元数据，不动业务表。** 升级幂等（``ADD COLUMN IF NOT EXISTS``），
与 ``test_migration_guardrails`` 的「打回旧结构再升级一遍」兼容。
"""
from __future__ import annotations

from alembic import op

revision = "0058_mcp_direct_execution"
down_revision = "0057_mcp_accounting_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mcp_proposal ADD COLUMN IF NOT EXISTS "
               "executed_directly BOOLEAN NOT NULL DEFAULT FALSE")


def downgrade() -> None:
    op.execute("ALTER TABLE mcp_proposal DROP COLUMN IF EXISTS executed_directly")
