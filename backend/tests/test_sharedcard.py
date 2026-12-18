"""共享卡对账的**端到端**用例。

这一组盯的是「一张卡被多个账套共用」这条主线能不能真的成立：

    3 个账套共用一张卡 → 上传**一份**对账单 → 每一行判给某个账套 →
    各账套记到这张卡上的数**加起来**等于这张卡的真实数。

**共享卡只对账，不制证**（1.1.0 起）：凭证是用户自己在账上录的，它不替
用户猜对方科目。所以这里守的是**核对**，不是记账：

1. **归属正确**：每一行由用户**人工指定**归属（1.2.0 起没有规则自动判定了）。
2. **少记看得出来**：各账套该科目的**本期发生额**（账上动了多少）与
   **该记的**（对账单说该有多少）分借贷两侧比，就是这本账少记了多少。
3. **不污染宿主**：宿主的对账单台账一行不多 —— 共享卡的对账单是它自己的
   实体，不是宿主那一份。

**它从前是插件**：那一版把磁盘上那份插件装上、按 ``/api/plugins/{id}`` 访问。
内化进宿主之后，路由是 ``/api/sharedcard``，授权改由 ``sharedcard_access``
那张表管 —— 用例的业务部分一行没改，变的只有前缀与授权那一步。
"""
from __future__ import annotations

import base64
import json
import pathlib
import re
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import event, select, text

from app.core.db import SessionLocal
from app.models.accounting import Subject
from app.models.book import Book
from app.models.system import UserBook
from tests.conftest import build_voucher_factory

REPO = pathlib.Path(__file__).resolve().parents[2]
FIXTURES = REPO / "backend" / "tests" / "fixtures" / "statements"

#: 用哪份真实银行样例：5 行，收入支出都有，不是 PDF（不依赖 OCR 夹具）。
SAMPLE = "cmbc_xlsx.xlsx"
#: 这份样例的期初余额（期末 75844188.00 减去本期净额 69996871.00）。
OPENING = Decimal("5847317.00")
#: 超出 PostgreSQL INTEGER 的编号，用来守入口校验。
HUGE = 2_147_483_648


@pytest.fixture
def shared(db, admin_user):
    """宿主自己的共享卡路由前缀，并给这个账号开通共享卡授权。

    **它从前是插件**：那一版把磁盘上那份插件装上、按插件 id 授权、重启运行时。
    内化之后授权落在 ``sharedcard_access`` 那张表上（迁移 0061 把插件时代的
    名单搬了过来），判据仍是「显式授权」—— 没授权的人看到的是「共享卡对账
    不可用」。
    """
    from app.sharedcard.access import grant_sharedcard_access

    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    return "/api/sharedcard"


@pytest.fixture
def books3(db, admin_user):
    """三个账套。

    三个账套用**不同的现金科目**（这正是「同一张卡在不同账套编码不同」的
    场景）：100203、100206，以及一个 **1001 库存现金**（验证共享卡支持
    1001 族 —— 宿主那条流水对账线只认 1002）。
    """
    from app.accounting.periods import create_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart

    books = []
    for index in range(3):
        tag = uuid.uuid4().hex[:8]
        book = Book(company_name=f"共享卡公司{tag}", name=f"共享账套{index + 1}",
                    start_year=2026, start_month=1)
        db.add(book)
        db.flush()
        create_periods(db, book)
        install_chart(db, book.id)
        by = ensure_book_year(db, book, 2026)
        by.init_subjects_at = datetime.now(timezone.utc)
        by.init_subjects_source = "CHART"
        db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
        books.append(book)
    db.commit()
    for book in books:
        db.refresh(book)
    return books


def _leaf(db, book, parent_code: str, code: str, name: str):
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == parent_code))
    # 父科目先不再是末级 —— 库层触发器 ``fn_subject_leaf_parent_guard``
    # 判的是「父科目不能是末级」。
    parent.is_leaf = False
    db.flush()
    subject = Subject(book_id=book.id, year=book.start_year, code=code, name=name,
                      parent_id=parent.id, level=parent.level + 1, category=parent.category,
                      direction=parent.direction, is_leaf=True, carry_forward=False,
                      sort_no=1, active=True)
    db.add(subject)
    db.commit()
    db.refresh(subject)
    return subject


@pytest.fixture
def cash_subjects(db, books3):
    """每本账的现金科目 + 对方科目。"""
    codes = [("1002", "100203", "银行存款-基本户"), ("1002", "100206", "银行存款-一般户"),
             ("1001", "100101", "库存现金-备用金")]
    out = []
    for book, (parent, code, name) in zip(books3, codes):
        cash = _leaf(db, book, parent, code, name)
        counter = _leaf(db, book, "2202", "224101", "其他应付款-往来款")
        out.append({"book": book, "cash": cash, "counter": counter})
    return out


@pytest.fixture
def outsider_book(db, admin_user):
    """一本**不在任何共享卡成员里**的账套，而且它在 ``book_list`` 里排在最前。

    宿主 ``book_list`` 的顺序是 ``sort_order → company_name → name`` —— 而
    ``company_name`` 是**用户自己起的名字**。所以要测「存储落在成员账套」这条
    规则，得有一本**排第一却不是成员**的账：否则「碰巧排第一」也能让这条规则
    看起来成立 —— 那样的闸门没有牙。
    """
    from app.accounting.periods import create_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart

    book = Book(company_name="AAA非成员公司", name="非成员账套",
                start_year=2026, start_month=1)
    db.add(book)
    db.flush()
    create_periods(db, book)
    install_chart(db, book.id)
    by = ensure_book_year(db, book, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
    db.commit()
    db.refresh(book)
    return book


def _json(response):
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# 1. 卡建得起来
# ---------------------------------------------------------------------------

def test_卡建得起来(shared, client, auth, books3):
    body = _json(client.post(shared + "/cards", headers=auth, json={
        "name": "基本户（三个账套共用）", "bank_name": "示例银行",
        "account_no": "6789", "cash_prefixes": "1001,1002",
    }))
    card_id = body["card"]["id"]
    cards = _json(client.get(shared + "/cards", headers=auth))["cards"]
    assert len(cards) == 1
    assert cards[0]["name"] == "基本户（三个账套共用）"
    assert cards[0]["cash_prefixes"] == ["1001", "1002"]


def test_成员科目必须过四道校验(shared, client, auth, db, books3, cash_subjects):
    """上级科目、停用科目、非现金族 —— 都要挡下来并说清楚为什么。"""
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "校验用卡"}))["card"]["id"]
    first = cash_subjects[0]["book"]

    # 1002 银行存款是**上级**科目，不能记账。
    bad = client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": first.id, "subject_code": "1002"})
    assert bad.status_code == 422
    assert "末级" in bad.json()["detail"]

    # 停用的科目也不行。
    cash = cash_subjects[0]["cash"]
    cash.active = False
    db.commit()
    bad = client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": first.id, "subject_code": cash.code})
    assert bad.status_code == 422
    assert "停用" in bad.json()["detail"]
    cash.active = True
    db.commit()

    # 2202 应付账款不是现金科目族 —— 拿它承载银行卡，余额永远对不上。
    bad = client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": first.id, "subject_code": "224101"})
    assert bad.status_code == 422
    assert "一级科目" in bad.json()["detail"]

    # 1001 库存现金下的末级科目**可以**承载共享卡。
    ok = _json(client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": first.id, "subject_code": cash.code}))
    assert ok["member"]["subject_code"] == cash.code


def test_现金科目按一级科目判(shared, client, auth, db, books3, cash_subjects):
    """**一级科目是 1001 或 1002** —— 判据是「它的一级科目」，不是「编码前缀」。

    界面上那个下拉只列一级科目在白名单里的科目（用户批注：不能选 1012
    「其他货币资金」）。判据只有一份实现（后端），所以下拉里选得到的，
    后端一定收；收不到的，界面也不该出现。
    """
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "一级科目用卡"}))["card"]["id"]
    book = books3[0]
    # 1012 其他货币资金 下挂一个末级科目 —— 一级科目不是 1001/1002，不该收。
    other = _leaf(db, book, "1012", "101201", "其他货币资金-第三方支付")
    bad = client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": book.id, "subject_code": other.code})
    assert bad.status_code == 422
    assert "1012" in bad.json()["detail"]

    # 目录里每个科目都带上一级科目编码 —— 前端就靠它筛下拉。
    catalog = _json(client.get(shared + "/catalog", headers=auth))
    for index, item in enumerate(cash_subjects):
        entry = next(row for row in catalog["books"] if row["id"] == item["book"].id)
        roots = {row["code"]: row["root_code"] for row in entry["subjects"]}
        assert roots[item["cash"].code] == ("1002" if index < 2 else "1001"), roots
        assert "1001" in entry["roots"] and "1002" in entry["roots"]
    first_entry = next(row for row in catalog["books"] if row["id"] == books3[0].id)
    first_roots = {row["code"]: row["root_code"] for row in first_entry["subjects"]}
    assert first_roots["101201"] == "1012"


def test_对方科目与默认对方科目被显式拒绝(shared, client, auth, cash_subjects):
    """**下线一个字段要显式接住它并报错** —— 不能悄悄丢掉。

    插件 1.1.0 起只对账、不制证，所以「默认对方科目」「对方科目」这两项
    都不存在了。老调用方还在传它们的话，接口要**说清楚为什么没有这一项**，
    而不是回 200、让用户以为设上了。
    """
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "对方科目用卡"}))["card"]["id"]
    item = cash_subjects[0]
    bad = client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": item["book"].id, "subject_code": item["cash"].code,
        "counterparty_code": item["counter"].code})
    assert bad.status_code == 422
    assert "不制证" in bad.json()["detail"]

    # 规则接口整块下线了（1.2.0 起）—— 老调用方再调它，要拿到**一句说清
    # 原因的**话，而不是没有信息量的 404。
    bad = client.post(shared + f"/cards/{card_id}/rules", headers=auth, json={
        "book_id": item["book"].id, "match_field": "cp_name",
        "match_mode": "contains", "pattern": "丙供应链"})
    assert bad.status_code == 422
    assert "下线" in bad.json()["detail"]


def test_制证路由已经下线(shared, client, auth, loaded):
    """**插件不再制证** —— 那个路由不该还在（还在就意味着它还能记账）。"""
    stmt_id = loaded["stmt_id"]
    response = client.post(shared + f"/statements/{stmt_id}/vouchers", headers=auth)
    assert response.status_code == 404, response.text


def test_卡可以删(shared, client, auth, loaded, cash_subjects):
    """删卡要连同成员、规则、对账单、流水行、归属一起删干净。

    **留着孤儿行毫无意义** —— 而它们会被别的卡列表读到，还会在复核队列里
    冒出来（用户会以为还有一张卡没处理）。
    """
    card_id = loaded["card_id"]
    stmt_id = loaded["stmt_id"]
    assert _json(client.get(shared + f"/cards/{card_id}/members",
                             headers=auth))["members"]
    body = _json(client.delete(shared + f"/cards/{card_id}", headers=auth))
    assert body["deleted"] is True
    # 卡没了。
    assert client.get(shared + f"/cards/{card_id}", headers=auth).status_code == 404
    cards = _json(client.get(shared + "/cards", headers=auth))["cards"]
    assert card_id not in [item["id"] for item in cards]
    # 成员也没了 —— 卡都没了，成员那一屏**与「卡不存在」同一件事**（2.4.0 起
    # 成员入口先过归属校验）。真正的判据是**库里没有孤儿行**：那才是
    # 「删干净了」。
    assert client.get(shared + f"/cards/{card_id}/members",
                      headers=auth).status_code == 404
    with SessionLocal() as db:
        left = db.execute(text(
            "SELECT count(*) FROM sharedcard_member WHERE card_id = :card"),
            {"card": card_id}).scalar()
    assert int(left or 0) == 0, f"删卡后还有 {left} 行成员没删掉"
    # 对账单与它的行、归属也没了 —— 复核队列里不该再冒出这张卡的东西。
    queue = _json(client.get(shared + "/queue", headers=auth))["queue"]
    assert stmt_id not in [item["statement_id"] for item in queue]


def test_删卡按表批量删除流水行(shared, client, auth, loaded):
    """一份对账单的多行流水一次 DELETE，不再逐行发语句。"""
    card_id = loaded["card_id"]
    with _count_table_deletes("sharedcard_row") as deletes:
        body = _json(client.delete(shared + f"/cards/{card_id}", headers=auth))
    assert body["deleted"] is True
    assert len(deletes) == 1, deletes
    assert "sharedcard_row.id IN" in deletes[0]


def test_共享卡批量写仍按账套隔离(
        shared, client, auth, loaded, books3, admin_user):
    """批量删除/更新不能借 id 越过账套范围，命中 0 行时数据原样保留。"""
    from app.models.sharedcard import SharedCardRow
    from app.models.system import SysUser
    from app.sharedcard.ctx import Ctx

    with SessionLocal() as session:
        row = session.execute(
            select(SharedCardRow.id, SharedCardRow.book_id, SharedCardRow.summary)
            .limit(1)
        ).one()
        other_book = next(book.id for book in books3 if book.id != row.book_id)
        ctx = Ctx(session, session.get(SysUser, admin_user.id), autocommit=False)
        assert ctx.data.update_many(
            "sharedcard_row", [{"id": row.id, "summary": "不应写入"}],
            book_id=other_book) == {"updated": 0}
        assert ctx.data.delete_many(
            "sharedcard_row", [row.id], book_id=other_book) == {"deleted": 0}
        session.rollback()

    with SessionLocal() as verify:
        saved = verify.get(SharedCardRow, row.id)
        assert saved is not None
        assert saved.summary == row.summary


def test_1001族的账套也能认领共享卡(shared, client, auth, cash_subjects):
    """宿主那条流水对账线只认 1002；共享卡这条线**两个族都认**。"""
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "含1001的卡"}))["card"]["id"]
    item = cash_subjects[2]
    body = _json(client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": item["book"].id, "subject_code": item["cash"].code}))
    assert body["member"]["subject_code"] == item["cash"].code


def test_共享卡归创建它的账号所有_别人看不见也改不了(shared, client, auth, admin_user,
                                                    plain_user, db):
    """**卡归建它的人**（2.4.0 起）。

    从前卡住在**全局表**里：写入要管理员、读取所有人可见 —— 于是两个人的卡
    混在同一张列表里，谁都能看见别人的卡（名字、银行、账号尾号）。

    现在卡表是**用户作用域**的表，归属由宿主钉死（写入时盖、读取时过滤、
    改与删只限本人），插件改不了。这一组盯的就是那条边界：

    1. 建卡**不再需要管理员** —— 普通账号自己就能建；
    2. 卡归建它的人（``owner_user_id`` 是他，不是管理员）；
    3. 别人**看不见**它（列表里没有，详情读不到）；
    4. 别人**改不了也删不掉**它。
    """
    from app.sharedcard.access import grant_sharedcard_access

    grant_sharedcard_access(db, plain_user.id, granted_by=admin_user.id)
    login = client.post("/api/auth/login",
                        json={"username": plain_user.username, "password": "staff123"})
    assert login.status_code == 200, login.text
    staff = {"Authorization": "Bearer " + login.json()["access_token"]}

    # 1) 普通账号**能**建卡了 —— 「全局表只有管理员能写」那条规矩不再适用。
    created = client.post(shared + "/cards", headers=staff, json={"name": "普通账号建的卡"})
    assert created.status_code == 200, created.text
    card_id = created.json()["card"]["id"]
    # 2) 归属是**他**，不是管理员。
    assert created.json()["card"]["owner_user_id"] == plain_user.id, created.json()

    # 3) 别人看不见：列表里没有，详情读不到（与「不存在」同一件事 ——
    #    不说「这张卡存在但不归你」，免得把卡片存在这件事本身也漏出去）。
    admin_cards = _json(client.get(shared + "/cards", headers=auth))["cards"]
    assert card_id not in [item["id"] for item in admin_cards], admin_cards
    assert client.get(shared + f"/cards/{card_id}", headers=auth).status_code == 404

    # 4) 别人改不了、删不掉。
    assert client.patch(shared + f"/cards/{card_id}", headers=auth,
                        json={"name": "管理员改的名字"}).status_code == 404
    assert client.delete(shared + f"/cards/{card_id}", headers=auth).status_code == 404

    # 主人在自己眼里看得到、也改得动。
    own = _json(client.get(shared + "/cards", headers=staff))["cards"]
    assert [item["id"] for item in own] == [card_id], own
    assert own[0]["owner_user_id"] == plain_user.id, own
    renamed = _json(client.patch(shared + f"/cards/{card_id}", headers=staff,
                                 json={"name": "改过的名字"}))
    assert renamed["card"]["name"] == "改过的名字", renamed
    assert client.delete(shared + f"/cards/{card_id}", headers=staff).status_code == 200


def test_所有人可见开关只对拥有全部成员账套的人开放且只读(
        shared, client, auth, admin_user, plain_user, db, cash_subjects):
    """**可见 ≠ 可改**（「所有人可见」默认关闭）。

    打开开关后，另一个用户只有在**拥有这张卡全部成员账套**时才能看到它：
    卡上的数要把各账套合起来才是完整的，少一本的视角本身就是错的。
    他能看成员、看工作台，但改卡、加删成员、传对账单仍只属于创建者。
    """
    from app.sharedcard.access import grant_sharedcard_access

    card_id = _card_with_members(shared, client, auth, cash_subjects)
    grant_sharedcard_access(db, plain_user.id, granted_by=admin_user.id)
    for item in cash_subjects:
        db.add(UserBook(user_id=plain_user.id, book_id=item["book"].id, role="OWNER"))
    db.commit()
    login = client.post("/api/auth/login",
                        json={"username": plain_user.username, "password": "staff123"})
    assert login.status_code == 200, login.text
    staff = {"Authorization": "Bearer " + login.json()["access_token"]}

    # 默认关闭：另一个人看不见（与「不存在」同一形态）。
    assert card_id not in [c["id"] for c in _json(
        client.get(shared + "/cards", headers=staff))["cards"]]
    assert client.get(shared + f"/cards/{card_id}", headers=staff).status_code == 404

    # 主人打开开关。
    updated = _json(client.patch(shared + f"/cards/{card_id}", headers=auth,
                                 json={"visible_to_all": True}))
    assert updated["card"]["visible_to_all"] is True

    # 拥有全部成员账套 → 看得到，而且知道自己不是主人。
    cards = _json(client.get(shared + "/cards", headers=staff))["cards"]
    mine = next(item for item in cards if item["id"] == card_id)
    assert mine["is_owner"] is False
    assert mine["visible_to_all"] is True
    detail = _json(client.get(shared + f"/cards/{card_id}", headers=staff))
    assert detail["is_owner"] is False and len(detail["members"]) == 3

    # 但改不了：改卡、加成员、删卡都只属于创建者。
    assert client.patch(shared + f"/cards/{card_id}", headers=staff,
                        json={"name": "别人改的名字"}).status_code == 403
    assert client.post(shared + f"/cards/{card_id}/members", headers=staff, json={
        "book_id": cash_subjects[0]["book"].id,
        "subject_code": cash_subjects[0]["cash"].code}).status_code == 403
    assert client.delete(shared + f"/cards/{card_id}", headers=staff).status_code == 403

    # 少一本成员账套 → 看不见了。
    grant = db.scalar(select(UserBook).where(
        UserBook.user_id == plain_user.id,
        UserBook.book_id == cash_subjects[-1]["book"].id))
    db.delete(grant)
    db.commit()
    assert card_id not in [c["id"] for c in _json(
        client.get(shared + "/cards", headers=staff))["cards"]]
    assert client.get(shared + f"/cards/{card_id}", headers=staff).status_code == 404


def test_没有成员账套的卡打开所有人可见也不外露(shared, client, auth, admin_user,
                                                plain_user, db, cash_subjects):
    """空卡没有「全部成员账套」可言 —— 不该因为开关被所有人看见。"""
    from app.sharedcard.access import grant_sharedcard_access

    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "空卡"}))["card"]["id"]
    _json(client.patch(shared + f"/cards/{card_id}", headers=auth,
                       json={"visible_to_all": True}))
    grant_sharedcard_access(db, plain_user.id, granted_by=admin_user.id)
    for item in cash_subjects:
        db.add(UserBook(user_id=plain_user.id, book_id=item["book"].id, role="OWNER"))
    db.commit()
    login = client.post("/api/auth/login",
                        json={"username": plain_user.username, "password": "staff123"})
    staff = {"Authorization": "Bearer " + login.json()["access_token"]}
    assert card_id not in [c["id"] for c in _json(
        client.get(shared + "/cards", headers=staff))["cards"]]


# ---------------------------------------------------------------------------
# 2. 归属规则：整块下线（1.2.0 起）
# ---------------------------------------------------------------------------

def _card_with_members(shared, client, auth, cash_subjects):
    """建一张卡并把三个账套都挂上去。"""
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "共享卡"}))["card"]["id"]
    for item in cash_subjects:
        _json(client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
            "book_id": item["book"].id, "subject_code": item["cash"].code}))
    return card_id


def test_规则接口已下线_说清原因而不是404(shared, client, auth, cash_subjects):
    """**下线一个功能也要说清楚为什么** —— 不能回一句没有信息量的 404。

    老页面（还没刷新的浏览器标签）会继续调这些接口。回 404 的话用户只会
    以为插件坏了；回一句「这个功能没有了，每一行都要人工指定归属」才是
    同一件事的两种说法。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    for method, path, body in (
        ("get", f"/cards/{card_id}/rules", None),
        ("post", f"/cards/{card_id}/rules", {"book_id": cash_subjects[0]["book"].id,
                                             "match_field": "cp_name",
                                             "match_mode": "contains", "pattern": "实业"}),
        ("patch", f"/cards/{card_id}/rules/1", {"pattern": "实业"}),
        ("delete", f"/cards/{card_id}/rules/1", None),
    ):
        response = client.request(method.upper(), shared + path, headers=auth, json=body)
        assert response.status_code == 422, (method, path, response.text)
        assert "下线" in response.json()["detail"], response.text


def test_按规则自动归属已下线(shared, client, auth, loaded):
    """「按规则自动归属」是规则的下游 —— 规则没了，它也就没有意义了。"""
    stmt_id = loaded["stmt_id"]
    response = client.post(shared + f"/statements/{stmt_id}/allocate", headers=auth)
    assert response.status_code == 422, response.text
    assert "下线" in response.json()["detail"], response.text


def test_桥接登记写流水失败不会留下半批对账单(
        shared, client, auth, db, admin_user, cash_subjects, monkeypatch):
    """流水表与对账单必须同一个事务：写流水失败时不能留下空壳台账。"""
    from app.bankstatement import sharedcard as bridge
    from app.models.sharedcard import SharedCardStmt
    from app.sharedcard import service

    card_id = _card_with_members(shared, client, auth, cash_subjects)
    data = (FIXTURES / SAMPLE).read_bytes()

    def boom(*args, **kwargs):
        raise RuntimeError("写入流水失败")

    monkeypatch.setattr(service, "_store_rows", boom)
    with pytest.raises(RuntimeError):
        bridge.register_statement(
            admin_user.id, card_id,
            book_id=cash_subjects[0]["book"].id,
            filename=SAMPLE, data=data)

    db.expire_all()
    assert db.scalars(select(SharedCardStmt)).all() == []


def test_流水行不再有规则命中信息(shared, client, auth, loaded):
    """没有规则，就没有「命中/冲突」这种现算的结论 —— 字段也不该再有。"""
    stmt_id = loaded["stmt_id"]
    rows = _json(client.get(shared + f"/statements/{stmt_id}/rows", headers=auth,
                            params={"limit": 50}))["rows"]
    assert rows
    for row in rows:
        assert "match" not in row, row


# ---------------------------------------------------------------------------
# 3. 端到端：一张卡、三个账套、一份对账单
# ---------------------------------------------------------------------------

@pytest.fixture
def loaded(shared, client, auth, books3, cash_subjects):
    """上传一份对账单，并**人工指定**一部分行的归属。

    1.2.0 起没有规则自动判定：每一行由用户指定归属。这里模拟用户的动作 ——
    丙供应链 → 第一本账；丁物业 → 第二本账；戊建材 → 第三本账。
    另外两行（乙实业、结息）**先不指定**，留在复核队列里。

    **上传时不传 ``book_id``** —— 界面不再让用户为对账单选账套（它是「为这张
    共享卡上传的」）。所以这里走的正是界面那条路，而不是绕开它。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    data = (FIXTURES / SAMPLE).read_bytes()
    uploaded = _json(client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                                 files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert uploaded["rows"] == 5, uploaded
    stmt_id = uploaded["statement_id"]
    rows = _json(client.get(shared + f"/statements/{stmt_id}/rows", headers=auth,
                            params={"limit": 50}))["rows"]
    plan = {"丙供应链": cash_subjects[0], "丁物业": cash_subjects[1],
            "戊建筑材料": cash_subjects[2]}
    assigned = 0
    for row in rows:
        for key, item in plan.items():
            if key in (row.get("cp_name") or ""):
                body = _json(client.post(shared + f"/statements/{stmt_id}/assign", headers=auth,
                                         json={"rows": [row["id"]],
                                               "book_id": item["book"].id,
                                               "reason": "人工指定"}))
                assigned += body["assigned"]
                break
    assert assigned == 3, assigned
    return {"card_id": card_id, "stmt_id": stmt_id, "uploaded": uploaded}


def test_上传与归属(shared, client, auth, loaded):
    """5 行：3 行人工指定了归属，2 行还没指定（进复核队列）。"""
    stmt_id = loaded["stmt_id"]
    detail = _json(client.get(shared + f"/statements/{stmt_id}", headers=auth))
    assert detail["row_count"] == 5
    assert detail["assigned"] == 3
    assert detail["pending"] == 2
    assert detail["income_total"] == "100007401.00"
    assert detail["expense_total"] == "30010530.00"
    assert detail["closing_balance"] == "75844188.00"


@pytest.mark.parametrize(("dirty_extra", "dirty_problems",
                          "expected_extra", "expected_problems"), [
    (["坏"], 123, {}, []),
    ("坏", {"detail": "坏"}, {}, []),
    (["坏"], "单条问题", {}, ["单条问题"]),
    ({"tx_type": "POS"}, ["可读", 7, None, {"x": 1}],
     {"tx_type": "POS"}, ["可读"]),
])
def test_流水行接口容错脏JSON字段(
        shared, client, auth, db, loaded, dirty_extra, dirty_problems,
        expected_extra, expected_problems):
    from app.models.sharedcard import SharedCardRow

    stmt_id = loaded["stmt_id"]
    listed = _json(client.get(shared + f"/statements/{stmt_id}/rows",
                              headers=auth, params={"limit": 50}))
    row_id = listed["rows"][0]["id"]
    row = db.get(SharedCardRow, row_id)
    row.extra = dirty_extra
    row.problems = dirty_problems
    db.commit()

    response = client.get(shared + f"/statements/{stmt_id}/rows",
                          headers=auth, params={"limit": 50})

    assert response.status_code == 200, response.text
    target = next(item for item in response.json()["rows"]
                  if item["id"] == row_id)
    assert target["extra"] == expected_extra
    assert target["problems"] == expected_problems


@pytest.mark.parametrize(("dirty_problems", "expected"), [
    (123, []),
    ("多字脏问题", ["多字脏问题"]),
    (["可读", 7, None, {"x": 1}], ["可读"]),
])
def test_工作台容错流水脏问题(shared, client, auth, db, loaded,
                       dirty_problems, expected):
    from app.models.sharedcard import SharedCardRow

    stmt_id = loaded["stmt_id"]
    listed = _json(client.get(shared + f"/statements/{stmt_id}/rows",
                              headers=auth, params={"limit": 50}))
    row_id = listed["rows"][0]["id"]
    row = db.get(SharedCardRow, row_id)
    row.problems = dirty_problems
    db.commit()

    response = client.get(shared + f"/cards/{loaded['card_id']}/workspace",
                          headers=auth)

    assert response.status_code == 200, response.text
    workspace = response.json()
    tx = next(item for item in workspace["transactions"]
              if any(source["row_id"] == row_id for source in item["sources"]))
    assert tx["problems"] == expected


@pytest.mark.parametrize(("dirty_diagnosis", "dirty_mapping",
                          "expected_diagnosis", "expected_mapping"), [
    ("单条诊断", "坏", ["单条诊断"], {}),
    (123, ["坏"], [], {}),
    ({"detail": "坏"}, {"amount": 1}, [], {"amount": 1}),
    (["可读", 7, None], {"计入支出": 2}, ["可读"], {"计入支出": 2}),
])
def test_对账单展示容错脏JSON字段(
        shared, client, auth, db, loaded, dirty_diagnosis, dirty_mapping,
        expected_diagnosis, expected_mapping):
    from app.models.sharedcard import SharedCardStmt

    stmt_id = loaded["stmt_id"]
    stmt = db.get(SharedCardStmt, stmt_id)
    stmt.diagnosis = dirty_diagnosis
    stmt.column_mapping = dirty_mapping
    db.commit()

    detail = client.get(shared + f"/statements/{stmt_id}", headers=auth)
    listed = client.get(
        shared + f"/cards/{loaded['card_id']}/statements", headers=auth)

    assert detail.status_code == 200, detail.text
    assert listed.status_code == 200, listed.text
    assert detail.json()["diagnosis"] == expected_diagnosis
    assert detail.json()["column_mapping"] == expected_mapping
    target = next(item for item in listed.json()["statements"]
                  if item["id"] == stmt_id)
    assert target["diagnosis"] == expected_diagnosis


def test_重复上传响应容错脏对账字段(shared, client, auth, db, loaded):
    from app.models.sharedcard import SharedCardStmt

    stmt = db.get(SharedCardStmt, loaded["stmt_id"])
    stmt.diagnosis = 123
    stmt.column_mapping = ["坏"]
    db.commit()
    data = (FIXTURES / SAMPLE).read_bytes()

    response = client.post(
        shared + f"/cards/{loaded['card_id']}/statements", headers=auth,
        files={"files": (SAMPLE, data, "application/octet-stream")})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["duplicate"] is True
    assert body["diagnosis"] == []
    assert body["column_mapping"] == {}


def test_上传不用选账套_是为这个共享卡上传的(shared, client, auth, cash_subjects):
    """**不为这份对账单选账套** —— 它是「为这张共享卡上传的」。

    界面不再有「替哪本账上传」那个下拉：这份对账单属于**这张卡**，不属于任何
    一本账。存在哪本账的表里只是**存储位置**（账套级备份/导出要覆盖得到它），
    由后端自己挑第一本可写的 —— 不是用户要做的选择。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    data = (FIXTURES / SAMPLE).read_bytes()
    uploaded = _json(client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                                 files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert uploaded["rows"] == 5, uploaded
    # 存储位置由后端挑，但它得落在这张卡的**成员账套**里 —— 不能是「碰巧排
    # 第一」的那本账（宿主 `book_list` 按 company_name 排，那是用户自己起的
    # 名字，排第一是随机的）。
    assert uploaded["book_id"] in [item["book"].id for item in cash_subjects]
    # 这份对账单挂在这张卡名下（卡 → 对账单 → 流水行，一条线）。
    listed = _json(client.get(shared + f"/cards/{card_id}/statements", headers=auth))["statements"]
    assert [item["id"] for item in listed] == [uploaded["statement_id"]]


def test_带冲账负数行的对账单能上传(shared, client, auth, cash_subjects):
    """**回归**：兴业那份流水里有一行「当日冲账」（支出列是**负数**）。

    解析器原来对负数是「当成没有金额」，那一行成了整份对账单里唯一一个
    「有余额、没金额」的行 → 余额连续性自检时 ``Decimal + None`` 直接抛
    ``TypeError`` → **上传直接失败**，而文件本身一点毛病没有。

    走的正是界面那条路：``POST /cards/{id}/statements``。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    name = "xingye_chongzhang.xls"
    data = (FIXTURES / name).read_bytes()
    response = client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                            files={"files": (name, data, "application/octet-stream")})
    assert response.status_code == 200, response.text
    uploaded = _json(response)
    assert uploaded["rows"] == 7, uploaded
    # 余额接得上 → 没有「接不上」的诊断
    assert not any("接不上" in note for note in uploaded["diagnosis"]), uploaded["diagnosis"]

    rows = _json(client.get(shared + f"/statements/{uploaded['statement_id']}/rows",
                             headers=auth, params={"limit": 50}))["rows"]
    chongzhang = next(row for row in rows if row.get("summary") == "当日冲账")
    # 冲账 = 那笔支出被撤销了 = 钱退回来了 → **收入**，金额取绝对值
    assert chongzhang["direction"] == "IN", chongzhang
    assert chongzhang["amount"] == "13510.00", chongzhang
    # 这件事要**说出来**：用户应当知道自己账上有一笔被撤销过
    assert "冲账" in (chongzhang.get("extra") or {}).get("sign_note", ""), chongzhang


def test_显式指定存储账套仍然可用(shared, client, auth, cash_subjects):
    """``book_id`` 降级成**存储位置提示**（API 层面），界面不再传它。

    老脚本还会传 —— 传了就照用（不然就是一次「传了却没生效」的静默丢弃），
    但它**不是「替谁上传」**：归属仍然靠人工指定。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    data = (FIXTURES / SAMPLE).read_bytes()
    uploaded = _json(client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                                 params={"book_id": cash_subjects[1]["book"].id},
                                 files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert uploaded["book_id"] == cash_subjects[1]["book"].id
    assert uploaded["rows"] == 5, uploaded


def test_存储落在成员账套_不是碰巧排第一的那本(shared, client, auth, cash_subjects,
                                              outsider_book):
    """存储账套**必须是这张卡的成员**。

    宿主 ``book_list`` 按 ``company_name`` 排 —— 那是用户自己起的名字，「第一本」
    是**随机**的一本。所以「碰巧排第一」也能让「落在成员账套」这条规则看起来成立；
    这条用例专门放一本**排第一却不是成员**的账来把它钉死。
    """
    member_ids = {item["book"].id for item in cash_subjects}
    assert outsider_book.id not in member_ids
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    data = (FIXTURES / SAMPLE).read_bytes()
    uploaded = _json(client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                                 files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert uploaded["book_id"] != outsider_book.id, \
        "对账单存到了不是这张卡成员的那本账里"
    assert uploaded["book_id"] in member_ids


def test_同卡同期重复上传按重复忽略(shared, client, auth, loaded, cash_subjects):
    """同一份流水传第二遍不再报错：返回卡上那一份，流水不再收一遍。"""
    data = (FIXTURES / SAMPLE).read_bytes()
    again = client.post(shared + f"/cards/{loaded['card_id']}/statements", headers=auth,
                        params={"book_id": cash_subjects[0]["book"].id},
                        files={"files": (SAMPLE, data, "application/octet-stream")})
    assert again.status_code == 200, again.text
    body = again.json()
    assert body["duplicate"] is True
    assert body["statement_id"] == loaded["stmt_id"]
    assert body["rows"] == 5
    assert body["rows_received"] == 5
    listed = _json(client.get(
        shared + f"/cards/{loaded['card_id']}/statements", headers=auth))["statements"]
    assert len(listed) == 1, "卡上还是只有那一份对账单"


def test_未归属的行进复核队列(shared, client, auth, loaded):
    queue = _json(client.get(shared + "/queue", headers=auth))["queue"]
    assert len(queue) == 1
    assert queue[0]["pending"] == 2
    # 1.2.0 起没有规则了，「规则冲突」这个概念也一并没了。
    assert "conflicts" not in queue[0], queue[0]


def test_复核队列给的是卡名不是归属账套(shared, client, auth, loaded):
    """队列里那列得说**哪张卡**，不能说「归属账套」。

    「归属」在 1.2.0 起是**用户人工指定**的事；之前那一列写的其实是这份对账单
    存在哪本账的表里（存储位置）。两个概念混在一列里，用户会以为归属是插件
    定的 —— 而插件不替用户猜。
    """
    queue = _json(client.get(shared + "/queue", headers=auth))["queue"]
    assert len(queue) == 1
    assert queue[0]["card_name"] == "共享卡", queue[0]


def test_人工指定归属后队列清空(shared, client, auth, loaded, cash_subjects):
    """人工复核：把没命中的两行指给第一本账。"""
    stmt_id = loaded["stmt_id"]
    rows = _json(client.get(shared + f"/statements/{stmt_id}/rows", headers=auth,
                            params={"limit": 50}))["rows"]
    unassigned = [row["id"] for row in rows if row["alloc"] is None]
    assert len(unassigned) == 2
    body = _json(client.post(shared + f"/statements/{stmt_id}/assign", headers=auth, json={
        "rows": unassigned, "book_id": cash_subjects[0]["book"].id,
        "reason": "人工指定：乙实业与结息归第一本账"}))
    assert body["assigned"] == 2
    detail = _json(client.get(shared + f"/statements/{stmt_id}", headers=auth))
    assert detail["assigned"] == 5
    assert detail["pending"] == 0


def test_普通账号传的对账单进他自己的复核队列(shared, client, auth, admin_user,
                                            plain_user, books3, cash_subjects, db):
    """**复核队列不能只对管理员有数据**。

    浏览器演练里传对账单的是**普通账号**（会计），而这一组用例原本全是管理员
    视角 —— 管理员能访问全部账套，普通账号只能访问被授权的那几本，队列是按
    「当前用户能访问的账套」扫出来的。两边的口径不一样，就得**两边都验**：
    少了普通账号这一条，权限范围一旦收窄，界面就会对真正在干活的人说
    「没有待复核的流水行」—— 而那是**谎报**：那 5 行就在那儿。

    **2.4.0：卡归创建它的账号所有**，所以普通账号要传对账单，得传**他自己建的
    那张卡** —— 管理员那张卡他根本看不见（也不是他该看见的）。于是这里改成
    各自建卡、各自传，各自看自己的队列。
    """
    for book in books3:
        db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="ACCOUNTANT"))
    db.commit()
    from app.sharedcard.access import grant_sharedcard_access

    grant_sharedcard_access(db, plain_user.id, granted_by=admin_user.id)
    login = client.post("/api/auth/login",
                        json={"username": plain_user.username, "password": "staff123"})
    assert login.status_code == 200, login.text
    staff = {"Authorization": "Bearer " + login.json()["access_token"]}

    # 普通账号**自己建一张卡**，并把成员挂上（他只能访问被授权的那几本）。
    staff_card = _json(client.post(shared + "/cards", headers=staff,
                                    json={"name": "普通账号的卡"}))["card"]["id"]
    for item in cash_subjects:
        body = client.post(shared + f"/cards/{staff_card}/members", headers=staff, json={
            "book_id": item["book"].id, "subject_code": item["cash"].code})
        assert body.status_code == 200, body.text

    data = (FIXTURES / SAMPLE).read_bytes()
    uploaded = _json(client.post(shared + f"/cards/{staff_card}/statements", headers=staff,
                                 files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert uploaded["rows"] == 5, uploaded

    # 他自己的队列里有这 5 行。
    queue = _json(client.get(shared + "/queue", headers=staff))["queue"]
    assert len(queue) == 1, queue
    assert queue[0]["pending"] == 5, queue
    assert queue[0]["card_name"] == "普通账号的卡", queue
    # 管理员那边**看不到这张卡**，所以也看不到它的队列 —— 卡是私有的（2.4.0）。
    admin_cards = _json(client.get(shared + "/cards", headers=auth))["cards"]
    assert staff_card not in [item["id"] for item in admin_cards], admin_cards
    admin_queue = _json(client.get(shared + "/queue", headers=auth))["queue"]
    assert staff_card not in [item["card_id"] for item in admin_queue], admin_queue


def _assign_all(shared, client, auth, stmt_id, book_id):
    """把还没归属的行都指给某一本账，**再把行读回来**。

    **要重新读**：归属是刚写进去的，拿改动之前那份行去算，归属还没生效 ——
    算出来的合计会少一块，而那块看起来像「对不上」。
    """
    rows = _json(client.get(shared + f"/statements/{stmt_id}/rows", headers=auth,
                            params={"limit": 50}))["rows"]
    unassigned = [row["id"] for row in rows if row["alloc"] is None]
    if unassigned:
        body = client.post(shared + f"/statements/{stmt_id}/assign", headers=auth, json={
            "rows": unassigned, "book_id": book_id})
        assert body.status_code == 200, body.text
    return _json(client.get(shared + f"/statements/{stmt_id}/rows", headers=auth,
                            params={"limit": 50}))["rows"]


def _net_of(rows, book_id=None):
    """一批行的净额（收入减支出）；``book_id`` 给了就只算归给那本账的。"""
    total = Decimal("0")
    for row in rows:
        if book_id is not None:
            if not row["alloc"] or int(row["alloc"]["book_id"]) != int(book_id):
                continue
        amount = Decimal(row["amount"] or "0")
        total += amount if row["direction"] == "IN" else -amount
    return total


def _dec(value):
    """把接口返回的金额字符串读成 Decimal（比字符串相等可靠得多）。"""
    return Decimal(str(value if value not in (None, "") else "0"))


def _sides_of(rows, book_id=None):
    """一批行「该记多少」：(收款, 支出)。收款记借方、支出记贷方。"""
    debit = Decimal("0")
    credit = Decimal("0")
    for row in rows:
        if book_id is not None:
            if not row["alloc"] or int(row["alloc"]["book_id"]) != int(book_id):
                continue
        amount = Decimal(row["amount"] or "0")
        if row["direction"] == "IN":
            debit += amount
        elif row["direction"] == "OUT":
            credit += amount
    return debit, credit


def test_归属之后各账套的流水加起来等于对账单(shared, client, auth, loaded, cash_subjects):
    """**收支相等**：Σ 各账套归属到的流水净额 == 对账单的净额，误差 0。

    这条是「纯对账」口径下的第一条判据：插件不记账，但**归属**必须把每一
    分钱分给对的账套 —— 分错了，后面的「少记了多少」就全是错的。
    """
    stmt_id = loaded["stmt_id"]
    rows = _assign_all(shared, client, auth, stmt_id, cash_subjects[0]["book"].id)
    detail = _json(client.get(shared + f"/statements/{stmt_id}", headers=auth))
    statement_net = (Decimal(detail["income_total"]) - Decimal(detail["expense_total"]))
    assert _net_of(rows) == statement_net, (rows, detail)
    # 每本账各摊多少。
    per_book = {}
    for row in rows:
        if not row["alloc"]:
            continue
        book_id = int(row["alloc"]["book_id"])
        amount = Decimal(row["amount"] or "0")
        per_book[book_id] = per_book.get(book_id, Decimal("0")) \
            + (amount if row["direction"] == "IN" else -amount)
    assert sum(per_book.values()) == statement_net
    assert len(per_book) == 3, per_book


def test_归属状态就是已归属(shared, client, auth, loaded, cash_subjects):
    """插件不再制证 —— 归属行的状态就是「已归属」，没有「待制证/已制证」。"""
    stmt_id = loaded["stmt_id"]
    rows = _assign_all(shared, client, auth, stmt_id, cash_subjects[0]["book"].id)
    statuses = {row["alloc"]["status"] for row in rows if row["alloc"]}
    assert statuses == {"ALLOCATED"}, statuses
    detail = _json(client.get(shared + f"/statements/{stmt_id}", headers=auth))
    assert "posted" not in detail, detail


def test_某本账没有对应期间时它不参与核对(shared, client, auth, db, loaded, cash_subjects):
    """一本账没有覆盖对账单期间的会计期间 —— 它那一格要**说清楚为什么空着**。

    不是缺陷，是语义：各账套的账期可以不一样（有的用 4-4-5 财年）。缺的
    那一期必须列进「缺期间」，否则用户会以为这本账「少记 0 元」= 对上了。
    """
    from app.models.book import Period

    stmt_id = loaded["stmt_id"]
    _assign_all(shared, client, auth, stmt_id, cash_subjects[0]["book"].id)
    third = cash_subjects[2]["book"]
    period = db.scalar(select(Period).where(Period.book_id == third.id,
                                             Period.year == 2026, Period.month == 9))
    db.delete(period)
    db.commit()
    body = _json(client.get(shared + f"/cards/{loaded['card_id']}/balance", headers=auth))
    assert body["missing_period"], body
    assert any("2026-09" in item for item in body["missing_period"]), body["missing_period"]
    row = next(item for item in body["books"] if item["book_id"] == third.id)
    assert "会计期间" in row["reason"], row


def test_余额核对指出哪本账少记了多少(shared, client, auth, admin_user, db, loaded, cash_subjects):
    """**少记 = 该记的收款/支出 - 账上实际记的**（分借贷两侧比）。

    这里造三本账：
    * 第一本账：只记了一半收款 → 少记一半收款 + 全部支出；
    * 第二本账：全额记上 → 不少记；
    * 第三本账：一笔没记 → 少记全部。

    **分两侧比，不比净额**：一笔 30 万的支出没记，净额差是负数，界面上
    「少记 -30 万」没法读；分两侧比，「少记了 30 万的支出」是一句没有
    歧义的话。
    """
    stmt_id = loaded["stmt_id"]
    rows = _assign_all(shared, client, auth, stmt_id, cash_subjects[0]["book"].id)
    sides = {item["book"].id: _sides_of(rows, item["book"].id) for item in cash_subjects}

    # 第一本账：只记一半收款；第二本账：全额记上；第三本账：一笔不记。
    half = Decimal("50000000.00")
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    maker("2026-09-15",
          dr=[(first["cash"].code, half, "记卡上的收款")],
          cr=[(first["counter"].code, half, "记卡上的收款")])
    second = cash_subjects[1]
    credit = sides[second["book"].id][1]
    if credit > 0:
        maker = build_voucher_factory(db, second["book"], admin_user)
        maker("2026-09-15",
              dr=[(second["counter"].code, credit, "记卡上的支出")],
              cr=[(second["cash"].code, credit, "记卡上的支出")])

    body = _json(client.get(shared + f"/cards/{loaded['card_id']}/balance", headers=auth))
    books = {item["book_id"]: item for item in body["books"]}
    assert set(books) == {item["book"].id for item in cash_subjects}, body["books"]

    # 第一本账：账面只有一半收款，支出没记。
    debit, credit = sides[first["book"].id]
    row = books[first["book"].id]
    assert _dec(row["book_debit"]) == half, row
    assert _dec(row["book_credit"]) == 0, row
    assert _dec(row["expect_debit"]) == debit, row
    assert _dec(row["expect_credit"]) == credit, row
    assert _dec(row["short_debit"]) == debit - half, row
    assert _dec(row["short_credit"]) == credit, row
    assert _dec(row["missing"]) == debit - half + credit, row

    # 第二本账：全额记上 → 不少记。
    debit, credit = sides[second["book"].id]
    row = books[second["book"].id]
    assert _dec(row["book_credit"]) == credit, row
    assert _dec(row["missing"]) == 0, row
    assert _dec(row["diff"]) == 0, row

    # 第三本账：一笔没记 → 少记全部。
    debit, credit = sides[cash_subjects[2]["book"].id]
    row = books[cash_subjects[2]["book"].id]
    assert _dec(row["missing"]) == credit, row

    # 「谁少记了」要**点名**，别让用户自己从一堆数里找。
    short = {item["book_id"]: item for item in body["short"]}
    assert second["book"].id not in short, body["short"]
    assert _dec(short[first["book"].id]["missing"]) == _dec(books[first["book"].id]["missing"])
    assert _dec(short[cash_subjects[2]["book"].id]["missing"]) == _dec(row["missing"])

    # 还没归属的行单独列出来 —— 它们算不到任何账套头上。
    assert body["unassigned"]["count"] == 0, body["unassigned"]
    # 对账单这一期：收款与支出。
    assert body["statement_debit"] == "100007401.00", body
    assert body["statement_credit"] == "30010530.00", body


def test_方向记反了也能看出来(shared, client, auth, admin_user, db, loaded, cash_subjects):
    """**收款记成贷方**（方向记反）—— 界面必须说得出「少记收款、多记支出」。

    只比净额的话，方向反了会互相抵消成一个 0，账明显明对不上却显示「对得上」。
    """
    stmt_id = loaded["stmt_id"]
    rows = _assign_all(shared, client, auth, stmt_id, cash_subjects[0]["book"].id)
    debit, credit = _sides_of(rows, cash_subjects[0]["book"].id)
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    # **故意记反**：收款记贷方。
    maker("2026-09-15",
          dr=[(item["counter"].code, debit, "方向记反了")],
          cr=[(item["cash"].code, debit, "方向记反了")])

    body = _json(client.get(shared + f"/cards/{loaded['card_id']}/balance", headers=auth))
    row = next(item for item in body["books"]
               if item["book_id"] == cash_subjects[0]["book"].id)
    # 收款一分没记在借方 → 「少记收款」。
    assert _dec(row["short_debit"]) == debit, row
    # 支出侧不是少记，而是**多贷了**（把收款错记成了贷方）。
    assert _dec(row["short_credit"]) == 0, row
    assert _dec(row["over"]) == debit - credit, row
    assert _dec(row["diff"]) != 0, row


def test_宿主的对账单台账一行不多(shared, client, auth, db, loaded):
    """共享卡的对账单是**插件实体** —— 宿主那张表不能多一行。

    宿主那边多一行意味着：用户在宿主流水对账页面上会看到这份对账单，
    而它其实属于一张跨账套共用的卡 —— 余额对账会报红，其余账套满屏假
    「存疑凭证」。
    """
    from app.models import BankStatement, BankStatementRow

    statements = db.scalar(select(BankStatement).with_only_columns(
        BankStatement.id).select_from(BankStatement)) or 0
    rows = db.scalar(select(BankStatementRow).with_only_columns(
        BankStatementRow.id).select_from(BankStatementRow)) or 0
    assert statements == 0
    assert rows == 0


def test_账套级备份排除用户卡并按账套过滤(shared, client, auth, db, loaded, cash_subjects, tmp_path):
    """**备份范围**（F58）：账套归档与系统归档的插件表待遇不同。

    * ``card`` 是 **user** 作用域（卡归创建它的账号、跨账套）→
      **不进账套归档**（那是把用户私有数据越界塞进每一本账的备份），
      只在**系统归档**里整表出现。漏了它，恢复出来的是一张有成员、
      有流水、却没有卡的半截数据 —— 所以系统归档必须覆盖它。
    * 其余五张是 **book** → 只带**本账套**的行。别的账套的数据不该被塞进
      这一份归档（那等于把账套 A 的备份塞进账套 B 的恢复里）。

    这条用例是「机器证明」—— 读代码猜不出来，得看归档里到底有什么。
    旧版把 card 当 global，断言它必须出现在账套归档里；F58 把 card 改成
    user 作用域后，这条断言必须同步改成新的产品口径。
    """
    from app.backup.export import (export_scope, export_system, read_snapshot,
                                   SCOPE_BOOK)

    card_id = loaded["card_id"]
    # **备份「对账单实际落在的那本账」** —— 存储账套是后端挑的（1.2.0 起优先
    # 这张卡的成员账套），测试不能假设是哪一本：假设错了，断言就变成在测
    # 「数据碰巧落在第一本」而不是「数据落在哪本就覆盖到哪本」。
    owner = loaded["uploaded"]["book_id"]
    assert owner in [item["book"].id for item in cash_subjects]

    path = tmp_path / "book.json.gz"
    with SessionLocal() as session:
        export_scope(session, scope=SCOPE_BOOK, book_id=owner,
                     book_label=owner, out_path=path)
    data = read_snapshot(path)

    prefix = "sharedcard_"
    assert prefix + "card" not in data["tables"], \
        "用户作用域的卡被带进了账套归档（F58）"
    for suffix in ("member", "rule", "stmt", "row", "alloc", "recon"):
        assert prefix + suffix in data["tables"], \
            "账套级备份漏了 %s 表" % suffix

    # book 级的五张：只有本账套的行（库里另有另外两本账的行）。
    for suffix in ("member", "stmt", "row", "alloc"):
        rows = data["tables"][prefix + suffix]["rows"]
        assert rows, "%s 表在归档里是空的" % suffix
        assert {row["book_id"] for row in rows} == {owner}, \
            "%s 表混进了别的账套的行" % suffix
    # 规则表**还在归档里**（迁移链不改，表还在），但它已经是空表 ——
    # 1.2.0 起规则整块下线，建不出规则来了。
    assert data["tables"][prefix + "rule"]["rows"] == []

    # 系统级归档才带用户作用域的行（卡是跨账套的，不属于某一本账）。
    system_path = tmp_path / "system.json.gz"
    with SessionLocal() as session:
        export_system(session, out_path=system_path)
    system = read_snapshot(system_path)
    cards = system["tables"][prefix + "card"]["rows"]
    assert any(row["id"] == card_id for row in cards), \
        "系统级归档没有覆盖这张卡（F58 只允许它在这里）"

    # 库里明明有另外两本账的行 —— 证明上面的「只有本账套」是**过滤**出来的，
    # 不是因为库里本来就只有一本账。
    db_members = db.execute(
        text("SELECT count(*) FROM %s" % (prefix + "member"))).scalar()
    assert db_members == 3, db_members
    assert len(data["tables"][prefix + "member"]["rows"]) == 1


# ---------------------------------------------------------------------------
# 4. 重新解析：行按位置锚定，归属一行都不动
# ---------------------------------------------------------------------------


def _sample_bytes(mutate):
    """在样例对账单上做一点改动，返回新的文件字节。

    **真的改文件**，不是 mock 解析结果 —— 这条路的问题正出在「重新解析出来
    的行」与「库里已有的行」对上之后，所以必须让宿主的解析器真的再跑一遍。
    """
    import io

    import openpyxl

    workbook = openpyxl.load_workbook(FIXTURES / SAMPLE)
    mutate(workbook.active)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _change_first_amount(sheet):
    """第 1 行流水（乙实业，9780）的借方发生额改成 9999。"""
    sheet.cell(row=19, column=3).value = 9999


def _change_all_customer_notes(sheet):
    """五行流水的客户附言全改，迫使重新解析更新每一行。"""
    for row in range(19, 24):
        sheet.cell(row=row, column=7).value = f"批量重解析-{row}"


def _change_second_amount(sheet):
    """第 2 行流水（丙供应链，贷方 100000000）的贷方发生额改成 99999999。"""
    sheet.cell(row=20, column=4).value = 99999999


def _drop_last_row(sheet):
    """删掉最后一行流水（结息）—— 行数从 5 变成 4。"""
    sheet.delete_rows(23)


def _rows(shared, client, auth, stmt_id):
    return _json(client.get(shared + f"/statements/{stmt_id}/rows", headers=auth,
                            params={"limit": 50}))["rows"]


def test_重新解析不会把已有归属冲掉(shared, client, auth, loaded):
    """**这一条是回归**：旧实现把新解析的行整批插回去，而 row 表上有
    ``(book_id, stmt_id, seq)`` 唯一约束 —— 只要这份对账单已经有过归属，
    重新解析就必然撞约束、整批回滚（HTTP 400）。

    修法是「行按 ``seq`` 锚定、**行 id 不变**」：同一个位置的行就地改内容，
    归属不用改指向，约束也撞不上。
    """
    stmt_id = loaded["stmt_id"]
    before = _rows(shared, client, auth, stmt_id)
    assert len(before) == 5
    data = (FIXTURES / SAMPLE).read_bytes()
    body = _json(client.post(shared + f"/statements/{stmt_id}/reparse", headers=auth,
                              files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert body["rows"] == 5, body
    assert body["carried"] == 3, body
    assert body["added"] == 0 and body["removed"] == 0, body
    after = _rows(shared, client, auth, stmt_id)
    assert len(after) == 5
    assert [row["id"] for row in after] == [row["id"] for row in before]
    assert [row["alloc"] for row in after] == [row["alloc"] for row in before]


def test_已归属的行按新解析刷新_归属不动(shared, client, auth, loaded):
    """**已归属的行内容跟着新解析走，归属不动**。

    插件不再制证，所以「那一行在账上有没有凭证」不再是约束；但归属是**用户
    做的决定**，重新解析不能把它冲回去 —— 行 id 不变、归属账套不变，
    只有内容按新解析刷新。
    """
    stmt_id = loaded["stmt_id"]
    before = _rows(shared, client, auth, stmt_id)
    # 第 2 行（丙供应链）是**已归属**的那一行 —— 改它的金额。
    target = next(row for row in before if row["alloc"] is not None)
    data = _sample_bytes(_change_second_amount)
    body = _json(client.post(shared + f"/statements/{stmt_id}/reparse", headers=auth,
                              files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert body["rows"] == 5, body
    assert body["refreshed"] == 1, body
    assert body["carried"] == 3, body
    after = _rows(shared, client, auth, stmt_id)
    changed = next(row for row in after if row["id"] == target["id"])
    assert changed["amount"] == "99999999.00", changed
    # 归属一点没动。
    assert changed["alloc"]["book_id"] == target["alloc"]["book_id"]
    assert changed["alloc"]["id"] == target["alloc"]["id"]
    assert changed["alloc"]["status"] == "ALLOCATED"
    # 其他行也没动。
    assert [row["id"] for row in after] == [row["id"] for row in before]


def test_行数变了就不结转归属(shared, client, auth, loaded):
    """行数变了说明「第几行」这个锚本身动了 —— 按位置结转会把归属挂到别的
    行上，这时宁可拒绝，也不要让钱记到别的账上。
    """
    stmt_id = loaded["stmt_id"]
    data = _sample_bytes(_drop_last_row)
    response = client.post(shared + f"/statements/{stmt_id}/reparse", headers=auth,
                           files={"files": (SAMPLE, data, "application/octet-stream")})
    assert response.status_code == 422, response.text
    assert "行数" in response.json()["detail"]
    # 库里没动。
    after = _rows(shared, client, auth, stmt_id)
    assert len(after) == 5
    assert sum(1 for row in after if row["alloc"] is not None) == 3


def test_没归属的行按新解析刷新(shared, client, auth, loaded):
    """重新解析就是为了改内容：没归属的行按新解析刷新，已归属的行归属不动。"""
    stmt_id = loaded["stmt_id"]
    before = _rows(shared, client, auth, stmt_id)
    assert [row["alloc"] is None for row in before] == [True, False, False, False, True]
    data = _sample_bytes(_change_first_amount)
    body = _json(client.post(shared + f"/statements/{stmt_id}/reparse", headers=auth,
                              files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert body["rows"] == 5, body
    assert body["refreshed"] == 1, body
    assert body["unchanged"] == 4, body
    after = _rows(shared, client, auth, stmt_id)
    # 第 1 行（没归属的那行）金额按新解析改了。
    assert after[0]["amount"] == "9999.00"
    assert after[0]["alloc"] is None
    # 已归属的三行：行 id 不变、归属不变。
    for old, new in zip(before[1:4], after[1:4]):
        assert old["id"] == new["id"]
        assert old["alloc"] == new["alloc"]
    # 对账单上的合计也跟着新解析走（不然表头与流水就对不上了）。
    detail = _json(client.get(shared + f"/statements/{stmt_id}", headers=auth))
    assert detail["expense_total"] == "30010749.00"


def test_重新解析批量更新变化的流水(shared, client, auth, loaded):
    """多行同时变化时合成一条批量更新，不逐行发 UPDATE。"""
    stmt_id = loaded["stmt_id"]
    data = _sample_bytes(_change_all_customer_notes)
    with _count_table_updates("sharedcard_row") as row_updates, \
            _count_table_updates("sharedcard_stmt") as stmt_updates:
        body = _json(client.post(
            shared + f"/statements/{stmt_id}/reparse", headers=auth,
            files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert body["refreshed"] == 5, body
    assert len(row_updates) == 1, row_updates
    assert "FROM (VALUES" in row_updates[0]
    # 行批量更新只刷新一次父对账单，再由结尾的详情更新写一次，不随行数增长。
    assert len(stmt_updates) <= 2, stmt_updates


# ---------------------------------------------------------------------------
# 5. 按金额初筛归属（1.3.0）：拿账上已经记过的同额分录去认领流水行
# ---------------------------------------------------------------------------
#
# 1.2.0 起「归属规则自动判定」整块下线了 —— 每一行都靠人工指定。1.3.0 加回来
# 一条**窄**的路：拿**账上已经记过的同额分录**去认领流水行。三档结果：
#
# * **命中**（日期差在主窗口 7 天内，且**只有一本账像**）→ 自动归属，
#   状态写成 ``PRESCREENED``（区别于人工指定的 ``ALLOCATED``）；
# * **待复核**（两本账都像 / 金额对得上但日期差超过 7 天）→ 报给用户，
#   **不替他定**；
# * **没配上**（账上压根没有这笔钱）→ 留在队列里由人工指定（``unmatched``）。
#
# 这条路有三条不许越过的线：
#
# * **不盖掉人工指定的归属**（人工的决定优先）；
# * **不抢走人工指定过的行占着的分录**（一对一 —— 宿主 ``allocate`` 那把尺子）；
# * **只读账套接不住归属**（归属要落到那本账的表里，只读的接不住）。
#
# 初筛靠两条**新的宿主能力**：``ctx.entry_match``（宿主那把尺子）与
# ``ctx.export_xlsx``（宿主生成 .xlsx）。它们按权限开关（``entry:read`` /
# ``export:write``）—— 本插件的 manifest 已经声明了，所以真实安装路径上可用。


@pytest.fixture
def prescreen_ready(shared, client, auth, books3, cash_subjects):
    """一张卡、三个成员账套、一份刚上传的对账单 —— **一行都还没归属**。

    初筛**不主动跑**（用户点了才跑），所以这里停在「刚上传」这一步，
    好让每条用例自己决定账上记了什么。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    data = (FIXTURES / SAMPLE).read_bytes()
    uploaded = _json(client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                                 files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert uploaded["rows"] == 5, uploaded
    stmt_id = uploaded["statement_id"]
    return {"card_id": card_id, "stmt_id": stmt_id,
            "storage_book_id": uploaded["book_id"],
            "rows": _rows(shared, client, auth, stmt_id)}


def _seq_row(rows, seq):
    """按行号取一行流水（样例的行号是 1~5）。"""
    return next(row for row in rows if int(row["seq"]) == seq)


def _record_cash(maker, item, row, when):
    """在某本账的**现金科目**上记一笔与某行流水同额同向的分录。

    **方向是反的**：银行账 IN（收钱）= 会计现金**借方**；OUT（付钱）= 现金
    **贷方** —— 这是宿主 ``allocate.CASH_DIRECTION`` 那张表。写反了，初筛
    永远配不上（而且症状很像「账上压根没记」）。
    """
    value = Decimal(str(row["amount"]))
    if row["direction"] == "IN":
        return maker(when, dr=[(item["cash"].code, value, "记卡上的收款")],
                     cr=[(item["counter"].code, value, "记卡上的收款")])
    assert row["direction"] == "OUT", row
    return maker(when, dr=[(item["counter"].code, value, "记卡上的支出")],
                 cr=[(item["cash"].code, value, "记卡上的支出")])


@pytest.fixture
def continuous_case(shared, client, auth, db, admin_user, loaded, cash_subjects):
    row = _seq_row(_rows(shared, client, auth, loaded["stmt_id"]), 4)
    item = next((item for item in cash_subjects if item['book'].id == (row.get('alloc') or {}).get('book_id')), cash_subjects[0])
    maker = build_voucher_factory(db, item["book"], admin_user)
    voucher = _record_cash(maker, item, row, "2026-08-31")
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx = next(t for t in workspace['transactions'] if any(s['row_id'] == row['id'] for s in t['sources']))
    entry = next(e for e in workspace['entries'] if e['voucher_id'] == voucher.id)
    bank_keys = ('id','card_id','tx_date','tx_time','direction','amount_cents','balance_cents')
    entry_keys = ('id','book_id','voucher_id','voucher_no','voucher_date','period','subject_code','amount_cents','direction','summary','voucher_status')
    payload = {'bank': [tx['id']], 'entries': [entry['id']],
               'bank_snapshot': [{k: tx.get(k) for k in bank_keys}],
               'entry_snapshot': [{k: entry.get(k) for k in entry_keys}]}
    return path, workspace, tx, entry, payload


def test_连续资金线使用宿主余额及真实分录标识(continuous_case, db):
    path, workspace, tx, entry, payload = continuous_case
    from app.models.accounting import Entry
    actual = db.get(Entry, entry['id'])
    assert actual is not None and actual.voucher_id == entry['voucher_id']
    assert entry['reference_ok'] is True
    assert entry['period'] == '2026-08' and tx['tx_date'].startswith('2026-09')
    assert workspace['ledger']['summary']['chain_ok'], workspace['ledger']
    assert entry['book_balance_cents'] == -entry['amount_cents']
    assert len(workspace['transactions']) == 5


def test_同额重复分录各自拿到真实标识(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """民宿调账常在一张凭证里记两条一模一样的现金行来调平。

    从前只要同额同向的候选多于一条，模型就一律退回合成负号（``reference_ok``
    为假），这两条真实分录因此永远连不上。现在候选数与行数一致就逐条发 ID。
    """
    row = _seq_row(_rows(shared, client, auth, loaded["stmt_id"]), 4)
    item = next((item for item in cash_subjects
                 if item['book'].id == (row.get('alloc') or {}).get('book_id')), cash_subjects[0])
    maker = build_voucher_factory(db, item["book"], admin_user)
    value = Decimal(str(row["amount"]))
    same = "同额重复"
    if row["direction"] == "IN":
        voucher = maker("2026-08-31", dr=[(item["cash"].code, value, same)] * 2,
                        cr=[(item["counter"].code, value * 2, same)])
    else:
        voucher = maker("2026-08-31", dr=[(item["counter"].code, value * 2, same)],
                        cr=[(item["cash"].code, value, same)] * 2)
    workspace = _json(client.get(shared + f'/cards/{loaded["card_id"]}/workspace', headers=auth))
    entries = [e for e in workspace['entries'] if e['voucher_id'] == voucher.id]
    assert len(entries) == 2, entries
    assert all(e['reference_ok'] for e in entries), entries
    assert len({e['id'] for e in entries}) == 2, entries


def test_同凭证同额分录摘要不同也各自拿到真实标识(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """民宿调账一张凭证记 4 条同额现金行，摘要按对方单位各不相同。

    从前要求「摘要也必须全相同」，这种凭证整桶放弃，4 条调账行永远连不上。
    同凭证同科目同额的行在核对里可互换，按行号顺序发 ID 就好。
    """
    row = _seq_row(_rows(shared, client, auth, loaded["stmt_id"]), 4)
    item = next((item for item in cash_subjects
                 if item['book'].id == (row.get('alloc') or {}).get('book_id')), cash_subjects[0])
    maker = build_voucher_factory(db, item["book"], admin_user)
    value = Decimal(str(row["amount"]))
    summaries = [f"优{name}-保洁离职" for name in ("境", "尚", "雅", "漫")]
    voucher = maker("2026-08-31", dr=[(item["cash"].code, value, s) for s in summaries],
                    cr=[(item["counter"].code, value * 4, "离职结算")])
    workspace = _json(client.get(shared + f'/cards/{loaded["card_id"]}/workspace', headers=auth))
    entries = [e for e in workspace['entries'] if e['voucher_id'] == voucher.id]
    assert len(entries) == 4, entries
    assert all(e['reference_ok'] for e in entries), entries
    assert len({e['id'] for e in entries}) == 4, entries


def test_资金线自己就对得上_首笔前加收入减支出等于末笔后(shared, client, auth, loaded):
    """资金线的一条硬恒等式：**首笔前余额 + 收入 − 支出 = 末笔后余额**。

    页面上那四个数字摆在同一行，用户是能自己核的 —— 前提是它真的对得上。

    生产上这条恒等式被打破了（差额 92,674.65），而页面上**没有任何提示**：
    插件按 ``seq`` 读流水行，翻页时排序键不唯一，读到的表有重复也有缺失
    （见宿主 ``_order_clauses`` 那条规则）。恒等式一旦成立，这条用例就是
    「读到的流水表没被动过手脚」的守门人。
    """
    path = shared + f'/cards/{loaded["card_id"]}'
    summary = _json(client.get(path + '/workspace', headers=auth))['summary']
    opening = Decimal(summary['opening_inferred'])
    income = Decimal(summary['income'])
    expense = Decimal(summary['expense'])
    closing = Decimal(summary['closing_observed'])
    assert opening + income - expense == closing, summary
    assert summary['chain_ok'] is True, summary
    assert summary['chain_issues'] == 0, summary


def test_少了一行时资金线要报出断点(shared, client, auth, db, loaded):
    """**缺了一行就要说缺在哪** —— 不然用户只看到四个对不上的数字。

    这里直接删掉中间一行流水（模拟「对账单漏了一行」）：工作台模型必须
    报出断点 —— ``chain_ok`` 为假、有 ``balance_gap``、差额正好等于那一行
    的金额。页面上的提醒就是拿这份 ``issues`` 做的。
    """
    rows = _rows(shared, client, auth, loaded['stmt_id'])
    missing = _seq_row(rows, 3)
    db.execute(text('DELETE FROM sharedcard_alloc WHERE row_id=:id'), {'id': missing['id']})
    db.execute(text('DELETE FROM sharedcard_row WHERE id=:id'), {'id': missing['id']})
    db.commit()
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    summary = workspace['summary']
    assert summary['chain_ok'] is False, summary
    gaps = [issue for issue in workspace['issues'] if issue['kind'] == 'balance_gap']
    assert gaps, workspace['issues']
    opening = Decimal(summary['opening_inferred'])
    income = Decimal(summary['income'])
    expense = Decimal(summary['expense'])
    closing = Decimal(summary['closing_observed'])
    diff = closing - (opening + income - expense)
    assert diff != 0, '少了一行，首笔前+收入-支出 仍等于末笔后 —— 断点没被认出来'
    # 断点就落在被删掉的那一行后面那笔上，差额等于那一行的金额。
    assert abs(Decimal(gaps[0]['difference'])) == abs(Decimal(str(missing['amount']))), gaps[0]
    assert gaps[0]['transaction'], gaps[0]


def test_核对组持久保存重复占用整组拒绝(continuous_case, client, auth, db):
    path, workspace, tx, entry, payload = continuous_case
    body = _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    assert -(2**53) < body['id'] < 0
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1
    response = client.post(path + '/reconciliations', headers=auth, json=payload)
    assert response.status_code == 409, response.text
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon WHERE kind='GROUP'")) == 1
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon WHERE kind='CLAIM'")) == len(tx['sources']) + 1


def test_核对组维护批量读取组头并批量解散失效组(
    continuous_case, db, admin_user
):
    path, _workspace, _tx, entry, _payload = continuous_case
    from app.models import SharedCardRecon
    from app.sharedcard.ctx import Ctx

    card_id = int(path.rsplit("/", 1)[1])
    book_id = int(entry["book_id"])
    dissolved = []
    for index in range(3):
        header_id = -910100 - index
        group_key = str(uuid.uuid4())
        db.add(SharedCardRecon(
            id=header_id, book_id=book_id, card_id=card_id,
            kind="GROUP", group_key=group_key, payload={"dissolve": index}))
        dissolved.append({
            "header_id": header_id,
            "header_book_id": book_id,
            "group_key": group_key,
        })
    refreshes = []
    for index in range(2):
        header_id = -910200 - index
        history_id = -910300 - index
        group_key = str(uuid.uuid4())
        db.add_all([
            SharedCardRecon(
                id=header_id, book_id=book_id, card_id=card_id,
                kind="GROUP", group_key=group_key, payload={"before": index}),
            SharedCardRecon(
                id=history_id, book_id=book_id, card_id=card_id,
                kind="HISTORY", group_key=group_key, payload={"before": index}),
        ])
        refreshes.append({
            "header_id": header_id,
            "header_book_id": book_id,
            "history_id": history_id,
            "history_book_id": book_id,
            "root_id": header_id,
            "group_key": group_key,
            "payload": {"after": index},
            "entry_ids": [],
        })
    db.commit()

    statements: list[str] = []
    bind = db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        statements.append(statement)

    ctx = Ctx(db, admin_user, autocommit=False)
    try:
        ctx.data.maintain_recon_groups(
            card_id, dissolves=dissolved, refreshes=refreshes)
    finally:
        event.remove(bind, "before_cursor_execute", capture)
    db.flush()

    header_reads = [
        statement for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
        and "sharedcard_recon.id, sharedcard_recon.book_id, sharedcard_recon.group_key"
        in statement
    ]
    deletes = [
        statement for statement in statements
        if statement.lstrip().upper().startswith("DELETE FROM SHAREDCARD_RECON")
    ]
    assert len(header_reads) == 1, header_reads
    assert len(deletes) == 3, deletes
    assert db.scalar(select(SharedCardRecon.id).where(
        SharedCardRecon.id.in_(
            [item["header_id"] for item in dissolved])).limit(1)) is None
    updated = db.scalars(select(SharedCardRecon).where(
        SharedCardRecon.id.in_(
            [item["history_id"] for item in refreshes]))).all()
    assert {row.payload["after"] for row in updated} == {0, 1}


def test_分录实时读取批量校验账套授权(
    continuous_case, db, admin_user, books3
):
    _path, _workspace, _tx, entry, _payload = continuous_case
    from app.sharedcard.ctx import Ctx

    statements: list[str] = []
    bind = db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        statements.append(statement)

    ctx = Ctx(db, admin_user, autocommit=False)
    try:
        rows = ctx.entries_for_recon(
            [entry["id"]], {book.id for book in books3})
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    assert entry["id"] in rows
    auth_reads = [
        statement for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
        and "sys_user_book" in statement
    ]
    assert len(auth_reads) == 1, auth_reads


def test_合并核对组批量删除旧组头(continuous_case, db, admin_user):
    path, _workspace, _tx, entry, _payload = continuous_case
    from app.models import SharedCardRecon
    from app.sharedcard.ctx import Ctx

    card_id = int(path.rsplit("/", 1)[1])
    book_id = int(entry["book_id"])
    headers = []
    for index in range(3):
        header_id = -920100 - index
        db.add(SharedCardRecon(
            id=header_id, book_id=book_id, card_id=card_id,
            kind="GROUP", group_key=str(uuid.uuid4()), payload={"id": index}))
        headers.append((header_id, book_id))
    new_id = -920200
    db.commit()

    statements: list[str] = []
    bind = db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        statements.append(statement)

    ctx = Ctx(db, admin_user, autocommit=False)
    try:
        inserted = ctx.data.replace_recon_groups(
            headers,
            [{
                "id": new_id,
                "book_id": book_id,
                "card_id": card_id,
                "kind": "GROUP",
                "group_key": str(uuid.uuid4()),
                "payload": {},
            }],
            book_id=book_id,
        )
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    deletes = [
        statement for statement in statements
        if statement.lstrip().upper().startswith("DELETE FROM SHAREDCARD_RECON")
    ]
    assert len(deletes) == 1, deletes
    assert [row["id"] for row in inserted] == [new_id]
    assert db.scalar(select(SharedCardRecon.id).where(
        SharedCardRecon.id.in_([ident for ident, _book in headers])).limit(1)) is None


def test_共享卡账套目录同一请求只读一次(continuous_case, db, admin_user):
    from app.sharedcard.ctx import Ctx

    statements: list[str] = []
    bind = db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        statements.append(statement)

    ctx = Ctx(db, admin_user, autocommit=False)
    try:
        first = ctx.book_list()
        second = ctx.book_list()
        second[0]["name"] = "调用方修改"
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    reads = [
        statement for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
        and "FROM book JOIN sys_user_book" in statement
    ]
    assert len(reads) == 1, reads
    assert first[0]["name"] != "调用方修改"


def test_合并核对组缺任一旧组头时整批回滚(
    continuous_case, db, admin_user
):
    path, _workspace, _tx, entry, _payload = continuous_case
    from fastapi import HTTPException
    from app.models import SharedCardRecon
    from app.sharedcard.ctx import Ctx

    card_id = int(path.rsplit("/", 1)[1])
    book_id = int(entry["book_id"])
    existing_id = -921100
    db.add(SharedCardRecon(
        id=existing_id, book_id=book_id, card_id=card_id,
        kind="GROUP", group_key=str(uuid.uuid4()), payload={}))
    db.commit()

    ctx = Ctx(db, admin_user, autocommit=False)
    with pytest.raises(HTTPException) as excinfo:
        ctx.data.replace_recon_groups(
            [(existing_id, book_id), (-921101, book_id)],
            [{
                "id": -921200,
                "book_id": book_id,
                "card_id": card_id,
                "kind": "GROUP",
                "group_key": str(uuid.uuid4()),
                "payload": {},
            }],
            book_id=book_id,
        )

    assert excinfo.value.status_code == 409
    assert db.get(SharedCardRecon, existing_id) is not None
    assert db.get(SharedCardRecon, -921200) is None


def test_撤销原子释放占用并保留历史(continuous_case, client, auth, db):
    path, workspace, tx, entry, payload = continuous_case
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    _json(client.delete(path + '/reconciliations/' + str(group['id']), headers=auth))
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert fresh['groups'] == [] and len(fresh['history']) == 1
    assert fresh['history'][0]['active'] is False
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon WHERE kind='CLAIM'")) == 0
    _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    assert len(_json(client.get(path + '/workspace', headers=auth))['history']) == 2


def test_确认拒绝过时快照不写半组(continuous_case, client, auth, db):
    path, workspace, tx, entry, payload = continuous_case
    payload['entry_snapshot'][0]['summary'] = '过期摘要'
    response = client.post(path + '/reconciliations', headers=auth, json=payload)
    assert response.status_code == 409, response.text
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon")) == 0


def test_核对拒绝非法标识不写入(continuous_case, client, auth, db):
    path, workspace, tx, entry, payload = continuous_case
    payload['bank'] = [{'invalid': True}]
    response = client.post(path + '/reconciliations', headers=auth, json=payload)
    assert response.status_code == 422, response.text
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon")) == 0


def test_分录摘要变化保留核对并同步快照(continuous_case, client, auth, db):
    path, workspace, tx, entry, payload = continuous_case
    _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    db.execute(text('UPDATE entry SET summary=:summary WHERE id=:id'),
               {'summary': '确认后修订摘要', 'id': entry['id']})
    db.commit()
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1
    assert 'stale' not in fresh['groups'][0]
    assert fresh['groups'][0]['entry_snapshot'][0]['summary'] == '确认后修订摘要'
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon WHERE kind='CLAIM'")) > 0


def _rewrite_voucher_entries(db, admin_user, entry, *, amount=None, summary=None):
    """走真实「改凭证」路径：旧分录整批删掉、新分录重新插入（id 会变）。"""
    from app.accounting.vouchers import update_voucher
    from app.models.accounting import Entry, Voucher

    voucher = db.get(Voucher, entry["voucher_id"])
    rows = list(db.scalars(select(Entry).where(Entry.voucher_id == voucher.id)
                           .order_by(Entry.line_no)))
    entries = [{
        "subject_id": row.subject_id,
        "direction": row.direction,
        "amount": f"{Decimal(amount if amount is not None else row.amount):.2f}",
        "summary": summary if summary is not None else row.summary,
    } for row in rows]
    update_voucher(db, voucher, admin_user, {"entries": entries})
    return voucher


def test_改凭证摘要保留核对并把快照迁到新分录(continuous_case, client, auth, db, admin_user):
    """改账会重建分录行；差额没变时关系保留，占用和快照跟着迁到新分录。"""
    path, workspace, tx, entry, payload = continuous_case
    from app.models.accounting import Entry

    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    assert group['diff_cents'] == 0
    voucher = _rewrite_voucher_entries(db, admin_user, entry, summary='改账后的摘要')
    rows = list(db.scalars(select(Entry).where(Entry.voucher_id == voucher.id)))
    new_entry = next(row for row in rows if row.direction == entry['direction'])
    assert new_entry.id != entry['id']

    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1
    active = fresh['groups'][0]
    assert active['id'] == group['id']
    assert active['diff_cents'] == 0
    assert active['entries'] == [new_entry.id]
    assert active['entry_snapshot'][0]['summary'] == '改账后的摘要'
    claims = {row[0] for row in db.execute(text(
        "SELECT entry_id FROM sharedcard_recon WHERE kind='CLAIM' AND entry_id IS NOT NULL"
    )).all()}
    assert claims == {new_entry.id}


def test_改账使原对平组变不平自动解散(continuous_case, client, auth, db, admin_user):
    """原本对平的关联，改账后不平 → 自动解散，不再显示「来源已变化」。"""
    path, workspace, tx, entry, payload = continuous_case
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    assert group['diff_cents'] == 0
    _rewrite_voucher_entries(
        db, admin_user, entry, amount=Decimal(entry['amount_cents']) / 100 + Decimal('10.00'))

    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert fresh['groups'] == []
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon WHERE kind='GROUP'")) == 0
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon WHERE kind='CLAIM'")) == 0
    history = [item for item in fresh['history'] if item['id'] == group['id']]
    assert history and history[0]['active'] is False
    links = _json(client.get(path + '/voucher-links', headers=auth))
    assert links['total'] == 0


def test_改账把一笔现金拆成两笔但净额不变时保留关联(
        continuous_case, client, auth, db, admin_user):
    """凭证里一笔拆两笔，总额与银行侧仍相等 —— 关联不该因为分录条数变了而解散。"""
    from app.accounting.vouchers import update_voucher
    from app.models.accounting import Entry, Voucher

    path, workspace, tx, entry, payload = continuous_case
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    voucher = db.get(Voucher, entry['voucher_id'])
    rows = list(db.scalars(select(Entry).where(Entry.voucher_id == voucher.id)
                           .order_by(Entry.line_no)))
    cash = next(row for row in rows if row.direction == entry['direction'])
    other = next(row for row in rows if row.id != cash.id)
    half = cash.amount / 2
    update_voucher(db, voucher, admin_user, {"entries": [
        {"subject_id": cash.subject_id, "direction": cash.direction,
         "amount": f"{half:.2f}", "summary": cash.summary},
        {"subject_id": cash.subject_id, "direction": cash.direction,
         "amount": f"{half:.2f}", "summary": cash.summary},
        {"subject_id": other.subject_id, "direction": other.direction,
         "amount": f"{other.amount:.2f}", "summary": other.summary},
    ]})

    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1
    active = fresh['groups'][0]
    assert active['id'] == group['id']
    assert active['diff_cents'] == 0
    assert len(active['entries']) == 2
    assert active['entry_amount_cents'] == group['entry_amount_cents']
    claims = {row[0] for row in db.execute(text(
        "SELECT entry_id FROM sharedcard_recon WHERE kind='CLAIM' AND entry_id IS NOT NULL"
    )).all()}
    assert claims == set(active['entries'])


def test_改账使容缺差额变化自动解散_摘要变化则保留(
        shared, client, auth, db, admin_user, loaded, cash_subjects):
    """容缺组的差额变了才解散；只改摘要时保留并把快照迁到新分录。"""
    rows = _rows(shared, client, auth, loaded['stmt_id'])
    row = _seq_row(rows, 1)
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item['book'], admin_user)
    value = Decimal(str(row['amount'])) - Decimal('780.00')
    voucher = maker('2026-08-31',
                    dr=[(item['counter'].code, value, '容缺待补')],
                    cr=[(item['cash'].code, value, '容缺待补')])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx = next(t for t in workspace['transactions']
              if any(s['row_id'] == row['id'] for s in t['sources']))
    entry = next(e for e in workspace['entries'] if e['voucher_id'] == voucher.id)
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')
    group = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [tx['id']],
        'entries': [entry['id']],
        'bank_snapshot': [{k: tx.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: entry.get(k) for k in entry_keys}],
        'note': '流水少记，待补',
    }))['group']
    assert group['diff_cents'] == 78000

    _rewrite_voucher_entries(db, admin_user, entry, summary='只改摘要')
    kept = _json(client.get(path + '/workspace', headers=auth))
    assert len(kept['groups']) == 1
    assert kept['groups'][0]['diff_cents'] == 78000
    assert kept['groups'][0]['entry_snapshot'][0]['summary'] == '只改摘要'
    new_entry_id = kept['groups'][0]['entries'][0]
    assert new_entry_id != entry['id']

    current = next(e for e in kept['entries'] if e['id'] == new_entry_id)
    _rewrite_voucher_entries(
        db, admin_user, current,
        amount=Decimal(current['amount_cents']) / 100 - Decimal('100.00'))
    dissolved = _json(client.get(path + '/workspace', headers=auth))
    assert dissolved['groups'] == []
    assert db.scalar(text("SELECT count(*) FROM sharedcard_recon WHERE kind='CLAIM'")) == 0


def test_有效核对原件不能删除或重解析(continuous_case, client, auth, loaded):
    path, workspace, tx, entry, payload = continuous_case
    _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    stmt_path = path.split('/cards/')[0] + '/statements/' + str(loaded['stmt_id'])
    response = client.delete(stmt_path, headers=auth)
    assert response.status_code == 409, response.text
    response = client.post(stmt_path + '/reparse', headers=auth,
                           files={'files': (SAMPLE, (FIXTURES / SAMPLE).read_bytes())})
    assert response.status_code == 409, response.text


def test_归属修订保存且保留旧证据(continuous_case, client, auth):
    path, workspace, tx, entry, payload = continuous_case
    _json(client.post(path + '/ownership', headers=auth, json={'tx_id':tx['id'],'book_id':entry['book_id']}))
    fresh = _json(client.get(path + '/workspace', headers=auth))
    changed = next(t for t in fresh['transactions'] if t['id'] == tx['id'])
    assert changed['owner_book_id'] == entry['book_id'] and changed['ownership'] == 'MANUAL'
    assert changed['allocation_evidence'] == tx['allocation_evidence']


def test_账上同额分录命中_自动归属(shared, client, auth, db, admin_user,
                                   prescreen_ready, cash_subjects):
    """一笔 750 的支出已经记在第一本账的银行存款上 → 这一行就归第一本账。

    这是「按金额初筛」唯一敢自动落库的一档：**证据是账本身**，不是猜。
    而且落库的归属状态是 ``PRESCREENED`` —— 一眼能看出它是机器认领的，
    不是人指定的（撤销时也只撤这一种）。
    """
    stmt_id = prescreen_ready["stmt_id"]
    row = _seq_row(prescreen_ready["rows"], 4)          # 750.00 / OUT / 2026-09-14
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    voucher = _record_cash(maker, item, row, "2026-09-14")   # 同日、同额、同向

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 1, body
    assert body["review"] == 0, body
    assert body["unmatched"] == 4, body
    assert isinstance(body["note"], str)

    rows = _rows(shared, client, auth, stmt_id)
    hit = _seq_row(rows, 4)
    assert hit["alloc"] is not None
    assert hit["alloc"]["book_id"] == item["book"].id
    assert hit["alloc"]["status"] == "PRESCREENED"
    # 归属依据里带着**证据**（哪张凭证、差几天）—— 不是一句「自动」。
    assert "初筛" in hit["alloc"]["reason"]
    assert voucher.voucher_no in hit["alloc"]["reason"]
    # 其余四行**一行都没被动过**。
    assert [row_item["alloc"] for row_item in rows if int(row_item["seq"]) != 4] == [None] * 4


def test_同账套双科目时初筛采用命中的科目而不是第一成员(
        shared, client, auth, db, admin_user, prescreen_ready, cash_subjects):
    """账上的证据已经指明现金科目，不能再按成员顺序改成另一个科目。"""
    stmt_id = prescreen_ready["stmt_id"]
    card_id = prescreen_ready["card_id"]
    row = _seq_row(prescreen_ready["rows"], 4)
    item = cash_subjects[0]
    second = _leaf(db, item["book"], "1002", "100204", "银行存款-专户")
    added = client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": item["book"].id, "subject_code": second.code})
    assert added.status_code == 200, added.text

    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, {"cash": second, "counter": item["counter"]},
                 row, "2026-09-14")

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen",
                             headers=auth))

    assert body["assigned"] == 1, body
    hit = _seq_row(_rows(shared, client, auth, stmt_id), 4)
    assert hit["alloc"]["book_id"] == item["book"].id
    assert hit["alloc"]["cash_subject_code"] == second.code


def test_同账套双科目时人工归属必须明确选择科目(
        shared, client, auth, db, prescreen_ready, cash_subjects):
    stmt_id = prescreen_ready["stmt_id"]
    card_id = prescreen_ready["card_id"]
    row = _seq_row(prescreen_ready["rows"], 4)
    item = cash_subjects[0]
    second = _leaf(db, item["book"], "1002", "100204", "银行存款-专户")
    added = client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": item["book"].id, "subject_code": second.code})
    assert added.status_code == 200, added.text

    ambiguous = client.post(shared + f"/statements/{stmt_id}/assign", headers=auth,
                            json={"rows": [row["id"]], "book_id": item["book"].id})

    assert ambiguous.status_code == 422
    assert "多个现金科目" in ambiguous.json()["detail"]
    assert _seq_row(_rows(shared, client, auth, stmt_id), 4)["alloc"] is None

    chosen = client.post(shared + f"/statements/{stmt_id}/assign", headers=auth,
                         json={"rows": [row["id"]], "book_id": item["book"].id,
                               "cash_subject_code": second.code})

    assert chosen.status_code == 200, chosen.text
    hit = _seq_row(_rows(shared, client, auth, stmt_id), 4)
    assert hit["alloc"]["cash_subject_code"] == second.code


def test_初筛不使用已停用成员作为现金科目(
        shared, client, auth, db, admin_user, prescreen_ready, cash_subjects):
    from app.models.sharedcard import SharedCardMember

    stmt_id = prescreen_ready["stmt_id"]
    card_id = prescreen_ready["card_id"]
    row = _seq_row(prescreen_ready["rows"], 4)
    item = cash_subjects[0]
    second = _leaf(db, item["book"], "1002", "100204", "银行存款-专户")
    added = client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
        "book_id": item["book"].id, "subject_code": second.code})
    assert added.status_code == 200, added.text
    member = db.scalar(select(SharedCardMember).where(
        SharedCardMember.card_id == card_id,
        SharedCardMember.book_id == item["book"].id,
        SharedCardMember.subject_code == second.code))
    member.enabled = False
    db.commit()

    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, {"cash": second, "counter": item["counter"]},
                 row, "2026-09-14")

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen",
                             headers=auth))

    assert body["assigned"] == 0, body
    assert _seq_row(_rows(shared, client, auth, stmt_id), 4)["alloc"] is None


def test_两本账都有同额分录_不自动归属_报出来待复核(shared, client, auth, db, admin_user,
                                                   prescreen_ready, cash_subjects):
    """两本账上都有同额同向的分录 → **不替他定**，报给用户去判。

    这正是「初筛」与「规则自动判定」的分界：规则是猜，账上的分录是证据 ——
    但**两份证据打架**时就没有证据了，只能问人。
    """
    stmt_id = prescreen_ready["stmt_id"]
    row = _seq_row(prescreen_ready["rows"], 4)          # 750.00 / OUT / 2026-09-14
    for item in cash_subjects[:2]:
        maker = build_voucher_factory(db, item["book"], admin_user)
        _record_cash(maker, item, row, "2026-09-14")

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 0, body
    assert body["review"] == 1, body
    assert body["unmatched"] == 4, body
    assert len(body["review_rows"]) == 1, body

    review = body["review_rows"][0]
    assert review["row_id"] == row["id"]
    assert review["seq"] == 4
    assert review["tx_date"] == "2026-09-14"
    assert review["amount"] == "750.00"
    assert review["direction"] == "OUT"
    assert "同额" in review["why"], review["why"]
    # 候选：两本账、两张凭证，日期差都在主窗口内。
    assert len(review["candidates"]) == 2, review["candidates"]
    assert {item["book_id"] for item in review["candidates"]} == {
        cash_subjects[0]["book"].id, cash_subjects[1]["book"].id}
    assert all(item["in_primary"] for item in review["candidates"])
    assert all(item["days_diff"] == 0 for item in review["candidates"])
    assert all(item["amount"] == "750.00" for item in review["candidates"])
    # **没有自动归属**：这一行还空着，等人定。
    assert _seq_row(_rows(shared, client, auth, stmt_id), 4)["alloc"] is None


def test_日期差超过7天_待复核而不是自动归属(shared, client, auth, db, admin_user,
                                            prescreen_ready, cash_subjects):
    """金额对得上、日期差 11 天（还在 30 天窗口内）→ **待复核**，不自动归属。

    7 天是宿主那条线的「已入账」窗口（``allocate.PRIMARY_WINDOW_DAYS``）——
    差得更多就不一定是同一笔了，替用户认定「差 11 天也是同一笔」就是替他记账。
    """
    stmt_id = prescreen_ready["stmt_id"]
    row = _seq_row(prescreen_ready["rows"], 5)          # 7401.00 / IN / 2026-09-21
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, row, "2026-09-10")        # 差 11 天

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 0, body
    assert body["review"] == 1, body
    assert body["unmatched"] == 4, body

    review = body["review_rows"][0]
    assert review["row_id"] == row["id"]
    assert "日期差" in review["why"], review["why"]
    assert len(review["candidates"]) == 1, review["candidates"]
    candidate = review["candidates"][0]
    assert candidate["days_diff"] == 11
    assert candidate["in_primary"] is False
    # **没有自动归属**。
    assert _seq_row(_rows(shared, client, auth, stmt_id), 5)["alloc"] is None


def test_账上没有这笔钱_不归属_计入未匹配(shared, client, auth, prescreen_ready):
    """账上压根没有这笔钱 → 不归属，计入 ``unmatched``（留在队列里等人工指定）。

    **不能算「待复核」**：没有候选就没有「疑似」可言 —— 报一条疑似出来，
    只会让用户去翻一个根本不存在的东西。
    """
    stmt_id = prescreen_ready["stmt_id"]
    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 0, body
    assert body["review"] == 0, body
    assert body["unmatched"] == 5, body
    assert body["review_rows"] == [], body
    rows = _rows(shared, client, auth, stmt_id)
    assert all(row["alloc"] is None for row in rows)


def test_初筛不覆盖人工指定的归属(shared, client, auth, db, admin_user,
                                  prescreen_ready, cash_subjects):
    """人工指定过的行**原样保留** —— 初筛只动还没归属的行。

    这里故意在**另一本账**上放一笔同额同向的分录：初筛要是敢覆盖人工指定的
    归属，钱就会被挪到另一本账上 —— 那是「猜」盖过「人做的决定」。
    """
    stmt_id = prescreen_ready["stmt_id"]
    manual = _seq_row(prescreen_ready["rows"], 2)       # 100000000.00 / IN / 2026-09-14
    body = _json(client.post(shared + f"/statements/{stmt_id}/assign", headers=auth, json={
        "rows": [manual["id"]], "book_id": cash_subjects[1]["book"].id,
        "reason": "人工指定：丙供应链"}))
    assert body["assigned"] == 1

    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, manual, "2026-09-16")     # 第一本账上也有同额同向

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    # 这一行已经归属了 → 不在待初筛的行里，也就不该被任何一方改写。
    assert body["assigned"] == 0, body
    assert body["review"] == 0, body
    assert body["unmatched"] == 4, body

    after = _seq_row(_rows(shared, client, auth, stmt_id), 2)
    assert after["alloc"]["status"] == "ALLOCATED"
    assert after["alloc"]["book_id"] == cash_subjects[1]["book"].id
    assert after["alloc"]["reason"] == "人工指定：丙供应链"


def _make_row1_same_amount_as_row4(sheet):
    """把第 1 行流水的金额改成 750 —— 与第 4 行**同额同向**。

    两行同额才谈得上「抢」：同一笔分录能同时像两行，一对一分配才有得争。
    """
    sheet.cell(row=19, column=3).value = 750


def test_人工指定过的行占着的分录不会被别的行抢走(shared, client, auth, db, admin_user,
                                                  books3, cash_subjects):
    """**一对一**：人工指定过的那一行占着的分录，别的行不许抢。

    一笔账就是一笔钱。对账单上两行同额同向时，账上那一笔只配其中一行 ——
    配错了等于「甲流水的钱记到了乙头上」。

    这里把样例第 1 行的金额改成 750（与第 4 行同额同向），再：
    第 1 行人工指定给第一本账；第一本账上有一笔 750 的分录（贴着第 1 行）。
    若初筛只把**没归属的行**拿去配对，第 4 行就会抢走那笔分录、被自动归属；
    正确做法是这一笔分录归第 1 行（它在配对集合里），第 4 行**配不上**。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    data = _sample_bytes(_make_row1_same_amount_as_row4)
    uploaded = _json(client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                                 files={"files": (SAMPLE, data, "application/octet-stream")}))
    assert uploaded["rows"] == 5, uploaded
    stmt_id = uploaded["statement_id"]
    rows = _rows(shared, client, auth, stmt_id)
    first = _seq_row(rows, 1)
    fourth = _seq_row(rows, 4)
    assert first["amount"] == fourth["amount"] == "750.00", (first, fourth)
    assert first["direction"] == fourth["direction"] == "OUT"

    # 第 1 行人工指定给第一本账。
    _json(client.post(shared + f"/statements/{stmt_id}/assign", headers=auth, json={
        "rows": [first["id"]], "book_id": cash_subjects[0]["book"].id,
        "reason": "人工指定：乙实业"}))

    # 第一本账上记一笔 750 的分录，贴着第 1 行（差 0 天；离第 4 行差 2 天）。
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, first, "2026-09-12")

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 0, body
    assert body["review"] == 0, body
    assert body["unmatched"] == 4, body
    after = _rows(shared, client, auth, stmt_id)
    # **分录没被抢走**：第 4 行配不上，仍然空着（而不是被自动归属给第一本账）。
    assert _seq_row(after, 4)["alloc"] is None, \
        "人工指定过的行占着的分录被别的行抢走了"
    # 人工指定的那一行原样保留。
    kept = _seq_row(after, 1)
    assert kept["alloc"]["status"] == "ALLOCATED"
    assert kept["alloc"]["book_id"] == cash_subjects[0]["book"].id
    assert kept["alloc"]["reason"] == "人工指定：乙实业"


def test_撤销初筛只撤机器认领的行(shared, client, auth, db, admin_user,
                                   prescreen_ready, cash_subjects):
    """撤销**只撤初筛**：人工指定的归属原样保留。

    初筛是机器按证据认领的 —— 认错了用户要有退路，而且是一键退路；
    但退路只该退掉机器做的那部分，人自己指定的不该被顺带抹掉。
    """
    stmt_id = prescreen_ready["stmt_id"]
    manual = _seq_row(prescreen_ready["rows"], 2)
    _json(client.post(shared + f"/statements/{stmt_id}/assign", headers=auth, json={
        "rows": [manual["id"]], "book_id": cash_subjects[1]["book"].id,
        "reason": "人工指定：丙供应链"}))
    hit_row = _seq_row(prescreen_ready["rows"], 4)
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, hit_row, "2026-09-14")
    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 1, body

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen/undo", headers=auth))
    assert body["removed"] == 1, body
    rows = _rows(shared, client, auth, stmt_id)
    # 初筛认领的那一行回到「还没归属」。
    assert _seq_row(rows, 4)["alloc"] is None
    # 人工指定的那一行**原样保留**。
    kept = _seq_row(rows, 2)
    assert kept["alloc"]["status"] == "ALLOCATED"
    assert kept["alloc"]["book_id"] == cash_subjects[1]["book"].id
    assert kept["alloc"]["reason"] == "人工指定：丙供应链"
    # 再撤一次：已经没有初筛的行可撤了（幂等，不报错）。
    again = _json(client.post(shared + f"/statements/{stmt_id}/prescreen/undo", headers=auth))
    assert again["removed"] == 0, again


def test_导出是能打开的xlsx_金额列是数字(shared, client, auth, db, admin_user,
                                          prescreen_ready, cash_subjects):
    """导出是给**出纳**填的表：能打开、金额能直接求和、两列留空给它填。

    * 表头得说清每列是干什么的（「归属账套」「归属依据」「初筛候选（疑似）」
      「待出纳确认」「备注」）；
    * 行数与流水行数一致；
    * **金额列给数字，不给字符串** —— 出纳要拿它求和，给文本他就得先改格式。
    """
    import base64
    import io

    import openpyxl

    stmt_id = prescreen_ready["stmt_id"]
    hit_row = _seq_row(prescreen_ready["rows"], 4)      # 750.00 / OUT / 2026-09-14
    review_row = _seq_row(prescreen_ready["rows"], 5)   # 7401.00 / IN / 2026-09-21
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, hit_row, "2026-09-14")
    # 另一行：金额对得上但日期差 11 天 → 初筛不认领它，只是「疑似」。
    _record_cash(maker, item, review_row, "2026-09-10")
    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 1 and body["review"] == 1, body

    export = _json(client.get(shared + f"/statements/{stmt_id}/export", headers=auth))
    assert export["filename"].endswith(".xlsx"), export["filename"]
    raw = base64.b64decode(export["content_base64"])
    workbook = openpyxl.load_workbook(io.BytesIO(raw))
    sheet = workbook.active
    titles = [cell.value for cell in sheet[1]]
    for want in ("归属账套", "归属依据", "初筛候选（疑似）", "待出纳确认", "备注"):
        assert want in titles, titles
    # 行数 = 表头 + 5 行流水。
    assert sheet.max_row == 6, sheet.max_row

    # 金额列是**数字**。
    amount_col = titles.index("金额") + 1
    amounts = [sheet.cell(row=r, column=amount_col).value for r in range(2, 7)]
    assert all(isinstance(value, (int, float)) for value in amounts), amounts
    expected = sum(Decimal(row["amount"]) for row in prescreen_ready["rows"])
    assert sum(Decimal(str(value)) for value in amounts) == expected, amounts

    # 归属账套 / 归属依据：认领到的那一行有，其余行空着。
    book_col = titles.index("归属账套") + 1
    reason_col = titles.index("归属依据") + 1
    hint_col = titles.index("初筛候选（疑似）") + 1
    confirm_col = titles.index("待出纳确认") + 1
    note_col = titles.index("备注") + 1
    assert sheet.cell(row=5, column=book_col).value == cash_subjects[0]["book"].name
    assert "初筛" in str(sheet.cell(row=5, column=reason_col).value)
    assert sheet.cell(row=2, column=book_col).value in (None, "")
    # 待复核的那一行：**没有归属，但有疑似候选**。
    assert sheet.cell(row=6, column=book_col).value in (None, "")
    hint = str(sheet.cell(row=6, column=hint_col).value)
    assert cash_subjects[0]["book"].name in hint, hint
    assert "11 天" in hint, hint
    # 「待出纳确认」「备注」两列**留空**给出纳填。
    for row in range(2, 7):
        assert sheet.cell(row=row, column=confirm_col).value in (None, "")
        assert sheet.cell(row=row, column=note_col).value in (None, "")


def test_对账单详情带出这张卡的成员账套(shared, client, auth, prescreen_ready,
                                        cash_subjects):
    """详情里带上**这张卡的成员账套**（含各本账的现金科目）。

    「归属到哪本账」的选项得是「做得到的事」—— 只能列这张卡登记在名下的
    账套，且每本账带上它自己的现金科目编码。
    """
    stmt_id = prescreen_ready["stmt_id"]
    detail = _json(client.get(shared + f"/statements/{stmt_id}", headers=auth))
    members = detail["members"]
    assert len(members) == 3, members
    assert {item["book_id"] for item in members} == {
        item["book"].id for item in cash_subjects}
    for member in members:
        assert member["book_name"]
        assert member["subject_code"] in (
            "100203", "100206", "100101"), member
        assert member["subject_name"]
        assert member["can_write"] is True


# ---------------------------------------------------------------------------
# 6. 反向测试：闸门得有牙（**不该发生的事真的没发生**）
# ---------------------------------------------------------------------------


def test_日期差超过30天_连候选都不该有(shared, client, auth, db, admin_user,
                                         prescreen_ready, cash_subjects):
    """差 32 天（超出 30 天窗口）→ **连候选都不该有**，落进 ``unmatched``。

    这一条比「不自动归属」更严：出现在待复核里也不行 —— 那会把用户引到
    一个根本不是同一笔的记录上（每月固定金额的房租、货款最容易撞）。

    **带一个对照组**：同样在 2026-08-20 记账，另一行（差 23 天）**能**配上
    候选。所以挡掉差 32 天那笔的正是宿主那把尺子的 30 天上限，而不是
    「压根没查到那一段日期」。
    """
    stmt_id = prescreen_ready["stmt_id"]
    near = _seq_row(prescreen_ready["rows"], 1)         # 9780.00 / OUT / 2026-09-12
    far = _seq_row(prescreen_ready["rows"], 5)          # 7401.00 / IN / 2026-09-21
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, near, "2026-08-20")        # 差 23 天 → 是候选
    _record_cash(maker, item, far, "2026-08-20")         # 差 32 天 → 不是候选

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 0, body
    assert body["review"] == 1, body
    assert body["unmatched"] == 4, body
    # 待复核的**只有**差 23 天那行；差 32 天那行连候选都没有。
    assert [item["row_id"] for item in body["review_rows"]] == [near["id"]], body
    candidate = body["review_rows"][0]["candidates"][0]
    assert candidate["days_diff"] == 23
    assert candidate["in_primary"] is False
    rows = _rows(shared, client, auth, stmt_id)
    assert _seq_row(rows, 5)["alloc"] is None
    assert _seq_row(rows, 1)["alloc"] is None


def test_只读的账套不能接收初筛归属(shared, client, auth, db, admin_user,
                                     prescreen_ready, cash_subjects):
    """成员账套变成只读之后 → 初筛**不能**往它那儿归属。

    只读的账套接不住归属（人工指定时也是这么挡的）。但它账上的分录**照样是
    证据** —— 所以那一行**进待复核**（唯一像的那本账是只读的，归属落不进去），
    **不是**被静悄悄地归到别的账去，也不是当没这回事。

    曾经这里是「连候选都不问」：只读书的证据被藏起来，于是剩下的那份证据成了
    「唯一」证据，行就被自动归走了。那正是「初筛不猜错」这条主线要避免的事。

    这本账是「登记成成员之后才被降成只读的」—— 成员登记时是可写的，
    这才造得出「只读的成员账套」这个状态。
    """
    stmt_id = prescreen_ready["stmt_id"]
    # 选一本**不是**存放对账单那本账的成员账套（存放位置由后端挑，随机）。
    readonly_item = next(item for item in cash_subjects
                         if item["book"].id != prescreen_ready["storage_book_id"])
    row = _seq_row(prescreen_ready["rows"], 4)
    maker = build_voucher_factory(db, readonly_item["book"], admin_user)
    _record_cash(maker, readonly_item, row, "2026-09-14")

    # 把它降成只读。
    link = db.scalar(select(UserBook).where(
        UserBook.book_id == readonly_item["book"].id,
        UserBook.user_id == admin_user.id))
    assert link is not None
    link.role = "VIEWER"
    db.commit()

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    # **一行都没被自动归属** —— 唯一像的那本账是只读的。
    assert body["assigned"] == 0, body
    # 那一行**进待复核**，证据摆出来（只读那本 + 凭证号）。
    assert body["review"] == 1, body
    review = next(item for item in body["review_rows"] if item["row_id"] == row["id"])
    assert [item["book_id"] for item in review["candidates"]] == [readonly_item["book"].id], review
    assert review["candidates"][0]["can_write"] is False, review
    assert "只读" in review["why"], review
    rows = _rows(shared, client, auth, stmt_id)
    assert all(item["alloc"] is None for item in rows)
    assert not any(item["alloc"] and item["alloc"]["book_id"] == readonly_item["book"].id
                   for item in rows)
    # 详情里也要标出它现在是只读的（界面上就不该把它列成能归属的账套）。
    detail = _json(client.get(shared + f"/statements/{stmt_id}", headers=auth))
    readonly = next(item for item in detail["members"]
                    if item["book_id"] == readonly_item["book"].id)
    assert readonly["can_write"] is False, readonly


def test_只读书上的证据照样参与_行进待复核而不是被静悄悄归走(shared, client, auth, db, admin_user,
                                                        prescreen_ready, cash_subjects):
    """只读成员账套**不能接收归属**，但它账上的分录**照样是证据**。

    这里那笔 750 的分录有两份：一份在只读账上，一份在可写账上。

    曾经只读书被**整本跳过**（问都不问）—— 它的证据被藏起来，于是可写账那份
    成了「唯一」的强候选，那一行被**静悄悄地归到了可写账**，而它真正的来处是
    那本只读的账。那正是「初筛不猜错」这条主线要避免的事。

    现在的口径：**证据照常收，归属落不到只读账套那儿** → 这一行进**待复核**，
    两个候选都摆出来，由人定。
    """
    stmt_id = prescreen_ready["stmt_id"]
    readonly_item = next(item for item in cash_subjects
                         if item["book"].id != prescreen_ready["storage_book_id"])
    writable_item = next(item for item in cash_subjects
                         if item["book"].id != readonly_item["book"].id)
    row = _seq_row(prescreen_ready["rows"], 4)          # 750.00 / OUT / 2026-09-14
    # 两本账上各有一笔 750 的分录。
    for item in (readonly_item, writable_item):
        maker = build_voucher_factory(db, item["book"], admin_user)
        _record_cash(maker, item, row, "2026-09-14")
    # 把只读那本降成只读。
    link = db.scalar(select(UserBook).where(
        UserBook.book_id == readonly_item["book"].id,
        UserBook.user_id == admin_user.id))
    assert link is not None
    link.role = "VIEWER"
    db.commit()

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    # **不许自动归属**：两份证据都在，两个候选都摆出来让人判。
    assert body["assigned"] == 0, body
    assert body["review"] == 1, body
    review = next(item for item in body["review_rows"] if item["row_id"] == row["id"])
    assert {item["book_id"] for item in review["candidates"]} == {
        readonly_item["book"].id, writable_item["book"].id}, review
    # 只读那本**不接收归属**（人工指定时也是这么挡的），但它的证据仍然摆出来。
    readonly_candidate = next(item for item in review["candidates"]
                              if item["book_id"] == readonly_item["book"].id)
    assert readonly_candidate["can_write"] is False, review
    after = _seq_row(_rows(shared, client, auth, stmt_id), 4)
    assert after["alloc"] is None, after


# ---------------------------------------------------------------------------
# 7. 匹配月份范围（1.4.0）：「9 月的对账单去对 8 月的账」
# ---------------------------------------------------------------------------
#
# 流水日期是**银行记账日**，记账日期是**实际发生日** —— 两者差一个月是常事
# （8 月的费用 9 月初才从卡上扣，账就记在 8 月）。1.3.0 的候选池是「流水行
# 日期 ± 30 天」，跨月错位**够不着**：9 月 14 日的流水配 8 月 5 日的凭证差
# 40 天，连候选都不会有 —— 看上去就成了「账上压根没记这笔」。
#
# 1.4.0 起，用户可以**自己指定这份对账单去匹配哪几个月**。这一组用例盯的
# 是三件事：
#
# * 不指定时，老行为**一字不变**（别把 1.3.0 悄悄改了）；
# * 指定了，跨月的分录就配上了，而且**范围是排他的**（说 8 月就只扫 8 月）；
# * 余额核对取账上发生额时，也按**同一段账**（两边不对着同一段比，差额是
#   假的）。


def _set_match_months(shared, client, auth, stmt_id, months):
    return _json(client.patch(shared + f"/statements/{stmt_id}/match-months",
                              headers=auth, json={"months": months}))


def test_没指定匹配月份范围时_跨月的分录连候选都没有(shared, client, auth, db, admin_user,
                                                  prescreen_ready, cash_subjects):
    """**老行为不变**：窗口是「流水行日期 ± 30 天」，差 40 天压根不是候选。

    这一条是「别把老行为悄悄改了」的钉子 —— 1.3.0 的用户看到的必须是原来
    那个样子。
    """
    stmt_id = prescreen_ready["stmt_id"]
    row = _seq_row(prescreen_ready["rows"], 4)          # 750.00 / OUT / 2026-09-14
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, row, "2026-08-05")        # 差 40 天：记账在上个月

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 0, body
    assert body["review"] == 0, body
    assert body["unmatched"] == 5, body
    assert body["months"] == ["2026-09"], body


def test_指定匹配月份范围后_跨月的分录配上了(shared, client, auth, db, admin_user,
                                              prescreen_ready, cash_subjects):
    """说「这份 9 月的对账单去对 8 月的账」→ 8 月记的那笔就配上了。

    **为什么这行能自动归属**：用户已经**明确说了**这份对账单对应哪几个月 ——
    跨月这件事本来就是他定的（宿主那把尺子的 7 天窗口是给「同月」这件事
    定的，它够不着「跨月」，不是它判「不是同一笔」）。证据还是账本身：
    同额、同向、只有一本账像。

    **但跨月的行要报个数**：同额同向的候选在 ±60 天有 4 条（宿主自己量过），
    多看一眼比事后发现错账便宜。
    """
    stmt_id = prescreen_ready["stmt_id"]
    row = _seq_row(prescreen_ready["rows"], 4)          # 750.00 / OUT / 2026-09-14
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, row, "2026-08-05")        # 差 40 天：记账在上个月

    body = _set_match_months(shared, client, auth, stmt_id, ["2026-08"])
    assert body["match_months"] == ["2026-08"], body
    assert body["match_months_effective"] == ["2026-08"], body
    assert body["statement_months"] == ["2026-09"], body

    screen = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert screen["assigned"] == 1, screen
    assert screen["review"] == 0, screen
    assert screen["unmatched"] == 4, screen
    assert screen["months"] == ["2026-08"], screen
    # **跨月对上的行要报个数出来**。
    assert screen["cross_month"] == 1, screen

    rows = _rows(shared, client, auth, stmt_id)
    hit = _seq_row(rows, 4)
    assert hit["alloc"] is not None
    assert hit["alloc"]["book_id"] == item["book"].id
    assert hit["alloc"]["status"] == "PRESCREENED"
    # 归属依据里带着证据（哪张凭证、差几天）。
    assert "初筛" in hit["alloc"]["reason"]


def test_匹配月份范围是排他的_声明之外的月份不参与(shared, client, auth, db, admin_user,
                                                 prescreen_ready, cash_subjects):
    """说「去匹配 8 月」就是**只**匹配 8 月 —— 9 月账上那笔不该来抢同一行。

    不排他的话，8 月与 9 月的同额分录会互相抢同一行流水，结论就变成「两本
    账都像」—— 而用户明明已经指了对手方。
    """
    stmt_id = prescreen_ready["stmt_id"]
    row = _seq_row(prescreen_ready["rows"], 4)          # 750.00 / OUT / 2026-09-14
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    _record_cash(maker, item, row, "2026-09-20")        # 同月，但不在声明的范围里
    _set_match_months(shared, client, auth, stmt_id, ["2026-08"])

    body = _json(client.post(shared + f"/statements/{stmt_id}/prescreen", headers=auth))
    assert body["assigned"] == 0, body
    assert body["review"] == 0, body
    assert body["unmatched"] == 5, body


def test_匹配月份范围可以改回默认(shared, client, auth, prescreen_ready):
    """声明是**加法**，不是必填项 —— 清空就回到「跟着对账单自己的月份走」。"""
    stmt_id = prescreen_ready["stmt_id"]
    _set_match_months(shared, client, auth, stmt_id, ["2026-08"])
    body = _set_match_months(shared, client, auth, stmt_id, [])
    assert body["match_months"] == [], body
    assert body["match_months_effective"] == ["2026-09"], body
    assert body["match_months_customized"] is False, body

    detail = _json(client.get(shared + f"/statements/{stmt_id}", headers=auth))
    assert detail["match_months"] == [], detail
    assert detail["match_months_effective"] == ["2026-09"], detail
    assert detail["statement_months"] == ["2026-09"], detail
    assert detail["match_months_customized"] is False, detail


def test_月份写错要当场说清(shared, client, auth, prescreen_ready):
    """月份认不出来要**当场**说 —— 存坏了的月份会让初筛一根候选都找不到，
    而用户会以为「账上真没记」。"""
    stmt_id = prescreen_ready["stmt_id"]
    response = client.patch(shared + f"/statements/{stmt_id}/match-months", headers=auth,
                            json={"months": ["去年"]})
    assert response.status_code == 422, response.text
    assert "月份" in response.json()["detail"], response.text


def test_余额核对按声明的月份取账上的发生额(shared, client, auth, db, admin_user,
                                            loaded, cash_subjects):
    """9 月的对账单去对 8 月的账 → 账上取的是**8 月**的发生额。

    **两边必须对着同一段账**：账上取 9 月、流水取 9 月的对账单，差额里混着
    的就是「错位」本身，而不是「少记」。
    """
    stmt_id = loaded["stmt_id"]
    card_id = loaded["card_id"]
    _assign_all(shared, client, auth, stmt_id, cash_subjects[0]["book"].id)
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    amount = Decimal("50000000.00")
    maker("2026-08-15", dr=[(first["cash"].code, amount, "记卡上的收款")],
          cr=[(first["counter"].code, amount, "记卡上的收款")])

    body = _json(client.get(shared + f"/cards/{card_id}/balance", headers=auth,
                            params={"stmt_id": stmt_id}))
    assert body["months"] == ["2026-09"], body
    row = next(item for item in body["books"] if item["book_id"] == first["book"].id)
    assert _dec(row["book_debit"]) == 0, row          # 默认取 9 月 → 8 月那笔不在里头

    _set_match_months(shared, client, auth, stmt_id, ["2026-08"])
    body = _json(client.get(shared + f"/cards/{card_id}/balance", headers=auth,
                            params={"stmt_id": stmt_id}))
    assert body["months"] == ["2026-08"], body
    row = next(item for item in body["books"] if item["book_id"] == first["book"].id)
    assert _dec(row["book_debit"]) == amount, row     # 取 8 月 → 那笔收款就在里头


def test_导出账面明细账(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """导出**账上那一本**明细账，但**只导逐笔**、**只导这九列** ——
    账套、期间、日期、凭证号、摘要、借方、贷方、方向、余额。

    期初、本月合计、累计那些**汇总行不导** —— 混在逐笔里，核账的人分不清
    哪一行是「真的一笔」，汇总行的借方加起来还会跟逐笔对不上。

    取数仍走宿主那本明细账（``detail_ledger_read``），不是插件自己拼的。
    """
    import io

    import openpyxl

    stmt_id = loaded["stmt_id"]
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    amount = Decimal("50000000.00")
    maker("2026-09-15", dr=[(first["cash"].code, amount, "记卡上的收款")],
          cr=[(first["counter"].code, amount, "记卡上的收款")])

    export = _json(client.get(shared + f"/cards/{loaded['card_id']}/ledger-export",
                              headers=auth, params={"stmt_id": stmt_id}))
    assert export["filename"].endswith(".xlsx"), export["filename"]
    workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["content_base64"])))
    sheet = workbook.active
    titles = [cell.value for cell in sheet[1]]
    # **就这九列**，一列不多一列不少；余额在 I 列。
    assert titles == ["账套", "期间", "日期", "凭证号", "摘要", "借方", "贷方",
                      "方向", "余额"], titles
    assert titles.index("余额") + 1 == 9, titles

    book_col = titles.index("账套") + 1
    period_col = titles.index("期间") + 1
    date_col = titles.index("日期") + 1
    voucher_col = titles.index("凭证号") + 1
    summary_col = titles.index("摘要") + 1
    debit_col = titles.index("借方") + 1
    credit_col = titles.index("贷方") + 1

    # **只有那一笔逐笔**：另外两本账这段时间没有分录，导出里不该出现它们
    # 的期初 / 本月合计 / 累计行。
    assert sheet.max_row == 2, sheet.max_row
    summaries = [sheet.cell(row=r, column=summary_col).value
                 for r in range(2, sheet.max_row + 1)]
    for marker in ("期初余额", "本月合计", "累　　计", "本年累计"):
        assert marker not in summaries, summaries

    # 那笔 50 万的收款在表里，借方 50 万。
    assert sheet.cell(row=2, column=book_col).value == first["book"].name
    assert sheet.cell(row=2, column=period_col).value == "2026-09"
    assert sheet.cell(row=2, column=date_col).value == "2026-09-15"
    assert str(sheet.cell(row=2, column=voucher_col).value or "") != ""
    assert "收款" in str(sheet.cell(row=2, column=summary_col).value)
    assert sheet.cell(row=2, column=debit_col).value == float(amount)
    # 这一笔是收款：借方 50 万，贷方空着（对方科目的分录不在这个科目上）。
    assert sheet.cell(row=2, column=credit_col).value in (None, 0)


def test_导出账面明细账按时间排_余额是整张卡的(shared, client, auth, db, admin_user,
                                              cash_subjects):
    """**行按日期排、同一天再按账套；余额是整张卡的滚动余额**（2026-11-08 用户定口径）。

    以前外层循环按账套，导出来一本账一段、日期跳着走；余额列要的是
    「几本账合起来这张卡还剩多少」，不是某一本账上那个科目的余额 ——
    所以同一天的下一本账接着上一本账滚，而不是各滚各的。
    """
    import io

    import openpyxl

    card_id = _card_with_members(shared, client, auth, cash_subjects)
    first, second = cash_subjects[0], cash_subjects[1]
    first_maker = build_voucher_factory(db, first["book"], admin_user)
    second_maker = build_voucher_factory(db, second["book"], admin_user)
    first_maker("2026-09-15", dr=[(first["cash"].code, Decimal("1000.00"), "第一本十五号")],
                cr=[(first["counter"].code, Decimal("1000.00"), "第一本十五号")])
    second_maker("2026-09-15", dr=[(second["cash"].code, Decimal("500.00"), "第二本十五号")],
                 cr=[(second["counter"].code, Decimal("500.00"), "第二本十五号")])
    first_maker("2026-09-20", dr=[(first["counter"].code, Decimal("200.00"), "第一本二十号")],
                cr=[(first["cash"].code, Decimal("200.00"), "第一本二十号")])

    # 同一天里哪本账在前，跟用户账套列表的次序一致 —— 不从测试里另猜一个次序。
    catalog = _json(client.get(shared + "/catalog", headers=auth))
    order = [book["id"] for book in catalog["books"]]
    first_book, second_book = (first, second) if order.index(first["book"].id) < order.index(second["book"].id) \
        else (second, first)
    first_amount = 1000.0 if first_book is first else 500.0

    export = _json(client.get(shared + f"/cards/{card_id}/ledger-export",
                              headers=auth, params={"months": "2026-09"}))
    workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["content_base64"])))
    sheet = workbook.active
    columns = {cell.value: index + 1 for index, cell in enumerate(sheet[1])}
    rows = [{title: sheet.cell(row=row, column=column).value for title, column in columns.items()}
            for row in range(2, sheet.max_row + 1)]

    # **时间优先**：十五号两笔在前，二十号那笔在后。
    assert [row["日期"] for row in rows] == ["2026-09-15", "2026-09-15", "2026-09-20"], rows
    # **同一天再按账套**（用户账套列表的次序）。
    assert [row["账套"] for row in rows[:2]] == [first_book["book"].name,
                                                 second_book["book"].name], rows
    # **余额是整张卡的**：第二笔接着第一笔滚（500 那一笔的余额是 1500，
    # 不是它自己那本账的 500），二十号的支出再减 200。
    assert [row["余额"] for row in rows] == [first_amount, 1500.0, 1300.0], rows
    assert [row["方向"] for row in rows] == ["借", "借", "借"], rows


def test_导出账面明细账_后启用的账套期初不提前算(shared, client, auth, db, admin_user,
                                                cash_subjects):
    """九月才启用的账套，它的期初**不能算进八月那几行**的卡级余额。

    共享卡横跨的几本账可以先后启用：先启用那本八月的余额里没有后来者的
    期初 —— 账套期初是**范围接入**，不是收入（与工作台 ``BOOK_OPENING``
    桥同一个口径）。
    """
    import io

    import openpyxl

    from app.accounting.periods import create_periods
    from app.accounting.years import ensure_book_year
    from app.models.book import Period, PeriodOpening
    from app.seed.chart_of_accounts import install_chart

    # 九月才启用的账：期初 200，九月再记一笔 300。
    book = Book(company_name="共享卡公司后启用", name="九月启用账套",
                start_year=2026, start_month=9)
    db.add(book)
    db.flush()
    create_periods(db, book)
    install_chart(db, book.id)
    by = ensure_book_year(db, book, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
    cash = _leaf(db, book, "1002", "100203", "银行存款-基本户")
    counter = _leaf(db, book, "2202", "224101", "其他应付款-往来款")
    september = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == 2026, Period.month == 9))
    db.add(PeriodOpening(book_id=book.id, period_id=september.id,
                         subject_id=cash.id, amount=Decimal("200.00")))
    db.commit()

    first = cash_subjects[0]
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "后启用卡"}))["card"]["id"]
    for book_id, code in ((first["book"].id, first["cash"].code), (book.id, cash.code)):
        _json(client.post(shared + f"/cards/{card_id}/members", headers=auth,
                          json={"book_id": book_id, "subject_code": code}))
    maker = build_voucher_factory(db, first["book"], admin_user)
    maker("2026-08-15", dr=[(first["cash"].code, Decimal("1000.00"), "八月收款")],
          cr=[(first["counter"].code, Decimal("1000.00"), "八月收款")])
    maker("2026-09-15", dr=[(first["cash"].code, Decimal("500.00"), "九月收款")],
          cr=[(first["counter"].code, Decimal("500.00"), "九月收款")])
    late_maker = build_voucher_factory(db, book, admin_user)
    late_maker("2026-09-16", dr=[(cash.code, Decimal("300.00"), "九月十六")],
               cr=[(counter.code, Decimal("300.00"), "九月十六")])

    export = _json(client.get(shared + f"/cards/{card_id}/ledger-export",
                              headers=auth, params={"months": "2026-08,2026-09"}))
    workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["content_base64"])))
    sheet = workbook.active
    columns = {cell.value: index + 1 for index, cell in enumerate(sheet[1])}
    rows = [{title: sheet.cell(row=row, column=column).value for title, column in columns.items()}
            for row in range(2, sheet.max_row + 1)]
    assert [row["日期"] for row in rows] == ["2026-08-15", "2026-09-15", "2026-09-16"], rows
    # 八月：只有先启用那本的 1000（后启用账套的 200 期初还没到）。
    # 九月：1000 + 500 + 200 期初接入 = 1700；九月十六那笔再 +300。
    assert [row["余额"] for row in rows] == [1000.0, 1700.0, 2000.0], rows


def test_导出账面明细账按声明的月份(shared, client, auth, db, admin_user,
                                     loaded, cash_subjects):
    """导出的月份跟着**声明的匹配月份范围**走 —— 9 月的对账单去对 8 月的账，
    导出来的就是 8 月那本账的**逐笔**。"""
    import io

    import openpyxl

    stmt_id = loaded["stmt_id"]
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    amount = Decimal("50000000.00")
    maker("2026-08-15", dr=[(first["cash"].code, amount, "记卡上的收款")],
          cr=[(first["counter"].code, amount, "记卡上的收款")])
    _set_match_months(shared, client, auth, stmt_id, ["2026-08"])

    export = _json(client.get(shared + f"/cards/{loaded['card_id']}/ledger-export",
                              headers=auth, params={"stmt_id": stmt_id}))
    workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["content_base64"])))
    sheet = workbook.active
    titles = [cell.value for cell in sheet[1]]
    assert titles == ["账套", "期间", "日期", "凭证号", "摘要", "借方", "贷方",
                      "方向", "余额"], titles
    period_col = titles.index("期间") + 1
    debit_col = titles.index("借方") + 1
    periods = {sheet.cell(row=r, column=period_col).value
               for r in range(2, sheet.max_row + 1)}
    assert periods == {"2026-08"}, periods
    values = [sheet.cell(row=r, column=debit_col).value for r in range(2, sheet.max_row + 1)]
    assert float(amount) in values, values


def test_导出账面明细账按指定期间(shared, client, auth, db, admin_user,
                                  loaded, cash_subjects):
    """**界面上选的期间**说了算（``months=2026-08``）—— 弹窗里选完导出的就是那几个月。

    不传 ``months`` 时还是那个默认口径（最新一份对账单覆盖的月份）；
    传了就以传的为准 —— 这正是弹窗那个下拉要用的那条路。
    """
    import io

    import openpyxl

    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    august = Decimal("50000000.00")
    september = Decimal("70000000.00")
    maker("2026-08-15", dr=[(first["cash"].code, august, "记八月的收款")],
          cr=[(first["counter"].code, august, "记八月的收款")])
    maker("2026-09-15", dr=[(first["cash"].code, september, "记九月的收款")],
          cr=[(first["counter"].code, september, "记九月的收款")])

    def periods(params):
        export = _json(client.get(shared + f"/cards/{loaded['card_id']}/ledger-export",
                                  headers=auth, params=params))
        workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["content_base64"])))
        sheet = workbook.active
        column = [cell.value for cell in sheet[1]].index("期间") + 1
        return {sheet.cell(row=row, column=column).value
                for row in range(2, sheet.max_row + 1)}

    assert periods({"months": "2026-08"}) == {"2026-08"}
    assert periods({"months": "2026-09"}) == {"2026-09"}
    # 不指定期间 = 原来那个默认口径（这份对账单覆盖 2026-09）。
    assert periods({}) == {"2026-09"}


def test_没有对账单的卡也能导出账面明细账(shared, client, auth, db, admin_user,
                                          cash_subjects):
    """**没有上传过对账单**，也能按期间导出账面明细账。

    账面明细账取的是**账上那一本**，与银行原件无关 —— 原来月份只能从对账单上
    取，于是「把某几本账的某几个科目连起来形成账面明细账」这件事被卡在上传
    对账单那一步。月份现在来自**各成员账套自己的会计期间**。
    """
    import io

    import openpyxl

    card_id = _card_with_members(shared, client, auth, cash_subjects)
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    amount = Decimal("50000000.00")
    maker("2026-09-15", dr=[(first["cash"].code, amount, "记卡上的收款")],
          cr=[(first["counter"].code, amount, "记卡上的收款")])

    # 卡片详情给出的可导出月份来自**账套自己的期间表**，没有对账单也有。
    detail = _json(client.get(shared + f"/cards/{card_id}", headers=auth))
    assert detail["statements"] == [], detail["statements"]
    assert "2026-09" in detail["ledger_months"], detail["ledger_months"]

    export = _json(client.get(shared + f"/cards/{card_id}/ledger-export",
                              headers=auth, params={"months": "2026-09"}))
    workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["content_base64"])))
    sheet = workbook.active
    titles = [cell.value for cell in sheet[1]]
    assert titles == ["账套", "期间", "日期", "凭证号", "摘要", "借方", "贷方",
                      "方向", "余额"], titles
    columns = {title: index + 1 for index, title in enumerate(titles)}
    # 只有那一笔逐笔：另外两本账这段时间没有分录。
    assert sheet.max_row == 2, sheet.max_row
    assert sheet.cell(row=2, column=columns["期间"]).value == "2026-09"
    assert sheet.cell(row=2, column=columns["借方"]).value == float(amount)


def test_没有对账单也没定月份时要说清怎么走(shared, client, auth, cash_subjects):
    """既没有对账单、也没有指定期间 —— 说清「选一个期间区间」，而不是让人
    以为必须去上传对账单。"""
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    missing = client.get(shared + f"/cards/{card_id}/ledger-export", headers=auth)
    assert missing.status_code == 422, missing.text
    detail = missing.json()["detail"]
    assert "期间" in detail, detail
    assert "上传" not in detail, detail


def test_没有成员账套时导不出账面明细账(shared, client, auth):
    """一张卡什么都没登记 —— 说清先去登记账套与科目。"""
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "空卡"}))["card"]["id"]
    missing = client.get(shared + f"/cards/{card_id}/ledger-export", headers=auth,
                         params={"months": "2026-09"})
    assert missing.status_code == 422, missing.text
    assert "成员账套" in missing.json()["detail"], missing.text


def test_没有对账单的卡也能读账面资金线(shared, client, auth, db, admin_user,
                                     cash_subjects):
    """**没有上传过对账单**，账面那条线也读得到 —— 这正是 MCP 读的那条。

    账面侧取的是**账上那一本**。原来这条线挂在工作台模型上，而工作台没有
    银行流水就整片算不出来，于是 AI 那条路同样被挡在「上传对账单」之前。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    # 先在 8 月记一笔：九月那笔的余额得是**从期初滚下来的**，不是回显本笔金额。
    august = Decimal("30000000.00")
    maker("2026-08-15", dr=[(first["cash"].code, august, "记八月的收款")],
          cr=[(first["counter"].code, august, "记八月的收款")])
    amount = Decimal("50000000.00")
    maker("2026-09-15", dr=[(first["cash"].code, amount, "记卡上的收款")],
          cr=[(first["counter"].code, amount, "记卡上的收款")])

    line = _json(client.get(shared + f"/cards/{card_id}/ledger-line", headers=auth))
    assert line["total"] == 2, line
    # **期间来自账套自己的会计期间**，不是银行流水的月份（这张卡没有银行流水）。
    assert [p["month"] for p in line["periods"]] == [f"2026-{m:02d}" for m in range(1, 13)], line["periods"]
    row = next(item for item in line["rows"] if item["period"] == "2026-09")
    assert row["summary"] == "记卡上的收款", row
    assert row["direction"] == "DEBIT", row
    assert row["amount"] == "50000000.00", row
    assert row["book_balance"] == "80000000.00", row
    assert line["summary"]["entry_count"] == 2, line["summary"]
    # 银行侧是空的 —— 得说清「没有可对的对象」，不能让 AI 以为核对过了。
    assert line["bank_available"] is False, line


def test_没有成员账套时读不出账面资金线(shared, client, auth):
    """一张卡什么都没登记 —— 说清先去登记账套与科目，别只回一句 422。"""
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": "空卡"}))["card"]["id"]
    missing = client.get(shared + f"/cards/{card_id}/ledger-line", headers=auth)
    assert missing.status_code == 422, missing.text
    assert "成员账套" in missing.json()["detail"], missing.text


def test_没有对账单的卡也能只读其中一本账(shared, client, auth, db, admin_user,
                                    cash_subjects):
    """``book_id`` 限一本账时也读得到 —— 而且结论**只说这一本**。

    别的账套缺锚点是**合计**口径的事，不该混进「只看这一本」的判断里。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    amount = Decimal("50000000.00")
    maker("2026-09-15", dr=[(first["cash"].code, amount, "记卡上的收款")],
          cr=[(first["counter"].code, amount, "记卡上的收款")])

    line = _json(client.get(shared + f"/cards/{card_id}/ledger-line", headers=auth,
                             params={"book_id": first["book"].id}))
    assert line["total"] == 1, line
    assert line["rows"][0]["book_id"] == first["book"].id, line["rows"][0]
    assert line["summary"]["chain_ok"] is True, line["summary"]


def test_只读一本账时指到非成员账套要说清楚(shared, client, auth, cash_subjects,
                                          outsider_book):
    """``book_id`` 指的不是成员账套 —— 直说，别回「先去登记账套与科目」。

    那句是给「一张卡什么都没登记」的；指错了账套时它会把查错方向带偏。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    response = client.get(shared + f"/cards/{card_id}/ledger-line", headers=auth,
                          params={"book_id": outsider_book.id})
    assert response.status_code == 422, response.text
    assert "不是这张卡的成员账套" in response.json()["detail"], response.text


def test_有对账单时账面资金线照旧且银行侧算数(shared, client, auth, db, admin_user,
                                     loaded, cash_subjects):
    """**有对账单**时这条线照旧 —— 这次只是给它加了一条「没有对账单」的路。

    ``bank_available`` 得是真的：这时银行侧有流水，AI 才不会以为「没对过」。
    """
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    amount = Decimal("50000000.00")
    maker("2026-09-15", dr=[(first["cash"].code, amount, "记卡上的收款")],
          cr=[(first["counter"].code, amount, "记卡上的收款")])

    line = _json(client.get(shared + f"/cards/{loaded['card_id']}/ledger-line",
                             headers=auth))
    assert line["total"] == 1, line
    # **有对账单时期间来自银行流水**（含首月前一个月），不是账套的全年期间。
    assert [p["month"] for p in line["periods"]] == ["2026-08", "2026-09"], line["periods"]
    assert line["rows"][0]["period"] == "2026-09", line["rows"][0]
    assert line["rows"][0]["amount"] == "50000000.00", line["rows"][0]
    assert line["rows"][0]["book_balance"] == "50000000.00", line["rows"][0]
    assert line["summary"]["entry_count"] == 1, line["summary"]
    # 银行侧有流水 —— 这个标志必须是真的。
    assert line["bank_available"] is True, line


def test_导出流水明细按指定期间包含整卡连续资金线(shared, client, auth, loaded):
    """「导出流水明细」是卡级连续银行线，不是单份对账单的原始行。

    指定月份后只保留银行日期落在该月的交易；重叠来源先由资金线口径合并，
    导出件与流水对账页共用宿主资金线工作簿：收入 / 支出分列、余额列、
    标题说明与断行标红都一致。
    """
    import io

    import openpyxl

    export = _json(client.get(shared + f"/cards/{loaded['card_id']}/flow-export",
                              headers=auth, params={"months": "2026-09"}))
    assert export["filename"] == "共享卡-银行账户-20260912-20260921.xlsx", export["filename"]
    workbook = openpyxl.load_workbook(io.BytesIO(base64.b64decode(export["content_base64"])))
    assert workbook.sheetnames == ["资金流水"]
    sheet = workbook["资金流水"]
    assert sheet.cell(1, 1).value == "资金流水 - 共享卡", sheet.cell(1, 1).value
    assert "范围：20260912-20260921" in sheet.cell(2, 1).value
    assert "收入：100007401.00" in sheet.cell(2, 1).value
    assert "支出：30010530.00" in sheet.cell(2, 1).value
    titles = [cell.value for cell in sheet[3]]
    assert titles == ["序号", "日期", "时间", "收入", "支出", "余额",
                      "对方户名", "对方账号", "摘要", "用途"], titles

    columns = {title: index + 1 for index, title in enumerate(titles)}
    dates = [sheet.cell(row=row, column=columns["日期"]).value
             for row in range(4, sheet.max_row + 1)]
    # 样例一份对账单 5 行、没有重叠；工作台上的资金线也是这 5 笔。
    assert len(dates) == 5, dates
    assert all(str(value)[:7] == "2026-09" for value in dates), dates
    income = sum(sheet.cell(row=row, column=columns["收入"]).value or 0
                 for row in range(4, sheet.max_row + 1))
    expense = sum(sheet.cell(row=row, column=columns["支出"]).value or 0
                  for row in range(4, sheet.max_row + 1))
    assert income == Decimal("100007401.00"), income
    assert expense == Decimal("30010530.00"), expense
    # 每笔只落在收到或付出的一侧，另一侧留空。
    assert all((sheet.cell(row=row, column=columns["收入"]).value is None)
               != (sheet.cell(row=row, column=columns["支出"]).value is None)
               for row in range(4, sheet.max_row + 1))

    missing = client.get(shared + f"/cards/{loaded['card_id']}/flow-export",
                         headers=auth, params={"months": "2026-08"})
    assert missing.status_code == 422, missing.text
    assert "没有银行流水" in missing.json()["detail"], missing.text


def test_老宿主不认窗口参数时退回旧口径(shared, client, auth, prescreen_ready):
    """老宿主（SDK 1.3.0 及更早）的 ``entry_match`` 不认那几个关键字参数。

    插件要**接住**它、退回老口径，**并把这件事说给用户听**（初筛的返回值里
    带一句）—— 而不是让用户以为「指定了匹配月份范围，但它没生效」。

    **只接「不认识这几个参数」这一种 ``TypeError``**：别的 ``TypeError``
    是真 bug，放过去只会把问题藏起来。
    """
    from datetime import date

    from app.sharedcard import service as module

    class OldHost:
        def __init__(self):
            self.calls = []

        def entry_match(self, book_id, subject_codes, rows):
            self.calls.append((book_id, subject_codes, len(rows)))
            return {"pairs": [], "unmatched_row_ids": []}

    old = OldHost()
    matched, applied = module._entry_match(old, 7, ["100203"], [{"id": 1}],
                                           None, None, 7, 30)
    assert applied is True, "没给窗口时不走「新参数」那条路"
    assert matched == {"pairs": [], "unmatched_row_ids": []}
    assert old.calls == [(7, ["100203"], 1)]

    class NewHost(OldHost):
        def entry_match(self, book_id, subject_codes, rows, **kwargs):
            self.last_kwargs = kwargs
            self.calls.append((book_id, subject_codes, len(rows)))
            return {"pairs": [], "unmatched_row_ids": []}

    new = NewHost()
    matched, applied = module._entry_match(new, 7, ["100203"], [{"id": 1}],
                                           date(2026, 8, 1), date(2026, 8, 31), 60, 90)
    assert applied is True
    assert new.last_kwargs["date_from"] == "2026-08-01"
    assert new.last_kwargs["date_to"] == "2026-08-31"
    assert new.last_kwargs["primary_days"] == 60
    assert new.last_kwargs["review_days"] == 90

    # **老宿主**：参数不认识 → 抛 TypeError → 接住它、退回老口径，并报
    # 「没生效」。
    class AncientHost(OldHost):
        def entry_match(self, book_id, subject_codes, rows, **kwargs):
            # **老宿主**：只认老签名，碰到新关键字参数就报错。
            if kwargs:
                raise TypeError(
                    "entry_match() got an unexpected keyword argument 'date_from'")
            self.calls.append((book_id, subject_codes, len(rows)))
            return {"pairs": [], "unmatched_row_ids": []}

    ancient = AncientHost()
    matched, applied = module._entry_match(ancient, 7, ["100203"], [{"id": 1}],
                                            date(2026, 8, 1), date(2026, 8, 31), 60, 90)
    assert applied is False, "老宿主上要报「没生效」，不能让用户以为它生效了"
    assert matched == {"pairs": [], "unmatched_row_ids": []}

    # **别的 TypeError 是真 bug**：不能一起吞掉。
    class BrokenHost(OldHost):
        def entry_match(self, book_id, subject_codes, rows, **kwargs):
            raise TypeError("unsupported operand type(s) for +: 'int' and 'str'")

    with pytest.raises(TypeError):
        module._entry_match(BrokenHost(), 7, ["100203"], [{"id": 1}],
                             date(2026, 8, 1), date(2026, 8, 31), 60, 90)


# ---------------------------------------------------------------------------
# 读次数：与「对账单份数」无关
# ---------------------------------------------------------------------------

@contextmanager
def _count_table_reads(fragment: str):
    """数一数某张插件表被读了几次（只读探针，不改任何行为）。"""
    from sqlalchemy import event

    from app.core.db import engine

    reads = []

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        if fragment in statement and statement.lstrip().upper().startswith("SELECT"):
            reads.append(statement)

    try:
        yield reads
    finally:
        event.remove(engine, "before_cursor_execute", _before)


@contextmanager
def _count_table_deletes(fragment: str):
    """只统计某个表真正发出去的 DELETE 次数。"""
    from sqlalchemy import event

    from app.core.db import engine

    deletes = []

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        if fragment in statement and statement.lstrip().upper().startswith("DELETE"):
            deletes.append(statement)

    try:
        yield deletes
    finally:
        event.remove(engine, "before_cursor_execute", _before)


@contextmanager
def _count_table_updates(fragment: str):
    """只统计某个表真正发出去的 UPDATE 次数。"""
    from sqlalchemy import event

    from app.core.db import engine

    updates = []

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        if fragment in statement and statement.lstrip().upper().startswith("UPDATE"):
            updates.append(statement)

    try:
        yield updates
    finally:
        event.remove(engine, "before_cursor_execute", _before)


def test_归属表的读次数与对账单份数和账套数都无关(shared, client, auth, books3, cash_subjects):
    """**归属一次读完**，不是「每份对账单再读一遍全部账套」。

    **为什么这件事值得一条用例**：归属表是账套表 —— 一行落在它归属的那本账里，
    所以「按账套读」躲不掉。但**读几次**是可以选的：逐份对账单去读
    （每份再遍历全部账套）是 **N×M** 次。实测（生产）12 份对账单 × 12 本账
    = 144 次读，而归属表**总共只有 138 行** —— 读了一百多遍同一批数据。

    判据是**读次数与对账单份数无关**：加一份对账单，读次数**不许变**。
    （旧实现是 N×M，所以份数一加，读次数就跟着翻倍。）

    **2.1.0 起宿主支持跨账套一次读（SDK 1.5.0）**，于是读次数**恒为 1** ——
    不但与对账单份数无关，也与**账套数**无关（从前是「每本账一次」）。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    alloc_table = "sharedcard_alloc"

    # 共享卡能看到几本账 —— 从前「每本账读一次」就是那个数。
    book_count = len(_json(client.get(shared + "/catalog", headers=auth))["books"])
    assert book_count >= 2, book_count

    def upload_and_count(name: str, path: str) -> int:
        data = (FIXTURES / path).read_bytes()
        with _count_table_reads(alloc_table) as reads:
            _json(client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                              files={"files": (name, data, "application/octet-stream")}))
            reads.clear()
            _json(client.get(shared + f"/cards/{card_id}/statements", headers=auth))
            statements_reads = len(reads)
            reads.clear()
            _json(client.get(shared + "/queue", headers=auth))
            queue_reads = len(reads)
        return statements_reads, queue_reads

    one = upload_and_count(SAMPLE, SAMPLE)
    two = upload_and_count("农商9月.xlsx", "nongshang_xlsx.xlsx")

    # **份数从 1 变成 2，读次数不许变。**
    assert one[0] == two[0], (one, two)
    assert one[1] == two[1], (one, two)
    # **整个表只读一次** —— 不是「每本账一次」，更不是「每份对账单 × 每本账」。
    assert one == (1, 1), (one, book_count)


@contextmanager
def _count_subject_books():
    """数一数「读科目表」时碰到了哪几本账（只读探针，不改任何行为）。

    插件读明细账的每一步都要读那本账的科目表 —— 所以「科目表碰到了
    哪几本账」就等于「这次请求算了几本账的账面」。
    """
    from sqlalchemy import event

    from app.core.db import engine

    books = []

    @event.listens_for(engine, "before_cursor_execute")
    def _before(conn, cursor, statement, parameters, context, executemany):
        if "FROM subject" in statement and statement.lstrip().upper().startswith("SELECT"):
            books.append((parameters or {}).get("book_id_1"))

    try:
        yield books
    finally:
        event.remove(engine, "before_cursor_execute", _before)


def test_确认核对只读被选中那本账的明细账(continuous_case, client, auth, db):
    """一次核对只写**一本账** —— 其余账套的明细账不该被读一遍。

    **为什么这件事值得一条用例**：生产上七本成员账的明细账要 580 ms，
    只读被选中的那一本只要 80 ms。白读六本账，用户点一下「确认核对」
    就得多等半秒以上 —— 而且那六本的结果既写不进去、也校验不到，
    纯纯白算。

    判据：**确认核对这一次请求里，科目表只碰到被选中的那一本账**。
    """
    from app.ledger.cache import clear_all

    path, workspace, tx, entry, payload = continuous_case
    # continuous_case 前置 GET /workspace 已预热跨请求科目目录缓存；清空后再测冷探针，
    # 验证 POST /reconciliations 仅加载被选中那本账（entry['book_id']）的科目表。
    clear_all()
    with _count_subject_books() as books:
        _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    assert books, "一次科目表都没读 —— 这条用例本身失效了"
    assert set(books) == {entry['book_id']}, books


def test_确认核对把这一组原样交回页面(continuous_case, client, auth, db):
    """服务器把这一组**原样**交回页面 —— 页面靠它打补丁，不再重拉整个工作台。

    **判据是「两边一模一样」**：页面上的核对状态直接来自这份返回值。
    与工作台里的那份对不上，用户就会同时看到两个互相矛盾的界面。
    """
    path, workspace, tx, entry, payload = continuous_case
    body = _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert body['ok'] is True
    assert body['id'] == fresh['groups'][0]['id']
    assert body['group'] == fresh['groups'][0]


def test_撤销把这一组交回页面(continuous_case, client, auth, db):
    """撤销也要交回这一组 —— 页面据此把它从「生效中」挪进「已撤销」。"""
    path, workspace, tx, entry, payload = continuous_case
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    revoked = _json(client.delete(path + '/reconciliations/' + str(group['id']), headers=auth))
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert revoked['group']['id'] == group['id']
    assert revoked['group']['active'] is False
    assert revoked['group'] == fresh['history'][0]


# ---------------------------------------------------------------------------
# 跨账套核对（2.2.0 起）
#
# 共享卡被多本账共用时，**一段银行到账可能同时对应两本账的凭证**：
# 门店 A 的美团结算里含着门店 B 的刷单收入，两本账各自记自己那一部分。
# 原来「一组只能归一本账」把这种配对挡在门外 —— 两侧合计明明相等，
# 却说「不能跨账套拆分」。现在只剩两条硬约束：**等额、同向**。
# ---------------------------------------------------------------------------


@pytest.fixture
def cross_book_case(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """一笔银行交易 ↔ **两本账**的两张凭证（金额 60% / 40%）。

    金额故意不相等：两笔同额会让分录标识失去唯一性，用例就测不到
    「按账套分组」这件事了。
    """
    # 挑一行**还没有归属**的流水：既有归属会把缺口指向那一本账，
    # 跨账套的组就装不进去（那不是本用例要测的东西）。
    row = next(item for item in _rows(shared, client, auth, loaded["stmt_id"])
               if not (item.get("alloc") or {}).get("book_id"))
    total = Decimal(str(row["amount"]))
    part = (total * Decimal("0.6")).quantize(Decimal("0.01"))
    rest = total - part
    assert part > 0 and rest > 0 and part != rest, (total, part, rest)
    vouchers = []
    for item, value in ((cash_subjects[0], part), (cash_subjects[1], rest)):
        maker = build_voucher_factory(db, item["book"], admin_user)
        if row["direction"] == "IN":
            vouchers.append(maker("2026-08-31",
                                  dr=[(item["cash"].code, value, "跨账套收款")],
                                  cr=[(item["counter"].code, value, "跨账套收款")]))
        else:
            assert row["direction"] == "OUT", row
            vouchers.append(maker("2026-08-31",
                                  dr=[(item["counter"].code, value, "跨账套支出")],
                                  cr=[(item["cash"].code, value, "跨账套支出")]))
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx = next(t for t in workspace['transactions'] if any(s['row_id'] == row['id'] for s in t['sources']))
    entries = [next(e for e in workspace['entries'] if e['voucher_id'] == voucher.id)
               for voucher in vouchers]
    bank_keys = ('id','card_id','tx_date','tx_time','direction','amount_cents','balance_cents')
    entry_keys = ('id','book_id','voucher_id','voucher_no','voucher_date','period','subject_code','amount_cents','direction','summary','voucher_status')
    payload = {'bank': [tx['id']], 'entries': [e['id'] for e in entries],
               'bank_snapshot': [{k: tx.get(k) for k in bank_keys}],
               'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in entries]}
    return path, workspace, tx, entries, payload


def test_跨账套等额可以确认并记下每本账的金额(cross_book_case, client, auth):
    """**两侧合计相等就成立** —— 凭证可以来自不同账套。

    判据两件事：组里 ``books`` 按金额从大到小记下每本账分到多少；
    组本身落在金额最大那本账上（表按账套分范围，这是落点不是限制）。
    """
    path, workspace, tx, entries, payload = cross_book_case
    body = _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    group = body['group']
    assert {item['book_id'] for item in group['books']} == {e['book_id'] for e in entries}
    assert [item['amount_cents'] for item in group['books']] == sorted(
        [item['amount_cents'] for item in group['books']], reverse=True)
    assert sum(item['amount_cents'] for item in group['books']) == tx['amount_cents']
    assert group['book_id'] == group['books'][0]['book_id']
    fresh = _json(client.get(path + '/workspace', headers=auth))
    active = fresh['groups'][0]
    assert active['books'] == group['books']


def _net_offset_case(cross_book_case, client, auth, db, admin_user, cash_subjects):
    """一条付款分录 + 一条反向调账分录，净额等于流水金额。"""
    path, workspace, tx, entries, payload = cross_book_case
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    value = (Decimal(tx["amount_cents"]) / 100).quantize(Decimal("0.01"))
    extra = Decimal("120.40")
    if tx["direction"] == "IN":
        main = maker("2026-08-31", dr=[(item["cash"].code, value + extra, "付款")],
                     cr=[(item["counter"].code, value + extra, "付款")])
        adj = maker("2026-08-31", dr=[(item["counter"].code, extra, "调账")],
                    cr=[(item["cash"].code, extra, "调账")])
    else:
        main = maker("2026-08-31", dr=[(item["counter"].code, value + extra, "付款")],
                     cr=[(item["cash"].code, value + extra, "付款")])
        adj = maker("2026-08-31", dr=[(item["cash"].code, extra, "调账")],
                    cr=[(item["counter"].code, extra, "调账")])
    fresh = _json(client.get(path + '/workspace', headers=auth))
    picked = [next(e for e in fresh['entries'] if e['voucher_id'] == voucher.id)
              for voucher in (main, adj)]
    keys = ('id','book_id','voucher_id','voucher_no','voucher_date','period',
            'subject_code','amount_cents','direction','summary','voucher_status')
    return path, tx, {**payload, 'entries': [e['id'] for e in picked],
                      'entry_snapshot': [{k: e.get(k) for k in keys} for e in picked]}


def test_调账分录与付款分录净额相等就能同组确认(cross_book_case, client, auth, db, admin_user, cash_subjects):
    """民宿调账与真实付款同组：298 的付款里银行只认领 177.60，剩余由调账抵。

    分录侧按**净额**算 —— 一条 +298、一条 −120.40，净额才是银行认领的那笔。
    """
    path, tx, payload = _net_offset_case(cross_book_case, client, auth, db, admin_user, cash_subjects)
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    assert group['entry_amount_cents'] == tx['amount_cents'], group
    assert group['diff_cents'] == 0, group
    assert len(group['entries']) == 2


def test_账面净额与收付方向相反不确认(cross_book_case, client, auth, db, admin_user, cash_subjects):
    """净额算出来是反方向，说明分录选反了 —— 不许确认。"""
    path, tx, payload = _net_offset_case(cross_book_case, client, auth, db, admin_user, cash_subjects)
    fresh = _json(client.get(path + '/workspace', headers=auth))
    entry = next(e for e in fresh['entries']
                 if e['voucher_id'] == payload['entry_snapshot'][1]['voucher_id'])
    payload = {**payload, 'entries': [entry['id']], 'entry_snapshot': payload['entry_snapshot'][1:]}
    response = client.post(path + '/reconciliations', headers=auth, json=payload)
    assert response.status_code == 422, response.text
    assert '净额' in response.json()['detail'], response.text


def test_金额不等的容缺对应必须写明原因(cross_book_case, client, auth):
    """**2.9.0 起允许容缺**，但差额不许悄悄留：没有原因就不确认。"""
    path, workspace, tx, entries, payload = cross_book_case
    payload = {**payload, 'entries': [entries[0]['id']], 'entry_snapshot': payload['entry_snapshot'][:1]}
    response = client.post(path + '/reconciliations', headers=auth, json=payload)
    assert response.status_code == 422, response.text
    assert '容缺原因' in response.json()['detail'], response.text


def test_容缺对应对得上的一部分也记下差额与原因(cross_book_case, client, auth):
    """提前记账时流水次月才到：先连一部分，差额与原因随组保存。"""
    path, workspace, tx, entries, payload = cross_book_case
    picked = entries[0]
    payload = {**payload, 'entries': [picked['id']],
               'entry_snapshot': payload['entry_snapshot'][:1], 'note': '美团款次月到账'}
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    assert group['amount_cents'] == tx['amount_cents']
    assert group['entry_amount_cents'] == picked['amount_cents']
    assert group['diff_cents'] == tx['amount_cents'] - picked['amount_cents']
    assert group['note'] == '美团款次月到账'
    fresh = _json(client.get(path + '/workspace', headers=auth))
    active = fresh['groups'][0]
    assert active['diff_cents'] == group['diff_cents']


def _partial_case(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """一笔**容缺组**：流水先到 9,780，账面提前记了 10,530，差额 −750。

    补差的那笔流水是第 4 行（手续费 750，归属第三本账）—— 方向与归属
    都对得上，才接得进原来那一组。
    """
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    main_row = _seq_row(rows, 1)
    top_row = _seq_row(rows, 4)
    item = next(entry for entry in cash_subjects
                if entry["book"].id == (top_row.get("alloc") or {}).get("book_id"))
    maker = build_voucher_factory(db, item["book"], admin_user)
    value = Decimal(str(main_row["amount"])) + Decimal(str(top_row["amount"]))
    voucher = maker("2026-08-31", dr=[(item["counter"].code, value, "提前记账")],
                    cr=[(item["cash"].code, value, "提前记账")])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx = next(t for t in workspace['transactions']
              if any(s['row_id'] == main_row['id'] for s in t['sources']))
    top = next(t for t in workspace['transactions']
               if any(s['row_id'] == top_row['id'] for s in t['sources']))
    entry = next(e for e in workspace['entries'] if e['voucher_id'] == voucher.id)
    bank_keys = ('id','card_id','tx_date','tx_time','direction','amount_cents','balance_cents')
    entry_keys = ('id','book_id','voucher_id','voucher_no','voucher_date','period','subject_code','amount_cents','direction','summary','voucher_status')
    payload = {'bank': [tx['id']], 'entries': [entry['id']],
               'bank_snapshot': [{k: tx.get(k) for k in bank_keys}],
               'entry_snapshot': [{k: entry.get(k) for k in entry_keys}],
               'note': '流水次月才到'}
    return path, workspace, tx, top, entry, payload


def test_容缺组可以补进后来到账的流水(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """**2.9.7 起**：补到的流水接回**原来那一组**，不撤销重建。

    撤销重建会把已经对上的那几十笔流水也打回待核对，等于白做一遍；
    补流水只动银行侧，分录、组号、原因都不变，差额随之缩小。
    """
    path, workspace, tx, top, entry, payload = _partial_case(
        shared, client, auth, db, admin_user, loaded, cash_subjects)
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    assert group['diff_cents'] == -75000, group
    body = {'group_id': group['id'], 'bank': [top['id']], 'entries': [entry['id']],
            'bank_snapshot': [{k: top.get(k) for k in
                               ('id','card_id','tx_date','tx_time','direction','amount_cents','balance_cents')}]}
    topped = _json(client.post(path + '/reconciliations', headers=auth, json=body))['group']
    assert topped['id'] == group['id'], topped
    assert topped['entries'] == group['entries'], topped
    assert topped['bank'] == [tx['id'], top['id']], topped
    assert topped['amount_cents'] == tx['amount_cents'] + top['amount_cents']
    assert topped['entry_amount_cents'] == group['entry_amount_cents']
    assert topped['diff_cents'] == 0, topped
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1, fresh['groups']
    active = fresh['groups'][0]
    assert active['diff_cents'] == 0
    assert sorted(active['bank']) == sorted([tx['id'], top['id']])


def test_同一容缺组并发补两笔流水不会丢快照(
        shared, client, auth, db, admin_user, loaded, cash_subjects, monkeypatch):
    """两个补流水请求都从旧快照出发时，不能后写的 HISTORY 覆盖先补的流水。

    占用唯一的流水有数据库唯一键兜底；但 HISTORY 是整个 JSON 快照。
    两个请求各补一笔不同流水时，两个唯一键都能落库，后写的旧快照却会
    把先补的那一笔从组里抹掉，留下“占用还在、工作台看不见”的分裂状态。
    """
    from app.models.sharedcard import SharedCardAlloc, SharedCardRow, SharedCardStmt
    from app.sharedcard import service
    from app.sharedcard.ctx import Ctx

    path, workspace, tx, top, entry, payload = _partial_case(
        shared, client, auth, db, admin_user, loaded, cash_subjects)
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    target_book_id = int(entry['book_id'])
    target = next(item for item in cash_subjects if item['book'].id == target_book_id)
    stmt = db.get(SharedCardStmt, loaded['stmt_id'])

    added_rows = []
    for seq, amount in ((6, Decimal('1.00')), (7, Decimal('2.00'))):
        row = SharedCardRow(
            book_id=stmt.book_id, stmt_id=stmt.id, seq=seq, tx_date=date(2026, 8, 31),
            direction='OUT', amount=amount, balance=Decimal('0.00'),
            summary='并发补流水-%d' % seq, purpose='', cp_name='并发测试',
            extra={}, problems=[])
        db.add(row)
        db.flush()
        db.add(SharedCardAlloc(
            book_id=target_book_id, card_id=loaded['card_id'], stmt_id=stmt.id,
            row_id=row.id, seq=seq, status='ALLOCATED', reason='并发测试',
            rule_id=None, cash_subject_code=target['cash'].code,
            subject_code='', voucher_id=None, voucher_no='', error=''))
        added_rows.append(row)
    stmt.row_count += len(added_rows)
    db.commit()

    fresh = _json(client.get(path + '/workspace', headers=auth))
    by_row = {source['row_id']: item
              for item in fresh['transactions'] for source in item['sources']}
    added = [by_row[row.id] for row in added_rows]
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction',
                 'amount_cents', 'balance_cents')
    payloads = [{
        'group_id': group['id'], 'bank': [item['id']],
        'bank_snapshot': [{key: item.get(key) for key in bank_keys}],
    } for item in added]

    original = service._live_workspace
    count_lock = threading.Lock()
    reads = [0]
    first_reading = threading.Event()
    second_reading = threading.Event()
    release = threading.Event()

    def hooked_live_workspace(*args, **kwargs):
        with count_lock:
            reads[0] += 1
            number = reads[0]
        if number == 1:
            first_reading.set()
            if not release.wait(10):
                raise TimeoutError('第一笔补流水没有被放行')
        elif number == 2:
            second_reading.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(service, '_live_workspace', hooked_live_workspace)
    results = {}
    errors = []

    def run(key, body):
        session = SessionLocal()
        try:
            ctx = Ctx(session, admin_user, autocommit=False)
            results[key] = service.confirm(loaded['card_id'], body, ctx)
            ctx.commit()
        except BaseException as exc:  # noqa: BLE001 —— 把线程异常带回主线程
            errors.append(exc)
            session.rollback()
        finally:
            session.close()

    first = threading.Thread(target=run, args=('甲', payloads[0]), daemon=True)
    second = threading.Thread(target=run, args=('乙', payloads[1]), daemon=True)
    first.start()
    assert first_reading.wait(10)
    second.start()
    overlapped = second_reading.wait(0.5)
    release.set()
    first.join(timeout=20)
    second.join(timeout=20)

    assert not first.is_alive() and not second.is_alive()
    assert not errors, errors
    assert set(results) == {'甲', '乙'}, results
    assert not overlapped, '第二个补流水请求没有等待同一张卡上的前一笔提交'

    final = _json(client.get(path + '/workspace', headers=auth))
    active = next(item for item in final['groups'] if item['id'] == group['id'])
    assert set(active['bank']) == {tx['id'], added[0]['id'], added[1]['id']}, active


def test_确认与改归属共用同一把卡锁(continuous_case, db, admin_user, loaded, monkeypatch):
    """确认刚把流水收进核对组时，并发的改归属不能再按旧视图报成功。"""
    from fastapi import HTTPException

    from app.sharedcard import service
    from app.sharedcard.ctx import Ctx

    path, workspace, tx, entry, payload = continuous_case
    card_id = int(loaded['card_id'])
    original = service._live_workspace
    count_lock = threading.Lock()
    reads = [0]
    first_reading = threading.Event()
    second_reading = threading.Event()
    release = threading.Event()

    def hooked_live_workspace(*args, **kwargs):
        with count_lock:
            reads[0] += 1
            number = reads[0]
        if number == 1:
            first_reading.set()
            if not release.wait(10):
                raise TimeoutError('确认请求没有被放行')
        elif number == 2:
            second_reading.set()
        return original(*args, **kwargs)

    monkeypatch.setattr(service, '_live_workspace', hooked_live_workspace)
    outcomes = {}

    def confirm_group():
        session = SessionLocal()
        try:
            ctx = Ctx(session, admin_user, autocommit=False)
            outcomes['confirm'] = ('ok', service.confirm(card_id, payload, ctx))
            ctx.commit()
        except BaseException as exc:  # noqa: BLE001
            session.rollback()
            outcomes['confirm'] = ('error', exc)
        finally:
            session.close()

    def change_owner():
        session = SessionLocal()
        try:
            ctx = Ctx(session, admin_user, autocommit=False)
            result = service.set_owner(
                card_id, {'tx_id': tx['id'], 'book_id': entry['book_id']}, ctx)
            outcomes['owner'] = ('ok', result)
            ctx.commit()
        except HTTPException as exc:
            session.rollback()
            outcomes['owner'] = ('http', exc.status_code)
        finally:
            session.close()

    first = threading.Thread(target=confirm_group, daemon=True)
    second = threading.Thread(target=change_owner, daemon=True)
    first.start()
    assert first_reading.wait(10)
    second.start()
    overlapped = second_reading.wait(0.5)
    release.set()
    first.join(timeout=20)
    second.join(timeout=20)

    assert not first.is_alive() and not second.is_alive()
    assert outcomes['confirm'][0] == 'ok', outcomes
    assert outcomes['owner'] == ('http', 409), outcomes
    assert not overlapped, '改归属请求没有等待同一张卡上的确认提交'


def test_补流水只能补进原来那一组(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """补流水不是新建组：分录必须属于这一组，流水也不能已经被别的组占用。"""
    path, workspace, tx, top, entry, payload = _partial_case(
        shared, client, auth, db, admin_user, loaded, cash_subjects)
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    bank_keys = ('id','card_id','tx_date','tx_time','direction','amount_cents','balance_cents')
    # 一：分录不属于这一组 —— 不许挂到别人的组上。
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    other = maker("2026-08-31", dr=[(item["cash"].code, Decimal("88.00"), "别的分录")],
                  cr=[(item["counter"].code, Decimal("88.00"), "别的分录")])
    fresh = _json(client.get(path + '/workspace', headers=auth))
    stray = next(e for e in fresh['entries'] if e['voucher_id'] == other.id)
    body = {'group_id': group['id'], 'bank': [top['id']], 'entries': [stray['id']],
            'bank_snapshot': [{k: top.get(k) for k in bank_keys}]}
    response = client.post(path + '/reconciliations', headers=auth, json=body)
    assert response.status_code == 422, response.text
    assert '不属于这个容缺组' in response.json()['detail'], response.text
    # 二：流水已经被这一组占用 —— 不许重复占用。
    body = {'group_id': group['id'], 'bank': [tx['id']], 'entries': [entry['id']],
            'bank_snapshot': [{k: tx.get(k) for k in bank_keys}]}
    response = client.post(path + '/reconciliations', headers=auth, json=body)
    assert response.status_code == 409, response.text
    assert '已被另一核对组占用' in response.json()['detail'], response.text
    # 三：补入反向流水导致净额与账面方向相反 —— 必须拒绝。
    top_item = next(c for c in cash_subjects if c["book"].id == top["owner_book_id"])
    small_voucher = build_voucher_factory(db, top_item["book"], admin_user)(
        "2026-08-31",
        dr=[(top_item["counter"].code, Decimal("1500.00"), "小额支出")],
        cr=[(top_item["cash"].code, Decimal("1500.00"), "小额支出")])
    fresh2 = _json(client.get(path + '/workspace', headers=auth))
    small_entry = next(e for e in fresh2['entries'] if e['voucher_id'] == small_voucher.id)
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')
    g2 = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [top['id']],
        'entries': [small_entry['id']],
        'bank_snapshot': [{k: top.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: small_entry.get(k) for k in entry_keys}],
        'note': '小额容缺',
    }))['group']
    income = next(t for t in fresh2['transactions']
                  if t['direction'] == 'IN' and t['owner_book_id'] is None
                  and t['ownership'] != 'CONFLICT' and not t.get('has_legacy_voucher')
                  and t['amount_cents'] > top['amount_cents'])
    body = {'group_id': g2['id'], 'bank': [income['id']], 'entries': [small_entry['id']],
            'bank_snapshot': [{k: income.get(k) for k in bank_keys}]}
    response = client.post(path + '/reconciliations', headers=auth, json=body)
    assert response.status_code == 422, response.text
    assert '方向相反' in response.json()['detail'], response.text


def test_补流水遇到组已消失时不留下半组(shared, client, auth, db, admin_user,
                                loaded, cash_subjects):
    """D-01：HISTORY 更新影响 0 行（组已被并发撤销/合并）时整笔回滚。

    分两个事务的旧写法会留下「占用行已落、快照没更新」的半组 —— 被占用的
    流水再也连不进其它组，而回执报的还是成功。这里直接拿一个不存在的组号
    触发那条分支，验占用行没留下来。
    """
    from fastapi import HTTPException

    from app.models.sharedcard import SharedCardRecon
    from app.sharedcard.ctx import Ctx
    from app.sharedcard.service import RECON_TABLE

    path, workspace, tx, top, entry, payload = _partial_case(
        shared, client, auth, db, admin_user, loaded, cash_subjects)
    _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    ctx = Ctx(db, admin_user)
    records = ctx.data.read(RECON_TABLE, across_books=True,
                            where={"card_id": loaded["card_id"]}, limit=500)
    header = next(r for r in records if r["kind"] == "GROUP")
    claim = {"id": -92001, "kind": "CLAIM", "root_id": header["id"],
             "bank_row_id": top["sources"][0]["row_id"], "entry_id": None,
             "payload": {}, "card_id": loaded["card_id"],
             "group_key": header["group_key"], "book_id": header["book_id"]}
    with pytest.raises(HTTPException) as caught:
        ctx.data.top_up_recon_group(
            RECON_TABLE, header_book_id=header["book_id"],
            history_book_id=header["book_id"], history_id=-1,
            claims=[claim], payload={})
    assert caught.value.status_code == 409, caught.value
    assert db.get(SharedCardRecon, -92001) is None


def test_容缺组的分录留在账面待核对里():
    """**容缺只把流水标记成已对上**（2026-11-15，用户主张）。

    账面还差一笔流水的分录没对上，它必须继续留在「账面待核对」里 ——
    等补差的流水到了，还要接回原来那一组；从列表里消失就再也接不上了。
    """
    source = _template_source()
    available = _js_func(source, 'availableEntries')
    assert 'partialGroup(entryGroup(e.id))' in available, available
    assert '!entryGroup(e.id)' in available, available
    # 待核对的行上要标出「还差多少」，不然用户不知道该补哪一笔。
    assert 'partialTag' in _js_func(source, 'ledgerTable')
    assert '容缺' in _js_func(source, 'partialTag')
    # 判定里要能走「补进容缺组」这条路。
    verdict = _js_func(source, 'verdict')
    assert 'topup' in verdict, verdict
    assert '容缺组' in verdict, verdict
    # 刷新后容缺组的分录留在选择里，补到的流水接着它确认。
    build = (REPO / "tools" / "build_sharedcard_plugin.py").read_text(encoding="utf-8")
    assert 'partialGroup(held)' in build, build


def _offset_entries(shared, client, auth, db, admin_user, loaded, cash_subjects):
    row = _seq_row(_rows(shared, client, auth, loaded["stmt_id"]), 4)
    item = next((item for item in cash_subjects
                 if item['book'].id == (row.get('alloc') or {}).get('book_id')), cash_subjects[0])
    maker = build_voucher_factory(db, item["book"], admin_user)
    debit = maker("2026-09-10", dr=[(item["cash"].code, Decimal("100"), "互抵借方")],
                  cr=[(item["counter"].code, Decimal("100"), "互抵借方")])
    credit = maker("2026-09-11", dr=[(item["counter"].code, Decimal("100"), "互抵贷方")],
                   cr=[(item["cash"].code, Decimal("100"), "互抵贷方")])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    entries = [next(e for e in workspace['entries'] if e['voucher_id'] == voucher.id)
               for voucher in (debit, credit)]
    keys = ('id','book_id','voucher_id','voucher_no','voucher_date','period',
            'subject_code','amount_cents','direction','summary','voucher_status')
    payload = {'bank': [], 'entries': [e['id'] for e in entries], 'bank_snapshot': [],
               'entry_snapshot': [{k: e.get(k) for k in keys} for e in entries]}
    return path, entries, payload


def test_账面互抵_不选流水也能确认(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """一借一贷本来就不经过银行：不选流水，只要借贷合计相等就能互抵。"""
    path, entries, payload = _offset_entries(shared, client, auth, db, admin_user, loaded, cash_subjects)
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    assert group['bank'] == [] and group['direction'] == 'OFFSET'
    assert group['amount_cents'] == 0
    assert group['entry_amount_cents'] == 20000
    assert group['diff_cents'] == 0
    assert group['note'].startswith('账面互抵')
    active = _json(client.get(path + '/workspace', headers=auth))['groups'][0]


def test_账面互抵借贷不等不确认(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """不选流水且借贷不等时，未写容缺原因必须拒绝（既不是平账互抵，也未说明容缺原因）。"""
    path, entries, payload = _offset_entries(shared, client, auth, db, admin_user, loaded, cash_subjects)
    payload = {**payload, 'entries': [entries[0]['id']],
               'entry_snapshot': payload['entry_snapshot'][:1]}
    response = client.post(path + '/reconciliations', headers=auth, json=payload)
    assert response.status_code == 422, response.text
    assert '账面互抵要求' in response.json()['detail'], response.text
    assert '容缺原因' in response.json()['detail'], response.text


def test_无银行流水的账面侧容缺核对可建组并后续补流水抵平(
        shared, client, auth, db, admin_user, loaded, cash_subjects):
    """不选银行流水时，把一批净额非零的凭证写明原因先建到同一容缺组，后续再补流水抵平。"""
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    row1 = _seq_row(rows, 1)  # OUT 9,780（未归属）
    row4 = _seq_row(rows, 4)  # OUT 750（归属第 3 本账）
    row5 = _seq_row(rows, 5)  # IN 7,401（未归属）
    amt1 = Decimal(str(row1["amount"]))
    amt4 = Decimal(str(row4["amount"]))
    item_a = next(c for c in cash_subjects if c["book"].id == (row4.get("alloc") or {}).get("book_id"))
    item_b = next(c for c in cash_subjects if c["book"].id != item_a["book"].id)
    v_a = build_voucher_factory(db, item_a["book"], admin_user)(
        "2026-08-31",
        dr=[(item_a["counter"].code, amt1, "无流水容缺A")],
        cr=[(item_a["cash"].code, amt1, "无流水容缺A")])
    v_b = build_voucher_factory(db, item_b["book"], admin_user)(
        "2026-08-31",
        dr=[(item_b["counter"].code, amt4, "无流水容缺B")],
        cr=[(item_b["cash"].code, amt4, "无流水容缺B")])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    e_a = next(e for e in workspace['entries'] if e['voucher_id'] == v_a.id)
    e_b = next(e for e in workspace['entries'] if e['voucher_id'] == v_b.id)
    tx1 = next(t for t in workspace['transactions']
               if any(s['row_id'] == row1['id'] for s in t['sources']))
    tx4 = next(t for t in workspace['transactions']
               if any(s['row_id'] == row4['id'] for s in t['sources']))
    tx5 = next(t for t in workspace['transactions']
               if any(s['row_id'] == row5['id'] for s in t['sources']))
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')
    total_cents = int((amt1 + amt4) * 100)

    # 1. 不选流水，把跨账套两张贷方凭证先归入同一个容缺核对组
    created = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [],
        'entries': [e_a['id'], e_b['id']],
        'bank_snapshot': [],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in (e_a, e_b)],
        'note': '银行流水尚未到账，先把两笔凭证归入同组',
    }))['group']
    assert created['bank'] == []
    assert set(created['entries']) == {e_a['id'], e_b['id']}
    assert created['direction'] == 'OUT'
    assert created['amount_cents'] == 0
    assert created['entry_amount_cents'] == total_cents
    assert created['diff_cents'] == -total_cents
    assert created['note'] == '银行流水尚未到账，先把两笔凭证归入同组'

    # voucher-links 不应把它算成 offset_links（账面互抵）
    links = _json(client.get(path + '/voucher-links', headers=auth))
    assert links['counts']['links'] == 1
    assert links['counts']['offset_links'] == 0
    assert links['links'][0]['bank'] == []
    assert links['links'][0]['difference'] == f'-{amt1 + amt4:.2f}'

    # 2. 补入反向流水（收入 IN）必须拒绝
    bad_topup = client.post(path + '/reconciliations', headers=auth, json={
        'group_id': created['id'],
        'bank': [tx5['id']],
        'entries': [e_a['id'], e_b['id']],
        'bank_snapshot': [{k: tx5.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in (e_a, e_b)],
    })
    assert bad_topup.status_code == 422, bad_topup.text
    assert '方向相反' in bad_topup.json()['detail'], bad_topup.text

    # 3. 先部分补入 tx1（OUT 9,780），差额缩小到 -750
    part = _json(client.post(path + '/reconciliations', headers=auth, json={
        'group_id': created['id'],
        'bank': [tx1['id']],
        'entries': [e_a['id'], e_b['id']],
        'bank_snapshot': [{k: tx1.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in (e_a, e_b)],
    }))['group']
    assert part['id'] == created['id']
    assert part['bank'] == [tx1['id']]
    assert part['amount_cents'] == int(amt1 * 100)
    assert part['diff_cents'] == -int(amt4 * 100)

    # 4. 再补入 tx4（OUT 750），差额归零核平
    settled = _json(client.post(path + '/reconciliations', headers=auth, json={
        'group_id': created['id'],
        'bank': [tx4['id']],
        'entries': [e_a['id'], e_b['id']],
        'bank_snapshot': [{k: tx4.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in (e_a, e_b)],
    }))['group']
    assert settled['diff_cents'] == 0
    assert set(settled['bank']) == {tx1['id'], tx4['id']}
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1


def test_未导入任何对账单的卡片也可做账面侧容缺核对(
        shared, client, auth, db, admin_user, cash_subjects):
    """一张全新的共享卡，登记成员账套但尚未导入任何银行对账单时，工作台照常给出账面分录，
    可把一批凭证建到同一个容缺核对组里，并可回查和撤销。"""
    item = cash_subjects[0]
    card = _json(client.post(shared + '/cards', headers=auth, json={
        'name': '无流水测试卡', 'bank_name': '招商银行', 'account_no': '9999',
    }))['card']
    card_id = card['id']
    _json(client.post(shared + f'/cards/{card_id}/members', headers=auth, json={
        'book_id': item['book'].id, 'subject_code': item['cash'].code,
    }))
    maker = build_voucher_factory(db, item['book'], admin_user)
    v1 = maker('2026-08-10', dr=[(item['cash'].code, Decimal('300'), '预记收款1')],
               cr=[(item['counter'].code, Decimal('300'), '预记收款1')])
    v2 = maker('2026-08-12', dr=[(item['cash'].code, Decimal('500'), '预记收款2')],
               cr=[(item['counter'].code, Decimal('500'), '预记收款2')])

    path = shared + f'/cards/{card_id}'
    ws = _json(client.get(path + '/workspace', headers=auth))
    assert ws['empty'] is False
    assert ws['transactions'] == []
    e1 = next(e for e in ws['entries'] if e['voucher_id'] == v1.id)
    e2 = next(e for e in ws['entries'] if e['voucher_id'] == v2.id)
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')

    created = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [],
        'entries': [e1['id'], e2['id']],
        'bank_snapshot': [],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in (e1, e2)],
        'note': '尚无对账单，先归组两笔收款凭证',
    }))['group']
    assert created['direction'] == 'IN'
    assert created['amount_cents'] == 0
    assert created['entry_amount_cents'] == 80000
    assert created['diff_cents'] == -80000

    links = _json(client.get(path + '/voucher-links', headers=auth))
    assert links['bank_available'] is False
    assert links['total'] == 1
    assert links['counts']['offset_links'] == 0
    assert links['links'][0]['id'] == created['id']

    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1

    _json(client.delete(path + f'/reconciliations/{created["id"]}', headers=auth))
    after_revoke = _json(client.get(path + '/voucher-links', headers=auth))
    assert after_revoke['total'] == 0


def test_多个容缺组可原子合并为更大的容缺组并继续补流水或转互抵(
        shared, client, auth, db, admin_user, loaded, cash_subjects):
    """不同容缺组（含无流水账面容缺组与带流水容缺组）可合并为更大的容缺组，
    自动沿用/覆盖原因，旧组原子归档，合并后可继续补流水抵平，反向两组合并可转账面互抵。"""
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    row1 = _seq_row(rows, 1)  # OUT 9,780（未归属）
    row4 = _seq_row(rows, 4)  # OUT 750（归属第 3 本账）
    amt1 = Decimal(str(row1["amount"]))
    amt4 = Decimal(str(row4["amount"]))
    item_a = next(c for c in cash_subjects if c["book"].id == (row4.get("alloc") or {}).get("book_id"))
    item_b = next(c for c in cash_subjects if c["book"].id != item_a["book"].id)

    # 三笔支出凭证：A1(4000) + A2(5780) = 9780，B1(750)，总计 10530 = row1 + row4
    v_a1 = build_voucher_factory(db, item_a["book"], admin_user)(
        "2026-08-31",
        dr=[(item_a["counter"].code, Decimal("4000"), "容缺组1-A1")],
        cr=[(item_a["cash"].code, Decimal("4000"), "容缺组1-A1")])
    v_a2 = build_voucher_factory(db, item_a["book"], admin_user)(
        "2026-08-31",
        dr=[(item_a["counter"].code, amt1 - Decimal("4000"), "容缺组2-A2")],
        cr=[(item_a["cash"].code, amt1 - Decimal("4000"), "容缺组2-A2")])
    v_b1 = build_voucher_factory(db, item_b["book"], admin_user)(
        "2026-08-31",
        dr=[(item_b["counter"].code, amt4, "新增凭证-B1")],
        cr=[(item_b["cash"].code, amt4, "新增凭证-B1")])

    path = shared + f'/cards/{loaded["card_id"]}'
    ws = _json(client.get(path + '/workspace', headers=auth))
    e_a1 = next(e for e in ws['entries'] if e['voucher_id'] == v_a1.id)
    e_a2 = next(e for e in ws['entries'] if e['voucher_id'] == v_a2.id)
    e_b1 = next(e for e in ws['entries'] if e['voucher_id'] == v_b1.id)
    tx1 = next(t for t in ws['transactions'] if any(s['row_id'] == row1['id'] for s in t['sources']))
    tx4 = next(t for t in ws['transactions'] if any(s['row_id'] == row4['id'] for s in t['sources']))
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')

    # 先分别建两个无流水账面容缺组 G1(4000)、G2(5780)
    g1 = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [], 'entries': [e_a1['id']], 'bank_snapshot': [],
        'entry_snapshot': [{k: e_a1.get(k) for k in entry_keys}],
        'note': '第一批暂缺流水',
    }))['group']
    g2 = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [], 'entries': [e_a2['id']], 'bank_snapshot': [],
        'entry_snapshot': [{k: e_a2.get(k) for k in entry_keys}],
        'note': '第二批暂缺流水',
    }))['group']

    # 1. 将 G1 + G2 合并为一个更大的容缺组（不传 note -> 自动拼接原组原因），同时并入 tx4(750)
    merged_res = _json(client.post(path + '/reconciliations', headers=auth, json={
        'merge_group_ids': [g1['id'], g2['id']],
        'bank': [tx4['id']],
        'entries': [e_a1['id'], e_a2['id']],
        'bank_snapshot': [{k: tx4.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in (e_a1, e_a2)],
        'note': '',
    }))
    big = merged_res['group']
    assert set(merged_res['replaced_group_ids']) == {g1['id'], g2['id']}
    assert len(merged_res['archived_groups']) == 2
    assert big['id'] not in (g1['id'], g2['id'])
    assert set(big['entries']) == {e_a1['id'], e_a2['id']}
    assert big['bank'] == [tx4['id']]
    assert big['direction'] == 'OUT'
    assert big['amount_cents'] == int(amt4 * 100)
    assert big['entry_amount_cents'] == int(amt1 * 100)
    assert big['diff_cents'] == int((amt4 - amt1) * 100)
    assert '第一批暂缺流水' in big['note'] and '第二批暂缺流水' in big['note']

    # 旧组已不在生效列表里，但历史记录仍保留
    mid_ws = _json(client.get(path + '/workspace', headers=auth))
    assert [g['id'] for g in mid_ws['groups']] == [big['id']]
    assert len(mid_ws['groups']) == 1
    assert len([h for h in mid_ws['history'] if not h['active']]) == 2

    # 2. 继续把新凭证 B1(750) + 剩余流水 tx1(9780) 并入 big，直接核平归零
    settled_res = _json(client.post(path + '/reconciliations', headers=auth, json={
        'merge_group_ids': [big['id']],
        'bank': [tx1['id']],
        'entries': [e_a1['id'], e_a2['id'], e_b1['id']],
        'bank_snapshot': [{k: tx1.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in (e_a1, e_a2, e_b1)],
        'note': '跨账套汇总核平',
    }))
    settled = settled_res['group']
    assert settled['diff_cents'] == 0
    assert set(settled['bank']) == {tx4['id'], tx1['id']}
    assert set(settled['entries']) == {e_a1['id'], e_a2['id'], e_b1['id']}
    assert len(settled['books']) == 2

    # 已核平组不能再作为容缺组参与合并
    bad_merge = client.post(path + '/reconciliations', headers=auth, json={
        'merge_group_ids': [settled['id']],
        'bank': [], 'entries': [],
    })
    assert bad_merge.status_code == 422, bad_merge.text
    assert '未核平' in bad_merge.json()['detail'], bad_merge.text

    # 3. 两个反向的无流水容缺组合并（借 200 + 贷 200）自动抵平转为账面互抵 OFFSET
    v_dr = build_voucher_factory(db, item_a["book"], admin_user)(
        "2026-08-31", dr=[(item_a["cash"].code, Decimal("200"), "借200")],
        cr=[(item_a["counter"].code, Decimal("200"), "借200")])
    v_cr = build_voucher_factory(db, item_b["book"], admin_user)(
        "2026-08-31", dr=[(item_b["counter"].code, Decimal("200"), "贷200")],
        cr=[(item_b["cash"].code, Decimal("200"), "贷200")])
    ws2 = _json(client.get(path + '/workspace', headers=auth))
    e_dr = next(e for e in ws2['entries'] if e['voucher_id'] == v_dr.id)
    e_cr = next(e for e in ws2['entries'] if e['voucher_id'] == v_cr.id)
    g_dr = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [], 'entries': [e_dr['id']], 'bank_snapshot': [],
        'entry_snapshot': [{k: e_dr.get(k) for k in entry_keys}], 'note': '借方先占位',
    }))['group']
    g_cr = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [], 'entries': [e_cr['id']], 'bank_snapshot': [],
        'entry_snapshot': [{k: e_cr.get(k) for k in entry_keys}], 'note': '贷方先占位',
    }))['group']
    offset_group = _json(client.post(path + '/reconciliations', headers=auth, json={
        'merge_group_ids': [g_dr['id'], g_cr['id']],
        'bank': [], 'entries': [],
    }))['group']
    assert offset_group['direction'] == 'OFFSET'
    assert offset_group['diff_cents'] == 0
    assert offset_group['entry_amount_cents'] == 40000


def test_收入与支出同组按净额抵平可以确认(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """复杂场景：银行收入与支出同组按净额抵平，与账面净额一致即可确认。"""
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    out_row = _seq_row(rows, 1)  # OUT 9,780（未归属）
    in_row = _seq_row(rows, 5)   # IN 7,401（未归属）
    net = Decimal(str(in_row["amount"])) - Decimal(str(out_row["amount"]))
    assert net < 0
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    voucher = maker("2026-08-31",
                    dr=[(item["counter"].code, abs(net), "净额支出")],
                    cr=[(item["cash"].code, abs(net), "净额支出")])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx_out = next(t for t in workspace['transactions']
                  if any(s['row_id'] == out_row['id'] for s in t['sources']))
    tx_in = next(t for t in workspace['transactions']
                 if any(s['row_id'] == in_row['id'] for s in t['sources']))
    entry = next(e for e in workspace['entries'] if e['voucher_id'] == voucher.id)
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')
    payload = {
        'bank': [tx_out['id'], tx_in['id']],
        'entries': [entry['id']],
        'bank_snapshot': [{k: t.get(k) for k in bank_keys} for t in (tx_out, tx_in)],
        'entry_snapshot': [{k: entry.get(k) for k in entry_keys}],
    }
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    assert group['direction'] == 'MIXED', group
    assert group['amount_cents'] == int(abs(net) * 100), group
    assert group['entry_amount_cents'] == int(abs(net) * 100), group
    assert group['diff_cents'] == 0, group
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1


def test_收支混合配比多笔双向分录并跨账套抵平(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """跨账套收支混合：银行 IN+OUT 与两本账的借方+贷方净额等额配平。"""
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    out_row = _seq_row(rows, 1)  # OUT 9,780（未归属）
    in_row = _seq_row(rows, 5)   # IN 7,401（未归属）
    item_a, item_b = cash_subjects[0], cash_subjects[1]
    v_a = build_voucher_factory(db, item_a["book"], admin_user)(
        "2026-08-31",
        dr=[(item_a["cash"].code, Decimal(str(in_row["amount"])), "收款")],
        cr=[(item_a["counter"].code, Decimal(str(in_row["amount"])), "收款")])
    v_b = build_voucher_factory(db, item_b["book"], admin_user)(
        "2026-08-31",
        dr=[(item_b["counter"].code, Decimal(str(out_row["amount"])), "付款")],
        cr=[(item_b["cash"].code, Decimal(str(out_row["amount"])), "付款")])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx_out = next(t for t in workspace['transactions']
                  if any(s['row_id'] == out_row['id'] for s in t['sources']))
    tx_in = next(t for t in workspace['transactions']
                 if any(s['row_id'] == in_row['id'] for s in t['sources']))
    entries = [next(e for e in workspace['entries'] if e['voucher_id'] == v.id) for v in (v_a, v_b)]
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')
    payload = {
        'bank': [tx_out['id'], tx_in['id']],
        'entries': [e['id'] for e in entries],
        'bank_snapshot': [{k: t.get(k) for k in bank_keys} for t in (tx_out, tx_in)],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in entries],
    }
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    assert group['direction'] == 'MIXED'
    assert group['diff_cents'] == 0
    assert {b['book_id'] for b in group['books']} == {item_a['book'].id, item_b['book'].id}


def test_银行收支等额自平不选分录也能确认(shared, client, auth, cash_subjects):
    """误扣后冲正退回等场景：银行收入与支出等额抵平，可不选分录直接核平；不等额则拒绝。"""
    card_id = _card_with_members(shared, client, auth, cash_subjects)

    def _equal_pair(sheet):
        # 保留第 1 行 OUT 9780（前余额 5847317 - 9780 = 5837537），
        # 第 2 行改为 IN 9780（余额回到 5847317），并删掉其余 3 行。
        sheet.cell(row=20, column=3).value = None
        sheet.cell(row=20, column=4).value = 9780
        sheet.cell(row=20, column=5).value = 5847317
        sheet.delete_rows(21, 3)

    uploaded = _json(client.post(
        shared + f"/cards/{card_id}/statements", headers=auth,
        files={"files": (SAMPLE, _sample_bytes(_equal_pair), "application/octet-stream")}))
    assert uploaded["rows"] == 2, uploaded
    path = shared + f'/cards/{card_id}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    txs = workspace['transactions']
    assert len(txs) == 2
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')

    # 单选一笔不选分录必须被拒
    bad = client.post(path + '/reconciliations', headers=auth, json={
        'bank': [txs[0]['id']], 'entries': [],
        'bank_snapshot': [{k: txs[0].get(k) for k in bank_keys}],
        'entry_snapshot': [],
    })
    assert bad.status_code == 422, bad.text

    # 等额 IN + OUT 自平可确认
    group = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [t['id'] for t in txs], 'entries': [],
        'bank_snapshot': [{k: t.get(k) for k in bank_keys} for t in txs],
        'entry_snapshot': [],
    }))['group']
    assert group['direction'] == 'MIXED'
    assert group['amount_cents'] == 0
    assert group['entry_amount_cents'] == 0
    assert group['diff_cents'] == 0
    assert group['note'].startswith('银行收支互抵')
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert len(fresh['groups']) == 1


def test_多付容缺组可以补入反向退款流水抵平(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """银行先多付（diff > 0）建成容缺组，后续退款（IN）到账直接补进原组抵平。"""
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    out_row = _seq_row(rows, 1)  # OUT 9,780（未归属）
    in_row = _seq_row(rows, 5)   # IN 7,401（未归属）
    net = Decimal(str(out_row["amount"])) - Decimal(str(in_row["amount"]))  # 2,379
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    voucher = maker("2026-08-31",
                    dr=[(item["counter"].code, net, "实际应承担")],
                    cr=[(item["cash"].code, net, "实际应承担")])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx_out = next(t for t in workspace['transactions']
                  if any(s['row_id'] == out_row['id'] for s in t['sources']))
    tx_in = next(t for t in workspace['transactions']
                 if any(s['row_id'] == in_row['id'] for s in t['sources']))
    entry = next(e for e in workspace['entries'] if e['voucher_id'] == voucher.id)
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')
    group = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [tx_out['id']],
        'entries': [entry['id']],
        'bank_snapshot': [{k: tx_out.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: entry.get(k) for k in entry_keys}],
        'note': '多付等退回',
    }))['group']
    assert group['direction'] == 'OUT'
    assert group['diff_cents'] == tx_in['amount_cents']

    topped = _json(client.post(path + '/reconciliations', headers=auth, json={
        'group_id': group['id'],
        'bank': [tx_in['id']],
        'entries': [entry['id']],
        'bank_snapshot': [{k: tx_in.get(k) for k in bank_keys}],
    }))['group']
    assert topped['id'] == group['id']
    assert topped['direction'] == 'MIXED'
    assert topped['amount_cents'] == entry['amount_cents']
    assert topped['diff_cents'] == 0


def test_跨账套多凭证容缺组补流水不会误报来源已变化(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """跨账套多凭证容缺组补流水时，即使请求体里的 entry_snapshot 只含单账套，
    后端也必须按全账套校验原组，不把另一账套分录误判为 stale（409）。"""
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    row1 = _seq_row(rows, 1)  # OUT 9,780（未归属）
    row4 = _seq_row(rows, 4)  # OUT 750（归属第 3 本账）
    item_a = next(c for c in cash_subjects if c["book"].id == (row4.get("alloc") or {}).get("book_id"))
    item_b = next(c for c in cash_subjects if c["book"].id != item_a["book"].id)
    v_a = build_voucher_factory(db, item_a["book"], admin_user)(
        "2026-08-31",
        dr=[(item_a["counter"].code, Decimal(str(row1["amount"])), "跨账套容缺A")],
        cr=[(item_a["cash"].code, Decimal(str(row1["amount"])), "跨账套容缺A")])
    v_b = build_voucher_factory(db, item_b["book"], admin_user)(
        "2026-08-31",
        dr=[(item_b["counter"].code, Decimal(str(row4["amount"])), "跨账套容缺B")],
        cr=[(item_b["cash"].code, Decimal(str(row4["amount"])), "跨账套容缺B")])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx1 = next(t for t in workspace['transactions']
               if any(s['row_id'] == row1['id'] for s in t['sources']))
    tx4 = next(t for t in workspace['transactions']
               if any(s['row_id'] == row4['id'] for s in t['sources']))
    e_a = next(e for e in workspace['entries'] if e['voucher_id'] == v_a.id)
    e_b = next(e for e in workspace['entries'] if e['voucher_id'] == v_b.id)
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')
    group = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [tx1['id']],
        'entries': [e_a['id'], e_b['id']],
        'bank_snapshot': [{k: tx1.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e.get(k) for k in entry_keys} for e in (e_a, e_b)],
        'note': '跨账套容缺待补',
    }))['group']
    assert group['diff_cents'] == -tx4['amount_cents']
    assert len(group['books']) == 2

    # 故意只带单账套的 entry_snapshot 发起补流水：以前 _target_book_hint 会缩小读取范围导致误报 409 stale
    topped = _json(client.post(path + '/reconciliations', headers=auth, json={
        'group_id': group['id'],
        'bank': [tx4['id']],
        'entries': [e_a['id']],
        'bank_snapshot': [{k: tx4.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e_a.get(k) for k in entry_keys}],
    }))['group']
    assert topped['id'] == group['id']
    assert topped['diff_cents'] == 0
    assert len(topped['books']) == 2
    assert sorted(topped['entries']) == sorted([e_a['id'], e_b['id']])
    assert sorted(topped['bank']) == sorted([tx1['id'], tx4['id']])


def test_收支混合净额方向相反仍然拒绝(shared, client, auth, db, admin_user, loaded, cash_subjects):
    """收支混合后净额为支出，但账面选了借方（收入），仍必须拒绝。"""
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    out_row = _seq_row(rows, 1)  # OUT 9,780
    in_row = _seq_row(rows, 5)   # IN 7,401 -> net OUT 2,379
    net = Decimal(str(out_row["amount"])) - Decimal(str(in_row["amount"]))
    item = cash_subjects[0]
    voucher = build_voucher_factory(db, item["book"], admin_user)(
        "2026-08-31",
        dr=[(item["cash"].code, net, "反方向借方")],
        cr=[(item["counter"].code, net, "反方向借方")])
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx_out = next(t for t in workspace['transactions']
                  if any(s['row_id'] == out_row['id'] for s in t['sources']))
    tx_in = next(t for t in workspace['transactions']
                 if any(s['row_id'] == in_row['id'] for s in t['sources']))
    entry = next(e for e in workspace['entries'] if e['voucher_id'] == voucher.id)
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')
    response = client.post(path + '/reconciliations', headers=auth, json={
        'bank': [tx_out['id'], tx_in['id']],
        'entries': [entry['id']],
        'bank_snapshot': [{k: t.get(k) for k in bank_keys} for t in (tx_out, tx_in)],
        'entry_snapshot': [{k: entry.get(k) for k in entry_keys}],
    })
    assert response.status_code == 422, response.text
    assert '方向相反' in response.json()['detail'], response.text


def test_跨账套组撤销后两侧都恢复(cross_book_case, client, auth):
    path, workspace, tx, entries, payload = cross_book_case
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    revoked = _json(client.delete(path + '/reconciliations/' + str(group['id']), headers=auth))
    assert revoked['group']['active'] is False
    fresh = _json(client.get(path + '/workspace', headers=auth))
    assert fresh['groups'] == []
    assert {item['book_id'] for item in fresh['history'][0]['books']} == {e['book_id'] for e in entries}


# ---------------------------------------------------------------------------
# 导出工作台当前那张表（2.3.0 起）
#
# 按钮就放在「1—8 / 2153 笔」那个笔数统计边上，导的是**当前筛选后的全部行**
# —— 分页只是看的方式，导 8 行没有用处。
#
# **页面只送 id，服务器按自己的账重算这些行**：金额、余额、核对状态一律以
# 服务器为准，客户端送来的数一个都不信。这条约束要有用例守着 ——
# 否则「导出」就成了另一条可以造假的数据通道。
# ---------------------------------------------------------------------------


def _xlsx_rows(payload):
    """把导出的 base64 读回工作簿，返回 (表头, 行)。"""
    import base64
    import io

    from openpyxl import load_workbook

    buffer = io.BytesIO(base64.b64decode(payload["content_base64"]))
    sheet = load_workbook(buffer).active
    rows = list(sheet.iter_rows(values_only=True))
    return rows[0], rows[1:]


def test_导出银行交易按页面给的id列表(cross_book_case, client, auth):
    """导出的行 = 页面点名要的那些行，顺序照旧。

    金额取服务器重算的值：页面把金额改成 0 也没用。
    """
    path, workspace, tx, entries, payload = cross_book_case
    body = _json(client.post(path + "/export-view", headers=auth,
                             json={"kind": "bank", "ids": [tx["id"]]}))
    header, rows = _xlsx_rows(body)
    assert "银行日期" in header and "金额" in header and "核对状态" in header
    assert len(rows) == 1, rows
    row = dict(zip(header, rows[0]))
    assert row["银行日期"] == tx["tx_date"]
    assert not isinstance(row["金额"], str)
    assert Decimal(str(row["金额"])) == Decimal(tx["amount_cents"]) / 100
    assert row["核对状态"] == "待核对"
    assert body["filename"].endswith(".xlsx")


def test_导出的金额以服务器为准_不采信页面送来的数(cross_book_case, client, auth):
    """页面只能给 id —— 给金额没有入口，给了也不认。"""
    path, workspace, tx, entries, payload = cross_book_case
    body = _json(client.post(path + "/export-view", headers=auth,
                             json={"kind": "bank", "ids": [tx["id"]],
                                   "amount": 1, "rows": [{"amount": 1}]}))
    header, rows = _xlsx_rows(body)
    row = dict(zip(header, rows[0]))
    assert not isinstance(row["金额"], str)
    assert Decimal(str(row["金额"])) == Decimal(tx["amount_cents"]) / 100
    assert row["金额"] != 1


def test_导出账面分录带出对应银行流水(cross_book_case, client, auth):
    """已核对的分录导出时要带出它对上的银行流水 —— 这正是对账要看的那一栏。"""
    path, workspace, tx, entries, payload = cross_book_case
    _json(client.post(path + "/reconciliations", headers=auth, json=payload))
    body = _json(client.post(path + "/export-view", headers=auth,
                             json={"kind": "entry", "ids": [e["id"] for e in entries]}))
    header, rows = _xlsx_rows(body)
    assert "账套" in header
    assert "方向" in header and "对应银行流水" in header
    assert len(rows) == len(entries)
    first = dict(zip(header, rows[0]))
    assert first["核对状态"] == "已核对"
    assert tx["tx_date"] in str(first["对应银行流水"])


def test_导出的行数照页面给的清单来(continuous_case, client, auth):
    """给两笔就导两笔；给不存在的 id 不报错，只是没有那一行。"""
    path, workspace, tx, entry, payload = continuous_case
    body = _json(client.post(path + "/export-view", headers=auth,
                             json={"kind": "bank", "ids": [tx["id"], "tx-999999"]}))
    header, rows = _xlsx_rows(body)
    assert len(rows) == 1, rows


def test_导出清单为空要报错(cross_book_case, client, auth):
    path, workspace, tx, entries, payload = cross_book_case
    response = client.post(path + "/export-view", headers=auth, json={"kind": "bank", "ids": []})
    assert response.status_code == 422, response.text


def test_导出的归属账套按跨账套组分账显示(cross_book_case, client, auth):
    """跨账套的组，归属列要**两本账都写出来**，不能只报落点那本。

    核对回答「哪些流水对上了哪些凭证」，归属回答「这笔钱算在哪本账上」。
    跨账套的组两本账都记了一份，只报一本就等于把另一本记进去的钱说没看见。
    """
    path, workspace, tx, entries, payload = cross_book_case
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    names = {book['id']: book['name'] for book in workspace['books']}
    body = _json(client.post(path + '/export-view', headers=auth,
                             json={"kind": "bank", "ids": [tx['id']]}))
    header, rows = _xlsx_rows(body)
    assert '归属账套' in header
    row = dict(zip(header, rows[0]))
    assert row['归属账套'] == ' + '.join(
        '%s %.2f' % (names[item['book_id']], item['amount_cents'] / 100)
        for item in group['books'])


def test_导出的归属账套对单账套组只写那一本(continuous_case, client, auth):
    """单账套的组（季付那一类）归属就是那一本 —— 不带金额、不带别的账。"""
    path, workspace, tx, entry, payload = continuous_case
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))['group']
    names = {book['id']: book['name'] for book in workspace['books']}
    body = _json(client.post(path + '/export-view', headers=auth,
                             json={"kind": "bank", "ids": [tx['id']]}))
    header, rows = _xlsx_rows(body)
    row = dict(zip(header, rows[0]))
    assert row['归属账套'] == names[group['books'][0]['book_id']]
    assert ' + ' not in row['归属账套']


def test_页面不再限制一组只能一本账():
    """页面与后端要同一个口径 —— 后端放开了，页面还拦着等于没放开。

    查的是**模板源文件**（``tools/sharedcard-preview.html``）：``plugins/``
    下那份是**构建产物**（由 ``tools/build_sharedcard_plugin.py`` 组装），
    判据要落在源上 —— 查生成物等于查「构建那一刻的样子」。
    """
    source = _template_source()
    assert '一个核对组只能归到一本账' not in source
    assert 'books.some(b=>!D.can_write_books.includes(b))' in source
    assert 'function groupBooks(g)' in source


def test_核对记录页的容缺差额只在模板里维护一份():
    """2.9.0 首包生成器里手抄了一份旧 ``groupRow``，把容缺展示盖掉了。

    模板是唯一来源；生成器只做替换，不得再带一份同名函数。
    """
    row = _js_func(_template_source(), 'groupRow')
    assert 'diff_cents' in row and '容缺' in row and 'g.note' in row
    build = (REPO / "tools" / "build_sharedcard_plugin.py").read_text(encoding="utf-8")
    assert 'function groupRow(' not in build


def test_老记录没有books字段时从分录快照反推(shared, client, auth, db, cross_book_case):
    """2.2.0 之前写下的组只有一个 ``book_id`` —— 读的时候补齐，不改写历史。"""
    path, workspace, tx, entries, payload = cross_book_case
    group = _json(client.post(path + '/reconciliations', headers=auth, json=payload))
    from sqlalchemy import text as sql_text
    db.execute(sql_text(
        "UPDATE sharedcard_recon SET payload = payload - 'books' "
        "WHERE kind='HISTORY' AND payload->>'root_id' = :rid"), {'rid': str(group['id'])})
    db.commit()
    fresh = _json(client.get(path + '/workspace', headers=auth))
    books = fresh['groups'][0]['books']
    assert {item['book_id'] for item in books} == {e['book_id'] for e in entries}
    assert sum(item['amount_cents'] for item in books) == tx['amount_cents']


# ---------------------------------------------------------------------------
# 月份栏的版面（2026-11-01，按用户批注两次调整）
#
# 这条查的是**被跟踪的模板源文件**，不是 ``plugins/`` 下那份生成产物 ——
# 那份是**构建产物**（由 ``tools/build_sharedcard_plugin.py`` 组装），
# 查它等于查「构建那一刻的样子」，不是查判据本身。
# 模板是 ``tools/build_sharedcard_plugin.py`` 生成前端的唯一来源，所以它才是
# 判据所在。
# ---------------------------------------------------------------------------

TEMPLATE = REPO / "tools" / "sharedcard-preview.html"
COMBO = REPO / "tools" / "sharedcard-period-combobox.js"


def _template_source() -> str:
    """前端模板源文件的内容。

    ``plugins/`` 下那份是**构建产物**（由 ``tools/build_sharedcard_plugin.py``
    组装）—— 判据必须落在**源**上，查生成物等于查「构建那一刻的样子」。
    """
    if not TEMPLATE.is_file():
        pytest.skip("没有共享卡前端模板（tools/sharedcard-preview.html）")
    return TEMPLATE.read_text(encoding="utf-8")


def _js_func(source: str, name: str) -> str:
    """取一个 JS 函数的**函数体**。

    **按函数名切，不按字符偏移猜位置。** 上一版用
    ``source.index("scv-scope-controls") + 2000`` 开窗取「两个下拉所在的那一块」，
    命中的却是 **CSS 里**的第一处（样式块在第 93 行，markup 在第 285 行），
    2000 字符根本够不到 JS 的 markup —— 于是「两个下拉并排」这条判据自己先
    翻了车。样式与 markup 同名是常态，按函数切才靠得住。
    """
    start = source.index(f"function {name}(")
    nxt = source.find("\n  function ", start + 1)
    return source[start: nxt if nxt != -1 else len(source)]


def _js_arrow(source: str, name: str) -> str:
    """取一个 JS 箭头函数（``const 名 = (…) => {…}``）的函数体。

    ``_js_func`` 只认 ``function 名(``；归属标签这种「箭头 + 花括号」的写法
    认不到，所以这里按箭头写法切，**按花括号配对数切，不按字符偏移猜位置** ——
    归属标签里嵌着模板字符串，里面也有花括号。
    """
    marker = f"const {name} = "
    start = source.index(marker)
    body_start = source.index("{", source.index("=>", start))
    depth = 0
    for index in range(body_start, len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return source[body_start:index + 1]
    raise AssertionError(f"{name} 的函数体没切到")


def test_月份栏没有横排按钮条且两个下拉并排():
    """月份栏只留两个下拉，并排放在同一块里。

    两次批注各改一处：

    1. 去掉那条**横排的月份按钮条**。原来 14 个月挤成一行，右侧几个被容器
       截断（截图里「26.09」只露出一半）—— **点不着的月份等于没有**。
    2. 把「跳转月份」并进「账面查找范围」那一块，两个下拉并排成一行，
       读作一个整体。**仍是两个下拉**：口径那栏是策略（银行上月 / 当月 /
       上月及当月 / 自选期间），月份那栏是具体月份，合并不了。

    判据：
    - 横排按钮条的痕迹（``scv-month`` / ``scv-months`` / ``data-month``）
      必须**一个都不剩**；
    - 两个下拉必须在**同一个** ``scv-scope-controls`` 容器里；
    - 月份下拉**不能**再在别处单独挂一份 —— 那就等于又变回两块；
    - 笔数要留在选项文字里 —— 横排条上真正有信息量的就是它，删了条子不能
      把信息也删了。
    """
    source = _template_source()

    # 横排条真的没了：类名、事件属性，一处都不留。
    assert not re.search(r"scv-months?\b", source), "横排月份按钮条还在"
    assert "data-month" not in source, "横排月份按钮条的事件属性还在"

    # 两个下拉在同一块里：月份下拉（经 monthRail）与口径下拉共用一个容器。
    scope = _js_func(source, "scopeBar")
    assert "scv-scope-controls" in scope, "两个下拉没有并到同一块"
    start = scope.index("scv-scope-controls")
    # 容器里只有 label/select/strong，没有嵌套 div —— 第一个 </div> 就是它自己。
    container = scope[start:scope.index("</div>", start)]
    assert "${monthRail()}" in container, "「跳转月份」下拉不在同一块里"
    assert 'data-field="policy"' in container, "「账面查找范围」下拉不在同一块里"
    assert 'data-field="bankMonth"' in _js_func(source, "monthRail"), "「跳转月份」下拉不见了"

    # 不能在别处再单独挂一个月份下拉。
    assert "monthRail()" not in _js_func(source, "workPane"), "月份下拉又跑回单独一块了"

    # 笔数进了选项文字。
    assert "笔）" in _js_func(source, "monthRail"), "月份选项里没有笔数"


def test_月份栏的两个下拉外观一致():
    """两个下拉并排，外观必须一致。

    「跳转月份」有 15 个选项、原本就会被升级成可搜索的组合框；「账面查找范围」
    只有 4 个项，留在原生 select 的样子 —— 一个是组合框、一个是原生 select，
    并排摆着**不像一排**。

    判据：两个下拉都在组合框的升级名单里。

    盯的是 ``tools/sharedcard-period-combobox.js`` —— 构建脚本会拿它**覆盖**
    模板里内联的那一份，所以它才是真正决定出厂外观的那个文件；模板内联那份
    一并查，是为了两份别悄悄跑偏。
    """
    for path, label in ((COMBO, "组合框源文件"), (TEMPLATE, "模板内联那份")):
        if not path.is_file():
            pytest.skip(f"没有 {label}（{path.name}）")
        source = path.read_text(encoding="utf-8")
        line = next((l for l in source.splitlines() if "options.length < 7" in l), None)
        assert line is not None, f"{label}：找不到组合框的升级判据"
        assert "'policy'" in line, f"{label}：「账面查找范围」没进组合框名单，两个下拉外观不一致"


# ---------------------------------------------------------------------------
# 查找范围那一块（2026-11-01，用户批注）
#
# 同一次批注提了四件事，一件一件钉住：
#   ① 「账面查找范围」是 4 个固定项的下拉，却被做成能打字的组合框、还提示
#      「输入年份 / 月份搜索」—— 点开就骗人（**不许输入**）。
#   ② 「查找账面期间」的搜索框删掉 —— 下面三十来个期间按钮一眼就看到了。
#   ③ 期间按钮最多显示两行，多出来的靠左右切换按钮翻。
#   ④ 「银行日期与凭证日期并列保留……」那行提示删掉。
# 加上后来的一条：⑤ 左右切换按钮要**上下居中**（原先吊在第一行上沿）。
#
# 判据落在**被跟踪的源文件**上：模板 ``tools/sharedcard-preview.html`` 与组合框
# 权威源 ``tools/sharedcard-period-combobox.js``（构建脚本用它覆盖模板内联那份）。
# ---------------------------------------------------------------------------


def test_账面查找范围不许输入且不给搜索提示():
    """4 个固定项的下拉不许打字，也就不许骗人说「输入…搜索」。

    **能不能打字由「有没有搜索的价值」决定**，不由「外观是否统一」决定：
    「跳转月份」有十五六个选项，搜索有意义；「账面查找范围」只有 4 项，
    搜索纯属多余 —— 而且它的输入框写着「输入年份 / 月份搜索」，点开就骗人。

    判据：
    - 可搜索的判定里，``policy`` **不在**名单里（名单只认选项多的和
      「起止期间」这类真需要筛选的）；
    - 不可搜索时输入框 **readonly**、``aria-autocomplete="none"``；
    - 不可搜索时 **不设 placeholder**（不给搜索提示）。
    """
    for path, label in ((COMBO, "组合框源文件"), (TEMPLATE, "模板内联那份")):
        if not path.is_file():
            pytest.skip(f"没有 {label}（{path.name}）")
        source = path.read_text(encoding="utf-8")

        line = next((l for l in source.splitlines() if "const searchable =" in l), None)
        assert line is not None, f"{label}：找不到「能不能搜索」的判定"
        assert "'policy'" not in line, f"{label}：「账面查找范围」被算成可搜索了，它只有 4 个固定项"

        assert "input.readOnly = true" in source, f"{label}：不可搜索的下拉没有置为只读"
        assert "aria-autocomplete" in source, f"{label}：没有设置 aria-autocomplete"
        assert "searchable ? 'list' : 'none'" in source, f"{label}：不可搜索时 aria-autocomplete 不是 none"
        assert "searchable ? (PLACEHOLDERS[field]" in source, f"{label}：placeholder 没有按可否搜索分开"

        # 「输入年份 / 月份搜索」只能出现在「跳转月份」「起止期间」这类真能搜的字段上。
        for field in ("bankMonth", "lineFrom", "lineTo"):
            assert f"{field}: '输入年份 / 月份搜索'" in source, f"{label}：{field} 的搜索提示没了"
        assert "policy: '输入年份 / 月份搜索'" not in source, f"{label}：「账面查找范围」还挂着搜索提示"


def test_查找账面期间的搜索框已删():
    """「查找账面期间」的搜索框删掉 —— 三十来个期间按钮一眼就看到了。

    删干净三处：状态里的 ``periodSearch``、输入事件处理器、模板里的
    input 与过滤逻辑；连那条只服务于它的 CSS 也要一起走（留着就是死代码，
    而且会跟着进包）。
    """
    source = _template_source()
    assert "periodSearch" not in source, "「查找账面期间」的搜索框还在"
    assert "scv-period-search" not in source, "「查找账面期间」搜索框的样式还留着（元素已删，样式是死代码）"


def test_期间按钮最多两行且靠左右按钮翻():
    """期间按钮最多显示两行，多出来的按左右切换按钮才看得到。

    三十来个期间按钮铺成三四行，把下面的两条资金线挤出屏幕 —— 一眼看不全。
    判据：
    - 容器高度封顶在**两行**（chip 高 24px + 间距 5px ⇒ 一行 29px、两行 53px）；
    - 左右各一个切换按钮（``period-prev`` / ``period-next``），带 aria-label；
    - 翻页按**一行**的步长走（``PERIOD_ROW``），不是按像素瞎滚。
    """
    source = _template_source()

    chips = next((l for l in source.splitlines() if ".scv-scope-chips {" in l), None)
    assert chips is not None, "找不到期间按钮容器的样式"
    assert "max-height:53px" in chips, "期间按钮没有封顶在两行（53px = 24 + 5 + 24）"

    chip = next((l for l in source.splitlines() if ".scv-scope-chip {" in l), None)
    assert chip is not None, "找不到单个期间按钮的样式"
    assert "height:24px" in chip, "期间按钮高度变了，两行的高度算法会跟着对不上"

    scope = _js_func(source, "scopeBar")
    assert 'data-action="period-prev"' in scope, "少了「较早」切换按钮"
    assert 'data-action="period-next"' in scope, "少了「较晚」切换按钮"
    assert 'aria-label="较早的账面期间"' in scope, "「较早」按钮没有 aria-label"
    assert 'aria-label="较晚的账面期间"' in scope, "「较晚」按钮没有 aria-label"

    assert "const PERIOD_ROW=29" in source, "翻页步长不是一行（29px = 24 + 5）"
    assert "function shiftPeriods(dir)" in source, "没有翻页逻辑"
    assert "function syncPeriodButtons()" in source, "没有同步按钮可用状态的逻辑"


def test_左右切换按钮上下居中():
    """左右切换按钮相对**可见的两行区域**上下居中。

    期间区固定两行（53px），按钮高 24px —— 原先 ``align-items:flex-start``
    把按钮吊在第一行上沿，看着像掉队的一行。改成 ``align-items:center``，
    字形再用 inline-flex 摆正（``‹``/``›`` 是字形，不加 inline-flex 会
    靠 baseline 对齐，看起来偏上）。
    """
    source = _template_source()

    periods = next((l for l in source.splitlines() if ".scv-scope-periods {" in l), None)
    assert periods is not None, "找不到期间区的样式"
    assert "align-items:center" in periods, "左右按钮没有上下居中（还在 flex-start 吊着）"
    assert "align-items:flex-start" not in periods, "左右按钮还是吊在第一行上沿"

    shift = next((l for l in source.splitlines() if ".scv-scope-shift {" in l), None)
    assert shift is not None, "找不到切换按钮的样式"
    assert "display:inline-flex" in shift, "按钮字形没有用 inline-flex 摆正"
    assert "align-items:center" in shift, "按钮字形没有垂直居中"


def test_调整范围那行提示已删():
    """「银行日期与凭证日期并列保留；调整范围只影响查找，不改账期。」删掉。

    这行字讲的是**会计口径**，不是这段控件的用法 —— 摆在查找栏下方，
    每次都要读一遍才知道这几个按钮是干什么的。
    """
    source = _template_source()
    assert "银行日期与凭证日期并列保留" not in source, "调整范围那行提示还在"
    assert "调整范围只影响查找" not in source, "调整范围那行提示还在"


def test_期间按钮条默认停在最新的一端():
    """默认显示**最新**的期间，不是最早的那个。

    三十来个期间按时间正序排着，容器默认停在顶部 —— 最新的 2026-09 藏在
    最后一屏，**要按右按钮才看得见**。「最新」是默认值该出现的地方：
    银行月份默认就是最新的那个（``state.bankMonth=latestMonth``），
    账面期间却停在最旧的那个，两边对不上。

    判据：
    - 渲染时把滚动位置设到**末尾**（``scrollHeight``），不是 0；
    - 手动翻过的位置要**记住**（``periodScrollTop``），重新渲染不把人拽回去；
    - 翻页按钮的状态跟着滚动位置走（到顶/到底自动置灰）。

    注意「记住位置」和「默认最新」不冲突：第一次打开（还没翻过）停在最新，
    翻过之后就留在用户翻到的地方。
    """
    source = _template_source()

    render = _js_func(source, "render")
    assert "periodScrollTop" in render, "渲染时没有处理期间按钮条的滚动位置"
    assert "chips.scrollHeight" in render, "期间按钮条没有默认定位到末尾（最新的一端）"
    assert "periodScrollTop===null" in render, "没有区分「第一次打开」与「手动翻过」"

    assert "let periodScrollTop=null" in source, "没有记住用户手动翻到的位置"
    assert "periodScrollTop=chips.scrollTop" in source, "滚动时没有记录当前位置"
    assert "const PERIOD_ROW=29" in source, "翻页步长不是一行（29px = 24 + 5）"

    # 按钮可用状态跟滚动位置走：到顶/到底自动置灰。
    sync = _js_func(source, "syncPeriodButtons")
    assert "prev.disabled=top<=1" in sync, "「较早」按钮没有在到顶时置灰"
    assert "next.disabled=top>=max-1" in sync, "「较晚」按钮没有在到底时置灰"



# ---------------------------------------------------------------------------
# 泳道「待核对」（2.3.1 起）
#
# 用户在生产页批注：「改成待核对，把付款也纳入进来，不能只显示收款」。
#
# 原来那条泳道只挑收入方向 —— 付款被挡在外面，于是「哪些还没对上」这件事
# 在页面上只能看一半：账上那笔还没核的支出根本不出现。泳道表示的是**状态**
# （待核对 / 已核对），方向另有「收付方向」下拉管，两件事不该挤在一个按钮里。
#
# 判据落在**模板源文件**上：``plugins/`` 下那份是**构建产物**，
# 判据要落在源上 —— 查生成物等于查「构建那一刻的样子」。
# ---------------------------------------------------------------------------


def test_待核对泳道涵盖付款():
    """泳道叫「待核对」，而且不再只挑收入。

    判据：
    - 泳道定义是 ``['pending','待核对',…]`` —— 旧文案与旧 key 都不能再出现在
      **渲染与筛选这两处代码**里（注释里记下旧名字不算，那是给后来人看的）；
    - 计数口径 = **所有没有核对组的行**，与方向无关；
    - 筛选口径 = 同上，且**不许**再出现 ``direction`` 的限制。
    """
    source = _template_source()

    lanes = _js_func(source, "lanes")
    rows = _js_func(source, "bankRows")

    # 泳道定义：文案、key、计数口径。
    assert "['pending','待核对',rows.filter(t=>!txGroup(t.id)).length]" in lanes, \
        "泳道不是「待核对」，或者计数口径不是「所有没核对的行」"
    assert "收款待核对" not in lanes, "泳道文案还是「收款待核对」"
    assert "'receipts'" not in lanes, "泳道 key 还叫 'receipts'"

    # 筛选口径：接上了，且没有方向限制。
    assert "state.lane==='pending'&&!txGroup(tx.id)" in rows, "「待核对」泳道没有接上筛选"
    assert "'receipts'" not in rows, "bankRows 里还按旧的 'receipts' key 过滤"
    pending_line = next(
        (line for line in rows.splitlines() if "state.lane==='pending'" in line), None
    )
    assert pending_line is not None, "bankRows 里找不到「待核对」那一行"
    assert "direction" not in pending_line, "「待核对」泳道还在卡收付方向"

    # 全局：没有任何地方还按旧 key 过滤。
    assert "state.lane==='receipts'" not in source, "还有地方按旧泳道 key 过滤"


# ---------------------------------------------------------------------------
# 归属跟着核对组分账显示（2.3.2 起）
#
# 核对回答「哪些流水对上了哪些凭证」，归属回答「这笔钱算在哪本账上」——
# **两件事**。跨账套的核对组一段到账同时落在几本账上：归属只报「落点那本账」，
# 就把另一本账记进去的那一份说没看见。
#
# 口径（2026-11-02 用户定的）：
#   ① 跨账套的组 → 按组分账显示「优尚 10,285.71 + 小酒馆 4,000.00」；
#   ② 单账套的组（季付那一类）→ 显示那一本；
#   ③ **没进核对组的行不动** —— 归属仍只由归属表或人工指定说了算，
#      核对关系不顺手接管，否则「人工指定归属」就没有意义了。
#
# 判据落在**模板源文件**上：``plugins/`` 下那份是**构建产物**，
# 判据要落在源上 —— 查生成物等于查「构建那一刻的样子」。
# ---------------------------------------------------------------------------


def test_归属显示按跨账套组分账来():
    """归属标签按组里的分账显示，多账套要写出金额。"""
    source = _template_source()

    helper = _js_func(source, "groupOwnership")
    assert "groupBooks(g)" in helper, "归属没有按组里的分账取"
    assert "amount_cents" in helper, "分账金额没进归属显示"
    assert "join(' + ')" in helper, "多账套的归属不是按「A 金额 + B 金额」拼的"
    assert "books.length>1" in helper, "多账套与单账套没有分开"

    label = _js_arrow(source, "ownershipLabel")
    assert "groupOwnership(tx)" in label, "归属标签没有用组里的分账口径"
    assert "txGroup(tx.id)" in label, "归属标签没有区分「在核对组里」与「不在」"

    # 没进核对组的行：仍然只看归属证据，核对关系不许顺手接管。
    assert "tx.owner_book_id" in label, "没进核对组的行不再按归属证据显示"
    assert "state.owners" in label, "人工指定的归属没被算进去"


def test_已连接组在流水上标明分账归属():
    """流水详情里也要写明「本组归属」—— 表格上那一行是缩写的。"""
    source = _template_source()
    assert "本组归属" in source, "流水详情里没有「本组归属」"
    assert "groupOwnership(tx)" in source, "「本组归属」没有用组分账口径"


# ---------------------------------------------------------------------------
# 收起来的账套（归档），插件照样读得到
# ---------------------------------------------------------------------------
#
# 归档是**界面上的隐藏**：收起来的账套不出现在默认账套列表里，要看它得先
# 做那个手势、开会话。它**不是数据边界** —— 插件照常读写用户自己的账套。
#
# 而且收起来是**自动**发生的：账套排序来回拖够次数就收（用户未必察觉）。
# 插件因此被挡在门外的话，用户没做错任何事，共享卡对账却整个打不开 ——
# 生产上就是这么进的：``/catalog`` 拿到 403，前端把用户踢回账套列表。


def _archive_book(client, auth, db, user_id, book_id):
    """把一本账放进内置的「内部账套分组」（= 归档）。

    **旧机制那套整套废弃了**：归档不再由「排序拖够次数」触发，
    而是一次明确的操作；也不再有「会话到期就拒读」的那道闸门。
    """
    r = client.put(f"/api/books/{book_id}/internal-group", headers=auth,
                   json={"book_id": book_id, "internal_group": True})
    assert r.status_code == 200, r.text
    db.expire_all()
    return r.json()


def test_归档的账套插件照样读得到(shared, client, auth, db, admin_user, books3):
    """**归档不是数据边界**：界面上它藏起来了，数据侧照旧读得到。"""
    target = books3[0].id
    _archive_book(client, auth, db, admin_user.id, target)

    # 普通浏览器里它不见了 —— 归档是**视觉上的隐藏**。
    visible = client.get("/api/books", headers=auth)
    assert visible.status_code == 200, visible.text
    assert target not in [b["id"] for b in visible.json()]

    # 直接去翻它：放行 —— 旧机制那道「会话到期就拒读」的闸门整套废弃了。
    detail = client.get(f"/api/books/{target}", headers=auth)
    assert detail.status_code == 200, detail.text

    # 插件读它：放行。归档不是数据边界。
    catalog = _json(client.get(shared + "/catalog", headers=auth))
    assert target in [b["id"] for b in catalog["books"]]


def test_占用冲突只认唯一违例():
    """「已被另一核对组占用」只对应库里那一条唯一约束（23505）。

    批插入把**所有**数据库错误原样抛给调用方，于是判据必须收窄：语句超时、
    连接中断若也报成「已被占用」，用户会去刷新重试，而真实原因一个字都没
    留下 —— 那是比 500 更坏的形态。
    """
    from fastapi import HTTPException
    from sqlalchemy.exc import DBAPIError

    from app.sharedcard.service import _claim_conflict

    with pytest.raises(DBAPIError):
        _claim_conflict(DBAPIError("insert", {}, RuntimeError("statement timeout")),
                        "已被占用")

    class _UniqueViolation(Exception):
        sqlstate = "23505"

    with pytest.raises(HTTPException) as caught:
        _claim_conflict(DBAPIError("insert", {}, _UniqueViolation()), "已被占用")
    assert caught.value.status_code == 409


def test_核对组说明支持添加修改和删除(shared, client, auth, db, admin_user, plain_user, loaded, cash_subjects):
    """生效核对组（含容缺组与已核平组）可通过 PATCH 添加、修改、清空说明；已撤销组与只读用户被拒。"""
    rows = _rows(shared, client, auth, loaded["stmt_id"])
    row1 = _seq_row(rows, 1)  # OUT 9,780
    row5 = _seq_row(rows, 5)  # IN 7,401
    item = cash_subjects[0]
    maker = build_voucher_factory(db, item["book"], admin_user)
    v_partial = maker(
        "2026-08-31",
        dr=[(item["counter"].code, Decimal(str(row1["amount"])) + Decimal("100"), "容缺凭证")],
        cr=[(item["cash"].code, Decimal(str(row1["amount"])) + Decimal("100"), "容缺凭证")],
    )
    v_balanced = maker(
        "2026-08-31",
        dr=[(item["cash"].code, Decimal(str(row5["amount"])), "核平凭证")],
        cr=[(item["counter"].code, Decimal(str(row5["amount"])), "核平凭证")],
    )
    path = shared + f'/cards/{loaded["card_id"]}'
    workspace = _json(client.get(path + '/workspace', headers=auth))
    tx1 = next(t for t in workspace['transactions']
               if any(s['row_id'] == row1['id'] for s in t['sources']))
    tx5 = next(t for t in workspace['transactions']
               if any(s['row_id'] == row5['id'] for s in t['sources']))
    e_partial = next(e for e in workspace['entries'] if e['voucher_id'] == v_partial.id)
    e_balanced = next(e for e in workspace['entries'] if e['voucher_id'] == v_balanced.id)
    bank_keys = ('id', 'card_id', 'tx_date', 'tx_time', 'direction', 'amount_cents', 'balance_cents')
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date', 'period',
                  'subject_code', 'amount_cents', 'direction', 'summary', 'voucher_status')

    partial_group = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [tx1['id']],
        'entries': [e_partial['id']],
        'bank_snapshot': [{k: tx1.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e_partial.get(k) for k in entry_keys}],
        'note': '初始容缺说明',
    }))['group']
    balanced_group = _json(client.post(path + '/reconciliations', headers=auth, json={
        'bank': [tx5['id']],
        'entries': [e_balanced['id']],
        'bank_snapshot': [{k: tx5.get(k) for k in bank_keys}],
        'entry_snapshot': [{k: e_balanced.get(k) for k in entry_keys}],
        'note': '',
    }))['group']
    assert partial_group['note'] == '初始容缺说明'
    assert balanced_group['note'] == ''

    # 1. 修改容缺组说明
    edited = _json(client.patch(
        f"{path}/reconciliations/{partial_group['id']}",
        headers=auth,
        json={'note': '  已联系银行，下周补差额  '},
    ))['group']
    assert edited['id'] == partial_group['id']
    assert edited['note'] == '已联系银行，下周补差额'
    assert edited['diff_cents'] == partial_group['diff_cents']

    # 2. 删除（清空）容缺组说明
    cleared = _json(client.patch(
        f"{path}/reconciliations/{partial_group['id']}",
        headers=auth,
        json={'note': ''},
    ))['group']
    assert cleared['note'] == ''

    # 3. 容缺组清空后再重新添加说明
    readded = _json(client.patch(
        f"{path}/reconciliations/{partial_group['id']}",
        headers=auth,
        json={'note': '重新补充容缺说明'},
    ))['group']
    assert readded['note'] == '重新补充容缺说明'

    # 4. 已核平组原本无说明 -> 添加说明 -> 落库可查
    added_bal = _json(client.patch(
        f"{path}/reconciliations/{balanced_group['id']}",
        headers=auth,
        json={'note': '已核对回单编号 8801'},
    ))['group']
    assert added_bal['note'] == '已核对回单编号 8801'

    fresh = _json(client.get(path + '/workspace', headers=auth))
    by_id = {g['id']: g for g in fresh['groups']}
    assert by_id[partial_group['id']]['note'] == '重新补充容缺说明'
    assert by_id[balanced_group['id']]['note'] == '已核对回单编号 8801'

    links = _json(client.get(path + '/voucher-links', headers=auth))
    links_by_id = {item['id']: item for item in links['links']}
    assert links_by_id[partial_group['id']]['note'] == '重新补充容缺说明'

    # 5. 参数校验：缺少 note 或类型不对返回 422
    bad_missing = client.patch(
        f"{path}/reconciliations/{partial_group['id']}",
        headers=auth,
        json={},
    )
    assert bad_missing.status_code == 422
    bad_type = client.patch(
        f"{path}/reconciliations/{partial_group['id']}",
        headers=auth,
        json={'note': 12345},
    )
    assert bad_type.status_code == 422

    # 6. 非卡主人即使卡设为所有人可见也不能修改说明（403）
    from app.sharedcard.access import grant_sharedcard_access

    _json(client.patch(path, headers=auth, json={'visible_to_all': True}))
    grant_sharedcard_access(db, plain_user.id, granted_by=admin_user.id)
    for c in cash_subjects:
        db.add(UserBook(user_id=plain_user.id, book_id=c["book"].id, role="OWNER"))
    db.commit()
    login = client.post("/api/auth/login",
                        json={"username": plain_user.username, "password": "staff123"})
    assert login.status_code == 200, login.text
    other_auth = {"Authorization": "Bearer " + login.json()["access_token"]}
    denied = client.patch(
        f"{path}/reconciliations/{partial_group['id']}",
        headers=other_auth,
        json={'note': '越权修改'},
    )
    assert denied.status_code == 403

    # 7. 已撤销核对组不能再修改说明（409）
    _json(client.delete(f"{path}/reconciliations/{balanced_group['id']}", headers=auth))
    revoked_patch = client.patch(
        f"{path}/reconciliations/{balanced_group['id']}",
        headers=auth,
        json={'note': '试图改已撤销组'},
    )
    assert revoked_patch.status_code == 409


# ---------------------------------------------------------------------------
# 编号边界
# ---------------------------------------------------------------------------

def test_共享卡路由越界编号在请求层拒绝(shared, client, auth, loaded):
    """路径与查询参数里的共享卡编号超出数据库整数范围时返回 422。

    共享卡路由动态注册，入口参数若不声明范围，大整数会直接进入 ORM 查询，
    PostgreSQL 抛 ``integer out of range`` 后落成 500。这里覆盖卡、成员、
    规则墓碑、对账单、凭证与账套编号，避免逐条路由漏网。
    """
    card_id = loaded["card_id"]
    huge = 2_147_483_648
    cases = [
        ("get", f"/cards/{huge}", {}),
        ("get", "/cards/0", {}),
        ("patch", f"/cards/{huge}", {"json": {"name": "越界"}}),
        ("delete", f"/cards/{huge}", {}),
        ("get", f"/cards/{huge}/members", {}),
        ("post", f"/cards/{huge}/members",
         {"json": {"book_id": 0, "subject_code": "1002"}}),
        ("delete", f"/cards/{card_id}/members/{huge}", {}),
        ("get", f"/cards/{huge}/rules", {}),
        ("post", f"/cards/{huge}/rules", {"json": {}}),
        ("patch", f"/cards/{card_id}/rules/{huge}", {"json": {}}),
        ("delete", f"/cards/{card_id}/rules/{huge}", {}),
        ("get", f"/cards/{huge}/statements", {}),
        ("post", f"/cards/{huge}/statements",
         {"files": {"files": ("x.xlsx", b"x", "application/octet-stream")}}),
        ("get", f"/cards/{huge}/balance", {}),
        ("get", f"/cards/{card_id}/balance", {"params": {"stmt_id": huge}}),
        ("get", f"/statements/{huge}", {}),
        ("delete", f"/statements/{huge}", {}),
        ("get", f"/statements/{huge}/rows", {}),
        ("post", f"/statements/{huge}/reparse",
         {"files": {"files": ("x.xlsx", b"x", "application/octet-stream")}}),
        ("post", f"/statements/{huge}/allocate", {}),
        ("post", f"/statements/{huge}/assign",
         {"json": {"rows": [1], "book_id": 1}}),
        ("post", f"/statements/{huge}/prescreen", {}),
        ("post", f"/statements/{huge}/prescreen/undo", {}),
        ("get", f"/statements/{huge}/export", {}),
        ("patch", f"/statements/{huge}/match-months", {"json": {"months": []}}),
        ("get", f"/cards/{huge}/flow-export", {}),
        ("get", f"/cards/{huge}/ledger-export", {"params": {"months": "2026-09"}}),
        ("get", f"/cards/{card_id}/ledger-export", {"params": {"stmt_id": huge}}),
        ("get", "/queue", {"params": {"card_id": huge}}),
        ("get", f"/cards/{huge}/workspace", {}),
        ("get", f"/cards/{huge}/fund-line", {}),
        ("get", f"/cards/{huge}/ledger-line", {}),
        ("get", f"/cards/{card_id}/ledger-line", {"params": {"book_id": huge}}),
        ("get", f"/cards/{huge}/voucher-links", {}),
        ("get", f"/cards/{card_id}/voucher-links",
         {"params": {"voucher_id": huge}}),
        ("get", f"/cards/{card_id}/voucher-links",
         {"params": {"book_id": huge}}),
        ("post", f"/cards/{huge}/voucher-links", {"json": {}}),
        ("get", f"/cards/{huge}/candidates", {}),
        ("get", f"/cards/{card_id}/candidates", {"params": {"book_id": huge}}),
        ("post", f"/cards/{huge}/ownership", {"json": {}}),
        ("post", f"/cards/{huge}/reconciliations", {"json": {}}),
        ("patch", f"/cards/{huge}/reconciliations/1", {"json": {"note": ""}}),
        ("delete", f"/cards/{huge}/reconciliations/1", {}),
        ("post", f"/cards/{huge}/export-view",
         {"json": {"kind": "bank", "ids": ["tx-1"]}}),
    ]
    for method, path, kwargs in cases:
        url = shared + path
        resp = client.request(method, url, headers=auth, **kwargs)
        assert resp.status_code == 422, (
            method, url, resp.status_code, resp.text[:300])
        assert isinstance(resp.json().get("detail"), list), (
            method, url, resp.json())


def test_共享卡流水分页偏移量越界在请求层拒绝(shared, client, auth, loaded):
    """OFFSET 也要受数据库整数上界保护，不能把 22003 漏成 500。"""
    resp = client.get(
        shared + f"/statements/{loaded['stmt_id']}/rows",
        headers=auth,
        params={"offset": 2_147_483_648},
    )

    assert resp.status_code == 422, resp.text[:300]
    assert isinstance(resp.json().get("detail"), list)


def test_共享卡建立关联分录编号越界或类型不对在查库前拒绝(
        shared, client, auth, loaded):
    """POST voucher-links 的 entries 会先查分录所属账套，入口必须先收拢。"""
    url = shared + f"/cards/{loaded['card_id']}/voucher-links"
    for entries in ([HUGE], [0], [-1], ["not-an-int"]):
        response = client.post(url, headers=auth,
                               json={"bank": [], "entries": entries})
        assert response.status_code == 422, (
            entries, response.status_code, response.text[:300])


def test_共享卡人工归属流水编号非法时返回422(
        shared, client, auth, loaded):
    """人工归属的 rows 元素不是合法主键时不能在半路抛 ValueError。"""
    members = _json(client.get(
        shared + f"/cards/{loaded['card_id']}/members", headers=auth))["members"]
    url = shared + f"/statements/{loaded['stmt_id']}/assign"
    for rows in (["not-an-int"], [None], [2147483648]):
        response = client.post(
            url, headers=auth,
            json={"rows": rows, "book_id": members[0]["book_id"]})
        assert response.status_code == 422, (
            rows, response.status_code, response.text[:300])


def test_共享卡请求体账套编号非法时返回422(
        shared, client, auth, loaded, cash_subjects):
    """成员、人工归属与银行归属的 book_id 都要先按数据库主键校验。"""
    created = _json(client.post(
        shared + "/cards", headers=auth,
        json={"name": "账套编号校验"}))["card"]
    bad_books = ("not-an-int", "1", True, 1.5, HUGE, -1, 0, None)
    for bad in bad_books:
        response = client.post(
            shared + f"/cards/{created['id']}/members", headers=auth,
            json={"book_id": bad,
                  "subject_code": cash_subjects[0]["cash"].code})
        assert response.status_code == 422, (
            "member", bad, response.status_code, response.text[:300])

    row = next(row for row in _rows(shared, client, auth, loaded["stmt_id"])
               if row.get("alloc") is None)
    for bad in bad_books:
        response = client.post(
            shared + f"/statements/{loaded['stmt_id']}/assign", headers=auth,
            json={"rows": [row["id"]], "book_id": bad})
        assert response.status_code == 422, (
            "assign", bad, response.status_code, response.text[:300])

    workspace = _json(client.get(
        shared + f"/cards/{loaded['card_id']}/workspace", headers=auth))
    tx = workspace["transactions"][0]
    for bad in bad_books:
        response = client.post(
            shared + f"/cards/{loaded['card_id']}/ownership", headers=auth,
            json={"tx_id": tx["id"], "book_id": bad})
        assert response.status_code == 422, (
            "ownership", bad, response.status_code, response.text[:300])


def test_共享卡确认与合并请求体分录编号越界时返回422(
        continuous_case, client, auth):
    """确认与容缺组合并的 entries 元素超出数据库范围时不能落成 409。"""
    path, _workspace, _tx, entry, _payload = continuous_case
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date',
                  'period', 'subject_code', 'amount_cents', 'direction',
                  'summary', 'voucher_status')
    gap = _json(client.post(path + "/reconciliations", headers=auth, json={
        "bank": [],
        "entries": [entry["id"]],
        "bank_snapshot": [],
        "entry_snapshot": [{k: entry.get(k) for k in entry_keys}],
        "note": "暂缺银行流水",
    }))["group"]
    assert gap["diff_cents"] != 0

    response = client.post(path + "/reconciliations", headers=auth, json={
        "bank": [], "entries": [HUGE],
    })
    assert response.status_code == 422, response.text[:300]

    response = client.post(path + "/reconciliations", headers=auth, json={
        "merge_group_ids": [gap["id"]], "bank": [], "entries": [HUGE],
    })
    assert response.status_code == 422, response.text[:300]


def test_共享卡建立关联拒绝非字符串银行编号(shared, client, auth, loaded):
    """MCP 关联在查询银行交易映射前，不能拿对象/数组当字典键。"""
    url = shared + f"/cards/{loaded['card_id']}/voucher-links"
    for bank in ([{}], [["nested"]], [{"id": "tx"}]):
        response = client.post(
            url, headers=auth, json={"bank": bank, "entries": []})
        assert response.status_code == 422, (
            bank, response.status_code, response.text[:300])


def test_共享卡补流水拒绝非法列表元素(continuous_case, client, auth):
    """补流水不能拿对象元素构造集合，也不能把对象分录当合法编号。"""
    path, _workspace, tx, entry, _payload = continuous_case
    entry_keys = ('id', 'book_id', 'voucher_id', 'voucher_no', 'voucher_date',
                  'period', 'subject_code', 'amount_cents', 'direction',
                  'summary', 'voucher_status')
    gap = _json(client.post(path + "/reconciliations", headers=auth, json={
        "bank": [],
        "entries": [entry["id"]],
        "bank_snapshot": [],
        "entry_snapshot": [{k: entry.get(k) for k in entry_keys}],
        "note": "暂缺银行流水",
    }))["group"]
    for bank, entries in (([{}], []), ([tx["id"]], [{}])):
        response = client.post(path + "/reconciliations", headers=auth, json={
            "group_id": gap["id"], "bank": bank, "entries": entries,
        })
        assert response.status_code == 422, (
            bank, entries, response.status_code, response.text[:300])


def test_共享卡工作台导出拒绝非法行编号(shared, client, auth, loaded):
    """导出清单按类型校验：银行侧是字符串，账面侧是数据库整数主键。"""
    url = shared + f"/cards/{loaded['card_id']}/export-view"
    cases = (
        ("bank", [{}]),
        ("bank", [["nested"]]),
        ("entry", [{}]),
        ("entry", ["123"]),
        ("entry", [HUGE]),
    )
    for kind, ids in cases:
        response = client.post(
            url, headers=auth, json={"kind": kind, "ids": ids})
        assert response.status_code == 422, (
            kind, ids, response.status_code, response.text[:300])


def test_共享卡核对组编号限制有符号bigint范围(shared, client, auth, loaded):
    """核对组主键是 BigInteger，既不能套 int32，也不能放过 bigint 溢出。"""
    huge_bigint = 9_223_372_036_854_775_808
    base = shared + f"/cards/{loaded['card_id']}/reconciliations"

    response = client.patch(
        f"{base}/{huge_bigint}", headers=auth, json={"note": ""})
    assert response.status_code == 422, response.text[:300]

    response = client.delete(f"{base}/{huge_bigint}", headers=auth)
    assert response.status_code == 422, response.text[:300]

    for body in (
        {"group_id": huge_bigint, "bank": [], "entries": []},
        {"merge_group_ids": [huge_bigint], "bank": [], "entries": []},
    ):
        response = client.post(base, headers=auth, json=body)
        assert response.status_code == 422, (
            body, response.status_code, response.text[:300])


def test_共享卡核对快照账套提示非法时不返回500(continuous_case, client, auth):
    """快照只是读取范围提示，非法 book_id 应退回全量核对并报快照不匹配。"""
    path, _workspace, _tx, entry, payload = continuous_case
    for bad_book in ([], {}, HUGE):
        response = client.post(path + "/reconciliations", headers=auth, json={
            **payload,
            "entry_snapshot": [{"id": entry["id"], "book_id": bad_book}],
        })
        assert response.status_code == 409, (
            bad_book, response.status_code, response.text[:300])


# ---------------------------------------------------------------------------
# 核对记录脏载荷
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("dirty_payload", ["坏", 123, ["坏"]])
def test_共享卡工作台与资金线容错脏归属载荷(
        shared, client, auth, db, loaded, dirty_payload):
    """OWNER 载荷不是对象时按无效归属忽略，不能拖垮工作台与资金线。"""
    from app.models import SharedCardRecon

    path = shared + f'/cards/{loaded["card_id"]}'
    baseline = _json(client.get(path + "/workspace", headers=auth))
    book_id = baseline["books"][0]["id"]
    db.add(SharedCardRecon(
        id=-930100, book_id=book_id, card_id=loaded["card_id"],
        kind="OWNER", group_key=str(uuid.uuid4()), payload=dirty_payload))
    db.commit()

    workspace = client.get(path + "/workspace", headers=auth)
    assert workspace.status_code == 200, workspace.text[:300]
    assert {t["id"]: (t["ownership"], t["owner_book_id"])
            for t in workspace.json()["transactions"]} == {
        t["id"]: (t["ownership"], t["owner_book_id"])
        for t in baseline["transactions"]}

    fund = client.get(path + "/fund-line", headers=auth)
    assert fund.status_code == 200, fund.text[:300]


def test_共享卡归属载荷字段非法时忽略(
        shared, client, auth, db, loaded):
    """OWNER 载荷缺少账套或形状不对时不能当字典键，也不能覆盖归属。"""
    from app.models import SharedCardRecon

    path = shared + f'/cards/{loaded["card_id"]}'
    baseline = _json(client.get(path + "/workspace", headers=auth))
    tx = baseline["transactions"][0]
    book_id = baseline["books"][0]["id"]
    cases = [
        {"tx_id": tx["id"]},
        {"tx_id": tx["id"], "book_id": "not-int"},
        {"tx_id": [tx["id"]], "book_id": book_id},
        {"tx_id": {"bad": 1}, "book_id": book_id},
    ]
    for index, dirty in enumerate(cases):
        db.add(SharedCardRecon(
            id=-930200 - index, book_id=book_id,
            card_id=loaded["card_id"], kind="OWNER",
            group_key=str(uuid.uuid4()), payload=dirty))
        db.commit()
        response = client.get(path + "/workspace", headers=auth)
        assert response.status_code == 200, (dirty, response.text[:300])
        changed = next(t for t in response.json()["transactions"]
                       if t["id"] == tx["id"])
        assert (changed["ownership"], changed["owner_book_id"]) == (
            tx["ownership"], tx["owner_book_id"]), dirty


@pytest.mark.parametrize("dirty_payload", [
    "坏",
    123,
    ["坏"],
    {"bank_snapshot": 123, "entry_snapshot": "坏", "books": 7,
     "bank": 5, "entries": "坏", "book_id": []},
    {"bank_snapshot": [{"id": []}],
     "entry_snapshot": [{"id": [], "book_id": [], "voucher_id": []}],
     "books": [{"book_id": []}], "bank": [{"bad": 1}],
     "entries": [{"bad": 1}]},
])
def test_共享卡核对历史载荷容错脏结构(
        continuous_case, client, auth, db, dirty_payload):
    """HISTORY 载荷顶层或数组字段损坏时，凭证关联与工作台都应返回 200。"""
    from app.models import SharedCardRecon

    path, _workspace, _tx, _entry, payload = continuous_case
    card_id = int(path.rsplit("/", 1)[1])
    group = _json(client.post(path + "/reconciliations", headers=auth,
                              json=payload))["group"]
    rows = db.scalars(select(SharedCardRecon).where(
        SharedCardRecon.card_id == card_id)).all()
    header = next(row for row in rows if row.kind == "GROUP"
                  and row.id == group["id"])
    history = next(row for row in rows if row.kind == "HISTORY"
                   and row.group_key == header.group_key)
    history.payload = dirty_payload
    db.commit()

    links = client.get(path + "/voucher-links", headers=auth)
    assert links.status_code == 200, links.text[:300]
    fresh = client.get(path + "/workspace", headers=auth)
    assert fresh.status_code == 200, fresh.text[:300]


def test_共享卡核对历史缺根编号时回退组头(continuous_case, client, auth, db):
    """快照缺少 root_id 时用同组 GROUP 头编号补回，凭证关联与工作台仍可读。"""
    from app.models import SharedCardRecon

    path, _workspace, _tx, _entry, payload = continuous_case
    card_id = int(path.rsplit("/", 1)[1])
    group = _json(client.post(path + "/reconciliations", headers=auth,
                              json=payload))["group"]
    rows = db.scalars(select(SharedCardRecon).where(
        SharedCardRecon.card_id == card_id)).all()
    header = next(row for row in rows if row.kind == "GROUP"
                  and row.id == group["id"])
    history = next(row for row in rows if row.kind == "HISTORY"
                   and row.group_key == header.group_key)
    broken = dict(history.payload)
    broken.pop("root_id", None)
    history.payload = broken
    db.commit()

    links = client.get(path + "/voucher-links", headers=auth)
    assert links.status_code == 200, links.text[:300]
    assert links.json()["links"][0]["id"] == group["id"]
    fresh = client.get(path + "/workspace", headers=auth)
    assert fresh.status_code == 200, fresh.text[:300]
    assert fresh.json()["groups"][0]["id"] == group["id"]


@pytest.mark.parametrize("dirty_payload", ["坏", 123, ["坏"], {"books": 7}])
def test_共享卡修改说明与撤销容错脏历史载荷(
        continuous_case, client, auth, db, dirty_payload):
    """修改说明与撤销直接读取 HISTORY，损坏载荷不能导致 500。"""
    from app.models import SharedCardRecon

    path, _workspace, _tx, _entry, payload = continuous_case
    card_id = int(path.rsplit("/", 1)[1])
    group = _json(client.post(path + "/reconciliations", headers=auth,
                              json=payload))["group"]

    def history_row():
        return db.scalar(select(SharedCardRecon).where(
            SharedCardRecon.card_id == card_id,
            SharedCardRecon.kind == "HISTORY"))

    history = history_row()
    history.payload = dirty_payload
    db.commit()
    edited = client.patch(f"{path}/reconciliations/{group['id']}",
                          headers=auth, json={"note": "损坏记录补说明"})
    assert edited.status_code == 200, edited.text[:300]
    edited_group = edited.json()["group"]
    assert edited_group["id"] == group["id"]
    assert edited_group["note"] == "损坏记录补说明"

    db.expire_all()
    history = history_row()
    history.payload = dirty_payload
    db.commit()
    revoked = client.delete(f"{path}/reconciliations/{group['id']}",
                            headers=auth)
    assert revoked.status_code == 200, revoked.text[:300]
    body = revoked.json()
    assert body["ok"] is True
    assert body["group"]["id"] == group["id"]
    assert body["group"]["active"] is False


@pytest.mark.parametrize("dirty_payload", [
    "坏", 123, ["坏"], {"books": 7}, {"books": ["坏"]},
])
def test_共享卡删除成员容错脏核对载荷(
        shared, client, auth, db, loaded, dirty_payload):
    """脏核对组无法确认跨账套占用时必须保守拒绝，不能放行删除或返回 500。"""
    from app.models import SharedCardRecon

    card_id = loaded["card_id"]
    members = _json(client.get(shared + f"/cards/{card_id}/members",
                               headers=auth))["members"]
    first, second = members[0], members[1]
    db.add(SharedCardRecon(
        id=-930300, book_id=int(first["book_id"]), card_id=card_id,
        kind="GROUP", group_key=str(uuid.uuid4()), payload=dirty_payload))
    db.commit()

    refused = client.delete(
        shared + f"/cards/{card_id}/members/{second['id']}", headers=auth)
    assert refused.status_code == 409, refused.text[:300]
    assert any(item["id"] == second["id"] for item in _json(client.get(
        shared + f"/cards/{card_id}/members", headers=auth))["members"])

    dirty = db.get(SharedCardRecon, -930300)
    db.delete(dirty)
    db.commit()
    removed = client.delete(
        shared + f"/cards/{card_id}/members/{second['id']}", headers=auth)
    assert removed.status_code == 200, removed.text[:300]


def test_共享卡凭证关联容错脏归属载荷(continuous_case, client, auth, db):
    """凭证关联走核对快路径时，同样要跳过损坏的 OWNER 载荷。"""
    from app.models import SharedCardRecon

    path, _workspace, tx, entry, payload = continuous_case
    card_id = int(path.rsplit("/", 1)[1])
    _json(client.post(path + "/reconciliations", headers=auth, json=payload))
    book_id = int(entry["book_id"])
    cases = [
        "坏", 123, ["坏"],
        {"tx_id": tx["id"]},
        {"tx_id": [tx["id"]], "book_id": book_id},
    ]
    for index, dirty in enumerate(cases):
        db.add(SharedCardRecon(
            id=-930400 - index, book_id=book_id, card_id=card_id,
            kind="OWNER", group_key=str(uuid.uuid4()), payload=dirty))
    db.commit()

    response = client.get(path + "/voucher-links", headers=auth)
    assert response.status_code == 200, response.text[:300]
