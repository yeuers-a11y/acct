"""MCP 受控写入：``mcp_proposal`` 提案表 + 令牌提案能力位。

Revision ID: 0055_mcp_proposals
Revises: 0054_subject_parent_index
Create Date: 2026-11-14

**这一条改的是什么。**

MCP 面从「只读」扩到「AI 可以提交修改提案，但仍不能执行」：

* 新建 ``mcp_proposal`` 表 —— 冻结的预览、生命周期与执行回执；
* ``mcp_token.can_propose_changes`` —— 默认 ``FALSE``，**既有令牌升级后仍是
  只读**，不会因为上线自动获得提案能力。

业务数据（凭证/分录/科目/期间）一列都不动。执行入口只有 Web 的本人确认，
所以这张表里存的是「一份等待人工裁决的预览」，不是账。

**那张表刻意没有的东西。**

* 没有自增主键：``id`` 是高熵随机串。审核链接只放它，而它**只定位、
  不授权**（执行仍要登录 + 本人 + 当前密码）。
* 没有指向令牌/用户的级联删除：两者都只存整数 id + 名称快照。令牌是本人
  随时可删的私人凭据，提案是已发生的审核履历；删密钥不该连带抹掉它。
  这同时避免单账套备份恢复时撞到「目标库没有这些用户/令牌」的外键。
* 没有让 ``EXPIRED`` 落库：过期由每次读/确认按 ``expires_at`` 现场判断。

**幂等边界**是 ``(source_token_id, idempotency_key)`` 唯一约束。

**降级**只删表与一列。已执行的业务数据与审计一律不动 —— 回退关闭功能不是
反向覆盖已确认的账，也不该把这张表当回退步骤删掉（履历要留）。
"""
from __future__ import annotations

from alembic import op

revision = "0055_mcp_proposals"
down_revision = "0054_subject_parent_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 与 0034 同一个理由：迁移必须**幂等**（test_migration_guardrails 会把
    # 结构打回旧形态再升级一遍），所以用裸 SQL + IF NOT EXISTS。
    op.execute("""
        CREATE TABLE IF NOT EXISTS mcp_proposal (
            id VARCHAR(40) PRIMARY KEY,
            book_id INTEGER NOT NULL REFERENCES book(id) ON DELETE CASCADE,
            owner_user_id INTEGER NOT NULL,
            source_token_id INTEGER,
            source_token_name VARCHAR(64) NOT NULL DEFAULT '',
            period_id INTEGER NOT NULL REFERENCES period(id) ON DELETE CASCADE,
            period_code VARCHAR(16) NOT NULL,
            idempotency_key VARCHAR(128) NOT NULL,
            request_digest VARCHAR(64) NOT NULL,
            format_version INTEGER NOT NULL DEFAULT 1,
            reason TEXT NOT NULL DEFAULT '',
            operations JSONB NOT NULL DEFAULT '[]'::jsonb,
            dependencies JSONB NOT NULL DEFAULT '{}'::jsonb,
            preview_digest VARCHAR(64) NOT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
            result JSONB,
            error JSONB,
            expires_at TIMESTAMPTZ NOT NULL,
            decided_at TIMESTAMPTZ,
            confirmed_by VARCHAR(64),
            confirmed_user_id INTEGER,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_mcp_proposal_token_key
                UNIQUE (source_token_id, idempotency_key),
            CONSTRAINT ck_mcp_proposal_status CHECK (
                status IN ('PENDING','APPLIED','REJECTED','STALE','EXPIRED','REVOKED'))
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_mcp_proposal_book_owner "
               "ON mcp_proposal (book_id, owner_user_id, created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_mcp_proposal_status "
               "ON mcp_proposal (status)")

    # 令牌的提案能力位。``ADD COLUMN IF NOT EXISTS`` + DEFAULT FALSE：
    # 存量令牌整批保持只读，这正是方案要的「不隐式增权」。
    op.execute("ALTER TABLE mcp_token ADD COLUMN IF NOT EXISTS "
               "can_propose_changes BOOLEAN NOT NULL DEFAULT FALSE")

    # 与 ORM 的 onupdate 同一语义（db_init.sql 的 fn_touch_updated_at）。
    # DROP 先于 CREATE —— 触发器没有 IF NOT EXISTS。
    op.execute("DROP TRIGGER IF EXISTS trg_updated_at ON mcp_proposal")
    op.execute(
        "CREATE TRIGGER trg_updated_at BEFORE UPDATE ON mcp_proposal "
        "FOR EACH ROW EXECUTE FUNCTION fn_touch_updated_at()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_updated_at ON mcp_proposal")
    op.execute("DROP INDEX IF EXISTS ix_mcp_proposal_status")
    op.execute("DROP INDEX IF EXISTS ix_mcp_proposal_book_owner")
    op.execute("DROP TABLE IF EXISTS mcp_proposal")
    op.execute("ALTER TABLE mcp_token DROP COLUMN IF EXISTS can_propose_changes")
