"""共享卡对账的 MCP 工具：账面资金线（银行侧用 ``get_fund_line``）。

**这一组工具解决的是什么问题**

一张卡被**多个账套**共用时，银行只有**一份**对账单，而各家账上各记了一部分。
普通账套里的单个 1002 末级银行科目可以视为只有一个成员的资金卡；它的银行线
由 ``get_fund_line`` 读取，跨账套资金卡由本模块读取。
对账的难点不是「两笔金额对不对得上」，而是：

* **两边各是什么** —— 银行侧是一条按银行时间接续的线（多份文件重叠的同一笔
  交易要合并成一笔），账面侧是好几本账各自的线（每一笔之后该科目在本账的
  余额）；
* **差在哪** —— 银行有账上没有、账上有银行没有、归属到哪本账、金额是否相等；
  这一步由调用方拿两条线自己比：宿主**不**给候选配对，也不给两侧差额。
* **不能乱减** —— 两侧的区间与口径都不同，账面侧还是「各账套登记科目」的
  合计，不等于这张卡的应有余额。

**口径只有一份**：这几段读的是**共享卡自己**算出来的那两条线（共享卡对账的
工作台模型），不是宿主另算一遍。宿主这边只做三件事 —— 以那个用户的身份读
共享卡、把字段翻成 agent 看得懂的话、把「这两边不能直接相减」这件事写进
``notes[]``。

**共享卡已经内化进宿主**（从前是插件）：表是宿主自己的表，算式也只有一份 ——
宿主、页面与 MCP 走的是**同一个** :mod:`app.sharedcard.service`，不存在
「插件算一遍、宿主再算一遍」的第二份口径。权限判断一条不少地生效：卡归
建它的人所有、账套按授权过滤、共享卡整体**逐个授权** —— 调用者始终是
**那个用户**。

**写只开一条窄路**：``manage_shared_card_links(action="link"|"unlink")`` 能把流水与凭证
**关联**起来或将整组**撤销**（写的都是核对记录，不是凭证、不是账上的数）。
默认关着（``MCP_SHAREDCARD_WRITES_ENABLED``），且校验全部沿用页面那条路径。
"""
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Annotated, Literal, Optional

from fastapi import HTTPException
from mcp.server.mcpserver import Context
from pydantic import Field

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import DB_INT_MAX
from app.core.money import money_str
from app.mcp.auth import require_write_capability
from app.mcp.caliber import check_enum, clamp_page, clamp_page_size, money_value, split_keywords_with_overflow
from app.mcp.errors import McpBadRequest, McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError, McpTimeoutError
from app.mcp.schemas import (
    ManageSharedCardLinksResult,
    SharedCardVoucherLinksResult,
)
from app.mcp.tools.base import (
    DbId, LooseText, OptionalBookRef, Page, PageSize, Period, RequiredLooseText,
    _apply_statement_timeout, add_readonly_tool, add_write_tool,
    current_tool_context, envelope, mcp_tool, paging_block, resolve_book,
)
from sqlalchemy import select
from app.models.sharedcard import SharedCardCard, SharedCardMember
from app.models.system import SysUser
from app.sharedcard import service
from app.sharedcard.access import require_sharedcard_access
from app.sharedcard.ctx import Ctx


# --------------------------------------------------------------------------- 参数契约

CardId = Annotated[DbId, Field(description="共享卡 id，从 get_book_overview(include=['fund_sources']) 获取")]
TxIdText = RequiredLooseText


def _host_error(exc: HTTPException) -> Exception:
    """共享卡的报错翻成 MCP 的错误 —— **保留它自己的话**。

    共享卡抛的 ``HTTPException`` 里那句话是写给用户看的业务提示（「这张卡没有
    2026-08 的银行流水」），换掉它就等于把「为什么不行」这条信息丢了。
    """
    message = exc.detail if isinstance(exc.detail, str) else "共享卡对账调用失败"
    status = int(exc.status_code or 500)
    if status == 403:
        return McpForbiddenError(message)
    if status == 404:
        return McpNotFoundError(message)
    if status == 503:
        return McpNotSupportedError("共享卡对账功能尚未在当前部署中启用，请联系管理员。")
    if status == 504:
        return McpTimeoutError(message)
    if status in (400, 409, 422):
        return McpBadRequest(message)
    return McpInternalError(message)


@contextmanager
def _host_errors():
    """把共享卡抛的 ``HTTPException`` 翻成 MCP 的错误。"""
    try:
        yield
    except HTTPException as exc:
        raise _host_error(exc) from exc


def _ctx(tc) -> Ctx:
    """以**当前 MCP 主体**的身份造一份宿主原生的共享卡上下文。

    **授权照旧**：共享卡是逐个授权的 —— 没授权的人拿到的是「共享卡不存在」
    （404），不是「你没权限」。这里不做第二步判断：共享卡自己判。
    """
    user = tc.db.get(SysUser, int(tc.principal.user_id))
    if user is None:
        raise McpNotFoundError("当前账号不存在")
    require_sharedcard_access(tc.db, user)
    return Ctx(tc.db, user)


def _require_access(tc) -> int:
    """当前主体有没有共享卡授权；有就返回其用户 id。

    **只查授权行，不加载整行用户**：``require_sharedcard_access`` 只读 ``user.id``，
    而 id 就在已鉴权的主体上（鉴权中间件本次请求刚核过账号仍启用）。只为拿 id
    去读一整行 ``sys_user``（连密码哈希）是白付一次往返 —— 账套总览、现金科目的
    明细账、全局检索每次都要走这里。要宿主上下文（``Ctx``）的路径仍走 :func:`_ctx`。
    """
    user_id = int(tc.principal.user_id)
    require_sharedcard_access(tc.db, SimpleNamespace(id=user_id))
    return user_id


@contextmanager
def _write_ctx(tc):
    """共享卡写操作用的独立数据库会话（先归还只读连接，避免小连接池嵌套耗尽）。"""
    user_id = int(tc.principal.user_id)
    tc.release_db()
    db = SessionLocal()
    ctx = None
    try:
        _apply_statement_timeout(db)
        user = db.get(SysUser, user_id)
        if user is None:
            raise McpNotFoundError("当前账号不存在")
        require_sharedcard_access(db, user)
        ctx = Ctx(db, user, autocommit=False)
        yield ctx
        ctx.commit()
    except HTTPException as exc:
        if ctx is None:
            db.rollback()
        else:
            ctx.rollback()
        raise _host_error(exc) from exc
    except Exception:
        if ctx is None:
            db.rollback()
        else:
            ctx.rollback()
        raise
    finally:
        db.close()


def cards_of(tc, *, statements: bool = True) -> list[dict]:
    """共享卡的卡列表（连成员）。

    **不可用就报错，不回空列表** —— 空的列表会被 agent 读成「没有共享卡」。

    走 ``list_cards_for_mcp``：不读工作台要的「待复核」归属行。那是这个清单里
    最大的一组数据，而 MCP 只用卡、成员与「有没有对账单」。
    """
    with _host_errors():
        return list(service.list_cards_for_mcp(_ctx(tc), statements=statements).get("cards") or [])


_DEFAULT_CARDS_OF = cards_of


def card_for_subject(tc, book_id: int, subject_code: str) -> Optional[dict]:
    """轻量定位某个 (book_id, subject_code) 所属的启用共享卡，替代全量 list_cards() 扫描。

    **卡的可见范围与共享卡自己的读作用域是同一份判据**
    （``app.sharedcard.ctx.visible_card_clause``）：归我的卡，以及主人打开
    「所有人可见」、而我已经拥有它**全部成员账套**的卡。从前这里自己写了
    一份「只认 ``owner_user_id == 我``」，于是那种卡上 ``get_book_overview``
    只列 ``shared_card:<id>``、拿 ``account:`` 来查却静默按单账套回答 ——
    同一件事实在两个工具里给出两种口径。
    """
    code = (subject_code or "").strip()
    if not code:
        return None
    # 测试若 monkeypatch 了 cards_of，自动沿用它，保持单测隔离性。
    if cards_of is not _DEFAULT_CARDS_OF:
        for card in cards_of(tc):
            for member in card.get("members") or []:
                if (member.get("book_id") == int(book_id)
                        and (member.get("subject_code") or "").strip() == code
                        and member.get("enabled", True)):
                    return card
        return None
    with _host_errors():
        user_id = _require_access(tc)
        from app.sharedcard.ctx import visible_card_clause

        card = tc.db.scalar(
            select(SharedCardCard)
            .join(SharedCardMember, SharedCardMember.card_id == SharedCardCard.id)
            .where(
                visible_card_clause(user_id),
                SharedCardMember.book_id == int(book_id),
                SharedCardMember.subject_code == code,
                SharedCardMember.enabled.is_(True),
            )
            # 同一科目恰好既在我自己的卡上、又在别人可见的卡上时，先给我的卡：
            # 那张是我能改的那张。
            .order_by((SharedCardCard.owner_user_id != user_id).asc())
            .limit(1)
        )
        if card is None:
            return None
        # **不额外统计流水行数。** 这里只为「查这个科目的资金线要不要改道到
        # 整张卡」回答是/否；改道后的返回体自己会带完整摘要。从前多跑一条
        # SUM，结果放进 summary.row_count 却没有任何调用方读它 —— 等于每次
        # 查现金科目都白付一次往返。
        return {
            "id": card.id,
            "name": card.name or "",
            "bank_name": card.bank_name or "",
            "account_no": card.account_no or "",
            "currency": card.currency or "CNY",
        }


def cards_for_book_mcp(tc, book_id: int) -> list[dict]:
    """轻量列出某本账所属的共享卡（含成员与是否有对账单），供 get_book_overview 使用。"""
    if cards_of is not _DEFAULT_CARDS_OF:
        return [
            card for card in cards_of(tc)
            if any(int(m.get("book_id") or 0) == int(book_id) and m.get("enabled", True)
                   for m in (card.get("members") or []))
        ]
    with _host_errors():
        user_id = _require_access(tc)
        from sqlalchemy import func
        from app.models import Book, SharedCardStmt
        from app.sharedcard.ctx import visible_card_clause

        cards = list(tc.db.scalars(
            select(SharedCardCard)
            .join(SharedCardMember, SharedCardMember.card_id == SharedCardCard.id)
            .where(
                visible_card_clause(user_id),
                SharedCardMember.book_id == int(book_id),
                SharedCardMember.enabled.is_(True),
            )
            .distinct()
            .order_by(SharedCardCard.id.asc())
        ).all())
        if not cards:
            return []
        card_ids = [int(c.id) for c in cards]
        member_rows = tc.db.execute(
            select(
                SharedCardMember.card_id,
                SharedCardMember.book_id,
                SharedCardMember.subject_code,
                SharedCardMember.enabled,
                Book.name,
            )
            .outerjoin(Book, Book.id == SharedCardMember.book_id)
            .where(SharedCardMember.card_id.in_(card_ids))
            .order_by(SharedCardMember.card_id.asc(), SharedCardMember.id.asc())
        ).all()
        members_by_card: dict[int, list[dict]] = {}
        for cid, bid, scode, enabled, bname in member_rows:
            members_by_card.setdefault(int(cid), []).append({
                "book_id": int(bid),
                "book_name": bname or "",
                "subject_code": scode or "",
                "enabled": bool(enabled),
            })
        stmt_by_card: dict[int, int] = {
            int(cid): int(sid)
            for cid, sid in tc.db.execute(
                select(SharedCardStmt.card_id, func.max(SharedCardStmt.id))
                .where(SharedCardStmt.card_id.in_(card_ids))
                .group_by(SharedCardStmt.card_id)
            ).all()
            if sid is not None
        }
        out: list[dict] = []
        for c in cards:
            cid = int(c.id)
            sid = stmt_by_card.get(cid)
            out.append({
                "id": cid,
                "name": c.name or "",
                "bank_name": c.bank_name or "",
                "account_no": c.account_no or "",
                "currency": c.currency or "CNY",
                "members": members_by_card.get(cid, []),
                "summary": {"statement_id": sid} if sid is not None else {},
            })
        return out



def fund_line_of(tc, card_id: int, *, month: str | None = None,
                 page: int = 1, page_size: int = 50, order: str = "asc",
                 keyword: str | None = None, direction: str | None = None,
                 min_amount=None, max_amount=None) -> dict:
    """这张卡的**银行侧**连续资金线（工作台模型）。

    **没有可读流水时不报错**：回一条空线（``bank_available=false``），由工具层
    写进 ``notes``。理由见 ``service.fund_line`` 的 ``allow_empty``。
    """
    with _host_errors():
        return service.fund_line(
            card_id, month=month, page=page, page_size=page_size,
            ctx=_ctx(tc), order=order, keyword=keyword, direction=direction,
            min_amount=min_amount, max_amount=max_amount, allow_empty=True)


def _require_writes_enabled() -> None:
    """全局开关。**默认关** —— 与 ``modify_report`` 同一套灰度。

    紧急总开关 ``mcp_proposals_kill_switch`` 是「停掉 MCP 全部写入」的那一个，
    只停提案不停这里，它就不是总开关了。
    """
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError(
            "MCP 写入已被紧急关闭（总开关已打开），现在不能改动共享卡核对关联")
    if not settings.mcp_sharedcard_writes_enabled:
        raise McpForbiddenError(
            "MCP 改动共享卡核对关联当前未开启"
            "（需要 MCP_SHAREDCARD_WRITES_ENABLED=true）")


def _cents(value) -> Optional[str]:
    """分 → 元的两位小数字符串；空值仍是空值。"""
    if type(value) is not int:
        return None
    return f"{Decimal(value) / 100:.2f}"


def _money(value) -> Optional[str]:
    """金额统一成两位小数的字符串（显式 HALF_UP 舍入）；空值仍是空值。"""
    if value is None or value == "":
        return None
    try:
        return money_str(value)
    except (InvalidOperation, TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- 内部账面线复用

def run_shared_card_ledger_line(
    tc,
    card_id: int,
    *,
    book_id: Optional[int] = None,
    period: Optional[str] = None,
    reconciled: Optional[bool] = None,
    direction: Optional[str] = None,
    keyword: Optional[str] = None,
    order: str = "asc",
    periods_mode: str = "auto",
    page: int = 1,
    page_size: Optional[int] = None,
) -> dict:
    """供 ``get_fund_line(side='book'|'both')`` 调用的共享卡账面侧核心查询。"""
    want_dir = None
    if direction is not None and str(direction).strip():
        want_dir = check_enum(str(direction).strip().upper(), ("DEBIT", "CREDIT"), "direction")
    order_norm = check_enum(order, ("asc", "desc"), "order")
    raw_periods_mode = check_enum(periods_mode, ("auto", "nonempty", "full", "none"), "periods_mode")
    effective_periods_mode = "nonempty" if raw_periods_mode == "auto" else raw_periods_mode
    current_page, size = clamp_page(page), clamp_page_size(page_size)
    kw_tokens, _dropped_kw = split_keywords_with_overflow(keyword)

    def _row_view(row: dict) -> dict:
        return {
            "id": row.get("id"),
            "voucher_id": row.get("voucher_id"),
            "book_id": row.get("book_id"),
            "book_name": row.get("book_name"),
            "period": row.get("period"),
            "voucher_date": row.get("voucher_date"),
            "voucher_no": row.get("voucher_no"),
            "subject_code": row.get("subject_code"),
            "subject_name": row.get("subject_name"),
            "summary": row.get("summary"),
            "direction": row.get("direction"),
            "amount": _money(row.get("amount")),
            "book_balance": _money(row.get("book_balance")),
            "aggregate_balance": _money(row.get("aggregate_balance")),
            "reconciled": bool(row.get("reconciled")),
        }

    with _host_errors():
        if not kw_tokens and order_norm == "asc":
            payload = service.ledger_line(
                int(card_id), book_id=book_id, month=period, page=current_page,
                page_size=size, ctx=_ctx(tc),
                reconciled=reconciled, direction=want_dir,
            )
            rows = [_row_view(row) for row in (payload.get("rows") or [])]
            total = int(payload.get("total") or 0)
            resp_page = int(payload.get("page") or current_page)
            resp_size = int(payload.get("page_size") or 0) or size
        else:
            batch_size = 200
            first_payload = service.ledger_line(
                int(card_id), book_id=book_id, month=period, page=1,
                page_size=batch_size, ctx=_ctx(tc),
                reconciled=reconciled, direction=want_dir,
            )
            payload = first_payload
            raw_all = list(first_payload.get("rows") or [])
            raw_total = int(first_payload.get("total") or len(raw_all))
            fetch_page = 2
            while len(raw_all) < raw_total and fetch_page <= 100:
                nxt = service.ledger_line(
                    int(card_id), book_id=book_id, month=period, page=fetch_page,
                    page_size=batch_size, ctx=_ctx(tc),
                    reconciled=reconciled, direction=want_dir,
                )
                nxt_rows = list(nxt.get("rows") or [])
                if not nxt_rows:
                    break
                raw_all.extend(nxt_rows)
                fetch_page += 1
            if kw_tokens:
                filtered = []
                for r in raw_all:
                    hay = " ".join(
                        str(r.get(k) or "")
                        for k in ("summary", "subject_code", "subject_name", "voucher_no", "book_name")
                    ).casefold()
                    if all(tok in hay for tok in kw_tokens):
                        filtered.append(r)
                raw_all = filtered
            if order_norm == "desc":
                raw_all = list(reversed(raw_all))
            total = len(raw_all)
            begin = (current_page - 1) * size
            rows = [_row_view(row) for row in raw_all[begin:begin + size]]
            resp_page = current_page
            resp_size = size
    all_periods_out = []
    for item in payload.get("periods") or []:
        all_periods_out.append({
            "month": item.get("month") or "",
            "opening": _money(item.get("opening")),
            "debit": _money(item.get("debit")),
            "credit": _money(item.get("credit")),
            "closing": _money(item.get("closing")),
            "count": int(item.get("count") or 0),
            "complete": bool(item.get("complete")),
            "coverage": item.get("coverage"),
            "expected": item.get("expected"),
            "missing_book_ids": item.get("missing") or [],
            "unopened_book_ids": item.get("unopened") or [],
        })
    if effective_periods_mode == "none":
        periods = []
    elif effective_periods_mode == "nonempty":
        periods = [
            p for p in all_periods_out
            if p["count"] > 0
            or money_value(p["debit"]) != 0
            or money_value(p["credit"]) != 0
            or not p["complete"]
        ]
    else:
        periods = all_periods_out

    summary = payload.get("summary") or {}
    notes: list[str] = []
    read_errors = list(payload.get("read_errors") or [])
    if read_errors:
        notes.append(f"有 {len(read_errors)} 处成员账套读取失败，账面汇总可能不完整。")
    if not summary.get("chain_ok") and not read_errors:
        notes.append(f"账面线有 {summary.get('issue_count') or 0} 处断点或缺锚点（见 book_issues）。")
    if payload.get("bank_available") is False:
        notes.append("该共享卡没有可读的对账单流水，以上仅为各成员账套账面明细。")
    if total == 0:
        notes.append("该范围内没有账面分录。")

    closing_str = _money(summary.get("closing"))
    closing_abs = None
    closing_side = None
    if closing_str is not None:
        cval = money_value(closing_str)
        closing_abs = _money(abs(cval))
        closing_side = "借" if cval > 0 else ("贷" if cval < 0 else "平")

    return {
        "card": payload.get("card") or {},
        "members": payload.get("members") or [],
        "bank_available": payload.get("bank_available") is not False,
        "periods": periods,
        "summary": {
            "chain_ok": bool(summary.get("chain_ok")),
            "issue_count": summary.get("issue_count") or 0,
            "opening": _money(summary.get("opening")),
            "closing": closing_str,
            "closing_abs": closing_abs,
            "side": closing_side,
            "debit": _money(summary.get("debit")),
            "credit": _money(summary.get("credit")),
            "scope_opening": _money(summary.get("scope_opening")),
            "entry_count": summary.get("entry_count") or 0,
            "from_month": summary.get("from_month"),
            "to_month": summary.get("to_month"),
        },
        "issues": payload.get("issues") or [],
        "rows": rows,
        "page": resp_page,
        "page_size": resp_size,
        "total": total,
        "notes": notes,
    }


# --------------------------------------------------------------------------- MCP 工具

_DESC_LINKS = (
    "查询共享卡上已确认的人工核对组（一对多/多对多流水↔凭证关联，不含候选推断）。"
    "支持按 tx_id / voucher_id / (book + voucher_no) / book / period（流水月份 YYYY-MM）筛选。"
    "direction=OFFSET 为纯账面互抵；bank=[] 且 difference≠0 为账面侧容缺核对。"
    "改账后差额变化或由平变不平的关联已自动解散，未解散的关联已同步到当前分录。"
    "无关联不代表账上无凭证（查账面请用 get_fund_line(side='book')）。列表在 links[]。"
)

_DESC_MANAGE_LINKS = (
    "管理共享卡流水↔凭证人工核对组（当场写入无需审批，只动核对记录、不动凭证与账面数字）："
    "action='link' 新建/补流水（传 group_id）/原子合并容缺组（传 merge_group_ids），"
    "支持一对多/多对多/收支净额互抵/纯账面互抵（tx_ids=[]），两侧不等额时 note 必填容缺原因；"
    "action='unlink' 按 group_id 撤销整组核对关联（释放回待核对）。受 MCP_SHAREDCARD_WRITES_ENABLED 控制。"
)


@mcp_tool(name="get_shared_card_links", description=_DESC_LINKS)
def get_shared_card_links(
    ctx: Context,
    card_id: CardId,
    tx_id: Annotated[LooseText, Field(description="按银行流水 id（如 tx-2258）筛选")] = None,
    voucher_id: Annotated[Optional[DbId], Field(description="按凭证 id 筛选")] = None,
    voucher_no: Annotated[LooseText, Field(description="按凭证号筛选（须同时传 book）")] = None,
    book: OptionalBookRef = None,
    period: Period = None,
    page: Page = 1,
    page_size: PageSize = None,
) -> SharedCardVoucherLinksResult:
    tc = current_tool_context(ctx)
    if not 1 <= card_id <= DB_INT_MAX:
        raise McpBadRequest("共享卡编号超出数据库整数范围")
    if voucher_id is not None and not 1 <= voucher_id <= DB_INT_MAX:
        raise McpBadRequest("凭证编号超出数据库整数范围")
    book_id = resolve_book(tc, book).id if book is not None else None
    if voucher_no and book_id is None:
        raise McpBadRequest("按凭证号查必须同时传 book（凭证号在同账套不同期间可重复）。")
    current_page, size = clamp_page(page), clamp_page_size(page_size)
    with _host_errors():
        payload = service.voucher_links(
            int(card_id), month=period, book_id=book_id, tx_id=tx_id,
            voucher_id=voucher_id, voucher_no=voucher_no, page=current_page,
            page_size=size, ctx=_ctx(tc),
        )
    links = []
    for item in payload.get("links") or []:
        links.append({
            "id": item.get("id"),
            "direction": item.get("direction") or "",
            "amount": _money(item.get("amount")),
            "voucher_amount": _money(item.get("voucher_amount")),
            "difference": _money(item.get("difference")),
            "note": item.get("note") or "",
            "created_at": item.get("created_at") or "",
            "books": [{
                "book_id": b.get("book_id"),
                "book_name": b.get("book_name") or "",
                "amount": _money(b.get("amount")),
            } for b in item.get("books") or []],
            "bank": [{
                "id": row.get("id") or "",
                "tx_date": row.get("tx_date") or "",
                "tx_time": row.get("tx_time") or "",
                "direction": row.get("direction") or "",
                "amount": _money(row.get("amount")),
                "balance": _money(row.get("balance")),
                "counterparty": row.get("counterparty") or "",
                "summary": row.get("summary") or "",
                "purpose": row.get("purpose") or "",
                "ownership": row.get("ownership") or "",
                "owner_book_id": row.get("owner_book_id"),
                "owner_name": row.get("owner_name") or "",
            } for row in item.get("bank") or []],
            "vouchers": [{
                "entry_id": row.get("entry_id"),
                "book_id": row.get("book_id"),
                "book_name": row.get("book_name") or "",
                "voucher_id": row.get("voucher_id"),
                "voucher_no": row.get("voucher_no") or "",
                "voucher_date": row.get("voucher_date") or "",
                "period": row.get("period") or "",
                "subject_code": row.get("subject_code") or "",
                "summary": row.get("summary") or "",
                "direction": row.get("direction") or "",
                "amount": _money(row.get("amount")),
            } for row in item.get("vouchers") or []],
        })
    counts = payload.get("counts") or {}
    total = int(payload.get("total") or 0)
    tc.count(total)
    notes: list[str] = []
    if payload.get("bank_available") is False:
        notes.append(
            "该卡无可读银行流水，仅含纯账面核对组。" if total else "该卡无可读银行流水。"
        )
    if not total:
        notes.append("该范围内无已确认关联（不等于账上没有凭证）；查账面分录请用 get_fund_line(side='book')。")
    return envelope(
        SharedCardVoucherLinksResult,
        caliber="shared_card_voucher_links",
        notes=notes,
        card=payload.get("card") or {},
        members=payload.get("members") or [],
        bank_available=payload.get("bank_available") is not False,
        counts=counts,
        links=links,
        page=int(payload.get("page") or 1),
        page_size=int(payload.get("page_size") or 0),
        total=total,
        paging=paging_block(
            page=int(payload.get("page") or current_page),
            requested=page_size,
            effective=int(payload.get("page_size") or 0) or size,
            returned=len(links),
            total=total,
        ),
    )


@mcp_tool(name="manage_shared_card_links", description=_DESC_MANAGE_LINKS)
def manage_shared_card_links(
    ctx: Context,
    card_id: CardId,
    action: Annotated[Literal["link", "unlink"], Field(description="操作类型：link（新建/补流水/合并）或 unlink（撤销整组）")],
    tx_ids: Annotated[Optional[list[TxIdText]], Field(description="action=link 时的银行流水 id 列表（账面互抵传 []）")] = None,
    entry_ids: Annotated[Optional[list[DbId]], Field(description="action=link 时的账面分录 id 列表")] = None,
    note: Annotated[LooseText, Field(description="备注（两侧有差额时必填容缺原因）")] = None,
    group_id: Annotated[Optional[int], Field(description="action=unlink 必填待撤组 id；action=link 容缺补流水时传原组 id")] = None,
    merge_group_ids: Annotated[Optional[list[int]], Field(description="action=link 原子合并多个已有容缺组 id（与 group_id 互斥）")] = None,
) -> ManageSharedCardLinksResult:
    tc = current_tool_context(ctx)
    _require_writes_enabled()
    act = check_enum(action, ("link", "unlink"), "action")
    if not 1 <= card_id <= DB_INT_MAX:
        raise McpBadRequest("共享卡编号超出数据库整数范围")
    if entry_ids is not None and any(
            not 1 <= entry_id <= DB_INT_MAX for entry_id in entry_ids):
        raise McpBadRequest("分录编号超出数据库整数范围")

    if act == "unlink":
        if group_id is None:
            raise McpBadRequest("action='unlink' 必须传 group_id（要撤销的核对组 id）")
        if tx_ids is not None or entry_ids is not None or merge_group_ids is not None or note is not None:
            raise McpBadRequest(
                "action='unlink' 仅支持按 group_id 撤销整组核对关联，"
                "不能传 tx_ids / entry_ids / merge_group_ids / note。"
            )
        require_write_capability(tc.db, tc.principal, subject="撤销共享卡核对关联")
        with _write_ctx(tc) as wctx:
            result = service.revoke(int(card_id), int(group_id), wctx)
        group = result.get("group") or {}
        tc.count(1)
        return envelope(
            ManageSharedCardLinksResult,
            caliber="shared_card_voucher_links",
            notes=[],
            action="unlink",
            card_id=int(card_id),
            group_id=int(group_id),
            revoked_group_id=int(group_id),
            bank_ids=[str(k) for k in group.get("bank") or []],
            entry_ids=[int(k) for k in group.get("entries") or []],
            note=group.get("note") or "",
            ok=bool(result.get("ok")),
            direction=group.get("direction") or "",
            amount=_cents(group.get("amount_cents")),
            voucher_amount=_cents(group.get("entry_amount_cents")),
            difference=_cents(group.get("diff_cents")),
        )

    require_write_capability(tc.db, tc.principal, subject="建立共享卡核对关联")
    if group_id is not None and merge_group_ids is not None:
        raise McpBadRequest("不能同时传 group_id 与 merge_group_ids。")
    t_list = [str(x).strip() for x in (tx_ids or [])]
    if any(not x for x in t_list):
        raise McpBadRequest("tx_ids 不能包含空字符串。")
    e_list = [int(x) for x in (entry_ids or [])]
    if group_id is None and not merge_group_ids and not e_list and len(t_list) < 2:
        raise McpBadRequest("至少选一笔账面分录；若不选分录，银行流水须含等额收入与支出做收支互抵。")
    body: dict = {"bank": t_list, "entries": e_list, "note": note}
    if group_id is not None:
        body["group_id"] = int(group_id)
    if merge_group_ids is not None:
        body["merge_group_ids"] = [int(gid) for gid in merge_group_ids]
    with _write_ctx(tc) as wctx:
        result = service.link(int(card_id), body, wctx)
    group = result.get("group") or {}
    new_gid = int(result.get("id") or 0)
    replaced = [int(g) for g in (result.get("replaced_group_ids") or [])]
    notes = [f"已原子合并并替换原容缺组：{replaced}。"] if replaced else []
    tc.count(1)
    return envelope(
        ManageSharedCardLinksResult,
        caliber="shared_card_voucher_links",
        notes=notes,
        action="link",
        card_id=int(card_id),
        group_id=new_gid,
        bank_ids=[str(k) for k in group.get("bank") or []],
        entry_ids=[int(k) for k in group.get("entries") or []],
        note=group.get("note") or "",
        ok=bool(result.get("ok")),
        direction=group.get("direction") or "",
        amount=_cents(group.get("amount_cents")),
        voucher_amount=_cents(group.get("entry_amount_cents")),
        difference=_cents(group.get("diff_cents")),
    )


def register(server):
    add_readonly_tool(server, get_shared_card_links, name="get_shared_card_links", title="查共享卡核对关联")
    add_write_tool(server, manage_shared_card_links, name="manage_shared_card_links", title="管理共享卡核对关联")


__all__ = [
    "card_for_subject",
    "cards_for_book_mcp",
    "cards_of",
    "fund_line_of",
    "get_shared_card_links",
    "manage_shared_card_links",
    "register",
    "run_shared_card_ledger_line",
]
