"""共享卡子表的外键守卫（迁移 0087）

Revision ID: 0087_sharedcard_links
Revises: 0086_book_scoped_aux_links
Create Date: 2026-12-15

共享卡七张表从插件迁入宿主时保留了原来的结构：除各表自己的 ``book_id``
外，卡、对账单、流水和归属之间的引用只是普通整数。于是删卡可以留下没有
卡对象的成员与原件，流水可以指向另一本账的对账单，归属也可以指向另一份
对账单的行。应用层一旦漏清一个入口，孤儿记录就能长期留在库里。

这里把真实存在关系收紧为外键。归属的目标账套仍是成员账套，流水与对账单
则按其存储账套绑定；核对占用指向被占用的流水，避免原件行被删后仍留着
唯一占用。已有错链会让迁移中止，不替用户猜测应挂到哪张卡或哪份对账单。
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0087_sharedcard_links"
down_revision = "0086_book_scoped_aux_links"
branch_labels = None
depends_on = None


CARD_CHILDREN = (
    "sharedcard_member",
    "sharedcard_rule",
    "sharedcard_stmt",
    "sharedcard_alloc",
    "sharedcard_recon",
)


def _constraint_exists(bind, table: str, name: str) -> bool:
    """约束是否已经在目标表上。

    版本号可能被运维工具或恢复流程回拨到旧 revision，而结构仍是最新；迁移
    重放到这里时不能把已经装好的护栏当成不存在。同名同表已存在即跳过，
    否则会直接因 DuplicateTable 把升级卡死。
    """
    return bool(bind.scalar(sa.text("""
        SELECT 1
          FROM pg_constraint
         WHERE conname = :name
           AND conrelid = to_regclass(:table)
    """), {"name": name, "table": table}))


def _require_clean(bind, label: str, sql: str) -> None:
    count = bind.execute(sa.text(sql)).scalar_one()
    if count:
        raise RuntimeError(
            f"{label}：发现 {count} 条记录，迁移已中止，不替用户猜测归属")


def upgrade() -> None:
    bind = op.get_bind()
    for table in CARD_CHILDREN:
        _require_clean(
            bind,
            f"{table} 引用了不存在的共享卡",
            f"""
            SELECT count(*)
              FROM {table} child
              LEFT JOIN sharedcard_card card ON card.id = child.card_id
             WHERE card.id IS NULL
            """,
        )
    _require_clean(
        bind,
        "共享卡流水与对账单的账套不一致",
        """
        SELECT count(*)
          FROM sharedcard_row row_record
          LEFT JOIN sharedcard_stmt stmt ON stmt.id = row_record.stmt_id
         WHERE stmt.id IS NULL OR stmt.book_id <> row_record.book_id
        """,
    )
    _require_clean(
        bind,
        "共享卡归属引用了别的卡、别的对账单或别的流水",
        """
        SELECT count(*)
          FROM sharedcard_alloc alloc
          LEFT JOIN sharedcard_stmt stmt ON stmt.id = alloc.stmt_id
          LEFT JOIN sharedcard_row row_record ON row_record.id = alloc.row_id
         WHERE stmt.id IS NULL
            OR stmt.card_id <> alloc.card_id
            OR row_record.id IS NULL
            OR row_record.stmt_id <> alloc.stmt_id
        """,
    )
    _require_clean(
        bind,
        "共享卡核对占用引用了已不存在的流水",
        """
        SELECT count(*)
          FROM sharedcard_recon recon
          LEFT JOIN sharedcard_row row_record ON row_record.id = recon.bank_row_id
         WHERE recon.bank_row_id IS NOT NULL AND row_record.id IS NULL
        """,
    )

    for name, table, columns in (
        ("uq_sharedcard_stmt_id_book", "sharedcard_stmt", ["id", "book_id"]),
        ("uq_sharedcard_stmt_id_card", "sharedcard_stmt", ["id", "card_id"]),
        ("uq_sharedcard_row_id_stmt", "sharedcard_row", ["id", "stmt_id"]),
    ):
        if not _constraint_exists(bind, table, name):
            op.create_unique_constraint(name, table, columns)

    constraints = (
        ("fk_sharedcard_member_card", "sharedcard_member", ["card_id"],
         "sharedcard_card", ["id"]),
        ("fk_sharedcard_rule_card", "sharedcard_rule", ["card_id"],
         "sharedcard_card", ["id"]),
        ("fk_sharedcard_stmt_card", "sharedcard_stmt", ["card_id"],
         "sharedcard_card", ["id"]),
        ("fk_sharedcard_alloc_card", "sharedcard_alloc", ["card_id"],
         "sharedcard_card", ["id"]),
        ("fk_sharedcard_recon_card", "sharedcard_recon", ["card_id"],
         "sharedcard_card", ["id"]),
        ("fk_sharedcard_row_stmt_book", "sharedcard_row", ["stmt_id", "book_id"],
         "sharedcard_stmt", ["id", "book_id"]),
        ("fk_sharedcard_alloc_stmt_card", "sharedcard_alloc",
         ["stmt_id", "card_id"], "sharedcard_stmt", ["id", "card_id"]),
        ("fk_sharedcard_alloc_row_stmt", "sharedcard_alloc",
         ["row_id", "stmt_id"], "sharedcard_row", ["id", "stmt_id"]),
        ("fk_sharedcard_recon_bank_row", "sharedcard_recon", ["bank_row_id"],
         "sharedcard_row", ["id"]),
    )
    for name, table, columns, target, target_columns in constraints:
        if not _constraint_exists(bind, table, name):
            op.create_foreign_key(
                name, table, target, columns, target_columns,
                ondelete="RESTRICT",
            )


def downgrade() -> None:
    for name, table in reversed((
        ("fk_sharedcard_recon_bank_row", "sharedcard_recon"),
        ("fk_sharedcard_alloc_row_stmt", "sharedcard_alloc"),
        ("fk_sharedcard_alloc_stmt_card", "sharedcard_alloc"),
        ("fk_sharedcard_row_stmt_book", "sharedcard_row"),
        ("fk_sharedcard_recon_card", "sharedcard_recon"),
        ("fk_sharedcard_alloc_card", "sharedcard_alloc"),
        ("fk_sharedcard_stmt_card", "sharedcard_stmt"),
        ("fk_sharedcard_rule_card", "sharedcard_rule"),
        ("fk_sharedcard_member_card", "sharedcard_member"),
    )):
        op.drop_constraint(name, table, type_="foreignkey")
    op.drop_constraint(
        "uq_sharedcard_row_id_stmt", "sharedcard_row", type_="unique")
    op.drop_constraint(
        "uq_sharedcard_stmt_id_card", "sharedcard_stmt", type_="unique")
    op.drop_constraint(
        "uq_sharedcard_stmt_id_book", "sharedcard_stmt", type_="unique")
