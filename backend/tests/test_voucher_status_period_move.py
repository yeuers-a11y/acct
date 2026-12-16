"""记账锁定的期间必须覆盖锁后重读时凭证真正所在的期间。"""
from __future__ import annotations

import threading
import time
from datetime import date

import pytest
from sqlalchemy import text

from app.accounting.vouchers import _lock_status_targets
from app.core.db import SessionLocal, engine


def test_凭证在加锁途中换期时不按旧期间继续记账(
    db, book, make_voucher,
):
    january = make_voucher(
        date(2026, 1, 5),
        dr=[("1001", 100, "一月")],
        cr=[("5001", 100, "一月")],
    )
    february_id = db.scalar(
        text(
            "SELECT id FROM period "
            "WHERE book_id = :book_id AND year = 2026 AND month = 2"
        ),
        {"book_id": book.id},
    )

    # 先持有一笔未提交的改期：触发器因此对一、二月各取 FOR SHARE。
    # 加锁线程的期间快照仍看到一月，等一月 FOR UPDATE 时被这笔事务挡住；
    # 本事务提交后它必须用新的快照重读凭证，并因实际期间不在已锁集合里拒绝。
    db.execute(
        text(
            "UPDATE voucher SET period_id = :period_id, "
            "voucher_date = :voucher_date WHERE id = :voucher_id"
        ),
        {
            "period_id": february_id,
            "voucher_date": date(2026, 2, 5),
            "voucher_id": january.id,
        },
    )
    started = threading.Event()
    observed: dict[str, object] = {}

    def lock_from_other_session():
        with SessionLocal() as other:
            observed["pid"] = other.scalar(text("SELECT pg_backend_pid()"))
            started.set()
            try:
                _lock_status_targets(other, book.id, [january.id])
            except BaseException as exc:  # noqa: BLE001
                observed["error"] = exc
            else:
                observed["returned"] = True
            finally:
                other.rollback()

    thread = threading.Thread(target=lock_from_other_session, daemon=True)
    thread.start()
    try:
        assert started.wait(10)
        deadline = time.monotonic() + 10
        waiting = False
        while time.monotonic() < deadline and thread.is_alive():
            with engine.connect() as probe:
                wait_event = probe.scalar(
                    text(
                        "SELECT wait_event_type FROM pg_stat_activity "
                        "WHERE pid = :pid"
                    ),
                    {"pid": observed["pid"]},
                )
            if wait_event == "Lock":
                waiting = True
                break
            time.sleep(0.02)
    finally:
        db.commit()
        thread.join(timeout=15)

    assert not thread.is_alive()
    assert waiting, "换期后加锁线程没有等待在旧期间的锁上"
    error = observed.get("error")
    assert isinstance(error, ValueError), observed
    assert "所属期间刚刚发生变化" in str(error)
