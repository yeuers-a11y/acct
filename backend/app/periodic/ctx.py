"""周期记账的**宿主原生能力上下文** —— 插件 SDK 壳的替代品。

**它是什么**：周期记账的业务代码从前跑在插件的 ``ctx`` 上。插件平台撤掉后，
同一份业务代码改挂在这里。**接口与从前一模一样**（``ctx.data.read(...)``、
``ctx.book_list()``、``ctx.voucher_batch_create(...)``），业务代码那一行都不用
改；变的是实现：

* 宿主自己的表用 **ORM 模型**直接读写，不再靠「反射插件表 + 拼 SQL」；
* 账务能力直接调 ``app.accounting.capabilities`` 与 ``vouchers.create_voucher``；
* **一个调用一个会话**（请求会话，或定时任务/结账钩子各自开的那一个）。

**范围判据一条不少**：四张表全是账套表，读写都要 ``book_id`` 并当场校验
「这本账我能读 / 我能写」；``book_list`` 只给该用户有授权的账套。

**写操作逐次提交**，与插件时代一致 —— ``_claim_and_create`` 靠「先占台账、
再建凭证」保证幂等，那条顺序依赖「占位真的落库了」。
"""
from __future__ import annotations

from datetime import date

from fastapi import Depends, HTTPException
from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from app.accounting import capabilities as caps
from app.core.db import get_db
from app.core.deps import get_current_user
from app.models.periodic import (PeriodicAmortPlan, PeriodicAmortRun, PeriodicRule,
                                 PeriodicRun)
from app.models.system import SysUser

__all__ = ["Ctx", "ctx_dep", "TABLES"]

#: 周期记账自己的四张表：**表名 → (ORM 模型, 作用域)**。全是账套表。
TABLES: dict[str, tuple[type, str]] = {
    "periodic_rule": (PeriodicRule, "book"),
    "periodic_run": (PeriodicRun, "book"),
    "periodic_amort_plan": (PeriodicAmortPlan, "book"),
    "periodic_amort_run": (PeriodicAmortRun, "book"),
}


def _row_dict(model, obj) -> dict:
    return {c.name: getattr(obj, c.name) for c in model.__table__.columns}


class _Data:
    """``ctx.data`` —— 周期记账自己那四张表的读写。

    **范围永远由宿主定**：过滤条件只能在宿主给的账套范围内**再收窄**。
    """

    def __init__(self, ctx: "Ctx"):
        self._ctx = ctx

    def _table(self, name: str):
        entry = TABLES.get(name)
        if entry is None:
            raise HTTPException(403, "只能访问周期记账自己的表")
        return entry

    def _scope(self, model, book_id, *, write=False):
        if type(book_id) is not int:
            raise HTTPException(400, "账套表需要 book_id")
        # **走宿主的账套能力，别直接碰 ``get_my_book``**：能力那边开着
        # 「跨账套作用域」—— 归档（账套被收起来）只是**界面上的隐藏**，
        # 不是数据边界。定时任务替用户记账时，收着的那本账照样要记；
        # 直接调 ``get_my_book`` 会撞上会话闸门，整轮任务被一笔账拖垮。
        if write:
            caps.book_write(self._ctx.db, self._ctx.user, book_id)
        else:
            caps.book_read(self._ctx.db, self._ctx.user, book_id)
        return model.book_id == book_id

    def read(self, name: str, *, book_id=None, limit=100, offset=0, where=None,
             order_by=None, **_ignored) -> list[dict]:
        """读一张表的一页。``limit`` 夹在 1..500；``where`` 只支持等值过滤。"""
        model, _ = self._table(name)
        stmt = select(model).where(self._scope(model, book_id))
        stmt = stmt.where(*_equal_clauses(model, where))
        stmt = stmt.order_by(*_order_clauses(model, order_by))
        stmt = stmt.offset(max(0, int(offset))).limit(max(1, min(int(limit), 500)))
        return [_row_dict(model, obj) for obj in self._ctx.db.scalars(stmt).all()]

    def lock(self, name: str, ident: int, *, book_id=None) -> dict | None:
        """锁住一行并返回当前值，供“先检查关联记录、再改配置”的入口使用。"""
        model, _ = self._table(name)
        stmt = (select(model)
                .where(self._scope(model, book_id, write=True),
                       model.id == int(ident))
                .with_for_update())
        obj = self._ctx.db.scalar(stmt)
        return _row_dict(model, obj) if obj is not None else None

    def insert(self, name: str, values: dict, *, book_id=None,
               commit: bool = True) -> dict:
        """插入一行。**账套表必须点名 book_id**。"""
        model, _ = self._table(name)
        self._scope(model, book_id, write=True)
        if not isinstance(values, dict) or set(values) - set(model.__table__.c.keys()) \
                or ("book_id" in values and values["book_id"] != book_id):
            raise HTTPException(400, "数据字段或账套不合法")
        record = {**values, "book_id": book_id}
        db = self._ctx.db
        try:
            row = db.execute(
                insert(model).values(**record).returning(*model.__table__.columns)
            ).mappings().one()
            if commit:
                db.commit()
            else:
                db.flush()
        except Exception:
            # **必须回滚**：唯一约束冲突要能被上层当成「这一期已被占」，
            # 而上层紧接着就要用同一个会话读回那一行。
            db.rollback()
            raise
        return dict(row)

    def update(self, name: str, ident: int, values: dict, *, book_id=None,
               commit: bool = True) -> dict:
        """更新一行。不能改主键或账套。"""
        model, _ = self._table(name)
        self._scope(model, book_id, write=True)
        if not isinstance(values, dict) or not values \
                or set(values) - set(model.__table__.c.keys()) \
                or set(values) & {"id", "book_id"}:
            raise HTTPException(400, "更新字段不合法，不能修改主键或账套")
        db = self._ctx.db
        try:
            result = db.execute(
                update(model).where(model.id == ident, model.book_id == book_id)
                .values(**values)
            )
            if commit:
                db.commit()
            else:
                db.flush()
        except Exception:
            db.rollback()
            raise
        return {"updated": result.rowcount}

    def delete(self, name: str, ident: int, *, book_id=None,
               commit: bool = True) -> dict:
        """删一行。"""
        model, _ = self._table(name)
        self._scope(model, book_id, write=True)
        db = self._ctx.db
        try:
            result = db.execute(
                delete(model).where(model.id == ident, model.book_id == book_id))
            if commit:
                db.commit()
            else:
                db.flush()
        except Exception:
            db.rollback()
            raise
        return {"deleted": result.rowcount}


def _equal_clauses(model, where):
    """``where`` 只支持等值过滤（周期记账只用到这一种）。"""
    if where is None:
        return []
    if not isinstance(where, dict):
        raise HTTPException(400, "过滤条件必须是对象")
    clauses = []
    for field, value in where.items():
        if not isinstance(field, str) or field not in model.__table__.c:
            raise HTTPException(400, "过滤字段不存在")
        clauses.append(getattr(model, field) == value)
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


class Ctx:
    """一次调用里的周期记账能力上下文。"""

    def __init__(self, db: Session, user: SysUser):
        self.db = db
        self.user = user
        self.data = _Data(self)

    # -- 账套 --------------------------------------------------------------
    def book_read(self, book_id: int) -> dict:
        return caps.book_read(self.db, self.user, book_id)

    def book_list(self) -> list[dict]:
        return caps.book_list(self.db, self.user)

    def book_write(self, book_id: int) -> dict:
        return caps.book_write(self.db, self.user, book_id)

    def subject_read(self, book_id: int, year: int | None = None):
        return caps.subject_read(self.db, self.user, book_id, year)

    def subject_read_codes(self, book_id: int, year: int | None, codes: list[str]):
        return caps.subject_read_codes(self.db, self.user, book_id, year, codes)

    def period_list(self, book_id: int):
        return caps.period_list(self.db, self.user, book_id)

    # -- 写入 --------------------------------------------------------------
    def voucher_batch_create(self, book_id: int, drafts: list[dict], *,
                             commit: bool = True) -> list[dict]:
        """建凭证（一张到多张）。当前用户就是要落的审计身份。"""
        from app.accounting.vouchers import create_voucher

        caps.book_write(self.db, self.user, book_id)
        created = []
        try:
            for draft in drafts:
                voucher = create_voucher(
                    self.db,
                    book_id=book_id,
                    user=self.user,
                    voucher_date=date.fromisoformat(str(draft["voucher_date"])),
                    entries=draft["entries"],
                    remark=str(draft.get("remark") or ""),
                    attachments=int(draft.get("attachments") or 0),
                    source="MANUAL",
                    commit=False,
                )
                created.append({"id": voucher.id, "voucher_no": voucher.voucher_no})
            if commit:
                self.db.commit()
            else:
                self.db.flush()
        except Exception:
            self.db.rollback()
            raise
        return created

    def audit_write(self, action: str, *, book_id: int | None = None,
                    commit: bool = True):
        """写一条审计。**只含标识与结果**。"""
        from app.accounting.audit_helper import log

        if not isinstance(action, str) or not action or len(action) > 32:
            raise HTTPException(400, "审计事件标识无效")
        log(self.db, action="periodic." + action, entity="periodic",
            entity_id=action[:64], user=self.user, book_id=book_id)
        if commit:
            self.db.commit()
        else:
            self.db.flush()


def ctx_dep(db: Session = Depends(get_db),
            user: SysUser = Depends(get_current_user)) -> Ctx:
    """请求作用域的上下文。

    **顺带做授权**：周期记账是「管理员逐个授权」的（插件时代 ``access_default``
    是 ``none``）。插件平台撤掉后，这道门由宿主自己守 —— 没授权的人拿到 404。
    """
    from app.periodic.access import require_periodic_access

    require_periodic_access(db, user)
    return Ctx(db, user)
