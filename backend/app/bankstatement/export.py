"""资金线 Excel：只导出银行资金流水。

明细不预先写「匹配/未匹配」结论 —— 匹配关系仍由现有页面和 MCP 的使用者
判断。这样导出的内容不会与``流水对账``页上的人工结论悄悄分叉。
"""
from __future__ import annotations

import io
import re
import unicodedata
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Optional

from app.core.text_clean import scrub_xml_chars
from app.printing.excel import MAX_EXPORT_ROWS, ExportTooLarge
from app.printing.excel import _num as _excel_number
from app.printing.excel import _text as _excel_text


def _text(value: Any) -> str:
    return _excel_text(value if value is not None else "")


def _number(value: Optional[str]):
    if value in (None, ""):
        return None
    try:
        return _excel_number(value)
    except Exception:
        return _text(value)


def _date(value: Any):
    if not value:
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return _text(value)


def _decimal(value: Any) -> Optional[Decimal]:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _transaction_span(line: dict[str, Any]) -> str:
    tx_dates = [str(txn["tx_date"]) for txn in line["transactions"] if txn.get("tx_date")]
    return (f"{min(tx_dates).replace('-', '')}-{max(tx_dates).replace('-', '')}"
            if tx_dates else "全部已上传")


def _filename_part(value: Any) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', str(value or "")).strip()


def fund_line_filename(book_name: str, line: dict[str, Any]) -> str:
    """账套名-银行名（没有就用科目名）-首笔到末笔日期。"""
    bank_name = line.get("bank_name") or line.get("account_name") or "银行账户"
    parts = [_filename_part(book_name), _filename_part(bank_name), _transaction_span(line)]
    return "-".join(parts) + ".xlsx"


def make_workbook(line: dict[str, Any]) -> bytes:
    """生成并返回 xlsx 字节；调用方负责权限、日期和行数闸门。"""
    from openpyxl import Workbook

    total = len(line["transactions"])
    if total > MAX_EXPORT_ROWS:
        raise ExportTooLarge(
            f"资金流水共 {total:,} 行，超过单次导出上限 "
            f"{MAX_EXPORT_ROWS:,} 行。请缩小日期范围后重试。")

    wb = Workbook()
    ws = wb.active
    ws.title = "资金流水"
    summary = line["summary"]
    account = " ".join(filter(None, [line["account_code"], line["account_name"]]))
    span = _transaction_span(line)
    title = f"资金流水 - {account}".strip(" -")
    meta_parts = []
    account_no = str(line.get("bank_account_no") or "").strip()
    if account_no:
        meta_parts.append(f"银行账号：{account_no}")
    meta_parts.extend([
        f"范围：{span}",
        f"期初：{summary.get('opening_balance') or '-'}",
        f"收入：{summary.get('income_total') or '-'}",
        f"支出：{summary.get('expense_total') or '-'}",
        f"期末：{summary.get('closing_balance') or '-'}",
    ])
    meta = "    ".join(meta_parts)
    headers = ["序号", "日期", "时间", "收入", "支出", "余额", "对方户名",
               "对方账号", "摘要", "用途"]
    _fill_sheet(ws, title, meta, headers, len(line["transactions"]))
    previous_balance = None
    for index, txn in enumerate(line["transactions"], start=1):
        amount = _decimal(txn.get("amount"))
        balance = _decimal(txn.get("balance"))
        direction = txn.get("direction")
        mismatch = False
        if direction not in ("IN", "OUT") or amount is None or balance is None:
            # **与资金线同一条断链规则**（见 fundline._chain_checks）：
            # 方向/金额/余额不完整时，前后两段不再硬接 —— 继续拿这行的
            # 余额往下算，会把下一行标红，而真正无法校验的是这一行（F36）。
            previous_balance = None
        else:
            expected = None
            if previous_balance is not None:
                expected = (previous_balance + amount if direction == "IN"
                            else previous_balance - amount)
            mismatch = expected is not None and balance != expected
            previous_balance = balance
        values = [
            index,
            _date(txn.get("tx_date")),
            _text(txn.get("tx_time")),
            _number(txn.get("amount")) if direction == "IN" else None,
            _number(txn.get("amount")) if direction == "OUT" else None,
            _number(txn.get("balance")),
            _text(txn.get("counterparty_name")),
            _text(txn.get("counterparty_account")),
            _text(txn.get("summary")),
            _text(txn.get("purpose")),
        ]
        _append_row(ws, values, date_columns=(2,), number_columns=(4, 5, 6),
                    fill="FFC7CE" if mismatch else None)
    _fit_column(ws, 7, minimum=20)

    # 落盘前再扫一遍：历史脏字符不应让整份工作簿都写不出来。
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for cell in row:
                if isinstance(cell.value, str):
                    cell.value = scrub_xml_chars(cell.value)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _fill_sheet(ws, title: str, meta: str, headers: list[str], count: int) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    ws.cell(1, 1, _text(title)).font = Font(name="宋体", size=14, bold=True)
    ws.cell(1, 1).alignment = Alignment(horizontal="center")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(headers))
    ws.cell(2, 1, _text(meta)).font = Font(name="宋体", size=10)
    ws.cell(2, 1).alignment = Alignment(horizontal="center")
    fill = PatternFill("solid", fgColor="D9EAF7")
    for column, header in enumerate(headers, start=1):
        cell = ws.cell(3, column, _text(header))
        cell.font = Font(name="宋体", size=10, bold=True)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:{get_column_letter(len(headers))}{max(3, count + 3)}"
    widths = [8, 12, 10, 14, 14, 14, 20, 22, 28, 24]
    for index in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(index)].width = widths[index - 1] if index <= len(widths) else 14
    ws.row_dimensions[1].height = 24
    ws.row_dimensions[2].height = 22
    ws.row_dimensions[3].height = 22


def _fit_column(ws, column: int, *, minimum: float) -> None:
    from openpyxl.utils import get_column_letter

    def display_width(value: Any) -> int:
        return sum(2 if unicodedata.east_asian_width(ch) in "WFA" else 1
                   for ch in str(value))

    width = max([minimum] + [
        display_width(cell.value) + 2
        for cell in ws[get_column_letter(column)]
        if cell.value not in (None, "")
    ])
    ws.column_dimensions[get_column_letter(column)].width = width


def _append_row(ws, values: list[Any], *, date_columns: tuple[int, ...] = (),
                number_columns: tuple[int, ...] = (), fill: Optional[str] = None) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill

    row = ws.max_row + 1
    row_fill = PatternFill("solid", fgColor=fill) if fill else None
    for column, value in enumerate(values, start=1):
        cell = ws.cell(row, column, value)
        cell.font = Font(name="宋体", size=10)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        if row_fill is not None:
            cell.fill = row_fill
        if column in date_columns and isinstance(value, date):
            cell.number_format = "yyyy-mm-dd"
        if column in number_columns:
            cell.number_format = "#,##0.00"


__all__ = ["fund_line_filename", "make_workbook"]
