"""报表**打印件**必须带上口径说明（审计 F08）；**Excel 导出件不带**。

原症状：网页上有「损益列已排除结转凭证」「模板引用的编码不存在」的提示，
打印出来 / 导出去的纸上却一个字都没有 —— 结转过的那个月，纸面利润表与
总账差一笔结转凭证，没有任何解释；缺科目的格子就是 0.00。

**2026-11-09 用户批注**：导出的 Excel 只保留「那张表」，表尾的「口径说明：」
一段不要了（页面上仍然显示、打印件仍然带 —— 纸面上还是要能解释差额）。

本文件只测两个**纯渲染函数**（不碰数据库）：
``app.printing.excel.report_excel`` 与 ``app.printing.template.render_table_page``。
"""
from __future__ import annotations

import io

import openpyxl

from app.printing import excel as xl
from app.printing.template import DEFAULT_TEMPLATES, render_table_page

CARRY = {
    "code": "CARRY_FORWARD_EXCLUDED", "level": "info",
    "text": "「本期金额」「本年累计」等损益口径已排除结转凭证。",
    "cols": [2, 3], "amount": "10000.00",
}
MISSING = {
    "code": "TEMPLATE_SUBJECTS_MISSING", "level": "warning",
    "text": "模板引用的以下编码在本科目表（2026 年度）里不存在：9999。",
    "codes": ["9999"],
}


def _payload(notices):
    return {
        "name": "利润表", "period": "2026-01",
        "rows": [{
            "row_no": 1, "label": "营业收入", "indent": 0, "bold": False,
            "hidden": False, "style": {},
            "cells": [{"col_no": 2, "label": "本期金额", "kind": "PERIOD_AMOUNT",
                       "value": "100.00", "formula": "", "error": ""}],
        }],
        "cols": [
            {"col_no": 1, "label": "项目", "kind": "STATIC", "hidden": False, "width": 200},
            {"col_no": 2, "label": "本期金额", "kind": "PERIOD_AMOUNT",
             "hidden": False, "width": 140},
        ],
        "errors": [],
        "notices": notices,
    }


def _excel_texts(payload):
    buf = xl.report_excel(payload, book_name="测试账套")
    ws = openpyxl.load_workbook(io.BytesIO(buf)).active
    return [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]


def _html(payload):
    rows = [{"c1": "营业收入", "c2": "100.00", "label": "营业收入"}]
    return render_table_page(DEFAULT_TEMPLATES["REPORT"],
                             {"company": "测试账套", "period": "2026-01"},
                             rows, 1, 1, notices=payload.get("notices"))


# ---------------------------------------------------------------- Excel


def test_excel_导出件不带口径说明():
    """导出件只要「那张表」（用户 2026-11-09 批注）。"""
    texts = _excel_texts(_payload([CARRY, MISSING]))
    assert "口径说明：" not in texts, texts
    assert not any("已排除结转凭证" in t for t in texts), texts
    assert not any("9999" in t for t in texts), texts


def test_excel_没有提示时也不多出说明():
    texts = _excel_texts(_payload([]))
    assert "口径说明：" not in texts


# ---------------------------------------------------------------- HTML


def test_html_表尾带出提示并转义():
    doc = _html(_payload([CARRY, MISSING]))
    assert '<div class="doc-notices">' in doc
    assert "已排除结转凭证" in doc and "9999" in doc


def test_html_提示里的尖括号被转义():
    doc = _html(_payload([{**CARRY, "text": '口径 <script>alert("x")</script>'}]))
    assert "&lt;script&gt;" in doc
    assert "<script>alert" not in doc


def test_html_没有提示时不渲染提示块():
    doc = _html(_payload([]))
    assert '<div class="doc-notices">' not in doc
