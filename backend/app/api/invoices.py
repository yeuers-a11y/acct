"""发票导入、规则配置与自动生成凭证接口。"""
from __future__ import annotations

import io
import logging
from decimal import Decimal
from typing import Optional

from fastapi import (APIRouter, BackgroundTasks, Depends, File, HTTPException,
                     Query, Request, Response, UploadFile)
import pypdfium2 as pdfium
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.accounting.util import money
from app.api.schemas import (DbId, InvoiceConfigIn, InvoiceIgnoreIn, InvoicePreviewIn,
                             InvoiceRuleIn, InvoiceRulePatch, InvoiceVoucherLinkIn)
from app.core.accounting_years import ACCOUNTING_YEAR_MAX, ACCOUNTING_YEAR_MIN
from app.core.config import settings
from app.core.db import begin_repeatable_read, get_db
from app.core.deps import get_current_user, get_my_book, require_book_write
# 本地别名保持函数名 ``read_upload`` 不变（守卫测试按这个名字认共享容量闸），
# 指向的其实是同步版 —— 端点是同步 ``def``，不能再 await。
from app.core.uploads import (UploadTooLarge, human_bytes, read_upload_sync as read_upload,
                              save_upload_to_temp)
from app.invoice import export, print_pages, search, service, storage
from app.models import InvoiceBatch, InvoiceRecord, Book, SysUser, UserBook


router = APIRouter(prefix="/api/books/{book_id}/invoices", tags=["发票"])

log = logging.getLogger("cwq")

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "-")


def _db_error(request: Request, exc: Exception) -> HTTPException:
    """把数据库异常翻成**脱敏**的 500。

    ``str(exc)`` 里有整条 SQL、绑定参数（**凭证金额、摘要、发票号码**）、
    表名、列名与约束名 —— 这些一律**只进服务端日志**（这里有完整堆栈），
    响应里只留一句脱敏提示 + 请求号。

    为什么在这里就收口，而不是抛出去交给 ``app/main.py`` 的全局处理器：
    全局处理器对 23505 / 23503 / 23502 / 23514 会把 ``diag.message_primary``
    回给客户端，而那句话里仍然有约束名与「Key (subject_id)=(5) is not
    present in table "subject"」这样的库结构信息（审查报告 P1-1 / P1-2）。

    业务错误不走这里：能归类成业务错误的（重复上传、参数非法、批次已确认）
    已经在服务层翻成了应用自己写的中文文案，由下面的 ``except ValueError``
    变成 4xx。
    """
    rid = _request_id(request)
    log.exception("发票接口数据库异常 rid=%s", rid)
    return HTTPException(
        500, f"数据库内部错误（请求号 {rid}），请联系管理员并提供该请求号")


def _batch(book: Book, db: Session, batch_id: int) -> InvoiceBatch:
    """取一个批次，顺带守住「这批是不是这个账套的」。

    需要串行化的写操作由服务层在读取状态前自己锁批次、刷新记录关系；路由只
    负责授权与账套归属，不能成为正确性的唯一加锁位置。
    """
    batch = db.scalar(select(InvoiceBatch).where(
        InvoiceBatch.id == batch_id, InvoiceBatch.book_id == book.id))
    if batch is None:
        raise HTTPException(404, "发票批次不存在")
    return batch


@router.get("/limits")
def get_invoice_limits(book: Book = Depends(get_my_book)):
    """单次上传的容量上限。

    前端要把这两个数显示出来（超限前就让人知道），所以由后端给 ——
    前端抄一份常量的话，改了配置就会两边不一致，而不一致的那边只会安静地
    让用户撞上后端的报错。
    """
    return {
        "max_files": settings.invoice_max_files,
        "max_total_bytes": settings.invoice_max_total_bytes,
        "max_bytes": settings.invoice_max_bytes,
    }


@router.get("/config")
def get_invoice_config(book: Book = Depends(get_my_book), db: Session = Depends(get_db)):
    return service.get_config(db, book.id)


@router.put("/config")
def put_invoice_config(payload: InvoiceConfigIn, request: Request, book: Book = Depends(get_my_book),
                       db: Session = Depends(get_db),
                       _link: UserBook = Depends(require_book_write), user: SysUser = Depends(get_current_user)):
    try:
        result = service.save_config(db, book.id, payload.model_dump())
    except service.ConfigVersionConflict as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
    return result


@router.get("/rules")
def get_invoice_rules(book: Book = Depends(get_my_book), db: Session = Depends(get_db)):
    return service.list_rules(db, book.id)


@router.post("/rules", status_code=201)
def post_invoice_rule(payload: InvoiceRuleIn, request: Request, book: Book = Depends(get_my_book),
                      db: Session = Depends(get_db),
                      _link: UserBook = Depends(require_book_write), user: SysUser = Depends(get_current_user)):
    try:
        return service.create_rule(db, book.id, user, payload.model_dump())
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.patch("/rules/{rule_id}")
def patch_invoice_rule(rule_id: DbId, payload: InvoiceRulePatch, request: Request, book: Book = Depends(get_my_book),
                       db: Session = Depends(get_db), _link: UserBook = Depends(require_book_write),
                       user: SysUser = Depends(get_current_user)):
    try:
        return service.update_rule(db, book.id, rule_id, user, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.delete("/rules/{rule_id}")
def remove_invoice_rule(rule_id: DbId, request: Request, book: Book = Depends(get_my_book),
                        db: Session = Depends(get_db), _link: UserBook = Depends(require_book_write),
                        user: SysUser = Depends(get_current_user)):
    try:
        service.delete_rule(db, book.id, rule_id, user)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
    return {"ok": True}


def _check_upload_limits(files: list[UploadFile]) -> list[UploadFile]:
    """单次请求的容量闸：文件数与**合计**体积。

    合计而不是单个：网关那条 client_max_body_size 限的是整个请求体，
    「每个文件 20MB」不等于「一次能传 20MB」。非 PDF 也算进合计 ——
    它们照样占请求体。

    故意放在读第一个字节**之前**：超限的请求连文件内容都不进内存。
    """
    if not files:
        raise HTTPException(400, "请选择要上传的 PDF 文件")
    if len(files) > settings.invoice_max_files:
        raise UploadTooLarge(f"一次最多上传 {settings.invoice_max_files} 个文件，本次选了 {len(files)} 个")
    total = sum(getattr(upload, "size", 0) or 0 for upload in files)
    if total > settings.invoice_max_total_bytes:
        raise UploadTooLarge(
            f"本次上传合计 {human_bytes(total)}，超过单次上限 {human_bytes(settings.invoice_max_total_bytes)}。"
            "请分批上传")
    return files


def _check_single_file_size(upload: UploadFile, name: str) -> None:
    """单个文件的大小闸 —— 给**不读内容**的文件用。

    2026-10-24 性能审计把上传改成「边读边写」之后，非 PDF 文件**不再被读**
    （读它只是为了知道它不是 PDF，而文件名已经能判了）。于是单份上限那道闸
    得换个地方守：以前是「读的时候顺手发现超了」，现在是「按声明的大小先看一眼」。

    ``UploadFile.size`` 来自 multipart 的 part 头，是客户端声明的大小。
    声明值与实际不符的那部分，由网关那条 ``client_max_body_size``（52 MB）
    与合计闸（50 MB）一起兜着 —— 真正能被读进来的内容始终有上界。
    """
    size = getattr(upload, "size", 0) or 0
    if size > settings.invoice_max_bytes:
        raise UploadTooLarge(
            f"发票 {name} 大小 {human_bytes(size)}，超过单份上限 "
            f"{human_bytes(settings.invoice_max_bytes)}。请拆成多份分别上传")


@router.post("/batches", status_code=201)
def upload_invoice_batch(request: Request, background: BackgroundTasks,
                         files: list[UploadFile] = File(...), book: Book = Depends(get_my_book),
                         db: Session = Depends(get_db),
                         _link: UserBook = Depends(require_book_write), user: SysUser = Depends(get_current_user)):
    try:
        # 容量闸必须在读第一个字节之前；「非 PDF 忽略」交给 service ——
        # 那是唯一一处判定什么该被跳过，接口层不再写第二份规则。
        files = _check_upload_limits(files)
        # **逐个落盘，不在内存里攒**（2026-10-24 性能审计改）。
        #
        # 原来这里是 ``payloads: list[tuple[str, bytes]]`` —— 把**所有**上传
        # 的字节读进内存，累计上限 ``invoice_max_total_bytes`` = 50 MB。
        # 而这些字节**本来就已经在磁盘上了**：FastAPI 的 ``UploadFile.file``
        # 是 ``SpooledTemporaryFile``，超过 1 MB 自动溢写。
        # 读成 ``bytes`` 等于把已经在磁盘上的东西**又抄一份进内存**。
        #
        # 改成边读边写（``storage.stage_temp_stream``）：峰值内存 = 一个 64 KB
        # 的块，与上传大小无关。在 1.6 GB 的生产机上，这是「一次上传 300 个
        # 文件」这件事从「吃掉 50 MB」变成「吃掉 64 KB」的差别。
        staged: list[tuple[str, str]] = []
        skipped: list[str] = []
        try:
            for upload in files:
                name = upload.filename or "发票.pdf"
                if not service.is_pdf(name):
                    # 非 PDF 不读内容（读它只是为了知道它不是 PDF）。
                    # 但**大小闸照样要过** —— 一个 25 MB 的 jpg 以前会被
                    # 单份上限挡下来，现在不读它了，得换个地方挡。
                    _check_single_file_size(upload, name)
                    skipped.append(name)
                    continue
                relative = save_upload_to_temp(
                    upload.file, storage.root(), limit=settings.invoice_max_bytes,
                    label=f"发票 {name}")
                staged.append((name, relative))
        except UploadTooLarge as exc:
            for _, relative in staged:
                storage.delete(relative)
            db.rollback()
            raise HTTPException(413, str(exc)) from exc
        batch = service.stage_batch_from_staged(db, book.id, user, staged, skipped)
        # 响应先返回，合并 + 解析都在本进程的后台任务里跑。前端只轮询批次状态；
        # 耗时的合并 PDF / OCR / 文字提取都不再占着这个请求。
        background.add_task(service.process_batch, batch.id)
        # **解析完顺手把这一批的发票页编码并传进 OSS**：首次打印走 CDN 命中，
        # 不用等每小时 :23 的预热。两个后台任务顺序执行；预编码只读库、自己
        # 开会话，失败只记日志（见 ``app.cdn.warm.preencode_batch``）。
        from app.cdn.warm import preencode_batch
        background.add_task(preencode_batch, batch.id)
    except UploadTooLarge as exc:
        db.rollback()
        raise HTTPException(413, str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
    return {
        **service.batch_summary(batch),
        "sources": [],
        "invoices": [],
    }


@router.get("/search")
def search_invoices(request: Request, book: Book = Depends(get_my_book),
                    db: Session = Depends(get_db),
                    invoice_no: Optional[str] = None, counterparty: Optional[str] = None,
                    item: Optional[str] = None,
                    voucher_no: Optional[str] = None, amount: Optional[Decimal] = None,
                    page: int = Query(1, ge=1, le=2_147_483_647),
                    page_size: int = Query(50, ge=1, le=200)):
    """跨批次检索发票（发票号 / 对方单位 / 项目 / 凭证号 / 含税金额）。

    口径见 :mod:`app.invoice.search` 的模块说明：**号码类条件是子串匹配，
    金额是数值相等**。五个条件之间是「并且」，一个都不填就是列出全部。
    """
    if amount is not None:
        try:
            amount = money(amount)
        except ValueError as exc:
            raise HTTPException(400, "含税金额不是合法数字") from exc
    try:
        begin_repeatable_read(db)
        return search.search_records(
            db, book.id, invoice_no=invoice_no, counterparty=counterparty,
            item=item, voucher_no=voucher_no,
            amount=amount, page=page, page_size=page_size)
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.get("/records/{record_id}/original")
def get_invoice_original(record_id: DbId, request: Request, book: Book = Depends(get_my_book),
                         db: Session = Depends(get_db)):
    """这张发票的**原件**（它在那份批次 PDF 里的那几页，渲染成图片）。

    检索页要能「看到这张票长什么样」—— 光有号码和金额，看不出是不是要找的
    那一张。渲染成图片而不是把 PDF 贴出来：PDF 插件在页面里不参与显示，
    图片则是浏览器直接认得的（见 app/invoice/print_pages.py 的说明）。

    **返回的是图片 URL，不是图片本身**（2026-11-01）：每页给
    ``{"url": …, "width": …, "height": …}``。URL 是**内容寻址**的
    （``/api/print/invoices/{批次}/{页码}.{摘要}.png``），图片流量走浏览器
    与边缘缓存 —— 以前是把几十 KB 的 base64 塞进这个 JSON 响应里。
    """
    try:
        pages = print_pages.original_pages(db, book.id, record_id)
    except (OSError, ValueError, IndexError, pdfium.PdfiumError) as exc:
        log.warning("发票原件渲染失败（记录 %s）：%s", record_id, exc)
        raise HTTPException(404, "发票原件无法读取") from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
    if not pages:
        raise HTTPException(404, "发票原件不存在")
    return {"record_id": record_id, "pages": pages}


@router.post("/records/{record_id}/voucher")
def link_invoice_voucher(record_id: DbId, payload: InvoiceVoucherLinkIn, request: Request,
                         book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                         _link: UserBook = Depends(require_book_write),
                         user: SysUser = Depends(get_current_user)):
    """把一张未入账的发票关联到已存在的凭证（手工录的凭证，不是按发票生成的）。"""
    try:
        return service.link_record_to_voucher(db, book.id, record_id, payload.voucher_id, user)
    except service.LinkTargetNotFound as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.delete("/records/{record_id}/voucher")
def unlink_invoice_voucher(record_id: DbId, request: Request,
                           book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                           _link: UserBook = Depends(require_book_write),
                           user: SysUser = Depends(get_current_user)):
    """取消发票与已有凭证的关联，把它放回「可生成」。"""
    try:
        return service.unlink_record_from_voucher(db, book.id, record_id, user)
    except service.LinkTargetNotFound as exc:
        db.rollback()
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.get("/batches")
def list_invoice_batches(year: Optional[int] = Query(
                         None, ge=ACCOUNTING_YEAR_MIN, le=ACCOUNTING_YEAR_MAX),
                         month: Optional[int] = Query(None, ge=1, le=12),
                         book: Book = Depends(get_my_book), db: Session = Depends(get_db)):
    """批次列表。带 ``year``+``month`` 时只给**该会计期间相关**的那批。

    期间归属按票的**开票日期**（不是上传时间）—— 10 月的票 11 月中才传
    是常事，按上传月算的话 10 月那一屏看不到它，用户会以为没传上来。

    处理历史跟顶栏的会计期间走：不带参数的老调用方（测试、内部）仍拿最近
    100 条全量，行为不变。
    """
    if (year is None) != (month is None):
        # 只给一半就把过滤悄悄丢掉的接口最坑人：调用方以为筛过了。
        raise HTTPException(422, "会计期间要把年和月一起给")
    begin_repeatable_read(db)
    rows = service.list_batches(db, book.id, year=year, month=month)
    # 一次分组查询算完所有批次的「已忽略」张数，别按批次逐个查。
    counts = service.status_counts(db, [row.id for row in rows])
    return [service.batch_summary(row, counts.get(row.id, {})) for row in rows]


@router.get("/unmatched")
def list_unmatched_invoices(year: int = Query(
                            ..., ge=ACCOUNTING_YEAR_MIN,
                            le=ACCOUNTING_YEAR_MAX),
                            month: int = Query(..., ge=1, le=12),
                            book: Book = Depends(get_my_book),
                            db: Session = Depends(get_db)):
    """本会计期间相关的批次里匹配不到科目规则的发票。

    「科目规则」页的「新建科目」按钮与弹窗都读它 —— 按当前规则现算，
    读的是发票的快照与规则表，**一个数都不改**。
    """
    begin_repeatable_read(db)
    return service.unmatched_invoices(db, book.id, year, month)


@router.get("/batches/{batch_id}")
def get_invoice_batch(batch_id: DbId, book: Book = Depends(get_my_book), db: Session = Depends(get_db)):
    begin_repeatable_read(db)
    batch = _batch(book, db, batch_id)
    records = db.scalars(select(InvoiceRecord).where(InvoiceRecord.batch_id == batch.id).order_by(InvoiceRecord.page_index)).all()
    counts = service.status_counts(db, [batch.id]).get(batch.id, {})
    subjects = service.subjects_by_id(db, book.id, records)
    # **``sources`` 也要带上。** 界面上「来源文件」那一列看的就是它，
    # 而那一列只在**多于一个来源文件**时才摆出来 —— 不带的话，批次页
    # 上那一列是空的，点一次「重新计算预览」才看见（预览接口带）。
    return {
        **service.batch_summary(batch, counts),
        "sources": service.batch_sources(db, batch.id),
        # **也要带「可能重复记账」的提示** —— 批次页与预览页是同一张表，
        # 两处口径必须一致（漏一处，用户在历史里点开批次就看不到提示）。
        "invoices": service.serialize_records(db, batch, records, subjects),
    }


@router.get("/batches/{batch_id}/exceptions.xlsx")
def export_invoice_exceptions(batch_id: DbId, request: Request,
                              book: Book = Depends(get_my_book),
                              db: Session = Depends(get_db)):
    """导出这一批**还没入账**的发票明细（未入账、异常、可能重复记账、已忽略）。

    **只读**：导出的就是批次页上那一屏，一行不多一行不少。它不改任何数据，
    所以只读权限就能导（``get_my_book``，VIEWER 也可以）。
    """
    from app.printing.excel import ExportTooLarge

    begin_repeatable_read(db)
    batch = _batch(book, db, batch_id)
    records = db.scalars(select(InvoiceRecord).where(
        InvoiceRecord.batch_id == batch.id).order_by(InvoiceRecord.page_index)).all()
    try:
        rows = export.exception_rows(db, batch, records)
        if not rows:
            raise HTTPException(422, "这一批没有未入账的发票，没有可导出的异常明细")
        data = export.make_workbook(book, batch, rows)
    except HTTPException:
        raise
    except ExportTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
    name = export.export_filename(book.name, batch.filename)
    return Response(content=data, media_type=XLSX_MIME,
                    headers={"Content-Disposition": f"attachment; {_rfc5987(name)}",
                             # **源站自己写死这一条**：这份 xlsx 是按登录用户区分的
                             # 账套数据（发票号、对方单位、金额，还带着账上匹配到的
                             # 凭证号），不能进任何缓存。反代那边也会补一条，但 CDN
                             # 规则漏一条就出事 —— 与 books.py 的期初余额导出同款。
                             "Cache-Control": "no-store"})


@router.post("/batches/{batch_id}/preview")
def preview_invoice_batch(batch_id: DbId, request: Request, payload: InvoicePreviewIn | None = None,
                          book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                          _link: UserBook = Depends(require_book_write)):
    batch = _batch(book, db, batch_id)
    try:
        return service.preview_batch(db, batch, (payload.overrides if payload else {}))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/batches/{batch_id}/records/{record_id}/preview")
def preview_invoice_record(batch_id: DbId, record_id: DbId, request: Request,
                           payload: InvoicePreviewIn | None = None,
                           book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                           _link: UserBook = Depends(require_book_write)):
    """重算**这一张**发票并立刻落库。

    改「入账时间」走这条路：那是用户**已经做好的决定** —— 改完就该按新
    日期生成凭证，不该还要再点一次「重新计算预览」才知道改没改成。

    只重算这一张：别的记录上还没点「重新计算预览」的改动不跟着落库。
    """
    batch = _batch(book, db, batch_id)
    record = db.scalar(
        select(InvoiceRecord).where(InvoiceRecord.id == record_id,
                                     InvoiceRecord.batch_id == batch.id))
    if record is None:
        raise HTTPException(404, "这张发票不在这个批次里")
    try:
        return service.preview_record(db, batch, record,
                                      (payload.overrides if payload else {}))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/batches/{batch_id}/records/{record_id}/ignore")
def set_invoice_record_ignored(batch_id: DbId, record_id: DbId, request: Request,
                               payload: InvoiceIgnoreIn,
                               book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                               _link: UserBook = Depends(require_book_write)):
    """点名忽略（或取消忽略）一张发票，**立刻落库**。

    「忽略这张」是用户已经做好的决定 —— 合并件里的封面页、装订页、重复
    扫描页，一眼就知道不是发票。点完就该看到状态变成「已忽略」，不该
    还要再点一次「重新计算预览」才知道改没改成。

    只重算这一张：别的记录上还没点「重新计算预览」的改动不跟着落库。
    """
    batch = _batch(book, db, batch_id)
    record = db.scalar(
        select(InvoiceRecord).where(InvoiceRecord.id == record_id,
                                     InvoiceRecord.batch_id == batch.id))
    if record is None:
        raise HTTPException(404, "这张发票不在这个批次里")
    try:
        return service.set_record_ignored(db, batch, record, payload.ignored,
                                          payload.overrides)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/batches/{batch_id}/records/{record_id}/reparse")
def reparse_invoice_record(batch_id: DbId, record_id: DbId, request: Request,
                           payload: InvoicePreviewIn | None = None,
                           book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                           _link: UserBook = Depends(require_book_write)):
    """把一张解析失败的发票**重新解析**一次。

    走批次存下来的那份原始 PDF，只重跑那一页。解析器修好之后不用把整个
    批次重传一遍 —— 几百张票重传一次要几分钟，还可能撞上重复上传的拦截。

    覆盖项（人工改过的科目、忽略过的行）跟着一起提交：重新解析不该把用户
    已经做过的人工修正冲掉。
    """
    batch = _batch(book, db, batch_id)
    record = db.scalar(
        select(InvoiceRecord).where(InvoiceRecord.id == record_id,
                                     InvoiceRecord.batch_id == batch.id))
    if record is None:
        raise HTTPException(404, "这张发票不在这个批次里")
    try:
        return service.reparse_record(db, batch, record, (payload.overrides if payload else {}))
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/batches/{batch_id}/commit")
def commit_invoice_batch(batch_id: DbId, request: Request, book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                         _link: UserBook = Depends(require_book_write), user: SysUser = Depends(get_current_user)):
    batch = _batch(book, db, batch_id)
    try:
        return service.commit_batch(db, batch, user)
    except service.BatchConflict as exc:
        # 同一个批次的第二次确认：冲突（409），不是「你的请求不合法」（400）。
        db.rollback()
        raise HTTPException(409, str(exc)) from exc
    except (ValueError, ArithmeticError) as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc


@router.post("/batches/{batch_id}/discard")
def discard_invoice_batch(batch_id: DbId, request: Request, book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                          _link: UserBook = Depends(require_book_write), user: SysUser = Depends(get_current_user)):
    batch = _batch(book, db, batch_id)
    try:
        service.discard_batch(db, batch, user)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(400, str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _db_error(request, exc) from exc
    return {"ok": True}


@router.get("/batches/{batch_id}/file")
def download_invoice_file(batch_id: DbId, book: Book = Depends(get_my_book), db: Session = Depends(get_db)):
    batch = _batch(book, db, batch_id)
    try:
        path = storage.path_for(batch.file_path)
        content = path.read_bytes()
    except (OSError, ValueError) as exc:
        raise HTTPException(404, "发票原件不存在") from exc
    return Response(
        content=content,
        media_type="application/pdf",
        # RFC 5987 写法（P2-05）。原来这里是
        # ``f'inline; filename="{batch.filename}"'``，只把 `"` 去掉。
        #
        # Starlette 发送响应头时按 **latin-1** 编码取值，而发票文件名默认就叫
        # 「发票.pdf」—— 于是 `UnicodeEncodeError`，**下载任何中文名发票都是 500**。
        # 字节还在 data/invoices/batch_N.pdf，原件没丢，但用户拿不回来。
        #
        # 同一个项目里 app/api/vouchers.py::_filename() 早就是正确写法
        # （``filename*=UTF-8''`` + percent-encoding），这里只是没复用。
        #
        # 不写 includeSubDomains 之类的额外属性；`inline` 保留原有的
        # 「浏览器里直接看」行为，下载另由前端决定。
        headers={"Content-Disposition": f"inline; {_rfc5987(batch.filename)}"},
    )


def _rfc5987(name: str) -> str:
    """把文件名编码进 Content-Disposition 的 ``filename*=UTF-8''`` 形式。

    与 vouchers.py::_filename 是同一个函数、同一套理由：latin-1 编不动的
    字符必须 percent-encoding 后走扩展参数，不能塞进裸的 filename=。
    """
    import urllib.parse

    # 控制字符（尤其 CR/LF）一律剔除 —— h11 在写出响应头时会因为头值里的
    # 换行报错，而文件名来自上传方，是不可信输入。
    safe = "".join(ch for ch in (name or "") if ch.isprintable())
    return "filename*=UTF-8''" + urllib.parse.quote(safe)
