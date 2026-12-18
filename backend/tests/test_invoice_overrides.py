"""人工覆盖项要真的生效：落库的逐项科目、排除的明细行（审查 F21 / F24）。

两条都不是「界面显示不对」，而是下一次重算/确认生成时整批被拦：

* F21：落库的逐项科目在下一次**不带覆盖项**的重算里被判成「无效科目」；
* F24：``exclude_lines`` 排除了明细行，结算分录却仍按票面全额记 —— 借贷不平。
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.invoice import service
from app.models import InvoiceBatch, InvoiceRecord


def _config(db, book, subjects):
    service.save_config(db, book.id, {
        "taxpayer_id": "91420100MA1234567X",
        "input_credit_subject_id": subjects["1002"].id,
        "input_fallback_subject_id": subjects["560201"].id,
    })


def _batch_with(db, book, lines, *, base="10.00", tax="0.60", total="10.60"):
    batch = InvoiceBatch(book_id=book.id, filename="十月.pdf", file_path="",
                         status="PENDING", total=1, created_by="tester")
    db.add(batch)
    db.flush()
    record = InvoiceRecord(
        batch_id=batch.id, book_id=book.id, page_index=0,
        invoice_no="24417000000033333331", invoice_type="INPUT", status="PENDING",
        payload={
            "meta": {"invoice_no": "24417000000033333331", "issue_date": "2026-10-01",
                     "seller_name": "某供应商", "seller_tax_id": "91310000MA2AYXC79Y",
                     "buyer_name": "测试公司", "buyer_tax_id": "91420100MA1234567X",
                     "total_excl_tax": base, "total_tax": tax,
                     "total_incl_tax": total},
            "lines": lines,
        },
    )
    db.add(record)
    db.flush()
    return batch, record


def test_落库的逐项科目重算后仍然有效(db, book, subjects):
    """刷新页面后不带覆盖项重算：上次挑的逐项科目不该被判成「无效科目」。

    原先只把**这次请求**里的覆盖科目加载进 ``subjects``；落库的覆盖项在
    后面合并回来时，逐项科目不在 ``subjects`` 里 → 整张票变红、确认生成
    被整批拦下（F21）。
    """
    _config(db, book, subjects)
    batch, record = _batch_with(db, book, [
        {"name": "油", "display_name": "油", "amount": "10.00", "tax": "0.60"},
    ])
    chosen = subjects["560203"].id
    first = service.preview_batch(db, batch, {
        str(record.id): {"line_subjects": {"0": chosen}},
    })
    assert first["invoices"][0]["status"] == "READY", first["invoices"][0]["errors"]
    assert first["invoices"][0]["resolution"]["line_resolution"][0]["subject_id"] == chosen

    # 刷新页面后前端 overrides 为空，自动重算不带任何覆盖项。
    second = service.preview_batch(db, batch, {})

    row = second["invoices"][0]
    assert row["status"] == "READY", row["errors"]
    assert row["resolution"]["line_resolution"][0]["subject_id"] == chosen, \
        "落库的逐项科目在重算时被丢了"


def test_排除行后金额税额从票面合计里扣掉():
    """纯函数口径：排除行的不含税额/税额/价税合计都不再入账。"""
    base, tax, total = service._booked_totals(
        {"total_excl_tax": "15.00", "total_tax": "0.90", "total_incl_tax": "15.90"},
        [{"amount": "10.00", "tax": "0.60"},
         {"amount": "5.00", "tax": "0.30"}],
        {0},
    )
    assert (base, tax, total) == (
        Decimal("5.00"), Decimal("0.30"), Decimal("5.30"))


def test_人工排除行号容错Unicode与超长数字():
    override = {
        "exclude_lines": [0, "1", "²", "9" * 5000, None, "不是行号", True],
    }

    assert service._excluded_line_indexes(override) == {0, 1}


def test_落库覆盖项的脏科目编号自动剔除(db, book, subjects):
    chosen = subjects["560203"].id
    invalid = [float("inf"), float("nan"), 10**30, True, "不是编号"]
    record = SimpleNamespace(id=1, payload={
        "resolution": {"overrides": {
            "tax_subject_id": invalid[0],
            "settlement_subject_id": invalid[2],
            "line_subjects": {
                **{str(i): value for i, value in enumerate(invalid)},
                "9": chosen,
            },
        }},
    })

    saved = service._saved_overrides_by_record(db, book.id, [record])

    assert saved[1] == {"line_subjects": {"9": chosen}}


@pytest.mark.parametrize(
    "bad_override",
    [
        {"tax_subject_id": float("inf")},
        {"settlement_subject_id": 10**30},
        {"line_subjects": {"0": "²"}},
        {"line_subjects": "不是对象"},
    ],
)
def test_损坏的传入覆盖项明确拒绝而不是变成内部异常(
        db, book, subjects, bad_override):
    _config(db, book, subjects)
    batch, record = _batch_with(db, book, [
        {"name": "油", "display_name": "油", "amount": "10.00", "tax": "0.60"},
    ])

    with pytest.raises(ValueError):
        service.preview_batch(db, batch, {str(record.id): bad_override})


def test_排除明细行后按剩余金额记账而不是票面全额(db, book, subjects):
    """排除一行后借贷要平：结算分录不能继续记票面全额（F24）。"""
    _config(db, book, subjects)
    batch, record = _batch_with(db, book, [
        {"name": "油", "display_name": "油", "amount": "10.00", "tax": "0.60"},
        {"name": "纸", "display_name": "纸", "amount": "5.00", "tax": "0.30"},
    ], base="15.00", tax="0.90", total="15.90")

    preview = service.preview_batch(db, batch, {
        str(record.id): {"exclude_lines": [0]},
    })

    row = preview["invoices"][0]
    assert row["status"] == "READY", row["errors"]
    assert row["resolution"]["base"] == "5.00"
    assert row["resolution"]["tax"] == "0.30"
    assert row["resolution"]["total"] == "5.30"
    debit = sum((Decimal(entry["amount"]) for entry in row["resolution"]["entries"]
                 if entry["direction"] == "DEBIT"), Decimal("0"))
    credit = sum((Decimal(entry["amount"]) for entry in row["resolution"]["entries"]
                  if entry["direction"] == "CREDIT"), Decimal("0"))
    assert debit == credit == Decimal("5.30"), (debit, credit)
