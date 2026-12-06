"""MCP 方案 B 通用响应压缩中间件（app/mcp/compact.py）全量回归测试。

覆盖：
* 审查报告（docs/MCP紧凑响应中间件审查_20261206.md）全部 24 项问题的精准回归断言；
* 全部 23 个 MCP 工具真实出参形状的紧凑渲染与无异常回退校验；
* ``AcctMCPServer.call_tool`` 三条返回路径（未知参数、入参校验错、工具内错误/成功）的
  ``omit_structured=True / False`` 一致性校验；
* HTTP MCP 端到端链路与生产默认配置校验。
"""
from __future__ import annotations

import asyncio
import json
import logging

import pytest
from mcp.types import CallToolResult, TextContent

from app.core.config import Settings, settings
from app.mcp.compact import _DEFAULT_OMIT, apply_compact_response, render_compact
from app.mcp.server import INSTRUCTIONS, mcp_server, register_tools


def _sample_account_ledger_payload() -> dict:
    cp_salary = [
        "5602030102 管理费用 › 职工薪酬及福利费 › 工资 › 招商",
        "56020303 管理费用 › 职工薪酬及福利费 › 员工福利",
        "56020304 管理费用 › 职工薪酬及福利费 › 五险一金",
    ]
    return {
        "caliber": "account_ledger_line",
        "notes": [
            "本次口径含未记账：这个区间（不随科目 / 关键字过滤收窄）里共有 1 张未记账凭证 —— 它们还没入账，记上账（或被改、被删）后相关的结果数可能变；本次按条件筛过的结果里不一定都含它们。",
            "from_period_code='earliest'：已自动定位到账套首期 2022-01。",
        ],
        "currency": "CNY",
        "error": None,
        "artifact": None,
        "coverage": {
            "posting": "POSTED_AND_UNPOSTED",
            "posted_vouchers": 6104,
            "unposted_vouchers": 1,
            "excluded_unposted_vouchers": 0,
            "excluded_posted_vouchers": 0,
            "periods_with_data": 59,
            "periods_total": 59,
            "completeness": "FULL",
        },
        "book_id": 30,
        "book_name": "物业",
        "subject": {
            "id": 35414,
            "subject_id": 35414,
            "code": "122114",
            "name": "李冬冬",
            "path": "其他应收款 › 李冬冬",
            "category": "ASSET",
            "category_name": "资产",
            "direction": "DEBIT",
            "level": 2,
            "is_leaf": True,
            "is_cash": False,
            "active": True,
            "year": 2026,
            "parent_code": "1221",
        },
        "bank_available": False,
        "from_period": "2022-01",
        "to_period": "2026-11",
        "periods_mode": "nonempty",
        "periods_total": 59,
        "periods": [
            {"month": "2025-06", "opening": "0.00", "debit": "2500.00", "credit": "500.00", "closing": "2000.00", "count": 2, "zero_activity": False},
            {"month": "2025-07", "opening": "2000.00", "debit": "0.00", "credit": "500.00", "closing": "1500.00", "count": 1, "zero_activity": False},
            {"month": "2025-08", "opening": "1500.00", "debit": "0.00", "credit": "500.00", "closing": "1000.00", "count": 1, "zero_activity": False},
            {"month": "2025-09", "opening": "1000.00", "debit": "0.00", "credit": "500.00", "closing": "500.00", "count": 1, "zero_activity": False},
            {"month": "2025-12", "opening": "500.00", "debit": "2000.00", "credit": "0.00", "closing": "2500.00", "count": 1, "zero_activity": False},
            {"month": "2026-01", "opening": "2500.00", "debit": "0.00", "credit": "500.00", "closing": "2000.00", "count": 1, "zero_activity": False},
            {"month": "2026-02", "opening": "2000.00", "debit": "0.00", "credit": "500.00", "closing": "1500.00", "count": 1, "zero_activity": False},
            {"month": "2026-04", "opening": "1500.00", "debit": "0.00", "credit": "500.00", "closing": "1000.00", "count": 1, "zero_activity": False},
            {"month": "2026-06", "opening": "1000.00", "debit": "0.00", "credit": "500.00", "closing": "500.00", "count": 1, "zero_activity": False},
            {"month": "2026-08", "opening": "500.00", "debit": "3200.00", "credit": "0.00", "closing": "3700.00", "count": 1, "zero_activity": False},
            {"month": "2026-10", "opening": "3700.00", "debit": "0.00", "credit": "500.00", "closing": "3200.00", "count": 1, "zero_activity": False},
        ],
        "summary": {
            "opening": "0.00",
            "debit": "7700.00",
            "credit": "4500.00",
            "closing": "3200.00",
            "entry_count": 12,
            "side": "借",
        },
        "rows": [
            {"voucher_date": "2025-06-01", "voucher_no": "记0003", "summary": "调整李冬冬借款科目", "direction": "DEBIT", "amount": "2500.00", "book_balance": "2500.00", "posted": True, "counterparty_subjects": ["122112 其他应收款 › 其他"]},
            {"voucher_date": "2025-06-15", "voucher_no": "记0030", "summary": "收李冬冬借款", "direction": "CREDIT", "amount": "500.00", "book_balance": "2000.00", "posted": True, "counterparty_subjects": cp_salary},
            {"voucher_date": "2025-07-15", "voucher_no": "记0028", "summary": "收李冬冬还款", "direction": "CREDIT", "amount": "500.00", "book_balance": "1500.00", "posted": True, "counterparty_subjects": cp_salary},
            {"voucher_date": "2025-08-15", "voucher_no": "记0018", "summary": "收李冬冬还款", "direction": "CREDIT", "amount": "500.00", "book_balance": "1000.00", "posted": True, "counterparty_subjects": cp_salary},
            {"voucher_date": "2025-09-15", "voucher_no": "记0022", "summary": "收李冬冬还款", "direction": "CREDIT", "amount": "500.00", "book_balance": "500.00", "posted": True, "counterparty_subjects": cp_salary},
            {"voucher_date": "2025-12-31", "voucher_no": "记0062", "summary": "李冬冬预支12月工资", "direction": "DEBIT", "amount": "2000.00", "book_balance": "2500.00", "posted": True, "counterparty_subjects": ["100202 银行存款 › 建行永和支行-洪琼华"]},
            {"voucher_date": "2026-01-15", "voucher_no": "记0021", "summary": "李冬冬还款", "direction": "CREDIT", "amount": "500.00", "book_balance": "2000.00", "posted": True, "counterparty_subjects": cp_salary},
            {"voucher_date": "2026-02-13", "voucher_no": "记0025", "summary": "李冬冬还款", "direction": "CREDIT", "amount": "500.00", "book_balance": "1500.00", "posted": True, "counterparty_subjects": cp_salary},
            {"voucher_date": "2026-04-16", "voucher_no": "记0033", "summary": "李冬冬还借款", "direction": "CREDIT", "amount": "500.00", "book_balance": "1000.00", "posted": True, "counterparty_subjects": cp_salary},
            {"voucher_date": "2026-06-15", "voucher_no": "记0029", "summary": "李冬冬还款", "direction": "CREDIT", "amount": "500.00", "book_balance": "500.00", "posted": True, "counterparty_subjects": cp_salary},
            {"voucher_date": "2026-08-31", "voucher_no": "记0065", "summary": "李冬冬预支工资3200元", "direction": "DEBIT", "amount": "3200.00", "book_balance": "3700.00", "posted": True, "counterparty_subjects": ["100202 银行存款 › 建行永和支行-洪琼华"]},
            {"voucher_date": "2026-10-15", "voucher_no": "记0065", "summary": "李冬冬还款", "direction": "CREDIT", "amount": "500.00", "book_balance": "3200.00", "posted": True, "counterparty_subjects": cp_salary},
        ],
        "page": 1,
        "page_size": 50,
    }


def test_compact_account_ledger_high_ratio_and_lossless():
    payload = _sample_account_ledger_payload()
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    compact = render_compact(payload)

    # 相比紧凑 JSON 仍压掉 40% 以上字节，且保留 100% 原文（不使用 @0 别名）
    assert len(compact.encode("utf-8")) < len(raw_json.encode("utf-8")) * 0.65

    # 反馈 #2：表格单元格直接保留原文，绝不用 [dict] / @0 替换业务文本
    assert "[dict]" not in compact
    assert "@0" not in compact
    assert "5602030102 管理费用 › 职工薪酬及福利费 › 工资 › 招商" in compact
    assert "[5602030102 管理费用 › 职工薪酬及福利费 › 工资 › 招商,56020303 管理费用 › 职工薪酬及福利费 › 员工福利,56020304 管理费用 › 职工薪酬及福利费 › 五险一金]" in compact

    # 反馈 #6：块头 [periods n=11] / [rows n=12] 与 const: 行、Markdown 管道表头完全分离
    assert "[periods n=11]\nconst: zero_activity=false\n| " in compact
    assert "[rows n=12]\nconst: posted=true\n| " in compact

    # 逐期表可推导 opening 列已省略，closing 锚点保留
    lines = compact.splitlines()
    p_idx = next(i for i, ln in enumerate(lines) if ln == "[periods n=11]")
    periods_col_header = lines[p_idx + 2]
    assert "opening" not in periods_col_header
    assert "closing" in periods_col_header
    assert lines[p_idx + 3].startswith("| --- |")

    # 关键动态事实与语义字段完整保留（审查第 17、19 条：category_name / name / periods_total 不再误删）
    assert "earliest→2022-01" in compact
    assert "unposted_vouchers=1" in compact
    assert "closing=3200" in compact
    assert "subject_id=" not in compact
    assert "category_name=资产" in compact
    assert "name=李冬冬" in compact
    assert "periods_total=59" in compact
    assert "page=" not in compact


# --------------------------------------------------------------------- 严重 #1 & 反馈 #2
def test_issue01_no_dict_aliases_and_never_encode_amounts():
    """审查 #1 + 反馈 #2：绝不建 [dict] / @0 间接引用，金额、数值与长文本均原样直接呈现。"""
    # 场景 A：3 行相同超大负金额（12 字节），且 closing 钉在表格列中不提升
    payload_same = {
        "caliber": "ledger_balance",
        "items": [
            {"id": 1, "closing": "-12345678.90"},
            {"id": 2, "closing": "-12345678.90"},
            {"id": 3, "closing": "-12345678.90"},
        ],
    }
    out_same = render_compact(payload_same)
    assert "[dict]" not in out_same
    assert out_same.count("-12345678.9") == 3
    assert "| 1 | -12345678.9 |" in out_same
    assert "closing=0" not in out_same

    # 场景 B：3 行超大负金额 + 1 行 0.00，两者绝不混成同一个 0
    payload_mixed = {
        "caliber": "ledger_balance",
        "items": [
            {"id": 1, "closing": "-12345678.90"},
            {"id": 2, "closing": "-12345678.90"},
            {"id": 3, "closing": "-12345678.90"},
            {"id": 4, "closing": "0.00"},
        ],
    }
    out_mixed = render_compact(payload_mixed)
    assert "[dict]" not in out_mixed
    assert out_mixed.count("-12345678.9") == 3
    assert "| 4 | 0 |" in out_mixed

    # 场景 C：重复长路径直接原样输出在单元格中，字面 "@0" 也原样保留
    long_path = "应付账款押金 › 云座2号 › 7层 › 712铺位"
    payload_text = {
        "caliber": "monthly_detail",
        "items": [
            {"subject_id": 0, "level": 1, "path": long_path, "remark": "@0"},
            {"subject_id": 1, "level": 2, "path": long_path, "remark": "普通"},
            {"subject_id": 2, "level": 3, "path": long_path, "remark": "正常"},
            {"subject_id": 3, "level": 1, "path": "其他科目", "remark": "正常"},
        ],
    }
    out_text = render_compact(payload_text)
    assert "[dict]" not in out_text
    assert f"| 0 | 1 | {long_path} | @0 |" in out_text
    assert f"| 1 | 2 | {long_path} | 普通 |" in out_text


# --------------------------------------------------------------------- 严重 #2
def test_issue02_accounting_notes_verbatim_roundtrip():
    """审查 #2：accounting_notes / previous_notes 原样保留换行、|、=、空格，乐观锁可用。"""
    memo = "铺位编号 712=7层712\n水费按表 | 电费按充值"

    # accounting_context（嵌套在 book 字典中）
    ctx_payload = {
        "caliber": "accounting_context",
        "book": {
            "id": 2,
            "name": "星悦荟 商业",
            "company_name": "星悦荟=总公司",
            "accounting_notes": memo,
        },
    }
    ctx_out = render_compact(ctx_payload)
    assert memo in ctx_out
    assert "[book.accounting_notes raw]\n" + memo + "\n[/book.accounting_notes]" in ctx_out
    # 审查 #18：含空格与 = 的 k=v 值带引号，边界无歧义
    assert 'name="星悦荟 商业"' in ctx_out
    assert 'company_name="星悦荟=总公司"' in ctx_out

    # list_books（表格行中的 accounting_notes）
    books_payload = {
        "caliber": "books",
        "items": [
            {"id": 1, "name": "甲账套", "accounting_notes": ""},
            {"id": 2, "name": "星悦荟", "accounting_notes": memo},
        ],
    }
    books_out = render_compact(books_payload)
    assert memo in books_out
    assert "[items.accounting_notes id=2 raw]\n" + memo + "\n[/items.accounting_notes]" in books_out

    # update_book_notes（顶层 previous_notes 与 accounting_notes，含清空场景）
    upd_payload = {
        "caliber": "book_notes",
        "book_id": 2,
        "book_name": "星悦荟",
        "previous_notes": memo,
        "accounting_notes": memo + "\n新增一条 | 规则=生效",
        "updated": True,
    }
    upd_out = render_compact(upd_payload)
    assert "[previous_notes raw]\n" + memo + "\n[/previous_notes]" in upd_out
    assert "[accounting_notes raw]\n" + memo + "\n新增一条 | 规则=生效\n[/accounting_notes]" in upd_out

    cleared_out = render_compact({
        "caliber": "book_notes",
        "book_id": 2,
        "previous_notes": memo,
        "accounting_notes": "",
        "updated": True,
    })
    assert 'accounting_notes=""' in cleared_out


# --------------------------------------------------------------------- 主要 #4 #6 #9
def test_issues_04_06_09_columnar_unpacked_no_duplicate_blocks_and_counts_preserved():
    """审查 #4、#6、#9：无同名双块、counts 核对保留在表头、columns 档与 full/none 同形、notes 一致。"""
    # full 档：含空占位 rows=[] / period_rows=[] + 真实 *_compressed + 旧版 JSON notes
    payload_full = {
        "caliber": "ledger_balance",
        "rows": [],
        "period_rows": [],
        "rows_compressed": {
            "rows": {
                "subject_id": [10, 20],
                "code": ["1001", "1002"],
                "opening": "0.00",
                "closing": ["100.00", "200.00"],
            },
            "counts": {"total_rows": 2, "row_count": 2, "check": True},
        },
        "period_rows_compressed": {
            "rows": {
                "period_code": ["2026-01", "2026-02"],
                "subject_id": [10, 20],
                "debit": ["100.00", "0.00"],
                "credit": ["0.00", "200.00"],
                "zero_activity": False,
            },
            "subject_meta": {
                "10": {"code": "1001", "path": "库存现金"},
                "20": {"code": "1002", "path": "银行存款"},
            },
            "zero_period_runs": [
                {"subject_id": 10, "from": "2026-03", "to": "2026-04", "months": 2, "zero_activity": True},
            ],
            "counts": {"total_rows": 4, "row_count": 2, "zero_months": 2, "subjects": 2, "check": True},
        },
        "notes": [
            "compress=full：数据在 rows_compressed / period_rows_compressed，rows / period_rows 为空。**形状是列式** —— 每一列要么是标量（该列所有行相同）、要么是长度=行数的数组；**行数不变、字段不少**。还原时先看列是标量还是数组：标量整列广播到每一行，数组取第 i 个元素（rows_compressed.counts.row_count 是行数）。period_rows_compressed 另带 subject_meta、zero_period_runs 与 counts。",
        ],
    }
    out_full = render_compact(payload_full)
    # 审查 #4：每个块名只出现一次，不存在空占位 [rows n=0] / [period_rows n=0]
    assert out_full.count("[rows ") == 1
    assert out_full.count("[period_rows ") == 1
    assert "[rows n=0]" not in out_full
    assert "[period_rows n=0]" not in out_full
    assert "rows_compressed" not in out_full
    # 审查 #6 + 反馈 #3：counts 核对字段前置到顶层 *_counts 行，[rows n=2] 与表头干净分离
    assert "rows_counts: total_rows=2 check=true" in out_full
    assert "period_rows_counts: total_rows=4 zero_months=2 subjects=2 check=true" in out_full
    assert "[rows n=2]\n| subject_id | code | opening | closing |" in out_full
    assert "[period_rows n=2]\nconst: zero_activity=false\n| period_code | subject_id | debit | credit |" in out_full
    assert "[period_rows_subjects n=2]" in out_full
    assert "[period_rows_zero_runs n=1]" in out_full
    assert "| 2026-01 | 10 | 100 | 0 |" in out_full

    # 审查 #9：compress="columns" 档（只有 {"rows": {...}}，无 counts/subject_meta/zero_period_runs）
    payload_columns = {
        "caliber": "ledger_balance",
        "period_rows": [],
        "period_rows_compressed": {
            "rows": {
                "period_code": ["2026-01", "2026-02"],
                "subject_id": 10,
                "name": ["银行,现金", "银行,现金"],
                "debit": ["100.00", "200.00"],
            }
        },
    }
    out_cols = render_compact(payload_columns)
    assert "period_rows_compressed:" not in out_cols
    assert out_cols.count("[period_rows ") == 1
    # subject_id / name 属于钉住的核心列，保留在 Markdown 表中不漂移
    assert "[period_rows n=2]\n| period_code | subject_id | name | debit |" in out_cols
    assert "| 2026-01 | 10 | 银行,现金 | 100 |" in out_cols
    assert "| 2026-02 | 10 | 银行,现金 | 200 |" in out_cols

    # 全零发生月（rows={}，数据全在 zero_period_runs）也不丢失 counts 与 zero_runs
    payload_all_zero = {
        "caliber": "account_ledger_line",
        "periods": [],
        "periods_compressed": {
            "rows": {},
            "zero_period_runs": [
                {"from": "2026-01", "to": "2026-12", "months": 12, "zero_activity": True, "closing": "500.00"}
            ],
            "counts": {"total_rows": 12, "row_count": 0, "zero_months": 12, "subjects": 1, "check": True},
        },
    }
    out_zero = render_compact(payload_all_zero)
    assert "periods_counts: total_rows=12 zero_months=12 subjects=1 check=true" in out_zero
    assert "[periods n=0]" in out_zero
    assert "[periods_zero_runs n=1]" in out_zero


# --------------------------------------------------------------------- 主要 #5
def test_issue05_tsv_tables_preserved_multiline():
    """审查 #5：format=tsv 的 table / period_table 保留原始换行与制表符，且无多余 [rows n=0]。"""
    tsv = "code\tname\tclosing\n1002\t银行存款 永和支行\t1150.00\n1122\t应收账款\t3000.00"
    ptsv = "period_code\tcode\tclosing\n2026-01\t1002\t1150.00"
    payload = {
        "caliber": "ledger_balance",
        "rows": [],
        "period_rows": [],
        "table": tsv,
        "period_table": ptsv,
        "notes": ["format=tsv：数据在 table（制表符分隔，首行是列名 code,name,closing）；rows 为空。"],
    }
    out = render_compact(payload)
    assert "[table tsv]\n" + tsv + "\n[/table]" in out
    assert "[period_table tsv]\n" + ptsv + "\n[/period_table]" in out
    assert "[rows n=0]" not in out
    assert "[period_rows n=0]" not in out
    # TSV 原始两位小数不被改写
    assert "1150.00" in out
    assert "3000.00" in out


# --------------------------------------------------------------------- 主要 #7
def test_issue07_non_money_two_decimal_strings_not_stripped():
    """审查 #7：非金额字段（如 code="1002.10"）与 profit_difference="0.00" 不去尾零。"""
    payload = {
        "caliber": "render_report",
        "items": [
            {"code": "1002.10", "name": "版本号1.20", "closing": "2500.00"},
            {"code": "1002.20", "name": "其他", "closing": "10.50"},
        ],
        "checks": {
            "profit_difference": "0.00",
            "balanced": True,
        },
    }
    out = render_compact(payload)
    assert "| 1002.10 | 版本号1.20 | 2500 |" in out
    assert "| 1002.20 | 其他 | 10.5 |" in out
    assert "profit_difference=0.00" in out


# --------------------------------------------------------------------- 主要 #8、#20、#21
def test_issues_08_20_21_empty_lists_and_semantic_nulls_preserved():
    """审查 #8、#20、#21：语义空列表、语义 null 与空子表全部显式保留。"""
    # income_expense_trend：incomplete_periods=[]
    trend_out = render_compact({
        "caliber": "income_expense_trend",
        "incomplete_periods": [],
        "series": [],
        "notes": [],
    })
    assert "[incomplete_periods n=0]" in trend_out
    assert "[series n=0]" in trend_out
    assert "notes:" not in trend_out

    # get_fund_line：issues=[]、summary.statements=[]、source_row_ids=[]
    fund_out = render_compact({
        "caliber": "fund_line",
        "issues": [],
        "summary": {"opening": "0.00", "closing": "100.00", "statements": []},
        "rows": [{"id": "tx1", "amount": "100.00", "source_row_ids": []}],
    })
    assert "[issues n=0]" in fund_out
    assert "statements=[]" in fund_out
    assert "| tx1 | 100 | [] |" in fund_out

    # list_fund_sources（审查 #20）：members=[] 与 has_statement=None vs False
    sources_out = render_compact({
        "caliber": "fund_sources",
        "sources": [
            {"id": "shared_card:1", "kind": "SHARED_CARD", "has_statement": None, "members": []},
            {"id": "account:1:2", "kind": "ACCOUNT", "has_statement": False, "members": []},
            {"id": "account:1:3", "kind": "ACCOUNT", "has_statement": True, "members": []},
        ],
    })
    assert "const: members=[]" in sources_out
    assert "| shared_card:1 | SHARED_CARD | null |" in sources_out
    assert "| account:1:2 | ACCOUNT | false |" in sources_out
    assert "| account:1:3 | ACCOUNT | true |" in sources_out

    # get_shared_card_voucher_links（审查 #21）：空 bank / 空 vouchers 显式渲染 [bank n=0] / [vouchers n=0]
    links_out = render_compact({
        "caliber": "shared_card_voucher_links",
        "links": [
            {
                "id": 1,
                "direction": "OFFSET",
                "bank": [],
                "vouchers": [{"entry_id": 101, "amount": "500.00"}],
            },
            {
                "id": 2,
                "direction": "MIXED",
                "bank": [{"id": "tx-1", "amount": "500.00"}],
                "vouchers": [],
            },
        ],
    })
    assert "  [bank n=0]" in links_out
    assert "  [vouchers n=0]" in links_out


# --------------------------------------------------------------------- 主要 #10
def test_issue10_list_cells_bracketed_and_distinct_from_dict_refs():
    """审查 #10：列表单元格统一用 [a,b] 包裹，绝不与标量或字典引用混淆。"""
    payload = {
        "caliber": "global_search",
        "fund_sources": [
            {"source_id": "shared_card:1", "member_book_ids": [31, 32], "codes": ["A", "B,C"]},
        ],
    }
    out = render_compact(payload)
    assert '| [31,32] | [A,"B,C"] |' in out


# --------------------------------------------------------------------- 主要 #11
def test_issue11_proposals_before_null_and_nested_json_no_python_repr():
    """审查 #11：提案 before=null 显式输出，嵌套 list[dict] 用标准紧凑 JSON，绝不走 Python repr。"""
    payload = {
        "caliber": "change_proposal",
        "proposal": {
            "id": "prop-1",
            "status": "PENDING",
            "operations": [
                {
                    "action": "create_voucher",
                    "before": None,
                    "after": {
                        "summary": "新增|凭证",
                        "amount": "1200.00",
                        "entries": [
                            {"subject_id": 10, "direction": "DEBIT", "amount": "1200.00"},
                        ],
                    },
                    "impact": "新增一条",
                },
                {
                    "action": "update_voucher",
                    "before": {"amount": "100.00"},
                    "after": {"amount": "120.00"},
                    "impact": "改金额",
                },
            ],
        },
    }
    out = render_compact(payload)
    assert "[proposal.operations n=2]\n| action | before | after | impact |" in out
    # before=null 清晰可见
    assert "| create_voucher | null |" in out
    # 嵌套 JSON 合法且不含 Python repr 单引号，且内部 | 转义为 \u007c 不撑破表格分列
    assert "{'subject_id'" not in out
    create_line = next(ln for ln in out.splitlines() if ln.startswith("| create_voucher |"))
    cells = [c.strip() for c in create_line.strip().strip("|").split("|")]
    assert len(cells) == 4
    parsed_after = json.loads(cells[2])
    assert parsed_after["summary"] == "新增|凭证"
    assert parsed_after["entries"][0]["subject_id"] == 10


# --------------------------------------------------------------------- 主要 #12
def test_issue12_coverage_posting_distinct_from_voucher_status():
    """审查 #12：coverage.posting 的 POSTED_ONLY / UNPOSTED_ONLY 不再缩成 POSTED / UNPOSTED。"""
    payload = {
        "caliber": "vouchers",
        "coverage": {
            "posting": "POSTED_ONLY",
            "posted_vouchers": 3,
            "unposted_vouchers": 0,
            "excluded_unposted_vouchers": 2,
            "completeness": "PARTIAL",
        },
        "items": [
            {"voucher_no": "记0001", "voucher_date": "2026-01-01", "status": "POSTED"},
        ],
    }
    out = render_compact(payload)
    assert "coverage: posting=POSTED_ONLY " in out
    assert "excluded_unposted_vouchers=2" in out
    assert "| 记0001 | 2026-01-01 | POSTED |" in out

    out_unposted = render_compact({
        "caliber": "vouchers",
        "coverage": {"posting": "UNPOSTED_ONLY", "posted_vouchers": 0, "unposted_vouchers": 1},
    })
    assert "posting=UNPOSTED_ONLY" in out_unposted


# --------------------------------------------------------------------- 主要 #13
def test_issue13_master_detail_subtables_have_uniform_columns():
    """审查 #13：同名子表在不同父行下保持完全一致的列集与列序。"""
    payload = {
        "caliber": "search_vouchers",
        "items": [
            {
                "voucher_no": "记0001",
                "entries": [
                    {"subject_id": 10, "amount": "500.00", "direction": "DEBIT"},
                ],
            },
            {
                "voucher_no": "记0002",
                "entries": [
                    {"subject_id": 20, "amount": "300.00", "direction": "CREDIT", "aux_ref": "A-1"},
                ],
            },
        ],
    }
    out = render_compact(payload)
    lines = out.splitlines()
    entry_idxs = [i for i, ln in enumerate(lines) if ln.strip().startswith("[entries ")]
    assert len(entry_idxs) == 2
    # 两个子表的列头完全一致（均包含 aux_ref）
    assert lines[entry_idxs[0] + 1].strip() == "| subject_id | amount | direction | aux_ref |"
    assert lines[entry_idxs[1] + 1].strip() == "| subject_id | amount | direction | aux_ref |"
    assert "  | 10 | 500 | D |  |" in out
    assert "  | 20 | 300 | C | A-1 |" in out


# --------------------------------------------------------------------- 次要 #16
def test_issue16_instructions_match_compact_implementation():
    """审查 #16：INSTRUCTIONS 默认值清单、@0 字典说明与实现严格一致，且不含装饰性 **。"""
    assert "**" not in INSTRUCTIONS
    for key in _DEFAULT_OMIT:
        assert key in INSTRUCTIONS, f"INSTRUCTIONS 缺少默认省略字段 {key}"
    assert "posted=true" not in INSTRUCTIONS.split("## 紧凑响应格式说明", 1)[1]
    assert "excluded=0" not in INSTRUCTIONS
    assert "@0" in INSTRUCTIONS
    assert "earliest→" in INSTRUCTIONS
    assert "POSTED_ONLY" not in INSTRUCTIONS


# --------------------------------------------------------------------- 次要 #18 & 特殊字符
def test_compact_preserves_mixed_posted_and_special_chars():
    payload = {
        "caliber": "account_ledger_line",
        "rows": [
            {
                "voucher_date": "2026-01-01",
                "summary": "收租金|押金\n备注",
                "direction": "DEBIT",
                "amount": "-123.50",
                "posted": True,
            },
            {
                "voucher_date": "2026-01-02",
                "summary": "付水电",
                "direction": "CREDIT",
                "amount": "99.45",
                "posted": False,
            },
        ],
    }
    out = render_compact(payload)
    lines = out.splitlines()
    rows_idx = next(i for i, ln in enumerate(lines) if ln == "[rows n=2]")
    assert not lines[rows_idx + 1].startswith("const:")
    assert "| posted |" in lines[rows_idx + 1]
    # 审查 #18：管线符与换行符采用可逆转义 \| 与 \n，而非有损替换 ¦ 与空格
    assert r"收租金\|押金\n备注" in out
    assert "¦" not in out
    assert "-123.5" in out
    assert "99.45" in out


# --------------------------------------------------------------------- 次要 #22
def test_issue22_no_negative_gain_dict_and_const_hoisting_separated():
    """审查 #22 + 反馈 #1/#6：绝不建 [dict]；非核心常量元列提升到独立 const: 行，核心 name 钉在列中。"""
    payload = {
        "caliber": "books",
        "items": [
            {"id": 1, "name": "物业账", "company_name": "星悦荟商业管理有限公司"},
            {"id": 2, "name": "租金账", "company_name": "星悦荟商业管理有限公司"},
            {"id": 3, "name": "电费账", "company_name": "星悦荟商业管理有限公司"},
        ],
    }
    out = render_compact(payload)
    assert "[dict]" not in out
    assert "[items n=3]\nconst: company_name=星悦荟商业管理有限公司\n| id | name |" in out

    # 核心列 id / name 即使两行值相同也钉在表格中不漂移
    small_out = render_compact({
        "caliber": "simple",
        "rows": [{"id": 1, "name": "短名"}, {"id": 2, "name": "短名"}],
    })
    assert "[dict]" not in small_out
    assert "[rows n=2]\n| id | name |" in small_out


def test_compact_master_detail_nested_entries():
    long_path = "5602030102 管理费用 › 职工薪酬及福利费 › 工资 › 招商"
    payload = {
        "caliber": "search_vouchers",
        "items": [
            {
                "voucher_no": "记0001",
                "voucher_date": "2026-01-15",
                "entries": [
                    {"subject_path": long_path, "direction": "DEBIT", "amount": "500.00"},
                    {"subject_path": long_path, "direction": "CREDIT", "amount": "500.00"},
                ],
            },
            {
                "voucher_no": "记0002",
                "voucher_date": "2026-01-16",
                "entries": [
                    {"subject_path": long_path, "direction": "DEBIT", "amount": "300.00"},
                ],
            },
        ],
    }
    out = render_compact(payload)
    # 反馈 #2：嵌套分录直接输出完整科目路径原文，不用 @0 替换
    assert "[dict]" not in out
    assert "@0" not in out
    assert out.count(long_path) == 3
    assert "> | 记0001 | 2026-01-15 |" in out
    assert "  [entries n=2]" in out
    assert f"  | {long_path} | D | 500 |" in out


# --------------------------------------------------------------------- 主要 #14
def test_issue14_all_three_error_paths_consistent(admin_user, book, monkeypatch):
    """审查 #14：未知参数、参数校验错、工具内错误均走紧凑出口，且 omit_structured 行为完全一致。"""
    from tests.mcp_helpers import make_ctx, make_principal

    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    register_tools(mcp_server)

    # 1. 包装器单元测试：omit_structured=True 在错误路径同样省略 structuredContent
    err_payload = {
        "caliber": "error",
        "notes": ["账套不存在"],
        "error": {"code": "not_found", "message": "账套不存在", "detail": {"book_id": 999}},
    }
    res = CallToolResult(
        content=[TextContent(type="text", text=json.dumps(err_payload, ensure_ascii=False))],
        structured_content=err_payload,
        is_error=True,
    )
    wrapped_omit = apply_compact_response(res, omit_structured=True)
    assert wrapped_omit.is_error is True
    assert wrapped_omit.content[0].text.startswith("error: not_found | 账套不存在")
    assert wrapped_omit.structured_content is None

    wrapped_keep = apply_compact_response(res, omit_structured=False)
    assert wrapped_keep.is_error is True
    assert wrapped_keep.content[0].text.startswith("error: not_found | 账套不存在")
    assert wrapped_keep.structured_content == err_payload

    # 成功二元组
    ok_payload = _sample_account_ledger_payload()
    ok_res = (
        [TextContent(type="text", text=json.dumps(ok_payload, ensure_ascii=False))],
        ok_payload,
    )
    kept_content, kept_struct = apply_compact_response(ok_res, omit_structured=False)
    assert "[rows n=12]\nconst: posted=true" in kept_content[0].text
    assert kept_struct is ok_payload

    omitted = apply_compact_response(ok_res, omit_structured=True)
    assert isinstance(omitted, CallToolResult)
    assert omitted.structured_content is None
    assert "[rows n=12]\nconst: posted=true" in omitted.content[0].text

    # 2. 通过 AcctMCPServer.call_tool 实测三条错误路径
    for omit_flag in (True, False):
        monkeypatch.setattr(settings, "mcp_response_format", "compact")
        monkeypatch.setattr(settings, "mcp_compact_omit_structured", omit_flag)

        # 路径 A：未知参数
        r_unknown = asyncio.run(mcp_server.call_tool(
            "list_periods", {"book_id": book.id, "bogus_param": 1},
            context=make_ctx(principal),
        ))
        assert r_unknown.is_error is True
        assert r_unknown.content[0].text.startswith("error: bad_request | ")
        assert "bogus_param" in r_unknown.content[0].text
        assert (r_unknown.structured_content is None) is omit_flag

        # 路径 B：Pydantic 参数类型校验失败
        r_invalid = asyncio.run(mcp_server.call_tool(
            "list_periods", {"book_id": "not-an-int"},
            context=make_ctx(principal),
        ))
        assert r_invalid.is_error is True
        assert r_invalid.content[0].text.startswith("error: bad_request | ")
        assert (r_invalid.structured_content is None) is omit_flag

        # 路径 C：工具内部错误（非法粒度）
        r_internal = asyncio.run(mcp_server.call_tool(
            "income_expense_trend", {"book_id": book.id, "year": 2026, "granularity": "week"},
            context=make_ctx(principal),
        ))
        assert r_internal.is_error is True
        assert r_internal.content[0].text.startswith("error: bad_request | ")
        assert (r_internal.structured_content is None) is omit_flag


# --------------------------------------------------------------------- 次要 #23：全部 23 工具形状矩阵
_ALL_23_TOOL_SHAPES: dict[str, dict] = {
    "list_books": {
        "caliber": "books",
        "items": [{"id": 1, "name": "主账套", "company_name": "示例公司", "role": "OWNER", "accounting_notes": "行1\n行2 | 备注=1"}],
        "total": 1,
    },
    "list_periods": {
        "caliber": "periods",
        "book_id": 1,
        "total": 1,
        "statement_coverage": None,
        "items": [{"id": 10, "code": "2026-01", "year": 2026, "month": 1, "locked": False, "vouchers": 5, "posted": 3, "unposted": 2}],
    },
    "find_subjects": {
        "caliber": "subject",
        "book_id": 1,
        "year": 2026,
        "total": 1,
        "items": [{"id": 100, "subject_id": 100, "code": "1002", "name": "银行存款", "path": "银行存款", "category": "ASSET", "category_name": "资产", "direction": "DEBIT", "level": 1}],
        "by_book": [],
    },
    "accounting_context": {
        "caliber": "accounting_context",
        "book": {"id": 1, "name": "主账套", "accounting_notes": "铺位 2#712=云座2号"},
        "years": [{"year": 2026, "closed": 2, "total": 12}],
        "cash_subjects": [{"id": 100, "code": "1002", "name": "银行存款"}],
        "templates": [{"id": 1, "code": "INCOME_SHEET", "builtin": False}],
    },
    "update_book_notes": {
        "caliber": "book_notes",
        "book_id": 1,
        "book_name": "主账套",
        "previous_notes": "旧备忘",
        "accounting_notes": "新备忘\n第二行",
        "updated": True,
    },
    "global_search": {
        "caliber": "global_search",
        "query": "房租",
        "tokens": ["房租"],
        "scopes": ["books", "subjects", "vouchers", "invoices"],
        "books": [],
        "subjects": [],
        "touched_subjects": [],
        "vouchers": [],
        "fund_sources": [{"source_id": "shared_card:1", "member_book_ids": [1, 2]}],
        "bank_hits": [],
        "invoices": [{"invoice_id": 9, "invoice_no": "INV-01", "total_incl_tax": "100.00", "voucher_id": None}],
        "next_steps": [],
        "actions": [{"tool": "search_vouchers", "arguments": {"book_id": 1, "keyword": "房租"}, "description": "精查"}],
    },
    "search_vouchers": {
        "caliber": "vouchers",
        "coverage": {"posting": "POSTED_ONLY", "posted_vouchers": 1, "unposted_vouchers": 0, "excluded_unposted_vouchers": 1, "completeness": "PARTIAL"},
        "total": 1,
        "items": [{"voucher_id": 1, "voucher_no": "记0001", "status": "POSTED", "entries": [{"subject_id": 10, "direction": "DEBIT", "amount": "500.00"}]}],
        "groups": [],
        "hints": [],
    },
    "ledger_balance": {
        "caliber": "ledger_balance",
        "book_id": 1,
        "period": "2026-03",
        "rows": [],
        "rows_compressed": {"rows": {"subject_id": [10], "code": ["1002"], "closing": ["1000.00"]}, "counts": {"total_rows": 1, "row_count": 1, "check": True}},
        "check": {"balanced": True, "closing_debit": "1000.00", "closing_credit": "1000.00"},
    },
    "monthly_detail": {
        "caliber": "monthly_detail",
        "book_id": 1,
        "period": "2026-03",
        "rows": [{"subject_id": 0, "subject_name": "小计", "debit": "500.00", "credit": "0.00"}],
    },
    "get_account_ledger_line": _sample_account_ledger_payload(),
    "income_expense_trend": {
        "caliber": "income_expense_trend",
        "book_id": 1,
        "year": 2026,
        "incomplete_periods": [],
        "series": [{"period": "2026-01", "income": "10000.00", "expense": "3000.00", "net": "7000.00"}],
        "totals": {"income": "10000.00", "expense": "3000.00", "net": "7000.00"},
    },
    "render_report": {
        "caliber": "report",
        "template": {"code": "INCOME_SHEET", "name": "利润表"},
        "columns": [{"col_no": 1, "label": "本月金额"}],
        "rows": [{"row_no": 1, "label": "营业收入", "cells": [{"col_no": 1, "value": "10000.00"}]}],
        "checks": {"profit_difference": "0.00", "issues": []},
    },
    "get_fund_line": {
        "caliber": "fund_line",
        "source_id": "account:1:100",
        "rows": [],
        "table": "tx_date\tamount\n2026-03-01\t500.00",
        "summary": {"opening": "0.00", "closing": "500.00", "statements": []},
        "issues": [],
    },
    "list_fund_sources": {
        "caliber": "fund_sources",
        "count": 2,
        "sources": [
            {"id": "account:1:100", "kind": "ACCOUNT", "has_statement": False, "members": []},
            {"id": "shared_card:1", "kind": "SHARED_CARD", "has_statement": None, "members": [{"book_id": 1}]},
        ],
    },
    "get_shared_card_ledger_line": {
        "caliber": "shared_card_ledger_line",
        "card": {"id": 1, "name": "共享卡A"},
        "members": [{"book_id": 1, "subject_code": "100201"}],
        "periods": [{"month": "2026-03", "opening": "0.00", "debit": "100.00", "credit": "0.00", "closing": "100.00", "count": 1}],
        "bridges": [],
        "issues": [],
        "read_errors": [],
        "rows": [{"id": 1, "posted": False, "direction": "DEBIT", "amount": "100.00"}],
    },
    "get_shared_card_voucher_links": {
        "caliber": "shared_card_voucher_links",
        "card": {"id": 1, "name": "共享卡A"},
        "counts": {"links": 1, "bank_rows": 0, "vouchers": 1},
        "links": [{"id": 1, "direction": "OFFSET", "bank": [], "vouchers": [{"entry_id": 1, "amount": "100.00"}]}],
    },
    "link_shared_card_vouchers": {
        "caliber": "shared_card_voucher_link_created",
        "ok": True,
        "card_id": 1,
        "group_id": 10,
        "direction": "IN",
        "amount": "500.00",
        "bank_ids": ["tx-1"],
        "entry_ids": [101],
    },
    "unlink_shared_card_vouchers": {
        "caliber": "shared_card_voucher_link_revoked",
        "ok": True,
        "card_id": 1,
        "group_id": 10,
        "direction": "IN",
        "amount": "500.00",
        "bank_ids": ["tx-1"],
        "entry_ids": [101],
    },
    "propose_voucher_changes": {
        "caliber": "change_proposal",
        "proposal": {
            "id": "p1",
            "status": "PENDING",
            "operations": [{"action": "create_voucher", "before": None, "after": {"entries": [{"subject_id": 1, "amount": "10.00"}]}}],
        },
    },
    "propose_accounting_changes": {
        "caliber": "change_proposal",
        "proposal": {
            "id": "p2",
            "status": "APPLIED",
            "executed_directly": True,
            "operations": [{"action": "create_subject", "before": None, "after": {"code": "100201", "name": "建行"}}],
        },
    },
    "get_change_proposal": {
        "caliber": "change_proposal",
        "items": [{"id": "p1", "status": "PENDING", "operation_count": 1, "periods": ["2026-03"]}],
    },
    "get_report_design": {
        "caliber": "report_design",
        "template": {"id": 1, "code": "INCOME_SHEET", "name": "利润表"},
        "rows": [{"row_no": 1, "label": "营业收入"}],
        "cols": [{"col_no": 1, "label": "本月金额"}],
        "cells": [{"row_no": 1, "col_no": 1, "formula": "=SUM(B1:B5)"}],
        "structure_digest": "abc123",
        "writable": True,
    },
    "modify_report": {
        "caliber": "report_modify",
        "applied": [{"action": "set_formula", "ok": True, "row_no": 1, "col_no": 1}],
        "structure_digests": {"INCOME_SHEET": "def456"},
    },
}


@pytest.mark.parametrize("tool_name", sorted(_ALL_23_TOOL_SHAPES))
def test_issue23_all_23_tool_shapes_render_cleanly_without_fallback(tool_name, caplog):
    """审查 #23：全部 23 个工具的真实出参形状均能无回退完成紧凑渲染。"""
    assert len(_ALL_23_TOOL_SHAPES) == 23
    payload = _ALL_23_TOOL_SHAPES[tool_name]
    raw_res = (
        [TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        payload,
    )
    with caplog.at_level(logging.WARNING, logger="cwq"):
        out = apply_compact_response(raw_res, omit_structured=True)

    assert not any("紧凑化失败" in rec.message for rec in caplog.records)
    assert isinstance(out, CallToolResult)
    assert out.structured_content is None
    text = out.content[0].text
    assert text.startswith("caliber=")
    # 确认没有意外回退成原始 JSON
    assert not text.lstrip().startswith("{")


# --------------------------------------------------------------------- 生产默认与 HTTP E2E
def test_production_defaults_are_pure_llm_compact_omit_structured():
    """用户明确要求：面向纯 LLM 客户端，默认紧凑文本并省略 structuredContent。"""
    assert Settings.model_fields["mcp_response_format"].default == "compact"
    assert Settings.model_fields["mcp_compact_omit_structured"].default is True


def test_compact_e2e_via_http_mcp(client, plain_user, plain_auth, db, book, monkeypatch):
    from tests.test_mcp_self_service import grant_book, issue_self, mcp_post, rpc_payload

    grant_book(db, plain_user.id, book.id, role="VIEWER")
    token = issue_self(client, plain_auth)["token"]

    # 生产默认形态（omit_structured=True）：只回紧凑文本，响应体不含 structuredContent 键
    monkeypatch.setattr(settings, "mcp_response_format", "compact")
    monkeypatch.setattr(settings, "mcp_compact_omit_structured", True)
    resp_pure = mcp_post(client, token, "tools/call", {"name": "list_books", "arguments": {}})
    assert resp_pure.status_code == 200
    res_pure = rpc_payload(resp_pure)["result"]
    text_pure = res_pure["content"][0]["text"]
    assert "caliber=" in text_pure
    assert "[items " in text_pure
    assert "structuredContent" not in res_pure

    # 未知参数错误在生产默认下也走紧凑文本且不含 structuredContent
    resp_err = mcp_post(client, token, "tools/call", {"name": "list_books", "arguments": {"nope": 1}})
    assert resp_err.status_code == 200
    res_err = rpc_payload(resp_err)["result"]
    assert res_err["isError"] is True
    assert res_err["content"][0]["text"].startswith("error: bad_request | ")
    assert "structuredContent" not in res_err

    # 兼容形态（omit_structured=False）：同时保留 structuredContent
    monkeypatch.setattr(settings, "mcp_compact_omit_structured", False)
    resp = mcp_post(client, token, "tools/call", {"name": "list_books", "arguments": {}})
    assert resp.status_code == 200
    result = rpc_payload(resp)["result"]
    assert result["structuredContent"]["items"][0]["id"] == book.id

    # 切回 json 模式可一键回滚
    monkeypatch.setattr(settings, "mcp_response_format", "json")
    resp_json = mcp_post(client, token, "tools/call", {"name": "list_books", "arguments": {}})
    result_json = rpc_payload(resp_json)["result"]
    parsed = json.loads(result_json["content"][0]["text"])
    assert parsed["items"][0]["id"] == book.id


def test_accounting_notes_optimistic_lock_e2e_in_pure_llm_compact_mode(
    client, auth, admin_user, db, book, monkeypatch
):
    """端到端闭环（审查 #2）：纯 LLM 紧凑模式（omit_structured=True）下读出多行含 |/= 备忘，
    原样带回 expected_previous 调 update_book_notes，乐观锁通过且落库逐字无损。
    """
    from tests.test_mcp_auth import issue
    from tests.test_mcp_self_service import mcp_post, rpc_payload

    monkeypatch.setattr(settings, "mcp_response_format", "compact")
    monkeypatch.setattr(settings, "mcp_compact_omit_structured", True)

    initial_memo = "铺位编号 712=7层712\n水费按表 | 电费按充值"
    book.accounting_notes = initial_memo
    db.commit()

    token = issue(client, auth, admin_user.id, name="备忘闭环")
    r_ctx = mcp_post(client, token, "tools/call", {
        "name": "accounting_context",
        "arguments": {"book_id": book.id},
    })
    assert r_ctx.status_code == 200
    res_ctx = rpc_payload(r_ctx)["result"]
    assert "structuredContent" not in res_ctx
    ctx_text = res_ctx["content"][0]["text"]

    start_tag = "[book.accounting_notes raw]\n"
    end_tag = "\n[/book.accounting_notes]"
    assert start_tag in ctx_text and end_tag in ctx_text
    extracted = ctx_text.split(start_tag, 1)[1].split(end_tag, 1)[0]
    assert extracted == initial_memo

    updated_memo = extracted + "\n物业费=按季度 | 押金共户拆户"
    r_upd = mcp_post(client, token, "tools/call", {
        "name": "update_book_notes",
        "arguments": {
            "book_id": book.id,
            "accounting_notes": updated_memo,
            "expected_previous": extracted,
        },
    })
    assert r_upd.status_code == 200
    res_upd = rpc_payload(r_upd)["result"]
    assert not res_upd.get("isError"), res_upd
    assert "structuredContent" not in res_upd
    upd_text = res_upd["content"][0]["text"]
    assert f"[accounting_notes raw]\n{updated_memo}\n[/accounting_notes]" in upd_text

    db.expire_all()
    assert book.accounting_notes == updated_memo



# =====================================================================
# 2026-12-06 可读性反馈（Finance MCP 返回数据可读性反馈.md）8 项全量回归
# =====================================================================


def test_feedback01_and_06_find_subjects_fixed_columns_across_pages_and_filters():
    """反馈 #1 & #6：find_subjects 跨分页、跨参数（path_prefix/code_prefix/include_balance）
    列顺序恒定不漂移，level/parent_code 永不消失，const: 行与表头干净分离。
    """
    def _subj(sid, code, name, path, level, parent_code, *, with_balance=False, closing="0.00", side="平"):
        row = {
            "id": sid, "subject_id": sid, "code": code, "name": name, "path": path,
            "category": "LIABILITY", "category_name": "负债", "direction": "CREDIT",
            "level": level, "is_leaf": True, "is_cash": False, "active": True,
            "year": 2026, "parent_code": parent_code,
        }
        if with_balance:
            row["balance_period"] = "2026-11"
            row["closing"] = closing
            row["side"] = side
        return row

    def _header_of(rendered: str) -> str:
        lines = rendered.splitlines()
        idx = next(i for i, ln in enumerate(lines) if ln.startswith("[items "))
        for ln in lines[idx + 1:]:
            if ln.startswith("| "):
                return ln
        raise AssertionError("未找到 Markdown 表头")

    # A: path_prefix + include_balance=true，page=1（全为 level=4 且 closing 全 0）
    out_p1 = render_compact({
        "caliber": "subject", "book_id": 31, "year": 2026, "total": 285,
        "page": 1, "page_size": 200,
        "paging": {"page": 1, "page_size_effective": 200, "returned": 2, "has_more": True},
        "items": [
            _subj(46293, "220201010001", "5号店", "应付账款押金 › 星创空间 › 1层 › 5号店", 4, "22020101", with_balance=True),
            _subj(46294, "220201010002", "6号店", "应付账款押金 › 星创空间 › 1层 › 6号店", 4, "22020101", with_balance=True),
        ],
    })
    # B: 同一查询 page=2（混有 level=3 与 level=4）
    out_p2 = render_compact({
        "caliber": "subject", "book_id": 31, "year": 2026, "total": 285,
        "page": 2, "page_size": 200,
        "paging": {"page": 2, "page_size_effective": 200, "returned": 2, "has_more": False},
        "items": [
            _subj(46490, "22020402", "5层", "应付账款押金 › 云座2号 › 5层", 3, "220204", with_balance=True, closing="7750.00", side="贷"),
            _subj(46493, "220204020001", "501", "应付账款押金 › 云座2号 › 5层 › 501", 4, "22020402", with_balance=True, closing="7750.00", side="贷"),
        ],
    })
    # C: code_prefix + include_balance=false（所有行同 parent_code）
    out_no_bal = render_compact({
        "caliber": "subject", "book_id": 31, "year": 2026, "total": 2,
        "items": [
            _subj(46493, "220204020001", "501", "应付账款押金 › 云座2号 › 5层 › 501", 4, "22020402", with_balance=False),
            _subj(46494, "220204020002", "502", "应付账款押金 › 云座2号 › 5层 › 502", 4, "22020402", with_balance=False),
        ],
    })
    # D: code_prefix + include_balance=true（所有行同 parent_code）
    out_with_bal = render_compact({
        "caliber": "subject", "book_id": 31, "year": 2026, "total": 2,
        "items": [
            _subj(46493, "220204020001", "501", "应付账款押金 › 云座2号 › 5层 › 501", 4, "22020402", with_balance=True, closing="7750.00", side="贷"),
            _subj(46494, "220204020002", "502", "应付账款押金 › 云座2号 › 5层 › 502", 4, "22020402", with_balance=True, closing="0.00", side="平"),
        ],
    })
    # E: 一级科目（parent_code 全为 None）也不丢失 parent_code 列
    out_lvl1 = render_compact({
        "caliber": "subject", "book_id": 31, "year": 2026, "total": 2,
        "items": [
            _subj(1, "2202", "应付账款押金", "应付账款押金", 1, None, with_balance=False),
            _subj(2, "2241", "其他应付款", "其他应付款", 1, None, with_balance=False),
        ],
    })

    expected_bal_header = "| id | code | name | path | level | parent_code | closing | side |"
    expected_base_header = "| id | code | name | path | level | parent_code |"
    assert _header_of(out_p1) == expected_bal_header
    assert _header_of(out_p2) == expected_bal_header
    assert _header_of(out_with_bal) == expected_bal_header
    assert _header_of(out_no_bal) == expected_base_header
    assert _header_of(out_lvl1) == expected_base_header

    # 反馈 #6：[items n=...] 块头与 const: 行、表头彻底分离；level/parent_code 不出现在 const:
    assert "[items n=2]\nconst: " in out_p1
    const_line_p1 = next(ln for ln in out_p1.splitlines() if ln.startswith("const: "))
    assert "level=" not in const_line_p1
    assert "parent_code=" not in const_line_p1
    assert "closing=" not in const_line_p1
    assert "balance_period=2026-11" in const_line_p1


def test_feedback02_global_search_always_renders_original_text_no_aliases():
    """反馈 #2：global_search 不使用 @0/@1 别名，summary_preview / matched_subjects / touched_subjects 全给原文。"""
    subj_path = "应收账款 › 租户欠租现用 › 紫欣研发楼 › 1层商铺216-18、19、20"
    bank_path = "100203 银行存款 › 微信"
    full_subj = f"112204050009 {subj_path}"
    summary_text = "房屋押金2023-11-01-2024-01-31/马国龙"
    payload = {
        "caliber": "global_search",
        "query": "马国龙 押金",
        "tokens": ["马国龙", "押金"],
        "scopes": ["vouchers"],
        "voucher_total": 105,
        "touched_subjects": [
            {"book_id": 31, "book_name": "租金", "year": 2024, "subject_id": 41260,
             "code": "112204050009", "name": "1层商铺216-18、19、20", "path": subj_path,
             "category": "ASSET", "category_name": "资产", "voucher_count": 2, "entry_count": 2},
            {"book_id": 31, "book_name": "租金", "year": 2025, "subject_id": 45260,
             "code": "112204050009", "name": "1层商铺216-18、19、20", "path": subj_path,
             "category": "ASSET", "category_name": "资产", "voucher_count": 3, "entry_count": 3},
        ],
        "vouchers": [
            {"book_id": 31, "book_name": "租金", "year": 2024, "period_code": "2024-06",
             "voucher_id": 19179, "voucher_no": "记0021", "voucher_date": "2024-06-04",
             "summary_preview": summary_text,
             "matched_subjects": [bank_path, full_subj],
             "total_debit": "17207.00", "matched_amount": "3100.00"},
            {"book_id": 31, "book_name": "租金", "year": 2024, "period_code": "2024-07",
             "voucher_id": 19180, "voucher_no": "记0022", "voucher_date": "2024-07-04",
             "summary_preview": summary_text,
             "matched_subjects": [bank_path, full_subj, "100210 银行存款 › 光大银行"],
             "total_debit": "17207.00", "matched_amount": "3100.00"},
        ],
    }
    out = render_compact(payload)
    assert "[dict]" not in out
    assert "@0" not in out
    assert "@1" not in out
    # summary_preview 与 matched_subjects 均为原文
    assert out.count(summary_text) == 2
    assert f"[{bank_path},{full_subj}]" in out
    assert f"[{bank_path},{full_subj},100210 银行存款 › 光大银行]" in out
    # 反馈 #8：voucher_total=105 > len(vouchers)=2 时，末尾显式输出 [truncated]
    last_line = out.splitlines()[-1]
    assert last_line.startswith("[truncated] showing 2 of 105 vouchers")


def test_feedback03_04_05_07_real_tools_consistency_and_docs(db, book, subjects, make_voucher, admin_user):
    """反馈 #3、#4、#5、#7：实测真实工具链，核验 compress 三档一致、closing_abs 跨接口一致、
    subject_id 跨年 schema 说明与 INSTRUCTIONS 对照表。
    """
    from tests.mcp_helpers import call_tool, make_principal

    principal = make_principal(user_id=admin_user.id, username=admin_user.username)

    make_voucher("2026-03-08", dr=[("1002", "17000.00", "房屋押金/卓文旭")],
                 cr=[("2202", "17000.00", "房屋押金/卓文旭")], posted=True)
    make_voucher("2026-03-09", dr=[("2202", "17000.00", "退租退押金/卓文旭")],
                 cr=[("1002", "17000.00", "退租退押金/卓文旭")], posted=True)
    make_voucher("2026-03-10", dr=[("1002", "20000.00", "房屋押金/马国龙")],
                 cr=[("2202", "20000.00", "房屋押金/马国龙")], posted=True)

    # 反馈 #3：compress=none / columns / full 在紧凑文本下输出完全一致的 Markdown 数据行，
    # 且行数核对在顶层 rows_counts / periods_counts
    outs = {}
    for mode in ("none", "columns", "full"):
        raw = call_tool(
            "get_account_ledger_line", principal,
            book_id=book.id, subject_code="2202",
            period_code="2026-03", compress=mode,
        )
        outs[mode] = render_compact(raw)
        assert "rows_compressed" not in outs[mode]
        assert "| 2026-03-10 | 记0003 | 2202 | 应付账款 | 房屋押金/马国龙 | C | 20000 | -20000 | -20000 |" in outs[mode]
    assert "rows_counts: total_rows=3 check=true" in outs["full"]
    assert "rows_counts: total_rows=3 check=true" in outs["columns"]

    # 反馈 #5：三接口同一科目同一期间余额一致性（closing_abs + side 对齐 find_subjects 与 ledger_balance）
    line_raw = call_tool(
        "get_account_ledger_line", principal,
        book_id=book.id, subject_code="2202", period_code="2026-03",
    )
    subj_raw = call_tool(
        "find_subjects", principal,
        book_id=book.id, exact_code="2202", period_code="2026-03", include_balance=True,
    )
    bal_raw = call_tool(
        "ledger_balance", principal,
        book_id=book.id, code_prefix="2202", period_code="2026-03", compress="none",
    )
    assert line_raw["summary"]["closing"] == "-20000.00"
    assert line_raw["summary"]["closing_abs"] == "20000.00"
    assert line_raw["summary"]["side"] == "贷"
    assert subj_raw["items"][0]["closing"] == "20000.00"
    assert subj_raw["items"][0]["side"] == "贷"
    bal_row = next(r for r in bal_raw["rows"] if r["code"] == "2202")
    assert bal_row["closing"] == "20000.00"
    assert bal_row["side"] == "贷"
    assert "closing=-20000 closing_abs=20000" in render_compact(line_raw)

    # 反馈 #4 & #5：INSTRUCTIONS 包含「取值域对照表」与「余额类字段符号约定对照表」
    assert "不同输出形态取值域对照表" in INSTRUCTIONS
    assert "余额类字段符号约定对照表" in INSTRUCTIONS
    assert "closing_abs" in INSTRUCTIONS

    # 反馈 #7：get_account_ledger_line 的 subject_id schema 描述明确标明「年度专属」「不可跨年」
    tools = asyncio.run(mcp_server.list_tools())
    line_tool = next(t for t in tools if t.name == "get_account_ledger_line")
    sid_desc = line_tool.input_schema["properties"]["subject_id"]["description"]
    assert "年度专属" in sid_desc and "不可跨年" in sid_desc and "subject_code" in sid_desc


def test_feedback08_truncated_footer_for_artifact_and_paging():
    """反馈 #8：artifact 落盘、分页 has_more=true 时末尾输出醒目 [truncated]；完整结果不输出。"""
    # 1) artifact 落盘场景
    art_out = render_compact({
        "caliber": "vouchers",
        "total": 200,
        "items": [{"voucher_id": 1, "voucher_no": "记0001"}],
        "paging": {"page": 1, "page_size_effective": 50, "returned": 1, "has_more": True, "truncated": True},
        "artifact": {
            "url": "https://example.test/api/mcp/artifacts/abc123",
            "expires_at": "2026-12-06T12:45:00Z",
            "bytes": 128000,
            "format": "json",
            "truncated": [{"field": "items", "returned": 1, "total": 50}],
        },
    })
    last = art_out.splitlines()[-1]
    assert last.startswith("[truncated] showing 1 of 50 items; full data: https://example.test/api/mcp/artifacts/abc123")
    assert "expires_at=2026-12-06T12:45:00Z" in last
    assert "bytes=128000" in last
    assert "has_more=true (request page=2 for next page)" in last
    # 不再重复渲染中段 [artifact.truncated] 表
    assert "[artifact.truncated" not in art_out

    # 2) 纯分页 has_more=true（无 artifact）
    page_out = render_compact({
        "caliber": "subject",
        "total": 285,
        "page": 1,
        "page_size": 200,
        "paging": {"page": 1, "page_size_effective": 200, "returned": 200, "has_more": True},
        "items": [{"id": 1, "code": "2202", "name": "押金", "path": "押金", "level": 1, "parent_code": None}],
    })
    assert page_out.splitlines()[-1] == (
        "[truncated] page 1 showing 200 of 285 items (has_more=true; request page=2 for next page)"
    )

    # 3) 完整结果无 [truncated]
    complete_out = render_compact({
        "caliber": "subject",
        "total": 1,
        "page": 1,
        "page_size": 50,
        "paging": {"page": 1, "page_size_effective": 50, "returned": 1, "has_more": False},
        "items": [{"id": 1, "code": "2202", "name": "押金", "path": "押金", "level": 1, "parent_code": None}],
    })
    assert "[truncated]" not in complete_out
