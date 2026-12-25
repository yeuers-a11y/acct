"""全局配置。所有配置项均可用环境变量覆盖（见 .env.example）。

另含**生产配置的启动硬校验**（审计 P3-04）。审计的原话是「区分不等于
阻断」：``/api/health`` 早就靠 secret 是否以 ``dev-`` 开头判断环境了，
说明团队知道要区分，但那个判断只影响健康检查的返回值 —— 带默认
secret 的进程照样正常启动、正常签发令牌。

对一套记账系统来说这意味着：任何拿到默认配置启动的人，签出来的
token 全世界都能伪造（HS256 是对称签名，密钥就是源码里那一串）。

说明边界：这套配置**没有被利用过**，这里要修的是「不该能启动」，
不是「已经出过事」。
"""
from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.escape_hatches import APP_SIDE_ESCAPE_HATCHES, APP_SIDE_ESCAPE_HATCH_FIXES

log = logging.getLogger("app.core.config")

# config.py 里的默认值，也就是源码里人人可见的那一串
DEFAULT_JWT_SECRET = "dev-secret-change-me-before-deploy"
# 默认数据库口令，同样写死在源码里
DEFAULT_DB_PASSWORD = "cwq123"
# HS256 下密钥长度直接决定伪造 token 的成本。太短的密钥等于没设。
MIN_SECRET_BYTES = 32

# 常见的占位符。这些串即使长度够，也说明根本没配。
WEAK_SECRETS = frozenset({
    "changeme", "change-me", "secret", "your-secret-here",
    "please-change-me", "todo", "none", "null", "password",
})

# 日志级别白名单（审计 P3-14）。
#
# 不用 logging._nameToLevel：那是个私有字典，Python 版本间会变，
# 而这里是要拿它做**启动校验**的依据。
LOG_LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET")
# 生产环境禁止的级别：DEBUG 会把 SQLAlchemy 的 SQL、绑定参数连同账套数据
# 一并打进日志，而日志是被采集、被转发、被存盘的。
PROD_FORBIDDEN_LOG_LEVELS = ("DEBUG",)

# 插件后端代码的隔离模式（§7 第 6 步第 48 项）。
#
# 这份清单只有一处 —— 配置校验、加载器分流、文档都从这里取值，
# 免得「配置里写了一个开关，加载器只认其中两个值」这种分叉。
# JWT 签名算法白名单（审计 P2-11）。
#
# ``jwt_algorithm`` 是 ``.env`` 里能改的项，而 ``validate_production_settings``
# 当初把密钥的长度、弱口令、默认值都查了，**唯独没查它** ——
# 于是「配对了强度、配错了算法」是一道没人拦的门。
#
# 现在的风险是潜在而不是现实的：PyJWT 在 ``algorithms=["none"]`` 下拒绝
# 无签名 token（密钥非空时抛 InvalidKeyError，空串时抛 InvalidSignatureError），
# 而 HS256 用一个 ≥32 字节的密钥去验 RS256 签的 token 也会因算法不符而失败。
# 换句话说**当前不可利用**。但它是「一次重构就会变成真漏洞」的那类缺口：
# 哪天有人把 ``security.py`` 的解码改成「按 token 自带的 alg 选算法」，
# 这道本该在这里拦下的门就再也拦不住了。
#
# 所以显式白名单：HMAC 家族（对称）三项。
ALLOWED_JWT_ALGORITHMS = ("HS256", "HS384", "HS512")

# TRUSTED_PROXIES 的最小前缀长度（审计 P3）。
#
# 这份白名单只用来决定「敢不敢读 X-Forwarded-For」。代理部署里就是几个地址，
# 没有理由写成 /8 以外的宽网段；而 0.0.0.0/0 会让限流彻底失效（见
# trusted_proxy_networks 里的说明），所以在这里给一条下限。
_MIN_PROXY_PREFIXLEN = 8


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = f"postgresql+psycopg://cwq:{DEFAULT_DB_PASSWORD}@localhost:15432/cwq"
    db_echo: bool = False

    # ------------------------------------------------ SQLAlchemy 连接池容量
    #
    # **第一原则：池的上限不是「我想开多少」，是「PG 还剩多少」。**
    #
    # 2026-11-08 生产 500 事故的根因就是这个不等式没成立：
    #     应用侧上限 = 进程数 × (pool_size + max_overflow)
    #                 = 2 × (5 + 10) = 30
    #     PG 侧可用   = max_connections - superuser_reserved_connections
    #                 = 30 - 3 = 27        ← 普通角色拿不到那 3 个预留槽
    # 突发时 PG 直接拒绝建连：
    #     FATAL: remaining connection slots are reserved for roles with the
    #            SUPERUSER attribute
    # 应用侧看到的是「拿不到连接」，排查方向整个跑到「数据库慢」上，
    # 而数据库其实好好的（事故当天 PG 拒绝 107 次，与 nginx 5xx 逐分钟 1:1）。
    #
    # **正确的公式**（少算任何一项都会重现这次事故）：
    #     进程数 × (pool_size + max_overflow)
    #   + 其它进程占用的连接
    #   + superuser_reserved_connections
    #   ≤ max_connections
    #
    # 这条不等式由 ``tests/test_prod_config_guard.py`` 断言 ——
    # **护栏是测试，不是启动闸门**：不等式的两端分别住在两个地方
    # （PG 的 postgresql.auto.conf 与本文件的默认值），
    # 拿它去启动时硬拦，一个数字写错就是「服务起不来」，
    # 那是拿一次配置事故换另一次事故。
    #
    # 下面那几个 PG 侧的数是**声明值**：必须与 ``deploy/tuning.md`` 里
    # ``ALTER SYSTEM SET max_connections`` 写的那个一致。
    # 改了 PG 那边就要改这里（测试会盯住两边对不对得上）。
    #
    # **2026-11-12：30 → 40。** 抬它的理由是「worker 从 2 抬到 4 之后，
    # 每进程该分到的连接数反而变少了」—— 4 个 worker 分 30 个槽，
    # 扣掉 3 个超级用户预留、4 个其它进程的预留，只剩 23 个可用，
    # 摊到 4 个进程是**每人 5 条**，而每进程的实际需求是 7 条（见下面
    # db_pool_max_overflow 的注释）。少的那 2 条不会自己消失 ——
    # 它变成「排队 5 秒然后 503」，也就是自己给自己造瓶颈。
    #
    # 代价是一次 PG 重启（postmaster 级参数，只能重启生效）。
    # 内存不是问题：实测空闲 client backend 只有 1~5 MB PSS，
    # 40 个槽最坏情况也就多几百 MB，而机器有 3.7 GB。
    db_max_connections: int = 40
    db_superuser_reserved_connections: int = 3
    # **除了 API 之外，还有谁在建连。** 下面这几个各自 import
    # ``app.core.db`` 的 engine —— 也就是**各自一套池**：
    #   · scripts/scheduler_watchdog.py  调度看门狗
    #   · scripts/backup_to_oss.py       OSS 备份
    #   · pg_dump（备份脚本的子进程）    另开一条连接
    # 它们平时各占 1 条，但上限同样是 pool_size + max_overflow。
    # 留 4 是给这三个 + 人工连库排查的余量。
    db_other_conn_reserve: int = 4
    # **进程数不在这里。** ``CWQ_API_WORKERS`` 是给 systemd / 启动脚本读的
    # 进程参数，读它的是 ``scripts/start_server.py`` 而不是应用代码 ——
    # 在 config.py 里再放一份，就是多了一个没人读的配置项
    # （``start_server.py`` 顶部的 docstring 专门说过这件事）。
    # 连接预算里的那个乘数由 ``tests/test_prod_config_guard.py``
    # 从 ``.env.example`` 里取，测试因此同时盯住了两份声明。
    #
    # 原来 ``create_engine`` 只传了 ``pool_pre_ping``，四个池参数全是 QueuePool
    # 的默认值，而全仓（排除 .venv / node_modules）grep ``pool_size`` /
    # ``max_overflow`` / ``pool_timeout`` / ``pool_recycle`` **零命中** ——
    # 也就是说「连接池容量」在这套系统里从来没被决定过，只是碰巧吃到了
    # 库的默认值。把它们变成配置项不是为了调大，而是让「当前值」变成一个
    # **写下来的、可以被讨论的决定**。
    #
    # 调大会付出什么（这一段是给「想调大的人」看的）：
    #   每个 PG 连接在服务端是一个独立进程。池越大，一次性 fork 出来的
    #   backend 就越多，PG 自己的内存也吃得越多 —— 不过实测（2026-11-08
    #   生产 PSS 口径）空闲的 client backend 只有 1~5 MB PSS，整个 PG 才
    #   103 MB，而主机还有 793 MB 可用，所以**内存不是限制**。
    #   真正的限制是上面那条不等式。
    #
    # **2026-11-12：5 → 4。** 抬 worker 数之后每进程能分到的槽变少了，
    # 池跟着收，但**收得比需求狠**：下面数过，每进程真实需要 7 条
    # （4 路 claim + 1 条插件心跳 + 1~2 条请求），收成 5 条会让
    # 「4 路 claim 撞上一条请求」这种时刻排队 5 秒然后 503。
    db_pool_size: int = 4
    # 单进程允许超出的**临时**连接数。
    #
    # **从 10 改成 5 的理由**：应用侧上限要能在**不动 PG** 的前提下装进
    # PG 现有的 27 个槽里（2 × (5 + 5) = 20，加 4 个其它进程的预留 = 24 ≤ 27）。
    # 改 PG 的 max_connections 要重启 PG，那是一次有停机窗口的运维动作；
    # 改池参数只要重启应用 —— 后者是常规发布流程里本来就有的一步。
    #
    # 调大的代价比 pool_size 更容易被忽略：overflow 里的连接在用完归还时
    # 是**直接关闭**、不回池的。把 max_overflow 调大等于把「复用连接」
    # 换成「反复建连」，而建连要走 TCP + 认证往返，比复用贵一个量级 ——
    # 也就是说这条参数调到很大时，它会同时把并发能力和连接效率都换掉。
    #
    # **2026-11-12：worker 2 → 4 之后这一对定成 4 + 3（每进程 7 条）。**
    # 每进程 7 条是**数出来的**，不是拍的：
    #   · 4 条 —— 调度 tick 的 4 路 claim（``MAX_PARALLEL_CLAIMS``），
    #     跑在同一个 worker 里（``api/scheduler.py`` 的 BackgroundTask）；
    #   · 1~2 条 —— 用户请求。uvicorn 的同步 endpoint 走线程池，
    #     所以一个 worker 里可以有多个请求同时在飞（实测生产流量
    #     中位数 1 请求/分钟、峰值 653 请求/分钟，并发极低）。
    # 4 + 2 = 6，余量留给偶发的后台任务。
    #
    # （2026-11-22 插件平台撤掉之后少了一条：从前还有一个插件心跳线程
    # 共用这个池，它随平台一起没了。）
    #
    # 预算：4 × (4 + 3) = 28，加其它进程预留 4 = 32 ≤ 37
    # （PG 侧 40 − 3 个超级用户预留），余 5 槽。
    # **这轮把 PG 的 max_connections 从 30 抬到了 40**（postmaster 级，
    # 要重启 PG）：否则 4 个 worker 分 23 个可用槽，每人只有 5 条，
    # 正好装不下上面数出来的 7 条。
    db_pool_max_overflow: int = 3
    # 从池里等一个连接的最长秒数。默认 30 = QueuePool 默认。
    #
    # **从 30 改成 5 的理由**：过载要**快速失败**，不能挂起。
    # 排队 30 秒的请求在用户眼里是「页面一直转」，而它最终多半还是超时 ——
    # 等 30 秒换来的只是一个更晚才暴露的问题，中间还白占着内存。
    # 改成 5 秒之后，超载表现为一个能看懂的 503，而不是一片假死。
    #
    # 调**小**的代价：并发一上来就开始抛 ``QueuePool limit ...`` 超时，
    # 而这个错误和「数据库慢」在日志里长得几乎一样；调**大**的代价是
    # 请求会一直挂着直到客户端/网关先超时，而连接还留在池里被下一个请求
    # 拿走 —— 等于用更长的挂起时间换了一个更晚才暴露的问题。
    #
    # 注意：正常情况下这条路**根本不该走到**。``--limit-concurrency``
    # 被设成「每 worker 的连接上限」（见 ``scripts/start_server.py``），
    # 于是每个在途请求都分得到连接，不用排队。
    db_pool_timeout: int = 5
    #
    # 连接回收时间（秒）。**这是四项里唯一给了新默认值的一个。**
    #
    # 原来没配 = -1 = **永不回收**。这件事平时不暴露：连接被对面悄悄掐掉时，
    # ``pool_pre_ping`` 会在**取用时**发现死连接并重建，看起来「已经有兜底」。
    # 但 pre_ping 只在取用时检查 —— 一条躺在池里的**空闲**连接什么时候死，
    # 完全取决于对面（云 PG 的连接代理、负载均衡、云厂商 NAT/防火墙的 idle
    # timeout）。后果是：闲置一阵之后的**第一批**请求会集体走一遍
    # 「发现死连接 → 丢弃 → 重连」。在月结开头那种「大家憋了一早上、
    # 第一分钟一起点」的场景里，它表现为一次莫名其妙的整体变慢，
    # 而且只慢一次、事后极难复现（这时候连接已经是新的了）。
    #
    # 取 300 的理由：它必须**短于**云 PG / NAT 常见的 idle 断开阈值
    # （通常落在 300~600s 这一档），否则就成了「等断开之后再去检查」；
    # 同时 300s 又远大于正常请求间隔，绝大多数连接在被回收之前早已被
    # 反复复用 —— 也就是说这一项**不改变正常路径的行为**，只兜住空闲路径。
    #
    # 调小的代价：连接重建变频繁，每次都是一次完整的建连 + 认证往返，
    # 低 QPS 下会稳定地多花 CPU。调大到超过对端的 idle 断开阈值，
    # 等于把这一项关掉，也就回到原来那个问题了。
    db_pool_recycle: int = 300

    # 单条 SQL 的执行上限（毫秒）。**连接级的最后一道漏斗。**
    #
    # 已经有的两道都不管这件事：``lock_timeout`` 只管「等锁」，池的
    # ``pool_timeout`` 只管「等连接」。一条**自己不撞锁**的慢查询（跨年全表
    # 聚合、误发的顺序扫、参数写错的大区间）此前没有任何上限 —— 客户端 180 秒
    # 断开后 uvicorn 不会取消同步端点，那条连接和 anyio 线程会一直耗下去。
    #
    # 30 秒的依据是实测：本系统最慢的用户请求 p50 2.14s、最慢的 MCP 工具
    # 6.1s，一次年度结转 0.3s（``docs/性能优化方案_20261121.md``）——
    # 30 秒是十几倍余量，正常路径根本碰不到它。
    #
    # 配成 0 就关掉（与 PostgreSQL 的语义一致）。**不要**为了「让某个慢任务
    # 跑完」调大它：该任务应当自己 ``SET LOCAL statement_timeout = 0``
    # （备份导出那条 REPEATABLE READ 长读就是这么做的），把豁免写在使用点上，
    # 而不是让全库一起等。
    db_statement_timeout_ms: int = 30_000

    # 迁移连接的语句上限（毫秒）。DDL 比业务语句慢一个量级
    # （``ALTER TABLE ... ADD CONSTRAINT`` 要校验全表），所以单独一档。
    # 但仍然**必须有顶**：没有它，一条等锁的 DDL 会把整个发布挂到天荒地老。
    db_migration_statement_timeout_ms: int = 600_000

    # ---- 账簿聚合的跨请求缓存（2026-10 性能收尾 P0）----
    #
    # **这两个值都不是「多久算过期」。** 正确性由数据库里的版本号保证
    # （科目/期间顶 book.data_version，凭证/分录只顶它自己那一期的
    # period_data_version.data_version，缓存键里带它们），所以这里调大调小都**不影响对错**，
    # 只影响命中率与内存。
    #
    # ledger_cache_maxsize 是**硬上界**：每个 worker 各自一份缓存，
    # 而 worker 不重启、账却越记越多，没有上界的话内存会一路涨。
    # 它管的是 ``periods`` / ``ancestors`` / ``openings`` 三个缓存
    # （``moves`` 有自己的 ``ledger_cache_moves_maxsize``，见下）——
    # 一条是「几百个科目 × 几十个期间」的小字典，量级几十 KB，
    # 所以**上界可以给得比 moves 宽**。
    #
    # **2026-11-12：16 → 64。** 键是
    # ``(book_id, data_version, 口径, include_unposted)``，而生产有 18 本账、
    # 2 种口径、include_unposted 2 种 → 活跃组合能到 18×2×2 ≈ **72**。
    # 16 会让账套之间互相挤掉（每挤掉一次就是一次小查询/科目上卷，不是大病，
    # 但那是白付的）。64 ≈ 每条几十 KB × 64 ≈ 一两 MB/worker，代价可忽略。
    ledger_cache_maxsize: int = 256
    # **moves 缓存要单独限容**（2026-10-24 性能审计）。
    #
    # 四个缓存共用一个 maxsize 是不合适的，因为**一条的大小差了两个数量级**：
    # ``periods``/``ancestors``/``openings`` 一条是几百个科目 × 几十个期间的
    # 小字典，量级在几十 KB；而 ``moves`` 的一条是发生额聚合 ——
    # 整本账口径下压测规模（317 末级 × 24 期间 = 7,608 组）约 2.7 MB。
    #
    # **2026-11 按期分键之后，一条不再是「整本账」，而是「一期」。**
    # 生产账套 30（60 期 / 36,447 条分录）的整本聚合一次 51.5 ms，
    # 单期只要 6.3 ms，结果行数也按期间比例摊薄（~0.15 MB/条）。
    # 60 期就是一本账，所以上界要装得下**至少一整本** —— 原来 4 条
    # 装不下一本账的任何一期，改一张凭证就整本重来。
    #
    # 64 条 ≈ 9 MB/worker（与旧上界 4 × 2.7 MB ≈ 11 MB 同量级），
    # 够放一整本 60 期 + 几条明细账的窄范围键。
    #
    # **2026-11-12：64 → 96**。生产实测最大账套是 **84 期**
    # （``select book_id, count(*) from period group by 1``：book_id 11 与 12
    # 各 84 期，25 是 72 期）—— 上界 64 **连一本账都装不下**，翻到后面的期
    # 就把前面的挤掉，点「上一期」整期重算（单期约 6.3 ms）。
    # 96 = 84 期 + 12 条余量。
    # 内存账（2026-11-12 按生产数据实测重算）：一条平均 353 格、最多的 443 格，
    # 每格约 433 B → 平均 **0.15 MB**、最坏 0.19 MB。96 条 ≈ **14.4 MB/worker**
    # （最坏 18.4 MB），4 个 worker 合计 ≈ 58 MB（原来 64 条 ≈ 39 MB，多 19 MB；
    # API 的 MemoryMax 是 1536M，实测 MemoryCurrent 612 MiB，余量够）。
    #
    # 想要更多缓存位就调这个数，但先看 ``app/ledger/cache.py`` 里
    # 「边界：必须有上界」那一节：**上界是硬约束**。
    ledger_cache_moves_maxsize: int = 1024
    # TTL 只是让长期没人访问的键早点让位。它**不承担**过期语义。
    #
    # **2026-11-12：60 → 3600**。60 秒漏掉的是「隔一会儿回来接着看」那批：
    # 同一账套内相邻请求的中位间隔只有 **2–5 秒**，突发里 60 秒**是能命中的**；
    # 但间隔 >60 秒的占 **6.2%–19.0%**（按账套不同），那些请求现在必然全量重算
    # （整本 51.5 ms）。3600 覆盖一次工作会话的停顿。
    #
    # **抬高它不影响正确性**：正确性由缓存键里的版本号保证
    # （``book.data_version`` / ``openings_version`` /
    # ``period_data_version.data_version``，见 ``app/ledger/cache.py``），
    # 版本号只增不减，改了数据键就变了，**旧键永远不会被读到**。
    # TTL 只决定「一条没人访问的键多久让位」。
    #
    # 内存不涨：上界（maxsize）是硬约束，TTL 再长也只是让已占的位置活久一点。
    ledger_cache_ttl_seconds: float = 3600.0

    jwt_secret: str = DEFAULT_JWT_SECRET
    jwt_algorithm: str = "HS256"
    # 结转凭证签名密钥 —— **与 JWT_SECRET 解耦**（审查 F04）。
    #
    # 结转凭证 remark 尾部的签名 = HMAC(这把密钥, 账套 + 凭证 id + 前一张
    # 结转凭证 id)。以前它直接由 JWT_SECRET 派生：按安全规范轮换一次
    # JWT_SECRET，库里所有存量结转凭证全部验签失败，「重新结转损益 /
    # 年度结转重跑」一律报「来源不明的结转凭证」，只能逐本逐月反结账、
    # 手工删旧凭证。
    #
    # **留空的默认行为与旧版完全一致**（仍从 JWT_SECRET 派生），升级不需要
    # 任何动作。要轮换 JWT_SECRET 时，先把它的**当前值**原样写到这里：
    # 派生算法逐字相同，存量签名立刻继续有效，此后 JWT_SECRET 怎么换都
    # 不再影响结转。
    #
    # 轮换本项时，把旧值放进 CARRY_FORWARD_SIGNATURE_PREVIOUS_SECRET；
    # 等各期重新结转（新凭证会用当前密钥重签）后再清掉旧值。
    # 这两项都是秘密，不输出到日志、接口或错误信息里。
    carry_forward_signature_secret: str = ""
    carry_forward_signature_previous_secret: str = ""
    # 签发方标识（审查 M-11）。
    #
    # **为什么要有它。** JWT 载荷里没有 ``iss`` 时，一份**为别的服务**签发的
    # 令牌也能被本服务接受 —— 只要 ``sub`` 指向某个存在的用户。跨系统复用
    # 同一个 ``JWT_SECRET`` 的场景（很常见：同一套密钥签多个服务）就会变成
    # 一条越权路径。带上 ``iss`` 并在解码时校验，这条路径就断了。
    jwt_issuer: str = "cwq-api"
    # 登录令牌的有效期上限（分钟）。**0 = 永不过期**（本项目默认）。
    #
    # **产品决定：登录状态不设时间上限。** 用户要的是「登录之后别老是被
    # 踢下线」，而不是「把 12 小时改成 30 天」—— 后者只是把同一个问题
    # 推迟一个月。于是令牌**不带 ``exp``**（载荷里压根没有到期时间），
    # 它的终点只有三个：用户主动登出、改口令 / 停用账号、密钥轮换。
    #
    # **代价与补偿**（永不过期的安全阀只有吊销，所以这三样必须齐备）：
    #   1. **登出即吊销**（单枚，按 ``jti``）—— 见 ``app/api/auth.py::logout``
    #      与 ``app/core/deps.py::get_current_user``；
    #   2. **改口令 / 停用立刻作废该账号全部令牌**（``token_version``）——
    #      这是「口令泄露 → 重置口令」这条最常用处置真正生效的地方；
    #   3. **管理员高危动作仍要近期二次验证**（``mfa_at`` + 宽限期）——
    #      这一条与令牌存活多久无关，它管的是「这一次操作是不是刚验过的你」。
    #
    # **留一个正数的意义**：把时限收回来只需要改这一个值，不用改代码。
    # 它同时也让「限时」这条路径仍然可测（见
    # ``tests/test_login_session_persistence.py``）。
    access_token_minutes: int = 0
    # 管理员令牌有效期上限。**0 = 与全局一致**（全局为 0 时即永不过期）。
    #
    # 取「与 access_token_minutes 的较小者」而不是直接生效 ——
    # 有人把全局配成 30 分钟时，不该被管理员上限反而拉长。
    # 审计 P3-04 曾建议「按角色区分、令更短」：这条建议**默认不启用**
    # （两个值都是 0），但**旋钮留着** —— 想收紧时把它设成正数即可，
    # 不必再改一次代码。
    admin_token_minutes: int = 0

    # 登录失败锁定（审计 P3-04 建议 4）。
    #
    # 阈值从 5 收到 3、首次锁定从 15 分钟收到 10 分钟：口径是「连续失败三次
    # 就锁 10 分钟」，之后按锁定轮次递增（见 login_lock_max_minutes 的注释）。
    #
    # 阈值收到 3 的代价要说清楚：**正常用户输错三次就会被挡 10 分钟**。
    # 这是有意的取舍 —— 3 次连错已经不像手滑了，而登录失败每多一次就多给
    # 攻击者一次口令试探。管理员可以在后台提前解除锁定（不需要等满），
    # 这条旁路就是为这个代价准备的。
    login_max_failures: int = 3
    # 第一次锁定的时长（分钟）。之后每多锁一轮翻一档：10 → 20 → 30 …
    login_lock_minutes: int = 10
    # 锁定时长的上限（分钟）。1440 = 一天。
    #
    # **为什么要有上限**：递进没有上限就是「永久锁定」—— 攻击者只要持续触发
    # 锁定，就能让一个账号再也登不进去，而没有人能证明是谁干的。上限让它
    # 停在「很久但有限」，管理员始终有介入的窗口。
    login_lock_max_minutes: int = 1440

    # ------------------------------------------------ 管理员二次验证（邮箱链接）
    #
    # 审查报告 P0-1：「管理员账号无任何二次验证」。本项目**没有**引入
    # TOTP/IdP，而是复用已有的 SMTP 通知通道做「邮箱链接式」二次验证：
    # 管理员口令验过之后，系统往**通知邮箱**（notify_recipients）发一封
    # 带一次性链接的邮件，点链接即完成登录。
    #
    # **为什么是邮箱链接而不是 TOTP：**
    #   1) 本项目已经有一套跑通的 SMTP 通道（notify/mailer.py，纯标准库），
    #      二次验证复用它等于零新增依赖、零新增运维面；
    #   2) TOTP 要密钥保管、恢复码、时钟漂移容差、装机引导 —— 那是另一个产品。
    #
    # **默认关闭（False）。** 这不是「没做完」，是刻意的：
    # 强制开二次验证的**第一前提**是「通知邮箱通道已经配好且发得出信」。
    # 默认开着而 SMTP 没配，等于把所有管理员一次性锁在门外 —— 那是把一个
    # 安全能力变成一次可用性事故。要开它，先在界面上把 SMTP 与收件人配好，
    # 再把开关打开（可放在 sys_setting 里，管理员自己就能改，不必重启）。
    admin_mfa_enabled: bool = False

    # 高危动作的「近期重新认证」窗口（分钟）。
    #
    # 管理员验过二次因子之后，这个窗口内做高危动作（改他人口令 / 装插件 /
    # 读 OSS 凭据 / 轮换调度密钥 / 删用户）不再重复要求走邮箱；
    # 超过窗口则要求重新走一次邮件验证。
    #
    # 5 分钟的取法：一次「连着改两个配置」的操作不该被邮件打断两次，
    # 而 5 分钟也短到「离开工位去倒了杯水回来」就必然过期。
    admin_mfa_grace_minutes: int = 5

    # 二次验证链接的有效期（秒）。
    #
    # **短，是这里最重要的一条。** 邮件链接的强度完全取决于「从发出到点开」
    # 这段时间里链接会不会被别人先看到 —— 收件箱在公司的邮件网关里、
    # 可能被备份、被 IT 留档、被手机锁屏预览。链接活得越久，被旁路点开的
    # 概率越高。10 分钟足够管理员从收件箱点开一次，又短到「过了一夜的邮件」
    # 彻底作废。
    admin_mfa_ttl_seconds: int = 600

    # 「重新发送验证邮件」的最短间隔（秒）。
    #
    # 没有它，一次误点「登录」就能把收件箱刷满几十封信 —— 而收件箱是**通知
    # 通道本身**，把它刷爆等于把告警通道一起刷爆了。
    admin_mfa_resend_interval_seconds: int = 60

    # 应急旁路：允许「一次性口令」直接完成二次验证（不经邮箱）。
    #
    # **为什么需要它**：邮箱通道会坏（SMTP 挂了、域名被 SPF 拒了、邮件进了
    # 垃圾箱），而它一旦坏掉，管理员就再也登不进系统了 —— 那是一个**只能靠
    # ssh 上服务器跑脚本**才能解除的死锁。这个口令由运维在服务器上生成，
    # 用一次即废。
    #
    # 它**不是**默认开启的开关，而是一个**值**：留空 = 没有应急口令；
    # 运维在服务器上 `export ADMIN_MFA_EMERGENCY_CODE=...` 起进程时注入。
    # 从不写进数据库、从不写进接口响应、只活在进程环境里。
    admin_mfa_emergency_code: str = ""

    # 二次验证链接的站点前缀（例如 ``https://acct.example.com``）。
    #
    # **为什么要有它，而不是用请求里的 Host 头**：Host 头是**客户端给的**。
    # 拿它拼邮件里的链接，等于让攻击者能把自己控制的域名写进那封信 ——
    # 收件人点开就是跳到攻击者的站点（钓鱼链接的经典做法），而信还是**系统
    # 自己发的**、域名还显示得很正规。
    #
    # 留空时的退路：用**请求的 base_url**，并在日志里留一条警告 ——
    # 生产环境必须显式配置，否则多域名部署时链接可能指向内网地址。
    admin_mfa_link_base: str = ""

    # ------------------------------------------------ IP 维度软节流（审计 P2-11 的另一半）
    #
    # 上面的账号锁定只防「盯死一个账号」。轮换用户名就能把同一个攻击源摊到
    # 上万个账号上：每次只锁一个，锁定几乎不生效，而审计里留下的是成千上万条
    # 互不相干的 LOGIN_FAILURE，事后看不出「这些来自同一个源」。
    # 下面这一组补的是**按来源聚合**的判断。
    #
    # **为什么默认是软节流（429 + 递增延迟 + 留痕），而不是「IP 锁死」。**
    # 办公网、家庭宽带、大客户出口、运营商 NAT 后面可能是几百上千人共用一个
    # IP。按 IP 硬锁等于把这几百人一起关在门外 —— 把防护变成了故障。
    # 更糟的是它**可被主动触发**：拿到一个属于己方公司的 IP，从公司网络里反复
    # 失败几次，这个 IP 在锁定期内对全公司不可用。也就是说硬锁不是「防住攻击者」，
    # 而是「把攻击者手里的武器换成 DoS 放大器」。
    # 所以：超阈值只回 429，**不锁账号、不锁 IP**；账号锁定的原有语义一字未动。
    #
    # 阈值刻意取得比账号阈值（3）高一个数量级：账号锁定针对的是「有人在打这个
    # 账号」，而共享出口 IP 上几十个人在月结时输错口令是**正常业务噪声**。
    # 宁可让攻击者多试几次（每次仍要付 PBKDF2 的 20ms），也不能把一整个办公室
    # 挡在门外 —— 这是这条参数唯一的取舍方向。
    login_ip_throttle_enabled: bool = True
    login_ip_max_failures: int = 30
    # 滑动窗口长度（秒）。与 login_lock_minutes 的默认 10 分钟对齐，
    # 两个旋钮读起来是同一件事。
    login_ip_window_seconds: int = 900

    # 递增延迟：超阈值后每多失败一次多睡 step，上限 max。
    #
    # **默认上限只给到 1 秒，这是有意的。** 服务端 sleep 会占住一个 worker
    # 线程，而「占住 worker」正是上面刚否掉 DoS 放大器的同一种东西 ——
    # 软节流之所以不伤共享 IP，正是因为它不把请求挡在门外。更大的惩罚交给
    # **Retry-After 响应头**（随超阈值次数递增），由讲规矩的客户端自己去退避，
    # 代价不落在服务端资源上。
    login_ip_delay_step_ms: int = 200
    login_ip_delay_max_ms: int = 1000
    # Retry-After 的上限（秒）。与窗口同长：窗口一过就该重新给额度。
    login_ip_retry_after_max_seconds: int = 900

    # **默认关闭**，且下面两行注释比这个默认值更重要：
    #
    # 这是一个把「攻击者关在门外」和「无辜的人关在门外」绑成同一个动作的开关。
    # 它适合的场景是**登录页完全对外暴露、且出口 IP 一人一户**的部署；
    # 在 NAT 后面它是纯粹的可用性风险。仓库通篇的口径是 fail-closed，
    # 但 fail-closed 不等于「用一个可用性风险换一个安全风险」——
    # 这里两项都收益有限，所以默认站在不用它的那一侧，要用请显式开。
    login_ip_hard_lock: bool = False
    login_ip_hard_lock_minutes: int = 15

    # 节流状态行留多久后可以被清理（小时）。
    #
    # **必须有 TTL**：这张表是按 IP 一行、只增不减的，写入方是每一次登录失败。
    # 没有清理它就是一个只涨不落的表 —— 而 P2-23 批的正是那种「定义了却没人
    # 回收」的状态。ttl 取窗口的 9 倍（24h / 15min），保证「窗口内不删、
    # 窗口过后多久才回收」这两个语义都不会被清理动作抢跑。
    # 见 auth.py::purge_expired_login_ip_state（运维入口 + 登录路径上的顺带清理）。
    login_ip_state_ttl_hours: int = 24

    # 可信反向代理（逗号分隔的 IP 或 CIDR）。**默认空 = 一个都不信。**
    #
    # 取真实客户端 IP 通常要读 X-Forwarded-For / X-Real-IP，但**无条件信任
    # 这两个头等于把限流交给攻击者**：他每次请求换一个头就能换一个桶，
    # 于是 IP 维度限流对他是完全不存在的。fail-closed 的做法是：默认只认
    # TCP 对端（request.client.host），只有当对端落在这份白名单里才去读
    # 代理头。deploy/nginx/cwq.conf 已经透传这两个头，所以配了
    # TRUSTED_PROXIES=127.0.0.1 就能拿到真实 IP；**不配就退回到「按对端计」**，
    # 此时 nginx 后面的所有请求会共用 127.0.0.1 一个桶（见 validate_production_settings
    # 里的启动告警）。
    trusted_proxies: str = ""

    # 「``TRUSTED_PROXIES`` 为空」这一项要不要**只告警**（审查 §3.44）。
    #
    # **默认 false = 拒绝启动**（所以豁免要显式写 true）。
    #
    # 为什么这一项从「告警」升成了「阻断」：空白名单在反代后面是
    # **全站共用一个来源桶**，而那不是「节流软了一点」—— 实测一个
    # **未认证**的匿名请求发 30 次错误登录（``login_ip_max_failures=30``、
    # ``login_ip_window_seconds=900``），就能把**全公司**的登录锁死
    # 15 分钟，而且可以无限重复触发；同一机制下每一条登录审计的来源
    # IP 都退化成 127.0.0.1，事后追溯彻底失效。
    #
    # 一条启动告警拦不住它 —— 这条告警从功能上线起就在那儿，而
    # **照抄 ``.env.example``（``TRUSTED_PROXIES=`` 为空）的部署**
    # 正好落在这个形态上，没人读告警。
    #
    # **豁免口**：``TRUSTED_PROXIES_WARN_ONLY=true``。本机直连的部署
    # （不经过任何代理）确实不需要白名单，让它照常启动。
    trusted_proxies_warn_only: bool = False

    # 跨源白名单（逗号分隔的 origin）。**默认空 = 生产不开 CORS。**
    #
    # 什么时候需要它：**动静分离**之后，前端可能不在 API 的源站上 ——
    # 静态资源挂 CDN、页面也在 CDN、API 留在源站时，浏览器发出的请求就是
    # 跨源的，不开 CORS 的话**每一个请求都会失败**（不是某个接口坏，是
    # 全站都白屏，浏览器控制台报 CORS 错误）。
    #
    # 为什么默认空而不是默认 `*`：本系统全仓没有任何 Cookie 依赖（令牌走
    # Authorization 头 + 前端 localStorage），所以「同源」这个默认假设在
    # 同源部署下一直是成立的 —— 把白名单留空，等于「不改部署就不开 CORS」，
    # 也就不会因为多开一个中间件而凭空多出一轮预检请求。
    #
    # 写法：
    #   * 精确 origin：``https://cdn.example.com``（**不带结尾斜杠** —— 浏览器
    #     发的 Origin 头就没有结尾斜杠，带了永远匹配不上，而且不报错，
    #     表现是「配了白名单还是跨源失败」）；
    #   * 通配子域：``https://*.example.com``（``*`` 不跨 ``/``）；
    #   * ``*`` 本身：允许任意源。只建议在「API 本来就是公开的」时用；
    #     带了令牌的接口仍然拿不到数据（浏览器不会自动带 Authorization 头），
    #     但未鉴权的接口会变成公开可读。
    cors_allow_origins: str = ""

    # Excel 导入的容量上限（审计 P2-02）。
    #
    # Nginx 把单请求限在 50MB，那只挡住了「一个特别大的请求」，挡不住
    # 「很多个不算大但解压后很大」的请求 —— xlsx 本身就是个 zip，
    # 1MB 的文件完全可能解压成几百 MB 的 XML。原实现是
    # ``file.file.read()`` 无上限读进内存，解析器再把每一张凭证、每一条分录、
    # 每一条错误都累积进列表，最后整包塞进 ``import_batch.payload``。
    # 于是「上传」这一个动作就足以吃掉一个进程的内存，而暂存表会一直长。
    import_max_bytes: int = 20 * 1024 * 1024            # 上传文件的字节数
    # xlsx 是 zip：这两个上限防的是解压炸弹（几百 KB 的文件解压成几百 MB）。
    # 1) 按 zip 目录里的声明大小累加，不真正解压就能判断；
    # 2) 按实际解析出来的行数与凭证数兜底 —— 声明大小可以撒谎，行数不会。
    import_max_unzipped_bytes: int = 200 * 1024 * 1024
    import_max_rows: int = 20_000
    import_max_vouchers: int = 5_000
    # 未确认的暂存批次保留多久后自动清掉（确认/作废时 payload 当场清空，
    # 但人上传完忘了点确认的批次会一直在）。见 importer.purge_stale_batches。
    import_batch_ttl_days: int = 7

    # ------------------------------------------------ MCP 只读数据服务
    #
    # 给外部 AI agent（Claude Desktop / Cherry Studio / Dify / 自研 client）
    # 一个查询账套数据的入口。**只读**：工具集里不存在写工具，令牌自身也只有
    # 读语义（见 app/mcp/auth.py 与 app/mcp/tools/）。
    #
    # 默认**开**。MCP 服务在主应用内、只有只读工具、要令牌才能进 ——
    # 它的暴露面是「谁能拿到
    # 令牌」，而那件事由令牌生命周期与审计管着，不靠一个总开关兜底。
    # 要彻底关掉外部接入，把 MCP_ENABLED=false 配上，并把已签发的令牌吊销。
    mcp_enabled: bool = True

    # 轮换宽限期（天）。轮换时旧令牌进入宽限，**宽限期内仍然可用**，
    # 到期自动失效 —— 避免 agent 换 token 时断线。
    #
    # 取 7 天：够 agent 在客户端更新配置这段时间里平滑切过去，又不至于
    # 让「旧令牌已轮换」这件事长时间看不出来。
    mcp_token_rotate_grace_days: int = 7

    # 单页最大条数。**强制分页**是 MCP 面的硬规矩（所有列表型工具都要
    # 返回 total），这个值是 page_size 的上限。
    #
    # 取 200，与 ``api/vouchers.py`` 的页长上限对齐 —— 同一个数字，
    # 界面上的「一页 200 条」与 agent 一次能拿到的量是同一个量级。
    mcp_max_page_size: int = 200

    # 单次查询允许跨的月数上限。防的是 agent 一次把整本账拉走。
    # 取 60（5 年）：正常的「今年 vs 去年」对比跨 24 个月，宽裕。
    #
    # **口径（2026-10-23 整改时补写）**：本项**只约束跨期查询，不约束按年查询**。
    # 按年查询的窗口本来就 ≤12 个月（一个年度），**比 60 个月更严**，
    # 所以那条路径走不到这道闸、也不会被它误伤。
    mcp_max_range_months: int = 60

    # 一次跨账套查询最多带几个**附加**账套（``book_ids`` 的长度上限）。
    #
    # 为什么要有：跨账套是一次调用跑多本账的查询 —— 趋势与报表各按账套算
    # 一遍，账套越多，一次调用占用的连接与时间越长，返回体也越大。
    # 10 本已经覆盖「几家关联公司看同一张表」的实际用法；更多请拆成多次调用。
    mcp_max_cross_books: int = 10

    # 单用户每小时调用次数上限。
    # **为什么必须有它**：令牌永不过期 ⇒ 泄漏窗口是无限的。吊销是唯一
    # 的「事后」手段，而限流是唯一能压住「被拿去批量导出数据」这一形态的
    # **事前**手段。
    #
    # **取 6000（每分钟 100 次），2026-11-29 从 600 抬上来。** 抬的理由是
    # **数的不只是工具调用**：协议层往返（initialize / tools/list / ping）
    # 同样过鉴权中间件、同样计一次数，而审计表只记真正的工具调用。撞 600
    # 那次，全小时总请求约 600（审计里只有 403 次工具调用，差的 200 多次
    # 是协议往返）—— 正常用量被协议噪声顶穿了。
    mcp_max_calls_per_hour: int = 6000

    # **一个人最多同时持有几枚还能用的 MCP 密钥**（自助签发时判）。
    #
    # 令牌永不过期 ⇒ 「能铸出多少枚永久凭据」这件事必须有界。否则一枚
    # 被偷走的会话令牌能铸出无穷多枚永久读凭据，而审计里只留下一堆看不出
    # 所以然的记录 —— 事后连「这一枚是不是我铸的」都分不清。
    #
    # 取 5：一个用户接三个外部 agent 是常态（问答 agent / 报表 agent /
    # 自研脚本），留两个余量正好够「换密钥时新旧并存」。
    #
    # **宽限期内的那枚也算「还能用」** —— 它到期才失效，在那之前 agent
    # 照样能用它调接口（见 ``app/mcp/auth.py::active_token_count``）。
    #
    # **0 = 不限**。注意这是哨兵值：判据写的是「``limit`` 为 0 才跳过检查」，
    # 不是拿它去参与取最小值 —— 后者会把「这一档限时 N」整个吃掉。
    mcp_max_tokens_per_user: int = 5

    # 单次调用允许传入的**科目个数**上限（审查 H-03）。
    #
    # `subject_ids` 之前**没有任何长度闸** —— 于是调用方可以一次传
    # 整个账套的科目（真实账套常有 100~500 个）。闸门守的是**说不清意图的形状**，
    # 不是查询代价：多科目检索现在是一条 IN 查询（2026-11-18 起），
    # 父科目展开出来的叶子不受这条闸管。
    # 取 60，与关键词路径的 `MAX_SUBJECTS` 同一个口径。
    mcp_max_subjects: int = 60

    # 多科目**合并集**的总张数上限（审查 H-03）。
    #
    # `mcp_max_merge_vouchers` 之前是**每个科目**各 2000 张，不是总量闸；
    # 真正的总量闸在这里。
    #
    # **现在只约束透视（group_by）**：普通检索已是一条分页查询，不再合并；
    # 而透视必须把整批命中凭证拉回来才能算对合计，所以那道闸留在那里。
    mcp_max_merge_vouchers: int = 2000

    # 允许的 Host 头（逗号分隔）。MCP 传输层自带 DNS 重绑定防护，
    # 默认只认 127.0.0.1 —— 生产在 nginx 后面，Host 是公网域名，
    # 必须显式配进来，否则所有外部请求都被挡在防护层（表现为 421/400）。
    #
    # 支持 ``example.com`` 与 ``example.com:*`` 两种写法（后者带端口）。
    # **留空 = 关闭 DNS 重绑定防护**，只适合本机直连的部署。
    mcp_allowed_hosts: str = ""

    # 是否把「MCP 没配 Host 白名单」升级成**拒绝启动**（审查 L-03）。
    #
    # **现在是默认就拒绝**（只要 ``MCP_ENABLED=true``）—— 这一项保留下来
    # 是为了兼容既有配置：它原来的语义是「默认只告警，想要 fail-closed
    # 自己打开」，而审查 §4.3-2 认定那个默认值本身就是缺口
    # （``MCP_ENABLED`` 默认 true，于是「照抄 .env.example 的部署」
    # 正好落在「MCP 开着 + 白名单空」这个形态里，而启动闸门对它沉默）。
    #
    # 所以现在它**不再能关掉**这道闸门：把它设成 false 也不会让
    # 「MCP 开着 + 白名单空」通过启动校验。要豁免请用
    # ``MCP_ALLOWED_HOSTS_WARN_ONLY=true``（见下一个字段）。
    mcp_enforce_allowed_hosts: bool = False

    # 「MCP 开着但没配 Host 白名单」要不要**只告警**（审查 §4.3-2）。
    #
    # **默认 false = 拒绝启动**（所以豁免要显式写 true）。
    #
    # 本机直连的部署（只监听 127.0.0.1、不对外）确实不需要白名单 ——
    # 给它留这个口子。**但要显式写出来**，别让它成为默认。
    mcp_allowed_hosts_warn_only: bool = False

    # 是否记录 MCP 读取审计。默认开。
    #
    # 现有 HTTP 读接口一律不写审计，而外部 agent 批量拉取账套数据在现有
    # 审计体系里**完全不可见** —— 这是新增的可观测面。审计只记标识与结果
    # （谁、查了哪个账套、调了哪个工具、结果多少行、耗时），
    # **不记返回数据本体**。
    mcp_audit_reads: bool = True

    # 是否将 MCP 读取审计交由后台批处理线程异步落库（默认开；单测环境下自动退回同步写，
    # 保证审计查询用例即时可见）。异步批量提交可消除每次只读工具调用的同步 WAL fsync。
    mcp_audit_reads_async: bool = True

    # 单次工具调用的数据库语句超时（毫秒）。0 = 不设。
    #
    # agent 可能发出「跨 5 年 + 全科目 + 每页 200 条」这种把库跑满的请求；
    # 库层的 statement_timeout 让它在服务端就被掐掉，而不是把 worker 占住
    # 直到 nginx 超时。取 15000：正常的余额表/趋势查询在几百毫秒内完成，
    # 15000 留给冷缓存下的慢查询。
    mcp_statement_timeout_ms: int = 15000

    # 大结果的**短期文件链接**。单次出参超过 ``threshold_bytes`` 时，完整 JSON
    # 落到 ``mcp_artifact_dir``，返回体只留预览 + 一条链接。预览先按每组
    # ``preview_rows`` 行，再按**实际序列化字节**收敛（含嵌套分录）；固定字段
    # 本身就超阈值时会明确说明，不会假装已经放进预算。
    #
    # 为什么要有：一页 200 张凭证就有几百 KB JSON，这条响应要在一条 HTTP 流里
    # 完整走完 —— 客户端超时、网关掐连接、agent 解析到一半崩，agent 手里就
    # **什么都不剩**。把内联响应压到几十 KB，整条链路才稳；完整数据放在链接里。
    #
    # 链接里只有随机串与有效期，**不绑定登录**（它要能被浏览器直接打开），
    # 所以等同一次性口令：过期即删，别转发、别贴到公开地方。
    #
    # ``threshold_bytes`` 设 0 = 关掉这个功能（一律内联返回）。
    #
    # ``preview_rows`` 设 **0 = 一条都不内联，只给链接**（2026-11-20 定的）：
    # 明细一条不留，调用方只能打开 artifact.url 取数。设正整数才是「留前 N 条」。
    #
    # **阈值 24 KB（2026-12-09 从 64 KB 下调）。** 内联体整份进 agent 上下文：
    # 64 KB 的紧凑 JSON（字母数字约 3.5 字节/token、汉字 3 字节/token）约 2 万
    # token，一次结果就会撞客户端的工具输出上限告警（Claude Code 等）；24 KB
    # 约 8K token。超出的部分由预览 + ``read_artifact`` 分页续读，不丢数据。
    mcp_artifact_threshold_bytes: int = 24576
    mcp_artifact_preview_rows: int = 20
    mcp_artifact_ttl_seconds: int = 900
    mcp_artifact_dir: str = "data/mcp-artifacts"

    # ------------------------------------------------ MCP 受控写入（提案）
    #
    # **总开关，默认关。** 打开之后 MCP 侧才多出「提交修改提案 / 查询提案」
    # 两个只读之外的入口；而**执行仍然只属于用户本人的 Web 会话** ——
    # 令牌永远没有确认能力。关掉时新提案与待审确认一并拒绝（不是只藏工具）。
    #
    # 为什么默认关而不是像 ``mcp_enabled`` 那样默认开：这一面会让 AI 起草
    # **账务变更**。哪怕最终要人点确认，它也是一个全新的写路径 —— 新写路径
    # 默认关闭、显式灰度，是本仓一贯的分寸。
    mcp_write_proposals_enabled: bool = False

    # 第二阶段（账务变更动作）的功能开关。**默认关**，与首期开关分开：
    # 打开首期只代表「能提案新增/修改未记账凭证」，不会让既有令牌隐式获得
    # 删除凭证、科目维护、记账/反记账、整理、结转、结账/反结账的提案能力。
    #
    # **它也管「免身份验证的动作直接执行」那条路**（2026-11-14 用户口径）：
    # 免复核的动作由 AI 直接落库，不产出待审提案。关掉这个开关时，提案与
    # 直接执行**一并**拒绝 —— 否则会出现「关了提案功能，账却被改了」。
    mcp_accounting_proposals_enabled: bool = False

    # **紧急总开关。默认 False；置 True 时同时拒绝新提案与待审执行**
    # （包括首期凭证提案），不是只把工具藏起来。
    mcp_proposals_kill_switch: bool = False

    # 报表模板改动的功能开关（``modify_report``）。**默认关**，与提案开关
    # 分开：打开它只代表「能改报表模板」，不会顺带打开改账的提案入口。
    #
    # **为什么默认关**：这是 MCP 上第二条**直接改业务数据**、且**不需要二次
    # 审批**的写路径（第一条是免验证的账务动作；本条按用户 2026-11-19 定的
    # 口径：报表改动不需要二次审批）。
    # 报表模板就是「这张账怎么算账」的定义 —— 改错了，资产负债表会照常渲染，
    # 只是数字错了。新写路径默认关闭、显式灰度，是本仓一贯的分寸
    # （对照 ``mcp_write_proposals_enabled``）。
    #
    # **紧急总开关 ``mcp_proposals_kill_switch`` 也管这里**：那是一个
    # 「停掉 MCP 全部写入」的开关，只停提案不停报表改动，就不是总开关了。
    mcp_report_writes_enabled: bool = False

    # 共享卡「流水 ↔ 凭证」建立/撤销关联的功能开关
    # （``link_shared_card_vouchers`` / ``unlink_shared_card_vouchers``）。
    # **默认关**，与报表开关分开：打开它只代表「能建、能撤关联」，不会顺带打开
    # 改报表或改账的入口。
    #
    # 建/撤关联写删的都是**核对记录**（插件自己的表），不是凭证、不是账上的数。
    # 但它仍是 MCP 上直接写业务数据、且不需要二次审批的一条路径，沿用
    # 「新写路径默认关闭、显式灰度」。
    # 紧急总开关 ``mcp_proposals_kill_switch`` 同样管这里。
    mcp_sharedcard_writes_enabled: bool = False

    # 发票关联已有凭证（``manage_invoice_voucher_links``：把未入账发票关联到
    # 已存在的手工/导入凭证，或取消关联）的功能开关。**默认关**，与其它写开关
    # 分开：打开它只代表「能改发票与凭证的关联关系」，不会顺带打开改报表、
    # 改账或共享卡核对关联的入口。
    #
    # 关联写的是 ``invoice_record.voucher_id`` 与状态，不动凭证分录与金额；
    # 但关联后这张发票按已入账对待、不再参与发票生成凭证，仍是直接写业务数据、
    # 不需要二次审批的路径，沿用「新写路径默认关闭、显式灰度」。
    # 紧急总开关 ``mcp_proposals_kill_switch`` 同样管这里。
    mcp_invoice_writes_enabled: bool = False

    # tools/list 是否按当前写入开关隐藏未开启的写工具（默认开，减少无关写工具 Schema 体积；
    # 全局只读账号无论此开关如何，都会在 tools/list 中自动隐藏写工具）。
    mcp_hide_disabled_tools: bool = True

    # MCP 工具返回给 LLM 的文本格式：
    #   * "compact"（默认）：v3 面向 LLM 的紧凑结构化 JSON（顶层口径自包含 + 短键行数组 + 裸数字 + summary + 可执行 next）；
    #   * "json"：原始全量 Pydantic JSON 文本（用于排查或一键回滚）。
    mcp_response_format: str = "compact"

    # 紧凑模式下是否省略 MCP 回包里的 structuredContent（默认 True，面向纯 LLM 客户端
    # 进一步把 HTTP 传输体积减半，并让 artifact 阈值按紧凑文本字节数计；需兼容结构化客户端时设为 False）。
    mcp_compact_omit_structured: bool = True

    # 审核链接的**可信站点根地址**（如 ``https://cwq.example.com``）。
    #
    # 链接只由它 + ``/#/mcp-review/{id}?book_id={book_id}`` 拼出来，
    # **不接受模型传入的 URL，也不信任请求的 Host 头** —— 否则 agent 就能
    # 把一个伪造站点的链接塞给用户。必须是 HTTPS（本机 localhost 除外）。
    #
    # 留空 = 功能虽开着也无法生成链接：``create_proposal`` 会明确拒绝，
    # 而不是回一个空链接让人点。
    mcp_review_base_url: str = ""

    # 打印页里那些**可缓存静态资源**（发票原件图、打印字体）的对外基址。
    #
    # 留空 = 根相对路径（与页面同源）。生产设为 ``https://cdn.xins.live``，
    # 让这些内容走 CDN 边缘缓存 —— 它们都是**内容寻址**的（URL 里带内容摘要
    # 或资源版本号），同一个 URL 的字节永远不变，才敢 immutable 缓存一年。
    #
    # **为什么不复用前端的 ``CWQ_ASSET_BASE``**：那个管的是带哈希的 JS/CSS
    # （cdn vhost 的 ``/assets/`` 分支）；发票图与字体是后端自己拼的 URL，
    # 走另一组 nginx location。两者可以分别调整 —— 事实上现在就不同：
    # ``/assets/`` 因为 ESA 对 ``Vary: Accept-Encoding`` 的 BYPASS 仍留在同源。
    #
    # 只接受 origin（``http(s)://host[:port]``），**不带路径、不带结尾斜杠**。
    # 配成带路径的值会让拼出来的 URL 全部 404，而页面上只是少几张图，不报错。
    print_asset_base: str = ""

    # 发票原件与解析结果的本地留存目录。数据库只保存相对文件名，便于迁移部署。
    invoice_storage_dir: str = "data/invoices"
    # 银行对账单原件的本地留存目录。**与发票原件分开存** ——
    # 两者删改的频率、保留期、访问权限都不一样，混在一个目录里，
    # 「清空历史发票附件」这种操作会顺手把用户的银行原件也带走。
    statement_storage_dir: str = "data/statements"
    # 税务申报表原件的留存目录（内容寻址，见 app/taxdecl/storage.py）。
    # 与发票、对账单分开存：它的保留期跟着税务年度走，不该被「清空历史附件」带走。
    tax_storage_dir: str = "data/tax_returns"
    # 发票上传上限（审计 P2-12）。
    #
    # 原来是 100MB，而网关的 ``client_max_body_size`` 是 21m —— 两者矛盾，
    # 且**小的那个先生效**：21~100MB 的发票批次会先被 nginx 完整接收、
    # 写进临时文件，然后才被应用层拒掉。写死的那个 100MB 从来没真正生效过，
    # 只是让配置与 .env.example 的说明看起来比实际宽松。
    #
    # 这里改成与 import_max_bytes 同档（20MB），让**配置里的数字等于实际能传的**。
    # 注意这是零能力损失：100MB 本来就被 21m 的网关挡在门外。
    #
    # 要调大必须两边一起改（和 import_max_bytes 同一条规矩）：
    # 这里放开的同时把 deploy/nginx/cwq.conf 的 client_max_body_size 提上去。
    invoice_max_bytes: int = 20 * 1024 * 1024
    # 单次批量上传的**合计**体积上限与文件数上限。
    #
    # 批量上传是一次请求带多个文件，所以「每个文件 20MB」不等于「能传 20MB」：
    # 网关那条 client_max_body_size 限的是**整个请求体**，先于应用层生效。
    # 合计上限必须**小于**网关那条（这里 50MB 对网关的 52m），否则网关会先拒，
    # 配置里的数字就成了一句没人能兑现的话。
    #
    # 50MB 是按「一次传 300 张发票」倒推的：实测单张电子发票 PDF 约 150~300KB，
    # 300 张约 45~90MB，取 50MB 覆盖了绝大多数一（超出时让人分批，
    # 而不是把整个请求体塞进 1.6GB 的机器里）。
    #
    # 文件数上限同样按 300 张定：解析是按页同步跑的，没有这道闸，
    # 一次丢几千个文件进来就能占住一个 worker 线程几十分钟。
    invoice_max_total_bytes: int = 50 * 1024 * 1024
    invoice_max_files: int = 300

    # 单个 PDF 的**页数**上限（审查 M-09）。
    #
    # 字节闸挡不住"页数极多"的 PDF：一个 20MB 的文件可以塞进上万页，
    # 而解析侧是把整本 PDF 的每一页文本一次性读进内存的（invoice/text_parser.py）。
    # 字节在闸内、页数不在闸内 ⇒ 一个普通用户就能让解析阶段的 CPU/内存飙升。
    #
    # **它也是「一批能传多少张发票」真正的天花板**：多文件上传会先合并成
    # 一份 PDF 再解析（invoice/storage.py merge_pdfs），合并后的总页数要过
    # 这道闸。300 张发票至少 300 页 —— 留在 200 的话，文件数闸放到 300 也没用，
    # 第三百张照样被页数闸挡下来，还报一句「请分成几批上传」。
    # 所以给到 900：按每张发票最多 3 页（发票本身 + 销货清单 + 附件）留足余量。
    invoice_max_pdf_pages: int = 900

    # 一批发票解析出来的**总字符数**上限（审查 M-09）。
    # 页数闸管住了"多少页"，这一条管住"每页多少字"—— 扫描件转出来的文本层
    # 可以很短，但也可以是一页塞几十万字。
    invoice_max_text_chars: int = 2_000_000

    # OCR 服务返回体的**字节**上限（审查 M-09）。
    #
    # 之前是 `response.text` —— 整个响应体一次性读进内存。OCR 服务被诱导
    # 返回超大 JSONL 时，worker 的内存就跟着走。
    invoice_ocr_max_response_bytes: int = 20_000_000
    # 外部 PaddleOCR API。未同时配置 URL 和 token 时，发票功能仍可处理文本型 PDF，
    # 但不会尝试 OCR 兜底。
    invoice_ocr_api_url: str = "https://paddleocr.aistudio-app.com/api/v2/ocr/jobs"
    invoice_ocr_api_token: str = ""
    invoice_ocr_model: str = "PaddleOCR-VL-1.6"
    invoice_ocr_timeout_seconds: int = 600
    invoice_ocr_poll_seconds: float = 5.0
    invoice_ocr_optional_payload: str = (
        '{"useDocOrientationClassify":false,"useDocUnwarping":false,'
        '"useChartRecognition":false}'
    )

    # ---- 邮件通知：SMTP --------------------------------------------------
    #
    # 与 OSS / OCR 同一套约定：**库里优先，env 兜底**。正常的配置入口是
    # 「系统管理 → 邮件通知」页面，值存在 sys_setting 里，改完即生效。
    # env 的意义是容器首次启动时还没建过库 —— 那时界面上什么都填不了。
    #
    # 通知的用途是**主动发现**那些只落在审计表里、没人会去看的事：
    # 账号被锁定、定时任务失败、备份失败。审计表是证据通道，邮件是检测通道，
    # 两者职责分开（审计表不依赖外部组件，所以它不能被"发不出去"拖垮）。
    #
    # **smtp_password 是凭据**：与 OCR token / OSS AccessKey 同一个口径 ——
    # 只写不读，GET 只回「配没配」与末几位。
    smtp_host: str = ""
    smtp_port: int = 25
    smtp_username: str = ""
    smtp_password: str = ""
    # 发件人地址。不填时退回 smtp_username，再退回 "noreply@<主机名>"。
    smtp_from: str = ""
    # 465 = 隐式 TLS（SMTPS，直接握手就是加密）；587 = STARTTLS（先明文握手
    # 再升级）。**两者不要同时开**：开了隐式 TLS 之后 STARTTLS 命令会让服务端
    # 直接报错，而报错发生在最远的一次连接上，排查起来最费事。
    smtp_use_ssl: bool = False
    smtp_use_tls: bool = True
    # 单次发送的超时（秒）。发不出去必须**很快**地失败 —— 通知是旁路，
    # 不能让它把登录接口或定时任务拖住。
    smtp_timeout_seconds: int = 10
    # 收件邮箱，逗号分隔。留空则不发任何通知（配置不完整时静默跳过，
    # 而不是对着空列表反复重试）。
    notify_recipients: str = ""
    # 通知总开关。关掉之后界面与代码路径都还在，只是不再真的发信。
    notify_enabled: bool = True

    # ---- 邮件通知：限流 --------------------------------------------------
    #
    # 邮件通道是**未认证可达**的 —— 这是它和「操作日志」最本质的区别，
    # 也是它自带的一个攻击面：攻击者只要对一批账号各试三次错误口令，
    # 就能把管理员的邮箱灌满（IP 维度限流是软节流，只回 429，挡不住
    # 多 IP 并行）。
    #
    # 而被淹没的邮箱是告警通道**最坏的失效方式**：比"没收到"更糟 ——
    # "没收到"让人知道该去查，"淹没"让人以为没出事。
    #
    # 所以同一类告警在一个窗口内最多单独发 N 封。超出的不再发，但**计数
    # 留着** —— 下一封真能发出去时，正文里会补一句还有多少条被抑制。
    # 「不淹没」与「不静默丢」于是同时成立。
    #
    # 按**事件类型**分桶：锁定告警刷屏不该把「备份失败」一起压掉 ——
    # 后者恰恰是最该被看到的那一条。
    notify_rate_limit: int = 20
    # 限流窗口（秒）。默认 10 分钟：足够长到盖住一次集中爆发，又不至于
    # 让"真出事"被压太久。
    notify_rate_window_seconds: int = 600

    # ---- 数据安全：备份到阿里云 OSS ------------------------------------
    #
    # 这几项只是**兜底**：正常的配置入口是「系统管理 → 数据安全」页面，
    # 值存在 sys_setting 里，改完即生效（见 app/backup/config.py）。
    # env 存在的意义是容器首次启动时还没建过库 —— 那时界面上什么都填不了，
    # 总得有一条路先把凭据放进去。
    #
    # endpoint **必须写 https://**（2026-10-20 修）：原来这里写的是
    # 「写不写 https:// 都行（oss_client 归一化）」，而 oss_client 的归一化
    # **把 scheme 剥掉了** —— oss2 看到裸 host 就自己补 ``http://``。
    # 于是照着文档写 ``https://oss-cn-hangzhou.aliyuncs.com`` 的运维，
    # 实际拿到的是**明文过网**：备份制品正文（全账套凭证、金额、用户口令散列）
    # 明文，``Authorization`` 头里的 AccessKey ID 与请求签名也明文 ——
    # 捕获后可**重放**同一个 PUT，攻击者能覆盖/替换 OSS 上的备份对象。
    #
    # 现在 oss_client 保留 scheme（缺省 https），并拒绝显式的 ``http://``。
    # **要写区域**：oss-cn-hangzhou.aliyuncs.com 而不是裸的 xxx.oss.aliyuncs.com，
    # 后者会解析到内网地址。
    oss_endpoint: str = ""
    oss_access_key_id: str = ""
    oss_access_key_secret: str = ""
    oss_bucket: str = ""
    oss_prefix: str = "acct-backup"

    # 定时备份总开关。关掉之后界面与手动触发仍可用，只是不再有 systemd 定时跑。
    backup_enabled: bool = True

    # 备份制品的**客户端加密**已移除（2026-10-26）。
    #
    # 原来这里有 ``backup_encryption_key``（客户端 AES-256-GCM 密钥）与
    # ``backup_encryption_key_warn_only``（豁免开关），两者一起删掉了。
    #
    # **为什么删**：备份制品的静态加密改由 **OSS 服务端加密（SSE）** 承担 ——
    # 桶上开了默认加密规则（SSE-OSS / AES256），不带 SSE 头的普通上传同样被
    # 服务端加密。所以本项目在上传前再加密一遍，是同一件事做两遍，而且
    # 多出来的那一遍要自己管一把密钥（要单独存放、要能找回、丢了备份就废了）。
    #
    # **代价要说清楚**：SSE 保护的是**静态数据**（磁盘/介质层），
    # 它**不**保护「拿到桶读权限的人」—— 那种人照样能让 OSS 替他解密。
    # 客户端加密配一把**单独存放**的密钥时，那才是连 AK 泄露都不怕。
    # 这是运维侧显式选的取舍，不是本项目默认的姿态。
    #
    # 服务端加密的状态是**看得见的事实**（``app/backup/oss_client.py::
    # server_side_encryption``），不是靠配置承诺的。
    # 是否额外备份系统级数据（用户、授权、参数、全局基线模板）。
    backup_include_system: bool = True
    # 保留天数的天级/周级。月度恒为永久 —— 不做成可配，理由见
    # app/models/backup.py 的 KEEP_DAYS。
    backup_keep_daily_days: int = 30
    backup_keep_weekly_days: int = 365

    # 这里曾经有一个 ``default_timezone: str = "Asia/Shanghai"``，现在**没有**了
    # （审计 P2-23）。它定义了但全仓零引用，而三个真正需要时区的时源已经各自
    # 收敛到唯一的正确写法：
    #   * 写入侧一律 UTC aware（``importer.committed_at``、
    #     ``vouchers.posted_at`` 用 ``datetime.now(timezone.utc)``），
    #     列是 ``DateTime(timezone=True)``，psycopg 按会话 TimeZone 还原；
    #   * 服务端取「此刻」一律 ``func.now()``（``periods.py`` 原先的第三时源），
    #     时区由数据库会话决定，不经过 Python。
    #
    # **为什么删掉而不是接上**：留着一个看起来能配、实际什么都不做的配置项，
    # 比没有更危险 —— 运维设了 ``DEFAULT_TIMEZONE=UTC`` 会合理地相信行为变了，
    # 而什么都不会变；而真要「接上」，得让某段代码按它做时区换算，那是在已经
    # 统一成 UTC 的路径上重新引入一个换算点。
    #
    # 部署时区仍然由**进程/数据库会话**的 TZ 决定（docker-compose.yml 与
    # deploy/systemd 里的 TZ=Asia/Shanghai），这一层不归配置项管。

    # 运行环境。**默认 prod** —— 也就是「按最坏情况处理」。
    #
    # 原来的判定是「secret 以 dev- 开头 ⇒ dev」，而默认 secret 恰恰就是
    # dev-secret-change-me-before-deploy：于是默认值自己宣布自己是开发环境，
    # 校验永远跳过 —— 这正是审计说的「区分不等于阻断」的具体形态。
    # 反过来做：只有**显式**声明 APP_ENV=dev 才跳过校验。忘了配就启动
    # 失败并给出改法，这比默默带着默认密钥上线好。
    app_env: str = "prod"

    # 自助注册开关。默认**关闭**（审计 P3-04 第 2 条）：对外暴露时
    # 开放自助注册等于把系统变成任何人都能建号的公共资源，而记账系统
    # 的门槛应该是「管理员开号」。公司内部要开，显式置 true。
    registration_enabled: bool = False

    # ------------------------------------------------ 自助注册的节流
    #
    # 审查报告安全域 P2-2：「自助注册既是用户名枚举 oracle，又完全没有节流」。
    # 登录路径有 IP 节流、有「用户名不存在也走完一次 PBKDF2」的等量计算，
    # 而**注册路径一条都没有** —— 于是「注册一下试试」成了一条比登录更省事的
    # 枚举信道（登录要付 20ms 的 PBKDF2，注册不用）。
    #
    # 下面两个阈值给注册路径**单开一套**计数（与登录的桶分开，见
    # ``app/api/auth.py`` 的桶前缀），免得两种流量互相污染阈值。
    #
    # **IP 桶**管的是「这个来源在批量试」—— 枚举与批量建号都落在这里。
    # 取 60/10 分钟 = 每分钟 6 次：枚举一千个账号要三个多小时，够贵；
    # 而一个办公室在同一天里给新同事注册几十个号也不会被误伤。
    register_ip_max_attempts: int = 60
    # **用户名桶**管的是「这个用户名被反复试」—— 同一个用户名上的多次尝试，
    # 不管来自哪个 IP。取 3/10 分钟：正常用户不会在十分钟里把同一个
    # 用户名试三次以上。
    register_username_max_attempts: int = 3
    # 注册节流的窗口（秒）。与登录的窗口分开，因为两者的「正常频率」
    # 差着两个数量级。
    register_window_seconds: int = 600

    # 日志级别（审计 P3-14）。
    #
    # 以前根日志级别完全取决于进程外面怎么配（systemd / gunicorn / shell），
    # 于是「这个环境到底在打什么」是个要人去翻部署配置才能回答的问题，
    # 而默认在 root 上没有 handler 时 logging 只会 WARNING ——
    # 审计里点名的「护栏 4xx 零日志」（P2-24）就是这么来的。
    #
    # 默认 INFO：启动校验、生产配置校验、登录审计这些运维必须看得见的事
    # 在 INFO 及以上；SQL 回显、SQLAlchemy echo 那些调试内容一律不默认开。
    log_level: str = "INFO"
    # 处理耗时超过这个毫秒数就打一行 WARNING（2026-11-08）。
    #
    # **为什么需要它**：服务是 ``--no-access-log`` 起的，nginx 的 log_format
    # 里也没有 ``$request_time`` —— 一次 3 秒的请求和一次 30 毫秒的请求在
    # 日志里长得一模一样。「系统卡不卡」因此只能靠时间戳猜，而 2026-11-08
    # 那次「点保存卡十几秒」事后就是查不清的。
    #
    # 500ms 是「人开始觉得顿」的门槛，也远高于正常请求（账簿页最重的一次
    # 聚合实测 51.5ms）。**这不是全量访问日志** —— 全量会让日志平时没人看。
    # 设成 0 等于全量（不推荐）；设得很大等于关掉。
    slow_request_ms: int = 500

    @field_validator("log_level")
    @classmethod
    def _check_log_level(cls, v: str) -> str:
        """非法级别**拒绝启动**，不是静默回退到 INFO。

        静默回退看着更「宽容」，实际是把「我以为在打 DEBUG」这件事藏起来 ——
        排查时人只会去看代码，不会去看日志里少了什么。报错信息里列出合法取值，
        改法直接写在屏幕上。
        """
        v = (v or "").strip().upper()
        if v not in LOG_LEVELS:
            raise ValueError(
                f"LOG_LEVEL={v!r} 不是合法日志级别，可选：{'、'.join(LOG_LEVELS)}")
        return v

    @field_validator("print_asset_base")
    @classmethod
    def _check_print_asset_base(cls, v: str) -> str:
        """只接受 origin，且抹掉结尾斜杠 —— 路径由代码拼。

        带路径的值（``https://cdn.xins.live/static``）拼出来的图片 URL
        全部 404，而症状只是打印页上少几张图、日志里什么都没有。
        与其让人对着裂图猜，不如启动时就拒掉。
        """
        v = (v or "").strip().rstrip("/")
        if v and not re.fullmatch(r"https?://[^/]+", v):
            raise ValueError(
                f"PRINT_ASSET_BASE={v!r} 不是合法的 origin，"
                "要形如 https://cdn.xins.live（不带路径、不带结尾斜杠）")
        return v


# ---------------------------------------------------------------------------
# 逃生口清单 ↔ Settings 字段：必须一一对应
# ---------------------------------------------------------------------------
# 清单在 :mod:`app.core.escape_hatches`（那里还有部署侧的那几个）。
# 这里断言两个方向：
#
#   · 清单里的每个名字，Settings 里都要有对应字段（少一个 = 名字写错了）；
#   · Settings 里每个 ``*_warn_only`` 字段，都要在清单里（多一个 = **漏登记**）。
#
# 第二个方向才是要紧的：漏登记的开关**不会被部署闸门检查**
# （部署脚本按清单扫持久化配置），它就成了一道没人看得见的、永远开着的口子。
# 宁可起不来，也不要带着一个没登记的逃生口上线。
_settings_fields = set(Settings.model_fields)
for _hatch in APP_SIDE_ESCAPE_HATCHES:
    if _hatch.lower() not in _settings_fields:
        raise RuntimeError(f"逃生口清单里的 {_hatch} 在 Settings 里没有对应字段")
for _field in sorted(_settings_fields):
    if _field.endswith("_warn_only") and _field.upper() not in APP_SIDE_ESCAPE_HATCHES:
        raise RuntimeError(
            f"Settings 的 {_field} 是一个逃生口，但没有登记在 app/core/escape_hatches.py —— "
            "漏登记的开关不会被部署闸门检查"
        )


def _env_file_path() -> Path:
    """持久化配置文件的路径（与 ``Settings`` 读的是同一个）。

    ``SettingsConfigDict(env_file=".env")`` 是**相对 cwd** 的，
    所以这里也用相对路径解析 —— 两边必须指向同一个文件，
    否则会出现「应用读的是 A、闸门查的是 B」。
    """
    raw = Settings.model_config.get("env_file") or ".env"
    name = raw if isinstance(raw, str) else (raw[0] if raw else ".env")
    return Path(name)


def persistent_escape_hatches(env_file: Path | None = None) -> list[tuple[str, str]]:
    """读出**持久化配置文件**里开着的逃生口（名字, 值）。

    只看**文件**，不看进程环境：

    * 进程环境里的同名变量是**单次运行**的豁免 ——
      运维救急时 ``TRUSTED_PROXIES_WARN_ONLY=true .venv/bin/uvicorn ...``，
      那一次完了就没了；
    * 写进 ``.env`` 的是**这台机器的常态** —— 当时想的是「先这样」，
      留下来的是「永久放松」。

    后者才是要拦的：它让一道 fail-closed 的闸变成常态，而且**没有任何地方
    会提醒**（豁免本来就是设计成安静放行的）。

    解析规则与 pydantic-settings 够用即可：``KEY=value``，``#`` 之后是注释，
    引号包着也算；真值取 ``1/true/yes/on``（大小写不敏感）。
    """
    path = env_file or _env_file_path()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return []
    found: list[tuple[str, str]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        # 归一键名再比对（审查 F66）：pydantic-settings 认小写键，也认
        # dotenv 的 ``export KEY=value`` 写法 —— 只认全大写裸键时，这两种
        # 写法会让逃生口「打开了但闸门看不见」，既不阻断、也不列入 problems。
        key = re.sub(r"^export\s+", "", key.strip(), flags=re.IGNORECASE).strip().upper()
        if key not in APP_SIDE_ESCAPE_HATCHES:
            continue
        value = value.split("#", 1)[0].strip().strip("\"'").strip()
        if value.lower() in {"1", "true", "yes", "on"}:
            found.append((key, value))
    return found


def detect_env(settings: "Settings", env: str | None = None) -> str:
    """环境判定。健康检查与启动校验必须用**同一个**口径。

    显式 APP_ENV 说了算，没配就按 prod 处理 —— 理由见 ``app_env`` 字段
    的注释：判定「像不像开发环境」等于让配置自己给自己开免检，
    而默认配置恰好就长成开发环境的样子。
    """
    if env:
        return env
    return (getattr(settings, "app_env", "") or "prod").strip().lower() or "prod"


def _db_password(url: str) -> str:
    """从连接串里取出数据库口令。

    **必须做 URL 解码**（审查 L-08 的补漏）：连接串里的口令是
    **百分号编码**的，而"口令长度"这道闸量的是**真实口令**的长度 ——
    不解码的话，``%41%41%41%41%41%41``（6 个字符的真实口令）会被量成
    18 个字符，**轻松越过长度下限**。这不是理论漏洞：百分号编码是
    任何含特殊字符的口令都必须用的形式，而它恰好能把长度撑大三倍。
    """
    m = re.search(r"://[^:/@]*:([^@]*)@", url or "")
    if not m:
        return ""
    from urllib.parse import unquote

    return unquote(m.group(1))


def trusted_proxy_networks(raw: str | None = None) -> tuple:
    """把 ``TRUSTED_PROXIES`` 解析成 ip_network 元组；解析不了的项**跳过并告警**。

    返回空元组表示「一个代理都不信」，这是默认状态，也是刻意的：
    信任来源判定错了会让人**低估**暴露面（「我配了代理所以 IP 是真的」），
    而这条判断反过来用（拿它当限流的绕过手段）时，误信就是真的被绕过。

    跳过而不是抛异常：运维写错一个条目不该让服务起不来，那会造成「改完配置
    才发现系统登不进去」这种更糟的故障 —— 跳过只损失一条告警，且
    ``validate_production_settings`` 会在启动时把没解析出来的条目打出来。
    """
    import ipaddress

    if raw is None:
        raw = settings.trusted_proxies
    nets = []
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            log.warning("TRUSTED_PROXIES 里的 %r 不是合法 IP 或 CIDR，已忽略（不生效）", item)
            continue
        # P3：给网段加一条下限。``0.0.0.0/0`` 与 ``::/0`` 在这里是**语法合法**
        # 的，但它把「信任代理」变成了「信任所有人」——
        # 而这份白名单唯一的作用就是决定敢不敢读 X-Forwarded-For。
        # 读了就等于采信客户端能随便写的那个头，于是 ``_throttle_ip``
        # （登录失败的 IP 限流）被彻底绕过：换个头就能换一个限流桶。
        #
        # 与其让它「配了就生效」地废掉限流，不如在这里拒掉并说清楚原因。
        # 单条白名单本来就不该超过 /8 —— 代理在部署里就那么几个地址。
        if net.prefixlen < _MIN_PROXY_PREFIXLEN:
            log.error(
                "TRUSTED_PROXIES 里的 %r 覆盖了几乎整个地址空间（/%d），已忽略。"
                "信任这么宽的对端等于采信客户端伪造的 X-Forwarded-For，"
                "登录 IP 限流会因此失效。请写具体的代理地址。",
                item, net.prefixlen,
            )
            continue
        nets.append(net)
    return tuple(nets)


def is_trusted_proxy(host: str | None, raw: str | None = None) -> bool:
    """这个 TCP 对端是不是我们自己部署的反向代理。

    **只拿它做一件事**：决定「能不能读 X-Forwarded-For / X-Real-IP」。
    对端不在白名单里时一律读 socket 对端 —— 那才是攻击者唯一伪造不了的东西。
    """
    import ipaddress

    nets = trusted_proxy_networks(raw)
    if not nets or not host:
        return False
    try:
        addr = ipaddress.ip_address(host.strip())
    except ValueError:
        return False
    return any(addr in net for net in nets)


def cors_origin_list(raw: str | None = None) -> tuple[list[str], list[str]]:
    """把 ``CORS_ALLOW_ORIGINS`` 解析成 ``(精确 origin 列表, 正则列表)``。

    逗号分隔，两边空白都吃掉。**空 = 一个都不给**（调用方据此关闭 CORS）。

    写法：
      * ``https://cdn.example.com`` —— 精确匹配，进第一个列表；
      * ``https://*.example.com`` —— 通配子域，进第二个列表（转成正则）；
      * ``*`` —— 允许任意源。单独处理成精确列表里的 ``"*"``（Starlette 的
        CORSMiddleware 认这个值，会回 ``Access-Control-Allow-Origin: *``）。

    **结尾斜杠会被去掉**：浏览器的 ``Origin`` 头是 ``scheme://host[:port]``，
    **没有结尾斜杠**。白名单里写了 ``https://cdn.example.com/`` 就永远匹配
    不上，而且**不报错** —— 表现是「配了白名单还是跨源失败」，排查时极容易
    去看别处（后端路径？nginx？），所以这里直接抹平。

    不合法的条目（不是 http/https 开头）**丢掉并告警**，不静默放过 ——
    一个写错的 origin 条目等于没配，白名单因此短一截，却看不出来。
    """
    raw = settings.cors_allow_origins if raw is None else raw
    exact: list[str] = []
    patterns: list[str] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        if part == "*":
            exact.append("*")
            continue
        part = part.rstrip("/")
        if not part.startswith("http://") and not part.startswith("https://"):
            log.warning("CORS_ALLOW_ORIGINS 里的 %r 不是合法的 origin（要 http:// 或 https:// 开头），已忽略", part)
            continue
        if "*" in part:
            # ``*`` 不跨 ``/``：``https://*.example.com`` 不匹配
            # ``https://a.b.example.com``？—— 它**会**匹配（[^/]+ 可以含点）。
            # 这里刻意放宽到「任意子域层级」，因为 CDN 的自定义域名层级
            # 常常不受控；语义上等价于浏览器同源策略里的「同 eTLD+1」。
            patterns.append("^" + re.escape(part).replace(r"\*", "[^/]+") + "$")
        else:
            exact.append(part)
    return exact, patterns


def mcp_allowed_host_list(raw: str | None = None) -> list[str]:
    """把 ``MCP_ALLOWED_HOSTS`` 解析成传输层要的 Host 白名单。

    逗号分隔，两边空白都吃掉。**空 = 一个都不给**（调用方据此关闭
    DNS 重绑定防护）。

    支持两种写法：``example.com``（精确）与 ``example.com:*``（任意端口）。
    传输层的匹配规则是「先精确、再试带端口的前缀」，所以 ``example.com``
    不会匹配 ``example.com:8443`` —— 生产在 nginx 后面、带端口访问时
    要写 ``example.com:*``。
    """
    if raw is None:
        raw = settings.mcp_allowed_hosts
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def _oss_backup_configured(settings: "Settings") -> bool:
    """OSS 备份是不是**真的配上了**（按 env 层的四个参数判）。

    判据与 ``app/backup/config.py::require_ready`` 一致：Endpoint /
    AccessKey ID / AccessKey Secret / Bucket **四项齐全**才算配上。
    少了任何一项，备份管线根本走不到上传那一步 —— 那就没有「明文躺在
    对象存储上」这件事，也就不该拿这一项去卡启动。

    **不看 ``backup_enabled``**：那是**定时器**的开关（关掉之后界面与
    手动触发仍然可用），手动备份一样会把制品传到 OSS。所以判据是
    「OSS 配上了」，不是「定时器开着」。

    **看不到库里配的那一套**（界面上填的 OSS 参数）—— 启动期没有库
    连接，与 ``admin_mfa_enabled`` 是同一条限制。

    **库里的那一套由运行期兜底**（``app/backup/config.py::require_ready``）——
    它按**生效配置**判，所以界面上配 OSS 的那条路（产品自己指给运维的那条）
    同样过不了。两道闸覆盖两种来源，谁都绕不过去。
    """
    return all((getattr(settings, name, "") or "").strip() for name in (
        "oss_endpoint", "oss_access_key_id", "oss_access_key_secret", "oss_bucket"))


def validate_production_settings(settings: "Settings", env: str | None = None,
                                 env_file: Path | None = None) -> list[str]:
    """非 dev 环境下校验配置，不合格**拒绝启动**。

    返回通过项（写进启动日志，让运维能确认这次到底检了什么）。
    dev 环境直接放行 —— 拦掉开发机只会让人学会用绕过开关。

    一次报出全部问题，而不是让人一项项试错：配置错了就挨个猜着改，
    很容易干脆全用默认值上线。
    """
    actual = detect_env(settings, env)
    # 只有 dev/test 跳过。写成 ``== "dev"`` 的话，APP_ENV=test 会被当成
    # 生产环境拦停 —— 而测试用的 secret 本来就不该满足生产要求。
    if actual in ("dev", "test"):
        return [f"{actual} 环境，跳过生产配置校验"]

    problems: list[str] = []
    secret = settings.jwt_secret or ""

    # ---------------------------------------------------------------------------
    # 逃生口不得写进**持久化配置**
    # ---------------------------------------------------------------------------
    # 这一条与上面几条性质不同：上面几条判的是「配置对不对」，
    # 这一条判的是「**这张闸是不是被长期拆掉了**」。
    #
    # 逃生口（*_WARN_ONLY）的设计意图是「**这一次**先这样」——
    # 进程环境里给一次（``TRUSTED_PROXIES_WARN_ONLY=true .venv/bin/uvicorn ...``）
    # 是合规用法；写进 ``.env`` 则是把「临时放宽」变成「这台机器的常态」。
    #
    # 为什么必须拦：豁免本来就是**设计成安静放行**的（它只打一条告警，
    # 然后继续跑）。三个月前某次救急留下的一行，之后就再也没人想起它 ——
    # 而 IP 维度的登录节流、Host 白名单、备份加密**这三道闸**，
    # 在那之后就一直是关着的，而且**没有任何地方会提醒**。
    #
    # 正式配法都是有的（配好就不用豁免），所以这一条不是「制造困难」，
    # 是「别让一次救急变成永久降级」。
    for _hatch_name, _hatch_value in persistent_escape_hatches(env_file):
        _fix = APP_SIDE_ESCAPE_HATCH_FIXES.get(_hatch_name, "")
        problems.append(
            f"持久化配置（{env_file or _env_file_path()}）里开着逃生口 "
            f"{_hatch_name}={_hatch_value} —— 逃生口只允许对**单次运行**生效，"
            f"不允许写进配置文件：写进去它就从「临时放宽」变成了「永久降级」，"
            f"而且没有任何地方会提醒（豁免本来就是设计成安静放行的）。"
            + (f" 改法：{_fix}，然后把这行改回 false 或删掉。" if _fix else "")
            + " 确实只想临时放行，就用进程环境单次启动（不落盘）："
              f"{_hatch_name}=true .venv/bin/uvicorn ..."
        )

    if secret == DEFAULT_JWT_SECRET or secret.startswith("dev-"):
        problems.append(
            f"JWT_SECRET 仍是默认值（{DEFAULT_JWT_SECRET!r}）—— "
            "这个值公开在源码里，任何人都能伪造任意用户的 token")
    if len(secret.encode()) < MIN_SECRET_BYTES:
        problems.append(
            f"JWT_SECRET 只有 {len(secret.encode())} 字节，少于 {MIN_SECRET_BYTES} 字节 —— "
            "HS256 是对称签名，密钥短到这个程度，伪造 token 的成本可以忽略")
    if secret.strip().lower() in WEAK_SECRETS:
        problems.append(f"JWT_SECRET 是常见占位符 {secret.strip()!r}，等于没设")

    # P2-11：密钥查够了，算法这一项不能是唯一的例外。
    # ``none`` 与任何非 HMAC 的算法名都要在这里拦下 —— 理由见 ALLOWED_JWT_ALGORITHMS。
    if settings.jwt_algorithm not in ALLOWED_JWT_ALGORITHMS:
        problems.append(
            f"JWT_ALGORITHM={settings.jwt_algorithm!r} 不在白名单里 "
            f"（{'、'.join(ALLOWED_JWT_ALGORITHMS)}）—— "
            "改成 none 或非 HMAC 算法等于关掉签名校验")

    if _db_password(settings.database_url) == DEFAULT_DB_PASSWORD:
        problems.append(
            f"数据库密码仍是默认值（{DEFAULT_DB_PASSWORD!r}）—— "
            "同样公开在源码里")
    elif len(_db_password(settings.database_url)) < 16:
        # 审查 L-08。**默认值那条已经拦了**，这一条管的是"换了个新的，
        # 但换成了另一个弱口令" —— 而数据库口令就在连接串里，
        # 弱口令等于把整库交出去。
        #
        # **为什么下限是 16 而不是更长**：这一条要拦的是"随手敲的弱口令"，
        # 16 字符已经排除了绝大多数人类可记忆的短口令；再长就变成
        # "必须用密码管理器"，那是运维纪律问题，不该由启动闸门代劳。
        problems.append(
            f"数据库密码只有 {len(_db_password(settings.database_url))} 个字符，"
            "少于 16 —— 数据库口令就在连接串里，弱口令等于把整库交出去。"
            "请改成长随机串（例如 openssl rand -base64 24）。")

    # ---------------------------------------------------------------------------
    # 管理员邮箱 MFA 的验证链接基址（审查 H-01）
    #
    # **为什么这一条是 fail-closed 而不是告警。**
    #
    # 验证链接的落点由 ``ADMIN_MFA_LINK_BASE`` 决定；留空时宿主会退回
    # ``request.base_url`` —— 而那是**客户端给的 Host 头**。于是：
    # 攻击者拿到管理员口令后，带 ``Host: evil.example`` 登录一次，系统就会
    # 向管理员邮箱发出一封**域名正规、系统自己发出**的邮件，但链接指向
    # 攻击者的域名。管理员点开 → 令牌落到对方服务器 → 对方换到管理员访问令牌。
    #
    # 也就是说：**二次验证不但没挡住，反而成了投递通道**。
    # 这是"一次配置缺失 = 一条完整的管理员接管链"，与 JWT 密钥同一档，
    # 所以进 problems（拒绝启动），而不是 warning。
    #
    # **为什么只在 MFA 开着时才要求**：MFA 默认关着（``admin_mfa_enabled``
    # 默认 False），关着的时候这个键配不配都没有意义 —— 为一个没开的
    # 功能拒绝启动，是拿可用性换一个不存在的风险。
    #
    # 注意这里只能看到 **env** 的开关；MFA 运行时可以在界面上打开
    # （存在 ``sys_setting`` 里）。那种情况下启动期查不到，但运行期
    # ``app.notify.mfa.link_base`` 仍会拒绝发信（不配就不发），两道都在。
    if settings.admin_mfa_enabled:
        link_base = (settings.admin_mfa_link_base or "").strip()
        if not link_base:
            problems.append(
                "ADMIN_MFA_ENABLED=true 但 ADMIN_MFA_LINK_BASE 为空 —— "
                "验证邮件里的链接会退回到请求的 Host 头（客户端可控），"
                "攻击者可以借此把二次验证变成钓鱼投递通道。"
                "请显式配置站点地址，例如 ADMIN_MFA_LINK_BASE=https://acct.example.com")
        elif not link_base.lower().startswith("https://"):
            problems.append(
                f"ADMIN_MFA_LINK_BASE={link_base!r} 不是 https:// 开头 —— "
                "验证链接走明文 HTTP 的话，令牌会经由链路被截获。"
                "请改成 https:// 开头的完整站点地址。")

    # P3-14：级别配置对了不代表级别**安全**。生产开 DEBUG 时，
    # DB_ECHO 一旦也开着，SQLAlchemy 会把带绑定参数的 SQL 全打进日志 ——
    # 也就是把全公司的凭证金额复制进日志系统，而日志通常比数据库备份还多人能读。
    if settings.log_level in PROD_FORBIDDEN_LOG_LEVELS:
        problems.append(
            f"LOG_LEVEL={settings.log_level} 不允许用于生产环境 —— "
            "调试级内容（若同时 DB_ECHO=true，还包括全量 SQL 与账套数据）"
            "不该进生产日志。排查请临时开，看完就改回来。")

    # 上面那条只挡住了「DEBUG + DB_ECHO」这一个组合。**DB_ECHO 自己就该拦。**
    # 它不需要 DEBUG 级别照样生效：echo 是交给 SQLAlchemy engine 的，
    # 与 Python 的日志级别是两套机制。所以 LOG_LEVEL=INFO + DB_ECHO=true
    # 能从上一条下面完整走过去 —— 校验通过、正常启动，然后安静地把
    # 全公司每一张凭证的金额写进日志文件，而没有任何一行警告。
    #
    # 这正是「级别配对了不代表内容安全」的另一半：上一条管的是日志级别，
    # 这一条管的是引擎开关，两个都得单独看。
    if settings.db_echo:
        problems.append(
            "DB_ECHO=true 不允许用于生产环境 —— 它会把带绑定参数的 SQL 全量"
            "写进日志，也就是把全公司的凭证金额复制进日志系统"
            "（日志通常比数据库备份还多人能读）。"
            "排查请临时开，看完就改回来。")

    # ---------------------------------------------------------------------------
    # MCP 的 Host 白名单（审查 L-03 / §4.3-2）
    #
    # **口径变了：从「默认只告警」改成「MCP 开着就必须配」。**
    #
    # 原来的理由是「``.env.example`` 里 ``MCP_ALLOWED_HOSTS=`` 是空的，
    # 而 ``MCP_ENABLED=true``，默认就拦的话照抄示例的部署会直接起不来」。
    # 审查 §4.3-2 认定这个默认本身就是缺口：**MCP 端点默认开着**
    # （``mcp_enabled=True``），于是「照抄示例」正好落在
    # 「MCP 开着 + 白名单空」这个形态里 —— 而启动闸门对它是**完全沉默**的
    # （既不拦，也不进 ``checks``，因为 ``MCP_ENFORCE_ALLOWED_HOSTS``
    # 默认 false，而它只在那条开关**显式打开**时才拦）。
    #
    # 这一项的风险（DNS 重绑定）本身有令牌兜着（端点要 Authorization 头，
    # 浏览器侧的简单请求带不上；生产又没有 CORS 中间件），所以它不是一个
    # 敞开的门 —— 但**「这一层没开」这件事必须在启动时显形**，而不是
    # 藏在某个默认关闭的开关后面。
    #
    # **豁免口**：``MCP_ALLOWED_HOSTS_WARN_ONLY=true``。本机直连的部署
    # （只监听 127.0.0.1、不对外）确实不需要白名单。
    # ---------------------------------------------------------------------------
    if settings.mcp_enabled and not mcp_allowed_host_list(settings.mcp_allowed_hosts):
        if settings.mcp_allowed_hosts_warn_only:
            log.warning(
                "MCP_ALLOWED_HOSTS 为空：MCP 端点的 DNS 重绑定防护未开启"
                "（传输层不校验 Host 头）。已按 MCP_ALLOWED_HOSTS_WARN_ONLY=true"
                "放行 —— 请确认本服务确实只对本机/内网开放。")
        else:
            problems.append(
                "MCP_ENABLED=true 但 MCP_ALLOWED_HOSTS 为空 —— "
                "MCP 端点的 DNS 重绑定防护未开启（传输层不校验 Host 头）。"
                "请设 MCP_ALLOWED_HOSTS=你的域名。"
                "**两种写法都要给**（传输层的匹配规则是「精确命中，"
                "或 host 以『域名:』开头」）："
                "MCP_ALLOWED_HOSTS=acct.example.com,acct.example.com:* "
                "（前者管不带端口的 Host —— nginx 传的 $host 就是这种；"
                "后者管带端口的）。"
                "**只写 `acct.example.com:*` 是不够的**：它匹配不到不带端口的 "
                "Host，结果是「启动过去了，但每个 MCP 请求都被传输层挡成 421」。"
                "注意配错的表现是请求在传输层被挡下 400/421，不是 401；"
                "本机直连、不对外暴露的部署可以设 MCP_ALLOWED_HOSTS_WARN_ONLY=true "
                "显式豁免这一项。")

    # ---------------------------------------------------------------------------
    # 备份制品的加密：客户端那一层已移除（2026-10-26）
    #
    # 原来这里有一道闸：「配了 OSS 备份就必须配 BACKUP_ENCRYPTION_KEY」。
    # 它现在**不在了** —— 备份制品的静态加密改由 **OSS 服务端加密（SSE）**
    # 承担，客户端不再加密，也就没有「密钥为空」这个状态需要拦。
    #
    # **为什么启动期不再检查这件事**：它原来检查的是一个**配置项**
    # （密钥配没配），现在它对应的是一个**桶上的属性**（SSE 规则开没开）——
    # 后者要在启动期查，就得多一次出网调用，而启动期没有库连接、也不该
    # 因为 OSS 慢而把整个站点拖住。它改成**运行时可见的事实**：
    # 「测试连接」与每轮备份都会读一次桶的服务端加密状态并报出来
    # （``app/backup/oss_client.py::server_side_encryption``）。
    #
    # **谁该盯这件事**：运维。SSE 是桶上的开关，不在本项目的配置里；
    # 有人把它关掉，备份就静悄悄地变成「静态不加密」—— 那时应该在
    # 「测试连接」与备份日志里看得见，而不是靠一行注释。
    # ---------------------------------------------------------------------------

    # ---------------------------------------------------------------------------
    # 反向代理白名单（审查 §3.44）
    #
    # **这一项从「告警」升成了「阻断」**，理由与取舍写在
    # ``Settings.trusted_proxies_warn_only`` 的注释里。一句话版本：
    # 空白名单在反代后面是**全站共用一个来源桶**，实测一个**未认证**的
    # 匿名请求发 30 次错误登录就能把**全公司**的登录锁死 15 分钟，
    # 而且每条登录审计的来源 IP 都退化成 127.0.0.1。
    #
    # 告警拦不住它：这条告警从功能上线起就在那儿，而**照抄
    # ``.env.example``（``TRUSTED_PROXIES=`` 为空）的部署**正好落在这个
    # 形态上，没人读告警。
    #
    # **本机直连的部署**（不经过任何代理）确实不需要白名单 ——
    # 那是 ``TRUSTED_PROXIES_WARN_ONLY=true`` 的用途。
    # ---------------------------------------------------------------------------
    if not trusted_proxy_networks(settings.trusted_proxies):
        if settings.trusted_proxies_warn_only:
            log.warning(
                "TRUSTED_PROXIES 为空：IP 维度登录节流只按 TCP 对端计。"
                "若本服务在反向代理后面（nginx → 127.0.0.1:8000），"
                "所有用户会共用同一个来源地址 —— 未认证者 30 次失败登录就能"
                "把全公司的登录锁死 15 分钟，且登录审计里的来源 IP 全部退化成"
                "127.0.0.1。已按 TRUSTED_PROXIES_WARN_ONLY=true 放行。"
                "当前这套分桶形态随时可查：GET /api/system/login-protection。")
        else:
            problems.append(
                "TRUSTED_PROXIES 为空：IP 维度的登录节流退化成「全站一个桶」—— "
                "只按 TCP 对端计，于是反代（nginx → 127.0.0.1:8000）后面的"
                "所有请求共用一个来源地址。实测一个**未认证**的匿名请求发 30 次"
                "错误登录（login_ip_max_failures=30、login_ip_window_seconds=900）"
                "就能把**全公司**的登录锁死 15 分钟，且可无限重复触发；"
                "同一机制下每一条登录审计的来源 IP 都退化成 127.0.0.1，"
                "事后追溯彻底失效。"
                "请设 TRUSTED_PROXIES=你的反向代理地址（如 127.0.0.1）后重启；"
                "确实不经过任何代理的直连部署可设 TRUSTED_PROXIES_WARN_ONLY=true "
                "显式豁免这一项。")

    if problems:
        raise ValueError(
            "生产配置校验不通过，拒绝启动：\n  - "
            + "\n  - ".join(problems)
            + "\n  改法：生成一个随机长串 openssl rand -hex 32，"
              "写进部署环境的 JWT_SECRET；数据库密码一并换掉。"
              "若确实只想在开发环境跑，设 APP_ENV=dev。")

    checks = [
        f"JWT_SECRET 非默认值且 ≥{MIN_SECRET_BYTES} 字节",
        "数据库密码非默认值",
        f"日志级别 {settings.log_level}（生产不允许 DEBUG）",
    ]

    # **下面这两条都是「已经过了闸门」之后的补充说明。**
    #
    # 「TRUSTED_PROXIES 为空」与「MCP 白名单为空」这两个形态**已经**
    # 在上面处理过了：配齐了就不进这一段；没配齐时要么被**拒绝启动**
    # （默认），要么按 ``*_WARN_ONLY=true`` 显式豁免并在那里打了一条告警。
    # 所以这里只剩「配置是好的，但还有一条要提醒」的形态。
    if not trusted_proxy_networks(settings.trusted_proxies):
        # 走到这里 = 运维显式豁免了（TRUSTED_PROXIES_WARN_ONLY=true），
        # 告警已经在上面打过；这里只把它写进「已检查项」清单，让它在
        # 启动日志里显形。
        checks.append("TRUSTED_PROXIES 为空（已按 TRUSTED_PROXIES_WARN_ONLY=true "
                      "豁免；IP 维度节流按 TCP 对端分桶）")
    elif not settings.login_ip_throttle_enabled:
        log.warning(
            "LOGIN_IP_THROTTLE_ENABLED=false：IP 维度登录节流已关闭，"
            "轮换账号名的爆破将不受任何聚合限制（这是显式的 fail-open）。")

    # MCP 的 Host 白名单：配了就在「已检查项」里显形 —— 「这一层开着」
    # 与「这一层没开」同样值得出现在启动日志里。
    if settings.mcp_enabled:
        if mcp_allowed_host_list(settings.mcp_allowed_hosts):
            checks.append("MCP Host 白名单已配置（DNS 重绑定防护开启）")
        else:
            # 走到这里 = 运维显式豁免了（MCP_ALLOWED_HOSTS_WARN_ONLY=true），
            # 告警已经在上面打过。
            checks.append("MCP Host 白名单未配置（已按 MCP_ALLOWED_HOSTS_WARN_ONLY=true "
                          "豁免；DNS 重绑定防护未开启）")

    # 备份加密：客户端那一层已移除（2026-10-26），静态加密由 **OSS 服务端
    # 加密（SSE）** 承担。这件事要出现在启动日志的「已检查项」里 ——
    # 不是因为它是本项目配的（它不是），而是因为**「备份是密文」这句话
    # 必须有着落**：承诺与实现不一致比没有承诺更糟。
    #
    # 这里**不查**桶上的 SSE 状态：启动期没有库连接，也不该为了多一个
    # 状态而多一次出网调用、把整个站点的启动拖住。那个状态在「测试连接」
    # 与每轮备份里报出来（``app/backup/oss_client.py::server_side_encryption``）。
    if _oss_backup_configured(settings):
        checks.append("备份制品不在客户端加密（静态加密由 OSS 服务端加密承担；"
                      "桶上的 SSE 规则状态见「测试连接」与备份日志）")

    # CORS 白名单写成 ``*`` 时提醒一句。
    #
    # 为什么只是提醒而不是拦住：本系统的令牌走 Authorization 头 + 前端
    # localStorage，浏览器**不会自动带上**它 —— 所以 ``*`` 并不会让任何
    # 带令牌的接口变成「谁都能读」。真正会变公开的是**未鉴权**的接口
    # （健康检查、登录接口）。
    #
    # 但「配了 ``*``」这件事本身值得说一句：动态分离的正常形态是配**具体
    # 的 CDN 域名**，而 CDN 的自定义域名有时会有多个（换域名、灰度），
    # 于是有人会顺手写成 ``*`` —— 那就把「谁能读」这件事从「明确的一串」
    # 变成了「所有人」。这里只告警：拦下来会让「换 CDN 域名」这件事
    # 变成一次停机事故，而收益（挡住几个未鉴权接口）远小于那个代价。
    _cors_exact, _cors_patterns = cors_origin_list(settings.cors_allow_origins)
    if "*" in _cors_exact:
        log.warning(
            "CORS_ALLOW_ORIGINS 含 '*'：任意源都可以跨源读本系统的**未鉴权**接口"
            "（带令牌的接口仍读不到 —— 浏览器不会自动带 Authorization 头）。"
            "动静分离的常规配法是写具体的 CDN 域名，如 "
            "CORS_ALLOW_ORIGINS=https://cdn.example.com。")
        checks.append("CORS 白名单含 '*'（已告警；未鉴权接口对任意源可读）")

    log.info("生产配置校验通过：%s", "；".join(checks))
    return checks


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
