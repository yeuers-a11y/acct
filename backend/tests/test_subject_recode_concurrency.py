"""改码与按编码写配置必须共用同一道串行化边界。"""
from __future__ import annotations

import threading
import time

from sqlalchemy import select

from app.accounting.subject_code_locks import lock_subject_code_configuration
from app.bankstatement import service as bank_service
from app.core.db import SessionLocal
from app.models import BankStatementRule, BookYear, Subject


def test_改码先开始时_按旧码写流水规则不得穿过旧快照落库(
    client, auth, db, book, subjects, admin_user
):
    created = client.post(f"/api/books/{book.id}/subjects", headers=auth, json={
        "code": "100299", "name": "并发改码银行户", "category": "ASSET",
        "direction": "DEBIT", "parent_id": subjects["1002"].id,
    })
    assert created.status_code == 201, created.text
    subject_id = created.json()["id"]

    locked = threading.Event()
    release = threading.Event()
    writer_done = threading.Event()
    outcome: list[BaseException] = []

    def recode() -> None:
        with SessionLocal() as racer:
            lock_subject_code_configuration(racer, book.id)
            subject = racer.get(Subject, subject_id)
            subject.code = "100298"
            racer.flush()
            locked.set()
            assert release.wait(10), "测试没有及时放行改码事务"
            racer.commit()

    def write_rule() -> None:
        with SessionLocal() as writer:
            try:
                bank_service.create_rule(writer, book.id, admin_user, {
                    "account_subject_code": "100299",
                    "subject_id": subject_id,
                    "match_field": "SUMMARY",
                    "keyword": "并发旧码",
                })
            except BaseException as exc:  # noqa: BLE001
                outcome.append(exc)
                writer.rollback()
            finally:
                writer_done.set()

    recoder = threading.Thread(target=recode, daemon=True)
    recoder.start()
    assert locked.wait(10), "改码事务没拿到配置锁"
    writer = threading.Thread(target=write_rule, daemon=True)
    writer.start()
    time.sleep(0.3)
    assert not writer_done.is_set(), "配置写入没有等待正在进行的改码"

    release.set()
    recoder.join(timeout=5)
    assert writer_done.wait(10), "放行改码后配置写入仍未结束"
    writer.join(timeout=1)
    assert not recoder.is_alive()

    assert outcome and isinstance(outcome[0], ValueError), outcome
    assert "不在本账套的科目表里" in str(outcome[0])
    db.expire_all()
    assert db.get(Subject, subject_id).code == "100298"
    assert db.scalar(select(BankStatementRule.id).where(
        BankStatementRule.book_id == book.id,
        BankStatementRule.account_subject_code == "100299",
    )) is None


def test_改码先开始时_按旧码设年结科目必须拒绝(client, auth, db, book, subjects):
    created = client.post(f"/api/books/{book.id}/subjects", headers=auth, json={
        "code": "100297", "name": "并发改码年结科目", "category": "ASSET",
        "direction": "DEBIT", "parent_id": subjects["1002"].id,
    })
    assert created.status_code == 201, created.text
    subject_id = created.json()["id"]

    locked = threading.Event()
    release = threading.Event()
    outcome: list[tuple[int, str]] = []

    def recode() -> None:
        with SessionLocal() as racer:
            lock_subject_code_configuration(racer, book.id)
            subject = racer.get(Subject, subject_id)
            subject.code = "100296"
            racer.flush()
            locked.set()
            assert release.wait(10), "测试没有及时放行改码事务"
            racer.commit()

    def set_profit_subject() -> None:
        response = client.put(
            f"/api/books/{book.id}/years/{book.start_year}/profit-subject",
            headers=auth, json={"code": "100297"},
        )
        outcome.append((response.status_code, response.text))

    recoder = threading.Thread(target=recode, daemon=True)
    recoder.start()
    assert locked.wait(10), "改码事务没拿到配置锁"
    caller = threading.Thread(target=set_profit_subject, daemon=True)
    caller.start()
    time.sleep(0.3)
    assert not outcome, "年结科目设置没有等待正在进行的改码"

    release.set()
    recoder.join(timeout=5)
    caller.join(timeout=10)
    assert not recoder.is_alive() and not caller.is_alive()

    assert outcome and outcome[0][0] == 400, outcome
    assert "没有编码 100297" in outcome[0][1], outcome[0][1]
    db.expire_all()
    year_row = db.scalar(select(BookYear).where(
        BookYear.book_id == book.id, BookYear.year == book.start_year))
    assert year_row is not None and year_row.profit_subject_code is None
