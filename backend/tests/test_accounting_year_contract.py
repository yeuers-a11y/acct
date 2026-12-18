"""各类会计年度入口遵循同一组可建账年份。"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.accounting.mcp_actions import (
    CreateSubjectOp,
    DeleteSubjectOp,
    RecodeSubjectOp,
    RenameSubjectOp,
)
from tests.mcp_helpers import call_tool, make_principal


def test_invoice_batch_query_accepts_supported_book_years(client, auth, book):
    response = client.get(
        f"/api/books/{book.id}/invoices/batches",
        headers=auth,
        params={"year": 1998, "month": 1},
    )

    assert response.status_code == 200

    rejected = client.get(
        f"/api/books/{book.id}/invoices/batches",
        headers=auth,
        params={"year": 10000, "month": 1},
    )
    assert rejected.status_code == 422


def test_invoice_year_max_december_stays_inside_python_date(
    client, auth, book
):
    params = {"year": 9999, "month": 12}
    for endpoint in ("batches", "unmatched"):
        response = client.get(
            f"/api/books/{book.id}/invoices/{endpoint}",
            headers=auth,
            params=params,
        )
        assert response.status_code == 200, response.text


def test_subject_operation_years_match_global_boundary():
    cases = [
        (CreateSubjectOp, {
            "action": "create_subject", "code": "1001",
            "name": "年度边界科目", "category": "ASSET",
        }),
        (RenameSubjectOp, {
            "action": "rename_subject", "subject_id": 1, "name": "新名称",
        }),
        (RecodeSubjectOp, {
            "action": "recode_subject", "subject_id": 1, "code": "1002",
        }),
        (DeleteSubjectOp, {
            "action": "delete_subject", "subject_id": 1,
        }),
    ]

    for model, fields in cases:
        for valid_year in (1998, 9999):
            parsed = model(year=valid_year, **fields)
            assert parsed.year == valid_year
        for invalid_year in (1899, 10000):
            with pytest.raises(ValidationError):
                model(year=invalid_year, **fields)


def test_search_vouchers_multi_year_accepts_global_boundary(
    book, admin_user
):
    principal = make_principal(
        user_id=admin_user.id, username=admin_user.username)

    out = call_tool(
        "search_vouchers",
        principal,
        book_id=book.id,
        years=[1998, 9999],
    )

    assert out["total"] == 0
    assert out["years_searched"] == [1998, 9999]
