"""合法科目树超过旧的固定层数后，余额、守卫和路径都不能静默截断。"""
from __future__ import annotations

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.ledger.engine import LedgerEngine
from app.mcp.caliber import build_subject_paths_from_loaded, subject_path_cte
from app.models import PeriodOpening, Subject


def _chain(db, book, year: int, depth: int) -> list[Subject]:
    prefix = f"深{uuid.uuid4().hex[:6]}"
    nodes: list[Subject] = []
    parent_id = None
    for level in range(1, depth + 1):
        node = Subject(
            book_id=book.id,
            year=year,
            code=f"{prefix}{level:03d}",
            name=f"第{level}层",
            level=level,
            category="ASSET",
            direction="DEBIT",
            parent_id=parent_id,
            is_leaf=False,
            carry_forward=False,
            qty_calc=False,
            aux_calc=False,
            fx_calc=False,
            sort_no=level,
            active=True,
            ext_attrs={},
        )
        db.add(node)
        db.flush()
        nodes.append(node)
        parent_id = node.id
    nodes[-1].is_leaf = True
    db.flush()
    return nodes


def test_四十层最深科目的期初仍能上卷到根(db, book, periods):
    period = periods[1]
    nodes = _chain(db, book, period.year, depth=40)
    db.add(PeriodOpening(
        book_id=book.id,
        period_id=period.id,
        subject_id=nodes[-1].id,
        amount=Decimal("123.45"),
    ))
    db.commit()

    engine = LedgerEngine.for_ledger(db, book.id)

    assert engine.opening(nodes[0].id, period.ord) == Decimal("123.45")


def test_科目守卫不会漏看四十层下的期初(db, book, periods):
    period = periods[1]
    nodes = _chain(db, book, period.year, depth=40)
    root_id = nodes[0].id
    db.add(PeriodOpening(
        book_id=book.id,
        period_id=period.id,
        subject_id=nodes[-1].id,
        amount=Decimal("88.00"),
    ))
    db.commit()

    with pytest.raises(DBAPIError, match="不能修改编码"):
        db.execute(
            text("UPDATE subject SET code = code || 'X' WHERE id = :id"),
            {"id": root_id},
        )
    db.rollback()

    with pytest.raises(DBAPIError, match="不能修改类别"):
        db.execute(
            text("UPDATE subject SET direction = 'CREDIT' WHERE id = :id"),
            {"id": root_id},
        )
    db.rollback()


def test_mcp内存路径拼接不会在十六层处截断():
    nodes: list[Subject] = []
    for level in range(1, 21):
        nodes.append(Subject(
            id=level,
            parent_id=level - 1 if level > 1 else None,
            name=f"第{level}层",
            full_path=None,
        ))

    paths = build_subject_paths_from_loaded(nodes)

    assert paths[20] == " › ".join(f"第{level}层" for level in range(1, 21))


def test_mcp递归路径查询覆盖第二十层(db, book, periods):
    nodes = _chain(db, book, periods[1].year, depth=20)
    db.commit()
    deepest_id = nodes[-1].id
    expected = " › ".join(f"第{level}层" for level in range(1, 21))

    path_cte = subject_path_cte()
    paths = dict(db.execute(select(path_cte.c.id, path_cte.c.path)).all())

    assert paths[deepest_id] == expected


def test_科目后代查询深层树只发一条SQL(db, book, periods):
    from sqlalchemy import event

    from app.accounting.subjects import descendant_ids

    nodes = _chain(db, book, periods[1].year, depth=30)
    db.flush()
    statements: list[str] = []
    engine = db.get_bind()

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith(("SELECT", "WITH")) \
                and "FROM subject" in statement:
            statements.append(statement)

    try:
        found = descendant_ids(db, nodes[0].id)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert found == {node.id for node in nodes[1:]}
    assert len(statements) == 1, statements
