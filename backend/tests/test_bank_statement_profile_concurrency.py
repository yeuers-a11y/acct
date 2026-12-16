"""首次保存流水格式画像：并发撞唯一约束不能变成 500。"""
from __future__ import annotations

import threading
import time

from sqlalchemy import select

from app.bankstatement import service
from app.core.db import SessionLocal
from app.models import BankStatementProfile


def test_并发首次保存同一格式画像后只保留一行且最后一次映射生效(db, book):
    fingerprint = "并发格式指纹"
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
        racer.add(BankStatementProfile(
            book_id=book.id,
            fingerprint=fingerprint,
            column_mapping={"DATE": 0},
        ))
        racer.flush()
        thread = threading.Thread(target=commit_racer, daemon=True)
        thread.start()

        saved = service.save_profile(db, book.id, {
            "fingerprint": fingerprint,
            "column_mapping": {"DATE": 1, "AMOUNT": 2},
        })

        assert done.wait(10), "并发事务提交后保存请求仍未结束"
        thread.join(timeout=1)
    finally:
        racer.close()

    assert not errors, errors
    assert saved["column_mapping"] == {"DATE": 1, "AMOUNT": 2}
    db.expire_all()
    rows = db.scalars(select(BankStatementProfile).where(
        BankStatementProfile.book_id == book.id,
        BankStatementProfile.fingerprint == fingerprint,
    )).all()
    assert len(rows) == 1
    assert rows[0].column_mapping == {"DATE": 1, "AMOUNT": 2}
