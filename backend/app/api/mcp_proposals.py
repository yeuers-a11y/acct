"""MCP 受控写入的 **Web 入口**：本人待审列表、双栏详情、确认、驳回。

**这里只接受 Web 登录令牌（``Authorization: Bearer <JWT>``），不接受
``mcp_...``。** MCP 凭据走的是 ``/api/mcp`` 那套子应用，没有确认入口。

四条接口都挂在账套路径下（``/api/books/{book_id}/mcp-proposals``），但
**路径不是权限事实**：详情/确认/驳回一律断言「路径账套 == 提案行账套」，
不一致就 404；权限检查与执行只用提案行的权威账套。

**确认 = 登录 + 本人 + 账套写权限 + 当前密码复核 + 单事务执行。**
密码只走 HTTPS 请求体，不写提案、不写审计、不进日志。密码校验失败时失败
计数**先提交再返回** —— 否则后面那次业务回滚会把节流记录一起抹掉，
等于白送一个不限速的口令猜测入口。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounting import mcp_proposals as svc
from app.accounting.audit_helper import log
from app.core.db import begin_repeatable_read, get_db
from app.core.deps import (get_current_user, get_my_book, raise_gate_failure,
                           require_book_write, verify_current_password)
from app.models import Book, McpProposal, SysUser, UserBook

router = APIRouter(prefix="/api/books/{book_id}/mcp-proposals",
                   tags=["MCP 提案"])

#: 一次最多回多少条待审提案。提案 30 分钟有效，正常不会攒太多。
LIST_LIMIT = 50


class ConfirmIn(BaseModel):
    """确认请求**只收摘要与可选密码**，绝不收修改载荷。

    是否需要密码由**提案行上服务端冻结的策略**决定（旧格式恒为需要）；
    客户端传来的密码只是本次复核输入，不能改变策略。

    ``extra="forbid"``：客户端塞 ``requires_password``/``book_id`` 之类的字段
    一律 422 拒绝，而不是静默忽略 —— 静默忽略会让「策略不可由客户端指定」
    在验收时看不出是否真的成立。
    """

    model_config = ConfigDict(extra="forbid")

    preview_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    password: str | None = Field(default=None, max_length=256)


class RejectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_digest: str = Field(pattern=r"^[0-9a-f]{64}$")


def _no_store(response: Response) -> None:
    """预览与回执是敏感财务数据，不许浏览器/CDN 缓存。"""
    response.headers["Cache-Control"] = "no-store"


def _load_owned(db: Session, proposal_id: str, book_id: int,
                user_id: int) -> McpProposal:
    """按「路径账套 + 本人」取提案。**不是本人/不是本账套 ⇒ 404。**

    404 而不是 403：403 会回答「这份提案存在，只是不是你的」—— 那就成了
    一个提案存在性探测器。
    """
    row = db.get(McpProposal, proposal_id)
    if row is None or row.book_id != book_id or row.owner_user_id != user_id:
        raise HTTPException(404, "提案不存在")
    return row


@router.get("")
def list_proposals(response: Response,
                   book: Book = Depends(get_my_book),
                   db: Session = Depends(get_db),
                   user: SysUser = Depends(get_current_user)):
    """本人在这本账里的提案（新到旧）。用于找回丢失的审核链接。"""
    _no_store(response)
    target_book_id = book.id
    owner_id = user.id
    begin_repeatable_read(db)
    rows = list(db.scalars(
        select(McpProposal)
        .where(McpProposal.book_id == target_book_id,
               McpProposal.owner_user_id == owner_id)
        .order_by(McpProposal.created_at.desc(), McpProposal.id.desc())
        .limit(LIST_LIMIT)
    ).all())
    # 列表只为「找回审核链接」：动作明细一条都不内联（最多 50 张 × 500 个动作，
    # 全量塞进一次响应要几百 MB）。要看对照请打开详情。
    return {"items": svc.serialize_many(
        db, rows, operations_limit=0, include_similar=False)}


@router.get("/{proposal_id}")
def get_proposal(proposal_id: str, response: Response,
                 book: Book = Depends(get_my_book),
                 db: Session = Depends(get_db),
                 user: SysUser = Depends(get_current_user)):
    """双栏预览 + **当前**可执行性（依赖变了就显示不可确认）。"""
    _no_store(response)
    target_book_id = book.id
    owner_id = user.id
    begin_repeatable_read(db)
    row = _load_owned(db, proposal_id, target_book_id, owner_id)
    return svc.serialize(db, row, validate=True)


@router.post("/{proposal_id}/confirm")
def confirm_proposal(proposal_id: str, payload: ConfirmIn, response: Response,
                     book: Book = Depends(get_my_book),
                     _link: UserBook = Depends(require_book_write),
                     db: Session = Depends(get_db),
                     user: SysUser = Depends(get_current_user)):
    """本人确认并执行。业务变更 + 提案消费 + 审计**一次提交**。"""
    _no_store(response)
    # 先确认存在与归属，别拿别人的提案触发密码校验（那是白送的限速入口）。
    row = _load_owned(db, proposal_id, book.id, user.id)

    # 旧格式保持首期规则：每次确认都要当前密码。新格式按服务端冻结策略；
    # 免密码动作**不调用**密码失败计数流程。
    requires_password = (True if int(row.format_version or 0) < 2
                         else bool(row.requires_password))
    if requires_password:
        if not (payload.password or "").strip():
            raise HTTPException(400, "本次确认需要复核当前密码")
        # 当前密码复核：慢校验发生在**拿业务锁之前**。
        gate = verify_current_password(db, user, payload.password)
        if not gate["ok"]:
            # 失败计数/锁定必须落库 —— 后面的业务事务回滚不能把它一起抹掉。
            # **这条路径也要留痕**：它是唯一一条「拿着会话令牌就能撞口令」的
            # 入口（自助改密与签发密钥那条都有审计）。
            log(db, action="MCP_CONFIRM_DENIED", entity="mcp_proposal",
                entity_id=proposal_id, user=user, book_id=book.id,
                detail=f"确认 MCP 提案 {proposal_id} 被拒（当前密码未通过）",
                after={"reason": gate.get("reason", "")})
            db.commit()
            raise_gate_failure(gate)

    try:
        return svc.execute_proposal(
            db, proposal_id=proposal_id, book_id=book.id,
            user=user, preview_digest=payload.preview_digest)
    except svc.ProposalError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


@router.post("/{proposal_id}/reject")
def reject_proposal(proposal_id: str, payload: RejectIn, response: Response,
                    book: Book = Depends(get_my_book),
                    db: Session = Depends(get_db),
                    user: SysUser = Depends(get_current_user)):
    """本人驳回。不改业务数据，只把提案关闭。

    **不要求写权限**：账号被降为只读之后，本人仍应能把自己那份待审提案
    关掉 —— 它不产生任何账务变化。
    """
    _no_store(response)
    _load_owned(db, proposal_id, book.id, user.id)
    try:
        return svc.reject_proposal(
            db, proposal_id=proposal_id, book_id=book.id,
            user=user, preview_digest=payload.preview_digest)
    except svc.ProposalError as exc:
        raise HTTPException(exc.status_code, exc.message) from exc


__all__ = ["ConfirmIn", "RejectIn", "router"]
