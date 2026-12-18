"""第八轮：账务动作提案里意思唯一的笔误直接归一，校验报错去掉英文原文。

* action 简写 post/close/organize → 全名；未知 action 报「不是可用动作，可选：…」；
* period/month → period_code，2026/09 → 2026-09；期间格式错报「须为 YYYY-MM」；
* 科目类别写中文或小写 → ASSET/…/PROFIT；方向 借/贷 → DEBIT/CREDIT；
* subject_code/parent_code 代替 id → 按 year 解析；没给 year 时按 subject_id 所在年度补上；
* 用编码但没给 year、编码查不到、编码与 id 矛盾 → 报错（查不到时给 find_subjects）。
"""
from __future__ import annotations

import json

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.accounting.mcp_actions import AccountingProposalIn
from app.core.config import settings
from app.core.db import SessionLocal
from app.mcp.compact import render_compact
from app.mcp.errors import _format_validation_error
from app.models import McpToken, Subject
from tests.test_mcp_auth import issue
from tests.test_mcp_self_service import call_tool


@pytest.fixture
def acct_token(client, auth, admin_user, monkeypatch):
    for key, value in (("mcp_accounting_proposals_enabled", True),
                       ("mcp_write_proposals_enabled", True),
                       ("mcp_proposals_kill_switch", False),
                       ("mcp_review_base_url", "http://localhost:5173")):
        monkeypatch.setattr(settings, key, value)
    token = issue(client, auth, admin_user.id, name="账务 agent r8")
    with SessionLocal() as s:
        row = s.scalar(select(McpToken).where(McpToken.name == "账务 agent r8"))
        row.can_propose_accounting_changes = True
        s.commit()
    return token


def _call(client, token, book, operations):
    body = {"book": book.id, "reason": "第八轮测试", "operations": operations}
    status, payload = call_tool(client, token, "propose_accounting_changes", body)
    assert status == 200, status
    return body, payload


def _subject(book_id, year, code):
    with SessionLocal() as s:
        return s.scalar(select(Subject).where(
            Subject.book_id == book_id, Subject.year == year, Subject.code == code))


def test_新建科目_类别写中文_方向写借_上级用编码(client, book, subjects, acct_token):
    _, payload = _call(client, acct_token, book, [{
        "action": "create_subject", "year": book.start_year, "code": "560299",
        "name": "第八轮测试费", "category": "损益类", "direction": "借", "parent_code": "5602",
    }])
    assert not payload.get("error"), payload
    created = _subject(book.id, book.start_year, "560299")
    assert created is not None
    assert created.category == "PROFIT" and created.direction == "DEBIT"
    assert created.parent_id == subjects["5602"].id


def test_类别小写英文也认(client, book, subjects, acct_token):
    _, payload = _call(client, acct_token, book, [{
        "action": "create_subject", "year": book.start_year, "code": "560298",
        "name": "小写类别", "category": "profit", "parent_id": subjects["5602"].id,
    }])
    assert not payload.get("error"), payload
    assert _subject(book.id, book.start_year, "560298").category == "PROFIT"


def test_改名用科目编码(client, book, subjects, acct_token):
    _, payload = _call(client, acct_token, book, [{
        "action": "rename_subject", "year": book.start_year,
        "subject_code": "560207", "name": "房租物业"}])
    assert not payload.get("error"), payload
    assert _subject(book.id, book.start_year, "560207").name == "房租物业"


def test_没给年度时按科目id所在年度补上(client, book, subjects, acct_token):
    _, payload = _call(client, acct_token, book, [{
        "action": "rename_subject", "subject_id": subjects["560207"].id, "name": "房租二"}])
    assert not payload.get("error"), payload
    assert _subject(book.id, book.start_year, "560207").name == "房租二"


def test_用编码但没给年度时报错说明原因(client, book, subjects, acct_token):
    _, payload = _call(client, acct_token, book, [{
        "action": "rename_subject", "subject_code": "560207", "name": "房租三"}])
    assert payload["error"]["code"] == "bad_request"
    assert "year" in payload["error"]["message"]
    assert _subject(book.id, book.start_year, "560207").name != "房租三"


def test_编码查不到给出查科目的下一步(client, book, subjects, acct_token):
    body, payload = _call(client, acct_token, book, [{
        "action": "delete_subject", "year": book.start_year, "subject_code": "9999"}])
    assert "9999" in payload["error"]["message"]
    out = json.loads(render_compact(payload, tool_name="propose_accounting_changes",
                                    call_args=body))
    assert out["next"][0] == {"tool": "find_subjects",
                              "arguments": {"book": book.id, "keyword": "9999"},
                              "why": "查 9999 对应的科目"}


def test_编码与id矛盾时拒(client, book, subjects, acct_token):
    _, payload = _call(client, acct_token, book, [{
        "action": "rename_subject", "year": book.start_year,
        "subject_id": subjects["1001"].id, "subject_code": "560207", "name": "错"}])
    assert "不是同一个科目" in payload["error"]["message"]
    assert _subject(book.id, book.start_year, "1001").name != "错"


@pytest.mark.parametrize("op", [
    {"action": "organize", "period": "2026/09"},
    {"action": "ORGANIZE_VOUCHERS", "month": "2026年9月"},
])
def test_动作简写与期间写法归一(client, book, acct_token, op):
    _, payload = _call(client, acct_token, book, [op])
    # 空账套里这一期没有凭证可整理：走到了业务校验，说明入参已被认下。
    message = (payload.get("error") or {}).get("message", "")
    assert "入参校验未通过" not in message, payload


def test_未知动作与期间格式报错是中文且列出可选值():
    with pytest.raises(ValidationError) as exc:
        AccountingProposalIn(book_id=1, idempotency_key="k", reason="r",
                             operations=[{"action": "frobnicate"}])
    text = _format_validation_error(exc.value)
    assert "action='frobnicate' 不是可用动作" in text
    assert "post_vouchers" in text and "does not match" not in text

    with pytest.raises(ValidationError) as exc:
        AccountingProposalIn(book_id=1, idempotency_key="k", reason="r",
                             operations=[{"action": "close_period", "period_code": "2026-9a"}])
    text = _format_validation_error(exc.value)
    assert "须为 YYYY-MM" in text and "should match" not in text

    with pytest.raises(ValidationError) as exc:
        AccountingProposalIn(book_id=1, idempotency_key="k", reason="r",
                             operations=[{"period_code": "2026-09"}])
    assert "缺少 action 字段" in _format_validation_error(exc.value)
