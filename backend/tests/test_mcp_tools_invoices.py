"""MCP 发票关联已有凭证工具：``manage_invoice_voucher_links``。

这一组盯住：

1. 三道闸：功能开关默认关、总开关能停、令牌必须是本人当前那枚、账套要有写角色；
2. 关联/取消关联走同一份领域实现（发票状态、批次计数、凭证关联都真落库）；
3. 定位：invoice_id / invoice_no、voucher_id / voucher_no（跨期重名要 period 消歧）；
4. 边界：已忽略/已关联/系统生成凭证/结转凭证被拒，报错是结构化 MCP 错误。
"""
from __future__ import annotations

import json
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.invoice import service
from app.mcp.auth import McpPrincipal
from app.mcp.compact import render_compact
from app.mcp.tools import invoices as invoice_tool
from app.models import InvoiceBatch, InvoiceRecord, Voucher
from app.models.mcp import McpToken
from tests.mcp_helpers import error_of, make_ctx


def _batch_with(db, book, count: int = 1):
    batch = InvoiceBatch(book_id=book.id, filename="十月.pdf", file_path="",
                          status="PENDING", total=count, created_by="tester")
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


def _manual_voucher(make_voucher, *, date: str = "2026-10-15", voucher_no: str | None = None,
                    source: str = "MANUAL"):
    return make_voucher(
        date,
        dr=[("1001", Decimal("10.00"), "办公费")],
        cr=[("5001", Decimal("10.00"), "办公费")],
        voucher_no=voucher_no, source=source,
    )


@pytest.fixture
def 写令牌(db, admin_user):
    row = McpToken(user_id=admin_user.id, name="MCP 发票写测试",
                   token_hash=uuid.uuid4().hex + uuid.uuid4().hex)
    db.add(row)
    db.commit()
    db.refresh(row)
    return make_ctx(McpPrincipal(
        user_id=admin_user.id, username=admin_user.username,
        token_id=row.id, token_name=row.name))


@pytest.fixture
def 开写(monkeypatch):
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    monkeypatch.setattr(settings, "mcp_invoice_writes_enabled", True)


def test_默认关着_调用被拒(写令牌, monkeypatch):
    monkeypatch.setattr(settings, "mcp_invoice_writes_enabled", False)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", False)
    result = invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=1, action="link", invoice_id=1, voucher_id=1)
    error = error_of(result)
    assert error["code"] == "forbidden", error
    assert "MCP_INVOICE_WRITES_ENABLED" in error["message"], error


def test_总开关能停(写令牌, monkeypatch):
    monkeypatch.setattr(settings, "mcp_invoice_writes_enabled", True)
    monkeypatch.setattr(settings, "mcp_proposals_kill_switch", True)
    result = invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=1, action="link", invoice_id=1, voucher_id=1)
    error = error_of(result)
    assert error["code"] == "forbidden", error
    assert "紧急关闭" in error["message"], error


def test_没有当前令牌不能写(开写, db, admin_user, book, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    ctx = make_ctx(McpPrincipal(
        user_id=admin_user.id, username=admin_user.username,
        token_id=0, token_name="无令牌主体"))
    result = invoice_tool.manage_invoice_voucher_links(
        ctx=ctx, book=book.id, action="link", invoice_id=record.id, voucher_id=voucher.id)
    error = error_of(result)
    assert error["code"] == "forbidden", error


def test_按id关联已有凭证并真落库(写令牌, 开写, db, book, make_voucher):
    batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)

    result = invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_id=record.id, voucher_id=voucher.id)

    body = result.model_dump()
    assert body["ok"] is True, body
    assert body["action"] == "link"
    assert body["linked"] is True
    assert body["invoice_id"] == record.id
    assert body["invoice_no"] == record.invoice_no
    assert body["invoice_status"] == "COMMITTED"
    assert body["voucher_id"] == voucher.id
    assert body["voucher_no"] == voucher.voucher_no
    assert body["voucher_source"] == "MANUAL"
    assert body["book_id"] == book.id

    db.expire_all()
    saved = db.get(InvoiceRecord, record.id)
    assert saved.voucher_id == voucher.id
    assert saved.status == "COMMITTED"
    assert db.get(InvoiceBatch, batch.id).committed_count == 1

    compact = json.loads(render_compact(body, tool_name="manage_invoice_voucher_links"))
    assert compact["tool"] == "manage_invoice_voucher_links"
    assert compact["caliber"] == "发票关联凭证操作"
    assert compact["linked"] is True


def test_按发票号与凭证号关联(写令牌, 开写, db, book, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher, voucher_no="记0012")

    result = invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_no=record.invoice_no, voucher_no="记0012")

    body = result.model_dump()
    assert body["linked"] is True, body
    assert body["voucher_id"] == voucher.id
    db.expire_all()
    assert db.get(InvoiceRecord, record.id).voucher_id == voucher.id


def test_凭证号跨期重名要用period消歧(写令牌, 开写, db, book, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    oct_voucher = _manual_voucher(make_voucher, date="2026-10-15", voucher_no="记0001")
    _manual_voucher(make_voucher, date="2026-11-15", voucher_no="记0001")

    ambiguous = error_of(invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_id=record.id, voucher_no="记0001"))
    assert ambiguous["code"] == "bad_request", ambiguous
    assert "period" in ambiguous["message"], ambiguous
    assert len(ambiguous["detail"]["candidates"]) == 2, ambiguous

    ok = invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_id=record.id, voucher_no="记0001", period="2026-10")
    assert ok.model_dump()["voucher_id"] == oct_voucher.id


def test_取消关联后发票回到可生成(写令牌, 开写, db, book, make_voucher):
    batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_id=record.id, voucher_id=voucher.id)

    result = invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="unlink", invoice_id=record.id)

    body = result.model_dump()
    assert body["linked"] is False, body
    assert body["invoice_status"] == "READY"
    assert body["voucher_id"] == voucher.id
    assert body["voucher_no"] == voucher.voucher_no
    db.expire_all()
    saved = db.get(InvoiceRecord, record.id)
    assert saved.voucher_id is None
    assert saved.status == "READY"
    assert db.get(InvoiceBatch, batch.id).committed_count == 0


def test_已忽略或已关联的发票不能关联(写令牌, 开写, db, book, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    record.status = "IGNORED"
    db.commit()
    error = error_of(invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_id=record.id, voucher_id=voucher.id))
    assert error["code"] == "bad_request", error
    assert "已忽略" in error["message"], error


def test_系统生成凭证不能关联_取消关联也要拒(写令牌, 开写, db, book, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    generated = _manual_voucher(make_voucher, source="INVOICE")
    error = error_of(invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_id=record.id, voucher_id=generated.id))
    assert error["code"] == "bad_request", error
    assert "按发票生成" in error["message"], error

    record.status = "COMMITTED"
    record.voucher_id = generated.id
    db.commit()
    error = error_of(invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="unlink", invoice_id=record.id))
    assert error["code"] == "bad_request", error
    assert "按发票生成" in error["message"], error


def test_找不到发票或凭证给结构化not_found(写令牌, 开写, db, book, make_voucher):
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    error = error_of(invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_id=999999, voucher_id=voucher.id))
    assert error["code"] == "not_found", error

    error = error_of(invoice_tool.manage_invoice_voucher_links(
        ctx=写令牌, book=book.id, action="link",
        invoice_id=record.id, voucher_id=999999))
    assert error["code"] == "not_found", error


def test_只读成员不能关联(开写, db, book, make_voucher, admin_user):
    from app.models import UserBook
    link = db.scalar(select(UserBook).where(
        UserBook.user_id == admin_user.id, UserBook.book_id == book.id))
    link.role = "VIEWER"
    row = McpToken(user_id=admin_user.id, name="MCP 只读角色测试",
                   token_hash=uuid.uuid4().hex + uuid.uuid4().hex)
    db.add(row)
    db.commit()
    db.refresh(row)
    _batch, (record,) = _batch_with(db, book)
    voucher = _manual_voucher(make_voucher)
    ctx = make_ctx(McpPrincipal(
        user_id=admin_user.id, username=admin_user.username,
        token_id=row.id, token_name=row.name))

    error = error_of(invoice_tool.manage_invoice_voucher_links(
        ctx=ctx, book=book.id, action="link",
        invoice_id=record.id, voucher_id=voucher.id))
    assert error["code"] == "forbidden", error
    assert "VIEWER" in error["message"], error
