"""MCP 高频只读路径复合索引补齐。

Revision ID: 0066_mcp_hot_path_indexes
Revises: 0065_db_tuning_indexes
Create Date: 2026-11-30

**只增 4 条复合索引，不动任何表结构与数据。** 降级逐条删除，完全无损。

1. ``ix_voucher_book_period_status`` on ``voucher (book_id, period_id, status)``
   服务 ``voucher_coverage`` / ``list_books`` / ``list_periods`` /
   ``income_expense_trend`` 的按期间汇总凭证张数与记账状态统计（支持 Index Only Scan）。
2. ``ix_subject_book_code`` on ``subject (book_id, code)``
   服务跨年度按科目编码查找（``fundline._account_aliases`` / ``list_fund_sources`` /
   ``accounting_context`` 现金科目提取 / ``find_subjects`` 跨年回溯）。
3. ``ix_bank_statement_book_subject_code`` on ``bank_statement (book_id, account_subject_code)``
   服务按 ``(book_id, account_subject_code)`` 查找跨年度对账单与统计份数。
4. ``ix_bank_statement_row_stmt_date_seq`` on ``bank_statement_row (statement_id, tx_date, seq)``
   服务 ``fundline.account_line`` 按对账单 + 交易日期区间拉取并排序流水行。
"""
from __future__ import annotations

from alembic import op

revision = "0066_mcp_hot_path_indexes"
down_revision = "0065_db_tuning_indexes"
branch_labels = None
depends_on = None

_INDEXES = (
    ("ix_voucher_book_period_status", "voucher", "(book_id, period_id, status)"),
    ("ix_subject_book_code", "subject", "(book_id, code)"),
    ("ix_bank_statement_book_subject_code", "bank_statement", "(book_id, account_subject_code)"),
    ("ix_bank_statement_row_stmt_date_seq", "bank_statement_row", "(statement_id, tx_date, seq)"),
)


def upgrade() -> None:
    for name, table, cols in _INDEXES:
        op.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} {cols}")


def downgrade() -> None:
    for name, _table, _cols in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
