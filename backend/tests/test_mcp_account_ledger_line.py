"""普通账户账面逐笔线（``get_account_ledger_line``）的契约测试。

**这一组要钉住什么。**
共享卡账面侧（``get_shared_card_ledger_line``）已经有一份「逐笔 + 每一笔
之后的余额」的视图；普通账户这一份必须与它**同一套字段、同一个口径**，
否则 agent 拿两种资金卡对账时要写两套代码。所以最重的两条是：

* **字段集合逐字相同**（含 ``reconciled``），余额**带符号**（借正贷负）；
* **逐笔之后的余额与 ``ledger_balance`` 的期末逐分相同** —— 两边都取自
  宿主账簿引擎，对不上就说明其中一边自己又滚了一遍余额。

其余钉的是拒绝路径（非末级、跨年 id、不存在的科目）、分页不改变汇总，
以及「没有对账单」这句实话。
"""
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.mcp.schemas import AccountLedgerRow, SharedCardLedgerRow
from app.models import BankStatement, Subject
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.fixture
def principal(db, admin_user):
    """一个对测试账套**有授权**的主体（账套夹具把管理员设成了 OWNER）。"""
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _parent_subject(db, book, subjects):
    """账套里**有下级**的一个科目（用来验「非末级」的拒绝路径）。"""
    child_ids = set(db.scalars(
        select(Subject.parent_id).where(
            Subject.book_id == book.id, Subject.parent_id.is_not(None))
    ).all())
    return next(s for s in subjects.values() if s.id in child_ids)


def test_逐笔行带符号余额且与余额表期末逐分相同(db, book, subjects, make_voucher,
                                              principal):
    """两笔之后余额 700.00；与 ``ledger_balance`` 的期末是同一个数。"""
    account = subjects["1002"]
    make_voucher("2026-03-08", dr=[("1002", "1000.00", "收款")],
                 cr=[("5001", "1000.00", "收入")], posted=True)
    make_voucher("2026-03-09", dr=[("560207", "300.00", "房租")],
                 cr=[("1002", "300.00", "付房租")], posted=True)

    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id, period_code="2026-03")

    assert out["caliber"] == "account_ledger_line"
    assert out["total"] == 2
    first, second = out["rows"]
    assert first["direction"] == "DEBIT"
    assert first["amount"] == "1000.00"
    assert first["book_balance"] == "1000.00"
    assert second["direction"] == "CREDIT"
    assert second["amount"] == "300.00"
    assert second["book_balance"] == "700.00"
    # 单成员账套：加总余额就是本账余额
    assert second["aggregate_balance"] == second["book_balance"]
    # 宿主明细账不暴露分录主键 —— 空着，不编一个
    assert first["id"] is None
    # 普通账户没有人工核对组：恒 false，且**字段说明**里说清它不表示「从未核对」
    # （notes 不再复读这条 —— 它在工具描述与字段说明里，重复只会稀释真正的提醒）
    assert first["reconciled"] is False
    assert "没有人工核对组" in AccountLedgerRow.model_fields["reconciled"].description

    assert out["periods"] == [{
        "month": "2026-03", "opening": "0.00", "debit": "1000.00",
        "credit": "300.00", "closing": "700.00", "count": 2,
    }]
    assert out["summary"]["closing"] == "700.00"
    assert out["summary"]["entry_count"] == 2

    balance = call_tool("ledger_balance", principal, book_id=book.id,
                        period_code="2026-03", subject_ids=[account.id])
    row = next(r for r in balance["rows"] if r["code"] == "1002")
    assert Decimal(out["summary"]["closing"]) == Decimal(row["closing"])


def test_行字段与共享卡账面侧是同一套():
    """两边的行模型字段集合**逐字相同** —— 否则就是又立了一套口径。"""
    assert set(AccountLedgerRow.model_fields) == set(SharedCardLedgerRow.model_fields)


def test_分页只影响rows_汇总仍覆盖整个区间(db, book, subjects, make_voucher,
                                         principal):
    """分页是「这一页给几笔」，不是「只查这几笔」。"""
    account = subjects["1002"]
    for month in ("01", "02", "03"):
        make_voucher(f"2026-{month}-05", dr=[("1002", "100.00", "收款")],
                     cr=[("5001", "100.00", "收入")], posted=True)

    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id, from_period_code="2026-01",
                    period_code="2026-03", page=2, page_size=1)

    assert out["total"] == 3
    assert len(out["rows"]) == 1
    assert out["rows"][0]["period"] == "2026-02"
    # 汇总与逐期不随分页变化
    assert out["summary"]["entry_count"] == 3
    assert out["summary"]["closing"] == "300.00"
    assert [p["month"] for p in out["periods"]] == ["2026-01", "2026-02", "2026-03"]
    # 跨月连续：每月的期初接上个月的期末
    assert out["periods"][1]["opening"] == out["periods"][0]["closing"]
    assert out["periods"][2]["opening"] == out["periods"][1]["closing"]


def test_未记账分录默认在线上_只看已记账时不在(db, book, subjects, make_voucher,
                                          principal):
    account = subjects["1002"]
    make_voucher("2026-04-05", dr=[("1002", "500.00", "收款")],
                 cr=[("5001", "500.00", "收入")], posted=True)
    make_voucher("2026-04-06", dr=[("1002", "200.00", "草稿收款")],
                 cr=[("5001", "200.00", "收入")], posted=False)

    both = call_tool("get_account_ledger_line", principal, book_id=book.id,
                     subject_id=account.id, period_code="2026-04")
    assert both["total"] == 2
    assert {r["posted"] for r in both["rows"]} == {True, False}
    assert both["summary"]["closing"] == "700.00"

    posted_only = call_tool("get_account_ledger_line", principal, book_id=book.id,
                            subject_id=account.id, period_code="2026-04",
                            include_unposted=False)
    assert posted_only["total"] == 1
    assert posted_only["summary"]["closing"] == "500.00"
    assert any("只含已记账" in n for n in posted_only["notes"])


def test_账面线带覆盖度_分得清没有分录与被口径排除(db, book, subjects,
                                                  make_voucher, principal):
    """**有草稿但被口径排除**与**真的没有分录**必须分得开。

    窗口取「账套首期至本期」—— 期初/期末本来就依赖这之外的更早发生额，
    只看本期会把早期草稿藏掉，报出一个错误的 FULL。
    """
    account = subjects["1002"]
    make_voucher("2026-05-05", dr=[("1002", "100.00", "收款")],
                 cr=[("5001", "100.00", "收入")], posted=False)

    both = call_tool("get_account_ledger_line", principal, book_id=book.id,
                     subject_id=account.id, period_code="2026-05")
    assert both["total"] == 1
    assert both["coverage"]["unposted_vouchers"] == 1

    posted_only = call_tool("get_account_ledger_line", principal, book_id=book.id,
                            subject_id=account.id, period_code="2026-05",
                            include_unposted=False)
    assert posted_only["total"] == 0
    assert posted_only["coverage"]["excluded_unposted_vouchers"] == 1
    assert posted_only["coverage"]["completeness"] == "PARTIAL"
    assert any("没有算进来" in n for n in posted_only["notes"])


def test_没有对账单时说清银行侧是空的(db, book, subjects, principal):
    account = subjects["1002"]
    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id, period_code="2026-05")
    assert out["bank_available"] is False
    assert any("没有可读的对账单流水" in n for n in out["notes"])


def test_有对账单时bank_available为真(db, book, subjects, principal):
    account = subjects["1002"]
    db.add(BankStatement(book_id=book.id, account_subject_id=account.id,
                         account_subject_code=account.code))
    db.commit()
    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id, period_code="2026-05")
    assert out["bank_available"] is True
    assert not any("没有可读的对账单流水" in n for n in out["notes"])


def test_不传期间时取当前在记的那一期(db, book, subjects, make_voucher, principal):
    account = subjects["1002"]
    make_voucher("2026-07-05", dr=[("1002", "100.00", "收款")],
                 cr=[("5001", "100.00", "收入")], posted=True)
    out = call_tool("get_account_ledger_line", principal, book_id=book.id,
                    subject_id=account.id)
    assert out["to_period"] == "2026-07"
    assert any("未指定期间" in n for n in out["notes"])
    assert out["total"] == 1


def test_非末级科目明确拒绝(db, book, subjects, principal):
    parent = _parent_subject(db, book, subjects)
    failure = call_tool_expect_error("get_account_ledger_line", principal,
                                     book_id=book.id, subject_id=parent.id,
                                     period_code="2026-03")
    assert failure.code == "bad_request"
    assert "不是末级科目" in failure.message


def test_跨年科目id明确拒绝(db, book, subjects, principal):
    """科目表每个年度各有一份：拿 2026 年的 id 查 2027 年的账要报错。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    account = subjects["1002"]
    failure = call_tool_expect_error("get_account_ledger_line", principal,
                                     book_id=book.id, subject_id=account.id,
                                     period_code="2027-03")
    assert failure.code == "bad_request"
    assert "科目表" in failure.message


def test_不存在的科目返回404(db, book, principal):
    failure = call_tool_expect_error("get_account_ledger_line", principal,
                                     book_id=book.id, subject_id=999999,
                                     period_code="2026-03")
    assert failure.code == "not_found"


def test_没有权限的账套整次拒绝(db, plain_user, book, subjects):
    outsider = make_principal(user_id=plain_user.id, username=plain_user.username)
    failure = call_tool_expect_error("get_account_ledger_line", outsider,
                                     book_id=book.id,
                                     subject_id=subjects["1002"].id,
                                     period_code="2026-03")
    assert failure.code == "forbidden"


def test_期间格式不合法报参数错误(db, book, subjects, principal):
    failure = call_tool_expect_error("get_account_ledger_line", principal,
                                     book_id=book.id,
                                     subject_id=subjects["1002"].id,
                                     period_code="2026/03")
    assert failure.code == "bad_request"
