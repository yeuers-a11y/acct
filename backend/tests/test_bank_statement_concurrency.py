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


def test_同一账户不同期间并发上传时重复流水只收一次(
        db, book, admin_user, store, monkeypatch):
    cash = _add_cash(db, book)
    db.commit()
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    other_period = data.replace(
        b"20260901", b"20260915").replace(
        b"20260930", b"20261015")

    original = service._drop_known_rows
    first_planned = threading.Event()
    release = threading.Event()
    calls = 0

    def hooked(*args, **kwargs):
        nonlocal calls
        result = original(*args, **kwargs)
        calls += 1
        if calls == 1:
            first_planned.set()
            if not release.wait(10):
                raise TimeoutError("第一份上传没有被放行")
        return result

    monkeypatch.setattr(service, "_drop_known_rows", hooked)
    results = {}

    def upload(key, payload):
        session = SessionLocal()
        try:
            results[key] = service.upload_statement(
                session, book.id, admin_user, f"{key}.xlsx", payload, cash.id)
            session.commit()
        except BaseException as exc:
            results[key] = exc
            session.rollback()
        finally:
            session.close()

    first = threading.Thread(target=upload, args=("甲", data), daemon=True)
    second = threading.Thread(
        target=upload, args=("乙", other_period), daemon=True)
    first.start()
    try:
        assert first_planned.wait(10)
        second.start()
        assert not second.is_alive() or calls == 1
        deadline = threading.Event()
        deadline.wait(0.3)
        assert calls == 1, "第二个上传没有等待第一个账户锁就进入了去重"
    finally:
        release.set()

    first.join(timeout=20)
    second.join(timeout=20)
    assert not first.is_alive() and not second.is_alive()
    assert isinstance(results.get("甲"), dict), results
    assert isinstance(results.get("乙"), dict), results

    db.expire_all()
    statements = db.scalars(select(BankStatement).where(
        BankStatement.book_id == book.id)).all()
    rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.book_id == book.id)).all()
    assert len(statements) == 1
    assert len(rows) == 5
    assert results["乙"]["id"] == results["甲"]["id"]
    assert results["乙"]["duplicates_ignored"] == 5


def test_重新解析不会把另一份对账单已有的流水复制回来(
        db, book, admin_user, store, monkeypatch):
    cash = _add_cash(db, book)
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    october = data.replace(b"202609", b"202610")

    first = service.upload_statement(
        db, book.id, admin_user, "九月.xlsx", data, cash.id)
    second = service.upload_statement(
        db, book.id, admin_user, "十月.xlsx", october, cash.id)
    db.commit()
    assert first["id"] != second["id"]

    combined = service.semantics.parse_statement(data)
    extra = service.semantics.parse_statement(october).rows[0]
    extra.seq = len(combined.rows) + 1
    combined.rows.append(extra)
    monkeypatch.setattr(
        service.semantics, "parse_statement",
        lambda *_args, **_kwargs: combined)

    service.reparse_statement(db, book.id, first["id"])
    db.commit()
    db.expire_all()

    rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == first["id"])).all()
    assert len(rows) == 5, "另一份对账单的流水被重解析复制进了九月这一份"
    identities = {service._row_identity(row) for row in rows}
    other = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == second["id"])).all()
    assert identities.isdisjoint({service._row_identity(row) for row in other})


def test_重解析与补传并发_补传的新流水不会被旧解析结果覆盖(
        db, book, admin_user, store, monkeypatch):
    """重解析必须在账户锁内读原件：锁前解析会漏掉并发补传进来的新原件。"""
    cash = _add_cash(db, book)
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    first = service.upload_statement(db, book.id, admin_user, "九月.xlsx",
                                     data, cash.id)
    db.commit()
    extra = data.replace(
        b"20260912,17:12:57,36000000.00,,37023170.00",
        b"20260911,10:00:00,1.00,,42419711.00")
    assert extra != data

    original = service._parse_all_sources
    inside = threading.Event()
    release = threading.Event()

    def hooked(*args, **kwargs):
        inside.set()
        if not release.wait(10):
            raise TimeoutError("重解析的解析步骤没有被放行")
        return original(*args, **kwargs)

    monkeypatch.setattr(service, "_parse_all_sources", hooked)
    reparse_done = threading.Event()
    upload_done = threading.Event()
    results: dict[str, object] = {}

    def run_reparse():
        session = SessionLocal()
        try:
            results["reparse"] = service.reparse_statement(
                session, book.id, first["id"])
            session.commit()
        except BaseException as exc:  # noqa: BLE001
            results["reparse_error"] = exc
            session.rollback()
        finally:
            session.close()
            reparse_done.set()

    def run_upload():
        session = SessionLocal()
        try:
            results["upload"] = service.upload_statement(
                session, book.id, admin_user, "九月补传.xlsx", extra, cash.id)
            session.commit()
        except BaseException as exc:  # noqa: BLE001
            results["upload_error"] = exc
            session.rollback()
        finally:
            session.close()
            upload_done.set()

    reparse_thread = threading.Thread(target=run_reparse, daemon=True)
    upload_thread = threading.Thread(target=run_upload, daemon=True)
    reparse_thread.start()
    assert inside.wait(10)
    upload_thread.start()
    assert not upload_done.wait(0.5), (
        "重解析拿到账户锁做解析时，补传不应该已经落库")
    release.set()
    reparse_thread.join(timeout=20)
    upload_thread.join(timeout=20)
    assert not reparse_thread.is_alive() and not upload_thread.is_alive()
    assert not results.get("reparse_error"), results
    assert not results.get("upload_error"), results

    db.expire_all()
    rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == first["id"])).all()
    assert len(rows) == 6
    assert results["upload"]["duplicates_ignored"] == 4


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


def test_人工修改流水与制证并发_不能在挂凭证后按旧状态写入(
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
        _lock_and_mark(other, row_id, voucher.id)

        thread, done, errors = _run_in_thread(
            lambda s: service.update_row(s, book.id, row_id,
                                         {"status": "IGNORED"}))
        assert not done.wait(2.0), "人工修改没有等待制证事务"

        other.commit()
    finally:
        other.close()

    assert done.wait(20.0), "制证提交后人工修改仍未完成"
    thread.join(timeout=1.0)
    assert len(errors) == 1 and isinstance(errors[0], ValueError), errors
    assert "已经生成了凭证" in str(errors[0])

    db.expire_all()
    fresh = db.get(BankStatementRow, row_id)
    assert fresh is not None
    assert fresh.status == STATUS_POSTED
    assert fresh.matched_voucher_id == voucher.id
