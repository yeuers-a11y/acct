"""「子科目范围」可以框到**任意一级**（用户 2026-11-03 批注）。

    「明细账子科目只支持到2级科目，那我想查更详细的范围怎么办？
      要更细一些，每一级子科目都要可选，但是起始和截止要处于同一级」

以前只认所选科目的**直接下级**：要查三级科目，只能先把「科目」切到那个
二级科目去 —— 父科目一换，整本账的上下文跟着变了。

本文件钉住三件事：

1. 范围落在第三级时，**中间那一层仍在树上**（1101 → 110101 → 11010101），
   但**范围外的兄弟不进树**（11010103、110102 都不在账上）。
2. 范围外的期初余额**不许漏进来** —— 中间层与父科目只汇总范围内的末级。
3. 两端**跨级**或**跨支**时必须报错，而不是给出一份「看着自洽」的错账。

断言口径是**绝对金额**：行内自洽（期初 + 发生额 = 期末）不是正确性的证据。
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.ledger import queries
from app.models import PeriodOpening, Subject

# 三级科目挂在 110101「股票」底下（默认科目表里 1101 短期投资带四个二级）。
DEEP = [("11010101", "甲"), ("11010102", "乙"), ("11010103", "丙")]


def _build_deep(db, book) -> dict[str, Subject]:
    """把 110101 撑成三层：1101 → 110101 → 11010101/02/03。

    直接写库（不走创建接口）：这条用例要验的是**取数口径**，不是创建路径。
    但状态必须造对 —— 父节点同时改成非末级，否则库层护栏在 COMMIT 上就拒。
    """
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "110101"))
    assert parent is not None, "默认科目表里没有 110101"
    parent.is_leaf = False
    made: dict[str, Subject] = {}
    for code, name in DEEP:
        child = Subject(book_id=book.id, year=parent.year, code=code, name=name,
                        category=parent.category, direction=parent.direction,
                        level=parent.level + 1, parent_id=parent.id, sort_no=0)
        db.add(child)
        db.flush()
        made[code] = child
    db.commit()
    return made


def _build_deeper(db, book) -> dict[str, Subject]:
    """再往下撑一层：110101 → 11010101 → 1101010101（真正的末级）。

    分录只挂在末级上，所以「末级在选中层级的下面两层」才是用户遇到的情形
    （用户 2026-11-10：物业账套预收账款 2026-08）。
    """
    deep = _build_deep(db, book)
    parent = deep["11010101"]
    parent.is_leaf = False
    child = Subject(book_id=book.id, year=parent.year, code="1101010101", name="甲一",
                    category=parent.category, direction=parent.direction,
                    level=parent.level + 1, parent_id=parent.id, sort_no=0)
    db.add(child)
    db.commit()
    return {**deep, "1101010101": child}


def _codes_in_tree(payload: dict) -> list[str]:
    """树里出现过的科目编码（按出现顺序，相邻重复只算一次）。"""
    out: list[str] = []
    for row in payload["rows"]:
        code = row.get("subject_code")
        if code and (not out or out[-1] != code):
            out.append(code)
    return out


def _detail(db, book, periods, subs, root_code: str, lo: str | None, hi: str | None):
    """2 月这一期（期初取 1 月的快照）。"""
    return queries.detail_ledger(
        db, book.id, subs[root_code].id, periods[2], periods[2], False,
        from_subject_id=subs[lo].id if lo else None,
        to_subject_id=subs[hi].id if hi else None,
    )


# --------------------------------------------------------------------- 范围能到第三级


def test_范围框在二级时整支下面的末级分录也查得到(
    db, book, periods, subjects, make_voucher
):
    """范围框在二级（110101）时，**它下面那层的末级上的分录**也得在账上。

    用户 2026-11-10 批注：物业账套预收账款 2026-08 明细账只查出 6 条分录，
    而科目余额表上同一月同一科目的发生额大得多 —— 差的就是末级那一层：
    树在选中层级处被截断，末级上的分录既不在「分录」行里，也不在
    父科目的「本月合计」里（期初却是对的，期初走引擎、按整棵子树汇总）。
    """
    deep = _build_deeper(db, book)
    subs = {**subjects, **deep}
    make_voucher("2026-02-10", dr=[("1101010101", 300, "买股票")],
                 cr=[("5001", 300, "买股票")], posted=True)

    payload = _detail(db, book, periods, subs, "1101", "110101", "110101")
    codes = _codes_in_tree(payload)
    assert "11010101" in codes, f"中间层没进树，实际 {codes}"
    assert "1101010101" in codes, f"末级科目没进树，实际 {codes}"

    entries = [r for r in payload["rows"] if r["kind"] == "ENTRY"]
    assert len(entries) == 1, f"那一笔分录没查出来，实际 {len(entries)} 条"
    assert Decimal(str(entries[0]["debit"])) == Decimal("300")

    # 父科目的「本月合计」也要含这一笔 —— 它是逐级上卷出来的
    parent = next(r for r in payload["rows"]
                  if r["subject_code"] == "1101" and r["kind"] == "MONTH_TOTAL")
    assert Decimal(str(parent["debit"])) == Decimal("300"), (
        f"父科目借方应为 300，实际 {parent['debit']}")

    # **明细账与总账必须同数**（用户 2026-11-10：明细账一个月只有 6 笔，
    # 总账上那一月的发生额却是明细账的好几倍）。总账走引擎、明细账直查分录，
    # 两条路给出的数必须一样，否则用户无从判断该信哪一个。
    total = queries.general_ledger(
        db, book.id, subs["1101"], periods[2], periods[2], False)
    gl = next(r for r in total["rows"] if r["kind"] == "MONTH_TOTAL")
    assert Decimal(str(gl["debit"])) == Decimal(str(parent["debit"])), (
        f"总账借方 {gl['debit']} 与明细账父科目借方 {parent['debit']} 对不上")


def test_范围框到第三级时中间层仍在树上而范围外的兄弟不在(
    db, book, periods, subjects, make_voucher
):
    """主用例：1101 下面只框 11010101 ~ 11010102。

    账上要真的有发生额，且**要挂在三级科目上** —— 不然断言的是一张空表。
    """
    deep = _build_deep(db, book)
    subs = {**subjects, **deep}

    make_voucher("2026-02-10", dr=[("11010101", 300, "买股票")],
                 cr=[("5001", 300, "买股票")], posted=True)
    make_voucher("2026-02-11", dr=[("11010102", 200, "买股票")],
                 cr=[("5001", 200, "买股票")], posted=True)
    # 范围外的兄弟也有发生额：**它不许出现在账上**
    make_voucher("2026-02-12", dr=[("11010103", 999, "买股票")],
                 cr=[("5001", 999, "买股票")], posted=True)
    make_voucher("2026-02-13", dr=[("110102", 888, "买债券")],
                 cr=[("5001", 888, "买债券")], posted=True)

    payload = _detail(db, book, periods, subs, "1101", "11010101", "11010102")
    codes = _codes_in_tree(payload)
    assert "110101" in codes, f"中间层 110101 应当留在树上，实际 {codes}"
    assert "11010101" in codes and "11010102" in codes, f"范围内的三级科目缺了：{codes}"
    assert "11010103" not in codes, f"范围外的 11010103 混进账里了：{codes}"
    assert "110102" not in codes, f"范围外的 110102 混进账里了：{codes}"

    # 父科目那一行只汇总范围内的末级：300 + 200 = 500，不含 999 与 888
    parent = next(r for r in payload["rows"]
                  if r["subject_code"] == "1101" and r["kind"] == "MONTH_TOTAL")
    assert Decimal(str(parent["debit"])) == Decimal("500"), (
        f"父科目借方应为范围内 300+200=500，实际 {parent['debit']}")


def test_范围框到第三级时起止返回的就是那两个三级科目(db, book, periods, subjects):
    """页面上那行「11010101 至 11010103」要显示**真正框住的那两个**。"""
    deep = _build_deep(db, book)
    subs = {**subjects, **deep}
    payload = _detail(db, book, periods, subs, "1101", "11010101", "11010103")
    assert payload["comprehensive"] is True
    assert payload["subject_range"]["from"]["code"] == "11010101"
    assert payload["subject_range"]["to"]["code"] == "11010103"


def test_范围外的期初余额不许漏进中间层(db, book, periods, subjects):
    """中间层与父科目的期初只汇总范围内的末级。

    期初是**逐末级**取的（不能拿父科目的快照缩小范围），所以范围外那个
    末级的期初一旦被算进来，中间层与父科目两行都会多出一笔。
    """
    deep = _build_deep(db, book)
    subs = {**subjects, **deep}
    db.add(PeriodOpening(book_id=book.id, period_id=periods[1].id,
                         subject_id=deep["11010101"].id, amount=Decimal("100")))
    db.add(PeriodOpening(book_id=book.id, period_id=periods[1].id,
                         subject_id=deep["11010103"].id, amount=Decimal("700")))
    db.commit()

    payload = _detail(db, book, periods, subs, "1101", "11010101", "11010101")
    opening = next(r for r in payload["rows"]
                   if r["subject_code"] == "110101" and r["kind"] == "OPENING")
    assert Decimal(str(opening["balance"])) == Decimal("100"), (
        f"中间层期初应为范围内那个末级的 100，实际 {opening['balance']} —— "
        f"范围外 11010103 的 700 漏进来了")


# --------------------------------------------------------------------- 两端必须同一级


def test_两端跨级时返回400而不是一份错账(db, book, periods, subjects):
    """「从三级到二级」是没有定义的区间，必须挡住。"""
    deep = _build_deep(db, book)
    subs = {**subjects, **deep}
    with pytest.raises(HTTPException) as exc:
        _detail(db, book, periods, subs, "1101", "11010101", "110102")
    assert exc.value.status_code == 400
    assert "同一级" in str(exc.value.detail)


def test_两端不在所选科目的子树里时返回400(db, book, periods, subjects):
    """范围只能框所选科目底下的人。"""
    deep = _build_deep(db, book)
    subs = {**subjects, **deep}
    with pytest.raises(HTTPException) as exc:
        _detail(db, book, periods, subs, "1101", "11010101", "560201")
    assert exc.value.status_code == 400
    assert "下级科目" in str(exc.value.detail)


def test_倒置的两端返回400(db, book, periods, subjects):
    deep = _build_deep(db, book)
    subs = {**subjects, **deep}
    with pytest.raises(HTTPException) as exc:
        _detail(db, book, periods, subs, "1101", "11010103", "11010101")
    assert exc.value.status_code == 400
    assert "不能排在" in str(exc.value.detail)


# --------------------------------------------------------------------- 接口层


def test_接口层接受第三级范围(db, book, periods, subjects, admin_user,
                              client, auth, make_voucher):
    deep = _build_deep(db, book)
    subs = {**subjects, **deep}
    make_voucher("2026-02-10", dr=[("11010101", 300, "买股票")],
                 cr=[("5001", 300, "买股票")], posted=True)

    r = client.get(f"/api/books/{book.id}/ledger/detail", headers=auth, params={
        "subject_id": subs["1101"].id, "period_id": periods[2].id,
        "from_subject_id": subs["11010101"].id,
        "to_subject_id": subs["11010102"].id})
    assert r.status_code == 200, r.text[:400]
    body = r.json()
    assert body["subject_range"]["from"]["code"] == "11010101"
    assert body["subject_range"]["to"]["code"] == "11010102"
    assert "11010103" not in [row["subject_code"] for row in body["rows"]]


def test_接口层跨级范围返回400(db, book, periods, subjects, admin_user, client, auth):
    deep = _build_deep(db, book)
    subs = {**subjects, **deep}
    r = client.get(f"/api/books/{book.id}/ledger/detail", headers=auth, params={
        "subject_id": subs["1101"].id, "period_id": periods[2].id,
        "from_subject_id": subs["11010101"].id,
        "to_subject_id": subs["110102"].id})
    assert r.status_code == 400, r.text[:400]
    assert "同一级" in r.text


# --------------------------------------------------------------------- 老行为不变


def test_二级范围照旧只框直接下级(db, book, periods, subjects, make_voucher):
    """二级范围是**原来就有**的行为，不能被这次改动带偏。"""
    make_voucher("2026-02-10", dr=[("110101", 300, "买股票")],
                 cr=[("5001", 300, "买股票")], posted=True)
    make_voucher("2026-02-11", dr=[("110102", 200, "买债券")],
                 cr=[("5001", 200, "买债券")], posted=True)

    payload = _detail(db, book, periods, subjects, "1101", "110101", "110101")
    codes = _codes_in_tree(payload)
    assert codes == ["1101", "110101"], f"二级范围只该有这两层，实际 {codes}"
    parent = next(r for r in payload["rows"]
                  if r["subject_code"] == "1101" and r["kind"] == "MONTH_TOTAL")
    assert Decimal(str(parent["debit"])) == Decimal("300")


def test_不传起止时默认是全部直接下级(db, book, periods, subjects, make_voucher):
    make_voucher("2026-02-10", dr=[("110101", 300, "买股票")],
                 cr=[("5001", 300, "买股票")], posted=True)
    make_voucher("2026-02-11", dr=[("110102", 200, "买债券")],
                 cr=[("5001", 200, "买债券")], posted=True)

    payload = _detail(db, book, periods, subjects, "1101", None, None)
    codes = _codes_in_tree(payload)
    assert "110101" in codes and "110102" in codes, f"默认应当是整段下级，实际 {codes}"
    parent = next(r for r in payload["rows"]
                  if r["subject_code"] == "1101" and r["kind"] == "MONTH_TOTAL")
    assert Decimal(str(parent["debit"])) == Decimal("500")
