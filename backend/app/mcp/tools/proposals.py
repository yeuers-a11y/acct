"""MCP 提案类工具：把「想改账」交出去 —— 要复核的变成待审提案，免复核的直接落库。

写的是什么分两种：

* **要身份验证的动作**：写的是**提案元数据**（一行提案记录：谁、哪个账套、
  哪一期、想改什么、冻结的预览摘要）；**凭证、分录、编号、占用、余额一个都
  不动**。业务数据只在**令牌绑定的那个本人**于网页上复核密码确认之后才变 ——
  而那一步 MCP 做不到，也没有工具做得到。
* **免身份验证的动作**（2026-11-14 用户定的口径）：调用即落库。记账、
  反记账、结转损益、结账/反结账、科目创建/删除、无余额的科目改名、科目改编码、
  两个月以内的凭证整理 ——
  这些动作本来就不需要身份验证，于是也**不需要**用户点链接确认：提案行记成
  ``executed_directly``，返回里没有审核链接。**需要身份验证的动作（删除凭证、
  有余额的科目改名、两个月以外的整理）照旧走人工复核。**

**为什么不用只读工具的那条会话。** ``tool_context`` 的会话结束一律回滚，
它读不到的东西也不会写进去。提案要走**领域层自己的独立事务**（领域层
``create_proposal`` 内部开自己的 Session），所以这里只是**转调**：
校验入参 → 调领域层 → 把冻结好的提案快照包进出参。领域层自己重查权限与原值，
不复用这里的任何查询结果 —— 那是「提交提案的会话内重新校验来源权限与原值」
的要求（方案 §10 阶段 A）。

**说明文字只有一个来源**（函数自己的 docstring，即装饰器上的常量），
不在注册处另写 —— 理由见 ``tools/base.py::add_readonly_tool``。

**本模块刻意不写 ``from __future__ import annotations``**：MCP SDK 解析工具
注解时用的是装饰器所在模块的全局命名空间，注解一旦变成字符串就解析不到。
"""
import re
import secrets
from typing import Annotated, Any, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field

from app.core.accounting_years import (
    ACCOUNTING_YEAR_MAX,
    ACCOUNTING_YEAR_MIN,
)
from app.core.config import settings
from app.mcp.auth import (require_accounting_propose_capability,
                          require_propose_capability)
from app.mcp.errors import McpBadRequest, McpForbiddenError
from app.mcp.params import (normalize_date, normalize_direction, normalize_period,
                             unwrap_item_list)
from app.mcp.op_schemas import (accounting_operation_schema, items_override,
                                voucher_operation_schema)
from app.mcp.schemas import ProposalResult
from app.mcp.tools.base import (
    BookRef,
    OptionalBookRef,
    add_proposal_tool,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    resolve_book,
)

_PERIOD_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


# --------------------------------------------------------------------- 分录写法归一
#
# **只改写意思唯一的写法，金额一律不动。** 金额的从严（不收千分位/货币符号、
# 不替你四舍五入）是 ``accounting.util.amount_text`` 的既定契约，有测试钉着；
# 这里只处理「换个说法但指的是同一件事」的三类笔误：
#
# * 方向写成 ``借``/``贷``/``debit``/``D``/``借方`` → ``DEBIT``/``CREDIT``；
# * 用科目编码 ``subject_code`` 代替 ``subject_id`` → 按凭证日期所在年度的
#   科目表解析成 id（科目表每年一份、同码不同 id，所以必须按年度查）；
# * 用借/贷两栏写法 ``{"debit": "1200"}`` / ``{"credit": "1200"}``（另一栏为空
#   或 0）→ ``direction`` + ``amount``；两栏都有非零金额时意思不唯一，原样留给
#   领域层报错。
#
# 改写发生在构造 ``ProposalIn`` 之前，所以幂等摘要与写法无关；领域模型仍是
# ``extra="forbid"``，改写不了的写法照旧被拒。审核页展示的是解析后的科目编码
# 与名称，人工复核看得到最终挂在哪个科目上。


def _is_blank_amount(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    if not text:
        return True
    try:
        from decimal import Decimal, InvalidOperation
        return Decimal(text) == 0
    except (InvalidOperation, ValueError):
        return False


def _normalize_entry(entry: Any, *, codes: dict[str, int], year: Optional[int],
                     missing: list[str], where: str) -> Any:
    if not isinstance(entry, dict):
        return entry
    e = dict(entry)
    direction = e.get("direction")
    if isinstance(direction, str):
        e["direction"] = normalize_direction(direction)
    if "direction" not in e and "amount" not in e and ("debit" in e or "credit" in e):
        dr, cr = e.get("debit"), e.get("credit")
        dr_blank, cr_blank = _is_blank_amount(dr), _is_blank_amount(cr)
        if dr_blank != cr_blank:
            e.pop("debit", None)
            e.pop("credit", None)
            e["direction"] = "CREDIT" if dr_blank else "DEBIT"
            e["amount"] = cr if dr_blank else dr
    code = e.get("subject_code")
    if code is not None and year is not None:
        text = str(code).strip()
        sid = codes.get(text)
        if sid is None:
            missing.append(f"{where}：{text}")
        elif e.get("subject_id") in (None, sid):
            e.pop("subject_code")
            e["subject_id"] = sid
        else:
            raise McpBadRequest(
                f"{where}：subject_id={e.get('subject_id')} 与 subject_code={text!r}"
                f"（{year} 年科目表里是 id={sid}）指的不是同一个科目，只传其中一个")
    return e


def _normalize_operations(db, book_id: int, operations: list[Any]) -> list[Any]:
    """把分录里意思唯一的写法改成领域模型认的标准写法（见上方说明）。"""
    from sqlalchemy import select

    from app.models import Subject

    # 先收集「哪一年要查哪些编码」，一次查回，不逐条打库。
    wanted: dict[int, set[str]] = {}
    years: list[Optional[int]] = []
    for op in operations:
        year = None
        if isinstance(op, dict):
            raw_date = normalize_date(op.get("voucher_date"))
            if isinstance(raw_date, str):
                m = re.match(r"^(\d{4})-\d{2}-\d{2}$", raw_date.strip())
                year = int(m.group(1)) if m else None
            entries = unwrap_item_list(op.get("entries"))
            if year is not None and isinstance(entries, list):
                for e in entries:
                    if isinstance(e, dict) and e.get("subject_code") is not None:
                        wanted.setdefault(year, set()).add(str(e["subject_code"]).strip())
        years.append(year)
    codes_by_year: dict[int, dict[str, int]] = {}
    for year, codes in wanted.items():
        rows = db.execute(
            select(Subject.code, Subject.id).where(
                Subject.book_id == book_id, Subject.year == year,
                Subject.code.in_(sorted(codes)))).all()
        codes_by_year[year] = {code: sid for code, sid in rows}

    out: list[Any] = []
    missing: list[str] = []
    for idx, (op, year) in enumerate(zip(operations, years), start=1):
        if not isinstance(op, dict):
            out.append(op)
            continue
        op = dict(op)
        if isinstance(op.get("voucher_date"), str):
            op["voucher_date"] = normalize_date(op["voucher_date"])
        entries = unwrap_item_list(op.get("entries"))
        if isinstance(entries, list):
            op["entries"] = [
                _normalize_entry(e, codes=codes_by_year.get(year or 0, {}), year=year,
                                 missing=missing, where=f"第 {idx} 个动作第 {n} 条分录")
                for n, e in enumerate(entries, start=1)]
        out.append(op)
    if missing:
        sample = missing[0].split("：")[-1]
        raise McpBadRequest(
            "这些科目编码在凭证日期所在年度的科目表里找不到：" + "；".join(missing[:10])
            + "。先用 find_subjects 查到末级科目再提交（传 subject_id 或正确的 subject_code）",
            detail={"next": [{"tool": "find_subjects",
                                    "arguments": {"book": book_id, "keyword": sample},
                                    "why": f"查 {sample} 对应的科目"}]})
    return out

#: 「动作」的三种取值。**这是提案的载荷取值，不是写函数名** ——
#: 提案领域层按它区分「新增一张」「修改一张」与「删除一张」。
_ACTION_CREATE = "create_voucher"
_ACTION_UPDATE = "update_voucher"
_ACTION_DELETE = "delete_voucher"

#: 幂等键的入参注解。**类型是「字符串或数字」，可选（省略时由服务端自动生成）。**
IdempotencyKey = Annotated[Optional[Union[str, int]], Field(
    description="可选幂等键（同请求重试传同一把键防重落；失效后须换新键）。"
                "省略时按内容自动去重：10 分钟内同内容重提拿回同一张提案。"
                "若同一把键配了另一份内容不同的请求，服务端会自动按新内容换一把新键并"
                "返回新提案（notes 给出新键与旧提案状态），不要再用旧键重试")]

#: 省略幂等键时「同内容算同一次请求」的时间窗。
#:
#: **为什么要自动去重。** 两个提案工具都标了 ``idempotentHint=true``，客户端据此
#: 可能自动重试；从前省略键时服务端每次发一把随机键，网络抖一下就落两张提案
#: （账务动作免验证时就是真执行两遍）。现在省略键时按「令牌 + 请求内容摘要」
#: 派生键：窗口内同内容重提拿回原来那张。
#:
#: **为什么要有窗口、而不是永久按内容去重。** 「结账 → 反结账 → 再结账」这种
#: 内容完全相同的合法重复，过了窗口就该真的再执行一次；窗口内撞上时回执的
#: notes 会明说「这是先前那次的结果」，要再执行一次就显式传一把新键。
AUTO_KEY_WINDOW_SECONDS = 600


def _auto_idempotency_key(tc, digest: str) -> tuple[str, bool]:
    """省略幂等键时派生一把：``(键, 是否沿用了窗口内的旧键)``。

    键形如 ``auto-<摘要前 40 位>-<秒级时间戳>-<6 位随机>``。窗口内找到同令牌、同摘要前缀
    的最近一张提案就沿用它的键（领域层随后按键拿回那张提案）；找不到或已过窗口
    就发一把新键 —— 时间戳加随机尾巴保证过窗后的重提不撞唯一约束（同一秒内
    也不撞）。
    """
    from datetime import datetime, timezone

    from sqlalchemy import select

    from app.models.mcp_proposal import McpProposal

    prefix = f"auto-{digest[:40]}-"
    now = datetime.now(timezone.utc)
    token_id = getattr(tc.principal, "token_id", None)
    if token_id is not None:
        row = tc.db.execute(
            select(McpProposal.idempotency_key, McpProposal.created_at)
            .where(McpProposal.source_token_id == token_id,
                   McpProposal.idempotency_key.like(f"{prefix}%"))
            .order_by(McpProposal.created_at.desc())
            .limit(1)).first()
        if row is not None and row.created_at is not None:
            created = row.created_at
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if (now - created).total_seconds() <= AUTO_KEY_WINDOW_SECONDS:
                return row.idempotency_key, True
    return f"{prefix}{int(now.timestamp())}-{secrets.token_hex(3)}", False


_REUSED_NOTE = (
    "未传 idempotency_key，且 10 分钟内已提交过内容完全相同的请求：这里返回的是**先前那次**的"
    "提案/回执，没有再生成或再执行一次。若确实要再提交一份相同内容，请显式传一把新的 idempotency_key。"
)

_DESC_PROPOSE = (
    "提交待人工审核的凭证变更提案（合并 create_voucher / update_voucher / delete_voucher，"
    "最多 500 个动作、最多 5000 条分录；支持跨年批量，year/period 可选作范围守卫）。"
    "返回时**尚未**保存任何业务数据，须本人复核密码确认；确认后保存为**未锁定**状态（不触发实际付款）。"
    "entries 每条 {subject_id(末级), direction(DEBIT/CREDIT), amount(两位小数字符串或数字), summary, aux_ref?}；"
    "修改时 remark 不给就**沿用原值**，update/delete 须带 voucher_id + expected_version；已锁定 POSTED 凭证须先反记账解锁。"
    "同请求重试用同一 idempotency_key，失效后换新键；同一把键配了另一份内容不同的请求时，"
    "服务端自动按新内容换一把新键并新建提案（notes 给出新键与旧提案状态），不要再用旧键重试。"
)

_DESC_GET = (
    "查单张提案状态与回执（传 proposal_id）或列本人近期提案摘要（省略 proposal_id，可按 book/status 筛）。"
    "PENDING/REJECTED/EXPIRED/STALE 时业务数据**未变**；APPLIED 区分 executed_directly=true（免验证已直接落库）"
    "与 false（人工复核后落库）。本工具只读、不受幂等键约束；提交提案时网络不明才用原 idempotency_key 重提，提案已失效须换新键。"
)


def _proposal_api():
    """取提案领域层（``app.accounting.mcp_proposals``）。

    **延迟导入**：提案领域层与 MCP 是并行的两块。延迟导入让「领域层还没
    落地」只影响提案入口，而不是让整个 MCP 服务（连同只读工具）
    一起起不来。
    """
    from app.accounting import mcp_proposals

    return mcp_proposals


def _accounting_api():
    """取第二阶段动作领域层（``app.accounting.mcp_actions``）。延迟导入同上。"""
    from app.accounting import mcp_actions

    return mcp_actions


def _rekey_notes(proposal: dict) -> list[str]:
    """同键异内容被服务端自动换键时，第一条就告诉 agent 该用哪把键。

    **为什么必须写在最前面、还要点名旧键和新键。** 笨 agent 卡死的根因是
    它一直拿旧键重试；只回一张新提案、不告诉它「旧键已属于另一份内容」，
    它下一次仍会传旧键。这里把旧提案当前状态也带上，agent 才能如实告诉
    用户旧提案还活着没有。
    """
    info = proposal.get("rekeyed_from") or {}
    if not info:
        return []
    old_key = str(info.get("idempotency_key") or "")
    new_key = str(info.get("new_idempotency_key")
                  or proposal.get("idempotency_key") or "")
    old_pid = str(info.get("proposal_id") or "")
    old_status = str(info.get("status") or "未知")
    status = str(proposal.get("status") or "")
    executed_directly = bool(proposal.get("executed_directly"))
    if info.get("created_new_proposal"):
        if executed_directly:
            action = f"已按本次内容自动换用新键「{new_key}」并直接执行落库"
        else:
            action = f"已按本次内容自动换用新键「{new_key}」并生成下面这张新提案"
    else:
        if executed_directly:
            action = (f"已按本次内容自动换用新键「{new_key}」，返回的是这份内容"
                      "此前已直接执行的回执（没有重复执行）")
        else:
            action = (f"已按本次内容自动换用新键「{new_key}」，返回的是这份内容"
                      "对应的提案（没有重复新建）")
    # 拿回来的提案本身已经失效/被驳回/不可确认时，不能再叫 agent「后续重试请用新键」，
    # 否则会与紧跟着那条「请更换一个新的 idempotency_key」直接打架。
    usable = status == "APPLIED" or (
        status == "PENDING" and proposal.get("can_confirm") is not False)
    if usable:
        guidance = (f"**不要再用旧键「{old_key}」重试**；"
                    f"后续重试本次请求请用新键「{new_key}」（同键同内容会返回同一份结果）。")
    else:
        guidance = (f"**不要再用旧键「{old_key}」重试**；"
                    f"这份内容对应的提案（键「{new_key}」）当前状态为 {status or '不可用'}，"
                    "如需重新提交请更换一把全新的 idempotency_key。")
    return [
        f"⚠ 你传入的 idempotency_key「{old_key}」此前已用于另一份**内容不同**的提案"
        f"（提案 {old_pid}，当前状态 {old_status}；旧提案没有被修改或续期）。"
        f"{action}。{guidance}",
    ]


def _notes(proposal: dict) -> list[str]:
    """出参里的话。**核心是三件不能被误读的事。**

    1. 这张提案**执行了没有**（PENDING 才是「业务数据还没变」）；
    2. 确认后保存的凭证默认为未锁定状态（可继续修改或删除，且不触发实际付款）；
    3. 重试要用**同一个**幂等键（已过期/驳回/失效则必须换新键重提）。
    """
    status = str(proposal.get("status") or "")
    rekeyed = bool(proposal.get("rekeyed_from"))
    if status == "PENDING":
        if proposal.get("can_confirm") is False and proposal.get("blocked_reason"):
            notes = [
                f"这张待审提案当前**不可确认**（{proposal['blocked_reason']}），"
                "尚未保存任何业务数据。请解决阻塞原因后换一把新的 idempotency_key 重新提交。",
            ]
        else:
            notes = [
                "这是一张**待人工审核的提案**：**尚未保存任何业务数据** —— "
                "凭证、分录、凭证编号、占用与余额全都还是原样。",
                "请把 review_url 交给用户，由**令牌绑定的本人**登录后打开、"
                "左右对照原值与拟保存值、复核密码后确认；"
                "确认后凭证保存为未锁定状态（可继续修改或删除，且不会触发实际付款）。",
            ]
    elif status == "APPLIED":
        notes = [
            "这张提案**已经执行**：业务数据已保存（凭证为未锁定状态，可继续修改或删除），"
            "result 里是实际保存的凭证快照。",
        ]
    elif status == "REJECTED":
        notes = [
            "这张提案**已被本人驳回**，不可确认，业务数据未变。"
            "若要重新提交，请更换一个新的 idempotency_key。",
        ]
    else:
        notes = [
            f"这张提案当前状态是 {status or '未知'}，**不可执行**，业务数据未变。"
            "若要重新提交，请更换一个新的 idempotency_key（不要把这张失效链接再发给用户）。",
        ]
    for warning in (proposal.get("order_warnings") or []):
        notes.append(f"号序提醒：{warning}")
    # **只有这张提案还能用的时候，才说「用同一个键重试」。**
    #
    # 从前这句是无条件追加的，于是在 EXPIRED / REJECTED / STALE 这些状态下
    # 与**上面刚说过**的「请更换一个新的 idempotency_key」直接打架：agent
    # 两条都读了，不知道该用哪个键。实测同键重试一张过期提案，拿回来的仍是
    # 那张 EXPIRED 的老提案（status=EXPIRED、can_confirm=false）——
    # 照着「用同一个键」重试一百次也还是这张死提案。
    #
    # 自动换键过的提案也不追加这句：这里的「同一个键」指的是**旧键**，而
    # 旧键属于另一份内容；该用哪把键由 ``_rekey_notes`` 点名（新键）。
    if status == "PENDING" and not rekeyed:
        notes.append(
            "同一个请求重试请**用同一个 idempotency_key**：它会返回同一张提案；"
            "换键会被当成另一批业务（会真的落两次）。")
    omitted = int(proposal.get("operations_truncated") or 0)
    if omitted:
        shown = len(proposal.get("operations") or [])
        notes.append(
            f"这份提案共 {shown + omitted} 个动作，这里只内联前 {shown} 条；"
            "完整的逐条对照在审核页里（review_url），不需要自己重算。")
    omitted_rows = int(proposal.get("result_truncated") or 0)
    if omitted_rows:
        notes.append(
            f"执行回执共 {len(proposal.get('result') or []) + omitted_rows} 条，"
            f"这里只内联前 {len(proposal.get('result') or [])} 条。")
    return _rekey_notes(proposal) + notes


# --------------------------------------------------------------------- 账务动作写法归一
#
# 与凭证分录同一条原则：只改写意思唯一的写法，改不了的原样交给领域模型报错。
# 账务动作里免验证的会**当场执行**，所以这里刻意不猜「delete」这类可能指凭证
# 也可能指科目的动作名，也不替调用方补任何会改变执行对象的字段。

_ACTION_ALIASES = {
    "post": "post_vouchers", "post_voucher": "post_vouchers",
    "unpost": "unpost_vouchers", "unpost_voucher": "unpost_vouchers",
    "organize": "organize_vouchers", "organize_voucher": "organize_vouchers",
    "carry_forward": "carry_forward_profit",
    "close": "close_period", "unclose": "unclose_period", "reopen_period": "unclose_period",
    "delete_vouchers": "delete_voucher",
}
_CATEGORY_ALIASES = {
    "资产": "ASSET", "资产类": "ASSET", "负债": "LIABILITY", "负债类": "LIABILITY",
    "所有者权益": "EQUITY", "所有者权益类": "EQUITY", "权益": "EQUITY", "权益类": "EQUITY",
    "净资产": "EQUITY", "净资产类": "EQUITY",
    "成本": "COST", "成本类": "COST", "损益": "PROFIT", "损益类": "PROFIT",
}
_SUBJECT_ACTIONS = ("create_subject", "rename_subject", "recode_subject", "delete_subject")


def _normalize_accounting_operations(db, book_id: int, operations: list[Any]) -> list[Any]:
    """账务动作里意思唯一的写法 → 领域模型认的标准写法。

    * ``action`` 简写（``post``/``close``/``organize``…）→ 全名；
    * ``period``/``month`` → ``period_code``，``2026/09`` → ``2026-09``；
    * 科目类别写中文或小写（``损益``/``profit``）→ ``PROFIT`` 等；方向 ``借``/``贷`` → ``DEBIT``/``CREDIT``；
    * 科目动作用 ``subject_code``/``parent_code`` 代替 id → 按 ``year`` 的科目表解析；
    * 科目动作没给 ``year`` 但给了 ``subject_id``/``parent_id`` → 取该科目所在年度
      （科目 id 只属于一个年度的科目表，所以这是唯一的）。
    """
    from sqlalchemy import select

    from app.models import Subject

    out: list[Any] = []
    for idx, op in enumerate(operations, start=1):
        if not isinstance(op, dict):
            out.append(op)
            continue
        op = dict(op)
        action = op.get("action")
        if isinstance(action, str):
            key = action.strip().lower()
            op["action"] = _ACTION_ALIASES.get(key, key)
        for alias in ("period", "month"):
            if alias in op and "period_code" not in op:
                op["period_code"] = op.pop(alias)
        if isinstance(op.get("period_code"), str):
            op["period_code"] = normalize_period(op["period_code"])
        if op.get("action") in _SUBJECT_ACTIONS:
            cat = op.get("category")
            if isinstance(cat, str):
                c = cat.strip()
                op["category"] = _CATEGORY_ALIASES.get(c, c.upper() if c.upper() in (
                    "ASSET", "LIABILITY", "EQUITY", "COST", "PROFIT") else cat)
            if isinstance(op.get("direction"), str):
                op["direction"] = normalize_direction(op["direction"])
            if op.get("year") is None:
                ref_id = op.get("subject_id") or op.get("parent_id")
                if isinstance(ref_id, int) or (isinstance(ref_id, str) and ref_id.isdigit()):
                    year = db.scalar(select(Subject.year).where(
                        Subject.book_id == book_id, Subject.id == int(ref_id)))
                    if year is not None:
                        op["year"] = year
            year = op.get("year")
            for code_key, id_key in (("subject_code", "subject_id"), ("parent_code", "parent_id")):
                code = op.get(code_key)
                if code is None:
                    continue
                if not isinstance(year, int):
                    raise McpBadRequest(
                        f"第 {idx} 个动作用 {code_key} 指定科目时必须同时给 year"
                        "（科目表每年一份，同一编码在不同年度是不同的科目）")
                text = str(code).strip()
                sid = db.scalar(select(Subject.id).where(
                    Subject.book_id == book_id, Subject.year == year, Subject.code == text))
                if sid is None:
                    raise McpBadRequest(
                        f"第 {idx} 个动作：科目编码 {text} 在 {year} 年科目表里找不到",
                        detail={"next": [{"tool": "find_subjects",
                                          "arguments": {"book": book_id, "keyword": text},
                                          "why": f"查 {text} 对应的科目"}]})
                if op.get(id_key) not in (None, sid):
                    raise McpBadRequest(
                        f"第 {idx} 个动作：{id_key}={op.get(id_key)} 与 {code_key}={text!r}"
                        f"（{year} 年科目表里是 id={sid}）指的不是同一个科目，只传其中一个")
                op.pop(code_key)
                op[id_key] = sid
        out.append(op)
    return out


@mcp_tool(name="propose_voucher_changes", description=_DESC_PROPOSE)
def propose_voucher_changes(
    ctx: Context,
    book: BookRef,
    operations: Annotated[list[dict[str, Any]], Field(
        description=(
            f"动作列表（1~500 个），按 action 分支：{_ACTION_CREATE}/{_ACTION_UPDATE}/{_ACTION_DELETE}；"
            "amount 为两位小数（字符串或数字），subject_id 须为末级科目；修改时 remark 不给就沿用原值。"
        ),
        max_length=500,
        json_schema_extra=items_override(voucher_operation_schema),
    )],
    reason: Annotated[str, Field(description="变更依据（1~500 字）", min_length=1, max_length=500)],
    idempotency_key: IdempotencyKey = None,
    year: Annotated[Optional[int], Field(description="可选年度范围守卫", ge=1900, le=9999)] = None,
    period: Annotated[Optional[str], Field(description="可选单月范围守卫 YYYY-MM", min_length=7, max_length=7)] = None,
) -> ProposalResult:
    tc = current_tool_context(ctx)
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError("MCP 受控写入已被紧急关闭")
    if not settings.mcp_write_proposals_enabled:
        raise McpForbiddenError("MCP 受控写入功能已关闭")
    require_propose_capability(tc.db, tc.principal)
    if not operations:
        raise McpBadRequest("operations 至少包含 1 个动作")
    if period is not None:
        matched = _PERIOD_RE.match(period.strip())
        if (not matched
                or not ACCOUNTING_YEAR_MIN <= int(matched.group(1)) <= ACCOUNTING_YEAR_MAX):
            raise McpBadRequest(
                f"period 必须是 YYYY-MM，且在 {ACCOUNTING_YEAR_MIN} 到 "
                f"{ACCOUNTING_YEAR_MAX} 年之间（如 2026-08）")
    resolved_book = resolve_book(tc, book)
    book_id = resolved_book.id
    operations = _normalize_operations(tc.db, book_id, operations)
    api = _proposal_api()
    payload = api.ProposalIn(
        book_id=book_id,
        year=year,
        period_code=(period.strip() if period is not None else None),
        idempotency_key=(str(idempotency_key) if idempotency_key is not None else "auto"),
        reason=reason,
        operations=operations,
    )
    reused = False
    if idempotency_key is None:
        key, reused = _auto_idempotency_key(tc, api._request_digest(payload))
        payload = payload.model_copy(update={"idempotency_key": key})
    tc.release_db()
    proposal = api.create_proposal(tc.principal, payload)
    tc.count(len(operations))
    notes = _notes(proposal)
    if reused:
        notes = [_REUSED_NOTE, *notes]
    return envelope(ProposalResult, caliber="proposal",
                    notes=notes, proposal=proposal)


@mcp_tool(name="get_change_proposal", description=_DESC_GET)
def get_change_proposal(
    ctx: Context,
    proposal_id: Annotated[Optional[str], Field(description="提案号（不传列出本人近期提案摘要）", min_length=1, max_length=128)] = None,
    book: OptionalBookRef = None,
    status: Annotated[Optional[str], Field(description="列表筛选状态：PENDING/APPLIED/REJECTED/STALE/EXPIRED/REVOKED/ALL")] = None,
    limit: Annotated[int, Field(description="列表最多返回条数（默认 20，上限 50）", ge=1, le=50)] = 20,
) -> ProposalResult:
    tc = current_tool_context(ctx)
    api = _proposal_api()
    if proposal_id:
        tc.release_db()
        proposal = api.read_proposal(tc.principal, proposal_id)
        return envelope(ProposalResult, caliber="proposal",
                        notes=_notes_for(proposal), proposal=proposal)
    book_id = resolve_book(tc, book).id if book is not None else None
    tc.release_db()
    items = api.list_my_proposals(
        tc.principal, book_id=book_id, status=status, limit=limit)
    tc.count(len(items))
    return envelope(ProposalResult, caliber="proposal", notes=[], items=items)


_DESC_ACCOUNTING = (
    "提交账务变更（最多 20 个同族动作）：delete_voucher / create_subject / rename_subject / recode_subject / "
    "delete_subject / post_vouchers / unpost_vouchers（回执带最新 version）/ organize_vouchers / "
    "carry_forward_profit / close_period / unclose_period。"
    "结局由服务端按密码策略决定（requires_password）：免验证动作当场**直接执行**并落库（status=APPLIED，无 review_url）；"
    "需验证动作（删凭证、有余额科目改名、超 2 个月整理）仅生成待审提案（status=PENDING + review_url，业务未变）。"
    "同请求重试传同一 idempotency_key；同一把键配了另一份内容不同的请求时，服务端自动按新内容换一把新键并"
    "新建提案（notes 给出新键与旧提案状态），不要再用旧键重试。"
)


def _notes_accounting(proposal: dict) -> list[str]:
    status = str(proposal.get("status") or "")
    rekeyed = bool(proposal.get("rekeyed_from"))
    if proposal.get("executed_directly"):
        notes = [
            "这次改动**已经直接执行并落库**：该动作按服务端规则免身份验证，"
            "**没有等用户确认，也没有审核链接**。result 里是逐动作的实际回执。",
        ]
        # 自动换键过的提案由 ``_rekey_notes`` 点名「用新键」；这里再说
        # 「用同一个 idempotency_key」会被读成旧键，两条打架。
        if not rekeyed:
            notes.append(
                "同一个请求重试请用同一个 idempotency_key（拿到的是同一份回执，"
                "不会执行第二次）。")
        return _rekey_notes(proposal) + notes
    if status == "PENDING":
        if proposal.get("can_confirm") is False and proposal.get("blocked_reason"):
            notes = [
                f"这张待审账务变更提案当前**不可确认**（{proposal['blocked_reason']}），"
                "尚未保存任何业务数据。请更换新的 idempotency_key 重新提交。",
            ]
        else:
            notes = [
                "这是一张**待人工审核的账务变更提案**：尚未保存任何业务数据。",
                "请把 review_url 交给用户本人登录后审核、复核当前密码后确认；"
                "确认后才会落库。",
            ]
    elif status == "APPLIED":
        notes = ["这张提案已经执行，result 里是逐动作的实际回执。"]
    elif status == "REJECTED":
        notes = [
            "这张提案已被本人驳回，不可确认，业务数据未变。"
            "若要重新提交，请更换一个新的 idempotency_key。",
        ]
    else:
        notes = [
            f"这张提案当前状态是 {status or '未知'}，不可执行，业务数据未变。"
            "若要重新提交，请更换一个新的 idempotency_key（不要把这张失效链接再发给用户）。",
        ]
    # **只有这张提案还能用的时候，才说「用同一个键重试」**（理由与
    # :func:`_notes` 同一份）：无条件追加会与上面刚说过的「换新键」直接打架。
    if status == "PENDING" and not rekeyed:
        notes.append("同一个请求重试请用同一个 idempotency_key。")
    return _rekey_notes(proposal) + notes


def _notes_for(proposal: dict) -> list[str]:
    """按提案格式给话。

    **首期与第二阶段对「已执行」的说法完全不同**：首期保存的是**未记账**
    凭证，第二期可能已经**记账、结转、结账**了。拿错一套话就是在骗用户。
    """
    if int(proposal.get("format_version") or 1) >= 2:
        return _notes_accounting(proposal)
    return _notes(proposal)


@mcp_tool(name="propose_accounting_changes", description=_DESC_ACCOUNTING)
def propose_accounting_changes(
    ctx: Context,
    book: BookRef,
    operations: Annotated[list[dict[str, Any]], Field(
        description="同族动作列表（最多 20 个，按 action 分支；一份提案只能是同一族动作）。",
        min_length=1, max_length=20,
        json_schema_extra=items_override(accounting_operation_schema),
    )],
    reason: Annotated[str, Field(description="变更依据（1~500 字）", min_length=1, max_length=500)],
    idempotency_key: IdempotencyKey = None,
) -> ProposalResult:
    tc = current_tool_context(ctx)
    if settings.mcp_proposals_kill_switch:
        raise McpForbiddenError("MCP 受控写入已被紧急关闭")
    if not settings.mcp_accounting_proposals_enabled:
        raise McpForbiddenError("MCP 账务变更提案功能已关闭")
    require_accounting_propose_capability(tc.db, tc.principal)
    resolved_book = resolve_book(tc, book)
    book_id = resolved_book.id
    operations = _normalize_accounting_operations(tc.db, book_id, operations)
    api = _accounting_api()
    payload = api.AccountingProposalIn(
        book_id=book_id,
        idempotency_key=(str(idempotency_key) if idempotency_key is not None else "auto"),
        reason=reason,
        operations=operations,
    )
    reused = False
    if idempotency_key is None:
        key, reused = _auto_idempotency_key(tc, api.request_digest(payload))
        payload = payload.model_copy(update={"idempotency_key": key})
    tc.release_db()
    proposal = api.create_accounting_proposal(tc.principal, payload)
    tc.count(len(operations))
    notes = _notes_accounting(proposal)
    if reused:
        notes = [_REUSED_NOTE, *notes]
    return envelope(ProposalResult, caliber="proposal",
                    notes=notes, proposal=proposal)


def register(server) -> None:
    """把这一组工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（装饰器上的常量）—— 不在这里另写一份。
    """
    add_proposal_tool(
        server, propose_voucher_changes,
        name=propose_voucher_changes.__name__, title="提交凭证修改提案",
    )
    add_proposal_tool(
        server, propose_accounting_changes,
        name=propose_accounting_changes.__name__, title="提交账务变更",
    )
    # 查提案是纯读（只读提案行、按本人收敛），按只读注解注册。
    add_readonly_tool(server, get_change_proposal,
                      name=get_change_proposal.__name__, title="查提案状态")


__all__ = ["get_change_proposal", "propose_accounting_changes",
           "propose_voucher_changes", "register"]
