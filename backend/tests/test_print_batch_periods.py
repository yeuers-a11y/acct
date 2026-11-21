"""批量打印：一次印多个会计期间的凭证（用户 2026-11-21 批注）。

「批量打印」页面勾几个月的会计期间，就把这几个月的凭证一次印完。
三条判据：

1. **勾了哪几个月就印哪几个月** —— 中间没勾的月份不许顺带印出来
   （按区间取数就会把中间那个月一起印了）；
2. 期间 id **不是授权凭据**：别家账套的期间拿来 → 404；
3. 编号写坏 → 422。
"""
from app.models import Book


def _print(client, auth, book, **params):
    return client.get(f"/api/books/{book.id}/print/vouchers.html",
                      params=params, headers=auth)


def _voucher(make_voucher, db, date: str, summary: str):
    make_voucher(date, dr=[("1001", 100, summary)], cr=[("5001", 100, summary)],
                 posted=True)
    db.commit()


def test_勾两个期间_这两个月的凭证都印出来_没勾的那个月不跟着印(
        client, auth, db, book, make_voucher, periods):
    _voucher(make_voucher, db, "2026-01-05", "一月单据")
    _voucher(make_voucher, db, "2026-02-05", "二月单据")
    _voucher(make_voucher, db, "2026-03-05", "三月单据")

    r = _print(client, auth, book,
               period_ids=f"{periods[1].id},{periods[3].id}")
    assert r.status_code == 200, r.text
    html = r.text
    assert "一月单据" in html, "1 月的凭证没印出来"
    assert "三月单据" in html, "3 月的凭证没印出来"
    assert "二月单据" not in html, "2 月没勾，凭证却跟着印出来了"


def test_单个月份也能照印_与原来按期间打印是一个口径(
        client, auth, db, book, make_voucher, periods):
    _voucher(make_voucher, db, "2026-01-05", "一月单据")
    _voucher(make_voucher, db, "2026-02-05", "二月单据")

    by_ids = _print(client, auth, book, period_ids=f"{periods[1].id}")
    assert by_ids.status_code == 200, by_ids.text
    assert "一月单据" in by_ids.text and "二月单据" not in by_ids.text

    by_period = _print(client, auth, book, period_id=periods[1].id)
    assert by_period.status_code == 200, by_period.text
    assert "一月单据" in by_period.text and "二月单据" not in by_period.text


def test_别家账套的期间印不出来_404(client, auth, db, book, periods):
    from app.accounting.periods import create_periods
    from app.models import Period
    from sqlalchemy import select

    other = Book(company_name="别家公司", name="别家账套",
                 start_year=2026, start_month=1)
    db.add(other)
    db.flush()
    create_periods(db, other)
    db.commit()
    other_period = db.scalars(
        select(Period).where(Period.book_id == other.id)).first()

    r = _print(client, auth, book, period_ids=str(other_period.id))
    assert r.status_code == 404, r.text


def test_编号写坏_422(client, auth, book):
    assert _print(client, auth, book, period_ids="abc").status_code == 422
    assert _print(client, auth, book, period_ids="").status_code == 422
    assert _print(client, auth, book, period_ids="0").status_code == 422
