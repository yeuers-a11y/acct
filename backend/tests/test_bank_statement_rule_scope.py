"""流水科目规则**按卡隔离**（2026-12-09）。

**为什么要有这一组用例**：规则原来**账套级**的 —— 同一本账里几张卡
共用一份规则，匹配时把账套下全部规则拿去逐行比对。于是 A 卡的「手续费」
规则会命中 B 卡的流水，B 卡的流水被记到一个**看着像对的**科目上，错得连
痕迹都没有。

这几条用例守住三件事：

1. **A 卡的规则不命中 B 卡的流水**（隔离本身）；
2. **两张卡可以有各自的同关键词规则**（唯一键带着卡）；
3. **没指定卡的规则不参与匹配**（迁移 0079 留下的老规则不许偷偷生效）。
"""
from __future__ import annotations

import pathlib

import pytest

from app.bankstatement import service
from app.core.config import settings
from app.models.bankstatement import PLAN_PENDING, PLAN_RULE

from .test_bank_statement_service import add_sub_subject

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "statements"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "statement_storage_dir", str(tmp_path / "statements"))
    return tmp_path / "statements"


@pytest.fixture
def card_a(db, book):
    """第一张卡（1002 下的一个明细科目）。"""
    return add_sub_subject(db, book, "1002", "100201", "基本户", 1)


@pytest.fixture
def card_b(db, book):
    """第二张卡 —— **同一个账套**下的另一个银行账户。"""
    return add_sub_subject(db, book, "1002", "100202", "工资户", 2)


def _upload(db, book, user, card, filename="招商9月.xlsx"):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    return service.upload_statement(db, book.id, user, filename, data, card.id)


def _keyword_of(db, book, statement) -> str:
    """取这份对账单里第一行的摘要前几个字 —— 拿它当关键词。"""
    rows = service.list_rows(db, book.id, statement["id"])
    for row in rows:
        if row["summary"]:
            return row["summary"][:4]
    raise AssertionError("这份样例里没有带摘要的行")


def _plan_subject(db, book, statement, keyword):
    """命中关键词的那一行的对方科目 id（没命中就是 ``None``）。"""
    rows = service.list_rows(db, book.id, statement["id"])
    hit = [r for r in rows if r["summary"].startswith(keyword)]
    assert hit, f"找不到摘要以「{keyword}」开头的行"
    row = hit[0]
    if row["plan_status"] != PLAN_RULE:
        return None
    return row["plan_subjects"][0]["subject_id"]


def test_卡A的规则不命中卡B的流水(db, book, admin_user, card_a, card_b,
                                 store, subjects):
    """**隔离本身**：A 卡的规则不越界命中 B 卡的流水。"""
    stmt_a = _upload(db, book, admin_user, card_a)
    stmt_b = _upload(db, book, admin_user, card_b, "招商9月工资户.xlsx")
    keyword = _keyword_of(db, book, stmt_a)

    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": card_a.code,
        "match_field": "SUMMARY", "keyword": keyword,
        "subject_id": subjects["560202"].id, "priority": 0, "active": True})

    assert _plan_subject(db, book, stmt_a, keyword) == subjects["560202"].id, (
        "A 卡自己的规则没命中 A 卡的流水")
    assert _plan_subject(db, book, stmt_b, keyword) is None, (
        "A 卡的规则命中了 B 卡的流水 —— 规则没有按卡隔离")


def test_两张卡各有各的同关键词规则(db, book, admin_user, card_a, card_b,
                                    store, subjects):
    """**同一本账、同一关键词、两张卡各记各的** —— 唯一键带着卡。"""
    stmt_a = _upload(db, book, admin_user, card_a)
    stmt_b = _upload(db, book, admin_user, card_b, "招商9月工资户.xlsx")
    keyword = _keyword_of(db, book, stmt_a)

    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": card_a.code,
        "match_field": "SUMMARY", "keyword": keyword,
        "subject_id": subjects["560202"].id, "priority": 0, "active": True})
    # **同样的关键词、同样的匹配列** —— 只因为卡不同，就允许存在。
    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": card_b.code,
        "match_field": "SUMMARY", "keyword": keyword,
        "subject_id": subjects["560301"].id, "priority": 0, "active": True})

    assert _plan_subject(db, book, stmt_a, keyword) == subjects["560202"].id
    assert _plan_subject(db, book, stmt_b, keyword) == subjects["560301"].id


def test_同一张卡里同关键词不许重复(db, book, admin_user, card_a, store,
                                    subjects):
    """唯一键仍然是（账套 + 卡 + 匹配列 + 关键词）—— 卡内重复要当场拒。"""
    payload = {
        "account_subject_code": card_a.code,
        "match_field": "SUMMARY", "keyword": "运费",
        "subject_id": subjects["560202"].id, "priority": 0, "active": True}
    service.create_rule(db, book.id, admin_user, payload)
    with pytest.raises(ValueError) as exc:
        service.create_rule(db, book.id, admin_user, dict(payload))
    assert "已经有" in str(exc.value), f"提示没说明白：{exc.value}"


def test_没指定卡的规则不参与匹配(db, book, admin_user, card_a, store,
                                   subjects):
    """迁移 0079 留下的老规则（``account_subject_code`` 为空）**不生效**。

    说不清管哪张卡的规则继续对所有卡生效，就是把「全局共享」这个毛病
    留着 —— 那正是这次要改掉的东西。
    """
    from app.models import BankStatementRule
    stmt_a = _upload(db, book, admin_user, card_a)
    keyword = _keyword_of(db, book, stmt_a)
    # **绕过服务层直接写一条「没指定卡」的规则** —— 模拟迁移 0079 之后
    # 留在库里的老规则。
    db.add(BankStatementRule(
        book_id=book.id, account_subject_code="",
        match_field="SUMMARY", keyword=keyword,
        subject_id=subjects["560202"].id, priority=0, active=True))
    db.commit()
    service._replan_rules(db, book.id)
    db.commit()

    rows = service.list_rows(db, book.id, stmt_a["id"])
    hit = [r for r in rows if r["summary"].startswith(keyword)]
    assert hit, "找不到摘要以关键词开头的行"
    assert hit[0]["plan_status"] == PLAN_PENDING, (
        "没指定卡的规则不该命中任何流水")


def test_新建规则必须选卡(db, book, admin_user, card_a, store, subjects):
    """**不选卡不许建** —— 省得又攒下一条说不清算哪张卡的规则。"""
    with pytest.raises(ValueError) as exc:
        service.create_rule(db, book.id, admin_user, {
            "match_field": "SUMMARY", "keyword": "运费",
            "subject_id": subjects["560202"].id, "priority": 0, "active": True})
    assert "卡" in str(exc.value), f"提示没说明白：{exc.value}"


def test_规则不能绑到不是银行账户的科目(db, book, admin_user, store, subjects):
    """卡只能是 1002 银行存款下面的**明细**科目。"""
    with pytest.raises(ValueError) as exc:
        service.create_rule(db, book.id, admin_user, {
            "account_subject_code": "560202",
            "match_field": "SUMMARY", "keyword": "运费",
            "subject_id": subjects["560202"].id, "priority": 0, "active": True})
    assert "银行账户" in str(exc.value), f"提示没说明白：{exc.value}"
