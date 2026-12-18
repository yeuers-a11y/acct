"""发票异常明细的 Excel 导出。

**导出的是什么。** 这一批**还没入账**的发票 —— 未入账、有问题（异常）、
可能重复记账、已忽略全都在里面，用「分类」一列区分。

**为什么要导出。** 批次页上那几十张票是摊在页面里的：用户要拿着它们去
**账上**逐张核对（尤其「可能重复记账」那几张 —— 要翻凭证才认得出是不是
同一笔）。摊在屏幕上的东西没法筛、没法勾，也没法转给同事核。

**口径与页面一致**（同一个量不许两处各写一遍）：

* 「已入账」看**有没有凭证**，不看状态写的什么 —— 与
  ``service.status_counts``、前端「只显示未入账发票」是同一个判据
  （凭证被删掉时状态还停在 COMMITTED，那张票其实已经不在账上了）；
* 「状态」那一列写的是**有效状态**（与 ``service.status_counts`` 同源）：
  凭证被删掉的那张显示「可生成」而不是「已生成」 —— 照抄状态会让人以为
  它已经入账了，而它其实该重新生成。（页面上那行的标签写的是原始状态，
  那是页面自己的事，本表不跟着错。）
* 「异常」= 状态 REJECTED 或 errors 非空；
* 「可能重复记账」= ``duplicate_warning.matches`` 非空（判据见
  ``app/invoice/duplicates.py``）。
* 「价税合计」是**含税**数，「发票项目」各行的金额是**不含税**的（页面上
  那一列就叫「不含税金额」）—— 所以「税额」单列一格：各行相加 + 税额 =
  价税合计。人工排除的行只留名字、标「已排除」，不写金额（它不在合计里）。

**发票号码写成文本。** 全电发票的号码是 20 位数字；写成数值格会被 Excel
变成 2.6342E+18 —— 用户拿着那个号码回检索页找不到票，这份导出就废了。
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from app.core.business_time import business_now
from app.core.text_clean import filename_part
from app.invoice import duplicates, service
from app.invoice.payload import object_of, objects_of, page_span_of, text_list_of
from app.printing.excel import (MAX_EXPORT_ROWS, ExportTooLarge, _num, _text,
                                _to_bytes)

#: 表头。顺序就是列顺序。
HEADERS = ["分类", "发票号码", "开票日期", "类型", "对方单位", "价税合计",
           "税额", "发票项目", "页码", "来源文件", "状态", "异常原因", "可能重复记账"]

#: 列宽。「发票项目」与「可能重复记账」最宽 —— 那两列是用户拿去核对的内容。
WIDTHS = [12, 24, 12, 10, 24, 14, 12, 36, 8, 20, 10, 30, 46]

#: 状态 → 中文。与前端 ``invoice_upload.js`` 的 ``invoiceStatusText`` 一致：
#: 同一批票，屏幕上叫「有问题」，导出里不能叫别的说法。
STATUS_TEXT = {"READY": "可生成", "REJECTED": "有问题", "COMMITTED": "已生成",
               "IGNORED": "已忽略", "DISCARDED": "已作废"}

#: 发票类型 → 中文。与前端 ``invoiceTypeText`` 一致。
TYPE_TEXT = {"INPUT": "进项", "OUTPUT": "销项", "BOTH": "进项和销项",
             "UNKNOWN": "未判断"}


def export_filename(book_name: str, filename: str) -> str:
    """导出件的名字：``发票异常明细_<账套名>_<批次名>.xlsx``。

    **账套名要带上**：仓库里其它导出件都带（记账凭证_{账套名}_{期间}.xlsx、
    期初余额_{账套名}.xlsx）—— 少了它，纸面上就分不清是哪本账的哪一批票。

    **批次名只剥「结尾那一个」像扩展名的尾巴**：多文件批次的
    ``batch.filename`` 是 ``service.batch_label`` 拼的「首个文件名 等 N 个
    文件」，按最后一个「.」切会把「.pdf 等 3 个文件」整段当扩展名切掉；
    首个文件名本身带小数点（``2026.11发票.pdf``）时也会被切掉一截。

    **还要洗掉路径分隔符**：名字来自上传方，带着 ``../`` 进
    ``Content-Disposition`` 会被浏览器截成最后一段（下载下来叫
    passwd.xlsx），响应头里留着「/」也不合 RFC 5987。
    """
    stem = filename_part(filename)
    stem = re.sub(r"\.[A-Za-z0-9]{1,10}$", "", stem).strip() or "批次"
    book = filename_part(book_name) or "未命名账套"
    return f"发票异常明细_{book}_{stem}.xlsx"


def exception_rows(db, batch, records) -> list[dict[str, Any]]:
    """这一批**还没入账**的那些发票，一行一个字典。

    用的是 ``service.serialize_records`` —— 与批次页看到的是同一份数据
    （含「可能重复记账」的命中清单），两处不会各算各的。
    """
    rows = service.serialize_records(db, batch, records)
    return [row for row in rows if not row.get("voucher_id")]


def _tags(row: dict[str, Any]) -> list[str]:
    """这一张为什么出现在导出里。

    **「已忽略」单独占一格**：被点过「忽略这张」的不再算异常 —— 与页面
    上的口径一致（「它不会生成凭证，也不再算异常」）。
    """
    if row.get("status") == "IGNORED":
        return ["已忽略"]
    tags = []
    if row.get("status") == "REJECTED" or row.get("errors"):
        tags.append("异常")
    if (row.get("duplicate_warning") or {}).get("matches"):
        tags.append("可能重复记账")
    return tags or ["未入账"]


def _effective_status(row: dict[str, Any]) -> str:
    """「已生成但凭证被删了」的那张票要算回「可生成」。

    判据是**有没有凭证**，不是状态写的什么 —— 规则见
    ``service.effective_status``（唯一出处，``status_counts`` 用的是它的
    SQL 版）。凭证被删掉时外键是 ``ON DELETE SET NULL``，状态还停在
    COMMITTED；照抄状态的话，导出会说它「已生成」，可它其实已经不在账上了。
    """
    return service.effective_status(row.get("status") or "", row.get("voucher_id"))


def _items(row: dict[str, Any]) -> str:
    """发票项目：名称 + 金额。

    金额取 ``resolution.line_amounts`` —— 那是**实际入账**的金额（服务端
    为了与发票合计对齐改过的那几分钱就在这里），与页面上逐行显示的一致。
    该列是**不含税**金额（页面上那一列就叫「不含税金额」），所以税额单列一格：
    ``发票项目`` 各额相加 + ``税额`` = ``价税合计``，逐行能加平。

    **人工排除的行只写名字、标「已排除」，不写金额**：它不在
    ``line_amounts`` 里，也不在 ``价税合计`` 里；照抄票面原额，这一行就
    再也加不平了。
    """
    lines = objects_of(row.get("lines"), keep_index=True)
    resolution = object_of(row.get("resolution"))
    amounts = object_of(resolution.get("line_amounts"))
    excluded: set[int] = set()
    for item in objects_of(resolution.get("line_resolution"), keep_index=True):
        if not item.get("excluded") or item.get("line_index") is None:
            continue
        try:
            excluded.add(int(item["line_index"]))
        except (TypeError, ValueError, OverflowError):
            continue
    parts = []
    for index, line in enumerate(lines):
        name = line.get("display_name") or line.get("name") or ""
        if index in excluded:
            parts.append(f"{name}（已排除）")
            continue
        amount = amounts.get(str(index)) or line.get("amount") or ""
        parts.append(f"{name} {amount}".strip())
    return "；".join(part for part in parts if part)


def _page_label(row: dict[str, Any]) -> str:
    """页码：跨页的发票显示成「起-止」，单页的显示一个页码。"""
    span = page_span_of(row)
    first = int(row.get("page_index") or 0) + 1
    return f"{first}-{first + span - 1}" if span > 1 else str(first)


def _duplicate_text(row: dict[str, Any]) -> str:
    """「可能重复记账」命中的是**哪一笔** —— 凭证号、日期、借贷、科目、金额。

    用的是 ``duplicates.match_summary`` —— 后端已有的那一份拼法
    （日志与接口摘要也用它），不另写一遍。
    """
    warning = row.get("duplicate_warning") or {}
    matches = warning.get("matches") or []
    if not matches:
        return ""
    head = f"{warning.get('period') or ''} 账上已有同额分录"
    return f"{head} —— " + duplicates.match_summary(matches)


def _date(value: Any) -> Any:
    """开票日期：能解析成日期就写成日期格（Excel 里能排序），不能就当文本。"""
    if not value:
        return None
    parsed = service._date(value)
    return parsed if parsed is not None else _text(value)


def _sheet_row(row: dict[str, Any]) -> list[Any]:
    """一行发票 → 一行单元格（顺序与 ``HEADERS`` 一致）。"""
    meta = object_of(row.get("meta"))
    resolution = object_of(row.get("resolution"))
    status = _effective_status(row)
    return [
        _text("；".join(_tags(row))),
        _text(row.get("invoice_no") or ""),
        _date(row.get("issue_date")),
        _text(TYPE_TEXT.get(row.get("invoice_type"), row.get("invoice_type") or "")),
        _text(service.counterparty(meta, row.get("invoice_type") or "")),
        _num(resolution.get("total") or meta.get("total_incl_tax")),
        _num(resolution.get("tax") or meta.get("total_tax")),
        _text(_items(row)),
        _text(_page_label(row)),
        _text(row.get("source_file") or ""),
        _text(STATUS_TEXT.get(status, status)),
        _text("；".join(text_list_of(row.get("errors")))),
        _text(_duplicate_text(row)),
    ]


def make_workbook(book, batch, rows: list[dict[str, Any]]) -> bytes:
    """生成并返回 xlsx 字节；调用方负责权限与批次归属。"""
    if len(rows) > MAX_EXPORT_ROWS:
        raise ExportTooLarge(
            f"这一批共 {len(rows):,} 张未入账的发票，超过单次导出上限 "
            f"{MAX_EXPORT_ROWS:,} 行。")
    wb = Workbook()
    ws = wb.active
    ws.title = "发票异常明细"
    _fill_sheet(ws, book, batch, rows)
    for row in rows:
        _append_row(ws, _sheet_row(row))
    return _to_bytes(wb)


def _fill_sheet(ws, book, batch, rows: list[dict[str, Any]]) -> None:
    """抬头 + 说明 + 表头，并冻结表头、开自动筛选。

    **账套名写在说明行里**（与其它导出件同款，科目余额表那几份也是
    「{账套名} · 期间 …」）：少了它，纸面上分不清是哪本账的哪一批票。
    """
    counts = {"异常": 0, "可能重复记账": 0, "已忽略": 0}
    for row in rows:
        # **三个数各数各的，不能拿「分类」那一格来数。**
        #
        # 「可能重复记账」与「已忽略」是**可以同时成立**的：用户点名忽略的那张
        # （合并 PDF 里的封面页之类）如果金额与账上某笔相同，页面照样提示
        # 「可能重复记账」（duplicateWarningCount 数的是所有有命中的行），
        # 导出件也得照样数进去 —— 否则同一批票在两个屏幕上给出两个数。
        #
        # 「分类」那一格是**互斥**的：它回答的是「它为什么在待办里」。
        # 拿它当汇总，「已忽略但命中重复」的那张就从「可能重复记账」里漏了。
        if row.get("status") == "IGNORED":
            counts["已忽略"] += 1
        elif row.get("status") == "REJECTED" or row.get("errors"):
            counts["异常"] += 1
        if (row.get("duplicate_warning") or {}).get("matches"):
            counts["可能重复记账"] += 1
    meta = "    ".join([
        f"共 {len(rows)} 张未入账",
        f"异常 {counts['异常']} 张",
        f"可能重复记账 {counts['可能重复记账']} 张",
        f"已忽略 {counts['已忽略']} 张",
        f"导出于 {business_now().strftime('%Y-%m-%d %H:%M')}",
    ])
    book_name = filename_part(getattr(book, "name", "") or "")
    if book_name:
        meta = f"{book_name} · {meta}"
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(HEADERS))
    ws.cell(1, 1, _text(f"发票异常明细 - {batch.filename}")).font = Font(name="宋体", size=14, bold=True)
    ws.cell(1, 1).alignment = Alignment(horizontal="center")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(HEADERS))
    ws.cell(2, 1, _text(meta)).font = Font(name="宋体", size=10)
    ws.cell(2, 1).alignment = Alignment(horizontal="center")
    fill = PatternFill("solid", fgColor="D9EAF7")
    for column, header in enumerate(HEADERS, start=1):
        cell = ws.cell(3, column, _text(header))
        cell.font = Font(name="宋体", size=10, bold=True)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
    ws.freeze_panes = "A4"
    ws.auto_filter.ref = f"A3:{get_column_letter(len(HEADERS))}{max(3, len(rows) + 3)}"
    for index, width in enumerate(WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(index)].width = width
    ws.row_dimensions[1].height = 24
    ws.row_dimensions[2].height = 22
    ws.row_dimensions[3].height = 22


def _append_row(ws, values: list[Any]) -> None:
    """写一行。**发票号码那一格强制文本**（20 位数字不能被 Excel 当数值）。"""
    row = ws.max_row + 1
    for column, value in enumerate(values, start=1):
        cell = ws.cell(row, column, value)
        cell.font = Font(name="宋体", size=10)
        cell.alignment = Alignment(horizontal="center", vertical="center",
                                   wrap_text=column in (8, 12, 13))
        if column == 2:
            cell.number_format = "@"
        if column == 3 and isinstance(value, date):
            cell.number_format = "yyyy-mm-dd"
        if column in (6, 7):
            cell.number_format = "#,##0.00"
            cell.alignment = Alignment(horizontal="right", vertical="center")
