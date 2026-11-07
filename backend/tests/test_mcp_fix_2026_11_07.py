"""2026-11-07 审查整改 · MCP 组（F34/F44/F45/F46/F47/F48/F49）。

**本文件分两类用例**

* ``test_pure_*`` —— 不连数据库的纯函数/委托回归，本阶段可直接运行；
* 其余用例需要测试库（``db`` / ``book`` / ``make_voucher`` 等夹具），
  按整改阶段约定**本阶段不运行**，交最后收口代理在隔离环境串行执行。

数据库用例的每一条都对应一个旧实现会失败的真实触发路径。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from app.api import mcp_admin
from app.core.config import settings
from app.mcp import auth as mcp_auth
from app.mcp.tools import base as base_mod
from app.mcp.tools import detail, sharedcard
from app.models import AuditLog, BankStatement, McpToken, Subject
from tests.mcp_helpers import call_tool, make_ctx, make_principal


# ===================================================================== 纯函数

class _FakeSession:
    """只记录「提交/回滚/关闭」的假会话，不连库。"""

    def __init__(self) -> None:
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.executed = []
        self.added = []

    def execute(self, statement, *args, **kwargs):
        self.executed.append(statement)
        return None

    def add(self, obj) -> None:
        self.added.append(obj)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        self.close()
        return False


class _FakeSessionFactory:
    """``SessionLocal()`` 与 ``SessionLocal.begin()`` 都产出假会话。"""

    def __init__(self) -> None:
        self.sessions: list[_FakeSession] = []

    def _new(self) -> _FakeSession:
        session = _FakeSession()
        self.sessions.append(session)
        return session

    def __call__(self) -> _FakeSession:
        return self._new()

    def begin(self) -> _FakeSession:
        return self._new()


def _token_row(**overrides):
    values = dict(id=1, user_id=7, name="agent", enabled=True,
                  revoked_at=None, grace_until=None)
    values.update(overrides)
    return SimpleNamespace(**values)


def test_pure_rotate_rejects_revoked_and_disabled_token():
    """F44：已吊销 / 已停用的令牌不能再轮换复活。

    旧实现会先把 ``grace_until`` 写成 now+宽限期、把 ``enabled`` 改回 True，
    然后才碰数据库 —— 所以这两颗断言在旧实现上都会失败。
    """
    for row in (_token_row(revoked_at=mcp_auth.now_utc()),
                _token_row(enabled=False)):
        before = dict(enabled=row.enabled, revoked_at=row.revoked_at,
                      grace_until=row.grace_until)
        with pytest.raises(ValueError, match="不能轮换"):
            mcp_auth.rotate_token(None, row, created_by="admin")
        # 旧实现会先写 grace_until / enabled，再在 db 上炸；守卫必须在前。
        assert row.enabled == before["enabled"]
        assert row.revoked_at == before["revoked_at"]
        assert row.grace_until is None


def test_pure_rate_limit_message_matches_bucket(monkeypatch):
    """F49：文案跟实际桶键走 —— 按用户计数时不能说「该令牌」。"""
    monkeypatch.setattr(mcp_auth, "_token_owner_id", lambda token_id: 42)
    mcp_auth.reset_rate_limits()
    mcp_auth.check_rate_limit(1, limit=1)
    with pytest.raises(mcp_auth.McpRateLimited) as user_exc:
        mcp_auth.check_rate_limit(1, limit=1)
    assert "该用户" in user_exc.value.message

    # 查不到归属时退回按令牌计数，文案也要跟着变。
    monkeypatch.setattr(mcp_auth, "_token_owner_id", lambda token_id: None)
    mcp_auth.reset_rate_limits()
    mcp_auth.check_rate_limit(2, limit=1)
    with pytest.raises(mcp_auth.McpRateLimited) as token_exc:
        mcp_auth.check_rate_limit(2, limit=1)
    assert "该令牌" in token_exc.value.message
    mcp_auth.reset_rate_limits()


def test_pure_admin_token_view_reuses_single_books_query(monkeypatch):
    """F48：管理面委托 ``mcp_auth.books_of_user``，本地不再留第二份查询。"""
    sentinel = [{"id": 99, "name": "账套", "company_name": "公司", "role": "VIEWER"}]
    seen = {}

    def fake_books(db, user_id):
        seen["args"] = (db, user_id)
        return sentinel

    monkeypatch.setattr(mcp_admin.mcp_auth, "books_of_user", fake_books)
    row = SimpleNamespace(
        id=1, name="agent", user_id=42, enabled=True, created_by="admin",
        created_at=None, updated_at=None, last_used_at=None,
        revoked_at=None, grace_until=None,
    )
    db = object()
    view = mcp_admin._token_view(db, row, SimpleNamespace(username="u"))
    assert view["books"] is sentinel
    assert seen["args"] == (db, 42)
    assert not hasattr(mcp_admin, "_books_of"), "本地那份查询又被加回来了"


def test_pure_shared_chain_issues_use_authoritative_kinds_and_location():
    """F47：共享卡异常映射成与普通账户同形状；kind 复用宿主权威集合。"""
    rows = [{"id": "tx-3", "tx_date": "2026-07-03", "tx_time": "10:00:00",
             "direction": "IN", "amount": "50.00"}]
    raw = [
        {"kind": "balance_gap", "transaction": "tx-3",
         "previous_balance": "100.00", "next_before_balance": "120.00",
         "difference": "20.00"},
        {"kind": "ambiguous_order", "transactions": ["tx-1", "tx-2"]},
        {"kind": "balance_gap", "message": "插件已经给了人话", "transaction": "tx-9"},
    ]
    views, broken, unverifiable = detail._shared_chain_issues(raw, rows)

    assert (broken, unverifiable) == (2, 1)
    first = views[0]
    assert first["kind"] == "BALANCE_GAP"
    assert first["severity"] == "error"
    assert first["tx_date"] == "2026-07-03"
    assert first["direction"] == "IN" and first["amount"] == "50.00"
    # 不是 Python dict 的 repr；带 transaction id 与差额，能定位。
    assert "{" not in first["message"]
    assert "tx-3" in first["message"] and "20.00" in first["message"]
    assert views[1]["severity"] == "warning"
    assert "tx-1" in views[1]["message"]
    # 插件将来补上 message 时，宿主直接采用，不再改写。
    assert views[2]["message"] == "插件已经给了人话"


def test_pure_shared_chain_issue_kinds_match_host_vocabulary():
    """收口核验 D1：插件实际会发的两种 kind 必须落进宿主权威集合。

    插件旧词表是 ``incomplete_bank_fields`` / ``identity_conflict``，
    宿主只认 ``INCOMPLETE_ROW`` / ``ACCOUNT_CONFLICT`` —— 两边都不在，
    这两种异常既不进 broken 也不进 unverifiable，于是出现
    「status=UNVERIFIABLE 但 unverifiable_count=0」的自相矛盾。
    """
    raw = [
        {"kind": "incomplete_row", "transaction": "tx-1"},
        {"kind": "account_conflict", "rows": [1]},
        {"kind": "balance_gap", "transaction": "tx-1"},
    ]
    views, broken, unverifiable = detail._shared_chain_issues(raw, [])
    assert [view["kind"] for view in views] == [
        "INCOMPLETE_ROW", "ACCOUNT_CONFLICT", "BALANCE_GAP"]
    assert (broken, unverifiable) == (1, 2)
    assert views[0]["severity"] == "warning"
    assert views[2]["severity"] == "error"


def test_pure_shared_fund_line_uses_full_issue_count(monkeypatch):
    """F47：``issue_count`` 用插件给的完整数，不用被截断的 issues 长度。"""
    factory = _FakeSessionFactory()
    monkeypatch.setattr(base_mod, "SessionLocal", factory)
    monkeypatch.setattr(base_mod, "log_read", lambda *a, **k: None)
    payload = {
        "card": {"id": 5, "name": "共享卡", "bank_name": "银行", "account_no": "1234"},
        "members": [{"book_id": 1}, {"book_id": 2}],
        "scope": {"from_date": "2026-07-01", "to_date": "2026-07-31"},
        "totals": {"count": 1, "income": "50.00", "expense": "0.00"},
        "chain": {"ok": False, "issue_count": 120, "issues": [
            {"kind": "balance_gap", "transaction": "tx-3",
             "previous_balance": "100.00", "next_before_balance": "120.00",
             "difference": "20.00"},
            {"kind": "ambiguous_order", "transactions": ["tx-1", "tx-2"]},
        ]},
        "rows": [{"id": "tx-3", "tx_date": "2026-07-03", "tx_time": "10:00:00",
                  "direction": "IN", "amount": "50.00", "balance": "120.00",
                  "summary": "", "purpose": "", "counterparty": "",
                  "ownership": "", "owner_name": ""}],
        "page": 1, "page_size": 50, "total": 1,
    }
    monkeypatch.setattr(sharedcard, "_call", lambda path, params: payload)

    out = detail.get_fund_line(ctx=make_ctx(make_principal()),
                               source_id="shared_card:5").model_dump()

    assert out["summary"]["issue_count"] == 120
    assert out["summary"]["broken_count"] == 1
    assert out["summary"]["unverifiable_count"] == 1
    assert out["summary"]["chain_status"] == "BROKEN"
    assert out["issues"][0]["message"].startswith("共享卡资金线异常 BALANCE_GAP")
    assert any("issue_count=120" in note for note in out["notes"])


def test_pure_window_keeps_as_of_day(monkeypatch):
    """F45：``_resolve_window`` 必须把 as_of 的「日」带出来。"""
    periods = [SimpleNamespace(year=2026, month=month, ord=month,
                               code=f"2026-{month:02d}")
               for month in range(1, 13)]
    monkeypatch.setattr(detail, "all_periods", lambda db, book_id: periods)

    from_p, to_p, years, empty, date_to = detail._resolve_window(
        None, 1, year=2026, as_of="2026-05-15", lookback_months=12)
    assert (from_p.code, to_p.code) == ("2026-01", "2026-05")
    assert date_to == date(2026, 5, 15)
    assert empty is False

    from_p, to_p, years, empty, date_to = detail._resolve_window(
        None, 1, year=None, as_of="2026-05-15", lookback_months=3)
    assert (from_p.code, to_p.code) == ("2026-03", "2026-05")
    assert date_to == date(2026, 5, 15)


def test_pure_tool_context_audits_on_independent_session(monkeypatch):
    """F46：工具查询失败后仍用独立会话写审计，且业务会话绝不提交。"""
    factory = _FakeSessionFactory()
    audited = []
    monkeypatch.setattr(base_mod, "SessionLocal", factory)
    monkeypatch.setattr(base_mod, "log_read",
                        lambda db, **kwargs: audited.append((db, kwargs)))
    monkeypatch.setattr(base_mod.settings, "mcp_audit_reads", True)

    ctx = make_ctx(make_principal())
    with pytest.raises(RuntimeError, match="查询超时"):
        with base_mod.tool_context(ctx, tool_name="search_vouchers",
                                   args={"book_id": 1}) as tc:
            # 模拟库层失败（PG 已把事务置为 aborted）。
            raise RuntimeError("查询超时")

    business, audit = factory.sessions
    assert business.commits == 0, "业务会话不能提交"
    assert business.rollbacks == 1 and business.closed
    assert audit.commits == 1 and audit.closed
    assert len(audited) == 1 and audited[0][0] is audit
    assert audited[0][1]["tool"] == "search_vouchers"


# ===================================================================== 数据库

def _issue_token(client, auth, user_id: int, name: str = "回归 agent") -> str:
    response = client.post("/api/system/mcp-tokens",
                           json={"name": name, "user_id": user_id}, headers=auth)
    assert response.status_code == 201, response.text
    return response.json()["token"]


def _latest_token_row(db, user_id: int) -> McpToken:
    db.expire_all()
    row = db.scalar(select(McpToken).where(McpToken.user_id == user_id)
                    .order_by(McpToken.id.desc()))
    assert row is not None
    return row


def test_已吊销令牌轮换被拒不复活(client, auth, admin_user, db):
    """F44：轮换一枚已吊销的令牌 ⇒ 400，凭据保持失效、宽限期不被写回。"""
    token = _issue_token(client, auth, admin_user.id)
    row = _latest_token_row(db, admin_user.id)
    assert client.delete(f"/api/system/mcp-tokens/{row.id}",
                         headers=auth).status_code == 200
    before = db.query(McpToken).count()

    response = client.post(f"/api/system/mcp-tokens/{row.id}/rotate", headers=auth)
    assert response.status_code == 400, response.text
    assert "不能轮换" in response.text

    db.expire_all()
    fresh = db.get(McpToken, row.id)
    assert fresh.enabled is False
    assert fresh.grace_until is None
    assert fresh.revoked_at is not None
    assert db.query(McpToken).count() == before, "被拒的轮换不该铸出新令牌"
    # 旧凭据的下一次调用仍然 401 —— 吊销没有被 rotate 复活。
    probe = client.post("/api/mcp", headers={"Authorization": f"Bearer {token}",
                                             "Accept": "application/json, text/event-stream",
                                             "Content-Type": "application/json"},
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert probe.status_code == 401, probe.text


def test_停用令牌轮换被拒不复活(client, auth, admin_user, db):
    """F44：``enabled=False`` 的软关令牌同样不能靠 rotate 打开。"""
    _issue_token(client, auth, admin_user.id)
    row = _latest_token_row(db, admin_user.id)
    row.enabled = False
    db.commit()

    response = client.post(f"/api/system/mcp-tokens/{row.id}/rotate", headers=auth)
    assert response.status_code == 400, response.text

    db.expire_all()
    fresh = db.get(McpToken, row.id)
    assert fresh.enabled is False
    assert fresh.grace_until is None


def test_最近付款_as_of截止日之后的凭证不参与(client, auth, admin_user,
                                            db, book, make_voucher):
    """F45：as_of=2026-05-15 时，05-20 的付款不能被当成「最近一次」。"""
    make_voucher("2026-05-10",
                 dr=[("560207", "100.00", "房租")],
                 cr=[("1002", "100.00", "付款")], posted=True)
    make_voucher("2026-05-20",
                 dr=[("560207", "200.00", "房租")],
                 cr=[("1002", "200.00", "付款")], posted=True)

    out = call_tool("latest_payment", make_principal(admin_user.id,
                                                     admin_user.username),
                    book_id=book.id, subject_keyword="房屋租赁费",
                    as_of="2026-05-15", year=2026)

    assert out["found"] is True
    assert out["payment_date"] == "2026-05-10", out
    assert out["amount"] == "100.00"
    assert any("2026-05-15" in note for note in out["notes"]), out["notes"]


def test_最近付款_as_of覆盖度只统计截止日前的凭证(client, auth, admin_user,
                                              db, book, make_voucher):
    """F45：覆盖度与真实日期范围一致，不把截止日后的未记账凭证算进来。"""
    make_voucher("2026-05-10",
                 dr=[("560207", "100.00", "房租")],
                 cr=[("1002", "100.00", "付款")], posted=True)
    make_voucher("2026-05-20",
                 dr=[("560207", "200.00", "房租")],
                 cr=[("1002", "200.00", "付款")], posted=False)

    out = call_tool("latest_payment", make_principal(admin_user.id,
                                                     admin_user.username),
                    book_id=book.id, subject_keyword="房屋租赁费",
                    as_of="2026-05-15", year=2026)

    coverage = out["coverage"]
    assert coverage["posted_vouchers"] == 1
    assert coverage["excluded_unposted_vouchers"] == 0, coverage
    assert coverage["completeness"] == "FULL", coverage


def test_工具查询超时后独立会话仍写下读取审计(admin_user, db, book):
    """F46：库层失败（语句超时）后 ``mcp.read`` 仍落库。"""
    principal = make_principal(admin_user.id, admin_user.username)
    ctx = make_ctx(principal)
    original = settings.mcp_statement_timeout_ms
    settings.mcp_statement_timeout_ms = 1
    try:
        with pytest.raises(Exception):
            with base_mod.tool_context(ctx, tool_name="search_vouchers",
                                       args={"book_id": book.id}) as tc:
                tc.db.execute(text("SELECT pg_sleep(1)"))
    finally:
        settings.mcp_statement_timeout_ms = original

    db.expire_all()
    row = db.scalar(
        select(AuditLog).where(AuditLog.action == "mcp.read",
                               AuditLog.user_id == admin_user.id))
    assert row is not None, "工具失败后审计被吞掉了"
    assert row.after["tool"] == "search_vouchers"


def _bank_account(db, book) -> Subject:
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    parent.is_leaf = False
    account = Subject(
        book_id=book.id, year=book.start_year, code="100201", name="基本户",
        parent_id=parent.id, level=parent.level + 1, category="ASSET",
        direction="DEBIT", is_leaf=True, carry_forward=False, sort_no=1,
        active=True,
    )
    db.add(account)
    db.flush()
    return account


def test_资金卡清单按活科目识别_改编码后账户不消失(db, book, admin_user):
    """F34：对账单快照编码与活科目编码不一致时，资金卡仍在清单里。"""
    account = _bank_account(db, book)
    db.add(BankStatement(
        book_id=book.id, account_subject_id=account.id,
        account_subject_code="100201", filename="7月.xlsx",
        file_path=f"{book.id}/7月.xlsx", container_format="XLSX",
        bank_name="测试银行", account_no="62220001", account_name="基本户",
        period_start=date(2026, 7, 1), period_end=date(2026, 7, 31),
        opening_balance=Decimal("1000"), closing_balance=Decimal("900"),
        row_count=0, parse_status="OK", parse_message="", diagnosis={},
        uploaded_by="tester",
    ))
    db.commit()

    # 用户改了科目编码：快照仍是 100201，活科目是 100299。
    account.code = "100299"
    db.commit()

    body = call_tool("list_fund_sources",
                     make_principal(admin_user.id, admin_user.username))
    ids = [source["id"] for source in body["sources"]]
    assert f"account:{book.id}:{account.id}" in ids, body
