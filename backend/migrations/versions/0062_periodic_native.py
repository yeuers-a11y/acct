"""周期记账的四张表从插件表空间搬进宿主：改名 + 授权表。

Revision ID: 0062_periodic_native
Revises: 0061_sharedcard_native
Create Date: 2026-11-22

**为什么搬家**：周期记账是**生产在用**的记账入口（规则 15 条、执行台账 55 行），
而且它挂在宿主的两条流程上（结账钩子 ``on_period_close``、每天 07:17 的定时
任务）。插件平台废弃之后，它必须由宿主自己拥有（见
``docs/共享卡内化与插件平台取舍_20261122.md`` 阶段 2）。

**为什么必须改名**：与 0061 同一条理由 —— 插件表的 ``cleanup`` 端点按
``plugin_<digest>_`` 前缀 DROP 表，旧表名就是给宿主数据留的一把上了膛的枪。

* **表在**（生产与本机：插件装过）→ ``ALTER TABLE ... RENAME TO``，数据一行
  不动，约束与索引一并改名。
* **表不在**（全新库）→ 按插件迁移 0001/0002 的同一份结构建宿主表。

**授权表 ``periodic_access``**：插件时代周期记账也是「管理员逐个授权」的
（``access_default='none'``）。平台一撤，这道门由宿主自己守 —— 把
``plugin_user_access`` 里周期记账那几行搬过来，**含已撤销的**（撤过的人不该
因为平台撤掉就「顺手复活」）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0062_periodic_native"
down_revision = "0061_sharedcard_native"
branch_labels = None
depends_on = None

PLUGIN_ID = "com.cwq.periodic"
OLD = "plugin_769c8e79a72c_"

#: 插件表后缀 → 宿主表名。
TABLES = {
    "rule": "periodic_rule",
    "run": "periodic_run",
    "amort_plan": "periodic_amort_plan",
    "amort_run": "periodic_amort_run",
}

#: 改名时要一并改的约束与索引名（PostgreSQL 改表名不动这些名字）。
RENAMES = {
    "rule": [
        ("plugin_769c8e79a72c_rule_pkey", "periodic_rule_pkey"),
        ("plugin_769c8e79a72c_rule_book_id_fkey", "periodic_rule_book_id_fkey"),
        ("uq_plugin_769c8e79a72c_rule_book_name", "uq_periodic_rule_book_name"),
        ("uq_plugin_769c8e79a72c_rule_book_id", "uq_periodic_rule_book_id"),
        ("ix_plugin_769c8e79a72c_rule_book", "ix_periodic_rule_book"),
    ],
    "run": [
        ("plugin_769c8e79a72c_run_pkey", "periodic_run_pkey"),
        ("plugin_769c8e79a72c_run_book_id_fkey", "periodic_run_book_id_fkey"),
        ("uq_plugin_769c8e79a72c_run_period", "uq_periodic_run_period"),
        ("fk_plugin_769c8e79a72c_run_rule", "fk_periodic_run_rule"),
        ("ix_plugin_769c8e79a72c_run_book_period", "ix_periodic_run_book_period"),
    ],
    "amort_plan": [
        ("plugin_769c8e79a72c_amort_plan_pkey", "periodic_amort_plan_pkey"),
        ("plugin_769c8e79a72c_amort_plan_book_id_fkey", "periodic_amort_plan_book_id_fkey"),
        ("uq_plugin_769c8e79a72c_amort_plan_book_name", "uq_periodic_amort_plan_book_name"),
        ("uq_plugin_769c8e79a72c_amort_plan_book_id", "uq_periodic_amort_plan_book_id"),
        ("ix_plugin_769c8e79a72c_amort_plan_book", "ix_periodic_amort_plan_book"),
    ],
    "amort_run": [
        ("plugin_769c8e79a72c_amort_run_pkey", "periodic_amort_run_pkey"),
        ("plugin_769c8e79a72c_amort_run_book_id_fkey", "periodic_amort_run_book_id_fkey"),
        ("uq_plugin_769c8e79a72c_amort_run_period", "uq_periodic_amort_run_period"),
        ("fk_plugin_769c8e79a72c_amort_run_plan", "fk_periodic_amort_run_plan"),
        ("ix_plugin_769c8e79a72c_amort_run_book_period", "ix_periodic_amort_run_book_period"),
    ],
}


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _constraint_names(bind, table: str) -> set[str]:
    return set(bind.execute(
        sa.text("SELECT conname FROM pg_constraint WHERE conrelid = to_regclass(:t)"),
        {"t": table}).scalars().all())


def _index_names(bind, table: str) -> set[str]:
    return set(bind.execute(
        sa.text("SELECT indexname FROM pg_indexes "
                "WHERE schemaname = current_schema() AND tablename = :t"),
        {"t": table}).scalars().all())


def _rename(bind, suffix: str, target: str) -> None:
    source = OLD + suffix
    op.rename_table(source, target)
    op.execute('ALTER SEQUENCE IF EXISTS "%s_id_seq" RENAME TO "%s_id_seq"' % (source, target))
    constraints = _constraint_names(bind, target)
    indexes = _index_names(bind, target)
    for old, new in RENAMES.get(suffix, []):
        if new in constraints:
            op.execute('ALTER TABLE "%s" RENAME CONSTRAINT "%s" TO "%s"' % (target, new, old))
        elif new in indexes:
            op.execute('ALTER INDEX "%s" RENAME TO "%s"' % (new, old))


def _create_missing(bind) -> None:
    """插件表不在的地方，按插件迁移 0001/0002 的同一份结构建宿主表。"""
    existing = _table_names(bind)

    if TABLES["rule"] not in existing:
        op.create_table(
            TABLES["rule"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("day_of_month", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("amount", sa.String(32), nullable=False, server_default="0"),
            sa.Column("entries", sa.JSON(), nullable=False),
            sa.Column("remark", sa.String(120), nullable=False, server_default=""),
            sa.Column("attachments", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("start_label", sa.String(7), nullable=False, server_default=""),
            sa.Column("end_label", sa.String(7), nullable=False, server_default=""),
            sa.Column("note", sa.String(200), nullable=False, server_default=""),
            sa.Column("sort_no", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("book_id", "name", name="uq_periodic_rule_book_name"),
            sa.UniqueConstraint("book_id", "id", name="uq_periodic_rule_book_id"),
        )
        op.create_index("ix_periodic_rule_book", TABLES["rule"], ["book_id"])

    if TABLES["run"] not in existing:
        op.create_table(
            TABLES["run"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("rule_id", sa.Integer(), nullable=False),
            sa.Column("period_year", sa.Integer(), nullable=False),
            sa.Column("period_month", sa.Integer(), nullable=False),
            sa.Column("voucher_id", sa.Integer(), nullable=True),
            sa.Column("voucher_no", sa.String(32), nullable=False, server_default=""),
            sa.Column("voucher_date", sa.String(10), nullable=False, server_default=""),
            sa.Column("amount", sa.String(32), nullable=False, server_default="0"),
            sa.Column("trigger", sa.String(16), nullable=False, server_default="manual"),
            sa.Column("remark", sa.String(200), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("book_id", "rule_id", "period_year", "period_month",
                                name="uq_periodic_run_period"),
            sa.ForeignKeyConstraint(["book_id", "rule_id"],
                                    ["periodic_rule.book_id", "periodic_rule.id"],
                                    name="fk_periodic_run_rule", ondelete="CASCADE"),
        )
        op.create_index("ix_periodic_run_book_period", TABLES["run"],
                        ["book_id", "period_year", "period_month"])

    if TABLES["amort_plan"] not in existing:
        op.create_table(
            TABLES["amort_plan"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("total_amount", sa.String(32), nullable=False, server_default="0"),
            sa.Column("period_count", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("start_label", sa.String(7), nullable=False, server_default=""),
            sa.Column("day_of_month", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("debit_code", sa.String(32), nullable=False, server_default=""),
            sa.Column("credit_code", sa.String(32), nullable=False, server_default=""),
            sa.Column("summary", sa.String(256), nullable=False, server_default=""),
            sa.Column("remark", sa.String(120), nullable=False, server_default=""),
            sa.Column("attachments", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("note", sa.String(200), nullable=False, server_default=""),
            sa.Column("sort_no", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("book_id", "name", name="uq_periodic_amort_plan_book_name"),
            sa.UniqueConstraint("book_id", "id", name="uq_periodic_amort_plan_book_id"),
        )
        op.create_index("ix_periodic_amort_plan_book", TABLES["amort_plan"], ["book_id"])

    if TABLES["amort_run"] not in existing:
        op.create_table(
            TABLES["amort_run"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("plan_id", sa.Integer(), nullable=False),
            sa.Column("period_year", sa.Integer(), nullable=False),
            sa.Column("period_month", sa.Integer(), nullable=False),
            sa.Column("voucher_id", sa.Integer(), nullable=True),
            sa.Column("voucher_no", sa.String(32), nullable=False, server_default=""),
            sa.Column("voucher_date", sa.String(10), nullable=False, server_default=""),
            sa.Column("amount", sa.String(32), nullable=False, server_default="0"),
            sa.Column("trigger", sa.String(16), nullable=False, server_default="manual"),
            sa.Column("remark", sa.String(200), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("book_id", "plan_id", "period_year", "period_month",
                                name="uq_periodic_amort_run_period"),
            sa.ForeignKeyConstraint(["book_id", "plan_id"],
                                    ["periodic_amort_plan.book_id", "periodic_amort_plan.id"],
                                    name="fk_periodic_amort_run_plan", ondelete="CASCADE"),
        )
        op.create_index("ix_periodic_amort_run_book_period", TABLES["amort_run"],
                        ["book_id", "period_year", "period_month"])


def upgrade():
    bind = op.get_bind()
    existing = _table_names(bind)
    for suffix, target in TABLES.items():
        if OLD + suffix in existing and target not in existing:
            _rename(bind, suffix, target)
    _create_missing(bind)

    op.execute("""CREATE TABLE IF NOT EXISTS periodic_access (
        user_id INTEGER PRIMARY KEY REFERENCES sys_user(id) ON DELETE CASCADE,
        granted_by INTEGER REFERENCES sys_user(id) ON DELETE SET NULL,
        granted_at TIMESTAMPTZ NOT NULL DEFAULT now(), revoked_at TIMESTAMPTZ)""")

    # 插件时代的授权照搬过来 —— **含已撤销的**。表不在就跳过（理由同 0061：
    # 全新库没有平台表，0063 之后连存量库也没有了）。
    op.execute("""
        DO $$
        BEGIN
            IF to_regclass('plugin_user_access') IS NULL THEN
                RETURN;
            END IF;
            INSERT INTO periodic_access (user_id, granted_by, granted_at, revoked_at)
            SELECT a.user_id, a.granted_by, a.granted_at, a.revoked_at
            FROM plugin_user_access a
            WHERE a.plugin_id = '%s'
            ON CONFLICT (user_id) DO NOTHING;
        END $$;
    """ % PLUGIN_ID)


def downgrade():
    bind = op.get_bind()
    op.execute("DROP TABLE IF EXISTS periodic_access")
    existing = _table_names(bind)
    for suffix, target in TABLES.items():
        if target not in existing:
            continue
        source = OLD + suffix
        op.rename_table(target, source)
        op.execute('ALTER SEQUENCE IF EXISTS "%s_id_seq" RENAME TO "%s_id_seq"' % (target, source))
        constraints = _constraint_names(bind, source)
        indexes = _index_names(bind, source)
        for old, new in RENAMES.get(suffix, []):
            if new in constraints:
                op.execute('ALTER TABLE "%s" RENAME CONSTRAINT "%s" TO "%s"' % (source, new, old))
            elif new in indexes:
                op.execute('ALTER INDEX "%s" RENAME TO "%s"' % (new, old))
