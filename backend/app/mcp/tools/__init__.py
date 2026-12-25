"""MCP v2 工具包：按业务领域拆分的 13 个精炼模块（共 21 个工具：15 只读 + 6 写入）。

模块划分：
* ``search``        —— ``global_search``（跨账套全库寻踪）
* ``books``         —— ``list_books`` / ``get_book_overview`` / ``update_book_notes``
* ``subjects``      —— ``find_subjects``
* ``vouchers``      —— ``search_vouchers``
* ``balance``       —— ``ledger_balance``
* ``ledger_detail`` —— ``query_ledger_detail``（单科目流水账 + 科目前缀月明细二合一）
* ``fund_line``     —— ``get_fund_line``（银行侧 + 账面侧 + 双方对账统一入口）
* ``sharedcard``    —— ``get_shared_card_links`` / ``manage_shared_card_links``
* ``invoices``      —— ``manage_invoice_voucher_links``（把发票关联到已有凭证/取消关联）
* ``analysis``      —— ``income_expense_trend`` / ``render_report``
* ``reports``       —— ``get_report_design`` / ``modify_report``
* ``proposals``     —— ``propose_voucher_changes`` / ``propose_accounting_changes`` / ``get_change_proposal``
* ``infra``         —— ``read_artifact`` / ``batch_query``
"""
from __future__ import annotations

from app.mcp.tools import (
    analysis,
    balance,
    books,
    fund_line,
    infra,
    invoices,
    ledger_detail,
    proposals,
    reports,
    search,
    sharedcard,
    subjects,
    vouchers,
)

#: 全部工具模块（按“寻踪 → 账套/科目 → 凭证/余额/明细 → 资金/对账 → 分析/报表 → 提案 → 基础设施”顺序注册）。
TOOL_MODULES = (
    search,
    books,
    subjects,
    vouchers,
    balance,
    ledger_detail,
    fund_line,
    sharedcard,
    invoices,
    analysis,
    reports,
    proposals,
    infra,
)


def register_all(server) -> None:
    """将全部 MCP 工具模块注册到服务实例。"""
    for mod in TOOL_MODULES:
        mod.register(server)


__all__ = [
    "TOOL_MODULES",
    "analysis",
    "balance",
    "books",
    "fund_line",
    "infra",
    "invoices",
    "ledger_detail",
    "proposals",
    "register_all",
    "reports",
    "search",
    "sharedcard",
    "subjects",
    "vouchers",
]
