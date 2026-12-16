"""报表设计器：并发改同一张表必须串行，不能撞结构唯一约束或覆盖新结构。"""
from __future__ import annotations

import threading
import uuid

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Book, ReportCell, ReportRow, ReportTemplate, SysUser
from app.reports import design


def _template(db, book, name: str) -> ReportTemplate:
    tpl = ReportTemplate(
        code=f"TEST_{uuid.uuid4().hex[:10].upper()}",
        book_id=book.id,
        name=name,
        type="CUSTOM",
        is_builtin=False,
    )
    db.add(tpl)
    db.commit()
    return tpl


def _context(session, book_id: int, user_id: int) -> design.ReportCtx:
    return design.ReportCtx(
        db=session,
        book=session.get(Book, book_id),
        user=session.get(SysUser, user_id),
    )


def test_并发在新坐标保存公式时后到者更新同一格而不是撞唯一约束(db, book, admin_user):
    tpl = _template(db, book, "并发改公式")
    first = SessionLocal()
    second = SessionLocal()
    errors: list[BaseException] = []
    done = threading.Event()

    def save_second() -> None:
        try:
            ctx = _context(second, book.id, admin_user.id)
            loaded = second.get(ReportTemplate, tpl.id)
            design.set_cells(ctx, loaded, [
                {"row_no": 1, "col_no": 2, "formula": "2"},
            ])
            second.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            second.rollback()
        finally:
            second.close()
            done.set()

    try:
        ctx = _context(first, book.id, admin_user.id)
        design.set_cells(ctx, first.get(ReportTemplate, tpl.id), [
            {"row_no": 1, "col_no": 2, "formula": "1"},
        ])
        thread = threading.Thread(target=save_second, daemon=True)
        thread.start()
        assert not done.wait(0.3), "第二个公式保存没有等待同一张表的写入事务"
        first.commit()

        assert done.wait(10), "第一份提交后第二个公式保存仍未完成"
        thread.join(timeout=1)
    finally:
        first.close()
        second.close()

    assert not errors, errors
    db.expire_all()
    cells = db.scalars(select(ReportCell).where(
        ReportCell.template_id == tpl.id)).all()
    assert len(cells) == 1
    assert cells[0].formula == "2"


def test_并发追加行时后到者看见刚插入的行并追加在其后(db, book, admin_user):
    tpl = _template(db, book, "并发插行")
    first = SessionLocal()
    second = SessionLocal()
    errors: list[BaseException] = []
    done = threading.Event()

    def add_second() -> None:
        try:
            ctx = _context(second, book.id, admin_user.id)
            loaded = second.get(ReportTemplate, tpl.id)
            design.add_row(ctx, loaded, label="第二行")
            second.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            second.rollback()
        finally:
            second.close()
            done.set()

    try:
        ctx = _context(first, book.id, admin_user.id)
        design.add_row(ctx, first.get(ReportTemplate, tpl.id), label="第一行")
        thread = threading.Thread(target=add_second, daemon=True)
        thread.start()
        assert not done.wait(0.3), "第二个插行请求没有等待同一张表的写入事务"
        first.commit()

        assert done.wait(10), "第一份提交后第二个插行请求仍未完成"
        thread.join(timeout=1)
    finally:
        first.close()
        second.close()

    assert not errors, errors
    db.expire_all()
    rows = db.scalars(select(ReportRow).where(
        ReportRow.template_id == tpl.id).order_by(ReportRow.row_no)).all()
    assert [row.label for row in rows] == ["第一行", "第二行"]
