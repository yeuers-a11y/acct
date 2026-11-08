"""共享卡的 MCP 工具：卡清单、银行资金线、账面资金线、候选匹配与两侧差异。

**这一组用例盯的是三件事**

1. **AI 真的能拿到那两条线** —— 不是拿一份快照凑数，而是**从插件那里读回来**的
   真数据（银行侧按银行时间、账面侧带每笔之后的余额）。
2. **口径没走样** —— 金额是字符串、余额在整条线上算、账面侧未记账的分录也在
   线上、两侧的「不能直接相减」写进了 ``notes[]``。
3. **看不见别人的卡** —— MCP 令牌绑的是**用户**，共享卡归创建它的账号所有；
   另一个用户的令牌读这张卡，读到的应当是「不存在」，而不是别人的流水。

插件包是从**磁盘上的真实目录**打包的 —— 测的必须是将要装到用户机器上的那一份。
"""
from __future__ import annotations

import json
import pathlib
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from mcp.server.context import ServerRequestContext
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import BaseModel
from sqlalchemy import select

from app.models.accounting import Subject
from app.models.book import Book
from app.models.system import UserBook
from app.mcp.asgi import PRINCIPAL_KEY
from app.mcp.auth import McpPrincipal
from app.mcp.tools import detail, sharedcard
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import error_of
from tests.plugin_fixtures import plugin_env
from tests.plugin_helpers import package

REPO = pathlib.Path(__file__).resolve().parents[2]
PLUGIN_DIR = REPO / "plugins" / "com.cwq.sharedcard"
FIXTURES = REPO / "backend" / "tests" / "fixtures" / "statements"

#: 用哪份真实银行样例：5 行，收入支出都有，不是 PDF（不依赖 OCR 夹具）。
SAMPLE = "cmbc_xlsx.xlsx"

# **源码入库了**（2026-11-05 起 ``plugins/com.cwq.sharedcard/`` 受 git 追踪）。
# 于是「源码不在」不再是「本机环境差异」，而是**仓库坏了** —— 所以这里**硬失败**，
# 不再跳过。
#:
#: **为什么不再跳过**：这组用例是 MCP 那一侧唯一能证明「AI 真的读得到那两条线」
#: 的地方。源码缺失时整份跳过，等于 CI 里这块能力**零覆盖**，而 CI 依然全绿。
if not PLUGIN_DIR.is_dir():
    pytest.fail(
        "共享卡插件源码不在仓库里：plugins/com.cwq.sharedcard 受 git 追踪，"
        "缺失说明 .gitignore 或工作区出了问题 —— 硬失败，不跳过。",
        pytrace=False, allow_module_level=True)


def _plugin_files():
    files = {}
    for path in sorted(PLUGIN_DIR.rglob("*")):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        relative = str(path.relative_to(PLUGIN_DIR))
        if relative == "plugin.json":
            continue
        files[relative] = path.read_bytes()
    return files


def _json(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def shared(plugin_env, client, auth, admin_user):
    """把**磁盘上那份**共享卡插件装上并加载。"""
    build, restart = plugin_env
    real = json.loads((PLUGIN_DIR / "plugin.json").read_text(encoding="utf-8"))

    def edit(manifest):
        for key in ("format_version", "id", "name", "version", "api_version", "description",
                    "permissions", "access", "contributes", "hooks", "tasks", "tables"):
            if key in real:
                manifest[key] = real[key]

    raw, manifest, _keys, _private = build(plugin_id=real["id"], files=_plugin_files(), edit=edit)
    response = client.post("/api/system/plugins/install",
                           files={"file": ("sharedcard.cwp", raw)}, headers=auth)
    assert response.status_code == 200, response.text
    assert client.put(f"/api/system/plugins/{real['id']}/users", headers=auth,
                      json={"user_ids": [admin_user.id]}).status_code == 200
    restart()
    return f"/api/plugins/{real['id']}"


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
    result = fn(**kwargs)
    if isinstance(result, CallToolResult):
        return result
    if isinstance(result, BaseModel):
        return result.model_dump()
    return result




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
    body = _call(detail.list_fund_sources, ctx=ctx)
    source_id = f"shared_card:{card_id}"
    source = next(item for item in body["sources"] if item["id"] == source_id)
    assert source["name"] == "MCP共享卡", source
    # 成员账套与登记科目一起给出来 —— AI 才知道这条线跨了几本账。
    assert source["member_book_count"] == 2, source
    assert {m["book_id"] for m in source["members"]} == {b.id for b in books2}, source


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
    # 口径说明里必须写清「这是银行侧、账面侧在另一个工具」。
    assert any("银行侧" in note for note in body["notes"]), body["notes"]


def test_账面资金线带每笔之后的余额(shared, client, auth, ctx, books2, cash_subjects):
    """账面侧：逐笔分录 + 每笔之后该科目在本账的余额。"""
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    _upload(shared, client, auth, card_id)
    body = _call(sharedcard.get_shared_card_ledger_line, ctx=ctx, card_id=card_id)
    # 这份样例没有配套的凭证，所以账面侧是空的 —— 但**形状**要对：
    # 期间、成员、汇总都在，AI 才认得出这是一条线。
    assert body["members"], body
    assert body["summary"]["entry_count"] == 0, body["summary"]
    assert any("登记科目" in note for note in body["notes"]), body["notes"]
    # 关键口径必须写着：合计不等于这张卡的应有余额。
    assert any("不等于这张卡" in note or "合计" in note for note in body["notes"]), body["notes"]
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

    body = _call(sharedcard.get_shared_card_ledger_line, ctx=ctx, card_id=card_id)
    assert len(body["rows"]) == 2, body
    row = body["rows"][0]
    assert row["period"] == "2026-09", row
    assert row["summary"] == "记卡上的收款", row
    assert row["direction"] == "DEBIT", row
    assert row["amount"] == "1234.56", row
    assert row["book_balance"] == "1234.56", row
    assert body["rows"][1]["amount"] == "0.44", body["rows"][1]
    assert body["rows"][1]["book_balance"] == "1235.00", body["rows"][1]
    # **银行侧是空的** —— 得说清「没有可对的对象」，别让 AI 以为核对过了。
    assert body["bank_available"] is False, body
    assert any("没有可读的对账单流水" in note for note in body["notes"]), body["notes"]


def test_旧插件不回bank_available时不说银行侧是空的(ctx, monkeypatch):
    """2.4.x / 2.5.0 插件不返回 ``bank_available`` —— 缺键不等于银行侧为空。

    宿主允许的最低插件版本仍是 2.4.0，那些插件照样能回这条路由、只是不带
    这个字段。用 ``not payload.get(...)`` 判会把「没这个字段」当成「空的」，
    对本来有对账单的卡说假话。
    """
    payload = {"card": {"id": 1}, "members": [], "periods": [], "bridges": [],
               "summary": {"chain_ok": True}, "issues": [], "rows": [],
               "page": 1, "page_size": 50, "total": 0}
    monkeypatch.setattr(sharedcard, "_call", lambda *a, **k: payload)
    body = _call(sharedcard.get_shared_card_ledger_line, ctx=ctx, card_id=1)
    assert body["bank_available"] is True, body
    assert not any("没有可读的对账单流水" in note for note in body["notes"]), body["notes"]


def test_候选匹配用宿主那把尺子(shared, client, auth, ctx, books2, cash_subjects):
    """候选：金额相等 + 方向对应 + 日期窗口（主窗口 7 天 / 复核窗口 30 天）。"""
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    _upload(shared, client, auth, card_id)
    body = _call(sharedcard.get_shared_card_candidates, ctx=ctx, card_id=card_id)
    assert body["window"]["primary_days"] == 7, body["window"]
    assert body["window"]["review_days"] == 30, body["window"]
    assert body["total"] == 5, body
    # 没有账上分录时，一笔都配不上 —— 这是事实，不是工具坏了。
    assert all(row["candidate_count"] == 0 for row in body["rows"]), body["rows"]


def test_两侧差异把不能相减这件事说清楚(shared, client, auth, ctx, books2, cash_subjects):
    """``reconcile_shared_card`` 给的是**待查的线索**，不是账实差错的结论。"""
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    _upload(shared, client, auth, card_id)
    body = _call(sharedcard.reconcile_shared_card, ctx=ctx, card_id=card_id)
    assert body["bank"]["transactions"] == 5, body["bank"]
    assert body["book"]["entries"] == 0, body["book"]
    assert "difference" in body and "match" in body, body
    assert any("不能直接相减" in note for note in body["notes"]), body["notes"]
    assert any("不等于漏记" in note for note in body["notes"]), body["notes"]


def test_读别人的卡读不到(shared, client, auth, ctx, admin_user, plain_user,
                          books2, cash_subjects):
    """**共享卡归创建它的账号所有** —— 另一个用户的令牌读它，读到的应当是「不存在」。

    两种「读不到」要分开验：

    1. **没有插件授权** ⇒ 插件本身不可用（宿主那道闸）；
    2. **有插件授权、但卡不是他的** ⇒ 卡不存在（归属那道闸）。

    第 2 条才是「共享卡私有」这件事本身 —— 第 1 条与它无关。
    """
    card_id = _card_with_members(shared, client, auth, cash_subjects)
    _upload(shared, client, auth, card_id)

    other = McpPrincipal(user_id=plain_user.id, username=plain_user.username,
                          token_id=0, token_name="test")
    other_ctx = _ctx(other)

    # 1) 没有插件授权时，清单仍返回用户有权查看的普通账户，并注明共享卡不可用。
    ungranted = _call(detail.list_fund_sources, ctx=other_ctx)
    assert any("共享卡对账功能未启用或当前账号不可用" in note for note in ungranted["notes"]), ungranted
    assert f"shared_card:{card_id}" not in [item["id"] for item in ungranted["sources"]]

    # 2) 给了插件授权之后，他能进插件了 —— 但**这张卡不是他的**。
    granted = client.put("/api/system/plugins/com.cwq.sharedcard/users", headers=auth,
                         json={"user_ids": [admin_user.id, plain_user.id]})
    assert granted.status_code == 200, granted.text

    body = _call(detail.list_fund_sources, ctx=other_ctx)
    assert f"shared_card:{card_id}" not in [source["id"] for source in body["sources"]], body
    result = detail.get_fund_line(ctx=other_ctx, source_id=f"shared_card:{card_id}")
    error = error_of(result)
    assert error["code"] == "not_found", error
    # 文案要说清是「不存在或不属于你」，而不是「权限不足」——
    # 后者会让人以为换个账号就能看。
    assert "不属于你" in error["message"], error
