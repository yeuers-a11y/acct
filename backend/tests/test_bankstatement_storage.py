from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from app.bankstatement import storage
from app.core.config import settings


def test_临时名不会决定对账单正式文件名(tmp_path, monkeypatch):
    """临时随机串即使以 ``upload-`` 中的字母开头，也不能让两份原件撞名。"""
    monkeypatch.setattr(settings, "statement_storage_dir", str(tmp_path))
    directory = tmp_path / "7"
    directory.mkdir()
    temp_names = iter((".upload-a.csv", ".upload-aa.csv"))

    def make_temp(*, prefix, suffix, dir):
        path = Path(dir) / next(temp_names)
        return os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600), str(path)

    uuids = iter(("1" * 32, "2" * 32))
    monkeypatch.setattr(storage.tempfile, "mkstemp", make_temp)
    monkeypatch.setattr(
        storage.uuid, "uuid4",
        lambda: SimpleNamespace(hex=next(uuids)),
    )

    first = storage.store(7, "CSV", b"first")
    second = storage.store(7, "CSV", b"second")

    assert first != second
    assert storage.path_for(first).read_bytes() == b"first"
    assert storage.path_for(second).read_bytes() == b"second"
