"""MCP 受控写入：提案的冻结、查询与网页确认执行。

**一条铁律：MCP 只能提案，执行只属于用户本人的 Web 会话。**

* ``create_proposal`` / ``read_proposal`` 是公开给 MCP 的两个函数。它们各自
  开**独立 Session / 事务**，绝不从 MCP 的只读 ``tool_context`` 里提交，
  也绝不执行任何业务写。
* ``execute_proposal`` / ``reject_proposal`` 只由 ``api/mcp_proposals.py``
  调用 —— 调用方必须先完成登录、本人、账套写权限与**当前密码复核**。

**冻结的是服务端规范化后的「拟保存值」，不是 AI 的原始输入。** 确认时执行的
是 ``operations[].after``（已冻结、已量化、已校验），因此不存在「确认一份
预览、执行另一份载荷」的缝。

**执行时的锁序**与现有写路径一致：提案行 → 发票批次 → 期间 → 按固定顺序的凭证 →
科目依赖（``FOR SHARE``）。科目那一步不是装饰：新增子科目会把一个末级科目
变成非末级，而真实的科目写路径（``api/subjects.py::_sync_leaf_flags``）
必须在同一事务里 ``UPDATE`` 父行才能通过库层的延迟触发器
（``trg_subject_leaf_parent_guard``）—— 于是 ``FOR SHARE`` 挡住的是那次
``UPDATE``，正是我们要的互斥点。
"""
from __future__ import annotations

import json
import logging
import re
import secrets
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Annotated, Any, Literal, Optional

from pydantic import (BaseModel, BeforeValidator, ConfigDict, Field,
                      field_validator, model_validator)
from sqlalchemy import and_, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.accounting import archive
from app.accounting import organize as svc_organize
from app.accounting.audit_helper import log, voucher_snapshot
from app.accounting.entry_fields import aux_ref_of
from app.accounting.proposal_fields import (int_or_none, object_count_of,
                                             object_list_of, object_of,
                                             operation_views_of,
                                             optional_object_of,
                                             proposal_payload_problem,
                                             text_list_of)
from app.accounting.util import amount_text, constraint_name, find_period, money
from app.accounting.vouchers import (create_voucher,
                                     delete_vouchers_after_checks,
                                     lock_vouchers_for_update,
                                     preview_delete_vouchers,
                                     release_invalid_bank_links,
                                     update_voucher, validate_new_voucher,
                                     version_token, _validate_entries,
                                     VoucherNumberAllocator)
from app.core.accounting_years import (
    ACCOUNTING_YEAR_MAX,
    ACCOUNTING_YEAR_MIN,
)
from app.core.config import settings
from app.core.db import SessionLocal, begin_repeatable_read
from app.core.deps import DB_INT_MAX, is_read_only, normalize_role
from app.core.idempotency import request_hash
from app.core.text_clean import scrub_control_chars
from app.mcp import auth as mcp_auth
from app.mcp.artifacts import is_trusted_base
from app.mcp.errors import (McpBadRequest, McpForbiddenError, McpNotFoundError,
                            McpError)
from app.mcp.params import unwrap_item, unwrap_item_list
from app.models import (Book, McpProposal, McpToken, Period, Subject, SysUser,
                        UserBook, Voucher)
from app.models.bankstatement import BankStatementRow
from app.models.invoice import InvoiceRecord
from app.models.mcp_proposal import (PROPOSAL_FORMAT_VERSION, PROPOSAL_STATUSES,
                                     STATUS_APPLIED, STATUS_EXPIRED,
                                     STATUS_PENDING, STATUS_REJECTED,
                                     STATUS_REVOKED, STATUS_STALE)

log_ = logging.getLogger("cwq.mcp_proposals")

_PROPOSAL_KEY_UNIQUE = "uq_mcp_proposal_token_key"


def _is_proposal_key_conflict(exc: IntegrityError) -> bool:
    """只有提案幂等键的唯一约束才能走「取回先落地那份」的兜底。"""
    name = constraint_name(exc)
    return name == _PROPOSAL_KEY_UNIQUE or (
        not name and _PROPOSAL_KEY_UNIQUE in str(getattr(exc, "orig", exc))
    )

#: 一份提案的硬上限（方案 §3.1）。凭证提案按**一个会计年度**成批提交：
#: 上限要能装下一年里分散在各个月的凭证，否则 agent 只能按月份拆成几十张。
#: ``MAX_OPERATIONS`` 仍是第二阶段账务变更提案（``mcp_actions``）的上限。
MAX_OPERATIONS = 20
MAX_VOUCHER_OPERATIONS = 500
MAX_ENTRIES = 5000
MAX_PAYLOAD_BYTES = 8 * 1024 * 1024
#: MCP 出参里最多内联多少个动作/回执。审核页走 Web 出参，不受此限。
MAX_INLINE_OPERATIONS = 50

#: 提案有效期（分钟）。是否过期由每次读/确认现场判断，不落库、不靠定时任务。
PROPOSAL_TTL_MINUTES = 30

#: 两条「同内容」提案的提示时间窗。
SIMILAR_WINDOW_DAYS = 7

#: ``YYYY-MM``。
_PERIOD_CODE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def _parse_period_code(value: str) -> tuple[int, int]:
    matched = _PERIOD_CODE.match(value or "")
    if not matched:
        raise ValueError("period_code 必须是 YYYY-MM")
    year, month = int(matched.group(1)), int(matched.group(2))
    if not ACCOUNTING_YEAR_MIN <= year <= ACCOUNTING_YEAR_MAX:
        raise ValueError(
            f"period_code 的年度必须在 {ACCOUNTING_YEAR_MIN} 到 "
            f"{ACCOUNTING_YEAR_MAX} 之间")
    return year, month


# --------------------------------------------------------------------- 错误


class ProposalError(Exception):
    """提案域错误。``status_code`` 给 API 翻成 HTTP，``terminal_status``
    给「永久失效」用一个独立短事务落终态。"""

    status_code = 400
    terminal_status: Optional[str] = None
    code = "invalid"

    def __init__(self, message: str, *, code: str | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class ProposalNotFound(ProposalError):
    status_code = 404
    code = "not_found"


class ProposalForbidden(ProposalError):
    status_code = 403
    code = "forbidden"


class ProposalInvalid(ProposalError):
    status_code = 400


class ProposalConflict(ProposalError):
    status_code = 409
    code = "conflict"


class _RekeyNeeded(Exception):
    """内部信号：同一把幂等键被另一份内容占用，要按本次内容派生新键重来。

    **不是给调用方看的错误。** 入口（``create_proposal`` /
    ``create_accounting_proposal``）捕获它后换键重试；只有连续重试仍撞键
    才退回 :class:`ProposalConflict`。刻意不继承 ``ProposalError`` ——
    否则会被外层 ``except ProposalError`` 当成业务拒绝直接回给 agent，
    兜底就失效了。
    """

    def __init__(self, *, old_proposal_id: Optional[str], old_key: str,
                 new_key: str):
        super().__init__(new_key)
        self.old_proposal_id = old_proposal_id
        self.old_key = old_key
        self.new_key = new_key


class ProposalStale(ProposalConflict):
    """依赖变了（凭证/科目/期间/权限）：终态 STALE，必须重提。"""

    code = "stale"
    terminal_status = STATUS_STALE


class ProposalRevoked(ProposalConflict):
    """来源令牌失效或能力关闭：终态 REVOKED。"""

    code = "revoked"
    terminal_status = STATUS_REVOKED


# --------------------------------------------------------------------- 入参


class ProposalEntryIn(BaseModel):
    """一条拟保存分录。**严格拒绝额外字段。**"""

    model_config = ConfigDict(extra="forbid")

    subject_id: int = Field(ge=1, le=DB_INT_MAX)
    direction: Literal["DEBIT", "CREDIT"]
    #: 两位小数的金额（如 ``"1200.00"``）。负数 = 红字。
    #: **字符串或数字都行** —— 客户端会把数字样字符串转成 JSON 数字，
    #: 只认字符串会让每一笔金额都被拒（见 ``util.amount_text``）。
    amount: str
    summary: str = ""
    #: 辅助核算引用（可选）。带辅助核算的凭证修改时不传会尝试无歧义继承原值，
    #: 避免静默清空；也可显式传入字典更新或传 ``{}`` 显式清空。
    aux_ref: Annotated[Optional[dict[str, Any]], BeforeValidator(unwrap_item)] = None

    @field_validator("amount", mode="before")
    @classmethod
    def _normalize_amount(cls, value):
        """把字符串与数字**归一成两位小数的字符串**（规矩见 ``util.amount_text``）。"""
        return amount_text(value)


class ProposalOperationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["create_voucher", "update_voucher", "delete_voucher"]
    #: 修改/删除时必须给；新增时**必须为空**（不允许夹带身份/对象）。
    voucher_id: Optional[int] = Field(default=None, ge=1, le=DB_INT_MAX)
    #: 修改/删除时的乐观锁令牌（``accounting.vouchers.version_token``）。
    expected_version: Optional[str] = Field(default=None, max_length=64)
    #: 新增/修改必填；删除时必须为空。
    voucher_date: Optional[date] = None
    #: 通道层兼容：有的客户端会把嵌套数组包成 ``{"item": [...]}``（单元素
    #: 还会先压成标量）。见 ``app/mcp/params.py``。
    entries: Annotated[Optional[list[ProposalEntryIn]],
                       BeforeValidator(unwrap_item_list)] = None
    #: **不给就沿用原值**（修改时）——「只改金额」不该顺手把备注清空。
    #: 要显式清空备注就传空串。
    remark: Optional[str] = None
    #: 附单据张数**不接受 AI 指定**（``extra="forbid"`` 会挡住）：审核页不展示
    #: 这个字段，能改就等于确认一份没看过的内容。新增记 0，修改沿用原值。

    @model_validator(mode="after")
    def _check_action_shape(self):
        if self.action == "delete_voucher":
            if self.voucher_id is None or self.expected_version is None:
                raise ValueError(
                    "delete_voucher 必须同时给出 voucher_id 与 expected_version")
            if (self.voucher_date is not None or self.entries is not None
                    or self.remark is not None):
                raise ValueError(
                    "delete_voucher 只需给出 voucher_id 与 expected_version，"
                    "不能携带 voucher_date / entries / remark")
        elif self.action == "update_voucher":
            if self.voucher_id is None or self.expected_version is None:
                raise ValueError(
                    "update_voucher 必须同时给出 voucher_id 与 expected_version")
            if self.voucher_date is None or not self.entries:
                raise ValueError(
                    "update_voucher 必须给出 voucher_date 与至少一条 entries")
            if len(self.entries) > 500:
                raise ValueError("单张凭证最多 500 条分录")
        else:
            if self.voucher_id is not None or self.expected_version is not None:
                raise ValueError(
                    "create_voucher 不能携带 voucher_id / expected_version")
            if self.voucher_date is None or not self.entries:
                raise ValueError(
                    "create_voucher 必须给出 voucher_date 与至少一条 entries")
            if len(self.entries) > 500:
                raise ValueError("单张凭证最多 500 条分录")
        return self


class ProposalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    book_id: int = Field(ge=1, le=DB_INT_MAX)
    #: 提案范围**均可省略**：都不给时按每条操作的日期（或原凭证所在期）自动落期，
    #: **支持跨年度**批量修改；显式给 ``year`` / ``period_code`` 时仍作为范围守卫。
    year: Optional[int] = Field(
        default=None, ge=ACCOUNTING_YEAR_MIN, le=ACCOUNTING_YEAR_MAX)
    period_code: Optional[str] = Field(default=None, max_length=16)
    idempotency_key: str = Field(min_length=1, max_length=128)
    reason: str = ""
    operations: list[ProposalOperationIn] = Field(
        min_length=1, max_length=MAX_VOUCHER_OPERATIONS)

    @model_validator(mode="before")
    @classmethod
    def _check_raw_size(cls, data):
        """在把 JSON 逐条构造成模型**之前**先看条数。"""
        if not isinstance(data, dict):
            return data
        operations = data.get("operations")
        if isinstance(operations, list):
            if len(operations) > MAX_VOUCHER_OPERATIONS:
                raise ValueError(
                    f"一份提案最多 {MAX_VOUCHER_OPERATIONS} 个动作"
                    f"（当前 {len(operations)} 个）")
            entries = sum(
                len(op.get("entries"))
                for op in operations
                if isinstance(op, dict) and isinstance(op.get("entries"), list)
            )
            if entries > MAX_ENTRIES:
                raise ValueError(
                    f"一份提案合计最多 {MAX_ENTRIES} 条分录（当前 {entries} 条）")
        return data

    @model_validator(mode="after")
    def _check_scope(self):
        if self.period_code:
            period_year, _month = _parse_period_code(self.period_code)
            if self.year is not None and period_year != self.year:
                raise ValueError(
                    f"period_code {self.period_code} 不在会计年度 {self.year} 里")
        return self


# --------------------------------------------------------------------- 工具


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def _iso(value) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), default=str)


def _entry_digest_dict(entry: ProposalEntryIn) -> dict:
    out = {
        "subject_id": entry.subject_id,
        "direction": entry.direction,
        "amount": entry.amount,
        "summary": entry.summary,
    }
    if entry.aux_ref is not None:
        out["aux_ref"] = entry.aux_ref
    return out


def _request_digest(payload: ProposalIn) -> str:
    """请求体本身的摘要（**不读库**）：判「同一把幂等键配的是不是同一份内容」。

    摘要口径与 ``app/core/idempotency.py::request_hash`` 同一份 ——
    两处各算一遍，早晚会在「加一个字段」上分叉。
    """
    ops_body = []
    for op in payload.operations:
        item: dict[str, Any] = {
            "action": op.action,
            "voucher_id": op.voucher_id,
            "expected_version": op.expected_version,
            "voucher_date": op.voucher_date,
            "entries": ([_entry_digest_dict(e) for e in op.entries]
                        if op.entries is not None else None),
            "remark": op.remark,
        }
        ops_body.append(item)
    body = {
        "format_version": PROPOSAL_FORMAT_VERSION,
        "book_id": payload.book_id,
        "period_code": payload.period_code,
        "reason": payload.reason,
        "operations": ops_body,
    }
    # 只有年度提案才加这个键：单月提案的摘要与加 year 之前**逐字节相同**，
    # 30 分钟内用同一把幂等键重试的旧提案不会因为升级而误报冲突。
    if payload.year is not None:
        body["year"] = payload.year
    return request_hash(body)


def _entry_aux(entry) -> dict:
    raw = (entry.get("aux_ref") if isinstance(entry, dict)
           else getattr(entry, "aux_ref", None))
    return aux_ref_of(raw)


def _entry_payload(entry: ProposalEntryIn) -> dict:
    return {
        "subject_id": int(entry.subject_id),
        "direction": entry.direction,
        "amount": money(entry.amount),
        # 冻结值必须是**落库值**：``vouchers.py`` 在写库前会洗掉 XML 非法字符，
        # 冻结时不洗，右栏就会与落库值对不上 → 执行时整批撤销。
        "summary": scrub_control_chars(entry.summary or ""),
        "aux_ref": aux_ref_of(entry.aux_ref),
    }


def _resolve_update_aux(orig_entries, new_entries: list[dict],
                        raw_entries: list[ProposalEntryIn]) -> Optional[str]:
    """修改带辅助核算的凭证时：显式传了用传的；未传时尝试无歧义继承原 aux_ref，
    绝不静默清空。无法唯一配对时返回中文错误提示。"""
    orig_sorted = sorted(orig_entries, key=lambda e: int(getattr(e, "line_no", 0) or 0))
    orig_with_aux = [
        (i, entry) for i, entry in enumerate(orig_sorted) if _entry_aux(entry)
    ]
    if not orig_with_aux:
        return None
    if all(raw.aux_ref is not None for raw in raw_entries):
        return None

    used_orig: set[int] = set()
    for j, (new_e, raw_e) in enumerate(zip(new_entries, raw_entries)):
        if raw_e.aux_ref is not None:
            continue
        if j < len(orig_sorted):
            oe = orig_sorted[j]
            if (_entry_aux(oe) and j not in used_orig
                    and oe.subject_id == new_e["subject_id"]
                    and oe.direction == new_e["direction"]):
                new_e["aux_ref"] = _entry_aux(oe)
                used_orig.add(j)
                continue
        cands = [
            i for i, oe in orig_with_aux
            if (i not in used_orig
                and oe.subject_id == new_e["subject_id"]
                and oe.direction == new_e["direction"])
        ]
        new_same = [
            k for k, (ne, re_) in enumerate(zip(new_entries, raw_entries))
            if (re_.aux_ref is None
                and ne["subject_id"] == new_e["subject_id"]
                and ne["direction"] == new_e["direction"])
        ]
        if len(cands) == 1 and len(new_same) == 1:
            idx = cands[0]
            new_e["aux_ref"] = _entry_aux(orig_sorted[idx])
            used_orig.add(idx)

    unmatched = [
        oe for i, oe in orig_with_aux
        if i not in used_orig and any(
            ne["subject_id"] == oe.subject_id and raw.aux_ref is None
            for ne, raw in zip(new_entries, raw_entries)
        )
    ]
    if unmatched:
        return ("原凭证含多条同科目辅助核算分录，无法自动继承 aux_ref，"
                "请在 entries 中显式传入各条分录的 aux_ref")
    return None


def _draft_voucher(book_id: int, period_id: int, voucher_no: Optional[str],
                   voucher_date: date, remark: str, attachments: int) -> Voucher:
    """一个**不入会话**的 Voucher，只为复用 ``voucher_snapshot`` 的会计口径。

    冻结的「拟保存值」与实际执行后的回读快照必须同源 —— 自己另写一份
    合计/排序逻辑，两处迟早会漂移。
    """
    return Voucher(
        book_id=book_id, period_id=period_id, voucher_no=voucher_no,
        voucher_date=voucher_date, status="UNPOSTED", source="MANUAL",
        remark=remark or "", attachments=int(attachments or 0),
    )


def _snapshot(voucher: Voucher, entries, subjects: dict[int, Subject]) -> dict:
    """对外快照：``voucher_snapshot`` 的会计口径 + 科目编码/名称/年度（含非空 aux_ref）。"""
    raw = voucher_snapshot(voucher, entries=entries)
    ordered_entries = sorted(
        list(entries),
        key=lambda e: int(e.get("line_no", 0) if isinstance(e, dict)
                          else getattr(e, "line_no", 0) or 0),
    )
    rows = []
    for idx, row in enumerate(raw["entries"]):
        subject = subjects.get(int(row["subject_id"]))
        item = {
            "line_no": row["line_no"],
            "subject_id": row["subject_id"],
            "subject_code": subject.code if subject else None,
            "subject_name": subject.name if subject else None,
            "subject_year": subject.year if subject else None,
            "direction": row["direction"],
            "amount": row["amount"],     # 已是两位小数字符串，不经过浮点
            "summary": row["summary"],
        }
        aux = _entry_aux(ordered_entries[idx]) if idx < len(ordered_entries) else {}
        if aux:
            item["aux_ref"] = aux
        rows.append(item)
    return {
        "voucher_date": raw["voucher_date"],
        "voucher_no": raw["voucher_no"],
        "status": raw["status"],
        "remark": raw["remark"],
        "attachments": raw["attachments"],
        "debit": raw["debit"],
        "credit": raw["credit"],
        "entries": rows,
    }


def _subject_map(db: Session, subject_ids, *, share_lock: bool = False) -> dict[int, Subject]:
    ids = sorted({int(i) for i in subject_ids})
    if not ids:
        return {}
    stmt = select(Subject).where(Subject.id.in_(ids)).order_by(Subject.id)
    if share_lock:
        # FOR SHARE：不阻止 INSERT 子科目，但新增子科目必须 UPDATE 父行的
        # is_leaf（库层延迟触发器要求），那次 UPDATE 会与本锁互斥。
        stmt = stmt.with_for_update(read=True)
    return {s.id: s for s in db.scalars(stmt).all()}


def _period_of(db: Session, book_id: int, period_code: str) -> Period:
    try:
        year, month = _parse_period_code(period_code)
        # 找期间只有这一份实现（``accounting/util.py::find_period``）：
        # 同一句「不在本账套的会计期间范围内」不该再写一遍。
        return find_period(db, book_id, date(year, month, 1))
    except ValueError as exc:
        raise ProposalInvalid(str(exc)) from exc


def _require_write_role(link: UserBook) -> None:
    if is_read_only(link.role):
        raise ProposalForbidden("当前账套为只读权限，不能提交修改提案")


def _review_base() -> str:
    """审核链接的基址。

    **只认两样东西**：HTTPS 站点，或者**本机**的明文 HTTP。
    判据是共用的那一份（``app.mcp.artifacts.is_trusted_base``）——
    审核链接、大结果链接、管理面拼给手机的接入地址，三处同一把尺子。
    """
    base = (settings.mcp_review_base_url or "").strip().rstrip("/")
    if not base:
        raise ProposalForbidden(
            "服务端未配置 mcp_review_base_url，无法生成审核链接")
    if not is_trusted_base(base):
        raise ProposalForbidden(
            "mcp_review_base_url 必须是 HTTPS 站点根地址（本机 localhost 除外）")
    return base


def _review_url(proposal_id: str, book_id: int) -> str:
    """链接**只定位、不授权**；生成失败时为空串（读接口照常可用）。"""
    try:
        return f"{_review_base()}/#/mcp-review/{proposal_id}?book_id={book_id}"
    except ProposalError:
        return ""


# --------------------------------------------------------------------- 冻结


def _period_order_warnings(db: Session, timeline: list[dict]) -> list[str]:
    """计算改完后各受影响期间是否会出现「号大日期早」的倒序，返回提醒列表（不阻断未记账补录）。

    同批新增凭证会按 ``(period_id, date, index)`` 排好序再依次发号，因此同批倒序传入不会
    产生额外倒序；真正早于本期已有凭证的补录放行（与发票/流水导入一致，未记账草稿本身允许
    倒序补录，记账/结账前统一 ``organize_vouchers(SORT_DATE)`` 整理号序），在这里提醒调用方
    与审核人。
    """
    by_period: dict[int, list[dict]] = {}
    deleted_by_period: dict[int, set[str]] = {}
    moved_out_by_period: dict[int, set[str]] = {}
    for entry in timeline:
        action = entry.get("action")
        source = entry.get("source_period_id")
        target = entry.get("period_id")
        if action == "delete_voucher":
            if source is not None and entry.get("voucher_no"):
                deleted_by_period.setdefault(int(source), set()).add(entry["voucher_no"])
            continue
        if target is not None:
            by_period.setdefault(int(target), []).append(entry)
        if source is not None and target is not None and int(source) != int(target):
            by_period.setdefault(int(source), [])
            if entry.get("voucher_no"):
                moved_out_by_period.setdefault(int(source), set()).add(entry["voucher_no"])
    if not by_period:
        return []
    periods = {
        p.id: p for p in db.scalars(
            select(Period).where(Period.id.in_(by_period)).order_by(Period.ord)).all()
    }
    rows_by_period: dict[int, list[tuple[str, date]]] = {
        period_id: [] for period_id in by_period
    }
    for period_id, voucher_no, voucher_date in db.execute(
        select(Voucher.period_id, Voucher.voucher_no, Voucher.voucher_date)
        .where(Voucher.period_id.in_(by_period))
    ).all():
        rows_by_period[int(period_id)].append((voucher_no, voucher_date))

    warnings: list[str] = []
    for period_id in sorted(by_period, key=lambda pid: periods[pid].ord):
        period = periods[period_id]
        events = by_period[period_id]
        rows = rows_by_period.get(period_id, [])
        removed = deleted_by_period.get(period_id, set()) | moved_out_by_period.get(period_id, set())
        same_period_dates: dict[str, date] = {}
        appended: list[tuple[str, date]] = []
        for event in events:
            source = event.get("source_period_id")
            if source is None:
                appended.append(("本提案新增的凭证", event["date"]))
            elif int(source) == period_id:
                same_period_dates[event["voucher_no"]] = event["date"]
            else:
                appended.append((f"从别期移入的 {event['voucher_no']}", event["date"]))

        seq_rows: list[list] = []
        for no, vdate in rows:
            if no in removed:
                continue
            _prefix, seq = svc_organize.split_no(no)
            if seq <= 0:
                continue
            seq_rows.append([seq, no, same_period_dates.get(no, vdate)])
        top = max((row[0] for row in seq_rows), default=0)
        for i, (label, new_date) in enumerate(appended, start=1):
            seq_rows.append([top + i, label, new_date])
        seq_rows.sort(key=lambda row: row[0])
        prev = None
        for row in seq_rows:
            if prev is not None and row[2] < prev[2]:
                warnings.append(
                    f"{period.code} 期确认后存在日期倒序（{prev[1]} {prev[2]} 之后有更早的 "
                    f"{row[1]} {row[2]}），记账/结账前请执行 organize_vouchers(strategy='SORT_DATE') 整理号序"
                )
                break
            prev = row
    return warnings


def _op_error_prefix(index: int, op: ProposalOperationIn, voucher: Optional[Voucher] = None) -> str:
    if voucher is not None and voucher.voucher_no:
        return f"第 {index} 个动作（{op.action}，凭证 {voucher.voucher_no} / id={op.voucher_id}）"
    if op.voucher_id is not None:
        return f"第 {index} 个动作（{op.action}，voucher_id={op.voucher_id}）"
    if op.voucher_date is not None:
        return f"第 {index} 个动作（{op.action}，日期 {op.voucher_date}）"
    return f"第 {index} 个动作（{op.action}）"


def _format_batch_errors(errors: list[str]) -> str:
    if len(errors) == 1:
        return errors[0]
    cap = 20
    shown = errors[:cap]
    tail = f"\n……另有 {len(errors) - cap} 处错误未列出" if len(errors) > cap else ""
    return f"提案共有 {len(errors)} 处校验未通过，请一并修正后再提交：\n" + "\n".join(
        f"- {msg}" for msg in shown
    ) + tail


def _delete_previews(
    db: Session,
    book_id: int,
    voucher_ids,
) -> tuple[dict[int, dict], dict[int, str]]:
    """批量读取删除预览与各期间联合删除后的断号拦截原因。"""
    ids = sorted({int(voucher_id) for voucher_id in voucher_ids})
    if not ids:
        return {}, {}
    preview = preview_delete_vouchers(db, book_id, ids)
    items = {int(item["id"]): item for item in preview.get("vouchers") or []}
    gap_reasons: dict[int, str] = {}
    impacts = list(preview.get("gap_impact") or [])
    period_ids = sorted({
        int(impact["period_id"]) for impact in impacts
        if impact.get("period_id") is not None
    })
    periods = {
        int(period.id): period
        for period in db.scalars(
            select(Period).where(
                Period.book_id == book_id,
                Period.id.in_(period_ids),
            )
        ).all()
    } if period_ids else {}
    for impact in impacts:
        period_id = int(impact["period_id"])
        period = periods.get(period_id)
        if period is None:
            continue
        reason = svc_organize.delete_blocked_reason_for_impact(period, impact)
        if reason:
            gap_reasons[period_id] = reason
    return items, gap_reasons


def _freeze(db: Session, *, book_id: int, payload: ProposalIn) \
        -> tuple[list[dict], dict, str, dict]:
    """把入参变成**服务端规范化后的冻结载荷**。

    返回 ``(operations, dependencies, preview_digest, scope)``。
    这里只读业务数据，一个字节都不写。

    **一个提案可以覆盖单月、单年，或跨多个会计年度**，并可合并
    ``create_voucher`` / ``update_voucher`` / ``delete_voucher``。
    批量校验一次性收集全部错误并标明动作序号，不再遇第一个错就停。
    """
    single = _period_of(db, book_id, payload.period_code) if payload.period_code else None
    declared_year = payload.year if payload.year is not None else (single.year if single else None)

    total_entries = sum(len(op.entries or []) for op in payload.operations)
    if total_entries > MAX_ENTRIES:
        raise ProposalInvalid(
            f"一份提案合计最多 {MAX_ENTRIES} 条分录（当前 {total_entries} 条）")
    if len(_canonical(payload.model_dump()).encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ProposalInvalid(
            f"提案请求体超过 {MAX_PAYLOAD_BYTES // (1024 * 1024)} MiB 上限")

    preloaded_subject_ids = {
        int(entry.subject_id)
        for op in payload.operations
        for entry in (op.entries or [])
    }
    preloaded_subjects = (
        {
            subject.id: subject
            for subject in db.scalars(
                select(Subject).where(
                    Subject.book_id == book_id,
                    Subject.id.in_(sorted(preloaded_subject_ids)),
                )
            ).all()
        }
        if preloaded_subject_ids else {}
    )
    target_voucher_ids = sorted({
        int(op.voucher_id)
        for op in payload.operations
        if op.voucher_id is not None
    })
    preloaded_vouchers = (
        {
            voucher.id: voucher
            for voucher in db.scalars(
                select(Voucher).options(selectinload(Voucher.entries))
                .where(
                    Voucher.book_id == book_id,
                    Voucher.id.in_(target_voucher_ids),
                )
            ).all()
        }
        if target_voucher_ids else {}
    )
    periods_by_id = {single.id: single} if single is not None else {}
    missing_period_ids = sorted(
        {int(voucher.period_id) for voucher in preloaded_vouchers.values()}
        - set(periods_by_id)
    )
    period_cache: dict[tuple[int, int], Period] = {
        (period.year, period.month): period
        for period in periods_by_id.values()
    }
    wanted_months = sorted({
        (op.voucher_date.year, op.voucher_date.month)
        for op in payload.operations
        if op.voucher_date is not None
        and (op.voucher_date.year, op.voucher_date.month) not in period_cache
    })
    period_clauses = []
    if missing_period_ids:
        period_clauses.append(Period.id.in_(missing_period_ids))
    if wanted_months:
        period_clauses.append(
            tuple_(Period.year, Period.month).in_(wanted_months))
    if period_clauses:
        for period in db.scalars(
            select(Period)
            .where(
                Period.book_id == book_id,
                or_(*period_clauses),
            )
            .order_by(Period.id)
        ).all():
            periods_by_id[period.id] = period
            period_cache[(period.year, period.month)] = period
    delete_previews, delete_gap_reasons = _delete_previews(
        db,
        book_id,
        [
            int(op.voucher_id) for op in payload.operations
            if op.action == "delete_voucher"
            and op.voucher_id in preloaded_vouchers
        ],
    )

    def period_for(voucher_date: date) -> Period:
        key = (voucher_date.year, voucher_date.month)
        period = period_cache.get(key)
        if period is None:
            period = find_period(db, book_id, voucher_date)
            period_cache[key] = period
        return period

    operations: list[dict] = []
    subject_ids: set[int] = set()
    seen_targets: set[int] = set()
    periods: dict[int, Period] = {}
    timeline: list[dict] = []
    errors: list[str] = []

    def touch(period: Period) -> Optional[str]:
        """记下要改的期间；已结账的一律拒（预览与执行同一把尺）。"""
        if period.locked:
            return f"{period.code} 已结账，不能提交修改提案"
        periods.setdefault(period.id, period)
        return None

    for idx, op in enumerate(payload.operations, start=1):
        prefix = _op_error_prefix(idx, op)

        if op.action == "delete_voucher":
            if op.voucher_id in seen_targets:
                errors.append(f"{prefix}：同一张凭证（id={op.voucher_id}）在一份提案里只能操作一次")
                continue
            seen_targets.add(op.voucher_id)
            loaded_voucher = preloaded_vouchers.get(op.voucher_id)
            if loaded_voucher is None:
                errors.append(f"{prefix}：凭证 id={op.voucher_id} 不存在或不属于本账套")
                continue
            prefix = _op_error_prefix(idx, op, loaded_voucher)
            source = periods_by_id.get(loaded_voucher.period_id)
            if source is None:
                errors.append(f"{prefix}：凭证 {loaded_voucher.voucher_no} 的会计期间已不存在")
                continue
            if single is not None and source.id != single.id:
                errors.append(f"{prefix}：凭证 {loaded_voucher.voucher_no} 不在提案声明的期间 {single.code}")
                continue
            if declared_year is not None and source.year != declared_year:
                errors.append(
                    f"{prefix}：凭证 {loaded_voucher.voucher_no} 记在 {source.year} 年度，"
                    f"不在提案声明的 {declared_year} 年度")
                continue
            lock_err = touch(source)
            if lock_err:
                errors.append(f"{prefix}：{lock_err}")
                continue
            if loaded_voucher.status != "UNPOSTED":
                errors.append(f"{prefix}：凭证 {loaded_voucher.voucher_no} 已记账，不能删除")
                continue
            if version_token(loaded_voucher.updated_at) != op.expected_version:
                errors.append(f"{prefix}：凭证 {loaded_voucher.voucher_no} 的版本已变化，请重新查询后再提交")
                continue
            gap_reason = delete_gap_reasons.get(source.id)
            if gap_reason:
                errors.append(f"{prefix}：{gap_reason}")
                continue
            preview_item = delete_previews.get(loaded_voucher.id)
            if preview_item is None:
                errors.append(f"{prefix}：该凭证不能删除")
                continue
            subject_ids.update(int(e.subject_id) for e in loaded_voucher.entries)
            operations.append({
                "action": "delete_voucher",
                "voucher_id": op.voucher_id,
                "expected_version": op.expected_version,
                "_voucher": loaded_voucher,
                "_normalized": None,
                "_date": loaded_voucher.voucher_date,
                "_period_id": source.id,
                "_period_code": source.code,
                "_source_period_id": source.id,
                "_remark": "",
                "_attachments": 0,
                "_released_invoice_ids": sorted(
                    int(record_id)
                    for record_id in preview_item["invoice_record_ids"]),
                "_released_bank_ids": sorted(
                    int(row_id)
                    for row_id in preview_item["bank_statement_row_ids"]),
            })
            timeline.append({
                "action": "delete_voucher",
                "index": idx,
                "period_id": source.id,
                "source_period_id": source.id,
                "voucher_no": loaded_voucher.voucher_no,
                "date": loaded_voucher.voucher_date,
            })
            continue

        try:
            target = period_for(op.voucher_date)
        except ValueError as exc:
            errors.append(f"{prefix}：{exc}")
            continue
        if single is not None and target.id != single.id:
            errors.append(
                f"{prefix}：凭证日期 {op.voucher_date} 不在提案声明的期间 {single.code}")
            continue
        if declared_year is not None and target.year != declared_year:
            errors.append(
                f"{prefix}：凭证日期 {op.voucher_date} 不在提案声明的会计年度 {declared_year}")
            continue
        lock_err = touch(target)
        if lock_err:
            errors.append(f"{prefix}：{lock_err}")
            continue

        raw_entries = op.entries or []
        entries = [_entry_payload(e) for e in raw_entries]
        loaded_voucher: Optional[Voucher] = None
        source: Optional[Period] = None
        remark = op.remark
        attachments = 0

        if op.action == "create_voucher":
            remark = remark or ""
            try:
                _period, normalized, _anchor = validate_new_voucher(
                    db, book_id=book_id, voucher_date=op.voucher_date,
                    entries=entries, period_id=target.id,
                    preloaded_subjects=preloaded_subjects)
            except ValueError as exc:
                errors.append(f"{prefix}：{exc}")
                continue
        else:
            if op.voucher_id in seen_targets:
                errors.append(
                    f"{prefix}：同一张凭证（id={op.voucher_id}）在一份提案里只能操作一次")
                continue
            seen_targets.add(op.voucher_id)
            loaded_voucher = preloaded_vouchers.get(op.voucher_id)
            if loaded_voucher is None:
                errors.append(f"{prefix}：凭证 id={op.voucher_id} 不存在或不属于本账套")
                continue
            prefix = _op_error_prefix(idx, op, loaded_voucher)
            voucher = loaded_voucher
            source = periods_by_id.get(voucher.period_id)
            if source is None:
                errors.append(f"{prefix}：凭证 {voucher.voucher_no} 的会计期间已不存在")
                continue
            if single is not None and source.id != single.id:
                errors.append(
                    f"{prefix}：凭证 {voucher.voucher_no} 不在提案声明的期间 {single.code}")
                continue
            if declared_year is not None and source.year != declared_year:
                errors.append(
                    f"{prefix}：凭证 {voucher.voucher_no} 记在 {source.year} 年度，"
                    f"不在提案声明的 {declared_year} 年度")
                continue
            src_lock_err = touch(source)
            if src_lock_err:
                errors.append(f"{prefix}：{src_lock_err}")
                continue
            if voucher.status != "UNPOSTED":
                errors.append(f"{prefix}：凭证 {voucher.voucher_no} 已记账，不能修改")
                continue
            if version_token(voucher.updated_at) != op.expected_version:
                errors.append(
                    f"{prefix}：凭证 {voucher.voucher_no} 的版本已变化，请重新查询后再提交")
                continue
            if remark is None:
                remark = voucher.remark or ""
            attachments = int(voucher.attachments or 0)
            aux_err = _resolve_update_aux(voucher.entries, entries, raw_entries)
            if aux_err:
                errors.append(f"{prefix}：{aux_err}")
                continue
            legacy = Counter(
                (e.subject_id, e.direction, money(e.amount))
                for e in voucher.entries)
            try:
                _validate_entries(db, book_id, entries, target.year,
                                  legacy_non_leaf=legacy,
                                  preloaded_subjects=preloaded_subjects)
            except ValueError as exc:
                errors.append(f"{prefix}：{exc}")
                continue
            subject_ids.update(int(e.subject_id) for e in voucher.entries)
            normalized = entries

        subject_ids.update(e["subject_id"] for e in entries)
        operations.append({
            "action": op.action,
            "voucher_id": op.voucher_id,
            "expected_version": op.expected_version,
            "_voucher": loaded_voucher,
            "_normalized": normalized,
            "_date": op.voucher_date,
            "_period_id": target.id,
            "_period_code": target.code,
            "_source_period_id": source.id if source is not None else None,
            "_remark": scrub_control_chars(remark or ""),
            "_attachments": int(attachments or 0),
        })
        timeline.append({
            "action": op.action,
            "index": idx,
            "period_id": target.id,
            "source_period_id": source.id if source is not None else None,
            "voucher_no": loaded_voucher.voucher_no if loaded_voucher is not None else None,
            "date": op.voucher_date,
        })

    if errors:
        raise ProposalInvalid(_format_batch_errors(errors))

    subjects = {
        **preloaded_subjects,
        **_subject_map(db, subject_ids - set(preloaded_subjects)),
    }
    missing = sorted(subject_ids - set(subjects))
    if missing:
        raise ProposalInvalid(f"科目不存在：{missing}")

    # **冻结模拟与执行用同一个顺序**：先删除/修改，后新增；新增按 (期间, 日期, 原序) 排号。
    timeline.sort(key=lambda event: (
        1 if event["action"] == "create_voucher" else 0,
        event["period_id"] if event["action"] == "create_voucher" else 0,
        event["date"] if event["action"] == "create_voucher" else date.min,
        event["index"],
    ))
    order_warnings = _period_order_warnings(db, timeline)

    frozen: list[dict] = []
    dependency_vouchers = []
    for op in operations:
        voucher_id = op["voucher_id"]
        if op["action"] == "delete_voucher":
            voucher = op["_voucher"]
            dependency_vouchers.append(voucher)
            before = _snapshot(voucher, voucher.entries, subjects)
            frozen.append({
                "action": "delete_voucher",
                "voucher_id": voucher_id,
                "expected_version": op["expected_version"],
                "before": before,
                "after": None,
                "period_id": op["_period_id"],
                "period_code": op["_period_code"],
                "source_period_id": op["_source_period_id"],
                "released_invoice_record_ids": op["_released_invoice_ids"],
                "released_bank_statement_row_ids": op["_released_bank_ids"],
            })
            continue
        if op["action"] == "create_voucher":
            before = None
            draft = _draft_voucher(
                book_id, op["_period_id"], None, op["_date"],
                op["_remark"], op["_attachments"])
            after = _snapshot(
                draft,
                [dict(e, line_no=i) for i, e in enumerate(op["_normalized"], 1)],
                subjects)
        else:
            voucher = op["_voucher"]
            dependency_vouchers.append(voucher)
            before = _snapshot(voucher, voucher.entries, subjects)
            cross_period = (op["_source_period_id"] is not None
                            and op["_source_period_id"] != op["_period_id"])
            draft = _draft_voucher(
                book_id, op["_period_id"],
                None if cross_period else voucher.voucher_no, op["_date"],
                op["_remark"], op["_attachments"])
            after = _snapshot(
                draft,
                [dict(e, line_no=i) for i, e in enumerate(op["_normalized"], 1)],
                subjects)
        frozen.append({
            "action": op["action"],
            "voucher_id": voucher_id,
            "expected_version": op["expected_version"],
            "before": before,
            "after": after,
            "period_id": op["_period_id"],
            "period_code": op["_period_code"],
            "source_period_id": op["_source_period_id"],
        })

    scope_periods = [{"id": p.id, "code": p.code, "ord": p.ord}
                     for p in sorted(periods.values(), key=lambda p: p.ord)]
    years = sorted({int(p.year) for p in periods.values()})
    scope_year = declared_year if declared_year is not None else (
        years[0] if len(years) == 1 else None)
    if single is not None:
        period_code_label = single.code
    elif scope_year is not None:
        period_code_label = str(scope_year)
    elif years:
        period_code_label = f"{years[0]}~{years[-1]}"
    else:
        period_code_label = ""

    scope_meta: dict[str, Any] = {"periods": scope_periods}
    if scope_year is not None:
        scope_meta["year"] = scope_year
    else:
        scope_meta["years"] = years

    dependencies: dict[str, Any] = {
        "period": {"id": scope_periods[0]["id"], "code": scope_periods[0]["code"]},
        "scope": scope_meta,
        "subjects": {
            str(sid): {
                "code": subject.code,
                "name": subject.name,
                "year": subject.year,
                "active": bool(subject.active),
                "is_leaf": bool(subject.is_leaf),
            }
            for sid, subject in sorted(subjects.items())
        },
        "vouchers": {
            str(voucher.id): {
                "voucher_no": voucher.voucher_no,
                "version": version_token(voucher.updated_at),
                "status": voucher.status,
                "period_id": voucher.period_id,
            }
            for voucher in dependency_vouchers
        },
    }
    if order_warnings:
        dependencies["order_warnings"] = order_warnings

    preview_digest = request_hash({
        "format_version": PROPOSAL_FORMAT_VERSION,
        "book_id": book_id,
        "scope": {
            **({"year": scope_year} if scope_year is not None else {"years": years}),
            "periods": [{"id": p["id"], "code": p["code"]} for p in scope_periods],
        },
        "operations": frozen,
        "dependencies": dependencies,
    })
    return frozen, dependencies, preview_digest, {
        "single": single, "year": scope_year, "years": years,
        "period_code": period_code_label,
    }


# --------------------------------------------------------------------- 序列化


def _effective_status(row: McpProposal, now: datetime) -> str:
    if row.status == STATUS_PENDING and _aware(row.expires_at) <= now:
        return STATUS_EXPIRED
    return row.status


def _status_predicate(wanted: str, now: datetime):
    """把「有效状态」翻成 SQL 条件（与 :func:`_effective_status` 同一口径）。

    ``EXPIRED`` 不是表里的一个值 —— 它指「还挂着 PENDING 但已过 TTL」，
    所以这两个状态都得拆成 ``status`` + ``expires_at`` 两个条件。
    """
    if wanted == STATUS_EXPIRED:
        return and_(McpProposal.status == STATUS_PENDING,
                    McpProposal.expires_at <= now)
    if wanted == STATUS_PENDING:
        return and_(McpProposal.status == STATUS_PENDING,
                    McpProposal.expires_at > now)
    return McpProposal.status == wanted


def _similar_proposals(db: Session, row: McpProposal, now: datetime) -> list[dict]:
    """同账套、同本人、**同规范化载荷**的待审/近期已执行提案。

    只作「你是不是刚提过一份一样的？」的提示，**不合并、不阻止**：
    金额/日期相同不等于同一笔业务，靠内容去重会吞掉合法的重复业务。
    """
    since = now - timedelta(days=SIMILAR_WINDOW_DAYS)
    rows = db.scalars(
        select(McpProposal).where(
            McpProposal.book_id == row.book_id,
            McpProposal.owner_user_id == row.owner_user_id,
            McpProposal.request_digest == row.request_digest,
            McpProposal.id != row.id,
            McpProposal.status.in_((STATUS_PENDING, STATUS_APPLIED)),
            McpProposal.created_at >= since,
        ).order_by(McpProposal.created_at.desc()).limit(5)
    ).all()
    return [{
        "id": item.id,
        "status": _effective_status(item, now),
        "created_at": _iso(item.created_at),
        "expires_at": _iso(item.expires_at),
    } for item in rows]


def _proposal_periods(row: McpProposal) -> list[dict]:
    """提案实际覆盖的期间（按账套内的先后排）。

    新格式在 ``dependencies.scope.periods``；旧格式只有 ``dependencies.period``
    或行上的 ``period_id`` —— 三种都要能读，旧提案 30 分钟内仍可能被确认。
    """
    deps = object_of(row.dependencies)
    periods = object_list_of(object_of(deps.get("scope")).get("periods"))
    if periods:
        return periods
    # 格式 2（账务变更提案）的依赖里 periods 是 id → 依赖 的 dict
    # （见 ``mcp_actions._freeze``），形状与本文件的列表不同。
    raw = deps.get("periods")
    if isinstance(raw, dict) and raw:
        available = [dict(v) for v in raw.values() if isinstance(v, dict)]
        if available:
            return sorted(
                available,
                key=lambda item: int_or_none(item.get("ord")) or 0,
            )
    period = object_of(deps.get("period"))
    if period:
        return [period]
    if row.period_id is not None:
        return [{"id": int(row.period_id), "code": row.period_code}]
    return []


def _status_and_blocker(db: Session, row: McpProposal, *, role: Optional[str],
                        now: datetime, deep: bool) -> tuple[str, Optional[str]]:
    """「此刻能不能确认」的唯一判定：状态 → 开关 → 令牌 → 权限 → 依赖。

    前四道只看这一行与配置，很便宜；第五道 ``deep`` 才按当前库把整份预演
    重做一遍（``_freshness_problem`` → ``_freeze``，凭证、科目、余额全读）。
    **两处必须共用这一个实现** —— 各写一份，迟早出现「列表说能确认、详情说
    不能」这种自相矛盾。
    """
    status = _effective_status(row, now)
    if int(row.format_version or 0) >= 2:
        token_ok = mcp_auth.token_can_propose_accounting(
            db, row.source_token_id, row.owner_user_id)
        enabled = bool(settings.mcp_accounting_proposals_enabled)
        feature_off = "MCP 账务变更提案功能已关闭"
    else:
        token_ok = mcp_auth.token_can_propose(db, row.source_token_id, row.owner_user_id)
        enabled = bool(settings.mcp_write_proposals_enabled)
        feature_off = "MCP 受控写入功能已关闭"
    # **当前**的写权限：账号被降为只读之后，can_confirm 不该还报 true ——
    # 那样用户点了只会撞一个 403，而按钮一直亮着。
    role_ok = role is not None and not is_read_only(role)

    if status == STATUS_EXPIRED:
        return status, "提案已过期"
    if status != STATUS_PENDING:
        return status, f"提案状态为 {status}"
    if settings.mcp_proposals_kill_switch:
        return status, "MCP 受控写入已被紧急关闭"
    if not enabled:
        return status, feature_off
    if not token_ok:
        return status, "来源令牌已失效或已关闭提案能力，请重新提交提案"
    if not role_ok:
        return status, "当前账号在该账套已没有写权限"
    problem = proposal_payload_problem(row)
    if problem:
        return status, problem
    return status, (_freshness_problem(db, row) if deep else None)


def summarize(db: Session, rows: list[McpProposal], *,
              facts: dict[int, tuple[Book, str]],
              now: Optional[datetime] = None) -> list[dict]:
    """列表摘要：**够找到提案、够看清状态，不含对照明细。**

    **不能拿 :func:`serialize` 一把梭。** ``serialize`` 是「一张提案的全部」
    —— 二十几个键、逐张的动作与回执快照；列表里这些一个都没人看，却要付
    N 倍的拼装、序列化与上下文占用。摘要只留定位（id / 账套 / 期间）、
    状态（status / can_confirm / blocked_reason）、规模（operation_count）
    与出处（reason / 时间）。要看前后对照与执行回执，带 proposal_id 调详情。

    ``facts`` 是本次列表**已经取回**的「账套 id → (账套, 我的角色)」，
    ``accessible_books`` 一次就给出 —— 摘要里每一行都要这两样，逐行再查
    就是 2N 次跳表。
    """
    now = now or _now()
    mcp_auth.warm_token_current(
        db,
        ((row.source_token_id, row.owner_user_id) for row in rows),
    )
    items: list[dict] = []
    for row in rows:
        book, role = facts.get(row.book_id, (None, None))
        status, blocked = _status_and_blocker(
            db, row, role=role, now=now, deep=False)
        items.append({
            "id": row.id,
            "book_id": row.book_id,
            "book_name": book.name if book else "",
            "company_name": book.company_name if book else "",
            "period_code": row.period_code,
            "periods": [
                p.get("code") for p in _proposal_periods(row)
                if isinstance(p.get("code"), str) and p.get("code")
            ],
            "action_family": (row.action_family if int(row.format_version or 0) >= 2
                              else "VOUCHER_EDIT"),
            "status": status,
            "can_confirm": bool(status == STATUS_PENDING and blocked is None),
            "blocked_reason": blocked,
            "executed_directly": bool(row.executed_directly),
            "review_url": None if row.executed_directly else _review_url(
                row.id, row.book_id),
            "created_at": _iso(row.created_at),
            "expires_at": _iso(row.expires_at),
            "reason": row.reason,
            "operation_count": object_count_of(row.operations),
            "error": optional_object_of(row.error),
        })
    return items


def _serialize_loaded(
    db: Session,
    row: McpProposal,
    *,
    book: Optional[Book],
    role: Optional[str],
    now: datetime,
    validate: bool,
    operations_limit: Optional[int],
    include_similar: bool,
) -> dict:
    status, blocked = _status_and_blocker(
        db, row, role=role,
        now=now, deep=validate)
    is_format2 = int(row.format_version or 0) >= 2
    if is_format2:
        from app.accounting import mcp_actions

        requires_password = bool(row.requires_password)
        password_reason = row.password_reason or ""
        action_family = row.action_family
    else:
        requires_password = True
        password_reason = "凭证内容一改，账上的数就跟着变"
        action_family = "VOUCHER_EDIT"

    total_operations = object_count_of(row.operations)
    if operations_limit == 0:
        operations = []
    else:
        if is_format2:
            operations = mcp_actions.serialize_operations(row)
        else:
            operations = operation_views_of(row.operations)
        if operations_limit is not None and total_operations > operations_limit:
            operations = operations[:operations_limit]
    all_results = object_list_of(row.result)
    total_results = len(all_results)
    result_rows = all_results[:operations_limit] \
        if operations_limit is not None else all_results
    order_warnings = text_list_of(
        object_of(row.dependencies).get("order_warnings"))

    out = {
        "id": row.id,
        "book_id": row.book_id,
        "book_name": book.name if book else "",
        "company_name": book.company_name if book else "",
        # 这张提案实际占用的幂等键：同键同内容重试会回到本张；同键异内容被
        # 服务端自动换键时，agent 靠它拿到「以后该用哪把键」。
        "idempotency_key": row.idempotency_key,
        "period_code": row.period_code,
        "periods": [
            p.get("code") for p in _proposal_periods(row)
            if isinstance(p.get("code"), str) and p.get("code")
        ],
        "format_version": int(row.format_version or 1),
        "action_family": action_family,
        "requires_password": requires_password,
        "password_reason": password_reason,
        "token_name": row.source_token_name,
        "status": status,
        "can_confirm": bool(status == STATUS_PENDING and blocked is None),
        "blocked_reason": blocked,
        "preview_digest": row.preview_digest,
        "review_url": None if row.executed_directly else _review_url(
            row.id, row.book_id),
        "executed_directly": bool(row.executed_directly),
        "created_at": _iso(row.created_at),
        "expires_at": _iso(row.expires_at),
        "reason": row.reason,
        "operations": operations,
        "operations_truncated": total_operations - len(operations),
        "result": result_rows,
        "result_truncated": total_results - len(result_rows),
        "error": optional_object_of(row.error),
    }
    if include_similar:
        out["similar_proposals"] = _similar_proposals(db, row, now)
    if order_warnings:
        out["order_warnings"] = order_warnings
    return out


def serialize(db: Session, row: McpProposal, *, validate: bool = False,
              operations_limit: Optional[int] = None,
              include_similar: bool = True) -> dict:
    """单张提案的全部出参。**金额一律字符串，不经过浮点。**

    ``validate=True``（详情/读接口）会按当前库再核一遍依赖；列表用
    ``False``，只有打开详情才做逐项核验 —— 列表只要够找到提案就行。

    **列表不要调这个**，调 :func:`summarize` 或 :func:`serialize_many`：
    逐行这里会重复查账套与授权行，``validate=True`` 时还要再付一次完整预演
    ``_freeze``。

    ``include_similar=False`` 省掉「你可能刚提过一份一样的」那条提示 ——
    那是提交当下的追问，列表与「找回审核链接」的入口不看它（还省一人一行子查询）。
    """
    now = _now()
    book = db.get(Book, row.book_id)
    link = db.scalar(select(UserBook).where(
        UserBook.user_id == row.owner_user_id, UserBook.book_id == row.book_id))
    return _serialize_loaded(
        db,
        row,
        book=book,
        role=link.role if link is not None else None,
        now=now,
        validate=validate,
        operations_limit=operations_limit,
        include_similar=include_similar,
    )


def serialize_many(
    db: Session,
    rows: list[McpProposal],
    *,
    validate: bool = False,
    operations_limit: Optional[int] = None,
    include_similar: bool = True,
) -> list[dict]:
    """批量生成完整出参：账套、授权与来源令牌各批量取一次。"""
    if not rows:
        return []
    now = _now()
    book_ids = sorted({int(row.book_id) for row in rows})
    books = {
        int(book.id): book
        for book in db.scalars(
            select(Book).where(Book.id.in_(book_ids))
        ).all()
    }
    pairs = sorted({
        (int(row.owner_user_id), int(row.book_id))
        for row in rows
    })
    roles = {
        (int(link.user_id), int(link.book_id)): link.role
        for link in db.scalars(
            select(UserBook).where(
                tuple_(UserBook.user_id, UserBook.book_id).in_(pairs)
            )
        ).all()
    }
    mcp_auth.warm_token_current(
        db,
        ((row.source_token_id, row.owner_user_id) for row in rows),
    )
    return [
        _serialize_loaded(
            db,
            row,
            book=books.get(int(row.book_id)),
            role=roles.get((int(row.owner_user_id), int(row.book_id))),
            now=now,
            validate=validate,
            operations_limit=operations_limit,
            include_similar=include_similar,
        )
        for row in rows
    ]


# --------------------------------------------------------------------- 公开给 MCP


def _as_mcp_error(exc: ProposalError) -> McpError:
    if exc.status_code == 403:
        return McpForbiddenError(exc.message)
    if exc.status_code == 404:
        return McpNotFoundError(exc.message)
    return McpBadRequest(exc.message)


#: 同键异内容时，服务端按内容派生替代键的尾巴。
#:
#: 前缀仍用 ``auto-<摘要前40位>-``：这样「省略幂等键」的 10 分钟自动去重
#: （``mcp/tools/proposals.py::_auto_idempotency_key``）能认出它是同内容
#: 派生出来的键，不会因为调用方式不同（一次带旧键、一次省略键）再落一张。
_REKEY_KEY_TAG = "rekey"
_REKEY_KEY_MAX_TRIES = 100


def rekey_for_conflict(
    db: Session, *, token_id: int, digest: str,
) -> tuple[str, Optional[McpProposal]]:
    """同键异内容时替调用方挑一把可用的新键：``(新键, 已有同内容提案或 None)``。

    **为什么要替调用方兜底。** agent 常把同一把 ``idempotency_key`` 带在
    「改了内容的重提」上；服务端若只回一句「请换一个键」，笨 agent 会拿旧键
    原地重试到轮次耗尽。提案只是待审快照（要人工确认才动业务数据），所以
    「同键异内容」本质是**一次新请求**，服务端按内容派一把新键即可。

    新键**只由内容摘要决定**（不含时间戳/随机数）：同样的「旧键 + 新内容」
    再重试一次，派出的仍是同一把键，命中同一张提案 —— 不会每重试一次就多
    落一张。若同内容已经存在任何提案（哪怕当初用的是别的键），直接沿用
    它的键：同一份内容只该有一份在途提案，不能造出两张一样的。

    旧键所属的提案**不会被修改、续期或删除** —— 它仍按自己的状态走。
    """
    same = db.scalar(select(McpProposal).where(
        McpProposal.source_token_id == token_id,
        McpProposal.request_digest == digest,
    ).order_by(McpProposal.created_at.desc(), McpProposal.id.desc()).limit(1))
    if same is not None:
        return same.idempotency_key, same
    base = f"auto-{digest[:40]}-{_REKEY_KEY_TAG}"
    candidate = base
    for n in range(2, _REKEY_KEY_MAX_TRIES + 1):
        taken = db.scalar(select(McpProposal.id).where(
            McpProposal.source_token_id == token_id,
            McpProposal.idempotency_key == candidate))
        if taken is None:
            return candidate, None
        candidate = f"{base}-{n}"
    # 极端情况：连续 99 把派生键都被人显式占用了。随机尾巴保证不撞唯一约束。
    return f"{base}-{secrets.token_hex(4)}", None


def _attach_rekey_info(
    db: Session, proposal: dict, rekeyed_from: Optional[dict], *,
    created_new: bool,
) -> dict:
    """把「旧键已用于另一份内容、服务端已换键」写进出参。

    **没有这一段，agent 只会看到一张新提案**，不知道旧键已被占用，仍可能
    拿旧键重试并误以为拿到的是原来那张。``rekeyed_from.status`` 给的是旧
    提案**此刻**的状态（PENDING 也可能已经过期成 EXPIRED），让 agent 能
    如实告诉用户旧提案还活着没有。
    """
    if not rekeyed_from:
        return proposal
    old = (db.get(McpProposal, rekeyed_from["proposal_id"])
           if rekeyed_from.get("proposal_id") else None)
    old_status = None
    old_can_confirm = None
    if old is not None:
        view = serialize(db, old, validate=False, operations_limit=0,
                         include_similar=False)
        old_status = view.get("status")
        old_can_confirm = view.get("can_confirm")
    proposal["rekeyed_from"] = {
        "idempotency_key": rekeyed_from.get("idempotency_key") or "",
        "proposal_id": rekeyed_from.get("proposal_id"),
        "status": old_status,
        "can_confirm": old_can_confirm,
        "new_idempotency_key": proposal.get("idempotency_key") or "",
        "created_new_proposal": bool(created_new),
    }
    return proposal


def _run_with_rekey(create, payload, *, max_attempts: int = 3):
    """带「同键异内容自动换键」重试的创建入口包装。

    ``create(payload, rekeyed_from=...)`` 撞上 :class:`_RekeyNeeded` 时，
    换成按内容派生的新键再跑一遍。``rekeyed_from`` 始终记**调用方最初传的
    那把键**（后面几轮换出来的键只是内部过程，不该再拿去告诉 agent）。
    """
    rekeyed_from = None
    for _ in range(max_attempts):
        try:
            return create(payload, rekeyed_from=rekeyed_from)
        except _RekeyNeeded as signal:
            if rekeyed_from is None:
                rekeyed_from = {
                    "proposal_id": signal.old_proposal_id,
                    "idempotency_key": signal.old_key,
                }
            payload = payload.model_copy(
                update={"idempotency_key": signal.new_key})
    raise ProposalConflict("提案幂等键连续冲突，请稍后重试")


def create_proposal(principal: mcp_auth.McpPrincipal, payload: ProposalIn) -> dict:
    """MCP 入口：校验并**提交一份待审提案元数据**，不碰业务数据。

    独立 Session / 独立事务（不借用 ``tool_context`` 的只读会话）。
    """
    try:
        return _run_with_rekey(
            lambda p, rekeyed_from: _create_proposal(
                principal, p, rekeyed_from=rekeyed_from),
            payload)
    except ProposalError as exc:
        raise _as_mcp_error(exc) from exc


def _create_proposal(principal: mcp_auth.McpPrincipal, payload: ProposalIn, *,
                     rekeyed_from: Optional[dict] = None) -> dict:
    if settings.mcp_proposals_kill_switch:
        raise ProposalForbidden("MCP 受控写入已被紧急关闭")
    if not settings.mcp_write_proposals_enabled:
        raise ProposalForbidden("MCP 受控写入功能已关闭")
    _review_base()   # 配置缺失/不可信时提前拒绝，不回一个空链接

    db = SessionLocal()
    try:
        if not mcp_auth.token_can_propose(db, principal.token_id, principal.user_id):
            raise ProposalForbidden(
                "该令牌没有提交修改提案的权限，或已失效/轮换")

        link = db.scalar(select(UserBook).where(
            UserBook.user_id == principal.user_id,
            UserBook.book_id == payload.book_id))
        if link is None:
            raise ProposalForbidden("没有该账套的访问权限")
        _require_write_role(link)
        # **归档不再拦 MCP 的写**（领导明确要求：归档账套在数据侧与普通账套
        # 一模一样）。归档只管界面上的显示。
        if db.get(Book, payload.book_id) is None:
            raise ProposalNotFound("账套不存在")

        # **幂等先查**：同一把键重试要回**原来那张**提案，并按当前库实时校验状态。
        request_digest = _request_digest(payload)
        existing = db.scalar(select(McpProposal).where(
            McpProposal.source_token_id == principal.token_id,
            McpProposal.idempotency_key == payload.idempotency_key))
        if existing is not None:
            if existing.request_digest == request_digest:
                out = serialize(db, existing, validate=True,
                                operations_limit=MAX_INLINE_OPERATIONS)
                return _attach_rekey_info(db, out, rekeyed_from,
                                          created_new=False)
            # **同键异内容**：不硬拒（硬拒会让笨 agent 拿旧键原地重试到轮次
            # 耗尽），按本次内容派生一把新键。旧提案原样不动。
            new_key, same = rekey_for_conflict(
                db, token_id=principal.token_id, digest=request_digest)
            if same is not None:
                # 这份内容已经有一张提案（当初用的可能是别的键）：直接回它，
                # 不能再造一张同内容的。
                out = serialize(db, same, validate=True,
                                operations_limit=MAX_INLINE_OPERATIONS)
                return _attach_rekey_info(
                    db, out, rekeyed_from or {
                        "proposal_id": existing.id,
                        "idempotency_key": existing.idempotency_key,
                    }, created_new=False)
            raise _RekeyNeeded(
                old_proposal_id=existing.id,
                old_key=existing.idempotency_key, new_key=new_key)

        operations, dependencies, preview_digest, scope = _freeze(
            db, book_id=payload.book_id, payload=payload)

        single = scope["single"]
        row = McpProposal(
            id=secrets.token_urlsafe(24),
            book_id=payload.book_id,
            owner_user_id=principal.user_id,
            source_token_id=principal.token_id,
            source_token_name=principal.token_name,
            period_id=single.id if single is not None else None,
            period_code=scope["period_code"],
            idempotency_key=payload.idempotency_key,
            request_digest=request_digest,
            format_version=PROPOSAL_FORMAT_VERSION,
            reason=payload.reason or "",
            operations=operations,
            dependencies=dependencies,
            preview_digest=preview_digest,
            status=STATUS_PENDING,
            expires_at=_now() + timedelta(minutes=PROPOSAL_TTL_MINUTES),
        )
        db.add(row)
        log(
            db,
            action="MCP_PROPOSE",
            entity="mcp_proposal",
            entity_id=row.id,
            user=SimpleNamespace(id=principal.user_id, username=principal.username),
            book_id=payload.book_id,
            detail=(f"AI 提交待审提案 {row.id}：{len(operations)} 个动作"
                    f"（来源令牌 {principal.token_name}）"),
            after={
                "proposal_id": row.id,
                "source_token_id": principal.token_id,
                "period_code": row.period_code,
                "actions": [op["action"] for op in operations],
            },
        )
        try:
            db.commit()
        except IntegrityError as exc:
            # 幂等边界：同一个 (令牌, 幂等键) 只允许一份提案。
            db.rollback()
            if not _is_proposal_key_conflict(exc):
                raise
            existing = db.scalar(select(McpProposal).where(
                McpProposal.source_token_id == principal.token_id,
                McpProposal.idempotency_key == payload.idempotency_key))
            if existing is None:
                raise ProposalConflict("提案写入冲突，请用原幂等键重试")
            if existing.request_digest == request_digest:
                out = serialize(db, existing, validate=True,
                                operations_limit=MAX_INLINE_OPERATIONS)
                return _attach_rekey_info(db, out, rekeyed_from,
                                          created_new=False)
            # 并发：同键被另一份内容抢先占用 —— 同样按内容派生新键重来。
            new_key, same = rekey_for_conflict(
                db, token_id=principal.token_id, digest=request_digest)
            if same is not None:
                out = serialize(db, same, validate=True,
                                operations_limit=MAX_INLINE_OPERATIONS)
                return _attach_rekey_info(
                    db, out, rekeyed_from or {
                        "proposal_id": existing.id,
                        "idempotency_key": existing.idempotency_key,
                    }, created_new=False)
            raise _RekeyNeeded(
                old_proposal_id=existing.id,
                old_key=existing.idempotency_key, new_key=new_key)
        db.refresh(row)
        out = serialize(db, row, operations_limit=MAX_INLINE_OPERATIONS)
        return _attach_rekey_info(db, out, rekeyed_from, created_new=True)
    finally:
        db.close()


def read_proposal(principal: mcp_auth.McpPrincipal, proposal_id: str) -> dict:
    """MCP 入口：查询本人提案的状态与回执。**每次重验账套访问权限。**"""
    db = SessionLocal()
    try:
        begin_repeatable_read(db)
        row = db.get(McpProposal, proposal_id)
        if row is None or row.owner_user_id != principal.user_id:
            raise McpNotFoundError("提案不存在")
        try:
            mcp_auth.require_book_access(db, principal, row.book_id)
        except McpError:
            # 失去账套授权的人也不该知道这份提案还在不在。
            raise McpNotFoundError("提案不存在")
        return serialize(db, row, validate=True,
                         operations_limit=MAX_INLINE_OPERATIONS)
    finally:
        db.close()


def list_my_proposals(
    principal: mcp_auth.McpPrincipal,
    *,
    book_id: Optional[int] = None,
    status: Optional[str] = None,
    limit: int = 20,
) -> list[dict]:
    """MCP 入口：列出本人近期提案摘要（按创建时间倒序，受当前账套授权过滤）。"""
    limit = max(1, min(int(limit or 20), 50))
    wanted_status = (status or "").strip().upper()
    if wanted_status and wanted_status not in ("ALL", *PROPOSAL_STATUSES):
        raise McpBadRequest(
            f"status 只能是 ALL 或 {' / '.join(PROPOSAL_STATUSES)}（当前为 {status!r}）")

    db = SessionLocal()
    try:
        begin_repeatable_read(db)
        # 一次拿齐「账套 + 我在该账套的角色」：摘要里每一行都要这两样，
        # 逐行再查就是 N 次跳表（``accessible_books`` 本来就是唯一口径）。
        facts = {book.id: (book, role)
                 for book, role in mcp_auth.accessible_books(db, principal)}
        if book_id is not None:
            if book_id not in facts:
                raise McpForbiddenError("没有该账套的访问权限")
            target_book_ids = [book_id]
        else:
            target_book_ids = sorted(facts)
        if not target_book_ids:
            return []

        now = _now()
        stmt = (
            select(McpProposal)
            .where(
                McpProposal.owner_user_id == principal.user_id,
                McpProposal.book_id.in_(target_book_ids),
            )
            .order_by(McpProposal.created_at.desc(), McpProposal.id.desc())
        )
        # **状态过滤下推到库里**：以前是「先取 200 条再在内存里筛」，
        # 于是「按 PENDING 筛」在提案多的人那里会漏 —— 前 200 条全是 APPLIED
        # 时，第 201 条那张还在等确认的提案就永远查不到。现在 LIMIT 只截
        # 真正要的那几条。
        if wanted_status and wanted_status != "ALL":
            stmt = stmt.where(_status_predicate(wanted_status, now))
        rows = list(db.scalars(stmt.limit(limit)).all())
        return summarize(db, rows, facts=facts, now=now)
    finally:
        db.close()


# --------------------------------------------------------------------- 依赖复验


def _lock_dependencies(
        db: Session, row: McpProposal,
) -> tuple[Optional[dict[int, Subject]], dict[int, Voucher], dict[int, Period]]:
    """系统一致锁序：发票批次 → 期间 → 按固定顺序的凭证 → 科目依赖。"""
    problem = proposal_payload_problem(row)
    if problem:
        raise ProposalStale(problem)
    if int(row.format_version or 0) >= 2:
        from app.accounting import mcp_actions

        mcp_actions.lock_dependencies(db, row)
        return None, {}, {}
    # **发票批次排在期间之前**：删凭证会改批次汇总（delete_voucher 里锁批次），
    # 而「确认生成」与批量删除都是先锁批次、再锁期间。这里先锁期间、到执行时
    # 才锁批次，两边交叉就会互相等待，被数据库判死锁中止其中一边。
    from app.invoice.release import lock_batches_for_vouchers

    operations = object_list_of(row.operations)
    dependencies = object_of(row.dependencies)
    lock_batches_for_vouchers(db, sorted({
        int(op["voucher_id"]) for op in operations
        if op.get("voucher_id") is not None}))
    # 提案可能横跨多期：按账套内先后锁住**每一个**涉及的期间。
    period_ids = sorted({int(p["id"]) for p in _proposal_periods(row)
                         if p.get("id") is not None})
    periods_by_id: dict[int, Period] = {}
    if period_ids:
        periods_by_id = {
            period.id: period for period in db.scalars(
                select(Period).where(Period.id.in_(period_ids))
                .order_by(Period.ord)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).all()
        }
    voucher_ids = sorted({
        int(op["voucher_id"]) for op in operations
        if op.get("voucher_id") is not None})
    vouchers = (
        lock_vouchers_for_update(db, voucher_ids) if voucher_ids else {})
    subject_ids = sorted(int(k) for k in object_of(dependencies.get("subjects")))
    return _subject_map(db, subject_ids, share_lock=True), vouchers, periods_by_id


def _freshness_problem(
    db: Session,
    row: McpProposal,
    *,
    preloaded_subjects: Optional[dict[int, Subject]] = None,
    preloaded_vouchers: Optional[dict[int, Voucher]] = None,
) -> Optional[str]:
    """按**当前库**核冻结依赖。返回不可确认的原因，没问题返回 ``None``。"""
    problem = proposal_payload_problem(row)
    if problem:
        return problem
    if int(row.format_version or 0) >= 2:
        from app.accounting import mcp_actions

        return mcp_actions.freshness_problem(db, row)
    for frozen_period in _proposal_periods(row):
        pid = frozen_period.get("id")
        period = db.get(Period, int(pid)) if pid is not None else None
        if period is None:
            return "会计期间已不存在"
        if period.locked:
            return f"{period.code} 已结账，不能按原预览保存"

    dependencies = object_of(row.dependencies)
    frozen_subjects = object_of(dependencies.get("subjects"))
    subject_ids = sorted(int(k) for k in frozen_subjects)
    subjects = (
        preloaded_subjects
        if preloaded_subjects is not None
        else _subject_map(db, subject_ids)
    )
    for key, frozen in frozen_subjects.items():
        subject = subjects.get(int(key))
        if subject is None:
            return "科目已不存在"
        if (subject.code != frozen.get("code")
                or subject.name != frozen.get("name")
                or subject.year != frozen.get("year")
                or bool(subject.active) != bool(frozen.get("active"))
                or bool(subject.is_leaf) != bool(frozen.get("is_leaf"))):
            return f"科目 {frozen.get('code')} 已变化或已停用"

    operations = object_list_of(row.operations)
    target_ids = [int(op["voucher_id"]) for op in operations
                  if op.get("action") in ("update_voucher", "delete_voucher")
                  and op.get("voucher_id") is not None]
    vouchers = {}
    if target_ids and preloaded_vouchers is None:
        vouchers = {
            v.id: v for v in db.scalars(
                select(Voucher).options(selectinload(Voucher.entries))
                .where(Voucher.id.in_(target_ids))).all()
        }
    elif preloaded_vouchers is not None:
        vouchers = preloaded_vouchers
    delete_ids = [
        int(op["voucher_id"]) for op in operations
        if op.get("action") == "delete_voucher"
        and int(op["voucher_id"]) in vouchers
    ]
    try:
        delete_previews, delete_gap_reasons = _delete_previews(
            db, row.book_id, delete_ids)
    except ValueError as exc:
        return str(exc)
    for op in operations:
        action = op.get("action")
        if action not in ("update_voucher", "delete_voucher"):
            continue
        voucher = vouchers.get(int(op["voucher_id"]))
        if voucher is None or voucher.book_id != row.book_id:
            return "原凭证已被删除"
        if voucher.status != "UNPOSTED":
            return f"凭证 {voucher.voucher_no} 已记账"
        if _snapshot(voucher, voucher.entries, subjects) != op.get("before"):
            return "原凭证内容已变化"
        if action == "delete_voucher":
            gap_reason = delete_gap_reasons.get(voucher.period_id)
            if gap_reason:
                return gap_reason
            preview_item = delete_previews.get(voucher.id)
            if preview_item is None:
                return "原凭证当前不能删除"
            inv_ids = sorted(
                int(record_id) for record_id in preview_item["invoice_record_ids"])
            bank_ids = sorted(
                int(row_id) for row_id in preview_item["bank_statement_row_ids"])
            if (inv_ids != list(op.get("released_invoice_record_ids") or [])
                    or bank_ids != list(op.get("released_bank_statement_row_ids") or [])):
                return f"凭证 {voucher.voucher_no} 关联的发票或银行流水已变化，请重新提交"
    return None


# --------------------------------------------------------------------- 执行


def _mark_terminal(proposal_id: str, status: str, exc: ProposalError) -> None:
    """**独立短事务**：仅允许 ``PENDING -> STALE/REVOKED``。

    不能覆盖竞争请求已经提交的 ``APPLIED`` / ``REJECTED``；也绝不因为
    「状态没记上」就吞掉原始业务错误 —— 详情侧仍会按当前依赖判不可确认。
    """
    try:
        with SessionLocal.begin() as db:
            row = db.scalar(select(McpProposal).where(McpProposal.id == proposal_id)
                            .with_for_update())
            if row is None or row.status != STATUS_PENDING:
                return
            row.status = status
            row.error = {"code": exc.code, "message": exc.message}
            row.decided_at = _now()
    except Exception:      # pragma: no cover - 状态记录失败不改变原结论
        log_.warning("提案 %s 终态写入失败（state=%s）", proposal_id, status,
                     exc_info=True)


def execute_proposal(db: Session, *, proposal_id: str, book_id: int,
                     user: SysUser, preview_digest: str) -> dict:
    """Web 本人确认：重验依赖 → 整批执行 → 提案消费 + 审计**一次 commit**。

    **必须先完成当前密码复核**（调用方责任，见 ``api/mcp_proposals.py``）。
    """
    try:
        return _execute(db, proposal_id=proposal_id, book_id=book_id,
                        user=user, preview_digest=preview_digest)
    except ProposalError as exc:
        db.rollback()
        if exc.terminal_status:
            _mark_terminal(proposal_id, exc.terminal_status, exc)
        raise
    except Exception:
        # 锁超时/死锁/暂时故障：整批回滚，提案保持 PENDING 可在有效期内重试。
        db.rollback()
        raise


def _execute(db: Session, *, proposal_id: str, book_id: int,
             user: SysUser, preview_digest: str) -> dict:
    row = db.scalar(select(McpProposal).where(McpProposal.id == proposal_id)
                    .with_for_update()
                    .execution_options(populate_existing=True))
    if row is None or row.book_id != book_id or row.owner_user_id != user.id:
        raise ProposalNotFound("提案不存在")
    if row.status == STATUS_APPLIED:
        return serialize(db, row)
    if row.status != STATUS_PENDING:
        raise ProposalConflict(f"提案状态为 {row.status}，不能再确认")
    if _now() >= _aware(row.expires_at):
        raise ProposalConflict("提案已过期，请重新提交", code="expired")
    if preview_digest != row.preview_digest:
        raise ProposalConflict(
            "审核摘要不一致（页面内容可能已变化），请刷新后重试", code="digest")
    if settings.mcp_proposals_kill_switch:
        raise ProposalForbidden("MCP 受控写入已被紧急关闭")
    is_format2 = int(row.format_version or 0) >= 2
    if is_format2:
        if not settings.mcp_accounting_proposals_enabled:
            raise ProposalForbidden("MCP 账务变更提案功能已关闭")
        if not mcp_auth.token_can_propose_accounting(
                db, row.source_token_id, row.owner_user_id):
            raise ProposalRevoked(
                "来源令牌已失效或已关闭提案能力，请重新提交提案")
    else:
        if not settings.mcp_write_proposals_enabled:
            raise ProposalForbidden("MCP 受控写入功能已关闭")
        if not mcp_auth.token_can_propose(db, row.source_token_id, row.owner_user_id):
            raise ProposalRevoked(
                "来源令牌已失效或已关闭提案能力，请重新提交提案")

    link = db.scalar(select(UserBook).where(
        UserBook.user_id == user.id, UserBook.book_id == book_id))
    if link is None:
        raise ProposalStale("当前账号在该账套已没有访问权限")
    if is_read_only(link.role):
        raise ProposalStale("当前账号在该账套已没有写权限")

    problem = proposal_payload_problem(row)
    if problem:
        raise ProposalStale(problem)
    locked_subjects, locked_vouchers, locked_periods = _lock_dependencies(db, row)
    problem = _freshness_problem(
        db, row, preloaded_subjects=locked_subjects,
        preloaded_vouchers=locked_vouchers)
    if problem:
        raise ProposalStale(problem)

    if is_format2:
        from app.accounting import mcp_actions

        try:
            results = mcp_actions.execute_frozen(db, row, user)
        except ValueError as exc:
            raise ProposalStale(f"执行时业务校验未通过：{exc}") from exc
        saved = []
        log_after = {
            "proposal_id": row.id,
            "source_token_id": row.source_token_id,
            "source_token_name": row.source_token_name,
            "action_family": row.action_family,
            "results": results,
        }
    else:
        ops = row.operations or []
        saved: list[tuple[int, dict, Optional[Voucher]]] = []
        number_allocator = VoucherNumberAllocator(db)
        subjects = (
            locked_subjects
            if locked_subjects is not None
            else _subject_map(
                db,
                sorted(int(k) for k in object_of(
                    object_of(row.dependencies).get("subjects"))),
            )
        )

        def _exec_key(i: int):
            op = ops[i]
            act = op.get("action")
            if act == "delete_voucher":
                return (0, 0, "", i)
            if act == "update_voucher":
                return (1, 0, "", i)
            after = op.get("after") or {}
            return (2, int(op.get("period_id") or row.period_id or 0),
                    str(after.get("voucher_date") or ""), i)

        try:
            # **先删除、再修改、最后按 (期间, 日期, 原序) 新增**：
            # 同批新增自动按日期升序发号，避免数组顺序造成假倒序；
            # 未记账补录允许早于已有凭证日期（与导入一致），记账/结账前统一整理。
            ordered_indexes = sorted(range(len(ops)), key=_exec_key)
            delete_items: list[tuple[int, dict, Voucher]] = []
            for index in ordered_indexes:
                op = ops[index]
                if op["action"] != "delete_voucher":
                    continue
                voucher = locked_vouchers.get(int(op["voucher_id"]))
                if voucher is None or voucher.book_id != book_id:
                    raise ProposalStale("原凭证已被删除")
                if voucher.status != "UNPOSTED":
                    raise ProposalStale(f"凭证 {voucher.voucher_no} 已记账，不能删除")
                expected_version = op.get("expected_version")
                if expected_version and \
                        version_token(voucher.updated_at) != expected_version:
                    raise ProposalStale(
                        f"凭证 {voucher.voucher_no} 已被改动，请重新提交")
                delete_items.append((index, op, voucher))
            if delete_items:
                delete_vouchers_after_checks(
                    db, [voucher for _, _, voucher in delete_items],
                    user, commit=False)
                saved.extend(
                    (index, op, None) for index, op, _voucher in delete_items)

            updated_vouchers: list[Voucher] = []
            for index in ordered_indexes:
                op = ops[index]
                action = op["action"]
                if action == "delete_voucher":
                    continue
                after = op["after"]
                entries = [{
                    "subject_id": int(entry["subject_id"]),
                    "direction": entry["direction"],
                    "amount": entry["amount"],
                    "summary": entry.get("summary") or "",
                    "aux_ref": aux_ref_of(entry.get("aux_ref")),
                } for entry in after["entries"]]
                when = date.fromisoformat(after["voucher_date"])

                if action == "create_voucher":
                    voucher = create_voucher(
                        db, book_id=book_id, user=user, voucher_date=when,
                        entries=entries, remark=after.get("remark") or "",
                        attachments=int(after.get("attachments") or 0),
                        source="MANUAL", commit=False, enforce_date_order=False,
                        preloaded_subjects=subjects,
                        number_allocator=number_allocator)
                    expected_period = op.get("period_id") or row.period_id
                    if voucher.period_id != expected_period:
                        raise ProposalStale("新增凭证落到了别的会计期间，已整批撤销")
                else:
                    voucher = locked_vouchers.get(int(op["voucher_id"]))
                    if voucher is None or voucher.book_id != book_id:
                        raise ProposalStale("原凭证已被删除")
                    update_voucher(
                        db, voucher, user,
                        {"voucher_date": when, "entries": entries,
                         "remark": after.get("remark") or "",
                         "attachments": int(after.get("attachments") or 0)},
                        expected_version=op.get("expected_version"), commit=False,
                        preloaded_subjects=subjects, locked=True,
                        preloaded_periods=locked_periods,
                        release_bank_links=False)
                    updated_vouchers.append(voucher)
                saved.append((index, op, voucher))
            if updated_vouchers:
                release_invalid_bank_links(db, updated_vouchers)
            saved.sort(key=lambda item: item[0])   # 回执按提案原顺序，不是执行顺序

            db.flush()
        except ValueError as exc:
            raise ProposalStale(f"执行时业务校验未通过：{exc}") from exc

        deleted_saved = [
            (index, op, voucher) for index, op, voucher in saved
            if op["action"] == "delete_voucher"
        ]
        live_saved = [
            (index, op, voucher) for index, op, voucher in saved
            if op["action"] != "delete_voucher" and voucher is not None
        ]
        deleted_ids = sorted(int(op["voucher_id"]) for _, op, _ in deleted_saved)
        if deleted_ids and db.scalar(
            select(Voucher.id).where(Voucher.id.in_(deleted_ids)).limit(1)
        ) is not None:
            raise ProposalStale("删除后凭证仍然存在，已整批撤销")
        released_invoice_ids = sorted({
            int(i)
            for _, op, _ in deleted_saved
            for i in (op.get("released_invoice_record_ids") or [])
        })
        if released_invoice_ids and db.scalar(
            select(InvoiceRecord.id).where(
                InvoiceRecord.id.in_(released_invoice_ids),
                InvoiceRecord.voucher_id.is_not(None),
            ).limit(1)
        ) is not None:
            raise ProposalStale("删除后发票仍挂着凭证，已整批撤销")
        released_bank_ids = sorted({
            int(i)
            for _, op, _ in deleted_saved
            for i in (op.get("released_bank_statement_row_ids") or [])
        })
        if released_bank_ids and db.scalar(
            select(BankStatementRow.id).where(
                BankStatementRow.id.in_(released_bank_ids),
                or_(BankStatementRow.matched_voucher_id.is_not(None),
                    BankStatementRow.matched_invoice_record_id.is_not(None)),
            ).limit(1)
        ) is not None:
            raise ProposalStale("删除后对账流水仍被占用，已整批撤销")
        live_ids = sorted(voucher.id for _, _, voucher in live_saved)
        live_vouchers = (
            {
                voucher.id: voucher
                for voucher in db.scalars(
                    select(Voucher).options(selectinload(Voucher.entries))
                    .where(Voucher.id.in_(live_ids))
                    .execution_options(populate_existing=True)
                ).all()
            }
            if live_ids else {}
        )

        results = []
        vouchers_audit = []
        for _, op, voucher in saved:
            if op["action"] == "delete_voucher":
                vid = int(op["voucher_id"])
                rec_ids = [int(i) for i in (op.get("released_invoice_record_ids") or [])]
                bank_ids = [int(i) for i in (op.get("released_bank_statement_row_ids") or [])]
                before = op.get("before") or {}
                results.append({
                    "action": "delete_voucher",
                    "voucher_id": vid,
                    "voucher_no": before.get("voucher_no"),
                    "voucher_date": before.get("voucher_date"),
                    "debit": before.get("debit"),
                    "credit": before.get("credit"),
                    "deleted": True,
                    "released_invoice_record_ids": rec_ids,
                    "released_bank_statement_row_ids": bank_ids,
                })
                vouchers_audit.append({
                    "id": vid, "voucher_no": before.get("voucher_no"),
                    "deleted": True,
                })
                continue

            saved_voucher = live_vouchers.get(voucher.id)
            if saved_voucher is None:
                raise ProposalStale("保存后的凭证不存在，已整批撤销")
            real = _snapshot(saved_voucher, saved_voucher.entries, subjects)
            actual = real
            expected = op["after"]
            if op["action"] == "create_voucher" or (
                    op.get("source_period_id") is not None
                    and op.get("period_id") is not None
                    and int(op["source_period_id"]) != int(op["period_id"])):
                actual = {k: v for k, v in actual.items() if k != "voucher_no"}
                expected = {k: v for k, v in expected.items() if k != "voucher_no"}
            if actual != expected:
                raise ProposalStale("保存结果与已确认的预览不一致，已整批撤销")
            results.append(real)
            vouchers_audit.append({
                "id": saved_voucher.id,
                "voucher_no": saved_voucher.voucher_no,
            })
        log_after = {
            "proposal_id": row.id,
            "source_token_id": row.source_token_id,
            "source_token_name": row.source_token_name,
            "vouchers": vouchers_audit,
        }

    row.status = STATUS_APPLIED
    row.result = results
    row.error = None
    row.decided_at = _now()
    row.confirmed_by = user.username
    row.confirmed_user_id = user.id
    log(
        db,
        action="MCP_APPLY",
        entity="mcp_proposal",
        entity_id=row.id,
        user=user,
        book_id=book_id,
        detail=(f"确认 MCP 提案 {row.id}：{len(results)} 个动作"
                f"（来源令牌 {row.source_token_name or '已删除'}）"),
        before={"status": STATUS_PENDING},
        after=log_after,
    )
    # 业务变更 + 提案消费 + 成功审计：**同一次 commit**。
    db.commit()
    return serialize(db, row)


def reject_proposal(db: Session, *, proposal_id: str, book_id: int,
                    user: SysUser, preview_digest: str) -> dict:
    """本人 Web 驳回。不改业务数据，只推进提案状态。"""
    try:
        row = db.scalar(select(McpProposal).where(McpProposal.id == proposal_id)
                        .with_for_update()
                        .execution_options(populate_existing=True))
        if row is None or row.book_id != book_id or row.owner_user_id != user.id:
            raise ProposalNotFound("提案不存在")
        if row.status == STATUS_REJECTED:
            return serialize(db, row)
        if row.status != STATUS_PENDING:
            raise ProposalConflict(f"提案状态为 {row.status}，不能驳回")
        if preview_digest != row.preview_digest:
            raise ProposalConflict(
                "审核摘要不一致（页面内容可能已变化），请刷新后重试",
                code="digest")
        row.status = STATUS_REJECTED
        row.error = None
        row.decided_at = _now()
        row.confirmed_by = user.username
        row.confirmed_user_id = user.id
        log(
            db,
            action="MCP_REJECT",
            entity="mcp_proposal",
            entity_id=row.id,
            user=user,
            book_id=book_id,
            detail=f"本人驳回待审提案 {row.id}（未改动任何业务数据）",
            before={"status": STATUS_PENDING},
            after={"status": STATUS_REJECTED},
        )
        db.commit()
        return serialize(db, row)
    except Exception:
        db.rollback()
        raise


__all__ = [
    "ProposalConflict", "ProposalEntryIn", "ProposalError", "ProposalForbidden",
    "ProposalIn", "ProposalInvalid", "ProposalNotFound", "ProposalOperationIn",
    "ProposalRevoked", "ProposalStale",
    "MAX_ENTRIES", "MAX_OPERATIONS", "MAX_PAYLOAD_BYTES", "PROPOSAL_TTL_MINUTES",
    "create_proposal", "execute_proposal", "list_my_proposals",
    "read_proposal", "reject_proposal", "serialize", "summarize",
]
