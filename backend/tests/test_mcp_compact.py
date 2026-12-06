"""MCP 方案 B 通用响应压缩中间件（app/mcp/compact.py）回归测试。"""
from __future__ import annotations

import json

from mcp.types import CallToolResult, TextContent

from app.core.config import settings
from app.mcp.compact import apply_compact_response, render_compact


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

    # 相比紧凑 JSON 至少压掉 60% 以上字节
    assert len(compact.encode("utf-8")) < len(raw_json.encode("utf-8")) * 0.45

    # 高频对方科目已自动抽进 [dict]
    assert "[dict]" in compact
    assert "5602030102 管理费用 › 职工薪酬及福利费 › 工资 › 招商" in compact
    assert compact.count("5602030102 管理费用") == 1

    # 常量列已提升到块头，不逐行重复
    assert "[periods n=11 zero_activity=false]" in compact
    assert "[rows n=12 posted=true]" in compact

    # 逐期表可推导 opening 列已省略，closing 锚点保留
    periods_header = next(ln for ln in compact.splitlines() if ln.startswith("[periods "))
    assert "opening" not in periods_header
    assert "closing" in periods_header

    # 关键动态事实与预计算锚点完整保留
    assert "earliest→2022-01" in compact
    assert "unposted_vouchers=1" in compact
    assert "closing=3200" in compact
    assert "subject_id=" not in compact
    assert "category_name=" not in compact
    assert "page=" not in compact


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
    # 混合 posted 值绝不被误提升为常量
    rows_header = next(ln for ln in out.splitlines() if ln.startswith("[rows "))
    assert rows_header.startswith("[rows n=2] ")
    assert "posted=true" not in rows_header
    assert "posted" in rows_header
    # 管线符与换行符已转义，小数精度完整
    assert "收租金¦押金 备注" in out
    assert "-123.5" in out
    assert "99.45" in out


def test_compact_small_sample_skips_dict_overhead():
    payload = {
        "caliber": "simple",
        "rows": [
            {"id": 1, "name": "短名"},
            {"id": 2, "name": "短名"},
        ],
    }
    out = render_compact(payload)
    assert "[dict]" not in out
    assert "[rows n=2 name=短名] id" in out


def test_compact_keeps_empty_primary_list():
    payload = {"caliber": "search_vouchers", "items": [], "notes": []}
    out = render_compact(payload)
    assert "[items n=0]" in out
    assert "notes:" not in out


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
    assert "[dict]" in out
    assert out.count(long_path) == 1
    assert "> 记0001|2026-01-15" in out
    assert "  [entries " in out


def test_compact_unpacks_columnar_block():
    payload = {
        "caliber": "ledger_balance",
        "rows_compressed": {
            "rows": {
                "subject_id": [10, 20],
                "debit": ["100.00", "0.00"],
                "credit": ["0.00", "200.00"],
                "zero_activity": False,
            },
            "subject_meta": {
                "10": {"code": "1001", "path": "库存现金"},
                "20": {"code": "1002", "path": "银行存款"},
            },
            "zero_period_runs": [],
            "counts": {"total_rows": 2, "row_count": 2, "zero_months": 0, "subjects": 2, "check": True},
        },
    }
    out = render_compact(payload)
    assert "[rows n=2 zero_activity=false]" in out
    assert "[rows_subjects n=2]" in out
    assert "10|100|0" in out
    assert "20|0|200" in out


def test_compact_error_payload_and_call_result_wrapper():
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
    wrapped = apply_compact_response(res, omit_structured=True)
    assert wrapped.is_error is True
    assert wrapped.content[0].text.startswith("error: not_found | 账套不存在")
    # 错误路径始终保留 structured_content
    assert wrapped.structured_content == err_payload

    ok_payload = _sample_account_ledger_payload()
    ok_res = (
        [TextContent(type="text", text=json.dumps(ok_payload, ensure_ascii=False))],
        ok_payload,
    )
    kept_content, kept_struct = apply_compact_response(ok_res, omit_structured=False)
    assert "[rows n=12 posted=true]" in kept_content[0].text
    assert kept_struct is ok_payload

    omitted = apply_compact_response(ok_res, omit_structured=True)
    assert isinstance(omitted, CallToolResult)
    assert omitted.structured_content is None
    assert "[rows n=12 posted=true]" in omitted.content[0].text


def test_compact_e2e_via_http_mcp(client, plain_user, plain_auth, db, book, monkeypatch):
    from app.core.config import Settings
    from tests.test_mcp_self_service import grant_book, issue_self, mcp_post, rpc_payload

    # 生产默认值面向纯 LLM 客户端：紧凑文本 + 省略 structuredContent
    assert Settings.model_fields["mcp_response_format"].default == "compact"
    assert Settings.model_fields["mcp_compact_omit_structured"].default is True

    grant_book(db, plain_user.id, book.id, role="VIEWER")
    token = issue_self(client, plain_auth)["token"]

    # 生产默认形态（omit_structured=True）：只回紧凑文本，省略 structuredContent
    monkeypatch.setattr(settings, "mcp_response_format", "compact")
    monkeypatch.setattr(settings, "mcp_compact_omit_structured", True)
    resp_pure = mcp_post(client, token, "tools/call", {"name": "list_books", "arguments": {}})
    assert resp_pure.status_code == 200
    res_pure = rpc_payload(resp_pure)["result"]
    text_pure = res_pure["content"][0]["text"]
    assert "caliber=" in text_pure
    assert "[items " in text_pure
    assert res_pure.get("structuredContent") is None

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
