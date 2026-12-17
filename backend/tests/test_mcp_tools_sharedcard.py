"""共享卡的 MCP 工具：卡清单、银行资金线、账面资金线、候选匹配与两侧差异。

**这一组用例盯的是三件事**

1. **AI 真的能拿到那两条线** —— 不是拿一份快照凑数，而是从共享卡那里读回来的
   真数据（银行侧按银行时间、账面侧带每笔之后的余额）。
2. **口径没走样** —— 金额是字符串、余额在整条线上算、账面侧未记账的分录也在
   线上、两侧的「不能直接相减」写进了 ``notes[]``。
3. **看不见别人的卡** —— MCP 令牌绑的是**用户**，共享卡归创建它的账号所有；
   另一个用户的令牌读这张卡，读到的应当是「不存在」，而不是别人的流水。

**共享卡已经内化进宿主**（从前是插件）：这组用例不再安装任何插件包 ——
MCP 工具直接读宿主自己的 :mod:`app.sharedcard.service`，授权落在
``sharedcard_access`` 那张表上。
"""
from __future__ import annotations

import json
import pathlib
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import BaseModel
from sqlalchemy import select

from app.core.config import settings
from app.models.accounting import Subject
from app.models.book import Book
from app.models.system import UserBook
from app.mcp.asgi import PRINCIPAL_KEY
from app.mcp.auth import McpPrincipal
from app.mcp.tools import books, fund_line as detail, sharedcard
from app.sharedcard import service
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import _normalize_call_args, error_of

REPO = pathlib.Path(__file__).resolve().parents[2]
FIXTURES = REPO / "backend" / "tests" / "fixtures" / "statements"

#: 用哪份真实银行样例：5 行，收入支出都有，不是 PDF（不依赖 OCR 夹具）。
SAMPLE = "cmbc_xlsx.xlsx"


def _json(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def shared(db, admin_user):
    """共享卡的路由前缀，并给这个账号开通共享卡授权。

    从前这一步是「把磁盘上那份插件装上、按插件 id 授权、重启运行时」；
    内化之后授权就是 ``sharedcard_access`` 里的一行。
    """
    from app.sharedcard.access import grant_sharedcard_access

    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    return "/api/sharedcard"


@pytest.fixture
def books2(db, admin_user):
    """两个账套，各用**不同的现金科目** —— 同一张卡在不同账套编码不同。"""
    from app.accounting.periods import create_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart

    books = []
    for index in range(2):
        tag = uuid.uuid4().hex[:8]
        book = Book(company_name=f"MCP共享卡公司{tag}", name=f"MCP共享账套{index + 1}",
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


@pytest.fixture
def cash_subjects(db, books2):
    """两个账套各自的现金科目（100203 / 100206）。"""
    out = []
    for index, book in enumerate(books2):
        parent = db.scalar(select(Subject).where(
            Subject.book_id == book.id, Subject.year == book.start_year,
            Subject.code == "1002"))
        parent.is_leaf = False
        db.flush()
        code = f"1002{index + 3:02d}"
        subject = Subject(book_id=book.id, year=book.start_year, code=code,
                          name=f"银行存款{index + 1}", parent_id=parent.id,
                          level=parent.level + 1, category=parent.category,
                          direction="DEBIT", is_leaf=True, active=True)
        db.add(subject)
        db.flush()
        out.append({"book": book, "cash": subject})
    db.commit()
    return out


# --------------------------------------------------------------------------- MCP 上下文

def _ctx(principal: McpPrincipal) -> Context:
    request = __import__("starlette.requests", fromlist=["Request"]).Request({
        "type": "http", "method": "POST", "path": "/api/mcp", "headers": [],
        "state": {PRINCIPAL_KEY: principal},
    })
    req_ctx = ServerRequestContext(
        session=None, lifespan_context=None, protocol_version="2025-06-18",
        method="tools/call", request=request,
    )
    return Context(request_context=req_ctx)


@pytest.fixture
def principal(admin_user):
    return McpPrincipal(user_id=admin_user.id, username=admin_user.username,
                        token_id=0, token_name="test")


@pytest.fixture
def ctx(principal):
    return _ctx(principal)


def _call(fn, **kwargs):
    ctx = kwargs.pop("ctx", None)
    norm = _normalize_call_args(fn.__name__, fn, kwargs)
    if ctx is not None:
        norm["ctx"] = ctx
    result = fn(**norm)
    if isinstance(result, CallToolResult):
        return result
    if isinstance(result, BaseModel):
        return result.model_dump()
    return result




#: 数一数某张表被读了几次（只读探针，不改任何行为）。
@contextmanager
def _count_table_reads(fragment: str):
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


# --------------------------------------------------------------------------- 用例

def _card_with_members(shared, client, auth, cash_subjects, name="MCP共享卡"):
    card_id = _json(client.post(shared + "/cards", headers=auth,
                                json={"name": name}))["card"]["id"]
    for item in cash_subjects:
        _json(client.post(shared + f"/cards/{card_id}/members", headers=auth, json={
            "book_id": item["book"].id, "subject_code": item["cash"].code}))
    return card_id


def _upload(shared, client, auth, card_id):
    data = (FIXTURES / SAMPLE).read_bytes()
    return _json(client.post(shared + f"/cards/{card_id}/statements", headers=auth,
                             files={"files": (SAMPLE, data, "application/octet-stream")}))


def test_卡清单只列自己的卡(shared, client, auth, ctx, books2, cash_subjects):
    """MCP 令牌绑的是**用户** —— 它看到的共享卡就是那个用户自己的卡。"""
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    body = _call(books.get_book_overview, ctx=ctx, book=books2[0].id, include=["fund_sources"])
    source_id = f"shared_card:{card_id}"
    source = next(item for item in body["fund_sources"] if item["id"] == source_id)
    assert source["name"] == "MCP共享卡", source
    # 成员账套与登记科目一起给出来 —— AI 才知道这条线跨了几本账。
    assert source["member_book_count"] == 2, source
    assert {m["book_id"] for m in source["members"]} == {b.id for b in books2}, source


def test_卡清单不读工作台的归属表(shared, client, auth, ctx, books2, cash_subjects):
    """MCP 卡清单只要卡、成员与「有没有对账单」—— 不读待复核角标的归属表。

    归属表是这个查询里最大的一组行（每份对账单的每一行一条）。工作台要
    「已归属 / 待复核」角标才读它；MCP 的 ``list_fund_sources`` 不展示这个数，
    每次会话都白读一遍是纯损耗。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    _upload(shared, client, auth, card_id)  # 有对账单才有归属行可读
    with _count_table_reads("sharedcard_alloc") as reads:
        body = _call(books.get_book_overview, ctx=ctx, book=books2[0].id, include=["fund_sources"])
    assert any(item["id"] == f"shared_card:{card_id}" for item in body["fund_sources"])
    assert not reads, f"列资金卡读了归属表：{reads}"


def test_银行资金线读得到且余额在整条线上算(shared, client, auth, ctx, books2, cash_subjects):
    """银行侧：**多份来源合并成一笔**，按银行时间排列，余额不是拿一页滚出来的。"""
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    uploaded = _upload(shared, client, auth, card_id)
    assert uploaded["rows"] == 5, uploaded

    body = _call(detail.get_fund_line, ctx=ctx, source_id=f"shared_card:{card_id}")
    assert body["total"] == 5, body
    assert len(body["rows"]) == 5, body
    row = body["rows"][0]
    assert row["amount"] and isinstance(row["amount"], str), row
    assert row["direction"] in ("IN", "OUT"), row
    # 余额链是通的（这份样例的 5 行本身是连续的）。
    assert body["summary"]["chain_status"] == "OK", body["summary"]
    # 合计与逐行的加总一致。
    income = sum((Decimal(r["amount"]) for r in body["rows"] if r["direction"] == "IN"), Decimal("0"))
    expense = sum((Decimal(r["amount"]) for r in body["rows"] if r["direction"] == "OUT"), Decimal("0"))
    assert Decimal(body["summary"]["income_total"]) == income
    assert Decimal(body["summary"]["expense_total"]) == expense
    # 口径字段明确标注银行侧，工具说明写清 bank/book/both 三侧口径。
    assert body["side"] == "bank", body
    assert "银行流水" in detail._DESC_FUND_LINE and "账面明细" in detail._DESC_FUND_LINE


def test_账面资金线带每笔之后的余额(shared, client, auth, ctx, books2, cash_subjects):
    """账面侧：逐笔分录 + 每笔之后该科目在本账的余额。"""
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    _upload(shared, client, auth, card_id)
    body = _call(detail.get_fund_line, ctx=ctx, card_id=card_id, side="book")
    # 这份样例没有配套的凭证，所以账面侧是空的 —— 但**形状**要对：
    # 期间、成员、汇总都在，AI 才认得出这是一条线。
    assert body["members"], body
    assert body["book_summary"]["entry_count"] == 0, body["book_summary"]
    # 口径（登记科目、差额不等于错账、方向）都在工具说明里，回包不再复述；
    # 空范围只解释这一次为什么是空的。
    assert "登记科目" in detail._DESC_FUND_LINE
    assert "不等于错账结论" in detail._DESC_FUND_LINE
    assert any("没有账面分录" in note for note in body["notes"]), body["notes"]
    # **有对账单时不能说「银行侧是空的」** —— 那句话只在真没上传对账单时说。
    assert body["bank_available"] is True, body
    assert not any("没有可读的对账单流水" in note for note in body["notes"]), body["notes"]


def test_没有对账单的卡也能读账面明细账(shared, client, auth, ctx, db, admin_user,
                                      books2, cash_subjects):
    """**没有上传过对账单**，AI 也读得到这张卡的账面明细账。

    账面侧取的是**账上那一本**，与银行原件无关。以前这条工具挂在工作台模型
    上，而工作台没有银行流水就整片算不出来 —— 于是 AI 读不到「把某几本账的
    某几个科目连起来形成账面明细账」这件事。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    first = cash_subjects[0]
    maker = build_voucher_factory(db, first["book"], admin_user)
    # **带角分**：整元金额挡不住「丢分 / 四舍五入到元」那类错。
    amount = Decimal("1234.56")
    maker("2026-09-15", dr=[(first["cash"].code, amount, "记卡上的收款")],
          cr=[("2202", amount, "记卡上的收款")])
    # 第二笔只验余额是**滚出来的**，不是回显本笔金额。
    maker("2026-09-16", dr=[(first["cash"].code, Decimal("0.44"), "第二笔")],
          cr=[("2202", Decimal("0.44"), "第二笔")])

    body = _call(detail.get_fund_line, ctx=ctx, card_id=card_id, side="book")
    assert len(body["book_rows"]) == 2, body
    row = body["book_rows"][0]
    assert row["period"] == "2026-09", row
    assert row["summary"] == "记卡上的收款", row
    assert row["direction"] == "DEBIT", row
    assert row["amount"] == "1234.56", row
    assert row["book_balance"] == "1234.56", row
    assert body["book_rows"][1]["amount"] == "0.44", body["book_rows"][1]
    assert body["book_rows"][1]["book_balance"] == "1235.00", body["book_rows"][1]
    # **银行侧是空的** —— 得说清「没有可对的对象」，别让 AI 以为核对过了。
    assert body["bank_available"] is False, body
    assert any("没有可读的对账单流水" in note for note in body["notes"]), body["notes"]


def test_读别人的卡读不到(db, shared, client, auth, ctx, admin_user, plain_user,
                          books2, cash_subjects):
    """**共享卡归创建它的账号所有** —— 另一个用户的令牌读它，读到的应当是「不存在」。

    两种「读不到」要分开验：

    1. **没有共享卡授权** ⇒ 共享卡本身不可用（宿主那道闸）；
    2. **有共享卡授权、但卡不是他的** ⇒ 卡不存在（归属那道闸）。

    第 2 条才是「共享卡私有」这件事本身 —— 第 1 条与它无关。
    """
    from app.sharedcard.access import grant_sharedcard_access

    card_id = _card_with_members(shared, client, auth, cash_subjects)
    _upload(shared, client, auth, card_id)

    other = McpPrincipal(user_id=plain_user.id, username=plain_user.username,
                          token_id=0, token_name="test")
    other_ctx = _ctx(other)
    # 清单现在必须指定账套 —— 给他一本账的只读授权，才谈得上「有权查看的普通账户」。
    db.add(UserBook(user_id=plain_user.id, book_id=books2[0].id, role="VIEWER"))
    db.commit()

    # 1) 没有共享卡授权时，清单仍返回用户有权查看的普通账户，并注明共享卡不可用。
    ungranted = _call(books.get_book_overview, ctx=other_ctx, book=books2[0].id, include=["fund_sources"])
    assert any("共享卡" in note for note in ungranted["notes"]), ungranted
    assert f"shared_card:{card_id}" not in [item["id"] for item in ungranted["fund_sources"]]

    # 2) 给了共享卡授权之后，他能用了 —— 但**这张卡不是他的**。
    grant_sharedcard_access(db, plain_user.id, granted_by=admin_user.id)

    body = _call(books.get_book_overview, ctx=other_ctx, book=books2[0].id, include=["fund_sources"])
    assert f"shared_card:{card_id}" not in [source["id"] for source in body["fund_sources"]], body
    result = detail.get_fund_line(ctx=other_ctx, source=f"shared_card:{card_id}")
    error = error_of(result)
    assert error["code"] == "not_found", error
    # 文案要说清是「不存在或不属于你」，而不是「权限不足」——
    # 后者会让人以为换个账号就能看。
    assert "不属于你" in error["message"], error


# --------------------------------------------------------------------------- 可见范围与空卡


def _visible_card_principal(db, card_id, plain_user, books, admin_user):
    """把这张卡改成「所有人可见」，并让普通用户拥有**指定的那几本**成员账套。"""
    from app.models.sharedcard import SharedCardCard
    from app.sharedcard.access import grant_sharedcard_access

    card = db.get(SharedCardCard, card_id)
    card.visible_to_all = True
    grant_sharedcard_access(db, plain_user.id, granted_by=admin_user.id)
    for book in books:
        db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="OWNER"))
    db.commit()
    return McpPrincipal(user_id=plain_user.id, username=plain_user.username,
                        token_id=0, token_name="test")


def test_别人可见的卡上按account查也要改道(db, shared, client, auth, admin_user,
                                       plain_user, books2, cash_subjects):
    """**「能看见这张卡」与「这个科目在哪张卡上」必须是同一个判据。**

    主人打开「所有人可见」、而我又拥有它**全部成员账套**时，我能看见这张卡：
    ``list_fund_sources`` 只列 ``shared_card:<id>``（普通账户被成员关系吃掉，
    不再单列）。这时拿 ``account:<账套>:<科目>`` 去查，**必须同样改道**回整张卡。

    从前改道那一处只认 ``owner_user_id == 我``，于是同一件事实两个工具两种
    口径：清单说「这是共享卡」，资金线却静默回一本账的对账单 —— 正是改道
    要避免的「照着半本账下结论」。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    other = _visible_card_principal(db, card_id, plain_user, books2, admin_user)
    ctx_other = _ctx(other)
    item = cash_subjects[0]

    listing = _call(books.get_book_overview, ctx=ctx_other, book=item["book"].id, include=["fund_sources"])
    ids = [source["id"] for source in listing["fund_sources"]]
    assert f"shared_card:{card_id}" in ids, ids
    assert f"account:{item['book'].id}:{item['cash'].id}" not in ids, ids

    body = _call(detail.get_fund_line, ctx=ctx_other,
                 source=f"account:{item['book'].id}:{item['cash'].id}")
    assert body["kind"] == "SHARED_CARD", body
    assert body["source_id"] == f"shared_card:{card_id}", body
    assert any("属于共享卡" in note for note in body["notes"]), body["notes"]


def test_只拥有部分成员账套就看不见这张卡(db, shared, client, auth, admin_user,
                                    plain_user, books2, cash_subjects):
    """**缺一本就看不见**：各账套合起来才是这张卡的完整数。

    只看得到一半成员的人拿到的是**半张卡**的流水 —— 那个视角本身就是错的，
    所以他既不该在清单里看到这张卡，也不该被改道过去（按普通账户读，并落进
    他自己那本账的口径）。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    # 两本成员账套里只给他第一本。
    other = _visible_card_principal(db, card_id, plain_user, books2[:1], admin_user)
    ctx_other = _ctx(other)
    item = cash_subjects[0]

    listing = _call(books.get_book_overview, ctx=ctx_other, book=item["book"].id, include=["fund_sources"])
    ids = [source["id"] for source in listing["fund_sources"]]
    assert f"shared_card:{card_id}" not in ids, ids
    assert f"account:{item['book'].id}:{item['cash'].id}" in ids, ids

    body = _call(detail.get_fund_line, ctx=ctx_other,
                 source=f"account:{item['book'].id}:{item['cash'].id}")
    assert body["kind"] == "ACCOUNT", body


def test_没有对账单的卡回空线而不是报错(shared, client, auth, ctx, books2, cash_subjects):
    """**「还没有流水」是事实，不是失败。**

    普通账户路径在没导入过对账单时回的是一条带说明的空线；共享卡路径从前
    直接 ``is_error=true``（页面那句「还没有银行流水可读」），agent 于是把
    「这张卡还没导入对账单」说成「查询失败」，还拿不到卡名与成员 —— 两种
    形状、同一种事实。现在两条路一致：``total=0`` + 一句「没有可读的流水」。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    body = _call(detail.get_fund_line, ctx=ctx, source=f"shared_card:{card_id}")
    assert body["kind"] == "SHARED_CARD", body
    assert body["total"] == 0 and body["rows"] == [], body
    assert body["summary"]["income_total"] == "0.00", body["summary"]
    assert body["summary"]["chain_status"] == "UNVERIFIABLE", body["summary"]
    assert body["name"] == "MCP共享卡", body
    assert any("没有可读的对账单流水" in note for note in body["notes"]), body["notes"]


# --------------------------------------------------------------------------- reconciled 的口径
#
# ``reconciled`` 是**核对组成员事实**：这笔在不在某个**有效的人工核对组**里
# （插件按组里的交易 / 分录 id 判定）。它与两侧余额是否相等、凭证是否记账
# **都无关** —— 说它是「已核销」会让人以为余额对平了；说 false 是「没核对过」
# 也不对：撤销过的组不算有效，可它历史上核对过。


def _stmt_rows(shared, client, auth, stmt_id):
    """这份对账单里的流水行（插件视角：IN 收钱 / OUT 付钱）。"""
    return _json(client.get(shared + f"/statements/{stmt_id}/rows", headers=auth,
                            params={"limit": 50}))["rows"]


@pytest.fixture
def 核对组素材(shared, client, auth, db, admin_user, books2, cash_subjects):
    """一张卡 + 一份对账单 + 账上两笔分录 —— 够拼一个**有效**的核对组。

    **真的走插件**：核对组是插件里的东西，宿主只负责把它读回来。建组走插件
    自己的接口（``/cards/{id}/reconciliations``），所以这条用例验的是「MCP
    原样保留插件算出来的标志」，不是「MCP 自己会算核对」。

    两笔**支出**流水 + 两张凭证（各一笔分录）进同一个组：组里多笔多凭证是
    常态，标志得逐笔给对。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    uploaded = _upload(shared, client, auth, card_id)
    rows = _stmt_rows(shared, client, auth, uploaded["statement_id"])
    # 金额故意不同 —— 两笔同额会让配对出歧义，用例就测不到「按 id 逐笔对」。
    outs = sorted((row for row in rows if row["direction"] == "OUT"),
                  key=lambda row: Decimal(str(row["amount"])))[:2]
    assert len(outs) == 2, rows
    maker = build_voucher_factory(db, cash_subjects[0]["book"], admin_user)
    for row in outs:
        value = Decimal(str(row["amount"]))
        maker("2026-08-31", dr=[("2202", value, "记卡上的支出")],
              cr=[(cash_subjects[0]["cash"].code, value, "记卡上的支出")])
    workspace = _json(client.get(shared + f"/cards/{card_id}/workspace", headers=auth))
    bank_ids, entry_ids = [], []
    for row in outs:
        tx = next(tx for tx in workspace["transactions"]
                  if any(src["row_id"] == row["id"] for src in tx["sources"]))
        entry = next(e for e in workspace["entries"]
                     if Decimal(e["amount"]) == Decimal(str(row["amount"])))
        assert entry["reference_ok"] is True, entry
        bank_ids.append(tx["id"])
        entry_ids.append(entry["id"])
    # 快照按插件自己的口径给（改了会被它挡下：这组已经变了）。
    bank_keys = ("id", "card_id", "tx_date", "tx_time", "direction",
                 "amount_cents", "balance_cents")
    entry_keys = ("id", "book_id", "voucher_id", "voucher_no", "voucher_date", "period",
                  "subject_code", "amount_cents", "direction", "summary", "voucher_status")
    txs = {tx["id"]: tx for tx in workspace["transactions"]}
    entries = {e["id"]: e for e in workspace["entries"]}
    payload = {
        "bank": bank_ids, "entries": entry_ids,
        "bank_snapshot": [{k: txs[i].get(k) for k in bank_keys} for i in bank_ids],
        "entry_snapshot": [{k: entries[e].get(k) for k in entry_keys} for e in entry_ids],
    }
    return {"card_id": card_id, "bank_ids": bank_ids, "entry_ids": entry_ids,
            "payload": payload}


def test_reconciled只认有效的核对组(核对组素材, shared, client, auth, ctx):
    """``reconciled`` = **在不在有效的人工核对组里**，两侧都要给对。

    三段走完：不在任何组 → 在有效组里 → **撤销之后又不在了**。
    撤销过的组不算有效（插件只收 ``active`` 的组），所以标志跟着回落。

    **false 必须留着** —— 键不能消失：键消失就成了「不知道」，与「不在组里」
    混成一件说不清的事。
    """
    case = 核对组素材
    card_id = case["card_id"]
    source_id = f"shared_card:{card_id}"

    # 1) 谁都不在任何核对组里：两侧都是 false，而且键都在。
    bank = _call(detail.get_fund_line, ctx=ctx, source=source_id)
    assert all(row["reconciled"] is False for row in bank["rows"]), bank["rows"]
    ledger = _call(detail.get_fund_line, ctx=ctx, card_id=card_id, side="book")
    assert all(row["reconciled"] is False for row in ledger["book_rows"]), ledger["book_rows"]

    # 2) 建一个**有效**的组：组里的两笔流水、两笔分录是 true，组外的仍是 false。
    group = _json(client.post(shared + f"/cards/{card_id}/reconciliations", headers=auth,
                              json=case["payload"]))
    bank = _call(detail.get_fund_line, ctx=ctx, source=source_id)
    flagged = {row["id"]: row["reconciled"] for row in bank["rows"]}
    assert all(flagged[tx_id] is True for tx_id in case["bank_ids"]), flagged
    assert sum(1 for value in flagged.values() if value is True) == 2, flagged
    ledger = _call(detail.get_fund_line, ctx=ctx, card_id=card_id, side="book")
    flagged_entries = {row["id"]: row["reconciled"] for row in ledger["book_rows"]}
    assert all(flagged_entries[entry_id] is True for entry_id in case["entry_ids"]), flagged_entries
    assert sum(1 for value in flagged_entries.values() if value is True) == 2, flagged_entries
    # 统一口径下账面行不再输出 posted / voucher_status
    assert all("posted" not in row and "voucher_status" not in row for row in ledger["book_rows"]), ledger["book_rows"]

    # 3) 撤销之后回到 false。
    _json(client.delete(shared + f"/cards/{card_id}/reconciliations/{group['id']}", headers=auth))
    bank = _call(detail.get_fund_line, ctx=ctx, source=source_id)
    assert all(row["reconciled"] is False for row in bank["rows"]), bank["rows"]
    ledger = _call(detail.get_fund_line, ctx=ctx, card_id=card_id, side="book")
    assert all(row["reconciled"] is False for row in ledger["book_rows"]), ledger["book_rows"]


def test_账面侧的说明说清reconciled与银行侧用哪个工具(shared, ctx, monkeypatch):
    """**说明要点名实际的工具口径** —— ``get_fund_line`` 统一覆盖银行/账面/双侧。

    这些是**静态口径**，只写在工具说明里；notes 只放这次调用特有的事实，
    不复述说明（否则每次回包都多背一遍同样的字）。
    """
    payload = {"card": {"id": 1}, "members": [], "periods": [], "bridges": [],
               "summary": {"chain_ok": True}, "issues": [], "rows": [],
               "page": 1, "page_size": 50, "total": 0}
    monkeypatch.setattr(service, "ledger_line", lambda *a, **k: payload)
    body = _call(detail.get_fund_line, ctx=ctx, card_id=1, side="book")
    assert "side='bank'" in detail._DESC_FUND_LINE, detail._DESC_FUND_LINE
    # reconciled 的口径写在说明里：核对组，不是余额对平。
    assert "核对组" in detail._DESC_FUND_LINE, detail._DESC_FUND_LINE
    assert not any("get_fund_line" in note for note in body["notes"]), body["notes"]


@pytest.mark.parametrize("bank_available, 说没有可读对账单", [
    (False, True), (True, False), (None, False),
])
def test_没有可读对账单这句话只在银行侧为空时说(shared, ctx, monkeypatch,
                                              bank_available, 说没有可读对账单):
    """**「没有可读的对账单」只在银行侧真的为空时说**。

    缺键是「不知道」，不是「空的」—— 不能当成后者说出去。

    这条只钉**条件与措辞**，不改条件本身（条件是对的）。
    """
    payload = {"card": {"id": 1}, "members": [], "periods": [], "bridges": [],
               "summary": {"chain_ok": True}, "issues": [], "rows": [],
               "page": 1, "page_size": 50, "total": 0}
    if bank_available is not None:
        payload["bank_available"] = bank_available
    monkeypatch.setattr(service, "ledger_line", lambda *a, **k: payload)
    body = _call(detail.get_fund_line, ctx=ctx, card_id=1, side="book")
    said = [note for note in body["notes"] if "没有可读的对账单流水" in note]
    assert bool(said) is 说没有可读对账单, body["notes"]
    # 缺键按「有」算 —— 对有对账单的卡说谎更糟。
    assert body["bank_available"] is (bank_available is not False), body


# --------------------------------------------------------------------------- 流水 ↔ 凭证的关联
#
# 关联就是**有效的人工核对组**：一条可以连着好几笔流水与好几张凭证
# （跨月容缺、跨账套核对都是这样）。两个方向都要查得到 —— 按流水查给回这一组
# 的全部凭证，按凭证查给回这一组的全部流水。做成一对一，就会把组里另一半
# 说成「没有」，而那是**说少**，比报错更难发现。


def test_流水与凭证的关联按任一方向查都给回整组(核对组素材, shared, client, auth, ctx):
    """**多对多**：一笔流水对着两张凭证，一张凭证对着两笔流水。"""
    case = 核对组素材
    card_id = case["card_id"]
    _json(client.post(shared + f"/cards/{card_id}/reconciliations", headers=auth,
                      json=case["payload"]))
    entries = case["payload"]["entry_snapshot"]
    voucher_ids = {item["voucher_id"] for item in entries}
    assert len(voucher_ids) == 2, entries

    body = _call(sharedcard.get_shared_card_links, ctx=ctx, card_id=card_id)
    assert body["total"] == 1, body
    link = body["links"][0]
    # 一组两笔流水、两张凭证 —— 两侧都给全。
    assert {row["id"] for row in link["bank"]} == set(case["bank_ids"]), link["bank"]
    assert {row["voucher_id"] for row in link["vouchers"]} == voucher_ids, link["vouchers"]
    # 计数是整组的，不是「一对一」拆出来的。
    assert body["counts"]["links"] == 1, body["counts"]
    assert body["counts"]["bank_rows"] == 2, body["counts"]
    assert body["counts"]["vouchers"] == 2, body["counts"]
    assert body["counts"]["offset_links"] == 0, body["counts"]
    # 金额是字符串；凭证没记账也照样在关联里，且不再输出 posted / voucher_status。
    assert all(isinstance(row["amount"], str) for row in link["vouchers"]), link["vouchers"]
    assert all("posted" not in row and "voucher_status" not in row
               for row in link["vouchers"]), link["vouchers"]

    # 按**一笔流水**查：整组都给回来，不只那一条。
    one = _call(sharedcard.get_shared_card_links, ctx=ctx,
                card_id=card_id, tx_id=case["bank_ids"][0])
    assert one["total"] == 1, one
    assert len(one["links"][0]["vouchers"]) == 2, one["links"][0]
    assert {row["id"] for row in one["links"][0]["bank"]} == set(case["bank_ids"]), one

    # 按**一张凭证**查：同样给回整组，两笔流水都在。
    target = entries[0]
    by_voucher = _call(sharedcard.get_shared_card_links, ctx=ctx,
                       card_id=card_id, voucher_id=target["voucher_id"])
    assert by_voucher["total"] == 1, by_voucher
    assert {row["id"] for row in by_voucher["links"][0]["bank"]} == set(case["bank_ids"])

    # 按账面习惯（账套 + 凭证号）也查得到。
    by_no = _call(sharedcard.get_shared_card_links, ctx=ctx, card_id=card_id,
                  book=target["book_id"], voucher_no=target["voucher_no"])
    assert by_no["total"] == 1, by_no

    # 关联只认**已经记下来的**：撤销之后就不再是关联。
    _json(client.delete(shared + f"/cards/{card_id}/reconciliations/{link['id']}",
                        headers=auth))
    assert _call(sharedcard.get_shared_card_links, ctx=ctx,
                 card_id=card_id)["total"] == 0


def test_没有关联不等于账上没有凭证(核对组素材, ctx):
    """没有核对关系 ≠ 账上没有凭证 —— 这句话丢了，agent 会说「这张卡没有凭证」。"""
    body = _call(sharedcard.get_shared_card_links, ctx=ctx,
                 card_id=核对组素材["card_id"])
    assert body["total"] == 0, body
    assert any("不等于" in note and "凭证" in note for note in body["notes"]), body["notes"]
    # 这张卡有对账单：空的是「关联」，不是「流水」。
    assert body["bank_available"] is True, body


def test_按凭证号查必须给账套(核对组素材, ctx):
    """凭证号在同一本账的不同期间可能重复 —— 不带账套就成了撞运气的查询。"""
    result = sharedcard.get_shared_card_links(
        ctx=ctx, card_id=核对组素材["card_id"], voucher_no="记-0002")
    error = error_of(result)
    assert error["code"] == "bad_request", error


# --------------------------------------------------------------------------- 建立关联
#
# 写路径：默认关；打开后写的是**插件的核对组**，校验走页面那一条确认路径。

@pytest.fixture
def 写令牌(db, admin_user):
    """一枚**当前有效**的令牌。

    直接写业务数据要求「令牌是本人现在在用的那枚」—— token_id=0 的测试主体
    过不了这道闸，所以这里真造一行。
    """
    from app.models.mcp import McpToken

    row = McpToken(user_id=admin_user.id, name="MCP 写测试",
                   token_hash=uuid.uuid4().hex + uuid.uuid4().hex)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _ctx(McpPrincipal(user_id=admin_user.id, username=admin_user.username,
                             token_id=row.id, token_name=row.name))

def test_建关联默认关着(ctx, monkeypatch):
    """默认关：工具在清单里，但调用被拒 —— 与 modify_report 同一套灰度。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", False)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    error = error_of(sharedcard.manage_shared_card_links(
        ctx=ctx, card_id=1, action="link", tx_ids=[], entry_ids=[1]))
    assert error["code"] == "forbidden", error
    assert "MCP_SHAREDCARD_WRITES_ENABLED" in error["message"], error


def test_总开关停掉建关联(ctx, monkeypatch):
    """``mcp_proposals_kill_switch`` 是「停掉 MCP 全部写入」的总开关。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", True)
    error = error_of(sharedcard.manage_shared_card_links(
        ctx=ctx, card_id=1, action="link", tx_ids=[], entry_ids=[1]))
    assert error["code"] == "forbidden", error
    assert "紧急关闭" in error["message"], error


def test_没有分录不成一组(写令牌, monkeypatch):
    """纯流水没有「配对」这回事 —— 核对组必须有凭证那一侧。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    error = error_of(sharedcard.manage_shared_card_links(
        ctx=写令牌, card_id=1, action="link", tx_ids=["tx-1"], entry_ids=[]))
    assert error["code"] == "bad_request", error


def test_建出来的就是一条真核对组且双向都查得到(
        核对组素材, shared, client, auth, 写令牌, monkeypatch):
    """写进去的是插件的核对组本身：撤销之后回查为 0，不是只回一张回执。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    case = 核对组素材
    card_id = case["card_id"]
    body = _call(sharedcard.manage_shared_card_links, ctx=写令牌, card_id=card_id,
                 action="link", tx_ids=case["bank_ids"], entry_ids=case["entry_ids"])
    assert body["ok"] is True, body
    assert body["group_id"], body

    links = _call(sharedcard.get_shared_card_links,
                  ctx=写令牌, card_id=card_id, tx_id=case["bank_ids"][0])
    assert links["total"] == 1, links
    link = links["links"][0]
    assert {row["id"] for row in link["bank"]} == set(case["bank_ids"])
    assert {row["entry_id"] for row in link["vouchers"]} == set(case["entry_ids"])

    _json(client.delete(
        shared + f"/cards/{card_id}/reconciliations/{body['group_id']}",
        headers=auth))
    assert _call(sharedcard.get_shared_card_links,
                 ctx=写令牌, card_id=card_id,
                 tx_id=case["bank_ids"][0])["total"] == 0


def test_两侧不等没写原因整组被拒(核对组素材, 写令牌, monkeypatch):
    """差额容许存在，但不许悄悄存在 —— 校验是插件那一份，MCP 原样转达。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    case = 核对组素材
    error = error_of(sharedcard.manage_shared_card_links(
        ctx=写令牌, card_id=case["card_id"], action="link",
        tx_ids=case["bank_ids"], entry_ids=case["entry_ids"][:1]))
    assert error["code"] == "bad_request", error
    assert "容缺原因" in error["message"], error


def test_流水不存在时整组不写入(核对组素材, 写令牌, monkeypatch):
    """来源变了就整组不写 —— 不会有「半组」。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    case = 核对组素材
    error = error_of(sharedcard.manage_shared_card_links(
        ctx=写令牌, card_id=case["card_id"], action="link",
        tx_ids=["tx-不存在"], entry_ids=case["entry_ids"]))
    assert error["code"] == "bad_request", error
    assert "不存在" in error["message"], error


# --------------------------------------------------------------------------- 撤销关联
#
# **要改动关联关系，做法是「先撤后建」**：撤销是**整组**的 —— 组里的流水与
# 分录一起回到「待核对」，凭证一个都不动。撤销过的组再撤一次要被拒，不能
# 静默成功（agent 会以为撤掉的是另一组）。

def test_撤销关联默认关着(ctx, monkeypatch):
    """撤销与建立共用同一个开关 —— 默认关，调用被拒。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", False)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    error = error_of(sharedcard.manage_shared_card_links(
        ctx=ctx, card_id=1, action="unlink", group_id=1))
    assert error["code"] == "forbidden", error
    assert "MCP_SHAREDCARD_WRITES_ENABLED" in error["message"], error


def test_撤销整组后回到待核对且能按新关系重建(
        核对组素材, shared, client, auth, 写令牌, monkeypatch):
    """撤掉的是**整组核对记录**：关联没了、凭证还在，之后能按新组合重建。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    case = 核对组素材
    card_id = case["card_id"]
    group = _json(client.post(shared + f"/cards/{card_id}/reconciliations",
                              headers=auth, json=case["payload"]))

    body = _call(sharedcard.manage_shared_card_links,
                 ctx=写令牌, card_id=card_id, action="unlink", group_id=group["id"])
    assert body["ok"] is True, body
    assert body["group_id"] == group["id"], body
    # 组已经没了，之后回查不到它 —— 回执必须把撤掉的内容带回来。
    assert set(body["bank_ids"]) == set(case["bank_ids"]), body
    assert set(body["entry_ids"]) == set(case["entry_ids"]), body
    assert body["difference"] == "0.00", body

    # 关联没了，两边都回到「待核对」。
    assert _call(sharedcard.get_shared_card_links,
                 ctx=写令牌, card_id=card_id)["total"] == 0
    ledger = _call(detail.get_fund_line,
                   ctx=写令牌, card_id=card_id, side="book")
    assert all(row["reconciled"] is False for row in ledger["book_rows"]), ledger["book_rows"]
    # **凭证一个都没动**：分录还在账上，只是不再属于任何组。
    assert {row["id"] for row in ledger["book_rows"]} >= set(case["entry_ids"]), ledger["book_rows"]

    # 按新关系重建：只连第一对（素材里按金额一一配对，差额为 0）。
    rebuilt = _call(sharedcard.manage_shared_card_links,
                    ctx=写令牌, card_id=card_id, action="link",
                    tx_ids=case["bank_ids"][:1], entry_ids=case["entry_ids"][:1])
    assert rebuilt["ok"] is True, rebuilt
    assert rebuilt["group_id"] != group["id"], rebuilt
    links = _call(sharedcard.get_shared_card_links,
                  ctx=写令牌, card_id=card_id)
    assert links["total"] == 1, links
    assert {row["id"] for row in links["links"][0]["bank"]} == set(case["bank_ids"][:1])
    assert {row["entry_id"] for row in links["links"][0]["vouchers"]} == set(case["entry_ids"][:1])


def test_撤销已撤销的组会被拒(核对组素材, shared, client, auth, 写令牌, monkeypatch):
    """撤两次不能静默成功 —— 第二次也许指的是另一组。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    card_id = 核对组素材["card_id"]
    group = _json(client.post(shared + f"/cards/{card_id}/reconciliations",
                              headers=auth, json=核对组素材["payload"]))
    _call(sharedcard.manage_shared_card_links,
          ctx=写令牌, card_id=card_id, action="unlink", group_id=group["id"])
    error = error_of(sharedcard.manage_shared_card_links(
        ctx=写令牌, card_id=card_id, action="unlink", group_id=group["id"]))
    assert error["code"] == "bad_request", error
    assert "已撤销" in error["message"], error


def test_MCP支持收入与支出同组按净额抵平(
        shared, client, auth, db, admin_user, cash_subjects, 写令牌, monkeypatch):
    """MCP 建关联也要能把收入与支出放进同一组按净额抵平（direction=MIXED）。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    uploaded = _upload(shared, client, auth, card_id)
    rows = _stmt_rows(shared, client, auth, uploaded["statement_id"])
    tx_out_row = next(r for r in rows if r["direction"] == "OUT" and Decimal(str(r["amount"])) == Decimal("9780"))
    tx_in_row = next(r for r in rows if r["direction"] == "IN" and Decimal(str(r["amount"])) == Decimal("7401"))
    net = Decimal("9780") - Decimal("7401")
    book = cash_subjects[0]["book"]
    cash_code = cash_subjects[0]["cash"].code
    voucher = build_voucher_factory(db, book, admin_user)(
        "2026-08-31", dr=[("2202", net, "净额支出")], cr=[(cash_code, net, "净额支出")])
    workspace = _json(client.get(shared + f"/cards/{card_id}/workspace", headers=auth))
    tx_out = next(t for t in workspace["transactions"]
                  if any(s["row_id"] == tx_out_row["id"] for s in t["sources"]))
    tx_in = next(t for t in workspace["transactions"]
                 if any(s["row_id"] == tx_in_row["id"] for s in t["sources"]))
    entry = next(e for e in workspace["entries"] if e["voucher_id"] == voucher.id)

    created = _call(sharedcard.manage_shared_card_links,
                    ctx=写令牌, card_id=card_id, action="link",
                    tx_ids=[tx_out["id"], tx_in["id"]],
                    entry_ids=[entry["id"]])
    assert created["ok"] is True, created
    assert created["direction"] == "MIXED", created
    assert created["amount"] == "2379.00", created
    assert created["voucher_amount"] == "2379.00", created
    assert created["difference"] == "0.00", created

    links = _call(sharedcard.get_shared_card_links,
                  ctx=写令牌, card_id=card_id, tx_id=tx_in["id"])
    assert links["total"] == 1
    assert links["links"][0]["direction"] == "MIXED"


def test_MCP支持无银行流水的账面侧容缺核对与后续补流水(
        shared, client, auth, db, admin_user, cash_subjects, 写令牌, monkeypatch):
    """MCP 侧 tx_ids=[] 时，一批借贷净额非零的凭证写明原因即可先建容缺组，再传 group_id 补流水抵平。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    book = cash_subjects[0]["book"]
    cash_code = cash_subjects[0]["cash"].code
    maker = build_voucher_factory(db, book, admin_user)
    # 拆成两笔借方凭证合计 7,401（正好等于对账单里的 IN 7,401）
    v1 = maker("2026-08-10", dr=[(cash_code, Decimal("3000"), "预记收款1")],
               cr=[("2202", Decimal("3000"), "预记收款1")])
    v2 = maker("2026-08-20", dr=[(cash_code, Decimal("4401"), "预记收款2")],
               cr=[("2202", Decimal("4401"), "预记收款2")])

    # 尚无任何对账单时，也能先读账面线并建账面侧容缺组
    ledger = _call(detail.get_fund_line, ctx=写令牌, card_id=card_id, side="book")
    assert ledger["bank_available"] is False
    e1 = next(r for r in ledger["book_rows"] if r["voucher_id"] == v1.id)
    e2 = next(r for r in ledger["book_rows"] if r["voucher_id"] == v2.id)

    # 未写原因被拒
    err = error_of(sharedcard.manage_shared_card_links(
        ctx=写令牌, card_id=card_id, action="link", tx_ids=[], entry_ids=[e1["id"], e2["id"]]))
    assert err["code"] == "bad_request", err
    assert "容缺原因" in err["message"], err

    # 写明原因后成组
    created = _call(sharedcard.manage_shared_card_links,
                    ctx=写令牌, card_id=card_id, action="link",
                    tx_ids=[], entry_ids=[e1["id"], e2["id"]],
                    note="尚未导入银行对账单，先将两笔收款凭证归入同组")
    assert created["ok"] is True, created
    assert created["direction"] == "IN", created
    assert created["amount"] == "0.00", created
    assert created["voucher_amount"] == "7401.00", created
    assert created["difference"] == "-7401.00", created
    assert created["bank_ids"] == []
    assert set(created["entry_ids"]) == {e1["id"], e2["id"]}

    # 无对账单状态下也能回查到这条纯账面容缺关联，且不计入 offset_links
    links = _call(sharedcard.get_shared_card_links, ctx=写令牌, card_id=card_id)
    assert links["bank_available"] is False
    assert links["total"] == 1
    assert links["counts"]["offset_links"] == 0
    assert links["links"][0]["id"] == created["group_id"]

    # 后续导入对账单后，传 group_id 补流水抵平
    uploaded = _upload(shared, client, auth, card_id)
    rows = _stmt_rows(shared, client, auth, uploaded["statement_id"])
    tx_in_row = next(r for r in rows if r["direction"] == "IN" and Decimal(str(r["amount"])) == Decimal("7401"))
    ws = _json(client.get(shared + f"/cards/{card_id}/workspace", headers=auth))
    tx_in = next(t for t in ws["transactions"]
                 if any(s["row_id"] == tx_in_row["id"] for s in t["sources"]))

    topped = _call(sharedcard.manage_shared_card_links,
                   ctx=写令牌, card_id=card_id, action="link",
                   tx_ids=[tx_in["id"]], entry_ids=[e1["id"], e2["id"]],
                   group_id=created["group_id"])
    assert topped["ok"] is True, topped
    assert topped["group_id"] == created["group_id"]
    assert topped["amount"] == "7401.00"
    assert topped["difference"] == "0.00"
    assert topped["bank_ids"] == [tx_in["id"]]


def test_MCP支持合并多个容缺组为更大的容缺组并继续补流水(
        shared, client, auth, db, admin_user, cash_subjects, 写令牌, monkeypatch):
    """MCP 侧传 merge_group_ids 可将多个容缺组合并成更大的容缺组（自动沿用原因），后续继续补流水。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    book = cash_subjects[0]["book"]
    cash_code = cash_subjects[0]["cash"].code
    maker = build_voucher_factory(db, book, admin_user)
    v1 = maker("2026-08-10", dr=[(cash_code, Decimal("2000"), "拆组1")],
               cr=[("2202", Decimal("2000"), "拆组1")])
    v2 = maker("2026-08-15", dr=[(cash_code, Decimal("5401"), "拆组2")],
               cr=[("2202", Decimal("5401"), "拆组2")])

    ledger = _call(detail.get_fund_line, ctx=写令牌, card_id=card_id, side="book")
    e1 = next(r for r in ledger["book_rows"] if r["voucher_id"] == v1.id)
    e2 = next(r for r in ledger["book_rows"] if r["voucher_id"] == v2.id)

    g1 = _call(sharedcard.manage_shared_card_links, ctx=写令牌, card_id=card_id,
               action="link", tx_ids=[], entry_ids=[e1["id"]], note="原因A")
    g2 = _call(sharedcard.manage_shared_card_links, ctx=写令牌, card_id=card_id,
               action="link", tx_ids=[], entry_ids=[e2["id"]], note="原因B")

    # 不能同时传 group_id 与 merge_group_ids
    conflict_err = error_of(sharedcard.manage_shared_card_links(
        ctx=写令牌, card_id=card_id, action="link", tx_ids=[], entry_ids=[],
        group_id=g1["group_id"], merge_group_ids=[g1["group_id"], g2["group_id"]]))
    assert conflict_err["code"] == "bad_request", conflict_err

    # 合并两个容缺组（不传 note -> 自动沿用原因A；原因B），合并后仍为容缺组（-7401.00）
    merged = _call(sharedcard.manage_shared_card_links,
                   ctx=写令牌, card_id=card_id, action="link",
                   tx_ids=[], entry_ids=[],
                   merge_group_ids=[g1["group_id"], g2["group_id"]])
    assert merged["ok"] is True, merged
    assert merged["direction"] == "IN"
    assert merged["amount"] == "0.00"
    assert merged["voucher_amount"] == "7401.00"
    assert merged["difference"] == "-7401.00"
    assert set(merged["entry_ids"]) == {e1["id"], e2["id"]}
    assert "原因A" in merged["note"] and "原因B" in merged["note"]

    # 回查只有合并后的这 1 组生效
    links = _call(sharedcard.get_shared_card_links, ctx=写令牌, card_id=card_id)
    assert links["total"] == 1
    assert links["links"][0]["id"] == merged["group_id"]

    # 导入对账单后，对该合并后的大容缺组直接补流水核平
    uploaded = _upload(shared, client, auth, card_id)
    rows = _stmt_rows(shared, client, auth, uploaded["statement_id"])
    tx_in_row = next(r for r in rows if r["direction"] == "IN" and Decimal(str(r["amount"])) == Decimal("7401"))
    ws = _json(client.get(shared + f"/cards/{card_id}/workspace", headers=auth))
    tx_in = next(t for t in ws["transactions"]
                 if any(s["row_id"] == tx_in_row["id"] for s in t["sources"]))

    settled = _call(sharedcard.manage_shared_card_links,
                    ctx=写令牌, card_id=card_id, action="link",
                    tx_ids=[tx_in["id"]], entry_ids=[],
                    group_id=merged["group_id"])
    assert settled["ok"] is True, settled
    assert settled["difference"] == "0.00"
    assert settled["bank_ids"] == [tx_in["id"]]


def test_共享卡账面线默认自动过滤无发生额的完整空期间(shared, ctx, monkeypatch):
    """默认即最优解：共享卡账面侧自动仅保留有发生额或不完整期间，不暴露 periods_mode 旋钮。"""
    payload = {
        "card": {"id": 1, "name": "共享卡"},
        "members": [],
        "bank_available": True,
        "periods": [
            {"month": "2026-01", "opening": "0", "debit": "100", "credit": "0", "closing": "100", "count": 1, "complete": True},
            {"month": "2026-02", "opening": "100", "debit": "0", "credit": "0", "closing": "100", "count": 0, "complete": True},
            {"month": "2026-03", "opening": "100", "debit": "0", "credit": "0", "closing": "100", "count": 0, "complete": False, "missing": [2]},
        ],
        "bridges": [],
        "summary": {"chain_ok": True, "issue_count": 0, "opening": "0", "closing": "100", "debit": "100", "credit": "0", "entry_count": 1},
        "issues": [],
        "read_errors": [],
        "rows": [],
        "page": 1,
        "page_size": 50,
        "total": 0,
    }
    monkeypatch.setattr(service, "ledger_line", lambda *a, **kw: payload)

    auto_res = _call(detail.get_fund_line, ctx=ctx, card_id=1, side="book")
    assert [p["month"] for p in auto_res["book_periods"]] == ["2026-01", "2026-03"]


# --------------------------------------------------------------------------- 编号边界

def test_共享卡读取工具拒绝越界编号(核对组素材, ctx):
    """越界的卡编号或凭证编号都返回结构化入参错误。"""
    card_id = 核对组素材["card_id"]
    by_card = _call(sharedcard.get_shared_card_links, ctx=ctx,
                    card_id=2147483648)
    by_voucher = _call(sharedcard.get_shared_card_links, ctx=ctx,
                       card_id=card_id, voucher_id=2147483648)
    for result in (by_card, by_voucher):
        assert isinstance(result, CallToolResult) and result.is_error
        assert error_of(result)["code"] == "bad_request"


def test_共享卡管理工具拒绝越界卡编号(写令牌, monkeypatch):
    """越界卡编号在写入口返回结构化入参错误。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    result = _call(sharedcard.manage_shared_card_links, ctx=写令牌,
                   card_id=2147483648, action="unlink", group_id=1)
    assert isinstance(result, CallToolResult) and result.is_error
    assert error_of(result)["code"] == "bad_request"


@pytest.mark.parametrize("extra", [
    pytest.param({"action": "link", "tx_ids": [], "entry_ids": [2147483648]},
                 id="entry_ids"),
])
def test_共享卡管理工具拒绝越界分录编号(
        核对组素材, 写令牌, monkeypatch, extra):
    """越界分录编号返回结构化入参错误。"""
    monkeypatch.setattr(settings, "mcp_sharedcard_writes_enabled", True)
    result = _call(sharedcard.manage_shared_card_links, ctx=写令牌,
                   card_id=核对组素材["card_id"], **extra)
    assert isinstance(result, CallToolResult) and result.is_error
    assert error_of(result)["code"] == "bad_request"
