"""审计快照 JSONB 的脏形状不能从查询接口原样透给调用方。"""
from __future__ import annotations

import uuid

import pytest

from app.models import AuditLog


def _add_log(db, book, admin_user, *, before, after) -> str:
    action = f"AUDIT_SNAPSHOT_{uuid.uuid4().hex[:8].upper()}"
    db.add(AuditLog(
        book_id=book.id,
        user_id=admin_user.id,
        username=admin_user.username,
        action=action,
        entity="test_snapshot",
        entity_id="1",
        detail="审计快照结构容错",
        before=before,
        after=after,
    ))
    db.commit()
    db.expire_all()
    return action


def _endpoints(book_id: int) -> tuple[str, str]:
    return (
        "/api/system/audit-logs?limit=500",
        f"/api/books/{book_id}/audit-logs?limit=200",
    )


def _find(client, auth, action: str, path: str) -> dict:
    response = client.get(path, headers=auth)
    assert response.status_code == 200, response.text
    return next(row for row in response.json() if row["action"] == action)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(17, "坏数据", id="scalars"),
        pytest.param(["坏数据"], [{"键": "值"}], id="arrays"),
        pytest.param({"键": "值"}, ["坏数据"], id="one-side-dirty"),
    ],
)
def test_audit_endpoints_drop_dirty_snapshots(
    client, auth, db, book, admin_user, before, after
):
    action = _add_log(
        db, book, admin_user, before=before, after=after)

    for path in _endpoints(book.id):
        item = _find(client, auth, action, path)
        if not isinstance(before, dict):
            assert item["before"] is None
        if not isinstance(after, dict):
            assert item["after"] is None


def test_audit_endpoints_preserve_valid_snapshots(
    client, auth, db, book, admin_user
):
    before = {"voucher_no": "记0001", "amounts": ["10.00", "20.00"]}
    after = {"voucher_no": "记0002", "deleted": True}
    action = _add_log(
        db, book, admin_user, before=before, after=after)

    for path in _endpoints(book.id):
        item = _find(client, auth, action, path)
        assert item["before"] == before
        assert item["after"] == after
