"""应用级计划任务、租约领取与运行记录。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from croniter import croniter
from sqlalchemy import and_, func, or_, select, text, update

from app.accounting.audit_helper import log as write_audit
from app.backup import service as backup_service
from app.core.business_time import BUSINESS_TZ
from app.core import system_settings
from app.core.db import SessionLocal
from app.maintenance import prune_log_tables
from app.models import (SCOPE_SYSTEM, STATUS_FAILED, TIER_DAILY, AuditLog, BackupRun,
                        ScheduledTask, ScheduledTaskRun)
from app.models.system import SysUser
from app.scheduler.schedule_fields import schedule_of

log = logging.getLogger(__name__)
LEASE_SECONDS = 600
#: 租约续期的间隔（秒）。**必须显著小于租约本身** —— 续期失败到租约过期
#: 之间留出的时间，就是「另一个 worker 接管而前一个还在跑」的窗口。
LEASE_RENEW_SECONDS = 60
#: 一次调度轮次里**同时**跑的定时任务数上限（见 ``execute_claims``）。
#: 每进程的连接池是 4 + 3 = 7（``DB_POOL_SIZE`` / ``DB_POOL_MAX_OVERFLOW``），
#: 调度与接口共用；4 条 claim 已经占了池子的 4/7，再大就是自己把池子抢干。
MAX_PARALLEL_CLAIMS = 4
#: 告警消息里每个失败项的「原因」最长留多少个字符。
#: 邮件正文对整段 ``message`` 只留 1000 字（见 ``app.notify.events._backup_content``），
#: 一项的原因要是贴一整条 traceback，后面几项与「发生时间」会被一起挤掉。
BACKUP_ALERT_DETAIL_MAX = 300
#: 失败原因那一段的**总**预算（账套名 + 原因，几项加起来）。
#: 抬头（「备份失败 N 项（…）；清理异常：…；失败原因：」）本身约 100 字，
#: 1000 − 100 留 900；取 700 给抬头与省略号留足余量。
BACKUP_ALERT_DETAIL_BUDGET = 700
TICK_PRUNE_BATCH_SIZE = 2000
#: 运行记录的保留期**不在这里** —— 它和其余日志类表的保留期一起放在
#: ``app/maintenance.py``，那才是「全系统留多久」的唯一真相。
SCHEDULER_LOCK = 0x4357515343484544
SYSTEM_TASKS = {
    "oss_backup": {"schedule": {"type": "cron", "expression": "47 3 * * *"}},
    # 周期记账的每日扫描（从前是插件任务 ``monthly_posting``，07:17 北京时间）。
    # **按用户扇出**在 ``_run_system`` 里做 —— 见那里为什么不是一个系统身份。
    "periodic_monthly_posting": {"schedule": {"type": "cron", "expression": "17 7 * * *"}},
    # 打印资源预热（每小时一次）：把「参与打印」的发票页与字体传进 OSS。
    # **为什么小时级而不是每天**：传的是「这一小时里新出现的票」，等一天就
    # 意味着新票的第一天随时可能打印失败（上百张冷回源挤在 10 秒超时里）。
    "print_asset_warm": {"schedule": {"type": "cron", "expression": "23 * * * *"}},
}

#: 系统任务幂等标记的审计动作名。
#:
#: **为什么落在审计日志上，而不是 ``sys_scheduled_task_run``。**
#: 那一行在**接管**时会被重置（``_claim`` 把 status/finished_at/error_code/
#: message 清成「重新开始」的样子），所以它记不住「上一次的副作用到底做没做」。
#: 审计行不会被重置，也不会被清理 —— 审计是留痕，不是缓存。
SYSTEM_TASK_MARK_ACTION = "SCHEDULER_SYSTEM_TASK"


def utcnow():
    return datetime.now(timezone.utc)


def task_key(name):
    """系统任务的唯一键。插件任务随平台一起撤掉了，这里只剩这一种。"""
    return f"system:{name}"


def _next(schedule, after, *, include_current_minute=False):
    if schedule["type"] == "interval":
        return after + timedelta(minutes=schedule["minutes"])
    local = after.astimezone(BUSINESS_TZ)
    if include_current_minute:
        local = local.replace(second=0, microsecond=0) - timedelta(minutes=1)
    return croniter(schedule["expression"], local).get_next(datetime).astimezone(timezone.utc)


def _next_after_claim(schedule, scheduled_for, now):
    """跳过本次触发前错过的周期，但不让延迟执行造成持续补跑。"""
    if schedule["type"] == "interval":
        interval = timedelta(minutes=schedule["minutes"])
        elapsed = max(now - scheduled_for, timedelta())
        periods = int(elapsed // interval) + 1
        return scheduled_for + periods * interval
    return _next(schedule, now)


def trigger_secret_digests(db):
    current = system_settings.get_value(db, "scheduler_trigger_secret", "")
    previous = system_settings.get_value(db, "scheduler_trigger_secret_previous", "")
    return current, previous


def rotate_trigger_secret(db, *, updated_by):
    current, _previous = trigger_secret_digests(db)
    value = secrets.token_urlsafe(32)
    system_settings.set_value(db, "scheduler_trigger_secret_previous", current, updated_by=updated_by)
    system_settings.set_value(db, "scheduler_trigger_secret", secret_digest(value), updated_by=updated_by)
    return value


def valid_trigger(value, expected):
    if not value:
        return False
    digest = secret_digest(value)
    return any(candidate and hmac.compare_digest(digest, candidate) for candidate in expected)


def clear_previous_trigger_secret(db, *, updated_by):
    system_settings.set_value(db, "scheduler_trigger_secret_previous", "", updated_by=updated_by)


def secret_digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def lock_scheduler_sync(db):
    """Serialize task discovery so concurrent ticks cannot race on new task rows."""
    db.execute(select(func.pg_advisory_xact_lock(SCHEDULER_LOCK)))


def sync_system_tasks(db, now):
    from app.backup.config import is_enabled

    keys = [task_key(name) for name in SYSTEM_TASKS]
    existing = {
        row.task_key: row for row in db.scalars(
            select(ScheduledTask).where(ScheduledTask.task_key.in_(keys))
        ).all()
    }
    for name, spec in SYSTEM_TASKS.items():
        key = task_key(name)
        enabled = is_enabled(db) if name == "oss_backup" else True
        row = existing.get(key)
        if row is None:
            db.add(ScheduledTask(task_key=key, owner_type="SYSTEM", task_name=name,
                                 schedule=spec["schedule"], enabled=enabled,
                                 next_run_at=_next(spec["schedule"], now, include_current_minute=True)))
        else:
            changed = row.schedule != spec["schedule"] or row.enabled != enabled
            row.schedule, row.enabled = spec["schedule"], enabled
            if changed and enabled:
                row.next_run_at = _next(spec["schedule"], now, include_current_minute=True)


def sync_tasks(db, now):
    lock_scheduler_sync(db)
    sync_system_tasks(db, now)
    # SessionLocal disables autoflush: discovery/disable changes must precede claims.
    db.flush()


def _claim(db, row, now):
    stale = bool(row.current_run_id and (row.lease_until is None or row.lease_until <= now))
    run = db.get(ScheduledTaskRun, row.current_run_id) if stale else None
    token = uuid.uuid4().hex

    if run is not None:
        run.claim_count += 1
        run.status, run.finished_at, run.error_code, run.message = "RUNNING", None, "", ""
        scheduled_for = run.scheduled_for
    else:
        schedule = schedule_of(row.schedule)
        if schedule is None:
            row.enabled = False
            log.warning("scheduled task disabled: invalid schedule key=%s", row.task_key)
            return None
        scheduled_for = row.next_run_at
        row.next_run_at = _next_after_claim(schedule, scheduled_for, now)
        # Re-enabling a cron task in the same minute must not repeat a finished
        # occurrence or violate its unique key (which would roll back other claims).
        if db.scalar(select(ScheduledTaskRun.run_id).where(
                ScheduledTaskRun.task_key == row.task_key,
                ScheduledTaskRun.scheduled_for == scheduled_for)):
            return None
        run_id = uuid.uuid4().hex
        run = ScheduledTaskRun(
            run_id=run_id, task_key=row.task_key, owner_type=row.owner_type,
            task_name=row.task_name, scheduled_for=scheduled_for, started_at=now,
            status="RUNNING", claim_count=1,
        )
        db.add(run)
        row.current_run_id = run_id

    row.lease_token = token
    row.lease_until = now + timedelta(seconds=LEASE_SECONDS)
    return {"task_key": row.task_key, "owner_type": row.owner_type,
            "task_name": row.task_name,
            "schedule": row.schedule, "token": token, "run_id": run.run_id,
            "scheduled_for": scheduled_for, "claim_count": run.claim_count}


def _skip_stale_run(db, row, now):
    if not row.current_run_id or (row.lease_until and row.lease_until > now):
        return False
    run = db.get(ScheduledTaskRun, row.current_run_id)
    if run is None:
        return False
    if row.enabled and run.owner_type == "SYSTEM":
        return False
    run.status, run.finished_at = "SKIPPED", now
    run.error_code, run.message = "TASK_UNAVAILABLE", "任务已停用、移除或版本变化，未重放旧执行"
    row.last_run_at = now
    row.lease_token, row.lease_until, row.current_run_id = "", None, None
    log.warning("stale scheduled task skipped key=%s run_id=%s", row.task_key, run.run_id)
    return True


def claim_due(*, now=None, max_tasks=20):
    now = now or utcnow()
    claimed = []
    with SessionLocal.begin() as db:
        sync_tasks(db, now)
        rows = list(db.scalars(select(ScheduledTask).where(
            ScheduledTask.owner_type == "SYSTEM",
            or_(and_(ScheduledTask.enabled.is_(True), ScheduledTask.next_run_at <= now),
                and_(ScheduledTask.current_run_id.is_not(None),
                     or_(ScheduledTask.enabled.is_(False),
                         ScheduledTask.lease_until.is_(None),
                         ScheduledTask.lease_until <= now))),
            or_(ScheduledTask.lease_until.is_(None), ScheduledTask.lease_until <= now),
        ).order_by(ScheduledTask.next_run_at).with_for_update(skip_locked=True)
            .execution_options(populate_existing=True).limit(max_tasks)).all())
        for row in rows:
            if not _skip_stale_run(db, row, now):
                claim = _claim(db, row, now)
                if claim is not None:
                    claimed.append(claim)
    # 清理不占着任务领取事务：大批日志删除的 WAL、行锁和 I/O 不应拖住
    # 已经到期的任务。每次只删一批，下一分钟的 tick 继续追积压。
    try:
        with SessionLocal.begin() as prune_db:
            prune_log_tables(prune_db, now=now, batch_size=TICK_PRUNE_BATCH_SIZE)
    except Exception:
        log.exception("scheduled log pruning failed")
    return claimed


def _renew_lease(claim):
    with SessionLocal.begin() as db:
        result = db.execute(update(ScheduledTask).where(
            ScheduledTask.task_key == claim["task_key"], ScheduledTask.lease_token == claim["token"]
        ).values(lease_until=utcnow() + timedelta(seconds=LEASE_SECONDS)))
        return result.rowcount == 1


def system_idempotency_key(claim) -> str:
    """一次触发的幂等键：``{task_key}:{scheduled_for}``。

    **为什么需要它。** 租约（600 秒）由后台线程每 60 秒续期。续期失败
    （DB 抖动、GC 长暂停、进程被 SIGSTOP）之后租约过期，**另一个 worker 会
    接管同一个 ``run_id``** —— 而前一个 worker 可能还在跑它的副作用。
    ``_finish`` 用 ``row.lease_token != claim["token"]`` 挡住了**结果写入**，
    但**副作用本身**没有被挡住：备份会上传两次、清理会跑两次。

    所以幂等键必须是「**同一个触发点**」的身份，而不是「同一个进程」的。
    ``scheduled_for`` 就是它 —— 触发点一旦过去就不会重来。
    """
    scheduled = claim.get("scheduled_for")
    stamp = scheduled.isoformat() if hasattr(scheduled, "isoformat") else str(scheduled)
    return f"{claim.get('task_key') or ''}:{stamp}"


def _marker_id(key: str) -> str:
    """幂等键 → 审计行 id（``audit_log.entity_id`` 只有 64 个字符）。"""
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def claim_system_task(db, key: str) -> bool:
    """占住这个触发点。**True = 已经有人动过手**，本次应当空转。

    标记写在**副作用开始之前** —— 这是它能挡住重复执行的原因：两个 worker
    同时接管时，只有一个能拿到咨询锁并写下标记，另一个看到标记就空转。

    代价要说明白：第一次执行**中途失败或被中止**时，标记仍然在，接管者
    不会重跑这个触发点（宁可少做一次，也不要重复上传/重复清理）。下一个
    周期是新的 ``scheduled_for``、新的幂等键，会正常执行。

    用**事务级咨询锁**把「查 + 写」做成原子的 —— 否则两个 worker 同时
    接管时可能都查不到标记、都去执行副作用。
    """
    marker = _marker_id(key)
    db.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": int(marker[:15], 16)})
    existing = db.scalar(select(AuditLog.id).where(
        AuditLog.action == SYSTEM_TASK_MARK_ACTION,
        AuditLog.entity == "scheduled_task_run",
        AuditLog.entity_id == marker))
    if existing is not None:
        return True
    write_audit(db, action=SYSTEM_TASK_MARK_ACTION, entity="scheduled_task_run",
                entity_id=marker, user=SimpleNamespace(id=None, username="scheduler"),
                after={"idempotency_key": key})
    db.commit()
    return False


def _run_system(name, *, idempotency_key="", lease=None):
    db = SessionLocal()
    actor = SimpleNamespace(id=None, username="scheduler")
    try:
        # **租约先判**：租约已经丢了就轮不到「占坑」—— 否则白占一个触发点，
        # 让接管者也跑不成。
        if lease is not None and lease.is_set():
            log.warning("scheduled system task abandoned (lease lost) name=%s", name)
            return {"status": "SKIPPED", "error_code": "LEASE_LOST",
                    "message": "本任务的租约已丢失（已被其它 worker 接管），本次不再执行"}
        if idempotency_key and claim_system_task(db, idempotency_key):
            log.info("scheduled system task skipped (already started) key=%s", idempotency_key)
            return {"status": "SKIPPED", "error_code": "ALREADY_STARTED",
                    "message": f"该触发点已经由另一次执行开始（幂等键 {idempotency_key}），"
                               "为避免重复执行，本次未再运行"}
        if name == "oss_backup":
            try:
                if lease is None:
                    # 直接调用（没有租约上下文）时保持**原来的调用形状** ——
                    # 少传一个关键字，替身与既有调用方都不必改。
                    result = backup_service.run_backup(db, actor=actor)
                else:
                    result = backup_service.run_backup(
                        db, actor=actor, should_stop=lambda: lease.is_set())
            except Exception as exc:
                db.rollback()
                db.add(BackupRun(
                    book_id=None, scope=SCOPE_SYSTEM, book_label="（整轮）", tier=TIER_DAILY,
                    status=STATUS_FAILED, message=f"调度备份异常：{type(exc).__name__}: {exc}",
                    started_at=utcnow(), finished_at=utcnow(),
                ))
                db.commit()
                raise
            failures = len(result.failed)
            if failures or result.prune_error:
                # **告警邮件里要指名道姓，还要写出为什么。**
                # 「备份失败 1 项」这句话没有可操作性：收件人得自己去翻 26 条
                # 运行记录才知道是哪本账。而失败的往往就是**一本**（一个账套的
                # 原件没传上去），把它写进消息里，排障从「打开工单」变成
                # 「看一眼邮件」。
                #
                # **2026-12-17~24 那次证明了光有账套名还不够**：邮件里只有
                # 「备份失败 1 项（泉州星悦荟…）；清理异常：无」，真正的原因
                # （`ExportRefused: 数据库仍引用原件 invoices/batch_2.pdf…`）
                # 只躺在 `sys_backup_run.message` 里 —— 连续 8 天、每天一封，
                # 没有一个人定位到。原因必须跟着账套名一起进邮件。
                #
                # 只取前 3 项、每项截断：`run.message` 允许 4000 字，全塞进
                # 邮件会被 `_backup_content` 的 1000 字上限截掉尾部（连
                # 「发生时间」都看不到）。所以这里先自己收口。
                failed_labels = "、".join(r.book_label for r in result.failed[:3])
                if failures > 3:
                    failed_labels += " 等"

                def _detail(run) -> str:
                    reason = (getattr(run, "message", "") or "未知原因").strip()
                    if len(reason) > BACKUP_ALERT_DETAIL_MAX:
                        reason = reason[:BACKUP_ALERT_DETAIL_MAX] + "…"
                    # 只有一项时抬头已经写了账套名，不再重复一遍 ——
                    # 「（某账套）；失败原因：某账套：…」读起来像复读。
                    return reason if failures == 1 else f"{run.book_label}：{reason}"

                failed_details = "；".join(_detail(r) for r in result.failed[:3])
                if failures > 3:
                    failed_details += "；…"
                # **整段也要收口。** 账套名本身可以很长（公司名 + 账套名，
                # 两个都 100 字是常态），3 项 × (账套名 + 300 字原因) 轻松
                # 超过邮件正文的 1000 字 —— 那就又回到「尾部被静默截掉、
                # 看不出为什么」。所以在这里按总预算截，并明确留一个省略号。
                if len(failed_details) > BACKUP_ALERT_DETAIL_BUDGET:
                    failed_details = failed_details[:BACKUP_ALERT_DETAIL_BUDGET] + "…"
                raise RuntimeError(
                    f"备份失败 {failures} 项"
                    + (f"（{failed_labels}）" if failed_labels else "")
                    + f"；清理异常：{result.prune_error or '无'}"
                    + (f"；失败原因：{failed_details}" if failed_details else ""))
            stopped = getattr(result, "stopped", 0)
            if stopped:
                # **提前停止不是成功**：还有目标没备份。记成失败，让运行记录
                # 与告警邮件都看得见（而不是「看起来成功了」的假象）。
                raise RuntimeError(
                    f"备份轮次提前停止：还有 {stopped} 个目标未备份（租约已丢失，"
                    "本次由接管者接手；未备份的目标等下一个周期）")
        elif name == "periodic_monthly_posting":
            _run_periodic_posting()
        elif name == "print_asset_warm":
            from app.backup.config import ConfigIncomplete, require_ready
            from app.cdn.warm import warm
            from app.core.config import settings

            # **没在用 CDN 就别传。** ``print_asset_base`` 为空 = 打印页拼的是
            # 同源 URL，桶里那些字节没有任何人会来取 —— 那是一次纯浪费的
            # 渲染与上传（首次约 70 MB）。
            if not settings.print_asset_base:
                return {"status": "SKIPPED", "error_code": "CDN_NOT_IN_USE",
                        "message": "PRINT_ASSET_BASE 未配置，打印资源不走 CDN，跳过预热"}
            try:
                require_ready(db)
            except ConfigIncomplete as exc:
                # **没配 OSS 不算故障。** 判失败的话，新装机与测试环境会每小时
                # 收一封告警邮件，而它们本来就没打算传。
                return {"status": "SKIPPED", "error_code": "OSS_NOT_READY",
                        "message": f"OSS 配置不完整，跳过打印资源预热：{exc}"}
            stats = warm(db)
            if stats["failed"]:
                # **单页失败不判整轮失败**：一张永远坏掉的票（页码越界、原件
                # 半损）会让这一项永远缺，判失败就是每小时一封告警。
                log.warning("打印资源预热有 %s 项失败（本次已传 %s 项）",
                            stats["failed"], stats["uploaded"])
        else:
            raise RuntimeError("未知系统任务")
        return {"status": "SUCCESS"}
    finally:
        db.close()


def _run_periodic_posting():
    """周期记账的每日扫描：**按用户逐个跑**，不是一次匿名跑全系统。

    **为什么按用户扇出**：规则与凭证的出现都要落在某个人身上（审计、权限）。
    一个统一的「系统身份」会绕过账套权限 —— 那正是插件时代按授权用户逐个调用
    的理由，内化之后照旧。每个用户各开一个会话：一个用户的失败（比如他那个
    账套的配置坏了）不该把别的用户一起回滚。

    **重复记账由台账唯一键挡**，不靠这里只跑一次 —— 至少一次语义下，同一个
    用户可能被调两次（租约过期重领、插件/系统的过渡期两条任务并存）。
    """
    from app.periodic.access import has_periodic_access, list_periodic_access
    from app.periodic.ctx import Ctx
    from app.periodic.service import monthly_posting

    failures = []
    with SessionLocal() as db:
        user_ids = list_periodic_access(db)
    for user_id in user_ids:
        with SessionLocal() as db:
            user = db.get(SysUser, user_id)
            if user is None or not user.active or not has_periodic_access(db, user):
                continue
            try:
                monthly_posting(Ctx(db, user))
            except Exception as exc:  # noqa: BLE001 —— 攒起来最后统一抛出
                db.rollback()
                failures.append(f"用户 {user_id}：{exc}")
    if failures:
        raise RuntimeError("；".join(failures[:5]))


def _finish(claim, status_value, now, *, error_code="", message=""):
    with SessionLocal.begin() as db:
        row = db.scalar(select(ScheduledTask).where(
            ScheduledTask.task_key == claim["task_key"]).with_for_update())
        if not row or row.lease_token != claim["token"] or row.current_run_id != claim["run_id"]:
            return False
        run = db.get(ScheduledTaskRun, claim["run_id"])
        if not run:
            return False
        run.status, run.finished_at = status_value, now
        run.error_code, run.message = error_code[:64], message[:4000]
        row.last_run_at = now
        row.lease_token, row.lease_until, row.current_run_id = "", None, None
        return True


def _notify_failure(claim, error_code: str, message: str) -> None:
    """任务失败时发一封告警邮件。

    **为什么不直接在失败分支里写邮件代码**：备份任务失败时，说服力最强
    的那句话是「备份是出事后的退路」；别的任务没有这句话，用同一个出口
    分流，才能保证「每一种失败都有人知道」。

    **为什么用 async 版本**：这里本身就在后台线程里，同步发其实也不影响
    任何请求 —— 但统一走 async 有另一个好处：**同一条路径、同一套兜底**。
    邮件发不出去时 ``notify.events.dispatch`` 自己吞掉并记日志，绝不把
    「邮件服务器挂了」变成「任务被判成失败之外还多了一个异常」。
    """
    from app.notify import events as notify_events

    task_key = claim.get("task_key") or ""
    if task_key.startswith("system:oss_backup"):
        notify_events.backup_failed(scope="账套备份（每日 OSS）",
                                    message=f"[{error_code}] {message}")
    else:
        notify_events.task_failed(task_key=task_key, error_code=error_code,
                                  message=message)


def execute_claim(claim):
    if not _renew_lease(claim):
        return
    stop = threading.Event()
    #: 置位 = **租约已经丢了**（被别人接管，或续期失败到租约过期）。
    #:
    #: 以前续期线程发现续不上只是 ``return``，主任务**照跑不误** —— 于是两个
    #: worker 会同时对同一个触发点跑副作用。现在主任务看到它就**放弃本次
    #: 执行**，把活儿让给接管者。
    #:
    #: 这是**尽力停止**：主任务是一个同步函数，Python 里没法安全地把它打断，
    #: 所以只能在**安全点**上检查（副作用开始前、逐个目标之间）。最终不重复
    #: 靠的是幂等键（``system_idempotency_key`` + ``claim_system_task``）——
    #: 那才是兜底，本条只是让「重复」尽量不发生。
    lease_lost = threading.Event()

    def renew():
        last_ok = time.monotonic()
        while not stop.wait(LEASE_RENEW_SECONDS):
            try:
                if not _renew_lease(claim):
                    # 租约令牌已经变了 —— 有人接管了。**立刻**通知主任务。
                    lease_lost.set()
                    log.warning("scheduled task lease taken over key=%s run_id=%s",
                                claim["task_key"], claim["run_id"])
                    return
                last_ok = time.monotonic()
            except Exception:
                log.exception("scheduled task lease renewal failed key=%s", claim["task_key"])
                if time.monotonic() - last_ok > LEASE_SECONDS:
                    # 续期一直失败 ⇒ 租约早已过期 ⇒ 别人随时可能接管。
                    lease_lost.set()
                    log.warning("scheduled task lease renewal expired key=%s run_id=%s",
                                claim["task_key"], claim["run_id"])
                    return

    heartbeat = threading.Thread(target=renew, name="scheduled-task-lease", daemon=True)
    heartbeat.start()
    try:
        if claim["owner_type"] != "SYSTEM":
            raise RuntimeError("未知的任务归属：%s" % claim.get("owner_type"))
        outcome = _run_system(claim["task_name"],
                              idempotency_key=system_idempotency_key(claim),
                              lease=lease_lost)
        settled = _finish(claim, outcome["status"], utcnow(),
                          error_code=outcome.get("error_code", ""),
                          message=outcome.get("message", ""))
        if settled and outcome["status"] == "SKIPPED":
            log.warning("scheduled task skipped key=%s run_id=%s code=%s",
                        claim["task_key"], claim["run_id"], outcome.get("error_code", ""))
        if settled and outcome["status"] == "FAILED":
            # 任务失败是**要有人知道**的：它跑在凌晨，界面上没人盯着，
            # 发现延迟等于「到第二天有人问为什么昨天的数据没同步」。
            _notify_failure(claim, outcome.get("error_code", ""),
                            outcome.get("message", ""))
    except Exception as exc:
        log.exception("scheduled task failed key=%s run_id=%s", claim["task_key"], claim["run_id"])
        settled = _finish(claim, "FAILED", utcnow(),
                          error_code=type(exc).__name__, message=str(exc))
        if settled:
            _notify_failure(claim, type(exc).__name__, str(exc))
    finally:
        stop.set()
        heartbeat.join(timeout=2)


async def execute_claims(claims):
    from starlette.concurrency import run_in_threadpool

    # **同时最多 4 个**。``claim_due`` 一次最多给 20 个，而每进程的连接池只有
    # 5 + 5 = 10 条；20 个线程全放出去，抢不到连接的会在 pool_timeout（5 秒）
    # 后抛 TimeoutError —— 任务被记成 FAILED 还推一条失败通知，**而它其实只是
    # 排队没排上**。4 个名额给接口层留足余量：调度跑在同一个进程里，
    # 它把池子吃干的时候，用户那边的请求就会开始 503（2026-11-08）。
    sem = asyncio.Semaphore(MAX_PARALLEL_CLAIMS)

    async def one(claim):
        async with sem:
            await run_in_threadpool(execute_claim, claim)

    await asyncio.gather(*(one(claim) for claim in claims))
