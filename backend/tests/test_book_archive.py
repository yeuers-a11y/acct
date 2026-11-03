"""账套归档（迁移 0050 引入的那套机制）的行为钉桩。"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.accounting import archive
from app.accounting.periods import create_periods
from app.models import Book, SysUser, UserBook


def _books(db, user, count: int) -> list[Book]:
    """给同一个用户造几本账（只铺期间，不装科目表 —— 排序与归档都不看科目）。"""
    out: list[Book] = []
    for _ in range(count):
        tag = uuid.uuid4().hex[:8]
        b = Book(company_name=f"公司{tag}", name=f"账套{tag}",
                 start_year=2026, start_month=1)
        db.add(b)
        db.flush()
        create_periods(db, b)
        db.add(UserBook(user_id=user.id, book_id=b.id, role="OWNER"))
        out.append(b)
    db.commit()
    for b in out:
        db.refresh(b)
    return out


@pytest.fixture
def six_books(db, admin_user):
    return _books(db, admin_user, 6)


def _ids(client, headers) -> list[int]:
    r = client.get("/api/books", headers=headers)
    assert r.status_code == 200, r.text
    return [b["id"] for b in r.json()]


def _reorder(client, headers, ids, moved=None):
    r = client.put("/api/books/order",
                   json={"book_ids": list(ids), "moved_book_id": moved},
                   headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _toggle(client, headers, order, moved):
    """把 moved 在首尾之间来回挪一次。

    每次提交都得是**一次真正的顺序变化** —— 同样的顺序再提交一遍，
    位移全是 0，什么都不会被记。
    """
    rest = [i for i in order if i != moved]
    new = rest + [moved] if order.index(moved) == 0 else [moved] + rest
    _reorder(client, headers, new, moved=moved)
    return new


def _link(db, user_id, book_id) -> UserBook:
    return db.scalar(select(UserBook).where(
        UserBook.user_id == user_id, UserBook.book_id == book_id))


def _hits(db, user_id, book_id) -> int:
    link = _link(db, user_id, book_id)
    return int(link.archive_hits or 0)


def _archived(db, user_id, book_id) -> bool:
    return bool(_link(db, user_id, book_id).archived)


def _expire_session(db, user_id) -> None:
    user = db.get(SysUser, user_id)
    user.archive_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()


# ---------------------------------------------------------------------------


def test_攒够次数就收起来_没攒够不收(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    for _ in range(4):
        order = _toggle(client, auth, order, moved)
    assert not _archived(db, admin_user.id, moved)
    assert _hits(db, admin_user.id, moved) == 4

    _toggle(client, auth, order, moved)
    assert _archived(db, admin_user.id, moved)


def test_窗口外的次数不算(client, auth, db, admin_user, six_books, monkeypatch):
    """第 1 次与第 5 次隔得比窗口长 → 不收起来。"""
    order = _ids(client, auth)
    moved = order[0]

    clock = {"t": datetime(2026, 3, 1, 10, 0, tzinfo=timezone.utc)}
    monkeypatch.setattr(archive, "utcnow", lambda: clock["t"])

    order = _toggle(client, auth, order, moved)
    for _ in range(4):
        clock["t"] += timedelta(seconds=200)
        order = _toggle(client, auth, order, moved)

    assert not _archived(db, admin_user.id, moved)
    assert _hits(db, admin_user.id, moved) == 1


def test_一次拖拽只记在动得最远的那本上(client, auth, db, admin_user, six_books):
    """把第 1 本拖到末尾：它挪了 5 格，被挤开的每本只挪 1 格。
    只有前者被记一次，其余一本都不记。"""
    order = _ids(client, auth)
    dragged = order[0]
    others = order[1:]

    _reorder(client, auth, others + [dragged], moved=dragged)

    assert _hits(db, admin_user.id, dragged) == 1
    for book_id in others:
        assert _hits(db, admin_user.id, book_id) == 0
    assert not _archived(db, admin_user.id, dragged)


def test_报了一本没动过的账套不计数(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    # [a, b, c] → [a, c, b]：a 原地未动。
    a, b, c = order[0], order[1], order[2]
    _reorder(client, auth, [a, c, b], moved=a)
    assert _hits(db, admin_user.id, a) == 0


def test_报了一本只是被挤开的账套不计数(client, auth, db, admin_user, six_books):
    """被挤开的那本只挪了 1 格，动得最远的那本挪了 5 格 —— 报被挤开的那个不算。"""
    order = _ids(client, auth)
    dragged = order[0]
    displaced = order[1]
    rest = order[1:]

    _reorder(client, auth, rest + [dragged], moved=displaced)

    assert _hits(db, admin_user.id, displaced) == 0
    assert _hits(db, admin_user.id, dragged) == 0


def test_报了别人的账套不计数也不回显(client, auth, db, admin_user, six_books,
                                      plain_user):
    ids = _ids(client, auth)
    moved = ids[0]
    rest = ids[1:]
    other = _books(db, plain_user, 1)[0]

    payload = _reorder(client, auth, rest + [moved], moved=other.id)

    assert other.id not in payload["book_ids"]
    assert _hits(db, admin_user.id, moved) == 0
    assert other.id not in _ids(client, auth)


def test_mcp那边照样看得见(client, auth, db, admin_user, six_books):
    """MCP 不在这套机制的作用范围内 —— 收着的账套在 MCP 清单里照旧出现。"""
    from app.mcp import auth as mcp_auth
    from tests.mcp_helpers import call_tool, make_principal

    ids = _ids(client, auth)
    moved = ids[0]
    _archive(client, auth, db, admin_user, moved)
    assert _archived(db, admin_user.id, moved)

    result = call_tool("list_books", principal=make_principal(user_id=admin_user.id))
    assert moved in [item["id"] for item in result["items"]]

    listed = mcp_auth.books_of_user(db, admin_user.id)
    assert moved in [item["id"] for item in listed]


def test_相邻对调算在动的那本上(client, auth, db, admin_user, six_books):
    """键盘挪一格：两本各挪 1 格，谁在动算谁的。"""
    ids = _ids(client, auth)
    a, b = ids[0], ids[1]
    rest = ids[2:]

    _reorder(client, auth, [b, a] + rest, moved=a)

    assert _hits(db, admin_user.id, a) == 1
    assert _hits(db, admin_user.id, b) == 0


def _archive(client, auth, db, admin_user, book_id):
    """把一本账攒到收起来。"""
    order = _ids(client, auth)
    for _ in range(5):
        order = _toggle(client, auth, order, book_id)
    assert _archived(db, admin_user.id, book_id)


def test_收起来之后默认列表里没有它(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    assert moved not in _ids(client, auth)

    r = client.post("/api/books/archive-session", headers=auth)
    assert r.status_code == 201, r.text
    listed = client.get("/api/books/archived", headers=auth)
    assert listed.status_code == 200, listed.text
    assert moved in [b["id"] for b in listed.json()]


def test_会话没了就读不到那一批(client, auth, db, admin_user, six_books):
    r = client.get("/api/books/archived", headers=auth)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == archive.ARCHIVE_EXPIRED_CODE


def test_会话没了就读不到那本账(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    _expire_session(db, admin_user.id)
    r = client.get(f"/api/books/{moved}", headers=auth)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == archive.ARCHIVE_EXPIRED_CODE


def test_会话没了报表模板那条路也读不到(client, auth, db, admin_user, six_books):
    """报表模板的写路径走的是另一套授权查询 —— 收着的账套在会话过期后同样进不去。"""
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    _expire_session(db, admin_user.id)
    r = client.post("/api/reports/templates",
                    json={"code": "T", "name": "T", "type": "BALANCE_SHEET"},
                    params={"book_id": moved}, headers=auth)
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == archive.ARCHIVE_EXPIRED_CODE


def test_会话还在就读得到而且会话被续期(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    client.post("/api/books/archive-session", headers=auth)
    db.expire_all()
    before = db.get(SysUser, admin_user.id).archive_until

    r = client.get(f"/api/books/{moved}", headers=auth)
    assert r.status_code == 200, r.text

    db.expire_all()
    after = db.get(SysUser, admin_user.id).archive_until
    assert after >= before


def test_只影响本人(client, auth, plain_auth, db, admin_user, plain_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    db.add(UserBook(user_id=plain_user.id, book_id=moved, role="VIEWER"))
    db.commit()

    assert moved not in _ids(client, auth)
    assert moved in _ids(client, plain_auth)


def test_放回列表是幂等的_计数也一起清零(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    r = client.delete(f"/api/books/{moved}/archive", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["was_archived"] is True

    db.expire_all()
    assert not _archived(db, admin_user.id, moved)
    assert _hits(db, admin_user.id, moved) == 0

    r2 = client.delete(f"/api/books/{moved}/archive", headers=auth)
    assert r2.status_code == 200, r2.text
    assert r2.json()["was_archived"] is False


def test_只有本人能放回自己的那一行(client, auth, plain_auth, db, admin_user,
                                   plain_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    db.add(UserBook(user_id=plain_user.id, book_id=moved, role="VIEWER"))
    db.commit()

    r = client.delete(f"/api/books/{moved}/archive", headers=plain_auth)
    assert r.status_code == 200, r.text
    assert r.json()["was_archived"] is False
    db.expire_all()
    assert _archived(db, admin_user.id, moved)


def test_切到没收着的账之后会话立刻作废(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    client.post("/api/books/archive-session", headers=auth)
    assert client.get(f"/api/books/{moved}", headers=auth).status_code == 200

    r = client.delete("/api/books/archive-session", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["was_open"] is True

    again = client.get(f"/api/books/{moved}", headers=auth)
    assert again.status_code == 403, again.text
    assert again.json()["detail"]["code"] == archive.ARCHIVE_EXPIRED_CODE


def test_作废会话是幂等的(client, auth):
    r = client.delete("/api/books/archive-session", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["was_open"] is False


def test_阈值是下发的(client, auth):
    r = client.get("/api/books/archive-limits", headers=auth)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["tap_count"] == archive.TAP_COUNT
    assert body["tap_window_ms"] == archive.TAP_WINDOW_MS
    assert body["tap_min_gap_ms"] == archive.TAP_MIN_GAP_MS
    assert body["session_seconds"] == archive.ARCHIVE_SESSION_SECONDS


def test_启动上下文里带着收着的数量(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    _archive(client, auth, db, admin_user, moved)

    r = client.get("/api/bootstrap", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["archived_count"] == 1


def test_排序回执里带着收着的数量(client, auth, db, admin_user, six_books):
    order = _ids(client, auth)
    moved = order[0]
    payload = _reorder(client, auth, order[1:] + [moved], moved=moved)
    assert payload["archived_count"] == 0


def test_归属判定是纯函数():
    assert archive.attribute_move([1, 2, 3], [2, 3, 1], 1) is True
    assert archive.attribute_move([1, 2, 3], [2, 3, 1], 2) is False
    assert archive.attribute_move([1, 2, 3], [2, 3, 1], None) is False
    assert archive.attribute_move([1, 2, 3], [1, 2, 3], 1) is False
    # 相邻对调：两本并列最大，都算数
    assert archive.attribute_move([1, 2, 3], [2, 1, 3], 1) is True
    assert archive.attribute_move([1, 2, 3], [2, 1, 3], 2) is True


def test_模型与库一致(db):
    """四列都在，且类型对得上。"""
    from sqlalchemy import inspect

    insp = inspect(db.get_bind())
    ub = {c["name"]: c for c in insp.get_columns("sys_user_book")}
    assert "archived" in ub and "archive_hits" in ub and "archive_at" in ub
    assert ub["archived"]["type"].python_type is bool
    assert ub["archive_hits"]["type"].python_type is int
    assert ub["archive_at"]["type"].python_type is datetime

    su = {c["name"]: c for c in insp.get_columns("sys_user")}
    assert "archive_until" in su
    assert su["archive_until"]["type"].python_type is datetime
