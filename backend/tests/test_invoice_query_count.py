"""发票批次预览与确认：科目查询不能随规则数或发票数增长。"""
from __future__ import annotations

import pytest
from sqlalchemy import event, select

from app.core.db import engine
from app.invoice import service
from app.invoice.service import BatchConflict
from app.models import InvoiceBatch, InvoiceRecord, InvoiceRule, Voucher


def _capture_queries(fn):
    subjects: list[str] = []
    periods: list[str] = []
    number_scans: list[str] = []
    invoice_number_queries: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _on_sql(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if "FROM subject" in statement:
            subjects.append(statement)
        if "FROM period" in statement:
            periods.append(statement)
        if "substring" in statement:
            number_scans.append(statement)
        if "invoice_record.invoice_no IS NOT NULL" in statement:
            invoice_number_queries.append(statement)

    try:
        result = fn()
    finally:
        event.remove(engine, "before_cursor_execute", _on_sql)
    return result, subjects, periods, number_scans, invoice_number_queries


def _configured_batch(db, book, subjects, admin_user, count: int = 6):
    service.save_config(db, book.id, {
        "taxpayer_id": "91420100MA1234567X",
        "input_credit_subject_id": subjects["1002"].id,
        "input_fallback_subject_id": subjects["560201"].id,
    })
    for index in range(count):
        db.add(InvoiceRule(
            book_id=book.id,
            match_type="PROJECT",
            invoice_type="BOTH",
            keyword=f"不该命中的规则{index}",
            subject_id=subjects["560201"].id,
            priority=index,
            active=True,
        ))
    batch = InvoiceBatch(
        book_id=book.id,
        filename="批量发票.pdf",
        file_path="",
        status="PENDING",
        total=count,
        created_by=admin_user.username,
    )
    db.add(batch)
    db.flush()
    for index in range(count):
        number = f"24417000000044444{index}"
        db.add(InvoiceRecord(
            batch_id=batch.id,
            book_id=book.id,
            page_index=index,
            invoice_no=number,
            invoice_type="INPUT",
            status="PENDING",
            payload={
                "meta": {
                    "invoice_no": number,
                    "issue_date": "2026-10-01",
                    "seller_name": "某供应商",
                    "seller_tax_id": "91310000MA2AYXC79Y",
                    "buyer_name": "测试公司",
                    "buyer_tax_id": "91420100MA1234567X",
                    "total_excl_tax": "10.00",
                    "total_tax": "0.00",
                    "total_incl_tax": "10.00",
                },
                "lines": [{
                    "name": "油",
                    "display_name": "油",
                    "amount": "10.00",
                    "tax": "0.00",
                }],
            },
        ))
    db.commit()
    return batch


def test_批量预览合并规则科目与年度映射查询(
        db, book, subjects, admin_user):
    batch = _configured_batch(db, book, subjects, admin_user)
    service.preview_batch(db, batch)

    preview, subjects_seen, periods_seen, _, _ = _capture_queries(
        lambda: service.preview_batch(db, batch))

    assert preview["ready_count"] == 6
    # 默认科目、全部规则科目、同名往来科目各查一次；最后回传结果时批量补
    # 一次科目名称。期间查询一次用于入账日期，另一次用于整批判重；旧实现
    # 每条规则、每张发票的年度映射会各查科目，入账日期还会逐张查期间。
    assert len(subjects_seen) == 4, subjects_seen
    assert len(periods_seen) == 2, periods_seen


def test_批量确认生成复用预加载科目(
        db, book, subjects, admin_user):
    batch = _configured_batch(db, book, subjects, admin_user)
    assert service.preview_batch(db, batch)["ready_count"] == 6

    result, subjects_seen, periods_seen, number_scans, invoice_number_queries = (
        _capture_queries(lambda: service.commit_batch(db, batch, admin_user)))

    assert result["created"] == 6
    # 六张凭证共用一次按 id 取科目；同年度无需再搬科目表，凭证校验直接复用。
    assert len(subjects_seen) == 1, subjects_seen
    assert len(periods_seen) == 1, periods_seen
    # 六张自动发号凭证只读一次期间主前缀、一次当前最大号；后续本地递增，
    # 唯一约束仍负责发现并发撞号并刷新基准。
    assert len(number_scans) == 2, number_scans
    assert len(invoice_number_queries) == 1, invoice_number_queries
    assert "invoice_record.invoice_no IN" in invoice_number_queries[0]
    assert db.scalar(select(Voucher.id).where(
        Voucher.book_id == book.id).limit(1)) is not None


def test_批量确认用常数条更新认领并回写整批发票(db, book, subjects, admin_user):
    batch = _configured_batch(db, book, subjects, admin_user, count=8)
    assert service.preview_batch(db, batch)["ready_count"] == 8
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith("UPDATE INVOICE_RECORD"):
            statements.append(statement)

    try:
        result = service.commit_batch(db, batch, admin_user)
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert result["created"] == 8
    assert len(statements) == 2, statements
    assert all("%(invoice_record_id)s" not in sql for sql in statements)
    assert all("RETURNING invoice_record.id" in sql for sql in statements)


def test_整批认领遇到不可生成的记录拒绝并回滚(db, book, subjects, admin_user):
    batch = _configured_batch(db, book, subjects, admin_user, count=2)
    assert service.preview_batch(db, batch)["ready_count"] == 2
    records = list(db.scalars(select(InvoiceRecord).where(
        InvoiceRecord.batch_id == batch.id).order_by(InvoiceRecord.id)).all())
    records[1].status = "IGNORED"
    db.commit()

    with pytest.raises(BatchConflict):
        service._claim_records_for_commit(db, records)
    db.rollback()

    db.expire_all()
    statuses = list(db.scalars(select(InvoiceRecord.status).where(
        InvoiceRecord.batch_id == batch.id).order_by(InvoiceRecord.id)).all())
    assert statuses == ["READY", "IGNORED"]
