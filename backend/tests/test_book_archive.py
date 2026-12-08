"""账套归档的新机制：**全局 + 只管界面显示 + 壳模式**（迁移 0077）。

**这份用例钉的是三件事。**

1. **全局**：一本账收起来，对**所有人**都收起来（旧机制是每人每账 ——
   那正是领导否掉的那一条）。
2. **只管界面**：归档账套在数据侧与普通账套**一模一样** —— MCP 看得见、
   报表读得到、数据调用不拦。**归档不是数据边界。**
3. **壳模式**：普通浏览器里归档账套**哪儿都不出现**；从 exe 壳打开时
   它们**正常显示**，并且归在内置的「内部账套分组」里。

**为什么用 User-Agent 判定壳模式。** URL 参数人人可打、还会留在历史里；
UA 是壳启动时带上的（见 ``app/core/shellmode.py``）。
"""
from __future__ import annotations

import uuid

import pytest

from app.accounting import archive
from app.accounting.periods import create_periods
from app.models import Book, SysUser, UserBook

#: 壳模式下的 User-Agent（与服务端判据同一份约定）。
SHELL_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 CWQ-Shell/1.0"

#: 普通浏览器。
BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0.0.0 Safari/537.36"


def _books(db, user, count: int) -> list[Book]:
    """给同一个用户造几本账（只铺期间，不装科目表）。"""
    out: list[Book] = []
    for _ in range(count):
        tag = uuid.uuid4().hex[:8]
        b = Book(company_name=f"公司{tag}", name=f"账套{tag}",
                 start_year=2026, start_month=1)
        db.add(b)
        db.flush()
        create_periods(db, b)
        db.add(UserBook(user_id=user.id, book_id=b.id, role="OWNER"))
        out.append(b)
    db.commit()
    for b in out:
        db.refresh(b)
    return out


@pytest.fixture
def three_books(db, admin_user):
    return _books(db, admin_user, 3)


def _shell(headers):
    """带上壳的 User-Agent。"""
    return {**headers, "user-agent": SHELL_UA}


def _browser(headers):
    """普通浏览器。"""
    return {**headers, "user-agent": BROWSER_UA}


def _ids(client, headers) -> list[int]:
    r = client.get("/api/books", headers=headers)
    assert r.status_code == 200, r.text
    return [b["id"] for b in r.json()]


def _grant(user, books, db, role="VIEWER"):
    """给某人授权这几本账。

    **没有授权就根本看不到** —— 那不能用来证明
    「归档对别人也生效」：没授权时不出现本身就是正常的。
    """
    for b in books:
        db.add(UserBook(user_id=user.id, book_id=b.id, role=role))
    db.commit()


def _archive(book_id: int, client, auth):
    """把一本账放进内置的「内部账套分组」（= 归档）。"""
    r = client.put(f"/api/books/{book_id}/internal-group", headers=auth,
                   json={"internal_group": True})
    assert r.status_code == 200, r.text
    return r.json()


# --------------------------------------------------------------------------
# 壳模式
# --------------------------------------------------------------------------


def test_普通浏览器里归档账套不出现(client, auth, db, admin_user, three_books):
    """领导要求的第一条：正常浏览器通过链接打开时，归档账套哪儿都不出现。"""
    target = three_books[0].id
    _archive(target, client, auth)

    assert target not in _ids(client, _browser(auth))


def test_壳里归档账套正常显示(client, auth, db, admin_user, three_books):
    """第二条：从 exe 壳打开时，归档账套正常显示，与普通账套一样。"""
    target = three_books[0].id
    _archive(target, client, auth)

    assert target in _ids(client, _shell(auth))


def test_壳里归档账套与普通账套只差一个显示标记(client, auth, db, admin_user, three_books):
    """**一摸一样** —— 除了界面上那一个标记，没有任何区别。

    **标记只有一个，而且只在显示用的列表里**：``internal_group``。
    前端靠它把那一本摆进「内部账套分组」那一段。

    **没有「归档」这个字段** —— 放进内部分组**就是**归档，
    两者是同一件事，不应该有两个口径。
    """
    target = three_books[0].id
    _archive(target, client, auth)

    r = client.get("/api/books", headers=_shell(auth))
    assert r.status_code == 200, r.text
    rows = {b["id"]: b for b in r.json()}
    archived_row = rows[target]
    normal_row = rows[three_books[1].id]

    assert "archived" not in archived_row
    assert archived_row["internal_group"] is True
    assert normal_row["internal_group"] is False
    # 除了那一个标记，两行的字段集合完全一样 —— 界面上它就是个普通账套。
    assert set(archived_row.keys()) == set(normal_row.keys())


def test_启动上下文告诉前端是不是壳模式(client, auth, db, admin_user, three_books):
    """**判据只有服务端一份** —— 前端靠这个字段决定按钮出不出。

    前端自己判 User-Agent 的话，判据就散成两份，迟早对不上
    （而且 UA 判据会进构建产物）。
    """
    r_browser = client.get("/api/bootstrap", headers=_browser(auth))
    assert r_browser.status_code == 200, r_browser.text
    assert r_browser.json()["shell_mode"] is False

    r_shell = client.get("/api/bootstrap", headers=_shell(auth))
    assert r_shell.status_code == 200, r_shell.text
    assert r_shell.json()["shell_mode"] is True


def test_启动上下文也按壳模式分叉(client, auth, db, admin_user, three_books):
    """bootstrap 与列表接口是同一份口径（前端只拿一份判据）。"""
    target = three_books[0].id
    _archive(target, client, auth)

    browser = client.get("/api/bootstrap", headers=_browser(auth))
    assert browser.status_code == 200, browser.text
    assert target not in [b["id"] for b in browser.json()["books"]]

    shell = client.get("/api/bootstrap", headers=_shell(auth))
    assert shell.status_code == 200, shell.text
    assert target in [b["id"] for b in shell.json()["books"]]


# --------------------------------------------------------------------------
# 全局：不是每人每账
# --------------------------------------------------------------------------


def test_归档是全局的_对别人也生效(client, auth, plain_auth, db, admin_user,
                                 plain_user, three_books):
    """**这本账收起来了，所有人那边都收起来了。**

    **旧机制是每人每账** —— 甲收起的账在乙那边照旧出现。领导否掉的
    就是这一条：归档是账套自己的属性，不是某个人的视图设置。
    """
    target = three_books[0].id
    _grant(plain_user, three_books, db)
    _archive(target, client, auth)

    # 乙也有这本账的授权，但乙看到的是「收起来了」。
    assert target not in _ids(client, _browser(plain_auth))


def test_全局归档在壳里对别人也可见(client, auth, plain_auth, db, admin_user,
                                  plain_user, three_books):
    """壳模式下所有人都看得见 —— 归档只管显示，不挡读。"""
    target = three_books[0].id
    _grant(plain_user, three_books, db)
    _archive(target, client, auth)

    assert target in _ids(client, _shell(plain_auth))


def test_归档标记挂在账套上不在授权行上(db, admin_user, three_books):
    """**判据只有一份**：落在 ``book`` 上，不落在 ``sys_user_book`` 上。"""
    from sqlalchemy import inspect

    insp = inspect(db.get_bind())
    book_cols = {c["name"] for c in insp.get_columns("book")}
    # **只留一个判据**：放进内置的「内部账套分组」= 归档，不再有第二个 archived 列。
    assert "internal_group" in book_cols
    assert "archived" not in book_cols

    # 授权行上**不再有**归档列（旧机制那三列整套废弃）。
    link_cols = {c["name"] for c in insp.get_columns("sys_user_book")}
    assert "archived" not in link_cols
    assert "archive_hits" not in link_cols
    assert "archive_at" not in link_cols


# --------------------------------------------------------------------------
# 内部分组 = 归档
# --------------------------------------------------------------------------


def test_放进内部分组就是归档(client, auth, db, admin_user, three_books):
    """**合并成一个**：放进内置的「内部账套分组」= 归档。"""
    target = three_books[0].id
    body = _archive(target, client, auth)

    assert body["internal_group"] is True
    assert body["was_internal_group"] is False

    db.expire_all()
    book = db.get(Book, target)
    assert archive.is_archived(book) is True
    assert book.internal_group is True


def test_从内部分组取出来就是取消归档(client, auth, db, admin_user, three_books):
    target = three_books[0].id
    _archive(target, client, auth)

    r = client.delete(f"/api/books/{target}/internal-group", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["was_internal_group"] is True

    db.expire_all()
    assert archive.is_archived(db.get(Book, target)) is False
    assert target in _ids(client, _browser(auth))


def test_取出来是幂等的(client, auth, db, admin_user, three_books):
    target = three_books[0].id
    r = client.delete(f"/api/books/{target}/internal-group", headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["was_internal_group"] is False


def test_内部分组的名字是六个字():
    """领导点名要的那个名字。**六个字**。"""
    assert archive.INTERNAL_GROUP_NAME == "内部账套分组"
    assert len(archive.INTERNAL_GROUP_NAME) == 6


# --------------------------------------------------------------------------
# 权限：有写权限的人就能归档
# --------------------------------------------------------------------------


def test_有写权限的人能归档(client, auth, db, admin_user, three_books):
    """领导定的口径：**任何有写权限的人**都能归档。"""
    target = three_books[0].id
    r = client.put(f"/api/books/{target}/internal-group", headers=auth,
                   json={"book_id": target, "group_id": 1})
    assert r.status_code == 200, r.text


def test_只读的人不能归档(client, plain_auth, db, plain_user, three_books):
    """只读同事改不了 —— 归档是全局的，不能让只读账号动。"""
    target = three_books[0].id
    db.add(UserBook(user_id=plain_user.id, book_id=target, role="VIEWER"))
    db.commit()

    r = client.put(f"/api/books/{target}/internal-group", headers=plain_auth,
                   json={"book_id": target, "group_id": 1})
    assert r.status_code == 403, r.text


def test_归档一本没有授权的账套要拒(client, auth, db, admin_user,
                                        plain_user, three_books):
    """别人的账套不能归档。"""
    other = _books(db, plain_user, 1)[0]
    r = client.put(f"/api/books/{other.id}/internal-group", headers=auth,
                   json={"book_id": other.id, "group_id": 1})
    assert r.status_code == 403, r.text


# --------------------------------------------------------------------------
# 数据侧不做区分
# --------------------------------------------------------------------------


def test_mcp那边照样看得见(client, auth, db, admin_user, three_books):
    """**MCP 与普通账套一模一样** —— 归档账套照旧出现。"""
    from app.mcp import auth as mcp_auth
    from tests.mcp_helpers import call_tool, make_principal

    target = three_books[0].id
    _archive(target, client, auth)

    result = call_tool("list_books", principal=make_principal(user_id=admin_user.id))
    assert target in [item["id"] for item in result["items"]]

    listed = mcp_auth.books_of_user(db, admin_user.id)
    assert target in [item["id"] for item in listed]


def test_mcp清单里归档账套不带标记(client, auth, db, admin_user, three_books):
    """MCP 那边**没有归档这回事** —— 输出里连字段都没有。"""
    from tests.mcp_helpers import call_tool, make_principal

    target = three_books[0].id
    _archive(target, client, auth)

    result = call_tool("list_books", principal=make_principal(user_id=admin_user.id))
    row = next(item for item in result["items"] if item["id"] == target)
    assert "archived" not in row


def test_归档账套的数据读得到(client, auth, db, admin_user, three_books):
    """归档**不挡读** —— 旧机制那道「会话没了就拒」的闸门整套废弃了。"""
    target = three_books[0].id
    _archive(target, client, auth)

    r = client.get(f"/api/books/{target}", headers=_browser(auth))
    assert r.status_code == 200, r.text


def test_归档账套能改口径备忘(client, auth, db, admin_user, three_books):
    """归档**不挡写** —— 与普通账套一模一样。"""
    target = three_books[0].id
    _archive(target, client, auth)

    r = client.put(f"/api/books/{target}", headers=auth,
                   json={"company_name": "公司X", "name": "账套X",
                         "accounting_notes": "改得动"})
    assert r.status_code == 200, r.text


# --------------------------------------------------------------------------
# 管理员授权面板：也要藏，但绝不能顺手把授权改没了
# --------------------------------------------------------------------------


def test_授权面板里普通浏览器看不到归档账套(client, auth, db, admin_user, three_books):
    """「前端任何地方都不显示归档账套」—— 授权矩阵也是前端。

    它列着账套的**名字**，藏了才算数。壳里照旧全部显示。
    """
    target = three_books[0].id
    _archive(target, client, auth)

    browser = client.get("/api/system/books", headers=_browser(auth))
    assert browser.status_code == 200, browser.text
    assert target not in [b["id"] for b in browser.json()]

    shell = client.get("/api/system/books", headers=_shell(auth))
    assert shell.status_code == 200, shell.text
    assert target in [b["id"] for b in shell.json()]


def test_普通浏览器里保存授权不会把归档账套的授权收走(client, auth, db, admin_user,
                                                            plain_user, three_books):
    """**藏起来 ≠ 收回授权。**

    授权是**整份替换**：管理员在普通浏览器里保存时，内部分组里的那几本
    根本没出现在表里、不会随请求送上来 —— 直接替换等于**静默收回**，
    而收回最后一份授权还会**硬删整本账**（连同账、科目、期初一起没。）
    """
    target = three_books[0].id
    _archive(target, client, auth)

    r = client.put(f"/api/system/users/{plain_user.id}/books",
                   headers=_browser(auth),
                   json=[{"book_id": target, "role": "ACCOUNTANT"}])
    assert r.status_code == 200, r.text

    db.expire_all()
    link = db.query(UserBook).filter(
        UserBook.user_id == plain_user.id,
        UserBook.book_id == target).first()
    assert link is not None, "归档账套的授权被静默收走了"
    assert link.role == "ACCOUNTANT"
    assert db.get(Book, target) is not None, "整本账被硬删了"


def test_壳里管理员可以收回归档账套的授权(client, auth, db, admin_user,
                                               plain_user, three_books):
    """藏着是为了**看不到**，不是为了**收回不了**。

    壳里那一本昦显示着，管理员当然要能把它的授权收回去 ——
    否则「藏起来」就变成了一个永远收不掉的授权。
    """
    target = three_books[0].id
    _archive(target, client, auth)
    r = client.put(f"/api/system/users/{plain_user.id}/books", headers=auth,
                   json=[{"book_id": target, "role": "ACCOUNTANT"}])
    assert r.status_code == 200, r.text

    r = client.put(f"/api/system/users/{plain_user.id}/books", headers=_shell(auth),
                   json=[])
    assert r.status_code == 200, r.text

    db.expire_all()
    link = db.query(UserBook).filter(
        UserBook.user_id == plain_user.id,
        UserBook.book_id == target).first()
    assert link is None, "壳里应该能收回授权"


# --------------------------------------------------------------------------
# 壳模式判定
# --------------------------------------------------------------------------


def test_壳模式按UA判定():
    """判据只有一份，且在服务端。"""
    from app.core import shellmode

    class _FakeRequest:
        def __init__(self, ua):
            self.headers = {"user-agent": ua}

    assert shellmode.is_shell_request(_FakeRequest(SHELL_UA)) is True
    assert shellmode.is_shell_request(_FakeRequest(BROWSER_UA)) is False
    assert shellmode.is_shell_request(_FakeRequest("")) is False
    assert shellmode.is_shell_request(None) is False


def test_壳标记两处逐字一致():
    """壳侧与服务端侧是**同一个约定** —— 改一处必须改另一处。"""
    from pathlib import Path

    from app.core import shellmode

    launcher = Path(__file__).resolve().parents[2] / "tools" / "desktop-shell" / "launcher.py"
    assert launcher.exists(), "找不到桌面壳的 launcher.py"
    text = launcher.read_text(encoding="utf-8")
    assert shellmode.SHELL_UA_MARKER in text, (
        "壳侧没有用服务端那个标记 —— 两边对不上，壳模式就永远判不出来")
