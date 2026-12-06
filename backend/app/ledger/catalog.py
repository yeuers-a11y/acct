"""轻量级、版本键控的科目目录缓存（替代全量 ``Subject`` ORM + ``ext_attrs`` JSONB 水化）。

任何写路径修改科目表都会由 PostgreSQL 触发器递增 ``book.data_version``（迁移 0015）。
因此以 ``(book_id, year, data_version)`` 为键缓存纯列投影的不可变 ``SubjectMeta``，
可保证严格的 read-your-writes 一致性，同时省去每请求数千次 ORM 构建与
``json.loads(ext_attrs)`` 反序列化开销。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, NamedTuple, Sequence

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.ledger.cache import cache_for
from app.models import Book, Subject


class SubjectLabel(NamedTuple):
    """凭证列表/打印序列化的极简科目标签。"""

    code: str
    name: str
    parent_id: int | None = None


class SubjectMeta(NamedTuple):
    """只读科目元数据（不含 ``ext_attrs`` JSONB 与时间戳，极低内存/CPU 开销）。"""

    id: int
    book_id: int
    year: int
    code: str
    name: str
    full_path: str
    parent_id: int | None
    level: int
    category: str
    direction: str
    is_leaf: bool
    carry_forward: bool
    active: bool
    qty_calc: bool
    aux_calc: bool
    fx_calc: bool
    sort_no: int


def _code_order_key(s: SubjectMeta) -> tuple:
    code = str(s.code or "")
    if code.isdigit():
        return (0, int(code), code)
    return (1, 0, code)


@dataclass(frozen=True)
class BookYearCatalog:
    """单个 ``(book_id, year)`` 的预索引科目目录（只读、可跨请求安全共享）。"""

    book_id: int
    year: int
    data_version: int
    items: tuple[SubjectMeta, ...]
    items_by_category_code: tuple[SubjectMeta, ...]
    by_id: dict[int, SubjectMeta]
    by_code: dict[str, SubjectMeta]
    children_by_parent: dict[int | None, tuple[SubjectMeta, ...]]
    true_leaves: tuple[SubjectMeta, ...]
    flag_leaves: tuple[SubjectMeta, ...]
    profit_true_leaves: tuple[SubjectMeta, ...]


_COLS = (
    Subject.id,
    Subject.book_id,
    Subject.year,
    Subject.code,
    Subject.name,
    Subject.full_path,
    Subject.parent_id,
    Subject.level,
    Subject.category,
    Subject.direction,
    Subject.is_leaf,
    Subject.carry_forward,
    Subject.active,
    Subject.qty_calc,
    Subject.aux_calc,
    Subject.fx_calc,
    Subject.sort_no,
)


def _build_catalog(book_id: int, year: int, data_version: int, rows: Sequence[tuple]) -> BookYearCatalog:
    items = tuple(SubjectMeta(*r) for r in rows)
    items_by_cat = tuple(sorted(items, key=lambda s: (s.category or "", s.code or "")))
    by_id = {s.id: s for s in items}
    by_code = {s.code: s for s in items}
    grouped: dict[int | None, list[SubjectMeta]] = {}
    parent_ids: set[int] = set()
    for s in items:
        grouped.setdefault(s.parent_id, []).append(s)
        if s.parent_id is not None:
            parent_ids.add(s.parent_id)
    children_by_parent: dict[int | None, tuple[SubjectMeta, ...]] = {}
    for pid, lst in grouped.items():
        lst.sort(key=_code_order_key)
        children_by_parent[pid] = tuple(lst)
    true_leaves = tuple(s for s in items if s.id not in parent_ids)
    flag_leaves = tuple(s for s in items if s.is_leaf)
    profit_true_leaves = tuple(s for s in true_leaves if (s.category or "") == "PROFIT")
    return BookYearCatalog(
        book_id=book_id,
        year=year,
        data_version=data_version,
        items=items,
        items_by_category_code=items_by_cat,
        by_id=by_id,
        by_code=by_code,
        children_by_parent=children_by_parent,
        true_leaves=true_leaves,
        flag_leaves=flag_leaves,
        profit_true_leaves=profit_true_leaves,
    )


def _book_data_versions(db: Session, book_ids: Iterable[int]) -> dict[int, int]:
    ids = sorted({int(b) for b in book_ids})
    if not ids:
        return {}
    if len(ids) == 1:
        v = db.scalar(select(Book.data_version).where(Book.id == ids[0]))
        return {ids[0]: int(v or 0)}
    rows = db.execute(select(Book.id, Book.data_version).where(Book.id.in_(ids))).all()
    out = {int(bid): int(v or 0) for bid, v in rows}
    for bid in ids:
        out.setdefault(bid, 0)
    return out


def get_year_catalog(
    db: Session,
    book_id: int,
    year: int,
    *,
    data_version: int | None = None,
) -> BookYearCatalog:
    """获取单个 ``(book_id, year)`` 的科目目录（按 ``data_version`` 缓存）。"""
    bid = int(book_id)
    yr = int(year)
    dv = int(data_version) if data_version is not None else _book_data_versions(db, (bid,))[bid]
    cache = cache_for("subject_catalog", maxsize=256, ttl_seconds=3600.0)
    key = ("year", bid, yr, dv)
    hit = cache.get(key)
    if hit is not None:
        return hit

    rows = db.execute(
        select(*_COLS)
        .where(Subject.book_id == bid, Subject.year == yr)
        .order_by(Subject.code)
    ).all()
    cat = _build_catalog(bid, yr, dv, rows)
    cache.set(key, cat)
    return cat


def get_year_catalogs_batch(
    db: Session,
    pairs: Sequence[tuple[int, int]],
    *,
    versions: dict[int, int] | None = None,
) -> dict[tuple[int, int], BookYearCatalog]:
    """批量获取多组 ``(book_id, year)`` 科目目录：未命中全部合并为 1 条 SQL。"""
    norm_pairs = sorted({(int(b), int(y)) for b, y in pairs})
    if not norm_pairs:
        return {}
    ver_map: dict[int, int] = {}
    if versions:
        ver_map.update({int(k): int(v) for k, v in versions.items()})
    missing_books = [b for b, _y in norm_pairs if b not in ver_map]
    if missing_books:
        ver_map.update(_book_data_versions(db, missing_books))

    cache = cache_for("subject_catalog", maxsize=256, ttl_seconds=3600.0)
    out: dict[tuple[int, int], BookYearCatalog] = {}
    missing_pairs: list[tuple[int, int]] = []
    for bid, yr in norm_pairs:
        dv = ver_map.get(bid, 0)
        hit = cache.get(("year", bid, yr, dv))
        if hit is not None:
            out[(bid, yr)] = hit
        else:
            missing_pairs.append((bid, yr))

    if missing_pairs:
        if len(missing_pairs) == 1:
            bid, yr = missing_pairs[0]
            rows = db.execute(
                select(*_COLS)
                .where(Subject.book_id == bid, Subject.year == yr)
                .order_by(Subject.code)
            ).all()
        else:
            rows = db.execute(
                select(*_COLS)
                .where(tuple_(Subject.book_id, Subject.year).in_(missing_pairs))
                .order_by(Subject.book_id, Subject.year, Subject.code)
            ).all()
        grouped: dict[tuple[int, int], list[tuple]] = {pair: [] for pair in missing_pairs}
        for r in rows:
            grouped[(int(r[1]), int(r[2]))].append(r)
        for bid, yr in missing_pairs:
            dv = ver_map.get(bid, 0)
            cat = _build_catalog(bid, yr, dv, grouped[(bid, yr)])
            cache.set(("year", bid, yr, dv), cat)
            out[(bid, yr)] = cat
    return out


def get_book_subject_labels(
    db: Session,
    book_id: int,
    *,
    data_version: int | None = None,
) -> dict[int, SubjectLabel]:
    """获取整本账全部年度 ``{subject_id: SubjectLabel(code, name)}``，供凭证/打印序列化复用。"""
    bid = int(book_id)
    dv = int(data_version) if data_version is not None else _book_data_versions(db, (bid,))[bid]
    cache = cache_for("subject_catalog", maxsize=256, ttl_seconds=3600.0)
    key = ("labels", bid, dv)
    hit = cache.get(key)
    if hit is not None:
        return hit
    rows = db.execute(
        select(Subject.id, Subject.code, Subject.name, Subject.parent_id).where(Subject.book_id == bid)
    ).all()
    labels = {int(sid): SubjectLabel(code, name, pid) for sid, code, name, pid in rows}
    cache.set(key, labels)
    return labels
