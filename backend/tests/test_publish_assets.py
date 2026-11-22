"""发布期上传静态资源到 OSS：键就是 URL 路径、增量跳过、不传 br 树。

**为什么这三件事要钉住。**

* **键 = URL 路径**：CDN 拿请求路径当对象键去桶里取，多一层前缀就是一次 404
  加一次回源 —— 上传白做了，而且**不报错**（镜像回源会把它盖过去）。
* **增量**：文件名带内容哈希，**键在 = 内容对**，重传是纯浪费。
* **不传 br 树**：那是给 nginx 用的平行目录，站点不引用它；CDN 自己在边缘压。
"""
from __future__ import annotations

import sys

import pytest

from app.backup import oss_client as oss_mod
from scripts import publish_assets as pub


def _dist(tmp_path, *, with_br: bool = True):
    """一个最小前端产物：index.html + 两个 assets（其中一个在 br 树里有副本）。"""
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (dist / "runtime-config.js").write_text("window.x=1", encoding="utf-8")
    (dist / "assets" / "index-abc123.js").write_text("console.log(1)", encoding="utf-8")
    (dist / "assets" / "style-def456.css").write_text("body{}", encoding="utf-8")
    if with_br:
        (dist / "br" / "assets").mkdir(parents=True)
        (dist / "br" / "assets" / "index-abc123.js").write_bytes(b"\x00brotli")
    return dist


def test_对象键就是URL路径(tmp_path):
    """键 = 产物里的相对路径（``assets/…``），原样不加工。"""
    dist = _dist(tmp_path)
    files = pub.collect(dist, include_html=False)

    keys = [pub.site_key(key) for _path, key in files]

    assert "assets/index-abc123.js" in keys
    assert not any(key.startswith("/") for key in keys)
    # br 树是给 nginx 的平行目录，站点不引用 —— 不传。
    assert not any("br/" in key for key in keys)


def test_不是站点资源形状的键直接拒绝():
    """没有前缀旋钮，也就没有「上传成功、CDN 上却没有」这种沉默失败。"""
    assert pub.site_key("index.html") == "index.html"
    assert pub.site_key("runtime-config.js") == "runtime-config.js"
    with pytest.raises(ValueError):
        pub.site_key("backup/assets/a.js")


def test_配置优先级是命令行高于环境高于数据库(monkeypatch):
    monkeypatch.setattr(pub, "_db_config",
                        lambda: {"endpoint": "db.example.com", "bucket": "db-bucket"})
    monkeypatch.setenv("OSS_BUCKET", "env-bucket")

    class Args:
        no_db = False
        endpoint = None        # 「没给」是 None，不是空串
        access_key_id = "AK"
        access_key_secret = "SK"
        bucket = None

    cfg = pub.oss_settings(Args())
    assert cfg["endpoint"] == "db.example.com"   # 库里那份优先于「没有」
    assert cfg["bucket"] == "env-bucket"         # 环境变量优先于库
    assert cfg["access_key_id"] == "AK"


def test_已在桶里的带哈希资源跳过_html每次都传(monkeypatch, tmp_path):
    dist = _dist(tmp_path)
    monkeypatch.setattr(pub, "_db_config", lambda: {})
    monkeypatch.setenv("OSS_ENDPOINT", "oss-cn-guangzhou.aliyuncs.com")
    monkeypatch.setenv("OSS_ACCESS_KEY_ID", "AK")
    monkeypatch.setenv("OSS_ACCESS_KEY_SECRET", "SK")
    monkeypatch.setenv("OSS_BUCKET", "cdn-acct")

    existing = {"assets/index-abc123.js"}
    uploaded: list[tuple[str, dict]] = []

    monkeypatch.setattr(oss_mod, "oss_bucket", lambda cfg, **kw: _ctx(object()))
    monkeypatch.setattr(oss_mod, "iter_objects",
                        lambda bucket, prefix: [oss_mod.RemoteObject(key=key, size=1,
                                                                     last_modified=None)
                                                for key in existing])
    monkeypatch.setattr(oss_mod, "put_bytes",
                        lambda bucket, key, data, headers=None:
                        uploaded.append((key, headers or {})) or "etag")

    monkeypatch.setattr(sys, "argv", ["publish_assets.py", "--dist", str(dist),
                                      "--include-html", "--no-db"])
    assert pub.main() == 0

    keys = [key for key, _h in uploaded]
    # 带内容哈希且已在桶里 ⇒ 跳过。
    assert "assets/index-abc123.js" not in keys
    # 其余都传。
    assert "assets/style-def456.css" in keys
    # **入口 HTML 与 runtime-config.js 不带哈希**，每次都要重传。
    assert "index.html" in keys and "runtime-config.js" in keys

    headers = dict(uploaded)["index.html"]
    assert headers["Cache-Control"] == "no-cache, must-revalidate"
    # runtime-config.js 也不带哈希、随发布变 —— 不能给一年 immutable。
    assert dict(uploaded)["runtime-config.js"]["Cache-Control"] == "no-cache, must-revalidate"
    assert dict(uploaded)["assets/style-def456.css"]["Content-Type"] == "text/css"


class _ctx:
    def __init__(self, bucket):
        self.bucket = bucket

    def __enter__(self):
        return self.bucket

    def __exit__(self, *_exc):
        return False
