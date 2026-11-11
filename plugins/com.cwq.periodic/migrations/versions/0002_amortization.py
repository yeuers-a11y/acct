"""跨期摊销计划 + 逐期台账。

**摊销和「每月固定支出」是两种东西。** 固定支出每月金额一样；摊销是**一笔总额
分 N 期**，每期金额由总额与期数算出来，最后一期还要把尾差补齐。把两者塞进
同一张规则表，就得在规则表上挂一堆只有摊销才用的列（总额、期数、借贷科目），
而那些列对固定支出永远是空的 —— 两种语义混在一张表里，迟早有一处读错。

所以摊销有自己的计划表与台账表。**但幂等的做法完全照抄周期记账那一套**：
台账上 ``(book_id, plan_id, period_year, period_month)`` 唯一约束 + **先占台账
再建凭证**。那套做法是本插件唯一的记账入口，两边各写一份必然走偏 —— 而且
「与固定资产共用同一套计划/幂等引擎」这条要求，靠的就是这个。

**计划表不存「已摊」。** 已摊是台账那一列金额的和。存两份就一定会有一份是错的
—— 而错的那份会算出错的摊销金额，直接把账做错。已摊在页面上现算：读台账求和。

表名带 ``amort_`` 前缀，和周期规则那两张（``_rule`` / ``_run``）分开，
免得两个台账的语义在维护时互相看错。
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_amortization"
down_revision = "0001_rules"

PLAN_TABLE = "plugin_769c8e79a72c_amort_plan"
RUN_TABLE = "plugin_769c8e79a72c_amort_run"


def upgrade():
    # 一条摊销计划 = 一个账套里的一笔待摊（或长期待摊），按期摊完。
    op.create_table(
        PLAN_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        # 金额存**字符串**而不是 Numeric：与插件既有列一致，金额在 JSON 里过一遍
        # 也不会变成浮点（0.1 + 0.2 那类误差在账上是事故）。
        sa.Column("total_amount", sa.String(32), nullable=False, server_default="0"),
        # 期数：分几期摊完。第 k 期的月份由「起始年月 + k-1 个月」定死，
        # 所以期数与起始年月一起就把整条摊销时间表定下来了。
        sa.Column("period_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("start_label", sa.String(7), nullable=False, server_default=""),
        sa.Column("day_of_month", sa.Integer(), nullable=False, server_default="1"),
        # 借贷科目存**编码**而不是 subject_id：科目每个会计年度各有一份，
        # 存 id 会把计划钉死在一本账、一个年度上。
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
        sa.UniqueConstraint("book_id", "name", name="uq_plugin_769c8e79a72c_amort_plan_book_name"),
        # 台账要用 (book_id, plan_id) 复合外键指向计划，因此这里先有同形状的
        # 唯一键。宿主要求账套表之间的外键必须同时包含 book_id。
        sa.UniqueConstraint("book_id", "id", name="uq_plugin_769c8e79a72c_amort_plan_book_id"),
    )
    op.create_index("ix_plugin_769c8e79a72c_amort_plan_book", PLAN_TABLE, ["book_id"])

    # 摊销台账：每一期一行，是「这一期摊过了」的落脚点，也是幂等的闸门。
    op.create_table(
        RUN_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
        sa.Column("plan_id", sa.Integer(), nullable=False),
        sa.Column("period_year", sa.Integer(), nullable=False),
        sa.Column("period_month", sa.Integer(), nullable=False),
        sa.Column("voucher_id", sa.Integer(), nullable=True),
        sa.Column("voucher_no", sa.String(32), nullable=False, server_default=""),
        sa.Column("voucher_date", sa.String(10), nullable=False, server_default=""),
        # 这一期摊了多少。已摊金额 = 这些行的和（不另存一份）。
        sa.Column("amount", sa.String(32), nullable=False, server_default="0"),
        sa.Column("trigger", sa.String(16), nullable=False, server_default="manual"),
        sa.Column("remark", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        # 幂等的落脚点：一条计划一个月份最多一行。手动执行、定时任务与结账钩子
        # 同时命中同一期时，第二条插入在这里被数据库挡住，不会摊两次。
        sa.UniqueConstraint("book_id", "plan_id", "period_year", "period_month",
                            name="uq_plugin_769c8e79a72c_amort_run_period"),
        sa.ForeignKeyConstraint(["book_id", "plan_id"],
                                [PLAN_TABLE + ".book_id", PLAN_TABLE + ".id"],
                                name="fk_plugin_769c8e79a72c_amort_run_plan", ondelete="CASCADE"),
    )
    op.create_index("ix_plugin_769c8e79a72c_amort_run_book_period", RUN_TABLE,
                    ["book_id", "period_year", "period_month"])


def downgrade():
    op.drop_table(RUN_TABLE)
    op.drop_table(PLAN_TABLE)
