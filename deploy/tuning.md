# 部署机调优参考（2026-10-15）

这份文件把**压测实测出来的数字**与**运维参数**对到一起。它不是通用最佳实践
清单 —— 每一项都写明「为什么是这个数」，以及「什么情况下要改」。

数据来源：`压测基线报告_2026-10-15.md`（60,000 分录 / 320 科目 / 1 账套，
macOS + PostgreSQL 16 容器）+ 2026-11-12 的生产机实测。

> **定稿前必须在 Linux 上复测。** 本机是 macOS + Docker Desktop，
> 绝对值不能直接当作 VPS 上的表现。
>
> **2026-11-12：生产机从 2 核 2G 升到 4 核 4G**，本文第三、四节的结论
> 随之改写 —— 那些结论原来是按 2 核 / 1.6 GB / 2 worker 算的。

---

## 一、当前实测占用（定容量的依据）

> **两台机器的数字不能混用。** 左列是压测机（2 核 macOS + PG 容器），
> 右列是**当前生产机**（acct.xins.live，4 核 4G + 宿主机 PG 16，
> 2026-11-12 实测）。**定生产容量要用右列。**

| 组件 | 压测机稳态 | **生产机实测（2026-11-12）** | 说明 |
|---|---|---|---|
| uvicorn 父进程 | ~28 MB | **29.4 MB** | 只负责 fork 与信号 |
| 每个 worker | ~114 MB（延迟导入后 ~104 MB） | **184.5 MB** | 生产上的账簿缓存与框架更大 |
| API 合计 | ~250 MB（2 worker） | **407 MB**（2 worker）/ **767 MB**（4 worker） | `MemoryCurrent` 366 MB、`MemoryPeak` 438 MB |
| PostgreSQL 16 | ~200 MB（`docker stats`） | **288 MB**（RSS） | 含 shared_buffers 160 MB |
| nginx | — | **44 MB** | master + 4 worker |
| 系统 + 腾讯云 agent | — | **~310 MB** | YunJing / barad / tat_agent / journald |
| 磁盘：venv + dist + .releases×3 | ~600 MB | 59 G（已用 7.6 G） | |

### worker 内存的两个已知构成

| 构成 | 大小 | 可否优化 |
|---|---|---|
| 解释器 + 框架（fastapi/sqlalchemy/psycopg） | ~50 MB | 否 |
| openpyxl + lxml + olefile | **~10 MB** | **已优化：改为延迟导入** |

---

## 二、连接池：**不要调大**

实测（60,000 分录账套，并发 16）：

| 配置 | 总 RPS | ledger-1 p50 |
|---|---|---|
| `pool_size=5` + `overflow=10`（默认） | **5.5** | 375 ms |
| `pool_size=20` + `overflow=20`（上限 80） | **4.0** | 584 ms |

**放大连接池让系统慢了 27%。** 连接数不是瓶颈；更多并发只会让更多查询去抢
PG 的同一批 buffer，放大争用。

**当前取值是每进程 `4 + 3 = 7`**（2026-11-12，worker 从 2 抬到 4 之后
定下的）—— 方向与这条实测一致：**池不是往大调，是按「每进程真实需要几条」
重新算出来的**。算式见第四节「连接预算」。

> **「不要调大」说的是「不要拍脑袋调大」，不是「越小越好」。**
> 池的上限必须**盖住每进程的真实并发**，而每进程真实并发是数得出来的：
> 4 路 claim + 1~3 条请求 = 7（见第三节末）。
> 池比它小，缺的那几条就变成「排队 5 秒然后 503」——
> 那才是自己给自己制造瓶颈。

> 若调整 `db_pool_size` / `db_pool_max_overflow`，**必须同时核算**完整的
> 连接预算 —— 不是只比「池上限 vs max_connections」：
>
> ```
> worker 数 × (pool_size + max_overflow) + 其它进程 + superuser_reserved ≤ max_connections
> ```
>
> 漏掉后两项正是 2026-11-08 生产 500 的成因，完整推导见第四节「连接预算」。
> 这是一条耦合的等式，不是两个独立旋钮。

---

## 三、worker 数：**4**（2026-11-12 从 2 抬上来）

> **这一节的结论在 2026-11-12 改过。原文保留在下面对照 —— 它不是错的，
> 是**前提已经不成立**了。**

原文（2026-10-15 压测，2 核 macOS + PG 容器）：

| 配置 | 总 RPS | ledger-1 p95 | 服务 RSS 峰值 |
|---|---|---|---|
| 2 worker | 5.5 | 553 ms | 356 MB |
| 4 worker | 5.6 | 787 ms | **634 MB** |

加 worker 不涨吞吐、内存翻 78%。瓶颈在 PG 侧（实测 PG 占 400~450% CPU，
API 只占 210%），应用侧再加进程只是让更多请求同时去挤 PG。

> 前提：若日后解决了 PG 侧瓶颈（见第六节），这条结论需要重测。

**前提变了，结论也跟着变。** 2026-11-12 生产机从 2 核 2G 升到
**4 核 4G**（AMD EPYC 7K62，4 vCPU 无 SMT，3729 MiB，swap 1 GiB **已用 0**），
而这台机**现在只跑 acct.xins.live 一个站点**（`docker ps` 为空，
除腾讯云的几个 agent 之外没有别的业务进程）：

| 事实 | 2026-10-15 压测机 | 2026-11-12 生产机 |
|---|---|---|
| CPU | 2 核 | **4 核** |
| 内存 | 1.6 GB | **3.6 GiB** |
| 独占 | 与别的站点同机 | **独占** |
| PG 侧 | 容器，PG 占 400~450% CPU | PG 占 288 MB RSS，CPU 远未饱和 |
| 真实负载 | 压测（16 并发打满） | **每天几百个请求**，峰值 ~13 rps |

**抬 worker 买的不是吞吐，是隔离与余量。** 真实流量下多 worker 不会让 RPS
变高（单请求 50 ms 量级，总负载不到单核的 5%），它买到的是：

* **一次慢请求不再砍掉一半的服务能力** —— CPU 密集的 Excel 导入 / 发票 PDF
  解析 / 整本聚合会占住一个 worker；2 worker 时它占住的是**一半**，
  而且此刻另一个 worker 若正好在处理调度 tick（4 路 claim），就只剩一半了。
* **4 核不再是「只用一半」** —— 2 个 worker 在 4 核机器上物理上就用不满。

**配套的三个改动缺一不可**（任何一个单独做都是新的瓶颈）：

| # | 改动 | 不配套会怎样 |
|---|---|---|
| 1 | 每进程池 `5+5` → **`4+3`** | 4 × 10 = 40 条 > PG 普通角色的 27 个槽 → **重演 2026-11-08 的生产 500** |
| 2 | PG `max_connections` 30 → **40** | 每进程该有 7 条，4 个 worker 就得 28 条 + 4 条其它进程预留；30 的槽位根本分不出来 |
| 3 | systemd `MemoryMax` 768M → **1536M** | 4 worker 稳态 767 MB、峰值 920 MB → **cgroup OOM → OOMPolicy=kill → 重启风暴** |
| 4 | nginx 上游 `keepalive` 32 → **8** → **4** | nginx 4 worker × 32 = 128 条空闲连接，正好占满 uvicorn 的 128 个 socket 名额 → **新连接直接 503**。收到 8 之后总量是 32 对 384，但**倾斜没算**：upstream 只有一个 server，空闲连接归哪个 uvicorn worker 由内核决定、会粘住 → 最坏 32 条全落一个 worker 上，仍然卡满 → **再收到 4** |

**每进程 7 条连接是怎么数出来的？** 不是拍的，是把同一个 worker 进程里
**同时**要碰数据库的几条路数加起来的：

| 路数 | 几条 | 是什么 |
|---|---|---|
| 调度 claim | 4 | `MAX_PARALLEL_CLAIMS` —— `api/scheduler.py` 的 BackgroundTask 跑在 worker 里 |
| 用户请求 | 1~3 | uvicorn 的同步 endpoint 走线程池，一个 worker 里可以有多个请求同时在飞 |

4 + 3 = **7**。生产实测常态只有 **4 条 idle 连接**，真实流量极低
（中位数 1 请求/分钟），所以这 7 条是**上限**而不是常态 ——
但池必须盖住它，否则「4 路 claim 撞上一条请求」这种时刻就会排队 5 秒。

---

## 四、PostgreSQL 参数

**这一节有两套值，别混用。**

- **4 GB 档**（**当前生产机**，43.138.178.174，2026-11-12 起）：
  下表「4 GB 档」列。这台机已从 2 核 2G 升到 **4 核 4G**。
- ~~**1.6 GB 档**~~（2026-10-24 至 2026-11-12 用的那套）：**已作废**。
  保留在下面，是因为**换成别的小内存机器时还要照着它重算一遍**。

> ### ⚠️ 2026-11-12：PG 参数整套餐是按 1.6 GB 配的 = 自己在给自己制造瓶颈
>
> 生产实测（`pg_settings`，2026-11-12）证实线上跑的是 1.6 GB 档：
>
> | 参数 | 线上值 | 1.6 GB 档给的 | 问题 |
> |---|---|---|---|
> | `shared_buffers` | 160 MB | 160 MB | 库只有 **95 MB**，已 100% 命中 —— **不是瓶颈，刻意不动** |
> | `work_mem` | **2 MB** | 2 MB | **落盘排序**，见下 |
> | `effective_cache_size` | **640 MB** | 640 MB | 规划器以为只有 640 MB 可用 → 选错计划 |
> | `maintenance_work_mem` | 64 MB | 64 MB | 年结建索引偏慢 |
> | `max_wal_size` | 512 MB | 512 MB | checkpoint 偏频 |
>
> **最要命的是 `work_mem=2MB`。** 生产只读 EXPLAIN ANALYZE 实测
> （整本发生额聚合，60 个期间）：
>
> | work_mem | 执行计划 | 耗时 |
> |---|---|---|
> | 2 MB | `Sort Method: external merge  Disk: 1072kB` | 57.7 ms |
> | 4 MB | `HashAggregate  Batches: 5  Memory Usage: 8241kB  Disk Usage: 240kB`（**还在溢写**） | 53.6 ms |
> | **8 MB** | `HashAggregate`，**不溢写** | **47.4 ms** |
> | 16 MB | 同上，无额外收益 | 47.0 ms |
>
> **8 MB 是消除溢写的临界点** —— 再往上只有内存代价、没有速度收益。
>
> ### 生效方式：**分级的，别一律重启**
>
> `ALTER SYSTEM` 只写配置文件。**哪些参数要重启 PG、哪些只要 reload**，
> 由 `pg_settings.context` 决定（生产实测）：
>
> | context | 参数 | 生效方式 |
> |---|---|---|
> | `postmaster` | `shared_buffers`、`max_connections`、`autovacuum_max_workers` | **必须重启 PG**（有停机窗口） |
> | `sighup` / `user` | `work_mem`、`effective_cache_size`、`maintenance_work_mem`、`max_wal_size`、`autovacuum_work_mem` | `SELECT pg_reload_conf();` → **零停机**（新连接取新值） |
>
> **本轮 `sighup`/`user` 级的参数零停机改完（只 reload）；**
> **另外为了把每进程的连接余量还回去，`max_connections` 抬到了 40 ——
> 它是 `postmaster` 级，需要一次 PG 重启**（已随本次上线一起做，
> 停机窗口在发布流程内，见第九节）。
> `shared_buffers` 与 `autovacuum_max_workers` 仍然刻意不动。

### 4 GB 档（**当前生产机**，43.138.178.174，2026-11-12 起）

| 参数 | 建议值 | 算式 |
|---|---|---|
| `shared_buffers` | **`160MB`**（**不动**） | 库只有 **95 MB**，`blks_hit` 202 M / `blks_read` 4.7 K —— **命中率已 99.998%**。抬到 1 GB 只是把永不回收的常驻内存换成一个用不上的缓存；而且它是 `postmaster` 级，要重启 PG 才生效 |
| `work_mem` | **`16MB`** | 2 MB 落盘排序（`external merge Disk: 1072kB`）、4 MB 仍溢写 240 kB、8 MB 起 HashAggregate 不溢写（57.7 → 47.4 ms）；**2026-12-06 起按 MCP 性能优化报告再抬到 16 MB**：全库分组聚合由 `Batches: 5 / Disk 1664kB / 87.6 ms` 变为 `Batches: 1 / 22545kB / 78.7 ms`（**快 10.2%**），消除落盘。最坏 40 连接 × 16 MB × `hash_mem_multiplier` 2 = **1280 MB** |
| `max_connections` | **`40`**（**本轮从 30 抬上来**） | 见下面「为什么 `max_connections` 抬到 40 而不是 50」 |
| `maintenance_work_mem` | **`256MB`** | 年结建索引 / VACUUM 一次性独占；4 GB 机器放得下。`sighup` 级，零停机 |
| `effective_cache_size` | **`2GB`** | 规划器的**参考值**，不占内存。60% × 3729 ≈ 2 GB。原来的 640 MB 是 1.6 GB 时代的值 —— 规划器以为只有那么多缓存可用，会低估索引扫描的可信度 |
| `max_wal_size` | **`2GB`** | 磁盘 51 G 可用；减少 checkpoint 频率。`sighup` 级 |
| `autovacuum_max_workers` | **`2`**（**不动**） | `postmaster` 级，要重启 PG |
| `autovacuum_work_mem` | **`64MB`** | `sighup` 级，零停机可改 |
| `max_parallel_workers` | **`4`** | PG 默认 8；每个并行 worker 独立吃 `work_mem` |
| `max_parallel_workers_per_gather` | **`2`** | 每个并行 worker 独立吃 `work_mem` |

> ### 为什么 `max_connections` 抬到 40，而不是 50
>
> **先说清楚它不是为了「多扛并发」。** 实测证据表明连接数从来不是瓶颈：
>
> * 生产常态只有 **4 条 idle + 1 条 active** 连接；真实并发不到 5 个请求
>   （峰值 ~13 rps，单请求 50 ms 量级）；
> * 本节第二节实测：**池放大到 20+20 反而慢 27%** —— 连接数不是瓶颈，
>   更多并发只会让更多查询去抢 PG 的同一批 buffer。
>
> 抬它的理由是**算术**：worker 从 2 抬到 4 之后，30 个槽要分给 4 个进程，
> 扣掉 3 个超级用户预留和 4 个其它进程的预留，普通角色只剩 **23** 个可用 ——
> **每人 5 条**，而每进程真实需要 7 条（第三节末那张表）。
> 少的那 2 条不会自己消失：它们变成「排队 5 秒然后 503」，
> 也就是**自己给自己制造瓶颈**。抬到 40 之后普通角色可用 37，
> 应用侧 4 × 7 = 28 + 其它进程 4 = 32，**余 5 槽**。
>
> **为什么不是 50**：50 需要多占的内存更多，而**用不上的槽就是纯浪费** ——
> 第二节那个实测就是教训：连接越多，抢 buffer 越激烈。40 已经把
> 「4 worker × 每进程 7 条」这条真实需求盖住，还留 5 槽给备份 / 看门狗
> / `pg_dump` 的突发。**再往上就是为不存在的问题花内存。**
>
> 什么时候该回头再抬？当**实测并发真的顶到 20 个请求以上**，
> 或者连接预算这条等式开始报警（护栏测试变红）时 —— 那时把
> `config.py` 的 `db_max_connections`、`.env.example` 的池参数与本文件的
> ALTER SYSTEM **三处一起**改，再排一次重启窗口。

#### 连接预算：这条等式少算任何一项都会重现 2026-11-08 的 500

上表那一行原来写的是「= 2 worker × (pool 5 + overflow 10) = 30，与
`config.py` 的默认值**精确对齐**」—— **那是假对齐**。30 只算了应用侧的
池上限，漏掉两样：

1. **`superuser_reserved_connections`（默认 3）** —— 普通角色 `cwq` 拿不到
   这三个槽，可用的是 **27**，不是 30；
2. **其它进程各自建池** —— `scripts/scheduler_watchdog.py` 与
   `scripts/backup_to_oss.py` 都 `from app.core.db import SessionLocal`，
   也就是**各自一套池**；`pg_dump` 备份还另开一条连接。

于是事故当天：应用侧上限 30 > 普通角色可用 27，突发时 PG 直接拒绝建连：

```
FATAL: remaining connection slots are reserved for roles with the SUPERUSER attribute
```

> **注意报错不是** `sorry, too many clients already`。在 PG 日志里 grep 后者
> 是 **0 命中** —— 这两个报错来自不同的拒绝路径，判错会让整个排查方向跑偏。
> 事故当天 `remaining connection slots` 有 118 条，与 nginx 5xx 逐分钟 1:1。

正确的等式：

```
进程数 × (pool_size + max_overflow)      ← 应用侧上限
+ 其它进程的预留                          ← 看门狗 / OSS 备份 / pg_dump / 人工排查
+ superuser_reserved_connections          ← PG 自己要留的
≤ max_connections                         ← 实际生效值
```

当前取值：`4 × (4 + 3) + 4 + 3 = 35 ≤ 40`（普通角色可用 37，应用侧 32，
**余 5 槽**）。

**判据不能只看 `max_connections` 生效值**，要看普通角色的**可用槽位**：

```bash
sudo -u postgres psql -d cwq -Atc "
  select current_setting('max_connections')::int
       - current_setting('superuser_reserved_connections')::int as usable_for_normal_role"
```

**这条等式由 `backend/tests/test_prod_config_guard.py` 断言。** 它同时读三份
声明 —— `config.py` 的池默认值、`.env.example` 的 `CWQ_API_WORKERS` /
`CWQ_API_MAX_CONCURRENCY`、以及本文件 `ALTER SYSTEM` 里的那个数 ——
任何一份改了而另外两份没跟上，测试就红。

**内存不是这条式子的限制。** 2026-11-08 实测（PSS 口径，不是 RSS ——
RSS 会把 `shared_buffers` 在每个 backend 上重复计一遍）：PG 全部进程合计
**103 MB**，空闲 client backend 每个 **1~5 MB**，主机可用 **793 MB**。
`max_connections` 从 30 提到 40 也只多占十几 MB。
**限制在应用侧别把池开到装不下**，不在机器。


**这一批怎么生效（2026-11-12 起按 `pg_settings.context` 分档，不再一律重启）：**

```bash
# ⚠️ 用宿主机 psql，不是 docker exec —— 这台机上没有名为 cwq-pg 的容器
# ⚠️ 路径里的 16 是当前生产机（43.138.178.174）的 PG 大版本
sudo -u postgres /usr/lib/postgresql/16/bin/psql -d cwq -c "
ALTER SYSTEM SET shared_buffers='160MB';          -- postmaster，要重启 PG
ALTER SYSTEM SET work_mem='16MB';                 -- sighup，reload 即生效
ALTER SYSTEM SET max_connections='40';            -- postmaster，要重启 PG
ALTER SYSTEM SET maintenance_work_mem='256MB';    -- sighup
ALTER SYSTEM SET effective_cache_size='2GB';      -- sighup
ALTER SYSTEM SET max_wal_size='2GB';              -- sighup
ALTER SYSTEM SET autovacuum_max_workers='2';      -- postmaster，要重启 PG
ALTER SYSTEM SET autovacuum_work_mem='64MB';      -- sighup
ALTER SYSTEM SET max_parallel_workers=4;
ALTER SYSTEM SET max_parallel_workers_per_gather=2;"

# 只改了 sighup/user 级的 → 零停机（新连接取新值）：
sudo -u postgres /usr/lib/postgresql/16/bin/psql -d cwq -c "SELECT pg_reload_conf();"

# 本轮 max_connections 也改了（postmaster 级）→ 这一次必须重启 PG：
sudo -u postgres /usr/lib/postgresql/16/bin/psql -d cwq -c "SELECT pg_reload_conf();"
sudo systemctl restart postgresql
```

**本轮 `max_connections` 改了，所以这一次要重启 PG**（停机窗口几秒，
应用侧 `pool_pre_ping` 会自动重建死连接）。
`shared_buffers` 与 `autovacuum_max_workers` 仍然**刻意没动** ——
前者已经 99.998% 命中，后者改了也只是给 autovacuum 多两个 worker。

### 4 GB 机器的内存预算（2026-11-12 实测）

**整机实测**（`free -m` + `ps` 按 RSS 汇总）：

| 组件 | 实测 MB | 依据 |
|---|---|---|
| uvicorn 父进程 | 29.4 | `ps` RSS |
| uvicorn worker ×2（当时） | 369 | 2 × 184.5 |
| PostgreSQL | 288 | RSS，含 shared_buffers 160 |
| nginx（master + 4 worker） | 44 | |
| OS + 腾讯云 agent + journald | ~310 | YunJing / barad / tat_agent |
| **合计（已用）** | **~1040** | 整机 3729 MiB，**available 2928 MiB，swap 已用 0** |

> **这台机现在没有 Docker**（`docker ps` 为空），也不再跑另外 11 个子域 ——
> 1.6 GB 时代那张预算表里的「Docker 容器 ×3」和「另 11 个子域」两格
> **已经不存在**，它们当时是整张表里最不确定的两格。

**API 的 cgroup 上限另算**（`MemoryHigh=1152M` / `MemoryMax=1536M`）——
那是**上限**不是预分配，实际用多少占多少。抬到 4 worker 之后的最坏叠加：

| 项 | MB |
|---|---|
| API 稳态（4 worker） | **767**（实测每 worker 184.5 + 父进程 29.4） |
| API 峰值（4 worker） | **~920**（实测峰值比稳态高 20%） |
| PG 抬 `work_mem` 后最坏 | 288 + 1280（40 × 16 MB × 2）+ 256（maintenance）+ 128（autovacuum）≈ **1952** |
| nginx | 50 |
| 系统 + 腾讯云 agent | 400 |
| **最坏叠加** | **2938 < 3729** ✅ 余 791 MB 给页缓存 |

> **发票页编码器（`avifenc` 子进程）走 API 的同一个 cgroup**（2026-11-22 起）：
> 每页峰值随像素走 —— 4.1 MP 约 100 MB，A4（8.4 MP）约 191 MB，A3 约 356 MB。
> 峰值时 920 MB 之外只剩约 600 MB，**只装得下一页 A4** ⇒ 编码名额是
> `/tmp/cwq-avif-encode.lock` 上的 `flock`（四个 worker 共用同一个 `PrivateTmp`），
> 同时只有一个编码进程，且 `-j 1`。**别为了「编得快一点」改成并发**：两页 A4
> 同时编约 920 + 382 MB，顶到 `MemoryHigh` 会让整组 worker 一起被回收重拉。

> 账簿聚合缓存这一格 2026-10-24 从 48 MB 降到 22 MB，2026-11-08 又改成 18 MB：
> 迁移 `0051_period_data_version` 之后 `moves` **按会计期间分键**，
> 一条不再是整本账（≈ 2.7 MB），而是**一期**（生产账套 30 实测 ≈ 0.14 MB）。
> 上界从 4 调到 64 是为了**装得下一整本 60 期** —— 原来 4 条连一本账的
> 任何一期都装不下，改一张凭证就整本重算（见 `config.py`）。

### 为什么 `work_mem` 要按连接数反推

`work_mem` 是**每个排序/哈希节点**的额度，40 条连接同时各跑一个报表聚合就是
40 份。默认 4MB × 40 = 160 MB 尚可，但一旦调大到 64MB 就是 2.5 GB ——
**在 4 GB 机器上直接把 PG 推到 swap**。这正是「调大 work_mem 提升查询」
最常见的翻车方式。

**当前是 8 MB**（40 连接 × 8 MB × `hash_mem_multiplier` 2 = 最坏 640 MB）。
它不是「按比例从 8 MB 降下来」的 —— 是**实测出来的临界点**：2 MB 落盘排序、
4 MB 仍溢写、8 MB 才不溢写（见上面第四节开头那张表）。再往上只有内存代价、
没有速度收益。

> ⚠️ 调 `work_mem` 时最容易漏掉的是 **`hash_mem_multiplier`（默认 2）**：
> 它专管哈希节点，于是哈希聚合的真实额度是 `work_mem × 2`。

> ⚠️ 4 GB 档那张表里的 `max_connections` 与正文要**对得上**：
> 正文按 40 条连接算 640 MB，表里的连接数一改，内存预算那一格就得跟着改。
> 现在表里是 **40**，与第四节「连接预算」的等式一致
> （`4×(4+3) + 4 + 3 = 35 ≤ 40`）。

### 验证方法

```bash
# 看实际峰值而非配置值
psql -c "SHOW work_mem;"
# 看有没有落盘排序（落盘 = work_mem 不够）
psql -c "EXPLAIN (ANALYZE, BUFFERS) <你的聚合查询>;" | grep -i "Sort Method"
# Sort Method: external merge  Disk: xxx  ← 说明 work_mem 不够
```

---

## 五、nginx 主配置

下面这几条属 main 级 / `events {}` / `http {}`，**必须改 `/etc/nginx/nginx.conf`
主配置**，`conf.d/cwq.conf` 里写不了（写在 conf.d 反而会因为主配置的 include
规则被加载两次）。`cwq.conf` 文件头已说明这条边界。
**这些都不在仓库里** —— `deploy/nginx/` 只有站点 conf，没有主配置模板，
换机或重装 nginx 会丢，必须照着这份手工配。

```nginx
worker_processes auto;      # 跟随 CPU 核数
worker_rlimit_nofile 8192;  # 与 systemd 的 LimitNOFILE 对齐

events {
    # 发行版默认 768。**本轮保持不变**：4 个 nginx worker × 768 = 3,072 条，
    # 而应用侧上限是 `CWQ_API_MAX_CONCURRENCY 96 × 4 worker = 384` 个 socket，
    # 每个代理请求最多占 2 条（客户端 + 上游）→ 768 条并发，离 3,072 很远。
    # 换机时**别漏 `worker_rlimit_nofile`**：worker 继承 systemd 软限 1024 时，
    # 会先撞 EMFILE（打开文件数），轮不到 worker_connections 生效。
    worker_connections 768;
}

http {
    sendfile on;            # 零拷贝发静态文件
    tcp_nopush on;          # 与 sendfile 配套；关掉它 sendfile 的收益会打折
    keepalive_timeout 65;   # 这是**客户端**侧的空闲连接；上游那份见 cwq.conf
}
```

改完：`nginx -t && systemctl reload nginx`。

> `worker_processes auto` 与 API 的 `CWQ_API_WORKERS` 是**两件事**：
> 前者是 nginx 的进程数，后者是应用 worker 数。别一起调。

---

## 六、PG 侧瓶颈（真正的大头）

压测定位到的根因不在配置层，而在查询形状：

`LedgerEngine._query_movements` 原本每次请求都把**整个账套**聚合一遍
（317 末级 × 24 期间 = 7,608 组），而明细账只要 1 个科目 × 24 期间 = 24 组 ——
**97% 的聚合是白算的**。单次请求 85.9ms 里有 77.7ms 花在这上面。

已在 2026-10-15 修复（把科目条件下推到 SQL，并按范围分桶缓存），
明细账单科目降到 **12.6 ms**（7.1 倍）。

**如果换到 VPS 后 PG 仍是瓶颈，按这个顺序查：**

1. `EXPLAIN (ANALYZE, BUFFERS)` 看是否走 Index Only Scan
2. 看有没有 `Sort Method: external merge Disk:`（work_mem 不够）
3. 看 `log_min_duration_statement` 抓慢查询

---

## 七、发版：生产机不再需要构建工具链

改造后生产机**不需要** node / pnpm / pytest。可卸载：

```bash
apt-get purge -y nodejs
# pnpm / pytest 是随 .venv 与 node 装的，删 .venv 重装即可
```

保留：`pg_dump`（`db_backup.py` 的退路）、`curl`、`tar`、`sha256sum`、
`git`（仅 `--check-only` 与版本记录用）。

检查当前状态：

```bash
bash /opt/cwq/deploy/deploy.sh --check-only
# 输出里会直接告诉你 node/pnpm/pytest 是否还装着
```

---

## 八、`TRUSTED_PROXIES`：IP 维度的登录节流靠它才成立

**不配的后果不是「少一道防护」，是节流机制本身失效。**

登录节流有两层：

| 维度 | 存在哪 | 不配代理时 |
|---|---|---|
| 账号（`sys_user.failed_logins`） | 数据库 | **照常生效** |
| 来源 IP（`login_ip_throttle`） | 数据库，键是那个 `ip` | **失效** |

IP 那一层的键取自请求的来源地址。不配 `TRUSTED_PROXIES` 时后端按
**fail-closed** 处理：**忽略** `X-Forwarded-For`，只看 TCP 对端。
而这套系统只有一个 nginx 在前面，于是对应用来说来源永远是 `127.0.0.1`。

后果不是「攻击者换个 IP 就能绕过」（那种情况有账号层兜着），而是：

> **全站所有人共用同一个节流桶。**

一个来源反复试错，会把整个公司一起拖进节流窗口。这比没有这层防护更糟 ——
没有防护只是放过攻击者，有了这层但配错则是**误伤所有正常用户**。

### 它和 nginx 是一对，必须同时改

| 位置 | 要做的事 | 漏了会怎样 |
|---|---|---|
| `deploy/nginx/cwq.conf` | `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` | app 侧配了也拿不到头 |
| `backend/.env` | `TRUSTED_PROXIES=127.0.0.1` | 头发过来了也被丢弃 |

**只改一边等于没改**：nginx 发了头而 app 不信，等于没发；
app 信任了但 nginx 没发，等于所有来源都是 nginx 自己。

### 怎么配

```bash
# /opt/cwq/backend/.env
TRUSTED_PROXIES=127.0.0.1
```

- 多个代理时逗号分隔：`TRUSTED_PROXIES=127.0.0.1,10.0.0.5`
- **只填你自己的代理，不要填 `*` 或 `0.0.0.0/0`**：
  那等于重新信任任何人伪造的 `X-Forwarded-For`，节流立刻可被绕过
- 改完要 `systemctl restart cwq-api`，热加载不生效

### 为什么启动只告警不拒绝

`config.py::validate_production_settings` 里留空时打的是**告警**而不是拒绝启动：
`TRUSTED_PROXIES` 配错会同时废掉「取到正确 IP」和「不被伪造 IP」两件事，
而拒绝启动意味着**一台还没配好的机器连登录页都打不开**。
在这个取舍下，配置错误应该表现为「登录限流体验异常」这种可观察的降级，
而不是「服务起不来」。

所以 `deploy.sh` 第 7/7 步每次发布都会检查一遍 `.env` 里这一项，空的就醒目提示 ——
**这个检查不是阻断式的**，配错不会让一次本来成功的发布变成「发布失败」。

### 怎么验证真的生效

```bash
# 从别的机器访问（经 nginx），看节流表里记的是真实来源而不是 127.0.0.1
psql "$DATABASE_URL" -c 'SELECT ip, failures, blocked_until FROM login_ip_throttle ORDER BY last_failed_at DESC LIMIT 5;'
```

表里出现的是**真实客户端 IP** = 配对了；全是 `127.0.0.1` = 还没配。

---

## 九、写路径：版本号触发器的锁代价（2026-10-15 补）

`scripts/loadtest.py --write` 第一次量到了写路径。本机（macOS + Docker PG，
**未在 Linux 上复测**，口径同 §六），并发 4，自建临时账套、跑完删除。

| 场景 | 样本 | p50 | p95 | p99 | RPS |
|---|---|---|---|---|---|
| `write-voucher`（每张 2 行） | 94 | 36.3 ms | 66.5 ms | 70.3 ms | 15.3 |
| `write-voucher-bulk`（每张 500 行） | 18 | 156.6 ms | 191.2 ms | 194.2 ms | 2.9 |

**怎么读这组数。** 它回答的是「版本号触发器让写变慢了多少」：

* 语句级触发器让一次 5000 行导入只做**一次** `book` 行 UPDATE，
  而不是 5000 次。所以 500 行与 2 行的差距（36 → 157 ms）主要是
  分录本身的插入成本，不是版本号的锁。
* 想验证这一点可以直接看触发器定义：`tests/test_data_version.py::
  test_触发器必须是语句级` 会把「有人改成行级」变成红灯。
* 上界：并发 4 下 p95/p50 ≈ 1.8，写路径有排队但没有崩。

**写吞吐不可与 §三/§四 的读数字横向比** —— 写受磁盘与 PG 落盘影响远大于读。

### 顺带查出一个并发正确性问题（未修，待决策）

并发写同一账套时，**凭证号分配会撞**。实测 8 个并发请求建凭证，
1 个成功、7 个返回：

```
400 凭证号 记001 在 2026-01 已经有一张了（可能刚被另一条记录占用），请刷新后换一个号重试
```

**这不是数据损坏** —— `uq_voucher_period_no` 把它挡住了，账上没有重复号，
失败提示也是设计好的（让人换一个号重试）。

但它确实是个缺口，性质要说清楚：

* `test_organize_renumber_race.py` 覆盖了**重编号**路径的并发，
  而**正常建凭证时的取号**没有对应用例 —— 压测报告 §七第 2 条
  「凭证写入的锁竞争与凭证号分配并发正确性未纳入」说的就是这个空白。
* 多用户同时记账是常态，不是边缘场景。现在两个人同时点「新增凭证」
  有约 7/8 的概率要重试一次。
* 取号算法是账务关键路径上的东西，改它属于设计决策，
  **不在本轮性能收尾的范围内**，所以只记录不擅自动手。

要修的话有两个方向，取舍不同，需要拍板：
1. 取号时对「该期间已用号」加**行锁/串行化**，保证不撞 —— 正确但并发写会排队；
2. 撞号时**内部重试**若干次再报错 —— 保留并发度，但要把重试次数与退避写清楚。

### 复现

```bash
cd backend
.venv/bin/python scripts/loadtest.py --write --concurrency 4 --duration 6
```

写场景**自建临时账套、跑完自动删除**，不会碰演示数据。

---

## 十、限流开关（nginx 侧）与前端产物的目录布局（2026-10-20 补）

### 10.1 限流：两段文件，缺一不可

限流**默认关闭**，而且**刻意不给默认阈值** —— 阈值只能用业务峰值定，
而这套系统的真实峰值没有任何测量数据（月结日与平日的并发能差一个数量级，
凭空写一个数上去，要么形同虚设，要么在月结那天把全公司挡在门外）。

**开限流要建两个文件，指令上下文不同，不能只写一半：**

```bash
# 1) http 级：定义 zone（limit_req_zone 的合法上下文只有 http）
mkdir -p /etc/nginx/cwq-include
cat > /etc/nginx/cwq-include/cwq-rl-zone.conf <<'EOF'
limit_req_zone  $binary_remote_addr zone=cwq_api:10m rate=<阈值>;
limit_conn_zone $binary_remote_addr zone=cwq_api_conn:10m;
EOF

# 2) location 级：引用 zone
cat > /etc/nginx/cwq-include/cwq-rl-api.conf <<'EOF'
limit_req  zone=cwq_api burst=<突发量> nodelay;
limit_conn cwq_api_conn <并发连接数>;
EOF

# 然后：
nginx -t && systemctl reload nginx    # 宝塔上用 nginx -s reload
```

**删掉这两个文件即关闭。** 两个 include 都是**通配**（`cwq-rl-zone*.conf` /
`cwq-rl-api*.conf`），通配 include 在没有匹配文件时**不报错** ——
「文件不存在」就是干净的关闭状态。

> **以前这里只实现了一半。** 宝塔形态的 vhost
> （`deploy/nginx/acct.xins.live.conf`）只有 location 级那一半，
> 缺 http 级的 zone 定义 —— 照着建好文件去 reload，`nginx -t` 直接失败
> （`unknown limit_req_zone "cwq_api"`），**限流在这个部署形态下永远开不了**。
> 现在两份 vhost（`cwq.conf` 与 `acct.xins.live.conf`）都有这两半，
> 并且 `deploy/tests/nginx_conf_check.py` 每次 CI 都会**真的建出这两个文件
> 再跑一次 `nginx -t`** —— 「按文档启用」这条路径本身必须能过。

> **两种 nginx 形态只能选一种。** 独立 nginx（`cwq.conf`）与宝塔
> （`acct.xins.live.conf`）各自都声明了同名 zone，同时加载会报
> `limit_req_zone "cwq_api" is already bound to key ...`（直接 emerg）。

### 10.2 前端产物现在是「版本化目录 + 软链」

```
/opt/cwq/frontend/releases/dist-<commit>-<时间戳>/   真正的前端内容（一份一版）
/opt/cwq/frontend/dist -> releases/dist-<commit>-<时间戳>   nginx 的 root 指这里
```

- **nginx 的 `root` 路径没变**，所以这次改造不需要 reload nginx。
- 换版 = 把 `dist` 这个软链指向新的 release 目录（一次 `rename`），
  中间**没有「目录整个不存在」的窗口**（原来的两次 `mv` 有）。
- 上一版的 release 目录还在盘上（保留最近 3 份），所以回退之后
  旧前端引用的 `/assets/*` 仍然打得开。

运维要动前端时，改的是 `releases/dist-<commit>-<时间戳>/` 里的内容 ——
**不要直接改 `dist/`**（那是软链，改的是当前这一份，改完下次发布就没了）。

---

## 十一、生产机上手工做的事（**43.138.178.174**）

**仓库里的改动只是代码。** 这一节列的是**主机状态** —— 代码改不到，
必须在生产机上执行。每一条都给了判据。

> 数字来自 2026-10-24 的生产机实测：`nproc=2`、`Mem total 1973 MB`
> （约 1.9 GB，取整按 1.6 GB 档配）、`oom_kill=0`。
> **先量再改** —— 别把别的机器的数搬过来。
>
> **2026-11-12 变更：生产机已升级为 4 核 4G**（`nproc=4`、`Mem total 3729 MB`、
> swap 1 GiB **已用 0**），且**只跑这一个站点**（无 Docker、无另外 11 个子域）。
> 下面 11.1 的参数值按新规格重算过。
>
> **2026-12-06 变更：`work_mem` 由 8 MB 抬到 16 MB**（依据
> `docs/MCP性能优化探索报告_20261206.md` P2-2）。
> 实测（生产机只读 EXPLAIN ANALYZE）：全库分组聚合由
> `Batches: 5, Disk 1664kB, 87.6 ms` 降为 `Batches: 1, 22545kB, 78.7 ms`（**快 10.2%**），
> 单账套聚合基本无变化（`Batches: 1` 恒定）。
> 内存安全：最坏 40 连接 × 16 MB × `hash_mem_multiplier` 2 = **1280 MB**，
> 全机最坏叠加 2938 MB < 3729 MB；常态只有 4~9 条连接，实际占用远低于此。
> 改法：`ALTER SYSTEM SET work_mem='16MB'; SELECT pg_reload_conf();`（`sighup` 级，零停机）。
> 生效确认：`SHOW work_mem;` → `16MB`，且 `pg_settings.source = 'configuration file'`。

> **2026-11-01 变更：本机已配置 1 GB swap**（`/swapfile`）—— 详见 §11.7。
> 此前这里记的是「无 swap」：该机从换机（2026-10-24）起一直是**零交换区**。
>
> **2026-10-24 换机说明**：本节原先写的是旧机 `8.155.171.57`
> （PG 15、`/www/wwwroot/acct.xins.live` 宝塔布局）。
> 那一台已清理下线，本项目**只在 43.138.178.174 上部署**。
> 当前生产机是 **Debian 13 + PG 16 + `/www/wwwroot/acct.xins.live`**，
> 规格与下表一致，下面各条按新机复核过。

### 11.1 PostgreSQL 参数（2026-11-12 起按 4 GB 档）

**⚠️ 这台机的 PG 不在 Docker 里。** 生产机跑的是 **Debian/Ubuntu 打包的
宿主机 PostgreSQL 16**（`/usr/lib/postgresql/16/bin/postgres -D /var/lib/postgresql/16/main`），
监听 `127.0.0.1:5432`，由 `postgresql.service` 管。
**没有名为 `cwq-pg` 的容器** —— `docker exec cwq-pg psql` 照抄会直接报
`No such container`。

2026-11-12 在**当前生产机**上实测的**实际生效值**与第四节「4 GB 档」的对照：

| 参数 | 实测值（改之前） | 4 GB 档目标 | 要不要改 |
|---|---|---|---|
| `shared_buffers` | 160 MB | 160 MB | ✅ 不动 —— 库只有 95 MB，已 100% 命中；且 `postmaster` 级，改它要重启 PG |
| `work_mem` | **2 MB** | **16 MB** | ⚠️ **改** —— 2 MB 会落盘排序（`external merge Disk: 1072kB`）；8 MB 是消除溢写的临界点（57.7 → 47.4 ms），**2026-12-06 按 MCP 性能优化报告再抬到 16 MB**（全库分组聚合 `Batches: 5 → 1`，快 10.2%） |
| `max_connections` | 30 | **40** | ⚠️ **改** —— 4 个 worker × 每进程 7 条 = 28，加其它进程预留 4 = 32，普通角色可用 37（40 − 3 预留）；30 的话每人只有 5 条，**装不下**（`postmaster` 级，要重启 PG） |
| `maintenance_work_mem` | 64 MB | **256 MB** | ⚠️ **改** —— 年结建索引快 |
| `effective_cache_size` | **640 MB** | **2 GB** | ⚠️ **改** —— 640 MB 是 1.6 GB 时代的值，规划器以为只有那么多缓存可用 |
| `max_wal_size` | 512 MB | **2 GB** | ⚠️ **改** —— 磁盘 51 G 可用 |
| `autovacuum_max_workers` | 2 | 2 | ✅ 不动（`postmaster` 级） |
| `autovacuum_work_mem` | 32 MB | **64 MB** | ⚠️ **改** |
| `max_parallel_workers` | 4 | 4 | ✅ 不动 |
| `max_parallel_workers_per_gather` | 2 | 2 | ✅ 不动 |
| `min_wal_size` | 80 MB | 80 MB | ✅ 可不动 |
| `checkpoint_timeout` | 300 s | 300 s | ✅ 可不动 |
| `random_page_cost` | 4 | 4 | ✅ 可不动（SSD 调 1.1 收益不确定，先不动） |

改法（`ALTER SYSTEM` 写进 `postgresql.auto.conf`，优先级高于
`postgresql.conf`，且不动主配置文件）：

```bash
# ⚠️ 用宿主机 psql，不是 docker exec
# ⚠️ 路径里的 16 是当前生产机的 PG 大版本（15 是已下线旧机的）
sudo -u postgres /usr/lib/postgresql/16/bin/psql -d cwq -c "
ALTER SYSTEM SET shared_buffers='160MB';
ALTER SYSTEM SET work_mem='16MB';
ALTER SYSTEM SET max_connections='40';
ALTER SYSTEM SET maintenance_work_mem='256MB';
ALTER SYSTEM SET effective_cache_size='2GB';
ALTER SYSTEM SET max_wal_size='2GB';
ALTER SYSTEM SET autovacuum_max_workers='2';
ALTER SYSTEM SET autovacuum_work_mem='64MB';
ALTER SYSTEM SET max_parallel_workers=4;
ALTER SYSTEM SET max_parallel_workers_per_gather=2;"
```

**这一批里 `sighup`/`user` 级的只需要 reload；`max_connections` 是
`postmaster` 级，要重启 PG。** 2026-11-12 起按 `pg_settings.context` 分级：

| context | 参数 | 生效方式 |
|---|---|---|
| `postmaster` | `shared_buffers`、`max_connections`、`autovacuum_max_workers` | 重启 PG |
| `sighup` / `user` | `work_mem`、`effective_cache_size`、`maintenance_work_mem`、`max_wal_size`、`autovacuum_work_mem` | `pg_reload_conf()` |

**本轮 `sighup`/`user` 级的零停机，`max_connections` 要一次重启 PG**：

```bash
sudo -u postgres /usr/lib/postgresql/16/bin/psql -d cwq -c "SELECT pg_reload_conf();"
# reload 只影响**新连接**；已有会话继续用旧值。
# psql 每次都是新连接，所以下面这条直接看就是新值。
sudo systemctl restart postgresql
```

**判据**：

```bash
sudo -u postgres /usr/lib/postgresql/16/bin/psql -d cwq -c \
  "SHOW shared_buffers; SHOW work_mem; SHOW max_connections; SHOW effective_cache_size; SHOW maintenance_work_mem; SHOW max_wal_size;"
# 期望：160MB / 8MB / 40 / 2GB / 256MB / 2GB
systemctl show postgresql -p ActiveState        # active

# 还要看有没有落盘排序（落盘 = work_mem 还是不够）
sudo -u postgres /usr/lib/postgresql/16/bin/psql -d cwq -c \
  "EXPLAIN (ANALYZE, BUFFERS) <整本发生额聚合>;" | grep -iE "Sort Method|Disk Usage"
# 期望：没有 external merge、没有 Disk Usage
```

> **重启 PG 会断开 API 的连接池**。池带 `pool_pre_ping`，重连是自动的；
> 但重启窗口内（几秒）接口会 500。**在低峰期做**，重启后立刻按 11.5 的判据
> 确认 API 自己爬起来了 —— 如果没爬起来，`systemctl restart cwq-api`
> （那不是故障，是池没恢复）。
> `shared_buffers` / `autovacuum_max_workers` 仍然是 `postmaster` 级，
> 但这一轮**刻意不动**它们。

### 11.2 systemd 单元

`deploy.sh` **不安装** `cwq-api.service`（它只 `systemctl restart cwq-api`），
所以必须手工渲染后装上去。

**⚠️ 2026-11-13 起，`cwq-api.service` 是 socket 激活的** ——
监听套接字归 systemd 所有（`cwq-api.socket`），服务用 `--fd 3` 接过来。
这是为了**消掉发版窗口的 502**：套接字归应用自己 bind 的话，
`systemctl restart` 的那几秒里 :8000 上没人监听，nginx 的 connect() 被拒
→ 发版窗口的每一个请求都是 502（生产 error_log 里历史 153 条 `connect() failed`）。

**两个单元必须一起装**：只装 service 不装 socket，服务会**起不来**
（`Requires=cwq-api.socket` 指向一个不存在的单元）。

**⚠️ 顺序是硬的：先发一版认 `--fd` 的代码，再改 unit。**
`--fd` 是 `scripts/start_server.py` 这一版才有的参数：用 `--fd 3` 去起一份
**不认这个参数**的代码，argparse 当场拒绝 → **服务起不来**（比 502 窗口更糟）。
所以先把带 `--fd` 的这一版发出去（此时 unit 还是老的 `--host/--port`，
服务照常起），再按下面的步骤改 unit。
改完 unit **必须 `systemctl daemon-reload`** —— 否则 systemd 用的是缓存里的
旧 `ExecStart`（`--host/--port`），uvicorn 会自己去 bind :8000，与 socket 单元
抢同一个地址 → EADDRINUSE → 服务起不来。

**止血的快动作：`systemctl stop cwq-api.socket`。**
停 **service** 不会释放 :8000 —— `Requires` 只从 socket 传播到 service，
反过来不成立。服务坏掉而套接字还在 listen 时，请求会**连得上却没人应答**，
nginx 一直等到 `proxy_read_timeout`（180 秒）才回 504；停掉 socket 才会
连着停掉服务。
（**「服务起不来」≠「服务被 stop」**：被 stop 的服务会被下一个入站连接**按需
拉回来** ⇒ 那种形态是**延迟后的 200**，不是 504。systemd 257 容器实测过。）
（「504」只在起不来的**前 ~50 秒**成立：服务的启动限额被撞满
（`StartLimitBurst=5` / 300 秒、`RestartSec=10`）之后 systemd 会把 socket 单元
一并判 failed、**关掉监听套接字** ⇒ 变成**立刻 502** 且不自愈；救法是
`systemctl reset-failed cwq-api cwq-api.socket && systemctl restart cwq-api.socket`
—— 只 restart socket 不够。）

**⚠️ 生产机上已经有一份手工修过路径的 unit**
（`/etc/systemd/system/cwq-api.service`），它的路径类键已经是
`/www/wwwroot/acct.xins.live`（不是模板里的 `/opt/cwq`），
**不能直接拿仓库模板覆盖** —— 覆盖了服务就起不来。

**正确做法：用仓库那份模板，按本机布局渲染**：

```bash
# 1) 备份现有的手工 unit
cp -a /etc/systemd/system/cwq-api.service \
      /etc/systemd/system/cwq-api.service.bak.$(date +%Y%m%d-%H%M%S)

# 1b) 装 socket 单元（**2026-11-13 新增，必须与 service 一起装**）
cp deploy/systemd/cwq-api.socket /etc/systemd/system/cwq-api.socket

# 2) 从仓库模板渲染（把 /opt/cwq 换成生产路径）
sed -e 's|/opt/cwq/backups|/www/wwwroot/acct.xins.live/backups|g' \
    -e 's|/opt/cwq|/www/wwwroot/acct.xins.live|g' \
    deploy/systemd/cwq-api.service \
  > /etc/systemd/system/cwq-api.service

# 3) 装之前先让 systemd 自己验一遍语法（装坏了会起不来）
systemd-analyze verify /etc/systemd/system/cwq-api.service

# 4) 确认可写白名单三行齐全，且没有残留 /opt/cwq
grep -nE '/opt/cwq' /etc/systemd/system/cwq-api.service    # 应无输出
grep -n 'ReadWritePaths' /etc/systemd/system/cwq-api.service
#   期望：/www/wwwroot/acct.xins.live/backend/logs
#         /www/wwwroot/acct.xins.live/backend/data
#         /www/wwwroot/acct.xins.live/backups

systemctl daemon-reload

# 5) 切换到 socket 激活（**低峰窗口**）
#    旧进程退出到 socket 起来之间，:8000 上没人监听 —— **这一次切换会有 502**，
#    之后就再也没有了（重启期间套接字一直在，nginx 的请求排队等 accept）。
systemctl stop cwq-api
systemctl start cwq-api.socket
systemctl start cwq-api
systemctl enable cwq-api.socket

# 6) 确认新形态生效（监听 :8000 的应该是 systemd，不是 uvicorn）
ss -ltnp | grep ':8000'
systemctl is-active cwq-api.socket cwq-api
```

> **回退**：`systemctl disable --now cwq-api.socket`，把 `ExecStart` 改回
> `--server uvicorn --host 127.0.0.1 --port 8000`，去掉 `Requires`/`After`
> 里的 `cwq-api.socket`，然后 `systemctl daemon-reload && systemctl restart cwq-api`。

> **发布顺序是硬约束：先发代码，后装这一段。**
> `MemoryHigh=1152M`、`MemoryMax=1536M` 是按 **2026-11-12** 4 核 4G 单项目主机的
> 实测算的：4 worker 稳态 **767 MB**、峰值 **~920 MB**（每 worker 实测 184.5 MB，
> 父进程 29.4 MB）。旧的 640M/768M 在 4 个 worker 下**必炸** ——
> 光稳态 767 MB 就已经贴着 768M，峰值 920 MB 必然越线 → cgroup OOM →
> `OOMPolicy=kill` → 整个单元被杀 → `StartLimitBurst=5/300s` 下变成
> 5 分钟 5 轮重启风暴。
> unit 一装上就会套到**正在跑的旧版本**上，所以代码与 `.env`
> （`CWQ_API_WORKERS` / 池参数）必须**同时**就位 —— 详见第三节的配套表。

### 11.3 logrotate

**2026-10-25 起：`deploy.sh` 会自动装，不用手工。**

`unit` 里是 `StandardOutput=append:…/api.log`（append 不轮转）——日志只增不减。
以前这一步是手工的（2026-10-24 实测确认 `/etc/logrotate.d/` 里没有 cwq 相关文件），
它有两个坏处：**靠人记得**（换机就漏），以及**规则里写死路径**（写错就盯着一个
不存在的路径，看着装了、其实没转）。

现在发布时自动渲染并安装两条规则：

| 规则 | 管的文件 |
| --- | --- |
| `cwq-api` | `backend/logs/api.log`、`api.err.log` |
| `cwq-backup` | `backups/oss-backup.log`、`backups/backup.log` |

规则内容：`daily` + `size 50M` + `rotate 7` + `compress` + `copytruncate`。
装完立刻 `logrotate -d` 演练一次，演练报错会打进发布日志。

**手工装**（发布没跑成功时的补救）：

```bash
for f in deploy/logrotate/cwq-*; do
  sed -e "s|/opt/cwq/backups|实际备份目录|g" -e "s|/opt/cwq|实际应用根|g" \
    "$f" > "/etc/logrotate.d/$(basename "$f")"
done
logrotate -d /etc/logrotate.d/cwq-api
```

**不归这两条规则管的**（各有各的规则，别重复管）：

- nginx 的 access/error log —— Debian 自带的 `/etc/logrotate.d/nginx`（`rotate 14`）；
- PostgreSQL 的日志 —— Debian 自带的 `postgresql-common`；
- journald —— systemd 自己有上限（`SystemMaxUse`，默认磁盘的 10%）。

### 11.4 `.env`：三项建议显式写上

生产机当前的 `.env` **已经有的**：`CWQ_API_WORKERS=2`（2026-11-12 改成 **4**）、
`DB_POOL_SIZE=5` / `DB_POOL_MAX_OVERFLOW=5`（2026-11-12 改成 **4 / 3**）、
`LEDGER_CACHE_MAXSIZE=16`（2026-11-12 改成 **64**）、`LEDGER_CACHE_TTL_SECONDS=60`（2026-11-12 改成 **3600**）、
`CWQ_BACKUP_WORK_DIR=…/backups/work`（已是推荐值）、
`INVOICE_STORAGE_DIR=…/backend/data/invoices`。

**下面这几项在代码里都有默认值，不配也能正常工作**
（`ledger_cache_moves_maxsize=96`、`CWQ_API_MAX_CONCURRENCY=96`、
`CWQ_API_MAX_REQUESTS=2000`）。**建议显式写上**，理由是「配置文件要能读出
当前生效值」，而不是「不配就会出错」：

```
LEDGER_CACHE_MAXSIZE=64
LEDGER_CACHE_MOVES_MAXSIZE=96
CWQ_API_MAX_CONCURRENCY=96
CWQ_API_MAX_REQUESTS=2000
CWQ_API_MAX_REQUESTS_JITTER=200
```

`CWQ_API_MAX_CONCURRENCY` 是**每进程**的。uvicorn 的判据是
`len(self.connections) >= limit` **或** `len(self.tasks) >= limit`
（`uvicorn/protocols/http/h11_impl.py:228`）——**开着的 socket**（空闲的
keep-alive 连接照样在集合里）**或在途请求**，**任一个**到上限就回 503。
上游 nginx 配了 `keepalive 4`
（`deploy/nginx/*.conf`），**2026-11-12 从 32 收到 8、当天再收到 4**。

**为什么是 4 而不是 8**：这个 upstream **只有一个 server**
（`server 127.0.0.1:8000`，uvicorn 的 4 个 worker 共享同一个监听 socket），
**空闲连接归哪个 uvicorn worker 由内核决定、而且会粘住** ——
最坏情况是 4 个 nginx worker 的空闲连接**全落在同一个 uvicorn worker** 上，
那个 worker 的名额被吃光，新连接直接被回 503。生产上已经发生过：
保留窗口内（2026-10-31 起）的 21 条 503 **全是**这种 19 字节的 uvicorn 拒绝
—— 17 条是 `/api/print/invoices/…` 的 PNG（11-01 一次 64 页打印，13:55
那一秒 16 条），4 条是 11-08 的 `/api/books/30/…`（PG 连接槽耗尽顶过
上限，属下游症状）。另有 8 条 92 字节的插件 JSON 503 发生在 10-29
（日志已轮转掉，现在核不回来），不是 uvicorn 发的。

**为什么是 96 而不是 32**：32 挡不住一次多页打印（硬上限
`MAX_INVOICE_PAGES = 200`，实测同一秒最多 26 个 PNG 请求）。每个请求从建立到
响应写完都占着一个 socket，名额不够就是 503。96 = 200 ÷ 4 个 worker ≈ 50
个在途 + 最坏 16 条空闲 ≈ 66，留出余量。

> 它是 **fd 与内存的安全网**，不负责保护数据库。那件事由
> `DB_POOL_SIZE + DB_POOL_MAX_OVERFLOW`（每进程 7）加 `DB_POOL_TIMEOUT`
> （5 秒，超时转 503）精确负责。2026-11-08 的教训是「池的上限超过了 PG 的
> 可用槽」，不是「这个值该小」。
>
> **2026-11-12 的连接预算**：`4 × (4 + 3) + 4 + 3 = 35 ≤ 40`，
> 普通角色可用 40 − 3 = 37，应用侧 32，**余 5 槽**。
>
> **MCP 的 SSE 连接会长期占住一个名额**（nginx 侧读超时 360 s）。


### 11.5 发布后验收（判据）

```bash
# 服务与重启
systemctl show cwq-api -p ActiveState -p NRestarts -p MemoryCurrent
#   ActiveState=active   NRestarts=0
#   MemoryCurrent 应当明显低于旧版的 313 MB（优化省掉了账簿物化与上传缓冲）

# 双端健康
curl -fsS http://127.0.0.1:8000/api/health && echo   # 内网
curl -fsS https://acct.xins.live/api/health && echo   # 公网

# 启动参数（应当能看到四道护栏）
ps -eo args | grep '[u]vicorn app.main:app'
#   期望：--workers 4 --timeout-keep-alive 60
#         --limit-concurrency 96 --limit-max-requests 2000
#         --limit-max-requests-jitter 200 --no-access-log
#         --fd 3            ← socket 激活：接过来 systemd 已 listen 的套接字
#
#   判据：--limit-concurrency 必须 **≥ nginx upstream 的 keepalive**（4）——
#   它数的是开着的 socket，空闲 keep-alive 连接也占名额。数据库那一侧的保护
#   由 DB_POOL_TIMEOUT=5（超时转 503）负责，不靠这个值。
#   还要装得下一次多页打印的并发：200 页 ÷ 4 个 worker ≈ 50，
#   加上最坏 16 条空闲连接 ≈ 66 ≤ 96。

# socket 激活（2026-11-13）：监听 :8000 的应该是 systemd，不是 uvicorn
systemctl is-active cwq-api.socket
ss -ltnp | grep ':8000'
#   期望：:8000 的持有进程是 systemd（pid 1）；cwq-api.socket = active
#   **这一条不成立就说明套接字还在应用手里** —— 发版窗口仍会有 502

# 连接预算（普通角色真正拿得到的槽位，不是 max_connections 字面值）
sudo -u postgres psql -d cwq -Atc "
  select current_setting('max_connections')::int
       - current_setting('superuser_reserved_connections')::int"
#   期望：37。应用侧上限 4×(4+3) + 其它进程 4 = 32 ≤ 37，余 5
```

### 11.6 ~~给 3 个 Docker 容器设内存上限~~ —— **撤回**

**⚠️ 2026-10-24 生产机实测：这台机的三个容器都不是本项目的。**

| 容器 | 内存占用 | 是什么 |
|---|---|---|
| `invoice-system-app` | 112.8 MiB | **别的业务**（发票系统） |
| `media-parser-backend` | 141.9 MiB | **别的业务**（媒体解析） |
| `frps_tz6c_frps_TZ6c_1` | 26.8 MiB | **别的业务**（内网穿透 frps） |

**本项目不对别人的容器设置内存上限。** 给 `media-parser-backend` 设 256 MB 上限，
是在**随时可能把别人的服务 OOM 掉** —— 它已经占了 141.9 MiB。
整台机的容器内存治理是**运维层面的独立决策**，需要先量出各容器的真实峰值、
并与各业务方确认 —— 不在本项目范围内。

> 当时（2026-10-24）这台机还同时跑着另外 11 个子域，本项目只是其中一个乘客 ——
> 所以 unit 里给的是 `CPUWeight` 而不是 `CPUQuota`（那是把整台机的 CPU
> 当成独占额度）。
>
> **2026-11-12 起权重从 50 抬到 100**：实测那台机现在只跑 acct.xins.live，
> `docker ps` 是空的，除腾讯云的几个 agent 之外没有别的业务进程 ——
> 「让路给别的业务」这个前提已经不成立（见 unit 里 `CPUWeight=100` 那段的
> 实测记录）。

### 11.7 1 GB swap（2026-11-01 配）

**这台机此前没有 swap。** 2026-10-24 换机后一直零交换区（`/proc/swaps` 只有表头），
而 1.9 GB 内存要同时扛 PG 16 + API（2 worker）+ nginx + 另外 11 个子域 ——
**没有交换区，内存尖峰只能靠 OOM killer 收场**。已加 1 GB swap 作安全阀。

| 项 | 值 |
|---|---|
| 文件 | `/swapfile`（1024 MiB，权限 `600 root:root`） |
| 持久化 | `/etc/fstab`：`/swapfile none swap sw 0 0` |
| systemd 单元 | `swapfile.swap`（由 fstab 生成，**重启后自动挂载**） |
| `vm.swappiness` | `10`（写在 `/etc/sysctl.d/99-swap.conf`） |
| 优先级 | `-2`（默认） |

**为什么 `swappiness=10` 而不是默认的 60**：这台机是 PG 主机，
低值让内核**不主动**把热页换出（PG 的 `shared_buffers` 尤其不该被换走），
但在**分配失败时仍然会启用 swap** —— 它把「内核随机挑一个进程杀掉」
换成「先换出冷页，实在不行再 OOM」。60 会在内存还充裕时就开始换页，
把 1.9 GB 的机器拖进不必要的换页抖动。

> **调低 swappiness 不等于「禁用 swap」**：内核在匿名页分配失败时仍会回收
> 交换区。真正「不用 swap」是设成 0，但那样这 1 GB 就只剩一个占位文件。

**不影响 `cwq-api` 的内存上限。** unit 里的 `MemoryHigh=640M` /
`MemoryMax=768M`（cgroup v2）是**独立于整机 swap 的另一道闸**，
加 swap 不会放松它。而且这台机整机 `available` 有 1100 MB 出头，
768M 的硬上限仍给系统和 PostgreSQL 留有余量。

**判据**（一条条验，别只看「配置写了」）：

```bash
swapon --show                       # 要有 /swapfile  1024M
cat /proc/swaps                     # 要有 /swapfile  file  1048572
sysctl vm.swappiness                # 要 = 10
systemctl is-active swapfile.swap   # 要 active
findmnt --verify --verbose | grep -A1 swapfile   # 要看到 "FS type is swap"
```

> `findmnt --verify` 对 swap 文件会打一条 `[W] non-bind mount source /swapfile
> is a directory or regular file` —— **这是常规提示，不是错误**（swap 的源本来
> 就是普通文件）。判据看它下面那行 `FS type is swap`。

**这是主机状态，不在 `deploy.sh` 里。** 发布脚本不创建 swap —— 它属于
本节「生产机上手工做的事」那一类：代码改不到，必须在机器上执行一次。
复现脚本留在生产机 `/root/setup-swap.sh`（幂等：已启用则不重写 swap 头），
输出落盘 `/root/swap-setup.log`。

---

## 十二、警告提示留痕：用户看到的每条提示都在日志里（2026-11-24 补）

**背景**：用户反馈「使用过程中莫名其妙弹警告：会计期间不存在、科目不存在
之类的警告，但完全没影响使用」。这类提示在这次之前**一条痕迹都不留** ——
既不在审计表里，也不在应用日志里。页面上它只是一条红字，别的什么都不变，
于是下次再遇到只能靠回忆「上次好像也弹过一句什么」。

**现在**：每一条用户看得见的提示都记一行，格式固定、可 grep。

### 12.1 在哪查

| 项 | 值 |
|---|---|
| 文件 | `backend/logs/api.err.log` |
| 生产机真实路径 | `/www/wwwroot/acct.xins.live/backend/logs/api.err.log` |
| 为什么是 err.log 而不是 api.log | `main.py::configure_logging` 把 `cwq` 这个 logger 的输出接到 **stderr**；unit 里 `StandardError=append:…/api.err.log` |
| 保留 | logrotate `daily` + `size 50M` + `rotate 7` → **留 7 天**（`deploy/logrotate/cwq-api`） |
| 标记 | 每行都含固定标记 `用户提示` —— grep 它就能把所有提示捞出来 |
| 时间 | 行首的 `%(asctime)s`（**本地时区**）—— 2026-11-24 之前生产日志**一行都没有时间戳**（见下面那条注） |

> **为什么以前没有时间戳**（2026-11-24 实测）：`logging.basicConfig` 只在
> 「root 一个 handler 都没有」时才按 `format` 建 handler；root 上已经有
> handler 时它是空操作（只应用 level）。而 root 上那个 handler 是
> **MCP SDK 装的** —— `mcp/server/mcpserver/utilities/logging.py` 调了
> `basicConfig(format="%(message)s", handlers=[...])`，它发生在 `app.main`
> 的 import 链里、早于 `configure_logging()`。于是我们写的 format 从来
> 没生效过，`api.err.log` 里 `grep -c '^2026-'` 是 **0**。
> 已修：`configure_logging()` 现在把格式**钉到 root 已有的每一个 handler**
> 上（`backend/app/main.py`），并有一个用例守着这件事。

> `journalctl -u cwq-api` **看不到这些行**：应用不写 journal，
> 写的是自己的文件（见 `deploy/target-host.md` 第十一节那段实测）。

### 12.2 长什么样

```
2026-11-24 09:31:02,884 WARNING [cwq] 用户提示 类型=接口拒绝 来源=后端 请求号=3f2a1c 场景=GET /api/reports/7/render 用户=huang(3) 账套=7 说明="会计期间不存在"
2026-11-24 09:31:02,901 WARNING [cwq] 用户提示 类型=前端提示 来源=前端 用户=huang(3) 页面=#/reports 账套=7 说明="会计期间不存在"
```

字段：

| 字段 | 含义 |
|---|---|
| 时间 | 行首的 `%(asctime)s`（**本地时区**） |
| 类型 | `接口拒绝`（4xx）/ `参数不合规`（422）/ `库护栏拒绝` / `报表告警` / `前端提示` / `系统繁忙` / `服务端错误` / `需要确认` |
| 来源 | `后端`（服务端自己记的）/ `前端`（浏览器报上来的） |
| 请求号 | 与响应头 `X-Request-ID` 同一个串 —— 用户截图里那串字符能直接定位到这一行 |
| 场景 | 后端来的写「方法 + 接口路径」；前端来的写「页面」（`页面=`） |
| 用户 / 账套 | 谁、在哪本账上遇上的 |
| 说明 | **用户当时看到的那句话**（逐字） |
| 触发 | 触发的条件（HTTP 状态码、库约束 sqlstate 等） |

**后端那一行与前端那一行不是重复，是两种视角**：后端那行回答「是哪个接口
出的事」，前端那行回答「用户当时在哪个页面」。排查时两条一起看，才知道是
「报表页自己冒出来的」还是「别的页面跳过来的」。

### 12.3 怎么查

```bash
# 全部提示（最近 200 条）
grep "用户提示" /www/wwwroot/acct.xins.live/backend/logs/api.err.log | tail -200

# 按那句话找（用户截图上的原文）
grep "用户提示" .../api.err.log | grep "会计期间不存在"

# 只看后端接口拒绝
grep "用户提示" .../api.err.log | grep "类型=接口拒绝"

# 只看某个用户的
grep "用户提示" .../api.err.log | grep "用户=huang(3)"

# 某一天（按行首时间戳）
grep "^2026-11-24" .../api.err.log | grep "用户提示"

# 用请求号对回用户截图
grep "3f2a1c" .../api.err.log
```

### 12.4 噪音与防刷

* **后端 4xx 一条请求一行** —— 护栏拒绝那条原本就有一行日志，现在**多一行**
  统一格式的「用户提示」（便于一起 grep）。
* **前端上报**：同一条文案 5 秒内重复只报一次（次数记在 `触发=` 里），
  服务端另有**每人每分钟 60 条**的上限，超出的只记一行汇总。
* 上报接口只写日志、不碰数据库；写进去的每段文字都做了清洗（去换行、限长），
  **不能靠它伪造出一行日志来**。

### 12.5 覆盖到哪、没覆盖到哪

覆盖：

* 后端抛的一切 4xx / 422（含「会计期间不存在」「科目不存在」那两类）；
* 数据库护栏拒绝（23503/23505/23514…）、连接池超时（503）、报表模板缺科目
  的常驻黄条；
* 界面上弹出来的**全部** toast（`ElMessage.warning/error/info`）——
  在 `main.js` 里包了一层，一处覆盖 130 多个调用点；
* 跨年改期那种「要人先看一眼」的 409 二次确认。

**没覆盖**：页面上**内联渲染**的提示 —— 那些不是「弹出来的」，分散在各组件里，
没有统一出口。已知的有这几处（写在这里，免得下次以为它们记过）：

* 发票页的解析/重复/异常勾选提示（`parse_warning` / `duplicate_warning` / `problems`）；
* 对账单、共享卡页的 `notes[]`（多数是「没有对账单，只有账上那一本」这类状态说明）；
* 科目面板的 `blocked_reason`、共享卡列表里的风险提示行；
* MCP 通道的工具错误回执 —— 它显示在 AI 对话里（对话本身即留痕），不进这个日志。

按 `silent: true` 发出去的请求（缓存层的自动 GET）失败时既不弹也不记 ——
那是「预期内失败」，页面上表现为空状态或旧数据，用户不觉得有提示。
