"""2026-11-07 报表域修复的**数据库回归**（F06 / F07 / F10 / F11 / F12）。

⚠️ 本文件需要 PostgreSQL 测试库（``conftest.py`` 的 session 夹具会
``DROP SCHEMA public CASCADE``）。按本轮整改分工，**修复阶段不运行数据库用例**，
统一交最终收口阶段在隔离库里串行执行。

纯函数部分在 ``test_report_subject_codes.py`` / ``test_print_report_notices.py``
/ ``test_print_html_row_gate.py``，已在本阶段运行。
"""
from __future__ import annotations

import io

import openpyxl
import pytest
from sqlalchemy import select

from app.models import AuditLog, ReportCell, ReportCol, ReportTemplate


@pytest.fixture
def tpl(client, auth, book):
    """归属当前账套的一份资产负债表副本（写接口只认自己那份）。"""
    r = client.post(f"/api/reports/templates?book_id={book.id}", headers=auth,
                    json={"name": "报表域修复测试表", "base_code": "BALANCE_SHEET"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _cell(db, tpl_id, row_no, col_no):
    db.expire_all()
    return db.scalar(select(ReportCell).where(
        ReportCell.template_id == tpl_id, ReportCell.row_no == row_no,
        ReportCell.col_no == col_no))


# ---------------------------------------------------------------- F06 缺科目提示认简写


def test_设计器简写公式的缺科目提示真的出现在render里(client, auth, db, book, periods, tpl):
    """F06 原触发路径：前端设计器产出 ``("编码","口径")`` 简写。"""
    old = _cell(db, tpl, 2, 3).formula
    r = client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3,
                          "formula": '("9999","期末余额")'}])
    assert r.status_code == 200, r.text
    try:
        data = client.get(f"/api/reports/{tpl}/render", headers=auth,
                          params={"book_id": book.id,
                                  "period_id": periods[1].id}).json()
        missing = [n for n in data["notices"]
                   if n["code"] == "TEMPLATE_SUBJECTS_MISSING"]
        assert missing and missing[0]["codes"] == ["9999"], data["notices"]
        cell = next(c for row in data["rows"] if row["row_no"] == 2
                    for c in row["cells"] if c["col_no"] == 3)
        assert cell["value"] == "0.00"
    finally:
        client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3, "formula": old}])


# ---------------------------------------------------------------- F07 列口径与公式口径一致


def test_保存与列口径不一致的公式被400拒绝且原公式不动(
        client, auth, db, book, tpl):
    old = _cell(db, tpl, 2, 3).formula          # 期末余额列的种子公式
    r = client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3,
                          "formula": '("1001","期初余额")'}])
    assert r.status_code == 400, r.text
    assert "期初余额" in r.json()["detail"], r.json()
    assert _cell(db, tpl, 2, 3).formula == old, "400 了还是把公式改了"


def test_改列口径时已有公式对不上就400且列口径不动(client, auth, db, book, tpl):
    col = db.scalar(select(ReportCol).where(
        ReportCol.template_id == tpl, ReportCol.col_no == 3))
    old_kind = col.kind
    r = client.patch(f"/api/reports/templates/{tpl}/cols/3?book_id={book.id}",
                     headers=auth, json={"kind": "BALANCE_OPENING"})
    assert r.status_code == 400, r.text
    assert "期初余额" in r.json()["detail"] or "不一致" in r.json()["detail"]
    db.expire_all()
    assert db.scalar(select(ReportCol.kind).where(
        ReportCol.template_id == tpl, ReportCol.col_no == 3)) == old_kind


def test_空列改口径仍然允许(client, auth, db, book, tpl):
    design = client.get(f"/api/reports/{tpl}/design?book_id={book.id}",
                        headers=auth).json()
    at = design["cols"][-1]["col_no"] + 1
    r = client.post(f"/api/reports/templates/{tpl}/cols?book_id={book.id}", headers=auth,
                    json={"col_no": at, "label": "空列", "kind": "YTD_AMOUNT"})
    assert r.status_code == 201, r.text
    r = client.patch(f"/api/reports/templates/{tpl}/cols/{at}?book_id={book.id}",
                     headers=auth, json={"kind": "PERIOD_AMOUNT"})
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.scalar(select(ReportCol.kind).where(
        ReportCol.template_id == tpl, ReportCol.col_no == at)) == "PERIOD_AMOUNT"


# ---------------------------------------------------------------- F10 入参数量上限


def test_一次提交超过一万六千格被422拒绝且一行都没写(client, auth, db, book, tpl):
    # 用一个**原本不存在**的坐标：1/3 是种子模板已有的格，拿它验「没写」
    # 会把「本来就有」误判成「被写进去了」。
    payload = [{"row_no": 1, "col_no": 99, "formula": ""}] * 16001
    r = client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=payload)
    assert r.status_code == 422, r.text
    # 整批被挡在请求体校验那一层，不该留下任何一行
    assert _cell(db, tpl, 1, 99) is None


# ---------------------------------------------------------------- F12 重复坐标


def test_同一请求重复坐标被400拒绝_审计before保留原公式(client, auth, db, book, tpl):
    old = _cell(db, tpl, 2, 3).formula
    r = client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[
                       {"row_no": 2, "col_no": 3, "formula": "1+1"},
                       {"row_no": 2, "col_no": 3, "formula": "1+2"},
                   ])
    assert r.status_code == 400, r.text
    assert "重复" in r.json()["detail"]
    assert _cell(db, tpl, 2, 3).formula == old
    db.expire_all()
    entry = db.scalar(select(AuditLog).where(
        AuditLog.book_id == book.id,
        AuditLog.action == "UPDATE_REPORT_CELLS").order_by(AuditLog.id.desc()))
    assert entry is None or entry.before.get("r2c3") == old


def test_重复坐标指向不存在的格也不会半插入(client, auth, db, book, tpl):
    r = client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 99, "col_no": 99, "formula": "1"},
                         {"row_no": 99, "col_no": 99, "formula": "2"}])
    assert r.status_code == 400, r.text
    assert _cell(db, tpl, 99, 99) is None


# ---------------------------------------------------------------- F11 include_unposted 贯穿到 evaluate


def _numeric_cells(response):
    ws = openpyxl.load_workbook(io.BytesIO(response.content)).active
    return [c.value for row in ws.iter_rows() for c in row
            if isinstance(c.value, (int, float))]


def test_报表打印与导出支持include_unposted(client, auth, db, book, periods,
                                         make_voucher, tpl):
    """一条未记账凭证：**默认可见**（含未记账），显式关掉开关才不可见。

    口径是 2026-12-08 用户拍板改的：报表（页面/打印/导出）默认含未记账凭证，
    与总账/明细账/科目余额表三页一致。老口径（只含已记账）没有删 ——
    显式传 ``include_unposted=false`` 仍是它，只是**不再是默认**。
    """
    old = _cell(db, tpl, 2, 3).formula
    r = client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3,
                          "formula": '科目("1001","期末余额")'}])
    assert r.status_code == 200, r.text
    try:
        make_voucher("2026-01-05", dr=[("1001", 500, "未记账测试")],
                     cr=[("1002", 500, "未记账测试")], posted=False)
        params = {"template_id": tpl, "period_id": periods[1].id}
        # 默认：含未记账 → 纸上、文件里都有这 500
        html_def = client.get(f"/api/books/{book.id}/print/report.html",
                              headers=auth, params=params)
        assert html_def.status_code == 200, html_def.text
        assert "500.00" in html_def.text

        # 显式关掉：回到老口径
        html_no = client.get(f"/api/books/{book.id}/print/report.html",
                             headers=auth,
                             params={**params, "include_unposted": "false"})
        assert html_no.status_code == 200, html_no.text
        assert "500.00" not in html_no.text

        x_def = client.get(f"/api/books/{book.id}/print/report.xlsx", headers=auth,
                           params=params)
        assert x_def.status_code == 200, x_def.text
        assert 500 in _numeric_cells(x_def)
        x_no = client.get(f"/api/books/{book.id}/print/report.xlsx", headers=auth,
                          params={**params, "include_unposted": "false"})
        assert x_no.status_code == 200, x_no.text
        assert 500 not in _numeric_cells(x_no)
    finally:
        client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3, "formula": old}])
