"""账套磁贴的**分组**（每人一份）。

**这条线守的是什么。**

分组是**每个人的工作台布局**：甲把星悦荟那几本放进「自营」，乙根本没这个组。
所以它落在用户维度上（`sys_user_book_group` + `sys_user_book.group_id`），
不落在 `book` 上 —— 写进 book 就成了「甲分一下，乙的页面跟着变」。

**组内序号不在后端算。** 序号是「这一组里的第几本」，它跟着**当前顺序**走，
而拖动磁贴时顺序先在前端本地变 —— 后端此刻给的序号会立刻变旧。
所以后端只给「这本账归哪一组」，序号由前端按同一份顺序算
（`frontend/src/utils/bookGroups.js`），磁贴与顶栏下拉共用它。

这里钉的是**归属与隔离**：
  · 分组只属于一个人，列别人的组要看不见；
  · 别人的组 id 拿来改自己的账，要被挡；
  · 删组只是整理工作台，**账套一本都不少**（回到「未分组」）；
  · 只读账号也能管自己的分组（个人布局，与磁贴排序同一类）。
"""
from __future__ import annotations

from app.models import UserBook, UserBookGroup


def _mk_group(client, headers, name: str):
    r = client.post("/api/books/groups", headers=headers, json={"name": name})
    assert r.status_code == 201, r.text
    return r.json()


def test_新建分组_出现在列表里(client, auth):
    g = _mk_group(client, auth, "自营")
    assert g["name"] == "自营"
    r = client.get("/api/books/groups", headers=auth)
    assert r.status_code == 200, r.text
    names = [x["name"] for x in r.json()]
    assert "自营" in names, names


def test_同名分组不给建(client, auth):
    _mk_group(client, auth, "自营")
    r = client.post("/api/books/groups", headers=auth, json={"name": "自营"})
    assert r.status_code == 400, r.text


def test_组名不能为空(client, auth):
    r = client.post("/api/books/groups", headers=auth, json={"name": "   "})
    assert r.status_code == 400, r.text


def test_分组路径的越界编号返回422(client, auth):
    requests = (
        lambda: client.put(
            "/api/books/groups/2147483648",
            headers=auth, json={"name": "越界分组"}),
        lambda: client.delete(
            "/api/books/groups/2147483648", headers=auth),
    )
    failures = []
    for call in requests:
        r = call()
        if r.status_code != 422:
            failures.append(f"{r.status_code}: {r.text}")
    assert not failures, "越界账套分组编号没有在请求层被拒：" + "；".join(failures)


def test_改组名(client, auth):
    g = _mk_group(client, auth, "自营")
    r = client.put(f"/api/books/groups/{g['id']}", headers=auth,
                   json={"name": "自营（改）"})
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "自营（改）"
    names = [x["name"] for x in client.get("/api/books/groups", headers=auth).json()]
    assert names == ["自营（改）"], names


def test_删组_账套一本都不少(client, db, auth, book):
    """删组是整理工作台，不是删账。

    少了这条，界面上「删掉一个分组」就等于把组里的账套从列表里抹掉了。
    """
    g = _mk_group(client, auth, "自营")
    r = client.put("/api/books/group", headers=auth,
                   json={"book_id": book.id, "group_id": g["id"]})
    assert r.status_code == 200, r.text

    r = client.delete(f"/api/books/groups/{g['id']}", headers=auth)
    assert r.status_code == 200, r.text

    db.expire_all()
    link = db.query(UserBook).filter(
        UserBook.book_id == book.id, UserBook.role == "OWNER").one()
    assert link.group_id is None, "删组之后这本账还挂在那个组上"
    books = client.get("/api/books", headers=auth).json()
    assert any(b["id"] == book.id for b in books), "删组把账套从列表里抹掉了"


def test_换组_列表行带着组号(client, auth, book):
    g = _mk_group(client, auth, "自营")
    r = client.put("/api/books/group", headers=auth,
                   json={"book_id": book.id, "group_id": g["id"]})
    assert r.status_code == 200, r.text
    rows = client.get("/api/books", headers=auth).json()
    row = next(b for b in rows if b["id"] == book.id)
    assert row["group_id"] == g["id"], row


def test_未分组的账套_组号是空(client, auth, book):
    rows = client.get("/api/books", headers=auth).json()
    row = next(b for b in rows if b["id"] == book.id)
    assert row["group_id"] is None, row


def test_取回未分组_把账套放回未分组(client, auth, book):
    g = _mk_group(client, auth, "自营")
    client.put("/api/books/group", headers=auth,
               json={"book_id": book.id, "group_id": g["id"]})
    r = client.put("/api/books/group", headers=auth,
                   json={"book_id": book.id, "group_id": None})
    assert r.status_code == 200, r.text
    rows = client.get("/api/books", headers=auth).json()
    row = next(b for b in rows if b["id"] == book.id)
    assert row["group_id"] is None, row


def test_分组是各自的_看不见别人的组(client, db, plain_user, plain_auth, auth):
    """甲的组不是乙的组 —— 甲分一下，乙的页面不许跟着变。"""
    mine = _mk_group(client, plain_auth, "乙的组")
    names = [x["name"] for x in client.get("/api/books/groups", headers=auth).json()]
    assert "乙的组" not in names, names
    assert mine["id"] not in [x["id"] for x in
                              client.get("/api/books/groups", headers=auth).json()]


def test_别人的组_id_改不动(client, plain_auth, auth, book):
    g = _mk_group(client, plain_auth, "乙的组")
    r = client.put(f"/api/books/groups/{g['id']}", headers=auth,
                   json={"name": "抢过来"})
    assert r.status_code == 404, r.text
    r = client.delete(f"/api/books/groups/{g['id']}", headers=auth)
    assert r.status_code == 404, r.text
    # 也不许把甲自己的账塞进乙的组
    r = client.put("/api/books/group", headers=auth,
                   json={"book_id": book.id, "group_id": g["id"]})
    assert r.status_code == 404, r.text


def test_不能给别人的账套换组(client, db, plain_user, plain_auth, auth, book):
    """账套 id 是不是自己的，一样要验。"""
    g = _mk_group(client, plain_auth, "乙的组")
    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="VIEWER"))
    db.commit()
    r = client.put("/api/books/group", headers=plain_auth,
                   json={"book_id": book.id, "group_id": g["id"]})
    assert r.status_code == 200, r.text
    # 管理员这一行没被动过
    db.expire_all()
    owner_row = db.query(UserBook).filter(
        UserBook.book_id == book.id, UserBook.role == "OWNER").one()
    assert owner_row.group_id is None, "管理员那一行被别人的请求改了"


def test_只读账号也能管自己的分组(client, db, plain_user, plain_auth, book):
    """个人布局与账务权限无关 —— 与磁贴排序（`/api/books/order`）同一口径。"""
    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="VIEWER"))
    db.commit()
    r = client.post("/api/books/groups", headers=plain_auth, json={"name": "我的组"})
    assert r.status_code == 201, r.text
    g = r.json()
    r = client.put("/api/books/group", headers=plain_auth,
                   json={"book_id": book.id, "group_id": g["id"]})
    assert r.status_code == 200, r.text


def test_启动上下文里带着分组(client, auth, book):
    """bootstrap 是一次拿全的东西：账套、分组、当前期间都在这一份里。

    **这条是踩过坑才写的**：分组那一版把账套行从二元组改成三元组，
    bootstrap 里两处解包漏改了一处 —— 页面一进去就 500，
    而账号列表接口那一路是好的（两处口径不同，只坏了一处）。
    """
    g = _mk_group(client, auth, "自营")
    client.put("/api/books/group", headers=auth,
               json={"book_id": book.id, "group_id": g["id"]})
    r = client.get("/api/bootstrap", headers=auth)
    assert r.status_code == 200, r.text
    data = r.json()
    assert [x["name"] for x in data["groups"]] == ["自营"], data.get("groups")
    row = next(b for b in data["books"] if b["id"] == book.id)
    assert row["group_id"] == g["id"], row


def test_库里那一列与外键都在(db):
    """分组这一列由**迁移**建，且是 `SET NULL`：删组不带走账套。"""
    from sqlalchemy import text

    cols = {r[0] for r in db.execute(text(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = 'sys_user_book'")).all()}
    assert "group_id" in cols, "sys_user_book 上没有 group_id 这一列"
    act = db.execute(text(
        "SELECT confdeltype::text FROM pg_constraint "
        "WHERE conrelid = 'sys_user_book'::regclass "
        "AND conname = 'fk_sys_user_book_group'")).scalar()
    assert act == "n", f"外键的删除动作是 {act!r}，该是 SET NULL（n）"
    tables = {r[0] for r in db.execute(text(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_name = 'sys_user_book_group'")).all()}
    assert tables, "sys_user_book_group 这张表没建出来"


def test_组名也走文本守卫(db, plain_user):
    """组名是用户自己填的自由文本 —— 脏字符不许进库。

    漏了这一道，组名里的坏字符会一路带到磁贴标题、顶栏下拉的组标题，
    最后卡在导出件上（与账套名、科目名同一类事故）。
    """
    from app.models.system import UserBookGroup as G

    g = G(user_id=plain_user.id, name="带\x00的组", sort_order=0)
    db.add(g)
    db.flush()
    db.refresh(g)
    assert "\x00" not in g.name, repr(g.name)
    db.rollback()
