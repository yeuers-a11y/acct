"""MCP 限流计数挪进库里：``mcp_rate_bucket``（迁移 0078）

Revision ID: 0078_mcp_rate_bucket
Revises: 0077_global_archive
Create Date: 2026-12-08

从前每小时调用上限数在**进程内存**里：生产多 worker，实际上限是「配置值 ×
worker 数」，同一用户落在哪个 worker 上数出来就不一样。现在每个用户一行、
所有 worker 共用一份计数（见 ``app/mcp/auth.py::check_rate_limit``）。

**UNLOGGED**：每次调用写一次，不记 WAL；崩溃后计数清零，对限流无害。
**幂等**：``IF NOT EXISTS`` / ``IF EXISTS``，重跑 ``upgrade head`` 不会撞。
"""
from __future__ import annotations

from alembic import op

revision = "0078_mcp_rate_bucket"
down_revision = "0077_global_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE UNLOGGED TABLE IF NOT EXISTS mcp_rate_bucket (
            user_id      INTEGER PRIMARY KEY,
            window_start TIMESTAMPTZ NOT NULL,
            calls        INTEGER NOT NULL
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS mcp_rate_bucket")
