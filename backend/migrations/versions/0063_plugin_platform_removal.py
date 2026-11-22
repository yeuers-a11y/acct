"""撤掉插件平台：删平台表、按插件前缀残留的表，以及调度表上的插件列。

Revision ID: 0063_plugin_platform_removal
Revises: 0062_periodic_native
Create Date: 2026-11-22

**这一步之后，宿主里不再有任何一行属于「插件」的东西。** 共享卡与周期记账
已经在 0061/0062 里改名成了宿主自己的表（``sharedcard_*`` / ``periodic_*``），
它们的数据一行不动；这里删的是：

* **平台自身的表** —— ``plugin_registry``（装了什么、什么版本）、
  ``plugin_user_access``（谁能用，0062 已经把周期记账那几行搬走）、
  ``plugin_cohort`` / ``plugin_worker_runtime``（进程内插件的分组与心跳）、
  ``plugin_install_attempt``（安装尝试留痕）、``plugin_import_batch`` /
  ``plugin_import_file`` / ``plugin_voucher_origin``（导入批次与来源追溯，
  随插件 SDK 的 ``import:rw`` 能力一起没了，生产实测三张表都是 0 行）。
* **按插件前缀残留的表** —— ``plugin_schema_version_<12hex>``（插件迁移的
  版本号，宿主不再读）与 ``plugin_<12hex>_*``（插件自己的业务表）。后一类里
  生产上唯一还在的是报销插件的 ``plugin_f869d8c6ad46_*``，实测 0 行；真正
  有数据的两个前缀（``plugin_275b391c351a_*`` 共享卡、``plugin_769c8e79a72c_*``
  周期记账）在 0061/0062 已经改名，**不会被这条按前缀删到**。
* **调度表上的插件列** —— ``plugin_id`` / ``plugin_digest``（任务归属与版本）、
  ``user_results``（按用户逐个执行的结果，只有插件任务会写）。同时把
  ``owner_type`` 的 CHECK 收紧成 ``= 'SYSTEM'``，并删掉 ``owner_type='PLUGIN'``
  的存量行：那些任务的执行函数随平台一起删了，留着只会是一条永远跑不起来的
  记录。周期记账的每日扫描改由系统任务 ``system:periodic_monthly_posting``
  承担，宿主启动时的 ``sync_tasks`` 会自己把它建出来（默认开启）。

**降级不恢复数据。** 删掉的行与列没有逆操作：装过哪些插件、谁授权过、
每次触发按用户跑成了什么样，这些历史在升级后就只剩审计日志里的痕迹，
把表建回来也是一堆空表 —— 那比「没有」更容易误导下一个读库的人。
旧代码（还有插件平台的那一版）也不会因为库里有这几张空表就能跑起来：
它启动时要读写 ``plugin_registry`` 的语义内容，空表等于「什么都没装」。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0063_plugin_platform_removal"
down_revision = "0062_periodic_native"
branch_labels = None
depends_on = None

#: 平台自己的表。子表在前，避免外键挡路。
PLATFORM_TABLES = (
    "plugin_import_file",
    "plugin_import_batch",
    "plugin_voucher_origin",
    "plugin_user_access",
    "plugin_install_attempt",
    "plugin_worker_runtime",
    "plugin_cohort",
    "plugin_registry",
)


def upgrade():
    bind = op.get_bind()

    for name in PLATFORM_TABLES:
        op.execute('DROP TABLE IF EXISTS "%s" CASCADE' % name)

    # 按前缀残留的表。用正则而不是 LIKE：插件前缀是 12 位十六进制 digest，
    # `plugin_import_batch` 这类**平台表名**不能被顺手当成插件业务表删掉
    # （它们在上面已经删过了，但这条规则要自己站得住）。
    bind.execute(sa.text("""
        DO $$
        DECLARE name text;
        BEGIN
            FOR name IN
                SELECT tablename FROM pg_tables
                WHERE schemaname = current_schema()
                  AND (tablename ~ '^plugin_[0-9a-f]{12}_'
                       OR tablename ~ '^plugin_schema_version_[0-9a-f]{12}$')
            LOOP
                EXECUTE format('DROP TABLE IF EXISTS %I CASCADE', name);
            END LOOP;
        END $$;
    """))

    # 插件任务的存量行与它们的列。先删行再收 CHECK，避免收约束时撞上旧行。
    op.execute("DELETE FROM sys_scheduled_task_run WHERE owner_type <> 'SYSTEM'")
    op.execute("DELETE FROM sys_scheduled_task WHERE owner_type <> 'SYSTEM'")

    # ``IF EXISTS`` 全部要写：全新库从 ``0001_baseline`` 起建，那份结构本来
    # 就没有插件列，直接 DROP COLUMN 会在空库上炸。
    for table, column in (
        ("sys_scheduled_task_run", "user_results"),
        ("sys_scheduled_task_run", "plugin_digest"),
        ("sys_scheduled_task_run", "plugin_id"),
        ("sys_scheduled_task", "plugin_digest"),
        ("sys_scheduled_task", "plugin_id"),
    ):
        op.execute('ALTER TABLE "%s" DROP COLUMN IF EXISTS "%s"' % (table, column))

    op.execute("ALTER TABLE sys_scheduled_task DROP CONSTRAINT IF EXISTS ck_scheduled_task_owner")
    op.create_check_constraint("ck_scheduled_task_owner", "sys_scheduled_task",
                               "owner_type = 'SYSTEM'")
    op.execute("ALTER TABLE sys_scheduled_task_run "
               "DROP CONSTRAINT IF EXISTS ck_scheduled_task_run_owner")
    op.create_check_constraint("ck_scheduled_task_run_owner", "sys_scheduled_task_run",
                               "owner_type = 'SYSTEM'")


def downgrade() -> None:
    # **不恢复。** 理由见文件头的「降级不恢复数据」一段：删掉的行与列没有
    # 逆操作，建回空表只会让下一个人以为「这里本来就是空的」。降级到旧代码
    # 也不需要它 —— 旧代码读到空表就是「什么都没装」。
    pass
