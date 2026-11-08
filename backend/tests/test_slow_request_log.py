"""慢请求留痕（2026-11-08）。

**为什么值得一条用例**：这行日志是「系统卡不卡」唯一的证据 ——
服务以 ``--no-access-log`` 起，nginx 的 log_format 里也没有 ``$request_time``。
写坏了不会报错，只会安静地什么都不记，然后下次再出「点保存卡十几秒」时
还是查不清。所以钉两头：**超过阈值的会记**，**没超过的不记**。
"""
from __future__ import annotations

import logging

import pytest

from app.core.config import settings


@pytest.fixture
def threshold():
    """临时改慢请求阈值，用完还原。"""
    old = settings.slow_request_ms
    try:
        yield lambda ms: setattr(settings, "slow_request_ms", ms)
    finally:
        settings.slow_request_ms = old


def _slow_lines(caplog) -> list[str]:
    return [rec.getMessage() for rec in caplog.records
            if rec.name == "cwq" and "慢请求" in rec.getMessage()]


def test_超过阈值的请求会记一行慢请求(client, caplog, threshold):
    threshold(-1)                      # 负数 = 每个请求都算慢
    caplog.set_level(logging.WARNING, logger="cwq")
    caplog.clear()                     # 夹具自己也发过请求，别算进来

    r = client.get("/api/auth/config")     # 匿名可读，不依赖账套
    assert r.status_code == 200

    lines = _slow_lines(caplog)
    assert lines, "超过阈值却一行都没记 —— 「卡不卡」又变成只能猜了"
    # 请求号要能对上用户截图里那一串，否则这条日志定位不到具体请求。
    assert any(r.headers["x-request-id"] in line for line in lines), (
        f"日志里的请求号与响应对不上：{lines}")


def test_没超过阈值的请求不记(client, caplog, threshold):
    threshold(10 ** 9)                 # 大到不可能命中
    caplog.set_level(logging.WARNING, logger="cwq")
    caplog.clear()

    r = client.get("/api/auth/config")
    assert r.status_code == 200
    assert not _slow_lines(caplog), (
        "没超过阈值也记了 —— 那就退化成全量访问日志，平时没人看")
