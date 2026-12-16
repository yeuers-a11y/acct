"""税务比对科目设置：并发覆盖保存必须串行完成，不留混合结果。"""
from __future__ import annotations

import threading
import time

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Book, TaxdeclAccountSetting
from app.taxdecl import settings


def test_并发覆盖保存科目设置时后一份完整生效(db, book):
    codes = sorted(settings.known_codes(db, book.id))
    assert len(codes) >= 2
    racer_code, saver_code = codes[0], codes[1]

    racer = SessionLocal()
    saver = SessionLocal()
    errors: list[BaseException] = []
    done = threading.Event()

    def save_later() -> None:
        try:
            settings.save(saver, book.id, 2026, {"vat": [saver_code]})
            saver.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            saver.rollback()
        finally:
            saver.close()
            done.set()

    try:
        racer.execute(select(Book.id).where(Book.id == book.id).with_for_update())
        racer.add(TaxdeclAccountSetting(
            book_id=book.id, year=2026, item="vat", subject_code=racer_code))
        thread = threading.Thread(target=save_later, daemon=True)
        thread.start()
        assert not done.wait(0.3), "保存请求没有等待同一账套的覆盖事务"
        racer.commit()

        assert done.wait(10), "持有锁的事务提交后保存仍未完成"
        thread.join(timeout=1)
    finally:
        racer.close()

    assert not errors, errors
    db.expire_all()
    rows = db.scalars(select(TaxdeclAccountSetting).where(
        TaxdeclAccountSetting.book_id == book.id,
        TaxdeclAccountSetting.year == 2026,
        TaxdeclAccountSetting.item == "vat",
    )).all()
    assert [row.subject_code for row in rows] == [saver_code]
