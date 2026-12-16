"""周期规则删除与执行并发：不能级联删掉刚生成的当月台账。"""
from __future__ import annotations

import threading
import time

from fastapi import HTTPException
from sqlalchemy import func, select

from app.core.db import SessionLocal
from app.models import Subject, SysUser, Voucher
from app.models.periodic import PeriodicRule, PeriodicRun
from app.periodic import service
from app.periodic.access import grant_periodic_access
from app.periodic.ctx import Ctx


class _Registrar:
    def __init__(self):
        self.routes = {}

    def get(self, path, endpoint):
        self.routes[("GET", path)] = endpoint

    def post(self, path, endpoint):
        self.routes[("POST", path)] = endpoint


def _delete_rule_endpoint():
    registrar = _Registrar()
    service.register(registrar)
    return registrar.routes[("POST", "/rules/{rule_id}/delete")]


def test_删除规则与执行并发时不能级联掉当月台账(
        db, book, admin_user, monkeypatch):
    grant_periodic_access(db, admin_user.id, granted_by=admin_user.id)
    debit, credit = db.scalars(
        select(Subject).where(
            Subject.book_id == book.id,
            Subject.year == 2026,
            Subject.active.is_(True),
            Subject.is_leaf.is_(True),
        ).order_by(Subject.code).limit(2)
    ).all()
    rule = PeriodicRule(
        book_id=book.id,
        name="并发固定费用",
        day_of_month=1,
        amount="100.00",
        entries=[
            {"code": debit.code, "direction": "DEBIT",
             "summary": "", "amount": "100.00"},
            {"code": credit.code, "direction": "CREDIT",
             "summary": "", "amount": "100.00"},
        ],
        remark="",
        attachments=0,
        enabled=True,
        start_label="2026-01",
        end_label="",
        note="",
        sort_no=0,
    )
    db.add(rule)
    db.commit()

    original = Ctx.voucher_batch_create
    claimed = threading.Event()
    release = threading.Event()

    def pause_before_voucher(self, book_id, drafts, *, commit=True):
        claimed.set()
        if not release.wait(10):
            raise TimeoutError("执行线程没有被放行")
        return original(self, book_id, drafts, commit=commit)

    monkeypatch.setattr(Ctx, "voucher_batch_create", pause_before_voucher)
    delete_rule = _delete_rule_endpoint()
    execution: dict[str, object] = {}
    delete_errors: list[BaseException] = []

    def run_posting():
        with SessionLocal() as session:
            ctx = Ctx(session, session.get(SysUser, admin_user.id))
            execution["result"] = service._execute(
                ctx, book.id, 2026, 1, None, "manual")

    def delete_while_posting():
        with SessionLocal() as session:
            ctx = Ctx(session, session.get(SysUser, admin_user.id))
            try:
                delete_rule(book.id, rule.id, ctx=ctx)
            except BaseException as exc:  # noqa: BLE001
                delete_errors.append(exc)

    running = threading.Thread(target=run_posting, daemon=True)
    deleting = threading.Thread(target=delete_while_posting, daemon=True)
    running.start()
    assert claimed.wait(10), "执行线程没有走到建凭证"
    deleting.start()
    time.sleep(0.5)
    release.set()
    running.join(timeout=20)
    deleting.join(timeout=20)
    assert not running.is_alive() and not deleting.is_alive()

    assert len(execution["result"]["created"]) == 1, execution
    assert len(delete_errors) == 1, delete_errors
    error = delete_errors[0]
    assert isinstance(error, HTTPException) and error.status_code == 422
    assert "已经" in str(error.detail) and "记过账" in str(error.detail)

    db.expire_all()
    assert db.get(PeriodicRule, rule.id) is not None
    count = db.scalar(select(func.count(PeriodicRun.id)).where(
        PeriodicRun.book_id == book.id,
        PeriodicRun.rule_id == rule.id,
        PeriodicRun.period_year == 2026,
        PeriodicRun.period_month == 1,
    ))
    assert count == 1
    assert db.scalar(select(func.count(Voucher.id)).where(
        Voucher.book_id == book.id)) == 1
