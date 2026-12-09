"""流水科目规则按卡隔离：加 ``account_subject_code``（迁移 0079）

Revision ID: 0079_bank_statement_rule_account
Revises: 0078_mcp_rate_bucket
Create Date: 2026-12-09

**为什么改**：科目规则原来是**账套级**的 —— 同一本账里所有银行卡共用一份
规则，匹配时把账套下全部规则拿去逐行比对。于是 A 卡的规则会命中 B 卡的
流水，B 卡的流水被记到一个「看着像对」的科目上，错得连痕迹都没有。

**规则现在属于一张卡**：新增一列 ``account_subject_code``（银行账户的科目
编码），匹配时只取那一张卡的规则。

**老规则怎么落位**：

* 该账套**只有一个**银行账户（对账单里只出现过一个 ``account_subject_code``）
  → 老规则自动归到它 —— 这类账套的用户看不到任何变化。
* 该账套有**多个**银行账户 → 老规则留在空值上（**不参与匹配**）。
  说不清管哪张卡的规则继续对所有卡生效，就是把「全局共享」这个毛病
  留着；界面上会把它们标成「未指定账户」，让用户逐条指派。
"""
from __future__ import annotations

from alembic import op

revision = "0079_bank_statement_rule_account"
down_revision = "0078_mcp_rate_bucket"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE bank_statement_rule
            ADD COLUMN IF NOT EXISTS account_subject_code
            VARCHAR(32) NOT NULL DEFAULT ''
    """)
    # 老规则落到「这个账套唯一的那张卡」上。
    op.execute("""
        UPDATE bank_statement_rule r
           SET account_subject_code = c.code
          FROM (
                SELECT book_id, MIN(account_subject_code) AS code
                  FROM bank_statement
                 WHERE account_subject_code <> ''
                 GROUP BY book_id
                HAVING COUNT(DISTINCT account_subject_code) = 1
               ) c
         WHERE r.book_id = c.book_id
           AND r.account_subject_code = ''
    """)
    op.execute("""
        ALTER TABLE bank_statement_rule
            DROP CONSTRAINT IF EXISTS uq_bank_statement_rule_keyword
    """)
    op.execute("""
        ALTER TABLE bank_statement_rule
            ADD CONSTRAINT uq_bank_statement_rule_keyword
            UNIQUE (book_id, account_subject_code, match_field, keyword)
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS ix_bank_statement_rule_book_account
            ON bank_statement_rule (book_id, account_subject_code)
    """)


def downgrade() -> None:
    op.execute("""
        DROP INDEX IF EXISTS ix_bank_statement_rule_book_account
    """)
    # **回退前先去重**：旧唯一键是（账套 + 匹配列 + 关键词），而现在
    # 同一本账的两张卡可以各有一条同关键词的规则 —— 直接加回旧约束会
    # 撞库。留每组 id 最小的那条（其余是重复的那一张卡的副本）。
    op.execute("""
        DELETE FROM bank_statement_rule r
         USING bank_statement_rule k
         WHERE k.id < r.id
           AND k.book_id = r.book_id
           AND k.match_field = r.match_field
           AND k.keyword = r.keyword
    """)
    op.execute("""
        ALTER TABLE bank_statement_rule
            DROP CONSTRAINT IF EXISTS uq_bank_statement_rule_keyword
    """)
    op.execute("""
        ALTER TABLE bank_statement_rule
            ADD CONSTRAINT uq_bank_statement_rule_keyword
            UNIQUE (book_id, match_field, keyword)
    """)
    op.execute("""
        ALTER TABLE bank_statement_rule
            DROP COLUMN IF EXISTS account_subject_code
    """)
