"""账套归档。**全局一份，只管界面上的显示。**

**这一版废弃了旧的那套机制**（迁移 0050 引入的那套）：

- 旧的归档记在 ``sys_user_book.archived`` 上 —— **每人每账**。
- 旧的「排序攒够 5 次就自动收起」计数（``archive_hits`` / ``archive_at``）。
- 旧的「连点三次开 10 分钟会话才看得见」手势与那道
  ``ARCHIVE_SESSION_EXPIRED`` 闸门。

**新语义。** 归档是**账套自己的属性**（``book.internal_group``，
见迁移 0077），不是某个人的视图设置：

- 甲把账收起来，乙那边**也**收起来了 —— 全局一份，谁看都一样；
- **放进内置的「内部账套分组」= 归档**（判据只有这一个）；
- **谁看不见它**由**壳模式**决定：普通浏览器里归档账套哪儿都不出现，
  exe 壳里正常显示（见 ``app/core/shellmode.py``）。

**数据侧一律不做区分。** 归档账套在 MCP、报表、数据调用里与普通账套
**一模一样** —— 领导明确要求。**归档不是数据边界，是界面上的隐藏。**

**为什么连「会话」一起废掉。** 旧机制用「会话到期就拒读」把归档账套
挡在数据门外，而跨账套的能力（共享卡）还得专门开一道 ``cross_book_scope``
绕开它 —— 那道例外本身就在说「这个边界站不住」。新机制里归档不挡读，
那道例外自然没有存在的理由，一并删掉。

**时间一律 aware UTC。** 数据库连接会话时区被钉成 UTC
（``app/core/db.py``），用 naive 的 ``utcnow()`` 与库里的值比，
差一次时区转换就是 8 小时。
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Book, UserBook

#: 内置分组的**名字**。六个字，界面上就显示这个。
#:
#: **为什么名字写死在服务端**：它是这个机制的一部分，
#: 前端构建产物里搜不到它 —— 少一个可以随手改的地方。
INTERNAL_GROUP_NAME = "内部账套分组"


def is_archived(book: Book) -> bool:
    """这本账是不是收起来了。**判据只有一份** —— 内部分组归属。

    **为什么只有一个判据。** 「归档」与「在内部账套分组里」是同一件事的
    两种说法（放进那个组 = 归档）。两个列并存就会出现「归档了但不在组里」
    与「在组里但没归档」两种自相矛盾的状态，而这种状态一旦出现，
    「哪些账套不显示」就没有唯一答案了。
    """
    return bool(getattr(book, "internal_group", False))


def visible_books(db: Session, user_id: int, *, shell_mode: bool = False
                  ) -> list[tuple[Book, str, Optional[int]]]:
    """这个用户可见的账套（按生效顺序排好）。

    **第三列是这一行归哪个个人分组**（``sys_user_book.group_id``，可空 =
    未分组）。它跟着授权行走，所以列表、bootstrap 两处的口径天然一致 ——
    个人分组是**每个人各自一份**的布局（见下面分组接口那一段）。

    **归档账套带不带进来，只由 ``shell_mode`` 决定。** 普通浏览器里它们
    **哪儿都不出现**；壳里正常显示。**数据访问不归这里管** —— 一本归档账
    在 MCP、报表、数据调用里与普通账套一模一样。

    ``shell_mode`` 由 ``app/core/shellmode.py`` 按 User-Agent 判定。
    """
    stmt = (
        select(Book, UserBook.role, UserBook.group_id)
        .join(UserBook, UserBook.book_id == Book.id)
        .where(UserBook.user_id == user_id)
    )
    if not shell_mode:
        stmt = stmt.where(Book.internal_group.is_(False))
    stmt = stmt.order_by(
        UserBook.sort_order.asc().nulls_last(), Book.company_name, Book.name
    )
    return list(db.execute(stmt).all())


def archived_books(db: Session, user_id: int) -> list[int]:
    """这个用户**收起来了**的账套 id。**壳模式下列表才带上它们。**

    """
    rows = db.execute(
        select(Book.id)
        .join(UserBook, UserBook.book_id == Book.id)
        .where(UserBook.user_id == user_id, Book.internal_group.is_(True))
    ).all()
    return [int(r[0]) for r in rows]


def set_internal_group(db: Session, book: Book, member: bool) -> bool:
    """把一本账放进内置的「内部账套分组」，或者从里面取出来。

    **返回原来是不是在里面。**

    **全局生效**：这本账对**所有人**都收起来了 —— 放进那个组就是归档，
    而归档是账套自己的属性，不是某个人的视图设置。

    **不做「只对我生效」**：那正是旧机制（每人每账）被否掉的地方。
    """
    was = bool(getattr(book, "internal_group", False))
    book.internal_group = bool(member)
    db.flush()
    return was


__all__ = [
    "INTERNAL_GROUP_NAME",
    "archived_books",
    "is_archived",
    "set_internal_group",
    "visible_books",
]