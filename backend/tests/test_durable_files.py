from __future__ import annotations

import os
from datetime import datetime, timezone

import pytest


def test_原子替换先刷文件再改名并刷父目录(tmp_path, monkeypatch):
    from app.core import durable_files

    calls: list[str] = []

    def fake_fsync(_fd):
        calls.append("fsync")

    def fake_replace(source, target):
        calls.append("replace")
        target.write_bytes(source.read_bytes())
        source.unlink()

    monkeypatch.setattr(durable_files.os, "fsync", fake_fsync)
    monkeypatch.setattr(durable_files.os, "replace", fake_replace)
    source = tmp_path / "temp.pdf"
    target = tmp_path / "final.pdf"
    with source.open("wb") as handle:
        handle.write(b"evidence")
        durable_files.sync_file(handle)
    durable_files.replace_durable(source, target)

    assert target.read_bytes() == b"evidence"
    assert calls == ["fsync", "replace", "fsync"]


def test_来源清单刷盘失败时保留旧清单(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.invoice import storage

    monkeypatch.setattr(settings, "invoice_storage_dir", str(tmp_path))
    storage.write_sources(7, [("旧文件.pdf", "batch_7_src1.pdf")])

    def fail_sync(_handle):
        raise OSError("磁盘写失败")

    monkeypatch.setattr(storage, "sync_file", fail_sync)
    with pytest.raises(OSError, match="磁盘写失败"):
        storage.write_sources(7, [("新文件.pdf", "batch_7_src2.pdf")])

    assert storage.read_sources(7) == [
        ("旧文件.pdf", "batch_7_src1.pdf"),
    ]
    assert not list(tmp_path.glob(".*.tmp"))


def test_税务原件命中旧路径但内容损坏时原子修复(tmp_path, monkeypatch):
    import hashlib

    from app.core.config import settings
    from app.taxdecl import storage

    monkeypatch.setattr(settings, "tax_storage_dir", str(tmp_path))
    data = b"%PDF valid declaration"
    sha256 = hashlib.sha256(data).hexdigest()
    relative = storage.relative_name(9, sha256)
    target = storage.path_for(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"corrupted")

    assert storage.save_bytes(9, sha256, data) == relative
    assert target.read_bytes() == data
    assert not list(target.parent.glob(".upload-*"))


def test_启动清理只删除过期的发票隐藏临时文件(tmp_path, monkeypatch):
    from app.core.config import settings
    from app.invoice import storage

    monkeypatch.setattr(settings, "invoice_storage_dir", str(tmp_path))
    old_upload = tmp_path / ".upload-old.pdf"
    old_merge = tmp_path / ".batch_3.pdf.old.tmp"
    fresh_upload = tmp_path / ".upload-active.pdf"
    final = tmp_path / "batch_3.pdf"
    for path in (old_upload, old_merge, fresh_upload, final):
        path.write_bytes(b"evidence")
    old_at = 1_700_000_000
    for path in (old_upload, old_merge, final):
        os.utime(path, (old_at, old_at))
    os.utime(fresh_upload, (1_700_000_000 + 7 * 3600,) * 2)

    removed = storage.prune_stale_temps(
        now=datetime.fromtimestamp(1_700_000_000 + 8 * 3600, timezone.utc))

    assert removed == 2
    assert not old_upload.exists()
    assert not old_merge.exists()
    assert fresh_upload.exists()
    assert final.exists()
