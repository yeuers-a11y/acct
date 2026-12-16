"""祖先改名后，合法深树的每个后代都必须拿到新路径。"""
from __future__ import annotations

import importlib
import uuid

from sqlalchemy import text

from app.models import Subject


def _subject(book, code: str, name: str, parent_id: int | None, level: int) -> Subject:
    return Subject(
        book_id=book.id,
        year=2026,
        code=code,
        name=name,
        level=level,
        category="ASSET",
        direction="DEBIT",
        parent_id=parent_id,
        is_leaf=False,
        carry_forward=False,
        qty_calc=False,
        aux_calc=False,
        fx_calc=False,
        sort_no=0,
        active=True,
        ext_attrs={},
    )


def test_祖先改名会刷新超过十六层的全部后代(db, book):
    prefix = uuid.uuid4().hex[:6]
    parent_id = None
    nodes: list[Subject] = []
    for level in range(1, 19):
        node = _subject(book, f"{prefix}-{level:02d}", f"第{level}层", parent_id, level)
        db.add(node)
        db.flush()
        nodes.append(node)
        parent_id = node.id
    db.commit()

    root = db.get(Subject, nodes[0].id)
    root.name = "已改名根科目"
    db.commit()

    db.expire_all()
    deepest = db.get(Subject, nodes[-1].id)
    expected = " › ".join(["已改名根科目", *[f"第{i}层" for i in range(2, 19)]])
    assert deepest.full_path == expected


def test_迁移会修复已经落库的旧路径(db, book):
    prefix = uuid.uuid4().hex[:6]
    parent_id = None
    nodes: list[Subject] = []
    for level in range(1, 18):
        node = _subject(book, f"{prefix}-{level:02d}", f"第{level}层", parent_id, level)
        db.add(node)
        db.flush()
        nodes.append(node)
        parent_id = node.id
    db.commit()
    db.expire_all()
    expected = db.get(Subject, nodes[-1].id).full_path
    assert expected

    db.execute(text("ALTER TABLE subject DISABLE TRIGGER USER"))
    db.execute(
        text("UPDATE subject SET full_path = '旧路径' WHERE id = :id"),
        {"id": nodes[-1].id},
    )
    db.execute(text("ALTER TABLE subject ENABLE TRIGGER USER"))
    db.commit()

    migration = importlib.import_module(
        "migrations.versions.0083_subject_full_path_unbounded"
    )
    db.connection().exec_driver_sql(migration.BACKFILL_SQL)
    db.commit()

    db.expire_all()
    assert db.get(Subject, nodes[-1].id).full_path == expected
