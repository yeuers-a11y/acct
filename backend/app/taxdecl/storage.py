"""申报表原件的本地留存 —— **按内容寻址**。

一份申报文件存一次：路径由它的 sha256 决定，同一份文件重传只是命中同一个
路径，磁盘上不会多出一份。这与备份模块的对象池是同一个思路，理由也一样 ——
重复的字节不值得存第二遍。

**按账套分目录**：``{book_id}/{sha[:2]}/{sha}.pdf``。两个账套传了同一份文件
（比如做错账套了）各存一份，删一本账不会影响另一本。

**数据库只存相对路径**（``stored_name``），存储根可以整体搬走；
相对路径里全部是我们自己拼的十六进制与数字，没有一个字符来自用户输入。
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from app.core.config import settings
from app.core.durable_files import replace_durable, sync_file

__all__ = ["root", "relative_name", "path_for", "save_bytes", "remove"]

_HASH_CHUNK = 64 * 1024


def root() -> Path:
    path = Path(settings.tax_storage_dir).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def relative_name(book_id: int, sha256: str) -> str:
    return f"{book_id}/{sha256[:2]}/{sha256}.pdf"


def path_for(relative: str) -> Path:
    base = root().resolve()
    path = (base / relative).resolve()
    if base not in path.parents:
        raise ValueError("税务申报原件路径非法")
    return path


def save_bytes(book_id: int, sha256: str, data: bytes) -> str:
    """把原件落盘，返回相对路径。

    **先写同目录临时文件再改名**：改名是原子的，读的一方不会读到半个文件；
    同一份内容并发上传两次也不会互相踩。
    """
    relative = relative_name(book_id, sha256)
    target = path_for(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        try:
            digest = hashlib.sha256()
            with target.open("rb") as existing:
                while chunk := existing.read(_HASH_CHUNK):
                    digest.update(chunk)
            if digest.hexdigest() == sha256:
                return relative
        except OSError:
            pass
    fd, temp = tempfile.mkstemp(prefix=".upload-", suffix=".pdf", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            sync_file(handle)
        replace_durable(temp, target)
    except Exception:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return relative


def remove(relative: str) -> None:
    """删原件。已经不在就当删过了（内容寻址下这是常态，不是错误）。"""
    try:
        path_for(relative).unlink()
    except FileNotFoundError:
        pass
