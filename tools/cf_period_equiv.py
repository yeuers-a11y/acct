"""结转判据「按期间收窄」的生产只读等价核验。

核两件事：

1. **库级不变量**（收窄凭什么成立）
   - 一张凭证的所有分录同属一个期间；
   - ``entry.period_ord`` 恒等于所属凭证所在期间的 ``Period.ord``。
   两条任一不成立，按期间收窄就会漏剔结转凭证。

2. **判据等价**：每个账套的每个期间，
   「按该期间收窄后命中的凭证集合」必须等于
   「不收窄命中、但限定在该期间内的凭证集合」。

**全程只读**：只有 SELECT。
"""
from __future__ import annotations

import os
import sys
import time

BACKEND_ROOT = os.environ.get("CWQ_BACKEND_ROOT", "/www/wwwroot/acct.xins.live/backend")
os.chdir(BACKEND_ROOT)
sys.path.insert(0, BACKEND_ROOT)
sys.dont_write_bytecode = True   # 不往线上 backend 的 app 树下留 __pycache__

from sqlalchemy import func, not_, or_, select, text  # noqa: E402

from app.accounting.organize import CARRY_FORWARD_MARKERS  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models import Book, Entry, Period, Subject, Voucher  # noqa: E402


def clause(book_id, from_ord=None, to_ord=None):
    """与 organize.carry_forward_clause 同一形状（生产上是旧版，这里自己拼）。"""
    clauses = [Voucher.source == "CARRY_FORWARD"]
    for marker in CARRY_FORWARD_MARKERS:
        clauses.append(Voucher.remark.like(f"%{marker}%"))
    summary = or_(*[Entry.summary.like(f"%{marker}%") for marker in CARRY_FORWARD_MARKERS])
    sub = select(Entry.voucher_id).where(summary)
    if book_id is not None:
        sub = sub.where(Entry.book_id == book_id)
    if from_ord is not None:
        sub = sub.where(Entry.period_ord >= from_ord)
    if to_ord is not None:
        sub = sub.where(Entry.period_ord <= to_ord)
    clauses.append(Voucher.id.in_(sub))
    return or_(*clauses)


def main() -> int:
    db = SessionLocal()
    print("== 1. 库级不变量 ==")
    multi = db.scalar(text("""
        SELECT count(*) FROM (
            SELECT voucher_id FROM entry GROUP BY voucher_id
            HAVING count(DISTINCT period_ord) > 1
        ) t
    """))
    mismatch = db.scalar(text("""
        SELECT count(*) FROM entry e
        JOIN voucher v ON v.id = e.voucher_id
        JOIN period p ON p.id = v.period_id
        WHERE e.period_ord <> p.ord
    """))
    print(f"   一张凭证里跨多个期间的：{multi} 张（应为 0）")
    print(f"   entry.period_ord 与凭证期间不一致的分录：{mismatch} 条（应为 0）")

    print("== 2. 判据等价（逐账套逐期间）==")
    books = db.scalars(select(Book).order_by(Book.id)).all()
    bad = 0
    checked = 0
    shown = 0
    for book in books:
        periods = db.scalars(
            select(Period).where(Period.book_id == book.id).order_by(Period.ord)
        ).all()
        for period in periods:
            # 两边都限定在同一个期间里 —— 比的是「这个期间里被剔掉的是不是
            # 同一批凭证」，而不是「结转凭证的总数」（后者本来就跨期间）。
            narrow = {r[0] for r in db.execute(
                select(Voucher.id).where(
                    clause(book.id, period.ord, period.ord),
                    Voucher.period_id == period.id)
            ).all()}
            whole = {r[0] for r in db.execute(
                select(Voucher.id).where(
                    clause(book.id), Voucher.period_id == period.id)
            ).all()}
            checked += 1
            if narrow != whole:
                bad += 1
                if shown < 5:
                    shown += 1
                    print(f"   ✗ book {book.id} {period.code}: "
                          f"收窄 {len(narrow)} 张 vs 不收窄 {len(whole)} 张；"
                          f"差集 {sorted(narrow ^ whole)[:10]}")
    print(f"   比对 {checked} 组（账套 × 期间），不一致 {bad} 组")

    print("== 3. 耗时（单账套单期间，结转子查询）==")
    for book in books:
        period = db.scalar(
            select(Period).where(Period.book_id == book.id).order_by(Period.ord))
        if period is None:
            continue
        rows = db.scalar(text("""
            SELECT count(*) FROM entry WHERE book_id = :b
        """), {"b": book.id})
        if rows < 500:
            continue
        for label, kw in (("不收窄", {}), ("按期间收窄", {"from_ord": period.ord,
                                                          "to_ord": period.ord})):
            best = None
            for _ in range(3):
                t0 = time.perf_counter()
                db.execute(select(Voucher.id).where(
                    clause(book.id, **kw), Voucher.period_id == period.id)).all()
                took = (time.perf_counter() - t0) * 1000
                best = took if best is None else min(best, took)
            print(f"   book {book.id}（分录 {rows}）{period.code} {label}: {best:.2f} ms")

    print("== 4. 月度明细那条查询（页 + 计数 + 逐科目合计）==")
    for book in books:
        period = db.scalar(
            select(Period).where(Period.book_id == book.id).order_by(Period.ord))
        if period is None:
            continue
        rows = db.scalar(text("""
            SELECT count(*) FROM entry WHERE book_id = :b
        """), {"b": book.id})
        if rows < 3000:
            continue
        leaves = db.execute(text("""
            SELECT id FROM subject WHERE book_id = :b AND is_leaf
              AND code LIKE '5%%' LIMIT 500
        """), {"b": book.id}).scalars().all()
        if not leaves:
            continue
        base = [Entry.book_id == book.id, Voucher.book_id == book.id,
                Period.book_id == book.id, Period.id == period.id,
                Entry.subject_id.in_(leaves)]

        def timed(label, fn):
            best = None
            for _ in range(3):
                t0 = time.perf_counter()
                fn()
                took = (time.perf_counter() - t0) * 1000
                best = took if best is None else min(best, took)
            print(f"   book {book.id}（分录 {rows}）{period.code} {label}: {best:.2f} ms")

        for kw_label, kw in (("不收窄", {}),
                             ("按期间收窄", {"from_ord": period.ord,
                                             "to_ord": period.ord})):
            cond = base + [not_(clause(book.id, **kw))]
            page = (select(Entry.id).join(Voucher, Voucher.id == Entry.voucher_id)
                    .join(Period, Period.id == Voucher.period_id)
                    .join(Subject, Subject.id == Entry.subject_id)
                    .where(*cond).limit(200))
            count = (select(func.count()).select_from(
                page.subquery()))
            totals = (select(Subject.id, func.count(Entry.id))
                      .join(Voucher, Voucher.id == Entry.voucher_id)
                      .join(Period, Period.id == Voucher.period_id)
                      .join(Subject, Subject.id == Entry.subject_id)
                      .where(*cond).group_by(Subject.id))
            timed(f"{kw_label}·明细页", lambda p=page: db.execute(p).all())
            timed(f"{kw_label}·计数", lambda c=count: db.scalar(c))
            timed(f"{kw_label}·逐科目合计", lambda t=totals: db.execute(t).all())

    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
