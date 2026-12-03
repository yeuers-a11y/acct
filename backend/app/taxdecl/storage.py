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

import os
import tempfile
from pathlib import Path

from app.core.config import settings

__all__ = ["root", "relative_name", "path_for", "save_bytes", "remove",
           "import_roots", "resolve_import_dir"]


def root() -> Path:
    path = Path(settings.tax_storage_dir).expanduser()
    path.mkdir(parents=True, exist_ok=True)
    return path


def relative_name(book_id: int, sha256: str) -> str:
    return f"{book_id}/{sha256[:2]}/{sha256}.pdf"


def path_for(relative: str) -> Path:
    return root() / relative


def save_bytes(book_id: int, sha256: str, data: bytes) -> str:
    """把原件落盘，返回相对路径。

    **先写同目录临时文件再改名**：改名是原子的，读的一方不会读到半个文件；
    同一份内容并发上传两次也不会互相踩。
    """
    relative = relative_name(book_id, sha256)
    target = path_for(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        return relative
    fd, temp = tempfile.mkstemp(prefix=".upload-", suffix=".pdf", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temp, target)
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


def import_roots() -> list[Path]:
    """允许扫描的根目录（已展开、已 resolve）。"""
    raw = (settings.tax_import_roots or "").strip()
    if not raw:
        raw = "data/tax_import"
    return [Path(item.strip()).expanduser().resolve()
            for item in raw.split(",") if item.strip()]


def resolve_import_dir(raw: str) -> Path:
    """把用户给的目录路径限制在白名单根目录之下。

    **这是信任边界。** 目录批量导入要读服务器上的文件，而路径来自前端。
    不设白名单的话，``/etc``、``~/.ssh`` 都能被扫；只做「必须存在」的校验
    等于什么都没做。

    用 ``resolve()``（会解开 ``..`` 与符号链接）之后再比前缀，且必须是
    **真子路径** —— ``/data/tax_import_evil`` 不能因为共同前缀混进来。
    """
    from fastapi import HTTPException

    if not isinstance(raw, str) or not raw.strip():
        raise HTTPException(400, "请给出目录路径")
    try:
        target = Path(raw.strip()).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        raise HTTPException(404, "目录不存在") from None
    if not target.is_dir():
        raise HTTPException(400, "这是一个文件，不是目录")
    for base in import_roots():
        if target == base or base in target.parents:
            return target
    raise HTTPException(403, "这个目录不在允许导入的范围内")
