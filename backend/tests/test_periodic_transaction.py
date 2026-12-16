"""周期记账写入的事务闭环与审计落库。"""
from __future__ import annotations

import uuid

from sqlalchemy import func, select

from app.bankstatement import storage as bank_storage
from app.core.db import SessionLocal
from app.models import AuditLog
from app.models.periodic import PeriodicRun
from app.models.sharedcard import SharedCardCard
from app.periodic.access import grant_periodic_access
from app.periodic.ctx import Ctx
from app.sharedcard.access import grant_sharedcard_access
from app.sharedcard.ctx import Ctx as SharedCardCtx


def _save_rule(client, auth, book):
    response = client.post("/api/periodic/rules", headers=auth, json={
        "book_id": book.id,
        "name": "办公室租金",
        "day_of_month": 5,
        "entries": [
            {"code": "560207", "direction": "DEBIT", "summary": "", "amount": "1000"},
            {"code": "1002", "direction": "CREDIT", "summary": "", "amount": "1000"},
        ],
        "remark": "",
        "attachments": 0,
        "enabled": True,
        "start_label": "2026-01",
        "end_label": "",
        "note": "",
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_执行占位尚未提交时并发会话看不见(
        db, client, auth, admin_user, book, monkeypatch):
    """占位和凭证必须在同一事务里，不能先把「本期已记」单独提交出去。"""
    grant_periodic_access(db, admin_user.id, granted_by=admin_user.id)
    _save_rule(client, auth, book)

    observed = []
    original = Ctx.voucher_batch_create

    def spy(self, book_id, drafts, *, commit=True):
        with SessionLocal() as other:
            observed.append(other.scalar(
                select(func.count()).select_from(PeriodicRun)
                .where(PeriodicRun.book_id == book_id,
                       PeriodicRun.period_year == 2026,
                       PeriodicRun.period_month == 1)
            ))
        return original(self, book_id, drafts, commit=commit)

    monkeypatch.setattr(Ctx, "voucher_batch_create", spy)
    response = client.post("/api/periodic/run", headers=auth,
                           json={"book_id": book.id, "year": 2026, "month": 1})
    assert response.status_code == 200, response.text
    assert len(response.json()["created"]) == 1
    assert observed == [0], "建凭证前台账已经提交，两个会话之间中断会留下空占位"

    with SessionLocal() as other:
        run = other.scalar(
            select(PeriodicRun).where(PeriodicRun.book_id == book.id,
                                      PeriodicRun.period_year == 2026,
                                      PeriodicRun.period_month == 1)
        )
        assert run is not None and run.voucher_id is not None


def test_周期记账审计在请求会话关闭后仍在(
        db, client, auth, admin_user, book):
    grant_periodic_access(db, admin_user.id, granted_by=admin_user.id)
    _save_rule(client, auth, book)

    with SessionLocal() as other:
        count = other.scalar(
            select(func.count()).select_from(AuditLog)
            .where(AuditLog.book_id == book.id,
                   AuditLog.action == "periodic.rule_created")
        )
    assert count == 1


def test_共享卡审计在请求会话关闭后仍在(db, admin_user):
    with SessionLocal() as request_db:
        SharedCardCtx(request_db, admin_user).audit_write("persist_test")

    with SessionLocal() as other:
        count = other.scalar(
            select(func.count()).select_from(AuditLog)
            .where(AuditLog.action == "sharedcard.persist_test")
        )
    assert count == 1


def test_共享卡一次请求是一个事务(db, client, auth, admin_user, monkeypatch):
    """业务行已写入但后续步骤失败时，整个请求必须回滚，不能留下半张卡。"""
    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)

    def fail(self, action):
        raise RuntimeError("模拟写审计失败")

    monkeypatch.setattr(SharedCardCtx, "audit_write", fail)
    response = client.post("/api/sharedcard/cards", headers=auth,
                           json={"name": "事务测试卡"})
    assert response.status_code == 500

    with SessionLocal() as other:
        count = other.query(SharedCardCard).filter(
            SharedCardCard.name == "事务测试卡").count()
    assert count == 0


def test_共享卡原件只在数据库提交后删除(db, admin_user, book, monkeypatch):
    calls = []
    monkeypatch.setattr(bank_storage, "delete", lambda path: calls.append(path))
    path = f"shared/{uuid.uuid4().hex}.pdf"

    with SessionLocal() as session:
        ctx = SharedCardCtx(session, admin_user, autocommit=False)
        ctx.statement.delete(path, book_id=book.id, defer=True)
        assert calls == []
        ctx.rollback()
    assert calls == [], "数据库回滚后磁盘原件不能被提前删掉"

    with SessionLocal() as session:
        ctx = SharedCardCtx(session, admin_user, autocommit=False)
        ctx.statement.delete(path, book_id=book.id, defer=True)
        assert calls == []
        ctx.commit()
    assert calls == [path]
