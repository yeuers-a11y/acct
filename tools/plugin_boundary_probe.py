"""插件边界的固定成本探针（**只读**）。

要回答的问题：**把共享卡插件内化成宿主原生能力，能省多少时间？**

拆成两笔账：

* **能力层里的 SQL 时间** —— 内化之后这些查询**一笔都省不掉**
  （宿主能力函数本来就是宿主代码，插件要的数还是那些数）。
* **能力层里不是 SQL 的那部分** —— 每次调用各开一次 ``SessionLocal``
  （连接池取还）、各查一次账套授权、各走一遍插件的过滤 DSL 与序列化。
  这一部分**理论上**能靠「内化后重排调用」省掉，但省不省得掉取决于
  这些开销到底有多大。

探针的做法：给 ctx 上的每个能力套一层计时器，同时挂 SQLAlchemy 的
``before/after_cursor_execute``，把**每条 SQL 的耗时归到当时正在跑的那次
能力调用上**。于是每个能力有四个数：调用次数、总耗时、SQL 条数、SQL 耗时。
**总耗时 − SQL 耗时 = 这一层自己的开销**（会话、授权、DSL、序列化、Python）。

外加两个基线：

* 一次 ``SessionLocal()`` 开+关加一条 ``SELECT 1`` 的耗时 ——
  这是「每次能力调用各开一次会话」的固定成本；
* 每条 SQL 本身的分布 —— 慢的是**查询形状**还是**调用次数**。

用法（生产机）::

    python3 plugin_boundary_probe.py <插件digest目录> <card_id> <user_id>
"""
from __future__ import annotations

import collections
import os
import sys
import time

BACKEND_ROOT = os.environ.get("CWQ_BACKEND_ROOT", "/www/wwwroot/acct.xins.live/backend")
os.chdir(BACKEND_ROOT)
sys.path.insert(0, BACKEND_ROOT)
sys.dont_write_bytecode = True   # 不往线上 backend 的 app 树下留 __pycache__
# 复用性能探针里那套「装载插件 + 收集路由」的代码，不重写一遍。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.plugins import public_api  # noqa: E402
from app.core.db import SessionLocal, engine  # noqa: E402
from app.models.book import Book  # noqa: E402
from sqlalchemy import event, select, text  # noqa: E402
from sharedcard_perf_probe import _load_plugin, _StubRegistrar  # noqa: E402

#: 装好的 ctx（给末尾那组对照用）。
CTX: list = []

#: 正在跑的能力名（用来把 SQL 归因到能力上）。
CURRENT: list = [None]
#: 每个能力：调用次数 / 总耗时 / SQL 条数 / SQL 耗时。
STATS: dict = collections.defaultdict(lambda: {"calls": 0, "ms": 0.0, "sql": 0, "sql_ms": 0.0})
#: 本次运行里所有 SQL 的耗时（不分能力）。
SQL_TOTAL = [0.0]
SQL_COUNT = [0]
#: 按「去掉字面量与空白后的语句形状」归并 —— 用来看**同一条 SQL 被重复了几遍**。
SHAPES: dict = collections.defaultdict(lambda: {"n": 0, "ms": 0.0, "sample": ""})


def _shape(statement: str) -> str:
    """把 SQL 归一成「形状」：去掉数字、字符串字面量与空白，只留结构。"""
    import re

    text = re.sub(r"'[^']*'", "?", statement)
    text = re.sub(r"\b\d+(\.\d+)?\b", "?", text)
    return re.sub(r"\s+", " ", text).strip()[:220]


def _instrument(ctx):
    """给 ctx 上的能力方法套一层计时器。

    **必须递归进子命名空间**：``ctx.data`` 是一个 ``SimpleNamespace``
    （``read`` / ``count`` / ``insert``），插件是通过 ``ctx.data.read(...)``
    读自己那张表的 —— 只包 ``ctx`` 顶层的话，**插件自己那张表的所有读取
    都不会被记到账上**。
    """
    from types import SimpleNamespace

    def wrap(obj, prefix):
        for name in list(vars(obj)):
            attr = getattr(obj, name)
            if callable(attr):
                label = prefix + name

                def make(label=label, attr=attr):
                    def wrapper(*args, **kwargs):
                        started = time.perf_counter()
                        CURRENT[0] = label
                        try:
                            return attr(*args, **kwargs)
                        finally:
                            CURRENT[0] = None
                            STATS[label]["calls"] += 1
                            STATS[label]["ms"] += (time.perf_counter() - started) * 1000
                    return wrapper

                try:
                    setattr(obj, name, make())
                except (AttributeError, TypeError):
                    pass
            elif isinstance(attr, SimpleNamespace):
                wrap(attr, prefix + name + ".")

    wrap(ctx, "")


@event.listens_for(engine, "before_cursor_execute")
def _before(conn, cursor, statement, parameters, context, executemany):
    conn.info.setdefault("_t", []).append(time.perf_counter())


@event.listens_for(engine, "after_cursor_execute")
def _after(conn, cursor, statement, parameters, context, executemany):
    took = (time.perf_counter() - conn.info["_t"].pop()) * 1000
    SQL_TOTAL[0] += took
    SQL_COUNT[0] += 1
    name = CURRENT[0]
    if name is not None:
        STATS[name]["sql"] += 1
        STATS[name]["sql_ms"] += took
    shape = _shape(statement)
    bucket = SHAPES[shape]
    bucket["n"] += 1
    bucket["ms"] += took
    if not bucket["sample"]:
        bucket["sample"] = statement.replace("\n", " ")[:200]


def _session_baseline(repeat=50):
    """一次「开会话 + 跑一条最简单的 SQL + 关会话」的耗时。"""
    best = None
    for _ in range(3):
        started = time.perf_counter()
        for _ in range(repeat):
            with SessionLocal() as db:
                db.execute(text("SELECT 1"))
        took = (time.perf_counter() - started) * 1000 / repeat
        best = took if best is None else min(best, took)
    return best


def _pool_only(repeat=50):
    """**同一会话**里跑同样多条 SELECT 1 的耗时 —— 与上一条相减，
    就是「每次能力调用各开一次会话」的固定成本。"""
    best = None
    for _ in range(3):
        with SessionLocal() as db:
            started = time.perf_counter()
            for _ in range(repeat):
                db.execute(text("SELECT 1"))
            took = (time.perf_counter() - started) * 1000 / repeat
        best = took if best is None else min(best, took)
    return best


def main() -> int:
    directory = sys.argv[1]
    card_id = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    user_id = int(sys.argv[3]) if len(sys.argv) > 3 else 1

    manifest, plugin = _load_plugin(directory)
    public_api.current_principal.set((manifest["id"], user_id, None))
    ctx = public_api.context_for(manifest, plugin=True)
    registrar = _StubRegistrar()
    plugin.register(registrar, ctx)
    _instrument(ctx)
    CTX.append(ctx)

    workspace_key = "GET /cards/{card_id}/workspace"
    endpoint = registrar.routes.get(workspace_key)
    if endpoint is None:
        print("没有工作台路由，退出")
        return 1

    repeat = int(os.environ.get("CWQ_PROBE_REPEAT", "3"))
    best = None
    best_stats = None
    best_sql = None
    best_shapes = None
    payload = None
    for index in range(repeat):
        STATS.clear()
        SHAPES.clear()
        SQL_TOTAL[0] = 0.0
        SQL_COUNT[0] = 0
        started = time.perf_counter()
        with public_api.principal_scope():
            got = endpoint(card_id)
        elapsed = (time.perf_counter() - started) * 1000
        if best is None or elapsed < best:
            best = elapsed
            best_stats = {k: dict(v) for k, v in STATS.items()}
            best_sql = (SQL_COUNT[0], SQL_TOTAL[0])
            best_shapes = {k: dict(v) for k, v in SHAPES.items()}
            payload = got

    print(f"插件 {manifest['id']}，卡 {card_id}，工作台路由 {best:.1f} ms"
          f"（{repeat} 次最小值）")
    sql_count, sql_ms = best_sql
    cap_ms = sum(v["ms"] for v in best_stats.values())
    print(f"  能力调用合计 {cap_ms:.1f} ms ｜ 全部 SQL {sql_count} 条 / {sql_ms:.1f} ms")
    print(f"  插件自身逻辑 ≈ {best - cap_ms:.1f} ms")
    print()
    print(f"  {'能力':<24}{'次数':>5}{'合计ms':>10}{'SQL条':>7}{'SQLms':>9}{'非SQLms':>10}{'每次ms':>9}")
    for name, v in sorted(best_stats.items(), key=lambda kv: -kv[1]["ms"]):
        overhead = v["ms"] - v["sql_ms"]
        print(f"  {name:<24}{v['calls']:>5}{v['ms']:>10.1f}{v['sql']:>7}"
              f"{v['sql_ms']:>9.1f}{overhead:>10.1f}{v['ms'] / max(v['calls'], 1):>9.1f}")

    per_session = _session_baseline()
    per_pool = _pool_only()
    calls = sum(v["calls"] for v in best_stats.values())
    print()
    print(f"  会话基线：每次开+关会话并跑一条 SQL {per_session:.3f} ms；"
          f"同一会话里跑同一条 {per_pool:.3f} ms")
    print(f"  ⇒ 「每次能力调用各开一次会话」的固定成本 ≈ "
          f"{per_session - per_pool:.3f} ms/次 × {calls} 次 = "
          f"{(per_session - per_pool) * calls:.1f} ms")

    print()
    print("  重复最多的 SQL 形状（同样的活干了几遍）：")
    print(f"  {'次数':>4}{'合计ms':>9}{'可省ms':>9}  形状")
    dup_ms = 0.0
    for shape, v in sorted(best_shapes.items(), key=lambda kv: -kv[1]["ms"])[:14]:
        waste = v["ms"] - v["ms"] / v["n"]
        dup_ms += waste
        print(f"  {v['n']:>4}{v['ms']:>9.1f}{waste:>9.1f}  {shape[:110]}")
    print(f"  ⇒ 上面这些形状里的「重复」合计 ≈ {dup_ms:.1f} ms "
          f"（占总 SQL 时间 {sql_ms:.1f} ms 的 {dup_ms / max(sql_ms, 1) * 100:.0f}%）")

    _setup_probe(card_id)
    _payload_probe(payload)
    _route_table(registrar, card_id, user_id)
    return 0


def _route_table(registrar, card_id, user_id):
    """把几条**真实会被调**的路由逐条量一遍：耗时、返回体大小、平台那一次 JSON 往返。

    重点是 MCP 那两条（``ledger-line`` / ``voucher-links``）—— 它们走
    ``call_plugin_route``，每次都要把插件的返回值 dumps 成字节再 loads 回来。
    """
    import json

    print()
    print("  各条路由（同一张卡）：")
    print(f"  {'路由':<38}{'ms':>9}{'返回体KB':>10}{'JSON往返ms':>12}")
    for key, args in (
        ("GET /cards/{card_id}/workspace", (card_id,)),
        ("GET /cards/{card_id}/ledger-line", (card_id,)),
        ("GET /cards/{card_id}/voucher-links", (card_id,)),
        ("GET /cards/{card_id}/statements", (card_id,)),
        ("GET /queue", ()),
        ("GET /cards", ()),
    ):
        endpoint = registrar.routes.get(key)
        if endpoint is None:
            continue
        best = None
        size = 0
        payload = None
        for _ in range(3):
            started = time.perf_counter()
            payload = endpoint(*args)
            took = (time.perf_counter() - started) * 1000
            best = took if best is None else min(best, took)
        raw = json.dumps(payload, ensure_ascii=False, default=str)
        size = len(raw.encode("utf-8")) / 1024
        json_ms = None
        for _ in range(3):
            started = time.perf_counter()
            json.loads(json.dumps(payload, ensure_ascii=False, default=str))
            json_ms = (time.perf_counter() - started) * 1000
        print(f"  {key:<38}{best:>9.1f}{size:>10.1f}{json_ms:>12.1f}")


def _payload_probe(payload):
    """量**平台边界上那次 JSON 往返**。

    插件路由的返回值要经 ``json.dumps`` → 字节 → ``json.loads`` 才能回到
    宿主（``call.py`` 里就是这么收的）。工作台模型是大对象，这一次往返
    是平台**实打实**的一笔钱 —— 内化之后它就没了。
    """
    import json

    if payload is None:
        return
    best = None
    size = 0
    for _ in range(3):
        started = time.perf_counter()
        raw = json.dumps(payload, ensure_ascii=False, default=str)
        back = json.loads(raw)
        took = (time.perf_counter() - started) * 1000
        size = len(raw.encode("utf-8"))
        best = took if best is None else min(best, took)
    print()
    print(f"  平台边界那次 JSON 往返：{size / 1024:.1f} KB，{best:.1f} ms")
    print("    （插件的返回值要 dumps 成字节再 loads 回来；内化之后这一次往返直接消失）")

    if isinstance(payload, dict):
        print("    返回体各大块（KB）：")
        for key, value in sorted(payload.items(),
                                 key=lambda kv: -len(json.dumps(kv[1], ensure_ascii=False, default=str))):
            part = len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")) / 1024
            if part < 1:
                continue
            print(f"      {key:<24}{part:>10.1f}")


def _setup_probe(card_id: int):
    """量「每次能力调用都要重做一遍的准备工作」到底多少钱。

    这是**内化能不能提速**的关键那笔账：

    * ``ctx.detail_ledger_read(...)`` —— 插件现在的用法。每一次调用都要
      **自己查一次账套授权、自己把那一年的科目表整个读一遍、自己建一个
      账簿引擎**。
    * 直连宿主内部函数、**共用一个会话、一份科目表、一个引擎** ——
      这就是「内化之后」该有的形状。

    两者之差 = 内化（外加一次重排）能省下来的**固定准备成本**。
    """
    from sqlalchemy import select

    from app.core.db import SessionLocal
    from app.ledger import queries
    from app.ledger.engine import LedgerEngine
    from app.models.accounting import Subject
    from app.models.book import Period

    with SessionLocal() as db:
        member = db.execute(text(
            "SELECT book_id, subject_code FROM plugin_275b391c351a_member "
            "WHERE card_id = :c AND enabled ORDER BY id LIMIT 1"), {"c": card_id}).mappings().first()
        if member is None:
            print("\n  （卡 %d 没有成员科目，跳过固定准备成本对照）" % card_id)
            return
        book_id = member["book_id"]
        periods = db.scalars(
            select(Period).where(Period.book_id == book_id).order_by(Period.ord)).all()
        if not periods:
            print("\n  （账套 %d 没有期间，跳过）" % book_id)
            return
        first, last = periods[0], periods[-1]
        code = member["subject_code"]

        ctx = CTX[0]
        ctx_calls = []
        for _ in range(3):
            started = time.perf_counter()
            ctx.detail_ledger_read(book_id, [code], first.id, last.id)
            ctx_calls.append((time.perf_counter() - started) * 1000)
        t_ctx = min(ctx_calls)

        # 内化后的形状：一次会话、一份科目表、一个引擎。
        direct_calls = []
        for _ in range(3):
            started = time.perf_counter()
            with SessionLocal() as db2:
                book = db2.get(Book, book_id)
                subjects = db2.scalars(
                    select(Subject).where(Subject.book_id == book.id, Subject.year == last.year)
                ).all()
                by_code = {item.code: item for item in subjects}
                target = by_code.get(code)
                if target is None:
                    children = [i for i in subjects if i.code.startswith(code)]
                    target = min(children, key=lambda i: (len(i.code), i.code)) if children else None
                eng = LedgerEngine.for_ledger(db2, book.id, True)
                if target is not None:
                    queries.detail_ledger(db2, book.id, target.id, first, last, True, eng=eng)
            direct_calls.append((time.perf_counter() - started) * 1000)
        t_direct = min(direct_calls)

        print()
        print(f"  固定准备成本对照（账套 {book_id} 科目 {code}，"
              f"{first.month} ~ {last.month}）：")
        print(f"    走能力面（现在）：{t_ctx:8.1f} ms")
        print(f"    宿主内直连共用会话/科目表/引擎：{t_direct:8.1f} ms")
        print(f"    ⇒ 单次差 {t_ctx - t_direct:.1f} ms；"
              f"工作台里这条能力调了 26 次 → 约省 "
              f"{(t_ctx - t_direct) * 26:.0f} ms")


if __name__ == "__main__":
    raise SystemExit(main())
