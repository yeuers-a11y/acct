"""共享卡的**宿主原生能力上下文** —— 插件 SDK 壳的替代品。

**它是什么**：共享卡的业务代码从前跑在插件的 ``ctx`` 上 —— 一个由插件平台
造的窄 SDK：读宿主数据要问它，写插件自己的表也要问它，每次调用各开一次数据
库会话（一次工作台要借还 96 次，见
``docs/共享卡内化与插件平台取舍_20261122.md`` 3.1）。插件平台撤掉后，同一份
业务代码改挂在这个上下文上。

**接口刻意与从前一模一样**：``ctx.data.read(...)``、``ctx.book_list()``、
``ctx.statement.parse(...)`` …… 业务代码那一行都不用改。变的是**实现**：

* 宿主自己的表用 **ORM 模型**直接读写，不再靠「反射插件表 + 拼 SQL」；
* 账务能力直接调 ``app.accounting.capabilities``（宿主自己的函数），不再
  经过 SDK 的准入门；
* **一个请求一个会话** —— 从前每次能力调用各开一次，现在整条请求共用
  请求作用域的那一个会话。

**范围判据一条不少**：账套表按 ``UserBook`` 收窄（跨账套读是「该用户有授权
的全部账套」的子查询，调用方指定不了集合），卡表按 ``owner_user_id``
（归属用户）收窄；主人打开「所有人可见」时，**拥有全部成员账套**的人也能
读到（只读，写仍只认归属用户）。写账套表要 ``book_id`` 并当场校验写权限。
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi import Depends, HTTPException
from sqlalchemy import (and_, any_, column, delete, exists, func, insert, or_,
                        select, tuple_, update, values)
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.accounting import capabilities as caps
from app.core.deps import get_current_user
from app.core.db import get_db
from app.models.sharedcard import (SharedCardAlloc, SharedCardCard,
                                  SharedCardMember, SharedCardRecon,
                                  SharedCardRow, SharedCardRule,
                                  SharedCardStmt)
from app.models.system import SysUser, UserBook

__all__ = ["Ctx", "ctx_dep", "TABLES", "visible_card_clause"]

log = logging.getLogger("cwq.sharedcard")

#: 批量删除按主键分块，避免一条 IN 语句塞进过多绑定参数。
DELETE_BATCH_SIZE = 2000
UPDATE_BATCH_SIZE = 500


class _SkipReconRefresh(Exception):
    """核对组在刷新期间已被撤销/合并 —— 跳过这一组，不把它写回去。"""


def visible_card_clause(user_id: int):
    """「这个用户**能看见**哪些共享卡」的**唯一判据**（一条 SQL 条件）。

    判据只有两条：**卡归他**，或者**主人打开了「所有人可见」且他拥有这张卡的
    全部成员账套**。

    **为什么抽成一个函数。** 这个判据有三个出口：共享卡自己的读作用域
    （:meth:`_Data._scope`）、MCP 的 ``list_fund_sources``（经
    ``sharedcard.service.list_cards``）、以及 ``get_fund_line`` 遇到「这个
    科目登记在共享卡上」时的**自动改道**（``tools/sharedcard.card_for_subject``）。
    从前改道那一处自己写了一份 ``owner_user_id == 我``，于是**别人打开
    「所有人可见」的卡**上，两个出口互相打架：``list_fund_sources`` 只列
    ``shared_card:<id>``（普通账户被成员关系吃掉、不再单列），拿
    ``account:<账套>:<科目>`` 去查却**不改道**，静默回一本账的对账单 ——
    正是改道要避免的「照着半本账下结论」。判据只写一份，三处同时成立。

    参数是**用户 id 而不是用户对象**：判据只认 ``UserBook`` 里的账套集合，
    调用方指定不了集合。
    """
    mine = SharedCardCard.owner_user_id == user_id
    my_books = select(UserBook.book_id).where(UserBook.user_id == user_id)
    # **全局只读查询账号**在 UserBook 里零行，但它能读全部账套 —— 若按
    # my_books 判，「所有人可见」的卡一张都看不到（missing_member 恒真）。
    reads_all_books = exists(
        select(SysUser.id)
        .where(SysUser.id == user_id,
               SysUser.is_readonly_all_books.is_(True)))
    # 没有成员的空卡不外露：一张没有成员的卡没有「全部成员账套」可言。
    #
    # ``correlate`` 必须显式写：这两个子查询**内部就有** ``SharedCardMember``，
    # 它们只能与 ``SharedCardCard`` 相关联。不写的话，外层查询一旦 join 了
    # 成员表（MCP 改道那条就是），SQLAlchemy 的自动关联会把成员表从子查询的
    # FROM 里摘掉，编译期直接报「no FROM clauses」。
    has_member = exists(
        select(SharedCardMember.id)
        .where(SharedCardMember.card_id == SharedCardCard.id)
        .correlate(SharedCardCard))
    missing_member = exists(
        select(SharedCardMember.id)
        .where(
            SharedCardMember.card_id == SharedCardCard.id,
            SharedCardMember.book_id.notin_(my_books))
        .correlate(SharedCardCard))
    shared = and_(SharedCardCard.visible_to_all.is_(True),
                  has_member, or_(reads_all_books, ~missing_member))
    return or_(mine, shared)


#: 共享卡自己的七张表：**表名 → (ORM 模型, 作用域)**。
#:
#: 作用域只有两种，与插件 manifest 里的声明一一对应：
#:
#: * ``user`` —— 卡表。读按 :func:`visible_card_clause`（归我 + 我拥有全部成员
#:   账套的「所有人可见」卡），写由宿主盖上归属。
#: * ``book`` —— 其余六张。一行落在某本账里，读按账套收窄。
TABLES: dict[str, tuple[type, str]] = {
    "sharedcard_card": (SharedCardCard, "user"),
    "sharedcard_member": (SharedCardMember, "book"),
    "sharedcard_rule": (SharedCardRule, "book"),
    "sharedcard_stmt": (SharedCardStmt, "book"),
    "sharedcard_row": (SharedCardRow, "book"),
    "sharedcard_alloc": (SharedCardAlloc, "book"),
    "sharedcard_recon": (SharedCardRecon, "book"),
}

#: 受限过滤 DSL 支持的操作符。刻意没有「原始表达式」这一类入口。
FILTER_OPERATORS = ("eq", "ne", "lt", "lte", "gt", "gte", "in", "like", "is_null")
#: 过滤值允许的标量类型：只能按值过滤，不能拼 SQL。
FILTER_SCALARS = (str, int, float, bool, Decimal)


def _filter_scalar(value):
    if value is None or isinstance(value, FILTER_SCALARS):
        return value
    raise HTTPException(400, "过滤值只能是标量")


def _filter_clauses(model, where, *, max_in: int | None = 200):
    """把 ``where`` 翻译成 SQLAlchemy 条件。

    字段必须是本表真实列，值只能是标量 —— 没有任何拼 SQL 的入口。
    """
    if where is None:
        return []
    if not isinstance(where, dict):
        raise HTTPException(400, "过滤条件必须是对象")
    clauses = []
    for field, condition in where.items():
        if not isinstance(field, str) or field not in model.__table__.c:
            raise HTTPException(400, "过滤字段不存在")
        column = getattr(model, field)
        if isinstance(condition, dict):
            if not condition:
                raise HTTPException(400, "过滤条件不能为空")
            for operator, operand in condition.items():
                if operator not in FILTER_OPERATORS:
                    raise HTTPException(400, "过滤操作符不受支持")
                if operator == "in":
                    if not isinstance(operand, (list, tuple)) or not operand or (max_in is not None and len(operand) > max_in):
                        raise HTTPException(400, "过滤集合无效")
                    vals = [_filter_scalar(item) for item in operand]
                    clauses.append(column == any_(vals) if max_in is None else column.in_(vals))
                elif operator == "like":
                    if not isinstance(operand, str) or len(operand) > 200:
                        raise HTTPException(400, "模糊匹配条件无效")
                    clauses.append(column.like(operand))
                elif operator == "is_null":
                    if not isinstance(operand, bool):
                        raise HTTPException(400, "空值判断条件无效")
                    clauses.append(column.is_(None) if operand else column.isnot(None))
                elif operator == "ne":
                    clauses.append(column != _filter_scalar(operand))
                elif operator == "lt":
                    clauses.append(column < _filter_scalar(operand))
                elif operator == "lte":
                    clauses.append(column <= _filter_scalar(operand))
                elif operator == "gt":
                    clauses.append(column > _filter_scalar(operand))
                elif operator == "gte":
                    clauses.append(column >= _filter_scalar(operand))
                else:
                    clauses.append(column == _filter_scalar(operand))
        else:
            clauses.append(column == _filter_scalar(condition))
    return clauses


def _order_clauses(model, order_by):
    """排序：给的是字段名或「字段 desc」，默认按主键。"""
    if order_by is None:
        return list(model.__table__.primary_key.columns)
    if isinstance(order_by, str):
        order_by = [order_by]
    if not isinstance(order_by, (list, tuple)) or not order_by:
        raise HTTPException(400, "排序字段无效")
    columns = []
    for item in order_by:
        if not isinstance(item, str):
            raise HTTPException(400, "排序字段无效")
        field, _, direction = item.strip().partition(" ")
        if field not in model.__table__.c:
            raise HTTPException(400, "排序字段不存在")
        direction = (direction or "asc").strip().lower()
        if direction not in ("asc", "desc"):
            raise HTTPException(400, "排序方向无效")
        column = getattr(model, field)
        columns.append(column.desc() if direction == "desc" else column.asc())
    return columns


def _row_dict(model, obj) -> dict:
    """一行 → 字典（键是列名，与从前插件 SDK 返回的形状一致）。"""
    return {c.name: getattr(obj, c.name) for c in model.__table__.columns}


def _write(db: Session, run, *, autocommit: bool = True):
    """执行一条写语句并提交（或 flush）；**失败先回滚，再原样抛**。

    为什么不是「回滚 + 拼一句中文 400」：旧写法把 ``str(exc)`` 拼进提示，
    而 SQLAlchemy 的异常文本里带着 ``[SQL: ...]`` 与 ``[parameters: {...}]``
    —— 调用方的输入与库的结构一起回显出去。更要紧的是**回滚这一步本身**：
    事务一旦被数据库判为 aborted，后面任何清理动作都会再撞一次 25P02，
    于是真正的错误被一个 500 盖掉（原件还会留在磁盘上）。

    现在只管回滚；错误交给 ``app/main.py`` 的 ``DBAPIError`` 处理器 ——
    它按 sqlstate 出中文提示并且已经脱敏。
    """
    try:
        result = run()
        if autocommit:
            db.commit()
        else:
            db.flush()
        return result
    except Exception:
        db.rollback()
        raise


class _Data:
    """``ctx.data`` —— 共享卡自己那七张表的读写。

    **范围永远由宿主定**：过滤条件只能在宿主给的范围内**再收窄**，收不宽。
    """

    def __init__(self, ctx: "Ctx"):
        self._ctx = ctx

    def _table(self, name: str):
        entry = TABLES.get(name)
        if entry is None:
            raise HTTPException(403, "只能访问共享卡自己的表")
        return entry

    def _scope(self, model, scope, book_id, across_books: bool, write: bool = False):
        """账套表的范围条件 —— **范围永远由宿主定**。

        单账套：``book_id == ?``；跨账套：``book_id IN (该用户有授权的账套)``。

        **为什么跨账套用子查询而不是把 id 列表传进来**：调用方要是能指定
        「要读哪几本账」，那它就能指定「要读哪几本账」—— 范围就成了调用方的
        选择，授权检查也就没了。子查询把集合锁死在 ``UserBook`` 上。
        """
        db = self._ctx.db
        user = self._ctx.user
        if scope == "book":
            if across_books:
                # 全局只读查询账号在 UserBook 里零行但可读全部账套（仅限读操作）。
                if not write and bool(getattr(user, "is_readonly_all_books", False)):
                    from sqlalchemy import true as _sql_true
                    return _sql_true()
                return model.book_id.in_(
                    select(UserBook.book_id).where(UserBook.user_id == user.id))
            if type(book_id) is not int:
                raise HTTPException(400, "账套表需要 book_id")
            # **走宿主的账套能力，别直接碰 ``get_my_book``**：能力那边开着
            # 「跨账套作用域」—— 归档（账套被收起来）只是**界面上的隐藏**，
            # 不是数据边界。共享卡天生横跨好几本账，其中一本被收着不该让
            # 整张卡打不开；直接调 ``get_my_book`` 会撞上会话闸门。
            caps.book_read(db, user, book_id)
            return model.book_id == book_id
        if across_books:
            raise HTTPException(400, "用户作用域表没有账套范围，不能跨账套读取")
        if book_id is not None:
            raise HTTPException(400, "用户作用域表不能指定 book_id")
        # **读**放行「所有人可见」的卡，**写**仍只认归属用户 —— 见
        # :func:`visible_card_clause`（那条判据只写一份，MCP 的改道也用它）。
        if model is SharedCardCard and not write:
            return visible_card_clause(user.id)
        return model.owner_user_id == user.id

    def read(self, name: str, *, book_id=None, limit=100, offset=0, where=None,
             order_by=None, across_books=False) -> list[dict]:
        """读共享卡自己的一张表的一页。

        ``limit`` 夹在 1..500；``where`` 只支持受限过滤；``order_by`` 默认按主键。
        """
        model, scope = self._table(name)
        db = self._ctx.db
        stmt = select(model)
        stmt = stmt.where(self._scope(model, scope, book_id, across_books))
        stmt = stmt.where(*_filter_clauses(model, where))
        stmt = stmt.order_by(*_order_clauses(model, order_by))
        stmt = stmt.offset(max(0, int(offset))).limit(max(1, min(int(limit), 500)))
        return [_row_dict(model, obj) for obj in db.scalars(stmt).all()]

    def read_bulk(self, name: str, *, book_id=None, where=None,
                  order_by=None, across_books=False, columns=None) -> list[dict]:
        """宿主内部批量直读（无 500 行 OFFSET 分页、无 200 项 IN 上限，直接列映射避免 ORM 水化）。

        范围鉴权仍严格走 ``_scope()``，与 :meth:`read` 100% 一致。
        """
        model, scope = self._table(name)
        db = self._ctx.db
        if columns:
            cols = [getattr(model, c) for c in columns]
        else:
            cols = list(model.__table__.columns)
        stmt = select(*cols)
        stmt = stmt.where(self._scope(model, scope, book_id, across_books))
        stmt = stmt.where(*_filter_clauses(model, where, max_in=None))
        if order_by is not None:
            stmt = stmt.order_by(*_order_clauses(model, order_by))
        return [dict(row) for row in db.execute(stmt).mappings().all()]

    def read_active_recon(self, card_id: int, *, include_history_all: bool = False) -> list[dict]:
        """单次读取共享卡核对记录，跳过全部 CLAIM（必要时也跳过已撤销 HISTORY）。"""
        db = self._ctx.db
        scope_cond = self._scope(SharedCardRecon, "book", None, True)
        cols = list(SharedCardRecon.__table__.columns)
        if include_history_all:
            cond = and_(
                scope_cond,
                SharedCardRecon.card_id == int(card_id),
                SharedCardRecon.kind.in_(("GROUP", "HISTORY", "OWNER")),
            )
        else:
            active_keys = (
                select(SharedCardRecon.group_key)
                .where(
                    scope_cond,
                    SharedCardRecon.card_id == int(card_id),
                    SharedCardRecon.kind == "GROUP",
                )
            )
            cond = and_(
                scope_cond,
                SharedCardRecon.card_id == int(card_id),
                or_(
                    SharedCardRecon.kind.in_(("GROUP", "OWNER")),
                    and_(
                        SharedCardRecon.kind == "HISTORY",
                        SharedCardRecon.group_key.in_(active_keys),
                    ),
                ),
            )
        stmt = select(*cols).where(cond).order_by(SharedCardRecon.id.asc())
        return [dict(row) for row in db.execute(stmt).mappings().all()]

    def read_claimed_ids(self, card_id: int, *, column: str) -> set[int]:
        """单次索引扫描取已占用的 entry_id 或 bank_row_id 集合（跳过 HISTORY JSONB）。"""
        if column not in ("entry_id", "bank_row_id"):
            raise HTTPException(400, "不支持的占用列")
        col = getattr(SharedCardRecon, column)
        db = self._ctx.db
        scope_cond = self._scope(SharedCardRecon, "book", None, True)
        stmt = select(col).where(
            scope_cond,
            SharedCardRecon.card_id == int(card_id),
            SharedCardRecon.kind == "CLAIM",
            col.isnot(None),
        ).distinct()
        return {int(v) for v in db.scalars(stmt).all() if v is not None}

    def bank_date_span(self, card_id: int) -> tuple[int, object, object]:
        """单条聚合 SQL 获取该卡银行流水条数及起止日期（ledger_line 快路径用）。"""
        db = self._ctx.db
        row_scope = self._scope(SharedCardRow, "book", None, True)
        stmt_scope = self._scope(SharedCardStmt, "book", None, True)
        stmt = (
            select(
                func.count(SharedCardRow.id),
                func.min(SharedCardRow.tx_date),
                func.max(SharedCardRow.tx_date),
            )
            .join(SharedCardStmt, SharedCardStmt.id == SharedCardRow.stmt_id)
            .where(row_scope, stmt_scope, SharedCardStmt.card_id == int(card_id))
        )
        cnt, min_d, max_d = db.execute(stmt).one()
        return int(cnt or 0), min_d, max_d

    def count(self, name: str, *, book_id=None, where=None, across_books=False) -> int:
        """符合条件的行数。与 :meth:`read` 用同一套受限过滤条件。"""
        model, scope = self._table(name)
        db = self._ctx.db
        stmt = select(func.count()).select_from(model)
        stmt = stmt.where(self._scope(model, scope, book_id, across_books))
        stmt = stmt.where(*_filter_clauses(model, where))
        return int(db.scalar(stmt) or 0)

    def insert(self, name: str, values: dict, *, book_id=None) -> dict:
        """插入一行。**账套表必须点名 book_id**，归属用户由宿主盖上。"""
        model, scope = self._table(name)
        db = self._ctx.db
        user = self._ctx.user
        if scope == "book":
            if type(book_id) is not int:
                raise HTTPException(400, "账套表需要 book_id")
            caps.book_write(db, user, book_id)
        if not isinstance(values, dict) or set(values) - set(model.__table__.c.keys()) \
                or ("book_id" in values and values["book_id"] != book_id):
            raise HTTPException(400, "数据字段或账套不合法")
        record = dict(values)
        if scope == "book":
            record["book_id"] = book_id
        else:
            record["owner_user_id"] = self._stamp_owner(record, user)
        result = _write(db, lambda: db.execute(
            insert(model).values(**record).returning(*model.__table__.columns)
        ).mappings().one(), autocommit=self._ctx._autocommit)
        return dict(result)

    def insert_many(self, name: str, values_list: list, *, book_id=None) -> list[dict]:
        """批量插入 —— **整批同一个事务**。

        一份对账单动辄上千行流水，逐行插入既慢，又留下半批脏数据 —— 用户看到
        的是「插了一半」，而他以为这是一次操作。错误信息要指到**第几行**。
        """
        model, scope = self._table(name)
        db = self._ctx.db
        user = self._ctx.user
        if scope == "book":
            if type(book_id) is not int:
                raise HTTPException(400, "账套表需要 book_id")
            caps.book_write(db, user, book_id)
        if not isinstance(values_list, list) or not values_list:
            raise HTTPException(400, "批量插入至少需要一行")
        if len(values_list) > 20000:
            raise HTTPException(400, "一次最多插入 20000 行")
        columns = set(model.__table__.c.keys())
        records = []
        for index, values in enumerate(values_list, 1):
            if not isinstance(values, dict) or not values \
                    or set(values) - columns \
                    or ("book_id" in values and values["book_id"] != book_id):
                raise HTTPException(400, f"第 {index} 行的数据字段或账套不合法")
            record = dict(values)
            if scope == "book":
                record["book_id"] = book_id
            else:
                record["owner_user_id"] = self._stamp_owner(record, user)
            records.append(record)
        try:
            inserted = db.execute(
                insert(model).values(records).returning(*model.__table__.columns)).mappings().all()
            if self._ctx._autocommit:
                db.commit()
            else:
                db.flush()
        except DBAPIError:
            # **不要把 ``str(exc)`` 拼进提示。** SQLAlchemy 的异常文本里带着
            # ``[SQL: ...]`` 与 ``[parameters: {...}]`` —— 用户的输入、库的
            # 结构一起回显给调用方。回滚后原样抛出，交给 ``app/main.py`` 的
            # ``DBAPIError`` 处理器按 sqlstate 出中文提示（那条路已经脱敏）。
            db.rollback()
            raise
        return [dict(row) for row in inserted]

    def top_up_recon_group(self, name: str, *, header_book_id: int,
                           history_book_id: int, history_id: int,
                           claims: list[dict], payload: dict) -> None:
        """补流水：**插占用行 + 更新 HISTORY 快照放在同一个事务里**。

        分两个事务的旧写法会留下「占用已落、快照没更新」的半组 —— 被占用的
        流水行再也连不进其它组，而回执报的还是成功。HISTORY 更新影响 0 行
        （组已被并发撤销/合并）时整笔回滚并 409。
        """
        model, scope = self._table(name)
        db = self._ctx.db
        user = self._ctx.user
        caps.book_write(db, user, header_book_id)
        caps.book_write(db, user, history_book_id)
        columns = set(model.__table__.c.keys())
        records = []
        for index, values in enumerate(claims, 1):
            if not isinstance(values, dict) or not values \
                    or set(values) - columns \
                    or ("book_id" in values and values["book_id"] != header_book_id):
                raise HTTPException(400, f"第 {index} 行的数据字段或账套不合法")
            record = dict(values)
            record["book_id"] = header_book_id
            records.append(record)
        try:
            db.execute(insert(model).values(records))
            stmt = update(model).where(model.id == int(history_id))
            stmt = stmt.where(self._scope(model, scope, int(history_book_id),
                                          False, write=True))
            if db.execute(stmt.values(payload=payload)).rowcount != 1:
                db.rollback()
                raise HTTPException(
                    409, "这个核对组已撤销或发生变化，请刷新后重选。")
            if self._ctx._autocommit:
                db.commit()
            else:
                db.flush()
        except HTTPException:
            db.rollback()
            raise
        except DBAPIError:
            db.rollback()
            raise

    def update(self, name: str, ident: int, values: dict, *, book_id=None) -> dict:
        """更新一行。不能改主键、账套或归属用户。"""
        model, scope = self._table(name)
        db = self._ctx.db
        user = self._ctx.user
        if scope == "book":
            if type(book_id) is not int:
                raise HTTPException(400, "账套表需要 book_id")
            caps.book_write(db, user, book_id)
        if "id" not in model.__table__.c or not isinstance(values, dict) or not values \
                or set(values) - set(model.__table__.c.keys()) \
                or set(values) & {"id", "book_id", "owner_user_id"}:
            raise HTTPException(400, "更新字段不合法，不能修改主键、账套或归属用户")
        write_values = dict(values)
        if name in ("sharedcard_card", "sharedcard_stmt") and "updated_at" not in write_values:
            write_values["updated_at"] = func.clock_timestamp()
        stmt = update(model).where(model.id == ident)
        stmt = stmt.where(self._scope(model, scope, book_id, False, write=True))

        def _do_update():
            res = db.execute(stmt.values(**write_values))
            if res.rowcount > 0:
                if name in ("sharedcard_recon", "sharedcard_alloc", "sharedcard_member", "sharedcard_rule"):
                    card_subq = select(model.card_id).where(model.id == ident).scalar_subquery()
                    db.execute(
                        update(SharedCardCard)
                        .where(SharedCardCard.id == card_subq)
                        .values(updated_at=func.clock_timestamp())
                    )
                elif name == "sharedcard_row":
                    stmt_subq = select(model.stmt_id).where(model.id == ident).scalar_subquery()
                    db.execute(
                        update(SharedCardStmt)
                        .where(SharedCardStmt.id == stmt_subq)
                        .values(updated_at=func.clock_timestamp())
                    )
            return res

        result = _write(db, _do_update, autocommit=self._ctx._autocommit)
        return {"updated": result.rowcount}

    def delete(self, name: str, ident: int, *, book_id=None) -> dict:
        """删一行。"""
        model, scope = self._table(name)
        db = self._ctx.db
        user = self._ctx.user
        if scope == "book":
            if type(book_id) is not int:
                raise HTTPException(400, "账套表需要 book_id")
            caps.book_write(db, user, book_id)
        if "id" not in model.__table__.c:
            raise HTTPException(400, "此表要求 id 主键")
        stmt = delete(model).where(model.id == ident)
        stmt = stmt.where(self._scope(model, scope, book_id, False, write=True))
        result = _write(db, lambda: db.execute(stmt), autocommit=self._ctx._autocommit)
        return {"deleted": result.rowcount}

    def delete_many(self, name: str, idents: list[int], *, book_id=None) -> dict:
        """批量删同一账套的多行，整批一个事务。

        逐行删上千条流水会发上千次 DELETE；这里按主键分块，但仍在一个
        ``_write`` 事务里执行。权限和范围继续由宿主判：单本账先校验写权限，
        删除语句再带 :meth:`_scope`，不能借一批 id 越过账套边界。
        """
        model, scope = self._table(name)
        db = self._ctx.db
        user = self._ctx.user
        if scope == "book":
            if type(book_id) is not int:
                raise HTTPException(400, "账套表需要 book_id")
            caps.book_write(db, user, book_id)
        if "id" not in model.__table__.c:
            raise HTTPException(400, "此表要求 id 主键")
        unique = sorted({int(ident) for ident in idents})
        if not unique:
            return {"deleted": 0}

        def _do_delete() -> int:
            deleted = 0
            for start in range(0, len(unique), DELETE_BATCH_SIZE):
                chunk = unique[start:start + DELETE_BATCH_SIZE]
                stmt = delete(model).where(model.id.in_(chunk))
                stmt = stmt.where(
                    self._scope(model, scope, book_id, False, write=True))
                deleted += db.execute(stmt).rowcount
            return deleted

        result = _write(
            db, _do_delete, autocommit=self._ctx._autocommit)
        return {"deleted": result}

    def update_many(self, name: str, updates: list[dict], *, book_id=None) -> dict:
        """按主键批量更新同一账套的多行，整批一个事务。

        每一行必须是 ``{"id": ..., 列名: 值, ...}``，且各行列集合一致。
        值通过 ``UPDATE ... FROM (VALUES ...)`` 一次写入；不修改主键、
        账套或归属用户，范围仍由 :meth:`_scope` 限定。

        流水行更新后，父对账单的 ``updated_at`` 只刷新一次 —— 逐行更新
        原实现会额外对同一份对账单重复写 N 次时间戳。
        """
        model, scope = self._table(name)
        db = self._ctx.db
        user = self._ctx.user
        if scope == "book":
            if type(book_id) is not int:
                raise HTTPException(400, "账套表需要 book_id")
            caps.book_write(db, user, book_id)
        if "id" not in model.__table__.c:
            raise HTTPException(400, "此表要求 id 主键")
        if not isinstance(updates, list) or not updates:
            raise HTTPException(400, "批量更新至少需要一行")
        if len(updates) > 20000:
            raise HTTPException(400, "一次最多更新 20000 行")
        allowed = set(model.__table__.c.keys())
        forbidden = {"id", "book_id", "owner_user_id"}
        records: list[tuple[int, dict[str, Any]]] = []
        keys: list[str] | None = None
        seen: set[int] = set()
        for index, item in enumerate(updates, 1):
            if not isinstance(item, dict) or "id" not in item:
                raise HTTPException(400, f"第 {index} 行缺少主键")
            ident = int(item["id"])
            if ident in seen:
                raise HTTPException(400, f"第 {index} 行的主键重复")
            seen.add(ident)
            payload = {key: value for key, value in item.items() if key != "id"}
            if not payload or set(payload) - allowed or set(payload) & forbidden:
                raise HTTPException(400, f"第 {index} 行的更新字段不合法")
            current_keys = sorted(payload)
            if keys is None:
                keys = current_keys
            elif current_keys != keys:
                raise HTTPException(400, "批量更新的各行字段集合必须一致")
            records.append((ident, payload))
        assert keys is not None

        def _do_update() -> int:
            updated = 0
            touched_statements: set[int] = set()
            for start in range(0, len(records), UPDATE_BATCH_SIZE):
                chunk = records[start:start + UPDATE_BATCH_SIZE]
                pending = values(
                    column("id", model.__table__.c.id.type),
                    *(column(key, model.__table__.c[key].type) for key in keys),
                    name="updates",
                ).data([
                    (ident, *(payload[key] for key in keys))
                    for ident, payload in chunk
                ])
                returning = [model.id]
                if name == "sharedcard_row":
                    returning.append(SharedCardRow.stmt_id)
                stmt = (
                    update(model)
                    .where(model.id == pending.c.id)
                    .where(
                        self._scope(model, scope, book_id, False, write=True))
                    .values({
                        key: pending.c[key]
                        for key in keys
                    })
                    .returning(*returning)
                    .execution_options(synchronize_session=False)
                )
                rows = db.execute(stmt).mappings().all()
                updated += len(rows)
                if name == "sharedcard_row":
                    touched_statements.update(
                        int(row["stmt_id"]) for row in rows)
            if touched_statements:
                db.execute(
                    update(SharedCardStmt)
                    .where(
                        SharedCardStmt.id.in_(sorted(touched_statements)),
                        SharedCardStmt.book_id == book_id,
                    )
                    .values(updated_at=func.clock_timestamp())
                )
            return updated

        result = _write(
            db, _do_update, autocommit=self._ctx._autocommit)
        return {"updated": result}

    def replace_recon_groups(
        self,
        delete_headers: list[tuple[int, int]],
        values_list: list[dict],
        *,
        book_id: int,
    ) -> list[dict]:
        """在同一事务里原子替换若干核对组（删旧 GROUP 头并级联清旧 CLAIM，插新组与新 CLAIM）。

        - 旧组的 HISTORY 行原样保留（审计证据只追加不删），仅移除 GROUP 头行；
        - 若任一待替换的旧 GROUP 头已不存在（并发被撤销/合并），立即回滚并 409；
        - 若新 CLAIM 撞唯一约束（23505），整笔回滚，旧组丝毫无损。
        """
        model, scope = self._table("sharedcard_recon")
        db = self._ctx.db
        user = self._ctx.user
        if not delete_headers:
            raise HTTPException(400, "至少需要指定一个待合并的核对组")
        if type(book_id) is not int:
            raise HTTPException(400, "账套表需要 book_id")
        if not isinstance(values_list, list) or not values_list:
            raise HTTPException(400, "批量插入至少需要一行")
        if len(values_list) > 20000:
            raise HTTPException(400, "一次最多插入 20000 行")

        # 写权限一次性校验：涉及到的全部旧组落点账套 + 新组落点账套都要有写权限。
        checked_books: set[int] = set()
        delete_keys: list[tuple[int, int]] = []
        for hid, hbook in delete_headers:
            if type(hbook) is not int:
                raise HTTPException(400, "待合并核对组的账套不合法")
            delete_keys.append((int(hid), hbook))
            if hbook not in checked_books:
                caps.book_write(db, user, hbook)
                checked_books.add(hbook)
        if book_id not in checked_books:
            caps.book_write(db, user, book_id)
        delete_keys.sort()
        if len(set(delete_keys)) != len(delete_keys):
            db.rollback()
            raise HTTPException(409, "待合并的核对组已撤销或发生变化，请刷新后重选。")

        columns = set(model.__table__.c.keys())
        records = []
        for index, values in enumerate(values_list, 1):
            if not isinstance(values, dict) or not values \
                    or set(values) - columns \
                    or ("book_id" in values and values["book_id"] != book_id):
                raise HTTPException(400, f"第 {index} 行的数据字段或账套不合法")
            record = dict(values)
            record["book_id"] = book_id
            records.append(record)

        try:
            removed = 0
            for start in range(0, len(delete_keys), DELETE_BATCH_SIZE):
                chunk = delete_keys[start:start + DELETE_BATCH_SIZE]
                removed += len(db.execute(
                    delete(model)
                    .where(
                        tuple_(model.id, model.book_id).in_(chunk),
                        model.kind == "GROUP",
                    )
                    .returning(model.id)
                ).all())
            if removed != len(delete_keys):
                db.rollback()
                raise HTTPException(409, "待合并的核对组已撤销或发生变化，请刷新后重选。")
            inserted = db.execute(
                insert(model).values(records).returning(*model.__table__.columns)
            ).mappings().all()
            if self._ctx._autocommit:
                db.commit()
            else:
                db.flush()
        except HTTPException:
            raise
        except DBAPIError:
            db.rollback()
            raise
        return [dict(row) for row in inserted]

    def maintain_recon_groups(self, card_id: int, *, dissolves: list[dict],
                              refreshes: list[dict]) -> None:
        """随读维护核对组：解散失效组、刷新幸存组的快照与分录占用（单事务）。

        这是系统按当前账簿重算的维护动作，不是用户发起的手工写操作：不要求
        调用者对每本账都有写权限，但仍限定在用户有权读到的账套范围内。
        被解散的组只删 ``GROUP`` 头（同时级联释放 ``CLAIM``），``HISTORY``
        仍然留档，与手工撤销同一口径。
        """
        model, scope = self._table("sharedcard_recon")
        db = self._ctx.db
        scoped = self._scope(model, scope, None, True, write=True)
        card_id = int(card_id)
        try:
            dissolve_keys = sorted({
                (int(item["header_id"]), int(item["header_book_id"]),
                 str(item["group_key"]))
                for item in dissolves
            })
            for start in range(0, len(dissolve_keys), DELETE_BATCH_SIZE):
                chunk = dissolve_keys[start:start + DELETE_BATCH_SIZE]
                db.execute(
                    delete(model).where(
                        tuple_(model.id, model.book_id, model.group_key).in_(
                            chunk),
                        model.kind == "GROUP",
                        model.card_id == card_id,
                        scoped,
                    )
                )
            refresh_keys = sorted({
                (int(item["header_id"]), int(item["header_book_id"]),
                 str(item["group_key"]))
                for item in refreshes
            })
            valid_headers = set()
            for start in range(0, len(refresh_keys), UPDATE_BATCH_SIZE):
                chunk = refresh_keys[start:start + UPDATE_BATCH_SIZE]
                valid_headers.update({
                    (int(row_id), int(book_id), str(group_key))
                    for row_id, book_id, group_key in db.execute(
                        select(model.id, model.book_id, model.group_key)
                        .where(
                            tuple_(model.id, model.book_id, model.group_key).in_(
                                chunk),
                            model.kind == "GROUP",
                            model.card_id == card_id,
                            scoped,
                        )
                        .order_by(model.id)
                    ).all()
                })
            for item in refreshes:
                header_key = (
                    int(item["header_id"]),
                    int(item["header_book_id"]),
                    str(item["group_key"]),
                )
                try:
                    with db.begin_nested():
                        if header_key not in valid_headers:
                            raise _SkipReconRefresh()
                        result = db.execute(
                            update(model).where(
                                model.id == int(item["history_id"]),
                                model.book_id == int(item["history_book_id"]),
                                model.group_key == item["group_key"],
                                model.kind == "HISTORY",
                                model.card_id == card_id,
                                scoped,
                            ).values(payload=item["payload"])
                        )
                        if result.rowcount != 1:
                            raise _SkipReconRefresh()
                        db.execute(
                            delete(model).where(
                                model.card_id == card_id,
                                model.kind == "CLAIM",
                                model.root_id == int(item["root_id"]),
                                model.entry_id.isnot(None),
                                scoped,
                            )
                        )
                        entry_ids = [int(eid) for eid in item.get("entry_ids") or []]
                        if entry_ids:
                            rows = [{
                                "id": -int(uuid4().hex[:13], 16),
                                "book_id": int(item["header_book_id"]),
                                "card_id": card_id,
                                "kind": "CLAIM",
                                "group_key": item["group_key"],
                                "root_id": int(item["root_id"]),
                                "bank_row_id": None,
                                "entry_id": eid,
                                "payload": {},
                            } for eid in entry_ids]
                            db.execute(insert(model).values(rows))
                except _SkipReconRefresh:
                    continue
                except DBAPIError:
                    # 分录已被别的组占用（或并发变化）：这一组也不能再维持，
                    # 在同一个事务里解散，组内占用随 GROUP 头级联释放。
                    db.execute(
                        delete(model).where(
                            model.id == int(item["header_id"]),
                            model.book_id == int(item["header_book_id"]),
                            model.kind == "GROUP",
                            model.group_key == item["group_key"],
                            model.card_id == card_id,
                            scoped,
                        )
                    )
            if self._ctx._autocommit:
                db.commit()
            else:
                db.flush()
        except Exception:
            db.rollback()
            raise

    @staticmethod
    def _stamp_owner(record: dict, user) -> int:
        """用户作用域表的归属列 —— **宿主说了算**。

        调用方给的值一律不作数：写进去的行归**当前用户**。给别人的 id 那是
        算错了或者想越权 —— 直接拒掉，不静默改写（静默改写会让调用方以为它
        写成功了）。
        """
        given = record.get("owner_user_id")
        if given is not None:
            if type(given) is not int or given != int(user.id):
                raise HTTPException(400, "不能指定行的归属用户")
        return int(user.id)


class _Statement:
    """``ctx.statement`` —— 对账单原件：解析、清单、删除。"""

    def __init__(self, ctx: "Ctx"):
        self._ctx = ctx

    def parse(self, data: bytes, *, book_id=None, column_mapping=None):
        return caps.statement_parse(self._ctx.db, self._ctx.user, data,
                                    book_id=book_id, column_mapping=column_mapping)

    def read(self, book_id: int):
        return caps.statement_read(self._ctx.db, self._ctx.user, book_id)

    def delete(self, relative_path: str, *, book_id=None, defer=False):
        if defer and not self._ctx._autocommit:
            path = caps.statement_delete_path(
                self._ctx.db, self._ctx.user, relative_path, book_id=book_id)
            from app.bankstatement import storage as bs_storage

            self._ctx.after_commit(lambda: bs_storage.delete(path))
            return {"deleted": True}
        return caps.statement_delete(self._ctx.db, self._ctx.user, relative_path,
                                     book_id=book_id)


class Ctx:
    """一次请求里的共享卡能力上下文。"""

    def __init__(self, db: Session, user: SysUser, *, autocommit: bool = True):
        self.db = db
        self.user = user
        self._autocommit = bool(autocommit)
        self._after_commit = []
        self.data = _Data(self)
        self.statement = _Statement(self)
        # 请求作用域的备忘。**不是跨请求缓存** —— 用户可见的数字必须实时
        # （见「业务数据不允许显示过期内容」那条口径）。这里只解决同一个
        # 请求里「同一张表被不同层各要一遍」的重复读。
        self._subject_memo: dict[tuple[int, int], list] = {}
        self._period_memo: dict[int, list] = {}
        self._engine_memo: dict[tuple[int, bool], object] = {}
        self._book_list_memo: list[dict] | None = None

    def after_commit(self, callback) -> None:
        """把不可回滚的副作用排到数据库提交成功之后。"""
        if self._autocommit:
            callback()
        else:
            self._after_commit.append(callback)

    def on_rollback(self, callback) -> None:
        """登记只在请求事务回滚时执行的清理；自动提交模式没有可回滚的外层事务。"""
        if not self._autocommit:
            from app.core.hooks import rollback_cleanup
            rollback_cleanup(self.db, callback)

    def commit(self) -> None:
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            self._after_commit.clear()
            raise
        callbacks, self._after_commit = self._after_commit, []
        for callback in callbacks:
            try:
                callback()
            except Exception:  # noqa: BLE001 - 业务已提交，清理失败不能伪装成回滚
                log.exception("共享卡提交后的文件清理失败")

    def rollback(self) -> None:
        self.db.rollback()
        self._after_commit.clear()

    def _subject_rows(self, book_id: int, year: int | None = None):
        """本请求内的年度科目表（ORM 行），按 (账套, 年度) 只查一次。

        为什么要有它：共享卡工作台按「账套 × 年度」循环，同一张 1,400 行的
        科目表会被 ``subject_read`` 与 ``detail_ledger_read`` 各要一遍 ——
        实测每个组合被加载 3 遍（``detail_ledger_read`` 内部的
        ``detail_ledger`` 还会再来一遍）。答案其实是同一张表。
        """
        from app.accounting.years import resolve_year
        from app.ledger.queries import subject_tree

        book = caps._book(self.db, self.user, book_id)
        resolved = int(resolve_year(self.db, book, year))
        key = (int(book.id), resolved)
        rows = self._subject_memo.get(key)
        if rows is None:
            rows = subject_tree(self.db, book.id, resolved)
            self._subject_memo[key] = rows
        return int(book.id), rows

    def _ledger_engine(self, book_id: int, include_unposted: bool):
        from app.ledger.engine import LedgerEngine

        key = (int(book_id), bool(include_unposted))
        eng = self._engine_memo.get(key)
        if eng is None:
            eng = LedgerEngine.for_ledger(self.db, int(book_id), bool(include_unposted))
            self._engine_memo[key] = eng
        return eng

    def entries_for_recon(self, entry_ids: list[int], allowed_book_ids: set[int],
                          voucher_ids: list[int] | None = None) -> dict[int, dict]:
        """单条 SQL 批量拉取核对组涉及分录的实时字段。

        改凭证会删掉旧分录、重新插入新分录（旧分录 id 随之消失），所以除了
        快照里记下的分录 id，还要按这些分录所属的凭证把**当前分录**一并读回来：
        核对组据此判断「差额变没变」，没变就把快照迁到新分录上。
        """
        from app.models.accounting import Entry, Subject, Voucher
        from app.models.book import Period

        entry_ids = [int(eid) for eid in (entry_ids or [])]
        voucher_ids = [int(vid) for vid in (voucher_ids or []) if vid is not None]
        if (not entry_ids and not voucher_ids) or not allowed_book_ids:
            return {}
        authorized_books = set(
            caps._books(self.db, self.user, allowed_book_ids))
        if not authorized_books:
            return {}
        conditions = []
        if entry_ids:
            conditions.append(Entry.id == any_(entry_ids))
        if voucher_ids:
            conditions.append(Entry.voucher_id == any_(voucher_ids))
        stmt = (
            select(
                Entry.id,
                Entry.book_id,
                Entry.voucher_id,
                Entry.line_no,
                Voucher.voucher_no,
                Voucher.voucher_date,
                Voucher.status,
                Period.year,
                Period.month,
                Subject.code,
                Entry.amount,
                Entry.direction,
                Entry.summary,
            )
            .join(Voucher, Voucher.id == Entry.voucher_id)
            .join(Period, Period.id == Voucher.period_id)
            .join(Subject, Subject.id == Entry.subject_id)
            .where(
                or_(*conditions),
                Entry.book_id == any_(list(authorized_books)),
            )
        )
        out: dict[int, dict] = {}
        for row in self.db.execute(stmt).all():
            (eid, bid, vid, line_no, vno, vdate, vstatus, yr, mo,
             scode, amt, direction, summary) = row
            amount_cents = None
            if amt is not None:
                number = Decimal(str(amt))
                if number.is_finite() and number * 100 == (number * 100).to_integral_value():
                    amount_cents = int(number * 100)
            out[int(eid)] = {
                "id": int(eid),
                "book_id": int(bid),
                "voucher_id": int(vid),
                "line_no": int(line_no or 0),
                "voucher_no": vno or "",
                "voucher_date": vdate.isoformat() if vdate is not None else "",
                "voucher_status": vstatus,
                "period": f"{int(yr):04d}-{int(mo):02d}",
                "subject_code": scode or "",
                "amount": amt,
                "amount_cents": amount_cents,
                "direction": direction,
                "summary": summary or "",
            }
        return out

    def entry_book_ids(self, entry_ids: list[int], allowed_book_ids: set[int]) -> set[int]:
        """单条 SQL 查询这批分录属于哪些已授权账套，供 link() 走 only_book 窄路径。"""
        from app.models.accounting import Entry

        if not entry_ids or not allowed_book_ids:
            return set()
        stmt = select(Entry.book_id).where(
            Entry.id == any_(list(entry_ids)),
            Entry.book_id == any_(list(allowed_book_ids)),
        ).distinct()
        return {int(bid) for bid in self.db.scalars(stmt).all() if bid is not None}

    def batch_books_and_years(self, book_ids: list[int]) -> tuple[dict[int, int], dict[int, int]]:
        """1 条 SQL 批量取一组已授权账套的「当前在记年度 + data_version」。"""
        from app.models.accounting import Voucher
        from app.models.book import Book, Period

        bids = list(dict.fromkeys(int(b) for b in book_ids))
        if not bids:
            return {}, {}
        active_sub = (
            select(Period.book_id.label("bid"), func.max(Period.year).label("max_year"))
            .join(Voucher, Voucher.period_id == Period.id)
            .where(Period.book_id == any_(bids))
            .group_by(Period.book_id)
            .subquery()
        )
        rows = self.db.execute(
            select(
                Book.id,
                func.coalesce(active_sub.c.max_year, Book.start_year),
                func.coalesce(Book.data_version, 0),
            )
            .outerjoin(active_sub, active_sub.c.bid == Book.id)
            .where(Book.id == any_(bids))
        ).all()
        years: dict[int, int] = {}
        versions: dict[int, int] = {}
        for bid, yr, dv in rows:
            b = int(bid)
            years[b] = int(yr)
            versions[b] = int(dv or 0)
        return years, versions

    def card_version_fingerprint(
        self,
        card_id: int,
        book_ids: list[int],
        *,
        include_books: bool = True,
    ) -> tuple | None:
        """单条聚合 SQL 构造某张共享卡 + 其可见成员账套的严格版本指纹。

        不读 SharedCardRecon.payload JSONB：由 ``_Data.update`` 在改写备注等
        原地更新时顺手递增 ``SharedCardCard.updated_at`` / ``SharedCardStmt.updated_at``，
        新建/删除则触发 ``count(*)`` / ``max(id)`` 变化。
        """
        from app.models.book import Book, Period, PeriodDataVersion

        cid = int(card_id)
        bids = sorted({int(b) for b in book_ids})

        card_row = self.db.execute(
            select(
                SharedCardCard.updated_at,
                SharedCardCard.owner_user_id,
                SharedCardCard.visible_to_all,
            ).where(SharedCardCard.id == cid)
        ).first()
        if card_row is None:
            return None

        # Merge aggregates across the child tables into 1 SQL via scalar columns.
        cols = [
            select(func.count(SharedCardMember.id)).where(SharedCardMember.card_id == cid).scalar_subquery(),
            select(func.coalesce(func.max(SharedCardMember.id), 0)).where(SharedCardMember.card_id == cid).scalar_subquery(),
            select(func.max(SharedCardMember.updated_at)).where(SharedCardMember.card_id == cid).scalar_subquery(),
            select(func.count(SharedCardStmt.id)).where(SharedCardStmt.card_id == cid).scalar_subquery(),
            select(func.coalesce(func.max(SharedCardStmt.id), 0)).where(SharedCardStmt.card_id == cid).scalar_subquery(),
            select(func.max(SharedCardStmt.updated_at)).where(SharedCardStmt.card_id == cid).scalar_subquery(),
            select(func.count(SharedCardRow.id)).join(SharedCardStmt, SharedCardStmt.id == SharedCardRow.stmt_id).where(SharedCardStmt.card_id == cid).scalar_subquery(),
            select(func.coalesce(func.max(SharedCardRow.id), 0)).join(SharedCardStmt, SharedCardStmt.id == SharedCardRow.stmt_id).where(SharedCardStmt.card_id == cid).scalar_subquery(),
            select(func.count(SharedCardAlloc.id)).where(SharedCardAlloc.card_id == cid).scalar_subquery(),
            select(func.coalesce(func.max(SharedCardAlloc.id), 0)).where(SharedCardAlloc.card_id == cid).scalar_subquery(),
            select(func.max(SharedCardAlloc.updated_at)).where(SharedCardAlloc.card_id == cid).scalar_subquery(),
            select(func.count(SharedCardRecon.id)).where(SharedCardRecon.card_id == cid).scalar_subquery(),
            select(func.coalesce(func.max(SharedCardRecon.id), 0)).where(SharedCardRecon.card_id == cid).scalar_subquery(),
        ]
        if include_books and bids:
            cols.extend([
                select(func.count(Book.id)).where(Book.id == any_(bids)).scalar_subquery(),
                select(func.coalesce(func.sum(func.coalesce(Book.data_version, 0)), 0)).where(Book.id == any_(bids)).scalar_subquery(),
                select(func.coalesce(func.max(func.coalesce(Book.data_version, 0)), 0)).where(Book.id == any_(bids)).scalar_subquery(),
                select(func.coalesce(func.sum(func.coalesce(Book.openings_version, 0)), 0)).where(Book.id == any_(bids)).scalar_subquery(),
                select(func.count(PeriodDataVersion.period_id)).join(Period, Period.id == PeriodDataVersion.period_id).where(Period.book_id == any_(bids)).scalar_subquery(),
                select(func.coalesce(func.sum(PeriodDataVersion.data_version), 0)).join(Period, Period.id == PeriodDataVersion.period_id).where(Period.book_id == any_(bids)).scalar_subquery(),
                select(func.coalesce(func.max(PeriodDataVersion.data_version), 0)).join(Period, Period.id == PeriodDataVersion.period_id).where(Period.book_id == any_(bids)).scalar_subquery(),
                select(func.count(Period.id)).where(Period.book_id == any_(bids)).scalar_subquery(),
                select(func.coalesce(func.max(Period.id), 0)).where(Period.book_id == any_(bids)).scalar_subquery(),
            ])
        agg = self.db.execute(select(*cols)).first()
        agg_vals = tuple(
            v.isoformat() if hasattr(v, "isoformat") else (int(v) if isinstance(v, (int, Decimal)) else v)
            for v in (agg or ())
        )
        card_sig = (
            card_row[0].isoformat() if card_row[0] is not None else None,
            int(card_row[1]) if card_row[1] is not None else None,
            bool(card_row[2]),
        )
        return (cid, tuple(bids), card_sig, agg_vals)

    def batch_live_ledger(
        self,
        visible_books: list[dict],
        members: list[dict],
        query_labels: list[str],
        *,
        only_book: int | None = None,
    ) -> tuple[list[dict], list[dict], list[dict]]:
        """批量计算工作台全部成员账套的账面分录与叶子余额锚点。

        将 N 账套 × M 年度的循环（原 ~200 SQL）压成：
        授权/账套校验 + 1 条 Period + 1 条 SubjectCatalog + 1 条 Entry，
        以及每个可命中账套复用的 LedgerEngine（带进程内移动缓存）。
        """
        from collections import defaultdict

        from app.ledger.catalog import get_year_catalogs_batch
        from app.ledger.queries import ZERO, EntryRow, _entry_stmt
        from app.models.accounting import Entry, Voucher
        from app.models.book import Period

        def _err_detail(exc: HTTPException) -> str:
            detail = exc.detail
            return detail if isinstance(detail, str) else str(detail)

        entries: list[dict] = []
        leaf_anchors: list[dict] = []
        errors: list[dict] = []

        target_books = [
            book for book in visible_books
            if only_book is None or int(book["id"]) == int(only_book)
        ]
        if not target_books or not query_labels:
            return entries, leaf_anchors, errors

        authorized_books: list[dict] = []
        book_objs: dict[int, Any] = {}
        caps._books(
            self.db, self.user, [int(book["id"]) for book in target_books])
        for book in target_books:
            bid = int(book["id"])
            try:
                book_objs[bid] = caps._book(self.db, self.user, bid)
                authorized_books.append(book)
            except HTTPException as exc:
                errors.append({"book_id": bid, "error": _err_detail(exc)})
        if not authorized_books:
            return entries, leaf_anchors, errors

        auth_bids = [int(b["id"]) for b in authorized_books]
        periods_by_book: dict[int, list[Period]] = defaultdict(list)
        all_periods = self.db.scalars(
            select(Period).where(Period.book_id == any_(auth_bids)).order_by(Period.book_id, Period.ord)
        ).all()
        for p in all_periods:
            periods_by_book[int(p.book_id)].append(p)
        for bid, plist in periods_by_book.items():
            # 同时回填 self._period_memo 供同请求后续阶段零 SQL 复用。
            self._period_memo.setdefault(
                bid,
                [
                    {
                        "id": p.id, "year": p.year, "month": p.month, "ord": p.ord,
                        "locked": bool(p.locked),
                        "closed_at": p.closed_at.isoformat() if p.closed_at else "",
                    }
                    for p in plist
                ],
            )

        query_years = sorted({int(m[:4]) for m in query_labels})
        needed_pairs: list[tuple[int, int]] = []
        book_year_plans: dict[tuple[int, int], tuple[list[str], Period, Period, list[Period], list[str]]] = {}
        for book in authorized_books:
            bid = int(book["id"])
            plist = periods_by_book.get(bid, [])
            by_month = {f"{int(p.year):04d}-{int(p.month):02d}": p for p in plist}
            if plist:
                first = plist[0]
                book.update(start_year=int(first.year), start_month=int(first.month))
            roots = sorted({str(m["subject_code"]) for m in members if int(m["book_id"]) == bid})
            roots = [c for c in roots if not any(c != other and c.startswith(other) for other in roots)]
            for yr in query_years:
                wanted = [label for label in query_labels if label.startswith(str(yr)) and label in by_month]
                if not wanted:
                    continue
                from_p = by_month[wanted[0]]
                to_p = by_month[wanted[-1]]
                if from_p.ord > to_p.ord:
                    errors.append({"book_id": bid, "year": yr, "error": "起始期间不能晚于结束期间"})
                    continue
                range_periods = [p for p in plist if from_p.ord <= p.ord <= to_p.ord]
                if not range_periods:
                    errors.append({"book_id": bid, "year": yr, "error": "所选期间范围内没有会计期间"})
                    continue
                needed_pairs.append((bid, yr))
                book_year_plans[(bid, yr)] = (wanted, from_p, to_p, range_periods, roots)

        if not needed_pairs:
            return entries, leaf_anchors, errors

        versions = {bid: int(getattr(bobj, "data_version", 0) or 0) for bid, bobj in book_objs.items()}
        catalogs = get_year_catalogs_batch(self.db, needed_pairs, versions=versions)

        # 按账套收集全部目标叶子科目 ID 与止期上界，统一预热引擎与 1 条分录查询。
        book_leaf_ids: dict[int, set[int]] = defaultdict(set)
        book_max_ord: dict[int, int] = {}
        year_leaves: dict[tuple[int, int], list[Any]] = {}
        entry_filters = []
        valid_book_years: set[tuple[int, int]] = set()
        for book in authorized_books:
            bid = int(book["id"])
            for yr in query_years:
                plan = book_year_plans.get((bid, yr))
                if plan is None:
                    continue
                wanted, from_p, to_p, range_periods, roots = plan
                cat = catalogs.get((bid, yr))
                leaf_items = (
                    [s for s in cat.items if s.is_leaf and any(s.code.startswith(code) for code in roots)]
                    if cat is not None else []
                )
                if not leaf_items:
                    errors.append({"book_id": bid, "year": yr, "error": "登记范围没有可读的末级科目"})
                    continue
                year_leaves[(bid, yr)] = leaf_items
                valid_book_years.add((bid, yr))
                lids = [int(s.id) for s in leaf_items]
                book_leaf_ids[bid].update(lids)
                book_max_ord[bid] = max(book_max_ord.get(bid, 0), int(to_p.ord))
                entry_filters.append(
                    and_(
                        Entry.book_id == bid,
                        Entry.subject_id == any_(lids),
                        Entry.period_ord >= int(from_p.ord),
                        Entry.period_ord <= int(to_p.ord),
                    )
                )

        if not valid_book_years:
            return entries, leaf_anchors, errors

        engines: dict[int, Any] = {}
        for bid, lids in book_leaf_ids.items():
            eng = self._ledger_engine(bid, True)
            eng.compute(sorted(lids), book_max_ord[bid])
            engines[bid] = eng

        entries_by_sid_ord: dict[tuple[int, int], list[EntryRow]] = defaultdict(list)
        if entry_filters:
            erows = self.db.execute(
                select(
                    Entry.subject_id, Entry.period_ord, Entry.amount,
                    Entry.direction, Entry.summary,
                    Voucher.id, Voucher.voucher_no, Voucher.voucher_date, Voucher.status,
                    Entry.id.label("entry_id"),
                )
                .join(Voucher, Voucher.id == Entry.voucher_id)
                .where(or_(*entry_filters))
                .order_by(Entry.period_ord, Voucher.voucher_date, Voucher.voucher_no, Entry.line_no)
            ).tuples().all()
            for r in erows:
                sid, p_ord, amt, direction, summary, vid, vno, vdate, vstatus, eid = r
                entries_by_sid_ord[(int(sid), int(p_ord))].append(
                    EntryRow(int(sid), int(p_ord), amt, direction, summary, int(vid), vno, vdate, vstatus, int(eid))
                )

        for book in authorized_books:
            bid = int(book["id"])
            eng = engines.get(bid)
            if eng is None:
                continue
            for yr in query_years:
                if (bid, yr) not in valid_book_years:
                    continue
                wanted, from_p, _to_p, range_periods, roots = book_year_plans[(bid, yr)]
                leaf_items = year_leaves[(bid, yr)]
                leaf_codes = [s.code for s in leaf_items]
                yr_leaf_anchors: list[dict] = []
                for s in leaf_items:
                    opening_val = eng.opening(int(s.id), int(from_p.ord))
                    running = opening_val
                    idx = 0  # OPENING 占第 0 行
                    for p in range_periods:
                        month_label = f"{int(p.year):04d}-{int(p.month):02d}"
                        m_debit = ZERO
                        m_credit = ZERO
                        prev_running = running
                        for erow in entries_by_sid_ord.get((int(s.id), int(p.ord)), ()):
                            idx += 1
                            debit = erow.amount if erow.direction == "DEBIT" else ZERO
                            credit = erow.amount if erow.direction == "CREDIT" else ZERO
                            m_debit += debit
                            m_credit += credit
                            running += debit - credit
                            side = "DEBIT" if debit and not credit else "CREDIT" if credit and not debit else "UNKNOWN"
                            amount = debit if side == "DEBIT" else credit if side == "CREDIT" else None
                            entries.append({
                                "id": -(len(entries) + 1),
                                "book_id": bid,
                                "voucher_id": erow.voucher_id,
                                "voucher_no": erow.voucher_no or "",
                                "voucher_date": erow.voucher_date.isoformat(),
                                "voucher_status": erow.voucher_status,
                                "entry_id": erow.entry_id,
                                "year": yr,
                                "month": int(p.month),
                                "period": month_label,
                                "subject_code": s.code,
                                "subject_name": s.name,
                                "summary": erow.summary or "",
                                "direction": side,
                                "amount": amount,
                                "line_no": idx,
                                "reference_ok": False,
                            })
                        idx += 1  # MONTH_TOTAL 行
                        yr_leaf_anchors.append({
                            "book_id": bid,
                            "subject_code": s.code,
                            "month": month_label,
                            "opening": prev_running,
                            "debit": m_debit,
                            "credit": m_credit,
                            "closing": running,
                            "status": "OK",
                        })
                        idx += 1  # YTD_TOTAL 行
                for root in roots:
                    expected = [c for c in leaf_codes if c.startswith(root)]
                    for month in wanted:
                        parts = [a for a in yr_leaf_anchors if a["month"] == month and a["subject_code"].startswith(root)]
                        if len(parts) != len(expected) or not parts:
                            continue
                        leaf_anchors.append({
                            "book_id": bid,
                            "subject_code": root,
                            "month": month,
                            "status": "OK",
                            "opening": sum((a["opening"] for a in parts), ZERO),
                            "debit": sum((a["debit"] for a in parts), ZERO),
                            "credit": sum((a["credit"] for a in parts), ZERO),
                            "closing": sum((a["closing"] for a in parts), ZERO),
                        })
        return entries, leaf_anchors, errors

    def batch_period_subject_movements(
        self,
        book_ids: list[int],
        codes_by_book: dict[int, list[str]],
        months: list[tuple[int, int]],
        *,
        year: int | None = None,
    ) -> tuple[
        dict[int, int],
        dict[tuple[int, int, int], int],
        dict[tuple[int, int], Any],
        dict[tuple[int, int, int, int], tuple[Decimal, Decimal]],
    ]:
        """批量查询多账套 × 多科目的区间借贷发生额（含未过账凭证，替代 balance 里的 N×M ledger_read）。"""
        from collections import defaultdict

        from app.ledger.catalog import get_year_catalogs_batch
        from app.models.accounting import Entry
        from app.models.book import Book, Period

        ZERO = Decimal("0")
        unique_bids = list(dict.fromkeys(int(b) for b in book_ids))
        caps._books(self.db, self.user, unique_bids)
        for bid in unique_bids:
            caps._book(self.db, self.user, bid)
        if not unique_bids:
            return {}, {}, {}, {}

        if year is None:
            book_years, versions = self.batch_books_and_years(unique_bids)
        else:
            book_years = {bid: int(year) for bid in unique_bids}
            versions = {
                int(bid): int(dv or 0)
                for bid, dv in self.db.execute(
                    select(Book.id, Book.data_version).where(Book.id == any_(unique_bids))
                ).all()
            }

        period_by_ym: dict[tuple[int, int, int], int] = {}
        period_ord_of: dict[tuple[int, int, int], int] = {}
        ord_to_ym: dict[tuple[int, int], tuple[int, int]] = {}
        if months:
            prows = self.db.execute(
                select(Period.id, Period.book_id, Period.year, Period.month, Period.ord)
                .where(Period.book_id == any_(unique_bids))
            ).all()
            for pid, bid, py, pm, pord in prows:
                key = (int(bid), int(py), int(pm))
                period_by_ym[key] = int(pid)
                period_ord_of[key] = int(pord)
                ord_to_ym[(int(bid), int(pord))] = (int(py), int(pm))

        month_years = {int(my) for my, _mm in months}
        needed_pairs: list[tuple[int, int]] = []
        for bid in unique_bids:
            needed_pairs.append((bid, book_years[bid]))
            for my in month_years:
                needed_pairs.append((bid, my))
        catalogs = get_year_catalogs_batch(self.db, needed_pairs, versions=versions)

        def _subtree_ids(cat, root_id: int) -> set[int]:
            out: set[int] = {root_id}
            stack = [root_id]
            while stack:
                cur = stack.pop()
                for child in cat.children_by_parent.get(cur, ()):
                    cid = int(child.id)
                    if cid not in out:
                        out.add(cid)
                        stack.append(cid)
            return out

        query_bids: set[int] = set()
        query_ords: set[int] = set()
        all_subtree_ids: set[int] = set()
        # (bid, sid, p_ord) -> list of target_sid
        sid_targets: dict[tuple[int, int, int], list[int]] = defaultdict(list)

        for bid in unique_bids:
            by = book_years[bid]
            cat_book = catalogs.get((bid, by))
            if cat_book is None:
                continue
            for code in codes_by_book.get(bid, []):
                subj = cat_book.by_code.get(code)
                if subj is None:
                    continue
                target_sid = int(subj.id)
                for my, mm in months:
                    pord = period_ord_of.get((bid, int(my), int(mm)))
                    if pord is None:
                        continue
                    cat_m = catalogs.get((bid, int(my)))
                    if cat_m is None or target_sid not in cat_m.by_id:
                        continue
                    sub_ids = _subtree_ids(cat_m, target_sid)
                    query_bids.add(bid)
                    query_ords.add(pord)
                    all_subtree_ids.update(sub_ids)
                    for child_sid in sub_ids:
                        sid_targets[(bid, child_sid, pord)].append(target_sid)

        movements: dict[tuple[int, int, int, int], list[Decimal]] = {}
        if query_bids and query_ords and all_subtree_ids:
            agg_rows = self.db.execute(
                select(
                    Entry.book_id,
                    Entry.period_ord,
                    Entry.subject_id,
                    Entry.direction,
                    func.coalesce(func.sum(Entry.amount), 0),
                )
                .where(
                    Entry.book_id == any_(sorted(query_bids)),
                    Entry.period_ord == any_(sorted(query_ords)),
                    Entry.subject_id == any_(sorted(all_subtree_ids)),
                )
                .group_by(Entry.book_id, Entry.period_ord, Entry.subject_id, Entry.direction)
            ).all()
            for bid, pord, sid, direction, amt in agg_rows:
                b = int(bid)
                po = int(pord)
                s = int(sid)
                ym = ord_to_ym.get((b, po))
                if ym is None:
                    continue
                val = Decimal(amt or 0)
                for target_sid in sid_targets.get((b, s, po), ()):
                    bucket = movements.setdefault((b, ym[0], ym[1], target_sid), [ZERO, ZERO])
                    if direction == "DEBIT":
                        bucket[0] += val
                    elif direction == "CREDIT":
                        bucket[1] += val

        return (
            book_years,
            period_by_ym,
            catalogs,
            {k: (v[0], v[1]) for k, v in movements.items()},
        )

    # -- 账套与用户 --------------------------------------------------------
    def user_read(self) -> dict:
        return caps.user_read(self.db, self.user)

    def book_read(self, book_id: int) -> dict:
        return caps.book_read(self.db, self.user, book_id)

    def book_list(self) -> list[dict]:
        """当前请求内的账套授权快照；返回浅拷贝，调用方改动不会污染备忘。"""
        if self._book_list_memo is None:
            self._book_list_memo = caps.book_list(self.db, self.user)
        return [dict(book) for book in self._book_list_memo]

    def book_write(self, book_id: int) -> dict:
        return caps.book_write(self.db, self.user, book_id)

    # -- 账簿 --------------------------------------------------------------
    def ledger_read(self, book_id: int, period_id: int, *, include_unposted: bool = False):
        return caps.ledger_read(self.db, self.user, book_id, period_id,
                                include_unposted=include_unposted)

    def detail_ledger_read(self, book_id: int, subject_codes: list[str],
                           from_period_id: int, to_period_id: int, *,
                           include_unposted: bool = True):
        from app.models.book import Period

        # 明细账按**止期那一年的**科目表解析编码 —— 把备忘里那份传下去，
        # 别让它在里层再整表读一遍；同时按 (book_id, include_unposted) 复用 LedgerEngine。
        to_period = self.db.get(Period, to_period_id)
        subjects = (self._subject_rows(book_id, to_period.year)[1]
                    if to_period is not None else None)
        eng = self._ledger_engine(book_id, include_unposted)
        return caps.detail_ledger_read(self.db, self.user, book_id, subject_codes,
                                       from_period_id, to_period_id,
                                       include_unposted=include_unposted,
                                       subjects=subjects, eng=eng)

    def period_list(self, book_id: int):
        # 同一张卡里 ``period_list(bid)`` 每个账套会被要两遍（算月份标签一次、
        # 取期间 id 一次）。期间表在一次请求里不会变。
        rows = self._period_memo.get(book_id)
        if rows is None:
            rows = caps.period_list(self.db, self.user, book_id)
            self._period_memo[book_id] = rows
        return rows

    def subject_read(self, book_id: int, year: int | None = None):
        bid, rows = self._subject_rows(book_id, year)
        return caps.subject_read(self.db, self.user, bid, year, rows=rows)

    def entry_match(self, book_id: int, subject_codes: list[str], rows: list[dict], *,
                    date_from: str | None = None, date_to: str | None = None,
                    primary_days: int | None = None, review_days: int | None = None):
        return caps.entry_match(self.db, self.user, book_id, subject_codes, rows,
                                date_from=date_from, date_to=date_to,
                                primary_days=primary_days, review_days=review_days)

    # -- 其它 --------------------------------------------------------------
    def upload_read(self, file, *, limit=None):
        return caps.upload_read(self.db, self.user, file, limit=limit)

    def export_xlsx(self, filename: str, columns: list[dict] | None = None,
                    rows: list[dict] | None = None,
                    sheet_name: str = "Sheet1", fund_line: dict | None = None):
        return caps.export_xlsx(filename, columns=columns, rows=rows,
                                sheet_name=sheet_name, fund_line=fund_line)

    def audit_write(self, action: str):
        """写一条审计。**只含标识与结果**，不含源码、凭据或整份名单。"""
        from app.accounting.audit_helper import log

        if not isinstance(action, str) or not action or len(action) > 32:
            raise HTTPException(400, "审计事件标识无效")
        log(self.db, action="sharedcard." + action, entity="sharedcard",
            entity_id=action[:64], user=self.user)
        if self._autocommit:
            self.db.commit()
        else:
            self.db.flush()


def ctx_dep(db: Session = Depends(get_db),
            user: SysUser = Depends(get_current_user)) -> Iterator[Ctx]:
    """请求作用域的上下文。

    **顺带做授权**：共享卡是「管理员逐个授权」的（插件时代 ``access_default``
    是 ``none``）。插件平台撤掉后，这道门由宿主自己守 —— 没授权的人拿到
    404，不是 403：让他知道「共享卡这个功能存在」没有意义。
    """
    from app.sharedcard.access import require_sharedcard_access

    require_sharedcard_access(db, user)
    ctx = Ctx(db, user, autocommit=False)
    try:
        yield ctx
    except Exception:
        ctx.rollback()
        raise
    else:
        ctx.commit()
