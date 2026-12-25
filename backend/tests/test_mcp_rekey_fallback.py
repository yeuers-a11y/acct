"""MCP 提案「同键异内容」自动换键兜底（2026-12-25）。

**守的是笨 agent 不再卡死。** agent 常把同一把 ``idempotency_key`` 带在
「改了内容的重提」上；从前服务端硬回「该幂等键已用于另一份内容不同的提案，
请换一个键」，笨 agent 不换键，原地重试到轮次耗尽。现在服务端按本次内容
派生一把新键、新建（或复用同内容的）提案，并在 ``rekeyed_from`` 与
``notes`` 首条写明旧键、旧提案当前状态与新键。

同时不能破坏既有语义：

* 同键**同内容**仍回原提案（不触发换键）；
* 旧键的提案**不被修改、续期或删除**；
* 「旧键 + 新内容」重复重试仍命中同一张新提案（不重复落）；
* 新键的提案可正常确认/过期，过期后同键重试仍拿回那张死提案（不续期）；
* 同内容已有提案时不再造第二张。
"""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import McpProposal, McpToken, Subject, Voucher

from tests.test_mcp_auth import issue
from tests.test_mcp_proposal_tools import _payload
from tests.test_mcp_self_service import call_tool


@pytest.fixture
def token(client, auth, admin_user, monkeypatch) -> str:
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://books.example.com")
    plain = issue(client, auth, admin_user.id, name="换键兜底 agent")
    with SessionLocal() as s:
        row = s.scalar(select(McpToken).where(
            McpToken.user_id == admin_user.id, McpToken.name == "换键兜底 agent"))
        row.can_propose_changes = True
        row.can_propose_accounting_changes = True
        s.commit()
    return plain


def _propose(client, token, body) -> dict:
    status, out = call_tool(client, token, "propose_voucher_changes", body)
    assert status == 200, out
    assert not (out or {}).get("error"), out
    return out


def _propose_accounting(client, token, body) -> dict:
    status, out = call_tool(client, token, "propose_accounting_changes", body)
    assert status == 200, out
    assert not (out or {}).get("error"), out
    return out


def _voucher_count(book_id: int) -> int:
    with SessionLocal() as s:
        return int(s.scalar(
            select(func.count()).select_from(Voucher)
            .where(Voucher.book_id == book_id)) or 0)


def _token_proposal_count(token_id: int) -> int:
    with SessionLocal() as s:
        return int(s.scalar(
            select(func.count()).select_from(McpProposal)
            .where(McpProposal.source_token_id == token_id)) or 0)


def _changed_payload(book, subjects) -> dict:
    """与 ``_payload`` 不同内容的凭证提案（金额改成 1300）。"""
    body = _payload(book, subjects)
    body["operations"][0]["entries"] = [
        {"subject_id": subjects["560207"].id, "direction": "DEBIT",
         "amount": "1300.00", "summary": "3月房租"},
        {"subject_id": subjects["1002"].id, "direction": "CREDIT",
         "amount": "1300.00", "summary": "付3月房租"},
    ]
    return body


# --------------------------------------------------------------------- 凭证提案


def test_同键异内容自动换键_旧提案不动_新键可复用(
        client, book, subjects, token):
    """同一把键换内容重提：不报错，拿到新提案；旧提案原样；新键重试回同一张。"""
    first_body = _payload(book, subjects)
    old_key = first_body["idempotency_key"]
    first = _propose(client, token, first_body)
    old_id = first["proposal"]["id"]

    changed = _changed_payload(book, subjects)
    changed["idempotency_key"] = old_key
    second = _propose(client, token, changed)

    new_proposal = second["proposal"]
    new_id = new_proposal["id"]
    new_key = new_proposal["idempotency_key"]
    assert new_id != old_id, "同键异内容仍拿回了旧提案"
    assert new_key and new_key != old_key, new_key

    info = new_proposal.get("rekeyed_from")
    assert info and info["idempotency_key"] == old_key, info
    assert info["proposal_id"] == old_id, info
    assert info["new_idempotency_key"] == new_key, info
    assert info["status"] == "PENDING", info
    assert info["created_new_proposal"] is True, info

    # notes 第一条要让笨 agent 一看就照做：点名旧键、新键、旧提案状态，
    # 并且明确说不要再用旧键。
    head = second["notes"][0]
    assert old_key in head and new_key in head and old_id in head, head
    assert "不要再用旧键" in head, head
    assert "内容不同" in head, head

    # 旧提案一个字都没动：仍是原键、原摘要、PENDING；恰好两份提案。
    with SessionLocal() as s:
        old = s.get(McpProposal, old_id)
        new_row = s.get(McpProposal, new_id)
        token_id = int(old.source_token_id)
        assert old.idempotency_key == old_key
        assert old.status == "PENDING"
        assert old.request_digest != new_row.request_digest
        assert new_row.idempotency_key == new_key
    assert _token_proposal_count(token_id) == 2

    # 「旧键 + 新内容」再重试：命中同一张新提案，不重复落。
    third = _propose(client, token, changed)
    assert third["proposal"]["id"] == new_id
    assert _token_proposal_count(token_id) == 2, "换键后的重试又造了一张"

    # 拿回执里给的新键重试同一内容：也回这张。
    with_new_key = dict(changed)
    with_new_key["idempotency_key"] = new_key
    fourth = _propose(client, token, with_new_key)
    assert fourth["proposal"]["id"] == new_id
    assert "rekeyed_from" not in fourth["proposal"]

    # 提案本身不落业务数据。
    assert _voucher_count(book.id) == 0


def test_同键同内容仍回原提案_不触发换键(client, book, subjects, token):
    body = _payload(book, subjects)
    first = _propose(client, token, body)
    second = _propose(client, token, body)
    assert second["proposal"]["id"] == first["proposal"]["id"]
    assert "rekeyed_from" not in second["proposal"]
    assert not any("自动换用新键" in n for n in second["notes"]), second["notes"]


def test_同内容已有别的键的提案_换键时直接沿用不再造第二张(
        client, book, subjects, token):
    """内容 B 已经用另一把键提过：拿「被占用的旧键 + 内容 B」来时复用那张。"""
    a = _payload(book, subjects)
    first = _propose(client, token, a)          # 键 K 属于内容 A
    old_id = first["proposal"]["id"]
    with SessionLocal() as s:
        token_id = int(s.get(McpProposal, old_id).source_token_id)

    b = _changed_payload(book, subjects)  # 内容 B，用一把新键先提过
    b_first = _propose(client, token, b)
    b_id = b_first["proposal"]["id"]

    b_again = dict(b)
    b_again["idempotency_key"] = a["idempotency_key"]
    got = _propose(client, token, b_again)
    assert got["proposal"]["id"] == b_id, "同内容被造出了第二张提案"
    info = got["proposal"]["rekeyed_from"]
    assert info["created_new_proposal"] is False, info
    assert _token_proposal_count(token_id) == 2


def test_换键后的新提案可正常确认落库(client, auth, book, subjects, token):
    """兜底出来的新提案不是残次品：复核确认后照常保存凭证，旧提案仍不动。"""
    first_body = _payload(book, subjects)
    old_key = first_body["idempotency_key"]
    first = _propose(client, token, first_body)
    old_id = first["proposal"]["id"]

    changed = _changed_payload(book, subjects)
    changed["idempotency_key"] = old_key
    second = _propose(client, token, changed)
    new_proposal = second["proposal"]

    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{new_proposal['id']}/confirm",
        json={"preview_digest": new_proposal["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "APPLIED"
    assert _voucher_count(book.id) == 1

    with SessionLocal() as s:
        assert s.get(McpProposal, old_id).status == "PENDING"
        assert s.get(McpProposal, new_proposal["id"]).status == "APPLIED"


def test_换键后的新提案过期不续期(client, book, subjects, token):
    """新键同样遵守「过期提案不续期」：同键重试拿回的还是那张 EXPIRED。"""
    first_body = _payload(book, subjects)
    old_key = first_body["idempotency_key"]
    _propose(client, token, first_body)

    changed = _changed_payload(book, subjects)
    changed["idempotency_key"] = old_key
    second = _propose(client, token, changed)
    new_id = second["proposal"]["id"]
    new_key = second["proposal"]["idempotency_key"]

    with SessionLocal() as s:
        row = s.get(McpProposal, new_id)
        row.expires_at = row.expires_at - timedelta(hours=2)
        s.commit()

    with_new_key = dict(changed)
    with_new_key["idempotency_key"] = new_key
    again = _propose(client, token, with_new_key)
    assert again["proposal"]["id"] == new_id
    assert again["proposal"]["status"] == "EXPIRED"
    assert again["proposal"]["can_confirm"] is False
    # 仍拿旧键来重试也是回这张 EXPIRED，不会因为换键再生成一张。
    again_old_key = _propose(client, token, changed)
    assert again_old_key["proposal"]["id"] == new_id
    assert again_old_key["proposal"]["status"] == "EXPIRED"
    # 拿回的是已过期死提案时，首条 note 不能再叫 agent「后续重试请用新键」，
    # 否则与下面那条「请更换一个新的 idempotency_key」直接打架。
    head = again_old_key["notes"][0]
    assert "后续重试本次请求请用新键" not in head, head
    assert "更换一把全新的 idempotency_key" in head, head


# --------------------------------------------------------------------- 账务变更提案


def test_账务提案同键异内容自动换键并只执行一次(client, book, token):
    """直接执行的动作：同键换内容后按新内容执行一次，重试不再执行第二遍。"""
    base = {
        "book": book.id,
        "reason": "换键兜底：新增科目",
        "operations": [{"action": "create_subject", "year": 2026, "code": "9911",
                        "name": "换键兜底科目一", "category": "ASSET"}],
        "idempotency_key": "acct-same-key",
    }
    first = _propose_accounting(client, token, base)
    assert first["proposal"]["status"] == "APPLIED", first
    old_id = first["proposal"]["id"]

    changed = {
        **base,
        "operations": [{"action": "create_subject", "year": 2026, "code": "9912",
                        "name": "换键兜底科目二", "category": "ASSET"}],
    }
    second = _propose_accounting(client, token, changed)
    new_proposal = second["proposal"]
    assert new_proposal["id"] != old_id
    assert new_proposal["status"] == "APPLIED", new_proposal
    assert new_proposal["executed_directly"] is True
    new_key = new_proposal["idempotency_key"]
    assert new_key and new_key != "acct-same-key"

    info = new_proposal["rekeyed_from"]
    assert info["idempotency_key"] == "acct-same-key", info
    assert info["proposal_id"] == old_id, info
    assert info["new_idempotency_key"] == new_key, info
    assert info["status"] == "APPLIED", info
    head = second["notes"][0]
    assert "acct-same-key" in head and new_key in head, head
    assert "不要再用旧键" in head, head
    assert "直接执行落库" in head, head

    with SessionLocal() as s:
        token_id = int(s.get(McpProposal, old_id).source_token_id)
        codes = list(s.scalars(select(Subject.code).where(
            Subject.book_id == book.id, Subject.year == 2026,
            Subject.code.in_(["9911", "9912"]))).all())
        assert sorted(codes) == ["9911", "9912"], codes

    # 「旧键 + 新内容」再重试：拿回同一份回执，不会第二次执行。
    third = _propose_accounting(client, token, changed)
    assert third["proposal"]["id"] == new_proposal["id"]
    assert "没有重复执行" in third["notes"][0], third["notes"][0]
    assert _token_proposal_count(token_id) == 2
    with SessionLocal() as s:
        assert int(s.scalar(select(func.count()).select_from(Subject).where(
            Subject.book_id == book.id, Subject.year == 2026,
            Subject.code == "9912")) or 0) == 1


def test_账务提案同键同内容仍回原回执(client, book, token):
    body = {
        "book": book.id,
        "reason": "换键兜底：同内容重试",
        "operations": [{"action": "create_subject", "year": 2026, "code": "9913",
                        "name": "换键兜底科目三", "category": "ASSET"}],
        "idempotency_key": "acct-same-content",
    }
    first = _propose_accounting(client, token, body)
    second = _propose_accounting(client, token, body)
    assert second["proposal"]["id"] == first["proposal"]["id"]
    assert "rekeyed_from" not in second["proposal"]
    assert not any("自动换用新键" in n for n in second["notes"]), second["notes"]


def test_跨工具同键异内容自动换键_凭证提案后接账务提案(
        client, book, subjects, token):
    """笨 agent 常见模式：先提凭证提案用了键 K，紧接着调账务提案又传同一个 K。"""
    v_body = _payload(book, subjects)
    shared_key = v_body["idempotency_key"]
    v_first = _propose(client, token, v_body)
    v_id = v_first["proposal"]["id"]

    a_body = {
        "book": book.id,
        "reason": "换键兜底：跨工具复用旧键",
        "operations": [{"action": "create_subject", "year": 2026, "code": "9914",
                        "name": "跨工具换键科目", "category": "ASSET"}],
        "idempotency_key": shared_key,
    }
    a_out = _propose_accounting(client, token, a_body)
    ap = a_out["proposal"]
    assert ap["id"] != v_id
    assert ap["status"] == "APPLIED"
    assert ap["executed_directly"] is True
    assert ap["idempotency_key"] != shared_key
    assert ap["rekeyed_from"]["proposal_id"] == v_id
    assert ap["rekeyed_from"]["idempotency_key"] == shared_key
    assert ap["rekeyed_from"]["status"] == "PENDING"

    # 先前的凭证提案原样保持 PENDING。
    with SessionLocal() as s:
        old = s.get(McpProposal, v_id)
        assert old.idempotency_key == shared_key
        assert old.status == "PENDING"


def test_需密码确认的账务提案同键异内容自动换键(
        client, auth, book, subjects, token):
    """需人工密码复核的账务变更（删凭证）：同键异内容同样自动换键并可确认。"""
    # 先用正常流程建一张凭证，供 delete_voucher 删。
    v_prop = _propose(client, token, _payload(book, subjects))["proposal"]
    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{v_prop['id']}/confirm",
        json={"preview_digest": v_prop["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r.status_code == 200, r.text
    with SessionLocal() as s:
        voucher_id = int(s.scalar(select(Voucher.id).where(
            Voucher.book_id == book.id)))

    # 先用键 K 做一次免验证科目新增。
    shared_key = "acct-pending-rekey"
    first = _propose_accounting(client, token, {
        "book": book.id,
        "reason": "换键兜底：先占键",
        "operations": [{"action": "create_subject", "year": 2026, "code": "9915",
                        "name": "占位科目", "category": "ASSET"}],
        "idempotency_key": shared_key,
    })

    # 再用同一把键 K 提删凭证（需密码确认 ⇒ PENDING + review_url）。
    second = _propose_accounting(client, token, {
        "book": book.id,
        "reason": "换键兜底：删凭证",
        "operations": [{
            "action": "delete_voucher",
            "voucher_ids": [voucher_id],
        }],
        "idempotency_key": shared_key,
    })
    p = second["proposal"]
    assert p["id"] != first["proposal"]["id"]
    assert p["status"] == "PENDING"
    assert p["executed_directly"] is False
    assert p["review_url"]
    assert p["idempotency_key"] != shared_key
    assert p["rekeyed_from"]["proposal_id"] == first["proposal"]["id"]
    assert p["rekeyed_from"]["status"] == "APPLIED"
    assert "生成下面这张新提案" in second["notes"][0], second["notes"][0]

    # 审核确认后凭证确实被删掉。
    r2 = client.post(
        f"/api/books/{book.id}/mcp-proposals/{p['id']}/confirm",
        json={"preview_digest": p["preview_digest"],
              "password": "admin123"}, headers=auth)
    assert r2.status_code == 200, r2.text
    assert r2.json()["status"] == "APPLIED"
    assert _voucher_count(book.id) == 0


def test_账务直接执行并发同键异内容自动换键且不记执行失败审计(
        client, book, token, monkeypatch):
    """并发下另一份内容抢先占了同一把键：回滚后换键重试成功，不留 MCP_EXECUTE_FAILED。"""
    from datetime import datetime, timezone
    import uuid

    from app.accounting import mcp_actions as svc
    from app.models import AuditLog

    shared_key = f"race-key-{uuid.uuid4().hex[:8]}"
    winner_id = f"winner-{uuid.uuid4().hex[:12]}"
    orig_commit = svc._commit_or_conflict
    injected = {"done": False}

    def commit_after_rival(db, principal, idempotency_key, digest):
        if not injected["done"] and idempotency_key == shared_key:
            injected["done"] = True
            with SessionLocal() as rival:
                rival.add(McpProposal(
                    id=winner_id,
                    book_id=book.id,
                    owner_user_id=principal.user_id,
                    source_token_id=principal.token_id,
                    source_token_name=principal.token_name,
                    period_code="",
                    idempotency_key=shared_key,
                    request_digest="0" * 64,
                    format_version=2,
                    action_family="SUBJECT_ADMIN",
                    requires_password=False,
                    password_reason="",
                    reason="并发抢先占位",
                    operations=[],
                    dependencies={},
                    preview_digest="1" * 64,
                    status="APPLIED",
                    executed_directly=True,
                    result=[],
                    expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
                    decided_at=datetime.now(timezone.utc),
                ))
                rival.commit()
        return orig_commit(db, principal, idempotency_key, digest)

    monkeypatch.setattr(svc, "_commit_or_conflict", commit_after_rival)

    out = _propose_accounting(client, token, {
        "book": book.id,
        "reason": "并发撞键兜底",
        "operations": [{"action": "create_subject", "year": 2026, "code": "9916",
                        "name": "并发换键科目", "category": "ASSET"}],
        "idempotency_key": shared_key,
    })
    assert injected["done"] is True
    p = out["proposal"]
    assert p["id"] != winner_id
    assert p["status"] == "APPLIED"
    assert p["executed_directly"] is True
    assert p["idempotency_key"] != shared_key
    assert p["rekeyed_from"]["proposal_id"] == winner_id
    assert p["rekeyed_from"]["idempotency_key"] == shared_key

    with SessionLocal() as s:
        failed_audits = list(s.scalars(select(AuditLog).where(
            AuditLog.book_id == book.id,
            AuditLog.action == "MCP_EXECUTE_FAILED")).all())
        assert failed_audits == [], "并发撞键换键重试不应留下执行失败审计"
        subj = s.scalar(select(Subject).where(
            Subject.book_id == book.id, Subject.year == 2026,
            Subject.code == "9916"))
        assert subj is not None
