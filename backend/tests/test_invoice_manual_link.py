"""把发票关联到已存在的凭证（手工录的凭证，不是按发票生成的）。

现实场景：实际入账时先手工录了凭证，后来才把发票传上来。这张发票不该再
生成一张重复凭证，而是把已有凭证当作它的入账依据。

这一组盯住的口径：

1. 关联后发票按「已入账」对待（status=COMMITTED 且 voucher_id 非空），
   批次计数与状态跟着走；
2. 只能关联本账套、非系统生成的凭证（INVOICE / CARRY_FORWARD 都不行）；
3. 已忽略、已关联的发票不能直接关联；
4. 取消关联后发票回到「可生成」，占着的流水放掉；
5. 删除已关联的凭证时，发票自动回到「可生成」（与生成凭证同一口径）；
6. 检索与批次序列化带上凭证号与凭证来源，界面能区分来源。
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.accounting import vouchers as voucher_service
from app.invoice import search, service
from app.models import InvoiceBatch, InvoiceRecord, Voucher


def _batch_with(db, book, count: int = 1, status: str = "PENDING"):
    batch = InvoiceBatch(book_id=book.id, filename="十月.pdf", file_path="",
                          status=status, total=count, created_by="tester")
    db.add(batch)
    db.flush()
    records = []
    for index in range(count):
        number = f"2441700000003333333{index}"
        record = InvoiceRecord(
            batch_id=batch.id, book_id=book.id, page_index=index,
            invoice_no=number, invoice_type="INPUT", status="READY",
            payload={
                "source_file": "十月.pdf",
                "meta": {"invoice_no": number, "issue_date": "2026-10-01",
                         "seller_name": "某供应商", "seller_tax_id": "91310000MA2AYXC79Y",
                         "buyer_name": "测试公司", "buyer_tax_id": "91420100MA1234567X",
                         "total_excl_tax": "10.00", "total_tax": "0.00",
                         "total_incl_tax": "10.00"},
                "lines": [{"name": "油", "display_name": "油",
                           "amount": "10.00", "tax": "0.00"}],
                "resolution": {"total": "10.00", "entries": [
                    {"subject_id": 1, "direction": "DEBIT", "amount": "10.00"},
                    {"subject_id": 2, "direction": "CREDIT", "amount": "10.00"},
                ]},
            },
        )
        db.add(record)
        db.flush()
        records.append(record)
    db.commit()
    return batch, records


def _manual_voucher(make_voucher, **kwargs):
    return make_voucher(
        "2026-10-15",
        dr=[("1001", Decimal("10.00"), "办公费")],
        cr=[("5001", Decimal("10.00"), "办公费")],
        **kwargs,
    )


def test_关联已有凭证后发票算已入账且批次计数跟着走(db, book, admin_user, make_voucher):
    batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)

    result = service.link_record_to_voucher(db, book.id, record.id, voucher.id, admin_user)

    db.refresh(record)
    db.refresh(batch)
    assert result["voucher_id"] == voucher.id
    assert result["voucher_no"] == voucher.voucher_no
    assert record.status == "COMMITTED"
    assert record.voucher_id == voucher.id
    assert batch.committed_count == 1
    assert batch.status == "COMMITTED"


def test_已记账的凭证也能关联(db, book, admin_user, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher, posted=True)

    service.link_record_to_voucher(db, book.id, record.id, voucher.id, admin_user)

    db.refresh(record)
    assert record.voucher_id == voucher.id
    assert record.status == "COMMITTED"


def test_一张凭证可以关联多张发票(db, book, admin_user, make_voucher):
    batch, records = _batch_with(db, book, count=2)
    voucher = _manual_voucher(make_voucher)

    service.link_record_to_voucher(db, book.id, records[0].id, voucher.id, admin_user)
    service.link_record_to_voucher(db, book.id, records[1].id, voucher.id, admin_user)

    db.refresh(batch)
    for record in records:
        db.refresh(record)
        assert record.voucher_id == voucher.id
        assert record.status == "COMMITTED"
    assert batch.committed_count == 2


def test_已忽略的发票不能关联(db, book, admin_user, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    record.status = "IGNORED"
    db.commit()
    voucher = _manual_voucher(make_voucher)

    with pytest.raises(ValueError, match="已忽略"):
        service.link_record_to_voucher(db, book.id, record.id, voucher.id, admin_user)


def test_已关联的发票不能重复关联(db, book, admin_user, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    first = _manual_voucher(make_voucher, voucher_no="记0001")
    second = _manual_voucher(make_voucher, voucher_no="记0002")
    service.link_record_to_voucher(db, book.id, record.id, first.id, admin_user)

    with pytest.raises(ValueError, match="已关联"):
        service.link_record_to_voucher(db, book.id, record.id, second.id, admin_user)


def test_系统按发票生成的凭证不能再关联其他发票(db, book, admin_user, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    generated = make_voucher(
        "2026-10-15",
        dr=[("1001", Decimal("10.00"), "办公费")],
        cr=[("5001", Decimal("10.00"), "办公费")],
        source="INVOICE",
    )

    with pytest.raises(ValueError, match="按发票生成"):
        service.link_record_to_voucher(db, book.id, record.id, generated.id, admin_user)


def test_结转损益凭证不能关联(db, book, admin_user, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    carry = make_voucher(
        "2026-10-15",
        dr=[("1001", Decimal("10.00"), "结转")],
        cr=[("5001", Decimal("10.00"), "结转")],
        source="CARRY_FORWARD",
    )

    with pytest.raises(ValueError, match="结转损益"):
        service.link_record_to_voucher(db, book.id, record.id, carry.id, admin_user)


def test_不能关联别的账套的凭证(db, book, admin_user, make_voucher):
    from app.invoice import service as invoice_service
    from tests.conftest import build_voucher_factory

    _batch, (record,) = _batch_with(db, book)
    # 另建一本账的凭证
    from app.models import Book, UserBook
    from app.accounting.periods import create_periods
    from app.accounting.years import ensure_book_year
    from app.seed.chart_of_accounts import install_chart
    from datetime import datetime, timezone

    other = Book(company_name="别家", name="别家账套", start_year=2026, start_month=1)
    db.add(other)
    db.flush()
    create_periods(db, other)
    install_chart(db, other.id)
    by = ensure_book_year(db, other, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    db.add(UserBook(user_id=admin_user.id, book_id=other.id, role="OWNER"))
    db.commit()
    other_voucher = build_voucher_factory(db, other, admin_user)(
        "2026-10-15",
        dr=[("1001", Decimal("10.00"), "办公费")],
        cr=[("5001", Decimal("10.00"), "办公费")],
    )

    with pytest.raises(invoice_service.LinkTargetNotFound):
        service.link_record_to_voucher(db, book.id, record.id, other_voucher.id, admin_user)


def test_取消关联后发票回到可生成(db, book, admin_user, make_voucher):
    batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    service.link_record_to_voucher(db, book.id, record.id, voucher.id, admin_user)

    service.unlink_record_from_voucher(db, book.id, record.id, admin_user)

    db.refresh(record)
    db.refresh(batch)
    assert record.voucher_id is None
    assert record.status == "READY"
    assert batch.committed_count == 0
    assert batch.status == "PENDING"


def test_删除已关联的凭证后发票自动回到可生成(db, book, admin_user, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    service.link_record_to_voucher(db, book.id, record.id, voucher.id, admin_user)

    voucher_service.delete_voucher(db, voucher, admin_user)

    db.refresh(record)
    assert record.voucher_id is None
    assert record.status == "READY"


def test_检索结果带凭证号与凭证来源(db, book, admin_user, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    service.link_record_to_voucher(db, book.id, record.id, voucher.id, admin_user)

    result = search.search_records(db, book.id, invoice_no=record.invoice_no)

    row = result["items"][0]
    assert row["voucher_id"] == voucher.id
    assert row["voucher_no"] == voucher.voucher_no
    assert row["voucher_source"] == "MANUAL"


def test_批次序列化带凭证号与凭证来源(db, book, admin_user, make_voucher):
    batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    service.link_record_to_voucher(db, book.id, record.id, voucher.id, admin_user)

    rows = service.serialize_records(db, batch, [record])

    assert rows[0]["voucher_no"] == voucher.voucher_no
    assert rows[0]["voucher_source"] == "MANUAL"


def test_接口关联与取消关联(client, auth, db, book, admin_user, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    base = f"/api/books/{book.id}/invoices/records/{record.id}/voucher"

    r = client.post(base, json={"voucher_id": voucher.id}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["voucher_id"] == voucher.id
    db.refresh(record)
    assert record.voucher_id == voucher.id

    r = client.delete(base, headers=auth)
    assert r.status_code == 200, r.text
    db.refresh(record)
    assert record.voucher_id is None
    assert record.status == "READY"


def test_接口对不存在的凭证返回404(client, auth, db, book):
    _batch, (record,) = _batch_with(db, book)
    base = f"/api/books/{book.id}/invoices/records/{record.id}/voucher"

    r = client.post(base, json={"voucher_id": 999999}, headers=auth)
    assert r.status_code == 404, r.text
