"""发票关联已有凭证的 MCP 工具：``manage_invoice_voucher_links``。

实际入账时可能先手工录了凭证、后来才把发票传上来：这张发票不该再生成一张
重复凭证，而应挂到已存在的那张凭证上。本工具把页面上的「关联凭证 / 取消关联」
接到 MCP，走的是同一份领域实现（``app.invoice.service``），校验、锁顺序、
批次计数、流水释放与审计日志一条不少。

**写只开一条窄路**：默认关（``MCP_INVOICE_WRITES_ENABLED``），打开后仍需
令牌是本人当前那枚、持有人在目标账套有写角色；总开关
``mcp_proposals_kill_switch`` 同样管这里。关联/取消关联当场落库、不需要
二次审批，**不改任何凭证分录与金额**。
"""
import re
from typing import Annotated, Literal, Optional

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import DB_INT_MAX, is_read_only, normalize_role
from app.invoice import service as invoice_service
from app.mcp.auth import require_book_access, require_write_capability
from app.mcp.caliber import check_enum
from app.mcp.errors import (
    McpBadRequest,
    McpError,
    McpForbiddenError,
    McpNotFoundError,
)
from app.mcp.params import normalize_period
from app.mcp.schemas import InvoiceVoucherLinkResult
from app.mcp.tools.base import (
    BookRef,
    LooseText,
    _apply_statement_timeout,
    add_write_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    resolve_book,
)
from app.models import InvoiceRecord, Period, SysUser, Voucher

_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

_DESC = (
    "把一张未入账发票关联到已存在的凭证（常见于先手工录了凭证、后补传发票："
    "实际入账的凭证不是按发票生成的）。action='link' 把发票挂到指定凭证："
    "当场落库、不需要二次审批，不改凭证分录与金额；关联后发票按已入账对待，"
    "不再参与发票生成凭证，同一张凭证可关联多张发票。action='unlink' 取消关联，"
    "发票回到「可生成」。凭证只能是本账套的手工/导入凭证：系统按发票生成的凭证"
    "（source=INVOICE）与结转损益凭证不能再关联；取消关联时按发票生成的凭证也不能"
    "单独取消（请改删凭证）。定位：发票用 invoice_id（global_search 发票结果的 "
    "invoice_id）或 invoice_no；凭证用 voucher_id（search_vouchers 结果的 voucher_id）"
    "或 voucher_no（跨期可能重名，可用 period=YYYY-MM 消歧）。调用前先用 global_search "
    "核对发票金额/对方单位与当前关联状态，并用 search_vouchers 核对凭证日期/摘要/金额；"
    "关联前不自动校验金额是否一致。"
)


def _require_writes_enabled() -> None:
    """全局开关。**默认关** —— 新写路径显式灰度。"""
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError(
            "MCP 写入已被紧急关闭（总开关已打开），现在不能关联发票与凭证")
    if not settings.mcp_invoice_writes_enabled:
        raise McpForbiddenError(
            "MCP 关联发票与凭证当前未开启"
            "（需要 MCP_INVOICE_WRITES_ENABLED=true）")


def _resolve_invoice(
    db, book_id: int, invoice_id: Optional[int], invoice_no: Optional[str],
) -> InvoiceRecord:
    number = (invoice_no or "").strip()
    if invoice_id is not None:
        record = db.get(InvoiceRecord, int(invoice_id))
        if record is None or record.book_id != book_id:
            raise McpNotFoundError(f"发票记录不存在或不属于该账套：{invoice_id}")
        if number and (record.invoice_no or "").strip() != number:
            raise McpBadRequest(
                f"invoice_id={invoice_id} 对应的发票号是 {record.invoice_no or '空'}，"
                f"与 invoice_no={number} 不一致；只传其中一个即可")
        return record
    if not number:
        raise McpBadRequest(
            "必须传 invoice_id 或 invoice_no 来指定发票；"
            "可先用 global_search(scopes=['invoices']) 查到 invoice_id")
    records = db.scalars(
        select(InvoiceRecord).where(
            InvoiceRecord.book_id == book_id,
            InvoiceRecord.invoice_no == number,
        )
    ).all()
    if not records:
        raise McpNotFoundError(
            f"该账套下没有发票号为 {number} 的发票；"
            "可先用 global_search(scopes=['invoices']) 按发票号或金额查找")
    if len(records) > 1:
        raise McpBadRequest(
            f"发票号 {number} 匹配到多条记录，请改传 invoice_id",
            detail={"candidates": [
                {"invoice_id": row.id, "batch_id": row.batch_id,
                 "status": row.status, "voucher_id": row.voucher_id}
                for row in records[:10]
            ]},
        )
    return records[0]


def _resolve_voucher(
    db, book_id: int, voucher_id: Optional[int], voucher_no: Optional[str],
    period: Optional[str],
) -> Voucher:
    number = (voucher_no or "").strip()
    if voucher_id is not None:
        voucher = db.get(Voucher, int(voucher_id))
        if voucher is None or voucher.book_id != book_id:
            raise McpNotFoundError(f"凭证不存在或不属于该账套：{voucher_id}")
        if number and voucher.voucher_no != number:
            raise McpBadRequest(
                f"voucher_id={voucher_id} 对应的凭证号是 {voucher.voucher_no}，"
                f"与 voucher_no={number} 不一致；只传其中一个即可")
        return voucher
    if not number:
        raise McpBadRequest(
            "action='link' 必须传 voucher_id 或 voucher_no 来指定凭证；"
            "可先用 search_vouchers 查到 voucher_id")
    period_text = None
    if period:
        period_text = normalize_period(str(period).strip())
        if not isinstance(period_text, str) or not _PERIOD_RE.match(period_text):
            raise McpBadRequest("period 必须是 YYYY-MM（如 2026-10）")
    stmt = (
        select(Voucher, Period)
        .join(Period, Voucher.period_id == Period.id)
        .where(Voucher.book_id == book_id, Voucher.voucher_no == number)
    )
    if period_text:
        year, month = int(period_text[:4]), int(period_text[5:7])
        stmt = stmt.where(Period.year == year, Period.month == month)
    rows = db.execute(stmt).all()
    if not rows:
        hint = f"（期间 {period_text} 内）" if period_text else ""
        raise McpNotFoundError(
            f"该账套{hint}没有凭证号为 {number} 的凭证；"
            "可先用 search_vouchers 按凭证号/摘要/金额查找")
    if len(rows) > 1:
        raise McpBadRequest(
            f"凭证号 {number} 在多个期间存在，请传 period=YYYY-MM 或 voucher_id 消歧",
            detail={"candidates": [
                {"voucher_id": voucher.id,
                 "period": f"{p.year}-{p.month:02d}",
                 "voucher_date": voucher.voucher_date.isoformat() if voucher.voucher_date else "",
                 "voucher_no": voucher.voucher_no}
                for voucher, p in rows[:10]
            ]},
        )
    return rows[0][0]


def _iso_date(value) -> str:
    return value.isoformat() if value is not None else ""


@mcp_tool(name="manage_invoice_voucher_links", description=_DESC)
def manage_invoice_voucher_links(
    ctx: Context,
    book: BookRef,
    action: Annotated[
        Literal["link", "unlink"],
        Field(description="操作类型：link=关联到已有凭证；unlink=取消关联"),
    ],
    invoice_id: Annotated[
        Optional[int],
        Field(ge=1, le=DB_INT_MAX,
              description="发票记录 id（global_search 发票结果里的 invoice_id）；与 invoice_no 二选一"),
    ] = None,
    invoice_no: Annotated[
        LooseText, Field(description="发票号码；与 invoice_id 二选一"),
    ] = None,
    voucher_id: Annotated[
        Optional[int],
        Field(ge=1, le=DB_INT_MAX,
              description="凭证 id（search_vouchers 结果里的 voucher_id）；link 时与 voucher_no 二选一"),
    ] = None,
    voucher_no: Annotated[
        LooseText, Field(description="凭证号（如 记0012）；跨期可能重名，可配 period 消歧"),
    ] = None,
    period: Annotated[
        Optional[str], Field(description="凭证期间 YYYY-MM（仅在按 voucher_no 定位时用于消歧）"),
    ] = None,
) -> InvoiceVoucherLinkResult:
    tc = current_tool_context(ctx)
    _require_writes_enabled()
    act = check_enum(action, ("link", "unlink"), "action")
    resolved = resolve_book(tc, book)
    target_book_id = int(resolved.id)
    target_book_name = getattr(resolved, "name", "") or ""
    target_user_id = int(tc.principal.user_id)
    subject = "关联发票与已有凭证" if act == "link" else "取消发票与凭证的关联"
    require_write_capability(tc.db, tc.principal, subject=subject)
    tc.release_db()

    write_db = SessionLocal()
    try:
        _apply_statement_timeout(write_db)
        require_write_capability(write_db, tc.principal, subject=subject)
        link = require_book_access(write_db, tc.principal, target_book_id)
        role_norm = normalize_role(getattr(link, "role", None))
        if is_read_only(role_norm):
            if role_norm == "VIEWER":
                raise McpForbiddenError(f"只读成员（VIEWER）不能{subject}")
            raise McpForbiddenError(
                f"当前账套角色「{role_norm or '空'}」不具备写权限，不能{subject}")
        user = write_db.get(SysUser, target_user_id)
        if user is None:
            raise McpNotFoundError("当前账号不存在")

        record = _resolve_invoice(write_db, target_book_id, invoice_id, invoice_no)
        record_pk = int(record.id)
        record_no = (record.invoice_no or "").strip()

        if act == "link":
            voucher = _resolve_voucher(
                write_db, target_book_id, voucher_id, voucher_no, period)
            voucher_pk = int(voucher.id)
            voucher_text = voucher.voucher_no
            voucher_date = _iso_date(voucher.voucher_date)
            voucher_source = voucher.source or ""
            try:
                result = invoice_service.link_record_to_voucher(
                    write_db, target_book_id, record_pk, voucher_pk, user)
            except invoice_service.LinkTargetNotFound as exc:
                raise McpNotFoundError(str(exc)) from None
            except ValueError as exc:
                raise McpBadRequest(str(exc)) from None
            status = result.get("status") or "COMMITTED"
            linked = True
            notes = [
                "关联已当场生效：这张发票按已入账对待，不再参与自动生成凭证；"
                "未改动任何凭证分录与金额。",
            ]
        else:
            if voucher_id is not None or (voucher_no or "").strip():
                specified = _resolve_voucher(
                    write_db, target_book_id, voucher_id, voucher_no, period)
                if record.voucher_id is None:
                    raise McpBadRequest("这张发票没有关联凭证，无需取消关联")
                if int(specified.id) != int(record.voucher_id):
                    raise McpBadRequest(
                        f"这张发票关联的是凭证 id={record.voucher_id}，"
                        f"不是指定的凭证 id={specified.id}")
            current = (
                write_db.get(Voucher, int(record.voucher_id))
                if record.voucher_id is not None else None
            )
            voucher_pk = int(current.id) if current is not None else (
                int(record.voucher_id) if record.voucher_id is not None else None)
            voucher_text = current.voucher_no if current is not None else ""
            voucher_date = _iso_date(current.voucher_date) if current is not None else ""
            voucher_source = (current.source or "") if current is not None else ""
            try:
                result = invoice_service.unlink_record_from_voucher(
                    write_db, target_book_id, record_pk, user)
            except invoice_service.LinkTargetNotFound as exc:
                raise McpNotFoundError(str(exc)) from None
            except ValueError as exc:
                raise McpBadRequest(str(exc)) from None
            status = result.get("status") or "READY"
            linked = False
            notes = [
                "已取消关联并当场生效：这张发票回到「可生成」，"
                "未改动任何凭证分录与金额。",
            ]

        tc.count(1)
        return envelope(
            InvoiceVoucherLinkResult,
            caliber="invoice_voucher_link",
            notes=notes,
            ok=True,
            action=act,
            book_id=target_book_id,
            book_name=target_book_name,
            invoice_id=record_pk,
            invoice_no=record_no,
            invoice_status=status,
            linked=linked,
            voucher_id=voucher_pk,
            voucher_no=voucher_text,
            voucher_date=voucher_date,
            voucher_source=voucher_source,
        )
    except McpError:
        write_db.rollback()
        raise
    except Exception:
        write_db.rollback()
        raise
    finally:
        write_db.close()


def register(server) -> None:
    add_write_tool(
        server, manage_invoice_voucher_links,
        name="manage_invoice_voucher_links",
        title="关联发票与已有凭证",
    )


__all__ = ["manage_invoice_voucher_links", "register"]
