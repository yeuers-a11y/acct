"""MCP 底层：鉴权热路径一条语句、限流计数关同步提交、审计同步写只有一份。

钉住的是**形状**而不是耗时：耗时在测试机上抖得厉害，往返次数不抖。
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import event, select, text

from app.core.db import SessionLocal, engine
from app.mcp import auth as mcp_auth
from app.mcp.errors import McpAuthError, McpRateLimited
from app.models import McpToken
from tests.test_mcp_auth import issue, mcp_post


class _SqlSpy:
    """数一段代码里发到库上的语句（含 psycopg 自己发的 BEGIN/COMMIT）。"""

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.commands: list[bytes] = []

    def __enter__(self):
        from psycopg import _connection_base as cb

        event.listen(engine, "before_cursor_execute", self._on_execute)
        self._cb = cb
        self._orig = cb.BaseConnection._exec_command
        spy = self

        def _exec_command(conn, command, result_format=0):
            spy.commands.append(bytes(command) if not isinstance(command, bytes) else command)
            return spy._orig(conn, command, result_format)

        cb.BaseConnection._exec_command = _exec_command
        return self

    def __exit__(self, *exc):
        event.remove(engine, "before_cursor_execute", self._on_execute)
        self._cb.BaseConnection._exec_command = self._orig
        return False

    def _on_execute(self, conn, cursor, statement, parameters, context, executemany):
        self.statements.append(" ".join(statement.split()))


def _token_row(user_id: int) -> McpToken:
    with SessionLocal() as s:
        return s.scalar(select(McpToken).where(McpToken.user_id == user_id)
                        .order_by(McpToken.id.desc()))


def _calls(user_id: int):
    with SessionLocal() as s:
        return s.scalar(text("SELECT calls FROM mcp_rate_bucket WHERE user_id = :u"),
                        {"u": user_id})


def test_鉴权中间件一次请求只发一条语句_不开事务(client, auth, admin_user):
    """校验 + ``last_used_at`` 写回 + 限流计数是**一条**语句，跑在 autocommit 上。

    从前是 查令牌 → flush → ``SET LOCAL`` → upsert → COMMIT，外加 psycopg 的
    BEGIN：每个请求（含 ``tools/list`` / ``ping``）六次往返。
    """
    token = issue(client, auth, admin_user.id)
    mcp_auth.reset_rate_limits()
    with _SqlSpy() as spy:
        assert mcp_post(client, token, "tools/list").status_code == 200
    assert len(spy.statements) == 1, spy.statements
    assert "mcp_rate_bucket" in spy.statements[0]
    assert "last_used_at" in spy.statements[0]
    assert not [c for c in spy.commands if c.upper().startswith((b"BEGIN", b"COMMIT"))], spy.commands
    assert _calls(admin_user.id) == 1
    mcp_auth.reset_rate_limits()


def test_无效令牌不计数_有效令牌超限那次也计数(client, auth, admin_user, monkeypatch):
    token = issue(client, auth, admin_user.id)
    mcp_auth.reset_rate_limits()
    monkeypatch.setattr(mcp_auth.settings, "mcp_max_calls_per_hour", 1)

    # 前缀对、库里没有 ⇒ 401，且不碰计数桶（先确认令牌是真的，再去数）。
    assert mcp_post(client, "mcp_" + "x" * 43, "tools/list").status_code == 401
    assert _calls(admin_user.id) is None

    assert mcp_post(client, token, "tools/list").status_code == 200
    assert mcp_post(client, token, "tools/list").status_code == 429
    assert _calls(admin_user.id) == 2
    mcp_auth.reset_rate_limits()


def test_吊销且无宽限期_或宽限期已过_一律不通过(client, auth, admin_user):
    token = issue(client, auth, admin_user.id)
    row = _token_row(admin_user.id)
    for grace in (None, mcp_auth.now_utc() - timedelta(seconds=1)):
        with SessionLocal() as s:
            fresh = s.get(McpToken, row.id)
            fresh.revoked_at = mcp_auth.now_utc()
            fresh.grace_until = grace
            s.commit()
        with SessionLocal() as s, pytest.raises(McpAuthError):
            mcp_auth.authenticate(s, token)

    # 宽限期内照常通过。
    with SessionLocal() as s:
        fresh = s.get(McpToken, row.id)
        fresh.grace_until = mcp_auth.now_utc() + timedelta(minutes=5)
        s.commit()
    with SessionLocal() as s:
        assert mcp_auth.authenticate(s, token, limit=0).token_id == row.id


def test_authenticate_写回last_used_at_并带回账号类型(client, auth, admin_user):
    token = issue(client, auth, admin_user.id)
    assert _token_row(admin_user.id).last_used_at is None
    with SessionLocal() as s:
        principal = mcp_auth.authenticate(s, token, limit=0)
        s.commit()
    assert principal.user_id == admin_user.id
    assert principal.is_readonly_all_books is False
    assert _token_row(admin_user.id).last_used_at is not None


def test_限流计数在本事务里关掉同步提交_不漏到下一个事务(admin_user):
    """``set_config(..., true)`` 与 ``SET LOCAL`` 同义：只管本事务。

    测试库整库已设 ``synchronous_commit=off``（conftest 为提速）—— 所以先把本
    会话显式设成 ``on`` 作基线，再看计数语句能不能在事务内把它关掉、事务后复原。

    **钉在同一条连接上。** ``Session`` 提交后会把连接还回池，下一个事务可能拿到
    池里另一条连接（QueuePool 先进先出）—— 基线与断言就不在同一条连接上了，
    收尾的 ``RESET`` 也可能落空、把会话级设置留在池里。
    """
    mcp_auth.reset_rate_limits()
    with engine.connect() as conn:
        conn.execute(text("SET SESSION synchronous_commit = on"))
        conn.commit()
        try:
            mcp_auth.check_rate_limit(admin_user.id, limit=10, db=conn)
            assert conn.execute(text("SHOW synchronous_commit")).scalar() == "off"
            conn.commit()
            assert conn.execute(text("SHOW synchronous_commit")).scalar() == "on"
            conn.rollback()
        finally:
            conn.execute(text("RESET synchronous_commit"))
            conn.commit()
    mcp_auth.reset_rate_limits()


def test_单独计数与鉴权合并语句共用同一段计数口径():
    """``check_rate_limit`` 与鉴权合并语句的计数片段只写一份。"""
    tail = mcp_auth._RATE_UPSERT_TAIL.strip()
    assert tail in str(mcp_auth._RATE_BUMP_SQL)
    assert tail in str(mcp_auth._AUTH_BUMP_SQL)
    assert mcp_auth._RATE_CFG_CTE in str(mcp_auth._RATE_BUMP_SQL)
    assert mcp_auth._RATE_CFG_CTE in str(mcp_auth._AUTH_BUMP_SQL)


def test_超限抛限流错误_文案只说该用户(admin_user, client, auth):
    token = issue(client, auth, admin_user.id)
    mcp_auth.reset_rate_limits()
    with SessionLocal() as s:
        conn = s.connection(execution_options={"isolation_level": "AUTOCOMMIT"})
        mcp_auth.authenticate(conn, token, limit=1)
        with pytest.raises(McpRateLimited, match="该用户"):
            mcp_auth.authenticate(conn, token, limit=1)
    mcp_auth.reset_rate_limits()


def test_审计同步写只有一份实现():
    """工具层不再自带一份「撞外键置空重写」，同步路径就是 ``audit.write_read_audit_sync``。"""
    import inspect

    from app.mcp.tools import base

    from app.mcp import resources

    for fn in (base._write_read_audit, resources._resource_read):
        src = inspect.getsource(fn)
        assert "record_read_audit" in src, fn
        assert "IntegrityError" not in src and "PYTEST_CURRENT_TEST" not in src, fn
    assert not hasattr(base, "log_read")


def test_tools_list_裁剪schema不改工具注册表():
    """``tools/list`` 裁掉 title / 折叠 anyOf 只作用于发出去的副本。

    SDK 构造 ``MCPTool`` 时只浅拷贝顶层，嵌套属性字典与注册表里的
    ``Tool.parameters`` 是同一批对象 —— 原地裁剪会顺手改掉注册表。
    """
    import asyncio
    import copy

    from app.mcp.server import AcctMCPServer, register_tools

    server = AcctMCPServer(name="t", version="0")
    register_tools(server)
    before = {t.name: copy.deepcopy(t.parameters) for t in server._tool_manager.list_tools()}
    listed = asyncio.run(server.list_tools())
    after = {t.name: t.parameters for t in server._tool_manager.list_tools()}
    assert after == before
    # 发出去的那份确实裁过：任何属性上都不再有 title。
    for tool in listed:
        for prop in (tool.input_schema.get("properties") or {}).values():
            assert "title" not in prop, (tool.name, prop)


def test_资源读取任何失败都翻成ResourceError_审计记成失败(admin_user, monkeypatch, db):
    """非 ``McpError`` 的失败（库错误、程序错）从前在审计里记成成功、客户端只看到泛泛一句。"""
    from mcp.server.mcpserver.exceptions import ResourceError

    from app.mcp import resources
    from app.models import AuditLog
    from tests.mcp_helpers import make_principal

    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    monkeypatch.setattr(resources, "current_request_capability",
                        lambda: {"principal": principal})

    def boom(*_a, **_k):
        raise RuntimeError("relation sys_secret does not exist")

    monkeypatch.setattr(resources, "build_books_list_payload", boom)
    with pytest.raises(ResourceError) as info:
        resources.read_books_directory()
    assert str(info.value).startswith("[internal_error]")
    assert "sys_secret" not in str(info.value), "内部错误不能把原文漏给客户端"

    row = db.scalars(select(AuditLog).where(AuditLog.entity == "mcp_token")
                     .order_by(AuditLog.id.desc())).first()
    assert row.after["tool"] == "resource:books_directory"
    assert row.after["ok"] is False
    assert row.after["error_code"] == "internal_error"
    assert row.after["result_count"] is None


def test_资源读取没有鉴权上下文_也是ResourceError(monkeypatch):
    from mcp.server.mcpserver.exceptions import ResourceError

    from app.mcp import resources

    monkeypatch.setattr(resources, "current_request_capability", lambda: None)
    with pytest.raises(ResourceError, match=r"^\[unauthorized\]"):
        resources.read_books_directory()


def test_账套总览查共享卡只看授权行_不读整行用户(admin_user, book):
    """共享卡授权只需要用户 id，id 就在已鉴权的主体上；不该为它读一整行 ``sys_user``。"""
    from app.sharedcard.access import grant_sharedcard_access
    from tests.mcp_helpers import call_tool, make_principal

    with SessionLocal() as s:
        grant_sharedcard_access(s, admin_user.id)
    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    with _SqlSpy() as spy:
        out = call_tool("get_book_overview", principal, book=book.id)
    assert out["caliber"] == "book_overview"
    assert any("sharedcard_access" in st for st in spy.statements), "授权仍然要查"
    # 可见性判据里那条 ``EXISTS (SELECT sys_user.id ...)`` 子查询不算；要防的是
    # 单独一条把整行用户（连 password_hash）读出来的 SELECT。
    assert not [st for st in spy.statements if st.startswith("SELECT sys_user.id, sys_user.username")], spy.statements


def test_令牌行被锁着时_写回last_used_at跳过不等(client, auth, admin_user):
    """``last_used_at`` 是尽力而为的统计：拿不到行锁就跳过这一次，鉴权不排队。"""
    token = issue(client, auth, admin_user.id)
    row = _token_row(admin_user.id)
    assert row.last_used_at is None
    with SessionLocal() as holder:
        holder.execute(text("SELECT id FROM mcp_token WHERE id = :i FOR UPDATE"), {"i": row.id})
        with SessionLocal() as s:
            # 若写回仍会等锁，这里 1 秒后就抛 LockNotAvailable。
            s.execute(text("SET LOCAL lock_timeout = '1s'"))
            principal = mcp_auth.authenticate(s, token, limit=0)
            s.commit()
        holder.rollback()
    assert principal.token_id == row.id
    assert _token_row(admin_user.id).last_used_at is None, "被锁的那一次应当跳过写回"

    # 锁放开之后照常写回。
    with SessionLocal() as s:
        mcp_auth.authenticate(s, token, limit=0)
        s.commit()
    assert _token_row(admin_user.id).last_used_at is not None


def test_资源读取取不到连接_也翻成ResourceError并进审计(admin_user, monkeypatch, db):
    from mcp.server.mcpserver.exceptions import ResourceError

    from app.mcp import resources
    from app.models import AuditLog
    from tests.mcp_helpers import make_principal

    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    monkeypatch.setattr(resources, "current_request_capability",
                        lambda: {"principal": principal})

    def no_conn():
        raise TimeoutError("QueuePool limit of size 4 overflow 3 reached")

    monkeypatch.setattr(resources, "_open_readonly_db", no_conn)
    with pytest.raises(ResourceError, match=r"^\[internal_error\]"):
        resources.read_books_directory()
    row = db.scalars(select(AuditLog).where(AuditLog.entity == "mcp_token")
                     .order_by(AuditLog.id.desc())).first()
    assert row.after["tool"] == "resource:books_directory"
    assert row.after["ok"] is False


def test_会话内记忆只挂在Session上_不挂在池里的连接上():
    from app.mcp.memo import SESSION_MEMO_KEY, session_memo

    calls = []
    with SessionLocal() as s:
        conn = s.connection()
        for _ in range(2):
            session_memo(conn, ("k",), lambda: calls.append(1))
        assert len(calls) == 2, "Connection.info 跨请求存活，不能拿来记"
        assert SESSION_MEMO_KEY not in conn.info
        for _ in range(2):
            session_memo(s, ("k",), lambda: calls.append(1))
        assert len(calls) == 3


# --------------------------------------------------------------------- batch_query 共用会话

def _batch(principal, calls):
    from tests.mcp_helpers import call_tool

    return call_tool("batch_query", principal, calls=calls)


def test_batch_query子调用共用一条会话_同一本账的前置查询不重复(admin_user, book):
    from tests.mcp_helpers import make_principal

    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    one = [{"tool": "search_vouchers", "arguments": {"book": book.id}}]
    with _SqlSpy() as single:
        assert _batch(principal, one)["succeeded"] == 1
    with _SqlSpy() as triple:
        assert _batch(principal, one * 3)["succeeded"] == 3

    # 业务会话只开一次、设一次超时、最后回滚一次（其余的 BEGIN/COMMIT 是测试环境
    # 里每条子调用各自同步写审计的独立事务）。
    rollbacks = [c for c in triple.commands if c.upper().startswith(b"ROLLBACK")]
    assert len(rollbacks) == 1, triple.commands
    assert sum("statement_timeout" in st for st in triple.statements) == 1
    # 期间表、当前期间这些会话内记忆在子调用之间沿用：多出来的两条子调用
    # 比第一条少发语句。
    per_extra = (len(triple.statements) - len(single.statements)) / 2
    first = len(single.statements)
    assert per_extra < first - 2, (first, per_extra)


def test_batch_query某条子调用库层失败_下一条拿到干净事务(admin_user, book, monkeypatch):
    from app.mcp.tools import books as books_mod
    from tests.mcp_helpers import make_principal

    def boom(db, *a, **k):
        db.execute(text("SELECT 1/0"))

    monkeypatch.setattr(books_mod, "build_books_list_payload", boom)
    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    out = _batch(principal, [
        {"tool": "list_books", "arguments": {}},
        {"tool": "get_book_overview", "arguments": {"book": book.id}},
    ])
    assert [r["ok"] for r in out["results"]] == [False, True], out["results"]


def test_batch_query某条子调用自己吞了库错误_下一条照样能查(admin_user, book, monkeypatch):
    """工具接住了库错误却没回滚：事务已是 aborted，退出时要把它回滚掉。"""
    from app.mcp.tools import books as books_mod
    from tests.mcp_helpers import make_principal

    def swallow(db, *a, **k):
        try:
            db.execute(text("SELECT 1/0"))
        except Exception:
            pass
        return [], []

    monkeypatch.setattr(books_mod, "build_books_list_payload", swallow)
    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    out = _batch(principal, [
        {"tool": "list_books", "arguments": {}},
        {"tool": "get_book_overview", "arguments": {"book": book.id}},
    ])
    assert [r["ok"] for r in out["results"]] == [True, True], out["results"]


def test_batch_query某条子调用改了内存里的ORM对象_不带给下一条(admin_user, book, monkeypatch):
    from app.mcp.tools import books as books_mod
    from tests.mcp_helpers import make_principal

    real = books_mod.build_book_overview_payload
    calls = {"n": 0}

    def mutate(tc, b, **kw):
        calls["n"] += 1
        out = real(tc, b, **kw)
        if calls["n"] == 1:
            b.name = "被改掉的名字"
        return out

    monkeypatch.setattr(books_mod, "build_book_overview_payload", mutate)
    from tests.mcp_helpers import call_tool

    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    out = call_tool("batch_query", principal, include_raw=True, calls=[
        {"tool": "get_book_overview", "arguments": {"book": book.id}},
        {"tool": "get_book_overview", "arguments": {"book": book.id}},
    ])
    second = out["results"][1]
    assert second["ok"], second
    assert second["data"]["book"]["name"] == book.name


def test_最近一期有凭证的期间与期间清单同出一条查询(admin_user, book, make_voucher):
    """``latest_voucher_period`` / ``current_period`` 不再单独发 ``period JOIN voucher``。"""
    from app.mcp.caliber import all_periods, current_period, latest_voucher_period

    make_voucher("2026-03-10", dr=[("1002", 100, "收款")], cr=[("5001", 100, "收入")])
    make_voucher("2026-05-10", dr=[("1002", 100, "收款")], cr=[("5001", 100, "收入")])
    with SessionLocal() as s, _SqlSpy() as spy:
        periods = all_periods(s, book.id)
        latest = latest_voucher_period(s, book.id)
        assert current_period(s, book.id) is latest
    period_selects = [st for st in spy.statements if "FROM period" in st]
    assert len(period_selects) == 1, spy.statements
    assert latest is not None and (latest.year, latest.month) == (2026, 5)
    assert latest in periods


def test_没有凭证时_当前期间退回最后一期(admin_user, book):
    from app.mcp.caliber import all_periods, current_period, latest_voucher_period

    with SessionLocal() as s:
        assert latest_voucher_period(s, book.id) is None
        assert current_period(s, book.id) is all_periods(s, book.id)[-1]


def test_只读账号标记只取一列_不读整行用户(admin_user):
    with SessionLocal() as s, _SqlSpy() as spy:
        assert mcp_auth.is_readonly_all_books(s, admin_user.id) is False
        assert mcp_auth.is_readonly_all_books(s, admin_user.id) is False
    users = [st for st in spy.statements if "FROM sys_user" in st]
    assert len(users) == 1, users
    assert users[0].startswith("SELECT sys_user.is_readonly_all_books FROM"), users


def test_batch_query里自己另开会话的子调用_先把共用连接还回池(admin_user, book, monkeypatch):
    """``get_change_proposal`` 先 ``release_db()`` 再开自己的会话：共用模式下也得真把
    连接还掉，否则同一个请求同时攥两条连接（小池子并发时会互相等满超时）。"""
    from tests.mcp_helpers import make_principal

    monkeypatch.setattr("app.core.config.settings.mcp_audit_reads", False)
    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    pool = engine.pool
    base = pool.checkedout()
    peak = [0]

    def on_checkout(*_a):
        peak[0] = max(peak[0], pool.checkedout() - base)

    event.listen(pool, "checkout", on_checkout)
    try:
        out = _batch(principal, [
            {"tool": "get_book_overview", "arguments": {"book": book.id}},
            {"tool": "get_change_proposal", "arguments": {}},
            {"tool": "get_book_overview", "arguments": {"book": book.id}},
        ])
    finally:
        event.remove(pool, "checkout", on_checkout)
    assert out["succeeded"] == 3, out
    assert peak[0] == 1, peak


def test_batch_query某条子调用失败后_下一条不逐期重载期间(admin_user, book):
    """失败的子调用触发回滚 → 身份映射里的对象全过期；会话内记忆随之清掉，下一条
    整批重查期间表，而不是拿着过期对象逐期 ``SELECT period ... WHERE period.id = ?``。"""
    from tests.mcp_helpers import make_principal

    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    with _SqlSpy() as spy:
        out = _batch(principal, [
            {"tool": "get_book_overview", "arguments": {"book": book.id}},
            {"tool": "ledger_balance", "arguments": {"book": book.id, "period": "1999-01"}},
            {"tool": "get_book_overview", "arguments": {"book": book.id}},
        ])
    assert out["succeeded"] == 2, out
    per_row = [st for st in spy.statements
               if st.startswith("SELECT period.") and "WHERE period.id =" in st]
    assert not per_row, per_row
