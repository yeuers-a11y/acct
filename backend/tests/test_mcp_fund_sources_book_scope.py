"""``list_fund_sources`` 的账套范围与「只认启用成员」契约。

**为什么要有这一组。** 这个工具原来不传账套，一次把**所有**有权账套的卡
全列出来（生产上是 15 本账 38 张卡）—— agent 挑错卡的概率远高于挑对。
用户 2026-11-17 拍板：``book_id`` 改成**必填**（这是契约红线的例外，
方案 §7 记了账），并且：

* 普通账户按这个账套过滤；
* 共享卡只在「这本账是它的**启用**成员」时命中；命中后 ``members``
  **完整列出全部启用成员**（不裁剪），``member_book_count`` 也按启用成员计；
* 停用成员既不参与命中，也不出现在 ``members`` 里 —— 否则会出现
  「member_book_count=2 却只列 1 条」这种自相矛盾的卡；
* 无权账套报 ``forbidden``，**不能返回空列表** —— 空列表会被读成
  「这本账没有资金卡」，那是错的结论。
"""
import asyncio
import uuid

import pytest

from app.mcp.server import mcp_server
from app.mcp.tools import books as detail, sharedcard
from app.models import Book, UserBook
from tests.mcp_helpers import call_tool, call_tool_expect_error, error_of, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _new_book(db, admin_user, name="第二本账"):
    from datetime import datetime, timezone

    from app.accounting.periods import create_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart

    tag = uuid.uuid4().hex[:8]
    b = Book(company_name=f"{name}{tag}", name=f"{name}{tag}",
             start_year=2026, start_month=1)
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=b.id, role="OWNER"))
    db.commit()
    db.refresh(b)
    return b


def _fake_cards(*cards):
    """只答卡列表：这个工具不读资金线。"""

    def fake(tc):
        return list(cards)

    return fake


def _card(card_id, *members):
    return {"id": card_id, "name": "工行卡", "bank_name": "工行",
            "account_no": "6222", "members": list(members)}


def _member(book_id, enabled=True, code="1002"):
    return {"book_id": book_id, "subject_code": code,
            "book_name": f"账套{book_id}", "enabled": enabled}


# --------------------------------------------------------------------- 必填


def test_book_id在schema上是必填的():
    tools = {tool.name: tool for tool in asyncio.run(mcp_server.list_tools())}
    assert tools["get_book_overview"].input_schema["required"] == ["book"]


def test_不传book_id在协议层直接参数错误():
    """不传 book **必须**报参数错误。"""
    result = asyncio.run(mcp_server.call_tool("get_book_overview", {}))
    assert result.is_error
    error = error_of(result)
    assert error["code"] == "bad_request"
    assert "book" in error["message"]


def test_没有权限的账套报forbidden不是空列表(db, plain_user, book):
    """空列表会被 agent 读成「这本账没有资金卡」—— 必须明说是没权限。"""
    outsider = make_principal(user_id=plain_user.id, username=plain_user.username)
    failure = call_tool_expect_error("get_book_overview", outsider, book=book.id, include=["fund_sources"])
    assert failure.code == "forbidden"


# --------------------------------------------------------------------- 账套过滤


def test_普通账户只列指定账套(db, book, admin_user, subjects, principal, monkeypatch):
    monkeypatch.setattr(sharedcard, "cards_of", _fake_cards())
    other = _new_book(db, admin_user)

    out = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])
    accounts = [row for row in out["fund_sources"] if row["kind"] == "ACCOUNT"]
    assert accounts, out
    assert {row["book_id"] for row in accounts} == {book.id}

    out_other = call_tool("get_book_overview", principal, book=other.id, include=["fund_sources"])
    assert {row["book_id"] for row in out_other["fund_sources"]} == {other.id}


# --------------------------------------------------------------------- 启用成员


def test_停用成员不命中也不出现在members(db, book, admin_user, subjects, principal,
                                   monkeypatch):
    """这张卡在本账的成员是停用的：本账看不到这张卡，科目照常当普通账户列出。"""
    other = _new_book(db, admin_user)
    monkeypatch.setattr(sharedcard, "cards_of", _fake_cards(
        _card(9, _member(book.id, enabled=False), _member(other.id, enabled=True))))

    out = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])
    ids = {row["id"] for row in out["fund_sources"]}
    assert "shared_card:9" not in ids
    # 停用成员不能替本账把科目藏起来
    assert f"account:{book.id}:{subjects['1002'].id}" in ids

    # 另一本账看：卡命中，且只列启用成员（停用的那条不出现）
    out_other = call_tool("get_book_overview", principal, book=other.id, include=["fund_sources"])
    card = next(row for row in out_other["fund_sources"] if row["id"] == "shared_card:9")
    assert [m["book_id"] for m in card["members"]] == [other.id]
    assert card["member_book_count"] == 1


def test_跨账套卡命中后members全列不裁剪(db, book, admin_user, subjects, principal,
                                   monkeypatch):
    """用户明确选了全列：看得出这张卡还连着哪本账。"""
    other = _new_book(db, admin_user)
    monkeypatch.setattr(sharedcard, "cards_of", _fake_cards(
        _card(7, _member(book.id), _member(other.id))))

    out = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])
    card = next(row for row in out["fund_sources"] if row["id"] == "shared_card:7")
    assert {m["book_id"] for m in card["members"]} == {book.id, other.id}
    assert card["member_book_count"] == 2
    assert f"account:{book.id}:{subjects['1002'].id}" not in {
        row["id"] for row in out["fund_sources"]}
    assert "fund_sources[]" in detail._DESC_BOOK_OVERVIEW
    assert not any("完整列出全部启用成员" in note for note in out["notes"])


def test_没有共享卡时不印共享卡的解释(db, book, admin_user, subjects, principal,
                              monkeypatch):
    monkeypatch.setattr(sharedcard, "cards_of", _fake_cards())

    out = call_tool("get_book_overview", principal, book=book.id, include=["fund_sources"])
    assert not any(row["kind"] == "SHARED_CARD" for row in out["fund_sources"]), out
    notes = "".join(out["notes"])
    assert "完整列出全部启用成员" not in notes, notes
    assert "登记在共享卡上的科目不再单独列出" not in notes, notes
    assert "卡只有一份对账单" not in notes, notes
    assert "fund_sources[]" in detail._DESC_BOOK_OVERVIEW
    assert notes == "", notes
