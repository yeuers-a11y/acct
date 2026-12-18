"""宿主的账务能力 —— **从前的插件 SDK 壳里搬出来的真身**。

**这些函数从前住在** ``app/plugins/public_api.py`` 的 ``context_for`` 里，
作为一层「窄 SDK」暴露给插件：插件拿不到宿主的业务表，只能通过这十几个
函数去读。2026-11-22 起插件平台废弃，共享卡内化进宿主 —— 这些能力本来就是
**宿主自己的业务**（明细账怎么滚余额、分录初筛用哪把尺子、对账单怎么解析），
今天只是套了一层 SDK 壳。壳拆了，真身留在这儿。

**每个函数都收 ``(db, user)``**：会话与调用者由调用方给，不再由 SDK 自己
``SessionLocal()`` 一把 —— 插件面那套「每次能力调用各开一次会话」是插件
时代的产物（一次工作台要借还 96 次会话，见
``docs/共享卡内化与插件平台取舍_20261122.md`` 3.1），宿主自己用的时候没有
理由再付这笔钱。

**权限判据一条不少**：账套授权、角色、期初快照、期间范围，仍由宿主自己判。
搬进来的是「能力」，不是「绕过能力」的路。
"""
from __future__ import annotations

import threading
import weakref
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import or_, select

from app.bankstatement.fields import object_of, text_list_of
from app.core.deps import WRITE_ROLES, get_my_book, require_write
from app.models.book import Book

__all__ = [
    "user_read", "book_read", "book_list", "book_write",
    "upload_read", "ledger_read", "detail_ledger_read", "period_list",
    "statement_parse", "statement_read", "statement_delete",
    "statement_delete_path",
    "subject_read", "subject_read_codes", "entry_match", "export_xlsx",
    "iso_day", "window_days",
]


# --------------------------------------------------------------------------
# 取一本账：只查授权
# --------------------------------------------------------------------------

def _book(db, user, book_id: int) -> Book:
    """取一本账 —— **只查账套授权**。

    **归档不拦**：归档是**界面上的隐藏**，不是数据边界（领导明确要求：
    归档账套在数据侧与普通账套一模一样）。共享卡横跨好几本账，其中一本
    被收起来了，不该让整张卡整个打不开。

    **授权一点没放松**：没有 ``UserBook`` 授权照样 403。

    **同一次请求内只查一次。** 共享卡工作台对每个成员账套会连着调
    ``period_list`` / ``subject_read`` / ``detail_ledger_read`` 三个能力，而
    这三个各自都要先过这道授权 —— 同一个账套的「授权 + 账套行」于是被读
    3~4 遍（实测一张 2 账套的卡 ``get_shared_card_voucher_links`` 要发 45 条
    SQL，其中 12 条是这道重复的授权查询）。

    授权与账套行在**同一个事务快照**里不可能变，所以按会话缓存是安全的，
    而且**不引入任何「读到旧值」的窗口** —— 缓存的作用域是会话而不是时间。
    跨请求一律重查：撤授权、停用、改角色必须立刻生效。
    """
    key = (id(db), int(user.id), int(book_id))
    hit = _BOOK_CACHE.get(key)
    if hit is not None and hit[0]() is db:
        return hit[1]
    book = get_my_book(book_id, db, user)
    _remember_book(db, key, book)
    return book


def _books(db, user, book_ids) -> dict[int, Book]:
    """一次查询预载多本账的授权，并复用 :func:`_book` 的会话缓存。

    只返回存在且已授权的账套；调用方需要逐账套错误详情时，仍可随后调用
    :func:`_book`，命中缓存的账套不会再次查询。
    """
    from app.models.system import UserBook

    ids = sorted({int(book_id) for book_id in book_ids})
    found: dict[int, Book] = {}
    missing: list[int] = []
    for book_id in ids:
        key = (id(db), int(user.id), book_id)
        hit = _BOOK_CACHE.get(key)
        if hit is not None and hit[0]() is db:
            found[book_id] = hit[1]
        else:
            missing.append(book_id)
    if missing:
        rows = db.scalars(
            select(Book)
            .join(UserBook, UserBook.book_id == Book.id)
            .where(UserBook.user_id == user.id, Book.id.in_(missing))
        ).all()
        for book in rows:
            book_id = int(book.id)
            found[book_id] = book
            _remember_book(
                db, (id(db), int(user.id), book_id), book)
    return found


#: **单次请求内**的「授权 + 账套行」缓存。键里的 ``id(db)`` 配上值里会话的
#: **弱引用**。
#:
#: **为什么是弱引用而不是会话本身。** 值里存会话本身会**持有强引用**，于是
#: 那个会话永远不会被 GC：调用方用完就关，可缓存把它攥在手里不放，
#: ``_session_alive`` 于是恒为真、清理逻辑一次都不生效 —— 实测连着调 120 次，
#: 这个字典从 0 条涨到 120 条，**一个都没清掉**。换成弱引用之后会话一关就被
#: 回收，条目随之失效，清理才真的起作用。
#:
#: **弱引用为什么仍能防 ``id()`` 复用。** 弱引用活着 ⟺ 对象活着 ⟺ 那个 ``id()``
#: 还是它的；弱引用死了（``ref() is None``）就说明对象已回收、那个 ``id()``
#: 可能被别的对象复用 —— 此时这条缓存本来就该作废。
_BOOK_CACHE: dict[tuple[int, int, int], tuple["weakref.ref[Any]", Book]] = {}
_BOOK_CACHE_LOCK = threading.Lock()
_WRITE_LINK_CACHE: dict[tuple[int, int, int], tuple["weakref.ref[Any]", Any]] = {}
_WRITE_LINK_CACHE_LOCK = threading.Lock()


def _remember_book(db, key, book: Book) -> None:
    """记一份，同时把已经关闭的会话留下的旧条目清掉。"""
    with _BOOK_CACHE_LOCK:
        _BOOK_CACHE[key] = (weakref.ref(db), book)
        if len(_BOOK_CACHE) > 64:
            for stale in [k for k, (ref, _b) in _BOOK_CACHE.items()
                          if ref() is None]:
                _BOOK_CACHE.pop(stale, None)
        # 失效条目一条都清不掉（会话还活着）也不能让它无限涨：硬上限兜底。
        if len(_BOOK_CACHE) > 512:
            for stale in list(_BOOK_CACHE)[:len(_BOOK_CACHE) - 256]:
                _BOOK_CACHE.pop(stale, None)


def _write_link(db, user, book_id: int):
    """同会话复用成功查到的授权行；角色结论仍由 ``require_write`` 现算。"""
    from app.models.system import UserBook

    key = (id(db), int(user.id), int(book_id))
    with _WRITE_LINK_CACHE_LOCK:
        hit = _WRITE_LINK_CACHE.get(key)
        if hit is not None and hit[0]() is db:
            return hit[1]
    link = db.scalar(select(UserBook).where(
        UserBook.user_id == user.id, UserBook.book_id == book_id))
    if link is None:
        raise HTTPException(403, "没有该账套的访问权限")
    with _WRITE_LINK_CACHE_LOCK:
        _WRITE_LINK_CACHE[key] = (weakref.ref(db), link)
        if len(_WRITE_LINK_CACHE) > 512:
            for stale in [k for k, (ref, _link) in _WRITE_LINK_CACHE.items()
                          if ref() is None]:
                _WRITE_LINK_CACHE.pop(stale, None)
        if len(_WRITE_LINK_CACHE) > 512:
            for stale in list(_WRITE_LINK_CACHE)[:len(_WRITE_LINK_CACHE) - 256]:
                _WRITE_LINK_CACHE.pop(stale, None)
    return link


def _book_write(db, user, book_id: int):
    """取一本账并校验写权限。"""
    link = _write_link(db, user, book_id)
    require_write(None, user, link)  # type: ignore[arg-type]
    return link


# --------------------------------------------------------------------------
# 参数校验（从插件 SDK 搬过来，语义一字未改）
# --------------------------------------------------------------------------

def iso_day(value: Any, what: str) -> date:
    """把一个日期参数解析成 ``date``（只认 ISO 的 ``YYYY-MM-DD``）。

    **为什么自己解析而不是用 ``date.fromisoformat`` 就完事**：调用方给的是
    字符串，给错了要**说清是哪个参数错了**，而不是抛一个 ``ValueError`` 让
    调用方收到一句看不懂的栈。
    """
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(400, "%s无效" % what)
    text = value.strip()
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise HTTPException(400, "%s必须是 YYYY-MM-DD" % what)
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise HTTPException(400, "%s必须是 YYYY-MM-DD" % what)


def window_days(value: Optional[int], default: int, what: str) -> int:
    """窗口天数：不给就用默认，给了必须是正整数。"""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise HTTPException(400, "%s天数必须是正整数" % what)
    return int(value)


def _optional_year(value: Any) -> Optional[int]:
    """能力入口的年度：缺省表示当前年度，显式值必须能安全转成整数。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise HTTPException(400, "会计年度无效")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(400, "会计年度无效") from None


# --------------------------------------------------------------------------
# 账套与用户
# --------------------------------------------------------------------------

def user_read(db, user) -> dict:
    """当前调用者是谁。

    **只给「自己」**：不查别人的账号。要显示「这张卡是谁建的」，读自己表里的
    ``owner_user_id`` 就够；这里的用户名与昵称只是把 id 变成人看得懂的名字。
    """
    return {"id": user.id, "username": user.username,
            "real_name": user.real_name or "", "is_admin": bool(user.is_admin)}


def book_read(db, user, book_id: int) -> dict:
    book = _book(db, user, book_id)
    return {"id": book.id, "name": book.name}


def book_list(db, user) -> list[dict]:
    """返回当前用户可访问的账套，附带能否写入的明确结果。

    共享卡横跨好几本账，页面上要让用户选择目标账套，不能只靠宿主顶部当前
    账套。列表只来自当前用户的 ``UserBook`` 授权，``can_write`` 仅是提示；
    提交时仍由写权限校验实时把关。
    """
    from app.models.system import UserBook
    rows = db.execute(
        select(Book, UserBook.role)
        .join(UserBook, UserBook.book_id == Book.id)
        .where(UserBook.user_id == user.id)
        .order_by(UserBook.sort_order.asc().nulls_last(), Book.company_name, Book.name)
    ).all()
    return [
        {"id": book.id, "name": book.name, "company_name": book.company_name,
         "status": book.status, "role": role,
         "can_write": (role or "").strip().upper() in WRITE_ROLES}
        for book, role in rows
    ]


def book_write(db, user, book_id: int) -> dict:
    book = _book(db, user, book_id)
    _book_write(db, user, book_id)
    return {"id": book.id, "name": book.name}


# --------------------------------------------------------------------------
# 上传
# --------------------------------------------------------------------------

def upload_read(db, user, file, *, limit=None) -> dict:
    """受宿主容量闸保护地读取一个上传文件。

    原始字节只在当前调用内返回；持久化、去重与批次关联不在这层偷偷完成。
    """
    from app.core.uploads import read_upload_payload

    return read_upload_payload(file, limit=limit, label="共享卡文件")


# --------------------------------------------------------------------------
# 账簿
# --------------------------------------------------------------------------

def ledger_read(db, user, book_id: int, period_id: int, *,
                include_unposted: bool = False):
    """某账套某期的科目余额表。

    ``include_unposted`` 是给「对账」这件事用的：取账面余额时**已制证但未过账**
    的凭证也算在账面余额里 —— 否则差额里会混着「已经记了、只是没过账」这种
    噪声，让对账结论偏掉。
    """
    from app.api.ledger import balance

    book = _book(db, user, book_id)
    return balance(book_id=book_id, period_id=period_id, from_period_id=None,
                   book=book, db=db, include_unposted=bool(include_unposted))


def detail_ledger_read(db, user, book_id: int, subject_codes: list[str],
                       from_period_id: int, to_period_id: int, *,
                       include_unposted: bool = True,
                       subjects=None,
                       eng=None):
    """某账套某段期间的**明细账**（逐笔 + 期初 + 本月合计 + 累计）。

    **为什么「余额怎么滚」只能有一份**：期初余额来自**引擎**（含结转、含跨年
    结转），逐月合计与本年累计的口径也只有一套规矩（见
    ``app.ledger.queries._detail_account_rows``）。屏幕上看到的明细账与共享卡
    导出的明细账必须**是同一本账**。

    * ``subject_codes`` —— 科目**编码**清单。**按前缀匹配**：登记 ``1002``
      也能取到记在 ``100203`` 上的分录。
    * ``from_period_id`` / ``to_period_id`` —— 期间**区间**（含两端，按期间
      序号比大小，不按年月字符串比）。

    返回 ``{"subjects": [{"code", "ok", "error", "subject", "rows", ...}]}``。
    **每个科目单独成败**：一个科目不存在不该让其余科目一起拿不到数。
    """
    from app.ledger import queries
    from app.ledger.engine import LedgerEngine
    from app.models.accounting import Subject
    from app.models.book import Period

    if not isinstance(subject_codes, list) or not subject_codes:
        raise HTTPException(400, "科目编码清单不能为空")
    codes: list[str] = []
    for item in subject_codes:
        if not isinstance(item, str) or not item.strip():
            raise HTTPException(400, "科目编码无效")
        code = item.strip()
        if code not in codes:
            codes.append(code)

    book = _book(db, user, book_id)
    to_period = db.get(Period, to_period_id)
    from_period = db.get(Period, from_period_id)
    if to_period is None or to_period.book_id != book.id:
        raise HTTPException(404, "止期不存在或不属于这本账")
    if from_period is None or from_period.book_id != book.id:
        raise HTTPException(404, "起期不存在或不属于这本账")
    if from_period.ord > to_period.ord:
        raise HTTPException(400, "起始期间不能晚于结束期间")
    # 科目表每个年度各有一份 —— 按**止期那一年的**科目表解析编码。
    year = to_period.year
    # ``subjects`` 由调用方给：它在同一个请求里刚刚读过这张表（共享卡按
    # 账套 × 年度循环，每个年度一次）。不给就自己查一遍。
    if subjects is None:
        subjects = db.scalars(
            select(Subject)
            .where(Subject.book_id == book.id, Subject.year == year)
            .order_by(Subject.code)
        ).all()
    by_code = {item.code: item for item in subjects}
    # **一个引擎算到底 + 先一次性预热全部目标科目的发生额**：
    # 避免 detail_ledger 逐科目调用 eng.compute([target.id]) 触发 N 次独立 SQL 聚合。
    if eng is None:
        eng = LedgerEngine.for_ledger(db, book.id, bool(include_unposted))
    resolved_targets: list[tuple[str, Subject | None]] = []
    for code in codes:
        target = by_code.get(code)
        if target is None:
            children = [item for item in subjects if item.code.startswith(code)]
            target = min(children, key=lambda item: (len(item.code), item.code)) \
                if children else None
        resolved_targets.append((code, target))
    target_ids = [t.id for _c, t in resolved_targets if t is not None]
    if len(target_ids) > 1:
        eng.compute(target_ids, to_period.ord)
    out = []
    for code, target in resolved_targets:
        if target is None:
            out.append({"code": code, "ok": False,
                        "error": "这本账 %s 年的科目表里没有科目 %s" % (year, code)})
            continue
        try:
            payload = queries.detail_ledger(
                db, book.id, target.id, from_period, to_period,
                bool(include_unposted), eng=eng, subjects=subjects)
        except HTTPException as exc:
            out.append({"code": code, "ok": False, "error": str(exc.detail)})
            continue
        out.append({
            "code": code, "ok": True, "error": "",
            "subject": payload.get("subject") or {},
            "from_period": payload.get("from_period") or "",
            "to_period": payload.get("to_period") or "",
            "rows": payload.get("rows") or [],
        })
    return {"subjects": out}


def period_list(db, user, book_id: int) -> list[dict]:
    """账套的会计期间列表（id / 年月 / 账套内序号 / 是否已结账）。

    共享卡算「这张卡在各账套的账面余额合计」时要知道取哪一期；跨账套的账期
    **可以不一样**（有的账套用 4-4-5 财年），所以不能拿宿主那份对账单的期间号
    直接套到别的账套上。
    """
    from app.models.book import Period

    book = _book(db, user, book_id)
    rows = db.execute(
        select(
            Period.id,
            Period.year,
            Period.month,
            Period.ord,
            Period.locked,
            Period.closed_at,
        )
        .where(Period.book_id == book.id)
        .order_by(Period.ord)
    ).all()
    return [{"id": row.id, "year": row.year, "month": row.month, "ord": row.ord,
             "locked": bool(row.locked),
             "closed_at": row.closed_at.isoformat() if row.closed_at else ""}
            for row in rows]


def _subject_payload(subject) -> dict:
    return {
        "id": subject.id, "code": subject.code, "name": subject.name,
        "level": subject.level, "category": subject.category,
        "direction": subject.direction, "is_leaf": subject.is_leaf,
        "active": subject.active, "year": subject.year,
    }


def subject_read(db, user, book_id: int, year: int | None = None, *, rows=None) -> list[dict]:
    """当前账套**某个年度**的科目表。

    返回**全部**科目（末级与非末级、启用与停用都给）：共享卡要区分「这个编码
    根本不存在」「这个科目已停用」「这是个上级科目，不能记账」三种情况才能
    给人报出有用的错。只给可用集合的话，只能说一句「找不到」。

    **科目表每个年度各有一份**（迁移 0032）：不指定年度就用**账套当前在记的
    那一年**。

    ``rows`` 给**同一请求里已经读过这张表**的调用方（共享卡的 ``Ctx`` 按
    「账套 × 年度」备忘一份，工作台在同一个请求里要它三遍）。授权照查 ——
    ``rows`` 只省掉那次整表查询，不省掉「这本账你能不能看」。
    """
    from app.accounting.years import resolve_year
    from app.models.accounting import Subject

    book = _book(db, user, book_id)
    if rows is None:
        resolved = resolve_year(db, book, _optional_year(year))
        rows = db.execute(
            select(
                Subject.id,
                Subject.code,
                Subject.name,
                Subject.level,
                Subject.category,
                Subject.direction,
                Subject.is_leaf,
                Subject.active,
                Subject.year,
            )
            .where(Subject.book_id == book.id, Subject.year == resolved)
            .order_by(Subject.code)
        ).all()
    return [_subject_payload(s) for s in rows]


def subject_read_codes(db, user, book_id: int, year: int | None,
                       codes: list[str]) -> list[dict]:
    """只读指定编码的科目行，校验口径与 :func:`subject_read` 相同。"""
    from app.accounting.years import resolve_year
    from app.models.accounting import Subject

    book = _book(db, user, book_id)
    resolved = resolve_year(db, book, _optional_year(year))
    wanted = sorted({str(code) for code in codes if code})
    if not wanted:
        return []
    rows = db.execute(
        select(
            Subject.id,
            Subject.code,
            Subject.name,
            Subject.level,
            Subject.category,
            Subject.direction,
            Subject.is_leaf,
            Subject.active,
            Subject.year,
        ).where(
            Subject.book_id == book.id,
            Subject.year == resolved,
            Subject.code.in_(wanted),
        )
    ).all()
    return [_subject_payload(row) for row in rows]


# --------------------------------------------------------------------------
# 对账单
# --------------------------------------------------------------------------

def _statement_row_payload(row) -> dict:
    """一行流水 → 能存下来的形状。金额保持 ``Decimal``，转换只发生在往外发时。"""
    return {
        "seq": row.seq,
        "tx_date": row.tx_date.isoformat() if row.tx_date else "",
        "tx_time": row.tx_time or "",
        "direction": row.direction,
        "amount": row.amount,
        "balance": row.balance,
        "summary": row.summary or "",
        "purpose": row.purpose or "",
        "counterparty_name": row.counterparty_name or "",
        "counterparty_account": row.counterparty_account or "",
        "extra": object_of(row.extra),
        "problems": text_list_of(row.problems),
    }


def _statement_meta_payload(meta) -> dict:
    """文件自报的账户与期间信息。"""
    return {
        "account_no": meta.account_no or "",
        "account_name": meta.account_name or "",
        "bank_name": meta.bank_name or "",
        "currency": meta.currency or "",
        "period_start": meta.period_start.isoformat() if meta.period_start else "",
        "period_end": meta.period_end.isoformat() if meta.period_end else "",
        "closing_balance": meta.closing_balance,
        "declared_income_count": meta.declared_income_count,
        "declared_income_total": meta.declared_income_total,
        "declared_expense_count": meta.declared_expense_count,
        "declared_expense_total": meta.declared_expense_total,
        "declared_total_count": meta.declared_total_count,
    }


def statement_parse(db, user, data: bytes, *, book_id=None, column_mapping=None):
    """把一份对账单文件解析成结构化流水行 —— **不写宿主任何业务表**。

    * ``column_mapping`` —— 列名 → 列号的映射，由调用方自己存（共享卡跨账套，
      宿主那份画像按账套隔离，用不上）。传了就**整体替换**自动映射，不做逐字段
      合并。
    * ``book_id`` —— 给了才落原件，且要检查当前用户能访问那本账。原件落在
      ``data/statements/shared/``：它不属于任何账套，放进哪个账套的目录都是撒谎。

    返回的诊断、``via_ocr`` / ``via_merge`` 标志要**原样带给用户** —— OCR 是
    识别（会认错字），而且正文离开过本机，这是用户有权知道的事。
    """
    import hashlib

    from app.bankstatement import formats as bs_formats
    from app.bankstatement import service as bs_service
    from app.bankstatement import storage as bs_storage

    if not isinstance(data, (bytes, bytearray)) or not data:
        raise HTTPException(400, "对账单文件内容无效")
    mapping = None
    if column_mapping is not None:
        if not isinstance(column_mapping, dict):
            raise HTTPException(400, "列映射必须是对象")
        mapping = {}
        for key, value in column_mapping.items():
            if not isinstance(key, str) or not key or len(key) > 40:
                raise HTTPException(400, "列映射的字段名无效")
            if type(value) is not int or value < 0:
                raise HTTPException(400, "列映射的列号无效")
            mapping[key] = value
    raw = bytes(data)
    owner_book = None
    if book_id is not None:
        owner_book = _book(db, user, book_id)
    try:
        parsed = bs_service.parse_only(db, raw, column_mapping=mapping)
    except ValueError as exc:
        raise HTTPException(400, f"这份对账单解析不出来：{exc}") from exc
    period_start, period_end = bs_service.effective_period(parsed)
    file_info = {"relative_path": "", "container": bs_formats.sniff(raw),
                 "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    if owner_book is not None:
        file_info["relative_path"] = bs_storage.store_shared(file_info["container"], raw)
    return {
        "container": parsed.container,
        "sheet": parsed.sheet,
        "header_row": parsed.header_row,
        "header_cells": list(parsed.header_cells),
        "column_mapping": dict(parsed.column_mapping),
        "fingerprint": parsed.fingerprint,
        "rows": [_statement_row_payload(row) for row in parsed.rows],
        "meta": _statement_meta_payload(parsed.meta),
        "diagnosis": list(parsed.diagnosis),
        "via_ocr": bool(parsed.via_ocr),
        "via_merge": bool(parsed.via_merge),
        "merge_conflicts": list(parsed.merge_conflicts),
        "period_start": period_start.isoformat() if period_start else "",
        "period_end": period_end.isoformat() if period_end else "",
        "income_total": parsed.income_total,
        "expense_total": parsed.expense_total,
        "file": file_info,
        "owner_book_id": owner_book.id if owner_book is not None else None,
    }


def statement_read(db, user, book_id: int) -> list[dict]:
    """该账套在宿主已绑的对账单**清单**。

    **只给清单，不给流水行内容**：要的是「这张卡是不是已经在这个账套里绑过
    了」这一个事实 —— 如果绑过，再制一遍凭证就是**双重记账**。

    科目码取**活科目**，没有活科目才回落快照列 —— 与宿主流水对账页面同一份
    判据（``caliber.account_subject_code``）。
    """
    from app.models.accounting import Subject
    from app.models.bankstatement import BankStatement

    book = _book(db, user, book_id)
    rows = db.execute(
        select(
            BankStatement.id,
            BankStatement.account_subject_id,
            BankStatement.account_subject_code,
            Subject.code,
            Subject.name,
            BankStatement.filename,
            BankStatement.bank_name,
            BankStatement.account_no,
            BankStatement.period_start,
            BankStatement.period_end,
            BankStatement.closing_balance,
            BankStatement.row_count,
            BankStatement.parse_status,
        )
        .outerjoin(Subject, Subject.id == BankStatement.account_subject_id)
        .where(BankStatement.book_id == book.id)
        .order_by(
            BankStatement.period_start.desc().nullslast(),
            BankStatement.id.desc(),
        )
    ).all()
    return [{
        "id": row.id,
        "account_subject_id": row.account_subject_id,
        # 活科目优先，快照兜底 —— 与 caliber.account_subject_code 同一口径。
        "account_subject_code": (row.code if row.code is not None
                                 else row.account_subject_code),
        "account_subject_name": row.name or "",
        "filename": row.filename,
        "bank_name": row.bank_name,
        "account_no": row.account_no,
        "period_start": row.period_start.isoformat() if row.period_start else "",
        "period_end": row.period_end.isoformat() if row.period_end else "",
        "closing_balance": (str(row.closing_balance)
                            if row.closing_balance is not None else ""),
        "row_count": row.row_count,
        "parse_status": row.parse_status,
    } for row in rows]


def statement_delete_path(db, user, relative_path: str, *, book_id=None) -> str:
    """校验并返回一份**由 ``statement.parse`` 落盘**的共享原件路径。

    共享卡的对账单不属于任何账套，宿主只按 ``shared/<uuid>.<ext>`` 这个形状
    认它。删除守三道门，**不允许任意路径删除**：

    1. 路径必须严格是 ``shared/`` 下的 UUID 文件名 —— 账套目录里的宿主原件
       （``{book_id}/...``）不归这里删；
    2. 必须点名一本当前用户能访问的账套；
    3. 只删磁盘原件，不碰任何业务表 —— 调用方负责先把引用它的行处理掉。
    """
    import re
    from pathlib import PurePosixPath

    if not isinstance(relative_path, str) or not relative_path or len(relative_path) > 512:
        raise HTTPException(400, "对账单原件路径无效")
    if type(book_id) is not int:
        raise HTTPException(400, "删除对账单原件需要指定账套")
    path = PurePosixPath(relative_path)
    if len(path.parts) != 2 or path.parts[0] != "shared" \
            or not re.fullmatch(r"[0-9a-f]{32}\.(?:xlsx|xls|html|csv|pdf|bin)",
                                path.parts[1]):
        raise HTTPException(400, "只能删除解析时落在 shared/ 下的对账单原件")
    _book(db, user, book_id)
    return relative_path


def statement_delete(db, user, relative_path: str, *, book_id=None) -> dict:
    """删除一份**由 ``statement.parse`` 落盘**的共享原件。

    路径与账套校验先完成，真正删盘可以延后到事务提交成功之后。
    """
    from app.bankstatement import storage as bs_storage

    path = statement_delete_path(db, user, relative_path, book_id=book_id)
    bs_storage.delete(path)
    return {"deleted": True}


# --------------------------------------------------------------------------
# 分录初筛
# --------------------------------------------------------------------------

def entry_match(db, user, book_id: int, subject_codes: list[str], rows: list[dict], *,
                date_from: str | None = None, date_to: str | None = None,
                primary_days: int | None = None, review_days: int | None = None):
    """把一批流水行与账上**现金科目**的分录一一配对。

    **这里不重新实现配对**，只把宿主那把尺子接出来：判据（金额相等 + 现金侧
    方向对应 + 日期窗口）、一对一分配、跨期「待复核」那一档，全在
    :mod:`app.bankstatement.allocate` 里，并且是那一条线**唯一的一把尺子**
    （那个模块的文档写得很直白：两页各用各的数，正是「两页都不报」的成因）。

    * ``subject_codes`` —— 参与配对的**科目编码**。按**前缀**匹配。
    * ``rows`` —— ``[{"id": 1, "tx_date": "2026-09-02", "amount": "2829.58",
      "direction": "IN"}]``。``direction`` 用**流水方向**（``IN`` 收钱 /
      ``OUT`` 付钱）；现金侧方向由宿主换算 —— 银行账与会计凭证的方向是相反的。

    返回 ``{"pairs": [...], "unmatched_row_ids": [...]}``。每条 pair 带
    ``days_diff`` 与 ``in_primary`` —— 后者就是「已入账 / 待复核」两档。

    **窗口可以由调用方给**：``date_from`` / ``date_to`` 是**分录的扫描区间**
    （含两端），给了就不再看流水行的日期；``primary_days`` / ``review_days``
    是两个窗口天数。**尺子还是宿主这把**，变的只是**窗口**。
    """
    from app.bankstatement.caliber import shift_date_clamped
    from app.bankstatement.allocate import (
        PRIMARY_WINDOW_DAYS,
        REVIEW_WINDOW_DAYS,
        EntrySide,
        RowSide,
        allocate,
    )
    from app.models.accounting import Entry, Subject, Voucher

    if not isinstance(subject_codes, list) or not subject_codes:
        raise HTTPException(400, "科目编码清单不能为空")
    codes: list[str] = []
    for item in subject_codes:
        if not isinstance(item, str) or not item.strip():
            raise HTTPException(400, "科目编码无效")
        code = item.strip()
        if code not in codes:
            codes.append(code)
    if not isinstance(rows, list):
        raise HTTPException(400, "流水行清单格式无效")
    if len(rows) > 5000:
        raise HTTPException(400, "一次最多配对 5000 行")

    sides: list[RowSide] = []
    dated: list[date] = []
    for item in rows:
        if not isinstance(item, dict):
            raise HTTPException(400, "流水行格式无效")
        try:
            row_id = int(item.get("id"))
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(400, "流水行缺少 id")
        amount = None
        raw_amount = item.get("amount")
        if raw_amount is not None and raw_amount != "":
            try:
                amount = Decimal(str(raw_amount))
            except (ArithmeticError, TypeError, ValueError):
                amount = None
            if amount is not None and not amount.is_finite():
                amount = None
        tx_date = None
        raw_date = item.get("tx_date")
        if isinstance(raw_date, datetime):
            tx_date = raw_date.date()
        elif isinstance(raw_date, date):
            tx_date = raw_date
        elif isinstance(raw_date, str) and raw_date.strip():
            try:
                tx_date = date.fromisoformat(raw_date.strip()[:10])
            except ValueError:
                tx_date = None
        try:
            seq = int(item.get("seq") or 0)
        except (TypeError, ValueError, OverflowError):
            seq = 0
        sides.append(RowSide(
            id=row_id, tx_date=tx_date, amount=amount,
            direction=str(item.get("direction") or "").strip().upper(), seq=seq))
        if tx_date is not None:
            dated.append(tx_date)

    if not dated:
        # **没有日期就配不了**：配对的第一件套就是日期窗口。
        return {"pairs": [], "unmatched_row_ids": [side.id for side in sides]}

    # ---- 窗口：默认按流水行的日期前后各留 30 天（老口径） -----------------
    lo = shift_date_clamped(min(dated), -REVIEW_WINDOW_DAYS)
    hi = shift_date_clamped(max(dated), REVIEW_WINDOW_DAYS)
    if (date_from is None) != (date_to is None):
        raise HTTPException(400, "扫描区间的起止日期要一起给")
    if date_from is not None:
        lo = iso_day(date_from, "扫描区间起日")
        hi = iso_day(date_to, "扫描区间止日")
        if lo > hi:
            raise HTTPException(400, "扫描区间的起日不能晚于止日")
    primary_window = window_days(primary_days, PRIMARY_WINDOW_DAYS, "主窗口")
    review_window = window_days(review_days, REVIEW_WINDOW_DAYS, "复核窗口")
    if review_window < primary_window:
        raise HTTPException(400, "复核窗口不能小于主窗口")

    book = _book(db, user, book_id)
    # **科目编码前缀先解析成科目 id**，再按 id 过滤分录。
    #
    # 原来把字符串前缀留在 join 里（``Subject.code LIKE '1002%'``），规划器只能
    # 把窗口内的分录全捞出来、再逐行比字符串；解析成 id 之后就能走
    # ``entry(subject_id)`` 的索引。生产实测（账套 30，7,597 行）：
    # 371.48ms → 159.03ms；两边分录集合**逐条一致**。
    subject_ids = db.scalars(
        select(Subject.id).where(
            Subject.book_id == book.id,
            or_(*[Subject.code.startswith(code) for code in codes]),
        )
    ).all()
    # 只取配对要用的列，不把整行 Entry/Voucher/Subject 水化成 ORM 实体：
    # 这个窗口可能覆盖几千条分录，摘要、辅助核算、备注等宽字段对配对没有用处。
    rows_found = db.execute(
        select(
            Entry.id, Entry.voucher_id, Entry.amount, Entry.direction,
            Voucher.voucher_no, Voucher.voucher_date, Subject.code,
        )
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(
            Voucher.book_id == book.id,
            Entry.book_id == book.id,
            Entry.subject_id.in_(subject_ids),
            Voucher.voucher_date >= lo,
            Voucher.voucher_date <= hi,
        )
    ).all()
    entry_sides = []
    entry_codes = {}
    for entry_id, voucher_id, amount, direction, voucher_no, voucher_date, code in rows_found:
        entry_sides.append(EntrySide(
            id=int(entry_id), voucher_id=int(voucher_id),
            voucher_no=voucher_no or "",
            voucher_date=voucher_date,
            amount=Decimal(str(amount)), direction=direction)
        )
        entry_codes[int(entry_id)] = code or ""

    result = allocate(sides, entry_sides, primary_window=primary_window,
                      review_window=review_window)
    pairs = [{
        "row_id": pair.row_id,
        "entry_id": pair.entry_id,
        "voucher_id": pair.voucher_id,
        "voucher_no": pair.voucher_no,
        "voucher_date": pair.voucher_date.isoformat(),
        "amount": str(pair.amount),
        "subject_code": entry_codes.get(int(pair.entry_id), ""),
        "days_diff": pair.days_diff,
        "in_primary": bool(pair.in_primary),
    } for pair in result.pairs.values()]
    matched = {pair["row_id"] for pair in pairs}
    return {"pairs": pairs,
            "unmatched_row_ids": [side.id for side in sides if side.id not in matched]}


# --------------------------------------------------------------------------
# 导出
# --------------------------------------------------------------------------

def export_xlsx(filename: str, columns: list[dict] | None = None,
                rows: list[dict] | None = None,
                sheet_name: str = "Sheet1", fund_line: dict | None = None):
    """把一张表导成 Excel（``.xlsx``），回传 **base64**。

    **为什么在宿主生成**：``.xlsx`` 是个 ZIP 包，生成器是宿主本来就有的能力
    （凭证、账簿、余额表的导出都在这一侧）。

    * ``columns`` —— ``[{"key": "seq", "title": "行", "width": 6}]``。
    * ``rows`` —— 行列表，每行一个 dict，键与 ``columns[].key`` 对应。取不到的
      键**留空，不猜**。
    * ``fund_line`` —— 直接传资金线的数据形状（账户、流水、汇总）。给了它就
      复用流水对账页的同一份工作簿生成器，列、标题、说明、断行标红与
      ``流水对账`` 的导出完全一致。
    """
    import base64
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    if fund_line is not None:
        if not isinstance(fund_line, dict):
            raise HTTPException(400, "资金线数据格式无效")
        from app.bankstatement.export import ExportTooLarge, make_workbook

        try:
            blob = make_workbook(fund_line)
        except ExportTooLarge as exc:
            raise HTTPException(413, str(exc))
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(400, "资金线数据格式无效：%s" % exc)
        name = filename if isinstance(filename, str) and filename.strip() else "导出.xlsx"
        if not name.lower().endswith(".xlsx"):
            name = name + ".xlsx"
        return {"filename": name, "content_base64": base64.b64encode(blob).decode("ascii")}

    if not isinstance(columns, list) or not columns:
        raise HTTPException(400, "导出列清单不能为空")
    if len(columns) > 64:
        raise HTTPException(400, "导出列不能超过 64 列")
    if not isinstance(rows, list):
        raise HTTPException(400, "导出行清单格式无效")
    if len(rows) > 20000:
        raise HTTPException(400, "一次最多导出 20000 行")

    keys: list[str] = []
    titles: list[str] = []
    widths: list[float] = []
    numeric: list[bool] = []
    for column in columns:
        if not isinstance(column, dict):
            raise HTTPException(400, "导出列格式无效")
        key = column.get("key")
        title = column.get("title")
        if not isinstance(key, str) or not key:
            raise HTTPException(400, "导出列缺少 key")
        if not isinstance(title, str) or not title:
            raise HTTPException(400, "导出列缺少标题")
        keys.append(key)
        titles.append(title)
        width = column.get("width")
        widths.append(float(width) if isinstance(width, (int, float)) else 14.0)
        numeric.append(column.get("numeric") is True)

    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name if isinstance(sheet_name, str) and sheet_name.strip() else "Sheet1"
    from app.printing.excel import _text as _excel_text

    ws.append([_excel_text(title) for title in titles])
    fill = PatternFill("solid", fgColor="DCE6F1")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for index, width in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=index).column_letter].width = width
    from decimal import Decimal as _Decimal, InvalidOperation as _InvalidOperation

    from app.printing.excel import _num as _excel_num

    for row in rows:
        if not isinstance(row, dict):
            raise HTTPException(400, "导出行格式无效")
        values = []
        for key, is_numeric in zip(keys, numeric):
            value = row.get(key, "")
            if is_numeric and value not in (None, ""):
                try:
                    value = _excel_num(value)
                except (_InvalidOperation, ValueError, TypeError):
                    # 格式异常的值保持原文，不能在导出阶段被猜成一个数字。
                    pass
            if isinstance(value, str):
                value = _excel_text(value)
            values.append(value)
        ws.append(values)
        row_index = ws.max_row
        for column_index, is_numeric in enumerate(numeric, start=1):
            if is_numeric and isinstance(
                    ws.cell(row=row_index, column=column_index).value, _Decimal):
                ws.cell(row=row_index, column=column_index).number_format = "#,##0.00"
    buf = io.BytesIO()
    wb.save(buf)
    name = filename if isinstance(filename, str) and filename.strip() else "导出.xlsx"
    if not name.lower().endswith(".xlsx"):
        name = name + ".xlsx"
    return {"filename": name, "content_base64": base64.b64encode(buf.getvalue()).decode("ascii")}
