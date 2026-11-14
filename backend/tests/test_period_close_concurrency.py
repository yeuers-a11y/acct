"""结账与「按 ord 升序加锁」的路径并发时不能死锁（真实 PostgreSQL 双会话）。

**为什么必须真双会话**：这组用例证明的是**行锁的获取顺序** —— 只有两个
真实事务各攥一把锁、互相等，才会出现 PostgreSQL 的死锁检测。SQLite 没有
行级锁，mock 也造不出「另一个事务持锁未提交」的状态。

**背景**：全项目的期间锁都是 ``ord`` 升序（整理、结转、记账、MCP 直接执行
都是按升序）。网页结账以前是「先锁目标期、再锁整条链」—— 反的。与升序的
路径同时动一个账套时：一条攥着 1 月等 2 月，另一条攥着 2 月等 1 月 → 成环，
PostgreSQL 一秒后判定死锁并打断一条事务（网页侧变成 500，AI 侧拿到不透明
的 internal_error）。

现在结账也按升序锁整条链 → 两条路要等的锁顺序一致 → 只会等，不会成环。
"""
from __future__ import annotations

import threading

import pytest
from sqlalchemy import select, text

from app.accounting import periods as svc_periods
from app.core.db import SessionLocal
from app.models import Period, SysUser


def _run_in_thread(fn):
    """在独立会话里跑 fn；返回 (线程, 完成事件, 异常列表)。"""
    done = threading.Event()
    errors: list[BaseException] = []

    def runner():
        session = SessionLocal()
        try:
            fn(session)
            session.commit()
        except BaseException as exc:  # noqa: BLE001 —— 测试要把异常带回主线程
            errors.append(exc)
            session.rollback()
        finally:
            session.close()
            done.set()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return thread, done, errors


def test_结账与升序期间锁并发不成环(db, book, admin_user, periods):
    """升序的路径攥着 1 月时，网页结账应当**等**，而不是攥住 2 月反过来等它。"""
    p1, p2 = periods[1], periods[2]
    p2_id, user_id = p2.id, admin_user.id

    other = SessionLocal()
    try:
        # 模拟升序那条路：先锁 1 月（升序的第一把），攥着不提交。
        other.execute(
            select(Period.id).where(Period.id == p1.id).with_for_update()).all()
        # 万一真的成环，这里会等到 PostgreSQL 的死锁检测（1 秒）而不是永远挂着。
        other.execute(text("SET LOCAL lock_timeout = '8s'"))

        def close_in_thread(session):
            target = session.get(Period, p2_id)
            actor = session.get(SysUser, user_id)
            svc_periods.close_period(session, target, actor,
                                     auto_post=False, commit=False)

        thread, done, errors = _run_in_thread(close_in_thread)
        assert not done.wait(1.0), (
            "结账没有等锁 —— 并发保护没生效，这一组就测不出锁序")

        # 现在去拿 2 月。老顺序里结账线程已经攥住了 2 月 → 这里成环 →
        # PostgreSQL 判定死锁，把这条语句打断；升序时 2 月没人攥，直接拿到。
        other.execute(
            select(Period.id).where(Period.id == p2.id).with_for_update()).all()
        other.commit()
    finally:
        other.close()

    assert done.wait(20.0), "结账在对方提交后仍未完成"
    thread.join(timeout=1.0)
    assert not any("deadlock" in str(e).lower() for e in errors), (
        f"并发结账被判死锁：{errors}")
