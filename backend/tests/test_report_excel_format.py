"""报表导出的版式与文件名（用户 2026-11-09 批注）。

用户要的四条：

* 文件名前面加**企业名**；
* 第一行标题 22pt / 行高 30；
* 除第一行外，行高 20、字号 12；
* 表尾不带「口径说明」（口径仍留在页面与打印件上）。

**断言的是「产物里最小的那个字号 / 行高」**，不是「某处写了 12」：
前者能同时抓住没设字体的格子（openpyxl 会退回 Calibri 11pt）与漏掉的行。
"""
from __future__ import annotations

import io
import urllib.parse

from openpyxl import load_workbook

from app.printing import excel as xl

TITLE_SIZE = 22
BODY_SIZE = 12
TITLE_HEIGHT = 30
ROW_HEIGHT = 20


def _payload() -> dict:
    return {
        "name": "资产负债表", "period": "2026-01",
        "rows": [{
            "row_no": 1, "label": "货币资金", "indent": 0, "bold": False,
            "hidden": False, "style": {},
            "cells": [{"col_no": 2, "label": "期末余额", "kind": "AMOUNT",
                       "value": "100.00", "formula": "", "error": ""}],
        }],
        "cols": [
            {"col_no": 1, "label": "资产", "kind": "STATIC",
             "hidden": False, "width": 200},
            {"col_no": 2, "label": "期末余额", "kind": "AMOUNT",
             "hidden": False, "width": 140},
        ],
        "errors": [],
        "notices": [],
    }


def _sheet():
    buf = xl.report_excel(_payload(), book_name="测试账套")
    return load_workbook(io.BytesIO(buf)).active


def test_第一行是22pt加粗_行高30():
    ws = _sheet()
    head = ws.cell(row=1, column=1)
    assert head.value == "资产负债表"
    assert head.font.size == TITLE_SIZE, f"标题是 {head.font.size}pt"
    assert head.font.bold is True, "标题没有加粗"
    assert ws.row_dimensions[1].height == TITLE_HEIGHT


def test_除第一行外每行行高20字号12():
    ws = _sheet()
    for row_idx in range(2, ws.max_row + 1):
        assert ws.row_dimensions[row_idx].height == ROW_HEIGHT, \
            f"第 {row_idx} 行行高是 {ws.row_dimensions[row_idx].height}"
        for cell in ws[row_idx]:
            if cell.value is None:
                continue
            assert cell.font.size == BODY_SIZE, \
                f"{cell.coordinate} 的字号是 {cell.font.size}pt"


def test_导出文件名以企业名开头(client, auth, book, periods):
    """同一个企业多本账套时，下载目录里一眼认得出是哪家公司的哪张表。"""
    r = client.post(f"/api/reports/templates?book_id={book.id}", headers=auth,
                    json={"name": "资产负债表", "base_code": "BALANCE_SHEET"})
    assert r.status_code == 201, r.text
    template_id = r.json()["id"]

    x = client.get(f"/api/books/{book.id}/print/report.xlsx",
                   params={"template_id": template_id,
                           "period_id": periods[1].id},
                   headers=auth)
    assert x.status_code == 200, x.text
    cd = x.headers.get("content-disposition", "")
    assert "filename*=UTF-8''" in cd, cd
    name = urllib.parse.unquote(cd.split("filename*=UTF-8''", 1)[1])
    assert name == f"{book.company_name}_资产负债表_{periods[1].code}.xlsx", name
