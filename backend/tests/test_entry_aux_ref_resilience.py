"""分录辅助核算 JSONB 的脏形状不能拖垮读取、提案与凭证写入。"""
from __future__ import annotations

import uuid
from datetime import date

import pytest
from sqlalchemy import select, update

from app.accounting import mcp_proposals as proposal_svc
from app.accounting.vouchers import (create_voucher, split_voucher,
                                     update_voucher, version_token)
from app.core.config import settings
from app.mcp.auth import McpPrincipal
from app.models import Entry, McpToken, Voucher
from tests.test_mcp_auth import issue
from tests.test_mcp_self_service import call_tool


@pytest.fixture(autouse=True)
def _proposal_flags(monkeypatch):
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "http://localhost:5173")


def _make_voucher(db, book, subjects, admin_user, *, four_lines=False):
    entries = [
        {
            "subject_id": subjects["1001"].id,
            "direction": "DEBIT",
            "amount": "50.00",
            "summary": "借方",
            "aux_ref": {"project": "甲"},
        },
        {
            "subject_id": subjects["1002"].id,
            "direction": "CREDIT",
            "amount": "50.00",
            "summary": "贷方",
        },
    ]
    if four_lines:
        entries.extend([
            {
                "subject_id": subjects["1001"].id,
                "direction": "DEBIT",
                "amount": "30.00",
                "summary": "借方二",
            },
            {
                "subject_id": subjects["1002"].id,
                "direction": "CREDIT",
                "amount": "30.00",
                "summary": "贷方二",
            },
        ])
    voucher = create_voucher(
        db,
        book_id=book.id,
        user=admin_user,
        voucher_date=date(2026, 3, 8),
        entries=entries,
        remark="辅助核算容错",
        commit=True,
    )
    db.refresh(voucher)
    return voucher


def _set_aux_ref(db, *, voucher_id, line_no, value):
    db.execute(
        update(Entry)
        .where(Entry.voucher_id == voucher_id, Entry.line_no == line_no)
        .values(aux_ref=value)
    )
    db.commit()
    db.expire_all()


def _issue_and_token(client, auth, db, admin_user):
    name = f"辅助核算容错 {uuid.uuid4().hex[:8]}"
    plaintext = issue(client, auth, admin_user.id, name=name)
    db.expire_all()
    row = db.scalar(select(McpToken).where(McpToken.name == name))
    assert row is not None
    return plaintext, row


@pytest.mark.parametrize("dirty", [["坏数据"], "坏数据", 17])
def test_mcp_search_vouchers_ignores_dirty_aux_ref(
    client, auth, db, book, subjects, admin_user, dirty
):
    voucher = _make_voucher(db, book, subjects, admin_user)
    _set_aux_ref(
        db, voucher_id=voucher.id, line_no=1, value=dirty)
    plaintext, _token = _issue_and_token(client, auth, db, admin_user)

    status, result = call_tool(client, plaintext, "search_vouchers", {
        "book_id": book.id,
        "period_code": "2026-03",
        "include_entries": True,
    })

    assert status == 200, result
    assert len(result["items"]) == 1, result
    entry = result["items"][0]["entries"][0]
    assert "aux_ref" not in entry


@pytest.mark.parametrize("dirty", [["坏数据"], 17])
def test_mcp_proposal_update_ignores_dirty_aux_ref(
    client, auth, db, book, subjects, admin_user, dirty
):
    voucher = _make_voucher(db, book, subjects, admin_user)
    _set_aux_ref(
        db, voucher_id=voucher.id, line_no=1, value=dirty)
    _plaintext, token = _issue_and_token(client, auth, db, admin_user)
    voucher = db.get(Voucher, voucher.id)
    payload = proposal_svc.ProposalIn(
        book_id=book.id,
        period_code="2026-03",
        idempotency_key=uuid.uuid4().hex,
        reason="把同科目分录改个金额",
        operations=[{
            "action": "update_voucher",
            "voucher_id": voucher.id,
            "expected_version": version_token(voucher.updated_at),
            "voucher_date": "2026-03-08",
            "entries": [
                {
                    "subject_id": subjects["1001"].id,
                    "direction": "DEBIT",
                    "amount": "60.00",
                    "summary": "借方",
                },
                {
                    "subject_id": subjects["1002"].id,
                    "direction": "CREDIT",
                    "amount": "60.00",
                    "summary": "贷方",
                },
            ],
        }],
    )
    principal = McpPrincipal(
        user_id=admin_user.id,
        username=admin_user.username,
        token_id=token.id,
        token_name=token.name,
    )

    proposal = proposal_svc.create_proposal(principal, payload)

    assert proposal["status"] == "PENDING"
    response = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        headers=auth,
        json={
            "preview_digest": proposal["preview_digest"],
            "password": "admin123",
        },
    )
    assert response.status_code == 200, response.text
    db.expire_all()
    rows = db.scalars(select(Entry).where(
        Entry.voucher_id == voucher.id).order_by(Entry.line_no)).all()
    assert [row.aux_ref for row in rows] == [{}, {}]


@pytest.mark.parametrize("dirty", [["坏数据"], "坏数据", 17])
def test_create_voucher_normalizes_dirty_aux_ref(
    db, book, subjects, admin_user, dirty
):
    voucher = create_voucher(
        db,
        book_id=book.id,
        user=admin_user,
        voucher_date=date(2026, 3, 8),
        entries=[
            {
                "subject_id": subjects["1001"].id,
                "direction": "DEBIT",
                "amount": "50.00",
                "summary": "借方",
                "aux_ref": dirty,
            },
            {
                "subject_id": subjects["1002"].id,
                "direction": "CREDIT",
                "amount": "50.00",
                "summary": "贷方",
            },
        ],
        commit=True,
    )

    db.expire_all()
    rows = db.scalars(select(Entry).where(
        Entry.voucher_id == voucher.id).order_by(Entry.line_no)).all()
    assert [row.aux_ref for row in rows] == [{}, {}]


def test_update_voucher_normalizes_dirty_aux_ref(
    db, book, subjects, admin_user
):
    voucher = _make_voucher(db, book, subjects, admin_user)
    update_voucher(
        db,
        voucher,
        admin_user,
        {
            "entries": [
                {
                    "subject_id": subjects["1001"].id,
                    "direction": "DEBIT",
                    "amount": "60.00",
                    "summary": "借方",
                    "aux_ref": ["坏数据"],
                },
                {
                    "subject_id": subjects["1002"].id,
                    "direction": "CREDIT",
                    "amount": "60.00",
                    "summary": "贷方",
                },
            ],
        },
        commit=True,
    )

    db.expire_all()
    rows = db.scalars(select(Entry).where(
        Entry.voucher_id == voucher.id).order_by(Entry.line_no)).all()
    assert [row.aux_ref for row in rows] == [{}, {}]


def test_split_voucher_normalizes_dirty_aux_ref(
    db, book, subjects, admin_user
):
    voucher = _make_voucher(db, book, subjects, admin_user, four_lines=True)
    _set_aux_ref(db, voucher_id=voucher.id, line_no=3, value=17)
    _set_aux_ref(db, voucher_id=voucher.id, line_no=4, value=["坏数据"])

    voucher = db.get(Voucher, voucher.id)
    result = split_voucher(db, voucher, admin_user, 2)
    created_id = result["created"].id

    db.expire_all()
    rows = db.scalars(select(Entry).where(
        Entry.voucher_id == created_id).order_by(Entry.line_no)).all()
    assert [row.aux_ref for row in rows] == [{}, {}]
