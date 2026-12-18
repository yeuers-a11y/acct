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
    """把落盘目录、阈值、基址都钉住，免得碰真实配置。

    本组用例的预算（800 / 1500 / 2000 B）按原始 JSON 字节数标定，
    紧凑模式（omit_structured=True / False）的阈值与 bytes 校验由下方独立用例覆盖。
    """
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 1500)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 3)
    monkeypatch.setattr(settings, "mcp_artifact_ttl_seconds", 900)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")
    monkeypatch.setattr(settings, "mcp_response_format", "json")
    return tmp_path


def _big(count: int = 40) -> _Big:
    return _Big(items=[_Row(n=i, name="科目" * 5) for i in range(count)])


def test_小结果不落文件(artifact_env):
    small = _Big(items=[_Row(n=1, name="电费")])
    out = artifacts.maybe_spill(small, ctx=make_ctx())
    assert out is small
    assert out.artifact is None
    assert list(artifact_env.glob("*.json")) == []


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), "不是行数"])
def test_列式块脏行数安全归零(bad):
    block = {
        "rows": {"a": []},
        "counts": {"row_count": bad},
    }

    assert artifacts._columnar_row_count(block) == 0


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


def test_链接里_api只出现一次(monkeypatch, tmp_path):
    """MCP 端点的 scope["root_path"] 已被适配器写成 "/api"。

    Starlette 的 base_url 正是拿 root_path 当地基，于是它带着这段**被剥掉**
    的前缀；再拼 ARTIFACT_URL_PATH（本身已含 "/api"）就会得到
    "/api/api/mcp/artifacts/…" —— 那个地址 404。

    守的是：链接里 "/api" 只出现一次。
    """
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 1500)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 3)
    monkeypatch.setattr(settings, "mcp_review_base_url", "")
    ctx = make_ctx()
    scope = ctx.request_context.request.scope
    scope["root_path"] = "/api"        # 适配器剥前缀后的样子
    scope["app_root_path"] = "/api"    # Starlette base_url 用的就是它
    scope["mcp_app_root_path"] = ""    # 外层根路径（剥前缀之前）
    scope["server"] = ("127.0.0.1", 8000)
    out = artifacts.maybe_spill(_big(), ctx=ctx)
    assert out.artifact is not None
    assert "/api/api" not in out.artifact.url
    assert out.artifact.url.startswith(
        "http://127.0.0.1:8000" + artifacts.ARTIFACT_URL_PATH + "/")


def test_部署在子路径下时前缀保留(monkeypatch, tmp_path):
    """外层根路径（部署前缀）要留在链接里，但不能和 "/api" 叠加。"""
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 1500)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 3)
    monkeypatch.setattr(settings, "mcp_review_base_url", "")
    ctx = make_ctx()
    scope = ctx.request_context.request.scope
    scope["root_path"] = "/fin/api"
    scope["app_root_path"] = "/fin/api"
    scope["mcp_app_root_path"] = "/fin"
    scope["server"] = ("127.0.0.1", 8000)
    out = artifacts.maybe_spill(_big(), ctx=ctx)
    assert out.artifact is not None
    assert out.artifact.url.startswith(
        "http://127.0.0.1:8000/fin" + artifacts.ARTIFACT_URL_PATH + "/")
    assert "/api/api" not in out.artifact.url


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


def test_属主侧车损坏时按无权限处理(artifact_env):
    from app.mcp.errors import McpForbiddenError

    data_path = artifact_env / ("a" * 32 + ".json")
    data_path.write_text("{}", encoding="utf-8")
    artifacts._meta_path_of(data_path).write_text(
        json.dumps({"owner_user_id": "not-an-int"}),
        encoding="utf-8",
    )

    with pytest.raises(McpForbiddenError):
        artifacts._check_artifact_owner(data_path, 1)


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
    from app.mcp.tools import vouchers as detail
    from tests.mcp_helpers import make_principal

    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 1)
    for day in ("2026-10-08", "2026-10-09", "2026-10-10"):
        make_voucher(f"{day}", dr=[("560207", "12800.00", "租金")],
                     cr=[("1002", "12800.00", "付租金")], posted=True)

    result = detail.search_vouchers(
        ctx=make_ctx(make_principal(user_id=admin_user.id,
                                    username=admin_user.username)),
        book=book.id)

    assert result.artifact is not None
    assert result.artifact.truncated[0].total == 3
    # 512B 预算下，连一张凭证的固定字段都可能放不下；内联到 0 是允许的，
    # 关键是明细不能被说成「拿全了」，完整数据仍在 artifact 里。
    assert len(result.items) <= 1
    assert result.total == 3, "分页总数照旧是全量 —— 预览不改口径"
    # **预览不改页长**：paging.returned 说「这次内联了 1 条」，页长仍是 50 ——
    # 按 returned 估翻页次数会把一整年的账算成几十页（B1）。
    assert result.paging.returned == len(result.items)
    assert result.paging.page_size_effective == 20, "明细类工具签名默认 20 条"
    assert result.paging.has_more is False
    # **本页被截了**要写在分页块里：`has_more=false` 只说没有下一页，
    # 这一页本身少了行 —— 只看 has_more 会把「截过」读成「拿全了」。
    assert result.paging.truncated is True


def test_没截断时分页块说没截(db, book, make_voucher, admin_user,
                       artifact_env, monkeypatch):
    """反过来也要钉住：没落文件时 ``truncated`` 必须是 false。"""
    from app.mcp.tools import vouchers as detail
    from tests.mcp_helpers import make_principal

    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 10 * 1024 * 1024)
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    result = detail.search_vouchers(
        ctx=make_ctx(make_principal(user_id=admin_user.id,
                                    username=admin_user.username)),
        book=book.id)

    assert result.artifact is None
    assert result.paging.truncated is False
    assert result.paging.returned == len(result.items)


class _Detail(BaseModel):
    text: str = ""


class _RowWithDetail(BaseModel):
    """顶层行里还带一层明细的行（凭证行 + 分录那种形状）。"""

    n: int
    head: str
    details: list[_Detail] = []


class _BigNested(McpResult):
    """顶层列表 + 每行一个嵌套列表的出参形状。"""

    caliber: str = "test"
    items: list[_RowWithDetail] = []


def _nested_big(count: int = 40) -> _BigNested:
    """顶层行**自己就占大头字节**、每行只带三条明细的那种形状。"""
    return _BigNested(items=[
        _RowWithDetail(n=i, head="固定字段" * 40,
                       details=[_Detail(text="明细" * 30) for _ in range(3)])
        for i in range(count)])


def test_内联体一定收得回预算里(artifact_env, monkeypatch):
    """回归：收敛顺序改成「先砍嵌套」后，内联体曾留在预算之外。

    死路径（父行已经被顶层裁掉的明细）也会被算进「先砍嵌套」那一轮 ——
    砍它一个字节都不减，却把 64 次迭代预算吃光，顶层一次都没被裁。
    实测内联 85 703 B、预算只有 65 536 B（改动前是 43 663 B）。

    **artifact 这一层的全部意义就是把内联体压回预算内**，留在预算外就等于
    这一层白做了：响应体该多大还是多大，只是多了一句「完整结果在链接里」。
    """
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 2000)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 5)

    out = artifacts.maybe_spill(_nested_big(40), ctx=make_ctx())

    assert out.artifact is not None
    body = len(out.model_dump_json().encode("utf-8"))
    assert body <= settings.mcp_artifact_threshold_bytes, (
        f"内联体 {body} 字节仍超预算 {settings.mcp_artifact_threshold_bytes} 字节")

    # 完整数据仍在文件里 —— 收窄的是内联体，不是数据本身。
    path = artifacts.resolve(out.artifact.url.rsplit("/", 1)[-1])
    assert path is not None
    assert len(json.loads(path.read_text(encoding="utf-8"))["items"]) == 40


def test_先舍明细再舍顶层行(artifact_env, monkeypatch):
    """收敛的**偏好**：明细先舍，顶层行留着当概览。

    调用方要的往往就是「有哪几笔」：给它几张凭证头（分录另取）比给它 0 行
    有用得多。所以顶层行要留，明细可以没有。
    """
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 2000)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 5)

    out = artifacts.maybe_spill(_nested_big(40), ctx=make_ctx())

    assert out.items, "顶层行应当留着当概览 —— 一行都不给等于「有数据但没给」"
    assert all(not row.details for row in out.items), (
        "明细应当先被舍掉 —— 顶层行留着当概览，明细另取")

    # 被截掉的那几行要**说得清**：顶层共多少条、内联了几条。
    cut = [c for c in out.artifact.truncated if c.field == "items"][0]
    assert cut.total == 40
    assert cut.returned == len(out.items)


class _Link(BaseModel):
    gid: str = ""


class _TwoLists(McpResult):
    """两个顶层列表、大小差很多的出参形状。"""

    caliber: str = "test"
    items: list[_RowWithDetail] = []
    links: list[_Link] = []


def test_两个顶层列表也收得回预算里(artifact_env, monkeypatch):
    """顶层列表不止一个时，收敛不能只盯着最大的那一个。

    「links 只有 1 条、items 有 40 条」这种形状最容易露馅：按「谁行数多砍
    谁」会一直砍 items，links 那 1 条反倒留着 —— 但 links 本身也是字节。
    """
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 800)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 5)

    out = artifacts.maybe_spill(
        _TwoLists(items=[_RowWithDetail(n=i, head="固定字段" * 40,
                                   details=[_Detail(text="明细" * 30)
                                            for _ in range(3)])
                      for i in range(40)],
                      links=[_Link(gid="g1")]),
        ctx=make_ctx())

    assert out.artifact is not None
    body = len(out.model_dump_json().encode("utf-8"))
    assert body <= settings.mcp_artifact_threshold_bytes, (
        f"内联体 {body} 字节仍超预算 {settings.mcp_artifact_threshold_bytes} 字节")

    path = artifacts.resolve(out.artifact.url.rsplit("/", 1)[-1])
    assert path is not None
    body_file = json.loads(path.read_text(encoding="utf-8"))
    assert len(body_file["items"]) == 40
    assert len(body_file["links"]) == 1


def test_单行就超预算时内联体照样收得回预算(artifact_env, monkeypatch):
    """**兜底**：一行本身就超过预算时，内联体仍然要收进预算里。

    这时顶层只能归零 —— note 会说「本次没有内联任何明细」，完整数据仍在
    artifact 里。预算是硬约束：留在预算外就等于 artifact 这一层白做了。
    """
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 2000)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 5)

    out = artifacts.maybe_spill(
        _BigNested(items=[_RowWithDetail(n=1, head="巨" * 3000,
                                      details=[_Detail(text="明细" * 30)
                                               for _ in range(3)])]),
        ctx=make_ctx())

    assert out.artifact is not None
    body = len(out.model_dump_json().encode("utf-8"))
    assert body <= settings.mcp_artifact_threshold_bytes, (
        f"内联体 {body} 字节仍超预算 {settings.mcp_artifact_threshold_bytes} 字节")

    note = [n for n in out.notes if "返回体较大" in n][0]
    assert "没有内联" in note

    path = artifacts.resolve(out.artifact.url.rsplit("/", 1)[-1])
    assert path is not None
    assert len(json.loads(path.read_text(encoding="utf-8"))["items"]) == 1


def test_紧凑默认模式按紧凑字节判阈值且artifact_bytes记完整JSON大小(artifact_env, monkeypatch):
    """覆盖生产默认分支（compact + omit_structured=True）与双载分支（omit_structured=False）。

    守三条口径（审查第 15、24 条）：
    1. ``artifact.bytes`` 始终记录落盘完整 JSON 文件的字节数，而非紧凑预览大小；
    2. ``compact + omit_structured=True`` 按紧凑文本字节数判阈值并收敛；
    3. ``compact + omit_structured=False`` 按「JSON + 紧凑文本」合计真实上线字节数收敛。
    """
    from app.mcp.compact import render_compact

    monkeypatch.setattr(settings, "mcp_response_format", "compact")
    monkeypatch.setattr(settings, "mcp_compact_omit_structured", True)

    sample = _Big(items=[_Row(n=i, name=f"不同科目名称{i:03d}-明细说明") for i in range(60)])
    raw_json_bytes = len(sample.model_dump_json().encode("utf-8"))
    compact_bytes = len(render_compact(json.loads(sample.model_dump_json())).encode("utf-8"))
    assert compact_bytes > 600

    # 阈值介于紧凑字节与 JSON 字节之间：纯 LLM 紧凑模式下不落盘，保留全部 60 行内联
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", compact_bytes + 50)
    inlined = artifacts.maybe_spill(
        _Big(items=[_Row(n=i, name=f"不同科目名称{i:03d}-明细说明") for i in range(60)]),
        ctx=make_ctx(),
    )
    assert inlined.artifact is None
    assert len(inlined.items) == 60

    # 阈值低于紧凑字节：落盘，且 artifact.bytes 严格等于完整 JSON 文件大小
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 800)
    spilled = artifacts.maybe_spill(
        _Big(items=[_Row(n=i, name=f"不同科目名称{i:03d}-明细说明") for i in range(60)]),
        ctx=make_ctx(),
    )
    assert spilled.artifact is not None
    # 文件里是完整的**紧凑** JSON（与内联同一套词汇），bytes 记的是文件本身的大小。
    on_disk = artifacts.resolve(spilled.artifact.artifact_id).read_bytes()
    assert spilled.artifact.bytes == len(on_disk)
    assert json.loads(on_disk) == json.loads(render_compact(json.loads(sample.model_dump_json())))
    assert raw_json_bytes > 0
    spilled_compact_len = len(
        render_compact(json.loads(spilled.model_dump_json())).encode("utf-8")
    )
    assert spilled_compact_len <= 800

    # compact + omit_structured=False：真实上线字节 = JSON + 紧凑文本，两者之和须 <= 阈值
    monkeypatch.setattr(settings, "mcp_compact_omit_structured", False)
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 1800)
    both = artifacts.maybe_spill(
        _Big(items=[_Row(n=i, name=f"不同科目名称{i:03d}-明细说明") for i in range(60)]),
        ctx=make_ctx(),
    )
    assert both.artifact is not None
    assert both.artifact.bytes == len(artifacts.resolve(both.artifact.artifact_id).read_bytes())
    both_json = both.model_dump_json()
    both_wire = len(both_json.encode("utf-8")) + len(
        render_compact(json.loads(both_json)).encode("utf-8")
    )
    assert both_wire <= 1800
