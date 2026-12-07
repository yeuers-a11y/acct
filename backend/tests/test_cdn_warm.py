"""打印资源预热：只传「参与打印」的、只传缺的、对象键就是 URL 路径。

**为什么这三件事要钉住。** 预热的全部价值在于「真实打印那一下不用再冷回源」：

* 传多了 = 白占源站的窄出网（还可能把没配凭证的票也传上去）；
* 传漏了 = 那张图第一次打印时仍然冷回源，正是要避免的；
* 键对不上 URL 路径 = CDN 取不到，上传等于没做（而且**不报错**）。
"""
from __future__ import annotations

import pytest

from app.backup import oss_client as oss_mod
from app.cdn import warm as warm_mod
from app.core.config import settings
from app.models import InvoiceBatch, InvoiceRecord


@pytest.fixture
def store(tmp_path, monkeypatch):
    """发票原件落到临时目录 —— 绝不写进仓库的 data/invoices。"""
    monkeypatch.setattr(settings, "invoice_storage_dir", str(tmp_path / "invoices"))
    return tmp_path / "invoices"


def _batch(db, book, store, records):
    """建一个批次，``records`` = [(page_index, page_span, voucher)]。"""
    store.mkdir(parents=True, exist_ok=True)
    (store / "batch.pdf").write_bytes(b"%PDF-1.4 fake")
    batch = InvoiceBatch(book_id=book.id, filename="batch.pdf", file_path="batch.pdf",
                         status="COMMITTED", total=len(records),
                         committed_count=len(records), created_by="tester")
    db.add(batch)
    db.flush()
    for page_index, span, voucher in records:
        db.add(InvoiceRecord(batch_id=batch.id, book_id=book.id, page_index=page_index,
                             invoice_type="INPUT", payload={"page_span": span},
                             voucher_id=voucher.id if voucher is not None else None))
    db.commit()
    return batch


def _voucher(make_voucher):
    return make_voucher("2026-01-05", dr=[("1001", 100, "第一笔")],
                        cr=[("5001", 100, "第一笔")], posted=True)


def test_所有上传的发票页都预热(periods, make_voucher, db, book, store):
    """口径是「上传过就是资源」—— 没配凭证的票也要传（用户 2026-11-22）。"""
    voucher = _voucher(make_voucher)
    linked = _batch(db, book, store, [(0, 2, voucher), (5, 1, None)])

    keys = [asset.key for asset in warm_mod.image_assets(db)]

    # page_span=2 ⇒ 第 0、1 两页；page_index=5 那张没配凭证，**照样进集合**。
    assert len(keys) == 3
    assert keys[0].startswith(f"{warm_mod.INVOICE_PREFIX}/{linked.id}/0.")
    assert keys[1].startswith(f"{warm_mod.INVOICE_PREFIX}/{linked.id}/1.")
    assert keys[2].startswith(f"{warm_mod.INVOICE_PREFIX}/{linked.id}/5.")
    # **键就是 URL 路径**（去掉开头的 /）—— CDN 拿路径当对象键取。
    assert keys[0].endswith(".webp")
    assert "//" not in keys[0]


def test_字体预热集取自样式表():
    """分片清单以样式表里 ``url()`` 引用的为准，不是扫目录。"""
    assets = warm_mod.font_assets()
    keys = {asset.key for asset in assets}

    assert any(key.endswith("/cwq-serif.css") for key in keys)
    # 样式表本身引用了分片，于是至少有一片在集合里。
    assert any("/nsc-" in key for key in keys)
    # 目录里不是资源的东西不该进集合。
    assert not any(key.endswith(("OFL.txt", "manifest.json")) for key in keys)


def test_只传桶里没有的那些(monkeypatch, periods, make_voucher, db, book, store):
    """已经在桶里的键直接跳过（键带内容摘要 ⇒ 键在 = 内容对）。"""
    voucher = _voucher(make_voucher)
    _batch(db, book, store, [(0, 1, voucher), (1, 1, voucher)])
    monkeypatch.setattr(warm_mod, "font_assets", lambda: [])

    assets = warm_mod.image_assets(db)
    already = assets[0].key

    uploaded: list[tuple[str, bytes, dict]] = []

    class FakeBucket:
        pass

    monkeypatch.setattr(oss_mod, "oss_bucket", lambda cfg, **kw: _ctx(FakeBucket()))
    monkeypatch.setattr(oss_mod, "iter_objects",
                        lambda bucket, prefix: [_obj(already)])
    monkeypatch.setattr(oss_mod, "put_bytes",
                        lambda bucket, key, data, headers=None:
                        uploaded.append((key, data, headers or {})) or "etag")
    monkeypatch.setattr(warm_mod, "page_bytes",
                        lambda path, index: (b"WEBP-" + str(index).encode(), 1, 1))

    stats = warm_mod.warm(db)

    assert stats["missing"] == 1 and stats["uploaded"] == 1
    assert [key for key, _data, _h in uploaded] == [assets[1].key]
    headers = uploaded[0][2]
    assert headers["Content-Type"] == "image/webp"
    # 内容寻址 ⇒ 真不可变，跟 nginx 那边同一套口径。
    assert headers["Cache-Control"] == warm_mod.IMMUTABLE_HEADERS["Cache-Control"]


def test_试运行不上传(monkeypatch, periods, make_voucher, db, book, store):
    voucher = _voucher(make_voucher)
    _batch(db, book, store, [(0, 1, voucher)])
    monkeypatch.setattr(warm_mod, "font_assets", lambda: [])
    monkeypatch.setattr(oss_mod, "oss_bucket", lambda cfg, **kw: _ctx(object()))
    monkeypatch.setattr(oss_mod, "iter_objects", lambda bucket, prefix: [])

    def boom(*_args, **_kwargs):
        raise AssertionError("试运行不该上传")

    monkeypatch.setattr(oss_mod, "put_bytes", boom)

    stats = warm_mod.warm(db, dry_run=True)
    assert stats["uploaded"] == 0 and stats["missing"] == 1


def _obj(key):
    return oss_mod.RemoteObject(key=key, size=1, last_modified=None)


class _ctx:
    """``oss_bucket`` 是个上下文管理器。"""

    def __init__(self, bucket):
        self.bucket = bucket

    def __enter__(self):
        return self.bucket

    def __exit__(self, *_exc):
        return False


def test_原件在摘要与渲染之间被替换就不传(monkeypatch, tmp_path):
    """键里是旧摘要、图是新内容 —— 这种对象一旦传上去就永不纠正。

    预热算摘要（``image_assets``）与渲染（``read``）是两个时刻；中间重导入
    会把同一个 ``batch_{id}.pdf`` 原地换掉。接口层有 ``_stamp`` 前后核对，
    预热这边少了它就会把新图挂到旧键上（immutable 一年，且键已存在）。
    """
    path = tmp_path / "batch_1.pdf"
    path.write_bytes(b"old")
    asset = warm_mod.PrintAsset(key="api/print/invoices/1/0.abc.webp",
                                page=(path, 0), stamp=warm_mod._stamp(path))

    path.write_bytes(b"new content")          # 重导入：同一路径换内容
    monkeypatch.setattr(warm_mod, "page_bytes", lambda p, i: (b"webp", 1, 1))

    assert asset.read() is None


def test_发票页的ContentType是webp而不是png():
    """键本身以 ``.webp`` 结尾，Content-Type 必须照键走。

    照 ``path`` 拼扩展名的那一版会得到 ``image/webp.png`` ⇒ mimetypes 猜成
    ``image/png``；nginx 给这个前缀加了 ``nosniff``，浏览器拿到声明为 PNG 的
    WebP **不显示也不报错**，页面只是少张图。发票页没有 ``path``，正是这条。
    """
    asset = warm_mod.PrintAsset(key=f"{warm_mod.INVOICE_PREFIX}/1/0.0123456789abcdef.webp")
    assert asset.content_type() == "image/webp"


def test_按批次预编码只取这一批(periods, make_voucher, db, book, store):
    """导入后预编码只做刚进来的那一批 —— 别把别的批次的页也重算一遍。

    那一批的 ``voucher_id`` 还全是 None，所以这条同时钉住「不挑有没有凭证」。
    """
    _batch(db, book, store, [(0, 2, None)])
    other = _batch(db, book, store, [(9, 1, None)])

    keys = [asset.key for asset in warm_mod.image_assets(db, other.id)]
    assert [key.rsplit("/", 1)[-1].split(".")[0] for key in keys] == ["9"]
    assert all(f"/{other.id}/" in key for key in keys)


def _ready_oss(monkeypatch, put):
    """把「OSS 就绪 + 桶能开 + 能写」换成一个假的，只留上传逻辑本身。"""
    from app.backup import config as backup_config

    monkeypatch.setattr(settings, "print_asset_base", "https://cdn.xins.live")
    monkeypatch.setattr(backup_config, "require_ready", lambda db: None)
    monkeypatch.setattr(warm_mod, "oss_config", lambda db: object())
    monkeypatch.setattr(oss_mod, "oss_bucket", lambda cfg, **kw: _ctx(object()))
    monkeypatch.setattr(oss_mod, "put_bytes", put)


def test_导入后整批编码上传不看凭证(monkeypatch, periods, db, book, store):
    """上传的发票**哪怕一张凭证都没生成**，也要编成 WebP 进 OSS。

    用户 2026-11-22 的硬要求；那一批的 ``voucher_id`` 此刻全是 None。
    """
    batch = _batch(db, book, store, [(0, 2, None), (5, 1, None)])
    uploaded: list[tuple[str, bytes, dict]] = []
    _ready_oss(monkeypatch, lambda bucket, key, data, headers=None:
               uploaded.append((key, data, headers or {})) or "etag")
    monkeypatch.setattr(warm_mod, "page_bytes", lambda p, i: (b"WEBP-x", 1, 1))

    warm_mod.preencode_batch(batch.id)

    assert [key.rsplit("/", 1)[-1].split(".")[0] for key, _d, _h in uploaded] == [
        "0", "1", "5"]
    assert all(key.endswith(".webp") for key, _d, _h in uploaded)
    assert all(headers["Content-Type"] == "image/webp"
               for _k, _d, headers in uploaded)


def test_预编码失败不动导入状态(monkeypatch, periods, db, book, store):
    """上传炸了只记日志 —— 批次状态、异常都不该漏给导入那条路。"""
    batch = _batch(db, book, store, [(0, 1, None)])
    _ready_oss(monkeypatch, lambda *a, **kw: (_ for _ in ()).throw(OSError("桶没了")))
    monkeypatch.setattr(warm_mod, "page_bytes", lambda p, i: (b"WEBP-x", 1, 1))

    warm_mod.preencode_batch(batch.id)          # 不抛

    db.refresh(batch)
    assert batch.status == "COMMITTED"
