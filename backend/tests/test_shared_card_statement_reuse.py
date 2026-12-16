"""共享卡与「流水对账」之间的那份对账单只该传一次。

用户口径（2026-11-16）：A 账套 100201 与 B 账套 100203 是同一张卡，
在 A 的流水对账页传了 100201 的对账单之后，B 那一页和那张卡都不该再传一遍。

这一组钉住三件事：
  · 科目属于共享卡时，宿主上传**同时登记到卡**；
  · 卡上已经有这一期时，宿主的再次上传**被挡下**（同一份流水传两遍会记两遍账）；
  · 本账套的台账里**列出卡上的那份对账单**（只读引用）。
"""
from __future__ import annotations

import pathlib

import pytest
from sqlalchemy import select

from app.api import bank_statements as api
from app.core.config import settings
from app.models import Subject

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "statements"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "statement_storage_dir", str(tmp_path / "statements"))
    return tmp_path / "statements"


@pytest.fixture
def cash(db, book):
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    parent.is_leaf = False
    db.flush()
    sub = Subject(book_id=book.id, year=book.start_year, code="100201", name="基本户",
                  parent_id=parent.id, level=parent.level + 1, category="ASSET",
                  direction="DEBIT", is_leaf=True, carry_forward=False, sort_no=1,
                  active=True)
    db.add(sub)
    db.commit()
    db.refresh(sub)
    return sub


def _card(book, code, card_id=7, name="工行卡"):
    return {"id": card_id, "name": name, "bank_name": "工行", "account_no": "6222",
            "members": [{"book_id": book.id, "subject_code": code,
                         "subject_name": "基本户", "enabled": True}]}


def _upload(client, auth, book, cash, name="cmb_csv.xlsx"):
    data = (FIXTURES / name).read_bytes()
    return client.post(
        f"/api/books/{book.id}/bank-statements", headers=auth,
        files={"file": (name, data, "application/octet-stream")},
        data={"account_subject_id": str(cash.id)},
    )


def test_科目属于共享卡时上传同时登记到卡(client, auth, db, book, cash, store, monkeypatch):
    card = _card(book, cash.code)
    monkeypatch.setattr(api.shared_cards, "card_for_subject", lambda *a, **k: card)
    seen = {}

    def _register(user_id, card_id, **kwargs):
        seen.update(kwargs, card_id=card_id)
        return {}

    monkeypatch.setattr(api.shared_cards, "register_statement", _register)

    r = _upload(client, auth, book, cash)

    assert r.status_code == 201, r.text
    assert r.json()["shared_card"]["synced"] is True
    # **登记的是同一份原件**：文件名与落盘账套都来自这次上传。
    assert seen["card_id"] == card["id"]
    assert seen["book_id"] == book.id
    assert seen["data"] == (FIXTURES / "cmb_csv.xlsx").read_bytes()


def test_卡上已有这一期时照常上传_卡那边按重复忽略(client, auth, db, book, cash, store,
                                             monkeypatch):
    """卡上已有这一期不再挡住宿主上传 —— 重复的那一份由卡自己忽略。"""
    card = _card(book, cash.code)
    monkeypatch.setattr(api.shared_cards, "card_for_subject", lambda *a, **k: card)
    seen = {}

    def _register(user_id, card_id, **kwargs):
        seen.update(kwargs, card_id=card_id)
        return {"duplicate": True}

    monkeypatch.setattr(api.shared_cards, "register_statement", _register)

    r = _upload(client, auth, book, cash)

    assert r.status_code == 201, r.text
    assert r.json()["shared_card"]["synced"] is True
    assert seen["card_id"] == card["id"]
    # 本账套这一份照常落库：页面不再被卡上那一份挡住。
    from app.models import BankStatement
    assert len(db.scalars(select(BankStatement).where(
        BankStatement.book_id == book.id)).all()) == 1


def test_登记失败不回滚宿主那一份(client, auth, db, book, cash, store, monkeypatch):
    from fastapi import HTTPException

    card = _card(book, cash.code)
    monkeypatch.setattr(api.shared_cards, "card_for_subject", lambda *a, **k: card)

    def _boom(*a, **k):
        raise HTTPException(500, "共享卡写不进去")

    monkeypatch.setattr(api.shared_cards, "register_statement", _boom)

    r = _upload(client, auth, book, cash)

    assert r.status_code == 201
    assert r.json()["shared_card"]["synced"] is False
    assert "共享卡" in r.json()["shared_card"]["message"]


def test_本账套台账里列出卡上的对账单(client, auth, db, book, cash, store, monkeypatch):
    monkeypatch.setattr(api.shared_cards, "cards_of_book",
                        lambda *a, **k: [_card(book, cash.code)])
    monkeypatch.setattr(api.shared_cards, "card_statements", lambda *a, **k: [{
        "id": 11, "filename": "9月.xlsx", "period_start": "2026-09-01",
        "period_end": "2026-09-30", "row_count": 3, "income_total": "100.00",
        "expense_total": "50.00", "closing_balance": "50.00",
    }])

    r = client.get(f"/api/books/{book.id}/bank-statements", headers=auth)

    assert r.status_code == 200
    shared = [item for item in r.json() if item.get("source") == "shared_card"]
    assert len(shared) == 1
    assert shared[0]["read_only"] is True
    assert shared[0]["shared_card"]["id"] == 7
    assert shared[0]["filename"] == "9月.xlsx"
    assert shared[0]["id"] is None


def test_同账套登记多个科目时不把第一项冒充成对账单账户(
        client, auth, db, book, cash, store, monkeypatch):
    """对账单属于整张卡；没有成员选择上下文时不能猜一个现金科目。"""
    card = _card(book, cash.code)
    card["members"].append({
        "book_id": book.id, "subject_code": "100202",
        "subject_name": "一般户", "enabled": True,
    })
    monkeypatch.setattr(api.shared_cards, "cards_of_book", lambda *a, **k: [card])
    monkeypatch.setattr(api.shared_cards, "card_statements", lambda *a, **k: [{
        "id": 11, "filename": "9月.xlsx", "period_start": "2026-09-01",
        "period_end": "2026-09-30", "row_count": 3, "income_total": "100.00",
        "expense_total": "50.00", "closing_balance": "50.00",
    }])

    response = client.get(f"/api/books/{book.id}/bank-statements", headers=auth)

    assert response.status_code == 200
    shared = [item for item in response.json()
              if item.get("source") == "shared_card"]
    assert len(shared) == 1
    assert shared[0]["account_subject_code"] == ""
    assert shared[0]["account_subject_name"] == ""


def test_共享卡不可用时台账照常(client, auth, db, book, cash, store, monkeypatch):
    from fastapi import HTTPException

    def _unavailable(*a, **k):
        raise HTTPException(503, "共享卡对账未启用")

    monkeypatch.setattr(api.shared_cards, "cards_of_book", _unavailable)
    monkeypatch.setattr(api.shared_cards, "card_for_subject", _unavailable)

    assert client.get(f"/api/books/{book.id}/bank-statements", headers=auth).status_code == 200
    assert _upload(client, auth, book, cash).status_code == 201


def test_查不到卡上有什么时也放行上传(client, auth, db, book, cash, store, monkeypatch):
    from fastapi import HTTPException

    card = _card(book, cash.code)
    monkeypatch.setattr(api.shared_cards, "card_for_subject", lambda *a, **k: card)

    def _boom(*a, **k):
        raise HTTPException(504, "共享卡服务超时")

    monkeypatch.setattr(api.shared_cards, "register_statement", _boom)

    r = _upload(client, auth, book, cash)

    # 卡那边查不了，是它的事：宿主这一份照样落库，只是没同步过去。
    assert r.status_code == 201, r.text
    assert r.json()["shared_card"]["synced"] is False


def test_本账套台账批量读取共享卡不随卡数增长(client, auth, db, book, admin_user):
    from datetime import date
    from decimal import Decimal

    from sqlalchemy import event

    from app.core.db import engine
    from app.ledger.cache import clear_all
    from app.models.sharedcard import SharedCardCard, SharedCardMember, SharedCardStmt
    from app.sharedcard.access import grant_sharedcard_access

    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    db.commit()

    def add_card(index: int) -> None:
        card = SharedCardCard(
            name=f"共享卡{index}",
            bank_name="测试银行",
            account_no=f"6222000{index}",
            owner_user_id=admin_user.id,
        )
        db.add(card)
        db.flush()
        db.add(SharedCardMember(
            book_id=book.id,
            card_id=card.id,
            subject_code=f"10020{index}",
            subject_name=f"账户{index}",
            enabled=True,
        ))
        db.add(SharedCardStmt(
            book_id=book.id,
            card_id=card.id,
            filename=f"卡{index}.xlsx",
            period_start=date(2026, index, 1),
            period_end=date(2026, index, 28),
            closing_balance=Decimal("100.00"),
            income_total=Decimal("10.00"),
            expense_total=Decimal("5.00"),
            row_count=3,
            column_mapping={},
            meta={},
            diagnosis=[],
        ))
        db.commit()

    def fetch() -> tuple[list[dict], list[str]]:
        statements: list[str] = []

        def capture(_conn, _cursor, sql, _params, _context, _executemany):
            if "from sharedcard_" in sql.lower():
                statements.append(sql)

        clear_all()
        event.listen(engine, "before_cursor_execute", capture)
        try:
            response = client.get(
                f"/api/books/{book.id}/bank-statements", headers=auth)
        finally:
            event.remove(engine, "before_cursor_execute", capture)
        assert response.status_code == 200, response.text
        return response.json(), statements

    try:
        add_card(1)
        one, one_sql = fetch()
        add_card(2)
        add_card(3)
        three, three_sql = fetch()
    finally:
        clear_all()

    shared_one = [item for item in one if item.get("source") == "shared_card"]
    shared_three = [item for item in three if item.get("source") == "shared_card"]
    assert len(shared_one) == 1
    assert len(shared_three) == 3
    assert sorted(item["filename"] for item in shared_three) == [
        "卡1.xlsx", "卡2.xlsx", "卡3.xlsx"]
    assert len(three_sql) == len(one_sql), (one_sql, three_sql)


def test_共享卡台账复用宿主请求快照(db, book, admin_user, monkeypatch):
    from sqlalchemy import select, update

    from app.api.bank_statements import list_statements
    from app.core.db import SessionLocal
    from app.ledger.cache import clear_all
    from app.models import Book
    from app.sharedcard import service as sharedcard_service
    from app.sharedcard.access import grant_sharedcard_access

    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    db.commit()
    seen: dict[str, object] = {}

    def probe(book_id, ctx):
        seen["same_db"] = ctx.db is db
        seen["before"] = ctx.db.scalar(
            select(Book.data_version).where(Book.id == book.id))
        with SessionLocal() as other:
            other.execute(
                update(Book)
                .where(Book.id == book.id)
                .values(data_version=Book.data_version + 1)
            )
            other.commit()
        seen["after"] = ctx.db.scalar(
            select(Book.data_version).where(Book.id == book.id))
        return {"cards": [], "statements": {}}

    monkeypatch.setattr(
        sharedcard_service, "cards_for_book_with_statements", probe)
    clear_all()
    try:
        result = list_statements(
            request=None, book=book, db=db, user=admin_user)
    finally:
        clear_all()

    assert result == []
    assert seen["same_db"] is True
    assert seen["after"] == seen["before"]
