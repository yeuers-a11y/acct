"""2026-12-04 审查发现的 MCP 返回体与下钻契约优化。"""
from __future__ import annotations

import inspect
import json

import pytest
from pydantic import BaseModel

from app.core.config import settings
from app.ledger.engine import LedgerEngine
from app.mcp import artifacts
from app.mcp.schemas import McpResult
from tests.mcp_helpers import call_tool, make_ctx, make_principal, tool_fn, period_rows_of, rows_of


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def test_group_scope_match_only只汇总命中分录(db, book, make_voucher, principal):
    make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )

    voucher_scope = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        subject_keyword="房屋租赁费", group_by="summary")
    assert voucher_scope["group_scope"] == "voucher"
    assert {g["key"] for g in voucher_scope["groups"]} == {"房租", "银行付款"}
    assert voucher_scope["group_totals"]["debit"] == "1000.00"
    assert voucher_scope["group_totals"]["credit"] == "1000.00"

    matched_scope = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        subject_keyword="房屋租赁费", group_by="summary",
        group_scope="match_only")
    assert matched_scope["group_scope"] == "match_only"
    assert [g["key"] for g in matched_scope["groups"]] == ["房租"]
    assert matched_scope["group_totals"] == {
        "vouchers": 1, "entries": 1,
        "debit": "1000.00", "credit": "0.00", "net": "1000.00",
    }


def test_match_only带出对侧科目汇总和完整性(db, book, make_voucher, principal):
    make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )

    out = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        subject_keyword="房屋租赁费", include_entries=True,
        entries_filter="match_only", include_counterparty=True)
    item = out["items"][0]
    assert item["entry_count"] == 2
    assert item["entries_returned"] == 1
    assert item["entries_complete"] is False
    assert item["counterparty_totals"] == [{
        "subject_id": item["counterparty_totals"][0]["subject_id"],
        "subject_code": "1002",
        "subject_path": "银行存款",
        "direction": "CREDIT",
        "amount": "1000.00",
        "entries": 1,
        "is_cash": True,
    }]
    assert item["total_debit"] == "1000.00"
    assert item["total_credit"] == "1000.00"


def test_global_search收敛动作原样重放条件且真的等价(db, book, make_voucher, principal):
    """收敛动作必须是 global_search 自己：翻译成 search_vouchers 会丢语义。

    守的是「按动作照做，命中集合与本次完全一致」—— 只断言参数里有某个字段
    是不够的。
    """
    hit = make_voucher(
        "2026-03-15",
        dr=[("560207", "12800.00", "房租")],
        cr=[("1002", "12800.00", "银行付款")],
        posted=True,
    )
    make_voucher(
        "2026-04-15",
        dr=[("560207", "900.00", "房租")],
        cr=[("1002", "900.00", "银行付款")],
        posted=True,
    )

    out = call_tool("global_search", principal, query="12800")
    assert out["voucher_total"] == 1
    scoped = [a for a in out["actions"] if a["tool"] == "global_search"]
    assert scoped, out["actions"]
    assert scoped[0]["arguments"]["book_id"] == book.id
    assert scoped[0]["arguments"]["year"] == 2026
    assert scoped[0]["arguments"]["query"] == "12800"

    replay = call_tool("global_search", principal, **scoped[0]["arguments"])
    assert replay["voucher_total"] == out["voucher_total"] == 1
    assert [v["voucher_id"] for v in replay["vouchers"]] == [hit.id]

    preview = [
        a for a in out["actions"]
        if a["arguments"].get("voucher_ids") == [hit.id]
    ]
    assert preview
    detail = call_tool("search_vouchers", principal, **preview[0]["arguments"])
    assert [i["voucher_id"] for i in detail["items"]] == [hit.id]
    assert detail["items"][0]["entries_complete"] is True

    for action in out["actions"]:
        parameters = inspect.signature(tool_fn(action["tool"])).parameters
        assert not (set(action["arguments"]) - set(parameters)), action


def test_global_search历史年度科目动作显式带期间(db, book, make_voucher, principal):
    make_voucher(
        "2026-03-15",
        dr=[("1002", "500.00", "收款")],
        cr=[("5001", "500.00", "收入")],
        posted=True,
    )
    out = call_tool(
        "global_search", principal, query="银行存款", scopes=["subjects"])
    balance = [a for a in out["actions"] if a["tool"] == "ledger_balance"]
    assert balance
    subject = out["subjects"][0]
    assert balance[0]["arguments"]["book_id"] == subject["book_id"]
    assert balance[0]["arguments"]["subject_ids"] == [subject["subject_id"]]
    # 该年度最后一期（账套把 2026 全年期间都建出来了），余额仍按 3 月那笔算。
    assert balance[0]["arguments"]["period_code"] == "2026-12"

    rows = call_tool("ledger_balance", principal, **balance[0]["arguments"])
    by_id = {r["subject_id"]: r for r in rows_of(rows)}
    assert by_id[subject["subject_id"]]["closing"] == "500.00"


def test_find_subjects余额只算本页科目(db, book, monkeypatch, principal):
    calls = []
    original = LedgerEngine.compute

    def spy(self, subject_ids=None, up_to_ord=None, **kwargs):
        calls.append(list(subject_ids or []))
        return original(self, subject_ids, up_to_ord, **kwargs)

    monkeypatch.setattr(LedgerEngine, "compute", spy)
    out = call_tool(
        "find_subjects", principal, book_id=book.id,
        category="ASSET", page_size=1, include_balance=True)
    assert out["items"]
    assert calls == [[out["items"][0]["id"]]]


class _Child(BaseModel):
    n: int
    text: str


class _Parent(BaseModel):
    n: int
    children: list[_Child]


class _Nested(McpResult):
    items: list[_Parent] = []


def test_artifact预算覆盖嵌套列表并且真的落在阈值内(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 1800)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 20)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")
    result = _Nested(
        caliber="test",
        items=[_Parent(n=1, children=[
            _Child(n=i, text="分录" * 20) for i in range(400)
        ])],
    )

    out = artifacts.maybe_spill(result, ctx=make_ctx())

    assert out.artifact is not None
    assert len(out.items) == 1
    assert len(out.items[0].children) < 400
    assert any("children" in cut.field for cut in out.artifact.truncated)
    assert len(out.model_dump_json().encode("utf-8")) <= 1800

    saved = json.loads(
        artifacts.resolve(out.artifact.url.rsplit("/", 1)[-1]).read_text("utf-8"))
    assert len(saved["items"][0]["children"]) == 400


def test_简单维度聚合与方向过滤不受合并上限约束(db, book, make_voucher,
                                    principal, monkeypatch):
    """SQL 下推后，这两条路都不能再把整批凭证拉回内存。

    上限夹到 1 张：只要还在内存里合并，3 张命中就必然报错。
    """
    monkeypatch.setattr(settings, "mcp_max_merge_vouchers", 1)
    for day, amount in (("2026-03-01", "100.00"), ("2026-03-02", "200.00"),
                        ("2026-03-03", "300.00")):
        make_voucher(
            day,
            dr=[("560207", amount, "房租")],
            cr=[("1002", amount, "银行付款")],
            posted=True,
        )

    grouped = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        group_by="period")
    assert [g["key"] for g in grouped["groups"]] == ["2026-03"]
    assert grouped["group_totals"] == {
        "vouchers": 3, "entries": 6,
        "debit": "600.00", "credit": "600.00", "net": "0.00",
    }

    by_direction = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        direction="DEBIT", group_by="direction", group_scope="match_only")
    assert [g["key"] for g in by_direction["groups"]] == ["DEBIT"]
    assert by_direction["group_totals"]["debit"] == "600.00"
    assert by_direction["matched_entries"] == 3
    assert by_direction["total"] == 3


def test_红字与跨年分组口径不变(db, book, make_voucher, principal):
    """红字照减；跨年按期间分组只用命中的那两年。"""
    from app.accounting.periods import ensure_periods
    from app.accounting.years import copy_chart

    make_voucher(
        "2026-05-10",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )
    make_voucher(
        "2026-05-20",
        dr=[("560207", "-300.00", "冲销房租")],
        cr=[("1002", "-300.00", "退款")],
        posted=True,
    )
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    make_voucher(
        "2027-01-10",
        dr=[("560207", "500.00", "房租")],
        cr=[("1002", "500.00", "银行付款")],
        posted=True,
    )

    out = call_tool(
        "search_vouchers", principal, book_id=book.id, years=[2026, 2027],
        subject_keyword="房屋租赁费", group_by="period",
        group_scope="match_only")
    assert [g["key"] for g in out["groups"]] == ["2026-05", "2027-01"]
    by_period = {g["key"]: g for g in out["groups"]}
    assert by_period["2026-05"]["debit"] == "700.00"
    assert by_period["2026-05"]["credit"] == "0.00"
    assert by_period["2027-01"]["debit"] == "500.00"
    assert out["group_totals"]["net"] == "1200.00"


def test_voucher_ids仍受其它筛选约束(db, book, make_voucher, principal):
    """按 id 反查不是「无条件取回」：年度、状态、金额、科目照旧生效。"""
    in_scope = make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )
    draft = make_voucher(
        "2026-03-16",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=False,
    )
    ids = [in_scope.id, draft.id]

    only_posted = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        voucher_ids=ids, include_unposted=False)
    assert [i["voucher_id"] for i in only_posted["items"]] == [in_scope.id]

    too_small = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        voucher_ids=ids, min_amount="5000.00")
    assert too_small["total"] == 0

    other_year = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2025,
        voucher_ids=ids)
    assert other_year["total"] == 0


def test_artifact截断后分录完整性字段同步(tmp_path, monkeypatch, db, book,
                                make_voucher, principal):
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 2500)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 2)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")
    monkeypatch.setattr(settings, "mcp_response_format", "json")
    # **用真实的数据量触发截断，不靠口径说明把返回体撑大。**
    #
    # 原来只造 1 张凭证（3 条分录），2500 字节的阈值要靠 notes 里那几句口径
    # 说明才够得着 —— 那等于把「note 有多啰嗦」变成了这条用例的前置条件。
    # notes 该瘦身就瘦身（默认口径下不再重复「含未记账」），这条用例测的是
    # 「截断后 entries_returned / entries_complete 同步」，与 notes 无关，
    # 所以改成造够多的凭证，让 items 本身就超过阈值。
    for day in range(1, 9):
        make_voucher(
            f"2026-03-{day:02d}",
            dr=[("560207", "1000.00", f"房租{day}"), ("560206", "50.00", f"水电{day}")],
            cr=[("1002", "1050.00", f"银行付款{day}")],
            posted=True,
        )

    out = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        include_entries=True)
    assert out["artifact"] is not None
    # **截断后仍要留下 preview_rows 行，而不是砍到 0。**
    # 预算是 2500 字节、preview_rows=2：8 张凭证 × 3 条分录时，按「行数最多
    # 的那组减半」收敛会把 items 一路砍到 0 —— 那等于「有数据但一条都不给」，
    # agent 只能去开链接。收敛应该**先砍嵌套的 entries、items 至少留够
    # preview_rows 行**（见 artifacts.maybe_spill 的收敛顺序）。
    assert len(out["items"]) >= 2, (
        f"截断后 items 被砍到 {len(out['items'])} 条：预览应当至少保留 "
        f"preview_rows 行，否则 agent 手上没有任何可读的行")
    for item in out["items"]:
        assert item["entries_returned"] == len(item["entries"])
        assert item["entries_complete"] is (
            item["entries_returned"] == item["entry_count"])
    assert out["paging"]["truncated"] is True


# ---------------------------------------------------------------------
# 截断报告只说真实可见的东西
# ---------------------------------------------------------------------


def test_截断报告不描述已被砍掉的行(tmp_path, monkeypatch, db, book,
                             make_voucher, principal):
    """``artifact.truncated`` 不能为「已经不在返回体里的行」报嵌套截断。

    收敛顺序是先砍嵌套（``items[i].entries``）再砍顶层（``items``）。顶层
    从 8 砍到 2 之后，``items[2].entries`` 这些行**已经不存在**了 —— 再报
    「items[2].entries 共 3 条、没有内联」是在描述调用方看不到的东西，
    而且会让 agent 以为还有 6 行数据没拿到。
    """
    monkeypatch.setattr(settings, "mcp_artifact_dir", str(tmp_path))
    monkeypatch.setattr(settings, "mcp_artifact_threshold_bytes", 2500)
    monkeypatch.setattr(settings, "mcp_artifact_preview_rows", 2)
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.example.test")
    monkeypatch.setattr(settings, "mcp_response_format", "json")
    for day in range(1, 9):
        make_voucher(
            f"2026-03-{day:02d}",
            dr=[("560207", "1000.00", f"房租{day}"), ("560206", "50.00", f"水电{day}")],
            cr=[("1002", "1050.00", f"银行付款{day}")],
            posted=True,
        )

    out = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        include_entries=True)
    assert out["artifact"] is not None
    inlined = len(out["items"])
    assert inlined >= 1
    nested = [c["field"] for c in out["artifact"]["truncated"] if "[" in c["field"]]
    for field in nested:
        index = int(field.split("[", 1)[1].split("]", 1)[0])
        assert index < inlined, (
            f"{field} 报的嵌套截断，但 items 只有 {inlined} 行 —— "
            "第 {index} 行已经不在返回体里了")


# ---------------------------------------------------------------------
# 口径说明只在「本次结果真的需要」时才说
# ---------------------------------------------------------------------


def test_默认口径不重复参数文档(db, book, make_voucher, principal):
    """默认口径（含未记账）下不重复「怎么改成只看已记账」。

    那句是**参数文档**，入参 schema 与工具描述里都写着；每次调用原样重复
    一遍只会稀释真正需要注意的口径提醒。「这次含了未记账」这件事本身由
    ``coverage_note`` 在真有未记账凭证时说（带张数），没有时说了就是假话。
    """
    make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )
    out = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026, keyword="房租")
    assert not any("include_unposted=false" in n for n in out["notes"]), out["notes"]

    balance = call_tool(
        "ledger_balance", principal, book_id=book.id, period_code="2026-03")
    assert not any("include_unposted=false" in n for n in balance["notes"]), (
        balance["notes"])

    # **非默认口径必须说**：这时 agent 手里的数缺一边，一句不提就会把
    # 「还没记账」读成「没有这笔业务」。
    only_posted = call_tool(
        "ledger_balance", principal, book_id=book.id, period_code="2026-03",
        include_unposted=False)
    assert any("只读已记账" in n for n in only_posted["notes"]), only_posted["notes"]


def test_matched_entries只在与total不等时才解释(db, book, make_voucher, principal):
    """两个数相等时不说「两者不是一回事」—— 那讲的是本次没发生的事。"""
    make_voucher(
        "2026-03-15",
        dr=[("560207", "1000.00", "三月房租")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )
    single = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        keyword="房租")
    assert single["matched_entries"] == single["total"]
    assert not any("matched_entries" in n for n in single["notes"]), single["notes"]

    # 一张凭证两条分录命中 ⇒ 两个数不等，这句必须出现（否则 agent 会把
    # 分录条数当凭证张数报出去）。
    make_voucher(
        "2026-03-16",
        dr=[("560207", "800.00", "四月房租"), ("560206", "200.00", "房租水电")],
        cr=[("1002", "1000.00", "银行付款")],
        posted=True,
    )
    multi = call_tool(
        "search_vouchers", principal, book_id=book.id, year=2026,
        keyword="房租")
    assert multi["matched_entries"] > multi["total"], (
        multi["matched_entries"], multi["total"])
    assert any("matched_entries" in n for n in multi["notes"]), multi["notes"]


# ---------------------------------------------------------------------
# 会话上下文体积
# ---------------------------------------------------------------------


def test_工具描述尾巴压到一行且判据齐全():
    """23 份尾巴是每次会话的固定开销，但不能为了省字节删掉任何一条判据。"""
    from app.mcp.tools.base import AGENT_ANSWER_GUIDE

    assert "\n" not in AGENT_ANSWER_GUIDE, "尾巴压成一行：每多一行就多 23 份换行"
    for keyword in ("只答所问", "不画表", "严禁主动附带", "未记账",
                    "照抄", "artifact"):
        assert keyword in AGENT_ANSWER_GUIDE, f"尾巴丢了判据：{keyword}"
    # 再压一轮：244 → 182 字符（666 → 500 字节），23 份合计每次会话少 ~3.8 KB。
    # 判据一条没丢（上面逐个断言），只删例子与重复的修饰词。
    assert len(AGENT_ANSWER_GUIDE) <= 190, len(AGENT_ANSWER_GUIDE)


def test_INSTRUCTIONS不带装饰性加粗():
    """`**` 是给人看的排版，对模型只是 token（实测 296 处）。

    去掉它们不改变任何一句判据的字面内容 —— 所以这里只钉「一个都不许
    回来」，判据本身由 ``test_mcp_caliber`` 那几条按关键词钉住。
    """
    from app.mcp.server import INSTRUCTIONS

    assert "**" not in INSTRUCTIONS
