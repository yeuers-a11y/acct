"""共享卡对账的 MCP 工具：卡清单、银行资金线、账面资金线、候选匹配、两侧差异。

**这一组工具解决的是什么问题**

一张卡被**多个账套**共用时，银行只有**一份**对账单，而各家账上各记了一部分。
对账的难点不是「两笔金额对不对得上」，而是：

* **两边各是什么** —— 银行侧是一条按银行时间接续的线（多份文件重叠的同一笔
  交易要合并成一笔），账面侧是好几本账各自的线（每一笔之后该科目在本账的
  余额）；
* **差在哪** —— 银行有账上没有、账上有银行没有、归属到哪本账、金额是否相等；
* **不能乱减** —— 两侧的区间与口径都不同，账面侧还是「各账套登记科目」的
  合计，不等于这张卡的应有余额。

**口径只有一份**：这几段读的是**插件**算出来的那两条线（共享卡对账插件的
工作台模型），不是宿主另算一遍。宿主这边只做三件事 —— 代用户调插件的只读
路由、把插件的字段翻成 agent 看得懂的话、把「这两边不能直接相减」这件事
写进 ``notes[]``。

**为什么是代用户调用而不是宿主直读插件表**：插件的表在同一个库里，宿主技术上
读得到，但那样就成了**第二份口径**（插件算一遍、宿主再算一遍），两边迟早漂。
代调插件路由则只有一份算式，且插件自己的权限判断（账套授权、卡的归属）
一条不少地生效 —— 调用者始终是**那个用户**。

**只读**：这几个工具只查不改。AI 看完可以给出结论，但**不落库** —— 核对结果
由人在页面上确认（插件那边本来也只对账、不制证）。
"""
from typing import Annotated, Optional

from mcp.server.mcpserver import Context
from pydantic import Field

from app.mcp.errors import McpBadRequest, McpForbiddenError, McpInternalError, McpNotFoundError
from app.mcp.schemas import (
    SharedCardCandidatesResult,
    SharedCardFundLineResult,
    SharedCardLedgerLineResult,
    SharedCardListResult,
    SharedCardReconcileResult,
)
from app.mcp.tools.base import (
    BookId, Page, PageSize, add_readonly_tool, current_tool_context, envelope, mcp_tool,
)
from app.plugins.call import call_plugin_route
from app.plugins.errors import PluginError

#: 共享卡对账插件的 id。
#:
#: **为什么宿主知道这个 id**：这一组工具是**为这个插件**写的（它服务的是这个
#: 产品的一个具体功能），不是一个通用插件桥。插件没装、没启用或没给这个用户
#: 授权时，工具会明确说「共享卡对账插件不可用」，而不是回一个空列表 ——
#: 空的列表会被 agent 读成「没有共享卡」。
SHARED_CARD_PLUGIN = "com.cwq.sharedcard"


# --------------------------------------------------------------------------- 参数契约

CardId = Annotated[int, Field(description="共享卡 id，从 list_shared_cards 获取")]
Month = Annotated[Optional[str], Field(
    description="会计月份 YYYY-MM，如 2026-08；不传表示全部已导入的期间")]


def _plugin_error(exc: PluginError) -> Exception:
    """插件的错误翻成 MCP 的错误 —— **保留它自己的话**。

    插件抛的 ``HTTPException`` 里那句话是写给用户看的业务提示（「这张卡没有
    2026-08 的银行流水」），换掉它就等于把「为什么不行」这条信息丢了。
    """
    message = exc.message or "共享卡对账插件调用失败"
    if exc.status == 404:
        return McpNotFoundError(message)
    if exc.status == 403:
        return McpForbiddenError(message)
    if exc.status in (400, 409, 422):
        return McpBadRequest(message)
    return McpInternalError(message)


def _call(route: str, params: Optional[dict] = None):
    """以**当前 MCP 主体**的身份调插件的只读路由。"""
    tc = current_tool_context()
    try:
        return call_plugin_route(SHARED_CARD_PLUGIN, route,
                                 user_id=tc.principal.user_id,
                                 params=params or {}, request_id=tc.request_id)
    except PluginError as exc:
        raise _plugin_error(exc) from exc


def _money(value) -> Optional[str]:
    """金额统一成两位小数的字符串；空值仍是空值。"""
    if value is None or value == "":
        return None
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return None


def _diff(left, right) -> Optional[str]:
    """两个金额之差（左减右）。"""
    if left is None or right is None:
        return None
    try:
        return f"{float(left) - float(right):.2f}"
    except (TypeError, ValueError):
        return None


_OWNERSHIP_LABEL = {
    "MANUAL": "人工指定",
    "PRESCREENED": "按账上同额分录初筛",
    "UNASSIGNED": "还没归属",
    "CONFLICT": "几本账都像，需要人来定",
}


def _ownership_label(value: str) -> str:
    return _OWNERSHIP_LABEL.get(value, value or "未知")


# --------------------------------------------------------------------------- 工具

_DESC_LIST = (
    "列出当前账号可见的共享卡（一张卡被多个账套共用时，在宿主里登记它）。"
    "每张卡带上成员账套与最近一份对账单的收入、支出、期末余额、待复核笔数。"
    "共享卡归创建它的账号所有，别的账号看不到 —— 看不到就是真的没有，"
    "不是被藏起来了。"
)

_DESC_FUND = (
    "读取一张共享卡的**银行侧连续资金线**：多份对账单重叠的同一笔交易已经"
    "合并成一笔，按银行时间排列，交易后余额保留原值。只读。"
    "配套的账面侧是 get_shared_card_ledger_line；两侧区间与口径不同，"
    "不能直接相减。"
)

_DESC_LEDGER = (
    "读取一张共享卡的**账面侧资金线**：各成员账套登记科目上的逐笔分录，"
    "带每一笔之后该科目在本账的余额，以及逐期的期初、借方、贷方、期末。"
    "期初来自宿主账簿引擎；某本账启用期间之前没有数据时，显示的是账套期初"
    "接入，不是银行支出。只读。"
)

_DESC_CANDIDATES = (
    "读取一张共享卡的**候选匹配**：银行流水与账面分录里金额相等、方向对应、"
    "日期差在窗口内的那些配对候选（与插件页面上「按金额初筛」同一把尺子："
    "主窗口 7 天、复核窗口 30 天）。主窗口内的候选大体就是同一笔，出了窗口"
    "的只是像。候选不是结论 —— 同一本账有多笔同额候选时都要人定。只读。"
)

_DESC_RECONCILE = (
    "把一张共享卡的**两侧放在一起看**：银行侧与账面侧各自的收支、余额与"
    "断点，以及差额、还没配上候选的笔数。只读，不落库。"
    "它给的是差异的**位置**，不是账实差错的结论 —— 账面侧是各账套登记科目的"
    "合计，不等于这张卡的应有余额。"
)


@mcp_tool(name="list_shared_cards", description=_DESC_LIST)
def list_shared_cards(ctx: Context) -> "SharedCardListResult":
    """列出当前账号可见的共享卡。"""
    tc = current_tool_context(ctx)
    payload = _call("/cards")
    cards = []
    for card in payload.get("cards") or []:
        summary = card.get("summary") or {}
        members = card.get("members") or []
        cards.append({
            "id": card.get("id"),
            "name": card.get("name"),
            "bank_name": card.get("bank_name"),
            "account_no": card.get("account_no"),
            "currency": card.get("currency") or "CNY",
            "member_books": [{"book_id": m.get("book_id"), "book_name": m.get("book_name"),
                              "subject_code": m.get("subject_code"),
                              "subject_name": m.get("subject_name")} for m in members],
            "member_book_count": len(members),
            "latest_statement": {
                "statement_id": summary.get("statement_id"),
                "period_start": summary.get("period_start"),
                "period_end": summary.get("period_end"),
                "income_total": _money(summary.get("income_total")),
                "expense_total": _money(summary.get("expense_total")),
                "closing_balance": _money(summary.get("closing_balance")),
                "row_count": summary.get("row_count"),
                "assigned": summary.get("assigned"),
                "pending": summary.get("pending"),
            } if summary else None,
        })
    tc.count(len(cards))
    notes = [
        "共享卡归创建它的账号所有：这里列出的每一张都属于你，别人建的卡你看不到。",
        "member_book_count 是这张卡登记了几个账套 —— 一张卡被多个账套共用时，"
        "对账要比的是各账合计与银行那一笔，而不是单看一本账。",
    ]
    if not cards:
        notes.append("当前账号没有共享卡。共享卡在插件页面「新建共享卡」里登记。")
    return envelope(SharedCardListResult, caliber="shared_card", notes=notes,
                    cards=cards, count=len(cards))


@mcp_tool(name="get_shared_card_fund_line", description=_DESC_FUND)
def get_shared_card_fund_line(
    ctx: Context,
    card_id: CardId,
    month: Month = None,
    page: Page = 1,
    page_size: PageSize = None,
) -> "SharedCardFundLineResult":
    """读取一张共享卡的银行侧连续资金线。"""
    tc = current_tool_context(ctx)
    payload = _call(f"/cards/{int(card_id)}/fund-line",
                    {"month": month, "page": page, "page_size": page_size or 50})
    rows = []
    for row in payload.get("rows") or []:
        rows.append({
            "id": row.get("id"),
            "tx_date": row.get("tx_date"),
            "tx_time": row.get("tx_time"),
            "direction": row.get("direction"),
            "amount": _money(row.get("amount")),
            "balance": _money(row.get("balance")),
            "before_balance": _money(row.get("before_balance")),
            "counterparty": row.get("counterparty"),
            "summary": row.get("summary"),
            "purpose": row.get("purpose"),
            "ownership": row.get("ownership"),
            "ownership_label": _ownership_label(row.get("ownership") or ""),
            "owner_book_id": row.get("owner_book_id"),
            "owner_name": row.get("owner_name"),
            "source_count": row.get("source_count"),
            "reconciled": bool(row.get("reconciled")),
        })
    totals = payload.get("totals") or {}
    chain = payload.get("chain") or {}
    scope = payload.get("scope") or {}
    total = int(payload.get("total") or 0)
    tc.count(total)
    notes = [
        "这是**银行侧**：对账单原件解析出来的流水。同一笔交易出现在多份文件里时"
        "已经合并成一笔（source_count 是它的来源份数），不会重复计入收支。",
        "direction 是银行的方向：IN=账户余额增加（收钱）、OUT=账户余额减少（付钱）。",
        "balance 是交易后的余额，按整条线算出来的 —— 不是拿当前页从零滚的。",
        "账面侧用 get_shared_card_ledger_line 查。两侧的区间与口径不同，"
        "**不能直接相减**。",
    ]
    if not chain.get("ok"):
        notes.append(f"这条线的余额衔接有 {chain.get('issue_count') or 0} 处断点或无法校验的地方"
                     "（chain.issues 里是具体位置）—— 结论要打折看。")
    if total:
        notes.append(f"共 {total} 笔，本次返回第 {payload.get('page')} 页。")
    else:
        notes.append("这个范围里没有已解析的银行流水。")
    return envelope(
        SharedCardFundLineResult, caliber="shared_card_fund_line", notes=notes,
        card=payload.get("card") or {},
        scope=scope,
        totals={"income": _money(totals.get("income")), "expense": _money(totals.get("expense")),
                "opening": _money(totals.get("opening")), "closing": _money(totals.get("closing")),
                "count": totals.get("count")},
        chain={"ok": bool(chain.get("ok")), "issue_count": chain.get("issue_count") or 0,
               "issues": chain.get("issues") or []},
        rows=rows, page=int(payload.get("page") or 1),
        page_size=int(payload.get("page_size") or 0), total=total)


@mcp_tool(name="get_shared_card_ledger_line", description=_DESC_LEDGER)
def get_shared_card_ledger_line(
    ctx: Context,
    card_id: CardId,
    book_id: Annotated[Optional[int], Field(
        description="只看某一本成员账套；不传表示全部成员账套（合计）")] = None,
    month: Month = None,
    page: Page = 1,
    page_size: PageSize = None,
) -> "SharedCardLedgerLineResult":
    """读取一张共享卡的账面侧资金线。"""
    tc = current_tool_context(ctx)
    payload = _call(f"/cards/{int(card_id)}/ledger-line",
                    {"book_id": book_id, "month": month, "page": page,
                     "page_size": page_size or 50})
    rows = []
    for row in payload.get("rows") or []:
        rows.append({
            "id": row.get("id"),
            "book_id": row.get("book_id"),
            "book_name": row.get("book_name"),
            "period": row.get("period"),
            "voucher_date": row.get("voucher_date"),
            "voucher_no": row.get("voucher_no"),
            "posted": bool(row.get("posted")),
            "voucher_status": row.get("voucher_status"),
            "subject_code": row.get("subject_code"),
            "subject_name": row.get("subject_name"),
            "summary": row.get("summary"),
            "direction": row.get("direction"),
            "amount": _money(row.get("amount")),
            "book_balance": _money(row.get("book_balance")),
            "aggregate_balance": _money(row.get("aggregate_balance")),
            "reconciled": bool(row.get("reconciled")),
        })
    periods = []
    for item in payload.get("periods") or []:
        periods.append({
            "month": item.get("month"),
            "opening": _money(item.get("opening")),
            "debit": _money(item.get("debit")),
            "credit": _money(item.get("credit")),
            "closing": _money(item.get("closing")),
            "count": item.get("count"),
            "complete": bool(item.get("complete")),
            "coverage": item.get("coverage"),
            "expected": item.get("expected"),
            "missing_book_ids": item.get("missing") or [],
            "unopened_book_ids": item.get("unopened") or [],
        })
    summary = payload.get("summary") or {}
    total = int(payload.get("total") or 0)
    tc.count(total)
    notes = [
        "这是**账面侧**：各成员账套登记科目上的逐笔分录。direction 是会计方向"
        "（DEBIT=借方、CREDIT=贷方），与银行方向相反（收钱=借方）。",
        "未记账的分录也在这条线上（posted=false）—— 账面就是账面，只是它还没定稿。",
        "期初来自宿主账簿引擎，不是从零滚出来的。某本账启用期间之前没有数据时，"
        "bridges 里是**账套期初接入**，那不是银行支出。",
        "不指定 book_id 时是**各账套登记科目的合计**：登记科目里可能还有现金等"
        "不属于这张卡的业务，所以这个合计**不等于这张卡的应有余额**。",
    ]
    if not summary.get("chain_ok"):
        notes.append(f"账面这条线有 {summary.get('issue_count') or 0} 处断点或缺锚点"
                     "（issues 里是具体位置）—— 缺锚点的期间期末显示为未知，不补零。")
    if total:
        notes.append(f"共 {total} 笔，本次返回第 {payload.get('page')} 页。")
    else:
        notes.append("这个范围里没有账面分录。")
    return envelope(
        SharedCardLedgerLineResult, caliber="shared_card_ledger_line", notes=notes,
        card=payload.get("card") or {},
        members=payload.get("members") or [],
        periods=periods,
        bridges=payload.get("bridges") or [],
        summary={"chain_ok": bool(summary.get("chain_ok")),
                 "issue_count": summary.get("issue_count") or 0,
                 "opening": _money(summary.get("opening")),
                 "closing": _money(summary.get("closing")),
                 "debit": _money(summary.get("debit")),
                 "credit": _money(summary.get("credit")),
                 "scope_opening": _money(summary.get("scope_opening")),
                 "entry_count": summary.get("entry_count") or 0,
                 "from_month": summary.get("from_month"), "to_month": summary.get("to_month")},
        issues=payload.get("issues") or [],
        rows=rows, page=int(payload.get("page") or 1),
        page_size=int(payload.get("page_size") or 0), total=total)


@mcp_tool(name="get_shared_card_candidates", description=_DESC_CANDIDATES)
def get_shared_card_candidates(
    ctx: Context,
    card_id: CardId,
    tx_id: Annotated[Optional[str], Field(
        description="只看某一笔银行交易；不传表示这个范围内的全部交易")] = None,
    book_id: Annotated[Optional[int], Field(
        description="只看某一本成员账套的候选；不传表示全部成员账套")] = None,
    month: Month = None,
    page: Page = 1,
    page_size: PageSize = None,
) -> "SharedCardCandidatesResult":
    """读取一张共享卡的银行流水 ↔ 账面分录候选匹配。"""
    tc = current_tool_context(ctx)
    payload = _call(f"/cards/{int(card_id)}/candidates",
                    {"tx_id": tx_id, "book_id": book_id, "month": month,
                     "page": page, "page_size": page_size or 50})
    rows = []
    for row in payload.get("rows") or []:
        candidates = []
        for item in row.get("candidates") or []:
            candidates.append({
                "book_id": item.get("book_id"),
                "book_name": item.get("book_name"),
                "entry_id": item.get("entry_id"),
                "voucher_no": item.get("voucher_no"),
                "voucher_date": item.get("voucher_date"),
                "amount": _money(item.get("amount")),
                "days_diff": item.get("days_diff"),
                "in_primary": bool(item.get("in_primary")),
            })
        rows.append({
            "id": row.get("id"),
            "tx_date": row.get("tx_date"),
            "direction": row.get("direction"),
            "amount": _money(row.get("amount")),
            "counterparty": row.get("counterparty"),
            "summary": row.get("summary"),
            "ownership": row.get("ownership"),
            "ownership_label": _ownership_label(row.get("ownership") or ""),
            "owner_book_id": row.get("owner_book_id"),
            "reconciled": bool(row.get("reconciled")),
            "candidate_count": row.get("candidate_count") or 0,
            "candidates": candidates,
        })
    total = int(payload.get("total") or 0)
    tc.count(total)
    notes = [
        "候选是**证据**，不是结论：主窗口内（in_primary=true，日期差 ≤ 7 天）"
        "大体就是同一笔；出了主窗口的只是金额对得上，得人判。",
        "同一本账里有多笔同额候选、或同一笔分录被多笔银行交易争用时，"
        "候选清单会把它们都列出来 —— 争用由人定。",
        "只读：这个工具**不**落库，也不改归属。",
    ]
    if total:
        notes.append(f"共 {total} 笔银行交易，本次返回第 {payload.get('page')} 页。")
    else:
        notes.append("这个范围里没有银行交易。")
    return envelope(
        SharedCardCandidatesResult, caliber="shared_card_candidates", notes=notes,
        card=payload.get("card") or {},
        books=payload.get("books") or [],
        window=payload.get("window") or {},
        rows=rows, page=int(payload.get("page") or 1),
        page_size=int(payload.get("page_size") or 0), total=total)


@mcp_tool(name="reconcile_shared_card", description=_DESC_RECONCILE)
def reconcile_shared_card(
    ctx: Context,
    card_id: CardId,
    month: Month = None,
) -> "SharedCardReconcileResult":
    """把一张共享卡的银行侧与账面侧放在一起看。"""
    tc = current_tool_context(ctx)
    fund = _call(f"/cards/{int(card_id)}/fund-line", {"month": month, "page": 1, "page_size": 1})
    ledger = _call(f"/cards/{int(card_id)}/ledger-line", {"month": month, "page": 1, "page_size": 1})
    cands = _call(f"/cards/{int(card_id)}/candidates", {"month": month, "page": 1, "page_size": 1})
    counts = cands.get("counts") or {}

    fund_totals = fund.get("totals") or {}
    ledger_summary = ledger.get("summary") or {}
    bank_net = _diff(fund_totals.get("income"), fund_totals.get("expense"))
    book_net = _diff(ledger_summary.get("debit"), ledger_summary.get("credit"))
    tc.count(int(fund.get("total") or 0))
    notes = [
        "两侧**不能直接相减**：银行侧是这张卡的流水，账面侧是各成员账套**登记科目**"
        "的合计（登记科目里可能还有现金等不属于这张卡的业务），两边的区间与口径"
        "都不同。这里的差额是**待查的线索**，不是账实差错的结论。",
        "还没配上候选的银行交易**不等于漏记**：那笔钱可能记在这张卡登记范围之外的"
        "科目上，也可能压根不是业务支出。",
        "要逐笔看，用 get_shared_card_fund_line / get_shared_card_ledger_line / "
        "get_shared_card_candidates 三个工具钻进去。",
    ]
    if not (fund.get("chain") or {}).get("ok"):
        notes.append("银行侧余额链有断点 —— 断点两侧的数不能直接比。")
    if not ledger_summary.get("chain_ok"):
        notes.append("账面侧有缺锚点或发生额不符 —— 那些期间的期末是未知，不补零。")
    return envelope(
        SharedCardReconcileResult, caliber="shared_card_reconcile", notes=notes,
        card=fund.get("card") or {},
        scope={"months": (fund.get("scope") or {}).get("months") or [],
               "month": month or None},
        bank={"income": _money(fund_totals.get("income")),
              "expense": _money(fund_totals.get("expense")),
              "net": bank_net,
              "opening": _money(fund_totals.get("opening")),
              "closing": _money(fund_totals.get("closing")),
              "transactions": fund_totals.get("count") or 0,
              "chain_ok": bool((fund.get("chain") or {}).get("ok")),
              "chain_issue_count": (fund.get("chain") or {}).get("issue_count") or 0},
        book={"debit": _money(ledger_summary.get("debit")),
              "credit": _money(ledger_summary.get("credit")),
              "net": book_net,
              "opening": _money(ledger_summary.get("opening")),
              "closing": _money(ledger_summary.get("closing")),
              "scope_opening": _money(ledger_summary.get("scope_opening")),
              "entries": ledger_summary.get("entry_count") or 0,
              "chain_ok": bool(ledger_summary.get("chain_ok")),
              "chain_issue_count": ledger_summary.get("issue_count") or 0},
        difference={"net_gap": _diff(bank_net, book_net),
                    "closing_gap": _diff(fund_totals.get("closing"),
                                         ledger_summary.get("closing"))},
        match={"transactions": counts.get("total") or 0,
               "with_candidate": counts.get("with_candidate") or 0,
               "without_candidate": counts.get("without_candidate") or 0,
               "contested": counts.get("contested") or 0},
        issues={"fund": (fund.get("chain") or {}).get("issues") or [],
                "ledger": ledger.get("issues") or []})


def register(server):
    """把这一组工具注册到 MCP 服务上。"""
    for fn, title in (
        (list_shared_cards, "列共享卡"),
        (get_shared_card_fund_line, "查共享卡银行资金线"),
        (get_shared_card_ledger_line, "查共享卡账面资金线"),
        (get_shared_card_candidates, "查共享卡候选匹配"),
        (reconcile_shared_card, "共享卡两侧对账"),
    ):
        add_readonly_tool(server, fn, name=fn.__name__, title=title,
                          description=fn.__doc__ or "")


__all__ = ["SHARED_CARD_PLUGIN", "get_shared_card_candidates",
           "get_shared_card_fund_line", "get_shared_card_ledger_line",
           "list_shared_cards", "reconcile_shared_card", "register"]
