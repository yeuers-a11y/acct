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


def test_MCP只读工具开启一致读_写工具不切事务(monkeypatch):
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(
        mcp_base, "begin_repeatable_read",
        lambda db: calls.append(("snapshot", db)),
    )
    monkeypatch.setattr(
        mcp_base, "_apply_statement_timeout",
        lambda db: calls.append(("timeout", db)),
    )
    tc = SimpleNamespace(db=object())

    mcp_base._prepare_tool_session(tc, "ledger_balance")
    assert calls == [("snapshot", tc.db), ("timeout", tc.db)]

    calls.clear()
    mcp_base._prepare_tool_session(tc, "modify_report")
    assert calls == []
