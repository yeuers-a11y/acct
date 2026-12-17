"""银行对账单 HTML 的跨行单元格必须落在后续行的同一列。"""
from app.bankstatement.grid import _read_html


def rows_of(markup: str) -> list[list[str]]:
    return _read_html(markup.encode("utf-8"))[0].rows


def test_rowspan_repeats_cell_in_the_same_column():
    markup = """
    <table>
      <tr><td rowspan="2">账户</td><td>收入</td><td>支出</td></tr>
      <tr><td>100</td><td>20</td></tr>
    </table>
    """
    assert rows_of(markup) == [
        ["账户", "收入", "支出"],
        ["账户", "100", "20"],
    ]


def test_rowspan_and_colspan_share_column_positions():
    markup = """
    <table>
      <tr><td rowspan="2">甲</td><td colspan="2">合计</td></tr>
      <tr><td>乙</td><td>丙</td></tr>
    </table>
    """
    assert rows_of(markup) == [
        ["甲", "合计", "合计"],
        ["甲", "乙", "丙"],
    ]


def test_omitted_cell_and_row_end_tags_keep_every_row():
    markup = "<table><tr><td>甲<td>乙<tr><td>丙<td>丁</table>"
    assert rows_of(markup) == [
        ["甲", "乙"],
        ["丙", "丁"],
    ]
