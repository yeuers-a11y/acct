"""HTML 表格的跨列属性不能绕过导入容量边界。"""
import pytest

from app.bankstatement.grid import _read_html


def test_unbounded_colspan_is_rejected_before_expanding_columns():
    markup = (
        "<table><tr><td>交易日期</td><td colspan='20000'>金额</td></tr></table>"
    )
    with pytest.raises(ValueError, match="列"):
        _read_html(markup.encode("utf-8"))
