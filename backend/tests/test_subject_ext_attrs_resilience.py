"""科目扩展属性 JSONB 的脏形状不能拖垮年度科目表复制与结转。"""
from __future__ import annotations

import pytest
from sqlalchemy import select

from app.accounting.years import copy_chart
from app.models import Subject


def _subject_of(db, book_id: int, year: int, code: str) -> Subject:
    row = db.scalar(select(Subject).where(
        Subject.book_id == book_id,
        Subject.year == year,
        Subject.code == code,
    ))
    assert row is not None
    return row


@pytest.mark.parametrize(
    "dirty",
    [
        ["坏数据"],
        "坏数据",
        17,
        [["转换为对象", "不该发生"]],
    ],
)
def test_copy_chart_normalizes_dirty_ext_attrs(db, book, subjects, dirty):
    source = subjects["1001"]
    source.ext_attrs = dirty
    db.commit()

    copied = copy_chart(db, book.id, 2026, 2027)
    db.commit()

    assert copied > 0
    target = _subject_of(db, book.id, 2027, "1001")
    assert target.ext_attrs == {}


def test_copy_chart_preserves_valid_ext_attrs(db, book, subjects):
    source = subjects["1001"]
    source.ext_attrs = {"custom": {"label": "项目辅助"}}
    db.commit()

    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    target = _subject_of(db, book.id, 2027, "1001")
    assert target.ext_attrs == {"custom": {"label": "项目辅助"}}
