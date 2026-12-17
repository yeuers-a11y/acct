"""MCP 读取审计撞外键时的韧性（2026-11-29 线上事故）。

**事故是什么。**
2026-11-29 15:49，线上有一条
``MCP 读取审计写入失败 rid=… tool=list_fund_sources``，下面跟着
``psycopg.errors.ForeignKeyViolation: insert or update on table "audit_log"
violates foreign key constraint "audit_log_book_id_fkey"``。

**根因。**
``audit_log.book_id`` 是指向 ``book.id`` 的外键，而 MCP 的 ``book_id``
是 **agent 传进来的** —— 这次 agent 传了一个库里不存在的账套 id。
工具本身是对的（回执是 ``forbidden``，agent 也拿到了正确的拒绝），
但审计 INSERT 撞了外键，**这条失败调用没留下任何痕迹**，还刷了一屏
error 日志 —— 「最该留痕的失败路径反而没有痕迹」。

**修法。**
审计行外键列与「请求里那个 id」分开：撞外键时把外键列置空**重试一次**，
请求里那个 id 仍留在 ``after``（JSON 列，没有外键）里。

本文件三条用例：

* ``test_audit_survives_nonexistent_book_id`` —— 连真库，断言审计行真的
  在、外键列是 NULL、``after`` 里还留着 agent 当时要查的那个 id；
* ``test_audit_retries_with_null_book_id_in_row`` —— 纯逻辑，断言重试
  发生且第二次不再带外键；
* ``test_audit_does_not_retry_when_write_succeeds`` —— 没撞外键时不许写两份。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.mcp.errors import McpForbiddenError
from app.mcp import audit as audit_mod
from app.mcp.tools import base as base_mod

from app.models import AuditLog
from tests.mcp_helpers import make_ctx, make_principal


# =============================================================== 连真库的那条

def test_audit_survives_nonexistent_book_id(db, admin_user):
    """agent 传了一个不存在的账套 id：审计必须留下，且不留悬空外键。

    旧实现上这条用例会失败 —— 审计 INSERT 撞 ``audit_log_book_id_fkey``，
    审计行一条都不剩。
    """
    principal = make_principal(admin_user.id, admin_user.username)
    ctx = make_ctx(principal)
    ghost_book_id = 99999999

    with pytest.raises(McpForbiddenError):
        with base_mod.tool_context(ctx, tool_name="list_fund_sources",
                                   args={"book_id": ghost_book_id}) as tc:
            # 与真实工具同一条判定：账套授权先过。
            base_mod.require_book(tc, ghost_book_id)

    db.expire_all()
    row = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "mcp.read",
               AuditLog.user_id == admin_user.id)
        .order_by(AuditLog.id.desc())
        .limit(1)
    )

    assert row is not None, "撞了外键就把审计整条吞掉了 —— 失败路径没有痕迹"
    # 外键列必须是 NULL：那个账套压根不存在，挂着就是悬空引用。
    assert row.book_id is None
    # 但「agent 当时要查哪个账套」这条事实不能丢 —— 它在 JSON 里。
    assert row.after["book_id"] == ghost_book_id
    assert row.after["ok"] is False
    assert row.after["error_code"] == "forbidden"


# =============================================================== 纯逻辑那几条

class _FakeSession:
    """假会话：提交时可以按需抛外键错。"""

    def __init__(
        self,
        fail_on_commit: bool = False,
        constraint_name: str = "audit_log_book_id_fkey",
    ) -> None:
        self.fail_on_commit = fail_on_commit
        self.constraint_name = constraint_name
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.executed = []

    def execute(self, statement, *args, **kwargs):
        self.executed.append(statement)
        return None

    def commit(self) -> None:
        self.commits += 1
        if self.fail_on_commit and self.commits == 1:
            error = SimpleNamespace(
                diag=SimpleNamespace(constraint_name=self.constraint_name))
            raise IntegrityError("INSERT INTO audit_log ...", None,
                                 error)

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        self.close()
        return False


class _FakeSessionFactory:
    """``SessionLocal()`` 是业务会话，``SessionLocal.begin()`` 是审计会话。

    **只有审计会话会失败** —— 业务会话是只读的，永远不提交。
    """

    def __init__(
        self,
        first_audit_fails: bool,
        constraint_name: str = "audit_log_book_id_fkey",
    ) -> None:
        self.first_audit_fails = first_audit_fails
        self.constraint_name = constraint_name
        self.sessions: list[_FakeSession] = []
        self.audit_sessions: list[_FakeSession] = []

    def __call__(self) -> _FakeSession:
        session = _FakeSession()
        self.sessions.append(session)
        return session

    def begin(self) -> _FakeSession:
        session = _FakeSession(
            fail_on_commit=self.first_audit_fails and not self.audit_sessions,
            constraint_name=self.constraint_name,
        )
        self.sessions.append(session)
        self.audit_sessions.append(session)
        return session


def test_audit_retries_with_null_book_id_in_row(monkeypatch):
    """审计写入撞外键时：重试一次，且第二次把外键列置空。

    断言三件事：重试确实发生（两个审计会话）、第二次不再带外键、
    而「请求里那个 id」在两次里都还在（它进 JSON，不进外键列）。
    """
    factory = _FakeSessionFactory(first_audit_fails=True)
    calls: list[dict] = []
    monkeypatch.setattr(base_mod, "SessionLocal", factory)
    monkeypatch.setattr(audit_mod, "SessionLocal", factory)
    monkeypatch.setattr(base_mod.settings, "mcp_audit_reads", True)
    monkeypatch.setattr(audit_mod, "log_read",
                        lambda db, **kwargs: calls.append(kwargs))

    principal = make_principal(user_id=7, username="mcp_tester")
    ctx = make_ctx(principal)
    with base_mod.tool_context(ctx, tool_name="list_fund_sources",
                               args={"book_id": 99999999}):
        pass

    assert len(calls) == 2, "撞外键后必须重试一次，不能就此丢掉审计"
    assert "book_id_in_row" not in calls[0]
    assert calls[1]["book_id_in_row"] is None
    # 请求里那个 id 两次都在 —— 它进 after（JSON 列），不进外键列。
    assert calls[0]["book_id"] == 99999999
    assert calls[1]["book_id"] == 99999999

    # 业务会话一个字节都没提交过（工具只读）。
    business = factory.sessions[0]
    assert business.commits == 0


def test_audit_does_not_retry_when_write_succeeds(monkeypatch):
    """没撞外键时**不许**多写一条 —— 审计不能自己给自己写两份。"""
    factory = _FakeSessionFactory(first_audit_fails=False)
    calls: list[dict] = []
    monkeypatch.setattr(base_mod, "SessionLocal", factory)
    monkeypatch.setattr(audit_mod, "SessionLocal", factory)
    monkeypatch.setattr(base_mod.settings, "mcp_audit_reads", True)
    monkeypatch.setattr(audit_mod, "log_read",
                        lambda db, **kwargs: calls.append(kwargs))

    principal = make_principal(user_id=7, username="mcp_tester")
    ctx = make_ctx(principal)
    with base_mod.tool_context(ctx, tool_name="list_fund_sources",
                               args={"book_id": 1}):
        pass

    assert len(calls) == 1
    assert "book_id_in_row" not in calls[0]


def test_audit_does_not_swallow_unrelated_integrity_error(monkeypatch):
    """别的约束坏了时不能误判成「账套外键」，更不能改数据重试。"""
    factory = _FakeSessionFactory(
        first_audit_fails=True, constraint_name="ck_audit_other")
    calls: list[dict] = []
    monkeypatch.setattr(base_mod, "SessionLocal", factory)
    monkeypatch.setattr(audit_mod, "SessionLocal", factory)
    monkeypatch.setattr(base_mod.settings, "mcp_audit_reads", True)
    monkeypatch.setattr(audit_mod, "log_read",
                        lambda db, **kwargs: calls.append(kwargs))

    principal = make_principal(user_id=7, username="mcp_tester")
    ctx = make_ctx(principal)
    with base_mod.tool_context(ctx, tool_name="list_fund_sources",
                               args={"book_id": 1}):
        pass

    assert len(calls) == 1
    assert len(factory.audit_sessions) == 1


def test_audit_batch_does_not_split_for_unrelated_integrity_error(monkeypatch):
    """批量审计撞到别的约束时整批记失败，不能逐条重放放大错误。"""
    factory = _FakeSessionFactory(
        first_audit_fails=True, constraint_name="ck_audit_other")
    calls: list[dict] = []
    monkeypatch.setattr(audit_mod, "SessionLocal", factory)
    monkeypatch.setattr(audit_mod, "log_read",
                        lambda db, **kwargs: calls.append(kwargs))
    principal = make_principal(user_id=7, username="mcp_tester")
    item = {
        "request_id": "batch-1",
        "principal": principal,
        "tool": "list_books",
        "book_id": 1,
        "args": {},
    }

    audit_mod._flush_batch([item, dict(item, request_id="batch-2")])

    assert len(calls) == 2
    assert len(factory.audit_sessions) == 1


def test_audit_skipped_when_switch_off(monkeypatch):
    """``mcp_audit_reads`` 关掉时连事务都不开（老契约不变）。"""
    factory = _FakeSessionFactory(first_audit_fails=False)
    calls: list[dict] = []
    monkeypatch.setattr(base_mod, "SessionLocal", factory)
    monkeypatch.setattr(audit_mod, "SessionLocal", factory)
    monkeypatch.setattr(base_mod.settings, "mcp_audit_reads", False)
    monkeypatch.setattr(audit_mod, "log_read",
                        lambda db, **kwargs: calls.append(kwargs))

    principal = make_principal(user_id=7, username="mcp_tester")
    ctx = make_ctx(principal)
    with base_mod.tool_context(ctx, tool_name="list_fund_sources",
                               args={"book_id": 1}):
        pass

    assert calls == []
