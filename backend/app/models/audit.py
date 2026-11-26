"""操作审计。

因为凭证号允许回收复用，日志必须保存被删/被改凭证的完整快照，
否则同一个号码事后无法对应到具体内容。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_book_time", "book_id", "created_at"),
        # **按时间判龄用的索引**（app/maintenance.py 的保留期清理）。
        # 上面那个带 book_id 前缀，清理时只按 created_at 过滤，用不上它 ——
        # 于是每次清理都是一次全表扫，而这是全套系统里增长最快的一张表。
        Index("ix_audit_created_at", "created_at"),
        # **调度器幂等标记的局部索引**（迁移 0065）。
        # ``scheduler/service.py::claim_system_task`` 每个触发点都要查一次
        # 「这个幂等键是不是已经被别的 worker 占过」，每小时一次。本表是
        # 全库增长最快的表（每次业务写都落一行），没有索引时那条查询是
        # 全表扫 —— 不只是几百毫秒延迟，还会把整张日志表灌进 shared_buffers，
        # 把 period / subject / voucher 的热页挤出去。
        #
        # 谓词里的两个字面量必须与 ``scheduler/service.py`` 的
        # ``SYSTEM_TASK_MARK_ACTION`` / ``entity="scheduled_task_run"``
        # 逐字一致 —— 改了那边不改这里，索引匹配不上，静默退回全表扫。
        # ``tests/test_scheduler_audit_index.py`` 钉住这一致性。
        Index(
            "ix_audit_task_marker", "entity_id",
            postgresql_where=text(
                "action = 'SCHEDULER_SYSTEM_TASK' AND entity = 'scheduled_task_run'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int | None] = mapped_column(ForeignKey("book.id", ondelete="SET NULL"))
    user_id: Mapped[int | None] = mapped_column(Integer)
    username: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    action: Mapped[str] = mapped_column(String(48), nullable=False)
    entity: Mapped[str] = mapped_column(String(48), default="", nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    detail: Mapped[str] = mapped_column(Text, default="", nullable=False)
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
