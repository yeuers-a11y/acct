"""事务提交后的同步通知：结账之后让周期记账补记漏月。

**钩子只在「真正的顶层提交」之后跑 —— 保存点释放不算提交。**

SQLAlchemy 2.x 的 ``SessionTransaction.commit()`` 里有这么一句::

    if self._parent is None or self.nested:
        ...
        self.session.dispatch.after_commit(self.session)

``self.nested`` 为真的那一支**也会**派发 ``after_commit``。也就是说
``with db.begin_nested():`` 这个保存点一释放，钩子就被叫醒了 ——
可那不是提交：外层事务还开着，它攥着的行锁（账套行、期间行、凭证行）
一把都没松。

在这个时机跑钩子，补记会去写周期记账的台账；而台账（``periodic_run``）有
外键指向 ``book``，插入时 PostgreSQL 要给账套行加一把 ``FOR KEY SHARE`` ——
那把锁正被**发起这次操作的那个事务自己**用 ``SELECT ... FOR UPDATE`` 持有。
于是两个连接互相等：插入等本事务提交，本事务等插入返回。

生产实测就是这个死法（2026-10-26，紫欣工贸账套 11，2025 → 2026 年度结转）：
结转请求挂在插件的 ``data_insert`` 上一动不动，客户端 30 秒超时拿到 499，
而服务端那个事务一直不结束；每重试一次再叠一个，前一个把后一个堵死，
最后连 ``systemctl stop`` 都停不下来（uvicorn 要等在途请求，90 秒后 SIGKILL）。

所以这里把「提交」和「保存点释放」分开记账：``after_commit`` / ``after_rollback``
只置标记，真正跑钩子放在 ``after_transaction_end``，且只认**顶层**事务。

**这一段从前住在插件平台里**（``app/plugins/hooks.py``）：平台撤掉之后，
宿主自己唯一的订阅者是周期记账，于是规则照旧、代码留在这里。
"""
import logging

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.core.db import SessionLocal
from app.models.system import SysUser

log = logging.getLogger(__name__)

#: 顶层事务刚提交过的标记。存在 ``db.info`` 里 —— 那是**会话**自己的字典，
#: 跟事务同生共死，不会串到别的会话上去。
_COMMIT_MARK = '_hook_commit_marked'

#: 排在 ``db.info`` 里的结账事件，等顶层事务结束再结算。
_EVENTS = 'period_close_events'

#: 顶层事务回滚时要执行的外部资源清理（文件等），提交时直接作废。
_ROLLBACK_CLEANUPS = 'transaction_rollback_cleanups'


def rollback_cleanup(db, callback) -> None:
    """登记一个只在**顶层事务回滚**时执行的外部副作用清理。

    文件写入不能跟随数据库回滚。若上传先把原件落盘，随后建行、刷子表或
    提交任一步失败，数据库里没有引用却留下文件。回调在提交时作废，回滚时
    逐个执行；保存点回滚不执行，因为外层事务还可能继续提交并引用这份资源。
    """
    if not db.in_transaction():
        db.begin()
    db.info.setdefault(_ROLLBACK_CLEANUPS, []).append(callback)


def period_closed(db, *, user_id, book_id, period_id):
    """记下「这一次结账」。真正跑订阅者要等顶层事务提交之后。"""
    if not db.in_transaction():
        db.begin()
    db.info.setdefault(_EVENTS, []).append(
        {'name': 'on_period_close', 'user_id': user_id,
         'book_id': book_id, 'period_id': period_id})


@event.listens_for(Session, 'after_commit')
def mark_committed(db):
    """**只记标记，不跑钩子。**

    保存点释放也会走到这里（见模块 docstring），那时外层事务还没结束，
    跑钩子就是自锁。
    """
    db.info[_COMMIT_MARK] = True


@event.listens_for(Session, 'after_rollback')
def mark_rolled_back(db):
    """回滚：标记作废。

    注意**保存点回滚也会派发 ``after_rollback``**，而保存点回滚之后外层
    事务还活着、后面还会提交 —— 所以这里只清标记，**不能**把已入队的
    事件一起丢掉（丢掉的话，那次结账的补记会被静默跳过）。
    """
    db.info.pop(_COMMIT_MARK, None)


@event.listens_for(Session, 'after_transaction_end')
def transaction_end(db, transaction):
    """顶层事务结束：提交了就跑钩子，回滚了就作废事件。

    ``transaction.parent`` 非空或 ``transaction.nested`` 为真 = 保存点级别，
    顶层事务还在继续，事件先留着，等顶层结束再结算。
    """
    if transaction.parent is not None or transaction.nested:
        return
    was_committed = db.info.pop(_COMMIT_MARK, False)
    events = db.info.pop(_EVENTS, [])
    cleanups = db.info.pop(_ROLLBACK_CLEANUPS, [])
    if not was_committed:
        # 顶层是回滚：事件作废（回滚后账也没结成，不该收到通知）。
        for callback in cleanups:
            try:
                callback()
            except Exception:  # noqa: BLE001 - 数据库已经回滚，清理失败只记日志
                log.warning("事务回滚后的资源清理失败", exc_info=True)
        return
    for payload in events:
        if payload["name"] == "on_period_close":
            _periodic_period_closed(payload)


def _periodic_period_closed(payload):
    """结账后补记漏月（周期记账）。

    **为什么在 ``after_transaction_end`` 里跑**：见模块 docstring —— 只有顶层
    事务真的提交了才发；保存点释放不算提交，那时跑钩子会和生产 2026-10-26
    那次的死法一样（台账插入等本事务提交、本事务等台账返回）。

    **异常一个都不许穿出去**：这时结账事务**已经提交**，抛出去只会让用户看到
    「结账失败」而账其实锁了 —— 重试还会撞「已结账」。失败记日志 + 审计。
    """
    from app.accounting import audit_helper
    from app.periodic import service as periodic
    from app.periodic.access import has_periodic_access
    from app.periodic.ctx import Ctx

    user = None
    try:
        with SessionLocal() as db:
            user = db.get(SysUser, payload["user_id"])
            if not user or not user.active or not has_periodic_access(db, user):
                return
            periodic.on_period_close(dict(payload), Ctx(db, user))
    except BaseException:
        log.exception("periodic hook failed user_id=%s book_id=%s",
                      payload.get("user_id"), payload.get("book_id"))
        try:
            with SessionLocal() as db:
                audit_helper.log(
                    db, action="periodic.hook", entity="periodic",
                    entity_id="period_close", user=user,
                    detail="结账后的补记失败",
                    after={"result": "failed",
                           "error_code": "HOOK_EXECUTION_FAILED"})
                db.commit()
        except BaseException:
            log.exception("periodic hook audit failed")
