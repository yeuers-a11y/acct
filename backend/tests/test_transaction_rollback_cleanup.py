"""数据库回滚时对外部文件副作用的清理。"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.bankstatement import service
from app.bankstatement import storage as statement_storage
from app.core.config import settings
from app.core.hooks import rollback_cleanup
from app.models import Subject, SystemSetting
from app.sharedcard.ctx import Ctx
from app.taxdecl import forms as tax_forms
from app.taxdecl import service as tax_service
from app.invoice import service as invoice_service
from app.invoice import storage as invoice_storage

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "statements"


def test_保存点回滚不清理_顶层回滚才清理(db, tmp_path):
    path = tmp_path / "upload.bin"
    path.write_bytes(b"original")
    rollback_cleanup(db, lambda: path.unlink(missing_ok=True))

    with pytest.raises(RuntimeError):
        with db.begin_nested():
            db.add(SystemSetting(key="nested_rollback_only", value="x"))
            db.flush()
            raise RuntimeError("内层失败")

    assert path.exists(), "保存点回滚不能删掉外层事务仍可能引用的文件"
    db.rollback()
    assert not path.exists()


def test_对账单写流水失败后回滚会删掉刚落盘的原件(
        db, book, admin_user, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "statement_storage_dir", str(tmp_path / "statements"))
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id,
        Subject.year == book.start_year,
        Subject.code == "1002",
    ))
    assert parent is not None
    parent.is_leaf = False
    db.flush()
    cash = Subject(
        book_id=book.id,
        year=book.start_year,
        code="100201",
        name="基本户",
        parent_id=parent.id,
        level=parent.level + 1,
        category="ASSET",
        direction="DEBIT",
        is_leaf=True,
        carry_forward=False,
        sort_no=1,
        active=True,
    )
    db.add(cash)
    db.commit()

    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()

    def fail_after_store(*args, **kwargs):
        raise RuntimeError("写流水失败")

    monkeypatch.setattr(service, "_store_rows", fail_after_store)
    with pytest.raises(RuntimeError, match="写流水失败"):
        service.upload_statement(
            db, book.id, admin_user, "招商9月.xlsx", data, cash.id)

    files = [path for path in (tmp_path / "statements").rglob("*") if path.is_file()]
    assert len(files) == 1, "失败发生前原件应已落盘，用来验证回滚清理"
    db.rollback()
    assert not [path for path in (tmp_path / "statements").rglob("*") if path.is_file()]


def test_税务申报提交失败回滚后删掉新原件(
        db, book, admin_user, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "tax_storage_dir", str(tmp_path / "tax"))
    form = SimpleNamespace(
        form=next(iter(tax_forms.SUPPORTED_FORMS)),
        period_start=None,
        period_end=date(2026, 3, 31),
        warnings=[],
        values={},
    )
    parsed = SimpleNamespace(forms=[form], taxpayer="", tax_no="")
    monkeypatch.setattr(
        tax_service, "parse_declaration", lambda *args, **kwargs: parsed)

    def fail_commit(session):
        raise RuntimeError("提交失败")

    monkeypatch.setattr(Session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="提交失败"):
        tax_service.ingest(
            db, book, admin_user, "申报.pdf", b"%PDF-fake")

    assert not [
        path for path in (tmp_path / "tax").rglob("*") if path.is_file()]


def test_共享卡上下文提交失败会回滚并回收共享原件(
        db, admin_user, tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "statement_storage_dir", str(tmp_path / "statements"))
    relative = statement_storage.store_shared("xlsx", b"shared-statement")
    path = statement_storage.path_for(relative)
    ctx = Ctx(db, admin_user, autocommit=False)
    ctx.on_rollback(lambda: statement_storage.delete(relative))

    def fail_commit(session):
        raise RuntimeError("提交失败")

    monkeypatch.setattr(Session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="提交失败"):
        ctx.commit()

    assert not path.exists()


def test_发票建批次行失败时会清掉已落盘的暂存文件(
        db, admin_user, tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "invoice_storage_dir", str(tmp_path / "invoices"))
    relative = invoice_storage.stage_temp_bytes(b"%PDF-fake")
    path = invoice_storage.path_for(relative)
    assert path.exists()

    with pytest.raises(Exception):
        invoice_service._stage_batch(
            db, 999999999, admin_user, [("发票.pdf", relative)], [])

    assert not path.exists()
