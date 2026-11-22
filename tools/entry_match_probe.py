"""宿主 ``entry_match`` 那条查询的新旧形状对比（**只读**）。

旧形状：把「科目编码前缀」当字符串条件留在 join 里
    ``OR Subject.code LIKE 'code%'``
新形状：先把前缀解析成科目 id，再按 ``Entry.subject_id IN (...)`` 过滤，
并去掉那个只用来过滤、结果里没人用的 Subject join。

**按插件真实的调用样子测**：插件是每 4,000 条分录一批、每批带一个日期区间
去问宿主，所以这里也按批次切，逐批计时后求和 —— 那就是一次工作台构建里
``entry_match`` 这条能力的总账。

用法（生产机）::

    python3 entry_match_probe.py [book_id]
"""
from __future__ import annotations

import os
import sys
import time

BACKEND_ROOT = os.environ.get("CWQ_BACKEND_ROOT", "/www/wwwroot/acct.xins.live/backend")
os.chdir(BACKEND_ROOT)
sys.path.insert(0, BACKEND_ROOT)
sys.dont_write_bytecode = True   # 不往线上 backend 的 app 树下留 __pycache__

from sqlalchemy import or_, select, text  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.models import Book, Entry, Subject, Voucher  # noqa: E402

BATCH = 4000


def main() -> int:
    db = SessionLocal()
    wanted = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    books = db.scalars(select(Book).order_by(Book.id)).all()
    for book in books:
        if wanted and book.id != wanted:
            continue
        rows = db.scalar(text(
            "SELECT count(*) FROM entry WHERE book_id = :b"), {"b": book.id})
        if rows < 3000:
            continue
        codes = ["1002"]
        ids = db.scalars(select(Subject.id).where(
            Subject.book_id == book.id,
            or_(*[Subject.code.startswith(code) for code in codes]))).all()
        # 按插件那样分批：每批 4,000 条，批内日期区间就是那一批的起止。
        batches = db.execute(text("""
            SELECT e.id, v.voucher_date FROM entry e
            JOIN voucher v ON v.id = e.voucher_id
            WHERE e.book_id = :b ORDER BY v.voucher_date, e.id
        """), {"b": book.id}).all()
        windows = []
        for start in range(0, len(batches), BATCH):
            chunk = batches[start:start + BATCH]
            days = [row[1] for row in chunk]
            windows.append((min(days), max(days)))

        old_total = new_total = 0.0
        old_rows = new_rows = 0
        for lo, hi in windows:
            def timed(stmt):
                best = None
                count = 0
                for _ in range(3):
                    t0 = time.perf_counter()
                    got = db.execute(stmt).all()
                    took = (time.perf_counter() - t0) * 1000
                    best = took if best is None else min(best, took)
                    count = len(got)
                return best, count

            old, n1 = timed(
                select(Entry.id, Voucher.id, Subject.id)
                .join(Voucher, Voucher.id == Entry.voucher_id)
                .join(Subject, Subject.id == Entry.subject_id)
                .where(Voucher.book_id == book.id, Entry.book_id == book.id,
                       or_(*[Subject.code.startswith(code) for code in codes]),
                       Voucher.voucher_date >= lo, Voucher.voucher_date <= hi))
            new, n2 = timed(
                select(Entry.id, Voucher.id)
                .join(Voucher, Voucher.id == Entry.voucher_id)
                .where(Voucher.book_id == book.id, Entry.book_id == book.id,
                       Entry.subject_id.in_(ids),
                       Voucher.voucher_date >= lo, Voucher.voucher_date <= hi))
            old_total += old
            new_total += new
            old_rows += n1
            new_rows += n2
        print(f"== book {book.id}（分录 {rows}，{len(windows)} 批，"
              f"科目 id {len(ids)} 个）==")
        print(f"   旧形状（字符串前缀 + Subject join）：{old_total:.1f} ms，"
              f"{old_rows} 行")
        print(f"   新形状（科目 id + 去掉 Subject join）：{new_total:.1f} ms，"
              f"{new_rows} 行")
        assert old_rows == new_rows, "两边的行数不一样"
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
