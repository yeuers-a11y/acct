"""科目树不能出现由直接写入或并发调整造成的环。"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.db import SessionLocal
from app.models import Subject


def _root(db, book, label: str) -> Subject:
    subject = Subject(
        book_id=book.id,
        year=2026,
        code=f"9{uuid.uuid4().hex[:7]}",
        name=label,
        level=1,
        category="ASSET",
        direction="DEBIT",
        is_leaf=False,
        carry_forward=False,
        qty_calc=False,
        aux_calc=False,
        fx_calc=False,
        sort_no=0,
        active=True,
        ext_attrs={},
    )
    db.add(subject)
    db.flush()
    return subject


def test_数据库拒绝把科目挂到自己的下级(db, book):
    ancestor = _root(db, book, "上级")
    descendant = _root(db, book, "下级")
    ancestor_id, descendant_id = ancestor.id, descendant.id
    db.commit()

    db.execute(
        text("UPDATE subject SET parent_id = :parent WHERE id = :child"),
        {"parent": ancestor_id, "child": descendant_id},
    )
    db.commit()
    with pytest.raises(DBAPIError, match="会形成循环"):
        db.execute(
            text("UPDATE subject SET parent_id = :parent WHERE id = :child"),
            {"parent": descendant_id, "child": ancestor_id},
        )
    db.rollback()


def test_数据库拒绝科目把自己设为上级(db, book):
    subject = _root(db, book, "自指")
    subject_id = subject.id
    db.commit()

    with pytest.raises(DBAPIError, match="不能把自己设为上级"):
        db.execute(
            text("UPDATE subject SET parent_id = id WHERE id = :id"),
            {"id": subject_id},
        )
    db.rollback()


def test_并发调整父级按账套年度串行(db, book):
    left = _root(db, book, "甲方")
    right = _root(db, book, "乙方")
    left_id, right_id = left.id, right.id
    db.commit()

    with SessionLocal() as first, SessionLocal() as second:
        first.execute(
            text("UPDATE subject SET parent_id = :parent WHERE id = :child"),
            {"parent": right_id, "child": left_id},
        )
        second.execute(text("SET LOCAL lock_timeout = '100ms'"))
        with pytest.raises(DBAPIError, match="lock timeout"):
            second.execute(
                text("UPDATE subject SET parent_id = :parent WHERE id = :child"),
                {"parent": left_id, "child": right_id},
            )
        second.rollback()
        first.rollback()
