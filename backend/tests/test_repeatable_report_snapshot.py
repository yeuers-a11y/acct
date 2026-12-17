from sqlalchemy import func, select, text

from app.core.db import SessionLocal, begin_repeatable_read
from app.mcp.tools import base as mcp_base
from app.models import Book
from types import SimpleNamespace


def test_报表一致读固定数据库快照(db):
    assert db.scalar(text("SHOW transaction_isolation")) == "read committed"
    db.rollback()
    begin_repeatable_read(db)
    assert db.scalar(text("SHOW transaction_isolation")) == "repeatable read"

    before = db.scalar(select(func.count()).select_from(Book))
    with SessionLocal.begin() as writer:
        writer.add(Book(
            company_name="并发写入公司",
            name="并发写入账套",
            start_year=2026,
            start_month=1,
        ))
    assert db.scalar(select(func.count()).select_from(Book)) == before

    db.rollback()
    assert db.scalar(select(func.count()).select_from(Book)) == before + 1


def test_MCP只读工具开启一致读_写工具不切事务(admin_user):
    from tests.mcp_helpers import make_ctx, make_principal

    ctx = make_ctx(make_principal(user_id=admin_user.id, username=admin_user.username))
    with mcp_base.tool_context(ctx, tool_name="ledger_balance", snapshot=True) as tc:
        assert tc.db.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        assert tc.db.scalar(text("SHOW statement_timeout")) != "0"
    with mcp_base.tool_context(ctx, tool_name="modify_report") as tc:
        assert tc.db.scalar(text("SHOW transaction_isolation")) == "read committed"
    # 隔离级别是连接上的执行选项：连接还回池里就复位，不漏给下一个借用者。
    with SessionLocal() as s:
        assert s.scalar(text("SHOW transaction_isolation")) == "read committed"


def test_MCP只读工具的快照在开事务时声明_不先回滚(admin_user, book):
    from psycopg import _connection_base as cb
    from tests.mcp_helpers import call_tool, make_principal

    commands: list[bytes] = []
    orig = cb.BaseConnection._exec_command

    def spy(conn, command, result_format=0):
        commands.append(bytes(command))
        return orig(conn, command, result_format)

    cb.BaseConnection._exec_command = spy
    try:
        call_tool("list_books", make_principal(user_id=admin_user.id,
                                               username=admin_user.username))
    finally:
        cb.BaseConnection._exec_command = orig
    begins = [c for c in commands if c.upper().startswith(b"BEGIN")]
    assert begins[0].upper() == b"BEGIN ISOLATION LEVEL REPEATABLE READ", commands
    assert commands.index(begins[0]) < next(
        i for i, c in enumerate(commands) if c.upper().startswith(b"ROLLBACK")), commands
