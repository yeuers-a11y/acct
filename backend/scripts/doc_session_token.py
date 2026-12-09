#!/usr/bin/env python
"""给文档截图脚本签一个访问令牌。

    .venv/bin/python scripts/doc_session_token.py docdemo

**为什么需要它。** 管理员登录要走邮箱二次验证（``/api/auth/login`` 不发令牌，
只发一个挑战），截图脚本总不能去点邮件里的链接。这个脚本走的是**同一条
签发函数**（``core.security.create_access_token``），只是不经过那封邮件。

它只签发令牌，**不做任何别的**：不改开关、不改配置、不碰生产 ——
连库都必须是本机那一个（见下面那道闸），指到别的库直接拒绝。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.core.security import create_access_token  # noqa: E402
from app.models import SysUser  # noqa: E402


def _local_only() -> bool:
    """只许对着本机那一个库签令牌。

    **这道闸不是形式。** 这个脚本绕过了邮箱二次验证 —— 它签出来的令牌
    能直接进系统。拿它对着生产库跑，就等于凭空多了一把万能钥匙。
    所以先看库地址：不是 localhost / 127.0.0.1 一律不签。
    """
    url = (settings.database_url or "").lower()
    host = url.split("@")[-1].split("/")[0].split(":")[0]
    return host in ("localhost", "127.0.0.1", "::1", "")


def main() -> int:
    username = sys.argv[1] if len(sys.argv) > 1 else "docdemo"
    if not _local_only():
        print("拒绝：当前配置指向的不是本机数据库 —— 这个脚本只给本地开发库用。")
        return 2
    db = SessionLocal()
    try:
        user = db.scalar(select(SysUser).where(SysUser.username == username))
        if user is None:
            print(f"找不到用户 {username}")
            return 1
        token, _ = create_access_token(
            user.id, user.username, is_admin=bool(user.is_admin),
            token_version=user.token_version or 0,
            mfa_at=int(time.time()),
        )
        print(token)
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
