"""MCP 性能优化：共享卡、银行流水、凭证与发票高频查询索引补齐。

Revision ID: 0075_mcp_perf_indexes
Revises: 0074_taxdecl_drop_net_items
Create Date: 2026-12-06

对应 ``docs/MCP性能优化探索报告_20261206.md`` P2-2 索引清单，只增索引，不动任何表结构与数据。
"""
from __future__ import annotations

from alembic import op

revision = "0075_mcp_perf_indexes"
down_revision = "0074_taxdecl_drop_net_items"
branch_labels = None
depends_on = None

_BTREE_INDEXES = (
    (
        "ix_sharedcard_recon_root_book",
        "sharedcard_recon",
        "(root_id, book_id) WHERE root_id IS NOT NULL",
    ),
    (
        "ix_sharedcard_recon_card_kind_id",
        "sharedcard_recon",
        "(card_id, kind, id)",
    ),
    (
        "ix_sharedcard_row_stmt_id",
        "sharedcard_row",
        "(stmt_id, id)",
    ),
    (
        "ix_sharedcard_member_book_subject",
        "sharedcard_member",
        "(book_id, subject_code) WHERE enabled IS TRUE",
    ),
    (
        "ix_invoice_record_book_status_date",
        "invoice_record",
        "(book_id, status, issue_date)",
    ),
    (
        "ix_bank_stmt_row_unmatched",
        "bank_statement_row",
        "(book_id, tx_date) WHERE matched_voucher_id IS NULL AND status <> 'IGNORED'",
    ),
)

_TRGM_INDEXES = (
    ("ix_bank_stmt_row_purpose_trgm", "bank_statement_row", "purpose", ""),
    ("ix_bank_stmt_row_cp_acct_trgm", "bank_statement_row", "counterparty_account", ""),
    ("ix_sharedcard_row_purpose_trgm", "sharedcard_row", "purpose", ""),
    ("ix_sharedcard_row_cp_acct_trgm", "sharedcard_row", "cp_account", ""),
    ("ix_voucher_no_trgm", "voucher", "voucher_no", ""),
    ("ix_voucher_remark_trgm", "voucher", "remark", " WHERE remark <> ''"),
)


def upgrade() -> None:
    for name, table, defn in _BTREE_INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {defn}")

    raw = op.get_bind().connection.driver_connection
    with raw.cursor() as cur:
        def _format_stmt(idx_name: str, tbl: str, col: str, where_clause: str) -> str:
            # where_clause 会被塞进 format() 的**单引号字符串**里，所以它自己
            # 带的单引号必须先加倍，否则 `remark <> ''` 会把外层字符串提前闭合，
            # 报 unterminated quoted string。
            escaped = where_clause.replace("'", "''")
            return (
                f"        EXECUTE format("
                f"'CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl} "
                f"USING gin ({col} %I.gin_trgm_ops){escaped}', "
                f"ext_schema);"
            )

        idx_stmts = "\n".join(_format_stmt(*row) for row in _TRGM_INDEXES)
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
    for name, _tbl, _col, _where in reversed(_TRGM_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    for name, _tbl, _defn in reversed(_BTREE_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
