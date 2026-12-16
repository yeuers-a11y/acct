from __future__ import annotations

import pytest

from app.core.config import settings
from app.taxdecl import storage


def test_申报原件路径不能跳出配置目录(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "tax_storage_dir", str(tmp_path / "tax"))

    with pytest.raises(ValueError, match="路径非法"):
        storage.path_for("../outside.pdf")
    with pytest.raises(ValueError, match="路径非法"):
        storage.remove("../outside.pdf")
