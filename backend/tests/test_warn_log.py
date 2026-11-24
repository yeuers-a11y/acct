"""用户看得见的提示 —— 留痕（2026-11-24）。

用户反馈：「使用过程中莫名其妙弹警告：会计期间不存在、科目不存在之类的
警告，但完全没影响使用。」

这类提示在这次改动之前**一条日志都不留** —— 既不在审计表里，也不在
应用日志里。页面上它只是一条红字，别的什么都不变，于是下次再遇到
只能靠回忆「上次好像也弹过一句什么」。

这里钉四件事：

  1. 后端拒绝（4xx）会记一行，行里有**用户当时看到的那句话**与请求号；
  2. 参数不合规（422）会记一行；
  3. 前端上报的提示会记一行，带页面与账套；
  4. 前端上报的内容会被清洗 —— 不能靠它往日志里**伪造出一行记录**来。

**为什么第 4 条要单独钉**：上报接口是开放的（登录页上的提示发生在拿到
令牌之前），它写进去的每一段文字都是用户能控制的。不洗���，一段带换行的
文案就能在日志里造出一条假的「用户提示」记录，误导下一次排查。
"""
from __future__ import annotations

import logging

import pytest

from app.api import warnings as warnings_api
from app.core import warnlog


@pytest.fixture(autouse=True)
def _clean_rate_limit():
    """限流状态是进程级的（按人/按来源地址记），用例之间要互不影响。"""
    warnings_api._hits.clear()
    warnings_api._dropped.clear()
    yield
    warnings_api._hits.clear()
    warnings_api._dropped.clear()


def _notice_lines(caplog) -> list[str]:
    return [rec.getMessage() for rec in caplog.records
            if rec.name == "cwq" and warnlog.TAG in rec.getMessage()]


def test_接口拒绝会记一行_带用户看到的那句话和请求号(client, caplog):
    """401 是最常见的一次「用户看到一句红字」，用它当样本。"""
    caplog.set_level(logging.WARNING, logger="cwq")
    caplog.clear()

    r = client.get("/api/system/users")          # 不带令牌 → 401
    assert r.status_code == 401

    lines = _notice_lines(caplog)
    assert lines, "接口拒绝却一行都没记 —— 「弹了个红字但查不到」又回来了"
    line = lines[-1]
    assert "缺少访问令牌" in line, f"日志里没有用户当时看到的那句话：{line}"
    assert "用户提示" in line
    assert r.headers["x-request-id"] in line, (
        f"日志里的请求号与响应对不上，用户截图里的那串串定位不到：{line}")
    assert "/api/system/users" in line, f"日志里没有出事的接口：{line}"


def test_参数不合规也会记一行(client, caplog):
    caplog.set_level(logging.WARNING, logger="cwq")
    caplog.clear()

    r = client.post("/api/auth/login", json={})    # 缺字段 → 422
    assert r.status_code == 422

    lines = _notice_lines(caplog)
    assert lines, "422 没记 —— 前端把校验失败弹成红字，那也是用户看到的提示"
    assert "参数不合规" in lines[-1]


def test_前端上报的提示会记一行_带页面和账套(client, caplog):
    caplog.set_level(logging.WARNING, logger="cwq")
    caplog.clear()

    r = client.post("/api/warnings", json={
        "message": "会计期间不存在",
        "page": "#/reports",
        "book_id": 7,
    })
    assert r.status_code == 200

    lines = _notice_lines(caplog)
    assert lines, "前端上报的提示没记 —— 前端本地生成的那些提示就永远查不到"
    line = lines[-1]
    assert "会计期间不存在" in line
    assert "#/reports" in line, f"日志里没有页面：{line}"
    assert "账套=7" in line, f"日志里没有账套：{line}"
    assert "前端" in line


def test_上报内容里的换行被洗掉_不能伪造日志行(client, caplog):
    """一段带换行的文案如果原样进日志，就能造出一条假的记录来。"""
    caplog.set_level(logging.WARNING, logger="cwq")
    caplog.clear()

    r = client.post("/api/warnings", json={
        "message": "第一行\n2026-11-24 00:00:00 WARNING [cwq] 用户提示 说明=伪造",
    })
    assert r.status_code == 200

    lines = _notice_lines(caplog)
    assert len(lines) == 1, f"一段文案被拆成了多行记录：{lines}"
    assert "\n" not in lines[-1]
    assert len([l for l in lines if "伪造" in l]) == 1


def test_空消息不记(client, caplog):
    caplog.set_level(logging.WARNING, logger="cwq")
    caplog.clear()

    r = client.post("/api/warnings", json={"message": "   "})
    assert r.status_code == 200
    assert not _notice_lines(caplog), "空消息也记 —— 那是纯噪音"


def test_留痕失败不影响主流程(client, caplog, monkeypatch):
    """日志是观测组件：写不进去的时候，恰恰是系统最不对劲的时候。"""

    def boom(*_a, **_k):
        raise RuntimeError("日志盘满了")

    monkeypatch.setattr(warnlog.log, "warning", boom)
    r = client.post("/api/warnings", json={"message": "科目不存在"})
    assert r.status_code == 200, "日志写失败把接口搞挂了"


def test_一分钟超过上限只记一条汇总(client, caplog, monkeypatch):
    """防刷：上限之外的不一条条记，只留一行汇总 —— 不然日志会被自己淹掉。"""
    monkeypatch.setattr(warnings_api, "MAX_PER_MINUTE", 3)
    caplog.set_level(logging.WARNING, logger="cwq")
    caplog.clear()

    for i in range(10):
        r = client.post("/api/warnings", json={"message": f"刷屏提示 {i}"})
        assert r.status_code == 200

    lines = _notice_lines(caplog)
    recorded = [l for l in lines if "刷屏提示" in l]
    assert len(recorded) == 3, f"上限没生效：记了 {len(recorded)} 条"
    # 窗口翻页后，上一窗口「挡下了多少条」要结一行账（一个窗口一行）
    warnings_api._hits.clear()          # 假装窗口过去了
    client.post("/api/warnings", json={"message": "刷屏提示 10"})
    lines = _notice_lines(caplog)
    assert any("限流汇总" in l for l in lines), (
        "被限流挡下的条数没人知道 —— 那就是「提示不见了也不知道去哪了」")


def test_每行日志都带时间戳_不然留痕行没有用():
    """**回归**：生产上整份 api.err.log 一行都没有时间戳。

    根因不在本项目：``logging.basicConfig`` 只在「root 一个 handler 都
    没有」时才按 ``format`` 建 handler；而 MCP SDK 的
    ``configure_logging()`` 早一步给 root 装了一个 ``%(message)s`` 的
    handler，于是我们的 format 从来没生效 —— 实测生产日志
    ``grep -c '^2026-'`` 是 0。

    留痕行的价值恰恰在「什么时候发生的」，所以这里钉住：root 上**每一个**
    handler 都得带时间戳。
    """
    from app.main import configure_logging

    root = logging.getLogger()
    # 造一个「别人装的」handler，模拟 MCP SDK 抢先装的情况
    intruder = logging.StreamHandler()
    intruder.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(intruder)
    try:
        configure_logging()
        fmt = getattr(intruder.formatter, "_fmt", "") or ""
        assert "asctime" in fmt, f"日志格式没钉住，这一行不带时间戳：{fmt!r}"
    finally:
        root.removeHandler(intruder)
