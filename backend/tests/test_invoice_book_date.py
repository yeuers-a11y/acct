"""「入账时间」：这张票记到哪一天。

默认是**开票时间** —— 跟过去完全一样（制证时凭证日期就是开票日期）。
手工改了就按改的来：跨月收付款时，账要记在钱动的那天，凭证日期跟着走。

这一组盯三件事：

1. **默认不变**：没改过就是开票日期，凭证日期还是它。
2. **改了就生效**：凭证的日期按入账时间走。
3. **坏日期不拖垮整批**：入账时间落在没开立的月份、或那期已结账时，
   是**这一张**标红等人改，不是整批预览炸掉（``create_voucher`` 抛的
   「会计期间不存在」会让几十张本来没问题的凭证陪着白干）。
"""
from __future__ import annotations

from sqlalchemy import select

from app.invoice import service
from app.models import InvoiceBatch, InvoiceRecord, Period, Voucher


def _config(db, book, subjects):
    service.save_config(db, book.id, {
        "taxpayer_id": "91420100MA1234567X",
        "input_credit_subject_id": subjects["1002"].id,
        "input_fallback_subject_id": subjects["560201"].id,
    })


def _batch_with(db, book, count: int = 1):
    batch = InvoiceBatch(book_id=book.id, filename="十月.pdf", file_path="",
                          status="PENDING", total=count, created_by="tester")
    db.add(batch)
    db.flush()
    for index in range(count):
        number = f"2441700000003333333{index}"
        record = InvoiceRecord(
            batch_id=batch.id, book_id=book.id, page_index=index,
            invoice_no=number, invoice_type="INPUT", status="PENDING",
            payload={
                "meta": {"invoice_no": number, "issue_date": "2026-10-01",
                         "seller_name": "某供应商", "seller_tax_id": "91310000MA2AYXC79Y",
                         "buyer_name": "测试公司", "buyer_tax_id": "91420100MA1234567X",
                         "total_excl_tax": "10.00", "total_tax": "0.00",
                         "total_incl_tax": "10.00"},
                "lines": [{"name": "油", "display_name": "油",
                           "amount": "10.00", "tax": "0.00"}],
            },
        )
        db.add(record)
        db.flush()
    return batch


def _vouchers(db, book):
    return db.scalars(select(Voucher).where(Voucher.book_id == book.id)).all()


def test_默认入账时间是开票日期(db, book, subjects, admin_user):
    _config(db, book, subjects)
    batch = _batch_with(db, book, 1)
    preview = service.preview_batch(db, batch)
    row = preview["invoices"][0]
    assert row["resolution"]["book_date"] == "2026-10-01", row["resolution"]
    assert row["resolution"]["book_date_mode"] == "ISSUE", row["resolution"]

    service.commit_batch(db, batch, admin_user)
    vouchers = _vouchers(db, book)
    assert len(vouchers) == 1
    assert vouchers[0].voucher_date.isoformat() == "2026-10-01"


def test_开票日期带尾缀不能截成有效日期(db, book, subjects):
    _config(db, book, subjects)
    batch = _batch_with(db, book, 1)
    record = batch.invoices[0]
    record.payload = {
        **record.payload,
        "meta": {**record.payload["meta"], "issue_date": "2026-10-01junk"},
    }
    db.flush()

    preview = service.preview_batch(db, batch)
    row = preview["invoices"][0]
    assert row["status"] == "REJECTED", row
    assert any("开票日期" in error for error in row["errors"]), row["errors"]


def test_发票导出不把带尾缀日期写成日期格():
    from app.invoice.export import _date

    assert _date("2026-10-01junk") == "2026-10-01junk"
    assert _date("2026-10-01").isoformat() == "2026-10-01"


def test_改入账时间后凭证记在那一天(db, book, subjects, admin_user):
    _config(db, book, subjects)
    batch = _batch_with(db, book, 1)
    record = batch.invoices[0]
    preview = service.preview_batch(db, batch, {
        str(record.id): {"book_date": "2026-11-05", "book_date_mode": "CUSTOM"},
    })
    row = preview["invoices"][0]
    assert row["resolution"]["book_date"] == "2026-11-05", row["resolution"]
    assert row["resolution"]["book_date_mode"] == "CUSTOM", row["resolution"]

    service.commit_batch(db, batch, admin_user)
    vouchers = _vouchers(db, book)
    assert len(vouchers) == 1
    assert vouchers[0].voucher_date.isoformat() == "2026-11-05", vouchers[0].voucher_date


def test_改回开票时间后凭证日期跟着回去(db, book, subjects, admin_user):
    """「开票时间」是**默认值**，不是一个要单独记的日期。

    所以切回去时覆盖项里存的是空串 —— 服务端把落库的覆盖项与新传的合并
    （落库的垫底），删键是删不掉的。
    """
    _config(db, book, subjects)
    batch = _batch_with(db, book, 1)
    record = batch.invoices[0]
    service.preview_batch(db, batch, {
        str(record.id): {"book_date": "2026-11-05", "book_date_mode": "CUSTOM"},
    })
    preview = service.preview_batch(db, batch, {
        str(record.id): {"book_date": "", "book_date_mode": "ISSUE"},
    })
    row = preview["invoices"][0]
    assert row["resolution"]["book_date"] == "2026-10-01", row["resolution"]
    assert row["resolution"]["book_date_mode"] == "ISSUE", row["resolution"]


def test_入账时间落在没开立的月份时这一张标红(db, book, subjects):
    """账套只有 2026 年的期间：选到 2027 年 3 月是**这一张**的事。

    整批预览不能因此炸掉 —— 炸掉的话，另外那几张本来没问题的票也得
    陪着一起重传。
    """
    _config(db, book, subjects)
    batch = _batch_with(db, book, 2)
    records = sorted(batch.invoices, key=lambda r: r.page_index)
    preview = service.preview_batch(db, batch, {
        str(records[0].id): {"book_date": "2027-03-05", "book_date_mode": "CUSTOM"},
    })
    rows = {row["id"]: row for row in preview["invoices"]}
    bad = rows[records[0].id]
    assert bad["status"] == "REJECTED", bad
    assert any("会计期间" in error for error in bad["errors"]), bad["errors"]
    # 另一张不受影响，照样可生成。
    assert rows[records[1].id]["status"] == "READY", rows[records[1].id]


def test_入账时间落在已结账的期间时这一张标红(db, book, subjects):
    _config(db, book, subjects)
    batch = _batch_with(db, book, 1)
    record = batch.invoices[0]
    period = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == 2026, Period.month == 11))
    period.locked = True
    db.commit()

    preview = service.preview_batch(db, batch, {
        str(record.id): {"book_date": "2026-11-05", "book_date_mode": "CUSTOM"},
    })
    row = preview["invoices"][0]
    assert row["status"] == "REJECTED", row
    assert any("已结账" in error for error in row["errors"]), row["errors"]


def test_开票日期本身落在已结账的期间时也标红(db, book, subjects):
    """默认口径（开票时间）也要查一遍。

    不查的话：预览说「可生成」，点「确认生成」才炸 —— 而那一炸是**整批
    回滚**（``create_voucher`` 抛「已结账，不能新增凭证」），几十张本来
    没问题的凭证陪着这一张白干。标红在这里，改个入账时间就能过。
    """
    _config(db, book, subjects)
    batch = _batch_with(db, book, 1)
    period = db.scalar(select(Period).where(
        Period.book_id == book.id, Period.year == 2026, Period.month == 10))
    period.locked = True
    db.commit()

    preview = service.preview_batch(db, batch)
    row = preview["invoices"][0]
    assert row["status"] == "REJECTED", row
    assert any("已结账" in error for error in row["errors"]), row["errors"]


def test_开票日期落在没开立的月份时标红而不是整批报错(db, book, subjects):
    """开票日期在 2027 年 3 月（这个账套只开到 2026 年 12 月）。

    以前这里是**整批** 400（``_year_of`` 找不到期间就抛），一张怪票把
    整批预览搞挂。现在是**这一张**标红。
    """
    _config(db, book, subjects)
    batch = _batch_with(db, book, 2)
    records = sorted(batch.invoices, key=lambda r: r.page_index)
    records[0].payload = {**records[0].payload, "meta": {
        **records[0].payload["meta"], "issue_date": "2027-03-05"}}
    db.flush()

    preview = service.preview_batch(db, batch)
    rows = {row["id"]: row for row in preview["invoices"]}
    bad = rows[records[0].id]
    assert bad["status"] == "REJECTED", bad
    assert any("会计期间" in error for error in bad["errors"]), bad["errors"]
    assert rows[records[1].id]["status"] == "READY", rows[records[1].id]


def test_入账时间不是有效日期时报出来(db, book, subjects):
    _config(db, book, subjects)
    batch = _batch_with(db, book, 1)
    record = batch.invoices[0]
    preview = service.preview_batch(db, batch, {
        str(record.id): {"book_date": "不是日期", "book_date_mode": "CUSTOM"},
    })
    row = preview["invoices"][0]
    assert row["status"] == "REJECTED", row
    assert any("入账时间" in error for error in row["errors"]), row["errors"]


def test_改一张只重算这一张(db, book, subjects):
    """服务端只重算这一张：别的记录上还没确认的改动不跟着落库。"""
    _config(db, book, subjects)
    batch = _batch_with(db, book, 2)
    records = sorted(batch.invoices, key=lambda r: r.page_index)
    service.preview_batch(db, batch)
    result = service.preview_record(db, batch, records[0], {
        str(records[0].id): {"book_date": "2026-11-05", "book_date_mode": "CUSTOM"},
    })
    rows = {row["id"]: row for row in result["invoices"]}
    assert rows[records[0].id]["resolution"]["book_date"] == "2026-11-05"
    # 另一张没被重算：它的覆盖项是空的。
    other = records[1].payload["resolution"]["overrides"]
    assert "book_date" not in other, other
