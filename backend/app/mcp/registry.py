"""MCP 工具注册表：**每个工具是什么类、受哪个开关管**，只在这里写一次。

**为什么要有这一层。**
「哪些工具会写库」这件事从前散在四处：审计的 ``WRITE_TOOLS``、注册时挑哪个
``add_*_tool``、``tools/list`` 按开关隐藏写工具的映射、``batch_query`` 手写的
只读白名单。加一个写工具漏改任何一处，它就可能经 ``batch_query`` 被调到，或者
开关关了它还挂在清单上。

现在这四处都从 :data:`TOOL_SPECS` 推出来：

* 审计 action 与「是不是写」 —— :data:`WRITE_TOOLS` / :func:`audit_action`；
* 协议注解（只读 / 破坏性 / 幂等） —— :func:`annotations_of`；
* ``tools/list`` 该藏哪些 —— :func:`hidden_tools`；
* ``batch_query`` 能调哪些 —— :data:`BATCHABLE_TOOLS`。

注册时（``tools/base.py::_register_tool``）按名字查这张表，查不到或者种类对不上
就直接报错；``server.register_tools`` 注册完再对一遍账，表里有而没注册的也报错。
所以这张表与真实注册的工具集合**不可能悄悄分叉**。

本模块不 import 任何工具模块，也不在导入期读配置（开关是调用时现读的）。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from mcp.types import ToolAnnotations


class ToolKind(str, Enum):
    """工具种类。决定注解、审计 action、能否进 ``batch_query``。"""

    #: 只读查询。
    READ = "read"
    #: 落一张待审提案（业务数据不动，人工复核后才落库）。
    PROPOSAL = "proposal"
    #: 账务动作：按服务端密码策略当场执行，或落待审提案（记账/结账/删科目……）。
    ACCOUNTING = "accounting"
    #: 直接写业务数据，没有二次审批（报表模板、共享卡关联、账套备忘）。
    WRITE = "write"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    kind: ToolKind
    #: 写入开关的配置名（``settings`` 的属性）。``None`` = 不受单独开关管。
    enable_flag: Optional[str] = None

    @property
    def writes(self) -> bool:
        return self.kind is not ToolKind.READ


def _specs(*items: ToolSpec) -> dict[str, ToolSpec]:
    out: dict[str, ToolSpec] = {}
    for spec in items:
        if spec.name in out:  # pragma: no cover - 表本身写错
            raise ValueError(f"工具 {spec.name} 在注册表里出现了两次")
        out[spec.name] = spec
    return out


#: 全部 MCP 工具。**加工具先在这里加一行**，否则注册会直接报错。
TOOL_SPECS: dict[str, ToolSpec] = _specs(
    ToolSpec("global_search", ToolKind.READ),
    ToolSpec("list_books", ToolKind.READ),
    ToolSpec("get_book_overview", ToolKind.READ),
    ToolSpec("update_book_notes", ToolKind.WRITE),
    ToolSpec("find_subjects", ToolKind.READ),
    ToolSpec("search_vouchers", ToolKind.READ),
    ToolSpec("ledger_balance", ToolKind.READ),
    ToolSpec("query_ledger_detail", ToolKind.READ),
    ToolSpec("get_fund_line", ToolKind.READ),
    ToolSpec("get_shared_card_links", ToolKind.READ),
    ToolSpec("manage_shared_card_links", ToolKind.WRITE, "mcp_sharedcard_writes_enabled"),
    ToolSpec("manage_invoice_voucher_links", ToolKind.WRITE, "mcp_invoice_writes_enabled"),
    ToolSpec("income_expense_trend", ToolKind.READ),
    ToolSpec("render_report", ToolKind.READ),
    ToolSpec("get_report_design", ToolKind.READ),
    ToolSpec("modify_report", ToolKind.WRITE, "mcp_report_writes_enabled"),
    ToolSpec("propose_voucher_changes", ToolKind.PROPOSAL, "mcp_write_proposals_enabled"),
    ToolSpec("propose_accounting_changes", ToolKind.ACCOUNTING, "mcp_accounting_proposals_enabled"),
    ToolSpec("get_change_proposal", ToolKind.READ),
    ToolSpec("read_artifact", ToolKind.READ),
    ToolSpec("batch_query", ToolKind.READ),
)

#: 会**改数据**的工具（提议，或直接执行）。
WRITE_TOOLS: frozenset[str] = frozenset(n for n, s in TOOL_SPECS.items() if s.writes)

#: ``batch_query`` 能调的工具：只读、且不是它自己（防递归）。
BATCHABLE_TOOLS: frozenset[str] = frozenset(
    n for n, s in TOOL_SPECS.items()
    if s.kind is ToolKind.READ and n != "batch_query")


def spec_of(name: str) -> ToolSpec:
    """按名字取规格；表里没有就报错（不给「默认当只读」这种兜底）。"""
    try:
        return TOOL_SPECS[name]
    except KeyError:
        raise KeyError(
            f"工具 {name} 不在 app/mcp/registry.py 的 TOOL_SPECS 里 —— "
            "先在注册表里声明它的种类与开关，再注册") from None


# --------------------------------------------------------------------- 注解

#: 只读、幂等、无外网副作用。协议级注解比在 description 里写「只读」更可靠：
#: 客户端据此决定是否弹写操作确认。
READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True, destructive_hint=False,
    idempotent_hint=True, open_world_hint=False)

#: 提案：会写一行提案记录（业务数据不动），所以**不是**只读；同一幂等键重复
#: 提交拿回同一张提案，所以幂等。
PROPOSAL_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False, destructive_hint=False,
    idempotent_hint=True, open_world_hint=False)

#: 账务动作：可能免密当场执行删科目、记账、结账这类破坏性动作。
ACCOUNTING_PROPOSAL_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False, destructive_hint=True,
    idempotent_hint=True, open_world_hint=False)

#: 直接写：能删行删列删模板，且**不幂等**（删行是位移，提交两遍就删两行）。
WRITE_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False, destructive_hint=True,
    idempotent_hint=False, open_world_hint=False)

_ANNOTATIONS = {
    ToolKind.READ: READ_ONLY_ANNOTATIONS,
    ToolKind.PROPOSAL: PROPOSAL_ANNOTATIONS,
    ToolKind.ACCOUNTING: ACCOUNTING_PROPOSAL_ANNOTATIONS,
    ToolKind.WRITE: WRITE_ANNOTATIONS,
}

_AUDIT_ACTIONS = {
    ToolKind.READ: "mcp.read",
    ToolKind.PROPOSAL: "mcp.propose",
    ToolKind.ACCOUNTING: "mcp.propose",
    ToolKind.WRITE: "mcp.write",
}


def annotations_of(name: str) -> ToolAnnotations:
    return _ANNOTATIONS[spec_of(name).kind]


def audit_action(name: str) -> str:
    """审计 action。表外的名字（资源读取、测试桩）按读取记。"""
    spec = TOOL_SPECS.get(name)
    return _AUDIT_ACTIONS[spec.kind] if spec is not None else "mcp.read"


# --------------------------------------------------------------------- 可见性

def write_enabled(spec: ToolSpec, settings) -> bool:
    """这个写工具此刻是否开着（总闸 + 自己的开关）。只读工具恒为 True。

    ``mcp_proposals_kill_switch`` 名字里是「提案」，语义是「停掉 MCP 全部写入」
    —— 报表改动、共享卡关联、账套备忘在调用处也都认它，这里同样全停。
    """
    if not spec.writes:
        return True
    if settings.mcp_proposals_kill_switch:
        return False
    if spec.enable_flag is None:
        return True
    return bool(getattr(settings, spec.enable_flag))


def hidden_tools(*, readonly_account: bool, settings) -> set[str]:
    """``tools/list`` 该藏起来的工具。

    * 全局只读查询账号：全部写工具都藏（它调了也会被前置筛拒掉）；
    * ``mcp_hide_disabled_tools=False``：一个不藏（调用时再按开关报错）；
    * 否则：藏开关没开的写工具。
    """
    if readonly_account:
        return set(WRITE_TOOLS)
    if not getattr(settings, "mcp_hide_disabled_tools", True):
        return set()
    return {n for n in WRITE_TOOLS if not write_enabled(TOOL_SPECS[n], settings)}


__all__ = [
    "ACCOUNTING_PROPOSAL_ANNOTATIONS", "BATCHABLE_TOOLS", "PROPOSAL_ANNOTATIONS",
    "READ_ONLY_ANNOTATIONS", "TOOL_SPECS", "ToolKind", "ToolSpec",
    "WRITE_ANNOTATIONS", "WRITE_TOOLS", "annotations_of", "audit_action",
    "hidden_tools", "spec_of", "write_enabled",
]
