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

from decimal import Decimal

from fastapi import Depends, HTTPException
from sqlalchemy import and_, any_, delete, exists, func, insert, or_, select, update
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
        stmt = update(model).where(model.id == ident)
        stmt = stmt.where(self._scope(model, scope, book_id, False, write=True))
        result = _write(db, lambda: db.execute(stmt.values(**values)), autocommit=self._ctx._autocommit)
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
        for _hid, hbook in delete_headers:
            if type(hbook) is not int:
                raise HTTPException(400, "待合并核对组的账套不合法")
            if hbook not in checked_books:
                caps.book_write(db, user, hbook)
                checked_books.add(hbook)
        if book_id not in checked_books:
            caps.book_write(db, user, book_id)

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
            for hid, hbook in delete_headers:
                stmt = (
                    delete(model)
                    .where(model.id == int(hid))
                    .where(model.kind == "GROUP")
                    .where(self._scope(model, scope, int(hbook), False))
                )
                res = db.execute(stmt)
                if res.rowcount != 1:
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

    def delete(self, relative_path: str, *, book_id=None):
        return caps.statement_delete(self._ctx.db, self._ctx.user, relative_path,
                                     book_id=book_id)


class Ctx:
    """一次请求里的共享卡能力上下文。"""

    def __init__(self, db: Session, user: SysUser, *, autocommit: bool = True):
        self.db = db
        self.user = user
        self._autocommit = bool(autocommit)
        self.data = _Data(self)
        self.statement = _Statement(self)
        # 请求作用域的备忘。**不是跨请求缓存** —— 用户可见的数字必须实时
        # （见「业务数据不允许显示过期内容」那条口径）。这里只解决同一个
        # 请求里「同一张表被不同层各要一遍」的重复读。
        self._subject_memo: dict[tuple[int, int], list] = {}
        self._period_memo: dict[int, list] = {}
        self._engine_memo: dict[tuple[int, bool], object] = {}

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

    def entries_for_stale_check(self, entry_ids: list[int], allowed_book_ids: set[int]) -> dict[int, dict]:
        """单条 SQL 批量拉取核对组涉及分录的实时字段，用于 voucher_links 的 stale 校验（替代 276 条明细账 SQL）。"""
        from app.models.accounting import Entry, Subject, Voucher
        from app.models.book import Period

        if not entry_ids or not allowed_book_ids:
            return {}
        authorized_books: set[int] = set()
        for bid in allowed_book_ids:
            try:
                caps._book(self.db, self.user, int(bid))
                authorized_books.add(int(bid))
            except HTTPException:
                continue
        if not authorized_books:
            return {}
        stmt = (
            select(
                Entry.id,
                Entry.book_id,
                Entry.voucher_id,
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
                Entry.id == any_(list(entry_ids)),
                Entry.book_id == any_(list(authorized_books)),
            )
        )
        out: dict[int, dict] = {}
        for row in self.db.execute(stmt).all():
            eid, bid, vid, vno, vdate, vstatus, yr, mo, scode, amt, direction, summary = row
            out[int(eid)] = {
                "id": int(eid),
                "book_id": int(bid),
                "voucher_id": int(vid),
                "voucher_no": vno or "",
                "voucher_date": vdate.isoformat() if vdate is not None else "",
                "voucher_status": vstatus,
                "period": f"{int(yr):04d}-{int(mo):02d}",
                "subject_code": scode or "",
                "amount": amt,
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

    # -- 账套与用户 --------------------------------------------------------
    def user_read(self) -> dict:
        return caps.user_read(self.db, self.user)

    def book_read(self, book_id: int) -> dict:
        return caps.book_read(self.db, self.user, book_id)

    def book_list(self) -> list[dict]:
        return caps.book_list(self.db, self.user)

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


def ctx_dep(db: Session = Depends(get_db),
            user: SysUser = Depends(get_current_user)) -> Ctx:
    """请求作用域的上下文。

    **顺带做授权**：共享卡是「管理员逐个授权」的（插件时代 ``access_default``
    是 ``none``）。插件平台撤掉后，这道门由宿主自己守 —— 没授权的人拿到
    404，不是 403：让他知道「共享卡这个功能存在」没有意义。
    """
    from app.sharedcard.access import require_sharedcard_access

    require_sharedcard_access(db, user)
    return Ctx(db, user)
