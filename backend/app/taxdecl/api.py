"""税务申报比对的 HTTP 接口。

**账套来自顶栏**：每个请求都带 ``book_id``（与其它扩展功能一致），
判据是这本账的读写权限 —— 申报表是这本账的底稿，跟着账套走。
"""
from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import (APIRouter, Depends, File, HTTPException, Query, Response,
                     UploadFile)
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.accounting.capabilities import upload_read
from app.api.schemas import DbId, DbInt
from app.core.db import get_db
from app.core.deps import get_current_user, get_my_book, require_book_write
from app.core.uploads import UploadTooLarge
from app.models import Book, SysUser
from app.taxdecl import service

__all__ = ["router"]

router = APIRouter(prefix="/api/taxdecl", tags=["税务申报比对"])

#: 单份申报表的上限。申报表是 PDF，最大的年报也就几百 KB；20MB 足够，
#: 又不会被一个超大文件把 worker 的内存拖穿。
_MAX_BYTES = 20 * 1024 * 1024


class AccountSettingsIn(BaseModel):
    """科目设置：``items`` 的每一项是**该项的全部科目**（空 = 用默认）。"""

    items: dict[str, list[str]] = Field(default_factory=dict)


@router.get("/declarations")
def list_declarations(book: Book = Depends(get_my_book),
                      db: Session = Depends(get_db)) -> dict:
    return {"items": service.list_declarations(db, book.id)}


@router.post("/declarations")
def upload(book: Book = Depends(get_my_book), db: Session = Depends(get_db),
           user: SysUser = Depends(get_current_user),
           _write=Depends(require_book_write),
           file: UploadFile = File(...)) -> dict:
    """上传一份申报表 PDF。同一份文件重传不会入库两次。"""
    try:
        payload = upload_read(db, user, file, limit=_MAX_BYTES)
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    return {"items": service.ingest(db, book, user, payload["filename"],
                                    payload["content"])}


@router.delete("/declarations/{declaration_id}")
def remove(declaration_id: DbId, book: Book = Depends(get_my_book),
           db: Session = Depends(get_db),
           _write=Depends(require_book_write)) -> dict:
    service.remove(db, book.id, declaration_id)
    return {"deleted": 1}


@router.get("/compare")
def compare(book: Book = Depends(get_my_book), db: Session = Depends(get_db)) -> dict:
    return service.compare_book(db, book)


@router.get("/settings")
def get_settings(book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                 year: DbInt | None = Query(
                     None, description="会计年度；不传取账套当前在记的那一年")) -> dict:
    """科目设置：哪一项比对该看哪个科目。

    **年度是必答的一半。** 科目表每个会计年度各有一份，编码也可能一年一换。
    不传年度就取「当前在记的那一年」—— 与其它页面的「本年」同一个口径
    （账套当前在记的年度，不是服务器今年）。
    """
    return service.account_settings(db, book, year)


@router.put("/settings")
def put_settings(payload: AccountSettingsIn,
                 year: Annotated[DbInt, Query(description="会计年度；0 = 所有年度通用")],
                 book: Book = Depends(get_my_book),
                 db: Session = Depends(get_db),
                 _write=Depends(require_book_write)) -> dict:
    """改科目设置（覆盖式：给了哪几项就改哪几项）。

    设置会改变账面数怎么算 —— 只读账套不许改（与其它写口径同一条规矩）。
    """
    try:
        return service.save_account_settings(db, book, year, payload.items)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/export")
def export(book: Book = Depends(get_my_book), db: Session = Depends(get_db),
           only_diff: bool = Query(False)) -> Response:
    result = service.diff_rows(db, book)
    # 「只看需核对」= 有差额 **或** 有一侧没读到数。缺数的 is_diff 是 False，
    # 只按 is_diff 过滤会把「没读到」静默导出成「对上了」。
    rows = ([row for row in result.rows if row.is_diff or row.is_gap]
            if only_diff else result.rows)
    label = "需核对" if only_diff else "比对"
    name = f"税务申报{label}_{book.name}.xlsx"
    return Response(
        content=service.export_xlsx(rows, book.name,
                                     unposted=result.unposted_vouchers),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )
