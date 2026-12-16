from __future__ import annotations

import threading
import time
import uuid

from fastapi import HTTPException
from starlette.requests import Request
from sqlalchemy import select

from app.api import system as system_api
from app.api.system import BookLinkIn
from app.core.db import SessionLocal
from app.models import Book, SysUser, UserBook


def _user(admin: bool) -> SysUser:
    name = f"race_{uuid.uuid4().hex[:10]}"
    return SysUser(
        username=name, password_hash="x", real_name=name,
        active=True, is_admin=admin,
    )


def _book(name: str) -> Book:
    return Book(
        company_name=f"并发公司 {uuid.uuid4().hex[:6]}",
        name=name, start_year=2026, start_month=1,
    )


def _request() -> Request:
    return Request({
        "type": "http", "method": "PUT", "path": "/api/system/users/0/books",
        "headers": [], "query_string": b"", "scheme": "http", "root_path": "",
        "server": ("test", 80), "client": ("test", 1), "app": None,
    })


def test_并发整份替换授权不能合并出谁都没提交的权限(db, monkeypatch):
    """两次整份替换必须串行，最终结果要恰好等于后一次提交的清单。"""
    actor, target, keeper = _user(True), _user(False), _user(False)
    books_a, books_b, books_c, books_d = _book("A"), _book("B"), _book("C"), _book("D")
    db.add_all([actor, target, keeper, books_a, books_b, books_c, books_d])
    db.flush()
    db.add_all([
        UserBook(user_id=target.id, book_id=books_a.id, role="OWNER"),
        UserBook(user_id=target.id, book_id=books_b.id, role="OWNER"),
        *[
            UserBook(user_id=keeper.id, book_id=book.id, role="VIEWER")
            for book in (books_a, books_b, books_c, books_d)
        ],
    ])
    db.commit()

    first_entered, release = threading.Event(), threading.Event()
    calls_lock = threading.Lock()
    calls = [0]
    real_apply = system_api._apply_links

    def parked_apply(session, user, links):
        with calls_lock:
            calls[0] += 1
            number = calls[0]
        if number == 1:
            first_entered.set()
            assert release.wait(10), "第一条授权没有等到放行"
        return real_apply(session, user, links)

    monkeypatch.setattr(system_api, "_apply_links", parked_apply)
    results = [None, None]

    def replace(index, book_ids):
        try:
            with SessionLocal() as session:
                current_actor = session.get(SysUser, actor.id)
                system_api.set_books(
                    target.id,
                    [BookLinkIn(book_id=book_id, role="OWNER") for book_id in book_ids],
                    _request(), user=current_actor, db=session, _mfa=current_actor,
                )
            results[index] = "ok"
        except BaseException as exc:  # noqa: BLE001 - 线程里带回主线程再断言
            results[index] = exc

    first = threading.Thread(
        target=replace, args=(0, [books_a.id, books_c.id]))
    first.start()
    try:
        assert first_entered.wait(10), "第一次替换没有进入写阶段"
        second = threading.Thread(
            target=replace, args=(1, [books_b.id, books_d.id]))
        second.start()
        time.sleep(0.3)
        assert calls[0] == 1, "第二次替换在第一次未提交时就进入了写阶段"
    finally:
        release.set()
    first.join(20)
    second.join(20)

    assert results == ["ok", "ok"], results
    db.expire_all()
    final = set(db.scalars(
        select(UserBook.book_id).where(UserBook.user_id == target.id)
    ).all())
    assert final == {books_b.id, books_d.id}


def test_并发删除彼此不会把最后一个管理员一起删光(db, monkeypatch):
    """两次删除各自看到的另一个管理员，都必须是已经提交后的状态。"""
    first_admin, second_admin = _user(True), _user(True)
    db.add_all([first_admin, second_admin])
    db.commit()

    first_entered, release = threading.Event(), threading.Event()
    calls_lock = threading.Lock()
    calls = [0]
    real_count = system_api._active_admin_count

    def parked_count(*args, **kwargs):
        count = real_count(*args, **kwargs)
        with calls_lock:
            calls[0] += 1
            number = calls[0]
        if number == 1:
            first_entered.set()
            assert release.wait(10), "第一次删除没有等到放行"
        return count

    monkeypatch.setattr(system_api, "_active_admin_count", parked_count)
    results = [None, None]

    def delete_as(index, actor_id, target_id):
        try:
            with SessionLocal() as session:
                actor = session.get(SysUser, actor_id)
                system_api.delete_user(
                    target_id, user=actor, db=session, _mfa=actor)
            results[index] = 200
        except HTTPException as exc:
            results[index] = exc.status_code
        except BaseException as exc:  # noqa: BLE001
            results[index] = exc

    first = threading.Thread(
        target=delete_as, args=(0, first_admin.id, second_admin.id))
    first.start()
    try:
        assert first_entered.wait(10), "第一次删除没有进入管理员计数"
        second = threading.Thread(
            target=delete_as, args=(1, second_admin.id, first_admin.id))
        second.start()
        time.sleep(0.3)
        assert calls[0] == 1, "第二次删除在第一次未提交时就复核了管理员数量"
    finally:
        release.set()
    first.join(20)
    second.join(20)

    assert results == [200, 409], results
    db.expire_all()
    active_admins = db.scalars(
        select(SysUser.id).where(SysUser.is_admin.is_(True), SysUser.active.is_(True))
    ).all()
    assert active_admins == [first_admin.id]
