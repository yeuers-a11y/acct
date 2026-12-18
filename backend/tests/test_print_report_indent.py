"""报表缩进来自历史 JSONB / 导入模板时，打印与导出不能抛出 500。"""
from __future__ import annotations

import io

import openpyxl
import pytest

from app.printing import excel as xl
from app.printing.preview import report_rows
from app.printing.template import DEFAULT_TEMPLATES, render_table_page


def _payload(row_indent=2, right_indent=2):
    return {
        "name": "缩进测试表",
        "period": "2026-01",
        "cols": [
            {"col_no": 1, "label": "左边", "kind": "STATIC", "width": 100},
            {"col_no": 2, "label": "右边", "kind": "STATIC", "width": 100},
        ],
        "rows": [{
            "row_no": 1,
            "label": "左项",
            "indent": row_indent,
            "style": {"label_right": "右项", "indent_right": right_indent},
            "cells": [],
        }],
    }


@pytest.mark.parametrize(
    ("broken", "expected"),
    [
        pytest.param(10 ** 400, 6, id="oversized"),
        pytest.param(float("inf"), 0, id="infinite"),
        pytest.param("坏缩进", 0, id="text"),
        pytest.param(-8, 0, id="negative"),
    ],
)
def test_report_rows_normalizes_style_indent(broken, expected):
    rows = report_rows(_payload(row_indent=2, right_indent=broken))

    assert rows[0]["indent"] == 2
    assert rows[0]["indent_right"] == expected
    assert rows[0]["__indent"] == {"c1": 2, "c2": expected}


def test_html_render_clamps_dirty_row_indent():
    template = {
        **DEFAULT_TEMPLATES["REPORT"],
        "columns": [
            {"key": "c1", "label": "左边", "width": 50, "align": "left"},
            {"key": "c2", "label": "右边", "width": 50, "align": "left"},
        ],
    }
    rows = [{
        "c1": "左项",
        "c2": "右项",
        "__indent": {"c1": 10 ** 5000, "c2": float("inf")},
    }]

    html = render_table_page(
        template, {"company": "测试账套", "period": "2026-01"}, rows, 1, 1)

    assert html.count("padding-left:89px") == 1
    assert "padding-left:5px" not in html


@pytest.mark.parametrize(
    ("broken", "depth"),
    [
        pytest.param(10 ** 400, 6, id="oversized"),
        pytest.param(float("inf"), 0, id="infinite"),
    ],
)
def test_excel_export_clamps_report_row_indent(broken, depth):
    data = xl.report_excel(
        _payload(row_indent=broken, right_indent=broken),
        book_name="测试账套",
    )

    ws = openpyxl.load_workbook(io.BytesIO(data)).active
    texts = [str(cell.value) for row in ws.iter_rows() for cell in row
             if cell.value is not None]
    prefix = "　" * depth
    assert prefix + "左项" in texts
    assert prefix + "右项" in texts
