"""MCP 明细类工具的测试（工具 4/5/6/7）。

**怎么测 MCP 工具。**
MCP 的工具是同步函数，靠 ``ctx``（``mcp.server.mcpserver.Context``）拿到
请求上下文，主体挂在请求 scope 的 ``state["mcp_principal"]`` 上。所以这里
构造一个**真的** ``Context``（带一个 starlette ``Request``），再直接调用
被装饰过的函数 —— 装饰器会照常开数据库会话、判账套权限、写读取审计。

**这些用例在钉什么。**
主要是三件事：

1. 「钱到底付出去没有」的四种状态分得开（已付 / 仅计提未付 / 有凭证但未记账 /
   本期无记录）—— 这是 MCP 面最容易答错的一件事（计划 §8.2 R9）；
2. 口径不漂：工具 7 的期末余额与 ``GET /api/books/{id}/ledger/balance``
   同一行数值一致（计划 §6.1 的核心）；
3. 只读与越权：默认**含**未记账凭证（当期还没结账，一次调用就该拿全；
   要只看已记账得显式传 ``include_unposted=false``），没有账套授权时是
   **结构化 403**，不是异常、不是 500。
"""
from __future__ import annotations

import json
from datetime import date

import pytest
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import BaseModel
from mcp.server.context import ServerRequestContext
from starlette.requests import Request

from app.mcp.auth import McpPrincipal
from app.mcp.asgi import PRINCIPAL_KEY
from app.mcp.tools import analysis, balance, ledger_detail, vouchers
from app.models import Subject
from tests.mcp_helpers import error_of, period_rows_of, rows_of


# --------------------------------------------------------------------- 夹具


def _make_ctx(principal: McpPrincipal) -> Context:
    """构造一个带主体的真 ``Context``。

    主体挂在 ``scope["state"]["mcp_principal"]`` 上 —— 与鉴权中间件
    （``app/mcp/asgi.py``）挂的位置**逐字一致**，因为工具取主体的路径就是
    ``request.scope["state"][PRINCIPAL_KEY]``。
    """
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/mcp",
        "headers": [],
        "state": {PRINCIPAL_KEY: principal},
    }
    request = Request(scope)
    request_context = ServerRequestContext(
        session=None,
        lifespan_context=None,
        protocol_version="2025-06-18",
        method="tools/call",
        request=request,
    )
    return Context(request_context=request_context)


def _call(fn, **kwargs):
    """直接调一个工具，把出参**摊成字典**再返回。"""
    from tests.mcp_helpers import _normalize_call_args
    ctx_val = kwargs.pop("ctx", None)
    call_args = _normalize_call_args(fn.__name__, fn, kwargs)
    if ctx_val is not None:
        call_args["ctx"] = ctx_val
    result = fn(**call_args)
    if isinstance(result, CallToolResult):
        return result
    if isinstance(result, BaseModel):
        return result.model_dump()
    return result


@pytest.fixture
def principal(admin_user) -> McpPrincipal:
    """一个已授权的管理员主体。"""
    return McpPrincipal(
        user_id=admin_user.id,
        username=admin_user.username,
        token_id=0,
        token_name="test",
    )


@pytest.fixture
def ctx(principal) -> Context:
    return _make_ctx(principal)


@pytest.fixture
def outsider_ctx(plain_user) -> Context:
    """一个**没有**任何账套授权的主体。

    ``plain_user`` 在库里没有 ``UserBook`` 行 —— 与管理员那个用户正好成对：
    只测「有权限时能查到」是不够的，必须测「没权限时查不到」。
    """
    return _make_ctx(McpPrincipal(
        user_id=plain_user.id, username=plain_user.username,
        token_id=0, token_name="test"))


# --------------------------------------------------------------------- 工具 4


def test_search_vouchers_normal(db, book, make_voucher, ctx):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    result = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                   include_entries=True)

    assert result["total"] == 1
    assert result["page"] == 1
    assert result["page_size"] == 20  # 明细类工具签名默认 20 条
    item = result["items"][0]
    assert item["voucher_date"] == "2026-10-08"
    assert item["period_code"] == "2026-10"
    assert item["status"] == "POSTED"
    assert item["total_debit"] == "12800.00"
    assert item["total_credit"] == "12800.00"
    codes = {e["subject_code"] for e in item["entries"]}
    assert codes == {"560207", "1002"}
    # 费用那条分录的对方是现金类 ⇒ counterparty_cash 为真
    rent = [e for e in item["entries"] if e["subject_code"] == "560207"][0]
    bank = [e for e in item["entries"] if e["subject_code"] == "1002"][0]
    assert rent["counterparty_cash"] is True
    assert bank["counterparty_cash"] is False


def test_search_vouchers_default_is_compact(db, book, make_voucher, ctx):
    """默认只返回凭证头和合计；需要分录时再显式打开。"""
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    result = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id)
    item = result["items"][0]
    assert item["voucher_id"] > 0
    assert item["entries"] == []
    assert item["total_debit"] == "12800.00"
    # 「默认只给凭证头」由**返回体本身**证明（entries 为空），怎么打开分录写在
    # 工具说明与入参 schema 里 —— 回包不再逐次复述那句参数说明。
    from app.mcp.tools.vouchers import _DESC_SEARCH
    assert "include_entries=true" in _DESC_SEARCH


def test_search_vouchers_keyword_does_not_match_subject_name(
        db, book, make_voucher, ctx):
    """**keyword 不搜科目名** —— 这条口径要钉死。

    ``query_vouchers`` 的 keyword 只搜凭证号 / 备注 / 分录摘要
    （``accounting/vouchers.py:1240-1250``）。凭证里出现了「房屋租赁费」
    这个科目名，但摘要与备注都没写它 ⇒ 按名字搜**搜不到**。
    找科目要用 ``find_subjects``，不能拿 keyword 当科目名过滤器用。
    """
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月房租")],
                 cr=[("1002", "12800.00", "付房租")], posted=True)

    by_name = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                                     keyword="房屋租赁费")
    assert by_name["total"] == 0

    by_summary = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                                        keyword="房租")
    assert by_summary["total"] == 1


def test_search_vouchers_pagination_total_and_clamp(db, book, make_voucher, ctx):
    for day in ("2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04"):
        make_voucher(day, dr=[("560206", "100.00", "电费")],
                     cr=[("1002", "100.00", "付电费")], posted=True)

    first = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id, page=1,
                                   page_size=2)
    assert first["total"] == 4          # total 是过滤后的总数，不是本页条数
    assert len(first["items"]) == 2

    second = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id, page=2,
                                    page_size=2)
    assert second["total"] == 4
    assert len(second["items"]) == 2
    numbers = {i["voucher_no"] for i in first["items"] + second["items"]}
    assert len(numbers) == 4

    # 页长超限被夹住（mcp_max_page_size=200）
    over = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id, page_size=9999)
    assert over["page_size"] == 200


def test_search_vouchers_includes_unposted_by_default(db, book, make_voucher, ctx):
    """统一口径下 search_vouchers 始终纳入已记账与未记账凭证，仅在 items[].status 保留锁定状态。"""
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=False)
    make_voucher("2026-10-09", dr=[("560207", "5000.00", "10月补充租金")],
                 cr=[("1002", "5000.00", "付租金")], posted=True)

    default = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id)
    assert default["total"] == 2
    assert {item["status"] for item in default["items"]} == {"POSTED", "UNPOSTED"}


def test_search_vouchers_notes_follow_the_effective_status(
        db, book, make_voucher, ctx):
    """统一口径下不再输出已记账/未记账口径提示，coverage 不再含 posting 字段。"""
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=False)

    out = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id)
    assert out["total"] == 1
    assert out["coverage"]["vouchers"] == 1
    assert "posting" not in out["coverage"]
    assert not any("未记账" in n or "已记账" in n for n in out["notes"]), out["notes"]


def test_search_vouchers_group_totals_say_they_include_unposted(
        db, book, make_voucher, ctx):
    """统一口径下分组汇总直接纳入全部凭证，不再追加含未记账提示。"""
    make_voucher("2026-10-08", dr=[("560206", "1000.00", "10月电费")],
                 cr=[("1002", "1000.00", "付电费")], posted=True)
    make_voucher("2026-10-09", dr=[("560206", "3260.00", "10月电费")],
                 cr=[("1002", "3260.00", "付电费")], posted=False)

    out = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                group_by="summary")
    assert out["total"] == 2
    assert out["group_totals"]["debit"] == "4260.00"
    assert not any("含未记账" in n for n in out["notes"]), out["notes"]


def test_search_vouchers_coverage_narrows_to_the_requested_dates(
        db, book, make_voucher, ctx):
    """传了 date_from/date_to，覆盖度也按日期收窄（期间只是兜底）。"""
    make_voucher("2026-03-05", dr=[("560207", "100.00", "3月租金")],
                 cr=[("1002", "100.00", "付租金")], posted=False)
    make_voucher("2026-04-05", dr=[("560207", "200.00", "4月租金")],
                 cr=[("1002", "200.00", "付租金")], posted=True)

    out = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                date_from="2026-04-01", date_to="2026-04-30")
    assert out["total"] == 1
    assert out["coverage"]["vouchers"] == 1, out["coverage"]
    assert out["coverage"]["completeness"] == "FULL", out["coverage"]
    assert not any("没有算进来" in n for n in out["notes"]), out["notes"]


def test_search_vouchers_cross_year_subject_id_is_a_readable_400(
        db, book, make_voucher, ctx):
    """用 2026 年的科目 id 查 2027 年 ⇒ **结构化 400**，不是空结果。

    科目表每个会计年度各有一份（迁移 0032），2026 与 2027 的同名科目是
    **两行、两个 id**。跨年 id 混用匹配不到任何分录 —— 而「空」是最坏的
    一种答法：agent 会把它读成「那一年没有这笔业务」，然后把这个结论
    告诉老板。

    计划 §5.3 要求这里回 400 并说明「两份科目表，请指定 year」——
    agent 知道是**自己传错了 id**，才能换个年度重取。
    """
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    make_voucher("2027-03-05", dr=[("560207", "900.00", "次年租金")],
                 cr=[("1002", "900.00", "付租金")], posted=True)

    subject_2026 = db.query(Subject).filter_by(
        book_id=book.id, year=2026, code="560207").one()
    subject_2027 = db.query(Subject).filter_by(
        book_id=book.id, year=2027, code="560207").one()
    # 两份科目表是两个 id —— 前提本身就是这条用例要守的东西
    assert subject_2026.id != subject_2027.id

    result = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id, year=2027,
                                     subject_ids=[subject_2026.id])
    assert result.is_error
    error = error_of(result)
    assert error["code"] == "bad_request", error
    message = error["message"]
    assert "2026" in message and "2027" in message, message
    assert "年度科目表" in message or "每一份" in message, message

    # 用对年度的 id ⇒ 能查到（同一张凭证不会因为 id 用错就串到别的科目上）
    right = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id, year=2027,
                                    subject_ids=[subject_2027.id])
    assert right["total"] == 1
    assert right["items"][0]["voucher_date"] == "2027-03-05"


def test_search_vouchers_multi_subject_merges(db, book, make_voucher, ctx):
    """多科目：分别查再合并，去重后总数正确。"""
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    make_voucher("2026-10-09", dr=[("560206", "300.00", "电费")],
                 cr=[("1002", "300.00", "付电费")], posted=True)

    subjects = {s.code: s for s in db.query(Subject).filter_by(
        book_id=book.id, year=2026).all()}

    single = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                                    subject_ids=[subjects["560207"].id])
    assert single["total"] == 1

    both = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                                   subject_ids=[subjects["560207"].id,
                                                subjects["560206"].id])
    assert both["total"] == 2
    assert len(both["items"]) == 2
    # 排序与单科目查询同一套键：日期倒序
    assert both["items"][0]["voucher_date"] == "2026-10-09"


def test_search_vouchers_red_letter_totals_are_column_sums(
        db, book, make_voucher, ctx):
    """合计按列求和，红字照减 —— 与账上（触发器、账套引擎）同一套口径。

    借方红字（-100）就摆在本栏，合计照减，所以这张冲销凭证的两栏都是 -100.00
    （分录金额本身也照原样保留符号，不改成正数）。
    以前这里把红字搬到对面去，报「借 100 / 贷 100」，跟账上的数对不上。
    """
    make_voucher("2026-10-08", dr=[("560207", "-100.00", "红字冲销")],
                 cr=[("1002", "-100.00", "红字冲销")], posted=True)

    item = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                 include_entries=True)["items"][0]
    assert item["total_debit"] == "-100.00"
    assert item["total_credit"] == "-100.00"
    amounts = {e["subject_code"]: e["amount"] for e in item["entries"]}
    assert amounts["560207"] == "-100.00"     # 符号照原样保留
    assert amounts["1002"] == "-100.00"


def test_search_vouchers_amount_filter_is_per_entry(db, book, make_voucher, ctx):
    """min_amount 筛的是**单条分录**的金额，不是整张凭证的合计。

    第二张凭证的合计（2×300）是 600，但没有任何一条分录到 500 ⇒ 不该被捞出来。
    """
    make_voucher("2026-10-01", dr=[("560207", "1000.00", "大额")],
                 cr=[("1002", "1000.00", "付")], posted=True)
    make_voucher("2026-10-02", dr=[("560206", "300.00", "小额一")],
                 cr=[("1001", "300.00", "付")], posted=True)
    make_voucher("2026-10-02", dr=[("560206", "300.00", "小额二")],
                 cr=[("1001", "300.00", "付")], posted=True)

    result = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id, min_amount="500")
    assert result["total"] == 1
    assert result["items"][0]["voucher_date"] == "2026-10-01"


def test_tool_callable_through_sdk(db, book, make_voucher, ctx):
    """端到端：工具能通过 MCP SDK 的正常调用路径跑通。

    这条走的是真路径 —— SDK 按 schema 校验入参、把 ``Context`` 注进来、
    再把返回值转成内容。直接调被装饰的函数只证明「函数体对」，证明不了
    「注册得对」（参数名对不上、注解解析不了，都会在这里才暴露）。
    """
    import asyncio

    from app.mcp.server import mcp_server, register_tools

    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    register_tools(mcp_server)
    result = asyncio.run(mcp_server.call_tool(
        "search_vouchers", {"book_id": book.id}, context=ctx))
    assert result.is_error is False
    payload = result.structured_content
    assert payload["total"] == 1
    assert payload["items"][0]["period_code"] == "2026-10"
    text_data = json.loads(result.content[0].text)
    assert text_data["total"] == 1
    assert text_data["rows"][0]["pc"] == "2026-10"


def test_amount_filter_accepts_number_through_sdk(db, book, make_voucher, ctx):
    """金额筛选**传数字也要能用** —— 客户端会把数字样字符串转成 JSON 数字。

    入参声明成字符串时，SDK 那一步就会把数字拒掉（``string_type``），
    于是「min_amount 写 \"500.00\"」这条路整个是死的：说明里让人写字符串，
    客户端把字符串变成了数字，服务端说那不是字符串。
    """
    import asyncio

    from app.mcp.server import mcp_server, register_tools

    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    register_tools(mcp_server)

    def _total(**filters):
        result = asyncio.run(mcp_server.call_tool(
            "search_vouchers", {"book_id": book.id, **filters}, context=ctx))
        assert result.is_error is False, result.content[0].text
        return result.structured_content["total"]

    # 门槛**夹住**这张 12800 的凭证：真筛了就是 0 条，筛子被忽略才会是 1。
    assert _total(min_amount=20000.0) == 0
    assert _total(max_amount=500.0) == 0
    # 门槛在凭证金额之外时要收得到 —— 否则「一律 0 条」也能让上面两条变绿。
    assert _total(min_amount=500.0) == 1
    assert _total(max_amount=20000.0) == 1


def test_search_vouchers_year_without_periods_is_empty(db, book, ctx):
    """问一个没有期间的年度 ⇒ 空结果 + 说明（不是 500，也不是串数据）。"""
    result = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id, year=2031)
    assert result["total"] == 0
    assert result["items"] == []
    assert any("2031" in n for n in result["notes"])


def test_search_vouchers_direction_filters_hit_entries(db, book, make_voucher, ctx):
    """**方向过滤落在命中分录上**：只留方向匹配的分录，凭证按它们命中。

    没有它的话，「这个科目的借方发生额是多少」只能自己从整张凭证里挑 ——
    而多腿凭证里挑错一条，金额就差一个数量级。
    """
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    debit = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                  direction="DEBIT", include_entries=True)
    assert debit["total"] == 1
    assert [e["direction"] for e in debit["items"][0]["entries"]] == ["DEBIT"]
    # 凭证合计仍按整张算
    assert debit["items"][0]["total_credit"] == "12800.00"
    assert debit["matched_entries"] == 1

    credit = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                    direction="CREDIT", include_entries=True)
    assert credit["total"] == 1
    assert [e["direction"] for e in credit["items"][0]["entries"]] == ["CREDIT"]


def test_search_vouchers_direction_combines_with_subject_filter(db, book,
                                                                 make_voucher, ctx):
    """方向与科目过滤**组合**：要的是「这个科目的贷方」，不是「这个科目或
    别的科目的贷方」。"""
    from app.models import Subject

    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    rent = db.query(Subject).filter_by(
        book_id=book.id, year=2026, code="560207").one()

    # 租金那条是借方 ⇒ 要贷方的租金 ⇒ 0 张
    assert _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                  subject_ids=[rent.id], direction="CREDIT")["total"] == 0
    # 要借方的租金 ⇒ 1 张
    out = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                subject_ids=[rent.id], direction="DEBIT")
    assert out["total"] == 1


def test_search_vouchers_subject_keyword_hit_is_readable(db, book, make_voucher,
                                                         ctx):
    """按科目查不到时要说清**命中了哪几个科目**、以及下一步怎么找。

    命中科目却 0 凭证，长得跟「今年没有这笔业务」一模一样 —— 没有指路的 0
    会被直接读成「没有业务」。
    """
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    out = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                subject_keyword="租赁")
    notes = " ".join(out["notes"])
    assert "560207" in notes, notes          # 命中的科目要说出来
    assert out["total"] == 1

    empty = _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id,
                   subject_keyword="折旧")
    notes = " ".join(empty["notes"])
    assert empty["total"] == 0
    assert "560210" in notes, notes           # 命中的科目还是要说出来
    assert "keyword" in notes, notes          # 指路：改用 keyword 搜凭证文字


# --------------------------------------------------------------------- 月度明细


def test_monthly_detail_gives_subject_totals_over_all_pages(db, book,
                                                            make_voucher, ctx):
    """**逐科目合计覆盖全部命中分录，不受分页影响** —— 明细表自带合计行，
    调用方不用翻页自己加总。"""
    for day in ("2026-10-01", "2026-10-02", "2026-10-03"):
        make_voucher(day, dr=[("560207", "100.00", f"{day}租金")],
                     cr=[("1002", "100.00", "付租金")], posted=True)

    out = _call(ledger_detail.query_ledger_detail, ctx=ctx, book_id=book.id,
                period_code="2026-10", code_prefix="5602", page_size=1)
    assert out["total"] == 3
    assert len(rows_of(out)) == 1              # 本页只有一条
    totals = {row["subject_code"]: row for row in out["subject_totals"]}
    assert totals["560207"]["entries"] == 3
    assert totals["560207"]["debit"] == "300.00"
    assert totals["560207"]["credit"] == "0.00"


# --------------------------------------------------------------------- 科目余额表


def test_ledger_balance_matches_api_balance(db, book, make_voucher, ctx):
    """MCP 的期末余额必须与界面接口**同行同值**。

    这是计划 §6.1 里最关键的一条：两边都委托
    ``ledger/queries.balance_sheet_of_accounts``，所以数值必然一致 ——
    这条用例把「同源」钉住，将来谁在 MCP 侧自己算一遍就会红。

    **两端显式传同一个 ``include_unposted``**：MCP 默认含未记账，界面接口
    默认只看已记账 —— 不钉住口径的话，两边数字本来就可能不同，这条断言
    也就成了一句恒真的废话。
    """
    from app.ledger import queries
    from app.models import Period

    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    period = db.query(Period).filter_by(book_id=book.id, year=2026, month=10).one()
    subjects = queries.subjects_for_periods(db, book.id, [period])
    api_rows, api_check = queries.balance_sheet_of_accounts(
        db, book.id, subjects, period, True, from_period=None)
    api_by_code = {r["code"]: r for r in api_rows}

    result = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                                   period_code="2026-10")
    mcp_by_code = {r["code"]: r for r in rows_of(result)}

    assert mcp_by_code["560207"]["closing"] == f"{api_by_code['560207']['closing']:.2f}"
    assert mcp_by_code["560207"]["period_debit"] == \
        f"{api_by_code['560207']['period_debit']:.2f}"
    assert mcp_by_code["1002"]["closing"] == f"{api_by_code['1002']['closing']:.2f}"
    assert result["check"]["period_balanced"] == api_check["period_balanced"]
    assert result["check"]["total_debit"] == f"{api_check['total_debit']:.2f}"


def test_ledger_balance_side_uses_sign_not_natural_direction(db, book, make_voucher,
                                                             ctx):
    """side 按**符号**判定，不是按科目自然方向反推。

    2001 短期借款的自然方向是**贷**，但这里给它记了一笔借方发生额（还钱），
    于是期末是借方余额 —— side 必须显示「借」，而 direction 仍然是科目的
    自然方向「CREDIT」。早期版本按自然方向判，会把这种行显示成「贷」，
    与试算平衡自相矛盾（引擎 ``display_side`` 的注释记的就是这个缺陷）。
    """
    make_voucher("2026-10-08", dr=[("2001", "1000.00", "归还借款")],
                 cr=[("1002", "1000.00", "还钱")], posted=True)

    result = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                                   period_code="2026-10")
    row = [r for r in rows_of(result) if r["code"] == "2001"]
    assert row, "科目表里应当有 2001 短期借款"
    assert row[0]["side"] == "借"          # 按符号
    assert row[0]["direction"] == "CREDIT"  # 科目的自然方向
    assert row[0]["closing"] == "1000.00"


def test_ledger_balance_subject_scope(db, book, make_voucher, ctx):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    # include_zero=True：这条比的是**档位**（列不列父科目行），不能让
    # 默认的「只给非零行」先把行数削平。
    every = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                                   period_code="2026-10", include_zero=True)
    leaf = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                                  period_code="2026-10", subject_scope="leaf",
                                  include_zero=True)
    top = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                                 period_code="2026-10", subject_scope="top",
                                 include_zero=True)

    assert len(rows_of(leaf)) <= len(rows_of(every))
    assert len(rows_of(top)) <= len(rows_of(every))
    # 一级科目比全部科目少（科目表是多层的）
    assert len(rows_of(top)) < len(rows_of(every))
    # 试算合计不随档位变化
    assert leaf["check"] == every["check"]


def test_ledger_balance_range(db, book, make_voucher, ctx):
    from app.models import Period

    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    period = db.query(Period).filter_by(book_id=book.id, year=2026, month=10).one()

    result = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                                   period_code="2026-10",
                                   from_period_code="2026-09")
    rent = [r for r in rows_of(result) if r["code"] == "560207"][0]
    assert rent["period_debit"] == "12800.00"


def test_ledger_balance_filters_and_paginates(db, book, make_voucher, ctx):
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)
    subject = db.query(Subject).filter_by(
        book_id=book.id, year=2026, code="560207").one()

    filtered = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                     period_code="2026-10", subject_ids=[subject.id])
    assert filtered["total"] == 1
    assert [row["code"] for row in rows_of(filtered)] == ["560207"]

    keyword = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                    period_code="2026-10", keyword="租赁")
    assert keyword["total"] == 1
    assert rows_of(keyword)[0]["code"] == "560207"

    paged = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                  period_code="2026-10", page=1, page_size=1)
    assert paged["total"] > 1
    assert len(rows_of(paged)) == 1


def test_跨年科目级次不一致时回400而不是栈(db, book, ctx):
    """同一个编码在两个年度一个末级一个上级 ⇒ **400 + 可读错误**。

    计划 §5.3 的一格：跨年科目末级性不一致（``merge_by_code`` 抛
    ``ValueError``）⇒ 400 + 转成可读错误，不透出栈。

    **为什么这种数据不能「凑合算出来」。** 跨年归并是把两年的数相加，可
    上级那年的数**含它的下级**、下级又单独计一次 —— 相加既不是这个编码的
    总额，也不是它的发生额，试算平衡还会**重复计数**。引擎选择报错是对的：
    报一个说不清的数，比报一个错数更糟。

    这里守的是**报错这件事怎么出去**：必须是 agent 能读懂的 400（它知道该
    按年度分别查），而不是 500 加一段栈。
    """
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()

    # 2027 年给 560207 挂一个下级 ⇒ 2027 的 560207 不再是末级，
    # 而 2026 的 560207 仍是末级 ⇒ 同一编码跨年级次不一致。
    #
    # **顺序不能反。** 库层护栏 ``fn_subject_leaf_parent_guard`` 要求挂下级
    # 之前父科目**已经不是**末级（``is_leaf`` 由服务端按子级关系维护）——
    # 这正是写路径「加子科目」的两步：先把父级改成非末级，再插子行。
    parent_2027 = db.query(Subject).filter_by(
        book_id=book.id, year=2027, code="560207").one()
    parent_2027.is_leaf = False
    db.commit()
    db.add(Subject(book_id=book.id, year=2027, code="56020701", name="租金押金",
                    category="PROFIT", direction="DEBIT", level=4, is_leaf=True,
                    active=True, parent_id=parent_2027.id))
    db.commit()
    db.refresh(parent_2027)
    assert parent_2027.is_leaf is False, "挂了下级之后父科目不该还是末级"

    result = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                                    period_code="2027-02",
                                    from_period_code="2026-12")
    assert result.is_error is True
    error = error_of(result)
    assert error["code"] == "bad_request", error
    assert "级次不一致" in error["message"], error
    # 不透出栈
    assert "Traceback" not in error["message"]
    assert ".py" not in error["message"], error


# --------------------------------------------------------------------- 权限


def test_tool_denies_book_without_grant(db, book, make_voucher, outsider_ctx):
    """没有该账套授权 ⇒ **结构化错误 forbidden**，不是异常、不是 500。"""
    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    result = _call(vouchers.search_vouchers, ctx=outsider_ctx, book_id=book.id)
    assert result.is_error is True
    error = error_of(result)
    assert error["code"] == "forbidden"
    assert "没有该账套的访问权限" in error["message"]


def test_every_tool_denies_book_without_grant(db, book, outsider_ctx):
    for call in (
        lambda: _call(vouchers.search_vouchers, ctx=outsider_ctx, book_id=book.id),
        lambda: _call(balance.ledger_balance, ctx=outsider_ctx, book_id=book.id),
    ):
        result = call()
        assert result.is_error is True
        assert error_of(result)["code"] == "forbidden"


def test_tool_reports_bad_period_as_readable_error(db, book, ctx):
    """期间不存在 ⇒ 400 + 可读文案（不是 500）。"""
    result = _call(balance.ledger_balance, ctx=ctx, book_id=book.id,
                                  period_code="2030-01")
    assert result.is_error is True
    assert error_of(result)["code"] == "bad_request"


@pytest.mark.parametrize(("fn", "extra"), [
    pytest.param(balance.ledger_balance, {}, id="ledger_balance"),
    pytest.param(ledger_detail.query_ledger_detail,
                 {"subject_code": "1001"}, id="query_ledger_detail"),
    pytest.param(analysis.render_report,
                 {"template_code": "INCOME_SHEET"}, id="render_report"),
])
def test_tool_rejects_out_of_range_period_id(db, book, ctx, fn, extra):
    result = _call(fn, ctx=ctx, book_id=book.id, period_id=2147483648, **extra)
    assert result.is_error is True
    assert error_of(result)["code"] == "bad_request"


def test_tool_accepts_valid_period_id(db, book, ctx):
    from app.models import Period

    period = db.query(Period).filter_by(
        book_id=book.id, year=2026, month=1).one()
    result = _call(balance.ledger_balance, ctx=ctx,
                   book_id=book.id, period_id=period.id)
    assert not isinstance(result, CallToolResult)


@pytest.mark.parametrize(("fn", "extra"), [
    pytest.param(balance.ledger_balance,
                 {"subject_ids": [2147483648]}, id="余额科目列表"),
    pytest.param(ledger_detail.query_ledger_detail,
                 {"subject_id": 2147483648}, id="明细科目编号"),
    pytest.param(ledger_detail.query_ledger_detail,
                 {"subject_ids": [2147483648]}, id="明细科目列表"),
    pytest.param(vouchers.search_vouchers,
                 {"subject_ids": [2147483648]}, id="检索科目列表"),
    pytest.param(vouchers.search_vouchers,
                 {"voucher_ids": [2147483648]}, id="检索凭证列表"),
])
def test_tool_rejects_out_of_range_subject_or_voucher_id(
        db, book, ctx, fn, extra):
    result = _call(fn, ctx=ctx, book_id=book.id, **extra)
    assert result.is_error is True
    assert error_of(result)["code"] == "bad_request"


def test_tool_accepts_valid_subject_and_voucher_ids(
        db, book, subjects, make_voucher, ctx):
    voucher = make_voucher(
        "2026-10-08", dr=[("560207", "10.00", "测试")],
        cr=[("1002", "10.00", "测试")], posted=True)
    by_subject = _call(
        balance.ledger_balance, ctx=ctx, book_id=book.id,
        subject_ids=[subjects["1002"].id])
    by_voucher = _call(
        vouchers.search_vouchers, ctx=ctx, book_id=book.id,
        voucher_ids=[voucher.id])
    assert not isinstance(by_subject, CallToolResult)
    assert not isinstance(by_voucher, CallToolResult)


def test_tool_hides_unknown_book_behind_forbidden(db, ctx):
    """账套不存在 ⇒ 也是 403，不是 404。

    鉴权**先于**存在性检查（与 ``core/deps.get_my_book`` 同一顺序）：一个
    拿不到授权的主体不该靠「404 还是 403」探测出哪些账套存在。
    """
    result = _call(vouchers.search_vouchers, ctx=ctx, book_id=999999)
    assert result.is_error is True
    assert error_of(result)["code"] == "forbidden"


# --------------------------------------------------------------------- 只读


def test_detail_tools_do_not_write_business_tables(db, book, make_voucher, ctx):
    """MCP 读调用**不得**写业务表。

    读调用本身会写一条 ``mcp.read`` 审计（那是可观测性，不是业务数据），
    但凭证、分录、科目、期间四张表的行数必须纹丝不动。
    """
    from app.models import Entry, Period, Subject, Voucher

    make_voucher("2026-10-08", dr=[("560207", "12800.00", "10月租金")],
                 cr=[("1002", "12800.00", "付租金")], posted=True)

    def counts():
        return (db.query(Voucher).count(), db.query(Entry).count(),
                db.query(Subject).count(), db.query(Period).count())

    before = counts()
    _call(vouchers.search_vouchers, ctx=ctx, book_id=book.id)
    _call(balance.ledger_balance, ctx=ctx, book_id=book.id, period_code="2026-10")
    db.expire_all()
    assert counts() == before


def test_tools_are_registered():
    """两个查询工具都要能被 MCP 服务列出来。"""
    import asyncio

    from app.mcp.server import mcp_server, register_tools

    register_tools(mcp_server)
    names = [t.name for t in asyncio.run(mcp_server.list_tools())]
    for expected in ("search_vouchers", "ledger_balance", "get_fund_line"):
        assert expected in names
