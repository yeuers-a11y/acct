"""科目写服务：第二阶段编码守卫、余额判据与删除引用。

重点钉住用户 2026-11-14 的规则：

* 改编码：有余额（含期初、已记账口径）或本年子树存在 POSTED 凭证才禁止；
  未记账的非零发生额**不再**单独构成禁令；
* 余额按目标科目及各级下级逐个判，不能把下级正负相抵后的 0 当成无余额；
* 删除：未记账分录、期初、下级、发票/流水配置等真实引用仍然挡住。
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.accounting.subjects import subject_facts
from app.models import BankStatementRule, InvoiceRule, PeriodOpening, Subject


def _patch(client, auth, book, subject_id, **fields):
    return client.patch(f"/api/books/{book.id}/subjects/{subject_id}",
                        headers=auth, json=fields)


def _raw_update_code(db, subject_id, new_code):
    """绕开接口直接改编码 —— 库里只有触发器能挡它。"""
    db.execute(text("UPDATE subject SET code = :c WHERE id = :id"),
               {"c": new_code, "id": subject_id})
    db.commit()


def _add_opening(db, book, period, subject_id, amount):
    db.add(PeriodOpening(book_id=book.id, period_id=period.id,
                         subject_id=subject_id, amount=Decimal(amount)))
    db.commit()


def _create_root(client, auth, book, code, name="测试科目"):
    r = client.post(f"/api/books/{book.id}/subjects", headers=auth, json={
        "code": code, "name": name, "category": "ASSET", "direction": "DEBIT",
    })
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _create_child(client, auth, book, parent_id, code, name="测试下级"):
    r = client.post(f"/api/books/{book.id}/subjects", headers=auth, json={
        "code": code, "name": name, "category": "ASSET", "direction": "DEBIT",
        "parent_id": parent_id,
    })
    assert r.status_code == 201, r.text
    return r.json()["id"]


# --------------------------------------------------------------------- 改编码


def test_未记账发生额不阻止改编码_接口(
    client, auth, db, book, subjects, make_voucher
):
    subject_id = _create_root(client, auth, book, "9950", "未记账改码")
    make_voucher("2026-03-10", dr=[("9950", Decimal("100"), "未记账")],
                 cr=[("5001", Decimal("100"), "未记账")], posted=False)

    subject = db.get(Subject, subject_id)
    facts = subject_facts(db, subject)
    assert facts["has_posted_entries"] is False, "未记账凭证不该被算成 POSTED"
    assert facts["has_balance"] is False, "未记账分录不进余额"

    r = _patch(client, auth, book, subject_id, code="9950X")
    assert r.status_code == 200, f"未记账发生额仍被当成改编码禁令：{r.text}"
    db.expire_all()
    assert db.get(Subject, subject_id).code == "9950X"


def test_未记账发生额不阻止改编码_裸UPDATE(
    db, book, subjects, make_voucher
):
    make_voucher("2026-03-10", dr=[("1002", Decimal("100"), "未记账")],
                 cr=[("5001", Decimal("100"), "未记账")], posted=False)

    _raw_update_code(db, subjects["1002"].id, "1002X")   # 不抛异常即为通过
    db.expire_all()
    assert db.get(Subject, subjects["1002"].id).code == "1002X"


def test_非零期初阻止改编码_接口与触发器同源(
    client, auth, db, book, subjects, periods
):
    _add_opening(db, book, periods[1], subjects["1001"].id, "100.00")
    _add_opening(db, book, periods[1], subjects["1002"].id, "100.00")

    facts = subject_facts(db, subjects["1001"])
    assert facts["has_balance"] is True
    assert facts["can_change_code"] is False

    r = _patch(client, auth, book, subjects["1001"].id, code="1001X")
    assert r.status_code == 400, r.text
    assert "本年度已有余额或已记账凭证" in r.json()["detail"]

    with pytest.raises(DBAPIError) as ei:
        _raw_update_code(db, subjects["1002"].id, "1002X")
    err = ei.value.orig
    assert getattr(err, "sqlstate", None) == "23514"
    assert "本年度已有余额或已记账凭证" in str(err)
    db.rollback()
    db.expire_all()
    assert db.get(Subject, subjects["1002"].id).code == "1002"


def test_非零期初阻止修改类别和方向_接口(
    client, auth, db, book, periods
):
    subject_id = _create_root(client, auth, book, "9910", "期初不可改向")
    _add_opening(db, book, periods[1], subject_id, "100.00")

    r = _patch(client, auth, book, subject_id, direction="CREDIT")
    assert r.status_code == 400, r.text
    assert "不能修改类别 / 余额方向" in r.json()["detail"]

    db.expire_all()
    assert db.get(Subject, subject_id).direction == "DEBIT"


def test_只有期初的科目也由数据库阻止改类别(db, book, periods):
    subject = Subject(
        book_id=book.id,
        year=2026,
        code="9911",
        name="期初数据库守卫",
        level=1,
        category="ASSET",
        direction="DEBIT",
        is_leaf=True,
        carry_forward=False,
        qty_calc=False,
        aux_calc=False,
        fx_calc=False,
        sort_no=0,
        active=True,
        ext_attrs={},
    )
    db.add(subject)
    db.flush()
    db.add(PeriodOpening(
        book_id=book.id,
        period_id=periods[1].id,
        subject_id=subject.id,
        amount=Decimal("100.00"),
    ))
    db.commit()

    with pytest.raises(DBAPIError, match="已有非零期初"):
        db.execute(
            text("UPDATE subject SET category = 'LIABILITY' WHERE id = :id"),
            {"id": subject.id},
        )
        db.commit()
    db.rollback()
    db.expire_all()
    assert db.get(Subject, subject.id).category == "ASSET"


def test_下级有分录时父科目不能改余额方向_接口(
    client, auth, db, book, make_voucher
):
    parent_id = _create_root(client, auth, book, "9912", "汇总不可改向")
    _create_child(client, auth, book, parent_id, "991201")
    make_voucher(
        "2026-03-10",
        dr=[("991201", 100, "下级分录")],
        cr=[("5001", 100, "下级分录")],
        posted=False,
    )

    r = _patch(client, auth, book, parent_id, direction="CREDIT")
    assert r.status_code == 400, r.text
    assert "科目或其下级已被凭证使用" in r.json()["detail"]


def test_下级有分录时父科目改类别由数据库阻止(
    client, auth, db, book, make_voucher
):
    parent_id = _create_root(client, auth, book, "9913", "汇总数据库守卫")
    child_id = _create_child(client, auth, book, parent_id, "991301")
    make_voucher(
        "2026-03-10",
        dr=[("991301", 100, "下级分录")],
        cr=[("5001", 100, "下级分录")],
        posted=False,
    )

    with pytest.raises(DBAPIError, match="或其下级已被凭证使用"):
        db.execute(
            text("UPDATE subject SET category = 'LIABILITY' WHERE id = :id"),
            {"id": parent_id},
        )
        db.commit()
    db.rollback()
    assert db.get(Subject, parent_id).category == "ASSET"
    assert db.get(Subject, child_id).id == child_id


def test_下级正负相抵不是无余额(
    client, auth, db, book, subjects, periods
):
    """两个下级 +100 / -100，父级总额为 0 —— 仍然算「有余额」。"""
    parent_id = _create_root(client, auth, book, "9904", "相抵测试父级")
    plus_id = _create_child(client, auth, book, parent_id, "990401")
    minus_id = _create_child(client, auth, book, parent_id, "990402")
    _add_opening(db, book, periods[1], plus_id, "100.00")
    _add_opening(db, book, periods[1], minus_id, "-100.00")

    parent = db.get(Subject, parent_id)
    facts = subject_facts(db, parent)
    assert facts["balances"][str(plus_id)] == "100.00"
    assert facts["balances"][str(minus_id)] == "-100.00"
    assert facts["has_balance"] is True, "下级一正一负相抵不能算整棵子树无余额"
    assert facts["can_change_code"] is False

    r = _patch(client, auth, book, parent_id, code="2221X")
    assert r.status_code == 400, r.text


def test_POSTED凭证按存在性判定_冲销净额为0也禁止(
    client, auth, db, book, subjects, make_voucher
):
    subj_id = subjects["1001"].id
    make_voucher("2026-03-10", dr=[("1001", Decimal("100"), "发生")],
                 cr=[("5001", Decimal("100"), "发生")], posted=True)
    make_voucher("2026-03-11", dr=[("5001", Decimal("100"), "冲销")],
                 cr=[("1001", Decimal("100"), "冲销")], posted=True)

    facts = subject_facts(db, subjects["1001"])
    assert facts["has_posted_entries"] is True
    assert facts["can_change_code"] is False

    r = _patch(client, auth, book, subj_id, code="1001X")
    assert r.status_code == 400, r.text


def test_余额按已记账口径计算_冲销为0不算余额但POSTED仍锁编码(
    db, book, subjects, periods, make_voucher
):
    """改名只看余额；改编码还看 POSTED 存在性 —— 两个判据不能混成一个。"""
    _add_opening(db, book, periods[1], subjects["1001"].id, "100.00")
    make_voucher("2026-03-10", dr=[("5001", Decimal("100"), "冲销期初")],
                 cr=[("1001", Decimal("100"), "冲销期初")], posted=True)

    facts = subject_facts(db, subjects["1001"])
    assert facts["has_balance"] is False, "期初 100 + 已记账 -100，净额是 0"
    assert facts["has_nonzero_opening"] is True
    assert facts["has_posted_entries"] is True
    assert facts["can_change_code"] is False, "有 POSTED 凭证就不能改编码"


def test_干净科目仍可改编码(client, auth, db, book, subjects):
    subject_id = _create_root(client, auth, book, "9951", "无引用可改码")
    facts = subject_facts(db, db.get(Subject, subject_id))
    assert facts["has_balance"] is False
    assert facts["has_posted_entries"] is False
    assert facts["can_change_code"] is True

    r = _patch(client, auth, book, subject_id, code="9951X")
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------- 删除


def test_删除科目仍被未记账分录挡住(
    client, auth, db, book, subjects, make_voucher
):
    make_voucher("2026-03-10", dr=[("1001", Decimal("100"), "未记账")],
                 cr=[("5001", Decimal("100"), "未记账")], posted=False)

    r = client.delete(f"/api/books/{book.id}/subjects/{subjects['1001'].id}",
                      headers=auth)
    assert r.status_code == 400, r.text
    assert "凭证分录（含未记账）" in r.json()["detail"], r.json()


def test_有余额的科目不能删除(client, auth, db, book, subjects, periods):
    """**有余额就删不了**（用户 2026-11-15 重申的）。

    只有期初、没有任何凭证的科目也照样挡住 —— 与改编码不同，删除这条**没有
    密码可以覆盖**：它靠的是「还有真实引用」，不是身份验证。
    """
    _add_opening(db, book, periods[1], subjects["1001"].id, "100.00")

    r = client.delete(f"/api/books/{book.id}/subjects/{subjects['1001'].id}",
                      headers=auth)
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "期初余额" in detail, detail
    assert db.get(Subject, subjects["1001"].id) is not None


def test_删除科目点名发票与流水配置引用(client, auth, db, book, subjects):
    subj_id = _create_root(client, auth, book, "9901", "被配置引用")
    db.add(InvoiceRule(book_id=book.id, match_type="SELLER", invoice_type="BOTH",
                       keyword="测试", subject_id=subj_id))
    db.add(BankStatementRule(book_id=book.id, match_field="SUMMARY",
                             keyword="测试", subject_id=subj_id))
    db.commit()

    r = client.delete(f"/api/books/{book.id}/subjects/{subj_id}", headers=auth)
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "发票科目规则" in detail, detail
    assert "流水科目规则" in detail, detail
    assert "不能删除" in detail, detail


def test_干净科目可以删除(client, auth, db, book):
    subj_id = _create_root(client, auth, book, "9902", "可删除")
    r = client.delete(f"/api/books/{book.id}/subjects/{subj_id}", headers=auth)
    assert r.status_code == 200, r.text
    assert db.scalar(select(Subject.id).where(Subject.id == subj_id)) is None


# --------------------------------------------------------------------- 事务


def test_服务commit_False不自行提交(db, book):
    from app.accounting.subjects import create_subject

    s = create_subject(db, book=book, year=book.start_year, code="9903",
                       name="未提交", category="ASSET", commit=False)
    sid = s.id
    db.rollback()
    assert db.scalar(select(Subject.id).where(Subject.id == sid)) is None
