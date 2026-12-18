"""发票异常明细的导出。

**导出的是什么。** 这一批**还没入账**的发票：未入账、有问题（异常）、
可能重复记账、已忽略，用「分类」一列区分。口径写在
``app/invoice/export.py`` 的模块说明里 —— 那一段是这套导出的**唯一出处**。

这一组盯三件事：

1. **导出的是还没入账的那些** —— 已入账的发票不在里面（它已经是历史，
   不是待办）；判据是**有没有凭证**，不是状态写的什么；
2. **分类要准**：一张票一个说法，异常与可能重复记账可以同时成立；
3. **发票号码是文本格** —— 全电发票的号码是 20 位数字，写成数值格会被
   Excel 变成 2.6342E+18；用户拿着那个号码回检索页找不到票，这份导出就废了。
"""
from __future__ import annotations

import io
from datetime import date
from urllib.parse import unquote

import openpyxl

from app.invoice import export as invoice_export
from app.models import InvoiceBatch, InvoiceRecord

#: 全电发票的号码就是这么长（20 位）。
LONG_NO = "26342000017048832761"


def _batch(db, book, filename: str = "六月_2.pdf") -> InvoiceBatch:
    batch = InvoiceBatch(book_id=book.id, filename=filename, file_path="",
                          status="PENDING", total=0, created_by="tester")
    db.add(batch)
    db.flush()
    # **要提交**：接口走的是另一个会话，看不到这个会话里没提交的批次。
    db.commit()
    return batch


def _record(db, book, batch, *, page_index: int, invoice_no: str,
            status: str = "READY", errors: list[str] | None = None,
            total: str = "100.00", resolution: dict | None = None,
            voucher_id: int | None = None, issue_date: str = "2026-10-01",
            invoice_type: str = "INPUT", seller: str = "某供应商",
            buyer: str = "测试公司",
            lines: list[dict] | None = None) -> InvoiceRecord:
    record = InvoiceRecord(
        batch_id=batch.id, book_id=book.id, page_index=page_index,
        invoice_no=invoice_no, issue_date=date.fromisoformat(issue_date),
        invoice_type=invoice_type, status=status, errors=list(errors or []),
        voucher_id=voucher_id,
        payload={
            "meta": {"invoice_no": invoice_no, "issue_date": issue_date,
                     "seller_name": seller, "buyer_name": buyer,
                     "total_excl_tax": total, "total_tax": "0.00",
                     "total_incl_tax": total},
            "lines": lines or [{"name": "粮油米面", "display_name": "粮油米面",
                                "amount": total, "tax": "0.00"}],
            "resolution": resolution or {},
        },
    )
    db.add(record)
    db.flush()
    return record


def _settlement(subjects, amount: str = "100.00") -> dict:
    """进项票的结算分录：贷 银行存款。判重要用到它（见 duplicates.py）。"""
    return {"total": amount, "entries": [
        {"direction": "CREDIT", "amount": amount, "subject_id": subjects["1002"].id},
    ]}


def _export(client, book, batch, auth):
    r = client.get(f"/api/books/{book.id}/invoices/batches/{batch.id}/exceptions.xlsx",
                   headers=auth)
    assert r.status_code == 200, r.text
    return openpyxl.load_workbook(io.BytesIO(r.content)).active


def _rows(ws) -> list[dict]:
    headers = [cell.value for cell in ws[3]]
    rows = []
    for values in ws.iter_rows(min_row=4, values_only=True):
        if values[0] is None:
            continue
        rows.append(dict(zip(headers, values)))
    return rows


def _five_records(db, book, subjects, make_voucher):
    """五种发票各一张：未入账、异常、可能重复记账、已忽略、已入账。"""
    # 账上那笔「同额分录」：**不能**是本批次自己生成的凭证 ——
    # 判重要把本批自己生成的凭证排除掉（同批两张同额票不是重复记账）。
    voucher = make_voucher("2026-10-05", dr=[("560201", 100, "油")],
                            cr=[("1002", 100, "付油款")])
    # 「已入账」那张票挂在**另一张**凭证上（金额也不同，免得它也撞上判重）。
    booked_voucher = make_voucher("2026-09-05", dr=[("560201", 50, "米")],
                                  cr=[("1002", 50, "付米款")])
    batch = _batch(db, book)
    records = {
        "plain": _record(db, book, batch, page_index=0, invoice_no=LONG_NO),
        "bad": _record(db, book, batch, page_index=1,
                        invoice_no="2441700000003333333001",
                        status="REJECTED", errors=["结算科目没选"]),
        "duplicate": _record(db, book, batch, page_index=2,
                              invoice_no="2441700000003333333002",
                              resolution=_settlement(subjects)),
        "ignored": _record(db, book, batch, page_index=3,
                            invoice_no="2441700000003333333003", status="IGNORED"),
        "booked": _record(db, book, batch, page_index=4,
                          invoice_no="2441700000003333333004", status="COMMITTED",
                          voucher_id=booked_voucher.id),
    }
    db.commit()
    return batch, records


def test_导出的是还没入账的那些(db, book, subjects, make_voucher, client, auth):
    """已入账的发票是历史，不是待办 —— 不该出现在异常明细里。"""
    batch, records = _five_records(db, book, subjects, make_voucher)

    rows = _rows(_export(client, book, batch, auth))

    numbers = [row["发票号码"] for row in rows]
    assert LONG_NO in numbers, rows
    assert records["booked"].invoice_no not in numbers, "已入账的发票不该在待办里"
    assert len(rows) == 4, rows


def test_脏页数在导出里仍按一页显示(db, book, client, auth):
    batch = _batch(db, book)
    record = _record(db, book, batch, page_index=0, invoice_no=LONG_NO)
    record.payload = {**record.payload, "page_span": "abc"}
    db.commit()

    rows = _rows(_export(client, book, batch, auth))
    assert rows[0]["页码"] == "1", rows


def test_快照结构脏数据仍能导出(db, book, client, auth):
    """脏结构不能把整份异常明细拖成 500；合法的那一行仍按原序号显示。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, page_index=0, invoice_no=LONG_NO)
    record.payload = {
        "meta": "不是对象",
        "lines": [
            None,
            {"name": "粮油米面", "display_name": "粮油米面", "amount": "100.00"},
        ],
        "resolution": {
            "total": "100.00",
            "entries": ["坏分录"],
            "line_amounts": "不是对象",
            "line_resolution": ["坏项", {"line_index": 1, "excluded": False}],
        },
    }
    db.commit()

    rows = _rows(_export(client, book, batch, auth))

    assert len(rows) == 1, rows
    assert rows[0]["发票号码"] == LONG_NO, rows[0]
    assert rows[0]["价税合计"] == 100, rows[0]
    assert rows[0]["发票项目"] == "粮油米面 100.00", rows[0]


def test_无穷排除行号不会破坏发票项目导出():
    row = {
        "lines": [{"name": "粮油米面", "display_name": "粮油米面",
                   "amount": "100.00"}],
        "resolution": {
            "line_amounts": {"0": "100.00"},
            "line_resolution": [
                {"line_index": float("inf"), "excluded": True},
            ],
        },
    }

    assert invoice_export._items(row) == "粮油米面 100.00"


def test_错误字段脏元素仍能导出(db, book, client, auth):
    """错误原因里有非字符串元素时只保留可展示文字，别让导出 join 炸成 500。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, page_index=0, invoice_no=LONG_NO,
                     status="REJECTED")
    record.errors = ["缺少发票号", None, {"detail": "坏"}, 42]
    db.commit()

    rows = _rows(_export(client, book, batch, auth))

    assert len(rows) == 1, rows
    assert rows[0]["分类"] == "异常", rows[0]
    assert rows[0]["异常原因"] == "缺少发票号", rows[0]


def test_分类按口径给(db, book, subjects, make_voucher, client, auth):
    batch, records = _five_records(db, book, subjects, make_voucher)

    rows = {row["发票号码"]: row for row in _rows(_export(client, book, batch, auth))}

    assert rows[LONG_NO]["分类"] == "未入账", rows[LONG_NO]
    assert rows[records["bad"].invoice_no]["分类"] == "异常", rows
    assert rows[records["duplicate"].invoice_no]["分类"] == "可能重复记账", rows
    assert rows[records["ignored"].invoice_no]["分类"] == "已忽略", rows


def test_异常那一列说清是哪张票错在哪(db, book, subjects, make_voucher, client, auth):
    batch, records = _five_records(db, book, subjects, make_voucher)

    rows = {row["发票号码"]: row for row in _rows(_export(client, book, batch, auth))}

    bad = rows[records["bad"].invoice_no]
    assert "结算科目没选" in (bad["异常原因"] or ""), bad


def test_抬头的汇总数与批次页对得上(db, book, subjects, make_voucher, client, auth):
    """抬头的三个数必须与批次页概要那三个数**一致**。

    关键在「已忽略但命中可能重复记账」的那张：它**同时**算已忽略、也算
    可能重复记账（页面上照样挂着「可能重复记账」的标签）。抬头若拿「分类」
    那一格去数（分类是互斥的一格），这张就会从「可能重复记账」里漏掉 ——
    同一批票在两个屏幕上给出两个数，用户对不上。
    """
    voucher = make_voucher("2026-10-05", dr=[("560201", 100, "油")],
                            cr=[("1002", 100, "付油款")])
    batch = _batch(db, book)
    # 这张被用户点过「忽略这张」，但它**预览过**（带着结算分录）——
    # 于是账上那笔同额分录照样会命中它。
    ignored = _record(db, book, batch, page_index=0, invoice_no="24417000000044444444",
                       status="IGNORED", resolution=_settlement(subjects))
    _record(db, book, batch, page_index=1, invoice_no="24417000000044444445")
    db.commit()

    ws = _export(client, book, batch, auth)
    meta = ws.cell(2, 1).value or ""

    assert "可能重复记账 1 张" in meta, meta
    assert "已忽略 1 张" in meta, meta
    assert "异常 0 张" in meta, meta
    # 分类那一格仍然互斥：这张的分类就是「已忽略」。
    rows = {row["发票号码"]: row for row in _rows(ws)}
    assert rows[ignored.invoice_no]["分类"] == "已忽略", rows[ignored.invoice_no]


def test_可能重复记账那一列说清是哪一笔(db, book, subjects, make_voucher, client, auth):
    """重复提示要能一眼认出**账上那笔** —— 否则用户没法核对。"""
    batch, records = _five_records(db, book, subjects, make_voucher)

    rows = {row["发票号码"]: row for row in _rows(_export(client, book, batch, auth))}

    dup = rows[records["duplicate"].invoice_no]
    assert "2026-10" in (dup["可能重复记账"] or ""), dup
    assert "1002" in (dup["可能重复记账"] or ""), dup
    # **摘要要带上**：账上同额同科目的分录可能不止一笔，凭证号之外还得靠
    # 摘要认出来（页面上那份渲染就带着它）。
    assert "付油款" in (dup["可能重复记账"] or ""), dup


def test_发票号码是文本格(db, book, subjects, make_voucher, client, auth):
    """20 位号码写成数值格，Excel 会变成 2.6342E+18 —— 号码就没了。"""
    batch, records = _five_records(db, book, subjects, make_voucher)

    ws = _export(client, book, batch, auth)
    headers = [cell.value for cell in ws[3]]
    column = headers.index("发票号码") + 1
    cells = [ws.cell(row, column) for row in range(4, 8)]
    numbers = [cell.value for cell in cells]

    assert LONG_NO in numbers, numbers
    for cell in cells:
        assert isinstance(cell.value, str), f"号码必须是文本：{cell.value!r}"
        assert cell.number_format == "@", cell.number_format


def test_金额是数值格(db, book, subjects, make_voucher, client, auth):
    """金额要能直接在 Excel 里求和 —— 写成文本就加不动了。"""
    batch, records = _five_records(db, book, subjects, make_voucher)

    ws = _export(client, book, batch, auth)
    headers = [cell.value for cell in ws[3]]
    column = headers.index("价税合计") + 1

    cell = ws.cell(4, column)
    assert cell.value == 100, cell.value
    assert cell.number_format == "#,##0.00", cell.number_format


def test_明细行加上税额能对平价税合计(db, book, subjects, make_voucher, client, auth):
    """「发票项目」是不含税金额（页面上那列就叫「不含税金额」）—— 税额单列
    一格，否则同一行里明细加不到价税合计，拿去核账时差多少都没法解释。"""
    batch = _batch(db, book)
    _record(db, book, batch, page_index=0, invoice_no="24417000000055555555",
            total="113.00",
            resolution={"base": "100.00", "tax": "13.00", "total": "113.00",
                        "line_amounts": {"0": "100.00"},
                        "line_resolution": [{"line_index": 0, "excluded": False}]})
    db.commit()

    ws = _export(client, book, batch, auth)
    headers = [cell.value for cell in ws[3]]
    row = {header: ws.cell(4, headers.index(header) + 1)
           for header in ("价税合计", "税额", "发票项目")}

    assert row["价税合计"].value == 113, row["价税合计"].value
    assert row["税额"].value == 13, row["税额"].value
    assert row["税额"].number_format == "#,##0.00", row["税额"].number_format
    assert "100.00" in row["发票项目"].value, row["发票项目"].value


def test_人工排除的行不写金额(db, book, subjects, make_voucher, client, auth):
    """排除的那一行不在 line_amounts、也不在价税合计里 —— 照抄票面原额，
    这一行就再也加不平了；只留名字并标出来。"""
    batch = _batch(db, book)
    _record(db, book, batch, page_index=0, invoice_no="24417000000066666666",
            lines=[{"name": "粮油米面", "display_name": "粮油米面", "amount": "100.00"},
                   {"name": "只送不卖", "display_name": "只送不卖", "amount": "500.00"}],
            resolution={"base": "100.00", "tax": "0.00", "total": "100.00",
                        "line_amounts": {"0": "100.00"},
                        "line_resolution": [{"line_index": 0, "excluded": False},
                                            {"line_index": 1, "excluded": True,
                                             "reason": "人工排除"}]})
    db.commit()

    ws = _export(client, book, batch, auth)
    headers = [cell.value for cell in ws[3]]
    items = ws.cell(4, headers.index("发票项目") + 1).value

    assert "粮油米面 100.00" in items, items
    assert "只送不卖（已排除）" in items, items
    assert "500.00" not in items, items


def test_没有未入账的就没有可导出的(db, book, make_voucher, client, auth):
    """没有待办就不给一份空表 —— 说清楚为什么没有。"""
    voucher = make_voucher("2026-09-05", dr=[("560201", 50, "米")],
                            cr=[("1002", 50, "付米款")])
    batch = _batch(db, book)
    _record(db, book, batch, page_index=0, invoice_no=LONG_NO,
            status="COMMITTED", voucher_id=voucher.id)
    db.commit()

    r = client.get(f"/api/books/{book.id}/invoices/batches/{batch.id}/exceptions.xlsx",
                   headers=auth)
    assert r.status_code == 422, r.text
    assert "未入账" in r.json()["detail"], r.text


def test_不是这个账套的人导不了(db, book, subjects, make_voucher, client, plain_auth):
    """导出是只读的，但也不是谁都能把别人的账导走。"""
    batch, records = _five_records(db, book, subjects, make_voucher)

    r = client.get(f"/api/books/{book.id}/invoices/batches/{batch.id}/exceptions.xlsx",
                   headers=plain_auth)
    assert r.status_code == 403, r.text


def test_导出件认得出是哪本账(db, book, subjects, make_voucher, client, auth):
    """文件名与说明行都要带账套名 —— 仓库里其它导出件都带。

    少了它，纸面上就分不清是哪本账的哪一批票（见 app/printing/excel.py
    模块说明里那条规矩）。
    """
    batch, records = _five_records(db, book, subjects, make_voucher)

    r = client.get(f"/api/books/{book.id}/invoices/batches/{batch.id}/exceptions.xlsx",
                   headers=auth)
    assert r.status_code == 200, r.text
    disposition = unquote(r.headers["content-disposition"].split("''", 1)[1])
    assert book.name in disposition, disposition
    ws = openpyxl.load_workbook(io.BytesIO(r.content)).active
    assert book.name in (ws.cell(2, 1).value or ""), ws.cell(2, 1).value


def test_导出件不进缓存(db, book, subjects, make_voucher, client, auth):
    """按登录用户区分的账套数据（发票号、金额、账上凭证号）不能进任何缓存。"""
    batch, records = _five_records(db, book, subjects, make_voucher)

    r = client.get(f"/api/books/{book.id}/invoices/batches/{batch.id}/exceptions.xlsx",
                   headers=auth)
    assert r.status_code == 200, r.text
    assert r.headers.get("cache-control") == "no-store", r.headers.get("cache-control")


def test_文件名只剥真正的扩展名(db, book, subjects, make_voucher, client, auth):
    """多文件批次的批次名是「首个文件名 等 N 个文件」—— 按最后一个「.」切会把
    后半段当扩展名切掉；首个文件名自带小数点时也会切掉一截。"""
    from app.invoice import export

    assert (export.export_filename("宏发商贸", "发票A.pdf 等 3 个文件")
            == "发票异常明细_宏发商贸_发票A.pdf 等 3 个文件.xlsx")
    assert (export.export_filename("宏发商贸", "2026.11发票.pdf")
            == "发票异常明细_宏发商贸_2026.11发票.xlsx")


def test_文件名里不留路径分隔符(db, book, subjects, make_voucher, client, auth):
    """批次名来自上传方：带着 ``../`` 进 Content-Disposition 会被浏览器截成
    最后一段（下载下来叫 passwd.xlsx），响应头里留着「/」也不合 RFC 5987。"""
    from app.invoice import export

    name = export.export_filename("宏发商贸", "发票/A.pdf")
    assert name == "发票异常明细_宏发商贸_发票A.xlsx", name
    assert "/" not in name and "\\" not in name, name
