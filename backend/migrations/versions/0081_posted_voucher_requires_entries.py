"""已记账凭证必须至少有一条分录（迁移 0081）

Revision ID: 0081_posted_requires_entries
Revises: 0080_book_scoped_links
Create Date: 2026-12-15

借贷平衡检查把空凭证的 0 = 0 当成通过，空凭证只能靠各应用入口拦截。
一张已记账凭证如果没有分录，账簿看不到金额，试算仍然平衡，凭证自身也缺少
可供复核的借貸内容。这里把已有余额触发器扩到状态变化，并检查分录数；事务
提交前能统一看到先改状态、再增删分录的完整结果，不必限制中间的草稿状态。
"""
from __future__ import annotations

from alembic import op

revision = "0081_posted_requires_entries"
down_revision = "0080_book_scoped_links"
branch_labels = None
depends_on = None


def _replace_balance_trigger(*, require_entries: bool) -> None:
    entry_guard = """
    IF v_status = 'POSTED' AND v_count = 0 THEN
        RAISE EXCEPTION '已记账凭证 % 没有任何分录', v_voucher_id
            USING ERRCODE = 'check_violation';
    END IF;
    """ if require_entries else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION fn_check_voucher_balance() RETURNS trigger AS $$
        DECLARE
            v_voucher_id bigint;
            v_voucher_ids bigint[];
            v_debit  numeric;
            v_credit numeric;
            v_count  bigint;
            v_status text;
            v_i integer;
        BEGIN
            IF TG_TABLE_NAME = 'voucher' THEN
                v_voucher_ids := ARRAY[
                    CASE WHEN TG_OP = 'DELETE' THEN OLD.id ELSE NEW.id END
                ];
            ELSIF TG_OP = 'DELETE' THEN
                v_voucher_ids := ARRAY[OLD.voucher_id];
            ELSIF TG_OP = 'UPDATE' THEN
                v_voucher_ids := ARRAY[OLD.voucher_id, NEW.voucher_id];
            ELSE
                v_voucher_ids := ARRAY[NEW.voucher_id];
            END IF;

            FOR v_i IN 1..array_length(v_voucher_ids, 1) LOOP
                v_voucher_id := v_voucher_ids[v_i];
                IF v_i > 1 AND v_voucher_id = v_voucher_ids[v_i - 1] THEN
                    CONTINUE;
                END IF;

                SELECT COUNT(*),
                       COALESCE(SUM(amount) FILTER (WHERE direction = 'DEBIT'), 0),
                       COALESCE(SUM(amount) FILTER (WHERE direction = 'CREDIT'), 0)
                  INTO v_count, v_debit, v_credit
                  FROM entry WHERE voucher_id = v_voucher_id;

                SELECT status INTO v_status FROM voucher WHERE id = v_voucher_id;
                {entry_guard}

                IF v_debit <> v_credit THEN
                    RAISE EXCEPTION '凭证 % 借贷不平衡：借方 % / 贷方 %',
                        v_voucher_id, v_debit, v_credit
                        USING ERRCODE = 'check_violation';
                END IF;
            END LOOP;
            RETURN NULL;
        END; $$ LANGUAGE plpgsql
    """)


def upgrade() -> None:
    op.execute("""
        DO $$
        DECLARE
            bad_bigint bigint;
        BEGIN
            SELECT count(*) INTO bad_bigint
              FROM voucher v
             WHERE v.status = 'POSTED'
               AND NOT EXISTS (
                   SELECT 1 FROM entry e WHERE e.voucher_id = v.id
               );
            IF bad_bigint > 0 THEN
                RAISE EXCEPTION '发现 % 张没有任何分录的已记账凭证，迁移已中止',
                    bad_bigint USING ERRCODE = 'check_violation';
            END IF;
        END
        $$;
    """)
    _replace_balance_trigger(require_entries=True)
    op.execute("DROP TRIGGER IF EXISTS trg_voucher_balance ON voucher")
    op.execute("""
        CREATE CONSTRAINT TRIGGER trg_voucher_balance
            AFTER INSERT OR UPDATE OF status ON voucher
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION fn_check_voucher_balance()
    """)
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_entry_move_guard() RETURNS trigger AS $$
        DECLARE
            v_status text;
            v_source text;
            v_no     text;
        BEGIN
            SELECT status, source, voucher_no
              INTO v_status, v_source, v_no
              FROM voucher
             WHERE id = OLD.voucher_id;

            IF v_status = 'POSTED' AND v_source <> 'CARRY_FORWARD' THEN
                RAISE EXCEPTION
                    '凭证 % 已记账，不能把它的分录改挂到别的凭证；如需改动请先反记账',
                    v_no USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql
    """)
    op.execute("DROP TRIGGER IF EXISTS trg_entry_lock_guard_move ON entry")
    op.execute("""
        CREATE TRIGGER trg_entry_lock_guard_move
            BEFORE UPDATE OF voucher_id ON entry
            FOR EACH ROW
            WHEN (OLD.voucher_id IS DISTINCT FROM NEW.voucher_id)
            EXECUTE FUNCTION fn_entry_move_guard()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_entry_lock_guard_move ON entry")
    op.execute("DROP FUNCTION IF EXISTS fn_entry_move_guard()")
    op.execute("DROP TRIGGER IF EXISTS trg_voucher_balance ON voucher")
    op.execute("""
        CREATE CONSTRAINT TRIGGER trg_voucher_balance
            AFTER INSERT ON voucher
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW EXECUTE FUNCTION fn_check_voucher_balance()
    """)
    _replace_balance_trigger(require_entries=False)
