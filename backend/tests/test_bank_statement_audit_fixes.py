"""2026-11 审查整改：银行流水与资金线（F25–F38）。

**分两类**：

* 纯函数用例（不碰数据库）：F25 的人工关联、F26 的 ``_must_keep``、
  F30 的重复行配对、F32 的窗口常量、F33/F68 的方向与金额键、F36 的导出断链、
  F68 的金额量化口径。这些可以脱离 PostgreSQL 单独跑。
* 数据库用例（需要真实 PostgreSQL）：F25 改金额后不重复制证、F26 重解析
  保留人工选择、F27 期初刷新、F28 改科目核对、F29 跨年同码、F30 重解析
  重复行、F31 跨年重复上传、F35 并发撞唯一约束、F37 跨年余额、F38 改码后
  旧对账单仍在资金线。**按整改阶段要求，数据库用例本轮未运行**。
"""
from __future__ import annotations

import io
import pathlib
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import openpyxl
import pytest
from sqlalchemy import select

from app.bankstatement import allocate, export, fundline, matching, semantics, service, suspicious
from app.models import (BankStatement, BankStatementRow, BankStatementRowSubject,
                        Subject, Voucher)
from app.models.bankstatement import (DIRECTION_IN, PLAN_MANUAL, STATUS_OPEN,
                                      STATUS_POSTED, STATUS_REVIEW)

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "statements"
BASE = date(2026, 9, 15)
D = Decimal


def _row_side(rid: int, amount: str = "100.00", direction: str = "OUT"):
    return allocate.RowSide(id=rid, tx_date=BASE, amount=D(amount),
                            direction=direction, seq=rid)


def _entry_side(eid: int, amount: str = "100.00", direction: str = "CREDIT",
                voucher_id: int = 7):
    return allocate.EntrySide(id=eid, voucher_id=voucher_id, voucher_no="记0007",
                              voucher_date=BASE, amount=D(amount),
                              direction=direction)


# ----------------------------------------------------------------------
# F25 · 人工关联不能因为金额被改过就收回
# ----------------------------------------------------------------------

def test_F25_人工claims金额被改过仍保留关联():
    """用户在凭证页把现金分录金额改掉之后，重算不能把「已入账」收回。

    旧实现要求分录金额与流水行**相等**才兑现 claims；金额一改，claim 落空，
    这一行退回候选，再点一次「生成流水凭证」就是同一笔钱记两遍。
    """
    rows = [_row_side(1, "100.00")]
    entries = [_entry_side(10, "120.00")]  # 凭证金额被改成了 120
    result = allocate.allocate(rows, entries, claims={1: 7})

    pair = result.pairs.get(1)
    assert pair is not None, "人工确认过的关联被收回了 —— 会再制一张凭证"
    assert pair.claimed is True
    assert pair.voucher_id == 7
    assert result.unmatched_rows == []


def test_F25_没有claims时金额不同不算同一笔():
    """反过来的边界：没有人工确认，金额不同就不该配 —— 不猜。"""
    result = allocate.allocate([_row_side(1, "100.00")],
                               [_entry_side(10, "120.00")])
    assert result.pairs == {}
    assert len(result.unmatched_rows) == 1


# ----------------------------------------------------------------------
# F26 · 重解析要搬走所有「用户动过」的状态
# ----------------------------------------------------------------------

def _orm_row(**kwargs):
    defaults = dict(seq=1, direction=DIRECTION_IN, status=STATUS_OPEN,
                    plan_status="NONE", matched_voucher_id=None,
                    matched_invoice_record_id=None, rejected_voucher_ids=[])
    defaults.update(kwargs)
    return BankStatementRow(**defaults)


def test_F26_用户动过的行都算必须保留():
    assert service._must_keep(_orm_row(plan_status=PLAN_MANUAL)) is True
    assert service._must_keep(_orm_row(status=STATUS_REVIEW)) is True
    assert service._must_keep(_orm_row(rejected_voucher_ids=[9])) is True
    assert service._must_keep(_orm_row(rejected_voucher_ids=9)) is True
    assert service._must_keep(_orm_row(rejected_voucher_ids="坏")) is False
    # 别的行照旧不保留（重建时按规则重算即可）
    assert service._must_keep(_orm_row()) is False


def test_对账能力快照容错脏JSON字段():
    from app.accounting import capabilities

    row = SimpleNamespace(
        seq=1, tx_date=None, tx_time="", direction="IN", amount=D("1"),
        balance=D("1"), summary="", purpose="", counterparty_name="",
        counterparty_account="", extra="坏", problems=123,
    )

    payload = capabilities._statement_row_payload(row)

    assert payload["extra"] == {}
    assert payload["problems"] == []


# ----------------------------------------------------------------------
# F30 · 重复键按稳定 seq 一一对应
# ----------------------------------------------------------------------

def _match_row(seq: int, rid: int, amount: str = "100.00"):
    return SimpleNamespace(id=rid, seq=seq, tx_date=BASE, amount=D(amount),
                           direction=DIRECTION_IN)


def test_F30_同日同额同向按seq一一配对_不再整次拒绝():
    keep = [_match_row(1, 101)]
    new = [_match_row(1, 201), _match_row(2, 202)]  # 解析出两行完全相同的流水
    matched = service._match_old_rows(keep, new)
    assert matched is not None, "旧实现把「候选不唯一」当成对不回去，整次拒绝了"
    assert matched[1].id == 101


def test_F30_两行旧行对应两行新行_按seq稳定对应():
    keep = [_match_row(2, 102), _match_row(1, 101)]
    new = [_match_row(2, 202), _match_row(1, 201)]
    matched = service._match_old_rows(keep, new)
    assert matched is not None
    assert matched[1].id == 101
    assert matched[2].id == 102


def test_F30_新行比旧行少_仍然整次拒绝():
    keep = [_match_row(1, 101), _match_row(2, 102)]
    assert service._match_old_rows(keep, [_match_row(1, 201)]) is None


# ----------------------------------------------------------------------
# F32/F33/F68 · 口径只有一份
# ----------------------------------------------------------------------

def test_F32_窗口常量只有一个来源():
    assert service.DEFAULT_DEDUPE_WINDOW_DAYS == allocate.PRIMARY_WINDOW_DAYS
    assert matching.MATCH_WINDOW_DAYS == allocate.PRIMARY_WINDOW_DAYS
    assert matching.EXTENDED_WINDOW_DAYS == allocate.REVIEW_WINDOW_DAYS


def test_F33_方向未知不再被当成贷方():
    assert suspicious._cash_direction("UNKNOWN") is None
    assert suspicious._cash_direction("IN") == "DEBIT"
    assert suspicious._cash_direction("OUT") == "CREDIT"


def test_F68_金额键复用权威实现且可空金额不抛异常():
    assert suspicious._amount_key(None) == ""
    assert suspicious._amount_key("3984.0") == allocate.amount_key("3984.00")
    # 认不出的金额回落原字符串，不抛 InvalidOperation
    assert suspicious._amount_key("不是数字") == "不是数字"


def test_F68_流水金额与凭证入库同一舍入口径():
    from app.accounting.util import money

    assert semantics.parse_amount("1.005") == money("1.005") == D("1.01")
    assert semantics.parse_amount("1.004") == D("1.00")


# ----------------------------------------------------------------------
# F36 · 导出与资金线用同一条断链规则
# ----------------------------------------------------------------------

def _export_line(transactions):
    return {
        "account_code": "100201",
        "account_name": "基本户",
        "bank_name": "测试银行",
        "bank_account_no": "62220001",
        "summary": {"opening_balance": "100.00", "income_total": "0.00",
                    "expense_total": "0.00", "closing_balance": "100.00"},
        "transactions": transactions,
    }


def _row_fill(ws, row: int) -> str:
    color = ws.cell(row, 1).fill.fgColor.rgb
    return str(color or "")


def test_F36_方向未知处断链_不把下一行标红():
    """方向认不出的那一行之后，余额链就断了 —— 与 fundline 同一把尺子。

    旧实现把 UNKNOWN 行的余额当成上一笔继续往下算，于是**下一行**被标红，
    而真正无法校验的是这一行（页面与导出的断点位置不一致）。
    """
    line = _export_line([
        {"tx_date": "2026-09-01", "direction": "IN", "amount": "10.00",
         "balance": "110.00"},
        {"tx_date": "2026-09-02", "direction": "UNKNOWN", "amount": "5.00",
         "balance": "999.00"},
        {"tx_date": "2026-09-03", "direction": "IN", "amount": "1.00",
         "balance": "2.00"},
    ])
    wb = openpyxl.load_workbook(io.BytesIO(export.make_workbook(line)))
    ws = wb.active
    assert not _row_fill(ws, 4).endswith("FFC7CE"), "第一行本来就接得上"
    assert not _row_fill(ws, 5).endswith("FFC7CE"), "方向未知行自身不该标红"
    assert not _row_fill(ws, 6).endswith("FFC7CE"), (
        "断链后还要标红下一行 —— 与资金线的断点位置对不上")


def test_F36_余额接不上仍然标红():
    """断链规则不能把真正的余额不符也放过。"""
    line = _export_line([
        {"tx_date": "2026-09-01", "direction": "IN", "amount": "10.00",
         "balance": "110.00"},
        {"tx_date": "2026-09-02", "direction": "IN", "amount": "1.00",
         "balance": "120.00"},
    ])
    wb = openpyxl.load_workbook(io.BytesIO(export.make_workbook(line)))
    assert _row_fill(wb.active, 5).endswith("FFC7CE")


# ----------------------------------------------------------------------
# 以下为数据库用例（本轮未运行）
# ----------------------------------------------------------------------

@pytest.fixture
def store(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "statement_storage_dir", str(tmp_path / "statements"))
    return tmp_path / "statements"


def _add_cash(db, book, code="100201", name="基本户", sort_no=1):
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    assert parent is not None
    parent.is_leaf = False
    db.flush()
    sub = Subject(book_id=book.id, year=book.start_year, code=code, name=name,
                  parent_id=parent.id, level=parent.level + 1, category="ASSET",
                  direction="DEBIT", is_leaf=True, carry_forward=False,
                  sort_no=sort_no, active=True)
    db.add(sub)
    db.flush()
    return sub


def _upload(db, book, admin_user, subject, name="招商9月.xlsx"):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    return service.upload_statement(db, book.id, admin_user, name, data, subject.id)


def _first_row(db, statement_id):
    return db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == statement_id
    ).order_by(BankStatementRow.seq)).first()


def test_F25_改凭证金额后不再生成第二张凭证(db, book, admin_user, store, subjects):
    cash = _add_cash(db, book)
    uploaded = _upload(db, book, admin_user, cash)
    row = _first_row(db, uploaded["id"])
    service.set_row_direction(db, book.id, row.id, DIRECTION_IN)
    service.update_row(db, book.id, row.id,
                       {"plan_subject_id": subjects["560202"].id})
    first = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert first["created_count"] == 1
    voucher = db.get(Voucher, first["created"][0]["voucher_id"])
    cash_entry = next(e for e in voucher.entries
                      if e.subject_id == uploaded["account_subject_id"])
    cash_entry.amount = cash_entry.amount + D("10.00")   # 用户改错了金额
    db.flush()

    again = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert again["created_count"] == 0, "同一笔钱生成了第二张凭证"
    db.refresh(row)
    assert row.status == STATUS_POSTED
    assert row.matched_voucher_id == voucher.id
    assert db.scalar(select(Voucher.id).where(
        Voucher.book_id == book.id, Voucher.id != voucher.id).limit(1)) is None


def test_F26_重解析保留人工科目与判否记录(db, book, admin_user, store, subjects,
                                          make_voucher):
    cash = _add_cash(db, book)
    uploaded = _upload(db, book, admin_user, cash)
    row = _first_row(db, uploaded["id"])
    voucher = make_voucher("2026-09-15",
                           dr=[("560202", D("1"), "占位")],
                           cr=[("1001", D("1"), "占位")])
    row.plan_status = PLAN_MANUAL
    row.status = STATUS_REVIEW
    row.review_voucher_id = voucher.id
    row.rejected_voucher_ids = [voucher.id]
    db.add(BankStatementRowSubject(row_id=row.id,
                                   subject_id=subjects["560202"].id,
                                   amount=row.amount, source=PLAN_MANUAL,
                                   sort_no=1))
    db.flush()
    seq = row.seq

    service.reparse_statement(db, book.id, uploaded["id"])

    fresh = db.scalar(select(BankStatementRow).where(
        BankStatementRow.statement_id == uploaded["id"],
        BankStatementRow.seq == seq))
    assert fresh is not None
    assert fresh.plan_status == PLAN_MANUAL, "人工指定的科目状态被抹掉了"
    assert fresh.status == STATUS_REVIEW, "待复核状态被抹掉了"
    assert fresh.review_voucher_id == voucher.id
    assert fresh.rejected_voucher_ids == [voucher.id], "判过「不是同一笔」的记录被抹掉了"
    assert [item.subject_id for item in fresh.plan_subjects] == [subjects["560202"].id]


def test_F26_重解析容错标量判否编号(db, book, admin_user, store, subjects,
                                    make_voucher):
    cash = _add_cash(db, book)
    uploaded = _upload(db, book, admin_user, cash)
    row = _first_row(db, uploaded["id"])
    voucher = make_voucher("2026-09-15",
                           dr=[("560202", D("1"), "占位")],
                           cr=[("1001", D("1"), "占位")])
    row.rejected_voucher_ids = voucher.id
    db.flush()
    seq = row.seq

    service.reparse_statement(db, book.id, uploaded["id"])

    fresh = db.scalar(select(BankStatementRow).where(
        BankStatementRow.statement_id == uploaded["id"],
        BankStatementRow.seq == seq))
    assert fresh is not None
    assert fresh.rejected_voucher_ids == [voucher.id]


def test_F27_重解析刷新期初余额(db, book, admin_user, store, subjects):
    cash = _add_cash(db, book)
    uploaded = _upload(db, book, admin_user, cash)
    statement = db.get(BankStatement, uploaded["id"])
    correct = statement.opening_balance
    assert statement.closing_balance is not None
    statement.opening_balance = correct - D("1.00")  # 陈旧值
    db.flush()

    service.reparse_statement(db, book.id, statement.id)
    db.refresh(statement)
    assert statement.opening_balance == correct, "重解析没有刷新期初 —— 资金线会误报期初不符"
    assert (statement.closing_balance - statement.income_total
            + statement.expense_total) == statement.opening_balance


def test_F28_改科目核对该分录是否就是这一行(db, book, admin_user, store, subjects,
                                          make_voucher):
    cash = _add_cash(db, book)
    uploaded = _upload(db, book, admin_user, cash)
    row = _first_row(db, uploaded["id"])
    # 一张记在**另一个银行账户**上的分录：方向/金额都与这一行对不上。
    # 不能拿 1001（库存现金）—— 对账口径只认 1002 银行账户，1001 在更早的
    # 「不是现金科目」那道闸就被挡下，走不到这里要验的「对不上」。
    other = _add_cash(db, book, code="100202", name="另一账户", sort_no=2)
    voucher = make_voucher("2026-09-15",
                           dr=[("560202", D("90"), "费用")],
                           cr=[("100202", D("90"), "付款")])
    entry = next(e for e in voucher.entries if e.subject_id == other.id)

    with pytest.raises(ValueError) as excinfo:
        service.reclassify_row_subject(db, book.id, row.id, entry.id, admin_user)
    assert "对不上" in str(excinfo.value)


def test_F29_可改科目不推销同一账户的另一年度行(db, book, admin_user, store):
    from app.accounting.periods import ensure_periods
    from app.accounting.vouchers import create_voucher
    from app.accounting.years import copy_chart, ensure_book_year

    cash26 = _add_cash(db, book)
    ensure_book_year(db, book, 2027)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, book.start_year, 2027)
    db.flush()
    cash27 = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == 2027,
        Subject.code == "100201"))
    assert cash27 is not None

    # 对账单绑在 2026 年的科目行上，流水期间落在 2027 年（跨年对账单）。
    statement = service.upload_statement(
        db, book.id, admin_user, "跨年.xlsx",
        _cross_year_csv(), cash26.id)
    statement_row = db.get(BankStatement, statement["id"])
    row = _first_row(db, statement["id"])

    # 2027 年度同一编码科目上记一笔与流水同额同向的现金分录。
    create_voucher(
        db, book_id=book.id, user=admin_user,
        voucher_date=date(2027, 1, 15),
        entries=[
            {"subject_id": cash27.id, "direction": "DEBIT",
             "amount": "100.00", "summary": "同账户另一年"},
            {"subject_id": subjects_2027(db, book, "560202"),
             "direction": "CREDIT", "amount": "100.00", "summary": "占位"},
        ], commit=False)

    candidates = matching.reclassify_candidates(db, book.id, statement_row, [row])
    assert candidates.get(row.id, []) == [], (
        "同一账户（同编码、另一年度行）被当成了「记在别的科目上」的候选")


def test_F30_重解析同日同额同向两行不再整次拒绝(db, book, admin_user, store, subjects,
                                          make_voucher):
    cash = _add_cash(db, book)
    data = ("交易日期,交易时间,收入,支出,余额,交易类型,交易备注\n"
            "2026-09-01,10:00:00,100.00,0.0,100.00,行内转账,重复A\n"
            "2026-09-01,10:00:00,100.00,0.0,200.00,行内转账,重复B\n").encode()
    uploaded = service.upload_statement(db, book.id, admin_user, "重复.csv",
                                        data, cash.id)
    assert uploaded["row_count"] == 2
    row = _first_row(db, uploaded["id"])
    voucher = make_voucher("2026-09-01",
                           dr=[("560202", D("1"), "占位")],
                           cr=[("1001", D("1"), "占位")])
    row.status = STATUS_POSTED
    row.matched_voucher_id = voucher.id
    db.flush()

    service.reparse_statement(db, book.id, uploaded["id"])
    fresh = db.scalar(select(BankStatementRow).where(
        BankStatementRow.statement_id == uploaded["id"],
        BankStatementRow.seq == row.seq))
    assert fresh is not None
    assert fresh.matched_voucher_id == voucher.id


def test_F31_跨年度同一账户重复上传只忽略重复流水(db, book, admin_user, store):
    """科目编码跨年对得上 —— 第二年再传同一份，不建第二份、不再收一遍。"""
    from app.accounting.years import copy_chart, ensure_book_year

    cash26 = _add_cash(db, book)
    first = _upload(db, book, admin_user, cash26)
    db.commit()
    ensure_book_year(db, book, 2027)
    copy_chart(db, book.id, book.start_year, 2027)
    db.flush()
    cash27 = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == 2027,
        Subject.code == "100201"))
    assert cash27 is not None

    again = _upload(db, book, admin_user, cash27, name="招商9月-再传.xlsx")
    assert again["id"] == first["id"]
    assert again["duplicates_ignored"] == first["row_count"]
    assert len(db.scalars(select(BankStatement).where(
        BankStatement.book_id == book.id)).all()) == 1


def test_F35_并发撞唯一约束给人话且不留孤儿原件(db, book, admin_user, store, monkeypatch):
    cash = _add_cash(db, book)
    _upload(db, book, admin_user, cash)
    db.commit()
    before = {p for p in pathlib.Path(store).rglob("*") if p.is_file()}

    # 模拟「两个请求同时过了普通查询」：前缀查询全部放行，让后一个
    # INSERT 真的去撞 uq_bank_statement_book_subject_period。
    monkeypatch.setattr(service, "_existing_statement", lambda *a, **k: None)
    monkeypatch.setattr(service, "_drop_known_rows",
                        lambda db_, book_id, subject_id, rows: (list(rows), None))
    with pytest.raises(ValueError) as excinfo:
        _upload(db, book, admin_user, cash, name="招商9月-并发.xlsx")
    message = str(excinfo.value)
    assert "已经有一份对账单" in message
    assert "数据库内部错误" not in message
    after = {p for p in pathlib.Path(store).rglob("*") if p.is_file()}
    assert after == before, "回滚后磁盘上留下了没人引用的孤儿原件"


def test_唯一约束兜底命中已有对账单时仍须并入新流水和原件(
    db, book, admin_user, store, monkeypatch,
):
    cash = _add_cash(db, book)
    first = _upload(db, book, admin_user, cash)
    db.commit()

    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    marker = "交易日期,交易时间,收入,支出,余额,交易类型,交易备注".encode()
    changed = data.replace(
        marker,
        marker + "\r\n20260920,09:00:00,500.00,,37000000.00,汇入汇款,新增一笔".encode(),
    )

    original = service._existing_statement
    calls = 0

    def miss_first(*args, **kwargs):
        nonlocal calls
        calls += 1
        return None if calls == 1 else original(*args, **kwargs)

    monkeypatch.setattr(service, "_existing_statement", miss_first)
    uploaded = service.upload_statement(
        db, book.id, admin_user, "招商9月-并发补传.xlsx", changed, cash.id)
    db.commit()
    db.expire_all()

    assert uploaded["id"] == first["id"]
    assert uploaded["rows_received"] == 6
    assert uploaded["duplicates_ignored"] == 5
    assert uploaded["row_count"] == 6
    rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == first["id"])).all()
    assert len(rows) == 6

    from app.models import BankStatementSource
    sources = db.scalars(select(BankStatementSource).where(
        BankStatementSource.statement_id == first["id"]).order_by(
        BankStatementSource.id)).all()
    assert [source.filename for source in sources][-1] == "招商9月-并发补传.xlsx"
    assert (pathlib.Path(store) / sources[-1].file_path).exists()


def test_F37_跨年对账单按科目编码取另一年度余额(db, book, admin_user,
                                          make_voucher):
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart, ensure_book_year

    cash26 = _add_cash(db, book)
    ensure_book_year(db, book, 2027)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, book.start_year, 2027)
    db.flush()
    voucher = make_voucher("2027-01-15",
                           dr=[("100201", D("1000"), "收款")],
                           cr=[("560301", D("1000"), "收入")])
    statement = BankStatement(
        book_id=book.id, account_subject_id=cash26.id,
        account_subject_code="100201", filename="跨年.xlsx", file_path="x",
        container_format="XLSX", bank_name="测试银行", account_no="1",
        period_start=date(2027, 1, 1), period_end=date(2027, 1, 31),
        opening_balance=D("0"), closing_balance=D("1000"), row_count=0,
        parse_status="OK", uploaded_by="t")
    db.add(statement)
    db.flush()

    result = service.reconcile_balance(db, book.id, statement.id)
    assert result["available"] is True
    assert result["difference"] == "0.00", result
    assert result["verdict"] == "MATCH", result
    assert voucher.id


def test_F78_制证失败保留原状态且仍可重试(db, book, admin_user, store, subjects,
                                    make_voucher):
    cash = _add_cash(db, book)
    uploaded = _upload(db, book, admin_user, cash)
    row = _first_row(db, uploaded["id"])
    service.set_row_direction(db, book.id, row.id, DIRECTION_IN)
    service.update_row(db, book.id, row.id,
                       {"plan_subject_id": subjects["560202"].id})
    # 造一张 10 月已记账凭证：会把 9 月及以前的期间标成已结账。
    make_voucher("2026-10-15",
                 dr=[("560202", D("1"), "占位")],
                 cr=[("1001", D("1"), "占位")], posted=True)

    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert result["created_count"] == 0
    assert result["failures"], "前置条件：制证应当因为期间已结账而失败"

    db.refresh(row)
    assert row.plan_status == PLAN_MANUAL, (
        "失败把 plan_status 改成了 PENDING —— 界面会说「对方科目待确认」，"
        "反结账后重试也不会再处理这一行")
    assert any("制证失败" in str(p) for p in row.problems), "失败原因没有留下"

    plan = service.plan_vouchers(db, book.id, uploaded["id"])
    assert row.id in [item["id"] for item in plan["candidates"]], (
        "失败后这一行不再是可制证候选 —— 反结账后点重试不会生成")


def test_F38_跨年改科目编码后旧对账单仍在资金线(db, book):
    from app.accounting.years import copy_chart, ensure_book_year

    cash26 = _add_cash(db, book)
    statement = BankStatement(
        book_id=book.id, account_subject_id=cash26.id,
        account_subject_code="100201", filename="2026年12月.xlsx",
        file_path="x", container_format="XLSX", bank_name="测试银行",
        account_no="1", period_start=date(2026, 12, 1),
        period_end=date(2026, 12, 31), opening_balance=D("1000"),
        closing_balance=D("1100"), row_count=1, parse_status="OK",
        uploaded_by="t")
    db.add(statement)
    db.flush()
    db.add(BankStatementRow(statement_id=statement.id, book_id=book.id, seq=1,
                            tx_date=date(2026, 12, 31), direction=DIRECTION_IN,
                            amount=D("100"), balance=D("1100")))
    db.flush()

    ensure_book_year(db, book, 2027)
    copy_chart(db, book.id, book.start_year, 2027)
    db.flush()
    cash27 = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == 2027,
        Subject.code == "100201"))
    assert cash27 is not None
    cash27.code = "100299"       # 该年度无发生额，允许改码
    db.flush()

    line = fundline.account_line(db, book.id, cash27.id)
    assert line["summary"]["statement_count"] == 1, (
        "改码后旧对账单从资金线整份消失了")
    assert line["summary"]["transaction_count"] == 1
    # 同一账户在 all_issues 里不能按新旧两个编码各报一次
    issues = fundline.all_issues(db, book.id)
    assert len(issues["accounts"]) <= 1


def _cross_year_csv() -> bytes:
    return ("交易日期,交易时间,收入,支出,余额,交易类型,交易备注\n"
            "2027-01-15,10:00:00,100.00,0.0,100.00,行内转账,跨年\n").encode()


def subjects_2027(db, book, code):
    return db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == 2027, Subject.code == code)).id
