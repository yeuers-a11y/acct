"""处理历史按会计期间、以及「新建科目」用的未匹配发票清单。

期间归属按**票的日期**，不是按上传时间 —— 2026-11-17 线上实测改的：
「10 月的票 11-17 传，顶栏停在 10 月」，按上传月过滤的话这条批次在
10 月一屏都不显示，用户会以为没传上来。

* 处理历史按批次里**发票的开票日期**归期；一张票都没有日期的批次才退回
  按上传时间归期（它本来就没法归期）；
* 未匹配清单按**当前**规则现算，不读上次预览落库的结论 —— 规则刚配好的
  发票不该又被列出来让用户再建一条。
"""
from __future__ import annotations

import pathlib
from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.invoice import service

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "invoices"
BUYER_TAX_ID = "91420100MA1234567X"

#: 夹具里的两张票开票日期是 2026-10-08 / 2026-10-09（真实可解析的电子发票
#: PDF），所以「它们属于哪一期」是固定的，不跟着跑测试的日子飘。
INVOICE_PERIOD = (2026, 10)


@pytest.fixture
def store(tmp_path, monkeypatch):
    """发票原件落到临时目录 —— 绝不写进仓库的 data/invoices。"""
    monkeypatch.setattr(settings, "invoice_storage_dir", str(tmp_path / "invoices"))
    return tmp_path / "invoices"


@pytest.fixture
def configured(db, book):
    """配好本方税号：判得出进项/销项，「匹配不上规则」才有意义。"""
    service.save_config(db, book.id, {"taxpayer_id": BUYER_TAX_ID})
    return book


def _pdf(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _uploaded_at(db, batch, when: datetime) -> None:
    """把批次的上传时间挪到指定时刻。"""
    batch.created_at = when
    db.commit()


# ------------------------------------------------------------ 处理历史按期间


def test_处理历史按票的日期归期_不是按上传时间(db, store, configured, admin_user):
    """线上实测：10 月的票 11 月传 —— 10 月那一屏必须看得到这个批次。"""
    batch = service.create_batch(db, configured.id, admin_user,
                                 [("十月.pdf", _pdf("inv_a.pdf"))])
    _uploaded_at(db, batch, datetime(2026, 11, 17, 16, 39, tzinfo=service.BUSINESS_TZ))

    rows = service.list_batches(db, configured.id, year=2026, month=10)
    assert [row.id for row in rows] == [batch.id], \
        "票是 10 月的，就得在 10 月的历史里，不能按上传时间算"

    # 上传时间落在 11 月，也不该把 10 月的票搬到 11 月去
    assert service.list_batches(db, configured.id, year=2026, month=11) == []

    # 不带期间的老调用方（测试、内部）仍然拿全量，行为不变
    assert [row.id for row in service.list_batches(db, configured.id)] == [batch.id]


def test_一张票都没有日期的批次退回上传月(db, store, configured, admin_user):
    """票面没日期的批次没法归期，只能退回上传时间。"""
    batch = service.create_batch(db, configured.id, admin_user,
                                 [("无日期.pdf", _pdf("inv_a.pdf"))])
    for record in batch.invoices:
        record.issue_date = None
    _uploaded_at(db, batch, datetime(2026, 10, 15, 9, 0, tzinfo=service.BUSINESS_TZ))

    assert [row.id for row in service.list_batches(db, configured.id, year=2026, month=10)] \
        == [batch.id]
    assert service.list_batches(db, configured.id, year=2026, month=11) == []


def test_期间边界按东八区算(db, store, configured, admin_user):
    """月初 00:30（北京时间）传的票属于这个月 —— 按 UTC 算会落到上个月。"""
    batch = service.create_batch(db, configured.id, admin_user,
                                 [("无日期.pdf", _pdf("inv_a.pdf"))])
    for record in batch.invoices:
        record.issue_date = None
    start, _ = service._period_bounds(2026, 10)
    _uploaded_at(db, batch, start + timedelta(minutes=30))

    assert [row.id for row in service.list_batches(db, configured.id, year=2026, month=10)] \
        == [batch.id]

    # 上个月最后一刻传的归上个月
    _uploaded_at(db, batch, start - timedelta(minutes=30))
    assert service.list_batches(db, configured.id, year=2026, month=10) == []
    assert [row.id for row in service.list_batches(db, configured.id, year=2026, month=9)] \
        == [batch.id]


# ------------------------------------------------------------ 未匹配发票清单


def test_未匹配清单列出没命中规则的发票(db, store, configured, admin_user):
    batch = service.create_batch(db, configured.id, admin_user,
                                 [("十月.pdf", _pdf("inv_a.pdf"))])
    year, month = INVOICE_PERIOD
    rows = service.unmatched_invoices(db, configured.id, year, month)

    assert rows, "一条规则都没配，发票项目都该算匹配不上"
    assert {row["record_id"] for row in rows} == {record.id for record in batch.invoices}
    assert all(row["invoice_type"] == "INPUT" for row in rows)
    assert all(row["match_type"] == "ITEM" for row in rows), "进项默认按项目名称"
    assert all(row["keyword"].strip() for row in rows), "关键词要预填，不能空着让用户自己抄"


def test_配好规则后同一行不再算未匹配(db, store, configured, admin_user, subjects):
    service.create_batch(db, configured.id, admin_user,
                         [("十月.pdf", _pdf("inv_a.pdf"))])
    year, month = INVOICE_PERIOD
    before = service.unmatched_invoices(db, configured.id, year, month)
    target = before[0]

    service.create_rule(db, configured.id, admin_user, {
        "match_type": "ITEM", "invoice_type": "INPUT",
        "keyword": target["keyword"], "subject_id": subjects["560202"].id,
        "priority": 0, "active": True,
    })

    after = service.unmatched_invoices(db, configured.id, year, month)
    keys = {(row["record_id"], row["line_index"]) for row in after}
    assert (target["record_id"], target["line_index"]) not in keys, \
        "规则配好了，这一行就不该再列出来"


def test_已忽略的发票不进未匹配清单(db, store, configured, admin_user):
    batch = service.create_batch(db, configured.id, admin_user,
                                 [("十月.pdf", _pdf("inv_a.pdf"))])
    record = batch.invoices[0]
    record.status = "IGNORED"
    db.commit()

    year, month = INVOICE_PERIOD
    rows = service.unmatched_invoices(db, configured.id, year, month)
    assert all(row["record_id"] != record.id for row in rows)


def test_别的期间的发票不进本期未匹配清单(db, store, configured, admin_user):
    """夹具的票是 10 月的 —— 11 月那一屏不该有它们。"""
    service.create_batch(db, configured.id, admin_user,
                         [("十月.pdf", _pdf("inv_a.pdf"))])

    assert service.unmatched_invoices(db, configured.id, 2026, 11) == []


# ------------------------------------------------------------------ 接口层


def test_接口_按期间取批次与未匹配清单(client, auth, db, configured, store, admin_user):
    service.create_batch(db, configured.id, admin_user,
                         [("十月.pdf", _pdf("inv_a.pdf"))])
    params = {"year": INVOICE_PERIOD[0], "month": INVOICE_PERIOD[1]}

    listed = client.get(f"/api/books/{configured.id}/invoices/batches", headers=auth, params=params)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1

    miss = client.get(f"/api/books/{configured.id}/invoices/unmatched", headers=auth, params=params)
    assert miss.status_code == 200, miss.text
    assert miss.json(), "本期的发票该被列出来"

    # 期间是必给参数：不给就是请求写错了，不能悄悄退回全量
    assert client.get(f"/api/books/{configured.id}/invoices/unmatched", headers=auth).status_code == 422


def test_接口_只给年和月一个算写错了(client, auth, db, configured, store, admin_user):
    assert client.get(f"/api/books/{configured.id}/invoices/unmatched", headers=auth,
                      params={"year": 2026}).status_code == 422
