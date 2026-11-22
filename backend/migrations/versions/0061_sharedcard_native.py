"""共享卡的七张表从插件表空间搬进宿主：改名 + 授权表。

Revision ID: 0061_sharedcard_native
Revises: 0060_report_net_measures
Create Date: 2026-11-22

**为什么搬家**：共享卡是宿主核心的一部分（流水对账页、4 个共享卡 MCP 工具都
靠它），却住在一个**可以被随时停用**的插件里。插件平台废弃后，这些表必须
由宿主自己拥有（见 ``docs/共享卡内化与插件平台取舍_20261122.md``）。

**为什么必须改名**：插件表的 ``cleanup`` 端点按 ``plugin_<digest>_`` 前缀
DROP 表。沿用旧表名 = 给宿主数据留一把上了膛的枪。

两条路，同一个结果：

* **表在**（生产与本机：插件装过，表已建好）→ ``ALTER TABLE ... RENAME TO``，
  **数据一行不动**。约束与索引一并改名，免得模型与库里两套名字。
* **表不在**（全新库：宿主迁移从头跑，插件从来没装过）→ 按同一份结构建表。

**授权表 ``sharedcard_access``**：插件时代共享卡是「管理员逐个授权」的
（``access_default='none'``）。插件平台一撤，这道门由宿主自己守 ——
把 ``plugin_user_access`` 里共享卡那几行搬过来，**语义不变**：
原来没授权的人现在仍然没授权。撤销过的（``revoked_at`` 非空）也照搬，
不让撤过的人「顺手复活」。

**owner_user_id 的空值照旧补**：卡表那一列是插件迁移加的、宿主回填的
（规则是「归给系统里最早的管理员」）。本迁移沿用同一规则 ——
换一批管理员就会换一批卡，那是插件时代的毛病，不在这次搬家的范围内改。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0061_sharedcard_native"
down_revision = "0060_report_net_measures"
branch_labels = None
depends_on = None

PLUGIN_ID = "com.cwq.sharedcard"

#: 插件表名 → 宿主表名。
TABLES = {
    "card": "sharedcard_card",
    "member": "sharedcard_member",
    "rule": "sharedcard_rule",
    "stmt": "sharedcard_stmt",
    "row": "sharedcard_row",
    "alloc": "sharedcard_alloc",
    "recon": "sharedcard_recon",
}

#: 改名时要一并改的约束与索引。PostgreSQL 改表名**不动**这些名字，
#: 于是库里留着 ``plugin_275b391c351a_*``、模型里写着 ``sharedcard_*`` ——
#: autogenerate 会报一堆「该改名」，运维看到旧前缀也会以为插件还在。
RENAMES = {
    "card": [
        ("plugin_275b391c351a_card_pkey", "sharedcard_card_pkey"),
    ],
    "member": [
        ("plugin_275b391c351a_member_pkey", "sharedcard_member_pkey"),
        ("plugin_275b391c351a_member_book_id_fkey", "sharedcard_member_book_id_fkey"),
        ("uq_plugin_275b391c351a_member_book_card_subject", "uq_sharedcard_member_book_card_subject"),
        ("ix_plugin_275b391c351a_member_card", "ix_sharedcard_member_card"),
    ],
    "rule": [
        ("plugin_275b391c351a_rule_pkey", "sharedcard_rule_pkey"),
        ("plugin_275b391c351a_rule_book_id_fkey", "sharedcard_rule_book_id_fkey"),
        ("ix_plugin_275b391c351a_rule_card", "ix_sharedcard_rule_card"),
    ],
    "stmt": [
        ("plugin_275b391c351a_stmt_pkey", "sharedcard_stmt_pkey"),
        ("plugin_275b391c351a_stmt_book_id_fkey", "sharedcard_stmt_book_id_fkey"),
        ("uq_plugin_275b391c351a_stmt_book_card_period", "uq_sharedcard_stmt_book_card_period"),
        ("ix_plugin_275b391c351a_stmt_card", "ix_sharedcard_stmt_card"),
    ],
    "row": [
        ("plugin_275b391c351a_row_pkey", "sharedcard_row_pkey"),
        ("plugin_275b391c351a_row_book_id_fkey", "sharedcard_row_book_id_fkey"),
        ("uq_plugin_275b391c351a_row_book_stmt_seq", "uq_sharedcard_row_book_stmt_seq"),
        ("ix_plugin_275b391c351a_row_stmt", "ix_sharedcard_row_stmt"),
    ],
    "alloc": [
        ("plugin_275b391c351a_alloc_pkey", "sharedcard_alloc_pkey"),
        ("plugin_275b391c351a_alloc_book_id_fkey", "sharedcard_alloc_book_id_fkey"),
        ("uq_plugin_275b391c351a_alloc_book_stmt_row", "uq_sharedcard_alloc_book_stmt_row"),
        ("ix_plugin_275b391c351a_alloc_stmt", "ix_sharedcard_alloc_stmt"),
        ("ix_plugin_275b391c351a_alloc_card", "ix_sharedcard_alloc_card"),
    ],
    "recon": [
        ("plugin_275b391c351a_recon_pkey", "sharedcard_recon_pkey"),
        ("plugin_275b391c351a_recon_book_id_fkey", "sharedcard_recon_book_id_fkey"),
        ("uq_plugin_275b391c351a_recon_scope", "uq_sharedcard_recon_scope"),
        ("uq_plugin_275b391c351a_recon_claim", "uq_sharedcard_recon_claim"),
        ("fk_plugin_275b391c351a_recon_root", "fk_sharedcard_recon_root"),
        ("ck_plugin_275b391c351a_recon_kind", "ck_sharedcard_recon_kind"),
        ("ck_plugin_275b391c351a_recon_shape", "ck_sharedcard_recon_shape"),
        ("plugin_275b391c351a_recon_bank_row_id_key", "sharedcard_recon_bank_row_id_key"),
        ("plugin_275b391c351a_recon_entry_id_key", "sharedcard_recon_entry_id_key"),
        ("ix_plugin_275b391c351a_recon_card", "ix_sharedcard_recon_card"),
    ],
}


def _table_names(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _constraint_names(bind, table: str) -> set[str]:
    """这张表上的约束名（主键、外键、唯一、检查）。

    直接问 ``pg_constraint`` —— SQLAlchemy 的检查器只给得出唯一约束与外键，
    主键和检查约束的名字得问库。
    """
    rows = bind.execute(
        sa.text("SELECT conname FROM pg_constraint "
                "WHERE conrelid = to_regclass(:t)"),
        {"t": table}).scalars().all()
    return set(rows)


def _index_names(bind, table: str) -> set[str]:
    rows = bind.execute(
        sa.text("SELECT indexname FROM pg_indexes "
                "WHERE schemaname = current_schema() AND tablename = :t"),
        {"t": table}).scalars().all()
    return set(rows)


def _create_missing(bind) -> None:
    """插件表不在的地方，按同一份结构建宿主表。

    结构与插件迁移 0001/0002/0004 一字不差 —— 差别只在表名。
    """
    existing = _table_names(bind)

    if TABLES["card"] not in existing:
        op.create_table(
            TABLES["card"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("bank_name", sa.String(64), nullable=False, server_default=""),
            sa.Column("account_no", sa.String(64), nullable=False, server_default=""),
            sa.Column("currency", sa.String(8), nullable=False, server_default="CNY"),
            sa.Column("cash_prefixes", sa.String(64), nullable=False, server_default="1001,1002"),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("owner_user_id", sa.Integer(), nullable=True),
        )

    if TABLES["member"] not in existing:
        op.create_table(
            TABLES["member"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("card_id", sa.Integer(), nullable=False),
            sa.Column("subject_code", sa.String(32), nullable=False),
            sa.Column("subject_name", sa.String(120), nullable=False, server_default=""),
            sa.Column("counterparty_code", sa.String(32), nullable=False, server_default=""),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("book_id", "card_id", "subject_code",
                                name="uq_sharedcard_member_book_card_subject"),
        )
        op.create_index("ix_sharedcard_member_card", TABLES["member"], ["card_id"])

    if TABLES["rule"] not in existing:
        op.create_table(
            TABLES["rule"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("card_id", sa.Integer(), nullable=False),
            sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
            sa.Column("match_field", sa.String(16), nullable=False, server_default="cp_name"),
            sa.Column("match_mode", sa.String(16), nullable=False, server_default="contains"),
            sa.Column("pattern", sa.String(200), nullable=False),
            sa.Column("cash_subject_code", sa.String(32), nullable=False, server_default=""),
            sa.Column("target_subject_code", sa.String(32), nullable=False, server_default=""),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("note", sa.String(200), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
        op.create_index("ix_sharedcard_rule_card", TABLES["rule"], ["card_id"])

    if TABLES["stmt"] not in existing:
        op.create_table(
            TABLES["stmt"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("card_id", sa.Integer(), nullable=False),
            sa.Column("period_start", sa.Date(), nullable=True),
            sa.Column("period_end", sa.Date(), nullable=True),
            sa.Column("filename", sa.String(256), nullable=False, server_default=""),
            sa.Column("container", sa.String(8), nullable=False, server_default=""),
            sa.Column("sha256", sa.String(64), nullable=False, server_default=""),
            sa.Column("file_path", sa.String(512), nullable=False, server_default=""),
            sa.Column("fingerprint", sa.String(32), nullable=False, server_default=""),
            sa.Column("column_mapping", sa.JSON(), nullable=False),
            sa.Column("meta", sa.JSON(), nullable=False),
            sa.Column("diagnosis", sa.JSON(), nullable=False),
            sa.Column("opening_balance", sa.Numeric(18, 2), nullable=True),
            sa.Column("closing_balance", sa.Numeric(18, 2), nullable=True),
            sa.Column("income_total", sa.Numeric(18, 2), nullable=True),
            sa.Column("expense_total", sa.Numeric(18, 2), nullable=True),
            sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("via_ocr", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("via_merge", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("status", sa.String(16), nullable=False, server_default="PARSED"),
            sa.Column("parse_message", sa.String(400), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("match_months", sa.String(120), nullable=False, server_default=""),
            sa.UniqueConstraint("book_id", "card_id", "period_start", "period_end",
                                name="uq_sharedcard_stmt_book_card_period"),
        )
        op.create_index("ix_sharedcard_stmt_card", TABLES["stmt"], ["card_id"])

    if TABLES["row"] not in existing:
        op.create_table(
            TABLES["row"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("stmt_id", sa.Integer(), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("tx_date", sa.Date(), nullable=True),
            sa.Column("tx_time", sa.String(16), nullable=False, server_default=""),
            sa.Column("direction", sa.String(8), nullable=False, server_default="UNKNOWN"),
            sa.Column("amount", sa.Numeric(18, 2), nullable=True),
            sa.Column("balance", sa.Numeric(18, 2), nullable=True),
            sa.Column("summary", sa.Text(), nullable=False, server_default=""),
            sa.Column("purpose", sa.Text(), nullable=False, server_default=""),
            sa.Column("cp_name", sa.String(128), nullable=False, server_default=""),
            sa.Column("cp_account", sa.String(64), nullable=False, server_default=""),
            sa.Column("extra", sa.JSON(), nullable=False),
            sa.Column("problems", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("book_id", "stmt_id", "seq",
                                name="uq_sharedcard_row_book_stmt_seq"),
        )
        op.create_index("ix_sharedcard_row_stmt", TABLES["row"], ["stmt_id"])

    if TABLES["alloc"] not in existing:
        op.create_table(
            TABLES["alloc"],
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("card_id", sa.Integer(), nullable=False),
            sa.Column("stmt_id", sa.Integer(), nullable=False),
            sa.Column("row_id", sa.Integer(), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, server_default="ALLOCATED"),
            sa.Column("reason", sa.String(400), nullable=False, server_default=""),
            sa.Column("rule_id", sa.Integer(), nullable=True),
            sa.Column("cash_subject_code", sa.String(32), nullable=False, server_default=""),
            sa.Column("subject_code", sa.String(32), nullable=False, server_default=""),
            sa.Column("voucher_id", sa.Integer(), nullable=True),
            sa.Column("voucher_no", sa.String(32), nullable=False, server_default=""),
            sa.Column("error", sa.String(600), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("book_id", "stmt_id", "row_id",
                                name="uq_sharedcard_alloc_book_stmt_row"),
        )
        op.create_index("ix_sharedcard_alloc_stmt", TABLES["alloc"], ["stmt_id"])
        op.create_index("ix_sharedcard_alloc_card", TABLES["alloc"], ["card_id"])

    if TABLES["recon"] not in existing:
        op.create_table(
            TABLES["recon"],
            sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
            sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
            sa.Column("card_id", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(12), nullable=False),
            sa.Column("group_key", sa.String(36), nullable=False),
            sa.Column("root_id", sa.BigInteger(), nullable=True),
            sa.Column("bank_row_id", sa.Integer(), nullable=True, unique=True),
            sa.Column("entry_id", sa.Integer(), nullable=True, unique=True),
            sa.Column("payload", JSONB(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("id", "book_id", name="uq_sharedcard_recon_scope"),
            sa.UniqueConstraint("group_key", "kind", "bank_row_id", "entry_id",
                                name="uq_sharedcard_recon_claim"),
            sa.ForeignKeyConstraint(["root_id", "book_id"],
                                    [TABLES["recon"] + ".id", TABLES["recon"] + ".book_id"],
                                    name="fk_sharedcard_recon_root", ondelete="CASCADE"),
            sa.CheckConstraint("kind IN ('GROUP','HISTORY','CLAIM','OWNER')",
                               name="ck_sharedcard_recon_kind"),
            sa.CheckConstraint(
                "(kind = 'CLAIM' AND root_id IS NOT NULL AND ((bank_row_id IS NULL) <> (entry_id IS NULL)))"
                " OR (kind <> 'CLAIM' AND root_id IS NULL AND bank_row_id IS NULL AND entry_id IS NULL)",
                name="ck_sharedcard_recon_shape"),
        )
        op.create_index("ix_sharedcard_recon_card", TABLES["recon"], ["card_id", "book_id", "kind"])


def _rename_existing(bind) -> None:
    """插件表在的地方：改名（数据一行不动），约束与索引一并改名。"""
    existing = _table_names(bind)
    for suffix, target in TABLES.items():
        source = "plugin_275b391c351a_" + suffix
        if source not in existing:
            continue
        op.rename_table(source, target)
        # 序列跟着改名 —— 序列名带旧前缀的话，pg_get_serial_sequence 与运维脚本
        # 看到的还是「插件的表」。
        op.execute("ALTER SEQUENCE IF EXISTS %s RENAME TO %s" % (
            sa.text('"%s_id_seq"' % source).compile(dialect=bind.dialect),
            sa.text('"%s_id_seq"' % target).compile(dialect=bind.dialect),
        ))
        constraints = _constraint_names(bind, target)
        indexes = _index_names(bind, target)
        for old, new in RENAMES.get(suffix, []):
            if old in constraints:
                op.execute("ALTER TABLE %s RENAME CONSTRAINT %s TO %s" % (
                    sa.text('"%s"' % target).compile(dialect=bind.dialect),
                    sa.text('"%s"' % old).compile(dialect=bind.dialect),
                    sa.text('"%s"' % new).compile(dialect=bind.dialect),
                ))
            elif old in indexes:
                op.execute("ALTER INDEX %s RENAME TO %s" % (
                    sa.text('"%s"' % old).compile(dialect=bind.dialect),
                    sa.text('"%s"' % new).compile(dialect=bind.dialect),
                ))


def upgrade():
    bind = op.get_bind()
    _rename_existing(bind)
    _create_missing(bind)

    op.execute("""CREATE TABLE IF NOT EXISTS sharedcard_access (
        user_id INTEGER PRIMARY KEY REFERENCES sys_user(id) ON DELETE CASCADE,
        granted_by INTEGER REFERENCES sys_user(id) ON DELETE SET NULL,
        granted_at TIMESTAMPTZ NOT NULL DEFAULT now(), revoked_at TIMESTAMPTZ)""")

    # 插件时代的授权照搬过来 —— **含已撤销的**。撤销过的人不该因为平台撤掉
    # 就「顺手复活」；要重新给他权限，得管理员显式再授权一次。
    #
    # ``plugin_user_access`` 不在就先跳过：全新库本来就没有平台表，而 0063
    # 之后它已经删了 —— 迁移必须能在「表不在」的库上再跑一遍（0047 那一组
    # 用例就是这么重放的）。
    op.execute("""
        DO $$
        BEGIN
            IF to_regclass('plugin_user_access') IS NULL THEN
                RETURN;
            END IF;
            INSERT INTO sharedcard_access (user_id, granted_by, granted_at, revoked_at)
            SELECT a.user_id, a.granted_by, a.granted_at, a.revoked_at
            FROM plugin_user_access a
            WHERE a.plugin_id = '%s'
            ON CONFLICT (user_id) DO NOTHING;
        END $$;
    """ % PLUGIN_ID)

    # 卡表那一列的空值（插件迁移加列后、宿主回填前的那一小段窗口）按同一规则
    # 补上：归给系统里最早的管理员。
    op.execute("""
        UPDATE sharedcard_card SET owner_user_id = (
            SELECT min(id) FROM sys_user WHERE is_admin IS TRUE
        ) WHERE owner_user_id IS NULL
    """)


def downgrade():
    bind = op.get_bind()
    op.execute("DROP TABLE IF EXISTS sharedcard_access")
    existing = _table_names(bind)
    for suffix, target in TABLES.items():
        if target not in existing:
            continue
        source = "plugin_275b391c351a_" + suffix
        op.rename_table(target, source)
        op.execute("ALTER SEQUENCE IF EXISTS %s RENAME TO %s" % (
            sa.text('"%s_id_seq"' % target).compile(dialect=bind.dialect),
            sa.text('"%s_id_seq"' % source).compile(dialect=bind.dialect),
        ))
        constraints = _constraint_names(bind, source)
        indexes = _index_names(bind, source)
        for old, new in RENAMES.get(suffix, []):
            if new in constraints:
                op.execute("ALTER TABLE %s RENAME CONSTRAINT %s TO %s" % (
                    sa.text('"%s"' % source).compile(dialect=bind.dialect),
                    sa.text('"%s"' % new).compile(dialect=bind.dialect),
                    sa.text('"%s"' % old).compile(dialect=bind.dialect),
                ))
            elif new in indexes:
                op.execute("ALTER INDEX %s RENAME TO %s" % (
                    sa.text('"%s"' % new).compile(dialect=bind.dialect),
                    sa.text('"%s"' % old).compile(dialect=bind.dialect),
                ))
