"""MCP v3 LLM 原生紧凑 JSON 渲染中间件（app/mcp/compact.py）全量回归测试。

覆盖：
* 返回体设计规范全项验收：JSON 数组承载数据、顶层口径自包含（tool/caliber/book/period/
  unit/sign/total/returned/truncated）、预聚合 summary、可执行 next[]、裸 JSON 数字、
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

    # 摘要自带答案（裸数字 + closing + closing_abs + side）
    assert data["summary"] == {
        "opening": 0,
        "debit": 12030,
        "credit": 25050,
        "closing": -13020,
        "closing_abs": 13020,
        "side": "贷",
        "entry_count": 13,
    }
    assert isinstance(data["summary"]["closing"], int)

    # 行数组短键 + 裸数字 + 单字母方向 + 去冗余（与顶层 subject 相同的 sc/sn 省略）
    assert data["subject"]["code"] == "2202050104"
    r0, r1 = data["rows"]
    assert r0["vn"] == "记0030"
    assert r0["dt"] == "2025-11-20"
    assert r0["pc"] == "2025-11"
    assert "sc" not in r0 and "sn" not in r0
    assert r0["dr"] == "C"
    assert r0["amt"] == 5000
    assert r0["bal"] == -8030
    assert r0["cp"] == "100202 银行存款 › 建行永和支行-洪琼华"
    assert "ambig" not in r0
    assert "aggregate_balance" not in r0
    assert r1["dr"] == "D"
    assert r1["amt"] == 3030.5
    assert r1["ambig"] is True
    assert isinstance(r1["cp"], list) and len(r1["cp"]) == 2

    # notes 自然语言字符串，next 可直接执行
    assert "earliest→2022-01" in data["notes"]
    assert isinstance(data["next"], list) and len(data["next"]) >= 1
    assert data["next"][0]["tool"] == "query_ledger_detail"
    assert data["next"][0]["args"]["page"] == 2
    assert data["next"][0]["args"]["subject_code"] == "2202050104"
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
    rendered = render_compact(payload)
    assert "[dict]" not in rendered and "@0" not in rendered
    data = json.loads(rendered)
    # 贷方余额按「借正贷负」统一输出负数；code "1002.10" 保持原字符串
    assert data["sign"] == "借正贷负"
    assert data["rows"][0]["sc"] == "1002.10"
    assert data["rows"][0]["bal"] == -12345678.9
    assert data["rows"][0]["side"] == "贷"
    assert data["rows"][1]["bal"] == 0
    assert data["rows"][1]["side"] == "平"
    assert data["truncated"] is False


def test_accounting_notes_verbatim_roundtrip():
    """回归：accounting_notes / previous_notes 含换行、|、=、引号、空格，原生 JSON 100% 无损。"""
    memo = '铺位编号 712=7层712\n水费按表 | 电费按"充值"'
    ctx_out = json.loads(render_compact({
        "caliber": "book_overview",
        "book": {"id": 2, "name": "星悦荟 商业", "company_name": "星悦荟=总公司", "accounting_notes": memo},
        "years": [],
    }))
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
    }))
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
    data = json.loads(render_compact(payload))
    assert data["summary"] == {"vouchers": 2, "entries": 2, "debit": 1000, "credit": 1000, "net": 0}
    assert data["rows"][0]["entries"][0]["sp"] == "预收账款 › 星悦荟 › 1层 › 169"
    assert "sp" not in data["rows"][1]["entries"][0]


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
    data = json.loads(render_compact(payload))
    assert "rows_compressed" not in data
    assert len(data["rows"]) == 2
    assert data["rows"][0]["bal"] == 100
    assert data["rows_counts"]["check"] is True
    assert len(data["period_rows"]) == 2
    assert data["period_rows"][0]["sc"] == "1001"
    assert data["period_rows"][1]["bal"] == -200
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
    }))
    assert data["truncated"] is True
    assert data["periods_total"] == 60
    assert data["returned"] == 16  # 15 recent + 1 historical with pending_invoices=1
    pcs = [p["pc"] for p in data["periods"]]
    assert "2023-05" in pcs
    assert "2026-11" in pcs
    assert data["next"][0]["tool"] == "get_book_overview"
    assert data["next"][0]["args"] == {"book": 30, "year": 2025, "include": ["periods"]}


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
    }))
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
        "args": {"book": 30, "subject_code": "2202050104", "from_period": "earliest", "keyword": "黄文力"},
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
    assert err_book["next"][0]["args"] == {"book": 30, "period": "2026-11"}
    assert err_book["next"][1]["args"] == {"book": 31, "period": "2026-11"}


def test_batch_query_embeds_parsed_json_objects():
    sub_text = render_compact({"caliber": "navigation", "items": [{"id": 30, "name": "物业", "company_name": "物业"}], "total": 1})
    out = json.loads(render_compact({
        "caliber": "batch_query",
        "total": 2,
        "succeeded": 1,
        "failed": 1,
        "results": [
            {"id": "q1", "tool": "list_books", "ok": True, "summary": sub_text},
            {"id": "q2", "tool": "ledger_balance", "ok": False, "error_code": "bad_request", "error_message": "bad"},
        ],
    }))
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
    assert line_json["summary"]["closing"] == -20000
    assert line_json["summary"]["closing_abs"] == 20000
    assert line_json["summary"]["side"] == "贷"
    assert subj_json["rows"][0]["bal"] == -20000
    assert subj_json["rows"][0]["side"] == "贷"
    bal_2202 = next(r for r in bal_json["rows"] if r["sc"] == "2202")
    assert bal_2202["bal"] == -20000
    assert bal_2202["side"] == "贷"
    assert bal_json["summary"]["closing"] == -20000
    assert bal_json["summary"]["closing_abs"] == 20000
    assert bal_json["summary"]["side"] == "贷"

    # 2) query_ledger_detail prefix 模式自动给 top-level summary
    prefix_json = json.loads(render_compact(
        call_tool("query_ledger_detail", principal, book=book.id, code_prefix="5602", period="2026-03"),
        tool_name="query_ledger_detail",
    ))
    assert prefix_json["caliber"] == "多科目明细·不含结转"
    assert prefix_json["summary"]["debit"] == 3500.5
    assert prefix_json["summary"]["net"] == 3500.5
    assert prefix_json["summary"]["side"] == "借"

    # 3) search_vouchers 自带全量命中 summary（借贷方合计）
    sv_raw = call_tool("search_vouchers", principal, book=book.id, year=2026, keyword="马国龙")
    assert sv_raw["summary"]["vouchers"] == 1
    assert sv_raw["summary"]["debit"] == "20000.00"
    sv_json = json.loads(render_compact(sv_raw, tool_name="search_vouchers", call_args={"book": book.id, "year": 2026, "keyword": "马国龙"}))
    assert sv_json["summary"] == {"vouchers": 1, "entries": 2, "debit": 20000, "credit": 20000, "net": 0}
    assert sv_json["next"][0]["tool"] == "search_vouchers"
    assert sv_json["next"][0]["args"]["include_entries"] is True
    assert sv_json["next"][0]["args"]["entries_filter"] == "match_only"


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
    assert sv_data["summary"]["debit"] == 2500
    assert sv_data["next"][0]["tool"] == "search_vouchers"
    assert sv_data["next"][0]["args"]["page"] == 2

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
    """回归：行级去冗余（ledger_balance 常量提升与零发生省略、search_vouchers 列表省 ver、trend 仅标无凭证月）。"""
    # 1) ledger_balance：全行同 cat/dr 提升到 row_defaults，无发生额的 0 列与未变动的 open 省略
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
    }))
    assert lb["row_defaults"] == {"cat": "负债", "dr": "C"}
    assert "cat" not in lb["rows"][0] and "p_dr" not in lb["rows"][0] and "open" not in lb["rows"][0]
    assert lb["rows"][0]["bal"] == -1000
    assert lb["rows"][1]["open"] == -2000 and lb["rows"][1]["p_dr"] == 500 and lb["rows"][1]["bal"] == -1500

    # 2) search_vouchers：无分录列表省 ver 且借贷相等合并为 amt；带分录时保留 ver
    sv_list = json.loads(render_compact({
        "caliber": "voucher", "book_id": 30, "year": 2026, "total": 1, "matched_entries": 2,
        "items": [{"voucher_id": 1, "voucher_no": "记0001", "voucher_date": "2026-08-01",
                   "period_code": "2026-08", "status": "POSTED", "source": "IMPORT",
                   "entry_count": 2, "total_debit": "500.00", "total_credit": "500.00",
                   "version": "2026-11-06T04:38:01+00:00", "entries": []}],
    }))
    assert sv_list["rows"][0]["amt"] == 500
    assert "ver" not in sv_list["rows"][0] and "debit" not in sv_list["rows"][0]

    # 3) income_expense_trend：仅无凭证月份显式标 has_vouchers=false
    tr = json.loads(render_compact({
        "caliber": "report", "book_id": 30, "year": 2026,
        "totals": {"income": "1000.00", "expense": "200.00", "net": "800.00",
                   "subjects_included": [{"code": "5001", "name": "收入", "category": "PROFIT", "income": "1000.00", "expense": "0.00", "subject_count": 3}]},
        "series": [
            {"period": "2026-01", "income": "1000.00", "expense": "200.00", "net": "800.00", "has_vouchers": True},
            {"period": "2026-12", "income": "0.00", "expense": "0.00", "net": "0.00", "has_vouchers": False},
        ],
    }))
    assert "has_vouchers" not in tr["rows"][0]
    assert tr["rows"][1]["has_vouchers"] is False
    assert "expense" not in tr["subjects_included"][0]
