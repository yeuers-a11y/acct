"""税务申报比对的 HTTP 接口。

**账套来自顶栏**：每个请求都带 ``book_id``（与其它扩展功能一致），
判据是这本账的读写权限 —— 申报表是这本账的底稿，跟着账套走。
"""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.accounting.capabilities import upload_read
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


class DirectoryIn(BaseModel):
    path: str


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


@router.post("/import-directory")
def import_directory(data: DirectoryIn, book: Book = Depends(get_my_book),
                     db: Session = Depends(get_db),
                     user: SysUser = Depends(get_current_user),
                     _write=Depends(require_book_write)) -> dict:
    """把服务器上一个目录下的 PDF 全部入库。

    目录必须在 ``tax_import_roots`` 允许的范围里（见
    :func:`app.taxdecl.storage.resolve_import_dir`）。
    """
    return service.ingest_directory(db, book, user, data.path)


@router.delete("/declarations/{declaration_id}")
def remove(declaration_id: int, book: Book = Depends(get_my_book),
           db: Session = Depends(get_db),
           _write=Depends(require_book_write)) -> dict:
    service.remove(db, book.id, declaration_id)
    return {"deleted": 1}


@router.get("/compare")
def compare(book: Book = Depends(get_my_book), db: Session = Depends(get_db)) -> dict:
    return service.compare_book(db, book)


@router.get("/export")
def export(book: Book = Depends(get_my_book), db: Session = Depends(get_db),
           only_diff: bool = Query(False)) -> Response:
    result = service.diff_rows(db, book)
    rows = [row for row in result.rows if row.is_diff] if only_diff else result.rows
    name = f"税务申报差异_{book.name}.xlsx"
    return Response(
        content=service.export_xlsx(rows, book.name),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"},
    )
