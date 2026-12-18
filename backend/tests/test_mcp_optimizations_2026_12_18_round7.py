"""第七轮：凭证提案分录里意思唯一的笔误直接归一，改不了的报错给出下一步。

* 方向写成 借/贷/debit/D → DEBIT/CREDIT；
* 用 subject_code 代替 subject_id → 按凭证日期所在年度的科目表解析；
* 借/贷两栏写法 {"debit": "1200"} → direction + amount；
* 凭证日期 2026/03/08 → 2026-03-08；
* 金额写法的从严契约（不收货币符号/千分位、不四舍五入）**不变**；
* 编码查不到、挂到非末级科目 → next 给出 find_subjects 调用。
"""
from __future__ import annotations

import json

from app.mcp.compact import render_compact
from tests.test_mcp_proposal_tools import (_error, _payload,  # noqa: F401
                                           proposal_token, proposals_on)
from tests.test_mcp_self_service import call_tool


def _submit(client, token, book, subjects, entries, **op_over):
    body = _payload(book, subjects)
    body["operations"][0]["entries"] = entries
    body["operations"][0].update(op_over)
    status, payload = call_tool(client, token, "propose_voucher_changes", body)
    assert status == 200, status
    return body, payload


def _after_entries(payload):
    assert not payload.get("error"), payload
    after = payload["proposal"]["operations"][0]["after"]
    return [(e["subject_code"], e["direction"], e["amount"]) for e in after["entries"]]


def test_方向写成借贷或小写英文直接归一(client, book, subjects, proposal_token):
    for dr, cr in (("借", "贷"), ("debit", "credit"), ("D", "c"), ("借方", "贷方")):
        _, payload = _submit(client, proposal_token, book, subjects, [
            {"subject_id": subjects["560207"].id, "direction": dr, "amount": "1200", "summary": "房租"},
            {"subject_id": subjects["1002"].id, "direction": cr, "amount": "1200", "summary": "房租"},
        ])
        assert _after_entries(payload) == [
            ("560207", "DEBIT", "1200.00"), ("1002", "CREDIT", "1200.00")], (dr, cr)


def test_写法不同的同一份提案拿回同一张(client, book, subjects, proposal_token):
    """归一发生在算幂等摘要之前：借/贷 与 DEBIT/CREDIT 是同一次请求。"""
    body = _payload(book, subjects)
    body.pop("idempotency_key")
    status, first = call_tool(client, proposal_token, "propose_voucher_changes", body)
    assert status == 200 and not first.get("error"), first
    cn = json.loads(json.dumps(body))
    cn["operations"][0]["entries"][0]["direction"] = "借"
    cn["operations"][0]["entries"][1]["direction"] = "贷"
    status, second = call_tool(client, proposal_token, "propose_voucher_changes", cn)
    assert status == 200 and not second.get("error"), second
    assert second["proposal"]["id"] == first["proposal"]["id"]


def test_用科目编码代替科目id(client, book, subjects, proposal_token):
    _, payload = _submit(client, proposal_token, book, subjects, [
        {"subject_code": "560207", "direction": "DEBIT", "amount": "1200", "summary": "房租"},
        {"subject_code": 1002, "direction": "CREDIT", "amount": "1200", "summary": "房租"},
    ])
    assert _after_entries(payload) == [
        ("560207", "DEBIT", "1200.00"), ("1002", "CREDIT", "1200.00")]


def test_科目编码与id一致时照收_矛盾时拒(client, book, subjects, proposal_token):
    _, ok = _submit(client, proposal_token, book, subjects, [
        {"subject_id": subjects["560207"].id, "subject_code": "560207",
         "direction": "DEBIT", "amount": "1200"},
        {"subject_id": subjects["1002"].id, "direction": "CREDIT", "amount": "1200"},
    ])
    assert _after_entries(ok)[0][0] == "560207"

    _, bad = _submit(client, proposal_token, book, subjects, [
        {"subject_id": subjects["1001"].id, "subject_code": "560207",
         "direction": "DEBIT", "amount": "1200"},
        {"subject_id": subjects["1002"].id, "direction": "CREDIT", "amount": "1200"},
    ])
    err = _error(bad)
    assert err["code"] == "bad_request"
    assert "不是同一个科目" in err["message"]


def test_科目编码查不到时给出查科目的下一步(client, book, subjects, proposal_token):
    body, payload = _submit(client, proposal_token, book, subjects, [
        {"subject_code": "9999", "direction": "DEBIT", "amount": "1200"},
        {"subject_id": subjects["1002"].id, "direction": "CREDIT", "amount": "1200"},
    ])
    err = _error(payload)
    assert err["code"] == "bad_request"
    assert "9999" in err["message"]
    out = json.loads(render_compact(payload, tool_name="propose_voucher_changes",
                                    call_args=body))
    assert out["next"][0]["tool"] == "find_subjects"
    assert out["next"][0]["arguments"] == {"book": book.id, "keyword": "9999"}
    assert "detail" not in out["error"]


def test_借贷两栏写法归一_两栏都有金额仍报错(client, book, subjects, proposal_token):
    _, payload = _submit(client, proposal_token, book, subjects, [
        {"subject_id": subjects["560207"].id, "debit": "1200", "credit": "0", "summary": "房租"},
        {"subject_id": subjects["1002"].id, "credit": 1200, "summary": "房租"},
    ])
    assert _after_entries(payload) == [
        ("560207", "DEBIT", "1200.00"), ("1002", "CREDIT", "1200.00")]

    _, bad = _submit(client, proposal_token, book, subjects, [
        {"subject_id": subjects["560207"].id, "debit": "1200", "credit": "5"},
        {"subject_id": subjects["1002"].id, "credit": "1195"},
    ])
    assert _error(bad)["code"] == "bad_request"


def test_凭证日期斜杠写法归一(client, book, subjects, proposal_token):
    _, payload = _submit(client, proposal_token, book, subjects, [
        {"subject_code": "560207", "direction": "借", "amount": "1200"},
        {"subject_code": "1002", "direction": "贷", "amount": "1200"},
    ], voucher_date="2026/03/08")
    assert payload["proposal"]["operations"][0]["after"]["voucher_date"] == "2026-03-08"


def test_金额写法的从严契约不变(client, book, subjects, proposal_token):
    for amt in ("¥1200.00", "1,200.00", "1200元", "1200.005"):
        _, payload = _submit(client, proposal_token, book, subjects, [
            {"subject_id": subjects["560207"].id, "direction": "DEBIT", "amount": amt},
            {"subject_id": subjects["1002"].id, "direction": "CREDIT", "amount": amt},
        ])
        assert _error(payload)["code"] == "bad_request", amt


def test_挂到非末级科目时给出查末级科目的下一步(client, book, subjects, proposal_token):
    body, payload = _submit(client, proposal_token, book, subjects, [
        {"subject_id": subjects["5602"].id, "direction": "DEBIT", "amount": "1200"},
        {"subject_id": subjects["1002"].id, "direction": "CREDIT", "amount": "1200"},
    ])
    assert "不是末级科目" in _error(payload)["message"]
    out = json.loads(render_compact(payload, tool_name="propose_voucher_changes",
                                    call_args=body))
    nxt = [n for n in out["next"] if n["tool"] == "find_subjects"]
    assert nxt and nxt[0]["arguments"] == {
        "book": book.id, "code_prefix": "5602", "only_leaf": True}
