"""凭证导入的四条发现：F14（失败明细被丢）、F15（接上一张的判据）、
F16（导入的凭证号会把期间锁死）、F20（暂存与确认之间科目表改了）。

带 DB 的端到端用例在最终串行收口的隔离库中真实执行。
"""
from __future__ import annotations

import io

import pytest
from sqlalchemy import select

from app.accounting import importer

HEADER = ["日期", "凭证号", "摘要", "科目编码", "借方", "贷方"]

#: 本阶段禁跑数据库用例（F14/F16/F20 的端到端回归留给最终串行收口）。

def _xlsx(rows: list[list]) -> bytes:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(HEADER)
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _upload(client, auth, book, data: bytes):
    return client.post(f"/api/books/{book.id}/vouchers/import", headers=auth,
                       files={"file": ("导入.xlsx", data,
                                      "application/vnd.openxmlformats-officedocument."
                                      "spreadsheetml.sheet")})


# --------------------------------------------------------------------------- F15 · 接上一张的判据


def test_日期逐行重复且凭证号留空_算接上一张():
    """「日期列逐行重复、凭证号留空交给系统编号」的排版，原来每行都被拆成一张
    单边凭证，预览里每张都误报「借贷不平衡」—— 把排版问题说成了金额问题。"""
    current = {"voucher_date_raw": "2026-03-01", "voucher_no": None}
    assert importer._continues_voucher(current, "2026-03-01", "") is True


def test_序时账_日期与凭证号都相同_算接上一张():
    current = {"voucher_date_raw": "2026-03-01", "voucher_no": "记0001"}
    assert importer._continues_voucher(current, "2026-03-01", "记0001") is True


def test_日期相同但凭证号不同_算新的一张():
    current = {"voucher_date_raw": "2026-03-01", "voucher_no": "记0001"}
    assert importer._continues_voucher(current, "2026-03-01", "记0002") is False


def test_日期不同_算新的一张():
    current = {"voucher_date_raw": "2026-03-01", "voucher_no": None}
    assert importer._continues_voucher(current, "2026-03-02", "") is False


def test_还没有当前凭证_不算接上一张():
    assert importer._continues_voucher(None, "2026-03-01", "") is False


# --------------------------------------------------------------------------- F14 · 失败明细说人话


def test_失败明细带上行号凭证号与原因():
    line = importer._failed_line({"line": 12, "voucher_no": "记0003",
                                   "error": "凭证号记0003已经有一张了"})
    assert "第 12 行" in line, line
    assert "记0003" in line, line
    assert "凭证号记0003已经有一张了" in line, line


def test_没有凭证号时也说得出是哪一张():
    line = importer._failed_line({"line": 7, "voucher_no": None, "error": "日期无法识别"})
    assert "第 7 行" in line and "无" in line and "日期无法识别" in line


# --------------------------------------------------------------------------- F20 · 提交时按编码重解科目


class _FakeSubject:
    def __init__(self, ident, code, is_leaf=True):
        self.id = ident
        self.code = code
        self.name = code + " 名称"
        self.is_leaf = is_leaf


def test_提交时按编码重新解析科目_不认暂存时的旧id():
    """暂存包存的是科目 id；科目表覆盖导入会「删旧建新」，id 全变。
    提交时按 payload 里的编码 + 年度重找，才能扛过这次覆盖。"""
    cache = {2026: {"1001": _FakeSubject(42, "1001")}}
    voucher = {"voucher_date": "2026-03-01",
               "entries": [{"subject_code": "1001", "subject_id": 7,
                            "direction": "DEBIT", "amount": "10.00", "summary": "x"}]}
    entries = importer._resolve_entries(None, 1, voucher, cache)
    assert entries[0]["subject_id"] == 42, entries
    assert entries[0]["amount"] == "10.00"


def test_科目已不在当年科目表里_报错让用户重新上传():
    cache = {2026: {}}
    voucher = {"voucher_date": "2026-03-01",
               "entries": [{"subject_code": "1001", "subject_id": 7,
                            "direction": "DEBIT", "amount": "10.00", "summary": "x"}]}
    with pytest.raises(ValueError) as exc:
        importer._resolve_entries(None, 1, voucher, cache)
    assert "1001" in str(exc.value)
    assert "重新上传" in str(exc.value)


def test_科目变成非末级_拒绝记账():
    cache = {2026: {"1001": _FakeSubject(42, "1001", is_leaf=False)}}
    voucher = {"voucher_date": "2026-03-01",
               "entries": [{"subject_code": "1001", "subject_id": 7,
                            "direction": "DEBIT", "amount": "10.00", "summary": "x"}]}
    with pytest.raises(ValueError) as exc:
        importer._resolve_entries(None, 1, voucher, cache)
    assert "不是明细科目" in str(exc.value)


# --------------------------------------------------------------------------- 端到端（本阶段不跑）


def test_提交失败时回执带逐张明细(client, auth, db, book, admin_user, make_voucher):
    """F14：原来只回一句「N 张凭证导入失败」，失败明细整包丢掉。

    失败用**已结账的期间**来造：号撞了不再是失败（导入会顺延改号），
    拿撞号当失败源会让这条用例悄悄测不到东西。
    """
    from app.accounting.periods import carry_forward_profit, close_period
    from app.accounting.vouchers import post_vouchers
    from app.models import ImportBatch
    from app.models import Period

    v = make_voucher("2026-01-05", dr=[("1001", 100, "x")], cr=[("5001", 100, "x")])
    post_vouchers(db, book.id, [v.id], admin_user)
    jan = db.scalar(select(Period).where(Period.book_id == book.id, Period.month == 1))
    carry_forward_profit(db, book.id, jan, admin_user)
    close_period(db, jan, admin_user)

    data = _xlsx([["2026-01-06", "记0001", "收租金", "1001", 100, None],
                  [None, None, "收租金", "5001", None, 100]])
    r = _upload(client, auth, book, data)
    assert r.status_code == 200, r.text
    batch_id = r.json()["batch_id"]

    c = client.post(f"/api/books/{book.id}/vouchers/import/{batch_id}/commit", headers=auth)
    assert c.status_code == 400, c.text
    detail = c.json()["detail"]
    assert isinstance(detail, dict), detail
    assert detail["failed"], detail
    first = detail["failed"][0]
    assert first.get("line"), first
    assert first.get("error"), first
    batch = db.get(ImportBatch, batch_id)
    assert "记0001" in batch.message, batch.message


def test_导入的凭证字与已有凭证混用_当场提示(client, auth, db, book, subjects, make_voucher):
    """F16：导入的凭证号原样入库，混用凭证字会让该期间既不能记账也不能结账；
    原来要等到月底结账才炸出来。"""
    make_voucher("2026-01-05", dr=[("1001", 100, "x")], cr=[("5001", 100, "x")])
    data = _xlsx([["2026-01-06", "银0001", "收租金", "1001", 100, None],
                  [None, None, "收租金", "5001", None, 100]])
    r = _upload(client, auth, book, data)
    assert r.status_code == 200, r.text
    batch_id = r.json()["batch_id"]

    c = client.post(f"/api/books/{book.id}/vouchers/import/{batch_id}/commit", headers=auth)
    assert c.status_code == 200, c.text
    message = c.json()["message"]
    assert "混用" in message or "断号" in message, message


def test_暂存期间科目表被覆盖_提交仍按编码找到科目(client, auth, db, book, subjects):
    """F20：暂存到确认之间改一次科目表，原来整批作废且原因不可见。"""
    from app.models import Subject

    data = _xlsx([["2026-01-06", "记0001", "收租金", "1001", 100, None],
                  [None, None, "收租金", "5001", None, 100]])
    r = _upload(client, auth, book, data)
    assert r.status_code == 200, r.text
    batch_id = r.json()["batch_id"]

    # 模拟「科目表覆盖导入」：删掉旧科目、按同编码重建新行（id 全变）。
    old = [subjects["1001"], subjects["5001"]]
    for s in old:
        db.delete(s)
    db.flush()
    for s in old:
        db.add(Subject(book_id=s.book_id, year=s.year, code=s.code, name=s.name,
                       level=s.level, category=s.category, direction=s.direction,
                       is_leaf=s.is_leaf, active=s.active))
    db.commit()

    c = client.post(f"/api/books/{book.id}/vouchers/import/{batch_id}/commit", headers=auth)
    assert c.status_code == 200, c.text
    assert c.json()["created"] == 1, c.text
    assert db.scalars(select(Subject).where(Subject.book_id == book.id)).all()
