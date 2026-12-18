"""计划任务 schedule JSONB 的脏形状不能拖垮整轮领取或原样透出。"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import delete

from app.models import ScheduledTask, ScheduledTaskRun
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
        db.commit()


def _task(key: str, schedule, *, minutes_ago: int) -> ScheduledTask:
    return ScheduledTask(
        task_key=key, owner_type="SYSTEM", task_name="legacy_test",
        schedule=schedule, enabled=True,
        next_run_at=service.utcnow() - timedelta(minutes=minutes_ago),
    )


@pytest.mark.parametrize(
    "schedule",
    [
        pytest.param("坏数据", id="string"),
        pytest.param(["坏数据"], id="array"),
        pytest.param(17, id="number"),
        pytest.param({"type": "interval", "minutes": 0}, id="zero-interval"),
        pytest.param({"type": "cron", "expression": "不是 cron"}, id="bad-cron"),
        pytest.param({"type": "cron"}, id="missing-expression"),
    ],
)
def test_claim_due_skips_dirty_schedule_without_blocking_valid_task(
    scheduler_db, schedule
):
    suffix = uuid.uuid4().hex[:8]
    dirty_key = f"system:legacy_bad_{suffix}"
    good_key = f"system:good_{suffix}"
    scheduler_db.add(_task(dirty_key, schedule, minutes_ago=2))
    scheduler_db.add(_task(
        good_key, {"type": "interval", "minutes": 5}, minutes_ago=1))
    scheduler_db.commit()

    claimed = service.claim_due(now=service.utcnow(), max_tasks=20)
    claimed_keys = {item["task_key"] for item in claimed}

    assert good_key in claimed_keys
    assert dirty_key not in claimed_keys
    scheduler_db.expire_all()
    assert scheduler_db.get(ScheduledTask, dirty_key).enabled is False


def test_scheduler_task_list_omits_dirty_schedule(client, auth, scheduler_db):
    suffix = uuid.uuid4().hex[:8]
    dirty_key = f"system:legacy_bad_{suffix}"
    good_key = f"system:good_{suffix}"
    scheduler_db.add(_task(dirty_key, ["坏数据"], minutes_ago=1))
    scheduler_db.add(_task(
        good_key, {"type": "cron", "expression": "17 7 * * *"}, minutes_ago=1))
    scheduler_db.commit()

    response = client.get("/api/system/scheduler/tasks", headers=auth)
    assert response.status_code == 200, response.text
    rows = {row["task_key"]: row for row in response.json()}

    assert rows[dirty_key]["schedule"] is None
    assert rows[good_key]["schedule"] == {"type": "cron", "expression": "17 7 * * *"}
