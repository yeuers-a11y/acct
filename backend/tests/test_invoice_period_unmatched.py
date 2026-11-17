"""处理历史按会计期间、以及「新建科目」用的未匹配发票清单。

两件事都只谈**本会计期间上传的批次**：

* 处理历史按 ``created_at`` 的东八区月份归属 —— 页面问的是「本期传过
  什么」，而一批票的入账日期可以跨月、也可以人工改；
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


def _this_month() -> tuple[int, int]:
    now = datetime.now(service.BUSINESS_TZ)
    return now.year, now.month


# ------------------------------------------------------------ 处理历史按期间


def test_处理历史只给本期上传的批次(db, store, configured, admin_user):
    recent = service.create_batch(db, configured.id, admin_user, [("本月.pdf", _pdf("inv_a.pdf"))])
    old = service.create_batch(db, configured.id, admin_user, [("上月.pdf", _pdf("inv_b.pdf"))])
    old.created_at = datetime.now(service.BUSINESS_TZ) - timedelta(days=40)
    db.commit()

    year, month = _this_month()
    rows = service.list_batches(db, configured.id, year=year, month=month)
    assert [row.id for row in rows] == [recent.id], "上个月传的批次不该出现在本期"

    # 不带期间的老调用方（测试、内部）仍然拿全量，行为不变
    assert {row.id for row in service.list_batches(db, configured.id)} == {recent.id, old.id}


def test_期间边界按东八区算(db, store, configured, admin_user):
    """月初 00:30（北京时间）传的票属于这个月 —— 按 UTC 算会落到上个月。"""
    batch = service.create_batch(db, configured.id, admin_user, [("月初.pdf", _pdf("inv_a.pdf"))])
    year, month = _this_month()
    start, _ = service._period_bounds(year, month)
    batch.created_at = start + timedelta(minutes=30)
    db.commit()

    rows = service.list_batches(db, configured.id, year=year, month=month)
    assert [row.id for row in rows] == [batch.id]


# ------------------------------------------------------------ 未匹配发票清单


def test_未匹配清单列出没命中规则的发票(db, store, configured, admin_user):
    batch = service.create_batch(db, configured.id, admin_user, [("十月.pdf", _pdf("inv_a.pdf"))])
    year, month = _this_month()
    rows = service.unmatched_invoices(db, configured.id, year, month)

    assert rows, "一条规则都没配，发票项目都该算匹配不上"
    assert {row["record_id"] for row in rows} == {record.id for record in batch.invoices}
    assert all(row["invoice_type"] == "INPUT" for row in rows)
    assert all(row["match_type"] == "ITEM" for row in rows), "进项默认按项目名称"
    assert all(row["keyword"].strip() for row in rows), "关键词要预填，不能空着让用户自己抄"


def test_配好规则后同一行不再算未匹配(db, store, configured, admin_user, subjects):
    service.create_batch(db, configured.id, admin_user, [("十月.pdf", _pdf("inv_a.pdf"))])
    year, month = _this_month()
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
    batch = service.create_batch(db, configured.id, admin_user, [("十月.pdf", _pdf("inv_a.pdf"))])
    record = batch.invoices[0]
    record.status = "IGNORED"
    db.commit()

    year, month = _this_month()
    rows = service.unmatched_invoices(db, configured.id, year, month)
    assert all(row["record_id"] != record.id for row in rows)


def test_上个月传的批次不进本期未匹配清单(db, store, configured, admin_user):
    batch = service.create_batch(db, configured.id, admin_user, [("上月.pdf", _pdf("inv_a.pdf"))])
    batch.created_at = datetime.now(service.BUSINESS_TZ) - timedelta(days=40)
    db.commit()

    year, month = _this_month()
    assert service.unmatched_invoices(db, configured.id, year, month) == []


# ------------------------------------------------------------------ 接口层


def test_接口_按期间取批次与未匹配清单(client, auth, db, configured, store, admin_user):
    service.create_batch(db, configured.id, admin_user, [("十月.pdf", _pdf("inv_a.pdf"))])
    year, month = _this_month()
    params = {"year": year, "month": month}

    listed = client.get(f"/api/books/{configured.id}/invoices/batches", headers=auth, params=params)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1

    miss = client.get(f"/api/books/{configured.id}/invoices/unmatched", headers=auth, params=params)
    assert miss.status_code == 200, miss.text
    assert miss.json(), "本期的发票该被列出来"

    # 期间是必给参数：不给就是请求写错了，不能悄悄退回全量
    assert client.get(f"/api/books/{configured.id}/invoices/unmatched", headers=auth).status_code == 422
