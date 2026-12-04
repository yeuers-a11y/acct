"""MCP 读取审计。

**为什么需要它。**
现有 HTTP 读接口**一律不写审计** —— 这在本仓是有意的（审计表存的是被删/
被改凭证的完整快照，读操作不进那里）。但外部 agent 批量拉取账套数据，
在现有审计体系里**完全不可见**：谁在拉、拉了什么、什么时候拉的，一概没有。

令牌**永不过期** ⇒ 泄漏窗口是无限的 ⇒ 吊销是唯一的事后手段，而审计是
唯一能看出「谁在用、查了什么」的线索。所以 MCP 读调用**全部留痕**。

**只记标识与结果，不记数据本体。**
形态参照 ``app/plugins/audit.py``：记 token / 用户 / 账套 / 工具名 / 关键
入参 / 结果行数 / 耗时 / 成功与否与错误码。**不记返回的金额、科目名、凭证内容** ——
审计表会被备份、被运维看，而 MCP 拉回来的正是账套数据本身。

写审计用独立提交（``app/plugins/audit.py`` 的 ``failure`` 同样如此），
不能被业务操作的 rollback 吞掉。
"""
from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.core.config import settings

from app.mcp.auth import McpPrincipal

#: ``log_read`` 的 ``book_id_in_row`` 缺省值 —— 用来区分「没传」（跟
#: ``book_id`` 一样）与「显式置空」（审计行不挂账套）。
_SAME = object()

#: 允许记进审计的关键入参。**白名单**，不是黑名单 ——
#: 白名单之外的键一律不记，将来给工具加参数时不会顺手把内容带进审计。
AUDITABLE_ARGS = (
    "book_id", "book_ids", "book_keyword", "year", "years", "all_years",
    "period_code", "period_id",
    "from_period_code", "to_period_code", "date_from", "date_to",
    "from_date", "to_date", "subject_id", "subject_ids", "exact_code",
    "code_prefix", "code_prefixes", "keyword", "subject_keyword",
    "any_keyword", "query", "amount", "min_amount", "max_amount",
    "match_abs_amount", "scopes", "include_archived", "include_balance",
    "status", "row_status",
    "include_unposted", "exclude_carry_forward", "group_by",
    "group_scope", "entries_filter", "include_entries", "include_counterparty",
    "direction", "voucher_ids", "sort", "format", "fields",
    "granularity", "categories", "template_code", "template_id",
    "allow_degraded", "page", "page_size", "limit", "as_of",
    "lookback_months", "subject_scope", "source_id", "proposal_id",
    "card_id", "month", "tx_id", "tx_ids", "voucher_id", "voucher_no",
    "entry_ids", "group_id",
)

#: 入参值的最大长度。超长的一律截断 —— 入参是外部 agent 给的，
#: 不设上限就等于给审计表开了一个「往里塞大字符串」的口子。
MAX_VALUE_LEN = 120

#: 会**改数据**的工具（提议，或直接执行）。审计里它们不能自称「读取」——
#: 审计员按「谁让 AI 动过账」筛写类 action 时，靠的就是这一条
#: （业务动作本身另有 ``MCP_PROPOSE`` / ``MCP_EXECUTE`` 两条，
#: 与提案行同一个事务）。
WRITE_TOOLS = frozenset({
    "propose_voucher_changes", "propose_accounting_changes",
    "modify_report", "link_shared_card_vouchers", "unlink_shared_card_vouchers",
    "update_book_notes",
})

#: 写类工具的审计 action。
#:
#: **不都叫 ``mcp.propose``。** 报表改动是**当场改完了**（直接落库、不需要
#: 二次审批），把它记成「propose」就是说它只是个提议 —— 与事实不符，
#: 而这条审计正是事后查「谁让 AI 动过账」时唯一的线索。
_WRITE_ACTION = {
    "propose_voucher_changes": "mcp.propose",
    "propose_accounting_changes": "mcp.propose",
    "modify_report": "mcp.write",
    "link_shared_card_vouchers": "mcp.write",
    "unlink_shared_card_vouchers": "mcp.write",
    "update_book_notes": "mcp.write",
}


def _safe_args(args: Optional[dict]) -> dict:
    """挑出可以记的关键入参，并截断。"""
    if not args:
        return {}
    out: dict[str, Any] = {}
    for key in AUDITABLE_ARGS:
        if key not in args:
            continue
        value = args[key]
        if value is None or isinstance(value, (int, float, bool)):
            out[key] = value
            continue
        if isinstance(value, (list, tuple)):
            out[key] = [str(v)[:MAX_VALUE_LEN] for v in value][:20]
            continue
        out[key] = str(value)[:MAX_VALUE_LEN]
    return out


def log_read(db: Session, *, principal: McpPrincipal, tool: str,
             book_id: Optional[int] = None, args: Optional[dict] = None,
             result_count: Optional[int] = None,
             elapsed_ms: Optional[int] = None,
             error_code: Optional[str] = None,
             book_id_in_row: Any = _SAME) -> None:
    """记一条 MCP 读取审计。

    ``mcp_audit_reads`` 关掉时**什么都不做**（连事务都不开）。

    ``error_code`` 是失败那次调用回给 agent 的 ``error.code``；``None``
    表示这次成功了。审计里落成 ``ok`` + ``error_code`` 两个字段 ——
    「哪个工具在什么错误上反复失败」是改工具面时最硬的依据，而此前
    失败与否在审计里看不出来（``result_count`` 缺省也可能是一次正常的结果）。

    ``book_id_in_row`` 是**审计行那一列外键**要写的值，缺省与 ``book_id``
    一样；显式传 ``None`` 就是「这条审计不挂账套」。

    **为什么这两个值要分开。**
    ``audit_log.book_id`` 是指向 ``book.id`` 的外键，而 MCP 的 ``book_id``
    是 **agent 传进来的** —— 它可能是一个库里根本不存在的账套 id。
    撞外键时 INSERT 整条审计写不进去，**最该留痕的失败路径反而没有痕迹**。
    所以「请求里那个 id」与「外键列上那个 id」必须能分开：
    请求里那个 id 始终留在 ``after`` 里（JSON 列，没有外键），
    外键列则可以在必要时置空。
    """
    if not settings.mcp_audit_reads:
        return

    from app.accounting.audit_helper import log as audit_log

    user = SimpleNamespace(id=principal.user_id, username=principal.username)
    row_book_id = book_id if book_id_in_row is _SAME else book_id_in_row
    # 外键列是整型：agent 传了非整数的 book_id 时不能往这一列塞。
    if isinstance(row_book_id, bool) or not isinstance(row_book_id, int):
        row_book_id = None
    after = {
        "tool": tool,
        "book_id": book_id,
        "ok": error_code is None,
        "result_count": result_count,
        "elapsed_ms": elapsed_ms,
        "args": _safe_args(args),
    }
    if error_code is not None:
        after["error_code"] = error_code
    audit_log(
        db,
        action=_WRITE_ACTION.get(tool, "mcp.read"),
        entity="mcp_token",
        entity_id=principal.token_id,
        user=user,
        book_id=row_book_id,
        # 说「写入调用」而不是「提议写入」：免身份验证的动作**当场就改了账**，
        # 这一条审计若写成「提议」，就等于把一次落库记成了没落库。
        detail=(f"MCP 写入调用：{tool}" if tool in WRITE_TOOLS
                else f"MCP 读取：{tool}"),
        after=after,
    )


class Timer:
    """量一次工具调用花了多久。

    用 ``time.perf_counter`` 而不是 ``time.time``：后者会被系统时钟调整
    （NTP 校时、夏令时）带着走，算出来的耗时可能是负的。
    """

    def __init__(self) -> None:
        self._start = time.perf_counter()

    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._start) * 1000)


__all__ = ["AUDITABLE_ARGS", "Timer", "log_read"]
