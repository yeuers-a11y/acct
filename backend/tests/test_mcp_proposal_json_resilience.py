"""MCP 提案历史 JSONB 脏数据不能让列表、详情、确认或驳回返回 500。"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.mcp.auth import token_digest
from app.models import McpProposal, McpToken, Voucher


@pytest.fixture(autouse=True)
def _proposal_flags(monkeypatch):
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)


def _token(db, user, *, v1=True, v2=True):
    token = McpToken(
        name=f"提案测试令牌 {uuid.uuid4().hex[:6]}",
        token_hash=token_digest("mcp_" + uuid.uuid4().hex),
        user_id=user.id,
        enabled=True,
        can_propose_changes=v1,
        can_propose_accounting_changes=v2,
    )
    db.add(token)
    db.commit()
    db.refresh(token)
    return token


def _proposal(
    db,
    book,
    user,
    *,
    format_version=1,
    operations=None,
    dependencies=None,
    result=None,
    error=None,
    status="PENDING",
    token=None,
    digest="b" * 64,
):
    row = McpProposal(
        id=uuid.uuid4().hex,
        book_id=book.id,
        owner_user_id=user.id,
        source_token_id=token.id if token is not None else None,
        source_token_name=token.name if token is not None else "",
        period_code="2026-01",
        action_family="VOUCHER_EDIT" if format_version == 1 else "VOUCHER_DELETE",
        requires_password=True,
        password_reason="测试复核",
        idempotency_key=uuid.uuid4().hex,
        request_digest="a" * 64,
        format_version=format_version,
        reason="损坏数据容错测试",
        operations=[] if operations is None else operations,
        dependencies={} if dependencies is None else dependencies,
        result=result,
        error=error,
        preview_digest=digest,
        status=status,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
    )
    db.add(row)
    db.commit()
    return row.id


def _voucher_count(db, book_id: int) -> int:
    db.expire_all()
    return db.scalar(
        select(func.count()).select_from(Voucher).where(Voucher.book_id == book_id)
    ) or 0


@pytest.mark.parametrize(
    ("operations", "dependencies"),
    [
        pytest.param([], "坏数据", id="dependencies-text"),
        pytest.param([], 17, id="dependencies-number"),
        pytest.param(17, {}, id="operations-number"),
    ],
)
def test_list_summary_survives_broken_json(
    client, auth, db, book, admin_user, operations, dependencies
):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db, book, admin_user,
        operations=operations, dependencies=dependencies, token=token,
    )

    response = client.get(
        f"/api/books/{book.id}/mcp-proposals",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    item = next(row for row in response.json()["items"] if row["id"] == proposal_id)
    assert item["operations"] == []
    assert item["operations_truncated"] == 0
    assert item["periods"] == []
    assert item["can_confirm"] is False
    assert "损坏" in (item["blocked_reason"] or "")


def test_list_summary_ignores_broken_nested_periods(client, auth, db, book, admin_user):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db,
        book,
        admin_user,
        dependencies={
            "scope": {"periods": ["坏数据"]},
            "periods": {"1": "坏数据"},
            "period": "坏数据",
        },
        token=token,
    )

    response = client.get(
        f"/api/books/{book.id}/mcp-proposals",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    item = next(row for row in response.json()["items"] if row["id"] == proposal_id)
    assert item["periods"] == []
    assert item["can_confirm"] is False
    assert "损坏" in (item["blocked_reason"] or "")


def test_list_summary_flags_broken_v2_subject_dependencies(
    client, auth, db, book, admin_user
):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db,
        book,
        admin_user,
        format_version=2,
        dependencies={"subjects": {"1": {"delete_blockers": 17}}},
        token=token,
    )

    response = client.get(
        f"/api/books/{book.id}/mcp-proposals",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    item = next(row for row in response.json()["items"] if row["id"] == proposal_id)
    assert item["can_confirm"] is False
    assert "损坏" in (item["blocked_reason"] or "")


@pytest.mark.parametrize(
    ("operations", "dependencies"),
    [
        pytest.param([], "坏数据", id="dependencies-text"),
        pytest.param(["坏数据"], {}, id="operations-item-text"),
        pytest.param(
            [{
                "action": "delete_voucher",
                "voucher_id": [1],
                "before": "坏数据",
                "after": None,
            }],
            {},
            id="operation-nested-shape",
        ),
    ],
)
def test_detail_survives_broken_v1_payload(
    client, auth, db, book, admin_user, operations, dependencies
):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db, book, admin_user,
        operations=operations, dependencies=dependencies, token=token,
    )

    response = client.get(
        f"/api/books/{book.id}/mcp-proposals/{proposal_id}",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "PENDING"
    assert body["can_confirm"] is False
    assert "损坏" in (body["blocked_reason"] or "")
    assert all(isinstance(op, dict) for op in body["operations"])


def test_detail_survives_broken_v2_operations_and_dependencies(
    client, auth, db, book, admin_user
):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db,
        book,
        admin_user,
        format_version=2,
        operations=[
            {
                "action": "delete_voucher",
                "before": "坏数据",
                "after": "坏数据",
            },
            "坏数据",
        ],
        dependencies="坏数据",
        token=token,
    )

    response = client.get(
        f"/api/books/{book.id}/mcp-proposals/{proposal_id}",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["can_confirm"] is False
    assert "损坏" in (body["blocked_reason"] or "")
    assert len(body["operations"]) == 1
    assert body["operations"][0]["before"] is None
    assert body["operations"][0]["after"] is None


def test_result_error_and_order_warnings_are_normalized(
    client, auth, db, book, admin_user
):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db,
        book,
        admin_user,
        status="APPLIED",
        operations=[{"action": "delete_voucher", "before": {}, "after": {}}],
        dependencies={"order_warnings": "坏数据"},
        result=17,
        error=["坏数据"],
        token=token,
    )

    listed = client.get(
        f"/api/books/{book.id}/mcp-proposals",
        headers=auth,
    )
    assert listed.status_code == 200, listed.text
    item = next(row for row in listed.json()["items"] if row["id"] == proposal_id)
    assert item["error"] is None

    detail = client.get(
        f"/api/books/{book.id}/mcp-proposals/{proposal_id}",
        headers=auth,
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["result"] == []
    assert body["error"] is None
    assert "order_warnings" not in body


def test_reject_still_works_when_payload_is_broken(
    client, auth, db, book, admin_user
):
    proposal_id = _proposal(
        db,
        book,
        admin_user,
        operations=17,
        dependencies="坏数据",
        digest="c" * 64,
    )

    response = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal_id}/reject",
        headers=auth,
        json={"preview_digest": "c" * 64},
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "REJECTED"
    assert body["operations"] == []
    db.expire_all()
    assert db.get(McpProposal, proposal_id).status == "REJECTED"


@pytest.mark.parametrize(
    ("operations", "dependencies"),
    [
        pytest.param(17, {}, id="operations-number"),
        pytest.param([], {"subjects": "坏数据"}, id="subjects-text"),
    ],
)
def test_confirm_marks_broken_v1_payload_stale(
    client, auth, db, book, admin_user, operations, dependencies
):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db, book, admin_user,
        operations=operations, dependencies=dependencies, token=token,
        digest="d" * 64,
    )

    response = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal_id}/confirm",
        headers=auth,
        json={"preview_digest": "d" * 64, "password": "admin123"},
    )

    assert response.status_code == 409, response.text
    assert "损坏" in response.text
    db.expire_all()
    row = db.get(McpProposal, proposal_id)
    assert row.status == "STALE"
    assert row.error["code"] == "stale"
    assert "损坏" in row.error["message"]
    assert _voucher_count(db, book.id) == 0


def test_confirm_marks_broken_v1_remark_stale(
    client, auth, db, book, subjects, admin_user
):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db,
        book,
        admin_user,
        operations=[{
            "action": "create_voucher",
            "before": None,
            "after": {
                "voucher_date": "2026-01-05",
                "entries": [
                    {
                        "subject_id": subjects["1001"].id,
                        "direction": "DEBIT",
                        "amount": "1.00",
                    },
                    {
                        "subject_id": subjects["1002"].id,
                        "direction": "CREDIT",
                        "amount": "1.00",
                    },
                ],
                "remark": ["坏数据"],
            },
        }],
        token=token,
        digest="f" * 64,
    )

    response = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal_id}/confirm",
        headers=auth,
        json={"preview_digest": "f" * 64, "password": "admin123"},
    )

    assert response.status_code == 409, response.text
    assert "损坏" in response.text
    db.expire_all()
    row = db.get(McpProposal, proposal_id)
    assert row.status == "STALE"
    assert _voucher_count(db, book.id) == 0


def test_confirm_marks_broken_v2_dependencies_stale(
    client, auth, db, book, admin_user
):
    token = _token(db, admin_user)
    proposal_id = _proposal(
        db,
        book,
        admin_user,
        format_version=2,
        operations=[],
        dependencies=17,
        token=token,
        digest="e" * 64,
    )

    response = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal_id}/confirm",
        headers=auth,
        json={"preview_digest": "e" * 64, "password": "admin123"},
    )

    assert response.status_code == 409, response.text
    assert "损坏" in response.text
    db.expire_all()
    row = db.get(McpProposal, proposal_id)
    assert row.status == "STALE"
    assert row.error["code"] == "stale"
    assert _voucher_count(db, book.id) == 0
