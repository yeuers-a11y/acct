"""报表结果落库必须与页面采用同一舍入口径。"""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select

from app.models import ReportCell, ReportResult, ReportTemplate


def test_报表落库与页面同口径(client, auth, db, book, periods):
    template = db.scalar(
        select(ReportTemplate).where(ReportTemplate.code == "BALANCE_SHEET")
    )
    assert template is not None
    cell = db.scalar(select(ReportCell).where(
        ReportCell.template_id == template.id,
        ReportCell.row_no == 2,
        ReportCell.col_no == 3,
    ))
    assert cell is not None
    original = cell.formula
    cell.formula = "0.005"
    db.commit()

    try:
        rendered = client.get(f"/api/reports/{template.id}/render", headers=auth,
                              params={"book_id": book.id,
                                      "period_id": periods[1].id})
        assert rendered.status_code == 200, rendered.text
        row = next(item for item in rendered.json()["rows"]
                   if item["row_no"] == 2)
        shown = next(item for item in row["cells"] if item["col_no"] == 3)
        assert shown["value"] == "0.01"

        saved = client.post(f"/api/reports/{template.id}/persist", headers=auth,
                            params={"book_id": book.id,
                                    "period_id": periods[1].id})
        assert saved.status_code == 200, saved.text
        db.expire_all()
        result = db.scalar(select(ReportResult).where(
            ReportResult.template_id == template.id,
            ReportResult.book_id == book.id,
            ReportResult.period_id == periods[1].id,
            ReportResult.row_no == 2,
            ReportResult.col_no == 3,
        ))
        assert result is not None
        assert result.value == Decimal("0.01")
    finally:
        cell.formula = original
        db.commit()
