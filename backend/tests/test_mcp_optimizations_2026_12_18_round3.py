"""MCP 调用方实测优化第三轮（2026-12-18）回归。

1. 场景 Prompt 的步骤编号连续、引用的字段名是紧凑回包里真实存在的名字；
2. 口径手册不再自相矛盾（``bal`` 是字符串不是裸数字；没有 ``[truncated]`` 标记），
   并写明 ``cnt`` 只表示笔数；
3. 账套名零命中时候选按「最可能是哪本」排序（报错里的 next 直接取前 3 本）。
"""
from __future__ import annotations

import re

import pytest

from app.mcp import prompts, resources
from app.models import Book, UserBook
from tests.mcp_helpers import call_tool_expect_error, make_principal


def _all_prompt_texts() -> dict[str, str]:
    return {
        "locate_anything": prompts.locate_anything("张三"),
        "cash_overview": prompts.cash_overview(),
        "check_payment": prompts.check_payment("电费"),
        "counterparty_balance": prompts.counterparty_balance("张三"),
        "counterparty_balance_all": prompts.counterparty_balance(),
        "boss_monthly_brief": prompts.boss_monthly_brief("物业"),
        "reconcile_bank": prompts.reconcile_bank("物业", "2026-11"),
    }


def test_prompt_步骤编号从1连续():
    for name, text in _all_prompt_texts().items():
        steps = [int(n) for n in re.findall(r"(?m)^(\d)\. ", text)]
        assert steps == list(range(1, len(steps) + 1)), (name, steps)


@pytest.mark.parametrize("stale", ["filtered_balance", "source=source_id", "path 与 subject_id"])
def test_prompt_不引用紧凑回包里不存在的字段(stale):
    for name, text in _all_prompt_texts().items():
        assert stale not in text, (name, stale)


def test_核实付款_prompt_指向分录上的_cash_字段():
    assert "entries[].cash=true" in prompts.check_payment("电费")


def _guide_text() -> str:
    texts = [v for v in vars(resources).values() if isinstance(v, str) and "常用行字段短键表" in v]
    assert texts, "口径手册文本没找到"
    return texts[0]


def test_口径手册不自相矛盾():
    guide = _guide_text()
    assert "裸 JSON 数字" not in guide
    assert "[truncated]" not in guide
    assert "`cnt`" in guide and "leaf_subjects" in guide


# ------------------------------------------------------------------ 账套候选排序

def test_账套零命中时最接近的排在候选最前(db, admin_user):
    names = ["甲乙商贸", "星辰物业", "丙丁餐饮", "戊己酒店"]
    for n in names:
        b = Book(company_name=f"{n}有限公司", name=n, start_year=2026, start_month=1)
        db.add(b)
        db.flush()
        db.add(UserBook(user_id=admin_user.id, book_id=b.id, role="OWNER"))
    db.commit()
    p = make_principal(user_id=admin_user.id)

    failure = call_tool_expect_error("find_subjects", p, book="星辰物业账套", keyword="现金")
    assert failure.code == "not_found"
    detail = (failure.result.structured_content or {}).get("error", {}).get("detail") or {}
    assert detail["available_books"][0]["name"] == "星辰物业"
    assert "最接近的是：" in failure.message and "星辰物业" in failure.message
