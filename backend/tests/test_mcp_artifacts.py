"""大结果转短期文件链接（``app/mcp/artifacts.py`` + 下载口）。

守的是三件事：

* **小结果一个字不动** —— 没有 artifact、没有文件；
* **大结果**：内联只留前 N 行，文件里是完整那份（行数对得上）；
* **拿不准就原样返回** —— 没有可信基址、阈值关掉时，宁可响应大一点，
  也不把一次成功的查询换成一句错误。
"""
from __future__ import annotations

import json
import os
import time

import pytest
from pydantic import BaseModel

from app.core.config import settings
from app.mcp import artifacts
from app.mcp.schemas import McpResult
from tests.mcp_helpers import make_ctx


class _Row(BaseModel):
    n: int
    name: str


class _Big(McpResult):
    """一个够像真工具出参的模型：caliber/notes + 一组模型行。"""

    caliber: str = "test"
    items: list[_Row] = []


@pytest.fixture
def artifact_env(tmp_path, monkeypatch):
    """把落盘目录、阈值、基址都钉住，免得碰真实配置。"""
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 1500)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 3)
    monkeypatch.setattr(settings, "mcp_artifact_ttl_seconds", 900)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")
    return tmp_path


def _big(count: int = 40) -> _Big:
    return _Big(items=[_Row(n=i, name="科目" * 5) for i in range(count)])


def test_小结果不落文件(artifact_env):
    small = _Big(items=[_Row(n=1, name="电费")])
    out = artifacts.maybe_spill(small, ctx=make_ctx())
    assert out is small
    assert out.artifact is None
    assert list(artifact_env.glob("*.json")) == []


def test_大结果只留预览_文件里是全量(artifact_env):
    out = artifacts.maybe_spill(_big(40), ctx=make_ctx())

    assert out.artifact is not None
    assert out.artifact.url.startswith(
        "https://acct.example.test" + artifacts.ARTIFACT_URL_PATH + "/")
    assert out.artifact.truncated[0].field == "items"
    assert (out.artifact.truncated[0].returned,
            out.artifact.truncated[0].total) == (3, 40)
    assert len(out.items) == 3
    assert any("只内联了前 3 条" in note for note in out.notes)

    path = artifacts.resolve(out.artifact.url.rsplit("/", 1)[-1])
    assert path is not None
    body = json.loads(path.read_text(encoding="utf-8"))
    assert len(body["items"]) == 40
    assert body["items"][39]["n"] == 39


def test_没有可信基址就原样返回(artifact_env, monkeypatch):
    monkeypatch.setattr(settings, "mcp_review_base_url", "")
    # make_ctx 的 base_url 是 http://testserver —— 既不是 HTTPS 也不在本机。
    out = artifacts.maybe_spill(_big(40), ctx=make_ctx())
    assert out.artifact is None
    assert len(out.items) == 40
    assert list(artifact_env.glob("*.json")) == []


def test_阈值设0等于关闭(artifact_env, monkeypatch):
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 0)
    out = artifacts.maybe_spill(_big(40), ctx=make_ctx())
    assert out.artifact is None
    assert len(out.items) == 40


def test_预览条数为0时只给链接(artifact_env, monkeypatch):
    """``preview_rows=0`` ⇒ **一条明细都不内联**，只有 artifact 链接。

    2026-11-20 用户定的：大结果不摆预览，要看数据就打开链接。守的是
    「确实一条没给」「文件里一条不少」「note 不能再说『前 0 条』」。
    """
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 0)
    out = artifacts.maybe_spill(_big(40), ctx=make_ctx())

    assert out.artifact is not None
    assert out.artifact.truncated[0].returned == 0
    assert out.artifact.truncated[0].total == 40
    assert out.items == []
    note = [n for n in out.notes if "返回体较大" in n][0]
    assert "没有内联" in note
    assert "前 0 条" not in note

    path = artifacts.resolve(out.artifact.url.rsplit("/", 1)[-1])
    assert len(json.loads(path.read_text(encoding="utf-8"))["items"]) == 40


def test_过期与非法id都取不到(artifact_env):
    out = artifacts.maybe_spill(_big(40), ctx=make_ctx())
    artifact_id = out.artifact.url.rsplit("/", 1)[-1]
    path = artifacts.resolve(artifact_id)
    assert path is not None

    old = time.time() - settings.mcp_artifact_ttl_seconds - 10
    os.utime(path, (old, old))
    assert artifacts.resolve(artifact_id) is None
    assert not path.exists(), "过期文件应当顺手删掉"

    assert artifacts.resolve("../../etc/passwd") is None
    assert artifacts.resolve("../" + artifact_id) is None


def test_下载口返回完整文件(client, artifact_env):
    out = artifacts.maybe_spill(_big(40), ctx=make_ctx())
    artifact_id = out.artifact.url.rsplit("/", 1)[-1]

    resp = client.get(f"{artifacts.ARTIFACT_URL_PATH}/{artifact_id}")
    assert resp.status_code == 200, resp.text
    assert len(resp.json()["items"]) == 40
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["referrer-policy"] == "no-referrer"
    assert "attachment" in resp.headers["content-disposition"]

    assert client.get(f"{artifacts.ARTIFACT_URL_PATH}/{'x' * 32}").status_code == 404
    assert client.get(f"{artifacts.ARTIFACT_URL_PATH}/bad").status_code == 404


def test_工具调用会真的落文件(db, book, make_voucher, admin_user,
                     artifact_env, monkeypatch):
    """接在 ``mcp_tool`` 装饰器上：真工具的返回体过大时走同一条路。"""
    from app.mcp.tools import detail
    from tests.mcp_helpers import make_principal

    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 1)
    for day in ("2026-10-08", "2026-10-09", "2026-10-10"):
        make_voucher(f"{day}", dr=[("560207", "12800.00", "租金")],
                     cr=[("1002", "12800.00", "付租金")], posted=True)

    result = detail.search_vouchers(
        ctx=make_ctx(make_principal(user_id=admin_user.id,
                                    username=admin_user.username)),
        book_id=book.id)

    assert result.artifact is not None
    assert result.artifact.truncated[0].total == 3
    # 512B 预算下，连一张凭证的固定字段都可能放不下；内联到 0 是允许的，
    # 关键是明细不能被说成「拿全了」，完整数据仍在 artifact 里。
    assert len(result.items) <= 1
    assert result.total == 3, "分页总数照旧是全量 —— 预览不改口径"
    # **预览不改页长**：paging.returned 说「这次内联了 1 条」，页长仍是 50 ——
    # 按 returned 估翻页次数会把一整年的账算成几十页（B1）。
    assert result.paging.returned == len(result.items)
    assert result.paging.page_size_effective == 50
    assert result.paging.has_more is False
    # **本页被截了**要写在分页块里：`has_more=false` 只说没有下一页，
    # 这一页本身少了行 —— 只看 has_more 会把「截过」读成「拿全了」。
    assert result.paging.truncated is True


def test_没截断时分页块说没截(db, book, make_voucher, admin_user,
                       artifact_env, monkeypatch):
    """反过来也要钉住：没落文件时 ``truncated`` 必须是 false。"""
    from app.mcp.tools import detail
    from tests.mcp_helpers import make_principal

    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 10 * 1024 * 1024)
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    result = detail.search_vouchers(
        ctx=make_ctx(make_principal(user_id=admin_user.id,
                                    username=admin_user.username)),
        book_id=book.id)

    assert result.artifact is None
    assert result.paging.truncated is False
    assert result.paging.returned == len(result.items)
