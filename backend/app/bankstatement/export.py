"""资金线 Excel：银行资金流水 + 同一账户的账面分录。

两张表都是明细，不预先写「匹配/未匹配」结论 —— 匹配关系仍由现有页面和
MCP 的使用者判断。这样导出的内容不会与``流水对账``页上的人工结论悄悄分叉。
"""
from __future__ import annotations

import io
from datetime import date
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


def _direction(value: str) -> str:
    return {"IN": "收入", "OUT": "支出"}.get(value, value or "")


def make_workbook(line: dict[str, Any], entries: list[dict[str, Any]]) -> bytes:
    """生成并返回 xlsx 字节；调用方负责权限、日期和行数闸门。"""
    from openpyxl import Workbook

    total = len(line["transactions"]) + len(entries)
    if total > MAX_EXPORT_ROWS:
        raise ExportTooLarge(
            f"资金线双向明细共 {total:,} 行，超过单次导出上限 "
            f"{MAX_EXPORT_ROWS:,} 行。请缩小日期范围后重试。")

    wb = Workbook()
    ws = wb.active
    ws.title = "资金流水"
    summary = line["summary"]
    account = " ".join(filter(None, [line["account_code"], line["account_name"]]))
    span = " ~ ".join(filter(None, [line["from_date"], line["to_date"]])) or "全部已上传"
    title = f"资金流水 - {account}".strip(" -")
    meta = (
        f"银行账号：{line.get('bank_account_no') or '未识别'}    "
        f"范围：{span}    期初：{summary.get('opening_balance') or '-'}    "
        f"收入：{summary.get('income_total') or '-'}    "
        f"支出：{summary.get('expense_total') or '-'}    "
        f"期末：{summary.get('closing_balance') or '-'}    "
        f"资金线：{summary.get('chain_status')}"
    )
    headers = ["序号", "日期", "时间", "方向", "金额", "余额", "对方户名",
               "对方账号", "摘要", "用途", "对账状态", "关联凭证号",
               "来源文件", "来源行号", "来源份数"]
    _fill_sheet(ws, title, meta, headers, len(line["transactions"]))
    for index, txn in enumerate(line["transactions"], start=1):
        sources = txn.get("sources") or []
        filenames = "；".join(dict.fromkeys(
            source.get("statement_filename", "") for source in sources if source.get("statement_filename")))
        seqs = "、".join(str(source.get("seq")) for source in sources if source.get("seq") is not None)
        statuses = "、".join(dict.fromkeys(
            source.get("status", "") for source in sources if source.get("status"))) or txn.get("status", "")
        values = [
            index,
            _date(txn.get("tx_date")),
            _text(txn.get("tx_time")),
            _direction(txn.get("direction", "")),
            _number(txn.get("amount")),
            _number(txn.get("balance")),
            _text(txn.get("counterparty_name")),
            _text(txn.get("counterparty_account")),
            _text(txn.get("summary")),
            _text(txn.get("purpose")),
            _text(statuses),
            txn.get("matched_voucher_id"),
            _text(filenames),
            _text(seqs),
            len(sources),
        ]
        _append_row(ws, values, date_columns=(2,), number_columns=(5, 6))

    ws2 = wb.create_sheet("账面分录")
    book_title = f"账面分录 - {account}".strip(" -")
    book_meta = f"范围：{span}    分录数：{len(entries)}（含已记账和未记账）"
    book_headers = ["日期", "期间", "凭证号", "凭证状态", "分录号",
                    "科目编码", "科目名称", "借方金额", "贷方金额", "摘要"]
    _fill_sheet(ws2, book_title, book_meta, book_headers, len(entries))
    for index, entry in enumerate(entries, start=1):
        amount = _number(entry.get("amount"))
        debit = amount if entry.get("direction") == "DEBIT" else None
        credit = amount if entry.get("direction") == "CREDIT" else None
        values = [
            _date(entry.get("voucher_date")),
            _text(entry.get("period_code")),
            _text(entry.get("voucher_no")),
            _text(entry.get("voucher_status")),
            _text(entry.get("line_no")),
            _text(line["account_code"]),
            _text(line["account_name"]),
            debit,
            credit,
            _text(entry.get("summary")),
        ]
        _append_row(ws2, values, date_columns=(1,), number_columns=(8, 9))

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
    ws.cell(2, 1).alignment = Alignment(horizontal="left")
    fill = PatternFill("solid", fgColor="D9EAF7")
    for column, header in enumerate(headers, start=1):
        cell = ws.cell(3, column, _text(header))
        cell.font = Font(name="宋体", size=10, bold=True)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:{get_column_letter(len(headers))}{max(3, count + 3)}"
    widths = [8, 12, 10, 8, 14, 14, 20, 22, 28, 24, 10, 14, 28, 10, 10]
    for index in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(index)].width = widths[index - 1] if index <= len(widths) else 14
    ws.row_dimensions[1].height = 24
    ws.row_dimensions[2].height = 22
    ws.row_dimensions[3].height = 22


def _append_row(ws, values: list[Any], *, date_columns: tuple[int, ...] = (),
                number_columns: tuple[int, ...] = ()) -> None:
    from openpyxl.styles import Alignment, Font

    row = ws.max_row + 1
    for column, value in enumerate(values, start=1):
        cell = ws.cell(row, column, value)
        cell.font = Font(name="宋体", size=10)
        cell.alignment = Alignment(vertical="center")
        if column in date_columns and isinstance(value, date):
            cell.number_format = "yyyy-mm-dd"
        if column in number_columns:
            cell.number_format = "#,##0.00"


__all__ = ["make_workbook"]
