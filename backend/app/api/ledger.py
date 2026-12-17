"""账簿：总账、明细账、科目余额表、试算平衡。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounting import vouchers as svc
from app.api.schemas import DbId
from app.ledger import queries
from app.core.db import begin_repeatable_read, get_db
from app.core.deps import get_my_book
from app.core.money import money_str
from app.core.version_cache import book_version_stamp, cached_response
from app.models import Book, Period, Voucher
from app.models.book import book_first_ord

router = APIRouter(prefix="/api/books/{book_id}/ledger", tags=["账簿"])


def _money(value):
    """账簿接口的金额出口：两位小数字符串，与凭证列表同一口径。

    直接返回 Decimal 会被 FastAPI 的 decimal_encoder 转成 float，
    18 位整数在那一步就已经不是原来那个数了（屏幕与导出的数对不上）。
    这里在**接口边界**统一成文本，`queries` 里仍保留 Decimal 供打印、
    Excel 与 MCP 继续计算 —— 那些通道各有自己的金额口径，不能被这里改掉。
    """
    return None if value is None else money_str(value)


def _money_row(row: dict, fields: tuple[str, ...]) -> dict:
    """把一行的指定金额字段换成两位小数字符串（其余字段原样）。"""
    return {**row, **{f: _money(row.get(f)) for f in fields}}


#: 余额表每行/试算合计里的金额字段。
_BALANCE_AMOUNT_FIELDS = ("opening", "period_debit", "period_credit",
                          "ytd_debit", "ytd_credit", "closing")
_CHECK_AMOUNT_FIELDS = (
    "total_debit", "total_credit", "total_ytd_debit", "total_ytd_credit",
    "total_opening_debit", "total_opening_credit",
    "total_closing_debit", "total_closing_credit",
)
#: 总账与明细账行里的金额字段。
_LEDGER_AMOUNT_FIELDS = ("debit", "credit", "balance")


def _period(db: Session, book_id: int, period_id: int | None) -> Period:
    stmt = select(Period).where(Period.book_id == book_id)
    if period_id:
        p = db.scalar(stmt.where(Period.id == period_id))
    else:
        p = db.scalar(stmt.order_by(Period.ord.desc()).limit(1))
    if p is None:
        raise HTTPException(404, "会计期间不存在")
    return p


@router.get("/balance")
def balance(book_id: int, period_id: Optional[DbId] = None,
            from_period_id: Optional[DbId] = None,
            book: Book = Depends(get_my_book),
            db: Session = Depends(get_db), include_unposted: bool = Query(True),
            request: Request = None):
    """科目余额表。带 ``from_period_id`` 就是查**一段连续区间**（止期仍是 period_id）。"""
    begin_repeatable_read(db)
    period = _period(db, book.id, period_id)
    from_period = None
    if from_period_id:
        from_period = db.get(Period, from_period_id)
        if from_period is None or from_period.book_id != book.id:
            raise HTTPException(404, "起始期间不存在")
        if from_period.ord > period.ord:
            raise HTTPException(400, "起始期间不能晚于结束期间")

    first_ord = book_first_ord(book)
    stamp = book_version_stamp(db, book.id, from_ord=first_ord, to_ord=period.ord)
    key = (book.id, period.id, from_period.id if from_period else None, include_unposted, stamp)

    def _produce():
        subjects = queries.subjects_for_range(db, book.id, from_period, period)
        rows, check = queries.balance_sheet_of_accounts(
            db, book.id, subjects, period, include_unposted, from_period=from_period)
        rows_out = [_money_row(r, _BALANCE_AMOUNT_FIELDS) for r in rows]
        check_out = {**check, **{k: _money(check[k]) for k in _CHECK_AMOUNT_FIELDS}}
        is_range = from_period is not None and from_period.id != period.id
        return {
            "period": period.code, "period_id": period.id,
            "from_period": from_period.code if is_range else None,
            "from_period_id": from_period.id if is_range else None,
            "range": is_range,
            "rows": rows_out, "check": check_out, "include_unposted": include_unposted,
        }

    return cached_response(
        "api_ledger_balance",
        key,
        _produce,
        request=request,
        verify_key=lambda: (
            book.id, period.id, from_period.id if from_period else None, include_unposted,
            book_version_stamp(db, book.id, from_ord=first_ord, to_ord=period.ord),
        ),
    )


@router.get("/general")
def general(book_id: int, period_id: Optional[DbId] = None,
            from_period_id: Optional[DbId] = None,
            subject_id: Optional[DbId] = None,
            book: Book = Depends(get_my_book), db: Session = Depends(get_db),
            include_unposted: bool = Query(True), leaf_only: bool = Query(False),
            request: Request = None):
    """总账（用友式）：**选一个一级科目**，看它在这段区间里的月度台账。"""
    begin_repeatable_read(db)
    to_period = _period(db, book.id, period_id)
    if from_period_id:
        from_period = db.get(Period, from_period_id)
        if from_period is None or from_period.book_id != book.id:
            raise HTTPException(404, "起始期间不存在")
    else:
        from_period = to_period

    subjects = queries.general_ledger_subjects(db, book.id, to_period.year)
    if not subjects:
        return {
            "from_period": from_period.code, "to_period": to_period.code,
            "from_period_id": from_period.id, "to_period_id": to_period.id,
            "subjects": [], "subject": None, "rows": [],
            "include_unposted": include_unposted,
        }

    chosen = subjects[0]
    if subject_id:
        picked = next((s for s in subjects if s.id == subject_id), None)
        if picked is None:
            raise HTTPException(404, "科目不存在或不是一级科目")
        chosen = picked

    if from_period.ord > to_period.ord:
        raise HTTPException(400, "起始期间不能晚于结束期间")

    first_ord = book_first_ord(book)
    stamp = book_version_stamp(db, book.id, from_ord=first_ord, to_ord=to_period.ord)
    key = (book.id, chosen.id, from_period.id, to_period.id, include_unposted, stamp)

    def _produce():
        payload = queries.general_ledger(
            db, book.id, chosen, from_period, to_period, include_unposted)
        return {
            "from_period": payload["from_period"],
            "to_period": payload["to_period"],
            "from_period_id": from_period.id,
            "to_period_id": to_period.id,
            "subjects": [{"id": s.id, "code": s.code, "name": s.name} for s in subjects],
            "subject": payload["subject"],
            "rows": [_money_row(r, _LEDGER_AMOUNT_FIELDS) for r in payload["rows"]],
            "include_unposted": include_unposted,
        }

    return cached_response(
        "api_ledger_general",
        key,
        _produce,
        request=request,
        verify_key=lambda: (
            book.id, chosen.id, from_period.id, to_period.id, include_unposted,
            book_version_stamp(db, book.id, from_ord=first_ord, to_ord=to_period.ord),
        ),
    )


@router.get("/detail")
def detail(book_id: int, subject_id: DbId, period_id: Optional[DbId] = None,
           from_period_id: Optional[DbId] = None, book: Book = Depends(get_my_book),
           db: Session = Depends(get_db), include_unposted: bool = Query(True),
           from_subject_id: Optional[DbId] = None, to_subject_id: Optional[DbId] = None,
           request: Request = None):
    """明细账。倒置区间由 ``queries.detail_ledger`` 自己挡（400，同一条消息）。"""
    begin_repeatable_read(db)
    to_period = _period(db, book.id, period_id)
    if from_period_id:
        from_period = db.get(Period, from_period_id)
        if from_period is None or from_period.book_id != book.id:
            raise HTTPException(404, "起始期间不存在")
    else:
        from_period = to_period
    if from_period.ord > to_period.ord:
        raise HTTPException(400, "起始期间不能晚于结束期间")

    first_ord = book_first_ord(book)
    stamp = book_version_stamp(db, book.id, from_ord=first_ord, to_ord=to_period.ord)
    key = (
        book.id, subject_id, from_period.id, to_period.id,
        include_unposted, from_subject_id, to_subject_id, stamp,
    )

    def _produce():
        payload = queries.detail_ledger(
            db, book.id, subject_id, from_period, to_period, include_unposted,
            from_subject_id=from_subject_id, to_subject_id=to_subject_id,
        )
        return {**payload,
                "rows": [_money_row(r, _LEDGER_AMOUNT_FIELDS)
                         for r in payload.get("rows", [])]}

    return cached_response(
        "api_ledger_detail",
        key,
        _produce,
        request=request,
        verify_key=lambda: (
            book.id, subject_id, from_period.id, to_period.id,
            include_unposted, from_subject_id, to_subject_id,
            book_version_stamp(db, book.id, from_ord=first_ord, to_ord=to_period.ord),
        ),
    )


def _voucher_seq(db: Session, book_id: int, period_id: int, voucher_id: int) -> Optional[int]:
    """一张凭证的**号段数字** —— 它在期间里的位置靠这个定。

    数字不在 Python 里抠：抠数字的判据只有一处（``svc.no_seq``），
    Python 再写一份早晚会跟它分道扬镳（库里真有 "wochakan" 这种号）。

    **跨账套的凭证 id 一律当没传**（返回 None）：宁可少算一张，
    也不能把别家账的数字端回来。**不是本期的那张也一样当没传** ——
    位置是「本期里的第几张」，跨期比不了。
    """
    row = db.execute(
        select(svc.no_seq().label("seq"))
        .select_from(Voucher)
        .where(Voucher.id == voucher_id,
               Voucher.book_id == book_id,
               Voucher.period_id == period_id)
    ).first()
    return row.seq if row is not None else None


@router.get("/voucher-balances")
def voucher_balances(book_id: int, period_id: Optional[DbId] = None,
                     voucher_id: Optional[DbId] = Query(None),
                     insert_after: Optional[DbId] = Query(None),
                     insert_position: str = Query("before"),
                     book: Book = Depends(get_my_book), db: Session = Depends(get_db),
                     request: Request = None):
    """凭证录入页每行科目格左下角那个数字。"""
    begin_repeatable_read(db)
    period = _period(db, book.id, period_id)
    position = None
    if voucher_id:
        seq = _voucher_seq(db, book.id, period.id, voucher_id)
        if seq is not None:
            position = (seq, voucher_id)
    elif insert_after:
        seq = _voucher_seq(db, book.id, period.id, insert_after)
        if seq is not None:
            position = (seq + 1 if insert_position == "after" else seq, 0)

    first_ord = book_first_ord(book)
    stamp = book_version_stamp(db, book.id, from_ord=first_ord, to_ord=period.ord)
    key = (book.id, period.id, position, stamp)

    def _produce():
        balances = queries.voucher_subject_balances(db, book.id, period, position=position)
        return {"period_id": period.id, "period": period.code,
                "balances": {str(k): v for k, v in balances.items()}}

    return cached_response(
        "api_voucher_balances",
        key,
        _produce,
        request=request,
        verify_key=lambda: (
            book.id, period.id, position,
            book_version_stamp(db, book.id, from_ord=first_ord, to_ord=period.ord),
        ),
    )


# 原来的 `GET /ledger/voucher-no-preview`（只回一个 `next` 号码）撤了：
# 前端一处都没接它，而新开凭证真正需要的是「号码 + 期间最后一张的日期」两个值，
# 那已经在 `GET /books/{id}/vouchers/next` 里了 —— 留在 ledger 底下也放错了地方。
