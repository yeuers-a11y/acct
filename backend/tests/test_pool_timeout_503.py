"""连接池排空回 503 + Retry-After，**不是 500**（2026-11-08）。

``DB_POOL_TIMEOUT``（5 秒）到点时 SQLAlchemy 抛 ``sqlalchemy.exc.TimeoutError``，
它**不是** ``DBAPIError`` —— 没有这个处理器，它就落到 Starlette 兜底，回 500。

区别是用户体感：500 是「系统坏了，刚记的账还在不在？」，
503 是「忙，等两秒」。这条用例钉住路由注册本身：有人把处理器删了、或者
挪到会把异常类型接歪的地方，这里立刻红。
"""
from __future__ import annotations

import types

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.core.db import get_db
from app.main import app


@pytest.fixture
def exhausted_pool(client):
    """让 ``get_db`` 依赖直接抛池超时 —— 不真的把池子吃干。"""
    def boom():
        raise PoolTimeoutError("QueuePool limit of size 5 overflow 5 reached, "
                               "connection timed out, timeout 5.00")
    app.dependency_overrides[get_db] = boom
    try:
        yield client
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_池超时回503并带Retry_After(exhausted_pool, caplog):
    r = exhausted_pool.get("/api/books")          # 任何依赖 get_db 的接口

    assert r.status_code == 503, r.text
    assert r.headers["retry-after"] == "2"
    assert "稍后重试" in r.json()["detail"]
    # 请求号要留在响应的头里，用户报障时能对上服务端日志
    assert r.headers["x-request-id"]
    assert any("连接池超时" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize("sqlstate", ["40001", "40P01", "55P03", "57014"])
def test_数据库瞬时冲突回503并提示稍后重试(client, caplog, sqlstate):
    orig = RuntimeError("deadlock detected; internal table voucher")
    orig.sqlstate = sqlstate
    orig.diag = types.SimpleNamespace(message_primary=str(orig))

    def boom():
        raise DBAPIError("SELECT 1", {}, orig)

    app.dependency_overrides[get_db] = boom
    try:
        r = client.get("/api/books")
    finally:
        app.dependency_overrides.pop(get_db, None)

    assert r.status_code == 503, r.text
    assert r.headers["retry-after"] == "2"
    assert r.headers["x-request-id"]
    assert "稍后重试" in r.json()["detail"]
    assert "deadlock" not in r.text
    assert sqlstate not in r.text
    assert any(
        "数据库瞬时冲突" in rec.getMessage() and f"sqlstate={sqlstate}" in rec.getMessage()
        for rec in caplog.records
    )
