from __future__ import annotations

import asyncio
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, select
from starlette.requests import Request
from starlette.responses import Response

from app.core.db import SessionLocal
from app.core import system_settings
from app.main import request_id_middleware
from app.models import AuditLog, ScheduledTask, ScheduledTaskRun, SysUser, SystemSetting
from app.scheduler import service


@pytest.fixture
def scheduler_db(db):
    db.execute(delete(ScheduledTaskRun))
    db.execute(delete(ScheduledTask))
    db.commit()
    try:
        yield db
    finally:
        db.rollback()
        db.execute(delete(ScheduledTaskRun))
        db.execute(delete(ScheduledTask))
        db.execute(delete(SystemSetting).where(SystemSetting.key.in_([
            "scheduler_trigger_secret", "scheduler_trigger_secret_previous", "backup_enabled",
        ])))
        db.commit()


def test_schedule_next_occurrence_and_coalesces_missed_intervals():
    now = datetime(2026, 10, 17, 19, 46, tzinfo=timezone.utc)
    assert service._next({"type": "cron", "expression": "47 3 * * *"}, now) == datetime(
        2026, 10, 17, 19, 47, tzinfo=timezone.utc
    )
    assert service._next_after_claim(
        {"type": "interval", "minutes": 15}, now, now + timedelta(minutes=37)
    ) == now + timedelta(minutes=45)


def test_tick_auth_and_background_dispatch(client, monkeypatch):
    token = "scheduler-test-token"
    digest = service.secret_digest(token)
    monkeypatch.setattr(service, "trigger_secret_digests", lambda _db: (digest, ""))
    monkeypatch.setattr(service, "claim_due", lambda **kwargs: [
        {"run_id": "a" * 32}, {"run_id": "b" * 32}
    ])
    calls = []

    async def execute(claims):
        calls.append(claims)

    monkeypatch.setattr(service, "execute_claims", execute)
    assert client.get("/api/scheduler/tick").status_code == 401
    assert client.get("/api/scheduler/tick?key=wrong").status_code == 401
    response = client.get(f"/api/scheduler/tick?key={token}")
    assert response.status_code == 202, response.text
    assert response.json() == {"ok": True, "accepted": 2, "run_ids": ["a" * 32, "b" * 32]}
    assert len(calls) == 1 and len(calls[0]) == 2


def test_tick_reports_unconfigured_secret(client, monkeypatch):
    monkeypatch.setattr(service, "trigger_secret_digests", lambda _db: ("", ""))
    response = client.get("/api/scheduler/tick?key=anything")
    assert response.status_code == 503


def test_tick_middleware_keeps_key_out_of_downstream_query():
    key = "never-log-this-value"
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "scheme": "https", "path": "/api/scheduler/tick",
        "raw_path": b"/api/scheduler/tick", "query_string": f"key={key}".encode(),
        "root_path": "", "headers": [(b"host", b"example.test")],
        "client": ("127.0.0.1", 1234), "server": ("example.test", 443),
    }
    seen = {}

    async def call_next(request):
        seen["token"] = request.state.scheduler_token
        seen["query_string"] = request.scope["query_string"]
        return Response("ok")

    asyncio.run(request_id_middleware(Request(scope), call_next))
    assert seen == {"token": key, "query_string": b""}


def test_claim_lease_retry_reuses_same_occurrence(scheduler_db):
    db = scheduler_db
    key = f"system:test_{uuid.uuid4().hex}"
    now = service.utcnow()
    db.add(ScheduledTask(
        task_key=key, owner_type="SYSTEM", task_name="test",
        schedule={"type": "interval", "minutes": 5}, enabled=True,
        next_run_at=now - timedelta(minutes=1),
    ))
    db.commit()
    try:
        # **一次领 20 条，不领 1 条。**
        #
        # ``claim_due`` 是**全局**领取入口：它按 ``next_run_at`` 排序后
        # ``limit(max_tasks)`` 取最靠前的那几条。系统任务里
        # ``print_asset_warm`` 的 cron 是**每小时 :23** 触发 ——
        # 跑在 :23 前 4 分钟内，它的 ``next_run_at`` 就排在本任务前面，
        # 唯一的名额被它抢走，本用例于是抢不到自己的任务
        # （断言 ``len(retry) == 1`` 拿到 0）。
        #
        # **这是墙钟依赖的 flaky，与被测逻辑无关**：系统任务总共只有 3 个，
        # 一次领 20 条（生产默认值）就必然包含本任务，与谁排在前面无关。
        first = [item for item in service.claim_due(now=now, max_tasks=20) if item["task_key"] == key]
        assert len(first) == 1
        assert first[0]["claim_count"] == 1
        first_id = first[0]["run_id"]

        # 显式把**另一个**系统任务排到本任务前面（next_run_at 更早），
        # 钉住「名额不会被别人抢走」这件事 —— 不靠墙钟碰运气。
        other = db.get(ScheduledTask, "system:print_asset_warm")
        assert other is not None
        other.next_run_at = now + timedelta(seconds=10)
        db.commit()

        retry = [item for item in service.claim_due(now=now + timedelta(seconds=601), max_tasks=20)
                 if item["task_key"] == key]
        assert len(retry) == 1
        assert retry[0]["run_id"] == first_id
        assert retry[0]["claim_count"] == 2

        db.expire_all()
        run = db.get(ScheduledTaskRun, first_id)
        assert run.status == "RUNNING"
        assert run.scheduled_for == first[0]["scheduled_for"]
        service._finish(first[0], "FAILED", now + timedelta(seconds=602), message="stale owner")
        db.expire_all()
        assert db.get(ScheduledTaskRun, first_id).status == "RUNNING"
        assert db.get(ScheduledTask, key).lease_token == retry[0]["token"]
        service._finish(retry[0], "SUCCESS", now + timedelta(seconds=602))
        db.expire_all()
        assert db.get(ScheduledTaskRun, first_id).status == "SUCCESS"
    finally:
        db.execute(delete(ScheduledTaskRun).where(ScheduledTaskRun.task_key == key))
        db.execute(delete(ScheduledTask).where(ScheduledTask.task_key == key))
        db.commit()


def test_nginx_disables_access_logging_for_secret_bearing_tick():
    root = Path(__file__).resolve().parents[2]
    for config in (root / "deploy/nginx/cwq.conf", root / "deploy/nginx/acct.xins.live.conf"):
        source = config.read_text(encoding="utf-8")
        assert "location ~ ^/api/scheduler/tick/?$" in source
        location = source.split("location ~ ^/api/scheduler/tick/?$", 1)[1].split("location /api/", 1)[0]
        assert "access_log off;" in location


def test_secret_rotation_admin_boundary_and_redaction(client, auth, plain_auth, scheduler_db, monkeypatch, caplog):
    monkeypatch.setattr(service, "claim_due", lambda **kwargs: [])
    endpoints = [
        ("get", "/api/system/scheduler/tasks", {}),
        ("get", "/api/system/scheduler/runs", {}),
        ("post", "/api/system/scheduler/secret/rotate", {}),
        ("delete", "/api/system/scheduler/secret/previous", {}),
    ]
    for method, path, kwargs in endpoints:
        assert getattr(client, method)(path, headers=plain_auth, **kwargs).status_code == 403
    first_response = client.post("/api/system/scheduler/secret/rotate", headers=auth)
    assert first_response.status_code == 200, first_response.text
    assert first_response.headers["cache-control"] == "no-store"
    first = first_response.json()["secret"]
    second = client.post("/api/system/scheduler/secret/rotate", headers=auth).json()["secret"]
    scheduler_db.expire_all()
    assert service.trigger_secret_digests(scheduler_db) == (service.secret_digest(second), service.secret_digest(first))
    for secret in (first, second):
        for suffix in ("", "/"):
            response = client.get(f"/api/scheduler/tick{suffix}", params={"key": secret})
            assert response.status_code == 202
            assert response.headers["cache-control"] == "no-store"
            assert secret not in response.text
    retired = client.delete("/api/system/scheduler/secret/previous", headers=auth)
    assert retired.status_code == 200
    assert client.get("/api/scheduler/tick", params={"key": first}).status_code == 401
    assert client.get("/api/scheduler/tick", params={"key": second}).status_code == 202
    # Audit details and settings never persist either plaintext credential.
    scheduler_db.expire_all()
    audit = list(scheduler_db.scalars(select(AuditLog).where(AuditLog.action.like("SCHEDULER_%"))))
    stored = repr([(item.detail, item.before, item.after) for item in audit])
    stored += repr(list(scheduler_db.execute(select(SystemSetting.key, SystemSetting.value))))
    assert first not in stored and second not in stored
    # httpx's client-side request log is outside the server redaction boundary.
    server_logs = "\n".join(record.getMessage() for record in caplog.records if not record.name.startswith("httpx"))
    assert first not in server_logs and second not in server_logs


def test_concurrent_first_ticks_discover_and_claim_only_once(scheduler_db, monkeypatch):
    monkeypatch.setattr(service, "SYSTEM_TASKS", {
        "test_concurrent": {"schedule": {"type": "cron", "expression": "* * * * *"}},
    })
    now = service.utcnow()
    barrier = threading.Barrier(2)

    def tick():
        barrier.wait(timeout=10)
        return service.claim_due(now=now)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(tick) for _ in range(2)]
        claims = [claim for future in futures for claim in future.result(timeout=20)]
    assert len(claims) == 1
    assert claims[0]["task_key"] == "system:test_concurrent"
    assert len(list(scheduler_db.scalars(select(ScheduledTask)))) == 1
    assert len(list(scheduler_db.scalars(select(ScheduledTaskRun)))) == 1


def test_同步系统任务一次读取全部现有任务(scheduler_db, monkeypatch):
    monkeypatch.setattr(service, "SYSTEM_TASKS", {
        "test_one": {"schedule": {"type": "cron", "expression": "* * * * *"}},
        "test_two": {"schedule": {"type": "cron", "expression": "5 * * * *"}},
        "test_three": {"schedule": {"type": "cron", "expression": "9 * * * *"}},
    })
    statements: list[str] = []
    bind = scheduler_db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if "sys_scheduled_task" in statement:
            statements.append(statement)

    try:
        service.sync_tasks(scheduler_db, service.utcnow())
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    task_reads = [
        statement for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
        and "FROM sys_scheduled_task" in statement
    ]
    assert len(task_reads) == 1, task_reads
    assert "task_key IN" in task_reads[0]
    assert len(scheduler_db.scalars(select(ScheduledTask)).all()) == 3


def test_backup_switch_stops_expired_run_replay(scheduler_db):
    now = service.utcnow()
    key = "system:oss_backup"
    scheduler_db.add(ScheduledTask(
        task_key=key, owner_type="SYSTEM", task_name="oss_backup",
        schedule=service.SYSTEM_TASKS["oss_backup"]["schedule"], enabled=True,
        next_run_at=now - timedelta(minutes=1),
    ))
    system_settings.set_value(scheduler_db, "backup_enabled", "1")
    scheduler_db.commit()
    claim = next(item for item in service.claim_due(now=now) if item["task_key"] == key)
    system_settings.set_value(scheduler_db, "backup_enabled", "0")
    scheduler_db.commit()
    after_expiry = now + timedelta(seconds=service.LEASE_SECONDS + 1)
    assert not any(item["task_key"] == key for item in service.claim_due(now=after_expiry))
    scheduler_db.expire_all()
    assert scheduler_db.get(ScheduledTask, key).enabled is False
    run = scheduler_db.get(ScheduledTaskRun, claim["run_id"])
    assert run.status == "SKIPPED" and run.error_code == "TASK_UNAVAILABLE"


def test_system_tasks_use_existing_services_and_report_failures(scheduler_db, monkeypatch):
    calls = []
    monkeypatch.setattr(service.backup_service, "run_backup", lambda db, actor: (
        calls.append(actor.username) or SimpleNamespace(failed=[], prune_error=None)
    ))
    service._run_system("oss_backup")
    assert calls == ["scheduler"]
    monkeypatch.setattr(service.backup_service, "run_backup", lambda *args, **kwargs: SimpleNamespace(
        failed=[SimpleNamespace(book_label="泉州星悦荟商业管理有限公司 / 星悦荟")],
        prune_error=None))
    with pytest.raises(RuntimeError, match="备份失败 1 项"):
        service._run_system("oss_backup")


def test_备份失败的告警要指名道姓(scheduler_db, monkeypatch):
    """**「备份失败 1 项」没有可操作性。**

    收件人得自己去翻 26 条运行记录才知道是哪本账；而失败的往往就是**一本**
    （一个账套的原件没传上去）。告警邮件里要带上账套名 ——
    2026-11-24 那封邮件就只写了「备份失败 1 项；清理异常：无」。
    """
    monkeypatch.setattr(service.backup_service, "run_backup", lambda *args, **kwargs: SimpleNamespace(
        failed=[SimpleNamespace(book_label="泉州星悦荟商业管理有限公司 / 星悦荟")],
        prune_error=None))

    with pytest.raises(RuntimeError) as excinfo:
        service._run_system("oss_backup")

    assert "星悦荟" in str(excinfo.value), \
        f"告警消息里没有账套名：{excinfo.value}"


def test_备份失败的告警要写出失败原因(scheduler_db, monkeypatch):
    """**光有账套名还不够，要写出为什么。**

    2026-12-17~24 那 8 天，告警每天只有「备份失败 1 项（泉州星悦荟…）；
    清理异常：无」——真正的原因（`ExportRefused: 数据库仍引用原件
    invoices/batch_2.pdf，但磁盘上已经没有这个文件…`）只躺在
    `sys_backup_run.message` 里，没有一个人定位到。原因必须跟着账套名
    一起进告警。
    """
    原因 = ("ExportRefused: 数据库仍引用原件 invoices/batch_2.pdf，但磁盘上"
          "已经没有这个文件。拒绝把缺证据的快照标成成功。")
    monkeypatch.setattr(service.backup_service, "run_backup", lambda *args, **kwargs: SimpleNamespace(
        failed=[SimpleNamespace(
            book_label="泉州星悦荟商业管理有限公司 / 星悦荟", message=原因)],
        prune_error=None))

    with pytest.raises(RuntimeError) as excinfo:
        service._run_system("oss_backup")

    消息 = str(excinfo.value)
    assert "batch_2.pdf" in 消息, f"告警消息里没有失败原因：{消息}"
    assert "ExportRefused" in 消息, f"告警消息里没有失败原因：{消息}"


def test_备份告警的原因太长会截断且不挤掉后面几项(scheduler_db, monkeypatch):
    """原因很长时每项收口到 ``BACKUP_ALERT_DETAIL_MAX``，而不是把邮件撑爆。

    邮件正文对整段 ``message`` 只留 1000 字（``_backup_content``）；一条
    traceback 几千字贴进去，后面几项与「发生时间」会被一起截掉 ——
    那正是 2026-12-17 那封邮件「只有一个账套名、看不出为什么」的同类。
    """
    超长 = "ExportRefused: " + "原" * 2000
    monkeypatch.setattr(service.backup_service, "run_backup", lambda *args, **kwargs: SimpleNamespace(
        failed=[SimpleNamespace(book_label="甲账套 / 甲", message=超长),
                SimpleNamespace(book_label="乙账套 / 乙", message="AccessKey 无效")],
        prune_error=None))

    with pytest.raises(RuntimeError) as excinfo:
        service._run_system("oss_backup")

    消息 = str(excinfo.value)
    assert "甲账套" in 消息 and "乙账套" in 消息, 消息
    assert "AccessKey 无效" in 消息, f"第一项把第二项挤掉了：{消息}"
    # 每项的原因各自收口到上限（含省略号）
    assert 消息.count("原") <= service.BACKUP_ALERT_DETAIL_MAX, \
        f"单条原因没有截断：{len(消息)}"


def test_备份告警整体不超过邮件正文上限(scheduler_db, monkeypatch):
    """3 项失败、每项原因都顶格时，整段 ``message`` 仍要落在 1000 字以内。

    ``app.notify.events._backup_content`` 对整段 ``message`` 只留 1000 字。
    抬头 + 账套名 + 3 × 300 字原因会超过它，于是尾部被静默截掉 ——
    那就又回到「看不出为什么」。整段预算 ``BACKUP_ALERT_DETAIL_BUDGET``
    要保证抬头、原因与后面的「发生时间」都还看得见。
    """
    from app.notify import events as notify_events

    def _run() -> str:
        try:
            service._run_system("oss_backup")
        except RuntimeError as exc:
            return str(exc)
        raise AssertionError("没有抛失败")

    monkeypatch.setattr(service.backup_service, "run_backup", lambda *args, **kwargs: SimpleNamespace(
        failed=[SimpleNamespace(book_label=f"{'甲' * 60} / 账套{i}", message="原" * 300)
                for i in range(3)],
        prune_error=None))

    消息 = _run()
    assert len(消息) <= 1000, f"整段超过邮件正文上限：{len(消息)}"
    _subject, body = notify_events._backup_content("账套备份（每日 OSS）", 消息)
    assert "失败原因" in body and "原" in body, f"正文里没有失败原因：{body}"
    assert "发生时间" in body, f"「发生时间」被挤掉了：{body}"


def test_打印资源预热没在用CDN或没配OSS时跳过(scheduler_db, monkeypatch):
    """两条「跳过」都是**必须**的，不是可选优化。

    * 没配 ``PRINT_ASSET_BASE`` ⇒ 打印页拼的是同源 URL，桶里那些字节没有
      任何人会来取（首次约 70 MB 的渲染与上传，纯浪费）；
    * OSS 没配全 ⇒ 判失败的话，新装机与测试环境**每小时一封告警**。
    """
    from app.backup.config import ConfigIncomplete
    from app.cdn import warm as warm_mod
    from app.core.config import settings

    预热 = []
    monkeypatch.setattr(warm_mod, "warm",
                        lambda db: 预热.append(1) or {"failed": 0, "uploaded": 0})

    monkeypatch.setattr(settings, "print_asset_base", "")
    assert service._run_system("print_asset_warm")["error_code"] == "CDN_NOT_IN_USE"

    monkeypatch.setattr(settings, "print_asset_base", "https://cdn.xins.live")

    def _缺配置(db):
        raise ConfigIncomplete("OSS 参数不全，缺：Bucket")

    monkeypatch.setattr("app.backup.config.require_ready", _缺配置)
    assert service._run_system("print_asset_warm")["error_code"] == "OSS_NOT_READY"
    assert 预热 == [], "该跳过的时候仍然渲染上传了"

    monkeypatch.setattr("app.backup.config.require_ready", lambda db: {})
    assert service._run_system("print_asset_warm")["status"] == "SUCCESS"
    assert 预热 == [1]


def test_reenabling_cron_in_same_minute_keeps_completed_occurrence(scheduler_db, monkeypatch):
    monkeypatch.setattr(service, "SYSTEM_TASKS", {
        "test_reenable": {"schedule": {"type": "cron", "expression": "* * * * *"}},
    })
    now = service.utcnow()
    claim = service.claim_due(now=now)[0]
    service._finish(claim, "SUCCESS", now)
    scheduler_db.expire_all()
    row = scheduler_db.get(ScheduledTask, claim["task_key"])
    # An administrator re-enabling cron in the same minute resets to that minute.
    row.next_run_at = service._next(row.schedule, now, include_current_minute=True)
    scheduler_db.commit()
    assert service.claim_due(now=now) == []
    scheduler_db.expire_all()
    assert scheduler_db.get(ScheduledTask, claim["task_key"]).next_run_at > now
    runs = list(scheduler_db.scalars(select(ScheduledTaskRun)))
    assert len(runs) == 1 and runs[0].status == "SUCCESS"


# ------------------------------------------------------------------ 失败告警的接线


def _拦下告警(monkeypatch):
    """把通知派发换成同步记录器。

    拦在 ``dispatch_async`` 这一层：事件函数（``task_failed`` /
    ``backup_failed``）自己会调它，而那一层是**同步**的 —— 于是断言是
    确定的，不依赖守护线程跑到哪一步（跑线程是 flaky 事）。
    """
    from app.notify import events as notify_events

    发出的 = []
    monkeypatch.setattr(notify_events, "dispatch_async",
                        lambda event, subject, body: 发出的.append((event, subject, body)))
    return 发出的


def _建到期任务(db, task_key, task_name):
    now = service.utcnow()
    db.add(ScheduledTask(
        task_key=task_key, owner_type="SYSTEM", task_name=task_name,
        schedule={"type": "cron", "expression": "47 3 * * *"}, enabled=True,
        next_run_at=now - timedelta(minutes=1),
    ))
    db.commit()
    return now


def test_任务失败会发告警邮件(scheduler_db, monkeypatch):
    """**接线**的证据：任务失败 → 真的发出一封告警邮件。

    ``test_notify.py`` 测的是事件函数**本身**；这里测的是**调用点** ——
    ``scheduler/service.py::_notify_failure`` 是不是真的在任务失败时被调到。

    少了这条，将来有人重构 ``execute_claim`` 把那两行删掉，通知就会
    **静默消失**：任务失败照旧记进 run 记录，界面照旧看得到，但管理员
    再也收不到信 —— 而 ``test_notify.py`` 照样全绿（它测的是那个函数，
    不是谁在调它）。
    """
    发出的 = _拦下告警(monkeypatch)

    def _炸(name, **kwargs):
        raise RuntimeError("任务炸了")

    monkeypatch.setattr(service, "_run_system", _炸)
    now = _建到期任务(scheduler_db, "system:custom_task", "custom_task")

    claim = next(item for item in service.claim_due(now=now)
                 if item["task_key"] == "system:custom_task")
    service.execute_claim(claim)

    assert len(发出的) == 1, f"任务失败了却没有告警：{发出的}"
    event, subject, body = 发出的[0]
    assert event == "TASK_FAILED"
    assert "system:custom_task" in subject
    assert "任务炸了" in body
    # run 记录仍然是失败的 —— 两条通道各司其职：审计是证据，邮件是检测
    scheduler_db.expire_all()
    run = scheduler_db.get(ScheduledTaskRun, claim["run_id"])
    assert run.status == "FAILED"


def test_租约已被接管后旧执行失败不误发告警(scheduler_db, monkeypatch):
    发出的 = _拦下告警(monkeypatch)

    def fail_run(name, **kwargs):
        raise RuntimeError("旧执行失败")

    monkeypatch.setattr(service, "_run_system", fail_run)
    now = _建到期任务(scheduler_db, "system:stale_task", "stale_task")
    stale = next(item for item in service.claim_due(now=now)
                 if item["task_key"] == "system:stale_task")
    replacement = next(item for item in service.claim_due(
        now=now + timedelta(seconds=service.LEASE_SECONDS + 1))
        if item["task_key"] == "system:stale_task")
    monkeypatch.setattr(service, "_renew_lease", lambda claim: True)

    service.execute_claim(stale)

    assert 发出的 == []
    scheduler_db.expire_all()
    row = scheduler_db.get(ScheduledTask, "system:stale_task")
    assert row.lease_token == replacement["token"]
    assert scheduler_db.get(ScheduledTaskRun, stale["run_id"]).status == "RUNNING"


def test_日志清理失败不影响已领取任务的提交(scheduler_db, monkeypatch):
    monkeypatch.setattr(service, "prune_log_tables",
                        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("清理失败")))
    now = _建到期任务(scheduler_db, "system:keep_claim", "keep_claim")

    claim = next(item for item in service.claim_due(now=now)
                 if item["task_key"] == "system:keep_claim")

    scheduler_db.expire_all()
    row = scheduler_db.get(ScheduledTask, "system:keep_claim")
    assert row.current_run_id == claim["run_id"]
    assert row.lease_token == claim["token"]


def test_备份任务失败发的是备份告警(scheduler_db, monkeypatch):
    """备份失败走**另一个事件类型**（BACKUP_FAILED）。

    分流不是洁癖：备份失败时该说的那句是「备份是出事后的退路」，而对
    插件任务说这句话是错的。分开还让两条告警**不共用限流桶** —— 锁定
    告警刷屏不该把备份告警一起压掉。
    """
    发出的 = _拦下告警(monkeypatch)

    def _炸(name, **kwargs):
        raise RuntimeError("AccessKey 无效")

    monkeypatch.setattr(service, "_run_system", _炸)
    system_settings.set_value(scheduler_db, "backup_enabled", "1", updated_by="test")
    scheduler_db.commit()
    now = _建到期任务(scheduler_db, "system:oss_backup", "oss_backup")

    claim = next(item for item in service.claim_due(now=now)
                 if item["task_key"] == "system:oss_backup")
    service.execute_claim(claim)

    assert len(发出的) == 1, f"备份失败了却没有告警：{发出的}"
    event, subject, body = 发出的[0]
    assert event == "BACKUP_FAILED"
    assert "AccessKey 无效" in body
    assert "退路" in body, f"备份告警里没有点明它是退路：{body!r}"


def test_一轮调度不会同时把连接池吃干(monkeypatch):
    """``execute_claims`` 同时最多跑 ``MAX_PARALLEL_CLAIMS`` 个（2026-11-08）。

    ``claim_due`` 一次最多给 20 个，而每进程连接池是 5 + 5 —— 全放出去，
    抢不到连接的线程 5 秒后抛 ``TimeoutError``，任务被记成 FAILED 还推一条
    失败通知，**而它其实只是没排上队**。这条钉住上限真的生效。
    """
    lock = threading.Lock()
    in_flight, peak, done = [0], [0], [0]

    def fake_claim(claim, runtime=None):
        with lock:
            in_flight[0] += 1
            peak[0] = max(peak[0], in_flight[0])
        time.sleep(0.02)          # 不加延迟，线程池里根本重叠不起来
        with lock:
            in_flight[0] -= 1
            done[0] += 1

    monkeypatch.setattr(service, "execute_claim", fake_claim)
    asyncio.run(service.execute_claims([{"run_id": str(i)} for i in range(20)]))

    assert done[0] == 20, f"只跑了 {done[0]} 个，丢任务了"
    assert peak[0] <= service.MAX_PARALLEL_CLAIMS, (
        f"同时跑了 {peak[0]} 个，上限是 {service.MAX_PARALLEL_CLAIMS}"
    )
