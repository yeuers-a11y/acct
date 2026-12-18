"""HTTP 会计年度与 MCP 使用同一个语义边界。"""
from __future__ import annotations

import pytest


@pytest.mark.parametrize(
    "path",
    [
        "/subjects",
        "/dashboard",
        "/openings",
        "/init",
    ],
)
def test_http_year_query_rejects_out_of_range(client, auth, book, path):
    response = client.get(
        f"/api/books/{book.id}{path}?year=10000",
        headers=auth,
    )

    assert response.status_code == 422


def test_http_year_query_rejects_before_1900(client, auth, book):
    response = client.get(
        f"/api/books/{book.id}/dashboard?year=1899",
        headers=auth,
    )

    assert response.status_code == 422


def test_subject_body_year_rejects_out_of_range(client, auth, book):
    response = client.post(
        f"/api/books/{book.id}/subjects",
        headers=auth,
        json={
            "code": "9998",
            "name": "年度边界测试科目",
            "category": "ASSET",
            "year": 10000,
        },
    )

    assert response.status_code == 422
