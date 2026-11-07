"""年度结转的**科目改名二次确认**。

场景（用户报的那件事）
----------------------
第二年对应科目的**科目名变了**：编码没变，但代表的内容不同。

年度结转按**科目编码**把本年期末余额搬到下一年 —— 编码是跨年度唯一稳定的
对应关系（id 跨年根本不是一回事，见 §4.5「科目表属于年度」）。但**编码相同
不等于内容相同**：新年度的科目表可以是用户自己导入的另一张，同一个编码在新
年度可能是完全不同的科目。

失效场景
--------
2026 年 1002「银行存款」期末余额 1,000；用户把 2027 年的科目表换成
1002「其他货币资金」（钱确实挪了账户）→ 结转按编码把 1,000 搬过去，
「其他货币资金」平白多出 1,000、「银行存款」少了 1,000。

**全程没有报错**：借贷仍然平衡、期初连续性也过（它只比金额）、报表照样出得
来 —— 系统自检一个都查不出来。所以这一条只能靠**人**来挡：把差异摆出来，
问一句「这些余额还按编码搬过去吗」。

这份文件钉住的是
----------------
1. 名字变了、余额非零 → 结转**先停下来**，把差异清单摆出来
2. 确认过 → 结转照常做，余额真的搬到新科目上
3. 余额为零的改名 → **不拦**（没有钱要对不上）
4. 写法差异（全角括号 / 空格 / 大小写）→ **不算改名**
5. 确认是**按 (编码, 新名字) 精确到条**的：清单变了、同一个编码又改了名，就再问一次
6. 停下来的时候**整段结转一起回滚**（不留半成品）
7. 接口层回 409 + 结构化清单；确认后放行；审计留痕
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select

from app.accounting.periods import (SubjectChangeConfirmRequired, carry_forward_profit,
                                    year_end_carry)
from app.models import AuditLog, Period, PeriodOpening, Subject
from tests.accounting_helpers import close_any


# --------------------------------------------------------------------- 夹具


def _close_year(db, book, periods, admin_user):
    """把 2026 全年结账（结转损益 + 结账），让年度结转的前置条件成立。"""
    for m in range(1, 13):
        p = db.get(Period, periods[m].id)
        if p.locked:
            continue
        try:
            carry_forward_profit(db, book.id, p, admin_user)
        except ValueError:
            pass          # 该月没损益，跳过
        close_any(db, book, p, admin_user)


def _chart_2027(db, book, renames: dict[str, str]) -> None:
    """给 2027 铺一张科目表：**与 2026 相同，但指定编码改了名**。

    先用 ``copy_chart`` 铺出与 2026 完全一致的一份（这正是「结转时复制过去」
    的那一份），再把要改名的科目改名 —— 改完就是用户「导入了一张自己的
    2027 科目表」之后的样子。

    **为什么不用导入接口**：那份表要满足导入器的一整套校验（类别、方向、
    末级、树形），而这里要验的是**结转**的行为，不是导入。真实场景由
    ``test_book_year_isolation.py`` 那份导入用例覆盖。
    """
    from app.accounting.years import copy_chart

    copy_chart(db, book.id, 2026, 2027)
    for code, name in renames.items():
        s = db.scalar(select(Subject).where(
            Subject.book_id == book.id, Subject.year == 2027, Subject.code == code))
        assert s is not None, f"2027 年科目表里没有 {code}"
        s.name = name
    db.commit()


def _opening_2027(db, book, code: str) -> Decimal | None:
    """2027 年 1 月期初里、挂在某个编码上的那条余额。"""
    row = db.execute(
        select(PeriodOpening.amount)
        .join(Period, Period.id == PeriodOpening.period_id)
        .join(Subject, Subject.id == PeriodOpening.subject_id)
        .where(PeriodOpening.book_id == book.id, Period.year == 2027,
               Subject.code == code)
    ).first()
    return row[0] if row else None


# --------------------------------------------------------------------- 1. 停下来


def test_科目改名且余额非零时结转先停下来(
    db, book, periods, subjects, admin_user, make_voucher
):
    """同一编码改了名、余额非零 → 结转**不往下走**，先把差异清单摆出来。"""
    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("5001", 1000, "存钱")], posted=True)
    _close_year(db, book, periods, admin_user)
    _chart_2027(db, book, {"1002": "其他货币资金"})

    with pytest.raises(SubjectChangeConfirmRequired) as e:
        year_end_carry(db, book, admin_user, 2026, 2027)

    changes = e.value.changes
    assert [c["code"] for c in changes] == ["1002"], changes
    assert changes[0]["old_name"] == "银行存款"
    assert changes[0]["new_name"] == "其他货币资金"
    assert changes[0]["amount"] == "1000.00"
    assert changes[0]["direction"] == "借"
    assert e.value.from_year == 2026 and e.value.to_year == 2027


def test_停下来的时候整段结转一起回滚(db, book, periods, subjects,
                                        admin_user, make_voucher):
    """拦下来的时候**不留半成品**：2027 年的期间与期初都不该有。

    结转是一条链（结转本年利润 → 记账 → 结账 → 追加次年期间 → 刷期初），
    停在最后一步之前时，前面几步也必须一起撤掉 —— 否则用户看到的是
    「本年利润被冲平了、次年期间建好了，就是没结成」，比直接报错难查得多。
    """
    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("5001", 1000, "存钱")], posted=True)
    _close_year(db, book, periods, admin_user)
    _chart_2027(db, book, {"1002": "其他货币资金"})

    with pytest.raises(SubjectChangeConfirmRequired):
        year_end_carry(db, book, admin_user, 2026, 2027)
    db.rollback()
    db.expire_all()

    assert db.scalar(select(Period.id).where(
        Period.book_id == book.id, Period.year == 2027)) is None, \
        "2027 年的会计期间没有回滚掉"
    assert _opening_2027(db, book, "1002") is None, \
        "2027 年的期初余额没有回滚掉"
    assert db.scalar(select(Period.locked).where(
        Period.book_id == book.id, Period.year == 2026, Period.month == 12)) is True, \
        "12 月被解锁了（结转损益那一步没有回滚）"


# --------------------------------------------------------------------- 2. 确认之后


def test_确认之后结转照做余额搬到新科目(
    db, book, periods, subjects, admin_user, make_voucher
):
    """确认过 → 结转照常做，而余额真的落在**新名字**那个科目上。"""
    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("5001", 1000, "存钱")], posted=True)
    _close_year(db, book, periods, admin_user)
    _chart_2027(db, book, {"1002": "其他货币资金"})

    r = year_end_carry(db, book, admin_user, 2026, 2027,
                        confirmed_subject_codes=["1002\t其他货币资金"])
    assert r["new_year"] == 2027

    s27 = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == 2027, Subject.code == "1002"))
    assert s27.name == "其他货币资金"
    assert _opening_2027(db, book, "1002") == Decimal("1000.00"), \
        "余额没有搬到 2027 年的 1002 上"


def test_确认只认已确认的编码清单变了要再问一次(
    db, book, periods, subjects, admin_user, make_voucher
):
    """确认是**按编码精确到条**的，不是「一律放行」。

    两次点击之间清单若变了（另一个标签页改了科目表），当前这份清单没被
    覆盖住，就**再问一次** —— 拿一份过期的确认去放行新的差异，正是这里
    要防的那件事。
    """
    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("1122", 1000, "赊销")], posted=True)
    _close_year(db, book, periods, admin_user)
    _chart_2027(db, book, {"1002": "其他货币资金"})

    with pytest.raises(SubjectChangeConfirmRequired) as e:
        year_end_carry(db, book, admin_user, 2026, 2027)
    assert [c["code"] for c in e.value.changes] == ["1002"]

    # 另一个标签页里又改了一个科目的名字 —— 清单变了
    s = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == 2027, Subject.code == "1122"))
    s.name = "其他应收款"
    db.commit()

    with pytest.raises(SubjectChangeConfirmRequired) as e2:
        year_end_carry(db, book, admin_user, 2026, 2027,
                       confirmed_subject_codes=["1002\t其他货币资金"])
    assert sorted(c["code"] for c in e2.value.changes) == ["1002", "1122"], \
        "只确认了 1002，却把新出现的 1122 一起放行了"

    # 两个都确认过 → 这一次才放行
    r = year_end_carry(db, book, admin_user, 2026, 2027,
                        confirmed_subject_codes=["1002\t其他货币资金",
                                                 "1122\t其他应收款"])
    assert r["new_year"] == 2027


# --------------------------------------------------------------------- 3. 不该拦的


def test_余额为零的改名不拦(db, book, periods, subjects, admin_user):
    """没有钱要对不上 —— 那只是科目表改了名字，不拦。

    与「缺同编码科目」那条 fail-closed 是同一条口径：余额为零就不拦。
    """
    _close_year(db, book, periods, admin_user)
    _chart_2027(db, book, {"1001": "现金"})

    r = year_end_carry(db, book, admin_user, 2026, 2027)
    assert r["new_year"] == 2027


def test_只有写法差异不算改名(
    db, book, periods, subjects, admin_user, make_voucher
):
    """全角括号 / 多余空格 / 英文大小写 —— 不是「换了内容」，不拦。

    系统判不了语义（同名不同义、同义不同名都判不了），所以这一层只负责
    把**纯写法差异**消掉，剩下的差异一律摆给人看。宁可多问一次，
    也不放过一次真的换了内容。
    """
    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("5001", 1000, "存钱")], posted=True)
    _close_year(db, book, periods, admin_user)
    _chart_2027(db, book, {"1002": " 银行存款 "})

    r = year_end_carry(db, book, admin_user, 2026, 2027)
    assert r["new_year"] == 2027


def test_科目名的同一性口径():
    """归一化的口径单独立一条 —— 它是「算不算改名」的唯一判据。"""
    from app.accounting.periods import _normalized_subject_name as norm

    assert norm("银行存款") == norm(" 银行存款 ")
    assert norm("应收（甲）") == norm("应收(甲)")
    assert norm("Cash") == norm("cash")
    assert norm("银行存款") != norm("其他货币资金")
    assert norm(None) == ""


# --------------------------------------------------------------------- 4. 接口层


def test_接口层先回409带清单确认后放行(
    client, auth, db, book, periods, subjects, admin_user, make_voucher
):
    """409 + 结构化清单；把确认过的编码带回来就放行。

    **409 而不是 400**：这不是「参数写错了」，而是「这一步要人先看一眼」。
    前端要靠 409 里那份清单渲染二次确认框，混进 400 就只剩一句没法确认的报错。
    """
    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("5001", 1000, "存钱")], posted=True)
    _close_year(db, book, periods, admin_user)
    _chart_2027(db, book, {"1002": "其他货币资金"})

    r = client.post(f"/api/books/{book.id}/year-end",
                    json={"from_year": 2026, "new_year": 2027}, headers=auth)
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["requires_confirmation"] is True
    assert body["from_year"] == 2026 and body["to_year"] == 2027
    assert body["subject_changes"][0]["code"] == "1002"
    assert body["subject_changes"][0]["new_name"] == "其他货币资金"
    assert body["detail"], "409 也要有一句人话说明为什么停下来"

    r2 = client.post(f"/api/books/{book.id}/year-end",
                     json={"from_year": 2026, "new_year": 2027,
                           "confirmed_subject_codes": ["1002\t其他货币资金"]},
                     headers=auth)
    assert r2.status_code == 200, r2.text
    assert r2.json()["new_year"] == 2027


def test_改名结转要留痕(db, book, periods, subjects, admin_user, make_voucher):
    """审计里要能看出「这笔钱为什么挂在改过名字的科目上」。"""
    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("5001", 1000, "存钱")], posted=True)
    _close_year(db, book, periods, admin_user)
    _chart_2027(db, book, {"1002": "其他货币资金"})

    year_end_carry(db, book, admin_user, 2026, 2027,
                   confirmed_subject_codes=["1002\t其他货币资金"])
    db.commit()

    row = db.scalar(select(AuditLog).where(
        AuditLog.book_id == book.id, AuditLog.action == "YEAR_END"))
    assert row is not None, "年度结转没有留痕"
    assert "1002" in row.detail, row.detail
    assert row.after["subject_changes"][0]["old_name"] == "银行存款"
    assert row.after["subject_changes"][0]["new_name"] == "其他货币资金"
