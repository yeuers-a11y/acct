"""数据库连接与会话。

连接池的四个容量参数（``pool_size`` / ``max_overflow`` / ``pool_timeout`` /
``pool_recycle``）全部来自 ``config.py``，那里的默认值逐字等于 SQLAlchemy
QueuePool 的默认值 —— 只有 ``pool_recycle`` 是新给的 300s，理由写在
config.py 对应字段的注释里。
"""
from collections.abc import Iterator
import os

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

#: 连接上固定的会话参数。
#:
#: **为什么收成一个函数，而不是两条 ``@event.listens_for(engine, ...)``。**
#: 迁移**不走应用的 engine** —— ``migrations/env.py`` 用
#: ``engine_from_config`` 另建一个（``poolclass=NullPool``），模块级的监听器
#: 挂不到它身上。于是迁移连接此前既没有 ``lock_timeout``，也没把会话时区钉成
#: UTC。而迁移恰恰是最需要锁上限的那一方：``db_init.sql`` 每次重放都要
#: ``ALTER TABLE entry`` 拿 ACCESS EXCLUSIVE，PostgreSQL 的锁队列又是 FIFO 的
#: —— 迁移在队首等多久，后面所有对 entry 的查询（连 SELECT 也要
#: AccessShareLock）就排多久。而发布的迁移跑在重启服务**之前**，旧进程还在
#: 服务线上请求。
#:
#: 参数含义分三条：
#:
#: * ``TimeZone`` —— ``timestamptz`` 取回来带什么 tzinfo 完全由会话时区决定，
#:   不钉的话生产机（``Asia/Shanghai``）读回的时间戳比库里存的晚 8 小时，
#:   任何「拿时间戳和 ``utcnow()`` 比」的地方都会静默算错（TTL 清理、逾期、
#:   是否已结账）。钉死之后账务口径与部署环境解耦。
#: * ``lock_timeout`` —— 没有上限的话，一次行锁冲突就能把请求挂到天荒地老：
#:   客户端早断了，服务端那个事务还占着连接与线程（2026-10-26 生产年度结转
#:   挂死就是这么来的，最后 ``systemctl stop`` 都停不下来）。
#:   15 秒：应用事务都在亚秒级，几十倍余量，又比回源的 30 秒短 —— 宁可快速
#:   失败也不留挂死请求。
#: * ``statement_timeout`` —— ``lock_timeout`` 只管「等锁」，一条自己不撞锁的
#:   慢查询此前没有任何上限。见 ``config.db_statement_timeout_ms`` 的注释。
#:
#: ``application_name`` 让 ``pg_stat_activity`` 能按进程归因 —— 连接槽打满时
#: 第一个要回答的问题是「这些连接是谁的」，没有它只能看到一堆空名字。
#:
#: **必须 commit。** PostgreSQL 的 ``SET`` 是**事务性**的：连接池归还连接时
#: 做的正是 ``rollback()``，不提交的话这三条设置会随第一次归还一起消失，
#: 表现为「每条连接只有第一次用是对的」、测试里时好时坏。
def bind_session_defaults(
    target: Engine,
    *,
    statement_timeout_ms: int,
    application_name: str,
) -> None:
    pragmas = (
        # set_config 而不是 ``SET``：``SET`` 是工具语句，不接受绑定参数，
        # application_name 里一旦有引号或分号就得拼字符串（注入面）。
        ("TimeZone", "UTC"),
        ("lock_timeout", "15s"),
        ("statement_timeout", str(int(statement_timeout_ms))),
        ("application_name", application_name),
        ("jit", "off"),
        ("work_mem", "16MB"),
    )

    @event.listens_for(target, "connect")
    def _apply(dbapi_conn, _record) -> None:  # noqa: ANN001
        sql = "SELECT " + ", ".join("set_config(%s, %s, false)" for _ in pragmas)
        params = tuple(v for pair in pragmas for v in pair)
        with dbapi_conn.cursor() as cur:
            cur.execute(sql, params)
        # 关键：SET 是事务性的，不提交就会随连接归还池时的 rollback 一起消失。
        dbapi_conn.commit()


engine = create_engine(
    settings.database_url,
    echo=settings.db_echo,
    pool_pre_ping=True,
    # 下面四个以前全走 QueuePool 默认值（全仓零配置），现在写下来、可配置。
    # 注意它们是**每个进程一套** —— 多 worker 时要按「进程数 ×」去算 PG 侧
    # 的 max_connections，理由见 config.py 里对应注释。
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_pool_max_overflow,
    pool_timeout=settings.db_pool_timeout,
    pool_recycle=settings.db_pool_recycle,
    future=True,
)

bind_session_defaults(
    engine,
    statement_timeout_ms=settings.db_statement_timeout_ms,
    application_name=f"cwq-api[{os.getpid()}]",
)


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


class Base(DeclarativeBase):
    pass


def begin_repeatable_read(db: Session) -> None:
    """把当前会话切到一个新的 REPEATABLE READ 只读快照。

    报表求值要跨科目、期初、分录和模板多次查询。默认 READ COMMITTED 下，
    并发记账可能在两次查询之间提交，一张表里于是混入两个时点的数。调用方
    必须先完成鉴权且没有待写对象；这里回滚已有只读事务，再让下一条查询
    开启带固定快照的事务。读事务在请求结束回滚连接时释放。
    """
    if db.new or db.dirty or db.deleted:
        raise RuntimeError("一致读快照只能在没有待写入对象时开启")
    db.rollback()
    db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
