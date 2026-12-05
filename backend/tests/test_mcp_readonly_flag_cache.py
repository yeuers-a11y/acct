"""``auth.is_readonly_all_books`` 的请求内缓存：同一次请求只查一次，且**不串账号**。

**为什么需要它。** 一次工具调用里「这个账号是不是全局只读查询账号」会被问
好几遍（``accessible_books`` 一遍、每个查不到授权行的 ``require_book`` 又一遍），
而这个标记**在同一个事务快照里不可能变**。

**为什么按会话缓存是安全的。** 缓存的作用域是**会话**、不是时间：改这个标记
之后的下一次调用立刻按新值判 —— 跨请求一律重查。

**为什么键里必须带 user_id。** 缓存的值是「**某一个**账号的标记」。同一个会话
里问第二个账号时若命中第一个账号的答案，等于给某个账号多开了「能看见全部账套」
的可见性 —— 这个标记决定的是**可见范围**，串了就是越权。
"""
from __future__ import annotations

import uuid

import pytest

from app.core.db import SessionLocal
from app.models.system import SysUser
from app.mcp import auth as mcp_auth


@pytest.fixture
def query_account(db):
    """一个「全局只读查询账号」（能看见全部账套、但只能读）。"""
    u = SysUser(
        username=f"query_{uuid.uuid4().hex[:10]}",
        password_hash="x",
        real_name="只读查询账号",
        active=True,
        is_readonly_all_books=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def test_同一会话里问两个账号不能串(query_account, admin_user):
    """键里少了 user_id 就会串：第二个账号拿到第一个账号的答案。"""
    with SessionLocal() as s:
        assert mcp_auth.is_readonly_all_books(s, query_account.id) is True
        assert mcp_auth.is_readonly_all_books(s, admin_user.id) is False
        # 顺序反过来再问一遍也不能串
        assert mcp_auth.is_readonly_all_books(s, admin_user.id) is False
        assert mcp_auth.is_readonly_all_books(s, query_account.id) is True

