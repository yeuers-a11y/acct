"""报表取数口径：**默认含未记账凭证**（2026-12-08 用户拍板）。

**为什么有这条用例**
--------------------
报表这一侧以前默认只含已记账（``include_unposted=False``），而总账/明细账/
科目余额表三页默认含未记账 —— 两边各挑各的默认，报表与账簿页长期是两套数。
月底集中记账之前账上几乎全是未记账凭证，报表默认排除的话，资产负债表
几乎是空的，看着像账丢了。

所以 2026-12-08 起：**报表（页面/打印/导出/落库）默认含未记账凭证**。
老口径没有删 —— 显式传 ``include_unposted=false`` 仍是它，只是不再是默认。

**本页钉住的不变量**
--------------------
* 页面、打印、导出三条通道**默认口径一致**（含未记账）——
  屏幕上是什么数，纸上就是什么数；
* 口径是**一个开关**而不是三份各写一套的默认值：三条通道都认
  ``include_unposted``，显式关掉时三条都关；
* 口径说明**跟着实际口径走**（``display_scale.note``）：显式关掉时
  那句话不能说「本报表含未记账凭证」。
"""
from __future__ import annotations

import io
import uuid

import openpyxl
import pytest
from sqlalchemy import select

from app.models import ReportCell, ReportCol, ReportRow, ReportTemplate


@pytest.fixture
def tpl(client, auth, book):
    """归属当前账套的一份资产负债表副本（写接口只认自己那份）。"""
    r = client.post(f"/api/reports/templates?book_id={book.id}", headers=auth,
                    json={"name": "报表未记账口径用例", "base_code": "BALANCE_SHEET"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _cell(db, tpl_id, row_no, col_no):
    db.expire_all()
    return db.scalar(select(ReportCell).where(
        ReportCell.template_id == tpl_id, ReportCell.row_no == row_no,
        ReportCell.col_no == col_no))


def _numeric_cells(response):
    ws = openpyxl.load_workbook(io.BytesIO(response.content)).active
    return [c.value for row in ws.iter_rows() for c in row
            if isinstance(c.value, (int, float))]


def _render_value(resp):
    data = resp.json()
    return data, next(c for row in data["rows"] if row["row_no"] == 2
                       for c in row["cells"] if c["col_no"] == 3)["value"]


def test_单元格坐标越界返回422(client, auth, book, tpl):
    r = client.put(
        f"/api/reports/{tpl}/cells?book_id={book.id}",
        headers=auth,
        json=[{"row_no": 2_147_483_648, "col_no": 1, "formula": ""}],
    )
    assert r.status_code == 422, f"返回 {r.status_code}：{r.text}"


def test_报表页面默认含未记账凭证(client, auth, db, book, periods,
                              make_voucher, tpl):
    """``/api/reports/{id}/render`` 不带参数时，含未记账凭证。"""
    old = _cell(db, tpl, 2, 3).formula
    r = client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3,
                          "formula": '科目("1001","期末余额")'}])
    assert r.status_code == 200, r.text
    try:
        make_voucher("2026-01-05", dr=[("1001", 500, "未记账口径")],
                     cr=[("1002", 500, "未记账口径")], posted=False)
        params = {"book_id": book.id, "period_id": periods[1].id}

        resp = client.get(f"/api/reports/{tpl}/render", headers=auth,
                          params=params)
        assert resp.status_code == 200, resp.text
        data, value = _render_value(resp)
        assert data["include_unposted"] is True
        assert value == "500.00", value
        # 口径说明跟着实际口径走：默认含未记账，那句话就得说含未记账。
        assert "含未记账" in data["display_scale"]["note"], data["display_scale"]

        # 显式关掉：回到老口径，且**说明也跟着变**。
        resp_no = client.get(f"/api/reports/{tpl}/render", headers=auth,
                             params={**params, "include_unposted": "false"})
        assert resp_no.status_code == 200, resp_no.text
        data_no, value_no = _render_value(resp_no)
        assert data_no["include_unposted"] is False
        assert value_no == "0.00", value_no
        assert "只含已记账" in data_no["display_scale"]["note"], data_no["display_scale"]
    finally:
        client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3, "formula": old}])


def test_报表打印与导出默认含未记账凭证(client, auth, db, book, periods,
                                   make_voucher, tpl):
    """打印与导出**与页面同一口径**：默认含未记账，显式关掉才不含。"""
    old = _cell(db, tpl, 2, 3).formula
    r = client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3,
                          "formula": '科目("1001","期末余额")'}])
    assert r.status_code == 200, r.text
    try:
        make_voucher("2026-01-05", dr=[("1001", 500, "未记账口径")],
                     cr=[("1002", 500, "未记账口径")], posted=False)
        params = {"template_id": tpl, "period_id": periods[1].id}

        html = client.get(f"/api/books/{book.id}/print/report.html",
                          headers=auth, params=params)
        assert html.status_code == 200, html.text
        assert "500.00" in html.text

        xlsx = client.get(f"/api/books/{book.id}/print/report.xlsx", headers=auth,
                          params=params)
        assert xlsx.status_code == 200, xlsx.text
        assert 500 in _numeric_cells(xlsx)

        off = {**params, "include_unposted": "false"}
        html_off = client.get(f"/api/books/{book.id}/print/report.html",
                              headers=auth, params=off)
        assert html_off.status_code == 200, html_off.text
        assert "500.00" not in html_off.text

        xlsx_off = client.get(f"/api/books/{book.id}/print/report.xlsx",
                              headers=auth, params=off)
        assert xlsx_off.status_code == 200, xlsx_off.text
        assert 500 not in _numeric_cells(xlsx_off)
    finally:
        client.put(f"/api/reports/{tpl}/cells?book_id={book.id}", headers=auth,
                   json=[{"row_no": 2, "col_no": 3, "formula": old}])


def test_求值器默认含未记账(db, book, periods, make_voucher):
    """**服务层**的默认口径也是「含未记账」。

    服务层默认值是三条通道的兜底 —— 页面/打印/导出都显式传参也仍要有一处
    统一的口径定义，免得哪天新增一条通道时又落回「默认排除」。
    """
    from app.reports.evaluate import evaluate

    make_voucher("2026-01-05", dr=[("1001", 500, "未记账口径")],
                 cr=[("1002", 500, "未记账口径")], posted=False)

    tag = uuid.uuid4().hex[:8]
    t = ReportTemplate(code=f"UNP_{tag}", book_id=book.id, name=f"未记账口径{tag}",
                       type="CUSTOM", remark="")
    db.add(t)
    db.flush()
    db.add(ReportRow(template_id=t.id, row_no=1, label="金额",
                     indent=0, bold=False, hidden=False, style={}))
    db.add(ReportCol(template_id=t.id, col_no=1, label="金额",
                     kind="AMOUNT", hidden=False, width=120))
    db.add(ReportCell(template_id=t.id, row_no=1, col_no=1,
                      formula='科目("1001","期末余额")'))
    db.commit()

    payload = evaluate(db, t.id, book, periods[1])
    assert payload["include_unposted"] is True
    assert payload["rows"][0]["cells"][0]["value"] == "500.00", payload["rows"][0]

    payload_off = evaluate(db, t.id, book, periods[1], False)
    assert payload_off["include_unposted"] is False
    assert payload_off["rows"][0]["cells"][0]["value"] == "0.00", payload_off["rows"][0]
