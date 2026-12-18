"""税务申报比对的服务层：入库、取数、比对、导出。

**解析与比对是纯函数，这里只管三件事**：文件落盘、数据库读写、
把两边的结果拼成页面要的形状。
"""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.hooks import rollback_cleanup
from app.models import Book, TaxDeclaration
from app.taxdecl import forms as F
from app.taxdecl import settings as S
from app.taxdecl import storage
from app.taxdecl.compare import DiffRow, Filing, compare
from app.taxdecl.fields import object_of, text_list_of
from app.taxdecl.parser import FiledValue, parse_declaration

__all__ = ["serialize", "list_declarations", "ingest", "remove", "build_filings",
           "compare_book", "diff_rows", "export_xlsx", "account_settings",
           "save_account_settings"]


def _money(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _decimal(raw) -> Decimal | None:
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None


def quarter_of(day: date | None) -> int | None:
    return None if day is None else (day.month - 1) // 3 + 1


# --------------------------------------------------------------------------
# 存取
# --------------------------------------------------------------------------

def serialize(row: TaxDeclaration) -> dict:
    return {
        "id": row.id,
        "book_id": row.book_id,
        "form": row.form,
        "form_name": F.FORM_NAMES.get(row.form, row.form),
        "supported": row.form in F.SUPPORTED_FORMS,
        "year": row.year,
        "quarter": row.quarter,
        "period_start": row.period_start.isoformat() if row.period_start else None,
        "period_end": row.period_end.isoformat() if row.period_end else None,
        "filename": row.filename,
        "taxpayer": row.taxpayer,
        "tax_no": row.tax_no,
        "warnings": text_list_of(row.warnings),
        "uploaded_at": row.created_at.isoformat() if row.created_at else None,
    }


def list_declarations(db: Session, book_id: int) -> list[dict]:
    rows = db.scalars(
        select(TaxDeclaration)
        .where(TaxDeclaration.book_id == book_id)
        .order_by(TaxDeclaration.year.desc(), TaxDeclaration.quarter.desc().nulls_last(),
                  TaxDeclaration.form, TaxDeclaration.id.desc())
    ).all()
    return [serialize(row) for row in rows]


def _lock_file(db: Session, book_id: int, sha256: str) -> None:
    """按账套 + 内容摘要串行化同一个原件的写引用与删盘。"""
    digest = hashlib.blake2b(
        f"taxdecl-file:{book_id}:{sha256}".encode("ascii"),
        digest_size=8,
    ).digest()
    key = int.from_bytes(digest, "big", signed=True)
    db.execute(select(func.pg_advisory_xact_lock(key)))


def _store(db: Session, book: Book, user, filename: str, data: bytes) -> list[dict]:
    """一份 PDF 解析出来的每张可比对的表落一行。"""
    sha = hashlib.sha256(data).hexdigest()
    # 内容寻址的原件可以被同一账套的多条申报记录共用。上传从“查重”到“落行
    # 并提交”必须与删除的二次引用检查串行，否则删除看到无引用后，正在上传
    # 的事务还能提交一条指向同一路径的新行，随后旧请求把文件删掉。
    _lock_file(db, book.id, sha)
    existing = db.scalars(select(TaxDeclaration).where(
        TaxDeclaration.book_id == book.id, TaxDeclaration.sha256 == sha)).all()
    if existing and {row.form for row in existing}:
        # 同一份文件重传：返回已有的那几行，不再解析一次。
        return [serialize(row) for row in existing]

    relative = storage.save_bytes(book.id, sha, data)
    rollback_cleanup(db, lambda path=relative: storage.remove(path))
    try:
        parsed = parse_declaration(str(storage.path_for(relative)), filename)
    except Exception as exc:  # 坏 PDF、加密 PDF、扫描件
        storage.remove(relative)
        db.rollback()
        raise HTTPException(400, f"「{filename}」解析失败：{exc}") from exc

    supported = [f for f in parsed.forms if f.form in F.SUPPORTED_FORMS]
    if not supported:
        storage.remove(relative)
        db.rollback()
        raise HTTPException(400, f"「{filename}」里没有可参与比对的申报表")

    created: list[TaxDeclaration] = []
    for form in supported:
        # 属期认不出来仍然入库（存档是这次上传的本意），但标成年 0 并说明，
        # 比对时跳过它 —— 塞进某一年比「没比对」更危险。
        year = 0
        quarter = None
        if form.period_end is not None:
            year = form.period_end.year
            if form.form != F.CIT_ANNUAL:
                quarter = quarter_of(form.period_end)
        warnings = list(form.warnings)
        if year == 0:
            warnings.append("没认出税款所属期，这份表不参与比对")
        row = TaxDeclaration(
            book_id=book.id,
            form=form.form,
            year=year,
            quarter=quarter,
            period_start=form.period_start,
            period_end=form.period_end,
            filename=filename,
            stored_name=relative,
            sha256=sha,
            taxpayer=parsed.taxpayer,
            tax_no=parsed.tax_no,
            payload={
                code: {"name": item.name, "current": _money(item.current),
                       "ytd": _money(item.ytd), "annual": _money(item.annual)}
                for code, item in form.values.items()
            },
            warnings=warnings,
            uploaded_by=getattr(user, "id", None),
        )
        db.add(row)
        created.append(row)

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise
    return [serialize(row) for row in created]


def ingest(db: Session, book: Book, user, filename: str, data: bytes) -> list[dict]:
    return _store(db, book, user, filename, data)


def remove(db: Session, book_id: int, declaration_id: int) -> None:
    row = db.scalar(select(TaxDeclaration).where(
        TaxDeclaration.id == declaration_id,
        TaxDeclaration.book_id == book_id,
    ))
    if row is None or row.book_id != book_id:
        raise HTTPException(404, "这份申报表不存在")
    sha256 = row.sha256
    stored_name = row.stored_name
    _lock_file(db, book_id, sha256)
    db.execute(sql_delete(TaxDeclaration).where(
        TaxDeclaration.id == declaration_id,
        TaxDeclaration.book_id == book_id,
    ))
    db.commit()

    # 提交会释放账套行锁，因此引用判断必须在新的锁事务里重做。上传拿到这把
    # 锁后即使插入了同内容的新行，这里也会看见；若这里先拿锁，则它会在原件
    # 删完、再提交之后才保存文件。两种顺序都不会留下指向空路径的记录。
    _lock_file(db, book_id, sha256)
    still = db.scalar(select(TaxDeclaration.id).where(
        TaxDeclaration.book_id == book_id, TaxDeclaration.stored_name == stored_name))
    if still is None:
        storage.remove(stored_name)
    db.commit()


# --------------------------------------------------------------------------
# 比对
# --------------------------------------------------------------------------

def build_filings(db: Session, book_id: int) -> list[Filing]:
    """每个 (表型, 年, 季) 只取**最近入库**的那一份。"""
    rows = db.scalars(
        select(TaxDeclaration)
        .where(TaxDeclaration.book_id == book_id, TaxDeclaration.year > 0)
        .order_by(TaxDeclaration.id)
    ).all()
    latest: dict[tuple, TaxDeclaration] = {}
    for row in rows:
        latest[(row.form, row.year, row.quarter)] = row  # id 升序，后写覆盖
    out: list[Filing] = []
    for row in latest.values():
        values: dict[str, FiledValue] = {}
        for code, item in object_of(row.payload).items():
            if not isinstance(code, str) or not code or not isinstance(item, dict):
                continue
            name = item.get("name")
            values[code] = FiledValue(
                code=code,
                name=name if isinstance(name, str) and name else code,
                current=_decimal(item.get("current")),
                ytd=_decimal(item.get("ytd")),
                annual=_decimal(item.get("annual")),
            )
        out.append(Filing(form=row.form, filename=row.filename, year=row.year,
                          quarter=row.quarter, values=values,
                          warnings=tuple(text_list_of(row.warnings))))
    return out


def compare_book(db: Session, book: Book) -> dict:
    result = diff_rows(db, book)
    return {
        "book_id": result.book_id,
        "book_name": result.book_name,
        "diff_count": result.diff_count,
        "notices": result.notices,
        "rows": [
            {"group": r.group, "period": r.period, "year": r.year, "quarter": r.quarter,
             "item": r.item, "left_label": r.left_label, "left": _money(r.left),
             "right_label": r.right_label, "right": _money(r.right),
             "diff": _money(r.diff), "is_diff": r.is_diff, "note": r.note}
            for r in result.rows
        ],
    }


def diff_rows(db: Session, book: Book):
    from app.taxdecl.compare import CompareResult

    return compare(db, book, build_filings(db, book.id))  # type: CompareResult


# --------------------------------------------------------------------------
# 科目设置
# --------------------------------------------------------------------------

def account_settings(db: Session, book: Book, year: int | None = None) -> dict:
    """科目设置：每一项当前生效的科目、来源、以及默认是什么。

    **年度不传时取「账套当前在记的那一年」** —— 系统的会计年度是账套的
    属性，不是服务器今年（同一口径见 accounting.years.resolve_year）。
    """
    from app.accounting.years import resolve_year

    resolved = resolve_year(db, book, year)
    items = S.load(db, book.id, resolved)
    return {
        "year": resolved,
        "years": S.known_years(db, book.id),
        "generic_year": S.GENERIC_YEAR,
        "items": items,
    }


def save_account_settings(db: Session, book: Book, year: int,
                          items: dict[str, list[str]]) -> dict:
    """改科目设置并回一份新的（页面上接着显示的就是这份）。"""
    S.save(db, book.id, int(year), items)
    db.commit()
    return account_settings(db, book, int(year))


# --------------------------------------------------------------------------
# 导出
# --------------------------------------------------------------------------
#: 导出表的列。左右两侧各占「项目名 + 金额」两列 —— 不同分组的左右语义不同
#: （账 vs 申报、申报表 A vs 申报表 B），所以列头只能写「左边 / 右边」。
_COLUMNS = ("期间", "分组", "比对项", "左边项目", "左边金额",
            "右边项目", "右边金额", "差额", "说明")


def export_xlsx(rows: list[DiffRow], book_name: str,
                unposted: int = 0) -> bytes:
    from io import BytesIO

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    from app.printing.excel import _text as excel_text

    def text(value) -> str:
        return excel_text("" if value is None else value)

    wb = Workbook()
    ws = wb.active
    ws.title = "税务申报差异"
    ws.append(list(_COLUMNS))
    for cell in ws[1]:
        cell.font = Font(bold=True)

    for row in rows:
        ws.append([text(row.period), text(row.group), text(row.item),
                   text(row.left_label), row.left,
                   text(row.right_label), row.right, row.diff, text(row.note)])
    for line in ws.iter_rows(min_row=2):
        for cell in line:
            cell.alignment = Alignment(vertical="center")
            if isinstance(cell.value, Decimal):
                cell.number_format = "#,##0.00"
    for column, width in zip("ABCDEFGHI", (18, 14, 40, 20, 16, 20, 16, 16, 40)):
        ws.column_dimensions[column].width = width
    ws.freeze_panes = "A2"

    ws.append([])
    ws.append([text(f"账套：{book_name}")])
    # 口径写在底稿里：这张表是要拿出去传给人看的，得让人知道账面数
    # 含未记账凭证、不含结转损益凭证。
    ws.append([text(f"账面口径：含未记账凭证 {unposted} 张，不含结转损益凭证")])
    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
