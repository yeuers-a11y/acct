"""科目完整路径冗余列与 pg_trgm GIN 模糊检索索引。

Revision ID: 0072_subject_full_path_trgm
Revises: 0071_book_accounting_notes
Create Date: 2026-12-04

1. 给 ``subject`` 表新增 ``full_path TEXT NOT NULL DEFAULT ''``，一次性用递归 CTE
   回填存量科目的完整路径（如 ``应付账款押金 › 云座2号 › 7层 › 712``），再重放
   ``db_init.sql`` 装上双向维护触发器（``trg_subject_full_path_sync`` +
   ``trg_subject_full_path_cascade``），彻底消灭高频查询里的递归 CTE；
2. 尝试启用 PostgreSQL 原生扩展 ``pg_trgm``（按扩展所在 schema 动态解析
   ``gin_trgm_ops``，兼容隔离 ``search_path``；若当前账号无权安装扩展则安全跳过），
   在 ``subject`` / ``entry`` / ``bank_statement_row`` / ``sharedcard_row`` 的高频
   ``ILIKE '%...%'`` 文本列建 GIN 三元组索引，把全表顺序扫描变为毫秒级索引查询。

全段幂等（``IF NOT EXISTS`` / ``IS DISTINCT FROM``），重复 ``upgrade head`` 无副作用。

**关于普通 ``CREATE INDEX``（非 ``CONCURRENTLY``）的说明（同迁移 0006 / 0065）**：
本仓迁移在 ``schema_version.upgrade_to_head`` 的单一外层事务里运行，PostgreSQL
不允许事务内执行 ``CREATE INDEX CONCURRENTLY``。普通建索引在建表期间会持
``SHARE`` 锁（挡写不挡读）。若在业务高峰期发布且 ``entry`` /
``bank_statement_row`` / ``sharedcard_row`` 行数较大，运维可在执行
``alembic upgrade head`` 之前先用 ``psql`` 提前执行同名
``CREATE INDEX CONCURRENTLY IF NOT EXISTS`` 预建以下索引（零写阻塞），
随后迁移内的 ``IF NOT EXISTS`` 会直接跳过：

* ``ix_entry_summary_trgm`` ON ``entry USING gin (summary gin_trgm_ops)``
* ``ix_bank_stmt_row_summary_trgm`` ON ``bank_statement_row USING gin (summary gin_trgm_ops)``
* ``ix_bank_stmt_row_cp_name_trgm`` ON ``bank_statement_row USING gin (counterparty_name gin_trgm_ops)``
* ``ix_sharedcard_row_summary_trgm`` ON ``sharedcard_row USING gin (summary gin_trgm_ops)``
* ``ix_sharedcard_row_cp_name_trgm`` ON ``sharedcard_row USING gin (cp_name gin_trgm_ops)``
"""
from __future__ import annotations

from pathlib import Path

from alembic import op

revision = "0072_subject_full_path_trgm"
down_revision = "0071_book_accounting_notes"
branch_labels = None
depends_on = None

SQL_FILE = Path(__file__).resolve().parents[2] / "app" / "core" / "db_init.sql"

_TRGM_INDEXES = (
    ("ix_subject_full_path_trgm", "subject", "full_path"),
    ("ix_subject_code_trgm", "subject", "code"),
    ("ix_entry_summary_trgm", "entry", "summary"),
    ("ix_bank_stmt_row_summary_trgm", "bank_statement_row", "summary"),
    ("ix_bank_stmt_row_cp_name_trgm", "bank_statement_row", "counterparty_name"),
    ("ix_sharedcard_row_summary_trgm", "sharedcard_row", "summary"),
    ("ix_sharedcard_row_cp_name_trgm", "sharedcard_row", "cp_name"),
)


def upgrade() -> None:
    op.execute(
        "ALTER TABLE subject "
        "ADD COLUMN IF NOT EXISTS full_path TEXT NOT NULL DEFAULT ''"
    )

    # 一次性回填存量科目的完整路径（仅改值不同的行，重复执行更新 0 行）。
    op.execute("""
        WITH RECURSIVE tree AS (
            SELECT id, COALESCE(name, '')::text AS path, 1 AS depth
            FROM subject
            WHERE parent_id IS NULL
            UNION ALL
            SELECT c.id,
                   CASE
                       WHEN tree.path <> '' THEN tree.path || ' › ' || COALESCE(c.name, '')
                       ELSE COALESCE(c.name, '')
                   END,
                   tree.depth + 1
            FROM subject c
            JOIN tree ON c.parent_id = tree.id
            WHERE tree.depth < 16
        )
        UPDATE subject s
           SET full_path = tree.path
          FROM tree
         WHERE s.id = tree.id
           AND s.full_path IS DISTINCT FROM tree.path
    """)
    # 孤立节点兜底（理论上受外键约束不存在，仅作防御）。
    op.execute("""
        UPDATE subject
           SET full_path = COALESCE(name, '')
         WHERE full_path = ''
           AND COALESCE(name, '') <> ''
    """)

    # 重放 db_init.sql，将 trg_subject_full_path_sync / trg_subject_full_path_cascade
    # 从唯一事实来源安装到当前 schema（与 0056 同一路径）。
    raw = op.get_bind().connection.driver_connection
    with raw.cursor() as cur:
        cur.execute(SQL_FILE.read_text(encoding="utf-8"))

        # 启用 pg_trgm 并按其实际所在 schema 创建 GIN 三元组索引（兼容隔离 search_path）。
        idx_stmts = "\n".join(
            f"        EXECUTE format("
            f"'CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl} USING gin ({col} %I.gin_trgm_ops)', "
            f"ext_schema);"
            for idx_name, tbl, col in _TRGM_INDEXES
        )
        cur.execute(f"""
DO $$
DECLARE
    ext_schema text;
BEGIN
    BEGIN
        CREATE EXTENSION IF NOT EXISTS pg_trgm;
    EXCEPTION WHEN insufficient_privilege OR undefined_file THEN
        RAISE NOTICE 'pg_trgm 扩展不可用或当前账号无权安装，跳过 GIN 索引创建';
    END;

    SELECT n.nspname INTO ext_schema
      FROM pg_extension e
      JOIN pg_namespace n ON n.oid = e.extnamespace
     WHERE e.extname = 'pg_trgm';

    IF ext_schema IS NOT NULL THEN
{idx_stmts}
    END IF;
END $$;
""")


def downgrade() -> None:
    for idx_name, _tbl, _col in reversed(_TRGM_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {idx_name}")
    op.execute("DROP TRIGGER IF EXISTS trg_subject_full_path_cascade ON subject")
    op.execute("DROP TRIGGER IF EXISTS trg_subject_full_path_sync ON subject")
    op.execute("DROP FUNCTION IF EXISTS fn_subject_full_path_cascade()")
    op.execute("DROP FUNCTION IF EXISTS fn_subject_full_path_sync()")
    op.execute("ALTER TABLE subject DROP COLUMN IF EXISTS full_path")
