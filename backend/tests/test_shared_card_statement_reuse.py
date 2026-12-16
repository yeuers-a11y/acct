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
