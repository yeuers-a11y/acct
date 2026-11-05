"""共享卡对账的六张表。

**这张卡不属于任何账套，但它也不是「无处可放」的东西。** 建模上分两层：

* ``card``（全局）—— 卡本身：名称、银行、账号尾号、允许承载它的现金科目族。
  它是跨账套的**配置**，写它要管理员（全局表的规矩）。
* 其余五张都是**账套表**：一行落在某本账里。

**为什么流水行与对账单是账套表而不是全局表**：全局表不得含 ``book_id``，
也不该存账套业务数据。一份对账单与它的每一行都是**业务数据** —— 它们必须有
明确的归属账套（「这份对账单是替哪本账上传的」），这样账套级备份/导出才覆盖
得到它们。卡是跨账套的，所以卡这一层才是全局的。

**归属放在账套表里，账套即目标账套**：一行流水归到哪本账，那一行就落在
那本账的 ``alloc`` 表里。这样「这本账认领了卡上的哪些流水」是一句查询，
而不是一次跨账套的扫描；而「这一行只被认领一次」由
``(book_id, stmt_id, row_id)`` 唯一约束 + 插件的跨账套检查一起保证。

科目一律存**编码**不存 ``subject_id``：科目表每个年度各有一份，跨账套、
跨年度的 id 根本不是一回事（迁移 0032）。
"""
from alembic import op
import sqlalchemy as sa

revision = "0001_tables"
down_revision = None

CARD_TABLE = "plugin_275b391c351a_card"
MEMBER_TABLE = "plugin_275b391c351a_member"
RULE_TABLE = "plugin_275b391c351a_rule"
STMT_TABLE = "plugin_275b391c351a_stmt"
ROW_TABLE = "plugin_275b391c351a_row"
ALLOC_TABLE = "plugin_275b391c351a_alloc"


def upgrade():
    # 卡：跨账套的**配置**。现金科目族（cash_prefixes）是这张卡允许承载它的
    # 科目前缀 —— 默认 1001（库存现金）与 1002（银行存款）。
    #
    # **为什么宿主流水对账那条线只认 1002，这里却两个都认**：宿主那条线判的是
    # 「宿主自己的对账单能绑哪个科目」，理由是「1012 是第三方支付备付金、1001
    # 是抽屉里的现金，都没有银行对账单」。共享卡不是那条线上的东西 ——
    # 它的对账单是插件实体，宿主的 bank_statement 表里根本没有它 ——
    # 而有的公司确实把 1001 下的某个明细当作一张卡的台账来对。口径归用户自己
    # 按卡声明，插件只管照办。
    op.create_table(
        CARD_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("bank_name", sa.String(64), nullable=False, server_default=""),
        # 只存尾号：完整账号没必要进插件表。
        sa.Column("account_no", sa.String(64), nullable=False, server_default=""),
        sa.Column("currency", sa.String(8), nullable=False, server_default="CNY"),
        sa.Column("cash_prefixes", sa.String(64), nullable=False, server_default="1001,1002"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    # 卡成员：这张卡在**本账套**用哪个现金科目承载，以及没有规则指定时用哪个
    # 对方科目。同一本账可以有多行（100203 与 100206 是同一张卡也是常见做法）。
    op.create_table(
        MEMBER_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
        sa.Column("card_id", sa.Integer(), nullable=False),
        sa.Column("subject_code", sa.String(32), nullable=False),
        sa.Column("subject_name", sa.String(120), nullable=False, server_default=""),
        # 默认对方科目：规则没指定对方科目时用它。为空表示「这条流水暂时没有
        # 对方科目」—— 那就不制证，进待补队列，而不是拿一个猜的科目记账。
        sa.Column("counterparty_code", sa.String(32), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("book_id", "card_id", "subject_code",
                            name="uq_plugin_275b391c351a_member_book_card_subject"),
    )
    op.create_index("ix_plugin_275b391c351a_member_card", MEMBER_TABLE, ["card_id"])

    # 归属规则：一行 = 「命中即归到**本**账套」（book_id 即目标账套）。
    # 优先级大的先判；同优先级的规则若指向不同账套，那一行进冲突队列，不猜。
    op.create_table(
        RULE_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
        sa.Column("card_id", sa.Integer(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("match_field", sa.String(16), nullable=False, server_default="cp_name"),
        sa.Column("match_mode", sa.String(16), nullable=False, server_default="contains"),
        sa.Column("pattern", sa.String(200), nullable=False),
        # 这条规则指定现金科目/对方科目时用它；留空则取卡成员的默认。
        sa.Column("cash_subject_code", sa.String(32), nullable=False, server_default=""),
        sa.Column("target_subject_code", sa.String(32), nullable=False, server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("note", sa.String(200), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_plugin_275b391c351a_rule_card", RULE_TABLE, ["card_id"])

    # 对账单：一张卡一期的文件。book_id 是「替哪本账上传的」—— 数据跟着账套走，
    # 账套级备份才覆盖得到。
    op.create_table(
        STMT_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
        sa.Column("card_id", sa.Integer(), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=True),
        sa.Column("period_end", sa.Date(), nullable=True),
        sa.Column("filename", sa.String(256), nullable=False, server_default=""),
        sa.Column("container", sa.String(8), nullable=False, server_default=""),
        sa.Column("sha256", sa.String(64), nullable=False, server_default=""),
        # 原件留在宿主的数据目录里（共享卡专用子目录），这里存相对路径。
        sa.Column("file_path", sa.String(512), nullable=False, server_default=""),
        # 格式画像：共享卡跨账套，宿主那份画像按账套隔离用不上，映射自己存，
        # 解析时交给宿主的解析器按映射重来一遍（口径仍只有宿主一份）。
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
        # 同一张卡同一期只能有一份对账单。PostgreSQL 把 NULL 视作互不相等，
        # 所以「解析不出期间」时这道约束不拦 —— 插件在上传时自己再挡一次。
        sa.UniqueConstraint("book_id", "card_id", "period_start", "period_end",
                            name="uq_plugin_275b391c351a_stmt_book_card_period"),
    )
    op.create_index("ix_plugin_275b391c351a_stmt_card", STMT_TABLE, ["card_id"])

    # 流水行：解析出来的原始行，**未归属**。归属在 alloc 表里。
    #
    # 这里**不留**「已归属 / 冲突」这类影子状态：两份状态迟早会漂移
    # （行说没归属、alloc 说有归属）。「已归属」由 alloc 行本身表达；
    # 「规则冲突」不落库 —— 它是「行 × 规则」的一个**纯函数**，需要时现算，
    # 规则改了结论也跟着改，不会留下一份过期的冲突标记。
    op.create_table(
        ROW_TABLE,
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
                            name="uq_plugin_275b391c351a_row_book_stmt_seq"),
    )
    op.create_index("ix_plugin_275b391c351a_row_stmt", ROW_TABLE, ["stmt_id"])

    # 归属 + 制证台账（合一）：一行 = 「这行归本账套，且（也许）已经记了凭证」。
    # 唯一约束 (book_id, stmt_id, row_id) 是幂等的落脚点 —— 同一行重复制证会被
    # 数据库挡住，而不是靠插件先查后写（那在并发下会重复记账）。
    op.create_table(
        ALLOC_TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        # 归属账套。
        sa.Column("book_id", sa.Integer(), sa.ForeignKey("book.id"), nullable=False),
        sa.Column("card_id", sa.Integer(), nullable=False),
        sa.Column("stmt_id", sa.Integer(), nullable=False),
        sa.Column("row_id", sa.Integer(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="ALLOCATED"),
        # 归属依据：命中了哪条规则、命中了哪个字段 —— 用户复核时要看的是它。
        sa.Column("reason", sa.String(400), nullable=False, server_default=""),
        sa.Column("rule_id", sa.Integer(), nullable=True),
        sa.Column("cash_subject_code", sa.String(32), nullable=False, server_default=""),
        sa.Column("subject_code", sa.String(32), nullable=False, server_default=""),
        sa.Column("voucher_id", sa.Integer(), nullable=True),
        sa.Column("voucher_no", sa.String(32), nullable=False, server_default=""),
        # 失败原因写**宿主的原话**（如「2026-09 不在本账套的会计期间范围内」）。
        sa.Column("error", sa.String(600), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("book_id", "stmt_id", "row_id",
                            name="uq_plugin_275b391c351a_alloc_book_stmt_row"),
    )
    op.create_index("ix_plugin_275b391c351a_alloc_stmt", ALLOC_TABLE, ["stmt_id"])
    op.create_index("ix_plugin_275b391c351a_alloc_card", ALLOC_TABLE, ["card_id"])


def downgrade():
    op.drop_table(ALLOC_TABLE)
    op.drop_table(ROW_TABLE)
    op.drop_table(STMT_TABLE)
    op.drop_table(RULE_TABLE)
    op.drop_table(MEMBER_TABLE)
    op.drop_table(CARD_TABLE)
