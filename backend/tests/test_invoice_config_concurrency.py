"""首次保存发票配置：两个请求不能把并发撞唯一约束变成 500。"""
from __future__ import annotations

import threading
import time

from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.invoice import service
from app.models import InvoiceConfig


def test_并发首次保存发票配置后只保留一行且最后一次保存生效(db, book):
    racer = SessionLocal()
    errors: list[BaseException] = []
    done = threading.Event()

    def commit_racer() -> None:
        try:
            time.sleep(0.3)
            racer.commit()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            racer.rollback()
        finally:
            racer.close()
            done.set()

    try:
        racer.add(InvoiceConfig(book_id=book.id, taxpayer_id="并发请求"))
        racer.flush()
        thread = threading.Thread(target=commit_racer, daemon=True)
        thread.start()

        saved = service.save_config(db, book.id, {"taxpayer_id": "最后保存"})

        assert done.wait(10), "并发事务提交后保存请求仍未结束"
        thread.join(timeout=1)
    finally:
        racer.close()

    assert not errors, errors
    assert saved["taxpayer_id"] == "最后保存"
    db.expire_all()
    rows = db.scalars(select(InvoiceConfig).where(
        InvoiceConfig.book_id == book.id)).all()
    assert len(rows) == 1
    assert rows[0].taxpayer_id == "最后保存"
    assert db.scalar(select(func.count()).select_from(InvoiceConfig).where(
        InvoiceConfig.book_id == book.id)) == 1
