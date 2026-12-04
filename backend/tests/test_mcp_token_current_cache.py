"""``auth._token_is_current`` 的请求内缓存：同一次请求只查一次，跨请求立刻生效。

**为什么需要它。** 一次写类调用里，同一枚令牌的时效判据会被问好几遍：
MCP 前置筛一遍（``require_propose_capability`` 先 ``_require_current_token_row``
再 ``token_can_propose``）、领域层入口一遍、冻结完出参时 ``serialize`` 再一遍。
实测 ``propose_accounting_changes`` 一次调用里 ``mcp_token`` 被查 5 遍、
``sys_user`` 3 遍 —— 而这个判据**在同一个事务快照里不可能变**。

**为什么按会话缓存是安全的。** 缓存的作用域是**会话**、不是时间，所以不引入
任何「读到旧值」的窗口。跨请求一律重查：吊销、轮换、停用、关能力位必须立刻
生效。
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import event, select

from app.core.db import SessionLocal, engine as app_engine
from app.models import McpToken
from app.mcp import auth as mcp_auth


@pytest.fixture
def token_row(db, admin_user):
    """一枚真实存在、能用的令牌行。"""
    row = McpToken(
        name="缓存探针 agent",
        user_id=admin_user.id,
        token_hash=uuid.uuid4().hex,
        enabled=True,
        can_propose_changes=True,
        can_propose_accounting_changes=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _count_token_selects(fn):
    """跑 ``fn()``，数一数期间发了几条查 ``mcp_token`` 的 SELECT。"""
    seen = {"n": 0}

    def before(conn, cursor, statement, params, context, executemany):
        if "FROM mcp_token" in statement:
            seen["n"] += 1

    event.listen(app_engine, "before_cursor_execute", before)
    try:
        fn()
    finally:
        event.remove(app_engine, "before_cursor_execute", before)
    return seen["n"]


def test_同一会话里问三遍只查一次库(token_row, admin_user):
    """``serialize`` 会在同一事务里把同一枚令牌的时效再问一遍 —— 不该重查。"""
    with SessionLocal() as s:
        assert mcp_auth.token_can_propose(s, token_row.id, admin_user.id)
        assert mcp_auth.token_can_write(s, token_row.id, admin_user.id)
        assert mcp_auth.token_can_propose_accounting(
            s, token_row.id, admin_user.id)
        n = _count_token_selects(lambda: [
            mcp_auth.token_can_propose(s, token_row.id, admin_user.id),
            mcp_auth.token_can_write(s, token_row.id, admin_user.id),
            mcp_auth.token_can_propose_accounting(
                s, token_row.id, admin_user.id),
        ])
    assert n == 0, (
        f"同一会话里第二遍起又发了 {n} 条查 mcp_token 的 SQL：应当按会话缓存")


def test_吊销后下一次调用立刻不可用(token_row, admin_user):
    """缓存不许跨请求 —— 吊销之后，下一次调用必须立刻判成不可用。"""
    with SessionLocal() as first:
        assert mcp_auth.token_can_propose(first, token_row.id, admin_user.id)

    with SessionLocal() as s:
        row = s.get(McpToken, token_row.id)
        row.revoked_at = mcp_auth.now_utc()
        s.commit()

    with SessionLocal() as second:
        assert not mcp_auth.token_can_propose(
            second, token_row.id, admin_user.id), (
            "吊销后下一次调用必须立刻不可用，不能命中上一次请求留下的缓存")


def test_关掉能力位后下一次调用立刻被挡(token_row, admin_user):
    """能力位是本人能在网页上关的开关 —— 关掉之后立刻生效。"""
    with SessionLocal() as first:
        assert mcp_auth.token_can_propose(first, token_row.id, admin_user.id)

    with SessionLocal() as s:
        row = s.get(McpToken, token_row.id)
        row.can_propose_changes = False
        s.commit()

    with SessionLocal() as second:
        assert not mcp_auth.token_can_propose(
            second, token_row.id, admin_user.id)
        # 直接写入能力不看这个能力位，仍然可用。
        assert mcp_auth.token_can_write(second, token_row.id, admin_user.id)
        # 另一个能力位互不蕴含，仍然可用。
        assert mcp_auth.token_can_propose_accounting(
            second, token_row.id, admin_user.id)


def test_轮换宽限期内的旧令牌立刻不可用(token_row, admin_user):
    """宽限期只保留查询能力 —— 落在宽限期里的令牌不能提提案、不能直接写。"""
    with SessionLocal() as first:
        assert mcp_auth.token_can_propose(first, token_row.id, admin_user.id)

    with SessionLocal() as s:
        row = s.get(McpToken, token_row.id)
        row.revoked_at = mcp_auth.now_utc()
        row.grace_until = mcp_auth.now_utc() + timedelta(minutes=10)
        s.commit()

    with SessionLocal() as second:
        assert not mcp_auth.token_can_propose(
            second, token_row.id, admin_user.id)
        assert not mcp_auth.token_can_write(second, token_row.id, admin_user.id)


def test_停用本人账号后立刻不可用(token_row, admin_user):
    """令牌永不过期，所以「人走了」必须由用户状态表达 —— 停用立刻作废。"""
    with SessionLocal() as first:
        assert mcp_auth.token_can_propose(first, token_row.id, admin_user.id)

    from app.models.system import SysUser
    with SessionLocal() as s:
        user = s.scalar(select(SysUser).where(SysUser.id == admin_user.id))
        user.active = False
        s.commit()

    with SessionLocal() as second:
        assert not mcp_auth.token_can_propose(
            second, token_row.id, admin_user.id)


def test_换了令牌不能命中别人的缓存(token_row, admin_user, db):
    """缓存键带 token_id 与 owner —— 另一枚令牌不能借前一枚的结论。"""
    other = McpToken(
        name="另一枚",
        user_id=admin_user.id,
        token_hash=uuid.uuid4().hex,
        enabled=False,
        can_propose_changes=True,
        can_propose_accounting_changes=True,
    )
    db.add(other)
    db.commit()
    db.refresh(other)

    with SessionLocal() as s:
        assert mcp_auth.token_can_propose(s, token_row.id, admin_user.id)
        assert not mcp_auth.token_can_propose(s, other.id, admin_user.id), (
            "停用的令牌不能命中另一枚可用令牌的缓存")


def test_令牌不属于本人时一律不可用(token_row, admin_user, db):
    """归属判据不能被缓存绕过 —— 传一个错的 owner 必须判成不可用。"""
    with SessionLocal() as s:
        assert mcp_auth.token_can_propose(s, token_row.id, admin_user.id)
        assert not mcp_auth.token_can_propose(
            s, token_row.id, admin_user.id + 999)


def test_缓存不会随调用次数一直涨(token_row, admin_user):
    """会话关掉之后它留下的条目必须被清掉 —— 否则这就是一个内存泄漏。

    **曾经的真缺陷。** 值里存的是会话本身（强引用），于是那个会话永远不会被
    GC：``_session_alive`` 恒为真、清理逻辑一次都不生效。实测连着调 120 次
    工具，两个字典都从 0 条涨到 120 条、**一个都没清掉**。改成弱引用之后会话
    一关就被回收，条目随之失效。
    """
    import gc

    mcp_auth._TOKEN_CURRENT_CACHE.clear()
    mcp_auth._READONLY_FLAG_CACHE.clear()
    for index in range(200):
        with SessionLocal() as s:
            mcp_auth.token_can_propose(s, token_row.id, admin_user.id)
            mcp_auth.is_readonly_all_books(s, admin_user.id)
        # 周期性回收，避免整轮测试把 200 个会话全堆进老年代 —— 这条用例验的是
        # 「缓存不持有强引用」，不是「CPython 什么时候才肯回收」。真持有强引用
        # 的话，collect 多少次都不会掉，断言仍然会失败。
        if index % 25 == 24:
            gc.collect()
    gc.collect()
    with SessionLocal() as s:
        mcp_auth.token_can_propose(s, token_row.id, admin_user.id)
        mcp_auth.is_readonly_all_books(s, admin_user.id)
    gc.collect()
    gc.collect()
    token_entries = mcp_auth._TOKEN_CURRENT_CACHE
    flag_entries = mcp_auth._READONLY_FLAG_CACHE
    left = len(token_entries) + len(flag_entries)
    alive = (sum(1 for ref, _row in token_entries.values() if ref() is not None)
             + sum(1 for ref, _flag in flag_entries.values() if ref() is not None))
    assert left < 128, (
        f"200 次调用之后还留着 {left} 条（其中 {alive} 条的会话仍活着）："
        "会话关了却不清理，等于内存泄漏")
