"""MCP 受控写入提案：冻结、幂等、本人确认执行、失效与恢复。

**这些用例只验「提案」这条新链路**：AI 只能提交冻结的预览，业务数据
只在 Web 本人 + 当前密码复核后、与提案消费和审计同一个 commit 落库。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.accounting import mcp_proposals as svc
from app.accounting.vouchers import version_token
from app.backup.export import _revoke_pending_proposals
from app.core.config import settings
from app.core.db import SessionLocal
from app.mcp.auth import McpPrincipal, token_digest
from app.mcp.errors import McpBadRequest, McpForbiddenError
from app.models import (AuditLog, McpProposal, McpToken, Period, SysUser,
                        UserBook, Voucher)

PERIOD = "2026-01"
WHEN = "2026-01-15"


@pytest.fixture(autouse=True)
def _proposal_env(monkeypatch):
    """打开功能并给一个合法的审核链接基址。"""
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "http://localhost:5173")


def _token(db, user, *, can_propose=True, **kwargs):
    row = McpToken(
        name=kwargs.pop("name", f"测试 agent {uuid.uuid4().hex[:6]}"),
        token_hash=token_digest("mcp_" + uuid.uuid4().hex),
        user_id=user.id,
        enabled=kwargs.pop("enabled", True),
        can_propose_changes=can_propose,
        **kwargs,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _principal(token, user):
    return McpPrincipal(user_id=user.id, username=user.username,
                        token_id=token.id, token_name=token.name)


def _create_op(subjects, *, debit="100.00", credit="100.00", when=WHEN):
    return {
        "action": "create_voucher",
        "voucher_date": when,
        "entries": [
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": debit, "summary": "取现"},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": credit, "summary": "取现"},
        ],
        "remark": "AI 提议",
    }


def _payload(book, subjects, *, key=None, operations=None, period=PERIOD):
    return svc.ProposalIn(
        book_id=book.id,
        period_code=period,
        idempotency_key=key or uuid.uuid4().hex,
        reason="AI 提议建一笔凭证",
        operations=operations or [_create_op(subjects)],
    )


def _year_payload(book, subjects, *, key=None, operations=None, year=2026):
    return svc.ProposalIn(
        book_id=book.id,
        year=year,
        idempotency_key=key or uuid.uuid4().hex,
        reason="AI 提议按年度批量建凭证",
        operations=operations or [_create_op(subjects)],
    )


def _proposal(db, principal, payload):
    return svc.create_proposal(principal, payload)


def _rows(db, model):
    db.expire_all()
    return db.scalars(select(model)).all()


# --------------------------------------------------------------------- 冻结


def test_create_freezes_preview_and_writes_no_business_data(
        db, book, subjects, admin_user):
    token = _token(db, admin_user)
    out = _proposal(db, _principal(token, admin_user), _payload(book, subjects))

    assert out["status"] == "PENDING"
    assert out["can_confirm"] is True
    assert out["blocked_reason"] is None
    assert out["token_name"] == token.name
    assert out["review_url"] == (
        f"http://localhost:5173/#/mcp-review/{out['id']}?book_id={book.id}")
    assert len(out["preview_digest"]) == 64

    after = out["operations"][0]["after"]
    assert out["operations"][0]["before"] is None
    assert after["voucher_date"] == WHEN
    assert after["debit"] == after["credit"] == "100.00"
    assert [e["subject_code"] for e in after["entries"]] == ["1001", "1002"]
    assert after["entries"][0]["amount"] == "100.00"

    # 提案本身绝不产生业务数据。
    assert _rows(db, Voucher) == []
    assert db.scalar(select(McpProposal).where(McpProposal.id == out["id"]))


def test_capability_flag_off_and_grace_period_are_checked(db, book, subjects,
                                                          admin_user):
    off = _token(db, admin_user, can_propose=False)
    assert off.can_propose_changes is False
    with pytest.raises(McpForbiddenError):
        _proposal(db, _principal(off, admin_user), _payload(book, subjects))

    # 宽限期内的轮换旧令牌仍能查询，但**不能新提案**。
    grace = _token(db, admin_user, revoked_at=datetime.now(timezone.utc),
                   grace_until=datetime.now(timezone.utc) + timedelta(hours=1))
    with pytest.raises(McpForbiddenError):
        _proposal(db, _principal(grace, admin_user), _payload(book, subjects))


def test_viewer_role_cannot_propose(db, book, subjects, plain_user):
    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="VIEWER"))
    db.commit()
    token = _token(db, plain_user)
    with pytest.raises(McpForbiddenError):
        _proposal(db, _principal(token, plain_user), _payload(book, subjects))


def test_date_outside_declared_period_is_rejected(db, book, subjects, admin_user):
    token = _token(db, admin_user)
    ops = [_create_op(subjects, when="2026-02-01")]
    with pytest.raises(McpBadRequest):
        _proposal(db, _principal(token, admin_user),
                  _payload(book, subjects, operations=ops))


# ----------------------------------------------------------- 年度批量（多期间）

def test_不给_year_或_period_code_自动按日期落期(db, book, subjects, admin_user):
    token = _token(db, admin_user)
    payload = svc.ProposalIn(
        book_id=book.id, idempotency_key="auto-scope",
        reason="不指定范围自动推导", operations=[_create_op(subjects, when="2026-03-10")])
    proposal = _proposal(db, _principal(token, admin_user), payload)
    assert proposal["period_code"] == "2026"
    assert proposal["periods"] == ["2026-03"]


def test_年度提案可以跨月_确认后各落各期(db, book, subjects, admin_user,
                                        auth, client):
    """一个提案覆盖同一年度的多个月 —— 用户不必为每个月各点一次确认。"""
    token = _token(db, admin_user)
    ops = [_create_op(subjects, when="2026-01-15"),
           _create_op(subjects, when="2026-02-20"),
           _create_op(subjects, when="2026-12-31")]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))

    assert proposal["period_code"] == "2026"
    assert proposal["periods"] == ["2026-01", "2026-02", "2026-12"]
    assert proposal["status"] == "PENDING"

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "APPLIED"

    db.expire_all()
    periods = {p.id: p for p in _rows(db, Period)}
    got = sorted(periods[v.period_id].month for v in _rows(db, Voucher))
    assert got == [1, 2, 12]
    for voucher in _rows(db, Voucher):
        assert voucher.voucher_no.endswith("0001"), "每个期间各发各的号"


def test_年度提案里日期落在年度之外会被拒(db, book, subjects, admin_user):
    token = _token(db, admin_user)
    ops = [_create_op(subjects, when="2026-01-15")]
    with pytest.raises(McpBadRequest) as exc:
        _proposal(db, _principal(token, admin_user),
                  _year_payload(book, subjects, operations=ops, year=2025))
    assert "会计年度" in exc.value.message


def test_年度提案里某个月已结账_整份被拒(db, book, subjects, admin_user):
    period = db.scalar(select(Period).where(Period.book_id == book.id,
                                            Period.month == 2))
    period.locked = True
    db.commit()

    token = _token(db, admin_user)
    ops = [_create_op(subjects, when="2026-01-15"),
           _create_op(subjects, when="2026-02-20")]
    with pytest.raises(McpBadRequest) as exc:
        _proposal(db, _principal(token, admin_user),
                  _year_payload(book, subjects, operations=ops))
    assert "已结账" in exc.value.message
    assert _rows(db, Voucher) == []


def test_年度提案的某一期在确认前被结账_整份失效(db, book, subjects, admin_user,
                                             auth, client):
    token = _token(db, admin_user)
    ops = [_create_op(subjects, when="2026-01-15"),
           _create_op(subjects, when="2026-02-20")]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))

    period = db.scalar(select(Period).where(Period.book_id == book.id,
                                            Period.month == 2))
    period.locked = True
    db.commit()

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 409, r.text
    assert _rows(db, Voucher) == []
    db.expire_all()
    assert db.get(McpProposal, proposal["id"]).status == "STALE"


def test_跨月修凭证会跟着目标期间重发号(db, book, subjects, admin_user,
                                   auth, client, make_voucher):
    original = make_voucher("2026-01-15", dr=[("1001", "10.00", "原借")],
                            cr=[("1002", "10.00", "原贷")])
    # 目标期间先有一张，移过去的凭证才会拿到 0002 —— 否则新旧号可能碰巧一样，
    # 测不出「跨期重发号」与「执行回执比对」这两件事。
    make_voucher("2026-02-01", dr=[("1001", "5.00", "二月原有")],
                 cr=[("1002", "5.00", "二月原有")])
    token = _token(db, admin_user)
    ops = [{
        "action": "update_voucher",
        "voucher_id": original.id,
        "expected_version": version_token(original.updated_at),
        "voucher_date": "2026-02-10",
        "entries": [
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "10.00", "summary": "原借"},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "10.00", "summary": "原贷"},
        ],
    }]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))
    # 源期间也被涉及（这张凭证要从那里移走），两个期间都要在复验与加锁范围内。
    assert proposal["periods"] == ["2026-01", "2026-02"]

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text

    db.expire_all()
    refreshed = db.get(Voucher, original.id)
    feb = db.scalar(select(Period).where(Period.book_id == book.id,
                                         Period.month == 2))
    assert refreshed.period_id == feb.id
    assert refreshed.voucher_date.isoformat() == "2026-02-10"
    assert refreshed.voucher_no.endswith("0002")
    assert len(refreshed.entries) == 2


def test_同一期里倒序新增凭证自动按日期排号(db, book, subjects, admin_user, auth, client):
    token = _token(db, admin_user)
    ops = [_create_op(subjects, when="2026-03-20"),
           _create_op(subjects, when="2026-03-10")]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))
    assert not proposal.get("order_warnings"), "同批新增按日期排号后不应有倒序提醒"

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text

    db.expire_all()
    mar = db.scalar(select(Period).where(Period.book_id == book.id, Period.month == 3))
    rows = db.execute(
        select(Voucher.voucher_no, Voucher.voucher_date)
        .where(Voucher.period_id == mar.id)
        .order_by(Voucher.voucher_no)).all()
    assert [(no, d.isoformat()) for no, d in rows] == [
        ("记0001", "2026-03-10"), ("记0002", "2026-03-20")]


def test_一年十二个月可以放进同一份提案_超过旧上限(db, book, subjects,
                                              admin_user, auth, client):
    """24 个动作跨过旧的「最多 20 个」——这正是把 68 个链接合并的用法。"""
    token = _token(db, admin_user)
    ops = [_create_op(subjects, when=f"2026-{month:02d}-{day:02d}")
           for month in range(1, 13) for day in (5, 15)]
    assert len(ops) == 24
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))
    assert proposal["periods"] == [f"2026-{m:02d}" for m in range(1, 13)]

    # MCP 出参只内联前 50 条；这里用 2 条验证截断计数（审核页走 Web 出参，不限）。
    row = db.get(McpProposal, proposal["id"])
    limited = svc.serialize(db, row, operations_limit=2)
    assert len(limited["operations"]) == 2
    assert limited["operations_truncated"] == 22

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "APPLIED"

    db.expire_all()
    periods = {p.id: p for p in _rows(db, Period)}
    numbers: dict[int, list[str]] = {}
    for voucher in _rows(db, Voucher):
        numbers.setdefault(periods[voucher.period_id].month, []).append(
            voucher.voucher_no)
    assert sorted(numbers) == list(range(1, 13))
    for month, nos in numbers.items():
        assert sorted(nos) == ["记0001", "记0002"], f"{month} 月号不对：{nos}"


def test_把非首号凭证移到更早的空月份不会撞号(db, book, subjects, admin_user,
                                       auth, client, make_voucher):
    """源期有 记0001/记0002，把 记0002 挪到空的 4 月：换号与换期必须同一次落库。"""
    make_voucher("2026-05-01", dr=[("1001", "10.00", "五月一")],
                 cr=[("1002", "10.00", "五月一")])
    moved = make_voucher("2026-05-10", dr=[("1001", "10.00", "五月二")],
                         cr=[("1002", "10.00", "五月二")])
    token = _token(db, admin_user)
    ops = [{
        "action": "update_voucher",
        "voucher_id": moved.id,
        "expected_version": version_token(moved.updated_at),
        "voucher_date": "2026-04-20",
        "entries": [
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "10.00", "summary": "五月二"},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "10.00", "summary": "五月二"},
        ],
    }]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))

    # 跨月改期的目标号是执行时才发的，预览右栏留空，不能显示源期的旧号。
    assert proposal["operations"][0]["before"]["voucher_no"] == "记0002"
    assert proposal["operations"][0]["after"]["voucher_no"] is None

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text

    db.expire_all()
    refreshed = db.get(Voucher, moved.id)
    april = db.scalar(select(Period).where(Period.book_id == book.id,
                                           Period.month == 4))
    assert refreshed.period_id == april.id
    assert refreshed.voucher_no == "记0001"


def test_先移走源期最后一张再在源期新增更早的(db, book, subjects, admin_user,
                                     auth, client, make_voucher):
    """逐张对着「移出前」的库判日期顺序会误拒这种合法提案。"""
    make_voucher("2026-05-01", dr=[("1001", "10.00", "五月一")],
                 cr=[("1002", "10.00", "五月一")])
    last = make_voucher("2026-05-25", dr=[("1001", "10.00", "五月二")],
                        cr=[("1002", "10.00", "五月二")])
    token = _token(db, admin_user)
    ops = [
        {
            "action": "update_voucher",
            "voucher_id": last.id,
            "expected_version": version_token(last.updated_at),
            "voucher_date": "2026-04-20",
            "entries": [
                {"subject_id": subjects["1001"].id, "direction": "DEBIT",
                 "amount": "10.00", "summary": "五月二"},
                {"subject_id": subjects["1002"].id, "direction": "CREDIT",
                 "amount": "10.00", "summary": "五月二"},
            ],
        },
        _create_op(subjects, when="2026-05-20"),
    ]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text

    db.expire_all()
    may = db.scalar(select(Period).where(Period.book_id == book.id,
                                         Period.month == 5))
    may_rows = db.execute(
        select(Voucher.voucher_no, Voucher.voucher_date)
        .where(Voucher.period_id == may.id)).all()
    assert sorted((no, d.isoformat()) for no, d in may_rows) == [
        ("记0001", "2026-05-01"), ("记0002", "2026-05-20")]


def test_先新增再移走源期最后一张_确认照样成(db, book, subjects, admin_user,
                                     auth, client, make_voucher):
    """执行顺序不能按 AI 给的动作顺序走 —— 新增排在「移出」前面时会误判。

    冻结侧按**终态**判日期顺序（上一条），可执行侧若照 AI 给的顺序逐张做，
    「新增 5/20」先跑到：此刻源期最后一张还是 5/25，新发出去的号是本期最大号
    （日期 5/20 却排在 5/25 后面）→ 当场判「时序不对」，一条终态完全合法的
    提案在确认时被 409 掉。执行必须先做移出、再新增，与冻结时的模拟同序。
    """
    make_voucher("2026-05-01", dr=[("1001", "10.00", "五月一")],
                 cr=[("1002", "10.00", "五月一")])
    last = make_voucher("2026-05-25", dr=[("1001", "10.00", "五月二")],
                        cr=[("1002", "10.00", "五月二")])
    token = _token(db, admin_user)
    ops = [
        _create_op(subjects, when="2026-05-20"),
        {
            "action": "update_voucher",
            "voucher_id": last.id,
            "expected_version": version_token(last.updated_at),
            "voucher_date": "2026-04-20",
            "entries": [
                {"subject_id": subjects["1001"].id, "direction": "DEBIT",
                 "amount": "10.00", "summary": "五月二"},
                {"subject_id": subjects["1002"].id, "direction": "CREDIT",
                 "amount": "10.00", "summary": "五月二"},
            ],
        },
    ]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text

    db.expire_all()
    may = db.scalar(select(Period).where(Period.book_id == book.id,
                                         Period.month == 5))
    may_rows = db.execute(
        select(Voucher.voucher_no, Voucher.voucher_date)
        .where(Voucher.period_id == may.id)).all()
    assert sorted((no, d.isoformat()) for no, d in may_rows) == [
        ("记0001", "2026-05-01"), ("记0002", "2026-05-20")]
    # 回执仍按提案原顺序（新增在前），不是执行顺序
    row = db.get(McpProposal, proposal["id"])
    db.refresh(row)
    assert [item["voucher_date"] for item in svc.serialize(db, row)["result"]] == [
        "2026-05-20", "2026-04-20"]


def test_补录早于本期已有凭证日期允许提交并给出整理提醒(db, book, subjects,
                                             admin_user, auth, client, make_voucher):
    """补录早于已有凭证日期的未记账草稿直接放行，并提醒确认后整理号序。"""
    make_voucher("2026-05-01", dr=[("1001", "10.00", "五月一")],
                 cr=[("1002", "10.00", "五月一")])
    april = make_voucher("2026-04-25", dr=[("1001", "10.00", "四月")],
                         cr=[("1002", "10.00", "四月")])
    token = _token(db, admin_user)
    ops = [
        _create_op(subjects, when="2026-05-20"),
        {
            "action": "update_voucher",
            "voucher_id": april.id,
            "expected_version": version_token(april.updated_at),
            "voucher_date": "2026-05-25",
            "entries": [
                {"subject_id": subjects["1001"].id, "direction": "DEBIT",
                 "amount": "10.00", "summary": "四月"},
                {"subject_id": subjects["1002"].id, "direction": "CREDIT",
                 "amount": "10.00", "summary": "四月"},
            ],
        },
    ]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))
    assert proposal.get("order_warnings"), "存在日期倒序时应给出整理提醒"
    assert any("2026-05" in w for w in proposal["order_warnings"])

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "APPLIED"


def test_预览后目标期多了无关更晚凭证不再误伤跨期移动(db, book, subjects,
                                            admin_user, auth, client,
                                            make_voucher):
    """未记账草稿允许先移入后整理，目标期新增无关凭证不再误杀待审提案。"""
    jan = make_voucher("2026-01-15", dr=[("1001", "10.00", "一月")],
                       cr=[("1002", "10.00", "一月")])
    token = _token(db, admin_user)
    ops = [{
        "action": "update_voucher",
        "voucher_id": jan.id,
        "expected_version": version_token(jan.updated_at),
        "voucher_date": "2026-02-10",
        "entries": [
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "10.00", "summary": "一月"},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "10.00", "summary": "一月"},
        ],
    }]
    proposal = _proposal(db, _principal(token, admin_user),
                         _year_payload(book, subjects, operations=ops))

    make_voucher("2026-02-28", dr=[("1001", "5.00", "二月更晚")],
                 cr=[("1002", "5.00", "二月更晚")])

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Voucher, jan.id).voucher_date.isoformat() == "2026-02-10"
    assert db.get(McpProposal, proposal["id"]).status == "APPLIED"


def test_旧格式提案仍能确认_并给出期间(db, book, subjects, admin_user,
                                 auth, client):
    """部署前冻结、30 分钟内仍有效的提案只有 dependencies["period"]。"""
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))

    row = db.get(McpProposal, proposal["id"])
    row.dependencies = {k: v for k, v in row.dependencies.items() if k != "scope"}
    for op in row.operations:
        op.pop("period_id", None)
        op.pop("period_code", None)
        op.pop("source_period_id", None)
    db.commit()

    db.expire_all()
    row = db.get(McpProposal, proposal["id"])
    assert svc.serialize(db, row)["periods"] == [PERIOD]

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "APPLIED"


def test_year_与_period_code_矛盾时直接被拒(db, book, subjects):
    with pytest.raises(ValidationError):
        svc.ProposalIn(book_id=book.id, year=2026, period_code="2025-12",
                       idempotency_key="mismatch",
                       reason="范围矛盾", operations=[_create_op(subjects)])


def test_proposal_requires_enabled_flag(db, book, subjects, admin_user,
                                        monkeypatch):
    token = _token(db, admin_user)
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", False)
    with pytest.raises(McpForbiddenError):
        _proposal(db, _principal(token, admin_user), _payload(book, subjects))


# --------------------------------------------------------------------- 幂等


def test_same_key_same_payload_is_idempotent(db, book, subjects, admin_user):
    token = _token(db, admin_user)
    principal = _principal(token, admin_user)
    payload = _payload(book, subjects, key="same-key")

    first = _proposal(db, principal, payload)
    second = _proposal(db, principal, payload)

    assert first["id"] == second["id"]
    assert len(_rows(db, McpProposal)) == 1


def test_same_key_different_payload_conflicts(db, book, subjects, admin_user):
    token = _token(db, admin_user)
    principal = _principal(token, admin_user)
    _proposal(db, principal, _payload(book, subjects, key="same-key"))

    changed = _payload(book, subjects, key="same-key", operations=[
        _create_op(subjects, debit="200.00", credit="200.00")])
    with pytest.raises(McpBadRequest):
        _proposal(db, principal, changed)
    assert len(_rows(db, McpProposal)) == 1


# --------------------------------------------------------------------- 执行


def test_confirm_applies_business_change_proposal_and_audit(
        db, book, subjects, admin_user, auth, client):
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    applied = r.json()
    assert applied["status"] == "APPLIED"
    assert applied["result"][0]["voucher_no"]

    vouchers = _rows(db, Voucher)
    assert len(vouchers) == 1
    assert vouchers[0].voucher_no == applied["result"][0]["voucher_no"]
    audit = db.scalar(select(AuditLog).where(AuditLog.action == "MCP_APPLY"))
    assert audit is not None and audit.entity_id == proposal["id"]

    # 第二个标签页再点一次：只返回原回执，**不再建第二张凭证**。
    r2 = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r2.status_code == 200, r2.text
    assert r2.json()["result"] == applied["result"]
    assert len(_rows(db, Voucher)) == 1


def test_update_voucher_proposal_applies_frozen_after(
        db, book, subjects, admin_user, auth, client, make_voucher):
    original = make_voucher(WHEN, dr=[("1001", "10.00", "原借")],
                            cr=[("1002", "10.00", "原贷")])
    token = _token(db, admin_user)
    ops = [{
        "action": "update_voucher",
        "voucher_id": original.id,
        "expected_version": version_token(original.updated_at),
        "voucher_date": WHEN,
        "entries": [
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "30.00", "summary": "改后借"},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "30.00", "summary": "改后贷"},
        ],
        "remark": "AI 改金额",
    }]
    proposal = _proposal(db, _principal(token, admin_user),
                         _payload(book, subjects, operations=ops))
    assert proposal["operations"][0]["before"]["debit"] == "10.00"

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    db.expire_all()
    refreshed = db.get(Voucher, original.id)
    assert refreshed is not None
    # 原分录（借 10 / 贷 10）已被**替换**，不是追加：借方合计 30、贷方合计 30。
    assert sum(e.amount for e in refreshed.entries
               if e.direction == "DEBIT") == 30
    assert sum(e.amount for e in refreshed.entries
               if e.direction == "CREDIT") == 30
    assert len(refreshed.entries) == 2


def test_附单据张数不能由_AI_改(db, book, subjects, admin_user, make_voucher):
    """审核页不展示附单据张数，所以 AI 也不能改它 —— 否则是确认一份没看过的内容。"""
    original = make_voucher(WHEN, dr=[("1001", "10.00", "原借")],
                            cr=[("1002", "10.00", "原贷")])
    original.attachments = 5
    db.commit()
    token = _token(db, admin_user)
    op = {
        "action": "update_voucher",
        "voucher_id": original.id,
        "expected_version": version_token(original.updated_at),
        "voucher_date": WHEN,
        "entries": [
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "30.00", "summary": "改后借"},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "30.00", "summary": "改后贷"},
        ],
    }
    proposal = _proposal(db, _principal(token, admin_user),
                         _payload(book, subjects, operations=[op]))
    assert proposal["operations"][0]["after"]["attachments"] == 5, "修改时张数应沿用原值"

    # 硬塞进来会被当成非法字段拒绝（不是悄悄忽略）。
    with pytest.raises(ValidationError):
        _payload(book, subjects, operations=[dict(op, attachments=99)])


def test_确认落库后账套版本号变大_别的浏览器据此刷新(
        db, book, subjects, admin_user, auth, client):
    """提案确认落库后，这本账的**数据版本号**必须变大。

    跨设备没有 BroadcastChannel，只能靠这个数字发现「有人改了账」
    （见 app/api/books.py::get_data_version）。
    """
    def version() -> int:
        r = client.get(f"/api/books/{book.id}/data-version", headers=auth)
        assert r.status_code == 200, r.text
        return r.json()["data_version"]

    before = version()
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))
    assert version() == before, "提案本身不该动数据版本号"

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    assert version() > before, "确认落库后版本号没变大，别的浏览器不会刷新"


def test_confirm_stale_when_period_got_locked(
        db, book, subjects, admin_user, auth, client):
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))

    period = db.scalar(select(Period).where(Period.book_id == book.id,
                                            Period.month == 1))
    period.locked = True
    db.commit()

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 409, r.text
    assert _rows(db, Voucher) == []
    db.expire_all()
    assert db.get(McpProposal, proposal["id"]).status == "STALE"


def test_wrong_password_changes_nothing_and_counts_failure(
        db, book, subjects, admin_user, auth, client):
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))
    before = admin_user.failed_logins

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "wrong-password"}, headers=auth)
    assert r.status_code == 400, r.text

    assert _rows(db, Voucher) == []
    db.expire_all()
    assert db.get(McpProposal, proposal["id"]).status == "PENDING"
    # 失败计数必须活过随后的事务回滚。
    assert db.get(SysUser, admin_user.id).failed_logins > before


def test_reject_closes_without_business_change(
        db, book, subjects, admin_user, auth, client):
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/reject",
        json={"preview_digest": proposal["preview_digest"]}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "REJECTED"
    assert _rows(db, Voucher) == []

    r2 = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r2.status_code == 409
    assert _rows(db, Voucher) == []


def test_flag_off_blocks_confirm_of_pending(
        db, book, subjects, admin_user, auth, client, monkeypatch):
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", False)

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 403
    assert _rows(db, Voucher) == []


# --------------------------------------------------------------------- 接口


def test_list_and_detail_are_owner_scoped_and_no_store(
        db, book, subjects, admin_user, plain_user, auth, plain_auth, client):
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))

    listed = client.get(f"/api/books/{book.id}/mcp-proposals", headers=auth)
    assert listed.status_code == 200
    assert listed.headers["cache-control"] == "no-store"
    assert [item["id"] for item in listed.json()["items"]] == [proposal["id"]]

    detail = client.get(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}", headers=auth)
    assert detail.status_code == 200
    assert detail.headers["cache-control"] == "no-store"
    assert detail.json()["preview_digest"] == proposal["preview_digest"]

    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="VIEWER"))
    db.commit()
    # 别人的提案连「存在」都不该暴露。
    other = client.get(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}", headers=plain_auth)
    assert other.status_code == 404


# --------------------------------------------------------------------- 恢复


def test_确认时提案行必须是刷新后的_否则同一批业务会落两遍(
        db, book, subjects, admin_user):
    """两个标签页同时点确认：第二个必须读到**刷新后**的提案行。

    ORM 默认**不覆盖** identity map 里已有实例的属性 ——
    ``_load_owned``（``db.get``）早先把这一行读成了 PENDING，
    随后的 ``SELECT ... FOR UPDATE`` 锁住的却是那个**陈旧**的实例，
    于是第二个请求会当成「还是待确认」再落一遍业务。
    """
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))
    pid = proposal["id"]

    stale = db.get(McpProposal, pid)          # 模拟 _load_owned 先读一次
    assert stale.status == "PENDING"

    other = SessionLocal()                    # 另一个请求已经执行完毕
    try:
        row = other.get(McpProposal, pid)
        row.status = "APPLIED"
        other.commit()
    finally:
        other.close()

    # 本会话里的实例仍是陈旧的 PENDING —— 执行时必须重新读库。
    assert stale.status == "PENDING"
    out = svc.execute_proposal(
        db, proposal_id=pid, book_id=book.id, user=admin_user,
        preview_digest=proposal["preview_digest"])
    assert out["status"] == "APPLIED"
    assert _rows(db, Voucher) == [], "第二个请求又落了一遍业务"


def test_驳回时提案行必须是刷新后的_不能把已执行的改回已驳回(
        db, book, subjects, admin_user):
    """已执行的提案不能被一个「读到旧状态」的驳回改写掉。"""
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))
    pid = proposal["id"]

    db.get(McpProposal, pid)                  # 模拟 _load_owned 先读一次
    held = db.get(McpProposal, pid)           # 持有引用：identity map 是弱引用
    assert held.status == "PENDING"

    other = SessionLocal()                    # 另一个请求已经执行完毕
    try:
        row = other.get(McpProposal, pid)
        row.status = "APPLIED"
        other.commit()
    finally:
        other.close()

    with pytest.raises(svc.ProposalConflict):
        svc.reject_proposal(
            db, proposal_id=pid, book_id=book.id, user=admin_user,
            preview_digest=proposal["preview_digest"])

    db.expire_all()
    assert db.get(McpProposal, pid).status == "APPLIED"
    assert _rows(db, Voucher) == []


def test_restore_revokes_pending_proposals(db, book, subjects, admin_user):
    token = _token(db, admin_user)
    proposal = _proposal(db, _principal(token, admin_user), _payload(book, subjects))

    _revoke_pending_proposals(db, {"scope": "BOOK", "book_id": book.id})
    db.commit()

    db.expire_all()
    row = db.get(McpProposal, proposal["id"])
    assert row.status == "REVOKED"
    assert row.error and row.error["code"] == "restore"


# ----------------------------------------------------------- 优化项回归用例


def test_跨年提案免指定范围自动汇总并原子确认(db, book, subjects, admin_user, auth, client):
    """不传 year/period_code 时，允许同一份提案跨年度建凭证，并一次确认落库。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import ensure_book_year
    from app.models import Subject
    from app.seed.chart_of_accounts import install_chart

    ensure_periods(db, book, 2027)
    install_chart(db, book.id, year=2027)
    ensure_book_year(db, book, 2027)
    db.commit()
    subs_2027 = {
        s.code: s for s in db.scalars(
            select(Subject).where(Subject.book_id == book.id, Subject.year == 2027)
        ).all()
    }

    token = _token(db, admin_user)
    ops = [
        _create_op(subjects, when="2026-12-20"),
        _create_op(subs_2027, when="2027-01-10"),
    ]
    payload = svc.ProposalIn(
        book_id=book.id,
        idempotency_key="cross-year-1",
        reason="跨年补录两张凭证",
        operations=ops,
    )
    proposal = _proposal(db, _principal(token, admin_user), payload)
    assert proposal["period_code"] == "2026~2027"
    assert proposal["periods"] == ["2026-12", "2027-01"]

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"], "password": "admin123"},
        headers=auth,
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "APPLIED"
    vouchers = _rows(db, Voucher)
    assert len(vouchers) == 2
    assert {v.voucher_date.year for v in vouchers} == {2026, 2027}


def test_同一提案合并新增修改删除原子执行(
        db, book, subjects, admin_user, auth, client, make_voucher):
    """create_voucher + update_voucher + delete_voucher 在同一份提案里一次确认原子完成。"""
    v_update = make_voucher("2026-01-10", dr=[("1001", "10.00", "旧借")],
                            cr=[("1002", "10.00", "旧贷")])
    v_delete = make_voucher("2026-01-12", dr=[("1001", "20.00", "删借")],
                            cr=[("1002", "20.00", "删贷")])
    update_id, delete_id = v_update.id, v_delete.id
    token = _token(db, admin_user)
    ops = [
        {
            "action": "delete_voucher",
            "voucher_id": delete_id,
            "expected_version": version_token(v_delete.updated_at),
        },
        {
            "action": "update_voucher",
            "voucher_id": update_id,
            "expected_version": version_token(v_update.updated_at),
            "voucher_date": "2026-01-10",
            "entries": [
                {"subject_id": subjects["1001"].id, "direction": "DEBIT",
                 "amount": "55.00", "summary": "改后借"},
                {"subject_id": subjects["1002"].id, "direction": "CREDIT",
                 "amount": "55.00", "summary": "改后贷"},
            ],
            "remark": "改后备注",
        },
        _create_op(subjects, debit="88.00", credit="88.00", when="2026-01-15"),
    ]
    proposal = _proposal(
        db, _principal(token, admin_user),
        svc.ProposalIn(book_id=book.id, idempotency_key="mixed-cud-1",
                       reason="合并删改增", operations=ops),
    )
    assert [op["action"] for op in proposal["operations"]] == [
        "delete_voucher", "update_voucher", "create_voucher"]
    assert proposal["operations"][0]["before"]["voucher_no"] == v_delete.voucher_no
    assert proposal["operations"][0]["after"] is None

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"], "password": "admin123"},
        headers=auth,
    )
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Voucher, delete_id) is None, "应被删除的凭证还在"
    updated = db.get(Voucher, update_id)
    assert updated is not None and updated.remark == "改后备注"
    assert sum(e.amount for e in updated.entries if e.direction == "DEBIT") == 55
    all_v = _rows(db, Voucher)
    assert len(all_v) == 2


def test_批量提案一次返回所有失败动作定位(db, book, subjects, admin_user):
    """多条失败动作应一次聚合报错，标明第几个动作，而不是遇到第一条就中止。"""
    token = _token(db, admin_user)
    ops = [
        _create_op(subjects, debit="100.00", credit="90.00", when="2026-01-10"),
        _create_op(subjects, debit="50.00", credit="40.00", when="2026-01-11"),
    ]
    with pytest.raises(McpBadRequest) as ei:
        _proposal(db, _principal(token, admin_user),
                  _payload(book, subjects, operations=ops))
    msg = str(ei.value)
    assert "第 1 个动作" in msg and "第 2 个动作" in msg, msg


def test_修改凭证保留原辅助核算并支持显式更新(
        db, book, subjects, admin_user, auth, client):
    """update_voucher 省略 aux_ref 时保留原值；显式传入时更新为新值。"""
    from app.accounting.vouchers import create_voucher
    from datetime import date

    v = create_voucher(
        db, book_id=book.id, user=admin_user, voucher_date=date(2026, 1, 15),
        entries=[
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "100.00", "summary": "收款", "aux_ref": {"customer": "客户A"}},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "100.00", "summary": "收款"},
        ],
        remark="带辅助核算", commit=True,
    )
    token = _token(db, admin_user)
    # 1. 省略 aux_ref → 沿用原辅助核算
    p1 = _proposal(db, _principal(token, admin_user), _payload(book, subjects, operations=[{
        "action": "update_voucher",
        "voucher_id": v.id,
        "expected_version": version_token(v.updated_at),
        "voucher_date": "2026-01-15",
        "entries": [
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "120.00", "summary": "收款改额"},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "120.00", "summary": "收款改额"},
        ],
    }]))
    assert p1["operations"][0]["after"]["entries"][0]["aux_ref"] == {"customer": "客户A"}
    r1 = client.post(
        f"/api/books/{book.id}/mcp-proposals/{p1['id']}/confirm",
        json={"preview_digest": p1["preview_digest"], "password": "admin123"},
        headers=auth,
    )
    assert r1.status_code == 200, r1.text
    db.expire_all()
    v = db.get(Voucher, v.id)
    assert v.entries[0].aux_ref == {"customer": "客户A"}

    # 2. 显式更新 aux_ref → 落库为新值
    p2 = _proposal(db, _principal(token, admin_user), _payload(book, subjects, operations=[{
        "action": "update_voucher",
        "voucher_id": v.id,
        "expected_version": version_token(v.updated_at),
        "voucher_date": "2026-01-15",
        "entries": [
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "120.00", "summary": "换客户", "aux_ref": {"customer": "客户B"}},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT",
             "amount": "120.00", "summary": "换客户"},
        ],
    }]))
    assert p2["operations"][0]["after"]["entries"][0]["aux_ref"] == {"customer": "客户B"}
    r2 = client.post(
        f"/api/books/{book.id}/mcp-proposals/{p2['id']}/confirm",
        json={"preview_digest": p2["preview_digest"], "password": "admin123"},
        headers=auth,
    )
    assert r2.status_code == 200, r2.text
    db.expire_all()
    assert db.get(Voucher, v.id).entries[0].aux_ref == {"customer": "客户B"}


def test_同幂等键重试返回实时有效性状态(db, book, subjects, admin_user):
    """期间锁账后，用同一个 idempotency_key 重试应反映实时 blocked 状态而非静态旧状态。"""
    token = _token(db, admin_user)
    principal = _principal(token, admin_user)
    payload = _payload(book, subjects, key="live-idemp-1")
    first = _proposal(db, principal, payload)
    assert first["can_confirm"] is True

    period = db.scalar(select(Period).where(Period.book_id == book.id, Period.month == 1))
    period.locked = True
    db.commit()

    second = _proposal(db, principal, payload)
    assert second["id"] == first["id"]
    assert second["can_confirm"] is False
    assert second["blocked_reason"]
