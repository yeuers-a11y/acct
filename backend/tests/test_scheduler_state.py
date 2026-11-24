"""调度现状脚本：判据是「最近有没有**跑过**」，不是「有没有成功过」。

**这个判据错一次，代价是两条备份路径同时在跑。**

2026-11-24 的离站备份连着两晚失败（``system:oss_backup`` 跑了但判失败），
于是 ``scripts/scheduler_state.py`` 判成「应用调度器没在做离站备份」，
发布脚本据此**重新打开**了旧的 ``cwq-oss-backup.timer`` —— 两条路径同时
启用，正是 ARCHITECTURE §11.13 明令禁止的形状。

而旧 timer 跑的是**同一个脚本**（``scripts/backup_to_oss.py`` → 同一个
``service.run_backup``）：应用调度器失败，它也会失败。开它救不了备份，
只制造重复。**失败的运行同样证明「应用调度器负责这件事」。**
"""
from __future__ import annotations

import importlib.util
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.core.db import SessionLocal
from app.models import ScheduledTaskRun

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _加载脚本():
    spec = importlib.util.spec_from_file_location(
        "cwq_scheduler_state", BACKEND_ROOT / "scripts" / "scheduler_state.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


state_script = _加载脚本()


@pytest.fixture
def 清运行记录():
    with SessionLocal.begin() as db:
        db.execute(ScheduledTaskRun.__table__.delete())
    yield
    with SessionLocal.begin() as db:
        db.execute(ScheduledTaskRun.__table__.delete())


def _写一条运行(status: str, *, 小时前: float):
    now = datetime.now(timezone.utc)
    with SessionLocal.begin() as db:
        db.add(ScheduledTaskRun(
            run_id=uuid.uuid4().hex, task_key=state_script.TASK_KEY,
            owner_type="SYSTEM", task_name="oss_backup",
            scheduled_for=now - timedelta(hours=小时前),
            started_at=now - timedelta(hours=小时前),
            finished_at=now - timedelta(hours=小时前),
            status=status,
        ))


def test_跑过但失败也算应用调度器在负责(清运行记录):
    """**失败的运行照样证明「应用调度器负责这件事」。**"""
    _写一条运行("FAILED", 小时前=2)

    状态 = state_script.collect()

    assert 状态["scheduler_owns_backup"] is True, \
        "判成「没在做」⇒ 发布脚本会重新打开旧 timer ⇒ 两条路径同时跑"
    assert 状态["last_run_status"] == "FAILED"
    assert 状态["last_success_at"] is None, "从没成功过就该是 None"


def test_成功跑过也算应用调度器在负责(清运行记录):
    _写一条运行("SUCCESS", 小时前=2)

    状态 = state_script.collect()

    assert 状态["scheduler_owns_backup"] is True
    assert 状态["last_success_at"] is not None


def test_从来没跑过就看不出谁在负责(清运行记录):
    """没跑过 ⇒ 不知道谁负责 ⇒ 保留旧 timer（宁可多备一次，别一次都不备）。"""
    状态 = state_script.collect()

    assert 状态["scheduler_owns_backup"] is False
    assert 状态["last_run_at"] is None


def test_太久以前跑过不算数(清运行记录):
    """48 小时窗口：备份每天一次，隔天没动静就说明它不再负责了。"""
    _写一条运行("SUCCESS", 小时前=72)

    状态 = state_script.collect()

    assert 状态["scheduler_owns_backup"] is False


def test_跳过不算跑过(清运行记录):
    """``SKIPPED`` 是「压根没执行」（任务停用了），不算它在干活。"""
    _写一条运行("SKIPPED", 小时前=1)

    状态 = state_script.collect()

    assert 状态["scheduler_owns_backup"] is False


def test_退出码跟判据一致(清运行记录):
    """发布脚本靠**退出码**判断（0 = 应用负责），判据与退出码不能各说各话。"""
    _写一条运行("FAILED", 小时前=1)
    assert state_script.main([]) == 0

    with SessionLocal.begin() as db:
        db.execute(ScheduledTaskRun.__table__.delete())
    assert state_script.main([]) == 1
