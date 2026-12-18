"""发票检索：按发票号、项目、凭证号、含税金额找回一张发票。

这一组盯的是**口径**，不是「能不能查出东西」：

* 号码类条件是**子串**匹配 —— 号码常常只记得尾几位；
* 含税金额是**数值相等** —— 1234 不能命中 12345.67；
* 「项目」只认票面那一行的**项目名**，买卖方名称里出现同一个词不算命中；
* 条件之间是「并且」，且**只查本账套**（别的账套的票不该出现在这里）。

口径写在 ``app/invoice/search.py`` 的模块说明里 —— 那一段是这套检索的
**唯一出处**，这里只钉住它。
"""
from __future__ import annotations

import pathlib
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.invoice import search
from app.invoice import service
from app.models import Book, InvoiceBatch, InvoiceRecord, UserBook


def _batch(db, book: Book, filename: str = "十月.pdf") -> InvoiceBatch:
    batch = InvoiceBatch(book_id=book.id, filename=filename, file_path="",
                          status="COMMITTED", total=0, created_by="tester")
    db.add(batch)
    db.flush()
    return batch


def _record(db, book: Book, batch: InvoiceBatch, *, invoice_no: str,
            item: str = "粮油米面", seller: str = "某供应商",
            buyer: str = "测试公司", invoice_type: str = "INPUT",
            total: str = "1234.00", issue_date: str = "2026-10-01",
            voucher_id: int | None = None) -> InvoiceRecord:
    record = InvoiceRecord(
        batch_id=batch.id, book_id=book.id, page_index=0,
        invoice_no=invoice_no, issue_date=date.fromisoformat(issue_date),
        invoice_type=invoice_type, status="COMMITTED" if voucher_id else "READY",
        voucher_id=voucher_id,
        payload={
            "meta": {"invoice_no": invoice_no, "issue_date": issue_date,
                     "seller_name": seller, "buyer_name": buyer,
                     "total_excl_tax": "1092.04", "total_tax": "141.96",
                     "total_incl_tax": total},
            "lines": [{"name": f"*{item}*6930536003708", "display_name": item,
                       "amount": "1092.04", "tax": "141.96"}],
        },
    )
    db.add(record)
    db.flush()
    return record


def _numbers(result: dict) -> list[str]:
    return [row["invoice_no"] for row in result["items"]]


# ---------------------------------------------------------------- 发票号


def test_发票号按尾号也能查到(db, book):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001")
    _record(db, book, batch, invoice_no="2441700000003333333002")

    result = search.search_records(db, book.id, invoice_no="3333333002")
    assert _numbers(result) == ["2441700000003333333002"], result


def test_发票号查不到时不返回别人的票(db, book):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001")

    assert search.search_records(db, book.id, invoice_no="9999999999")["total"] == 0


# ------------------------------------------------------------------ 项目


def test_按项目名查到(db, book):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001", item="粮油米面")
    _record(db, book, batch, invoice_no="2441700000003333333002", item="办公用品")

    result = search.search_records(db, book.id, item="粮油")
    assert _numbers(result) == ["2441700000003333333001"], result


def test_项目只认项目名_买卖方名称里同一个词不算(db, book):
    """搜「粮油」时，销方叫「粮油公司」的那张**不该**被带出来。

    项目是票面**明细行**上的项目名。整段 payload 里搜会连买卖方名称、
    备注一起命中 —— 用户看到一堆不相干的票，就不信这个检索了。
    """
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001", item="办公用品",
            seller="粮油贸易公司")

    assert search.search_records(db, book.id, item="粮油")["total"] == 0


# -------------------------------------------------------------- 对方单位


def test_按对方单位查到(db, book):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001",
            seller="泉州江鸿跨境电商有限公司")
    _record(db, book, batch, invoice_no="2441700000003333333002",
            seller="泉州丰泽供应链有限公司")

    result = search.search_records(db, book.id, counterparty="江鸿")
    assert _numbers(result) == ["2441700000003333333001"], result


def test_对方单位认的是对方不是本方(db, book):
    """进项票的对方单位是**销方**：搜买方名字不该命中。

    界面上那一列显示的就是「对方」，搜的必须是同一个值 ——
    否则用户会看到「列里写着某某公司，搜某某公司却搜不到」。
    """
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001", seller="某供应商")

    assert search.search_records(db, book.id, counterparty="某供应商")["total"] == 1
    assert search.search_records(db, book.id, counterparty="测试公司")["total"] == 0


def test_销项票的对方单位是购方(db, book):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001",
            invoice_type="OUTPUT", seller="某供应商", buyer="泉州客户公司")

    assert search.search_records(db, book.id, counterparty="泉州客户")["total"] == 1
    assert search.search_records(db, book.id, counterparty="某供应商")["total"] == 0


def test_对方单位脏数据不炸整页(db, book):
    """payload 结构不对时，那一条当空的即可 —— 不能把整页检索炸成 500。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.payload = {"meta": "不是对象"}
    db.flush()

    assert search.search_records(db, book.id, counterparty="某供应商")["total"] == 0


@pytest.mark.parametrize("dirty_span", ["abc", [2]])
def test_页数脏数据在检索和批次详情按一页展示(
        client, auth, db, book, dirty_span):
    """页数是历史快照里的辅助字段，脏值不能让整批发票打不开。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.payload = {**record.payload, "page_span": dirty_span}
    db.commit()

    searched = client.get(f"/api/books/{book.id}/invoices/search", headers=auth)
    assert searched.status_code == 200, searched.text
    item = next(row for row in searched.json()["items"] if row["id"] == record.id)
    assert item["page_span"] == 1, item

    detail = client.get(
        f"/api/books/{book.id}/invoices/batches/{batch.id}", headers=auth)
    assert detail.status_code == 200, detail.text
    invoice = next(row for row in detail.json()["invoices"] if row["id"] == record.id)
    assert invoice["page_span"] == 1, invoice


# ---------------------------------------------------------------- 凭证号


def test_按凭证号查到(db, book, make_voucher):
    voucher = make_voucher("2026-10-05", dr=[("560201", "100.00", "管理费")],
                            cr=[("1002", "100.00", "银行")])
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001", voucher_id=voucher.id)
    _record(db, book, batch, invoice_no="2441700000003333333002")

    result = search.search_records(db, book.id, voucher_no=voucher.voucher_no)
    assert _numbers(result) == ["2441700000003333333001"], result
    assert result["items"][0]["voucher_no"] == voucher.voucher_no


def test_没入账的发票没有凭证号(db, book):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001")

    result = search.search_records(db, book.id)
    assert result["items"][0]["voucher_no"] == ""


# -------------------------------------------------------------- 含税金额


def test_按含税金额精确查到(db, book):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001", total="1234.00")
    _record(db, book, batch, invoice_no="2441700000003333333002", total="12345.67")

    result = search.search_records(db, book.id, amount=Decimal("1234.00"))
    assert _numbers(result) == ["2441700000003333333001"], result


def test_金额不带小数也能对上(db, book):
    """用户照着纸发票敲「1234」，票上印的是「1234.00」—— 要能对上。"""
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001", total="1234.00")

    assert search.search_records(db, book.id, amount=Decimal("1234"))["total"] == 1


def test_金额不做前缀匹配(db, book):
    """1234 不该命中 12345.67 —— 金额匹配是**相等**，不是「开头像」。"""
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333002", total="12345.67")

    assert search.search_records(db, book.id, amount=Decimal("1234"))["total"] == 0


def test_金额脏数据不炸整页(db, book):
    """payload 里的金额不是数字（脏数据）时，那一条**不匹配**即可，
    不能把整页查询炸成 500。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001", total="1234.00")
    # JSONB 不跟踪「原地改字典」，要整份换掉才会落库 —— 换了之后库里那个数
    # 才真的是「不是数字」。
    record.payload = {**record.payload,
                      "meta": {**record.payload["meta"], "total_incl_tax": "一千二百三十四"}}
    db.flush()

    result = search.search_records(db, book.id, amount=Decimal("1234.00"))
    assert result["total"] == 0


def test_超长数字金额文本不触发数据库数值溢出(db, book):
    """纯数字金额文本也有长度上界，不能让 SQL 转 NUMERIC 时抛 22003。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001", total="1234.00")
    record.payload = {**record.payload,
                      "meta": {**record.payload["meta"],
                               "total_incl_tax": "9" * 140_000}}
    db.flush()

    result = search.search_records(db, book.id, amount=Decimal("1234.00"))
    assert result["total"] == 0


def test_结构脏数据不炸整页(db, book):
    """payload 的**结构**不对（meta/lines/resolution 不是该有的形状）时，
    那一条当空的即可 —— 不能把整页检索炸成 500。

    用户看到的是「没有发票」，而不是「有一条票的数据坏了」：整页 500
    会被前端渲染成加载失败，用户会以为服务坏了。
    """
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.payload = {"meta": "不是对象", "lines": "不是数组", "resolution": "不是对象"}
    db.flush()

    result = search.search_records(db, book.id)
    assert result["total"] == 1
    assert result["items"][0]["items"] == []


def test_明细数组里的脏元素不炸整页(db, book):
    """数组本身是数组，但其中某个元素不是对象时也不能炸整页。

    检索会逐行按位置取 ``line_resolution``；第一条若是字符串，直接调用
    ``.get`` 就会把整页拖成 500。合法元素仍要按原来的位置显示。
    """
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.payload = {
        **record.payload,
        "lines": [None, {"name": "办公用品", "display_name": "办公用品",
                         "amount": "10.00", "tax": "0.00"}],
        "resolution": {"line_resolution": ["坏元素", {"subject_id": []}]},
    }
    db.flush()

    result = search.search_records(db, book.id)

    assert result["total"] == 1
    items = result["items"][0]["items"]
    assert [item["name"] for item in items] == ["", "办公用品"], items
    assert items[1]["subject_name"] == "", items


@pytest.mark.parametrize(
    "bad_id",
    [float("inf"), float("nan"), 10**30, 0, -1, True, "不是编号"],
)
def test_发票快照的脏科目编号按未配置处理(db, book, bad_id):
    record = SimpleNamespace(payload={
        "resolution": {
            "entries": [{"subject_id": bad_id}],
            "line_resolution": [{"subject_id": bad_id}],
        }
    })

    assert service.subjects_by_id(db, book.id, [record]) == {}
    assert service.subject_for_id({1: object()}, bad_id) is None
    assert service._settlement_subject_id(
        {"entries": [{"direction": "DEBIT", "amount": "100.00",
                      "subject_id": bad_id}]},
        "DEBIT", Decimal("100.00"),
    ) is None


def test_快照结构脏数据批次详情不炸(client, db, book, auth):
    """批次详情与异常导出共用序列化；结构脏了不能让整批打不开。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.payload = {
        "meta": "不是对象",
        "lines": [None, "坏行"],
        "resolution": {
            "total": "100.00",
            "entries": ["坏分录", None],
            "line_resolution": ["坏项", {"line_index": 1, "excluded": True}],
        },
    }
    db.commit()

    response = client.get(
        f"/api/books/{book.id}/invoices/batches/{batch.id}", headers=auth)

    assert response.status_code == 200, response.text
    invoice = next(row for row in response.json()["invoices"]
                   if row["id"] == record.id)
    assert invoice["meta"] == {}, invoice
    assert invoice["lines"] == [{}, {}], invoice
    assert invoice["resolution"]["entries"] == [], invoice
    assert invoice["resolution"]["line_resolution"] == [
        {"subject_code": "", "subject_name": ""},
        {"line_index": 1, "excluded": True,
         "subject_code": "", "subject_name": ""},
    ], invoice


def test_顶层不是对象的快照不炸批次详情(client, db, book, auth):
    """历史快照本身不是对象时，也按空快照展示，不能把批次页拖成 500。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.payload = "不是对象"
    db.commit()

    response = client.get(
        f"/api/books/{book.id}/invoices/batches/{batch.id}", headers=auth)

    assert response.status_code == 200, response.text
    invoice = next(row for row in response.json()["invoices"]
                   if row["id"] == record.id)
    assert invoice["meta"] == {}, invoice
    assert invoice["lines"] == [], invoice
    assert invoice["resolution"] == {"entries": []}, invoice


@pytest.mark.parametrize(
    ("dirty_errors", "expected"),
    [
        ("结算科目没选", ["结算科目没选"]),
        (123, []),
        ({"code": "E1"}, []),
        (["缺少发票号", None, {"detail": "坏"}, 42], ["缺少发票号"]),
    ],
)
def test_错误字段脏结构批次详情不炸(
        client, db, book, auth, dirty_errors, expected):
    """错误列表也是 JSONB：单条字符串不能被拆成逐字，其它脏值按空/过滤。"""
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.errors = dirty_errors
    db.commit()

    response = client.get(
        f"/api/books/{book.id}/invoices/batches/{batch.id}", headers=auth)

    assert response.status_code == 200, response.text
    invoice = next(row for row in response.json()["invoices"]
                   if row["id"] == record.id)
    assert invoice["errors"] == expected, invoice


# -------------------------------------------------------- 组合与账套边界


def test_条件之间是并且(db, book):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001", item="粮油米面",
            total="1234.00")
    _record(db, book, batch, invoice_no="2441700000003333333002", item="办公用品",
            total="1234.00")

    result = search.search_records(db, book.id, item="粮油", amount=Decimal("1234.00"))
    assert _numbers(result) == ["2441700000003333333001"], result

    assert search.search_records(
        db, book.id, item="粮油", amount=Decimal("9999.00"))["total"] == 0


def test_只查本账套(db, book, admin_user):
    from app.models import SysUser

    other = Book(company_name="别家", name="别家账套", start_year=2026, start_month=1)
    db.add(other)
    db.flush()
    db.add(UserBook(user_id=admin_user.id, book_id=other.id, role="OWNER"))
    batch = _batch(db, other, filename="别家的.pdf")
    _record(db, other, batch, invoice_no="2441700000009999999999")
    db.flush()

    result = search.search_records(db, book.id, invoice_no="2441700000009999999999")
    assert result["total"] == 0, "别的账套的发票不该出现在这里"


def test_分页的总数与条目一致(db, book):
    batch = _batch(db, book)
    for index in range(5):
        _record(db, book, batch, invoice_no=f"244170000000333333300{index}")

    result = search.search_records(db, book.id, page=1, page_size=2)
    assert result["total"] == 5
    assert len(result["items"]) == 2

    second = search.search_records(db, book.id, page=2, page_size=2)
    assert len(second["items"]) == 2
    assert not set(_numbers(result)) & set(_numbers(second)), "两页不能重复"


def test_结果带着批次名与项目明细(db, book):
    batch = _batch(db, book, filename="十月发票.pdf")
    _record(db, book, batch, invoice_no="2441700000003333333001", item="粮油米面")

    row = search.search_records(db, book.id)["items"][0]
    assert row["batch_filename"] == "十月发票.pdf"
    assert row["items"][0]["name"] == "粮油米面"
    assert row["items"][0]["amount"] == "1092.04"


def test_检索只扫一次且不加载无关大字段(db, book):
    from sqlalchemy import event, select

    from app.core.db import engine
    from app.models import Subject

    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333999")
    subject = db.scalar(
        select(Subject)
        .where(Subject.book_id == book.id, Subject.is_leaf.is_(True))
        .order_by(Subject.id)
        .limit(1)
    )
    assert subject is not None
    record.parse_warning = "不应读取的解析告警"
    record.errors = ["不应读取的错误大字段"]
    record.payload = {
        **record.payload,
        "resolution": {
            "line_resolution": [{
                "subject_id": subject.id,
                "excluded": False,
            }],
            "entries": [{"不应读取": "分录解析大字段"}],
        },
        "overrides": {"不应读取": "覆盖大字段"},
        "page_span": 1,
    }
    db.commit()

    statements: list[str] = []

    def on_sql(conn, cursor, sql, params, context, executemany):  # noqa: ANN001
        statements.append(sql)

    event.listen(engine, "before_cursor_execute", on_sql)
    try:
        result = search.search_records(db, book.id, page=1, page_size=10)
    finally:
        event.remove(engine, "before_cursor_execute", on_sql)

    assert result["total"] == 1
    item = result["items"][0]
    assert item["items"][0]["subject_code"] == subject.code
    assert item["items"][0]["subject_name"] == subject.name
    invoice_scans = [
        sql for sql in statements if "FROM invoice_record" in sql
    ]
    assert len(invoice_scans) == 1
    scan = invoice_scans[0]
    assert "invoice_record.errors" not in scan
    assert "invoice_record.parse_warning" not in scan
    assert "invoice_record.updated_at" not in scan


# ------------------------------------------------------------------ 接口层


def test_检索接口返回结果(client, db, book, auth):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001")
    db.commit()

    r = client.get(f"/api/books/{book.id}/invoices/search", headers=auth,
                   params={"invoice_no": "3333333001"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["invoice_no"] == "2441700000003333333001"


def test_接口能按对方单位筛(client, db, book, auth):
    batch = _batch(db, book)
    _record(db, book, batch, invoice_no="2441700000003333333001", seller="泉州江鸿公司")
    _record(db, book, batch, invoice_no="2441700000003333333002", seller="泉州丰泽公司")
    db.commit()

    r = client.get(f"/api/books/{book.id}/invoices/search", headers=auth,
                   params={"counterparty": "江鸿"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1, body
    assert body["items"][0]["invoice_no"] == "2441700000003333333001"


def test_含税金额填的不是数字时接口给的是400不是500(client, book, auth):
    """金额是用户手敲的，敲错了要给一句人话，不是「数据库内部错误」。

    ``一千`` 那种压根不是数字的，FastAPI 自己在参数解析那一步就挡了（422）；
    ``1e999`` 能解析成 Decimal，但那是无穷大 —— 由服务层的金额校验挡下（400）。
    """
    r = client.get(f"/api/books/{book.id}/invoices/search", headers=auth,
                   params={"amount": "1e999"})
    assert r.status_code == 400, r.text
    assert "金额" in r.json()["detail"], r.text


# ------------------------------------------------------------ 发票原件（查看）


def _原件批次(db, book: Book, tmp_path, monkeypatch, pdf_name: str = "inv_a.pdf",
              pages: int = 1) -> InvoiceBatch:
    """把真夹具摆成这一批的原件（发票原件目录指向临时目录，绝不写仓库）。

    ``pages`` 大于 1 时把同一页并成几页 —— **分页票**（一张票占两页）在
    批次原件里就是几页连着的。
    """
    import shutil

    import pypdfium2 as pdfium

    from app.core.config import settings

    monkeypatch.setattr(settings, "invoice_storage_dir", str(tmp_path / "invoices"))
    root = tmp_path / "invoices"
    root.mkdir(parents=True, exist_ok=True)
    fixture = pathlib.Path(__file__).resolve().parent / "fixtures" / "invoices" / pdf_name
    if pages == 1:
        shutil.copy(fixture, root / "batch_9.pdf")
    else:
        merged = pdfium.PdfDocument.new()
        source = pdfium.PdfDocument(str(fixture))
        for _ in range(pages):
            merged.import_pages(source)
        merged.save(str(root / "batch_9.pdf"))
        merged.close()
        source.close()
    batch = InvoiceBatch(book_id=book.id, filename=pdf_name, file_path="batch_9.pdf",
                         status="COMMITTED", total=1, created_by="tester")
    db.add(batch)
    db.flush()
    return batch


def test_查看给出这张票的原件(client, db, book, auth, tmp_path, monkeypatch):
    batch = _原件批次(db, book, tmp_path, monkeypatch)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    db.commit()

    r = client.get(f"/api/books/{book.id}/invoices/records/{record.id}/original", headers=auth)
    assert r.status_code == 200, r.text
    pages = r.json()["pages"]
    assert len(pages) == 1, pages
    # **2026-11-01：返回的是图片 URL，不是 base64 内联。**
    # 图片流量走浏览器与边缘缓存 —— 以前是把几十 KB 的 base64 塞进这个 JSON。
    page = pages[0]
    assert page["url"].startswith("/api/print/invoices/"), page
    assert page["width"] > 0 and page["height"] > 0, page
    # 那个 URL 要真的能取到图（否则界面上就是一张裂图）。
    image = client.get(page["url"])
    assert image.status_code == 200, image.text
    assert image.headers["content-type"] == "image/webp"


def test_分页票的几页都给(db, book, tmp_path, monkeypatch):
    batch = _原件批次(db, book, tmp_path, monkeypatch, "inv_b.pdf", pages=2)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.payload = {**record.payload, "page_span": 2}
    db.flush()

    from app.invoice import print_pages
    pages = print_pages.original_pages(db, book.id, record.id)
    assert len(pages) == 2, pages


@pytest.mark.parametrize("dirty_span", ["abc", {"页数": 2}])
def test_原件预览遇到脏页数仍按一页展示(
        client, db, book, auth, tmp_path, monkeypatch, dirty_span):
    batch = _原件批次(db, book, tmp_path, monkeypatch)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    record.payload = {**record.payload, "page_span": dirty_span}
    db.commit()

    r = client.get(
        f"/api/books/{book.id}/invoices/records/{record.id}/original",
        headers=auth)
    assert r.status_code == 200, r.text
    assert len(r.json()["pages"]) == 1, r.json()


def test_别家账套的发票看不到原件(client, db, book, auth, tmp_path, monkeypatch):
    """原件是**账套内**的东西：别的账套拿不到。"""
    from app.models import Book as BookModel
    other = BookModel(company_name="别家", name="别家账套", start_year=2026, start_month=1)
    db.add(other)
    db.flush()
    batch = _原件批次(db, other, tmp_path, monkeypatch)
    record = _record(db, other, batch, invoice_no="2441700000003333333001")
    db.commit()

    r = client.get(f"/api/books/{book.id}/invoices/records/{record.id}/original", headers=auth)
    assert r.status_code == 404, r.text


def test_批次没有原件时明说没有(client, db, book, auth):
    batch = _batch(db, book)
    record = _record(db, book, batch, invoice_no="2441700000003333333001")
    db.commit()

    r = client.get(f"/api/books/{book.id}/invoices/records/{record.id}/original", headers=auth)
    assert r.status_code == 404, r.text
    assert "原件" in r.json()["detail"], r.text


def test_发票检索接口固定同一数据库快照(db, book, monkeypatch):
    from types import SimpleNamespace

    from sqlalchemy import select, update

    from app.api import invoices as invoice_api
    from app.core.db import SessionLocal
    from app.models import Book

    seen: dict[str, int] = {}

    def probe(db_arg, *args, **kwargs):
        seen["before"] = db_arg.scalar(
            select(Book.data_version).where(Book.id == book.id))
        with SessionLocal() as other:
            other.execute(
                update(Book)
                .where(Book.id == book.id)
                .values(data_version=Book.data_version + 1)
            )
            other.commit()
        seen["after"] = db_arg.scalar(
            select(Book.data_version).where(Book.id == book.id))
        return {"total": 0, "page": 1, "page_size": 50, "items": []}

    monkeypatch.setattr(invoice_api.search, "search_records", probe)
    result = invoice_api.search_invoices(
        request=SimpleNamespace(state=SimpleNamespace(request_id="test")),
        book=book,
        db=db,
        invoice_no=None,
        counterparty=None,
        item=None,
        voucher_no=None,
        amount=None,
        page=1,
        page_size=50,
    )

    assert result == {"total": 0, "page": 1, "page_size": 50, "items": []}
    assert seen["after"] == seen["before"]
