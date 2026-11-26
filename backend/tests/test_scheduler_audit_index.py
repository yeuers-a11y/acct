"""调度器幂等标记的局部索引，谓词必须与代码里的常量逐字一致（迁移 0065）。

为什么要单开一条用例：索引谓词是**字符串**，它与
``scheduler/service.py::SYSTEM_TASK_MARK_ACTION`` 之间没有任何编译期联系。
常量改一次名字，索引照旧建在库里、查询照旧出结果 —— 只是再也匹配不上，
静默退回每小时一次的 ``audit_log`` 全表扫。这正是「护栏存在但没生效」那一类
最难发现的问题（见 ``tests/test_migration_guardrails.py`` 开头）。

同时钉住索引确实到了库里：conftest 每次都从 0001 建到 head，所以「迁移写了
但存量库没拿到」在这里看不出来 —— 那条由 ``test_migration_guardrails`` 的
存量库升级用例负责。
"""
from __future__ import annotations

from sqlalchemy import text

from app.scheduler.service import SYSTEM_TASK_MARK_ACTION

INDEX = "ix_audit_task_marker"
ENTITY = "scheduled_task_run"


def test_标记局部索引存在且谓词与常量一致(db):
    ddl = db.execute(text(
        "select indexdef from pg_indexes where indexname = :name"), {"name": INDEX}
    ).scalar()
    assert ddl, f"迁移 0065 应当已经建好 {INDEX}"

    # 列
    assert "(entity_id)" in ddl.replace('"', "")
    # 谓词：两个字面量一个都不能少，且必须是局部索引
    assert "WHERE" in ddl.upper(), ddl
    assert SYSTEM_TASK_MARK_ACTION in ddl, (
        f"索引谓词里的 action 与 SYSTEM_TASK_MARK_ACTION={SYSTEM_TASK_MARK_ACTION!r} "
        f"对不上，查询将退回全表扫：{ddl}")
    assert ENTITY in ddl, f"索引谓词里的 entity 与 {ENTITY!r} 对不上：{ddl}"
