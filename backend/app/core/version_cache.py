"""基于数据库版本号的只读响应缓存工具（严格 read-your-writes）。

所有缓存实例均通过 ``app.ledger.cache.cache_for`` 注册，因此：
1. 有界 LRU + TTL，不会在长驻 worker 内无界增长；
2. 测试调用 ``ledger.cache.clear_all()`` 时会一并清空；
3. 正确性完全由数据库递增版本号或表指纹保证，严禁依赖 TTL 过期语义，
   且必须严格遵循「先读版本号/指纹 → 再查缓存/计算 → 若版本未漂移再写入」顺序。
"""
from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Hashable, Sequence

from fastapi import Request, Response
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ledger.cache import cache_for
from app.models import Book, Period, PeriodDataVersion


def _json_default(obj: Any) -> Any:
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    return jsonable_encoder(obj)


def dump_json_bytes(data: Any) -> bytes:
    """将业务响应结构快速序列化为紧凑 UTF-8 JSON bytes。"""
    return json.dumps(
        data,
        ensure_ascii=False,
        separators=(",", ":"),
        default=_json_default,
    ).encode("utf-8")


def book_version_stamp(
    db: Session,
    book_id: int,
    *,
    from_ord: int | None = None,
    to_ord: int | None = None,
    years: Sequence[int] | None = None,
) -> tuple[Any, ...]:
    """在 1 条 SQL 内读取账套级双版本及目标范围的按期版本号，构成严格缓存键。"""
    stmt = (
        select(
            Book.data_version,
            Book.openings_version,
            Period.ord,
            PeriodDataVersion.data_version,
        )
        .outerjoin(Period, Period.book_id == Book.id)
        .outerjoin(PeriodDataVersion, PeriodDataVersion.period_id == Period.id)
        .where(Book.id == book_id)
    )
    if from_ord is not None and to_ord is not None:
        lo, hi = (from_ord, to_ord) if from_ord <= to_ord else (to_ord, from_ord)
        stmt = stmt.where((Period.id.is_(None)) | ((Period.ord >= lo) & (Period.ord <= hi)))
    elif years:
        year_set = sorted({int(y) for y in years})
        stmt = stmt.where((Period.id.is_(None)) | (Period.year.in_(year_set)))
    stmt = stmt.order_by(Period.ord.asc().nulls_first())
    rows = db.execute(stmt).all()
    if not rows:
        return (book_id, 0, 0, ())
    dv = int(rows[0][0] or 0)
    ov = int(rows[0][1] or 0)
    pvs = tuple((int(o), int(v or 0)) for _dv, _ov, o, v in rows if o is not None)
    return (book_id, dv, ov, pvs)


def cached_response(
    cache_name: str,
    key: Hashable,
    producer: Callable[[], Any],
    *,
    request: Request | None = None,
    verify_key: Callable[[], Hashable] | None = None,
    maxsize: int = 512,
    ttl_seconds: float = 3600.0,
    headers: dict[str, str] | None = None,
) -> Any:
    """严格版本键控的响应缓存。

    当 ``request`` 不为空时直接返回预序列化的 ``Response``（跳过 FastAPI 的
    ``jsonable_encoder`` 与 ``json.dumps``）；当单测直接作为 Python 函数调用
    （``request is None``）时退回执行或解码，保证返回原始 ``dict``/``list``。
    """
    cache = cache_for(cache_name, maxsize=maxsize, ttl_seconds=ttl_seconds)
    hit = cache.get(key)
    if hit is not None:
        if request is not None:
            return Response(content=hit, media_type="application/json", headers=headers)
        return json.loads(hit)

    def load() -> tuple[bytes, Any]:
        # 同键请求里只有 leader 进入这里。再查一次缓存，避免刚有别的请求
        # 算完并写入后，本请求仍重复执行一次昂贵的报表计算。
        existing = cache.get(key)
        if existing is not None:
            return existing, None
        generation = cache.generation()
        data = producer()
        payload_bytes = dump_json_bytes(data)
        if verify_key is None or verify_key() == key:
            cache.set_if_current(key, payload_bytes, generation)
        return payload_bytes, data

    payload_bytes, data = cache.coalesce(("response", key), load)
    if request is not None:
        return Response(content=payload_bytes, media_type="application/json", headers=headers)
    return data if data is not None else json.loads(payload_bytes)
