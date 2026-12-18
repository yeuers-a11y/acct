"""报表行样式的历史 JSONB 脏数据不能拖垮结构编辑与求值。"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import AuditLog, ReportRow, ReportTemplate
from app.reports import design


STRUCTURE = "UPDATE_REPORT_TEMPLATE_STRUCTURE"


@pytest.fixture
def tpl(client, auth, book):
    response = client.post(
        f"/api/reports/templates?book_id={book.id}",
        headers=auth,
        json={"name": "行样式容错测试表", "base_code": "BALANCE_SHEET"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _row(db, template_id: int, row_no: int) -> ReportRow:
    db.expire_all()
    row = db.scalar(select(ReportRow).where(
        ReportRow.template_id == template_id,
        ReportRow.row_no == row_no,
    ))
    assert row is not None
    return row


def _spoil_style(db, template_id: int, row_no: int, value) -> None:
    row = _row(db, template_id, row_no)
    row.style = value
    db.commit()


def _last_audit(db, book_id: int, action: str) -> AuditLog:
    db.expire_all()
    entry = db.scalar(
        select(AuditLog)
        .where(AuditLog.book_id == book_id, AuditLog.action == action)
        .order_by(AuditLog.id.desc())
    )
    assert entry is not None
    return entry


def _design_row(client, auth, book_id: int, template_id: int, row_no: int) -> dict:
    response = client.get(
        f"/api/reports/{template_id}/design?book_id={book_id}",
        headers=auth,
    )
    assert response.status_code == 200, response.text
    return next(row for row in response.json()["rows"] if row["row_no"] == row_no)


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param("坏样式", id="text"),
        pytest.param(17, id="number"),
        pytest.param(["坏样式"], id="array"),
    ],
)
def test_design_normalizes_non_object_style(client, auth, db, book, tpl, broken):
    _spoil_style(db, tpl, 2, broken)

    assert _design_row(client, auth, book.id, tpl, 2)["style"] == {}


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param("坏样式", id="text"),
        pytest.param(17, id="number"),
        pytest.param(["坏样式"], id="array"),
    ],
)
def test_update_row_ignores_non_object_stored_style(
    client, auth, db, book, tpl, broken
):
    _spoil_style(db, tpl, 2, broken)

    response = client.patch(
        f"/api/reports/templates/{tpl}/rows/2?book_id={book.id}",
        headers=auth,
        json={"label": "改名成功"},
    )

    assert response.status_code == 200, response.text
    assert _row(db, tpl, 2).label == "改名成功"
    entry = _last_audit(db, book.id, STRUCTURE)
    assert entry.before["style"] == {}
    assert entry.after["style"] == {}


def test_delete_row_ignores_non_object_stored_style(client, auth, db, book, tpl):
    _spoil_style(db, tpl, 4, "坏样式")

    response = client.delete(
        f"/api/reports/templates/{tpl}/rows/4?book_id={book.id}",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    entry = _last_audit(db, book.id, STRUCTURE)
    assert entry.before["style"] == {}


def test_copy_template_does_not_clone_non_object_style(client, auth, db, book, tpl):
    valid_style = dict(_row(db, tpl, 3).style)
    _spoil_style(db, tpl, 2, "坏样式")

    response = client.post(
        f"/api/reports/templates/{tpl}/copy?book_id={book.id}",
        headers=auth,
        json={},
    )

    assert response.status_code == 200, response.text
    new_id = response.json()["id"]
    assert _row(db, new_id, 2).style == {}
    assert _row(db, new_id, 3).style == valid_style


def test_render_normalizes_non_object_style(client, auth, db, book, periods, tpl):
    _spoil_style(db, tpl, 2, "坏样式")

    response = client.get(
        f"/api/reports/{tpl}/render",
        headers=auth,
        params={"book_id": book.id, "period_id": periods[1].id},
    )

    assert response.status_code == 200, response.text
    row = next(item for item in response.json()["rows"] if item["row_no"] == 2)
    assert row["style"] == {}


def test_delete_template_snapshot_normalizes_non_object_style(
    client, auth, db, book, tpl
):
    _spoil_style(db, tpl, 2, "坏样式")

    response = client.delete(
        f"/api/reports/templates/{tpl}?book_id={book.id}",
        headers=auth,
    )

    assert response.status_code == 200, response.text
    entry = _last_audit(db, book.id, "DELETE_REPORT_TEMPLATE")
    row = next(item for item in entry.before["rows"] if item["row_no"] == 2)
    assert row["style"] == {}


def test_style_merge_starts_from_empty_when_stored_style_is_broken(
    db, book, admin_user, tpl
):
    _spoil_style(db, tpl, 2, "坏样式")
    ctx = design.ReportCtx(db=db, book=book, user=admin_user)
    template = db.get(ReportTemplate, tpl)

    design.update_row(
        ctx,
        template,
        2,
        style={"label_right": "新标题"},
        style_merge=True,
    )
    db.commit()

    assert _row(db, tpl, 2).style == {"label_right": "新标题"}


def test_add_row_does_not_persist_non_object_style(db, book, admin_user, tpl):
    ctx = design.ReportCtx(db=db, book=book, user=admin_user)
    template = db.get(ReportTemplate, tpl)

    design.add_row(ctx, template, label="新行", style="坏样式")
    db.commit()

    assert _row(db, tpl, 34).style == {}
    entry = _last_audit(db, book.id, STRUCTURE)
    assert entry.after["style"] == {}
