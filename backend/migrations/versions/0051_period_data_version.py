"""按会计期间分键的缓存：发生额只随「它自己那一期」的写入失效。

Revision ID: 0051_period_data_version
Revises: 0050_book_archive
Create Date: 2026-11-08

## 为什么

``book.data_version`` 是**整本账一个**计数器：任何一张凭证的增删改（改金额也
算 —— 写入侧走的是 ``DELETE`` + ``INSERT`` 分录）都让它 +1，于是整本 60 个
期间的聚合缓存一起作废，下一次读必须重算整本。

生产实测（2026-11-08，账套 30：60 个期间 / 36447 条分录 / 1409 个 2026 年科目）：

    全科目集、累计到第 49 期      51.5 ms   （HashAggregate 还溢写了 720 kB 磁盘）
    全科目集、**单期**             6.3 ms   ← 按期拆分之后的查询代价

改 2026-01 的凭证时，2026-02 及以后各期的**发生额一行都没变** ——
它们的缓存条目没有任何理由失效。用户的原话：

> 记账是有会计期间的，缓存完全可以根据会计期间来，分年度月度，
> 我改了 2026 年 1 月的凭证，那就只刷新这个月的凭证，而不碰其他月份其他年度。

**注意「只刷新这个月」的准确含义。** 会计上，改 2026-01 的凭证确实会让
2026-02 及以后的**期末余额**变化（2026-02 的期初是从 2026-01 结转过来的）。
所以按期拆的不是**余额**，是**发生额**：余额仍然逐期滚动，只是喂给它的
发生额从缓存里拼，不再回数据库重算。这样「数据量显著减少」和
「余额一个数都不差」同时成立。期初链
（``opening(P+1) = opening(P) + 期间净发生额(P)``）一个字没动。

## 拆成三个各管一件事的版本号

| 版本 | 谁 +1 | 管住哪个缓存 |
|---|---|---|
| ``book.data_version`` | ``subject``、``period`` 的增删改 | 科目树 ``ancestors``、期间表 ``periods``、**以及发生额**（见下） |
| ``book.openings_version``（本迁移新增） | ``period_opening`` 的增删改 | 期初快照 ``openings`` |
| ``period_data_version.data_version``（本迁移新增） | 该期 ``voucher`` / ``entry`` 的增删改 | **该期**的发生额 ``moves`` |

原来 ``book.data_version`` 上挂着 5 张表的触发器。本迁移把
**voucher / entry / period_opening 那 9 个摘掉**，换成按期的 ——
否则 ``book.data_version`` 照样每次写都 +1，科目树和期间表缓存
还是跟着白废（而它们跟这次写入一点关系都没有）。

``period.version`` 是**另一个东西**：那是结账版本号（每次重算/解锁递增），
语义是「这一期的余额被重算过」。新表的语义是「这一期的发生额被写过」。

## 为什么版本计数器是**独立表**，不是 period 上的一列

第一版把 ``data_version`` 加在 ``period`` 行上，写后触发器 ``UPDATE period``。
**那会死锁。** 写凭证/分录前，``fn_voucher_guard`` 与 ``trg_entry_lock_guard``
已经对那一行 ``period`` 取了 ``FOR SHARE``（见 ``db_init.sql`` 第 91-117 行
的死锁分析：这是**故意**的，为了让写侧与结账侧同序）。而 ``UPDATE period``
要的是 ``FOR NO KEY UPDATE``，与另一事务手里的 ``FOR SHARE`` 冲突 ——
两个并发写同一期间的事务各持共享锁、各等对方放手，PG 中止一个，40P01，落 500。
本地复现过。

``fn_bump_book_data_version`` 打的是 ``book`` 行，那是**另一行**，所以老代码
没有这条边。把计数搬进独立表之后，写路径再也不碰 ``period`` 行，
死锁边也就不存在了。

## 多期间写必须按 id 升序取锁

一条语句可以碰多个期间（跨月批量导入）。两个并发写若按不同顺序去锁
``period_data_version`` 的行，同样会成环。所以三个 bump 函数都是
``FOR ... IN SELECT DISTINCT ... ORDER BY 1 LOOP``：**锁顺序由主键定死**。

## 触发器形状

每条语句一次（不是每行一次，否则一次 5000 行导入就是 5000 次同锁排队），
过渡表统一叫 ``impact``：

    INSERT  → NEW TABLE AS impact
    DELETE  → OLD TABLE  AS impact
    UPDATE  → OLD TABLE  AS impact    （旧期间要失效：这张凭证走了）
            + NEW TABLE AS impact    （新期间也要失效：这张凭证来了）

UPDATE 写成**两个触发器**而不是「一个读两张过渡表」，是为了让函数体只写两份
（按 ``period_id`` 一份、按 ``(book_id, period_ord)`` 一份）而不是四份。

**为什么 voucher 用 period_id 而 entry 用 (book_id, period_ord)**：
``voucher`` 上只有 ``period_id``；``entry`` 上冗余的是
``book_id`` + ``period_ord``（组合外键指向 ``period(book_id, ord)``）——
这是 ``entry`` 那张表的既有形状（见 ``models/accounting.py`` 的类 docstring）。
两条路都只更新 ``period_data_version`` 一行，代价一样。

## 为什么裸 SQL + IF NOT EXISTS

形状照抄 0015 / 0050：这条 revision 会被重放（守卫栏用例把结构打回旧形态、
stamp 回旧版再 upgrade 到 head），到这儿列/函数/触发器已经存在时
不能报 DuplicateColumn / DuplicateObject。
"""
from __future__ import annotations

from alembic import op

revision = "0051_period_data_version"
down_revision = "0050_book_archive"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ---------------------------------------------------------------- 列
    op.execute("ALTER TABLE book "
               "ADD COLUMN IF NOT EXISTS openings_version bigint NOT NULL DEFAULT 0")

    # ---------------------------------------------------------------- 版本表
    # **独立表，不是 period 上的一列** —— 理由见 docstring 的「为什么独立表」。
    # ON DELETE CASCADE：期间没了，它的版本行跟着走。
    op.execute("""
        CREATE TABLE IF NOT EXISTS period_data_version (
            period_id    bigint PRIMARY KEY REFERENCES period(id) ON DELETE CASCADE,
            data_version bigint NOT NULL DEFAULT 0
        )
    """)

    # ---------------------------------------------------------------- 函数
    # 按 period_id 递增（voucher、period_opening 有这一列）
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_bump_period_dv_by_id() RETURNS trigger AS $$
        DECLARE
            v_id bigint;
        BEGIN
            -- **只给还活着的期间记账**。删账套时 book 的级联先删 period、再删
            -- voucher：voucher 的 DELETE 触发器拿到的 period_id 已经没有对应行，
            -- 直接 INSERT 就撞外键，整条 ``DELETE FROM book`` 失败（2026-11-08
            -- 全量回归抓到）。所以从 period 表里取，不直接信 impact。
            --
            -- **锁顺序按主键升序钉死**：一条语句可能碰多个期间（跨月导入），
            -- 两个并发写按不同顺序取锁就会成环（40P01）。
            FOR v_id IN
                SELECT DISTINCT p.id FROM period p
                WHERE p.id IN (SELECT period_id FROM impact)
                ORDER BY 1
            LOOP
                INSERT INTO period_data_version(period_id, data_version)
                VALUES (v_id, 1)
                ON CONFLICT (period_id) DO UPDATE
                    SET data_version = period_data_version.data_version + 1;
            END LOOP;
            RETURN NULL;   -- 语句级触发器返回 NULL 表示「不中断」
        END;
        $$ LANGUAGE plpgsql
    """)
    # 按 (book_id, ord) 递增（entry 的冗余列就是这两个）
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_bump_period_dv_by_ord() RETURNS trigger AS $$
        DECLARE
            v_id bigint;
        BEGIN
            FOR v_id IN
                SELECT DISTINCT p.id FROM period p
                WHERE (p.book_id, p.ord) IN
                      (SELECT DISTINCT book_id, period_ord FROM impact)
                ORDER BY 1
            LOOP
                INSERT INTO period_data_version(period_id, data_version)
                VALUES (v_id, 1)
                ON CONFLICT (period_id) DO UPDATE
                    SET data_version = period_data_version.data_version + 1;
            END LOOP;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql
    """)
    # 期初快照：不动发生额，只动 openings
    op.execute("""
        CREATE OR REPLACE FUNCTION fn_bump_book_openings_version() RETURNS trigger AS $$
        DECLARE
            v_book bigint;
        BEGIN
            FOR v_book IN SELECT DISTINCT book_id FROM impact ORDER BY 1 LOOP
                UPDATE book SET openings_version = openings_version + 1 WHERE id = v_book;
            END LOOP;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql
    """)

    # ---------------------------------------------------------------- 摘掉整本级触发器
    # 这三张表的写**不再**让 book.data_version 递增 —— 它们各自有更细的出口。
    # subject / period 的那 6 个触发器保留：科目树和期间结构的改动确实是整本级的。
    #
    # **period.data_version 那一列如果被第一版建过，这里删掉**（那条设计会死锁）。
    op.execute("ALTER TABLE period DROP COLUMN IF EXISTS data_version")
    for tbl in ("voucher", "entry", "period_opening"):
        for event in ("ins", "upd", "del"):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{tbl}_dv_{event} ON {tbl}")

    # ---------------------------------------------------------------- voucher：按期
    for table, suffix, fn in (
        ("voucher", "voucher", "fn_bump_period_dv_by_id()"),
        ("entry", "entry", "fn_bump_period_dv_by_ord()"),
        ("period_opening", "period_opening", "fn_bump_book_openings_version()"),
    ):
        prefix = "ov" if table == "period_opening" else "pv"
        for event, table_sql, verb in (
            ("ins", "NEW TABLE AS impact", "INSERT"),
            ("del", "OLD TABLE AS impact", "DELETE"),
            ("upd_old", "OLD TABLE AS impact", "UPDATE"),
            ("upd_new", "NEW TABLE AS impact", "UPDATE"),
        ):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{suffix}_{prefix}_{event} ON {table}")
            op.execute(f"""
                CREATE TRIGGER trg_{suffix}_{prefix}_{event} AFTER {verb} ON {table}
                REFERENCING {table_sql} FOR EACH STATEMENT
                EXECUTE FUNCTION {fn}
            """)


def downgrade() -> None:
    # 触发器先回退到「整本一个版本号」，再把表删掉 —— 反过来的话，
    # 中间那一刻库里是「没有触发器 + 没有版本表」，缓存键会退化。
    for tbl in ("voucher", "entry", "period_opening"):
        for event in ("ins", "del", "upd_old", "upd_new"):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{tbl}_pv_{event} ON {tbl}")
            op.execute(f"DROP TRIGGER IF EXISTS trg_{tbl}_ov_{event} ON {tbl}")
        for event, table_sql, verb in (("ins", "NEW TABLE AS book_impact", "INSERT"),
                                       ("upd", "OLD TABLE AS book_impact", "UPDATE"),
                                       ("del", "OLD TABLE AS book_impact", "DELETE")):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{tbl}_dv_{event} ON {tbl}")
            op.execute(f"""
                CREATE TRIGGER trg_{tbl}_dv_{event} AFTER {verb} ON {tbl}
                REFERENCING {table_sql} FOR EACH STATEMENT
                EXECUTE FUNCTION fn_bump_book_data_version()
            """)

    op.execute("DROP TABLE IF EXISTS period_data_version")
    op.execute("DROP FUNCTION IF EXISTS fn_bump_period_dv_by_id()")
    op.execute("DROP FUNCTION IF EXISTS fn_bump_period_dv_by_ord()")
    op.execute("DROP FUNCTION IF EXISTS fn_bump_book_openings_version()")
    op.execute("ALTER TABLE book DROP COLUMN IF EXISTS openings_version")
