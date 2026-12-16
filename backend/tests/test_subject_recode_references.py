"""科目改码必须保住按编码保存的配置和历史关联。"""
from __future__ import annotations

from app.accounting.subjects import subject_facts
from app.models import (
    BankStatementRule, ReportCell, ReportTemplate, SharedCardCard,
    SharedCardMember, Subject, TaxdeclAccountSetting,
)
from app.accounting.years import ensure_book_year


def _create(client, auth, book, code, name="改码引用测试"):
    response = client.post(f"/api/books/{book.id}/subjects", headers=auth, json={
        "code": code, "name": name, "category": "ASSET", "direction": "DEBIT",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _patch(client, auth, book, subject_id, code):
    return client.patch(
        f"/api/books/{book.id}/subjects/{subject_id}",
        headers=auth, json={"code": code},
    )


def test_按编码引用的配置全部阻止改码并点名(client, auth, db, book):
    subject_id = _create(client, auth, book, "9960")
    code = "9960"

    year_row = ensure_book_year(db, book, 2026)
    year_row.profit_subject_code = code
    year_row.retained_subject_code = code
    db.add_all([
        TaxdeclAccountSetting(
            book_id=book.id, year=0, item="revenue", subject_code=code),
        BankStatementRule(
            book_id=book.id, account_subject_code=code,
            match_field="SUMMARY", keyword="手续费", subject_id=subject_id),
    ])
    card = SharedCardCard(name="改码共享卡")
    db.add(card)
    db.flush()
    db.add(SharedCardMember(
        book_id=book.id, card_id=card.id, subject_code=code,
        counterparty_code=code))
    template = ReportTemplate(
        book_id=book.id, code="RECODE_REF_TEST", name="改码引用测试",
        type="CUSTOM", is_builtin=False)
    db.add(template)
    db.flush()
    db.add(ReportCell(
        template_id=template.id, row_no=1, col_no=1,
        formula='科目("9960","期末余额")'))
    db.commit()

    facts = subject_facts(db, db.get(Subject, subject_id))
    assert facts["code_blockers"] == [
        "本年利润科目设置",
        "未分配利润科目设置",
        "1 项税务比对科目设置",
        "1 条流水科目规则",
        "1 条共享卡科目配置",
        "1 个报表公式",
    ]
    assert facts["can_change_code"] is False

    response = _patch(client, auth, book, subject_id, "9960X")
    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    for label in ("本年利润", "税务比对", "流水科目规则", "共享卡", "报表公式"):
        assert label in detail, detail
    db.expire_all()
    assert db.get(Subject, subject_id).code == code


def test_下级和跨年同码科目阻止改码(client, auth, db, book):
    parent_id = _create(client, auth, book, "9970", "有下级")
    child = client.post(f"/api/books/{book.id}/subjects", headers=auth, json={
        "code": "997001", "name": "下级", "category": "ASSET",
        "direction": "DEBIT", "parent_id": parent_id,
    })
    assert child.status_code == 201, child.text

    standalone_id = _create(client, auth, book, "9971", "跨年同码")
    ensure_book_year(db, book, 2027)
    db.commit()
    peer = client.post(
        f"/api/books/{book.id}/subjects",
        headers=auth, params={"year": 2027},
        json={"code": "9971", "name": "次年度同账户",
              "category": "ASSET", "direction": "DEBIT"},
    )
    assert peer.status_code == 201, peer.text

    child_facts = subject_facts(db, db.get(Subject, parent_id))
    assert "1 个下级科目" in child_facts["code_blockers"]
    assert _patch(client, auth, book, parent_id, "9970X").status_code == 400

    peer_facts = subject_facts(db, db.get(Subject, standalone_id))
    assert "1 个其他年度的同编码科目" in peer_facts["code_blockers"]
    assert _patch(client, auth, book, standalone_id, "9971X").status_code == 400
