"""周期记账的授权 —— 与共享卡同一个口径：**保留显式授权**。

**为什么要有这张表**：插件时代周期记账是**管理员逐个授权**的（manifest 里
``access.default = "none"``：装上插件不等于能用）。插件平台撤掉之后，这道门
得由宿主自己守 —— 否则「这个功能谁能用」这条判据会连同插件一起消失。

**为什么不改成「有那本账的权限就能用」**：那会**放宽**权限语义 —— 一本账的
每个会计会突然能看见、能改、能执行别人配的周期规则与摊销计划，而那些凭证
是按规则自动生成的。插件平台的消失不该顺手改产品口径。

**授权名单从 ``plugin_user_access`` 搬来**（迁移 0062）：原来有授权的人现在
仍然有，撤销过的也照搬（不给「顺手复活」）。

**判据**：``periodic_access`` 里有这个用户、且没被撤销 → 放行。
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.periodic import PeriodicAccess

__all__ = ["require_periodic_access", "has_periodic_access", "grant_periodic_access",
           "revoke_periodic_access", "list_periodic_access"]


def has_periodic_access(db: Session, user) -> bool:
    row = db.get(PeriodicAccess, int(user.id))
    return row is not None and row.revoked_at is None


def require_periodic_access(db: Session, user) -> PeriodicAccess:
    """没有授权就当「周期记账不存在」（404，不是 403）。

    403 等于告诉对方「这个功能存在，只是你不行」—— 与插件时代的观感也不一致
    （没装/没授权时宿主那些依赖它的点全部静默降级）。
    """
    row = db.get(PeriodicAccess, int(user.id))
    if row is None or row.revoked_at is not None:
        raise HTTPException(404, "周期记账不可用")
    return row


def list_periodic_access(db: Session) -> list[int]:
    """有周期记账授权（未撤销）的用户 id 列表 —— 定时任务按这些人逐个跑。"""
    rows = db.scalars(
        select(PeriodicAccess.user_id).where(PeriodicAccess.revoked_at.is_(None))
    ).all()
    return [int(item) for item in rows]


def grant_periodic_access(db: Session, user_id: int, *, granted_by: int | None = None,
                       commit: bool = True) -> None:
    """给一个用户周期记账授权（幂等）。

    ``commit=False`` 时只 flush —— 让「一次改两项」落在同一个事务里。"""
    row = db.get(PeriodicAccess, int(user_id))
    if row is None:
        db.add(PeriodicAccess(user_id=int(user_id), granted_by=granted_by))
    else:
        row.revoked_at = None
        row.granted_by = granted_by
        row.granted_at = func.now()
    if commit:
        db.commit()
    else:
        db.flush()


def revoke_periodic_access(db: Session, user_id: int, *, commit: bool = True) -> None:
    """撤销授权（幂等）。**不删行** —— 撤销过这件事本身要留痕。
    ``commit=False`` 同上。"""
    row = db.get(PeriodicAccess, int(user_id))
    if row is not None and row.revoked_at is None:
        row.revoked_at = func.now()
        if commit:
            db.commit()
        else:
            db.flush()
