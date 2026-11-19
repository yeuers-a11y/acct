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

**执行时的锁序**与现有写路径一致：提案行 → 期间 → 按固定顺序的凭证 →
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
from typing import Annotated, Literal, Optional
from urllib.parse import urlsplit

from pydantic import (BaseModel, BeforeValidator, ConfigDict, Field,
                      field_validator, model_validator)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.accounting import archive
from app.accounting import organize as svc_organize
from app.accounting.audit_helper import log, voucher_snapshot
from app.accounting.util import amount_text, find_period, money
from app.accounting.vouchers import (assert_date_order, create_voucher,
                                     update_voucher, validate_new_voucher,
                                     version_token, _validate_entries)
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import is_read_only, normalize_role
from app.core.idempotency import request_hash
from app.core.text_clean import scrub_control_chars
from app.mcp import auth as mcp_auth
from app.mcp.errors import (McpBadRequest, McpForbiddenError, McpNotFoundError,
                            McpError)
from app.mcp.params import unwrap_item_list
from app.models import (Book, McpProposal, McpToken, Period, Subject, SysUser,
                        UserBook, Voucher)
from app.models.mcp_proposal import (PROPOSAL_FORMAT_VERSION, STATUS_APPLIED,
                                     STATUS_EXPIRED, STATUS_PENDING,
                                     STATUS_REJECTED, STATUS_REVOKED,
                                     STATUS_STALE)

log_ = logging.getLogger("cwq.mcp_proposals")

#: 一份提案的硬上限。数字是**初始建议**，不是容量结论（方案 §3.1）。
MAX_OPERATIONS = 20
MAX_ENTRIES = 200
MAX_PAYLOAD_BYTES = 256 * 1024

#: 提案有效期（分钟）。是否过期由每次读/确认现场判断，不落库、不靠定时任务。
PROPOSAL_TTL_MINUTES = 30

#: 两条「同内容」提案的提示时间窗。
SIMILAR_WINDOW_DAYS = 7

#: ``YYYY-MM``。
_PERIOD_CODE = re.compile(r"^(\d{4})-(\d{2})$")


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

    subject_id: int = Field(gt=0)
    direction: Literal["DEBIT", "CREDIT"]
    #: 两位小数的金额（如 ``"1200.00"``）。负数 = 红字。
    #: **字符串或数字都行** —— 客户端会把数字样字符串转成 JSON 数字，
    #: 只认字符串会让每一笔金额都被拒（见 ``util.amount_text``）。
    amount: str
    summary: str = ""

    @field_validator("amount", mode="before")
    @classmethod
    def _normalize_amount(cls, value):
        """把字符串与数字**归一成两位小数的字符串**（规矩见 ``util.amount_text``）。

        **为什么要在这里拦。** 客户端会把「能解析成数字的字符串」自动转成
        JSON 数字（写 ``"12.78"`` 到服务端就是 float ``12.78``）。若金额
        只认字符串，每一笔金额都会被先一步拒掉；``None``、列表、字典这类
        形态若交给 pydantic 的类型校验，agent 拿到的是一句英文的
        「Input should be a valid string」—— 它不知道该改成什么。中文报错
        才指得路。
        """
        return amount_text(value)


class ProposalOperationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["create_voucher", "update_voucher"]
    #: 修改时必须给；新增时**必须为空**（不允许夹带身份/对象）。
    voucher_id: Optional[int] = Field(default=None, gt=0)
    #: 修改时的乐观锁令牌（``accounting.vouchers.version_token``）。
    expected_version: Optional[str] = Field(default=None, max_length=64)
    voucher_date: date
    #: 通道层兼容：有的客户端会把嵌套数组包成 ``{"item": [...]}``（单元素
    #: 还会先压成标量）。见 ``app/mcp/params.py``。
    entries: Annotated[list[ProposalEntryIn], BeforeValidator(unwrap_item_list),
                       Field(min_length=1, max_length=500)]
    #: **不给就沿用原值**（修改时）——「只改金额」不该顺手把备注清空。
    #: 要显式清空备注就传空串。
    remark: Optional[str] = None
    #: 附单据张数**不接受 AI 指定**（``extra="forbid"`` 会挡住）：审核页不展示
    #: 这个字段，能改就等于确认一份没看过的内容。新增记 0，修改沿用原值。

    @model_validator(mode="after")
    def _check_action_shape(self):
        if self.action == "update_voucher":
            if self.voucher_id is None or self.expected_version is None:
                raise ValueError(
                    "update_voucher 必须同时给出 voucher_id 与 expected_version")
        else:
            if self.voucher_id is not None or self.expected_version is not None:
                raise ValueError(
                    "create_voucher 不能携带 voucher_id / expected_version")
        return self


class ProposalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    book_id: int = Field(gt=0)
    #: ``YYYY-MM``。整份提案只能落在这一个期间。
    period_code: str = Field(max_length=16)
    idempotency_key: str = Field(min_length=1, max_length=128)
    reason: str = ""
    operations: list[ProposalOperationIn] = Field(
        min_length=1, max_length=MAX_OPERATIONS)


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


def _request_digest(payload: ProposalIn) -> str:
    """请求体本身的摘要（**不读库**）：判「同一把幂等键配的是不是同一份内容」。

    摘要口径与 ``app/core/idempotency.py::request_hash`` 同一份 ——
    两处各算一遍，早晚会在「加一个字段」上分叉。
    """
    return request_hash({
        "format_version": PROPOSAL_FORMAT_VERSION,
        "book_id": payload.book_id,
        "period_code": payload.period_code,
        "reason": payload.reason,
        "operations": [
            {
                "action": op.action,
                "voucher_id": op.voucher_id,
                "expected_version": op.expected_version,
                "voucher_date": op.voucher_date,
                "entries": [e.model_dump() for e in op.entries],
                "remark": op.remark,
            }
            for op in payload.operations
        ],
    })


def _entry_payload(entry: ProposalEntryIn) -> dict:
    return {
        "subject_id": int(entry.subject_id),
        "direction": entry.direction,
        "amount": money(entry.amount),
        # 冻结值必须是**落库值**：``vouchers.py`` 在写库前会洗掉 XML 非法字符，
        # 冻结时不洗，右栏就会与落库值对不上 → 执行时整批撤销。
        "summary": scrub_control_chars(entry.summary or ""),
        "aux_ref": {},
    }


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
    """对外快照：``voucher_snapshot`` 的会计口径 + 科目编码/名称/年度。"""
    raw = voucher_snapshot(voucher, entries=entries)
    rows = []
    for row in raw["entries"]:
        subject = subjects.get(int(row["subject_id"]))
        rows.append({
            "line_no": row["line_no"],
            "subject_id": row["subject_id"],
            "subject_code": subject.code if subject else None,
            "subject_name": subject.name if subject else None,
            "subject_year": subject.year if subject else None,
            "direction": row["direction"],
            "amount": row["amount"],     # 已是两位小数字符串，不经过浮点
            "summary": row["summary"],
        })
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
    matched = _PERIOD_CODE.match(period_code or "")
    if not matched:
        raise ProposalInvalid("period_code 必须是 YYYY-MM")
    year, month = int(matched.group(1)), int(matched.group(2))
    try:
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
    判主机用 ``urlsplit`` 而不是前缀匹配 —— 前缀匹配会把
    ``http://localhost.evil.com`` 当成本机放过去，而那是一个别人家的
    明文站点（审核链接里带着提案号）。
    """
    base = (settings.mcp_review_base_url or "").strip().rstrip("/")
    if not base:
        raise ProposalForbidden(
            "服务端未配置 mcp_review_base_url，无法生成审核链接")
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    local = host in ("localhost", "127.0.0.1")
    if not host or not (parts.scheme == "https"
                        or (parts.scheme == "http" and local)):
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


def _assert_period_order(db: Session, period: Period, *,
                         updates: dict[int, tuple[str, date]],
                         creates: list[date]) -> None:
    """改完之后，本期「号越大、日期也要越大」必须仍然成立。

    判据与 ``accounting/organize.py::_time_order_issues`` 同一条：号大的那张
    日期反而更早 → 期末结账的「时序不对」体检会把这个月拦死（既不能记账
    也不能结账）。**预览期就要算一次** —— 否则就是「预览通过、确认之后
    把期间搞坏」。

    ``updates``：凭证 id → (凭证号, 改后的日期)；``creates``：本提案新增的
    日期（按提案里的顺序，号依次往后排 —— 新凭证拿的是本期最大的号）。
    """
    rows = db.execute(
        select(Voucher.voucher_no, Voucher.voucher_date)
        .where(Voucher.period_id == period.id)).all()
    seq_rows: list[list] = []            # [序号, 称呼, 日期]
    for no, vdate in rows:
        _prefix, seq = svc_organize.split_no(no)
        if seq <= 0:                      # 解析不出序号的号不参与时序体检
            continue
        seq_rows.append([seq, no, vdate])
    for _vid, (no, new_date) in updates.items():
        for row in seq_rows:
            if row[1] == no:
                row[2] = new_date
                break
    top = max((row[0] for row in seq_rows), default=0)
    for i, new_date in enumerate(creates, start=1):
        seq_rows.append([top + i, f"本提案新增的第 {i} 张", new_date])
    seq_rows.sort(key=lambda row: row[0])
    prev = None
    for row in seq_rows:
        if prev is not None and row[2] < prev[2]:
            raise ProposalInvalid(
                f"这份提案改完之后，{period.code} 期的凭证号与日期就对不上了："
                f"{prev[1]}（{prev[2]}）之后的那张日期反而更早（{row[2]}）——"
                "期末结账的「时序不对」体检会把这个月拦死"
                "（既不能记账也不能结账）。"
                f"请把 {row[1]} 的日期改到 {prev[2]} 或之后。")
        prev = row


def _freeze(db: Session, *, book_id: int, period: Period,
            payload: ProposalIn) -> tuple[list[dict], dict, str, str]:
    """把入参变成**服务端规范化后的冻结载荷**。

    返回 ``(operations, dependencies, preview_digest)``。
    这里只读业务数据，一个字节都不写。
    """
    if period.locked:
        raise ProposalInvalid(f"{period.code} 已结账，不能提交修改提案")

    total_entries = sum(len(op.entries) for op in payload.operations)
    if total_entries > MAX_ENTRIES:
        raise ProposalInvalid(
            f"一份提案合计最多 {MAX_ENTRIES} 条分录（当前 {total_entries} 条）")
    if len(_canonical(payload.model_dump()).encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ProposalInvalid(
            f"提案请求体超过 {MAX_PAYLOAD_BYTES // 1024} KiB 上限")

    operations: list[dict] = []
    subject_ids: set[int] = set()
    seen_updates: set[int] = set()
    last_create_date: Optional[date] = None

    for op in payload.operations:
        if (op.voucher_date.year, op.voucher_date.month) != (period.year, period.month):
            raise ProposalInvalid(
                f"凭证日期 {op.voucher_date} 不在提案声明的期间 {period.code}")

        entries = [_entry_payload(e) for e in op.entries]
        subject_ids.update(e["subject_id"] for e in entries)
        loaded_voucher: Optional[Voucher] = None
        remark = op.remark
        # 附单据张数 AI 不能改（审核页不展示它）：新增记 0，修改沿用原值。
        attachments = 0

        if op.action == "create_voucher":
            # 同一份提案内按列出顺序建多张：后一张拿的号更大，日期不能倒回去
            # （执行时第二张就会被 assert_date_order 拒掉）。
            if last_create_date is not None and op.voucher_date < last_create_date:
                raise ProposalInvalid(
                    "同一份提案里的新增凭证必须按凭证日期先后排列")
            last_create_date = op.voucher_date
            remark = remark or ""
            try:
                _period, normalized, _anchor = validate_new_voucher(
                    db, book_id=book_id, voucher_date=op.voucher_date,
                    entries=entries, period_id=period.id)
                # 预览必须预演执行时同一条日期顺序规则，否则会出现「预览通过、
                # 确认时被拒」。
                assert_date_order(db, period, op.voucher_date)
            except ValueError as exc:
                raise ProposalInvalid(str(exc)) from exc
        else:
            if op.voucher_id in seen_updates:
                raise ProposalInvalid(
                    f"同一张凭证（id={op.voucher_id}）在一份提案里只能修改一次")
            seen_updates.add(op.voucher_id)
            loaded_voucher = db.scalar(
                select(Voucher).options(selectinload(Voucher.entries))
                .where(Voucher.id == op.voucher_id, Voucher.book_id == book_id))
            if loaded_voucher is None:
                raise ProposalInvalid(
                    f"凭证 id={op.voucher_id} 不存在或不属于本账套")
            voucher = loaded_voucher
            if voucher.period_id != period.id:
                raise ProposalInvalid(
                    f"凭证 {voucher.voucher_no} 不在提案声明的期间 {period.code}")
            if voucher.status != "UNPOSTED":
                raise ProposalInvalid(
                    f"凭证 {voucher.voucher_no} 已记账，不能修改")
            if version_token(voucher.updated_at) != op.expected_version:
                raise ProposalInvalid(
                    f"凭证 {voucher.voucher_no} 的版本已变化，请重新查询后再提交")
            subject_ids.update(int(e.subject_id) for e in voucher.entries)
            # **不给就沿用原值**：只改金额的提案不该顺手清空备注。
            # 要显式清空备注就传空串。
            if remark is None:
                remark = voucher.remark or ""
            attachments = int(voucher.attachments or 0)
            # 带辅助核算的分录**改不得**：执行时是「清空旧分录、插新分录」，
            # 提案载荷里没有 aux_ref 这一项，改写等于把它悄悄抹掉。
            if any((e.aux_ref or {}) for e in voucher.entries):
                raise ProposalInvalid(
                    f"凭证 {voucher.voucher_no} 的分录带辅助核算，AI 提案不能改它"
                    "（改写会丢掉辅助核算）")
            # 与 update_voucher 同一份「历史非末级分录」计数：预览与执行必须
            # 用同一把尺，否则预览过得去、执行被拒（或反过来）。
            legacy = Counter(
                (e.subject_id, e.direction, money(e.amount))
                for e in voucher.entries)
            try:
                _validate_entries(db, book_id, entries, period.year,
                                  legacy_non_leaf=legacy)
            except ValueError as exc:
                raise ProposalInvalid(str(exc)) from exc
            normalized = entries

        operations.append({
            "action": op.action,
            "voucher_id": op.voucher_id,
            "expected_version": op.expected_version,
            "_voucher": loaded_voucher,
            "_normalized": normalized,
            "_date": op.voucher_date,
            "_remark": scrub_control_chars(remark or ""),
            "_attachments": int(attachments or 0),
        })

    subjects = _subject_map(db, subject_ids)
    missing = sorted(subject_ids - set(subjects))
    if missing:
        raise ProposalInvalid(f"科目不存在：{missing}")

    # 改完之后的号序/日期必须仍然同向（见 ``_assert_period_order``）。
    _assert_period_order(
        db, period,
        updates={op["voucher_id"]: (op["_voucher"].voucher_no, op["_date"])
                 for op in operations if op["action"] == "update_voucher"},
        creates=[op["_date"] for op in operations
                 if op["action"] == "create_voucher"])

    frozen: list[dict] = []
    dependency_vouchers = []
    for op in operations:
        voucher_id = op["voucher_id"]
        if op["action"] == "create_voucher":
            before = None
            draft = _draft_voucher(
                book_id, period.id, None, op["_date"],
                op["_remark"], op["_attachments"])
            after = _snapshot(
                draft,
                [dict(e, line_no=i) for i, e in enumerate(op["_normalized"], 1)],
                subjects)
        else:
            voucher = op["_voucher"]
            dependency_vouchers.append(voucher)
            before = _snapshot(voucher, voucher.entries, subjects)
            draft = _draft_voucher(
                book_id, period.id, voucher.voucher_no, op["_date"],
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
        })

    dependencies = {
        "period": {"id": period.id, "code": period.code},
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
    preview_digest = request_hash({
        "format_version": PROPOSAL_FORMAT_VERSION,
        "book_id": book_id,
        "period_code": period.code,
        "operations": frozen,
        "dependencies": dependencies,
    })
    return frozen, dependencies, preview_digest


# --------------------------------------------------------------------- 序列化


def _effective_status(row: McpProposal, now: datetime) -> str:
    if row.status == STATUS_PENDING and _aware(row.expires_at) <= now:
        return STATUS_EXPIRED
    return row.status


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


def serialize(db: Session, row: McpProposal, *, validate: bool = False) -> dict:
    """单张提案的出参。**金额一律字符串，不经过浮点。**

    ``validate=True``（详情/读接口）会按当前库再核一遍依赖；列表用
    ``False``，只有打开详情才做逐项核验 —— 列表只要够找到提案就行。
    """
    now = _now()
    status = _effective_status(row, now)
    book = db.get(Book, row.book_id)
    is_format2 = int(row.format_version or 0) >= 2
    if is_format2:
        token_ok = mcp_auth.token_can_propose_accounting(
            db, row.source_token_id, row.owner_user_id)
        enabled = bool(settings.mcp_accounting_proposals_enabled)
    else:
        token_ok = mcp_auth.token_can_propose(db, row.source_token_id, row.owner_user_id)
        enabled = bool(settings.mcp_write_proposals_enabled)
    kill_switch = bool(settings.mcp_proposals_kill_switch)
    # **当前**的写权限：账号被降为只读之后，can_confirm 不该还报 true ——
    # 那样用户点了只会撞一个 403，而按钮一直亮着。
    link = db.scalar(select(UserBook).where(
        UserBook.user_id == row.owner_user_id, UserBook.book_id == row.book_id))
    role_ok = link is not None and not is_read_only(link.role)

    blocked = None
    if status == STATUS_EXPIRED:
        blocked = "提案已过期"
    elif status != STATUS_PENDING:
        blocked = f"提案状态为 {status}"
    elif kill_switch:
        blocked = "MCP 受控写入已被紧急关闭"
    elif not enabled:
        blocked = ("MCP 账务变更提案功能已关闭" if is_format2
                   else "MCP 受控写入功能已关闭")
    elif not token_ok:
        blocked = "来源令牌已失效或已关闭提案能力，请重新提交提案"
    elif not role_ok:
        blocked = "当前账号在该账套已没有写权限"
    elif validate:
        blocked = _freshness_problem(db, row)

    if is_format2:
        from app.accounting import mcp_actions

        operations = mcp_actions.serialize_operations(row)
        requires_password = bool(row.requires_password)
        password_reason = row.password_reason or ""
        action_family = row.action_family
    else:
        operations = [{
            "action": op.get("action"),
            "voucher_id": op.get("voucher_id"),
            "before": op.get("before"),
            "after": op.get("after"),
            "impact": None,
        } for op in (row.operations or [])]
        requires_password = True
        password_reason = "凭证内容一改，账上的数就跟着变"
        action_family = "VOUCHER_EDIT"

    return {
        "id": row.id,
        "book_id": row.book_id,
        "book_name": book.name if book else "",
        "company_name": book.company_name if book else "",
        "period_code": row.period_code,
        # 提案格式：**1 = 首期凭证提案，2 = 第二阶段账务变更**。
        # 「已执行」在两种格式下含义不同（未记账凭证 vs 已记账/已结转/已结账），
        # 说错就是假话 —— 出参自带这个标记，调用方才分得清该怎么说。
        "format_version": int(row.format_version or 1),
        "action_family": action_family,
        "requires_password": requires_password,
        "password_reason": password_reason,
        "token_name": row.source_token_name,
        "status": status,
        "can_confirm": bool(status == STATUS_PENDING and blocked is None),
        "blocked_reason": blocked,
        "preview_digest": row.preview_digest,
        # 直接执行的提案**没有审核链接**：它没有等人确认，不需要用户点开
        # 什么。给一个链接只会让人以为还有一步没做。
        "review_url": None if row.executed_directly else _review_url(
            row.id, row.book_id),
        "executed_directly": bool(row.executed_directly),
        "created_at": _iso(row.created_at),
        "expires_at": _iso(row.expires_at),
        "reason": row.reason,
        "operations": operations,
        # 未执行时是空列表而不是 null：出参 schema 承诺「回执是一个列表」，
        # 用 null 会让 MCP 的 outputSchema 校验直接失败。
        "result": row.result or [],
        "error": row.error,
        "similar_proposals": _similar_proposals(db, row, now),
    }


# --------------------------------------------------------------------- 公开给 MCP


def _as_mcp_error(exc: ProposalError) -> McpError:
    if exc.status_code == 403:
        return McpForbiddenError(exc.message)
    if exc.status_code == 404:
        return McpNotFoundError(exc.message)
    return McpBadRequest(exc.message)


def create_proposal(principal: mcp_auth.McpPrincipal, payload: ProposalIn) -> dict:
    """MCP 入口：校验并**提交一份待审提案元数据**，不碰业务数据。

    独立 Session / 独立事务（不借用 ``tool_context`` 的只读会话）。
    """
    try:
        return _create_proposal(principal, payload)
    except ProposalError as exc:
        raise _as_mcp_error(exc) from exc


def _create_proposal(principal: mcp_auth.McpPrincipal, payload: ProposalIn) -> dict:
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
        if getattr(link, "archived", False):
            # 归档账套在 Web 上要开会话才能用；MCP 没有会话，fail-closed。
            raise ProposalForbidden("该账套已收起，MCP 不提供提案入口")
        if db.get(Book, payload.book_id) is None:
            raise ProposalNotFound("账套不存在")

        period = _period_of(db, payload.book_id, payload.period_code)

        # **幂等先查**：同一把键重试要回**原来那张**提案。
        # 冻结读的是当下的库 —— 两次之间账变了（多了一张凭证、期间被结账），
        # 冻结就会 400，而幂等键的承诺是「同一把键 → 同一张提案」。
        request_digest = _request_digest(payload)
        existing = db.scalar(select(McpProposal).where(
            McpProposal.source_token_id == principal.token_id,
            McpProposal.idempotency_key == payload.idempotency_key))
        if existing is not None:
            if existing.request_digest != request_digest:
                raise ProposalConflict(
                    "该幂等键已用于另一份内容不同的提案，请换一个键")
            return serialize(db, existing)

        operations, dependencies, preview_digest = _freeze(
            db, book_id=payload.book_id, period=period, payload=payload)

        row = McpProposal(
            id=secrets.token_urlsafe(24),
            book_id=payload.book_id,
            owner_user_id=principal.user_id,
            source_token_id=principal.token_id,
            source_token_name=principal.token_name,
            period_id=period.id,
            period_code=period.code,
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
                "period_code": period.code,
                "actions": [op["action"] for op in operations],
            },
        )
        try:
            db.commit()
        except IntegrityError:
            # 幂等边界：同一个 (令牌, 幂等键) 只允许一份提案。
            db.rollback()
            existing = db.scalar(select(McpProposal).where(
                McpProposal.source_token_id == principal.token_id,
                McpProposal.idempotency_key == payload.idempotency_key))
            if existing is None:
                raise ProposalConflict("提案写入冲突，请用原幂等键重试")
            if existing.request_digest != request_digest:
                raise ProposalConflict(
                    "该幂等键已用于另一份内容不同的提案，请换一个键")
            return serialize(db, existing)
        db.refresh(row)
        return serialize(db, row)
    finally:
        db.close()


def read_proposal(principal: mcp_auth.McpPrincipal, proposal_id: str) -> dict:
    """MCP 入口：查询本人提案的状态与回执。**每次重验账套访问权限。**"""
    db = SessionLocal()
    try:
        row = db.get(McpProposal, proposal_id)
        if row is None or row.owner_user_id != principal.user_id:
            raise McpNotFoundError("提案不存在")
        try:
            mcp_auth.require_book_access(db, principal, row.book_id)
        except McpError:
            # 失去账套授权的人也不该知道这份提案还在不在。
            raise McpNotFoundError("提案不存在")
        return serialize(db, row, validate=True)
    finally:
        db.close()


# --------------------------------------------------------------------- 依赖复验


def _lock_dependencies(db: Session, row: McpProposal) -> None:
    """系统一致锁序：期间 → 按固定顺序的凭证 → 科目依赖。"""
    if int(row.format_version or 0) >= 2:
        from app.accounting import mcp_actions

        mcp_actions.lock_dependencies(db, row)
        return
    db.execute(select(Period.id).where(Period.id == row.period_id)
               .with_for_update()).all()
    voucher_ids = sorted({
        int(op["voucher_id"]) for op in (row.operations or [])
        if op.get("voucher_id") is not None})
    if voucher_ids:
        db.execute(select(Voucher.id).where(Voucher.id.in_(voucher_ids))
                   .order_by(Voucher.id).with_for_update()).all()
    subject_ids = sorted(int(k) for k in (row.dependencies or {}).get("subjects", {}))
    _subject_map(db, subject_ids, share_lock=True)


def _freshness_problem(db: Session, row: McpProposal) -> Optional[str]:
    """按**当前库**核冻结依赖。返回不可确认的原因，没问题返回 ``None``。"""
    if int(row.format_version or 0) >= 2:
        from app.accounting import mcp_actions

        return mcp_actions.freshness_problem(db, row)
    period = db.get(Period, row.period_id)
    if period is None:
        return "会计期间已不存在"
    if period.locked:
        return f"{period.code} 已结账，不能按原预览保存"

    dependencies = row.dependencies or {}
    frozen_subjects = dependencies.get("subjects") or {}
    subject_ids = sorted(int(k) for k in frozen_subjects)
    subjects = _subject_map(db, subject_ids)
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

    operations = row.operations or []
    update_ids = [int(op["voucher_id"]) for op in operations
                  if op.get("action") == "update_voucher"]
    vouchers = {}
    if update_ids:
        vouchers = {
            v.id: v for v in db.scalars(
                select(Voucher).options(selectinload(Voucher.entries))
                .where(Voucher.id.in_(update_ids))).all()
        }
    for op in operations:
        if op.get("action") != "update_voucher":
            continue
        voucher = vouchers.get(int(op["voucher_id"]))
        if voucher is None or voucher.book_id != row.book_id:
            return "原凭证已被删除"
        if voucher.status != "UNPOSTED":
            return f"凭证 {voucher.voucher_no} 已记账"
        if _snapshot(voucher, voucher.entries, subjects) != op.get("before"):
            return "原凭证内容已变化"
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
    # 提案行 = 执行幂等边界：双击、两标签页、重试只有一个事务能推进状态。
    #
    # ``populate_existing=True`` 不是可选项：``api/mcp_proposals.py::_load_owned``
    # 已经用 ``db.get`` 把这一行读进了**同一个 Session**（状态还是 PENDING），
    # 而 ORM 默认**不覆盖**已加载实例的属性 —— 不加这个参数，``FOR UPDATE``
    # 只是把行锁住，拿到的却仍是那个**陈旧的 PENDING**，第二个请求就会
    # 再落一遍业务（与 ``core/deps.py`` 里失败计数的同一处道理）。
    row = db.scalar(select(McpProposal).where(McpProposal.id == proposal_id)
                    .with_for_update()
                    .execution_options(populate_existing=True))
    if row is None or row.book_id != book_id or row.owner_user_id != user.id:
        raise ProposalNotFound("提案不存在")
    if row.status == STATUS_APPLIED:
        # 另一个请求已经成功：重新鉴权后返回**原回执**，不再调用业务服务。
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
    if not archive.can_access(db, user.id, link):
        raise ProposalStale("账套已收起且当前会话已结束，请重新打开账套后再确认")

    _lock_dependencies(db, row)
    problem = _freshness_problem(db, row)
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
        saved: list[tuple[dict, Voucher]] = []
        try:
            for op in row.operations or []:
                after = op["after"]
                entries = [{
                    "subject_id": int(entry["subject_id"]),
                    "direction": entry["direction"],
                    "amount": entry["amount"],       # 两位小数字符串，money() 再量化
                    "summary": entry.get("summary") or "",
                    "aux_ref": {},
                } for entry in after["entries"]]
                when = date.fromisoformat(after["voucher_date"])

                if op["action"] == "create_voucher":
                    voucher = create_voucher(
                        db, book_id=book_id, user=user, voucher_date=when,
                        entries=entries, remark=after.get("remark") or "",
                        attachments=int(after.get("attachments") or 0),
                        source="MANUAL", commit=False, enforce_date_order=True)
                    if voucher.period_id != row.period_id:
                        raise ProposalStale("新增凭证落到了别的会计期间，已整批撤销")
                else:
                    voucher = db.get(Voucher, int(op["voucher_id"]))
                    if voucher is None or voucher.book_id != book_id:
                        raise ProposalStale("原凭证已被删除")
                    update_voucher(
                        db, voucher, user,
                        {"voucher_date": when, "entries": entries,
                         "remark": after.get("remark") or "",
                         "attachments": int(after.get("attachments") or 0)},
                        expected_version=op.get("expected_version"), commit=False)
                saved.append((op, voucher))

            # **flush 后从库回读**，与冻结的右栏逐字段比 —— 只排除自动分配的凭证号。
            db.flush()
        except ValueError as exc:
            # 业务校验（借贷平衡、科目年度/末级、日期顺序等）在执行时才失败：
            # 这是「冻结之后依赖变了」，按 STALE 处理并提示重提，不是 500。
            raise ProposalStale(f"执行时业务校验未通过：{exc}") from exc
        # 快照要用的科目直接从冻结载荷取（与冻结时同一批 id，已经锁住）。
        subject_ids = {
            int(entry["subject_id"])
            for op in (row.operations or [])
            for entry in op["after"]["entries"]
        }
        subjects = _subject_map(db, subject_ids)

        results = []
        for op, voucher in saved:
            db.expire(voucher, ["entries"])
            real = _snapshot(voucher, voucher.entries, subjects)
            actual = real
            expected = op["after"]
            if op["action"] == "create_voucher":
                # 凭证号是「确认时按正常规则自动分配」的生成型字段，不算审批内容。
                actual = {k: v for k, v in actual.items() if k != "voucher_no"}
                expected = {k: v for k, v in expected.items() if k != "voucher_no"}
            if actual != expected:
                raise ProposalStale("保存结果与已确认的预览不一致，已整批撤销")
            results.append(real)
        log_after = {
            "proposal_id": row.id,
            "source_token_id": row.source_token_id,
            "source_token_name": row.source_token_name,
            "vouchers": [{"id": v.id, "voucher_no": v.voucher_no}
                         for _op, v in saved],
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
    "create_proposal", "execute_proposal", "read_proposal", "reject_proposal",
    "serialize",
]
