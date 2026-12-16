from __future__ import annotations

import threading
from datetime import date

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Book, TaxDeclaration
from app.taxdecl import forms as F
from app.taxdecl import service, storage
from app.taxdecl.parser import ParsedDeclaration, ParsedForm


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "tax_storage_dir", str(tmp_path / "tax"))
    return tmp_path / "tax"


def _launch(fn):
    done = threading.Event()
    box = {}

    def target():
        try:
            box["result"] = fn()
        except BaseException as exc:
            box["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, done, box


def test_删除复查引用与同内容上传必须串行(
        db, book, admin_user, store, monkeypatch):
    data = b"same tax declaration bytes"
    second_parse = {"enabled": False, "entered": threading.Event()}

    def fake_parse(_path, filename):
        if second_parse["enabled"]:
            second_parse["entered"].set()
        return ParsedDeclaration(
            filename=filename,
            forms=[ParsedForm(
                form=F.VAT_SME,
                title=F.FORM_NAMES[F.VAT_SME],
                period_end=date(2026, 3, 31),
            )],
        )

    monkeypatch.setattr(service, "parse_declaration", fake_parse)
    first = service.ingest(db, book, admin_user, "第一次.pdf", data)[0]
    declaration_id = first["id"]
    stored_name = db.get(TaxDeclaration, declaration_id).stored_name
    path = storage.path_for(stored_name)
    assert path.exists()
    second_parse["enabled"] = True

    entered = threading.Event()
    release = threading.Event()
    real_remove = storage.remove

    def parked_remove(relative):
        assert relative == stored_name
        entered.set()
        if not release.wait(10):
            raise TimeoutError("删除线程没有被放行")
        return real_remove(relative)

    monkeypatch.setattr(storage, "remove", parked_remove)

    def remove_declaration():
        with SessionLocal() as session:
            service.remove(session, book.id, declaration_id)

    def ingest_again():
        with SessionLocal() as session:
            current_book = session.get(Book, book.id)
            return service.ingest(
                session, current_book, admin_user, "第二次.pdf", data)

    remove_thread, remove_done, remove_box = _launch(remove_declaration)
    try:
        assert entered.wait(10), "删除请求没有进入原件清理阶段"
        ingest_thread, ingest_done, ingest_box = _launch(ingest_again)
        assert not second_parse["entered"].wait(0.4), (
            "上传在删除完成复查和删盘前就穿透了账套锁")
    finally:
        release.set()

    assert remove_done.wait(20)
    assert ingest_done.wait(20)
    remove_thread.join(timeout=1)
    ingest_thread.join(timeout=1)
    assert "error" not in remove_box, remove_box
    assert "error" not in ingest_box, ingest_box

    db.expire_all()
    assert db.scalar(select(func.count()).select_from(TaxDeclaration).where(
        TaxDeclaration.book_id == book.id)) == 1
    assert path.exists(), "并发重传的新行提交后，共享原件又被旧删除请求带走了"
