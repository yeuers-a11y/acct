"""MCP v3 LLM 原生紧凑 JSON 渲染中间件（app/mcp/compact.py）全量回归测试。

覆盖：
* 返回体设计规范全项验收：JSON 数组承载数据、顶层口径自包含（tool/caliber/book/period/
  unit/sign/total/returned/truncated）、预聚合 summary、可执行 next[]、两位小数金额字符串、
  方向单字母 D/C、路径 sp 仅首行给、默认分层返回（20 条 / 历史期间折叠）、可行动错误；
* 历史 24 项无损/兼容问题回归（无 @0 别名、accounting_notes 多行竖线无损往返、列式块解包、
  语义空值保留、三路径错误统一、omit_structured 一致性）；
* 真实工具链与 HTTP MCP 端到端链路校验。
"""
from __future__ import annotations

import asyncio
import json

import pytest
from mcp.types import CallToolResult, TextContent
from pydantic import ValidationError

from app.core.config import Settings, settings
from app.mcp.compact import apply_compact_response, render_compact
from app.mcp.server import INSTRUCTIONS, mcp_server, register_tools


def _sample_account_ledger_payload() -> dict:
    return {
        "caliber": "ledger_detail",
        "mode": "account",
        "notes": [
            "from_period='earliest'：已自动定位到账套首期 2022-01。",
            "部分行来自多借多贷复合凭证（counterparty_cash_ambiguous=true），请结合摘要核实收付款。",
        ],
        "currency": "CNY",
        "error": None,
        "artifact": None,
        "coverage": {
            "vouchers": 6105,
            "periods_with_data": 59,
            "periods_total": 59,
            "completeness": "FULL",
        },
        "book_id": 30,
        "book_name": "物业",
        "period": "2026-11",
        "from_period": "2022-01",
        "to_period": "2026-11",
        "subject": {
            "id": 36145,
            "subject_id": 36145,
            "code": "2202050104",
            "name": "商铺216-21、22",
            "path": "应付账款押金 › 紫欣研发楼 › 1层 › 商铺216-21、22",
            "category": "LIABILITY",
            "category_name": "负债",
            "direction": "CREDIT",
            "level": 4,
            "is_leaf": True,
            "is_cash": False,
            "active": True,
            "year": 2026,
            "parent_code": "22020501",
        },
        "summary": {
            "opening": "0.00",
            "debit": "12030.00",
            "credit": "25050.00",
            "closing": "-13020.00",
            "closing_abs": "13020.00",
            "entry_count": 13,
            "side": "贷",
        },
        "periods": [
            {"month": "2025-11", "opening": "0.00", "debit": "0.00", "credit": "8030.00", "closing": "-8030.00", "count": 2, "zero_activity": False},
            {"month": "2026-08", "opening": "-16050.00", "debit": "3030.00", "credit": "0.00", "closing": "-13020.00", "count": 1, "zero_activity": False},
        ],
        "rows": [
            {
                "voucher_id": 15651, "book_id": 30, "book_name": "物业",
                "period": "2025-11", "voucher_date": "2025-11-20", "voucher_no": "记0030",
                "subject_code": "2202050104", "subject_name": "商铺216-21、22",
                "summary": "装修押金/黄文力", "direction": "CREDIT", "amount": "5000.00",
                "book_balance": "-8030.00", "aggregate_balance": "-8030.00", "reconciled": False,
                "counterparty_cash": True,
                "counterparty_subjects": ["100202 银行存款 › 建行永和支行-洪琼华"],
                "counterparty_cash_ambiguous": False,
            },
            {
                "voucher_id": 16219, "book_id": 30, "book_name": "物业",
                "period": "2026-08", "voucher_date": "2026-08-17", "voucher_no": "记0031",
                "subject_code": "2202050104", "subject_name": "商铺216-21、22",
                "summary": "216-21、22退租/黄文力", "direction": "DEBIT", "amount": "3030.50",
                "book_balance": "-13020.00", "aggregate_balance": "-13020.00", "reconciled": False,
                "counterparty_cash": False,
                "counterparty_subjects": ["1122040504 应收账款", "505103 其他业务收入 › 补偿"],
                "counterparty_cash_ambiguous": True,
            },
        ],
        "total": 13,
        "page": 1,
        "page_size": 2,
        "paging": {"page": 1, "page_size_requested": 2, "page_size_effective": 2, "returned": 2, "total": 13, "has_more": True, "truncated": False},
    }


def test_account_ledger_llm_json_contract():
    payload = _sample_account_ledger_payload()
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    rendered = render_compact(
        payload,
        tool_name="query_ledger_detail",
        call_args={"book": 30, "subject_code": "2202050104", "from_period": "earliest", "include_counterparty": True},
    )
    # 必须是合法紧凑 JSON 且比原始 JSON 显著更短
    data = json.loads(rendered)
    assert len(rendered.encode("utf-8")) < len(raw_json.encode("utf-8")) * 0.78

    # 顶层口径自包含
    assert data["tool"] == "query_ledger_detail"
    assert data["caliber"] == "单科目明细·含结转"
    assert data["book"] == {"id": 30, "name": "物业"}
    assert data["period"] == {"from": "2022-01", "to": "2026-11", "current": "2026-11"}
    assert data["unit"] == "元"
    assert data["sign"] == "借正贷负"
    assert data["total"] == 13
    assert data["returned"] == 2
    assert data["truncated"] is True

    # 摘要自带答案（两位小数金额 + closing + closing_abs + side）
    assert data["summary"] == {
        "opening": "0.00",
        "debit": "12030.00",
        "credit": "25050.00",
        "closing": "-13020.00",
        "closing_abs": "13020.00",
        "side": "贷",
        "entry_count": 13,
    }
    assert isinstance(data["summary"]["closing"], str)

    # 行数组短键 + 金额字符串 + 单字母方向 + 去冗余（与顶层 subject 相同的 sc/sn 省略）
    assert data["subject"]["sc"] == "2202050104"
    assert data["subject"]["sn"] == "商铺216-21、22"
    assert data["subject"]["sp"] == "应付账款押金 › 紫欣研发楼 › 1层 › 商铺216-21、22"
    assert "code" not in data["subject"] and "path" not in data["subject"]
    assert data["subject_paths"] == {
        "100202": "银行存款 › 建行永和支行-洪琼华",
        "505103": "其他业务收入 › 补偿",
    }
    r0, r1 = data["rows"]
    assert r0["vn"] == "记0030"
    assert r0["dt"] == "2025-11-20"
    assert r0["pc"] == "2025-11"
    assert "sc" not in r0 and "sn" not in r0
    assert r0["dr"] == "C"
    assert r0["amt"] == "5000.00"
    assert r0["bal"] == "-8030.00"
    assert r0["cp"] == [{"sc": "100202", "sn": "建行永和支行-洪琼华"}]
    assert r0["cash"] is True
    assert r0["ambig"] is False
    assert r0["rec"] is False
    assert "aggregate_balance" not in r0
    assert r1["dr"] == "D"
    assert r1["amt"] == "3030.50"
    assert r1["ambig"] is True
    assert r1["cp"] == [
        {"sc": "1122040504", "sn": "应收账款"},
        {"sc": "505103", "sn": "补偿"},
    ]

    # notes 自然语言字符串（字段名已与紧凑键对齐），next 可直接执行且统一用 arguments
    assert "earliest→2022-01" in data["notes"]
    assert "rows[].ambig=true" in data["notes"]
    assert "counterparty_cash_ambiguous" not in data["notes"]
    assert isinstance(data["next"], list) and len(data["next"]) >= 1
    assert data["next"][0]["tool"] == "query_ledger_detail"
    assert data["next"][0]["arguments"]["page"] == 2
    assert data["next"][0]["arguments"]["subject_code"] == "2202050104"
    assert "args" not in data["next"][0]
    assert data["next"][0]["why"]


def test_no_dict_aliases_and_exact_bare_numbers():
    """回归：绝无 [dict]/@0 别名，超大负金额与 0 严格区分，编码字符串不被误转数字。"""
    payload = {
        "caliber": "ledger",
        "book_id": 1,
        "period": "2026-11",
        "rows": [
            {"subject_id": 1, "code": "1002.10", "name": "账户A", "path": "银行存款 › 账户A",
             "category": "ASSET", "category_name": "资产", "direction": "DEBIT",
             "opening_side": "借", "opening": "0.00", "period_debit": "0.00", "period_credit": "0.00",
             "ytd_debit": "0.00", "ytd_credit": "0.00", "closing": "12345678.90", "side": "贷"},
            {"subject_id": 2, "code": "100202", "name": "账户B", "path": "银行存款 › 账户B",
             "category": "ASSET", "category_name": "资产", "direction": "DEBIT",
             "opening_side": "平", "opening": "0.00", "period_debit": "0.00", "period_credit": "0.00",
             "ytd_debit": "0.00", "ytd_credit": "0.00", "closing": "0.00", "side": "平"},
        ],
        "total": 2,
    }
    rendered = render_compact(payload, tool_name="ledger_balance")
    assert "[dict]" not in rendered and "@0" not in rendered
    data = json.loads(rendered)
    # 贷方余额按「借正贷负」统一输出负数；code "1002.10" 保持原字符串
    assert data["sign"] == "借正贷负"
    assert data["rows"][0]["sc"] == "1002.10"
    assert data["rows"][0]["bal"] == "-12345678.90"
    assert data["rows"][0]["side"] == "贷"
    assert data["rows"][1]["bal"] == "0.00"
    assert data["rows"][1]["side"] == "平"
    assert data["truncated"] is False


def test_mcp余额响应模型不接受浮点金额():
    """紧凑出口之外，结构化响应的模型本身也必须守住两位小数字符串协议。"""
    from app.mcp.schemas.ledger import BalanceTotals

    fields = {
        name: 1.25
        for name in (
            "opening_debit", "opening_credit", "period_debit", "period_credit",
            "ytd_debit", "ytd_credit", "closing_debit", "closing_credit",
        )
    }
    with pytest.raises(ValidationError):
        BalanceTotals(**fields)
    assert BalanceTotals(**{name: "1.25" for name in fields}).period_debit == "1.25"


def test_accounting_notes_verbatim_roundtrip():
    """回归：accounting_notes / previous_notes 含换行、|、=、引号、空格，原生 JSON 100% 无损。"""
    memo = '铺位编号 712=7层712\n水费按表 | 电费按"充值"'
    ctx_out = json.loads(render_compact({
        "caliber": "book_overview",
        "book": {"id": 2, "name": "星悦荟 商业", "company_name": "星悦荟=总公司", "accounting_notes": memo},
        "years": [],
    }, tool_name="get_book_overview"))
    assert ctx_out["book"]["accounting_notes"] == memo
    assert ctx_out["book"]["name"] == "星悦荟 商业"
    assert ctx_out["book"]["company"] == "星悦荟=总公司"

    upd_out = json.loads(render_compact({
        "caliber": "book_notes",
        "book_id": 2,
        "book_name": "星悦荟",
        "previous_notes": memo,
        "accounting_notes": memo + "\n新增 | 规则=生效",
        "updated": True,
    }, tool_name="update_book_notes"))
    assert upd_out["previous_notes"] == memo
    assert upd_out["accounting_notes"] == memo + "\n新增 | 规则=生效"


def test_subject_path_dedup_first_row_only():
    """科目全路径 sp 仅在每个科目编码首次出现时给出，后续行省略省 token。"""
    payload = {
        "caliber": "voucher",
        "book_id": 30,
        "year": 2026,
        "total": 2,
        "matched_entries": 2,
        "summary": {"vouchers": 2, "entries": 2, "debit": "1000.00", "credit": "1000.00", "net": "0.00"},
        "items": [
            {
                "voucher_id": 1, "voucher_no": "记0001", "voucher_date": "2026-08-01",
                "period_code": "2026-08", "status": "POSTED", "source": "MANUAL",
                "entry_count": 2, "total_debit": "500.00", "total_credit": "500.00",
                "entries_complete": True,
                "entries": [
                    {"subject_id": 10, "subject_code": "220302", "subject_name": "169",
                     "subject_path": "预收账款 › 星悦荟 › 1层 › 169", "direction": "DEBIT",
                     "amount": "500.00", "summary": "管理费1", "counterparty_cash": False},
                ],
            },
            {
                "voucher_id": 2, "voucher_no": "记0002", "voucher_date": "2026-09-01",
                "period_code": "2026-09", "status": "POSTED", "source": "MANUAL",
                "entry_count": 2, "total_debit": "500.00", "total_credit": "500.00",
                "entries_complete": True,
                "entries": [
                    {"subject_id": 10, "subject_code": "220302", "subject_name": "169",
                     "subject_path": "预收账款 › 星悦荟 › 1层 › 169", "direction": "DEBIT",
                     "amount": "500.00", "summary": "管理费2", "counterparty_cash": False},
                ],
            },
        ],
    }
    data = json.loads(render_compact(payload, tool_name="search_vouchers"))
    assert data["summary"] == {
        "vouchers": 2, "entries": 2,
        "debit": "1000.00", "credit": "1000.00", "net": "0.00",
    }
    assert data["subject_paths"] == {"220302": "预收账款 › 星悦荟 › 1层 › 169"}
    assert "sp" not in data["rows"][0]["entries"][0]
    assert "sp" not in data["rows"][1]["entries"][0]
    assert data["rows"][0]["entries"][0]["sc"] == "220302"
    assert data["rows"][0]["entries"][0]["sn"] == "169"


def test_columnar_unpacked_and_counts_preserved():
    """列式压缩块（full / columns 两档）自动展开为 JSON 数组，不留空占位，保留 counts 与 zero_runs。"""
    payload = {
        "caliber": "ledger",
        "book_id": 30,
        "period": "2026-02",
        "group_by_period": True,
        "rows": [],
        "period_rows": [],
        "rows_compressed": {
            "rows": {
                "subject_id": [10, 20],
                "code": ["1001", "1002"],
                "name": ["现金", "银行"],
                "opening": "0.00",
                "closing": ["100.00", "200.00"],
                "side": ["借", "借"],
            },
            "counts": {"total_rows": 2, "row_count": 2, "check": True},
        },
        "period_rows_compressed": {
            "rows": {
                "period_code": ["2026-01", "2026-02"],
                "subject_id": [10, 20],
                "debit": ["100.00", "0.00"],
                "credit": ["0.00", "200.00"],
                "closing": ["100.00", "-200.00"],
                "side": ["借", "贷"],
            },
            "subject_meta": {
                "10": {"code": "1001", "name": "现金", "path": "库存现金"},
                "20": {"code": "1002", "name": "银行", "path": "银行存款"},
            },
            "zero_period_runs": [
                {"subject_id": 10, "from": "2026-03", "to": "2026-04", "months": 2, "zero_activity": True},
            ],
            "counts": {"total_rows": 4, "row_count": 2, "zero_months": 2, "subjects": 2, "check": True},
        },
        "total": 2,
    }
    data = json.loads(render_compact(payload, tool_name="ledger_balance"))
    assert "rows_compressed" not in data
    assert len(data["rows"]) == 2
    assert data["rows"][0]["bal"] == "100.00"
    assert data["rows_counts"]["check"] is True
    assert len(data["period_rows"]) == 2
    assert data["period_rows"][0]["sc"] == "1001"
    assert data["period_rows"][1]["bal"] == "-200.00"
    assert data["period_counts"]["zero_months"] == 2
    assert len(data["zero_runs"]) == 1


def test_book_overview_folds_historical_periods():
    """账套概览超过 20 个期间时自动折叠历史已结账期间，保留未结账/近期并在 next 给出按年查询。"""
    periods = []
    for yr in (2022, 2023, 2024, 2025, 2026):
        for mo in range(1, 13):
            periods.append({
                "id": yr * 100 + mo,
                "code": f"{yr}-{mo:02d}",
                "year": yr,
                "month": mo,
                "locked": not (yr == 2026 and mo >= 11),
                "vouchers": 50,
                "pending_invoices": 1 if (yr == 2023 and mo == 5) else 0,
                "unmatched_transactions": 0,
            })
    data = json.loads(render_compact({
        "caliber": "book_overview",
        "book": {"id": 30, "name": "物业", "company_name": "物业", "start_year": 2022, "start_month": 1},
        "current_year": 2026,
        "current_period": {"id": 202611, "code": "2026-11", "year": 2026, "month": 11, "locked": False},
        "periods": periods,
        "years": [{"year": y, "total": 12, "closed": 12 if y < 2026 else 10, "vouchers": 600, "subject_count": 500} for y in range(2022, 2027)],
    }, tool_name="get_book_overview"))
    assert data["truncated"] is True
    assert data["periods_total"] == 60
    assert data["returned"] == 16  # 15 recent + 1 historical with pending_invoices=1
    pcs = [p["pc"] for p in data["periods"]]
    assert "2023-05" in pcs
    assert "2026-11" in pcs
    assert data["next"][0]["tool"] == "get_book_overview"
    assert data["next"][0]["arguments"] == {"book": 30, "year": 2025, "include": ["periods"]}


def test_global_search_omits_empty_sections_and_gives_executable_next():
    data = json.loads(render_compact({
        "caliber": "global_search",
        "query": "黄文力",
        "tokens": ["黄文力"],
        "searched_book_count": 16,
        "books": [],
        "subjects": [],
        "subject_total": 0,
        "vouchers": [
            {"book_id": 30, "book_name": "物业", "year": 2026, "period_code": "2026-08",
             "voucher_id": 16219, "voucher_no": "记0031", "voucher_date": "2026-08-17",
             "summary_preview": "退租/黄文力", "total_debit": "6228.00",
             "matched_debit": "6228.00", "matched_credit": "6228.00", "entry_count": 4},
        ],
        "voucher_total": 29,
        "fund_sources": [],
        "bank_hits": [],
        "bank_total": 0,
        "invoices": [],
        "invoice_total": 0,
        "actions": [
            {"tool": "query_ledger_detail", "arguments": {"book": 30, "subject_code": "2202050104", "from_period": "earliest", "keyword": "黄文力"}, "description": "拆户查押金"},
        ],
    }, tool_name="global_search"))
    assert data["tool"] == "global_search"
    assert data["summary"]["vouchers"] == 29
    assert data["summary"]["subjects"] == 0
    assert data["truncated"] is True
    # 空维度不占输出，但 summary 显式声明 0
    assert "books" not in data
    assert "subjects" not in data
    assert "invoices" not in data
    assert data["next"] == [{
        "tool": "query_ledger_detail",
        "arguments": {"book": 30, "subject_code": "2202050104", "from_period": "earliest", "keyword": "黄文力"},
        "why": "拆户查押金",
    }]


def test_actionable_error_json_strips_stack_and_adds_hints():
    """错误返回合法 JSON，剥离 Python 内部栈帧，保留合法值域、示例与候选账套 next。"""
    err_period = json.loads(render_compact(
        {
            "caliber": "error",
            "error": {
                "code": "bad_request",
                "message": "期间格式应为 YYYY-MM，收到的是 'bad-period'",
                "detail": {"exception": "McpPeriodError | at _detail_common.py:101"},
            },
            "notes": ["期间格式应为 YYYY-MM，收到的是 'bad-period'"],
        },
        tool_name="ledger_balance",
        call_args={"book": 30, "period": "bad-period"},
    ))
    assert err_period["tool"] == "ledger_balance"
    assert err_period["caliber"] == "错误"
    assert err_period["error"]["code"] == "bad_request"
    assert "exception" not in err_period["error"]
    assert "_detail_common.py" not in json.dumps(err_period)
    assert "YYYY-MM" in err_period["error"]["valid"]
    assert err_period["error"]["example"] == {"book": 30, "period": "2026-11"}
    assert err_period["truncated"] is False

    # 候选账套错误自动生成可执行 next
    err_book = json.loads(render_compact(
        {
            "caliber": "error",
            "error": {
                "code": "bad_request",
                "message": "book 匹配到多本账套",
                "detail": {
                    "candidates": [
                        {"id": 30, "name": "物业"},
                        {"id": 31, "name": "租金"},
                    ],
                },
            },
        },
        tool_name="ledger_balance",
        call_args={"book": "星", "period": "2026-11"},
    ))
    assert len(err_book["next"]) == 2
    assert err_book["next"][0]["arguments"] == {"book": 30, "period": "2026-11"}
    assert err_book["next"][1]["arguments"] == {"book": 31, "period": "2026-11"}


def test_batch_query_embeds_parsed_json_objects():
    sub_text = render_compact({"caliber": "navigation", "items": [{"id": 30, "name": "物业", "company_name": "物业"}], "total": 1}, tool_name="list_books")
    out = json.loads(render_compact({
        "caliber": "batch_query",
        "total": 2,
        "succeeded": 1,
        "failed": 1,
        "results": [
            {"id": "q1", "tool": "list_books", "ok": True, "summary": sub_text},
            {"id": "q2", "tool": "ledger_balance", "ok": False, "error_code": "bad_request", "error_message": "bad"},
        ],
    }, tool_name="batch_query"))
    assert out["tool"] == "batch_query"
    assert isinstance(out["results"][0]["data"], dict)
    assert out["results"][0]["data"]["tool"] == "list_books"
    assert out["results"][1]["error"]["code"] == "bad_request"


def test_apply_compact_response_omit_structured_consistency():
    payload = {"caliber": "navigation", "items": [{"id": 1, "name": "A", "company_name": "A"}], "total": 1}
    raw = CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))],
        structured_content=payload,
        is_error=False,
    )
    omitted = apply_compact_response(raw, omit_structured=True, tool_name="list_books")
    assert omitted.structured_content is None
    assert json.loads(omitted.content[0].text)["tool"] == "list_books"

    kept = apply_compact_response(raw, omit_structured=False, tool_name="list_books")
    assert kept.structured_content == payload
    assert json.loads(kept.content[0].text)["tool"] == "list_books"


def test_real_tools_sign_unification_and_summary_e2e(db, book, subjects, make_voucher, admin_user):
    """实测真实工具链：三接口贷方余额均统一借正贷负、prefix 模式自动汇总 summary、search_vouchers 自带 summary。"""
    from tests.mcp_helpers import call_tool, make_principal

    principal = make_principal(user_id=admin_user.id, username=admin_user.username)
    make_voucher("2026-03-08", dr=[("1002", "17000.00", "房屋押金/卓文旭")],
                 cr=[("2202", "17000.00", "房屋押金/卓文旭")], posted=True)
    make_voucher("2026-03-09", dr=[("2202", "17000.00", "退租退押金/卓文旭")],
                 cr=[("1002", "17000.00", "退租退押金/卓文旭")], posted=True)
    make_voucher("2026-03-10", dr=[("1002", "20000.00", "房屋押金/马国龙")],
                 cr=[("2202", "20000.00", "房屋押金/马国龙")], posted=True)
    make_voucher("2026-03-11", dr=[("560207", "3500.50", "3月房租")],
                 cr=[("1002", "3500.50", "付3月房租")], posted=True)

    # 1) 三接口同一贷方科目 2202 余额符号完全统一为 -20000（借正贷负）
    line_json = json.loads(render_compact(
        call_tool("query_ledger_detail", principal, book=book.id, subject_code="2202", period="2026-03"),
        tool_name="query_ledger_detail",
    ))
    subj_json = json.loads(render_compact(
        call_tool("find_subjects", principal, book=book.id, exact_code="2202", period="2026-03", include_balance=True),
        tool_name="find_subjects",
    ))
    bal_json = json.loads(render_compact(
        call_tool("ledger_balance", principal, book=book.id, code_prefix="2202", period="2026-03"),
        tool_name="ledger_balance",
    ))
    assert line_json["summary"]["closing"] == "-20000.00"
    assert line_json["summary"]["closing_abs"] == "20000.00"
    assert line_json["summary"]["side"] == "贷"
    assert subj_json["rows"][0]["bal"] == "-20000.00"
    assert subj_json["rows"][0]["side"] == "贷"
    bal_2202 = next(r for r in bal_json["rows"] if r["sc"] == "2202")
    assert bal_2202["bal"] == "-20000.00"
    assert bal_2202["side"] == "贷"
    assert bal_json["summary"]["closing"] == "-20000.00"
    assert bal_json["summary"]["closing_abs"] == "20000.00"
    assert bal_json["summary"]["side"] == "贷"

    # 2) query_ledger_detail prefix 模式自动给 top-level summary
    prefix_json = json.loads(render_compact(
        call_tool("query_ledger_detail", principal, book=book.id, code_prefix="5602", period="2026-03"),
        tool_name="query_ledger_detail",
    ))
    assert prefix_json["caliber"] == "多科目明细·不含结转"
    assert prefix_json["summary"]["debit"] == "3500.50"
    assert prefix_json["summary"]["net"] == "3500.50"
    assert prefix_json["summary"]["side"] == "借"

    # 3) search_vouchers 自带全量命中 summary（借贷方合计）
    sv_raw = call_tool("search_vouchers", principal, book=book.id, year=2026, keyword="马国龙")
    assert sv_raw["summary"]["vouchers"] == 1
    assert sv_raw["summary"]["debit"] == "20000.00"
    sv_json = json.loads(render_compact(sv_raw, tool_name="search_vouchers", call_args={"book": book.id, "year": 2026, "keyword": "马国龙"}))
    assert sv_json["summary"] == {
        "vouchers": 1, "entries": 2,
        "debit": "20000.00", "credit": "20000.00", "net": "0.00",
    }
    assert sv_json["next"][0]["tool"] == "search_vouchers"
    assert sv_json["next"][0]["arguments"]["include_entries"] is True
    assert sv_json["next"][0]["arguments"]["entries_filter"] == "match_only"


def test_compact_e2e_via_http_mcp_and_default_page_size(client, auth, db, book, subjects, make_voucher, admin_user, monkeypatch):
    """HTTP MCP 端到端校验：默认生产配置输出紧凑 JSON、省略 structuredContent、默认分层 20 条、账套名自动补齐、乐观锁无损。"""
    import anyio
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from app.main import app
    from tests.test_mcp_auth import issue

    assert Settings.model_fields["mcp_response_format"].default == "compact"
    assert Settings.model_fields["mcp_compact_omit_structured"].default is True

    monkeypatch.setattr(settings, "mcp_response_format", "compact")
    monkeypatch.setattr(settings, "mcp_compact_omit_structured", True)

    # 构造 25 笔凭证验证默认分层返回 20 条 + next 翻页（按日期递增满足凭证时序约束）
    for i in range(25):
        make_voucher(f"2026-03-{i + 1:02d}",
                     dr=[("560207", "100.00", f"测试费用#{i + 1}")],
                     cr=[("1002", "100.00", f"付测试费用#{i + 1}")], posted=True)

    token = issue(client, auth, admin_user.id, name="compact-v3-e2e")
    memo = '铺位 712=7层\n水费 | 电费"按表"'

    async def _run():
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://testserver",
            headers={"Authorization": f"Bearer {token}"},
        ) as http_client:
            async with streamable_http_client("http://testserver/api/mcp", http_client=http_client) as (r, w):
                async with ClientSession(r, w) as session:
                    await session.initialize()
                    res_sv = await session.call_tool("search_vouchers", {"book": book.id, "year": 2026})
                    res_bad = await session.call_tool("ledger_balance", {"book": book.id, "period": "bad"})
                    res_upd1 = await session.call_tool("update_book_notes", {"book": book.id, "accounting_notes": memo})
                    res_upd2 = await session.call_tool("update_book_notes", {
                        "book": book.id,
                        "accounting_notes": memo + "\n追加",
                        "expected_previous": memo,
                    })
                    return res_sv, res_bad, res_upd1, res_upd2

    res_sv, res_bad, res_upd1, res_upd2 = anyio.run(_run)

    # 1) 纯 LLM 模式下 omit_structured=True 生效，默认分层返回 20 条 + 全量 summary + next 翻页
    assert res_sv.is_error is False
    assert res_sv.structured_content is None
    sv_data = json.loads(res_sv.content[0].text)
    assert sv_data["tool"] == "search_vouchers"
    assert sv_data["book"] == {"id": book.id, "name": book.name}
    assert sv_data["total"] == 25
    assert sv_data["returned"] == 20
    assert sv_data["truncated"] is True
    assert sv_data["summary"]["vouchers"] == 25
    assert sv_data["summary"]["debit"] == "2500.00"
    assert sv_data["next"][0]["tool"] == "search_vouchers"
    assert sv_data["next"][0]["arguments"]["page"] == 2

    # 2) 错误返回合法 JSON + 合法值域 + 示例，无 Python 栈帧泄露
    assert res_bad.is_error is True
    bad_data = json.loads(res_bad.content[0].text)
    assert bad_data["tool"] == "ledger_balance"
    assert bad_data["error"]["code"] == "bad_request"
    assert "YYYY-MM" in bad_data["error"]["valid"]
    assert bad_data["error"]["example"]["period"] == "2026-11"

    # 3) accounting_notes 含换行/竖线/引号/等号，乐观锁二次更新原样成功
    assert res_upd1.is_error is False
    u1 = json.loads(res_upd1.content[0].text)
    assert u1["accounting_notes"] == memo
    assert res_upd2.is_error is False
    u2 = json.loads(res_upd2.content[0].text)
    assert u2["previous_notes"] == memo
    assert u2["accounting_notes"] == memo + "\n追加"


def test_per_row_redundancy_trimming_rules():
    """回归：行级常量提升（row_defaults）、search_vouchers 列表省 ver、且业务度量/布尔值恒显式给 0/false。"""
    # 1) ledger_balance：全行同 cat/dr 提升到 row_defaults；数值/布尔列恒显式给 0/false，避免缺键歧义
    lb = json.loads(render_compact({
        "caliber": "ledger", "book_id": 30, "period": "2026-11", "total": 2,
        "rows": [
            {"subject_id": 1, "code": "220201", "name": "A", "path": "押金 › A",
             "category": "LIABILITY", "category_name": "负债", "direction": "CREDIT",
             "opening_side": "贷", "opening": "1000.00", "period_debit": "0.00", "period_credit": "0.00",
             "ytd_debit": "0.00", "ytd_credit": "0.00", "closing": "1000.00", "side": "贷"},
            {"subject_id": 2, "code": "220202", "name": "B", "path": "押金 › B",
             "category": "LIABILITY", "category_name": "负债", "direction": "CREDIT",
             "opening_side": "贷", "opening": "2000.00", "period_debit": "500.00", "period_credit": "0.00",
             "ytd_debit": "500.00", "ytd_credit": "0.00", "closing": "1500.00", "side": "贷"},
        ],
    }, tool_name="ledger_balance"))
    assert lb["row_defaults"] == {"cat": "负债", "dr": "C"}
    assert "cat" not in lb["rows"][0] and "dr" not in lb["rows"][0]
    assert lb["rows"][0]["open"] == "-1000.00" and lb["rows"][0]["p_dr"] == "0.00" and lb["rows"][0]["p_cr"] == "0.00"
    assert lb["rows"][0]["ytd_dr"] == "0.00" and lb["rows"][0]["ytd_cr"] == "0.00" and lb["rows"][0]["bal"] == "-1000.00"
    assert lb["rows"][0]["leaf"] is True and lb["rows"][0]["cf"] is False
    assert lb["rows"][1]["open"] == "-2000.00" and lb["rows"][1]["p_dr"] == "500.00" and lb["rows"][1]["p_cr"] == "0.00"
    assert lb["rows"][1]["bal"] == "-1500.00"

    # 2) search_vouchers：无分录列表省 ver 且借贷相等合并为 amt；cf 恒显式给 bool
    sv_list = json.loads(render_compact({
        "caliber": "voucher", "book_id": 30, "year": 2026, "total": 1, "matched_entries": 2,
        "items": [{"voucher_id": 1, "voucher_no": "记0001", "voucher_date": "2026-08-01",
                   "period_code": "2026-08", "status": "POSTED", "source": "IMPORT",
                   "entry_count": 2, "total_debit": "500.00", "total_credit": "500.00",
                   "version": "2026-11-06T04:38:01+00:00", "entries": []}],
    }, tool_name="search_vouchers"))
    assert sv_list["rows"][0]["amt"] == "500.00" and sv_list["rows"][0]["cf"] is False
    assert "ver" not in sv_list["rows"][0] and "debit" not in sv_list["rows"][0]

    # 3) income_expense_trend：has_vouchers 与 subjects_included 金额恒显式给 true/false 与 0
    tr = json.loads(render_compact({
        "caliber": "report", "book_id": 30, "year": 2026,
        "totals": {"income": "1000.00", "expense": "200.00", "net": "800.00",
                   "subjects_included": [{"code": "5001", "name": "收入", "category": "PROFIT", "income": "1000.00", "expense": "0.00", "subject_count": 3}]},
        "series": [
            {"period": "2026-01", "income": "1000.00", "expense": "200.00", "net": "800.00", "has_vouchers": True},
            {"period": "2026-12", "income": "0.00", "expense": "0.00", "net": "0.00", "has_vouchers": False},
        ],
    }, tool_name="income_expense_trend"))
    assert tr["rows"][0]["has_vouchers"] is True
    assert tr["rows"][1]["has_vouchers"] is False
    assert tr["subjects_included"][0]["income"] == "1000.00"
    assert tr["subjects_included"][0]["expense"] == "0.00"


def test_review_opt1_and_opt4_global_search_structured_subjects_and_unified_naming():
    """优化 1 + 优化 4：global_search.vouchers[].subjects 结构化、日期改 date_from/date_to、账套统一 book.{id,name}。"""
    payload = {
        "caliber": "global_search",
        "query": "黄文力",
        "tokens": ["黄文力"],
        "searched_book_count": 16,
        "book_hits": [
            {"book_id": 30, "book_name": "物业", "year": 2026, "vouchers": 10,
             "earliest_date": "2026-01-10", "latest_date": "2026-08-17"},
        ],
        "touched_subjects": [
            {"book_id": 30, "book_name": "物业", "year": 2026, "subject_id": 36145,
             "code": "220205010004", "name": "商铺216-21、22",
             "path": "应付账款押金 › 紫欣研发楼 › 1层 › 商铺216-21、22",
             "category_name": "负债", "hit_entries": 10, "hit_vouchers": 8, "sampled": True, "sample_vouchers": 50},
        ],
        "books": [
            {"book_id": 30, "book_name": "物业", "company_name": "物业有限公司", "start_year": 2022},
        ],
        "subjects": [
            {"book_id": 30, "book_name": "物业", "year": 2026, "subject_id": 36145,
             "code": "220205010004", "name": "商铺216-21、22",
             "path": "应付账款押金 › 紫欣研发楼 › 1层 › 商铺216-21、22",
             "category_name": "负债", "direction": "CREDIT", "is_leaf": True},
        ],
        "subject_total": 1,
        "vouchers": [
            {
                "book_id": 30, "book_name": "物业", "year": 2026, "period_code": "2026-08",
                "voucher_id": 16219, "voucher_no": "记0031", "voucher_date": "2026-08-17",
                "summary_preview": "退租/黄文力", "total_debit": "6228.00",
                "matched_debit": "0.00", "matched_credit": "6228.00", "entry_count": 4,
                "matched_subjects": [
                    "220205010004 应付账款押金 › 紫欣研发楼 › 1层 › 商铺216-21、22",
                    "100202 银行存款 › 建行永和支行-洪琼华",
                ],
            },
        ],
        "voucher_total": 1,
        "fund_sources": [
            {"source_id": "account:30:10", "kind": "ACCOUNT", "name": "建行", "book_id": 30, "book_name": "物业", "subject_code": "100202"},
            {"source_id": "shared_card:1", "kind": "SHARED_CARD", "name": "公卡", "book_id": None, "book_name": ""},
        ],
        "bank_hits": [
            {"source_id": "account:30:10", "book_id": 30, "book_name": "物业", "tx_date": "2026-08-17",
             "direction": "OUT", "amount": "6228.00", "counterparty_name": "黄文力", "summary": "退押金", "status": "POSTED"},
        ],
        "bank_total": 1,
        "invoices": [
            {"invoice_id": 9, "book_id": 30, "book_name": "物业", "invoice_no": "INV1",
             "issue_date": "2026-08-17", "invoice_type": "OUTPUT", "status": "COMMITTED",
             "counterparty": "黄文力", "total_incl_tax": "100.00", "voucher_id": None},
        ],
        "invoice_total": 1,
        "notes": [
            "命中凭证共 200 张，touched_subjects 仅基于最新 50 张命中凭证采样统计（非全量精确计数，更早年份出现的科目可能未计入；每项标有 sampled=true）；如需精确全量分布，请加 year / 日期范围或更窄关键词收敛。",
        ],
    }
    data = json.loads(render_compact(payload, tool_name="global_search"))
    # 1) book_hits 用 book.{id,name} + date_from/date_to（不再用 book_id / from / to）
    bh = data["book_hits"][0]
    assert bh["book"] == {"id": 30, "name": "物业"}
    assert bh["date_from"] == "2026-01-10" and bh["date_to"] == "2026-08-17"
    assert "book_id" not in bh and "from" not in bh and "to" not in bh

    # 2) vouchers[].subjects 结构化为 [{sc, sn}]，hit_dr/hit_cr 恒显式（0 给 0）；未在 touched_subjects 出现过的多级路径进 subject_paths
    v0 = data["vouchers"][0]
    assert v0["book"] == {"id": 30, "name": "物业"}
    assert v0["hit_dr"] == "0.00" and v0["hit_cr"] == "6228.00"
    assert v0["subjects"] == [
        {"sc": "220205010004", "sn": "商铺216-21、22"},
        {"sc": "100202", "sn": "建行永和支行-洪琼华"},
    ]
    assert data["subject_paths"] == {"100202": "银行存款 › 建行永和支行-洪琼华"}
    assert "220205010004" not in data["subject_paths"]  # 已在 touched_subjects 输出，不重复

    # 3) 其余维度全统一为 book.{id,name}（无 book_id 时省略 book）；未入账发票省略 vid 而非 null
    assert data["books"][0]["id"] == 30 and data["books"][0]["name"] == "物业"
    assert data["touched_subjects"][0]["book"] == {"id": 30, "name": "物业"}
    assert data["subjects"][0]["book"] == {"id": 30, "name": "物业"}
    assert data["fund_sources"][0]["book"] == {"id": 30, "name": "物业"}
    assert "book" not in data["fund_sources"][1]
    assert data["bank_hits"][0]["book"] == {"id": 30, "name": "物业"}
    assert data["invoices"][0]["book"] == {"id": 30, "name": "物业"}
    assert "vid" not in data["invoices"][0]
    assert "sampled=true" in data["notes"] and "sample_vouchers" not in data["notes"]


def test_review_opt2_path_dedup_cp_and_search_vouchers_cp_totals():
    """优化 2：query_ledger_detail.rows[].cp 首现给 sc+sn 后续仅给 sc + 顶层 subject_paths；search_vouchers entries & cp_totals 去重路径。"""
    # 1) query_ledger_detail 多行重复对侧科目收敛
    qld = _sample_account_ledger_payload()
    qld["rows"].append({
        "voucher_id": 16220, "book_id": 30, "book_name": "物业",
        "period": "2026-09", "voucher_date": "2026-09-01", "voucher_no": "记0032",
        "subject_code": "2202050104", "subject_name": "商铺216-21、22",
        "summary": "补收押金/黄文力", "direction": "CREDIT", "amount": "1000.00",
        "book_balance": "-14020.00", "reconciled": False,
        "counterparty_cash": True,
        "counterparty_subjects": ["100202 银行存款 › 建行永和支行-洪琼华"],
        "counterparty_cash_ambiguous": False,
    })
    d_qld = json.loads(render_compact(qld, tool_name="query_ledger_detail"))
    assert d_qld["rows"][0]["cp"] == [{"sc": "100202", "sn": "建行永和支行-洪琼华"}]
    assert d_qld["rows"][2]["cp"] == [{"sc": "100202"}]  # 后续行仅给 sc，零路径与名称冗余
    assert d_qld["subject_paths"]["100202"] == "银行存款 › 建行永和支行-洪琼华"

    # 2) search_vouchers entries + cp_totals 统一去重至顶层 subject_paths
    sv = json.loads(render_compact({
        "caliber": "voucher", "book_id": 30, "year": 2026,
        "actual_range": "2026-08-01 ~ 2026-08-31",
        "total": 1, "matched_entries": 2,
        "items": [{
            "voucher_id": 1, "voucher_no": "记0001", "voucher_date": "2026-08-01",
            "period_code": "2026-08", "status": "POSTED", "source": "MANUAL",
            "entry_count": 3, "total_debit": "1000.00", "total_credit": "1000.00",
            "entries_complete": True,
            "entries": [
                {"subject_id": 10, "subject_code": "220302", "subject_name": "169",
                 "subject_path": "预收账款 › 星悦荟 › 1层 › 169", "direction": "DEBIT",
                 "amount": "500.00", "summary": "管理费A", "counterparty_cash": True},
                {"subject_id": 10, "subject_code": "220302", "subject_name": "169",
                 "subject_path": "预收账款 › 星悦荟 › 1层 › 169", "direction": "DEBIT",
                 "amount": "500.00", "summary": "管理费B", "counterparty_cash": True},
            ],
            "counterparty_totals": [
                {"subject_id": 20, "subject_code": "100202",
                 "subject_path": "银行存款 › 建行永和支行-洪琼华",
                 "direction": "CREDIT", "amount": "1000.00", "entries": 1, "is_cash": True},
            ],
        }],
        "notes": [
            "counterparty_totals 是本次输出分录在同一张凭证内按反方向科目汇总的金额，不是与某条命中分录一一核销，也不是付款证明；完整性看 items[].entries_complete。",
        ],
    }, tool_name="search_vouchers"))
    assert sv["period"] == {"date_from": "2026-08-01", "date_to": "2026-08-31", "year": 2026}
    assert sv["subject_paths"] == {
        "220302": "预收账款 › 星悦荟 › 1层 › 169",
        "100202": "银行存款 › 建行永和支行-洪琼华",
    }
    for e in sv["rows"][0]["entries"]:
        assert "sp" not in e and e["sc"] == "220302" and e["sn"] == "169"
    cp0 = sv["rows"][0]["cp_totals"][0]
    assert cp0["sc"] == "100202" and cp0["sn"] == "建行永和支行-洪琼华" and "sp" not in cp0
    assert "rows[].cp_totals" in sv["notes"] and "rows[].entries_complete" in sv["notes"]
    assert "counterparty_totals" not in sv["notes"] and "items[]" not in sv["notes"]


def test_review_opt3_notes_alignment_across_tools():
    """优化 3 + 举一反三：list_books 及各工具 notes 提及的字段名与实际紧凑 JSON 键 100% 对齐。"""
    lb = json.loads(render_compact({
        "caliber": "navigation",
        "items": [{
            "id": 7, "name": "泉州星悦荟商业管理有限公司", "company_name": "泉州星悦荟商业管理有限公司",
            "start_year": 2021, "latest_year": 2026, "current_year": 2026,
            "current_year_progress": {"year": 2026, "closed": 9, "total": 12, "vouchers": 661},
        }],
        "total": 16,
        "notes": [
            "共 16 本账（超过 8 本），已自动折叠历史逐年明细仅保留 current_year_progress；看单本账完整年度与期间请调 get_book_overview。",
        ],
    }, tool_name="list_books"))
    assert "current_year_progress" not in lb["notes"]
    assert "cur_year/closed/vouchers" in lb["notes"]
    assert lb["rows"][0]["cur_year"] == 2026 and lb["rows"][0]["closed"] == "9/12" and lb["rows"][0]["vouchers"] == 661

    bal = json.loads(render_compact({
        "caliber": "ledger", "book_id": 30, "period": "2026-11", "rows": [], "total": 0,
        "notes": [
            "已剔除结转：这些行不含结转，期末是结转前余额；check 合计仍是账簿口径（含结转），与行之和不再相等。",
            "本次是含结转的账簿口径：有 3 个损益科目的期末余额已被冲平（收入科目的 closing 常是 0.00）。看当月数用 period_debit / period_credit，看本年累计用 ytd_debit / ytd_credit；要剔除结转请传 exclude_carry_forward=true。",
        ],
    }, tool_name="ledger_balance"))
    assert "trial_balance 合计" in bal["notes"] and "check 合计" not in bal["notes"]
    assert "rows[].bal 常是 0" in bal["notes"] and "p_dr / p_cr" in bal["notes"] and "ytd_dr / ytd_cr" in bal["notes"]
    assert "period_debit" not in bal["notes"] and "closing" not in bal["notes"]

    tr = json.loads(render_compact({
        "caliber": "report", "book_id": 30, "year": 2026, "series": [],
        "totals": {"income": "0.00", "expense": "0.00", "net": "0.00"},
        "notes": ["要按科目拆收入构成，读 totals.subjects_included。"],
    }, tool_name="income_expense_trend"))
    assert "读 subjects_included" in tr["notes"] and "totals.subjects_included" not in tr["notes"]


def test_systemic_fixes_report_fundline_sharedcard_read_artifact():
    """举一反三修复回归：get_fund_line/get_shared_card_links/render_report/read_artifact/fund_sources 全链路校验。"""
    # 1) get_fund_line 各种 caliber 均能正确路由至 _render_fund_line，保留 subject / book_issues / statements(date_from/date_to)
    fl = json.loads(render_compact({
        "caliber": "bank_statement_line",
        "source_id": "account:30:10",
        "kind": "ACCOUNT",
        "name": "建行账户",
        "side": "both",
        "from_date": "2026-01-01",
        "to_date": "2026-03-31",
        "bank_available": True,
        "subject": {"id": 10, "code": "100202", "name": "建行", "path": "银行存款 › 建行", "direction": "DEBIT", "is_leaf": True},
        "summary": {
            "transaction_count": 1, "income_total": "500.00", "expense_total": "0.00",
            "net_change": "500.00", "closing_balance": "500.00", "chain_status": "OK",
            "statements": [{"statement_id": 1, "filename": "s.csv", "from_date": "2026-01-01", "to_date": "2026-03-31", "transaction_count": 1}],
        },
        "rows": [{"id": "1", "tx_date": "2026-01-05", "direction": "IN", "amount": "500.00", "balance": "500.00", "status": "OPEN", "matched_voucher_id": None}],
        "book_rows": [{"id": 99, "voucher_id": 100, "voucher_no": "记0001", "voucher_date": "2026-01-05", "period": "2026-01",
                       "subject_code": "100202", "subject_name": "建行", "summary": "收款", "direction": "DEBIT", "amount": "500.00", "book_balance": "500.00"}],
        "book_issues": [{"kind": "GAP", "message": "断点"}],
        "total": 1,
    }, tool_name="get_fund_line"))
    assert fl["tool"] == "get_fund_line"
    assert fl["period"] == {"date_from": "2026-01-01", "date_to": "2026-03-31"}
    assert fl["subject"]["sc"] == "100202" and fl["subject"]["sp"] == "银行存款 › 建行"
    assert fl["summary"]["statements"][0]["date_from"] == "2026-01-01"
    assert fl["rows"][0]["dt"] == "2026-01-05" and fl["rows"][0]["amt"] == "500.00" and "vid" not in fl["rows"][0]
    assert fl["summary"]["issues"] == 0
    assert fl["book_rows"][0]["eid"] == 99 and fl["book_rows"][0]["dr"] == "D"
    assert fl["book_issues"] == [{"kind": "GAP", "message": "断点"}]

    # 2) render_report：dict period / string quality / errors / uncovered_subjects / 剥离默认行属性 / cross-book
    rr = json.loads(render_compact({
        "caliber": "report",
        "book_id": 30,
        "book_name": "物业",
        "template": {"id": 1, "code": "INCOME_SHEET", "name": "利润表", "type": "INCOME_SHEET"},
        "period": {"id": 11, "code": "2026-11", "year": 2026, "month": 11, "locked": True},
        "quality": "DEGRADED",
        "checks": {"profit_vs_trend_ok": False, "profit_vs_trend_difference": "-947.18", "missing_subject_codes": []},
        "columns": [{"col_no": 1, "label": "本月数", "kind": "PERIOD_AMOUNT", "hidden": False}],
        "rows": [{"row_no": 1, "label": "营业收入", "right_label": "", "indent": 0, "bold": False, "hidden": False,
                  "cells": [{"col_no": 1, "value": "1000.00"}]}],
        "uncovered_subjects": [{"code": "500102", "name": "台购收入", "category": "PROFIT", "ytd_amount": "947.18", "net_effect": "947.18", "children": 0}],
        "errors": ["行3公式除零"],
        "books": [{"book_id": 31, "book_name": "租金", "status": "OK",
                   "period": {"id": 22, "code": "2026-11", "year": 2026, "month": 11, "locked": False},
                   "quality": "OK", "rows": []}],
    }, tool_name="render_report"))
    assert rr["tool"] == "render_report"
    assert rr["period"] == {"current": "2026-11", "locked": True}
    assert rr["summary"]["quality"] == "DEGRADED"
    assert rr["summary"]["errors"] == 1 and rr["summary"]["uncovered"] == 1
    assert "hidden" not in rr["columns"][0]
    assert "indent" not in rr["rows"][0] and "bold" not in rr["rows"][0] and "hidden" not in rr["rows"][0]
    assert rr["uncovered_subjects"][0]["sc"] == "500102" and rr["uncovered_subjects"][0]["net_effect"] == "947.18"
    assert rr["errors"] == ["行3公式除零"]
    assert rr["books"][0]["book"] == {"id": 31, "name": "租金"} and rr["books"][0]["period"] == "2026-11"

    # 3) get_shared_card_links 专属紧凑渲染 + 统一 book.{id,name}
    scl = json.loads(render_compact({
        "caliber": "shared_card_voucher_links",
        "card": {"id": 1, "name": "公卡", "bank_name": "建行", "account_no": "8888"},
        "members": [{"book_id": 30, "book_name": "物业", "subject_code": "100202", "subject_name": "建行"}],
        "counts": {"links": 1, "bank_rows": 1, "vouchers": 1},
        "links": [{
            "id": 5, "direction": "IN", "amount": "500.00", "voucher_amount": "500.00", "difference": "0.00",
            "books": [{"book_id": 30, "book_name": "物业", "amount": "500.00"}],
            "bank": [{"id": "tx-1", "tx_date": "2026-01-05", "direction": "IN", "amount": "500.00", "counterparty": "张三"}],
            "vouchers": [{"entry_id": 11, "book_id": 30, "book_name": "物业", "voucher_id": 22, "voucher_no": "记0001",
                          "voucher_date": "2026-01-05", "period": "2026-01", "subject_code": "100202", "direction": "DEBIT", "amount": "500.00"}],
        }],
        "total": 1,
    }, tool_name="get_shared_card_links"))
    assert scl["tool"] == "get_shared_card_links"
    assert scl["members"][0] == {"book": {"id": 30, "name": "物业"}, "sc": "100202", "sn": "建行"}
    assert scl["rows"][0]["vouchers"][0]["book"] == {"id": 30, "name": "物业"}
    assert scl["rows"][0]["vouchers"][0]["dr"] == "D" and scl["rows"][0]["vouchers"][0]["amt"] == "500.00"
    assert scl["rows"][0]["v_amt"] == "500.00" and scl["rows"][0]["diff"] == "0.00"

    # 4) read_artifact total 使用 matched_total，next 使用 arguments
    ra = json.loads(render_compact(
        {"caliber": "artifact_slice", "artifact_id": "a" * 32, "field": "items", "offset": 0,
         "limit": 2, "matched_total": 10, "returned": 2, "has_more": True, "rows": [{"x": 1}, {"x": 2}]},
        tool_name="read_artifact",
        call_args={"artifact_id": "a" * 32, "offset": 0, "limit": 2},
    ))
    assert ra["total"] == 10 and ra["returned"] == 2 and ra["truncated"] is True
    assert ra["next"][0]["arguments"]["offset"] == 2

    # 5) fund_sources 资源计数与紧凑渲染
    fs_res = json.loads(render_compact({
        "caliber": "fund_sources", "book_id": 30, "book_name": "物业",
        "fund_sources": [{"id": "account:30:1", "kind": "ACCOUNT", "name": "建行", "subject_code": "100202", "has_statement": True, "statement_count": 3}],
        "fund_coverage": {"total": 1, "ordinary_accounts": 1, "shared_cards": 0, "with_statement": 1, "without_statement": 0},
    }, tool_name="fund_sources"))
    assert fs_res["caliber"] == "资金源清单"
    assert fs_res["total"] == 1 and fs_res["returned"] == 1 and fs_res["rows"][0]["sc"] == "100202"


def test_batch_query_ergonomics_args_alias_prefix_strip_and_default_page_size(db, book, subjects, make_voucher, admin_user, monkeypatch):
    """举一反三：batch_query 兼容 args 别名、客户端工具名前缀自动剥离（仍严拦写工具）、默认 page_size=20 一致。"""
    from tests.mcp_helpers import call_tool, make_principal

    monkeypatch.setattr(settings, "mcp_response_format", "compact")
    for i in range(23):
        make_voucher(
            f"2026-03-{i + 1:02d}",
            dr=[("560207", "10.00", f"批量测试#{i + 1}")],
            cr=[("1002", "10.00", f"付批量测试#{i + 1}")],
            posted=True,
        )
    p = make_principal(user_id=admin_user.id, username=admin_user.username)
    raw = call_tool(
        "batch_query", p,
        calls=[
            {"id": "prefixed_ok", "tool": "mcp__Finance__list_books", "args": {}},
            {"id": "default_ps", "tool": "search_vouchers", "arguments": {"book": book.id, "year": 2026}},
            {"id": "prefixed_write", "tool": "mcp__Finance__propose_voucher_changes", "arguments": {}},
        ],
    )
    out = json.loads(render_compact(raw, tool_name="batch_query"))
    assert out["summary"] == {"total": 3, "succeeded": 2, "failed": 1}
    assert "notes" not in out  # 冗余计数样板已剔除
    r_ok, r_ps, r_wr = out["results"]
    assert r_ok["ok"] is True and r_ok["tool"] == "list_books" and r_ok["data"]["tool"] == "list_books"
    assert r_ps["ok"] is True and r_ps["data"]["total"] == 23 and r_ps["data"]["returned"] == 20 and r_ps["data"]["truncated"] is True
    assert r_wr["ok"] is False and r_wr["error"]["code"] == "forbidden"


def test_real_audit_polish_period_rows_dedup_report_design_book_and_split_range_error():
    """举一反三深度打磨回归：period_rows 复用 rows 省重复 sid/sn/sp、get_report_design/get_fund_line 自动补顶层 book、超 60 期报错自动拆两段 next。"""
    # 1) ledger_balance(group_by_period=true)：已在 rows 出现的科目在 period_rows 中省略重复 sid/sn/sp 与零发生额
    lb = json.loads(render_compact({
        "caliber": "ledger", "book_id": 7, "book_name": "星悦荟", "period": "2026-02",
        "group_by_period": True, "total": 1,
        "rows": [{
            "subject_id": 100, "code": "222101", "name": "应交增值税", "path": "应交税费 › 应交增值税",
            "category": "LIABILITY", "category_name": "负债", "direction": "CREDIT",
            "opening_side": "贷", "opening": "100.00", "period_debit": "0.00", "period_credit": "50.00",
            "ytd_debit": "0.00", "ytd_credit": "50.00", "closing": "150.00", "side": "贷",
        }],
        "period_rows": [
            {"period_code": "2026-01", "subject_id": 100, "code": "222101", "name": "应交增值税",
             "path": "应交税费 › 应交增值税", "opening": "-100.00", "debit": "0.00", "credit": "0.00",
             "closing": "-100.00", "side": "贷", "entries": 0},
            {"period_code": "2026-02", "subject_id": 100, "code": "222101", "name": "应交增值税",
             "path": "应交税费 › 应交增值税", "opening": "-100.00", "debit": "0.00", "credit": "50.00",
             "closing": "-150.00", "side": "贷", "entries": 1},
        ],
    }, tool_name="ledger_balance"))
    pr0, pr1 = lb["period_rows"]
    assert pr0["sc"] == "222101" and "sid" not in pr0 and "sn" not in pr0 and "sp" not in pr0
    assert pr0["open"] == "-100.00" and pr0["debit"] == "0.00" and pr0["credit"] == "0.00" and pr0["bal"] == "-100.00" and pr0["cnt"] == 0 and pr0["cf"] is False
    assert pr1["open"] == "-100.00" and pr1["debit"] == "0.00" and pr1["credit"] == "50.00" and pr1["bal"] == "-150.00" and pr1["cnt"] == 1 and pr1["cf"] is False

    # 2) get_report_design：template.book_id 提升至顶层 book，剥离空 remark 与默认列/行属性
    rd = json.loads(render_compact({
        "caliber": "report_design",
        "template": {"id": 14, "code": "INCOME_SHEET", "name": "利润表", "type": "INCOME_SHEET", "remark": "", "is_builtin": False, "book_id": 7},
        "rows": [{"row_no": 1, "label": "一、营业收入", "indent": 0, "style": {}}],
        "cols": [{"col_no": 1, "letter": "A", "label": "项目", "kind": "STATIC", "hidden": False}],
        "cells": [],
        "structure_digest": "abc",
        "writable": True,
    }, tool_name="get_report_design"))
    assert rd["book"] == {"id": 7}
    assert "book_id" not in rd["template"] and "remark" not in rd["template"]
    assert "indent" not in rd["rows"][0] and "style" not in rd["rows"][0]
    assert "hidden" not in rd["cols"][0]

    # 3) get_fund_line(ACCOUNT) 自动从 source_id 提升顶层 book
    fl = json.loads(render_compact({
        "caliber": "bank_statement_line", "source_id": "account:30:35393", "kind": "ACCOUNT",
        "name": "光大银行", "side": "bank", "rows": [], "total": 0,
    }, tool_name="get_fund_line"))
    assert fl["book"] == {"id": 30}

    # 4) 超 60 个月上限错误自动生成两段可直接调用的 next[]
    err_split = json.loads(render_compact(
        {
            "caliber": "error",
            "error": {
                "code": "bad_request",
                "message": "from_period='earliest' 覆盖 2021-09 ~ 2026-12（共 64 个月），超过单次上限 60 个月；请分两段查询：先查 2021-09 ~ 2021-12，再查 2022-01 ~ 2026-12",
            },
        },
        tool_name="query_ledger_detail",
        call_args={"book": 7, "subject_code": "100202", "from_period": "earliest"},
    ))
    assert len(err_split["next"]) == 2
    assert err_split["next"][0]["arguments"] == {"book": 7, "subject_code": "100202", "from_period": "2021-09", "period": "2021-12"}
    assert err_split["next"][1]["arguments"] == {"book": 7, "subject_code": "100202", "from_period": "2022-01", "period": "2026-12"}


def _assert_no_null_recursive(obj, path="$"):
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert v is not None, f"发现 null 值：{path}.{k}"
            _assert_no_null_recursive(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            assert item is not None, f"发现数组 null 元素：{path}[{idx}]"
            _assert_no_null_recursive(item, f"{path}[{idx}]")


def test_review_round2_opt1_next_no_period_from_period_conflict(db, book, subjects, make_voucher, admin_user):
    """新发现建议 1 + 举一反三：global_search 生成的 query_ledger_detail next 不并列 period 与 from_period，且不输出默认 scopes。"""
    from tests.mcp_helpers import call_tool, make_principal

    make_voucher(
        "2026-03-10",
        dr=[("1002", "5000.00", "装修押金/黄文力")],
        cr=[("2202", "5000.00", "装修押金/黄文力")],
        posted=True,
    )
    p = make_principal(user_id=admin_user.id, username=admin_user.username)
    raw = call_tool("global_search", p, query="黄文力")
    data = json.loads(render_compact(raw, tool_name="global_search", call_args={"query": "黄文力"}))
    _assert_no_null_recursive(data)

    # 1) query_ledger_detail 动作只带 from_period="earliest"，不再并列 period
    qld_next = [n for n in data.get("next") or [] if n["tool"] == "query_ledger_detail"]
    assert qld_next, data.get("next")
    assert qld_next[0]["arguments"].get("from_period") == "earliest"
    assert "period" not in qld_next[0]["arguments"]

    # 2) 默认全 scopes 搜索的收敛动作不再带冗余的默认 scopes 列表
    gs_next = [n for n in data.get("next") or [] if n["tool"] == "global_search"]
    assert gs_next, data.get("next")
    assert "scopes" not in gs_next[0]["arguments"]

    # 3) 兜底规范：mock payload 若仍并列 from_period="earliest" + period 且 why 未写截止期，自动剥离 period；
    #    但明确写了「截至 YYYY-MM」的历史停用科目或「分段」查询则保留 period
    mock_gs = json.loads(render_compact({
        "caliber": "global_search",
        "query": "黄文力",
        "searched_book_count": 1,
        "actions": [
            {
                "tool": "query_ledger_detail",
                "arguments": {"book": 30, "subject_code": "220201", "period": "2026-12", "from_period": "earliest"},
                "description": "跨年查看 220201 的完整明细账",
            },
            {
                "tool": "query_ledger_detail",
                "arguments": {"book": 30, "subject_code": "220299", "period": "2023-12", "from_period": "earliest"},
                "description": "跨年查看 220299 截至 2023-12（该科目最后存在年度）的完整明细账",
            },
        ],
    }, tool_name="global_search"))
    assert "period" not in mock_gs["next"][0]["arguments"]
    assert mock_gs["next"][1]["arguments"]["period"] == "2023-12"


def test_review_round2_opt2_zero_null_and_empty_string_omission():
    """新发现建议 2 + 举一反三：全站紧凑 JSON 递归零 null，空字符串可选字段同步省略。"""
    # 1) query_ledger_detail 单科目无对侧科目时，顶层省略 subject_paths（绝不返回 null）
    qld = json.loads(render_compact({
        "caliber": "ledger_detail", "mode": "account", "book_id": 30, "book_name": "物业",
        "from_period": "2022-01", "to_period": "2026-11", "period": "2026-11",
        "subject": {"id": 1, "code": "220201", "name": "押金", "path": "押金", "direction": "CREDIT", "is_leaf": True},
        "summary": {"opening": "0.00", "debit": "0.00", "credit": "5000.00", "closing": "-5000.00", "closing_abs": "5000.00", "side": "贷", "entry_count": 1},
        "rows": [{"voucher_id": 1, "voucher_no": "记0001", "voucher_date": "2026-01-05", "period": "2026-01",
                  "subject_code": "220201", "subject_name": "押金", "summary": "收押金", "direction": "CREDIT",
                  "amount": "5000.00", "book_balance": "-5000.00", "reconciled": False}],
        "total": 1,
    }, tool_name="query_ledger_detail"))
    assert "subject_paths" not in qld
    _assert_no_null_recursive(qld)

    # 2) get_book_overview / get_fund_line / get_change_proposal 均递归零 null，且空 review_url 省略
    ov = json.loads(render_compact({
        "caliber": "book_overview",
        "book": {"id": 30, "name": "物业"},
        "years": [{"year": 2025, "closed": 12, "total": 12, "vouchers": 100, "year_fully_closed": True},
                  {"year": 2026, "closed": 10, "total": 12, "vouchers": 80, "year_fully_closed": False}],
        "templates": [{"id": 1, "code": "BS", "name": "资产负债表", "type": "BALANCE_SHEET", "builtin": True},
                      {"id": 2, "code": "CUSTOM", "name": "自定表", "type": "INCOME_SHEET", "builtin": False}],
        "periods": [{"code": "2026-11", "locked": False, "vouchers": 10, "carry_forward_vouchers": 0, "pending_invoices": 0, "unmatched_transactions": 2}],
        "fund_sources": [
            {"id": "account:30:1", "kind": "ACCOUNT", "name": "建行", "subject_code": "100202", "has_statement": False, "statement_count": 0},
            {"id": "shared_card:1", "kind": "SHARED_CARD", "name": "公卡", "has_statement": None, "member_book_count": 2},
        ],
    }, tool_name="get_book_overview"))
    _assert_no_null_recursive(ov)
    assert ov["fund_sources"][0]["has_statement"] is False and ov["fund_sources"][0]["stmts"] == 0
    assert "has_statement" not in ov["fund_sources"][1]
    assert ov["periods"][0]["cf_vouchers"] == 0 and ov["periods"][0]["pending_inv"] == 0 and ov["periods"][0]["unmatched_tx"] == 2
    assert "cf" not in ov["periods"][0]  # 与布尔型 cf 彻底区隔，消除同名异型
    assert ov["years"][0]["fully_closed"] is True and ov["years"][1]["fully_closed"] is False
    assert ov["templates"][0]["builtin"] is True and ov["templates"][1]["builtin"] is False

    prop_list = json.loads(render_compact({
        "caliber": "proposal",
        "items": [
            {"id": 1, "book_id": 30, "book_name": "物业", "status": "EXPIRED", "review_url": "", "reason": None},
            {"id": 2, "book_id": 30, "book_name": "物业", "status": "PENDING", "review_url": "https://example/r/2"},
        ],
    }, tool_name="get_change_proposal"))
    _assert_no_null_recursive(prop_list)
    assert "review_url" not in prop_list["rows"][0]
    assert prop_list["rows"][1]["review_url"] == "https://example/r/2"


def test_review_round2_opt3_explicit_zero_false_and_notes_alignment():
    """新发现建议 3 + 举一反三：全站业务度量/布尔恒显式给 0/false；修复 get_fund_line 与 ledger_balance notes 错位。"""
    # 1) search_vouchers：entries[].cash / ambig / entries_complete / cp_totals[].cash / rows[].cf 恒显式
    sv = json.loads(render_compact({
        "caliber": "voucher", "book_id": 30, "year": 2026, "total": 1, "matched_entries": 2,
        "items": [{
            "voucher_id": 1, "voucher_no": "记0001", "voucher_date": "2026-08-01",
            "period_code": "2026-08", "status": "POSTED", "is_carry_forward": False,
            "entry_count": 2, "total_debit": "500.00", "total_credit": "500.00",
            "entries_complete": True,
            "entries": [
                {"subject_id": 1, "subject_code": "100202", "subject_name": "建行", "direction": "DEBIT",
                 "amount": "500.00", "summary": "收款", "counterparty_cash": False, "counterparty_cash_ambiguous": False},
                {"subject_id": 2, "subject_code": "220302", "subject_name": "预收", "direction": "CREDIT",
                 "amount": "500.00", "summary": "收款", "counterparty_cash": True, "counterparty_cash_ambiguous": False},
            ],
            "counterparty_totals": [
                {"subject_id": 2, "subject_code": "220302", "subject_path": "预收账款 › 预收",
                 "direction": "CREDIT", "amount": "500.00", "entries": 1, "is_cash": False},
            ],
        }],
    }, tool_name="search_vouchers"))
    _assert_no_null_recursive(sv)
    v0 = sv["rows"][0]
    assert v0["cf"] is False and v0["entries_complete"] is True
    assert v0["entries"][0]["cash"] is False and v0["entries"][0]["ambig"] is False
    assert v0["entries"][1]["cash"] is True and v0["entries"][1]["ambig"] is False
    assert v0["cp_totals"][0]["cash"] is False

    # 2) find_subjects / list_books / query_ledger_detail(prefix) / render_report 恒显式 0/false
    fs = json.loads(render_compact({
        "caliber": "subject", "book_id": 30, "total": 1,
        "items": [{"id": 1, "code": "2202", "name": "应付账款", "level": 1, "category_name": "负债",
                   "direction": "CREDIT", "is_leaf": False, "is_cash": False, "active": True}],
    }, tool_name="find_subjects"))
    assert fs["rows"][0]["leaf"] is False and fs["rows"][0]["cash"] is False and fs["rows"][0]["active"] is True

    lb_list = json.loads(render_compact({
        "caliber": "navigation", "total": 1,
        "items": [{"id": 30, "name": "物业", "current_year": 2026,
                   "current_year_progress": {"closed": 10, "total": 12, "vouchers": 50, "year_fully_closed": False}}],
    }, tool_name="list_books"))
    assert "archived" not in lb_list["rows"][0]
    assert lb_list["rows"][0]["year_closed"] is False

    qld_pre = json.loads(render_compact({
        "caliber": "monthly_detail", "mode": "prefix", "book_id": 30, "period": "2026-11",
        "code_prefix": "2202", "total": 0, "rows": [],
        "subject_totals": [{"subject_id": 1, "subject_code": "220201", "subject_name": "押金",
                            "entries": 1, "debit": "0.00", "credit": "500.00", "is_subtotal": False}],
    }, tool_name="query_ledger_detail"))
    st0 = qld_pre["subject_totals"][0]
    assert st0["debit"] == "0.00" and st0["credit"] == "500.00" and st0["net"] == "-500.00" and st0["sub"] is False

    # 3) get_fund_line notes 不再误写 rows[].dr，正确指向 book_rows[].dr；且 book_rows[].rec 与 rows[].rec 一致
    fl = json.loads(render_compact({
        "caliber": "fund_line_both", "source_id": "account:30:10", "kind": "ACCOUNT",
        "name": "建行", "side": "both", "bank_available": True,
        "rows": [{"id": "1", "tx_date": "2026-01-05", "direction": "IN", "amount": "500.00", "reconciled": False}],
        "book_rows": [{"id": 99, "voucher_id": 100, "voucher_no": "记0001", "voucher_date": "2026-01-05",
                       "period": "2026-01", "subject_code": "100202", "subject_name": "建行",
                       "direction": "DEBIT", "amount": "500.00", "book_balance": "500.00", "reconciled": False}],
        "book_periods": [{"month": "2026-01", "debit": "500.00", "credit": "0.00", "closing": "500.00", "count": 1, "complete": True}],
        "notes": ["账面行的借贷方向是会计方向（借方=收钱 / 贷方=付钱），与银行方向相反。"],
        "total": 1,
    }, tool_name="get_fund_line"))
    _assert_no_null_recursive(fl)
    assert fl["notes"].startswith("账面行的借贷方向是会计方向")
    assert fl["rows"][0]["rec"] is False and fl["book_rows"][0]["rec"] is False
    assert fl["book_periods"][0]["complete"] is True

    # 4) ledger_balance(group_by_period=true) notes 对齐为 period_rows[].cnt，不再泄露 entries/zero_activity
    lb_p = json.loads(render_compact({
        "caliber": "ledger", "book_id": 30, "period": "2026-11", "group_by_period": True, "rows": [], "total": 0,
        "notes": ["用行上的 `entries`（该期该科目的分录条数，0 = 这期没分录）分辨；"],
    }, tool_name="ledger_balance"))
    assert "period_rows[].cnt" in lb_p["notes"]
    assert "`entries`" not in lb_p["notes"] and "zero_activity" not in lb_p["notes"]


def test_global_search_compact_invoice_recorded_and_image_urls():
    """global_search 紧凑渲染：发票恒显式输出 recorded，并无损透出记账状态、凭证信息与 image_urls。"""
    payload = {
        "caliber": "global_search",
        "query": "恒大物业",
        "searched_book_count": 1,
        "invoice_total": 2,
        "notes": [
            "本次跨全账套扫描了 1 本有权限的账套。",
        ],
        "invoices": [
            {
                "invoice_id": 101,
                "book_id": 30,
                "book_name": "物业",
                "invoice_no": "2441700000001111111001",
                "issue_date": "2026-06-04",
                "invoice_type": "INPUT",
                "status": "COMMITTED",
                "recorded": True,
                "recording_status": "已记账",
                "counterparty": "恒大物业",
                "seller_name": "恒大物业",
                "buyer_name": "星悦商业",
                "total_excl_tax": "12190.48",
                "total_tax": "609.52",
                "total_incl_tax": "12800.00",
                "voucher_id": 501,
                "voucher_no": "记0012",
                "voucher_date": "2026-06-15",
                "period_code": "2026-06",
                "item_preview": "房屋租赁费",
                "items": ["房屋租赁费", "物业管理费"],
                "remark": "2#712租金",
                "page_span": 2,
                "image_urls": [
                    "https://cdn.xins.live/api/print/invoices/9/0.0123456789abcdef.webp",
                    "https://cdn.xins.live/api/print/invoices/9/1.0123456789abcdef.webp",
                ],
            },
            {
                "invoice_id": 102,
                "book_id": 30,
                "book_name": "物业",
                "invoice_no": "2441700000001111111002",
                "issue_date": "2026-06-08",
                "invoice_type": "INPUT",
                "status": "READY",
                "recorded": False,
                "recording_status": "未记账（可生成凭证，待确认）",
                "counterparty": "恒大物业",
                "total_incl_tax": "500.00",
                "voucher_id": None,
                "voucher_no": "",
                "voucher_date": "",
                "period_code": "",
                "item_preview": "水电费",
                "items": ["水电费"],
                "image_urls": [],
            },
        ],
    }
    data = json.loads(render_compact(payload, tool_name="global_search"))
    _assert_no_null_recursive(data)
    inv0, inv1 = data["invoices"]
    assert inv0["recorded"] is True
    assert inv0["rec_st"] == "已记账"
    assert inv0["vid"] == 501 and inv0["vn"] == "记0012"
    assert inv0["vdt"] == "2026-06-15" and inv0["pc"] == "2026-06"
    assert inv0["excl_tax"] == "12190.48" and inv0["tax"] == "609.52" and inv0["amt"] == "12800.00"
    assert inv0["items"] == ["房屋租赁费", "物业管理费"]
    assert inv0["image_urls"] == [
        "https://cdn.xins.live/api/print/invoices/9/0.0123456789abcdef.webp",
        "https://cdn.xins.live/api/print/invoices/9/1.0123456789abcdef.webp",
    ]
    assert not any("image_urls" in n for n in data["notes"])
    assert inv1["recorded"] is False
    assert inv1["rec_st"] == "未记账（可生成凭证，待确认）"
    assert "vid" not in inv1 and "vn" not in inv1 and "vdt" not in inv1 and "pc" not in inv1
    assert "items" not in inv1  # 单项目与 item 重复时自动省略
    assert "image_urls" not in inv1  # 空数组按无内容省略


