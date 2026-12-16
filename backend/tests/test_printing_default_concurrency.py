"""打印模板默认项切换：并发设两个默认时最终只能留下一个。"""
from __future__ import annotations

import threading

from sqlalchemy import select

from app.api.printing import (
    TemplatePatch, _clear_other_defaults, _lock_default_group,
    update_template as api_update_template,
)
from app.core.db import SessionLocal
from app.models import Book, PrintTemplate, SysUser


def test_并发把两份同组模板设为默认后只保留最后设置的一份(db, admin_user):
    first_template = PrintTemplate(
        book_id=None,
        user_id=admin_user.id,
        scope="VOUCHER",
        name="并发默认甲",
        content={},
    )
    second_template = PrintTemplate(
        book_id=None,
        user_id=admin_user.id,
        scope="VOUCHER",
        name="并发默认乙",
        content={},
    )
    db.add_all([first_template, second_template])
    db.commit()

    first = SessionLocal()
    second = SessionLocal()
    errors: list[BaseException] = []
    done = threading.Event()

    def set_second_default() -> None:
        try:
            loaded = second.get(PrintTemplate, second_template.id)
            loaded.is_default = True
            _clear_other_defaults(second, loaded)
            second.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            second.rollback()
        finally:
            second.close()
            done.set()

    try:
        loaded = first.get(PrintTemplate, first_template.id)
        loaded.is_default = True
        _clear_other_defaults(first, loaded)
        thread = threading.Thread(target=set_second_default, daemon=True)
        thread.start()
        assert not done.wait(0.3), "第二个默认项设置没有等待同一组的切换事务"
        first.commit()

        assert done.wait(10), "第一份默认项提交后第二个设置仍未完成"
        thread.join(timeout=1)
    finally:
        first.close()
        second.close()

    assert not errors, errors
    db.expire_all()
    defaults = db.scalars(select(PrintTemplate).where(
        PrintTemplate.id.in_([first_template.id, second_template.id]),
        PrintTemplate.is_default.is_(True),
    )).all()
    assert [row.id for row in defaults] == [second_template.id]


def test_切换默认模板先锁组再碰模板行避免互等死锁(db, book, admin_user):
    template = PrintTemplate(
        book_id=None,
        user_id=admin_user.id,
        scope="VOUCHER",
        name="待设默认",
        content={},
    )
    db.add(template)
    db.commit()

    blocker = SessionLocal()
    saver = SessionLocal()
    probe = SessionLocal()
    errors: list[BaseException] = []
    done = threading.Event()

    def set_default() -> None:
        try:
            api_update_template(
                template.id,
                TemplatePatch(is_default=True),
                book=saver.get(Book, book.id),
                db=saver,
                link=None,
                user=saver.get(SysUser, admin_user.id),
                _link=None,
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            saver.rollback()
        finally:
            saver.close()
            done.set()

    try:
        _lock_default_group(blocker, "VOUCHER", admin_user.id, None)
        thread = threading.Thread(target=set_default, daemon=True)
        thread.start()
        assert not done.wait(0.3), "设默认没有等待同组的切换事务"

        locked = probe.scalar(
            select(PrintTemplate)
            .where(PrintTemplate.id == template.id)
            .with_for_update(nowait=True))
        assert locked is not None
        probe.rollback()

        blocker.commit()
        assert done.wait(10), "组锁释放后设默认仍未完成"
        thread.join(timeout=1)
    finally:
        blocker.close()
        saver.close()
        probe.close()

    assert not errors, errors
    db.expire_all()
    assert db.get(PrintTemplate, template.id).is_default is True
