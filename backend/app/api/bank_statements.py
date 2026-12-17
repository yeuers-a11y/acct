"""流水对账接口：对账单台账、流水明细、流水科目规则、格式画像。

**这些接口只认「现金科目」**（1001/1002/1012 的末级明细）。理由写在
:mod:`app.bankstatement.service` 里：绑错科目会让余额核对拿存货去跟
银行流水比，而那永远对不上。
"""
from __future__ import annotations

import logging
from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.schemas import (BankStatementConfigIn, BankStatementReparseIn, DbId,
                             BankStatementReviewIn,
                             BankStatementRowDirectionIn,
                             BankStatementRowPatchIn,
                             BankStatementRowReclassifyIn,
                             BankStatementProfileIn,
                             BankStatementRuleIn, BankStatementRulePatch)
from app.core.db import begin_repeatable_read, get_db
from app.core.deps import get_current_user, get_my_book, require_book_write
from app.core.version_cache import cached_response
# 共享容量闸：读字节数有上限，超了翻成 413（见 app/core/uploads.py）。
from app.core.uploads import (UploadTooLarge, human_bytes, read_upload_sync as read_upload)
from app.bankstatement import fundline, service, suspicious
from app.bankstatement import storage as statement_storage
from app.bankstatement import sharedcard as shared_cards
from app.models import Book, InvoiceRecord, Period, SysUser, UserBook
from app.models.accounting import Subject
from app.models.bankstatement import BankStatement, BankStatementRow
from app.models.book import PeriodDataVersion
from app.models.sharedcard import (
    SharedCardAccess,
    SharedCardCard,
    SharedCardMember,
    SharedCardStmt,
)

router = APIRouter(prefix="/api/books/{book_id}/bank-statements", tags=["流水对账"])

log = logging.getLogger("cwq")

_CARDS_OF_BOOK_DEFAULT = shared_cards.cards_of_book
_CARD_STATEMENTS_DEFAULT = shared_cards.card_statements


def _db_error(request: Request, exc: Exception) -> HTTPException:
    """数据库异常 → 脱敏 500。理由与 ``app/api/invoices.py`` 同款。"""
    rid = getattr(request.state, "request_id", "-")
    log.exception("流水对账接口数据库异常 rid=%s", rid)
    return HTTPException(
        500, f"数据库内部错误（请求号 {rid}），请联系管理员并提供该请求号")


# ----------------------------------------------------------------------
# 共享卡：同一个银行账户在两本账里记成两个科目时，对账单只该有一份
# ----------------------------------------------------------------------

def _subject_code(db: Session, book_id: int, subject_id: int) -> str:
    subject = db.get(Subject, subject_id)
    if subject is None or subject.book_id != book_id:
        return ""
    return subject.code or ""


def _card_for(db: Session, user: SysUser, book_id: int,
              subject_id: int) -> Optional[dict]:
    """这个科目登记在哪张共享卡上。

    **共享卡不可用 / 没授权都不算错**：这个功能是共享卡提供的，没有它，
    这本账的流水对账照旧按「一本账一条线」跑。
    """
    try:
        return shared_cards.card_for_subject(
            user.id, book_id, _subject_code(db, book_id, subject_id))
    except HTTPException:
        return None


def _register_with_card(user: SysUser, request: Request, card: dict,
                        book_id: int, filename: str, data: bytes) -> dict:
    """把刚上传的那份原件登记到这张卡上 —— 用户只传一次。

    **登记失败不回滚宿主那一份**：宿主的对账单已经落库、页面能用；卡的
    那一份没登记上只是「卡里还没看到它」，报出来让用户重试，比把整次上传
    判死更好。
    """
    rid = getattr(request.state, "request_id", "-")
    try:
        registered = shared_cards.register_statement(
            user.id, int(card["id"]), book_id=book_id,
            filename=filename, data=data, request_id=rid)
    except HTTPException as exc:
        log.warning("共享卡登记失败 card=%s rid=%s: %s", card.get("id"), rid, exc)
        return {"id": card.get("id"), "name": card.get("name") or "",
                "synced": False,
                "message": f"已上传到本账套，但没有登记到共享卡（{exc.detail}）；"
                           "可以到共享卡对账里重新上传一次"}
    if (registered or {}).get("duplicate"):
        # 卡上已经有一期了 —— 原样返回，不收第二遍。
        return {"id": card.get("id"), "name": card.get("name") or "",
                "synced": True, "message": "这张卡已经有这一期的对账单"}
    return {"id": card.get("id"), "name": card.get("name") or "",
            "synced": True, "message": "已同时登记到这张共享卡"}


def _card_statement_items(user: SysUser, book: Book,
                          items: list[dict], *, db: Optional[Session] = None) -> list[dict]:
    """这本账在用的那几张卡上的对账单，做成**只读**条目给页面引用。

    期间已经被本账套自己的对账单占了的，就不再列 —— 一个期间只该有一份。
    """
    statement_map: Optional[dict[int, list[dict]]] = None
    if (db is not None
            and shared_cards.cards_of_book is _CARDS_OF_BOOK_DEFAULT
            and shared_cards.card_statements is _CARD_STATEMENTS_DEFAULT):
        try:
            batch = shared_cards.cards_in_book_with_statements(
                user.id, book.id, db=db, user=user)
        except HTTPException:
            return []
        cards = batch.get("cards") or []
        statement_map = {
            int(card_id): rows
            for card_id, rows in (batch.get("statements") or {}).items()
        }
    else:
        try:
            cards = shared_cards.cards_of_book(user.id, book.id)
        except HTTPException:
            return []
    out: list[dict] = []
    for card in cards:
        members = [
            member for member in card.get("members") or []
            if int(member.get("book_id") or 0) == int(book.id)
            and member.get("enabled", True)
        ]
        # 对账单属于整张卡，不属于某个成员。本账只登记一个科目时可以
        # 无歧义地标出来；登记了多个时，这张列表没有“选中哪一个”的
        # 上下文，不能按成员表顺序猜一个。
        member = members[0] if len(members) == 1 else {}
        if statement_map is not None:
            rows = statement_map.get(int(card.get("id") or 0), [])
        else:
            try:
                rows = shared_cards.card_statements(user.id, int(card["id"]))
            except HTTPException:
                continue
        for row in rows:
            if _period_taken(items, row.get("period_start"), row.get("period_end")):
                continue
            out.append({
                "id": None,
                "source": "shared_card",
                "read_only": True,
                "shared_card": {"id": card.get("id"),
                                "name": card.get("name") or ""},
                "book_id": book.id,
                "filename": row.get("filename") or "",
                "container_format": "",
                "bank_name": card.get("bank_name") or "",
                "account_no": card.get("account_no") or "",
                "account_name": "",
                "account_subject_code": member.get("subject_code") or "",
                "account_subject_name": member.get("subject_name") or "",
                "period_start": row.get("period_start") or None,
                "period_end": row.get("period_end") or None,
                "opening_balance": None,
                "closing_balance": row.get("closing_balance") or None,
                "income_total": row.get("income_total") or None,
                "expense_total": row.get("expense_total") or None,
                "row_count": row.get("row_count") or 0,
                "parse_status": "OK",
                "parse_message": "",
                "status_counts": {"OPEN": 0, "POSTED": 0, "IGNORED": 0, "REVIEW": 0},
                "pending_count": 0,
                "review_count": 0,
                "reconcile": {"available": False},
            })
    return out


def _period_taken(items: list[dict], start: Optional[str],
                  end: Optional[str]) -> bool:
    if not start or not end:
        return False
    for item in items:
        other_start = str(item.get("period_start") or "")[:10]
        other_end = str(item.get("period_end") or "")[:10]
        if other_start and other_end and other_start <= end and start <= other_end:
            return True
    return False



def _bank_statements_fingerprint(
    db: Session,
    book: Book,
    user: SysUser,
    *,
    include_sharedcard: bool = False,
) -> tuple:
    """单条 SQL 构造本账套银行对账单与关联凭证/发票/期间的版本指纹。"""
    bid = int(book.id)
    uid = int(user.id)
    cols = [
        select(func.count(Period.id)).where(Period.book_id == bid).scalar_subquery(),
        select(func.coalesce(func.max(Period.id), 0)).where(Period.book_id == bid).scalar_subquery(),
        select(func.count(PeriodDataVersion.period_id))
        .join(Period, Period.id == PeriodDataVersion.period_id)
        .where(Period.book_id == bid)
        .scalar_subquery(),
        select(func.coalesce(func.sum(PeriodDataVersion.data_version), 0))
        .join(Period, Period.id == PeriodDataVersion.period_id)
        .where(Period.book_id == bid)
        .scalar_subquery(),
        select(func.coalesce(func.max(PeriodDataVersion.data_version), 0))
        .join(Period, Period.id == PeriodDataVersion.period_id)
        .where(Period.book_id == bid)
        .scalar_subquery(),
        select(func.count(BankStatement.id)).where(BankStatement.book_id == bid).scalar_subquery(),
        select(func.coalesce(func.max(BankStatement.id), 0)).where(BankStatement.book_id == bid).scalar_subquery(),
        select(func.max(BankStatement.updated_at)).where(BankStatement.book_id == bid).scalar_subquery(),
        select(func.count(BankStatementRow.id)).where(BankStatementRow.book_id == bid).scalar_subquery(),
        select(func.coalesce(func.max(BankStatementRow.id), 0)).where(BankStatementRow.book_id == bid).scalar_subquery(),
        select(func.max(BankStatementRow.updated_at)).where(BankStatementRow.book_id == bid).scalar_subquery(),
        select(func.count(InvoiceRecord.id)).where(InvoiceRecord.book_id == bid).scalar_subquery(),
        select(func.coalesce(func.max(InvoiceRecord.id), 0)).where(InvoiceRecord.book_id == bid).scalar_subquery(),
        select(func.max(InvoiceRecord.updated_at)).where(InvoiceRecord.book_id == bid).scalar_subquery(),
    ]
    if include_sharedcard:
        cols.extend([
            select(SharedCardAccess.revoked_at).where(SharedCardAccess.user_id == uid).scalar_subquery(),
            select(SharedCardAccess.granted_at).where(SharedCardAccess.user_id == uid).scalar_subquery(),
            select(func.count(SharedCardCard.id)).scalar_subquery(),
            select(func.max(SharedCardCard.updated_at)).scalar_subquery(),
            select(func.count(SharedCardMember.id)).where(SharedCardMember.book_id == bid).scalar_subquery(),
            select(func.max(SharedCardMember.updated_at)).where(SharedCardMember.book_id == bid).scalar_subquery(),
            select(func.count(SharedCardStmt.id)).scalar_subquery(),
            select(func.max(SharedCardStmt.updated_at)).scalar_subquery(),
        ])
    row = db.execute(select(*cols)).first()
    agg = tuple(v.isoformat() if hasattr(v, "isoformat") else v for v in (row or ()))
    return (bid, int(book.data_version or 0), int(book.openings_version or 0), agg)


@router.get("")
def list_statements(request: Request, book: Book = Depends(get_my_book),
                    db: Session = Depends(get_db),
                    user: SysUser = Depends(get_current_user)):
    """对账单台账。

    每份都带上「账面余额 / 差额 / 状态汇总」，这样页面不用再发一轮请求
    去拼这些数字 —— 而差额正是这个页面存在的理由。

    **属于共享卡的账户，卡上的对账单也列出来**（``source="shared_card"``，
    只读）：A 账套传过一次，B 账套这一页就该看得见，而不是再传一遍。
    """
    try:
        begin_repeatable_read(db)
        fp = _bank_statements_fingerprint(db, book, user, include_sharedcard=True)
        key = (int(book.id), int(user.id), fp)

        def _produce():
            items = service.list_statements(db, book.id)
            return items + _card_statement_items(user, book, items, db=db)

        return cached_response("api_bank_statements_list", key, _produce, request=request)
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("", status_code=201)
def upload_statement(
    request: Request,
    account_subject_id: Annotated[DbId, Form()],
    file: UploadFile = File(...),
    book: Book = Depends(get_my_book),
    db: Session = Depends(get_db),
    _link: UserBook = Depends(require_book_write),
    user: SysUser = Depends(get_current_user),
):
    """上传一份对账单。

    ``account_subject_id`` 是这份对账单**属于哪个现金科目** ——
    1002 下面有好几个子科目时，选哪个就是这份流水记到哪个账户上。

    **科目登记在共享卡上时，这份原件同时登记到那张卡**：卡只有一份对账单，
    已经有一期时插件那边会把它当重复、不再收第二份（``shared_card.synced``
    仍然为真）。宿主这一边重复的流水也按行忽略，不挡上传。
    """
    try:
        data = read_upload(file, label="对账单文件")
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    filename = file.filename or "对账单"
    card = _card_for(db, user, book.id, account_subject_id)
    try:
        result = service.upload_statement(
            db, book.id, user, filename, data, account_subject_id)
        db.commit()
    except service.StatementParseError as exc:
        # 解析失败时 service 已经把原件与 FAILED 台账记录放进当前事务；
        # 这里要先提交，再把业务错误翻成 400，否则 rollback 会把失败记录
        # 一并抹掉，只留下磁盘上的孤儿原件。
        try:
            db.commit()
        except SQLAlchemyError as db_exc:
            db.rollback()
            raise _db_error(request, db_exc) from db_exc
        raise HTTPException(400, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
    if card is not None:
        result["shared_card"] = _register_with_card(
            user, request, card, book.id, filename, data)
    return result

@router.get("/suspicious-vouchers")
def get_suspicious_vouchers(request: Request, book: Book = Depends(get_my_book),
                             db: Session = Depends(get_db),
                             user: SysUser = Depends(get_current_user)):
    """存疑凭证：账上有、对账单里找不到对应流水的那些凭证。

    **这是流水对账的另一半**：流水明细页那条路是「对账单上有、账上没有」
    → 生成凭证；这一路是「账上有、对账单上没有」→ 那是错账。

    **必须声明在 ``/{statement_id}`` 之前** —— 否则 FastAPI 会先拿
    ``/suspicious-vouchers`` 去匹配那一条，把 "suspicious-vouchers" 当成
    statement_id 解析，接口回 422。

    **只读**：它是给人「找错账」的清单，不改任何东西 —— 所以 VIEWER 也能看。
    """
    try:
        begin_repeatable_read(db)
        fp = _bank_statements_fingerprint(db, book, user, include_sharedcard=False)
        key = (int(book.id), fp)
        return cached_response(
            "api_bank_statements_suspicious",
            key,
            lambda: suspicious.suspicious_vouchers(db, book.id),
            request=request,
        )
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_filename(name: str) -> str:
    from urllib.parse import quote
    return f"attachment; filename*=UTF-8''{quote(name)}"


@router.get("/fund-line-issues")
def get_fund_line_issues(request: Request, book: Book = Depends(get_my_book),
                         db: Session = Depends(get_db),
                         from_date: Optional[str] = None,
                         to_date: Optional[str] = None):
    """全部 1002 末级账户的资金线异常。

    这是现有流水对账页顶部断点提示的取数口。它不修数、不补行，只把
    具体是哪份文件的哪一行、差多少说清楚。
    """
    try:
        start, end = fundline.parse_date_range(from_date, to_date)
        begin_repeatable_read(db)
        return fundline.all_issues(db, book.id, start, end)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.get("/fund-line.xlsx")
def export_fund_line(request: Request, account_subject_id: DbId,
                     from_date: Optional[str] = None,
                     to_date: Optional[str] = None,
                     book: Book = Depends(get_my_book),
                     db: Session = Depends(get_db)):
    """导出银行资金流水。"""
    try:
        start, end = fundline.parse_date_range(from_date, to_date)
        begin_repeatable_read(db)
        line = fundline.account_line(db, book.id, account_subject_id, start, end)
        if not line["transactions"]:
            raise HTTPException(422, "该账户在所选日期范围没有已解析的银行流水")
        from app.bankstatement import export
        try:
            data = export.make_workbook(line)
        except ValueError as exc:
            # ExportTooLarge 是 ValueError 的子类；这里只翻超限，其他参数错误仍走 400。
            from app.printing.excel import ExportTooLarge
            if isinstance(exc, ExportTooLarge):
                raise HTTPException(413, str(exc)) from exc
            raise
    except HTTPException:
        raise
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
    name = export.fund_line_filename(book.name, line)
    return Response(content=data, media_type=XLSX_MIME,
                    headers={"Content-Disposition": _xlsx_filename(name)})


@router.get("/{statement_id}")
def get_statement(statement_id: DbId, book: Book = Depends(get_my_book),
                   db: Session = Depends(get_db)):
    try:
        begin_repeatable_read(db)
        statement = service._statement(db, book.id, statement_id)
        return service.serialize_statement(db, statement)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/{statement_id}/rows")
def get_rows(statement_id: DbId, book: Book = Depends(get_my_book),
             db: Session = Depends(get_db)):
    try:
        begin_repeatable_read(db)
        return service.list_rows(db, book.id, statement_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/{statement_id}/reparse")
def reparse(statement_id: DbId, payload: BankStatementReparseIn, request: Request,
            book: Book = Depends(get_my_book), db: Session = Depends(get_db),
            _link: UserBook = Depends(require_book_write)):
    """重新解析。

    带 ``column_mapping`` 就是**按人工指定的列重跑**（自动映射失败时那条路）；
    不带就是重读原件按最新的规则自动重跑。
    """
    try:
        result = service.reparse_statement(
            db, book.id, statement_id,
            column_mapping=payload.column_mapping or None,
            header_row=payload.header_row,
        )
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.delete("/{statement_id}")
def delete_statement(statement_id: DbId, request: Request,
                     book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                     _link: UserBook = Depends(require_book_write)):
    try:
        result = service.delete_statement(db, book.id, statement_id,
                                          delete_file=False)
        file_paths = result.pop("_file_paths", [])
        db.commit()
        for file_path in file_paths:
            try:
                statement_storage.delete(file_path)
            except OSError:
                log.warning("对账单已删除，但原件清理失败 statement=%s", statement_id,
                            exc_info=True)
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.get("/{statement_id}/file")
def download_original(statement_id: DbId, book: Book = Depends(get_my_book),
                      db: Session = Depends(get_db)):
    """下载原件。

    **原件必须能拿回来**：解析器会改、别名表会补，用户说「这笔认错了」
    时，我们要能让他看看原件 —— 而不是让他回网银再导一遍。
    """
    from fastapi.responses import FileResponse

    from app.bankstatement import storage

    try:
        statement = service._statement(db, book.id, statement_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    if not storage.exists(statement.file_path):
        raise HTTPException(404, "原件已不在磁盘上")
    path = storage.path_for(statement.file_path)
    filename = statement.filename or path.name
    # **别让池连接陪着下载。** 原件是 MB 级的银行导出文件，慢链路上要传
    # 几十秒到几分钟；这期间那条连接一直被攥着，同 worker 里其它请求就少
    # 一条可用连接（多页发票打印那条路实测过：26 并发能把 7 条池占满，
    # 别的接口开始排队超时）。属性先取成局部变量，再放手。
    # ``Session.close()`` 幂等，``get_db`` 的 finally 还会再关一次。
    db.close()
    return FileResponse(path, filename=filename)


@router.patch("/rows/{row_id}")
def patch_row(row_id: DbId, payload: BankStatementRowPatchIn, request: Request,
              book: Book = Depends(get_my_book), db: Session = Depends(get_db),
              _link: UserBook = Depends(require_book_write)):
    """改一行：指定对方科目，或忽略 / 恢复。"""
    try:
        # **exclude_unset=True**：只提交「这次真的改了」的字段。
        #
        # 少了它，``model_dump()`` 会把没传的字段也带上（值是 None）——
        # 于是「只改状态」那次调用顺手把对方科目也清空了。改一个字段
        # 抹掉另一个，是最难查的那类 bug。
        result = service.update_row(
            db, book.id, row_id, payload.model_dump(exclude_unset=True))
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/rows/{row_id}/direction")
def post_row_direction(row_id: DbId, payload: BankStatementRowDirectionIn, request: Request,
                       book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                       _link: UserBook = Depends(require_book_write)):
    """人工指定一行的收支方向。"""
    try:
        result = service.set_row_direction(db, book.id, row_id, payload.direction)
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/{statement_id}/plan-vouchers")
def plan_vouchers(statement_id: DbId, request: Request, book: Book = Depends(get_my_book),
                  db: Session = Depends(get_db),
                  _link: UserBook = Depends(require_book_write)):
    """算可制证清单与去重结论。**不写凭证，但会持久化去重标记。**"""
    try:
        result = service.plan_vouchers(db, book.id, statement_id)
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/{statement_id}/commit-vouchers")
def commit_vouchers(statement_id: DbId, request: Request, book: Book = Depends(get_my_book),
                    db: Session = Depends(get_db),
                    _link: UserBook = Depends(require_book_write),
                    user: SysUser = Depends(get_current_user)):
    """按清单生成凭证。**一张流水一张凭证。**"""
    try:
        result = service.commit_vouchers(db, book.id, statement_id, user)
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/rows/{row_id}/reclassify")
def post_row_reclassify(row_id: DbId, payload: BankStatementRowReclassifyIn,
                        request: Request, book: Book = Depends(get_my_book),
                        db: Session = Depends(get_db),
                        _link: UserBook = Depends(require_book_write),
                        user: SysUser = Depends(get_current_user)):
    """把一条流水对应的那条分录的科目改掉。

    **只改现金那一侧**：从「记在 1001 库存现金上的那笔」挪到「这份对账单
    绑定的账户（1002）」上。对方侧一个字都不动。

    改的是一张真凭证，所以走凭证编辑那条路：期间已结账、凭证已记账、
    并发改动 —— 这些闸门与审计留痕都在那儿。
    """
    from app.accounting import vouchers as voucher_service

    try:
        result = service.reclassify_row_subject(
            db, book.id, row_id, payload.entry_id, user)
        db.commit()
        return result
    except voucher_service.VoucherVersionConflict as exc:
        # 409：凭证在别处被改过了。**必须排在 ValueError 之前** ——
        # 版本冲突是 ValueError 的子类，顺序反了就变成 400（前端会当成
        # 「参数写错了」而不是「别人改过了」）。与 api/vouchers.py 同款。
        db.rollback()
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc))
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc)


@router.post("/rows/{row_id}/review/confirm")
def post_row_review_confirm(row_id: DbId, payload: BankStatementReviewIn,
                             request: Request, book: Book = Depends(get_my_book),
                             db: Session = Depends(get_db),
                             _link: UserBook = Depends(require_book_write),
                             user: SysUser = Depends(get_current_user)):
    """人工复核：判「**是同一笔**」→ 挂上那张凭证，这一行变成「已入账」。

    **为什么要有这一步**：银行流水记的是实际收付日期，账上记的常常是
    发票日期，两者差十天是常事。差这么多时机器不该替人认定「这是同一笔」
    （认错了就是钱记两遍），但也绝不能当成「没这回事」（那也是钱记两遍）。
    所以报出来，让用户点一下。

    **服务端会核实那张凭证上真有对得上的分录**（科目、方向、金额）——
    挂一张根本不是这笔钱的凭证上去，那一行就会指向错的凭证。
    """
    try:
        result = service.confirm_row_review(
            db, book.id, row_id, payload.voucher_id, user)
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc))
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc)


@router.post("/rows/{row_id}/review/dismiss")
def post_row_review_dismiss(row_id: DbId, payload: BankStatementReviewIn,
                             request: Request, book: Book = Depends(get_my_book),
                             db: Session = Depends(get_db),
                             _link: UserBook = Depends(require_book_write)):
    """人工复核：判「**不是同一笔**」→ 放行，这一行回到「可制证」。

    **服务端会记下否掉的是哪一张凭证**：不记的话，下次重算时那张同额的分录
    又会被捞出来报一次待复核 —— 用户会以为刚才那一下没生效。
    """
    try:
        result = service.dismiss_row_review(
            db, book.id, row_id, payload.voucher_id)
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc))
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc)


# ----------------------------------------------------------------------
# 账套级配置（凭证摘要模板）
# ----------------------------------------------------------------------

config_router = APIRouter(prefix="/api/books/{book_id}/bank-statement-config",
                           tags=["流水对账"])


@config_router.get("")
def get_config(book: Book = Depends(get_my_book), db: Session = Depends(get_db)):
    """这个账套的流水配置。**没配过也给一份**（模板为空 = 用内置口径）。"""
    return service.serialize_config(service.get_config(db, book.id), book.id)


@config_router.put("")
def put_config(payload: BankStatementConfigIn, request: Request,
               book: Book = Depends(get_my_book), db: Session = Depends(get_db),
               _link: UserBook = Depends(require_book_write)):
    """整体替换这个账套的流水配置（**幂等**：没有就建，有了就改**）。

    **账套级摘要模板已下线（2026-10-28）** —— 带着这个字段来会拿到 400
    与一句说清新口径的话（见 :func:`app.bankstatement.service.save_config`）。

    **用 ``exclude_unset=True``**：请求体已经被 pydantic 按 schema 过滤过
    了（``model_dump()`` 会把没传的字段也填上默认值，于是「没传」与
    「传了空串」分不开 —— 而这两者的区别正是这道闸的判据）。
    """
    try:
        result = service.save_config(db, book.id, payload.model_dump(exclude_unset=True))
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc))
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc)


# ----------------------------------------------------------------------
# 流水科目规则
# ----------------------------------------------------------------------

rules_router = APIRouter(prefix="/api/books/{book_id}/bank-statement-rules",
                          tags=["流水对账"])


@rules_router.get("")
def list_rules(book: Book = Depends(get_my_book), db: Session = Depends(get_db)):
    begin_repeatable_read(db)
    return service.serialize_rules(db, service.list_rules(db, book.id))


@rules_router.post("", status_code=201)
def post_rule(payload: BankStatementRuleIn, request: Request,
               book: Book = Depends(get_my_book), db: Session = Depends(get_db),
               _link: UserBook = Depends(require_book_write),
               user: SysUser = Depends(get_current_user)):
    try:
        result = service.create_rule(db, book.id, user, payload.model_dump())
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@rules_router.patch("/{rule_id}")
def patch_rule(rule_id: DbId, payload: BankStatementRulePatch, request: Request,
               book: Book = Depends(get_my_book), db: Session = Depends(get_db),
               _link: UserBook = Depends(require_book_write)):
    try:
        result = service.update_rule(db, book.id, rule_id, payload.model_dump(exclude_unset=True))
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@rules_router.delete("/{rule_id}")
def delete_rule(rule_id: DbId, request: Request, book: Book = Depends(get_my_book),
                db: Session = Depends(get_db),
                _link: UserBook = Depends(require_book_write)):
    try:
        result = service.delete_rule(db, book.id, rule_id)
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


# ----------------------------------------------------------------------
# 格式画像
# ----------------------------------------------------------------------

profiles_router = APIRouter(prefix="/api/books/{book_id}/bank-statement-profiles",
                             tags=["流水对账"])


@profiles_router.get("")
def list_profiles(book: Book = Depends(get_my_book), db: Session = Depends(get_db)):
    return service.list_profiles(db, book.id)


@profiles_router.post("", status_code=201)
def post_profile(payload: BankStatementProfileIn, request: Request,
                 book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                 _link: UserBook = Depends(require_book_write)):
    """记住一种格式的列映射。"""
    try:
        result = service.save_profile(db, book.id, payload.model_dump())
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@profiles_router.delete("/{profile_id}")
def delete_profile(profile_id: DbId, request: Request, book: Book = Depends(get_my_book),
                   db: Session = Depends(get_db),
                   _link: UserBook = Depends(require_book_write)):
    try:
        result = service.delete_profile(db, book.id, profile_id)
        db.commit()
        return result
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
