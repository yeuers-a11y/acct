"""原件落盘的持久化工具：刷盘后再原子改名，并同步父目录。"""
from __future__ import annotations

import os
from pathlib import Path


def sync_file(handle) -> None:
    """把已打开文件的数据刷到存储设备。"""
    handle.flush()
    os.fsync(handle.fileno())


def sync_path(path) -> None:
    """把已经关闭的文件刷到存储设备。"""
    with open(path, "rb") as handle:
        os.fsync(handle.fileno())


def sync_directory(path) -> None:
    """把目录项变更刷到存储设备。"""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace_durable(source, target) -> None:
    """原子改名，并确保新目录项已经持久化。"""
    target = Path(target)
    os.replace(source, target)
    sync_directory(target.parent)
