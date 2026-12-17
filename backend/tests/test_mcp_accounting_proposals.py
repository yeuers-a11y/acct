"""MCP 第二阶段账务变更：动作模型、密码策略、冻结与执行闭环。

**免身份验证的动作由 AI 直接执行**（2026-11-14 用户定的口径）：不需要身份
验证的动作**没有审核链接**，调用即落库；需要身份验证的动作照旧产出待审
提案，由本人复核密码确认后才落库。

**这组用例只走隔离测试库**，不碰真实账套。每个用例都用 conftest 的
``book`` 夹具（全新账套 + 标准科目表）。
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import event, select

from app.accounting import mcp_actions as svc
from app.accounting import subjects as svc_subjects
from app.core.config import settings
from app.core.db import SessionLocal
from app.mcp.auth import McpPrincipal, token_digest
from app.mcp.errors import McpBadRequest, McpForbiddenError
from app.models import (AuditLog, McpProposal, McpToken, Period, PeriodOpening,
                        Subject, SysUser, Voucher)
from app.models.mcp_proposal import STATUS_APPLIED, STATUS_PENDING

PERIOD = "2026-09"
WHEN = "2026-09-10"


@pytest.fixture(autouse=True)
def _accounting_env(monkeypatch):
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_write_proposals_enabled", True)
    monkeypatch.setattr(settings, "mcp_review_base_url", "http://localhost:5173")
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)


def _token(db, user, *, accounting=True, voucher=False, **kwargs):
    row = McpToken(
        name=f"账务 agent {uuid.uuid4().hex[:6]}",
        token_hash=token_digest("mcp_" + uuid.uuid4().hex),
        user_id=user.id, enabled=True,
        can_propose_changes=voucher,
        can_propose_accounting_changes=accounting,
        **kwargs,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _principal(token, user):
    return McpPrincipal(user_id=user.id, username=user.username,
                        token_id=token.id, token_name=token.name)


def _create(db, token, user, book, operations, key=None):
    payload = svc.AccountingProposalIn(
        book_id=book.id,
        idempotency_key=key or uuid.uuid4().hex,
        reason="第二阶段测试",
        operations=operations,
    )
    return svc.create_accounting_proposal(_principal(token, user), payload)


def _direct(proposal: dict) -> dict:
    """免身份验证的动作的**直接执行**结局：落库了，没有审核链接。"""
    assert proposal["status"] == "APPLIED", proposal
    assert proposal["executed_directly"] is True, proposal
    assert not proposal["review_url"], "直接执行没有审核链接"
    assert proposal["can_confirm"] is False, proposal
    assert proposal["result"], proposal
    return proposal


def _pending(proposal: dict) -> dict:
    """需要身份验证的动作的结局：待审提案，业务数据一个数都没变。"""
    assert proposal["status"] == "PENDING", proposal
    assert proposal["executed_directly"] is False, proposal
    assert proposal["review_url"], proposal
    assert proposal["can_confirm"] is True, proposal
    assert not proposal["result"], proposal
    return proposal


def _confirm(client, auth, book, proposal, password=None):
    body = {"preview_digest": proposal["preview_digest"]}
    if password is not None:
        body["password"] = password
    return client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json=body, headers=auth)


def _subject(db, book, code, year=2026):
    return db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == year, Subject.code == code))


# --------------------------------------------------------------------- 能力位


def test_第二阶段能力位关闭时拒绝_首期能力不自动扩权(db, book, subjects, admin_user):
    only_voucher = _token(db, admin_user, accounting=False, voucher=True)
    with pytest.raises(McpForbiddenError):
        _create(db, only_voucher, admin_user, book, [{
            "action": "create_subject", "year": 2026, "code": "9901",
            "name": "AI 科目", "category": "ASSET"}])

    off = _token(db, admin_user, accounting=False)
    assert off.can_propose_accounting_changes is False
    with pytest.raises(McpForbiddenError):
        _create(db, off, admin_user, book, [{
            "action": "create_subject", "year": 2026, "code": "9902",
            "name": "AI 科目", "category": "ASSET"}])


def test_全局开关关闭时拒绝(db, book, admin_user, monkeypatch):
    token = _token(db, admin_user)
    monkeypatch.setattr(settings, "mcp_accounting_proposals_enabled", False)
    with pytest.raises(McpForbiddenError):
        _create(db, token, admin_user, book, [{
            "action": "create_subject", "year": 2026, "code": "9903",
            "name": "AI 科目", "category": "ASSET"}])


def test_没配审核基址_直接执行照做_要密码的动作照拒(
        db, book, subjects, admin_user, make_voucher, monkeypatch):
    """免验证的动作压根没有审核链接 —— 没配 MCP_REVIEW_BASE_URL 也照样能改账。

    反过来：要给人看链接的动作仍然要有基址。配不出来就别留一张点不开的
    待审提案（配置缺失时提前拒绝，不回一个空链接）。
    """
    monkeypatch.setattr(settings, "mcp_review_base_url", "")
    token = _token(db, admin_user)

    proposal = _create(db, token, admin_user, book, [{
        "action": "create_subject", "year": 2026, "code": "9951",
        "name": "无基址科目", "category": "ASSET"}])
    _direct(proposal)
    db.expire_all()
    assert _subject(db, book, "9951") is not None, "直接执行不该被基址挡住"

    voucher = make_voucher(WHEN, dr=[("1001", "10.00", "借")],
                           cr=[("1002", "10.00", "贷")])
    with pytest.raises(McpForbiddenError):
        _create(db, token, admin_user, book, [{
            "action": "delete_voucher", "voucher_ids": [voucher.id]}])
    db.expire_all()
    assert db.scalar(select(McpProposal).where(
        McpProposal.source_token_id == token.id,
        McpProposal.status == "PENDING")) is None, "没有链接就别留待审提案"


def test_未知动作与混合动作族被拒绝(book):
    with pytest.raises(ValidationError):
        svc.AccountingProposalIn(
            book_id=book.id, idempotency_key="x", reason="x",
            operations=[{"action": "drop_database"}])
    with pytest.raises(ValidationError):
        svc.AccountingProposalIn(
            book_id=book.id, idempotency_key="x", reason="x",
            operations=[
                {"action": "create_subject", "year": 2026, "code": "9904",
                 "name": "AI 科目", "category": "ASSET"},
                {"action": "post_vouchers", "voucher_ids": [1]},
            ])


@pytest.mark.parametrize("operations", [
    pytest.param([{
        "action": "create_subject", "year": 2026, "code": "9981",
        "name": "父科目越界", "category": "ASSET",
        "parent_id": 2147483648,
    }], id="父科目编号"),
    pytest.param([{
        "action": "rename_subject", "year": 2026,
        "subject_id": 2147483648, "name": "改名越界",
    }], id="科目改名编号"),
    pytest.param([{
        "action": "recode_subject", "year": 2026,
        "subject_id": 2147483648, "code": "9982",
    }], id="科目改编码编号"),
    pytest.param([{
        "action": "delete_subject", "year": 2026,
        "subject_id": 2147483648,
    }], id="科目删除编号"),
    pytest.param([{
        "action": "delete_voucher", "voucher_ids": [2147483648],
    }], id="凭证编号列表"),
])
def test_账务变更动作越界编号在校验层拒绝(db, book, admin_user, operations):
    token = _token(db, admin_user)

    with pytest.raises(ValidationError):
        _create(db, token, admin_user, book, operations)


def test_账务变更提案越界账套编号在校验层拒绝(db, book, admin_user):
    token = _token(db, admin_user)

    with pytest.raises(ValidationError):
        svc.create_accounting_proposal(
            _principal(token, admin_user),
            svc.AccountingProposalIn(
                book_id=2147483648,
                idempotency_key="oversized-book",
                reason="越界账套",
                operations=[{
                    "action": "delete_voucher", "voucher_ids": [1],
                }],
            ),
        )


# --------------------------------------------------------------------- 科目


def test_科目编码写成数字也能用(db, book, admin_user):
    """客户端把「9901」这种编码**转成了数字** —— 科目照样建得起来。

    **金额那次事故的同一个成因**：客户端的参数编码层会把「能解析成数字的
    字符串」自动转成 JSON 数字。编码本身就是**合法的数字**，agent 改不掉
    （它写的就是编码），服务端必须照收并归一成字符串。

    代价说清楚：前导零在客户端那一步就丢了（``"0101"`` → ``101``），
    这一条服务端补不回来。
    """
    token = _token(db, admin_user)
    proposal = _create(db, token, admin_user, book, [{
        "action": "create_subject", "year": 2026, "code": 9901,
        "name": "AI 数字编码科目", "category": "ASSET"}])
    _direct(proposal)

    db.expire_all()
    created = _subject(db, book, "9901")
    assert created is not None and created.code == "9901"


def test_创建科目免密码_直接执行不留待审提案(db, book, admin_user):
    token = _token(db, admin_user)
    proposal = _create(db, token, admin_user, book, [{
        "action": "create_subject", "year": 2026, "code": "9901",
        "name": "AI 新增科目", "category": "ASSET"}])
    _direct(proposal)
    assert proposal["action_family"] == "SUBJECT"

    db.expire_all()
    created = _subject(db, book, "9901")
    assert created is not None and created.name == "AI 新增科目"
    # 不需要人确认的东西不该躺在待审列表里。
    assert db.scalar(select(McpProposal).where(
        McpProposal.book_id == book.id,
        McpProposal.status == "PENDING")) is None


def test_改名零余额直接执行_有余额要密码(db, book, subjects, admin_user, auth,
                                  client, make_voucher):
    token = _token(db, admin_user)
    zero = _create(db, token, admin_user, book, [{
        "action": "rename_subject", "year": 2026,
        "subject_id": subjects["1001"].id, "name": "库存现金改名"}])
    _direct(zero)
    db.expire_all()
    assert db.get(Subject, subjects["1001"].id).name == "库存现金改名"

    # 有已记账余额：改名要密码，产出待审提案，**没有当场改名**。
    make_voucher(WHEN, dr=[("1001", "100.00", "借")],
                 cr=[("1002", "100.00", "贷")], posted=True)
    db.expire_all()
    Subject_ = db.get(Subject, subjects["1001"].id)
    assert svc_subjects.subject_facts(db, Subject_)["has_balance"] is True
    proposal = _create(db, token, admin_user, book, [{
        "action": "rename_subject", "year": 2026,
        "subject_id": Subject_.id, "name": "有余额改名"}])
    _pending(proposal)
    assert proposal["requires_password"] is True
    db.expire_all()
    assert db.get(Subject, Subject_.id).name == "库存现金改名"

    r = _confirm(client, auth, book, proposal)
    assert r.status_code == 400, r.text
    db.expire_all()
    assert db.get(Subject, Subject_.id).name == "库存现金改名"

    r = _confirm(client, auth, book, proposal, password="wrong")
    assert r.status_code == 400
    db.expire_all()
    assert db.get(Subject, Subject_.id).name == "库存现金改名"

    r = _confirm(client, auth, book, proposal, password="admin123")
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Subject, Subject_.id).name == "有余额改名"


def test_改编码仅草稿允许_有已记账禁止且密码不能覆盖(db, book, subjects,
                                       admin_user, auth, client, make_voucher):
    token = _token(db, admin_user)
    draft_subject = svc_subjects.create_subject(
        db, book=book, year=2026, code="9952", name="草稿改码科目",
        category="ASSET", direction="DEBIT")
    # 只有未记账分录：允许改编码，且免密码 —— 直接执行。
    make_voucher(WHEN, dr=[("9952", "10.00", "借")],
                 cr=[("1002", "10.00", "贷")])
    db.expire_all()
    draft_subject = db.get(Subject, draft_subject.id)
    proposal = _create(db, token, admin_user, book, [{
        "action": "recode_subject", "year": 2026,
        "subject_id": draft_subject.id, "code": "9952A"}])
    _direct(proposal)
    db.expire_all()
    assert db.get(Subject, draft_subject.id).code == "9952A"

    # 本年已有已记账凭证：改编码直接禁止，给密码也不能覆盖。
    make_voucher(WHEN, dr=[("1002", "1.00", "借")],
                 cr=[("9952A", "1.00", "贷")], posted=True)
    db.expire_all()
    posted_subject = _subject(db, book, "9952A")
    with pytest.raises(McpBadRequest):
        _create(db, token, admin_user, book, [{
            "action": "recode_subject", "year": 2026,
            "subject_id": posted_subject.id, "code": "9952B"}])


def test_改编码写成数字也能用(db, book, admin_user):
    """``recode_subject`` 的新编码同样收数字形态（同一个客户端转法）。

    ``create_subject`` 与 ``recode_subject`` 是**两个模型**，只测一个的话，
    另一个被改回纯 ``str`` 也不会有人发现。
    """
    token = _token(db, admin_user)
    subject = svc_subjects.create_subject(
        db, book=book, year=2026, code="9902", name="待改编码科目",
        category="ASSET", commit=True)
    proposal = _create(db, token, admin_user, book, [{
        "action": "recode_subject", "year": 2026,
        "subject_id": subject.id, "code": 9903}])
    _direct(proposal)

    db.expire_all()
    assert db.get(Subject, subject.id).code == "9903"


def test_删除科目引用阻塞与干净删除(db, book, subjects, periods, admin_user, auth,
                            client, make_voucher):
    token = _token(db, admin_user)
    make_voucher(WHEN, dr=[("1001", "10.00", "借")],
                 cr=[("1002", "10.00", "贷")])
    db.expire_all()
    used = db.get(Subject, subjects["1001"].id)
    with pytest.raises(McpBadRequest):
        _create(db, token, admin_user, book, [{
            "action": "delete_subject", "year": 2026, "subject_id": used.id}])

    # **只有期初余额、一条凭证都没有**的科目：余额本身就挡住删除（用户
    # 2026-11-15 重申的规则）。它免密码，所以这里不是「要密码」而是直接拒绝。
    opening = svc_subjects.create_subject(
        db, book=book, year=2026, code="9903", name="有期初的科目",
        category="ASSET", commit=True)
    db.add(PeriodOpening(book_id=book.id, period_id=periods[1].id,
                         subject_id=opening.id, amount=Decimal("100.00")))
    db.commit()
    with pytest.raises(McpBadRequest, match="仍有余额"):
        _create(db, token, admin_user, book, [{
            "action": "delete_subject", "year": 2026,
            "subject_id": opening.id}])

    # 未被引用的自建科目：免密码删除 —— 直接执行。
    created = svc_subjects.create_subject(
        db, book=book, year=2026, code="9902", name="可删科目",
        category="ASSET", commit=True)
    created_id = created.id
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_subject", "year": 2026, "subject_id": created_id}])
    _direct(proposal)
    db.expire_all()
    assert db.get(Subject, created_id) is None


# --------------------------------------------------------------------- 凭证


def test_删除凭证需要密码(db, book, subjects, admin_user, auth, client,
                    make_voucher):
    token = _token(db, admin_user)
    voucher = make_voucher("2026-01-15", dr=[("1001", "10.00", "借")],
                           cr=[("1002", "10.00", "贷")])
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_voucher", "voucher_ids": [voucher.id]}])
    _pending(proposal)
    assert proposal["requires_password"] is True
    # 格式 2 的依赖里 periods 是 id → 依赖 的 dict；出参仍要给出期间代码，
    # 它同时是 _lock_dependencies 的输入。
    assert proposal["periods"] == ["2026-01"]
    vid = voucher.id

    r = _confirm(client, auth, book, proposal)
    assert r.status_code == 400
    db.expire_all()
    assert db.get(Voucher, vid) is not None

    r = _confirm(client, auth, book, proposal, password="wrong")
    assert r.status_code == 400
    # 错密码沿用首期的持久失败计数；上一步「没带密码」不算一次尝试。
    db.expire_all()
    assert (db.get(SysUser, admin_user.id).failed_logins or 0) == 1
    r = _confirm(client, auth, book, proposal, password="admin123")
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Voucher, vid) is None


def test_记账反记账直接执行(db, book, subjects, admin_user, auth, client,
                    make_voucher):
    token = _token(db, admin_user)
    voucher = make_voucher("2026-01-15", dr=[("1001", "10.00", "借")],
                           cr=[("1002", "10.00", "贷")])
    posted = _create(db, token, admin_user, book, [{
        "action": "post_vouchers", "voucher_ids": [voucher.id]}])
    _direct(posted)
    # 提案行要记住**所属期间**：这一族以前永远拿不到 period_id / period_code
    # （预览行只有期间编码、没有 id），2026-11-14 复核发现并修掉了。
    assert posted["period_code"] == "2026-01", posted
    db.expire_all()
    assert db.get(Voucher, voucher.id).status == "POSTED"

    unposted = _create(db, token, admin_user, book, [{
        "action": "unpost_vouchers", "voucher_ids": [voucher.id]}])
    _direct(unposted)
    db.expire_all()
    assert db.get(Voucher, voucher.id).status == "UNPOSTED"


def test_整理按实际月份距离决定密码(db, book, subjects, admin_user, auth,
                            client, make_voucher, monkeypatch):
    monkeypatch.setattr(svc, "current_month_index",
                        lambda: 2026 * 12 + 11)
    token = _token(db, admin_user)
    # 9 月与 2026-11 相差 2 个月：免密码 —— 直接执行。
    make_voucher("2026-09-20", dr=[("1001", "1.00", "借")],
                 cr=[("1002", "1.00", "贷")])
    make_voucher("2026-09-11", dr=[("1001", "2.00", "借")],
                 cr=[("1002", "2.00", "贷")])
    proposal = _create(db, token, admin_user, book, [{
        "action": "organize_vouchers", "period_code": "2026-09"}])
    _direct(proposal)

    # 8 月与 2026-11 相差 3 个月：要密码 —— 待审提案。
    make_voucher("2026-08-20", dr=[("1001", "1.00", "借")],
                 cr=[("1002", "1.00", "贷")])
    make_voucher("2026-08-11", dr=[("1001", "2.00", "借")],
                 cr=[("1002", "2.00", "贷")])
    proposal = _create(db, token, admin_user, book, [{
        "action": "organize_vouchers", "period_code": "2026-08"}])
    _pending(proposal)
    assert proposal["requires_password"] is True
    r = _confirm(client, auth, book, proposal)
    assert r.status_code == 400


# --------------------------------------------------------------------- 结转/期间


def test_结转损益直接执行(db, book, subjects, admin_user, auth, client,
                  make_voucher):
    token = _token(db, admin_user)
    make_voucher("2026-01-15", dr=[("560207", "100.00", "费用")],
                 cr=[("1002", "100.00", "银行")])
    make_voucher("2026-01-16", dr=[("1002", "500.00", "收款")],
                 cr=[("5001", "500.00", "收入")])
    proposal = _create(db, token, admin_user, book, [{
        "action": "carry_forward_profit", "period_code": "2026-01"}])
    _direct(proposal)
    assert proposal["result"][0]["vouchers"]
    db.expire_all()
    carried = db.scalars(select(Voucher).where(
        Voucher.book_id == book.id, Voucher.source == "CARRY_FORWARD")).all()
    assert len(carried) == 2, "结转损益出两张凭证（收入一张、费用一张）"


def test_直接执行时业务校验没过要说清楚(db, book, subjects, admin_user,
                              make_voucher, monkeypatch):
    """执行期业务校验没过：给一条能看懂的话，别退化成 internal_error。"""
    token = _token(db, admin_user)
    make_voucher("2026-01-15", dr=[("560207", "100.00", "费用")],
                 cr=[("1002", "100.00", "银行")])

    def boom(*args, **kwargs):
        raise ValueError("2026-01 已经结账，不能结转")

    monkeypatch.setattr(svc.svc_periods, "carry_forward_profit", boom)
    with pytest.raises(McpBadRequest) as ei:
        _create(db, token, admin_user, book, [{
            "action": "carry_forward_profit", "period_code": "2026-01"}])
    assert "已经结账" in ei.value.message
    db.expire_all()
    assert not db.scalars(select(Voucher).where(
        Voucher.book_id == book.id, Voucher.source == "CARRY_FORWARD")).all()
    failed = db.scalars(select(AuditLog).where(
        AuditLog.action == "MCP_EXECUTE_FAILED")).all()
    assert failed, "失败也要留痕"
    assert "已经结账" in (failed[-1].detail or ""), "留痕要写清楚失败原因"


def test_直接执行失败审计不依赖回滚后的提案对象(
    db, book, admin_user, monkeypatch
):
    token = _token(db, admin_user)
    created = _create(db, token, admin_user, book, [{
        "action": "create_subject", "year": 2026, "code": "9925",
        "name": "失败审计科目", "category": "ASSET"}])
    db.expire_all()
    row = db.get(McpProposal, created["id"])
    row.status = STATUS_PENDING
    db.commit()
    db.refresh(row)
    proposal_id = row.id
    reason = row.reason

    monkeypatch.setattr(svc, "lock_dependencies", lambda db_, row_: None)
    monkeypatch.setattr(svc, "freshness_problem", lambda db_, row_: "账变了")
    original_rollback = db.rollback

    def rollback_and_detach():
        original_rollback()
        db.expunge_all()

    monkeypatch.setattr(db, "rollback", rollback_and_detach)
    with pytest.raises(svc.ProposalStale):
        svc._execute_directly(db, _principal(token, admin_user), row)

    with SessionLocal() as verify:
        failed = verify.scalar(select(AuditLog).where(
            AuditLog.action == "MCP_EXECUTE_FAILED",
            AuditLog.entity_id == proposal_id))
    assert failed is not None, "原会话已把提案对象摘掉，失败审计仍须用回滚前快照写成"
    assert failed.after["reason"] == reason
    assert failed.after["actions"] == ["create_subject"]


def test_十二月重新结转不被年度结转凭证拖累(db, book, subjects, periods,
                                        admin_user, make_voucher):
    """年度结转那张「2026年 结转本年利润」也是 CARRY_FORWARD。

    重新结转 12 月时若把它当成「本次新建的」算进去，张数就多一张 ——
    12 月的结转必被判 STALE，年底最后一个月反而结不了。
    """
    from app.accounting.periods import (batch_unclose, carry_forward_profit,
                                        year_end_carry)
    from tests.accounting_helpers import close_any

    make_voucher("2026-01-10", dr=[("1002", 1000, "x")],
                 cr=[("5001", 1000, "x")], posted=True)
    make_voucher("2026-12-10", dr=[("1002", 500, "x")],
                 cr=[("5001", 500, "x")], posted=True)
    for m in range(1, 13):
        p = db.get(Period, periods[m].id)
        if p.locked:
            continue
        try:
            carry_forward_profit(db, book.id, p, admin_user)
        except ValueError:
            pass          # 该月没损益，跳过
        close_any(db, book, p, admin_user)
    year_end_carry(db, book, admin_user, 2026, 2027)

    dec = db.get(Period, periods[12].id)
    batch_unclose(db, book.id, dec, admin_user, revert_posting=True, commit=False)
    db.flush()
    make_voucher("2026-12-20", dr=[("1002", 300, "x")],
                 cr=[("5001", 300, "x")])

    token = _token(db, admin_user)
    proposal = _create(db, token, admin_user, book, [{
        "action": "carry_forward_profit", "period_code": "2026-12"}])
    _direct(proposal)
    db.expire_all()
    annual = db.scalars(select(Voucher).where(
        Voucher.book_id == book.id, Voucher.source == "CARRY_FORWARD",
        Voucher.remark.like("2026年 结转本年利润%"))).all()
    assert len(annual) == 1, "年度结转那张不该被动过"


def test_结账与反结账直接执行_反结账不被全局locked拦死(db, book, subjects,
                                     admin_user, auth, client, make_voucher):
    token = _token(db, admin_user)
    make_voucher("2026-01-15", dr=[("1001", "10.00", "借")],
                 cr=[("1002", "10.00", "贷")])
    close = _create(db, token, admin_user, book, [{
        "action": "close_period", "period_code": "2026-01"}])
    _direct(close)
    db.expire_all()
    jan = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.month == 1))
    assert jan.locked is True

    unclose = _create(db, token, admin_user, book, [{
        "action": "unclose_period", "period_code": "2026-01"}])
    _direct(unclose)
    db.expire_all()
    assert jan.locked is False


# --------------------------------------------------------------------- 幂等与审计


def test_直接执行的幂等_同一个键重试不重复落库(db, book, subjects, admin_user,
                                     make_voucher):
    """同一个幂等键重试：拿到**同一份回执**，不会结转两次。"""
    token = _token(db, admin_user)
    make_voucher("2026-01-15", dr=[("560207", "100.00", "费用")],
                 cr=[("1002", "100.00", "银行")])
    make_voucher("2026-01-16", dr=[("1002", "500.00", "收款")],
                 cr=[("5001", "500.00", "收入")])
    first = _create(db, token, admin_user, book, [{
        "action": "carry_forward_profit", "period_code": "2026-01"}],
        key="carry-once")
    _direct(first)
    second = _create(db, token, admin_user, book, [{
        "action": "carry_forward_profit", "period_code": "2026-01"}],
        key="carry-once")
    assert second["id"] == first["id"]
    assert second["status"] == "APPLIED"
    db.expire_all()
    carried = db.scalars(select(Voucher).where(
        Voucher.book_id == book.id, Voucher.source == "CARRY_FORWARD")).all()
    assert len(carried) == 2, "重试不能再多结转一次"


def test_同键并发_后到的拿到先落地那份的回执(db, book, admin_user,
                                          monkeypatch):
    """同一把幂等键的另一个请求刚落地 → 账变了 → 别叫 AI「重新提交」。

    重新提交要用新键，等于把同一件事做两遍（结转会重建结转凭证，凭证号
    都变了）。工具说明承诺的是「同一个幂等键拿到的是同一份回执」。
    """
    token = _token(db, admin_user)
    payload = svc.AccountingProposalIn(
        book_id=book.id, idempotency_key="同键并发", reason="并发测试",
        operations=[{"action": "create_subject", "year": 2026, "code": "9961",
                     "name": "并发科目", "category": "ASSET"}])
    winner_id = "winner-" + uuid.uuid4().hex[:8]

    def fake_freshness(db_, row):
        """假装账变了 —— 因为另一把同键的请求刚刚落地了。"""
        other = SessionLocal()
        try:
            other.add(McpProposal(
                id=winner_id, book_id=row.book_id,
                owner_user_id=row.owner_user_id,
                source_token_id=row.source_token_id,
                source_token_name=row.source_token_name,
                period_id=row.period_id, period_code=row.period_code,
                idempotency_key=row.idempotency_key,
                request_digest=row.request_digest,
                format_version=row.format_version,
                action_family=row.action_family,
                requires_password=row.requires_password,
                password_reason=row.password_reason,
                reason=row.reason, operations=row.operations,
                dependencies=row.dependencies,
                preview_digest=row.preview_digest,
                status=STATUS_APPLIED, executed_directly=True,
                result={"ok": True},
                expires_at=row.expires_at,
                decided_at=datetime.now(timezone.utc)))
            other.commit()
        finally:
            other.close()
        return "预览依赖已变化"

    monkeypatch.setattr(svc, "freshness_problem", fake_freshness)
    # 加锁那一步会顺带把本次这行刷进库（autoflush）→ 与赢家撞唯一约束。
    # 这一格只验幂等并发，加锁另有专格，所以把它按掉。
    monkeypatch.setattr(svc, "lock_dependencies", lambda db_, row: None)

    result = svc.create_accounting_proposal(_principal(token, admin_user), payload)
    assert result["id"] == winner_id, result
    assert result["status"] == "APPLIED"
    assert result["executed_directly"] is True


def test_直接执行留审计_记明是AI直接执行(db, book, admin_user):
    token = _token(db, admin_user)
    _create(db, token, admin_user, book, [{
        "action": "create_subject", "year": 2026, "code": "9910",
        "name": "审计科目", "category": "ASSET"}])
    db.expire_all()
    rows = db.scalars(select(AuditLog).where(
        AuditLog.action == "MCP_EXECUTE")).all()
    assert rows, "直接执行必须留审计"
    assert rows[-1].book_id == book.id
    assert "AI 直接执行" in (rows[-1].detail or "")


# --------------------------------------------------------------------- 失效与总开关


def test_待审提案预览后余额变化导致STALE(db, book, subjects, admin_user, auth,
                                 client, make_voucher):
    """有余额科目改名：同为有余额时的数额波动不再误伤 STALE；
    但余额归零导致密码策略翻转时仍必须判 STALE。"""
    token = _token(db, admin_user)
    v1 = make_voucher(WHEN, dr=[("1001", "50.00", "借")],
                      cr=[("1002", "50.00", "贷")], posted=True)
    db.expire_all()
    subject = db.get(Subject, subjects["1001"].id)
    proposal = _create(db, token, admin_user, book, [{
        "action": "rename_subject", "year": 2026,
        "subject_id": subject.id, "name": "先改名"}])
    _pending(proposal)

    # 50 → 70：依然有余额、依然要密码，不误判 STALE
    make_voucher(WHEN, dr=[("1001", "20.00", "借")],
                 cr=[("1002", "20.00", "贷")], posted=True)
    r = _confirm(client, auth, book, proposal, password="admin123")
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Subject, subject.id).name == "先改名"

    # 再提一份改名提案，然后冲平余额让 has_balance 从 True → False（密码策略翻转）→ 必 STALE
    proposal2 = _create(db, token, admin_user, book, [{
        "action": "rename_subject", "year": 2026,
        "subject_id": subject.id, "name": "再改名"}])
    _pending(proposal2)
    make_voucher(WHEN, dr=[("1002", "70.00", "借")],
                 cr=[("1001", "70.00", "贷")], posted=True)
    r2 = _confirm(client, auth, book, proposal2, password="admin123")
    assert r2.status_code == 409, r2.text
    db.expire_all()
    assert db.get(McpProposal, proposal2["id"]).status == "STALE"
    assert db.get(Subject, subject.id).name == "先改名"


def test_直接执行不调用密码失败计数(db, book, admin_user, auth, client):
    token = _token(db, admin_user)
    before = admin_user.failed_logins
    _create(db, token, admin_user, book, [{
        "action": "create_subject", "year": 2026, "code": "9905",
        "name": "免密码科目", "category": "ASSET"}])
    db.expire_all()
    assert (db.get(SysUser, admin_user.id).failed_logins or 0) == (before or 0)


def test_紧急总开关同时拦直接执行与待审执行(db, book, subjects, admin_user,
                                  auth, client, make_voucher, monkeypatch):
    token = _token(db, admin_user)
    voucher = make_voucher(WHEN, dr=[("1001", "10.00", "借")],
                           cr=[("1002", "10.00", "贷")])
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_voucher", "voucher_ids": [voucher.id]}])
    _pending(proposal)

    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", True)
    # 待审提案不再能确认。
    r = _confirm(client, auth, book, proposal, password="admin123")
    assert r.status_code == 403, r.text
    # 直接执行的路同样被关上。
    with pytest.raises(McpForbiddenError):
        _create(db, token, admin_user, book, [{
            "action": "create_subject", "year": 2026, "code": "9907",
            "name": "总开关科目2", "category": "ASSET"}])
    db.expire_all()
    assert _subject(db, book, "9907") is None, "总开关关着时不能落库"


def test_确认请求不接受客户端塞的策略字段(db, book, subjects, admin_user,
                                  auth, client, make_voucher):
    """客户端传 ``requires_password=false`` 是**拒绝**而不是静默忽略。

    策略只能由服务端冻结；静默忽略会让验收时看不出这条性质是否真的成立。
    """
    token = _token(db, admin_user)
    voucher = make_voucher(WHEN, dr=[("1001", "10.00", "借")],
                           cr=[("1002", "10.00", "贷")])
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_voucher", "voucher_ids": [voucher.id]}])
    r = client.post(
        f"/api/books/{book.id}/mcp-proposals/{proposal['id']}/confirm",
        json={"preview_digest": proposal["preview_digest"],
              "requires_password": False},
        headers=auth)
    assert r.status_code == 422, r.text
    db.expire_all()
    assert db.get(Voucher, voucher.id) is not None, "被拒的确认不能落库"


def test_删除凭证回执按库里现状核对占用释放(db, book, subjects, admin_user,
                                    auth, client, make_voucher):
    """回执说「这几张发票放回可生成」时，库里必须真的放掉了。"""
    from app.models import InvoiceBatch, InvoiceRecord

    voucher = make_voucher(WHEN, dr=[("1001", "10.00", "借")],
                           cr=[("1002", "10.00", "贷")])
    batch = InvoiceBatch(book_id=book.id, filename="九月.pdf", file_path="",
                         status="COMMITTED", total=1, created_by="tester")
    db.add(batch)
    db.flush()
    record = InvoiceRecord(
        batch_id=batch.id, book_id=book.id, page_index=0,
        invoice_no="2441700000003333999", invoice_type="INPUT",
        status="COMMITTED", voucher_id=voucher.id, payload={})
    db.add(record)
    db.commit()

    token = _token(db, admin_user)
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_voucher", "voucher_ids": [voucher.id]}])
    released = proposal["operations"][0]["after"]["released_invoice_record_ids"]
    assert released == [record.id]

    r = _confirm(client, auth, book, proposal, password="admin123")
    assert r.status_code == 200, r.text
    db.expire_all()
    got = db.get(InvoiceRecord, record.id)
    assert got.voucher_id is None and got.status == "READY"
    assert r.json()["result"][0]["released_invoice_record_ids"] == [record.id]


# ----------------------------------------------------------- 优化项回归用例


def test_删除凭证提案不因本期新增无关凭证而误判STALE(
        db, book, subjects, admin_user, auth, client, make_voucher):
    """在删除提案待审期间，本期又新增了一张无关凭证，删除提案不应误判 STALE。"""
    v1 = make_voucher(WHEN, dr=[("1001", "10.00", "待删借")],
                      cr=[("1002", "10.00", "待删贷")])
    v1_id = v1.id
    token = _token(db, admin_user)
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_voucher", "voucher_ids": [v1_id]}])
    _pending(proposal)

    # 本期新增一张无关凭证（会改动 period.version 与 gap_impact，但目标凭证本身与关联占用未变）
    v2 = make_voucher("2026-01-20", dr=[("1001", "99.00", "无关借")],
                      cr=[("1002", "99.00", "无关贷")])
    v2_id = v2.id
    r = _confirm(client, auth, book, proposal, password="admin123")
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Voucher, v1_id) is None
    assert db.get(Voucher, v2_id) is not None


def test_多期间整理凭证号单次提案完成(
        db, book, subjects, admin_user, auth, client, make_voucher):
    """organize_vouchers 允许同一提案包含多个期间：近 2 月直接执行，超 2 月合并进一次密码确认。"""
    # 近期两期（2026-10、2026-11，距今 <=2 月）各造两张乱序凭证
    make_voucher("2026-10-20", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    make_voucher("2026-10-05", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    make_voucher("2026-11-20", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    make_voucher("2026-11-05", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])

    token = _token(db, admin_user)
    # 近期两期：一次直接执行完成
    direct = _create(db, token, admin_user, book, [
        {"action": "organize_vouchers", "period_code": "2026-10"},
        {"action": "organize_vouchers", "period_code": "2026-11"},
    ])
    assert direct["status"] == "APPLIED"
    assert direct["executed_directly"] is True
    assert direct["period_code"] == "2026-10~11"
    assert len(direct["result"]) == 2

    # 历史三期（距今 >2 月）：单次待确认提案，一次密码确认执行全部三期
    make_voucher("2026-01-20", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    make_voucher("2026-01-05", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    make_voucher("2026-02-20", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    make_voucher("2026-02-05", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    make_voucher("2026-03-20", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    make_voucher("2026-03-05", dr=[("1001", "10.00", "借")], cr=[("1002", "10.00", "贷")])
    pending = _create(db, token, admin_user, book, [
        {"action": "organize_vouchers", "period_code": "2026-01"},
        {"action": "organize_vouchers", "period_code": "2026-02"},
        {"action": "organize_vouchers", "period_code": "2026-03"},
    ])
    _pending(pending)
    assert pending["period_code"] == "2026-01~03"
    r = _confirm(client, auth, book, pending, password="admin123")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "APPLIED"
    assert len(r.json()["result"]) == 3


def test_反记账回执直接返回最新版本号(db, book, subjects, admin_user, make_voucher):
    """unpost_vouchers 回执里应直接返回每张凭证的新 version，省去再调 search_vouchers。"""
    from app.accounting.vouchers import version_token

    v = make_voucher(WHEN, dr=[("1001", "10.00", "借")],
                     cr=[("1002", "10.00", "贷")], posted=True)
    token = _token(db, admin_user)
    out = _create(db, token, admin_user, book, [{
        "action": "unpost_vouchers", "voucher_ids": [v.id]}])
    assert out["status"] == "APPLIED"
    receipt_vouchers = out["result"][0]["vouchers"]
    assert len(receipt_vouchers) == 1
    db.expire_all()
    refreshed = db.get(Voucher, v.id)
    assert receipt_vouchers[0]["voucher_id"] == v.id
    assert receipt_vouchers[0]["status"] == "UNPOSTED"
    assert receipt_vouchers[0]["version"] == version_token(refreshed.updated_at)


def test_删凭证提案先锁发票批次再锁期间_不与确认生成交叉死锁(
        db, client, auth, book, subjects, admin_user, make_voucher):
    """「确认生成」是先锁批次、再锁期间；提案执行必须同一顺序。

    反过来（先锁期间、删凭证时才锁批次）时，两边各拿一把、互等另一把，
    数据库只能中止其中一个事务。
    """
    import threading
    import time

    from sqlalchemy.exc import OperationalError

    from app.models import InvoiceBatch, InvoiceRecord

    voucher = make_voucher(WHEN, dr=[("1001", "10.00", "借")],
                           cr=[("1002", "10.00", "贷")])
    period_id = voucher.period_id
    voucher_id = voucher.id
    batch = InvoiceBatch(book_id=book.id, filename="九月.pdf", file_path="",
                         status="COMMITTED", total=1, created_by="tester")
    db.add(batch)
    db.flush()
    db.add(InvoiceRecord(
        batch_id=batch.id, book_id=book.id, page_index=0,
        invoice_no="2441700000003333998", invoice_type="INPUT",
        status="COMMITTED", voucher_id=voucher.id, payload={}))
    db.commit()
    batch_id = batch.id

    token = _token(db, admin_user)
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_voucher", "voucher_ids": [voucher.id]}])

    outcome: list = []
    with SessionLocal() as holder:
        holder.scalar(select(InvoiceBatch).where(InvoiceBatch.id == batch_id)
                      .with_for_update())

        def confirm():
            outcome.append(_confirm(client, auth, book, proposal,
                                    password="admin123"))

        caller = threading.Thread(target=confirm, daemon=True)
        caller.start()
        time.sleep(0.5)
        assert not outcome, "批次被占着时提案执行应当等待"
        with SessionLocal() as prober:
            try:
                prober.execute(select(Period.id).where(Period.id == period_id)
                               .with_for_update(nowait=True)).all()
            except OperationalError:
                pytest.fail("提案在等批次时已经占住了期间锁 —— 锁序反了")
            finally:
                prober.rollback()
        holder.rollback()

    caller.join(timeout=15)
    assert outcome and outcome[0].status_code == 200, outcome[0].text
    db.expire_all()
    assert db.scalar(select(Voucher.id).where(Voucher.id == voucher_id)) is None


def test_MCP批量删除复用已锁定批次_查询数不随凭证数增长(
        db, book, subjects, admin_user, make_voucher):
    from app.models import InvoiceBatch, InvoiceRecord

    voucher_ids: list[int] = []
    batch_ids: list[int] = []
    for index in range(6):
        voucher = make_voucher(
            f"2026-09-{10 + index}",
            dr=[("1001", "10.00", "批量删除")],
            cr=[("1002", "10.00", "批量删除")],
        )
        batch = InvoiceBatch(
            book_id=book.id, filename=f"删除{index}.pdf", file_path="",
            status="COMMITTED", total=1, committed_count=1, created_by="tester",
        )
        db.add(batch)
        db.flush()
        db.add(InvoiceRecord(
            batch_id=batch.id, book_id=book.id, page_index=0,
            invoice_no=f"MCP-DELETE-{index}", invoice_type="INPUT",
            status="COMMITTED", payload={}, voucher_id=voucher.id,
        ))
        voucher_ids.append(voucher.id)
        batch_ids.append(batch.id)
    db.commit()

    token = _token(db, admin_user)
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_voucher", "voucher_ids": voucher_ids}])
    _pending(proposal)
    row = db.get(McpProposal, proposal["id"])
    svc.lock_dependencies(db, row)

    statements: list[str] = []
    bind = db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def _capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    try:
        svc._exec_delete_voucher(db, row, admin_user, row.operations[0])
        db.flush()
    finally:
        event.remove(bind, "before_cursor_execute", _capture)

    record_queries = [sql for sql in statements if "FROM invoice_record" in sql]
    bank_queries = [sql for sql in statements if "FROM bank_statement_row" in sql]
    # 释放前读关联、按批次回收计数、删除后核对占用；三者都不随凭证张数增长。
    assert len(record_queries) == 3, record_queries
    assert len(bank_queries) == 1, bank_queries
    assert db.scalar(select(Voucher.id).where(
        Voucher.id.in_(voucher_ids)).limit(1)) is None
    records = db.scalars(select(InvoiceRecord).where(
        InvoiceRecord.batch_id.in_(batch_ids)
    )).all()
    assert all(record.status == "READY" and record.voucher_id is None
               for record in records)
    batches = db.scalars(
        select(InvoiceBatch).where(InvoiceBatch.id.in_(batch_ids))
    ).all()
    assert all(batch.committed_count == 0 and batch.status == "PENDING"
               for batch in batches)


def test_账务提案加锁一次补齐期间与凭证并预载分录(
        db, book, subjects, admin_user, make_voucher):
    voucher_ids = []
    for month, day in ((9, 10), (9, 11), (10, 12), (10, 13)):
        voucher = make_voucher(
            f"2026-{month:02d}-{day:02d}",
            dr=[("1001", "10.00", "批量删除")],
            cr=[("1002", "10.00", "批量删除")],
        )
        voucher_ids.append(voucher.id)
    token = _token(db, admin_user)
    proposal = _create(db, token, admin_user, book, [{
        "action": "delete_voucher", "voucher_ids": voucher_ids}])
    row = db.get(McpProposal, proposal["id"])

    statements: list[str] = []
    bind = db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def _capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    try:
        svc.lock_dependencies(db, row)
    finally:
        event.remove(bind, "before_cursor_execute", _capture)

    period_queries = [sql for sql in statements if "FROM period" in sql]
    voucher_queries = [sql for sql in statements if "FROM voucher" in sql]
    entry_queries = [sql for sql in statements if "FROM entry" in sql]
    assert len(period_queries) == 1, period_queries
    assert "FOR UPDATE" in period_queries[0]
    assert len(voucher_queries) == 1, voucher_queries
    assert "FOR UPDATE" in voucher_queries[0]
    assert len(entry_queries) == 1, entry_queries
    locked = db.scalars(
        select(Voucher).where(Voucher.id.in_(voucher_ids))).all()
    assert len(locked) == 4


def test_跨年度提案合并加锁整段科目表(db, book):
    row = SimpleNamespace(
        book_id=book.id,
        dependencies={
            "periods": {},
            "vouchers": {},
            "subject_years": [book.start_year, 2099],
        },
    )
    statements: list[str] = []
    bind = db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def _capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    try:
        svc.lock_dependencies(db, row)
    finally:
        event.remove(bind, "before_cursor_execute", _capture)

    period_queries = [sql for sql in statements if "FROM period" in sql]
    subject_queries = [sql for sql in statements if "FROM subject" in sql]
    assert len(period_queries) == 1, period_queries
    assert "period.book_id =" in period_queries[0]
    assert "period.year IN" in period_queries[0]
    assert "FOR SHARE" in period_queries[0]
    assert len(subject_queries) == 1, subject_queries
    assert "subject.book_id =" in subject_queries[0]
    assert "subject.year IN" in subject_queries[0]
    assert "FOR UPDATE" in subject_queries[0]
