"""科目改码与按编码配置写入之间的串行协议。"""
from __future__ import annotations

import hashlib

from sqlalchemy import func, select
from sqlalchemy.orm import Session


def lock_subject_code_configuration(db: Session, book_id: int) -> None:
    """锁住一本账的“科目编码身份”配置事务。

    科目改码要先查所有按编码保存的引用，再决定是否写新码；规则、公式、
    税务映射和年结设置又可能同时在另一事务里写入。两边只在各自事务内
    检查或写入，读已提交下会互相看不到对方：改码查完引用后，配置请求把
    旧码写进来，两边都成功。

    这类写都是低频配置操作，按账套用一把事务级 advisory lock 串行即可。
    所有入口必须在读取引用/科目编码之前取得同一把锁，避免先查后等。
    """
    digest = hashlib.blake2b(
        f"subject-code-config:{int(book_id)}".encode("utf-8"),
        digest_size=8,
    ).digest()
    db.execute(select(func.pg_advisory_xact_lock(
        int.from_bytes(digest, "big", signed=True))))
