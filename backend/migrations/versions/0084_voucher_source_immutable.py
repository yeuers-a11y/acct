"""凭证来源创建后不可修改（迁移 0084）

Revision ID: 0084_voucher_source_immutable
Revises: 0083_subject_full_path_unbounded
Create Date: 2026-12-15
"""
from __future__ import annotations

from alembic import op

revision = "0084_voucher_source_immutable"
down_revision = "0083_subject_full_path_unbounded"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_posted_voucher_guard() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE' AND NEW.source IS DISTINCT FROM OLD.source THEN
                RAISE EXCEPTION '凭证 % 的来源创建后不可修改', OLD.voucher_no
                    USING ERRCODE = 'check_violation';
            END IF;

            IF TG_OP = 'UPDATE' THEN
                IF NEW.status IS DISTINCT FROM OLD.status THEN
                    IF NOT ((OLD.status = 'UNPOSTED' AND NEW.status = 'POSTED')
                         OR (OLD.status = 'POSTED'   AND NEW.status = 'UNPOSTED')) THEN
                        RAISE EXCEPTION '凭证 % 的状态只能由未记账改已记账（或反向），不能直接改写', OLD.voucher_no
                            USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN NEW;
                END IF;

                IF NEW.voucher_no IS DISTINCT FROM OLD.voucher_no
                   AND NEW.voucher_date  IS NOT DISTINCT FROM OLD.voucher_date
                   AND NEW.period_id     IS NOT DISTINCT FROM OLD.period_id
                   AND NEW.source        IS NOT DISTINCT FROM OLD.source
                   AND NEW.remark        IS NOT DISTINCT FROM OLD.remark
                   AND NEW.attachments   IS NOT DISTINCT FROM OLD.attachments
                   AND NEW.created_by    IS NOT DISTINCT FROM OLD.created_by
                   AND NEW.posted_by     IS NOT DISTINCT FROM OLD.posted_by
                   AND NEW.posted_at     IS NOT DISTINCT FROM OLD.posted_at THEN
                    RETURN NEW;
                END IF;
            END IF;

            IF OLD.source = 'CARRY_FORWARD' THEN
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END IF;

            IF OLD.status = 'POSTED' THEN
                RAISE EXCEPTION '凭证 % 已记账，不能修改或删除；如需改动请先反记账', OLD.voucher_no
                    USING ERRCODE = 'check_violation';
            END IF;

            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_posted_voucher_guard() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF NEW.status IS DISTINCT FROM OLD.status THEN
                    IF NOT ((OLD.status = 'UNPOSTED' AND NEW.status = 'POSTED')
                         OR (OLD.status = 'POSTED'   AND NEW.status = 'UNPOSTED')) THEN
                        RAISE EXCEPTION '凭证 % 的状态只能由未记账改已记账（或反向），不能直接改写', OLD.voucher_no
                            USING ERRCODE = 'check_violation';
                    END IF;
                    RETURN NEW;
                END IF;

                IF NEW.voucher_no IS DISTINCT FROM OLD.voucher_no
                   AND NEW.voucher_date  IS NOT DISTINCT FROM OLD.voucher_date
                   AND NEW.period_id     IS NOT DISTINCT FROM OLD.period_id
                   AND NEW.source        IS NOT DISTINCT FROM OLD.source
                   AND NEW.remark        IS NOT DISTINCT FROM OLD.remark
                   AND NEW.attachments   IS NOT DISTINCT FROM OLD.attachments
                   AND NEW.created_by    IS NOT DISTINCT FROM OLD.created_by
                   AND NEW.posted_by     IS NOT DISTINCT FROM OLD.posted_by
                   AND NEW.posted_at     IS NOT DISTINCT FROM OLD.posted_at THEN
                    RETURN NEW;
                END IF;
            END IF;

            IF OLD.source = 'CARRY_FORWARD' THEN
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END IF;

            IF OLD.status = 'POSTED' THEN
                RAISE EXCEPTION '凭证 % 已记账，不能修改或删除；如需改动请先反记账', OLD.voucher_no
                    USING ERRCODE = 'check_violation';
            END IF;

            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END; $$ LANGUAGE plpgsql
    """)
