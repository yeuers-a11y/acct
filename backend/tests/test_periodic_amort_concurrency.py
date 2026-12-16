"""摊销计划修改与执行并发：已经摊过之后不能改，检查必须与执行互斥。"""
from __future__ import annotations

import threading

from fastapi import HTTPException
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models import Book, Subject, SysUser
from app.models.periodic import PeriodicAmortPlan, PeriodicAmortRun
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


def _save_plan_endpoint():
    registrar = _Registrar()
    service.register(registrar)
    return registrar.routes[("POST", "/plans")]


def test_执行占住台账时并发改计划必须等待并看到已摊销(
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
    plan = PeriodicAmortPlan(
        book_id=book.id,
        name="并发软件费",
        total_amount="1200.00",
        period_count=12,
        start_label="2026-01",
        day_of_month=1,
        debit_code=debit.code,
        credit_code=credit.code,
        summary="",
        remark="",
        attachments=0,
        enabled=True,
        note="",
        sort_no=0,
    )
    db.add(plan)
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
    save_plan = _save_plan_endpoint()
    execution: dict[str, object] = {}
    update_errors: list[BaseException] = []
    update_done = threading.Event()

    def run_posting():
        with SessionLocal() as session:
            ctx = Ctx(session, session.get(SysUser, admin_user.id))
            execution["result"] = service._execute_amort(
                ctx, book.id, 2026, 1, None, "manual")

    def update_posting_plan():
        with SessionLocal() as session:
            ctx = Ctx(session, session.get(SysUser, admin_user.id))
            payload = {
                "id": plan.id,
                "name": plan.name,
                "total_amount": "2400.00",
                "period_count": 12,
                "start_label": "2026-01",
                "day_of_month": 1,
                "debit_code": debit.code,
                "credit_code": credit.code,
                "summary": "",
                "remark": "",
                "attachments": 0,
                "enabled": True,
                "note": "",
                "sort_no": 0,
            }
            try:
                save_plan(book.id, payload, ctx=ctx)
            except BaseException as exc:  # noqa: BLE001
                update_errors.append(exc)
            finally:
                update_done.set()

    running = threading.Thread(target=run_posting, daemon=True)
    running.start()
    assert claimed.wait(10), "执行线程没有走到建凭证"
    updating = threading.Thread(target=update_posting_plan, daemon=True)
    updating.start()
    try:
        assert not update_done.wait(0.5), "更新绕过执行锁，在台账提交前改掉了计划"
    finally:
        release.set()
        running.join(timeout=20)
        updating.join(timeout=20)
    assert not running.is_alive() and not updating.is_alive()

    assert len(execution["result"]["created"]) == 1, execution
    assert len(update_errors) == 1, update_errors
    error = update_errors[0]
    assert isinstance(error, HTTPException) and error.status_code == 422
    assert "已经摊过" in str(error.detail)
    assert "摊销总额不能再改" in str(error.detail)

    db.expire_all()
    saved = db.get(PeriodicAmortPlan, plan.id)
    run = db.scalar(select(PeriodicAmortRun).where(
        PeriodicAmortRun.book_id == book.id,
        PeriodicAmortRun.plan_id == plan.id,
        PeriodicAmortRun.period_year == 2026,
        PeriodicAmortRun.period_month == 1,
    ))
    assert saved.total_amount == "1200.00"
    assert run is not None and run.amount == "100.00"
