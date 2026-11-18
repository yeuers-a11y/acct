"""共享卡对账的 MCP 工具：账面资金线（银行侧用 ``get_fund_line``）。

**这一组工具解决的是什么问题**

一张卡被**多个账套**共用时，银行只有**一份**对账单，而各家账上各记了一部分。
普通账套里的单个 1002 末级银行科目可以视为只有一个成员的资金卡；它的银行线
由 ``get_fund_line`` 读取，跨账套资金卡由本模块读取。
对账的难点不是「两笔金额对不对得上」，而是：

* **两边各是什么** —— 银行侧是一条按银行时间接续的线（多份文件重叠的同一笔
  交易要合并成一笔），账面侧是好几本账各自的线（每一笔之后该科目在本账的
  余额）；
* **差在哪** —— 银行有账上没有、账上有银行没有、归属到哪本账、金额是否相等；
  这一步由调用方拿两条线自己比：宿主**不**给候选配对，也不给两侧差额。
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
from decimal import Decimal, InvalidOperation
from typing import Annotated, Optional

from mcp.server.mcpserver import Context
from pydantic import Field

from app.mcp.errors import McpBadRequest, McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError, McpTimeoutError
from app.mcp.schemas import (
    SharedCardLedgerLineResult,
)
from app.mcp.tools.base import (
    Page, PageSize, add_readonly_tool, current_tool_context,
    envelope, mcp_tool,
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
SHARED_CARD_MIN_VERSION = "2.4.0"


# --------------------------------------------------------------------------- 参数契约

CardId = Annotated[int, Field(description="共享卡 id，从 list_fund_sources 获取")]
Month = Annotated[Optional[str], Field(
    description="会计月份 YYYY-MM，如 2026-08；不传表示全部已导入的期间")]


def _plugin_error(exc: PluginError) -> Exception:
    """插件的错误翻成 MCP 的错误 —— **保留它自己的话**。

    插件抛的 ``HTTPException`` 里那句话是写给用户看的业务提示（「这张卡没有
    2026-08 的银行流水」），换掉它就等于把「为什么不行」这条信息丢了。
    """
    if exc.status == 403:
        return McpForbiddenError(exc.message or "当前账号没有共享卡对账权限")
    if exc.code in {"PLUGIN_CAPABILITY_UNAVAILABLE", "PLUGIN_NOT_FOUND_OR_UNAVAILABLE",
                    "PLUGIN_UNAVAILABLE", "PLUGIN_NOT_RUNNING"}:
        return McpNotSupportedError("共享卡对账功能尚未在当前部署中启用，请联系管理员。")
    message = exc.message or "共享卡对账调用失败"
    if exc.status == 404:
        return McpNotFoundError(message)
    if exc.status == 504 or exc.code == "PLUGIN_TIMEOUT":
        return McpTimeoutError(message)
    if exc.status in (400, 409, 422):
        return McpBadRequest(message)
    return McpInternalError(message)


def _call(route: str, params: Optional[dict] = None):
    """以**当前 MCP 主体**的身份调插件的只读路由。"""
    tc = current_tool_context()
    try:
        return call_plugin_route(SHARED_CARD_PLUGIN, route,
                                 user_id=tc.principal.user_id,
                                 params=params or {}, request_id=tc.request_id,
                                 minimum_version=SHARED_CARD_MIN_VERSION)
    except PluginError as exc:
        raise _plugin_error(exc) from exc


def _money(value) -> Optional[str]:
    """金额统一成两位小数的字符串；空值仍是空值。"""
    if value is None or value == "":
        return None
    try:
        return f"{Decimal(str(value)).quantize(Decimal('0.01')):.2f}"
    except (InvalidOperation, TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- 工具

_DESC_LEDGER = (
    "读取一张共享卡的**账面侧资金线**：各成员账套登记科目上的逐笔分录，"
    "带每一笔之后该科目在本账的余额，以及逐期的期初、借方、贷方、期末。"
    "**本工具恒含未记账**分录（行上 posted=false，自己判断），"
    "**没有 include_unposted 开关**；期间参数叫 **month**（YYYY-MM），"
    "不是 period_code。"
    "期初来自宿主账簿引擎；某本账启用期间之前没有数据时，显示的是账套期初"
    "接入，不是银行支出。**不需要先上传对账单** —— 账面侧取的是账上那一本；"
    "没有对账单时 bank_available=false、银行侧为空。"
    "银行侧用 get_fund_line(source_id=\"shared_card:<卡 id>\") 另外读一次，"
    "两侧要调用两次、自己逐笔比 —— 本工具不给候选配对，也不给两侧差额。"
    "行上的 reconciled 表示这一笔**是否在有效的人工核对组里**（撤销过的组不"
    "算有效），与两侧余额是否相等、凭证是否记账都无关。只读。"
)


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
        "银行侧用 get_fund_line(source_id=\"shared_card:<卡 id>\") 另外读一次 —— "
        "两侧要调用两次，宿主不给候选配对、不给两侧差额，逐笔比由调用方自己来。",
        "未记账的分录也在这条线上（posted=false）—— 账面就是账面，只是它还没定稿。",
        "reconciled 是**是否在有效的人工核对组里**（按组里的分录 id 判定；撤销过"
        "的组不算有效）：true 表示此刻在某个有效组中，false 只说明此刻不在 —— "
        "不等于从未核对过，与两侧余额是否相等、凭证是否记账都无关。",
        "期初来自宿主账簿引擎，不是从零滚出来的。某本账启用期间之前没有数据时，"
        "bridges 里是**账套期初接入**，那不是银行支出。",
        "不指定 book_id 时是**各账套登记科目的合计**：登记科目里可能还有现金等"
        "不属于这张卡的业务，所以这个合计**不等于这张卡的应有余额**。",
    ]
    if not summary.get("chain_ok"):
        notes.append(f"账面这条线有 {summary.get('issue_count') or 0} 处断点或缺锚点"
                     "（issues 里是具体位置）—— 缺锚点的期间期末显示为未知，不补零。")
    # **只认这个插件版本给的标志**：旧版插件（2.4.x / 2.5.0）根本不回这个字段，
    # 用 `not ...` 判会把「没这个字段」当成「银行侧是空的」—— 对有对账单的卡
    # 说谎。标志是「有没有可读流水」，不是「上传没上传」：上传了但解析出 0 行
    # 也是空的，话要两种成因都说得对。
    if payload.get("bank_available") is False:
        notes.append("这张卡**没有可读的对账单流水**（还没上传，或上传的文件"
                     "没有解析出流水行）：上面读到的只是**账上那一本**（账面侧），"
                     "银行侧是空的 —— 没有可对的对象，两侧差异无从谈起。")
    if total:
        notes.append(f"共 {total} 笔，本次返回第 {payload.get('page')} 页。")
    else:
        notes.append("这个范围里没有账面分录。")
    return envelope(
        SharedCardLedgerLineResult, caliber="shared_card_ledger_line", notes=notes,
        card=payload.get("card") or {},
        members=payload.get("members") or [],
        # 缺键（旧版插件）按「有」算 —— 见上面注释。
        bank_available=payload.get("bank_available") is not False,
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


def register(server):
    """把这一组工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（``fn.__doc__``）—— 也就是装饰器上的
    那个常量。不在这里另写一份：写一份就会被 SDK 的「显式参数优先」规则
    静默覆盖，而覆盖掉的那份说明模型再也看不到。
    """
    for fn, title in (
        (get_shared_card_ledger_line, "查共享卡账面资金线"),
    ):
        add_readonly_tool(server, fn, name=fn.__name__, title=title)


__all__ = ["SHARED_CARD_PLUGIN", "get_shared_card_ledger_line", "register"]
