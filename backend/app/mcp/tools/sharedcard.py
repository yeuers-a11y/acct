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

**写只开一条窄路**：``link_shared_card_vouchers`` 能把流水与凭证**关联**
起来、``unlink_shared_card_vouchers`` 能把一条关联**撤销**（写的都是核对
记录，不是凭证、不是账上的数）。两者默认关着
（``MCP_SHAREDCARD_WRITES_ENABLED``），且校验全部沿用页面那条路径。
"""
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from typing import Annotated, Optional

from fastapi import HTTPException
from mcp.server.mcpserver import Context
from pydantic import Field

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.money import MONEY_ROUNDING
from app.mcp.auth import require_write_capability
from app.mcp.caliber import check_enum, clamp_page, clamp_page_size, money_value
from app.mcp.errors import McpBadRequest, McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError, McpTimeoutError
from app.mcp.schemas import (
    SharedCardLedgerLineResult,
    SharedCardVoucherLinkCreatedResult,
    SharedCardVoucherLinkRevokedResult,
    SharedCardVoucherLinksResult,
)
from app.mcp.tools.base import (
    LooseText, Page, PageSize, _apply_statement_timeout, add_readonly_tool,
    add_write_tool, current_tool_context, envelope, mcp_tool, paging_block,
)
from sqlalchemy import select
from app.models.sharedcard import SharedCardCard, SharedCardMember
from app.models.system import SysUser
from app.sharedcard import service
from app.sharedcard.access import require_sharedcard_access
from app.sharedcard.ctx import Ctx


# --------------------------------------------------------------------------- 参数契约

CardId = Annotated[int, Field(description="共享卡 id，从 list_fund_sources 获取")]
Month = Annotated[Optional[str], Field(
    description="会计月份 YYYY-MM，如 2026-08；不传表示全部已导入的期间")]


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


@contextmanager
def _write_ctx(tc):
    """共享卡写操作用的独立数据库会话（先归还只读连接，避免小连接池嵌套耗尽）。"""
    user_id = int(tc.principal.user_id)
    tc.release_db()
    db = SessionLocal()
    try:
        _apply_statement_timeout(db)
        user = db.get(SysUser, user_id)
        if user is None:
            raise McpNotFoundError("当前账号不存在")
        require_sharedcard_access(db, user)
        yield Ctx(db, user, autocommit=False)
        db.commit()
    except HTTPException as exc:
        db.rollback()
        raise _host_error(exc) from exc
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def cards_of(tc) -> list[dict]:
    """共享卡的卡列表（连成员）。

    **不可用就报错，不回空列表** —— 空的列表会被 agent 读成「没有共享卡」。

    走 ``list_cards_for_mcp``：不读工作台要的「待复核」归属行。那是这个清单里
    最大的一组数据，而 MCP 只用卡、成员与「有没有对账单」。
    """
    with _host_errors():
        return list(service.list_cards_for_mcp(_ctx(tc)).get("cards") or [])


_DEFAULT_CARDS_OF = cards_of


def card_for_subject(tc, book_id: int, subject_code: str) -> Optional[dict]:
    """轻量定位某个 (book_id, subject_code) 所属的启用共享卡，替代全量 list_cards() 扫描。

    **卡的可见范围与共享卡自己的读作用域是同一份判据**
    （``app.sharedcard.ctx.visible_card_clause``）：归我的卡，以及主人打开
    「所有人可见」、而我已经拥有它**全部成员账套**的卡。从前这里自己写了
    一份「只认 ``owner_user_id == 我``」，于是那种卡上 ``list_fund_sources``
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
        user = tc.db.get(SysUser, int(tc.principal.user_id))
        if user is None:
            return None
        require_sharedcard_access(tc.db, user)
        from app.sharedcard.ctx import visible_card_clause

        card = tc.db.scalar(
            select(SharedCardCard)
            .join(SharedCardMember, SharedCardMember.card_id == SharedCardCard.id)
            .where(
                visible_card_clause(user.id),
                SharedCardMember.book_id == int(book_id),
                SharedCardMember.subject_code == code,
                SharedCardMember.enabled.is_(True),
            )
            # 同一科目恰好既在我自己的卡上、又在别人可见的卡上时，先给我的卡：
            # 那张是我能改的那张。
            .order_by((SharedCardCard.owner_user_id != user.id).asc())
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
    """轻量列出某本账所属的共享卡（含成员与是否有对账单），供 list_fund_sources 使用。"""
    if cards_of is not _DEFAULT_CARDS_OF:
        return [
            card for card in cards_of(tc)
            if any(int(m.get("book_id") or 0) == int(book_id) and m.get("enabled", True)
                   for m in (card.get("members") or []))
        ]
    with _host_errors():
        user = tc.db.get(SysUser, int(tc.principal.user_id))
        if user is None:
            return []
        require_sharedcard_access(tc.db, user)
        from sqlalchemy import func
        from app.models import Book, SharedCardStmt
        from app.sharedcard.ctx import visible_card_clause

        cards = list(tc.db.scalars(
            select(SharedCardCard)
            .join(SharedCardMember, SharedCardMember.card_id == SharedCardCard.id)
            .where(
                visible_card_clause(user.id),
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
    """金额统一成两位小数的字符串（显式 BANKER 舍入）；空值仍是空值。"""
    if value is None or value == "":
        return None
    try:
        return f"{Decimal(str(value)).quantize(Decimal('0.01'), rounding=MONEY_ROUNDING):.2f}"
    except (InvalidOperation, TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- 工具

_DESC_LEDGER = (
    "读取一张共享卡的**账面侧资金线**：各成员账套登记科目上的逐笔分录，"
    "带每一笔之后该科目在本账的余额，以及逐期的期初、借方、贷方、期末。"
    "期间参数叫 **month**（YYYY-MM），不是 period_code。"
    "期初来自宿主账簿引擎；某本账启用期间之前没有数据时，显示的是账套期初"
    "接入，不是银行支出。**不需要先上传对账单** —— 账面侧取的是账上那一本；"
    "没有对账单时 bank_available=false、银行侧为空。"
    "periods_mode 控制逐期汇总（periods）输出：默认 auto（等同 nonempty，只输出有分录/发生额或数据不完整的期间），"
    "需要含零发生月的完整逐月序列可显式传 full，不需要时传 none。"
    "银行侧用 get_fund_line(source_id=\"shared_card:<卡 id>\") 另外读一次，"
    "两侧要调用两次、自己逐笔比 —— 本工具不给候选配对，也不给两侧差额。"
    "行上的 reconciled 表示这一笔**是否在有效的人工核对组里**（撤销过的组不"
    "算有效），与两侧余额是否相等无关。只读。"
    "direction 是**会计方向**（DEBIT 借方 / CREDIT 贷方）：银行侧收钱记为借方，"
    "与银行流水的收/付方向相反；reconciled=false 只说明此刻不在有效组里，"
    "**不等于从未核对过**。"
    "不指定 book_id 时给的是**各账套登记科目的合计**：登记科目里可能还有现金等"
    "不属于这张卡的业务，所以这个合计**不等于这张卡的应有余额**。"
    "**返回体形状（键名以这里为准）**：账面分录在 `rows[]`（每行主键 `id` 是分录 id），"
    "逐期汇总在 `periods[]`，成员账套在 `members[]`。"
)


@mcp_tool(name="get_shared_card_ledger_line", description=_DESC_LEDGER)
def get_shared_card_ledger_line(
    ctx: Context,
    card_id: CardId,
    book_id: Annotated[Optional[int], Field(
        description="只看某一本成员账套；不传表示全部成员账套（合计）")] = None,
    month: Month = None,
    reconciled: Annotated[Optional[bool], Field(
        description="按核对状态筛选分录：true 仅看已进有效核对组 / false 仅看待核对；不传看全部")] = None,
    direction: Annotated[Optional[str], Field(
        description="按会计方向筛选分录：DEBIT 借方 / CREDIT 贷方；不传看全部",
        json_schema_extra={"enum": ["DEBIT", "CREDIT", None]})] = None,
    periods_mode: Annotated[str, Field(
        description="逐期汇总（periods）输出模式："
                    "auto（默认，等同 nonempty）/ "
                    "nonempty（仅输出有分录、有发生额或覆盖不完整的期间）/ "
                    "full（全量逐月输出）/ "
                    "none（不输出 periods）",
        json_schema_extra={"enum": ["auto", "nonempty", "full", "none"]})] = "auto",
    page: Page = 1,
    page_size: PageSize = None,
) -> SharedCardLedgerLineResult:
    """读取一张共享卡的账面侧资金线。"""
    want_dir = None
    if direction is not None and str(direction).strip():
        want_dir = check_enum(str(direction).strip().upper(), ("DEBIT", "CREDIT"), "direction")
    raw_periods_mode = check_enum(
        periods_mode, ("auto", "nonempty", "full", "none"), "periods_mode")
    effective_periods_mode = "nonempty" if raw_periods_mode == "auto" else raw_periods_mode
    tc = current_tool_context(ctx)
    current_page, size = clamp_page(page), clamp_page_size(page_size)
    with _host_errors():
        payload = service.ledger_line(
            int(card_id), book_id=book_id, month=month, page=current_page,
            page_size=size, ctx=_ctx(tc),
            reconciled=reconciled, direction=want_dir)
    rows = []
    for row in payload.get("rows") or []:
        rows.append({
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
        })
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
    periods_total = (
        len(all_periods_out) if len(periods) < len(all_periods_out) else None
    )
    summary = payload.get("summary") or {}
    total = int(payload.get("total") or 0)
    tc.count(total)
    # **字段口径只写在工具说明里，notes 只放这次调用特有的事实。**
    # 从前这里把说明原样复述了一遍（方向、期初、未记账、reconciled），
    # 每次调用多背 1 KB 静态文字，模型还容易把「重复」读成「强调」。
    # 方向、reconciled、成员合计这三条口径都写在工具说明里；notes 只留这次
    # 调用的结果与异常（读取失败、断点、空范围、分页）。
    notes: list[str] = []
    read_errors = list(payload.get("read_errors") or [])
    if read_errors:
        notes.append(f"有 {len(read_errors)} 处成员账套读取失败（详见 read_errors），账面汇总可能不完整。")
    if not summary.get("chain_ok") and not read_errors:
        notes.append(f"账面这条线有 {summary.get('issue_count') or 0} 处断点或缺锚点"
                     "（issues 里是具体位置）—— 缺锚点的期间期末显示为未知，不补零。")
    # **只认这个标志本身**：它是「有没有可读流水」，不是「上传没上传」——
    # 上传了但解析出 0 行也是空的，话要两种成因都说得对。
    if payload.get("bank_available") is False:
        notes.append("这张卡**没有可读的对账单流水**（还没上传，或上传的文件"
                     "没有解析出流水行）：上面读到的只是**账上那一本**（账面侧），"
                     "银行侧是空的 —— 没有可对的对象，两侧差异无从谈起。")
    if total:
        notes.append(f"共 {total} 笔，本次返回第 {payload.get('page')} 页。")
    else:
        notes.append("这个范围里没有账面分录。")
    return envelope(
        SharedCardLedgerLineResult, caliber="shared_card_ledger_line", notes=notes,
        card=payload.get("card") or {},
        members=payload.get("members") or [],
        bank_available=payload.get("bank_available") is not False,
        periods_mode=effective_periods_mode,
        periods_total=periods_total,
        periods=periods,
        bridges=payload.get("bridges") or [],
        summary={"chain_ok": bool(summary.get("chain_ok")),
                 "issue_count": summary.get("issue_count") or 0,
                 "opening": _money(summary.get("opening")),
                 "closing": _money(summary.get("closing")),
                 "debit": _money(summary.get("debit")),
                 "credit": _money(summary.get("credit")),
                 "scope_opening": _money(summary.get("scope_opening")),
                 "entry_count": summary.get("entry_count") or 0,
                 "from_month": summary.get("from_month"), "to_month": summary.get("to_month")},
        issues=payload.get("issues") or [],
        read_errors=read_errors,
        rows=rows, page=int(payload.get("page") or 1),
        page_size=int(payload.get("page_size") or 0), total=total,
        paging=paging_block(page=int(payload.get("page") or current_page),
                            requested=page_size,
                            effective=int(payload.get("page_size") or 0) or size,
                            returned=len(rows), total=total))


_DESC_LINKS = (
    "读取一张共享卡上**流水与凭证的关联关系**。一条关联就是一个人在页面上"
    "确认过的人工核对组：它可以连着**好几笔流水**与**好几张凭证**（一对多、"
    "多对多都是常态，不是一笔配一张）。"
    "**只给已经记下来的关联**，不给候选、不给推断 —— 候选是结论，不是事实。"
    "两个方向都查：按**流水**查传 tx_id（取自 get_fund_line 的 rows[].id），"
    "按**凭证**查传 voucher_id（取自 search_vouchers 的 items[].voucher_id），"
    "或按账面习惯传 book_id + voucher_no（凭证号在同一本账的不同期间可能重复，"
    "所以必须带 book_id）。"
    "month 按**流水月份**筛（YYYY-MM）；book_id 单独传时按**凭证在哪本账**筛。"
    "每条关联两侧都给全：bank[] 是流水（银行方向 IN=收钱 / OUT=付钱），"
    "vouchers[] 是凭证分录（会计方向 DEBIT=借方 / CREDIT=贷方，与银行方向相反；"
    "带凭证号、日期、科目与金额）。"
    "direction=OFFSET 的关联是**账面互抵**：两侧都是账面分录、没有银行流水，"
    "它不回答「哪笔钱付的」。"
    "bank=[] 且 difference 非零的关联是**账面侧容缺核对**：先把一批凭证归入同组，"
    "待后续银行流水到账后再补流水抵平（direction 按账面净额方向记 IN 或 OUT）。"
    "amount 是流水侧净额（同组收支混选时按净额抵平）、voucher_amount 是凭证侧"
    "净额（同组反向调账分录抵掉）、difference 是容缺差额"
    "（差额非零时 note 里是人写的容缺原因）。"
    "stale=true 表示这条关联的**来源**在建立之后变了（对账单重新解析或凭证"
    "改动过），关联本身仍在，要重新判断得回工作台核实。"
    "**没有关联不等于账上没有凭证** —— 账上有什么用 get_shared_card_ledger_line。"
    "普通账户（单成员资金卡）不用这个工具：get_fund_line 的行上带 "
    "matched_voucher_id。需要共享卡对账对这张卡有授权。只读。"
    "**返回体形状（键名以这里为准）**：核对组在 `links[]`。"
)


@mcp_tool(name="get_shared_card_voucher_links", description=_DESC_LINKS)
def get_shared_card_voucher_links(
    ctx: Context,
    card_id: CardId,
    tx_id: Annotated[LooseText, Field(
        description="银行流水 id（get_fund_line 的 rows[].id，形如 tx-2258）；"
                    "传了就只返回连着这笔流水的关联")] = None,
    voucher_id: Annotated[Optional[int], Field(
        description="凭证 id（search_vouchers 的 items[].voucher_id）；"
                    "传了就只返回连着这张凭证的关联")] = None,
    voucher_no: Annotated[LooseText, Field(
        description="凭证号（如 记-0002）；**必须与 book_id 一起传** —— "
                    "同一本账的不同期间可能有同一个凭证号")] = None,
    book_id: Annotated[Optional[int], Field(
        description="账套 id：只看**凭证属于这本账**的关联；"
                    "与 voucher_no 一起用时，就是那张凭证所在的账套")] = None,
    month: Month = None,
    page: Page = 1,
    page_size: PageSize = None,
) -> SharedCardVoucherLinksResult:
    """读取共享卡上流水与凭证的关联（人工核对组）。"""
    if voucher_no and book_id is None:
        raise McpBadRequest("按凭证号查要同时传 book_id："
                            "凭证号在同一本账的不同期间可能重复。")
    tc = current_tool_context(ctx)
    current_page, size = clamp_page(page), clamp_page_size(page_size)
    with _host_errors():
        payload = service.voucher_links(
            int(card_id), month=month, book_id=book_id, tx_id=tx_id,
            voucher_id=voucher_id, voucher_no=voucher_no, page=current_page,
            page_size=size, ctx=_ctx(tc))
    links = []
    for item in payload.get("links") or []:
        links.append({
            "id": item.get("id"),
            "stale": bool(item.get("stale")),
            "direction": item.get("direction") or "",
            "amount": _money(item.get("amount")),
            "voucher_amount": _money(item.get("voucher_amount")),
            "difference": _money(item.get("difference")),
            "note": item.get("note") or "",
            "created_at": item.get("created_at") or "",
            "books": [{
                "book_id": book.get("book_id"),
                "book_name": book.get("book_name") or "",
                "amount": _money(book.get("amount")),
            } for book in item.get("books") or []],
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
    # 同 ledger：字段口径在说明里，notes 只说这次调用的结果与异常。
    notes = []
    if payload.get("bank_available") is False:
        if total:
            notes.append("这张卡**没有可读的银行流水**（还没上传对账单，或上传的文件"
                         "没有解析出流水行）：以下仅包含纯账面核对组（账面互抵或账面侧容缺）。")
        else:
            notes.append("这张卡**没有可读的银行流水**（还没上传对账单，或上传的文件"
                         "没有解析出流水行）：没有流水可关联，返回空是事实，不是权限问题。")
    if total:
        stale = int(counts.get("stale_links") or 0)
        notes.append(
            f"共 {total} 条关联，本次返回第 {payload.get('page')} 页；"
            f"涉及 {int(counts.get('bank_rows') or 0)} 笔流水、"
            f"{int(counts.get('vouchers') or 0)} 张凭证"
            + (f"，其中 {stale} 条来源已变化。" if stale else "。"))
    else:
        notes.append("这个范围里没有已记录的流水↔凭证关联 —— 这**不等于**账上没有"
                     "凭证，只说明没有人工核对过的关联；账上有什么请用 "
                     "get_shared_card_ledger_line 看。")
    return envelope(
        SharedCardVoucherLinksResult, caliber="shared_card_voucher_links", notes=notes,
        card=payload.get("card") or {},
        members=payload.get("members") or [],
        bank_available=payload.get("bank_available") is not False,
        counts=counts,
        links=links, page=int(payload.get("page") or 1),
        page_size=int(payload.get("page_size") or 0), total=total,
        paging=paging_block(page=int(payload.get("page") or current_page),
                            requested=page_size,
                            effective=int(payload.get("page_size") or 0) or size,
                            returned=len(links), total=total))


_DESC_LINK = (
    "把共享卡上的一笔或多笔**银行流水**与一笔或多笔**账面凭证分录**建立"
    "一条核对关联 —— 就是人在「流水对账」页上点「确认核对」做的同一件事，"
    "**当场写入、不是提案、不需要二次确认**。"
    "一组可以含多笔流水、多笔分录（跨月容缺、跨账套核对都是常态），"
    "所以一对多、多对多都这么建，不会退化成一对一。"
    "id 从读工具来：流水 id 是 get_fund_line 的 rows[].id，"
    "分录 id 是 get_shared_card_ledger_line 的 rows[].id；"
    "先读再连，宿主不替你挑，也不给候选。"
    "**两侧合计不相等时必须在 note 里写容缺原因**（例如流水次月才到），"
    "不写会被服务端拒绝 —— 差额容许存在，但不许悄悄存在。"
    "tx_ids 留空、只给分录时：借贷合计相等（且借贷都有）是**账面互抵**（direction=OFFSET）；"
    "借贷净额不为零且在 note 里写明容缺原因时，是**账面侧容缺核对**（先把一批凭证归入"
    "同一个核对组，银行侧暂为 0，待后续流水到账后传 group_id 补流水抵平）。"
    "也支持传 **merge_group_ids** 将多个已有容缺组（及可选的新 tx_ids / entry_ids）"
    "原子合并为一个更大的核对组（合并后可核平，也可继续容缺；未填 note 时自动沿用原组原因）。"
    "也支持把**收入（IN）与支出（OUT）放进同一组按净额抵平**（例如付款+退款、收款+扣费），"
    "要求流水净额与分录净额同向且（相等或写明容缺原因）；"
    "若多笔银行收入与支出自身等额抵平（如误扣冲正且不涉凭证），entry_ids 可传空列表。"
    "服务端的校验与页面完全同一套：净额方向、归属冲突、既有凭证、"
    "分录是否已被别的组占用、来源是否在操作期间变化，任何一条不过就整组"
    "不写入。连错了用 unlink_shared_card_vouchers 撤销那一组（不是删凭证）。"
    "建完可在回执里直接核对方向、双方金额、差额与连入的流水/分录 id，"
    "也可用 get_shared_card_voucher_links 回查。"
    "写开关没打开时会被拒（不是在清单外）。"
)


@mcp_tool(name="link_shared_card_vouchers", description=_DESC_LINK)
def link_shared_card_vouchers(
    ctx: Context,
    card_id: CardId,
    tx_ids: Annotated[list[LooseText], Field(
        description="要连进来的银行流水 id（get_fund_line 的 rows[].id）；"
                    "账面互抵或账面侧容缺核对时传空列表")],
    entry_ids: Annotated[list[int], Field(
        description="要连进来的账面分录 id（get_shared_card_ledger_line 的 rows[].id）；"
                    "一般至少一笔，银行收支自身等额互抵时可传空列表")],
    note: Annotated[Optional[LooseText], Field(
        description="备注；两侧金额有差额时**必填**，写清容缺原因")] = None,
    group_id: Annotated[Optional[int], Field(
        description="容缺核对组补流水时传入原核对组 id（新建或合并核对组时省略）")] = None,
    merge_group_ids: Annotated[Optional[list[int]], Field(
        description="将多个已有容缺核对组（及可选的新 tx_ids / entry_ids）原子合并为一个更大的核对组，"
                    "合并后可核平也可继续容缺；与 group_id 互斥")] = None,
) -> SharedCardVoucherLinkCreatedResult:
    """把共享卡的流水与凭证关联成一条核对记录。"""
    tc = current_tool_context(ctx)
    # 三道闸：全局开关 → 令牌是本人现在在用的那枚 → 共享卡侧账套写权限。
    _require_writes_enabled()
    require_write_capability(tc.db, tc.principal,
                             subject="建立共享卡核对关联")
    if group_id is not None and merge_group_ids is not None:
        raise McpBadRequest("不能同时传 group_id 与 merge_group_ids。")
    if group_id is None and not merge_group_ids and not entry_ids and len(tx_ids or []) < 2:
        raise McpBadRequest(
            "至少选一笔账面分录；若不选分录，银行流水须含等额的收入与支出做收支互抵。")
    body: dict = {"bank": list(tx_ids or []), "entries": list(entry_ids), "note": note}
    if group_id is not None:
        body["group_id"] = int(group_id)
    if merge_group_ids is not None:
        body["merge_group_ids"] = [int(gid) for gid in merge_group_ids]
    with _write_ctx(tc) as wctx:
        result = service.link(int(card_id), body, wctx)
    group = result.get("group") or {}
    # 写入语义（核对记录、不改凭证）、撤销与回查路径都在工具说明里；
    # 回执字段 ok / group_id / bank_ids / entry_ids 本身就是这次的结果。
    notes: list[str] = []
    tc.count(1)
    return envelope(
        SharedCardVoucherLinkCreatedResult, caliber="shared_card_voucher_links",
        notes=notes, ok=bool(result.get("ok")), card_id=int(card_id),
        group_id=int(result.get("id") or 0),
        direction=group.get("direction") or "",
        amount=_cents(group.get("amount_cents")),
        voucher_amount=_cents(group.get("entry_amount_cents")),
        difference=_cents(group.get("diff_cents")),
        note=group.get("note") or "",
        bank_ids=[str(key) for key in group.get("bank") or []],
        entry_ids=[int(key) for key in group.get("entries") or []])


_DESC_UNLINK = (
    "**撤销**共享卡上一条已建立的流水↔凭证关联（人工核对组）—— 就是人在"
    "「流水对账」页上撤销那一组的同一件事，**当场生效、不需要二次确认**。"
    "要**改动关联关系**就这么办：先撤掉旧组，再用 link_shared_card_vouchers "
    "按新的组合重建。"
    "撤销的是**整组**：组里的流水与分录全部回到「待核对」，凭证一个都不动、"
    "账上的数一个都不改（它删的是核对记录，不是凭证）。"
    "group_id 从读工具来：get_shared_card_voucher_links 的 links[].id，"
    "或 link_shared_card_vouchers 回执里的 group_id。"
    "已经撤销过的组再撤一次会被拒（不是静默成功），回执说「已撤销或不存在」"
    "—— 这时用 get_shared_card_voucher_links 回查当下还剩什么。"
    "回执里带回了被撤销那一组的内容（流水 id、分录 id、金额、备注），"
    "照它向用户复述撤掉的是哪一组。"
    "与建立关联同一个开关（MCP_SHAREDCARD_WRITES_ENABLED）。"
)


@mcp_tool(name="unlink_shared_card_vouchers", description=_DESC_UNLINK)
def unlink_shared_card_vouchers(
    ctx: Context,
    card_id: CardId,
    group_id: Annotated[int, Field(
        description="要撤销的关联（核对组）id：get_shared_card_voucher_links 的 "
                    "links[].id，或 link_shared_card_vouchers 回执里的 group_id")],
) -> SharedCardVoucherLinkRevokedResult:
    """撤销共享卡上的一条流水与凭证关联（整组）。"""
    tc = current_tool_context(ctx)
    # 与建立关联同一组闸：全局开关 → 令牌是本人现在在用的那枚 → 共享卡侧归属。
    _require_writes_enabled()
    require_write_capability(tc.db, tc.principal, subject="撤销共享卡核对关联")
    with _write_ctx(tc) as wctx:
        result = service.revoke(int(card_id), int(group_id), wctx)
    group = result.get("group") or {}
    # 同上：撤销语义写在说明里，回执字段是事实。
    notes: list[str] = []
    tc.count(1)
    return envelope(
        SharedCardVoucherLinkRevokedResult, caliber="shared_card_voucher_links",
        notes=notes, ok=bool(result.get("ok")), card_id=int(card_id),
        group_id=int(group_id),
        direction=group.get("direction") or "",
        amount=_cents(group.get("amount_cents")),
        voucher_amount=_cents(group.get("entry_amount_cents")),
        difference=_cents(group.get("diff_cents")),
        note=group.get("note") or "",
        bank_ids=[str(key) for key in group.get("bank") or []],
        entry_ids=[int(key) for key in group.get("entries") or []])


def register(server):
    """把这一组工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（``fn.__doc__``）—— 也就是装饰器上的
    那个常量。不在这里另写一份：写一份就会被 SDK 的「显式参数优先」规则
    静默覆盖，而覆盖掉的那份说明模型再也看不到。
    """
    for fn, title in (
        (get_shared_card_ledger_line, "查共享卡账面资金线"),
        (get_shared_card_voucher_links, "查共享卡流水与凭证的关联"),
    ):
        add_readonly_tool(server, fn, name=fn.__name__, title=title)
    add_write_tool(server, link_shared_card_vouchers,
                   name=link_shared_card_vouchers.__name__,
                   title="建共享卡流水与凭证的关联")
    add_write_tool(server, unlink_shared_card_vouchers,
                   name=unlink_shared_card_vouchers.__name__,
                   title="撤共享卡流水与凭证的关联")


__all__ = ["cards_of", "fund_line_of", "get_shared_card_ledger_line",
           "get_shared_card_voucher_links", "link_shared_card_vouchers",
           "unlink_shared_card_vouchers", "register"]
