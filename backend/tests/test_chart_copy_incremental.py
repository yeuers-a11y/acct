"""年度科目表补齐：父键随子科目一次插入，不再二次回填。"""
from __future__ import annotations

from sqlalchemy import event, select

from app.accounting.years import copy_chart, subjects_of
from app.core.db import engine
from app.models import Subject


def test_补齐缺科时直接带父键且不二次回填(
        db, book, subjects):
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    parent = subjects["1002"]
    child = Subject(
        book_id=book.id,
        year=2026,
        code="100299",
        name="补齐用下级",
        category=parent.category,
        direction=parent.direction,
        parent_id=parent.id,
        level=parent.level + 1,
        is_leaf=True,
    )
    parent.is_leaf = False
    db.add(child)
    db.commit()

    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def capture(conn, cursor, sql, params, context, executemany):  # noqa: ANN001
        if sql.lstrip().upper().startswith(("INSERT INTO SUBJECT", "UPDATE SUBJECT")):
            statements.append(sql)

    try:
        assert copy_chart(db, book.id, 2026, 2027) == 1
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    db.commit()

    inserts = [sql for sql in statements if sql.lstrip().upper().startswith("INSERT")]
    parent_key_updates = [sql for sql in statements
                          if "SET parent_id" in sql]
    assert len(inserts) == 1, statements
    assert not parent_key_updates, statements

    target = {subject.code: subject for subject in subjects_of(db, book.id, 2027)}
    target_parent = target["1002"]
    target_child = target["100299"]
    assert target_parent.is_leaf is False
    assert target_child.parent_id == target_parent.id
    assert target_child.full_path == f"{target_parent.full_path} › 补齐用下级"
    row = db.scalar(select(Subject.id).where(Subject.id == target_child.id))
    assert row == target_child.id
