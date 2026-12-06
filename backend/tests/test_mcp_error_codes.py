"""**同一件事实，同一个错误码。**

「这个账套还没有会计期间」在四个工具里都会撞到。从前三处报
``bad_request``、一处（收支趋势）报 ``not_found`` —— 两种码给 agent 的指引
相反：``bad_request`` 说「你的请求写错了，换个参数再试」，可这里根本没参数
可换；``not_found`` 才说得对：「账上就是还没有」。

这条用例盯的不是文案，而是**码**：码错了，agent 会一直在猜期间。
"""
from __future__ import annotations

import uuid

import pytest

from app.models import Book, UserBook
from app.mcp.tools import analysis, balance, ledger_detail
from tests.mcp_helpers import error_of, make_ctx, make_principal


@pytest.fixture
def ctx(admin_user):
    return make_ctx(make_principal(admin_user.id, admin_user.username))


def _book_without_periods(db, admin_user):
    """一本**只有账套、没有账期**的账：初始化第一步还没做。"""
    tag = uuid.uuid4().hex[:8]
    book = Book(company_name=f"空账套公司{tag}", name=f"空账套{tag}",
                start_year=2026, start_month=1)
    db.add(book)
    db.flush()
    db.add(UserBook(user_id=admin_user.id, book_id=book.id, role="OWNER"))
    db.commit()
    return book


def test_没有会计期间的账套统一报not_found(db, admin_user, ctx):
    """四个出口同一个码、同一句话 —— 别让 agent 以为换个参数就能查到。"""
    book = _book_without_periods(db, admin_user)

    calls = (
        ("ledger_balance", balance.ledger_balance, {"book": book.id}),
        ("query_ledger_detail", ledger_detail.query_ledger_detail,
         {"book": book.id, "subject_ids": [1]}),
        ("query_ledger_detail", ledger_detail.query_ledger_detail,
         {"book": book.id, "subject_code": "1002"}),
    )
    messages = set()
    for name, fn, kwargs in calls:
        result = fn(ctx=ctx, **kwargs)
        error = error_of(result)
        assert error["code"] == "not_found", (name, error)
        messages.add(error["message"])
    assert len(messages) == 1, messages
    message = messages.pop()
    assert "该账套还没有会计期间" in message, message
    # 话里要说清「换参数没用」—— 否则 agent 会去改 period_code 再试一遍。
    assert "换参数" in message, message


def test_收支趋势在同类情形下也是同一个码(db, admin_user, ctx):
    """``income_expense_trend`` 先要过年度闸，但撞到同一件事实时码与话一样。"""
    book = _book_without_periods(db, admin_user)
    # 年度账套先建出来，让它能走到「没有期间」这一步（而不是先报年度不存在）。
    from app.accounting.years import ensure_book_year

    ensure_book_year(db, book, 2026)
    db.commit()

    result = analysis.income_expense_trend(ctx=ctx, book=book.id, year=2026)
    error = error_of(result)
    assert error["code"] == "not_found", error
    assert "还没有会计期间" in error["message"], error
