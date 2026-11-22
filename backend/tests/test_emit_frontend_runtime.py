"""``emit_frontend_runtime.py`` 在「构建期已定绝对基址」形态下的两条线。

2026-11-22 之前，产物里是 ``/assets/...``，部署期改写是**唯一**把静态地址
指向 CDN 的地方。此后生产改成构建期 ``VITE_BASE=https://cdn.xins.live/``，
Vite 连 ``<script src="/runtime-config.js">`` 也一并改成了 CDN 域名 ——
而配置脚本**绝不能**跟着页面走（改了配置不生效，那正是这个脚本存在的
第一理由）。这里钉死两件事：

1. 不管产物里配置脚本打的是什么前缀，都改回源站（或同源的相对地址）；
2. 基址换成别的域名时，``find_leftover`` 要报出来 —— 否则页面照开，
   资源全从旧域名取，谁也不会发现。
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "emit_frontend_runtime.py"

CDN = "https://cdn.xins.live/"

BUILT_WITH_CDN = """<!doctype html>
<html><head>
<script src="https://cdn.xins.live/runtime-config.js"></script>
<script type="module" crossorigin src="https://cdn.xins.live/assets/index-abc.js"></script>
<link rel="stylesheet" crossorigin href="https://cdn.xins.live/assets/index-def.css">
</head><body></body></html>
"""


@pytest.fixture(scope="module")
def script():
    """按文件路径加载（``scripts/`` 没有 ``__init__.py``，它不是个包）。"""
    spec = importlib.util.spec_from_file_location("cwq_emit_frontend_runtime", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_构建期绝对基址下配置脚本仍被改回源站(script):
    new, notes = script.rewrite_index_html(BUILT_WITH_CDN, CDN, "https://acct.xins.live")

    assert 'src="https://acct.xins.live/runtime-config.js"' in new
    assert 'src="https://cdn.xins.live/assets/index-abc.js"' in new  # 资源不动
    assert any("runtime-config.js" in n for n in notes)


def test_没给源站时配置脚本改回同源相对地址(script):
    """``CWQ_ORIGIN`` 默认是空 —— 那时配置脚本必须在源站根上，且只能改一次。"""
    once, _ = script.rewrite_index_html(BUILT_WITH_CDN, CDN, "")
    assert 'src="/runtime-config.js"' in once

    twice, notes = script.rewrite_index_html(once, CDN, "")
    assert twice == once
    assert notes == []


def test_同源产物再跑一次不改(script):
    html = ('<script src="/runtime-config.js"></script>'
            '<script src="/assets/index-abc.js"></script>')
    new, _ = script.rewrite_index_html(html, "/", "")
    assert new == html


def test_报出指向别的域名的资源(script):
    """拿旧域名构建的产物装到新域名上：页面能开，资源全从旧域名取。"""
    leftover = script.find_leftover(BUILT_WITH_CDN, CDN)
    assert leftover == []

    leftover = script.find_leftover(BUILT_WITH_CDN, "https://cdn2.xins.live/")
    assert leftover == ["https://cdn.xins.live/assets/index-abc.js",
                        "https://cdn.xins.live/assets/index-def.css"]
