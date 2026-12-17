"""发票原件图片端点（``/api/print/invoices/…``）。

**为什么要有这个端点。** 2026-11-01 之前，发票原件图是
``data:image/png;base64,…`` 内联在打印页的 HTML 里（历史）—— 17 张票就是
3.6 MB 的 HTML 字符串，源站只有 5 Mbps 出网，切一次打印开关就要重拉
整份（实测约 5.8 秒）。现在打印页里放的是一个**内容寻址的独立 URL**，
图片流量交给浏览器缓存与阿里云 ESA 边缘缓存接管。

盯的是四件事：

1. **拿到图**：URL 对得上 → 200 + ``image/webp`` + 可缓存的头；
2. **URL 对不上就 404**：不发「摘要随便给、内容永远是当前这份」的响应 ——
   那样「同一个 URL 的字节永远不变」的前提就失效了；
3. **错误不可缓存**：404 被边缘缓存住 = 那张图补上来之前一直取不到，
   而**不报错**（页面只是少张图）；
4. **URL 稳定、内容变则 URL 变**：切开关时 URL 不变（缓存命中），
   原件被换掉时 URL 变（旧缓存自动作废）。
"""
from __future__ import annotations

import pathlib

import pytest

from app.core.config import settings
from app.models import InvoiceBatch, InvoiceRecord


@pytest.fixture
def store(tmp_path, monkeypatch):
    """发票原件落到临时目录 —— 绝不写进仓库的 data/invoices。"""
    monkeypatch.setattr(settings, "invoice_storage_dir", str(tmp_path / "invoices"))
    return tmp_path / "invoices"


def _test_pdf(path, sizes, label="invoice"):
    """尺寸、文字可控的合成夹具，仅用于逻辑测试。"""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"",
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for i, (width, height) in enumerate(sizes):
        w, h = width * 72 / 25.4, height * 72 / 25.4
        n = len(objects) + 1
        kids.append(f"{n} 0 R")
        text = f"BT /F1 12 Tf 20 {h - 30} Td ({label}-{i}) Tj ET".encode()
        objects.extend([
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] "
             f"/Resources << /Font << /F1 3 0 R >> >> /Contents {n + 1} 0 R >>").encode(),
            f"<< /Length {len(text)} >>\nstream\n".encode() + text + b"\nendstream",
        ])
    objects[1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{' '.join(kids)}] >>".encode()
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for n, obj in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{n} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(output)
    output.extend(b"xref\n0 %d\n0000000000 65535 f \n" % len(offsets))
    output.extend(b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:]))
    output.extend(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF"
                  % (len(offsets), xref))
    path.write_bytes(output)


def _batch(db, book, store, number="1", sizes=((210, 140),)):
    store.mkdir(parents=True, exist_ok=True)
    relative = f"batch_{number}.pdf"
    _test_pdf(store / relative, sizes, f"invoice-{number}")
    batch = InvoiceBatch(book_id=book.id, filename=f"inv_{number}.pdf",
                          file_path=relative, status="COMMITTED", total=1,
                          committed_count=1, created_by="tester")
    db.add(batch)
    db.commit()
    return batch


def _url_for(batch, page_index: int) -> str:
    """这一页在打印页里会用的那个 URL（由发票模块自己算，不手写摘要）。"""
    from app.invoice import print_pages

    path = print_pages.storage.path_for(batch.file_path)
    url, _w, _h = print_pages.page_image(batch.id, path, page_index)
    return url


def test_能取到图片且带可缓存的头(client, db, book, store):
    """200 + ``image/webp`` + ``public, max-age=31536000, immutable``。

    **必须有可缓存的头**：边缘缓存靠它决定「这条要不要存」。
    没有它 = 图片流量每次都回源 = 这次改造白做（而且不报错）。
    """
    batch = _batch(db, book, store)
    url = _url_for(batch, 0)

    r = client.get(url)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "image/webp"
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert r.content[:4] == b"RIFF" and r.content[8:12] == b"WEBP"


def test_不需要鉴权(client, db, book, store):
    """**不鉴权是刻意的**（用户 2026-11-01：「不用考虑授权」）。

    而且是**必须**的：打印页是塞进 ``iframe.srcdoc`` / ``document.write``
    的，那张 ``<img>`` 是裸请求、不带 Authorization —— 鉴权了就一定显示不出来。
    """
    batch = _batch(db, book, store)
    url = _url_for(batch, 0)

    r = client.get(url)
    assert r.status_code == 200, r.text


def test_摘要对不上就404且不可缓存(client, db, book, store):
    """URL 里的摘要与实际内容对不上 → 404，且**必须 no-store**。

    404 被边缘缓存住 = 那张图补上来之前一直取不到，而且**不报错**。
    """
    batch = _batch(db, book, store)
    url = _url_for(batch, 0)
    wrong = url[:-len(".webp")] + "0" * 16 + ".webp"
    if wrong == url:                       # 极小概率撞上同一个摘要
        pytest.skip("摘要碰巧相同")

    r = client.get(wrong)
    assert r.status_code == 404, r.text
    assert "public" not in r.headers.get("cache-control", "")
    assert r.headers["cache-control"] == "no-store"


def test_批次不存在或页码越界都404且不可缓存(client, db, book, store):
    batch = _batch(db, book, store)

    missing = client.get("/api/print/invoices/999999/0.0123456789abcdef.webp")
    assert missing.status_code == 404
    assert missing.headers["cache-control"] == "no-store"

    out_of_range = client.get(
        f"/api/print/invoices/{batch.id}/99.0123456789abcdef.webp")
    assert out_of_range.status_code == 404
    assert out_of_range.headers["cache-control"] == "no-store"


def test_批次编号越界仍404且不可缓存(client):
    r = client.get(
        "/api/print/invoices/2147483648/0.0123456789abcdef.webp")
    assert r.status_code == 404, f"返回 {r.status_code}：{r.text}"
    assert r.headers["cache-control"] == "no-store"


def test_文件名形状不对就404(client, db, book, store):
    """**白名单而不是「过滤非法字符」**：形状不对的根本进不来。"""
    batch = _batch(db, book, store)
    for name in ("0.webp", "0.abc.webp", "0.0123456789abcdef.avif",
                 "0.0123456789abcdef.png", "0.0123456789abcdef.svg", "..%2Fetc.png"):
        r = client.get(f"/api/print/invoices/{batch.id}/{name}")
        assert r.status_code == 404, (name, r.text)
        assert r.headers["cache-control"] == "no-store"


def test_同一页的URL稳定而内容变则URL变(client, db, book, store):
    """**内容寻址的两条性质**，少一条缓存就白做：

    1. 同一页反复渲染 → URL 不变 → 切开关时浏览器与边缘都命中；
    2. 原件被换掉 → URL 变 → 旧缓存自动作废（不会一直发旧图）。
    """
    batch = _batch(db, book, store)
    first = _url_for(batch, 0)
    assert first == _url_for(batch, 0)

    _test_pdf(store / "batch_1.pdf", ((210, 140),), "changed")
    second = _url_for(batch, 0)
    assert second != first, "原件换了但 URL 没变 —— 边缘会一直发旧图，而且不报错"
    assert first.rsplit(".", 2)[-2] != second.rsplit(".", 2)[-2]


def test_摘要取原件PDF字节(client, db, book, store):
    """**摘要取的是原件 PDF 的字节**（2026-11-22 起）。

    改之前摘要取渲染出来的图片字节 —— 为了让打印页拿到摘要，每一页都得先按
    300 DPI 栅格化；星悦荟 2026-06 的 162 张发票页光这一步就 7.1 秒。
    现在打印页只读原件、算摘要，渲染推迟到图片被真正请求时。

    代价是 PDF 里与图像无关的改动也会换 URL（缓存分裂），但「内容变则
    URL 变」这条不能丢：否则边缘会把旧图按 immutable 钉一年，而且不报错。
    """
    from app.invoice import print_pages
    from app.invoice import storage

    batch = _batch(db, book, store)
    url = _url_for(batch, 0)
    path = storage.path_for(batch.file_path)
    assert f".{print_pages.file_digest(path)}.webp" in url

    r = client.get(url)
    assert r.status_code == 200


def test_渲染期间不占着数据库连接(client, db, book, store, monkeypatch):
    """**渲染之前必须把连接还回去**（2026-11-12）。

    渲染是 300 DPI 栅格化 + AVIF 编码，几百毫秒起步（跨进程还限 1 路）；而且
    ``print_pages._render_lock`` 是**进程级**的 —— 一个进程同时只渲染一页，
    排队的请求**攥着连接干等**。

    一次多页打印会让几十上百个图片请求同时在飞，它们占着每进程只有
    ``DB_POOL_SIZE + DB_POOL_MAX_OVERFLOW``（4 + 3 = 7）条的连接池，
    **别的正常接口**（记账、查账）就排队超时 —— 症状是「打印一下，
    别的页面转圈」。

    所以这里断言：**渲染那一刻，池里没有多出连接**。
    """
    from app.api import print_invoice_assets
    from app.core.db import engine

    batch = _batch(db, book, store)
    url = _url_for(batch, 0)

    baseline = engine.pool.checkedout()
    seen: list[int] = []
    real = print_invoice_assets.page_bytes

    def spy(path, page_index):
        seen.append(engine.pool.checkedout())
        return real(path, page_index)

    monkeypatch.setattr(print_invoice_assets, "page_bytes", spy)

    r = client.get(url)
    assert r.status_code == 200, r.text
    assert seen, "没走到渲染那一步"
    assert seen[0] == baseline, (
        f"渲染期间池里多占了 {seen[0] - baseline} 条连接 —— "
        "这个端点必须在渲染之前把连接还回去"
    )


def test_打印页里的图片URL就是这个端点(client, auth, book, periods, make_voucher,
                                          db, store):
    """打印页里那张 ``<img>`` 的 src 必须**就是**这个端点的 URL。

    两边各写一套 URL 拼法 → 拼错一处就是「预览少一张图」，而日志里
    什么都查不到 —— 所以这里直接把打印页里的 src 取出来打这个端点。
    """
    import re

    from app.models import Voucher

    voucher = make_voucher("2026-01-05", dr=[("1001", 100, "一笔")],
                            cr=[("5001", 100, "一笔")], posted=True)
    batch = _batch(db, book, store)
    db.add(InvoiceRecord(batch_id=batch.id, book_id=book.id, page_index=0,
                          invoice_no="2441700000003333333001", invoice_type="INPUT",
                          status="COMMITTED", voucher_id=voucher.id,
                          payload={"page_span": 1}))
    db.commit()

    r = client.get(f"/api/books/{book.id}/print/vouchers.html",
                   params={"period_id": periods[1].id, "print_invoices": "true"},
                   headers=auth)
    assert r.status_code == 200, r.text
    srcs = re.findall(r'<img src="([^"]+)"', r.text)
    assert srcs, "打印页里没有图片"
    assert "data:image/" not in r.text
    for src in srcs:
        assert src.startswith("/api/print/invoices/")
        image = client.get(src)
        assert image.status_code == 200, (src, image.text)
        assert image.headers["content-type"] == "image/webp"


def test_同一批次的上百张图只查一次库(client, db, book, store, monkeypatch):
    """**图片请求不再逐张查库**（2026-11-22）。

    生产上 162 张发票页同时被浏览器请求时，每张都 ``db.get(InvoiceBatch)``，
    把 4 个 worker 各 7 条连接池占满，日志里真的出现过
    ``remaining connection slots are reserved for roles with the SUPERUSER attribute``
    —— 别的接口跟着排队、打印预览直接失败。

    批次主键不复用、``file_path`` 落库后不改，所以进程内按批次记忆是安全的。
    """
    from sqlalchemy import event

    from app.api import print_invoice_assets
    from app.core.db import engine

    monkeypatch.setattr(print_invoice_assets, "_BATCH_PATHS", {})
    batch = _batch(db, book, store, sizes=((210, 140), (210, 140)))
    first_url = _url_for(batch, 0)
    second_url = _url_for(batch, 1)
    assert first_url != second_url

    statements = []

    def before(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", before)
    try:
        assert client.get(first_url).status_code == 200
        after_first = len(statements)
        assert client.get(second_url).status_code == 200
        after_second = len(statements)
    finally:
        event.remove(engine, "before_cursor_execute", before)
    assert after_second == after_first, "同一批次的第二张图还去查了数据库"


def test_换渲染版本就换URL(client, db, book, store, monkeypatch):
    """**渲染口径变了，URL 必须跟着变**（2026-11-22）。

    摘要现在取原件 PDF 字节，图是怎么渲出来的只由 ``_RENDER_SEED`` 承担：
    DPI、版本号、PDFium 与 zlib 的版本。它一变而 URL 不变，边缘就会把旧参数
    渲染的图按 ``immutable`` 钉一年，而且不报错。
    """
    from collections import OrderedDict

    from app.invoice import print_pages

    batch = _batch(db, book, store)
    path = print_pages.storage.path_for(batch.file_path)
    before = print_pages.file_digest(path)

    monkeypatch.setattr(print_pages, "_RENDER_SEED", "600:2:other:other")
    monkeypatch.setattr(print_pages, "_digests", OrderedDict())
    after = print_pages.file_digest(path)

    assert after != before, "换了渲染版本 URL 却没变 —— 边缘会一年发旧图"
    assert f".{after}.webp" in _url_for(batch, 0)


def test_渲染期间原件被换掉就404_不发旧图(client, db, book, store, monkeypatch):
    """核完摘要、渲染完那一刻原件被换掉 → **404（no-store）**，不发这一份。

    不发的话，响应就是「旧内容的图 + 旧摘要的 URL」，浏览器与边缘按
    ``immutable`` 缓存一年；今后那个 URL 会 404，但错的这一份已经缓存出去了。
    下次请求自然取到新图、新 URL。
    """
    from app.api import print_invoice_assets

    monkeypatch.setattr(print_invoice_assets, "_BATCH_PATHS", {})
    batch = _batch(db, book, store)
    url = _url_for(batch, 0)
    real = print_invoice_assets.page_bytes

    def render_then_replace(path, page_index):
        data = real(path, page_index)
        _test_pdf(path, ((210, 140),), "replaced")   # 渲染完、返回前换掉原件
        return data

    monkeypatch.setattr(print_invoice_assets, "page_bytes", render_then_replace)
    r = client.get(url)
    assert r.status_code == 404, r.text
    assert r.headers["cache-control"] == "no-store"


def test_路径被清空不算命中_原件补上后还能取到(client, db, book, store, monkeypatch):
    """``file_path`` 被清成空串时**不能记成命中**（2026-11-22 评审）。

    解析失败 / 服务重启中断时后端会把它清空，原件补上之后这一批又是好的；
    把空串当缓存命中，那个 worker 会一直 404 到重启。
    """
    from app.api import print_invoice_assets

    monkeypatch.setattr(print_invoice_assets, "_BATCH_PATHS", {})
    batch = _batch(db, book, store)
    url = _url_for(batch, 0)
    original = batch.file_path

    batch.file_path = ""
    db.commit()
    assert client.get(url).status_code == 404
    assert client.get(url).status_code == 404      # 第二次：空串也不该被记住

    batch.file_path = original
    db.commit()
    r = client.get(url)
    assert r.status_code == 200, "空路径被当成缓存命中，原件补上了还是 404"


def test_配了CDN基址时图片URL是绝对的(client, db, book, store, monkeypatch):
    """``PRINT_ASSET_BASE`` 一配，``<img src>`` 就是完整 URL（2026-11-22）。

    根相对路径在生产上等于「每张图都回源站」——一次 162 页的打印是 21 MB
    走 5 Mbps 出网。改成绝对 URL 之后走 CDN 边缘缓存；端点本身不变，
    网关按**路径**转发，Host 不参与路由。
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "print_asset_base", "https://cdn.xins.live")
    batch = _batch(db, book, store)
    url = _url_for(batch, 0)

    assert url.startswith("https://cdn.xins.live/api/print/invoices/"), url
    # 同一份内容在源站上仍然取得到（网关只按路径转发）。
    assert client.get(url[len("https://cdn.xins.live"):]).status_code == 200


def test_基址只接受origin():
    """带路径的 ``PRINT_ASSET_BASE`` 直接拒绝启动。

    拼出来的 URL 会变成 ``https://cdn.xins.live/static/api/print/...`` ——
    全部 404，而页面上只是少几张图，日志里什么都没有。
    """
    from pydantic import ValidationError

    from app.core.config import Settings

    assert Settings(print_asset_base="https://cdn.xins.live/").print_asset_base == \
        "https://cdn.xins.live"
    assert Settings(print_asset_base=" ").print_asset_base == ""
    with pytest.raises(ValidationError):
        Settings(print_asset_base="https://cdn.xins.live/static")
