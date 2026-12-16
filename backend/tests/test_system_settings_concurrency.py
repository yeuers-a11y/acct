"""系统键值配置：两个管理员并发首次保存同一键不能变成 500。"""
from __future__ import annotations

import threading
import time
import uuid

from app.core import system_settings
from app.core.db import SessionLocal
from app.models import SystemSetting


def test_并发首次保存同一系统设置后只保留一行且以最后一次为准(db):
    key = f"concurrent_{uuid.uuid4().hex}"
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
        racer.add(SystemSetting(
            key=key, value="并发请求", updated_by="first"))
        racer.flush()
        thread = threading.Thread(target=commit_racer, daemon=True)
        thread.start()

        system_settings.set_value(db, key, "最后保存", updated_by="last")
        db.commit()

        assert done.wait(10), "并发事务提交后保存请求仍未结束"
        thread.join(timeout=1)
    finally:
        racer.close()

    assert not errors, errors
    db.expire_all()
    rows = db.query(SystemSetting).filter(SystemSetting.key == key).all()
    assert len(rows) == 1
    assert rows[0].value == "最后保存"
    assert rows[0].updated_by == "last"
