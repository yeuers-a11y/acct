"""凭证导入暂存包的历史脏 JSON 不能让确认或作废变成 500。"""
from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models import ImportBatch, Voucher


@pytest.fixture
def make_batch(db, book, admin_user):
    def _make(payload) -> int:
        batch = ImportBatch(
            book_id=book.id,
            filename="损坏批次.xlsx",
            status="PENDING",
            total=0,
            ok_count=0,
            error_count=0,
            committed_count=0,
            payload=payload,
            message="",
            created_by=admin_user.username,
        )
        db.add(batch)
        db.commit()
        return batch.id

    return _make


def _import_voucher_count(db, book_id: int) -> int:
    db.expire_all()
    return db.scalar(
        select(func.count()).select_from(Voucher).where(
            Voucher.book_id == book_id,
            Voucher.source == "IMPORT",
        )
    ) or 0


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("坏数据", id="text"),
        pytest.param(17, id="number"),
        pytest.param(["坏数据"], id="array"),
    ],
)
def test_commit_rejects_non_object_payload(client, auth, db, book, make_batch, payload):
    batch_id = make_batch(payload)

    response = client.post(
        f"/api/books/{book.id}/vouchers/import/{batch_id}/commit",
        headers=auth,
    )

    assert response.status_code == 400, response.text
    assert "导入暂存数据已损坏" in response.text
    db.expire_all()
    batch = db.get(ImportBatch, batch_id)
    assert batch.status == "PENDING"
    assert batch.committed_count == 0
    assert _import_voucher_count(db, book.id) == 0


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"vouchers": "坏数据"}, id="voucher-list-text"),
        pytest.param({"vouchers": ["坏数据"]}, id="voucher-item-text"),
        pytest.param(
            {
                "vouchers": [{
                    "ok": True,
                    "voucher_date": "2026-01-05",
                    "entries": "坏数据",
                }],
            },
            id="entries-text",
        ),
        pytest.param(
            {
                "vouchers": [{
                    "ok": True,
                    "entries": [],
                }],
            },
            id="missing-date",
        ),
        pytest.param(
            {
                "vouchers": [{
                    "ok": True,
                    "voucher_date": "2026-01-05",
                    "entries": [{
                        "subject_code": "9999",
                        "direction": "DEBIT",
                        "amount": "100",
                    }],
                }],
            },
            id="missing-line-on-failure",
        ),
        pytest.param(
            {
                "vouchers": [{
                    "ok": True,
                    "voucher_date": "2026-01-05",
                    "entries": ["坏数据"],
                }],
            },
            id="entry-item-text",
        ),
    ],
)
def test_commit_rejects_broken_voucher_structure(
    client, auth, db, book, make_batch, payload
):
    batch_id = make_batch(payload)

    response = client.post(
        f"/api/books/{book.id}/vouchers/import/{batch_id}/commit",
        headers=auth,
    )

    assert response.status_code == 400, response.text
    assert "导入暂存数据已损坏" in response.text
    db.expire_all()
    batch = db.get(ImportBatch, batch_id)
    assert batch.status == "PENDING"
    assert batch.committed_count == 0
    assert _import_voucher_count(db, book.id) == 0


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("坏数据", id="text"),
        pytest.param(17, id="number"),
        pytest.param(["坏数据"], id="array"),
    ],
)
def test_discard_accepts_non_object_payload(client, auth, db, book, make_batch, payload):
    batch_id = make_batch(payload)

    response = client.post(
        f"/api/books/{book.id}/vouchers/import/{batch_id}/discard",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    db.expire_all()
    batch = db.get(ImportBatch, batch_id)
    assert batch.status == "DISCARDED"
    assert batch.payload == {
        "cleared": True,
        "total": 0,
        "ok": 0,
        "errors": [],
        "unknown_subjects": {},
        "unknown_headers": [],
        "journal": False,
        "footer_rows": 0,
    }


def test_discard_sanitizes_dirty_summary_fields(client, auth, db, book, make_batch):
    error = {"line": 2, "voucher_no": None, "errors": ["借贷不平衡"]}
    batch_id = make_batch({
        "vouchers": [{"ok": True}, {"ok": False}, "坏数据", 9],
        "errors": ["坏数据", error, 9],
        "unknown_subjects": "坏数据",
        "unknown_headers": ["科目", 7],
        "journal": "yes",
        "footer_rows": "坏数据",
    })

    response = client.post(
        f"/api/books/{book.id}/vouchers/import/{batch_id}/discard",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    db.expire_all()
    batch = db.get(ImportBatch, batch_id)
    assert batch.status == "DISCARDED"
    assert batch.payload["total"] == 2
    assert batch.payload["ok"] == 1
    assert batch.payload["errors"] == [error]
    assert batch.payload["unknown_subjects"] == {}
    assert batch.payload["unknown_headers"] == ["科目"]
    assert batch.payload["journal"] is True
    assert batch.payload["footer_rows"] == 0


def test_discard_keeps_valid_summary(client, auth, db, book, make_batch):
    error = {"line": 2, "voucher_no": "记0001", "errors": ["借贷不平衡"]}
    batch_id = make_batch({
        "vouchers": [{"ok": True}, {"ok": False}],
        "errors": [error],
        "unknown_subjects": {"9999": "不存在"},
        "unknown_headers": ["旧表头"],
        "journal": True,
        "footer_rows": 2,
    })

    response = client.post(
        f"/api/books/{book.id}/vouchers/import/{batch_id}/discard",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    db.expire_all()
    batch = db.get(ImportBatch, batch_id)
    assert batch.payload == {
        "cleared": True,
        "total": 2,
        "ok": 1,
        "errors": [error],
        "unknown_subjects": {"9999": "不存在"},
        "unknown_headers": ["旧表头"],
        "journal": True,
        "footer_rows": 2,
    }


def test_valid_payload_still_commits(client, auth, db, book, make_batch):
    batch_id = make_batch({
        "vouchers": [{
            "ok": True,
            "line": 2,
            "voucher_date": "2026-01-05",
            "voucher_no": "记-1",
            "remark": "正常导入",
            "attachments": 0,
            "entries": [
                {
                    "subject_code": "1001",
                    "direction": "DEBIT",
                    "amount": "100",
                    "summary": "正常导入",
                },
                {
                    "subject_code": "5001",
                    "direction": "CREDIT",
                    "amount": "100",
                    "summary": "正常导入",
                },
            ],
        }],
    })

    response = client.post(
        f"/api/books/{book.id}/vouchers/import/{batch_id}/commit",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    db.expire_all()
    batch = db.get(ImportBatch, batch_id)
    assert batch.status == "COMMITTED"
    assert batch.committed_count == 1
    assert batch.payload["cleared"] is True
    assert _import_voucher_count(db, book.id) == 1
