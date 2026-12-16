"""并发 fork 内置报表模板：唯一索引兜底不能变成 500（真实 PostgreSQL 双会话）。"""
from __future__ import annotations

import threading

from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.models import Book, ReportTemplate, SysUser
from app.reports import design


def test_并发_fork_内置模板_只生成一份副本(db, book, admin_user, monkeypatch):
    baseline = db.scalar(select(ReportTemplate.id).where(
        ReportTemplate.code == "BALANCE_SHEET",
        ReportTemplate.book_id.is_(None)))
    assert baseline is not None
    db.commit()

    original = design._clone_skeleton
    first_inside = threading.Event()
    release = threading.Event()
    calls = 0

    def hooked(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            first_inside.set()
            if not release.wait(10):
                raise TimeoutError("第一条 fork 未被放行")
        return original(*args, **kwargs)

    monkeypatch.setattr(design, "_clone_skeleton", hooked)

    done = threading.Event()
    results: dict[str, dict] = {}
    errors: list[BaseException] = []

    def fork_in_thread(key: str):
        session = SessionLocal()
        try:
            ctx = design.ReportCtx(
                db=session, book=session.get(Book, book.id),
                user=session.get(SysUser, admin_user.id))
            results[key] = design.fork_template(ctx, baseline)
            session.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            session.rollback()
        finally:
            session.close()
            done.set()

    first = threading.Thread(target=fork_in_thread, args=("甲",), daemon=True)
    second = threading.Thread(target=fork_in_thread, args=("乙",), daemon=True)
    first.start()
    assert first_inside.wait(10)
    second.start()
    assert not done.wait(0.5), "第二个 fork 没有等待第一个事务的唯一索引锁"
    release.set()
    first.join(timeout=20)
    second.join(timeout=20)
    assert not first.is_alive() and not second.is_alive()

    assert not errors, errors
    assert results["甲"]["id"] == results["乙"]["id"]
    assert results["甲"]["forked"] is True
    assert results["乙"]["forked"] is False

    total = db.scalar(select(func.count()).select_from(ReportTemplate).where(
        ReportTemplate.book_id == book.id,
        ReportTemplate.code == "BALANCE_SHEET"))
    assert total == 1
