"""审查修复：MCP 面的三处边界（H-03 / L-26 / L-27）。

**H-03（高）：``search_vouchers`` 的 ``subject_ids`` 没有长度上限。**

多科目路径是「按科目分别查、再合并到同一个字典」，而每个科目各自取满合并
上限张凭证（还带着全部分录的对象图）。以前 ``MAX_SUBJECTS`` **只管关键词
路径**，显式传 ``subject_ids`` 是一条**没有闸**的路 —— 一次调用就能把内存
放大成一次拒绝服务。

这里钉住三件事：

1. 显式传的 ``subject_ids`` 超过上限 ⇒ **结构化 400**（不是把数据全拉出来）；
2. 普通检索已改成一条分页查询（不再有合并集）；**透视**要全量命中集，
   仍受 ``mcp_max_merge_vouchers`` 约束；
3. 限额**取自配置**（``mcp_max_subjects`` / ``mcp_max_merge_vouchers``），
   而不是模块里的常量 —— 配置才是唯一的口径来源。

**L-26：MCP 限流是「每令牌 × 每进程」的内存计数，换一枚令牌就换一个桶。**

**L-27：``mcp_max_range_months`` 在 ``search_vouchers`` 上永远不触发。**
"""
from __future__ import annotations

import pytest
from mcp.server.mcpserver import Context
from mcp.server.context import ServerRequestContext
from mcp.types import CallToolResult
from starlette.requests import Request

from app.core.config import settings
from app.core.db import SessionLocal
from app.mcp.asgi import PRINCIPAL_KEY
from app.mcp.auth import McpPrincipal
from app.mcp.tools import vouchers as detail
from app.models import Subject
from tests.mcp_helpers import error_of


def _ctx(principal: McpPrincipal) -> Context:
    scope = {
        "type": "http", "method": "POST", "path": "/api/mcp", "headers": [],
        "state": {PRINCIPAL_KEY: principal},
    }
    request = Request(scope)
    return Context(request_context=ServerRequestContext(
        session=None, lifespan_context=None, protocol_version="2025-06-18",
        method="tools/call", request=request))


@pytest.fixture
def principal(admin_user) -> McpPrincipal:
    return McpPrincipal(user_id=admin_user.id, username=admin_user.username,
                         token_id=0, token_name="test")


@pytest.fixture
def ctx(principal) -> Context:
    return _ctx(principal)


def _call(fn, **kwargs):
    """成功时摊成字典；出错时原样返回 ``CallToolResult``。"""
    from tests.mcp_helpers import _normalize_call_args
    ctx_val = kwargs.pop("ctx", None)
    call_args = _normalize_call_args(fn.__name__, fn, kwargs)
    if ctx_val is not None:
        call_args["ctx"] = ctx_val
    result = fn(**call_args)
    if isinstance(result, CallToolResult):
        return result
    return result.model_dump() if hasattr(result, "model_dump") else result


def _expect_error(result) -> dict:
    """断言这一步返回了结构化错误，并取出 ``error`` 段。"""
    assert isinstance(result, CallToolResult) and result.is_error, f"本应报错：{result!r}"
    return error_of(result)


def _leaf_ids(db, book_id: int, year: int = 2026) -> list[int]:
    return [row.id for row in db.query(Subject).filter_by(
        book_id=book_id, year=year).order_by(Subject.code).all()]


# --------------------------------------------------------------------- H-03


def test_显式传入的科目个数超过上限时报400而不是把数据全拉出来(db, book, ctx, monkeypatch):
    """显式传 ``subject_ids`` 也有闸 —— 以前这条路是没有闸的。

    报错必须说清「上限是多少、现在传了多少、该怎么办」。
    """
    ids = _leaf_ids(db, book.id)
    assert len(ids) > 2, "这个账套的科目太少，测不出闸"
    monkeypatch.setattr(settings, "mcp_max_subjects", 3)

    result = _call(detail.search_vouchers, ctx=ctx, book_id=book.id,
                    subject_ids=ids[:5])

    error = _expect_error(result)
    assert error["code"] == "bad_request", error
    message = error["message"]
    assert "3" in message and "5" in message, message
    assert "关键字" in message or "科目" in message, message


def test_多科目改成一条查询_翻页不再受合并上限约束(db, book, make_voucher, ctx, monkeypatch):
    """多科目检索是**一条分页查询**，不再按科目各查一遍再合并。

    以前多科目路径要把每个科目的命中整份拉进内存再求并集，所以必须有
    「合并上限」。现在 ``query_vouchers`` 直接接科目集合，分页在库层完成 ——
    翻一页只需要一页的数据，上限没有存在的理由。

    摘要/科目/期间/方向这四个维度同样下推到 SQL（不需要把整批凭证拉回
    内存），合并上限对它们不再适用；只有**对方科目**那一维要按「同凭证
    反向分录里金额最大的那条」逐张配对，仍受这条闸约束。
    """
    monkeypatch.setattr(settings, "mcp_max_merge_vouchers", 1)
    monkeypatch.setattr(settings, "mcp_max_subjects", 60)

    make_voucher("2026-10-08", dr=[("560207", "10.00", "甲")], cr=[("1002", "10.00", "甲")], posted=True)
    make_voucher("2026-10-09", dr=[("560206", "20.00", "乙")], cr=[("1002", "20.00", "乙")], posted=True)
    subjects = {row.code: row.id for row in db.query(Subject).filter_by(book_id=book.id, year=2026).all()}
    ids = [subjects["560207"], subjects["560206"]]

    page = _call(detail.search_vouchers, ctx=ctx, book_id=book.id,
                 subject_ids=ids)
    assert not isinstance(page, CallToolResult), page
    assert page["total"] == 2 and len(page["items"]) == 2

    grouped = _call(detail.search_vouchers, ctx=ctx, book_id=book.id,
                    subject_ids=ids, group_by="subject", group_limit=2)
    assert not isinstance(grouped, CallToolResult), grouped
    assert grouped["group_total"] == 3
    assert grouped["group_totals"] == {
        "vouchers": 2, "entries": 4,
        "debit": "30.00", "credit": "30.00", "net": "0.00",
    }

    counterpart = _call(detail.search_vouchers, ctx=ctx, book_id=book.id,
                        subject_ids=ids, group_by="counterparty")
    message = _expect_error(counterpart)["message"]
    assert "透视上限" in message, message


def test_透视超过上限时提示缩小范围(db, book, make_voucher, ctx, monkeypatch):
    """对方科目维度要整批拉回内存配对 ⇒ 超过上限报错，并说清怎么缩。"""
    monkeypatch.setattr(settings, "mcp_max_merge_vouchers", 2)
    make_voucher("2026-10-08", dr=[("560207", "10.00", "甲")], cr=[("1002", "10.00", "甲")], posted=True)
    make_voucher("2026-10-09", dr=[("560207", "20.00", "乙")], cr=[("1002", "20.00", "乙")], posted=True)
    make_voucher("2026-10-10", dr=[("560207", "30.00", "丙")], cr=[("1002", "30.00", "丙")], posted=True)
    subjects = {row.code: row.id for row in db.query(Subject).filter_by(book_id=book.id, year=2026).all()}

    result = _call(detail.search_vouchers, ctx=ctx, book_id=book.id,
                   subject_ids=[subjects["560207"]], group_by="counterparty")
    message = _expect_error(result)["message"]
    assert "3" in message and "2" in message, message
    assert "缩小" in message, message


# --------------------------------------------------------------------- L-26


def test_限流按用户计数_换一枚令牌不换桶(client, auth, admin_user, monkeypatch):
    """同一用户的第二枚令牌**不换桶** —— 换令牌就换桶等于限流形同虚设。"""
    from app.mcp import auth as auth_mod
    from tests.test_mcp_auth import issue, mcp_post

    auth_mod.reset_rate_limits()
    monkeypatch.setattr(auth_mod.settings, "mcp_max_calls_per_hour", 2)

    busy = issue(client, auth, admin_user.id, name="忙令牌")
    other = issue(client, auth, admin_user.id, name="闲令牌")
    assert busy != other

    for _ in range(2):
        assert mcp_post(client, busy, "tools/list").status_code == 200
    # 忙令牌撞上限。
    assert mcp_post(client, busy, "tools/list").status_code == 429
    # **同一用户的另一枚令牌也该被挡住** —— 桶是按用户开的。
    assert mcp_post(client, other, "tools/list").status_code == 429

    auth_mod.reset_rate_limits()


# --------------------------------------------------------------------- L-27


def test_区间上限只约束跨期查询_按年查询天然更严(db, book, make_voucher, ctx):
    """``search_vouchers`` 按年取数 ⇒ 那条闸不适用，但**要说清楚**。

    这不是「把上限放宽来让它生效」：按年查询的窗口最多 12 个月，本来就比
    60 个月更严。**工具描述**里必须写明这一点，免得 agent 以为闸没生效。

    （2026-11-18：这句话从 ``notes`` 挪到了工具描述 —— notes 只留随本次
    调用变的信息，这条闸的内部实现不该每次调用复读一遍。）
    """
    make_voucher("2026-10-08", dr=[("560207", "10.00", "甲")], cr=[("1002", "10.00", "甲")], posted=True)

    result = _call(detail.search_vouchers, ctx=ctx, book_id=book.id, year=2026)
    assert not isinstance(result, CallToolResult), result
    description = detail._DESC_SEARCH
    assert "默认查单年" in description, description
    # 跨年怎么查，也得写在描述里 —— 措辞随实现演进（现在是「默认」一次只查
    # 一个会计年度，跨年走 years=[...] / all_years=true），但**必须有交代**。
    assert "跨年" in description, description
    assert ("years=" in description) or ("all_years" in description), description
