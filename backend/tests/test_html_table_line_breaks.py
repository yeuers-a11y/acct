"""OCR 表格里的三种换行写法必须按同一口径拼接格内文字。"""
from app.core.html_table import cell_text


def test_html_br_has_same_cell_join_semantics_as_text_line_breaks():
    assert cell_text("1805<br>0.00") == "18050.00"
    assert cell_text("1805<BR class='ocr'>0.00") == "18050.00"
    assert cell_text("1805<br/>0.00") == "18050.00"


def test_existing_true_and_literal_newline_semantics_do_not_regress():
    assert cell_text("1805\n0.00") == "18050.00"
    assert cell_text(r"1805\n0.00") == "18050.00"
