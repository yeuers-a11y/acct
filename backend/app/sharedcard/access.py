"""共享卡的授权 —— 「保留显式授权」那条路的落点。

**为什么要有这张表**：插件时代共享卡是**管理员逐个授权**的（manifest 里
``access.default = "none"``：装上插件不等于能用）。插件平台撤掉之后，这道门
得由宿主自己守 —— 否则「插件没授权」这条判据会连同插件一起消失，共享卡
就变成了「谁登录谁能用」。

**为什么不改成「有那本账的权限就能看」**：那是**权限语义放宽** —— 生产上
user 9 有全部 12 本账的账套权限，他会**突然看到全部 10 张卡**（含卡 3 的
2,263 行流水与 6,658 条核对记录）。插件平台的消失不该顺手改产品口径。

**授权名单从 ``plugin_user_access`` 搬来**（迁移 0061）：原来有授权的人现在
仍然有，原来没有的仍然没有，**撤销过的也照搬** —— 撤过的人不该因为平台撤掉
就「顺手复活」，要重新给他权限得管理员显式再授权一次。

**判据**：``sharedcard_access`` 里有这个用户、且没被撤销 → 放行。
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.sharedcard import SharedCardAccess

__all__ = ["require_sharedcard_access", "has_sharedcard_access", "grant_sharedcard_access",
           "revoke_sharedcard_access", "list_sharedcard_access"]


def has_sharedcard_access(db: Session, user) -> bool:
    """这个用户有没有共享卡的授权。"""
    row = db.get(SharedCardAccess, int(user.id))
    return row is not None and row.revoked_at is None


def require_sharedcard_access(db: Session, user) -> SharedCardAccess:
    """没有授权就当「共享卡不存在」。

    **为什么是 404 而不是 403**：403 等于告诉对方「这个功能存在，只是你不行」。
    共享卡对没授权的人**整个不存在** —— 与插件时代的观感一致（插件没装 /
    没启用时，宿主那些依赖它的点全部静默降级）。
    """
    row = db.get(SharedCardAccess, int(user.id))
    if row is None or row.revoked_at is not None:
        raise HTTPException(404, "共享卡对账不可用")
    return row


def list_sharedcard_access(db: Session) -> list[int]:
    """有共享卡授权（未撤销）的用户 id 列表。"""
    rows = db.scalars(
        select(SharedCardAccess.user_id).where(SharedCardAccess.revoked_at.is_(None))
    ).all()
    return [int(item) for item in rows]


def grant_sharedcard_access(db: Session, user_id: int, *, granted_by: int | None = None,
                       commit: bool = True) -> None:
    """给一个用户共享卡授权（幂等）。

    ``commit=False`` 时只 flush —— 让「一次改两项」落在同一个事务里
    （管理员授权接口就是这么调的）。"""
    row = db.get(SharedCardAccess, int(user_id))
    if row is None:
        db.add(SharedCardAccess(user_id=int(user_id), granted_by=granted_by))
    else:
        row.revoked_at = None
        row.granted_by = granted_by
        row.granted_at = func.now()
    if commit:
        db.commit()
    else:
        db.flush()


def revoke_sharedcard_access(db: Session, user_id: int, *, commit: bool = True) -> None:
    """撤销一个用户的共享卡授权（幂等）。**不删行** —— 撤销过一次这件事本身
    是要留痕的。``commit=False`` 同上。"""
    row = db.get(SharedCardAccess, int(user_id))
    if row is not None and row.revoked_at is None:
        row.revoked_at = func.now()
        if commit:
            db.commit()
        else:
            db.flush()
