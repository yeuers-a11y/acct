"""F39：重新解析 / 删除对账单与制证的并发互斥（真实 PostgreSQL 双会话）。

**为什么必须真双会话**：这组用例证明的是**行锁**——SQLite 没有行级锁，
纯 mock 也造不出「另一个事务持锁未提交」的状态。两个会话各自一条连接，
A 先锁住流水行并模拟 ``commit_vouchers`` 的更新，B 再调用
``reparse_statement`` / ``delete_statement``，断言 B 会等待、并且在 A 提交
之后看到 A 挂上的凭证。

旧实现（读旧行时不加锁）在同样时序下会把已挂凭证的行删掉重建 / 连同
对账单一起删掉。这组用例在整改阶段**没有运行**（整改阶段禁止连接数据库），
留给最终收口阶段串行执行。
"""
from __future__ import annotations

import pathlib
import threading
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bankstatement import service
from app.core.db import SessionLocal
from app.models import BankStatement, BankStatementRow, Subject
from app.models.bankstatement import STATUS_POSTED

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "statements"
D = Decimal


@pytest.fixture
def store(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "statement_storage_dir", str(tmp_path / "statements"))
    return tmp_path / "statements"


def _add_cash(db, book):
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    assert parent is not None
    parent.is_leaf = False
    db.flush()
    sub = Subject(book_id=book.id, year=book.start_year, code="100201",
                  name="基本户", parent_id=parent.id, level=parent.level + 1,
                  category="ASSET", direction="DEBIT", is_leaf=True,
                  carry_forward=False, sort_no=1, active=True)
    db.add(sub)
    db.flush()
    return sub


def _upload(db, book, admin_user, subject):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    return service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                    data, subject.id)


def _lock_and_mark(db: Session, row_id: int, voucher_id: int) -> BankStatementRow:
    """模拟 ``commit_vouchers``：先锁住流水行，再把它标成已制证（未提交）。"""
    row = db.scalars(select(BankStatementRow).where(
        BankStatementRow.id == row_id).with_for_update()).one()
    row.status = STATUS_POSTED
    row.matched_voucher_id = voucher_id
    db.flush()
    return row


def _run_in_thread(fn):
    """在独立会话里跑 fn；返回 (线程, 完成事件, 异常列表)。"""
    done = threading.Event()
    errors: list[BaseException] = []

    def runner():
        session = SessionLocal()
        try:
            fn(session)
            session.commit()
        except BaseException as exc:  # noqa: BLE001 —— 测试要把异常带回主线程
            errors.append(exc)
            session.rollback()
        finally:
            session.close()
            done.set()

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    return thread, done, errors


def test_F39_重解析与制证并发_有凭证的行不会被删重建(
        db, book, admin_user, make_voucher, store):
    cash = _add_cash(db, book)
    uploaded = _upload(db, book, admin_user, cash)
    statement_id = uploaded["id"]
    row = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == statement_id
    ).order_by(BankStatementRow.seq)).first()
    assert row is not None
    row_id, seq = row.id, row.seq
    voucher = make_voucher("2026-09-15",
                           dr=[("560202", D("1"), "占位")],
                           cr=[("1001", D("1"), "占位")])
    db.commit()

    other = SessionLocal()
    try:
        _lock_and_mark(other, row_id, voucher.id)   # 持锁，不提交

        thread, done, errors = _run_in_thread(
            lambda s: service.reparse_statement(s, book.id, statement_id))
        assert not done.wait(2.0), (
            "重解析没有等待制证事务 —— 并发时会把已挂凭证的行删掉重建")

        other.commit()                              # 制证事务提交
    finally:
        other.close()

    assert done.wait(20.0), "重解析在制证提交后仍未完成"
    thread.join(timeout=1.0)
    assert not errors, errors

    db.expire_all()
    fresh = db.scalar(select(BankStatementRow).where(
        BankStatementRow.statement_id == statement_id,
        BankStatementRow.seq == seq))
    assert fresh is not None
    assert fresh.matched_voucher_id == voucher.id, (
        "重新解析把已挂凭证的关联丢了 —— 凭证还在，来源没了")


def test_F39_删除与制证并发_检查到凭证后拒绝删除(
        db, book, admin_user, make_voucher, store):
    cash = _add_cash(db, book)
    uploaded = _upload(db, book, admin_user, cash)
    statement_id = uploaded["id"]
    row = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == statement_id
    ).order_by(BankStatementRow.seq)).first()
    assert row is not None
    row_id = row.id
    voucher = make_voucher("2026-09-15",
                           dr=[("560202", D("1"), "占位")],
                           cr=[("1001", D("1"), "占位")])
    db.commit()

    other = SessionLocal()
    try:
        _lock_and_mark(other, row_id, voucher.id)   # 持锁，不提交

        thread, done, errors = _run_in_thread(
            lambda s: service.delete_statement(s, book.id, statement_id))
        assert not done.wait(2.0), (
            "删除没有等待制证事务 —— 检查通过后会连同有凭证的行一起删掉")

        other.commit()
    finally:
        other.close()

    assert done.wait(20.0), "删除在制证提交后仍未完成"
    thread.join(timeout=1.0)
    assert len(errors) == 1, f"应当因为「有凭证」拒绝删除，实际：{errors}"
    assert isinstance(errors[0], ValueError)
    assert "凭证" in str(errors[0])

    db.expire_all()
    assert db.get(BankStatement, statement_id) is not None, (
        "对账单被删掉了 —— 有凭证的行不许丢")
