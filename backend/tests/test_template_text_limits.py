"""报表与打印模板中写入定长列的文本必须在入口挡住超长值。"""
from __future__ import annotations


def _print_template(client, auth, book) -> int:
    response = client.post(
        f"/api/books/{book.id}/print/templates",
        json={"scope": "VOUCHER", "name": "长度测试", "content": {}},
        headers=auth,
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _report_template(client, auth, book) -> int:
    response = client.post(
        f"/api/reports/templates?book_id={book.id}",
        json={"name": "长度测试", "base_code": None},
        headers=auth,
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_print_template_create_rejects_oversized_name(client, auth, book):
    response = client.post(
        f"/api/books/{book.id}/print/templates",
        json={"scope": "VOUCHER", "name": "长" * 129, "content": {}},
        headers=auth,
    )
    assert response.status_code == 422


def test_print_template_rename_rejects_oversized_name(client, auth, book):
    template_id = _print_template(client, auth, book)
    response = client.put(
        f"/api/books/{book.id}/print/templates/{template_id}",
        json={"name": "长" * 129},
        headers=auth,
    )
    assert response.status_code == 422


def test_report_template_rename_rejects_oversized_name(client, auth, book):
    template_id = _report_template(client, auth, book)
    response = client.patch(
        f"/api/reports/templates/{template_id}?book_id={book.id}",
        json={"name": "长" * 129},
        headers=auth,
    )
    assert response.status_code == 422


def test_report_row_add_rejects_oversized_label(client, auth, book):
    template_id = _report_template(client, auth, book)
    response = client.post(
        f"/api/reports/templates/{template_id}/rows?book_id={book.id}",
        json={"label": "长" * 129},
        headers=auth,
    )
    assert response.status_code == 422


def test_report_col_add_rejects_oversized_label(client, auth, book):
    template_id = _report_template(client, auth, book)
    response = client.post(
        f"/api/reports/templates/{template_id}/cols?book_id={book.id}",
        json={"label": "长" * 65},
        headers=auth,
    )
    assert response.status_code == 422


def test_report_row_update_rejects_oversized_label(client, auth, book):
    template_id = _report_template(client, auth, book)
    created = client.post(
        f"/api/reports/templates/{template_id}/rows?book_id={book.id}",
        json={"label": "长" * 128},
        headers=auth,
    )
    assert created.status_code == 200, created.text
    response = client.patch(
        f"/api/reports/templates/{template_id}/rows/1?book_id={book.id}",
        json={"label": "长" * 129},
        headers=auth,
    )
    assert response.status_code == 422


def test_report_col_update_rejects_oversized_label(client, auth, book):
    template_id = _report_template(client, auth, book)
    created = client.post(
        f"/api/reports/templates/{template_id}/cols?book_id={book.id}",
        json={"label": "长" * 64},
        headers=auth,
    )
    assert created.status_code == 201, created.text
    response = client.patch(
        f"/api/reports/templates/{template_id}/cols/2?book_id={book.id}",
        json={"label": "长" * 65},
        headers=auth,
    )
    assert response.status_code == 422
