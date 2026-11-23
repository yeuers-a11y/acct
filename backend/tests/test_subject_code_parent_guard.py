"""子科目不能挂到**自己编码的祖先**底下（用户 2026-11-23 报的那条错挂）。

线上「租金」账套的 ``220205010012``（商铺216-17）挂在 ``220205`` 底下，
而不是 ``22020501``（1层）底下 —— 编码说的是「1层的第 12 号」，
父子关系说的是「紫欣研发楼的第 12 号」。两套说法对不上，
「下级合计 = 上级余额」这条等式当场不成立。

这里钉住写路径上的三道门：
  * 新建子科目：选了「祖父」当父级就拒；
  * 改编码：改成比父级更浅的号就拒；
  * 改父级：挂到「祖父」那一支就拒（**能改挂到编码说得通的那一支上**）。

**为什么只拦这一种形状**：老账里编码与父级本来就不一一对应
（把科目挪到别的分支、编码不动，是正当动作）。全库体检（16 个账套、
全部年度）也只有线上那一处是这个形状 —— 拦这一条就够，
拦得更宽只会挡住正当事。

编码用 ``9001`` 那一支（标准科目表里没有），规则改成 ``4-2-2-4``：
一级 4 位、二级 6 位、三级 8 位、四级 12 位 —— 与线上「租金」账套一样。
"""
from __future__ import annotations

from sqlalchemy import select

from app.models import BookYear, Subject


def _rule(db, book, rule: str) -> None:
    """把编码规则改成 ``rule``，账套与年度两处都改（年度上的优先）。"""
    book.subject_code_rule = rule
    row = db.scalar(select(BookYear).where(
        BookYear.book_id == book.id, BookYear.year == book.start_year))
    row.subject_code_rule = rule
    db.commit()


def _create(client, auth, book, code, name="测试科目", parent_id=None):
    payload = {"code": code, "name": name, "category": "ASSET", "direction": "DEBIT"}
    if parent_id is not None:
        payload["parent_id"] = parent_id
    return client.post(f"/api/books/{book.id}/subjects", headers=auth, json=payload)


def _patch(client, auth, book, subject_id, **fields):
    return client.patch(f"/api/books/{book.id}/subjects/{subject_id}",
                        headers=auth, json=fields)


# --------------------------------------------------------------------- 新建


def test_新建子科目_选了祖父当父级_被拒(client, auth, book, db):
    """编码 900205010012 说的是「90020501 的第 12 号」，父级却选了 900205。"""
    _rule(db, book, "4-2-2-4")
    p1 = _create(client, auth, book, "9002", "应付账款").json()["id"]
    p2 = _create(client, auth, book, "900205", "紫欣研发楼", parent_id=p1).json()["id"]

    r = _create(client, auth, book, "900205010012", "错位的子科目", parent_id=p2)
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert "900205" in detail
    # 提示要说得出「它本该挂在谁下面」—— 编码自己知道
    assert "90020501" in detail


def test_新建子科目_编码与父级对得上_放行(client, auth, book, db):
    _rule(db, book, "4-2-2-4")
    parent = _create(client, auth, book, "9001", "测试一级科目").json()["id"]

    r = _create(client, auth, book, "900101", "对的子科目", parent_id=parent)
    assert r.status_code == 201, r.text


def test_新建一级科目_长度与规则不符_放行(client, auth, book, db):
    """一级科目没有父级可对 —— 老账里改过号、导入过别的表，长度未必等于规则。

    这条是**有意放行**的：拦住它只会挡住正当事（改编码的既有语义）。
    """
    _rule(db, book, "4-2-2-4")
    r = _create(client, auth, book, "90010", "五位的一级科目")
    assert r.status_code == 201, r.text


def test_新建子科目_编码接不上父级但不是祖先_放行(client, auth, book, db):
    """编码与父级没有前缀关系 —— 老账的老用法，挪分支、改号都用得上，不拦。"""
    _rule(db, book, "4-2-2-4")
    parent = _create(client, auth, book, "9002", "应付账款").json()["id"]

    r = _create(client, auth, book, "9001010001", "跳着挂的子科目", parent_id=parent)
    assert r.status_code == 201, r.text


# --------------------------------------------------------------------- 改编码


def test_改编码_改成更深一级的号_被拒(client, auth, book, db):
    """编码改深了，就成了「父级选成了祖父」的那笔错挂。"""
    _rule(db, book, "4-2-2-4")
    p1 = _create(client, auth, book, "9002", "应付账款").json()["id"]
    p2 = _create(client, auth, book, "900205", "紫欣研发楼", parent_id=p1).json()["id"]
    child = _create(client, auth, book, "90020512", "商铺", parent_id=p2).json()["id"]

    r = _patch(client, auth, book, child, code="900205010012")
    assert r.status_code == 400, r.text
    assert "90020501" in r.json()["detail"]


def test_改编码_同级换号_放行(client, auth, book, db):
    _rule(db, book, "4-2-2-4")
    parent = _create(client, auth, book, "9001", "测试一级科目").json()["id"]
    child = _create(client, auth, book, "900101", "子科目", parent_id=parent).json()["id"]

    r = _patch(client, auth, book, child, code="900102")
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------- 改父级


def test_改父级_与现有编码对不上_被拒(client, auth, book, db):
    """线上那笔错挂：编码是 12 位（说得通是「1层」底下），父级却是 6 位那一支。"""
    _rule(db, book, "4-2-2-4")
    p1 = _create(client, auth, book, "9002", "应付账款").json()["id"]
    p2 = _create(client, auth, book, "900205", "紫欣研发楼", parent_id=p1).json()["id"]
    p3 = _create(client, auth, book, "90020501", "1层", parent_id=p2).json()["id"]
    child = _create(client, auth, book, "900205010012", "商铺216-17",
                    parent_id=p3).json()["id"]

    # 挂到 220205 那一支去：编码 12 位、父级 6 位 —— 这条路走不通
    r = _patch(client, auth, book, child, parent_id=p2)
    assert r.status_code == 400, r.text
    assert "90020501" in r.json()["detail"]


def test_改父级_改到编码说得通的那一支_放行(client, auth, book, db):
    """这就是线上那笔错挂的修法：挂回 90020501（8 位），编码 12 位正好接得上。"""
    _rule(db, book, "4-2-2-4")
    p1 = _create(client, auth, book, "9002", "应付账款").json()["id"]
    p2 = _create(client, auth, book, "900205", "紫欣研发楼", parent_id=p1).json()["id"]
    p3 = _create(client, auth, book, "90020501", "1层", parent_id=p2).json()["id"]

    # 造出「错挂」的样子：编码 12 位、父级是 6 位那一支。
    # 绕开接口写库 —— 接口现在挡住了，只能用库里的旧数据复现这个形状。
    wrong = Subject(book_id=book.id, year=book.start_year, code="900205010012",
                    name="商铺216-17", category="LIABILITY", direction="CREDIT",
                    parent_id=p2, level=3, is_leaf=True, active=True, ext_attrs={})
    db.add(wrong)
    db.commit()
    db.refresh(wrong)

    r = _patch(client, auth, book, wrong.id, parent_id=p3)
    assert r.status_code == 200, r.text

    db.expire_all()
    fixed = db.get(Subject, wrong.id)
    assert fixed.parent_id == p3
    assert fixed.level == 4
