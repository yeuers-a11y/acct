"""MCP 第二阶段：账务变更提案的格式 2 字段与令牌能力位。

Revision ID: 0057_mcp_accounting_proposals
Revises: 0056_subject_write_guards
Create Date: 2026-11-14

**只扩提案元数据，不动业务表。**

* ``mcp_token.can_propose_accounting_changes`` —— 默认 ``FALSE``。首期
  ``can_propose_changes`` 保持原样，既有令牌不会因第二阶段上线隐式获得
  删除/科目/状态/整理/结转/期间动作的提案能力。
* ``mcp_proposal.period_id`` 改为可空：纯科目动作没有单一会计期间。
* ``action_family`` / ``requires_password`` / ``password_reason`` —— 格式 2
  冻结载荷的动作族与服务端密码策略。``requires_password`` 默认 ``TRUE``，
  于是迁移前的首期提案仍按「确认要复核当前密码」读取。

升级是幂等的（``IF NOT EXISTS`` / ``DROP NOT NULL`` 本身幂等），与
``test_migration_guardrails`` 的「打回旧结构再升级一遍」兼容。
"""
from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "0057_mcp_accounting_proposals"
down_revision = "0056_subject_write_guards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mcp_token ADD COLUMN IF NOT EXISTS "
               "can_propose_accounting_changes BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("ALTER TABLE mcp_proposal ADD COLUMN IF NOT EXISTS "
               "action_family VARCHAR(32)")
    op.execute("ALTER TABLE mcp_proposal ADD COLUMN IF NOT EXISTS "
               "requires_password BOOLEAN NOT NULL DEFAULT TRUE")
    op.execute("ALTER TABLE mcp_proposal ADD COLUMN IF NOT EXISTS "
               "password_reason TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE mcp_proposal ALTER COLUMN period_id DROP NOT NULL")


def downgrade() -> None:
    # 纯科目提案没有期间；降级回「期间必填」前先给它一个**同账套**的期间。
    # 原来是全局 ``min(id)``：多账套下会把 A 账套的期间写到 B 账套的提案上，
    # 而 period_id 是 ON DELETE CASCADE —— 之后删 A 账套的期间会顺手删掉
    # B 账套这份提案的审计记录（2026-11-14 复核发现）。
    op.execute("""
        UPDATE mcp_proposal AS p
           SET period_id = (SELECT min(pp.id) FROM period pp
                             WHERE pp.book_id = p.book_id)
         WHERE p.period_id IS NULL
    """)
    # 账套连一个期间都没有时上面补不上；与其让 SET NOT NULL 抛一句和根因
    # 完全对不上的 NotNullViolation，不如在这里说清是什么挡住了回滚。
    left = op.get_bind().execute(
        text("SELECT count(*) FROM mcp_proposal WHERE period_id IS NULL")
    ).scalar_one()
    if left:
        raise RuntimeError(
            f"还有 {left} 条提案的账套找不到任何会计期间，无法降级回「期间必填」；"
            "请先给这些账套补上期间，或删除这些提案后再回滚")
    op.execute("ALTER TABLE mcp_proposal ALTER COLUMN period_id SET NOT NULL")
    op.execute("ALTER TABLE mcp_proposal DROP COLUMN IF EXISTS password_reason")
    op.execute("ALTER TABLE mcp_proposal DROP COLUMN IF EXISTS requires_password")
    op.execute("ALTER TABLE mcp_proposal DROP COLUMN IF EXISTS action_family")
    op.execute("ALTER TABLE mcp_token DROP COLUMN IF EXISTS "
               "can_propose_accounting_changes")
