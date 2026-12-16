"""附属表引用的账套归属守卫（迁移 0086）

Revision ID: 0086_book_scoped_aux_links
Revises: 0085_subject_caliber_scope
Create Date: 2026-12-15

迁移 0080 已用复合外键守住凭证、分录、期初、科目父级和期间的核心归属。
银行流水、发票配置与记录、报表结果、MCP 提案、幂等占位等附属表仍各自持
有 book_id，但外键只引用目标的全局 id：应用漏查一次，就能把一本账的记录
挂到另一本账的科目、凭证、发票或期间上。

这些关系列有可空场景，表也较多。这里不改各列现有外键的身份，用统一触发器
在写入前核对目标账套；全局报表模板的 book_id 为空，仍允许被任何账套引用。
银行流水行科目表没有自己的 book_id，单独沿父流水行核对。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0086_book_scoped_aux_links"
down_revision = "0085_subject_caliber_scope"
branch_labels = None
depends_on = None


LINKS = (
    ("bank_statement", "account_subject_id", "subject"),
    ("bank_statement_row", "statement_id", "bank_statement"),
    ("bank_statement_row", "matched_voucher_id", "voucher"),
    ("bank_statement_row", "review_voucher_id", "voucher"),
    ("bank_statement_row", "matched_invoice_record_id", "invoice_record"),
    ("bank_statement_rule", "subject_id", "subject"),
    ("invoice_config", "output_tax_subject_id", "subject"),
    ("invoice_config", "input_credit_subject_id", "subject"),
    ("invoice_config", "output_debit_subject_id", "subject"),
    ("invoice_config", "input_fallback_subject_id", "subject"),
    ("invoice_config", "output_fallback_subject_id", "subject"),
    ("invoice_record", "batch_id", "invoice_batch"),
    ("invoice_record", "voucher_id", "voucher"),
    ("invoice_rule", "subject_id", "subject"),
    ("mcp_proposal", "period_id", "period"),
    ("report_result", "period_id", "period"),
    ("report_result", "template_id", "report_template"),
    ("voucher_idempotency", "voucher_id", "voucher"),
)


def _trigger_name(table: str, column: str) -> str:
    return f"trg_{table}_{column}_book"


def upgrade() -> None:
    bind = op.get_bind()
    for table, column, target in LINKS:
        bad = bind.execute(sa.text(f"""
            SELECT count(*)
              FROM {table} child
              JOIN {target} parent ON parent.id = child.{column}
             WHERE child.{column} IS NOT NULL
               AND parent.book_id IS NOT NULL
               AND parent.book_id <> child.book_id
        """)).scalar_one()
        if bad:
            raise RuntimeError(
                f"{table}.{column} 有 {bad} 条记录引用了别的账套的 {target}，"
                "迁移已中止，不替用户猜测应归哪一本账")

    bad = bind.execute(sa.text("""
        SELECT count(*)
          FROM bank_statement_row_subject child
          JOIN bank_statement_row parent ON parent.id = child.row_id
          JOIN subject subject ON subject.id = child.subject_id
         WHERE parent.book_id <> subject.book_id
    """)).scalar_one()
    if bad:
        raise RuntimeError(
            f"bank_statement_row_subject 有 {bad} 条流水的对方科目属于别的账套，"
            "迁移已中止")

    op.execute("""
        CREATE OR REPLACE FUNCTION fn_book_scoped_ref_guard()
        RETURNS trigger AS $$
        DECLARE
            v_value bigint;
            v_book bigint;
        BEGIN
            v_value := (to_jsonb(NEW) ->> TG_ARGV[1])::bigint;
            IF v_value IS NULL OR NEW.book_id IS NULL THEN
                RETURN NEW;
            END IF;

            EXECUTE format('SELECT book_id FROM %I WHERE id = $1', TG_ARGV[0])
               INTO v_book
              USING v_value;

            IF v_book IS NOT NULL AND v_book <> NEW.book_id THEN
                RAISE EXCEPTION
                    '%.% 引用的 % #% 属于账套 %，不属于当前账套 %',
                    TG_TABLE_NAME, TG_ARGV[1], TG_ARGV[0], v_value, v_book,
                    NEW.book_id
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)

    for table, column, target in LINKS:
        trigger = _trigger_name(table, column)
        op.execute(f"DROP TRIGGER IF EXISTS {trigger} ON {table}")
        op.execute(f"""
            CREATE TRIGGER {trigger}
            BEFORE INSERT OR UPDATE OF book_id, {column} ON {table}
            FOR EACH ROW
            EXECUTE FUNCTION fn_book_scoped_ref_guard('{target}', '{column}')
        """)

    op.execute("""
        CREATE OR REPLACE FUNCTION fn_bank_row_subject_book_guard()
        RETURNS trigger AS $$
        DECLARE
            v_row_book bigint;
            v_subject_book bigint;
        BEGIN
            SELECT r.book_id, s.book_id
              INTO v_row_book, v_subject_book
              FROM bank_statement_row r
              JOIN subject s ON s.id = NEW.subject_id
             WHERE r.id = NEW.row_id;
            IF v_row_book IS NOT NULL AND v_subject_book IS NOT NULL
               AND v_row_book <> v_subject_book THEN
                RAISE EXCEPTION
                    '流水行科目 #% 属于账套 %，不属于流水行所属账套 %',
                    NEW.subject_id, v_subject_book, v_row_book
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute(
        "DROP TRIGGER IF EXISTS trg_bank_row_subject_book ON bank_statement_row_subject"
    )
    op.execute("""
        CREATE TRIGGER trg_bank_row_subject_book
        BEFORE INSERT OR UPDATE OF row_id, subject_id ON bank_statement_row_subject
        FOR EACH ROW EXECUTE FUNCTION fn_bank_row_subject_book_guard()
    """)


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_bank_row_subject_book ON bank_statement_row_subject"
    )
    op.execute("DROP FUNCTION IF EXISTS fn_bank_row_subject_book_guard()")
    for table, column, _target in reversed(LINKS):
        op.execute(f"DROP TRIGGER IF EXISTS {_trigger_name(table, column)} ON {table}")
    op.execute("DROP FUNCTION IF EXISTS fn_book_scoped_ref_guard()")
