"""第二阶段 MCP 受控写入：严格动作模型、冻结、执行与密码策略。

**这一层做三件事：把 AI 的结构化动作变成一份服务端冻结的预览；按服务端
算出的密码策略决定「等人确认」还是「直接执行」；在执行时用共享领域服务
在同一个事务里落库并回读核对。**

**免身份验证的动作由 AI 直接执行**（用户 2026-11-14 定的口径）：记账、
反记账、结转损益、结账/反结账、科目创建/删除、两个月以内的凭证整理 ——
这些动作不需要身份验证，也就**不需要**用户点链接确认，调用即落库，提案行
记成 ``executed_directly``。需要身份验证的动作（删除凭证、有余额的科目
改名、两个月以外的整理）仍然产出待审提案，由本人复核密码确认后才落库。

动作族与用户 2026-11-14 确认的边界：

* 凭证删除、科目维护、凭证状态、凭证整理、损益结转、期间状态各为一族；
  一份提案只能含同一族（科目创建/改名/改编码/删除同属「科目」族）。
* 科目动作显式给年度；凭证动作按凭证清单；整理/结转/结账/反结账按目标
  期间。整理只允许明确单期，不开放整账套隐式整理。
* 密码策略只由服务端计算：删除凭证要密码；科目改名有余额要密码；改编码
  有余额或本年有已记账凭证时**直接禁止**（密码不能覆盖）；整理与**实际
  当前自然月**相差超过 2 个月要密码；其余免密码。旧格式提案保持首期规则。
"""
from __future__ import annotations

import logging
import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Annotated, Literal, Optional, Union

from pydantic import (AfterValidator, BaseModel, BeforeValidator, ConfigDict,
                      Field, model_validator)
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.accounting import organize as svc_organize
from app.accounting import periods as svc_periods
from app.accounting import subjects as svc_subjects
from app.accounting import vouchers as svc_vouchers
from app.accounting.audit_helper import log, voucher_snapshot
from app.accounting.proposal_fields import (CORRUPT_PROPOSAL_MESSAGE,
                                             object_list_of, object_of,
                                             operation_views_of,
                                             proposal_payload_problem)
from app.core.business_time import business_today
from app.accounting.mcp_proposals import (
    MAX_OPERATIONS, PROPOSAL_TTL_MINUTES, ProposalConflict, ProposalError,
    ProposalForbidden, ProposalInvalid, ProposalNotFound, ProposalStale,
    _RekeyNeeded, _as_mcp_error, _attach_rekey_info, _is_proposal_key_conflict,
    _now, _review_base, _run_with_rekey, rekey_for_conflict, serialize,
)
from app.accounting.util import find_period, input_text
from app.core.accounting_years import ACCOUNTING_YEAR_MAX, ACCOUNTING_YEAR_MIN
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.deps import DB_INT_MAX, is_read_only
from app.core.idempotency import request_hash
from app.mcp.params import unwrap_item_list
from app.models import Book, McpProposal, Period, Subject, SysUser, UserBook, Voucher
from app.models.bankstatement import BankStatementRow
from app.models.invoice import InvoiceRecord
from app.models.mcp_proposal import STATUS_APPLIED, STATUS_PENDING

log_ = logging.getLogger("cwq.mcp_actions")

#: 第二阶段冻结载荷的格式版本（旧提案仍是 1，按首期语义解析）。
FORMAT_VERSION = 2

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


def _valid_period_code(value: str) -> str:
    _parse_period_code(value)
    return value

#: 动作 → 动作族。一份提案只能含同一族。
ACTION_FAMILY = {
    "delete_voucher": "VOUCHER_DELETE",
    "create_subject": "SUBJECT",
    "rename_subject": "SUBJECT",
    "recode_subject": "SUBJECT",
    "delete_subject": "SUBJECT",
    "post_vouchers": "VOUCHER_STATUS",
    "unpost_vouchers": "VOUCHER_STATUS",
    "organize_vouchers": "ORGANIZE",
    "carry_forward_profit": "CARRY_FORWARD",
    "close_period": "PERIOD_STATUS",
    "unclose_period": "PERIOD_STATUS",
}

FAMILY_LABELS = {
    "VOUCHER_DELETE": "凭证删除",
    "SUBJECT": "科目维护",
    "VOUCHER_STATUS": "凭证状态",
    "ORGANIZE": "凭证整理",
    "CARRY_FORWARD": "损益结转",
    "PERIOD_STATUS": "期间状态",
}

#: 只能在单份提案里出现一次的动作族（一次结转、一次完整结账链）。
#: ``ORGANIZE`` 已放开为支持多期间批量整理（每个 period_code 只能出现一次）。
_SINGLE_ACTION_FAMILIES = {"CARRY_FORWARD", "PERIOD_STATUS"}

CATEGORIES = ("ASSET", "LIABILITY", "EQUITY", "COST", "PROFIT")


# --------------------------------------------------------------------- 入参


#: 科目编码入参。**类型是「字符串，或客户端转过来的数字」。**
#:
#: 客户端会把「能解析成数字的字符串」自动转成 JSON 数字 —— ``"1002"`` 这种
#: 合法编码也会被转走，纯 ``str`` 会先用 ``string_type`` 拒掉一条写对了的调用。
#: 归一交给 ``util.input_text``（与 MCP 文本入参同一份）；长度仍是 1~40。
#: 代价：前导零在客户端那一步就丢了（``"0101"`` → ``101``），服务端补不回来。
SubjectCode = Annotated[str, BeforeValidator(input_text),
                        Field(min_length=1, max_length=40)]


class _Op(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str


#: 凭证 id 数组。**通道层兼容**：有的客户端会把嵌套数组包成
#: ``{"item": [...]}``，单元素还会先压成标量（如 ``{"item": 999999}``）。
#: 见 ``app/mcp/params.py``。
_DbId = Annotated[int, Field(ge=1, le=DB_INT_MAX)]
VoucherIds = Annotated[list[_DbId], BeforeValidator(unwrap_item_list),
                       Field(min_length=1, max_length=200)]
PeriodCode = Annotated[str, Field(
                           min_length=7, max_length=7,
                           pattern=r"^\d{4}-(0[1-9]|1[0-2])$"),
                       AfterValidator(_valid_period_code)]


class DeleteVoucherOp(_Op):
    action: Literal["delete_voucher"]
    voucher_ids: VoucherIds


class CreateSubjectOp(_Op):
    action: Literal["create_subject"]
    year: int = Field(ge=ACCOUNTING_YEAR_MIN, le=ACCOUNTING_YEAR_MAX)
    code: SubjectCode
    name: str = Field(min_length=1, max_length=200)
    category: Literal["ASSET", "LIABILITY", "EQUITY", "COST", "PROFIT"]
    direction: Literal["DEBIT", "CREDIT"] = "DEBIT"
    parent_id: Optional[_DbId] = None
    carry_forward: bool = False


class RenameSubjectOp(_Op):
    action: Literal["rename_subject"]
    year: int = Field(ge=ACCOUNTING_YEAR_MIN, le=ACCOUNTING_YEAR_MAX)
    subject_id: _DbId
    name: str = Field(min_length=1, max_length=200)


class RecodeSubjectOp(_Op):
    action: Literal["recode_subject"]
    year: int = Field(ge=ACCOUNTING_YEAR_MIN, le=ACCOUNTING_YEAR_MAX)
    subject_id: _DbId
    code: SubjectCode


class DeleteSubjectOp(_Op):
    action: Literal["delete_subject"]
    year: int = Field(ge=ACCOUNTING_YEAR_MIN, le=ACCOUNTING_YEAR_MAX)
    subject_id: _DbId


class PostVouchersOp(_Op):
    action: Literal["post_vouchers"]
    voucher_ids: VoucherIds


class UnpostVouchersOp(_Op):
    action: Literal["unpost_vouchers"]
    voucher_ids: VoucherIds


class OrganizeVouchersOp(_Op):
    action: Literal["organize_vouchers"]
    period_code: PeriodCode
    strategy: Literal["SORT_DATE", "RENUM"] = "SORT_DATE"


class CarryForwardProfitOp(_Op):
    action: Literal["carry_forward_profit"]
    period_code: PeriodCode


class ClosePeriodOp(_Op):
    action: Literal["close_period"]
    period_code: PeriodCode
    auto_post: bool = True


class UnclosePeriodOp(_Op):
    action: Literal["unclose_period"]
    period_code: PeriodCode


ActionOperation = Annotated[
    Union[
        DeleteVoucherOp, CreateSubjectOp, RenameSubjectOp, RecodeSubjectOp,
        DeleteSubjectOp, PostVouchersOp, UnpostVouchersOp,
        OrganizeVouchersOp, CarryForwardProfitOp, ClosePeriodOp,
        UnclosePeriodOp,
    ],
    Field(discriminator="action"),
]


class AccountingProposalIn(BaseModel):
    """第二阶段提案入参。**未知动作/未知字段一律拒绝。**"""

    model_config = ConfigDict(extra="forbid")

    book_id: _DbId
    idempotency_key: str = Field(min_length=1, max_length=128)
    reason: str = ""
    operations: list[ActionOperation] = Field(
        min_length=1, max_length=MAX_OPERATIONS)

    @model_validator(mode="after")
    def _one_family(self) -> "AccountingProposalIn":
        families = {ACTION_FAMILY[op.action] for op in self.operations}
        if len(families) != 1:
            raise ValueError(
                "一份提案只能包含一种动作族"
                f"（当前包含：{'、'.join(sorted(FAMILY_LABELS[f] for f in families))}）")
        family = next(iter(families))
        if family in _SINGLE_ACTION_FAMILIES and len(self.operations) > 1:
            raise ValueError(
                f"{FAMILY_LABELS[family]}一份提案只能有一个动作"
                "（完整影响范围由服务端在该动作里给出）")
        voucher_ids = [
            vid for op in self.operations
            for vid in (getattr(op, "voucher_ids", None) or [])
        ]
        if len(voucher_ids) != len(set(voucher_ids)):
            raise ValueError("同一张凭证在一份提案里只能出现一次")
        subject_targets = [
            op.subject_id for op in self.operations
            if getattr(op, "subject_id", None) is not None
        ]
        if len(subject_targets) != len(set(subject_targets)):
            raise ValueError("同一个科目在一份提案里只能出现一次")
        period_targets = [
            op.period_code for op in self.operations
            if getattr(op, "period_code", None)
        ]
        if len(period_targets) != len(set(period_targets)):
            raise ValueError("同一个期间在一份提案里只能出现一次")
        return self


# --------------------------------------------------------------------- 冻结结果


@dataclass
class Frozen:
    operations: list[dict]
    dependencies: dict
    preview_digest: str
    requires_password: bool
    password_reason: str
    action_family: str
    period_id: Optional[int]
    period_code: str


# --------------------------------------------------------------------- 公共小工具


def _invalid(message: str) -> ProposalInvalid:
    return ProposalInvalid(message)


def _period_by_code(db: Session, book_id: int, code: str) -> Period:
    try:
        year, month = _parse_period_code(code)
        return find_period(db, book_id, date(year, month, 1))
    except ValueError as exc:
        raise _invalid(str(exc)) from exc


def _period_dep(period: Period) -> dict:
    return {
        "id": period.id, "code": period.code, "year": period.year,
        "month": period.month, "ord": period.ord,
        "locked": bool(period.locked), "version": int(period.version or 0),
    }


def _voucher_dep(voucher: Voucher) -> dict:
    return {
        "voucher_no": voucher.voucher_no,
        "status": voucher.status,
        "version": svc_vouchers.version_token(voucher.updated_at),
        "period_id": voucher.period_id,
    }


def _subject_dep(db: Session, subject: Subject) -> dict:
    facts = svc_subjects.subject_facts(db, subject)
    return {
        "snapshot": facts["snapshot"],
        "has_balance": bool(facts["has_balance"]),
        "has_posted_entries": bool(facts["has_posted_entries"]),
        "has_nonzero_opening": bool(facts["has_nonzero_opening"]),
        "can_change_code": bool(facts["can_change_code"]),
        "code_blockers": list(facts["code_blockers"]),
        "code_lock_reasons": list(facts["code_lock_reasons"]),
        "delete_blockers": list(facts["delete_blockers"]),
        "balances": facts["balances"],
        "nonzero_balance_subject_ids": facts["nonzero_balance_subject_ids"],
    }


def _load_subject(db: Session, book_id: int, subject_id: int, year: int) -> Subject:
    subject = db.get(Subject, subject_id)
    if subject is None or subject.book_id != book_id:
        raise _invalid(f"科目 id={subject_id} 不存在或不属于本账套")
    if subject.year != year:
        raise _invalid(
            f"科目 {subject.code} 属于 {subject.year} 年度，与提案声明的 {year} 年不一致")
    return subject


def _call(fn, *args, **kwargs):
    """把领域层的用户错误统一翻成提案 400。"""
    try:
        return fn(*args, **kwargs)
    except svc_subjects.SubjectWriteError as exc:
        raise _invalid(exc.message) from exc
    except ValueError as exc:
        raise _invalid(str(exc)) from exc


def _subject_expected(subject: Subject, **changes) -> dict:
    out = svc_subjects.subject_snapshot(subject)
    out.update(changes)
    return out


def _check_subject_name(name: str) -> str:
    value = (name or "").strip()
    if not value:
        raise _invalid("科目名称不能为空")
    return value


def current_month_index() -> int:
    """业务日历下的自然年/月序号（不取进程本地日期）。"""
    today = business_today()
    return today.year * 12 + today.month


def _month_index(year: int, month: int) -> int:
    return int(year) * 12 + int(month)


def organize_password_distance(period: Period) -> int:
    return abs(current_month_index() - _month_index(period.year, period.month))


# --------------------------------------------------------------------- 冻结


def _periods_by_id(db: Session, period_ids) -> dict[int, Period]:
    wanted = {int(pid) for pid in period_ids if pid is not None}
    if not wanted:
        return {}
    return {
        row.id: row
        for row in db.scalars(select(Period).where(Period.id.in_(sorted(wanted)))).all()
    }


def _subjects_by_id(db: Session, subject_ids) -> dict[int, Subject]:
    wanted = {int(sid) for sid in subject_ids if sid is not None}
    if not wanted:
        return {}
    return {
        row.id: row
        for row in db.scalars(select(Subject).where(Subject.id.in_(sorted(wanted)))).all()
    }


def _freeze_voucher_deps(db: Session, deps: dict, voucher_ids) -> dict[int, Period]:
    ids = sorted({int(i) for i in voucher_ids})
    if not ids:
        return {}
    rows = db.scalars(
        select(Voucher).where(Voucher.id.in_(ids), Voucher.book_id == deps["book_id"])
        .order_by(Voucher.id)).all()
    periods = _periods_by_id(db, (voucher.period_id for voucher in rows))
    for voucher in rows:
        deps["vouchers"][str(voucher.id)] = _voucher_dep(voucher)
        period = periods.get(voucher.period_id)
        if period is not None:
            deps["periods"][str(period.id)] = _period_dep(period)
    return periods


def _freeze(db: Session, *, book_id: int, payload: "AccountingProposalIn") -> Frozen:
    """只读地把入参变成冻结载荷。**这里一个字节都不写。**"""
    if len(payload.operations) > MAX_OPERATIONS:
        raise _invalid(f"一份提案最多 {MAX_OPERATIONS} 个动作")

    family = ACTION_FAMILY[payload.operations[0].action]
    operations: list[dict] = []
    deps: dict = {
        "format_version": FORMAT_VERSION,
        "action_family": family,
        "book_id": book_id,
        "request": payload.model_dump(mode="json"),
        "periods": {},
        "vouchers": {},
        "subjects": {},
        "subject_years": [],
    }
    subject_years: set[int] = set()
    requires_password = False
    reasons: list[str] = []
    rep_period: Optional[Period] = None
    touched_periods: dict[int, Period] = {}
    errors: list[str] = []

    def remember_period(period: Optional[Period]) -> None:
        nonlocal rep_period
        if period is None:
            return
        deps["periods"][str(period.id)] = _period_dep(period)
        touched_periods[period.id] = period
        if rep_period is None or period.ord < rep_period.ord:
            rep_period = period

    def _freeze_one(op) -> None:
        nonlocal requires_password
        action = op.action

        if action == "delete_voucher":
            ids = sorted(set(op.voucher_ids))
            preview = _call(svc_vouchers.preview_delete_vouchers, db, book_id, ids)
            if not preview["deletable"]:
                raise _invalid(preview["blocked_reason"] or "这些凭证不能删除")
            periods = _freeze_voucher_deps(db, deps, ids)
            for row in preview["vouchers"]:
                period = periods.get(int(row["period_id"]))
                if period is None:
                    raise _invalid("会计期间不存在")
                if period.locked:
                    raise _invalid(f"{period.code} 已结账，不能删除凭证")
                remember_period(period)
            before = {
                "vouchers": preview["vouchers"],
                "invoice_records": preview["invoice_records"],
                "bank_statement_rows": preview["bank_statement_rows"],
                "gap_impact": preview["gap_impact"],
            }
            after = {
                "deleted_voucher_ids": ids,
                "released_invoice_record_ids": sorted(
                    r["id"] for r in preview["invoice_records"]),
                "released_bank_statement_row_ids": sorted(
                    r["id"] for r in preview["bank_statement_rows"]),
                "gap_impact_after": [
                    {
                        "period_id": impact["period_id"],
                        "period": impact["period"],
                        "removed_nos": impact["removed_nos"],
                        "gaps_after": impact["gaps_after"],
                        "fixable": impact["fixable"],
                        "stuck": impact["stuck"],
                    }
                    for impact in preview["gap_impact"]
                ],
            }
            requires_password = True
            reasons.append("删除会抹掉一张已经存进账里的凭证")
            operations.append({
                "action": action,
                "voucher_id": ids[0] if len(ids) == 1 else None,
                "before": before,
                "after": after,
                "impact": after,
            })

        elif action == "create_subject":
            year = int(op.year)
            subject_years.add(year)
            code = _call(svc_subjects.normalize_code, op.code)
            exists = db.scalar(select(Subject.id).where(
                Subject.book_id == book_id, Subject.year == year,
                Subject.code == code))
            if exists is not None:
                raise _invalid(f"科目编码已存在: {code}")
            parent = _call(svc_subjects.check_parent, db, db.get(Book, book_id),
                           op.parent_id, None, year)
            if parent is not None:
                _call(svc_subjects.assert_no_own_balance, db, parent,
                      action=f"在它下面新建子科目 {code}")
                deps["subjects"][str(parent.id)] = _subject_dep(db, parent)
            if op.carry_forward and op.category != "PROFIT":
                raise _invalid(
                    f"科目 {code} {op.name} 不是损益类，不能标记为结转科目")
            name = _check_subject_name(op.name)
            after = {
                "id": None, "code": code, "name": name, "category": op.category,
                "direction": op.direction, "parent_id": op.parent_id,
                "level": (parent.level + 1) if parent else 1,
                "is_leaf": True, "carry_forward": op.category == "PROFIT",
                "active": True, "sort_no": 0, "year": year,
            }
            operations.append({
                "action": action, "voucher_id": None, "before": None,
                "after": after, "impact": {"created": after},
            })

        elif action == "rename_subject":
            subject = _load_subject(db, book_id, op.subject_id, int(op.year))
            subject_years.add(subject.year)
            deps["subjects"][str(subject.id)] = _subject_dep(db, subject)
            facts = deps["subjects"][str(subject.id)]
            name = _check_subject_name(op.name)
            before = svc_subjects.subject_snapshot(subject)
            after = _subject_expected(subject, name=name)
            if facts["has_balance"]:
                requires_password = True
                reasons.append(
                    f"科目 {subject.code} 还有余额（含下级、已记账口径）")
            operations.append({
                "action": action, "voucher_id": None, "before": before,
                "after": after, "impact": {"has_balance": facts["has_balance"]},
            })

        elif action == "recode_subject":
            subject = _load_subject(db, book_id, op.subject_id, int(op.year))
            subject_years.add(subject.year)
            deps["subjects"][str(subject.id)] = _subject_dep(db, subject)
            facts = deps["subjects"][str(subject.id)]
            if not facts["can_change_code"]:
                raise _invalid(
                    f"科目 {subject.code} 不能修改编码：" +
                    "；".join(facts["code_lock_reasons"]))
            code = _call(svc_subjects.normalize_code, op.code)
            duplicate = db.scalar(select(Subject.id).where(
                Subject.book_id == book_id, Subject.year == subject.year,
                Subject.code == code, Subject.id != subject.id).limit(1))
            if duplicate is not None:
                raise _invalid(f"科目编码已存在: {code}")
            before = svc_subjects.subject_snapshot(subject)
            after = _subject_expected(subject, code=code)
            operations.append({
                "action": action, "voucher_id": None, "before": before,
                "after": after, "impact": {"can_change_code": True},
            })

        elif action == "delete_subject":
            subject = _load_subject(db, book_id, op.subject_id, int(op.year))
            subject_years.add(subject.year)
            deps["subjects"][str(subject.id)] = _subject_dep(db, subject)
            facts = deps["subjects"][str(subject.id)]
            if facts["has_balance"]:
                raise _invalid(
                    f"科目 {subject.code} 仍有余额（含下级、已记账口径），不能删除")
            if facts["has_posted_entries"]:
                raise _invalid(
                    f"科目 {subject.code} 本年仍有已记账凭证引用，不能删除")
            if facts["delete_blockers"]:
                raise _invalid(
                    f"科目 {subject.code} {subject.name} 仍被引用，不能删除："
                    f"{'、'.join(facts['delete_blockers'])}")
            before = svc_subjects.subject_snapshot(subject)
            after = {"subject_id": subject.id, "deleted": True}
            operations.append({
                "action": action, "voucher_id": None, "before": before,
                "after": after, "impact": {"deleted": before},
            })

        elif action in ("post_vouchers", "unpost_vouchers"):
            target = "POSTED" if action == "post_vouchers" else "UNPOSTED"
            ids = sorted(set(op.voucher_ids))
            preview = _call(svc_vouchers.preview_voucher_status, db, book_id, ids,
                            target=target)
            if preview["blocked_reason"]:
                raise _invalid(preview["blocked_reason"])
            if not preview["changed_ids"]:
                raise _invalid(
                    f"这些凭证当前都已经是 {target} 状态，没有需要变更的内容")
            periods = _freeze_voucher_deps(db, deps, ids)
            for row in preview["vouchers"]:
                period = periods.get(int(row["period_id"])) if row.get("period_id") else None
                remember_period(period)
            after = {
                "target_status": target,
                "changed_ids": preview["changed_ids"],
                "vouchers": [
                    {"id": r["id"], "voucher_no": r["voucher_no"],
                     "status": r["status"], "target_status": target}
                    for r in preview["vouchers"]
                ],
            }
            operations.append({
                "action": action, "voucher_id": None,
                "before": {"vouchers": preview["vouchers"]},
                "after": after, "impact": after,
            })

        elif action == "organize_vouchers":
            period = _period_by_code(db, book_id, op.period_code)
            if period.locked:
                raise _invalid(f"{period.code} 已结账，不能整理凭证")
            preview = _call(svc_organize.preview_organize, db,
                            book_id=book_id, period_id=period.id,
                            strategy=op.strategy)
            if preview.get("blocked_reason"):
                raise _invalid(preview["blocked_reason"])
            if not preview["changed_count"]:
                raise _invalid(f"{period.code} 没有需要改号的凭证")
            remember_period(period)
            _freeze_voucher_deps(
                db, deps, [c["voucher_id"] for c in preview["changes"]])
            before = {
                "period_id": period.id, "period": period.code,
                "changes": preview["changes"], "gaps": preview["gaps"],
            }
            after = {
                "period_id": period.id, "period": period.code,
                "strategy": op.strategy,
                "changes": [
                    {"voucher_id": c["voucher_id"], "old_no": c["old_no"],
                     "new_no": c["new_no"], "changed": c["changed"]}
                    for c in preview["changes"]
                ],
                "changed_count": preview["changed_count"],
            }
            impact = organize_password_distance(period)
            if impact > 2:
                requires_password = True
                reasons.append(
                    f"整理期间 {period.code} 距现在 {impact} 个月，超过了 2 个月")
            operations.append({
                "action": action, "voucher_id": None, "before": before,
                "after": after, "impact": {"changed_count": preview["changed_count"]},
            })

        elif action == "carry_forward_profit":
            period = _period_by_code(db, book_id, op.period_code)
            preview = _call(svc_periods.preview_carry_forward, db, book_id, period)
            if preview.get("blocked_reason"):
                raise _invalid(preview["blocked_reason"])
            remember_period(period)
            # **上一期也要进依赖集合。** 结转执行时会锁「上一期 → 本期」
            # （``_lock_carry_forward``，ord 升序）；依赖里只有本期的话，
            # 执行期就是先锁本期、再锁上一期 —— 与网页写路径**相反**，
            # 两条路撞上就是 PostgreSQL 死锁。
            prev = db.scalar(select(Period).where(
                Period.book_id == book_id, Period.ord == period.ord - 1))
            if prev is not None:
                deps["periods"][str(prev.id)] = _period_dep(prev)
            existing_ids = [v["id"] for v in preview["existing_vouchers"]]
            _freeze_voucher_deps(db, deps, existing_ids)
            subject_ids = {
                int(e["subject_id"])
                for v in preview["vouchers"] for e in v["entries"]
            }
            if preview.get("profit_subject"):
                subject_ids.add(int(preview["profit_subject"]["subject_id"]))
            subjects = _subjects_by_id(db, subject_ids)
            for sid in sorted(subject_ids):
                subject = subjects.get(sid)
                if subject is None:
                    continue
                deps["subjects"][str(subject.id)] = _subject_dep(db, subject)
                # 科目也要按年度加锁：只登记进 ``subjects`` 的话，
                # ``lock_dependencies`` 既不会锁这一年的科目行，也不会刷新
                # 它们，锁内重验读到的就是冻结时的旧余额。
                subject_years.add(subject.year)
            before = {
                "period_id": period.id, "period": period.code,
                "existing_ids": existing_ids,
                "existing_vouchers": preview["existing_vouchers"],
                "removed": preview["removed"],
                "renumbered": preview.get("renumbered", []),
                "keep_posted": preview["keep_posted"],
            }
            after = {
                "period_id": period.id, "period": period.code,
                "profit_subject": preview["profit_subject"],
                "income": preview["income"], "expense": preview["expense"],
                "vouchers": preview["vouchers"], "removed": preview["removed"],
                # 重做结转会压紧号段：这几张的号会往前挪。列出来，
                # 审核页上才看得见「谁的号要变」。
                "renumbered": preview.get("renumbered", []),
                "keep_posted": preview["keep_posted"],
            }
            operations.append({
                "action": action, "voucher_id": None, "before": before,
                "after": after, "impact": after,
            })

        elif action == "close_period":
            period = _period_by_code(db, book_id, op.period_code)
            if period.locked:
                raise _invalid(f"{period.code} 已经结账")
            preview = _call(svc_periods.preview_close, db, book_id, period,
                            op.auto_post)
            if preview.get("blocked_reason"):
                raise _invalid(preview["blocked_reason"])
            remember_period(period)
            chain_ids = [int(row["period_id"]) for row in preview["period_chain"]]
            periods = _periods_by_id(db, chain_ids)
            for pid in chain_ids:
                row = periods.get(pid)
                if row is not None:
                    deps["periods"][str(row.id)] = _period_dep(row)
            auto_ids = [
                v["id"] for row in preview["period_chain"]
                for v in row["will_auto_post"]
            ]
            _freeze_voucher_deps(db, deps, auto_ids)
            after = {
                "period_id": period.id, "period": period.code,
                "target_status": "LOCKED", "auto_post": bool(op.auto_post),
                "expected_version": int(period.version or 0),
                "will_lock_periods": preview["will_lock_periods"],
                "auto_posted_count": preview["auto_posted_count"],
                "auto_post_ids": sorted(auto_ids),
            }
            operations.append({
                "action": action, "voucher_id": None,
                "before": {"period": period.code,
                           "period_chain": preview["period_chain"]},
                "after": after, "impact": after,
            })

        elif action == "unclose_period":
            period = _period_by_code(db, book_id, op.period_code)
            if not period.locked:
                raise _invalid(f"{period.code} 及其之后的期间都未结账，无需反结账")
            preview = _call(svc_periods.preview_unclose, db, book_id, period)
            remember_period(period)
            chain_ids = [int(row["period_id"]) for row in preview["period_chain"]]
            periods = _periods_by_id(db, chain_ids)
            for pid in chain_ids:
                p = periods.get(pid)
                if p is not None:
                    deps["periods"][str(p.id)] = _period_dep(p)
            unpost_ids = [
                v["id"] for row in preview["period_chain"]
                for v in row["will_unpost"]
            ]
            _freeze_voucher_deps(db, deps, unpost_ids)
            after = {
                "period_id": period.id, "period": period.code,
                "expected_version": int(period.version or 0),
                "will_unlock_periods": preview["periods"],
                "will_unpost_vouchers": preview["will_unpost_vouchers"],
                "total_vouchers": preview["total_vouchers"],
                "will_unpost_ids": sorted(unpost_ids),
            }
            operations.append({
                "action": action, "voucher_id": None,
                "before": {"period": period.code,
                           "periods": preview["periods"],
                           "period_chain": preview["period_chain"]},
                "after": after, "impact": after,
            })

        else:  # pragma: no cover - Pydantic 联合已挡住
            raise _invalid(f"未知动作：{action}")

    multi = len(payload.operations) > 1
    for idx, op in enumerate(payload.operations, start=1):
        try:
            _freeze_one(op)
        except ProposalInvalid as exc:
            if multi:
                tag = getattr(op, "period_code", None) or getattr(op, "subject_id", None)
                extra = f"，{tag}" if tag is not None else ""
                errors.append(f"第 {idx} 个动作（{op.action}{extra}）：{exc.message}")
            else:
                errors.append(exc.message)

    if errors:
        if len(errors) == 1:
            raise _invalid(errors[0])
        raise _invalid("提案共有 " + str(len(errors)) + " 处校验未通过：\n" + "\n".join(
            f"- {msg}" for msg in errors[:20]))

    ordered_periods = sorted(touched_periods.values(), key=lambda p: p.ord)
    if len(ordered_periods) == 0:
        period_code_label = ""
    elif len(ordered_periods) == 1:
        period_code_label = ordered_periods[0].code
    else:
        first_p, last_p = ordered_periods[0], ordered_periods[-1]
        if first_p.year == last_p.year:
            period_code_label = f"{first_p.code}~{last_p.month:02d}"
        else:
            period_code_label = f"{first_p.code}~{last_p.year % 100:02d}-{last_p.month:02d}"

    deps["subject_years"] = sorted(subject_years)
    digest = request_hash({
        "format_version": FORMAT_VERSION,
        "book_id": book_id,
        "action_family": family,
        "requires_password": bool(requires_password),
        "password_reason": "；".join(reasons),
        "operations": operations,
        "dependencies": deps,
    })
    return Frozen(
        operations=operations,
        dependencies=deps,
        preview_digest=digest,
        requires_password=bool(requires_password),
        password_reason="；".join(reasons),
        action_family=family,
        period_id=rep_period.id if len(ordered_periods) == 1 else None,
        period_code=period_code_label,
    )


def request_digest(payload: "AccountingProposalIn") -> str:
    return request_hash({
        "format_version": FORMAT_VERSION,
        "book_id": payload.book_id,
        "reason": payload.reason,
        "operations": payload.model_dump(mode="json")["operations"],
    })


# --------------------------------------------------------------------- 创建提案


def create_accounting_proposal(principal, payload: "AccountingProposalIn") -> dict:
    """MCP 入口：提交第二阶段账务变更。

    **免身份验证的动作在这里直接落库**（不产出待审提案，也就没有审核链接）；
    需要身份验证的动作产出一张待审提案，由本人复核密码确认后才落库。

    「同一把键配了另一份内容」不再硬拒：按本次内容派生新键重来（与凭证提案
    同一个兜底，见 ``mcp_proposals.rekey_for_conflict``）。旧键的提案不被
    修改或续期。
    """
    try:
        return _run_with_rekey(
            lambda p, rekeyed_from: _create_accounting_proposal(
                principal, p, rekeyed_from=rekeyed_from),
            payload)
    except ProposalError as exc:
        raise _as_mcp_error(exc) from exc


def _create_accounting_proposal(
    principal, payload: "AccountingProposalIn", *,
    rekeyed_from: Optional[dict] = None,
) -> dict:
    from app.mcp import auth as mcp_auth

    if settings.mcp_proposals_kill_switch:
        raise ProposalForbidden("MCP 受控写入已被紧急关闭")
    if not settings.mcp_accounting_proposals_enabled:
        raise ProposalForbidden("MCP 账务变更提案功能已关闭")

    db = SessionLocal()
    try:
        if not mcp_auth.token_can_propose_accounting(
                db, principal.token_id, principal.user_id):
            raise ProposalForbidden(
                "该令牌没有提交账务变更提案的能力，或已失效/轮换")
        link = db.scalar(select(UserBook).where(
            UserBook.user_id == principal.user_id,
            UserBook.book_id == payload.book_id))
        if link is None:
            raise ProposalForbidden("没有该账套的访问权限")
        if is_read_only(link.role):
            raise ProposalForbidden("当前账套为只读权限，不能提交修改提案")
        if db.get(Book, payload.book_id) is None:
            raise ProposalNotFound("账套不存在")

        digest = request_digest(payload)
        existing = db.scalar(select(McpProposal).where(
            McpProposal.source_token_id == principal.token_id,
            McpProposal.idempotency_key == payload.idempotency_key))
        if existing is not None:
            if existing.request_digest == digest:
                out = serialize(db, existing, validate=True)
                return _attach_rekey_info(db, out, rekeyed_from,
                                          created_new=False)
            # **同键异内容**：按本次内容派生新键重来，不叫 agent「换键重试」。
            new_key, same = rekey_for_conflict(
                db, token_id=principal.token_id, digest=digest)
            if same is not None:
                out = serialize(db, same, validate=True)
                return _attach_rekey_info(
                    db, out, rekeyed_from or {
                        "proposal_id": existing.id,
                        "idempotency_key": existing.idempotency_key,
                    }, created_new=False)
            raise _RekeyNeeded(
                old_proposal_id=existing.id,
                old_key=existing.idempotency_key, new_key=new_key)

        frozen = _freeze(db, book_id=payload.book_id, payload=payload)
        row = McpProposal(
            id=secrets.token_urlsafe(24),
            book_id=payload.book_id,
            owner_user_id=principal.user_id,
            source_token_id=principal.token_id,
            source_token_name=principal.token_name,
            period_id=frozen.period_id,
            period_code=frozen.period_code,
            idempotency_key=payload.idempotency_key,
            request_digest=digest,
            format_version=FORMAT_VERSION,
            action_family=frozen.action_family,
            requires_password=frozen.requires_password,
            password_reason=frozen.password_reason,
            reason=payload.reason or "",
            operations=frozen.operations,
            dependencies=frozen.dependencies,
            preview_digest=frozen.preview_digest,
            status=STATUS_PENDING,
            expires_at=_now() + timedelta(minutes=PROPOSAL_TTL_MINUTES),
        )

        if not frozen.requires_password:
            # 免身份验证：**直接执行**，不等本人确认，也没有审核链接。
            # 刻意不提前 ``db.add(row)``：提前加入会话会在加锁/执行期的
            # SELECT 时触发 autoflush，并发撞上 ``uq_mcp_proposal_token_key``
            # 就会绕开 ``_commit_or_conflict`` 直接变成未处理的 500。
            out = _execute_directly(db, principal, row)
            # 并发同键同内容时交回的是**先落地那份**的回执（id 不是本次的
            # row），那不是本次新建的提案。
            return _attach_rekey_info(
                db, out, rekeyed_from, created_new=(out.get("id") == row.id))

        # **要给人看审核链接了才查基址** —— 没配 MCP_REVIEW_BASE_URL 的
        # 服务器照样能直接改账，只是不产出待审提案。
        _review_base()   # 配置缺失/不可信时提前拒绝，不留一张点不开的提案

        db.add(row)
        log(
            db, action="MCP_PROPOSE", entity="mcp_proposal", entity_id=row.id,
            user=SimpleNamespace(id=principal.user_id,
                                 username=principal.username),
            book_id=payload.book_id,
            detail=(f"AI 提交待审账务变更提案 {row.id}："
                    f"{FAMILY_LABELS[frozen.action_family]} "
                    f"{len(frozen.operations)} 个动作"
                    f"（来源令牌 {principal.token_name}）"),
            after={
                "proposal_id": row.id,
                "source_token_id": principal.token_id,
                "action_family": frozen.action_family,
                "actions": [op["action"] for op in frozen.operations],
                "requires_password": frozen.requires_password,
            },
        )
        conflict = _commit_or_conflict(db, principal, payload.idempotency_key, digest)
        if conflict is not None:
            out = serialize(db, conflict, validate=True)
            return _attach_rekey_info(db, out, rekeyed_from, created_new=False)
        db.refresh(row)
        out = serialize(db, row)
        return _attach_rekey_info(db, out, rekeyed_from, created_new=True)
    finally:
        db.close()


def _commit_or_conflict(db: Session, principal, idempotency_key: str,
                        digest: str) -> Optional[McpProposal]:
    """提交本次改动。

    **同键并发**（两个请求同时用同一个幂等键，唯一约束撞了）时：回滚本次
    改动，把**先落地的那一份**交回去 —— 绝不落两次。
    """
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        if not isinstance(exc, IntegrityError) or not _is_proposal_key_conflict(exc):
            raise
        existing = db.scalar(select(McpProposal).where(
            McpProposal.source_token_id == principal.token_id,
            McpProposal.idempotency_key == idempotency_key))
        if existing is None:
            raise ProposalConflict("提案写入冲突，请用原幂等键重试")
        if existing.request_digest != digest:
            # 并发：同键被另一份内容抢先占用 —— 与顺序到达时同一套兜底，
            # 按本次内容派生新键重来（事务已回滚，这次执行没有落地）。
            new_key, _same = rekey_for_conflict(
                db, token_id=principal.token_id, digest=digest)
            raise _RekeyNeeded(
                old_proposal_id=existing.id,
                old_key=existing.idempotency_key, new_key=new_key)
        return existing
    return None


def _executed_receipt(db: Session, principal, row: McpProposal) -> Optional[dict]:
    """同键并发时，**先落地的那一份**的回执。

    只认同一把幂等键、同一份内容（同一 request_digest）且**已经执行完**
    （APPLIED）的那一份。别的键、别的内容、还没落地的 —— 都不算。

    ``no_autoflush`` 是必须的：本次那行还没提交，一刷就撞唯一约束。
    """
    with db.no_autoflush:
        existing = db.scalar(select(McpProposal).where(
            McpProposal.source_token_id == principal.token_id,
            McpProposal.idempotency_key == row.idempotency_key))
        if existing is None or existing.status != STATUS_APPLIED:
            return None
        if existing.request_digest != row.request_digest:
            return None
        return serialize(db, existing)


def _execute_directly(db: Session, principal, row: McpProposal) -> dict:
    """免身份验证的动作：**直接执行**，不等本人确认，也没有审核链接。

    **照样要锁内重验**：冻结与执行之间账上可能已经变了（别人刚好记了一笔，
    余额翻了）。变了就整批撤销 —— 不拿旧预览改新账。
    """
    user = db.get(SysUser, principal.user_id)
    if user is None:
        raise ProposalForbidden("令牌绑定的用户已不存在")
    actions = [
        op.get("action") for op in object_list_of(row.operations)
    ]
    failure = {
        "id": row.id,
        "book_id": row.book_id,
        "action_family": row.action_family,
        "actions": actions,
        "reason": row.reason or "",
    }
    try:
        problem = proposal_payload_problem(row)
        if problem:
            raise ProposalStale(
                f"{problem}。这次改动**没有执行**，账上一个数都没变。")
        lock_dependencies(db, row)
        problem = freshness_problem(db, row)
        if problem:
            # **同键并发**：同一把幂等键的另一个请求可能刚刚落地了 ——
            # 账变了的正是它干的活。那就把**它的回执**交回去（工具说明承诺
            # 「同一个幂等键拿到的是同一份回执」），而不是叫 AI 重新提交：
            # 重新提交要用新键，等于把同一件事做两遍。
            receipt = _executed_receipt(db, principal, row)
            if receipt is not None:
                db.rollback()
                return receipt
            # 直接执行没有「待审提案」可交 —— 说清楚是「这次没执行」。
            raise ProposalStale(f"{problem}。这次改动**没有执行**，账上一个数都没变。")
        try:
            results = execute_frozen(db, row, user)
        except ValueError as exc:
            # 执行期的业务校验没过（期间已结账、仍有未记账凭证……）。
            # 说清楚是哪一条 —— 直接冒泡会退化成 internal_error，
            # 调用方只拿到一个请求号，什么也做不了。
            raise ProposalStale(f"执行时业务校验未通过：{exc}") from exc
        row.status = STATUS_APPLIED
        row.result = results
        row.error = None
        row.decided_at = _now()
        row.executed_directly = True
        # 没有人确认过 —— 确认人留空，别在履历里写一个不存在的人。
        row.confirmed_by = None
        row.confirmed_user_id = None
        db.add(row)
        log(
            db, action="MCP_EXECUTE", entity="mcp_proposal", entity_id=row.id,
            user=user, book_id=row.book_id,
            detail=(f"AI 直接执行账务变更 {row.id}："
                    f"{FAMILY_LABELS.get(row.action_family, row.action_family)} "
                    f"{len(results)} 个动作（来源令牌 {row.source_token_name}）"),
            before={"status": STATUS_PENDING},
            after={
                "proposal_id": row.id,
                "source_token_id": row.source_token_id,
                "action_family": row.action_family,
                "actions": actions,
                "results": results,
            },
        )
        conflict = _commit_or_conflict(db, principal, row.idempotency_key,
                                      row.request_digest)
        if conflict is not None:
            return serialize(db, conflict)
    except _RekeyNeeded:
        # 并发撞键（同键被另一份内容占用）不是执行失败：本次事务已回滚、
        # 账上一个数都没变，入口会换键重来。别记成 MCP_EXECUTE_FAILED，
        # 否则审计里会凭空多出一条「执行失败」。
        raise
    except Exception as exc:
        try:
            db.rollback()
        except Exception:  # pragma: no cover - 连接断了也不能改写原结论
            log_.warning("直接执行失败后回滚失败 proposal=%s",
                         failure["id"], exc_info=True)
        _audit_direct_failure(principal, failure, exc)
        raise
    # 提交之后账就落库了。**这里再出错也不能记成「执行失败」** ——
    # 那会让同一次改动既有成功审计又有失败审计。
    db.refresh(row)
    return serialize(db, row)


def _audit_direct_failure(principal, failure: dict, exc: Exception) -> None:
    """直接执行失败：**独立会话**留痕。

    业务事务已经回滚，这条审计若还挂在同一个事务上就一起没了 ——
    最该留痕的失败路径反而没有痕迹。
    """
    try:
        with SessionLocal.begin() as audit_db:
            log(
                audit_db, action="MCP_EXECUTE_FAILED", entity="mcp_proposal",
                entity_id=failure["id"],
                user=SimpleNamespace(id=principal.user_id,
                                     username=principal.username),
                book_id=failure["book_id"],
                detail=(f"AI 直接执行账务变更 {failure['id']} 失败：{exc}"
                        "（本次改动已整批回滚，账上一个数都没变）"),
                after={
                    "action_family": failure["action_family"],
                    "actions": failure["actions"],
                    # 提案行随回滚一起没了 —— AI 给的理由得留在审计里。
                    "reason": failure["reason"],
                },
            )
    except Exception:  # pragma: no cover - 审计失败不改变原结论
        log_.warning("直接执行失败审计写入失败 proposal=%s",
                     failure["id"], exc_info=True)


# --------------------------------------------------------------------- 锁与重验


def lock_dependencies(db: Session, row: McpProposal) -> None:
    """系统一致锁序：发票批次 → 期间 ord → 凭证 id → 科目年度。

    批次排在最前，与「确认生成」、批量删除的顺序一致：删凭证时
    ``delete_voucher`` 还要锁批次，若这里先拿期间，就会与先拿批次、
    再等期间的那一边交叉死锁。
    """
    from app.invoice.release import lock_batches_for_vouchers

    problem = proposal_payload_problem(row)
    if problem:
        raise ProposalStale(problem)
    deps = object_of(row.dependencies)
    voucher_deps = object_of(deps.get("vouchers"))
    lock_batches_for_vouchers(
        db, sorted(int(k) for k in voucher_deps))
    period_deps = object_of(deps.get("periods"))
    period_rows = sorted(
        ((int(v.get("ord", 0)), int(k)) for k, v in period_deps.items()),
        key=lambda item: item[0])
    period_ids = [pid for _ord, pid in period_rows]
    if period_ids:
        list(db.scalars(
            select(Period)
            .where(Period.book_id == row.book_id, Period.id.in_(period_ids))
            .order_by(Period.ord)
            .with_for_update()
            .execution_options(populate_existing=True)).all())

    voucher_ids = sorted(int(k) for k in voucher_deps)
    if voucher_ids:
        # 与期间一样：锁完把 ORM 对象刷成库里的现状。只加锁不刷新的话，
        # 重验（``_freeze`` 再跑一遍）读到的还是 identity map 里的旧状态。
        list(db.scalars(
            select(Voucher)
            .where(Voucher.book_id == row.book_id, Voucher.id.in_(voucher_ids))
            .order_by(Voucher.id)
            .options(selectinload(Voucher.entries))
            .with_for_update()
            .execution_options(populate_existing=True)).all())

    svc_subjects.lock_subject_years(
        db, row.book_id, deps.get("subject_years") or [])


def _delete_core(ops: list[dict]) -> list[dict]:
    """删除提案的实质依赖：目标凭证内容 + 释放的发票/流水清单（不含无关凭证引起的断号变化）。"""
    return [
        {
            "action": op.get("action"),
            "vouchers": object_of(op.get("before")).get("vouchers"),
            "deleted_voucher_ids": object_of(
                op.get("after")).get("deleted_voucher_ids"),
            "released_invoice_record_ids": object_of(
                op.get("after")).get("released_invoice_record_ids"),
            "released_bank_statement_row_ids": object_of(
                op.get("after")).get("released_bank_statement_row_ids"),
        }
        for op in object_list_of(ops)
    ]


def _subject_deps_core(deps: dict, ops: list[dict]) -> dict:
    """科目提案的实质依赖：按动作只核真正影响本次改动的属性，避免无关变动误伤 STALE。

    - ``rename_subject`` 只关心科目快照与 ``has_balance``（决定密码策略）；
    - ``recode_subject`` 另关心 ``can_change_code`` / ``has_posted_entries`` / ``has_nonzero_opening``；
    - ``delete_subject`` 另关心 ``delete_blockers``（引用张数变化对改名无关）。
    """
    deps = object_of(deps)
    actions = {op.get("action") for op in object_list_of(ops)}
    need_code_guard = bool(actions & {"recode_subject", "delete_subject"})
    need_delete_blockers = "delete_subject" in actions
    out = {}
    for sid, info in object_of(deps.get("subjects")).items():
        info = object_of(info)
        item = {
            "snapshot": info.get("snapshot"),
            "has_balance": bool(info.get("has_balance")),
        }
        if need_code_guard:
            item["has_posted_entries"] = bool(info.get("has_posted_entries"))
            item["has_nonzero_opening"] = bool(info.get("has_nonzero_opening"))
            item["can_change_code"] = bool(info.get("can_change_code"))
            item["code_blockers"] = list(info.get("code_blockers") or [])
        if need_delete_blockers:
            item["delete_blockers"] = list(info.get("delete_blockers") or [])
        out[sid] = item
    return out


def freshness_problem(db: Session, row: McpProposal) -> Optional[str]:
    """按当前库重算冻结载荷；按动作族比对实质依赖与密码策略，避免无关变动误伤 STALE。"""
    problem = proposal_payload_problem(row)
    if problem:
        return problem
    dependencies = object_of(row.dependencies)
    operations = object_list_of(row.operations)
    request = dependencies.get("request")
    if not request:
        return "提案缺少规范化请求，无法重验"
    try:
        payload = AccountingProposalIn.model_validate(request)
    except Exception:
        return "提案载荷已损坏，请重新提交"
    try:
        frozen = _freeze(db, book_id=row.book_id, payload=payload)
    except ProposalError as exc:
        return exc.message
    if (bool(frozen.requires_password) != bool(row.requires_password)
            or frozen.password_reason != (row.password_reason or "")):
        return "密码校验要求已变化，请重新提交"

    family = row.action_family
    if family == "VOUCHER_DELETE":
        if _delete_core(frozen.operations) != _delete_core(operations):
            return "待删凭证内容或关联占用已变化，请重新提交"
        return None
    if family == "SUBJECT":
        if (frozen.operations != operations
                or _subject_deps_core(frozen.dependencies, frozen.operations)
                != _subject_deps_core(dependencies, operations)):
            return "科目状态、余额属性或引用已变化，请重新提交"
        return None

    if frozen.preview_digest != row.preview_digest:
        return "预览依赖已变化（余额、引用、状态、期间或当前月份），请重新提交"
    if operations != frozen.operations:
        return CORRUPT_PROPOSAL_MESSAGE
    return None


# --------------------------------------------------------------------- 回读


def _assert_after(actual: dict, expected: dict, *, ignore=()) -> None:
    actual = {k: v for k, v in actual.items() if k not in ignore}
    expected = {k: v for k, v in expected.items() if k not in ignore}
    if actual != expected:
        raise ProposalStale("保存结果与已确认的预览不一致，已整批撤销")


def _voucher_public(voucher: Voucher) -> dict:
    snapshot = voucher_snapshot(voucher)
    return {
        "voucher_date": snapshot["voucher_date"],
        "status": snapshot["status"],
        "remark": snapshot["remark"],
        "entries": [
            {
                "subject_id": e["subject_id"], "direction": e["direction"],
                "amount": e["amount"], "summary": e["summary"],
            }
            for e in snapshot["entries"]
        ],
    }


def _expected_carry_vouchers(expected: list[dict]) -> list[dict]:
    out = []
    for voucher in expected:
        out.append({
            "voucher_date": voucher["voucher_date"],
            "status": voucher["status"],
            "remark": voucher["remark"],
            "entries": [
                {
                    "subject_id": e["subject_id"], "direction": e["direction"],
                    "amount": str(e["amount"]), "summary": e.get("summary") or "",
                }
                for e in voucher["entries"]
            ],
        })
    return out


# --------------------------------------------------------------------- 执行


def execute_frozen(db: Session, row: McpProposal, user: SysUser) -> list[dict]:
    """在调用方已锁、已重验的事务里执行冻结动作并逐项回读。"""
    results: list[dict] = []
    for op in object_list_of(row.operations):
        action = op.get("action")
        if action == "delete_voucher":
            results.append(_exec_delete_voucher(db, row, user, op))
        elif action in ("create_subject", "rename_subject", "recode_subject",
                        "delete_subject"):
            try:
                results.append(_exec_subject(db, row, user, op))
            except svc_subjects.SubjectWriteError as exc:
                # 冻结时在同一把锁内查过；执行期再被业务守卫挡下，说明前提变了。
                raise ProposalStale(f"{exc.message}，已整批撤销") from exc
        elif action in ("post_vouchers", "unpost_vouchers"):
            results.append(_exec_status(db, row, user, op))
        elif action == "organize_vouchers":
            results.append(_exec_organize(db, row, user, op))
        elif action == "carry_forward_profit":
            results.append(_exec_carry_forward(db, row, user, op))
        elif action == "close_period":
            results.append(_exec_close(db, row, user, op))
        elif action == "unclose_period":
            results.append(_exec_unclose(db, row, user, op))
        else:  # pragma: no cover
            raise ProposalStale(f"未知动作 {action}，已整批撤销")
    db.flush()
    return results


def _exec_delete_voucher(db: Session, row: McpProposal, user: SysUser, op: dict) -> dict:
    ids = [int(i) for i in op["after"]["deleted_voucher_ids"]]
    vouchers = {
        voucher.id: voucher
        for voucher in db.scalars(
            select(Voucher)
            .where(Voucher.id.in_(ids), Voucher.book_id == row.book_id)
            .order_by(Voucher.id)
        ).all()
    }
    for vid in ids:
        voucher = vouchers.get(vid)
        if voucher is None:
            raise ProposalStale("原凭证已被删除，已整批撤销")
        if voucher.status != "UNPOSTED":
            raise ProposalStale(f"凭证 {voucher.voucher_no} 已记账，不能删除")
    ordered_vouchers = [vouchers[vid] for vid in dict.fromkeys(ids)]
    if ordered_vouchers:
        svc_vouchers.delete_vouchers_after_checks(
            db, ordered_vouchers, user, commit=False)
    db.flush()
    if ids and db.scalar(
            select(Voucher.id).where(Voucher.id.in_(ids)).limit(1)) is not None:
        raise ProposalStale("删除后凭证仍然存在，已整批撤销")
    # 回执不能照抄冻结值：占用到底放没放，按库里的现状回读。
    # 只回读「凭证还在不在」会把「发票仍挂着已生成」说成「已放回可生成」。
    record_ids = [int(i) for i in op["after"]["released_invoice_record_ids"]]
    row_ids = [int(i) for i in op["after"]["released_bank_statement_row_ids"]]
    if record_ids and db.scalars(select(InvoiceRecord.id).where(
            InvoiceRecord.id.in_(record_ids),
            InvoiceRecord.voucher_id.is_not(None))).first() is not None:
        raise ProposalStale("删除后发票仍挂着凭证，已整批撤销")
    if row_ids and db.scalars(select(BankStatementRow.id).where(
            BankStatementRow.id.in_(row_ids),
            or_(BankStatementRow.matched_voucher_id.is_not(None),
                BankStatementRow.matched_invoice_record_id.is_not(None))
    )).first() is not None:
        raise ProposalStale("删除后对账流水仍被占用，已整批撤销")
    return {
        "action": "delete_voucher",
        "deleted_voucher_ids": ids,
        "released_invoice_record_ids": record_ids,
        "released_bank_statement_row_ids": row_ids,
    }


def _exec_subject(db: Session, row: McpProposal, user: SysUser, op: dict) -> dict:
    book = db.get(Book, row.book_id)
    after = op["after"]
    action = op["action"]
    if action == "create_subject":
        subject = svc_subjects.create_subject(
            db, book=book, year=int(after["year"]), code=after["code"],
            name=after["name"], category=after["category"],
            direction=after["direction"], parent_id=after["parent_id"],
            carry_forward=bool(after["carry_forward"]), user=user, commit=False)
        actual = svc_subjects.subject_snapshot(subject)
        _assert_after(actual, after, ignore=("id",))
        return {"action": action, "subject": actual, "created": True}

    subject_id = int(after.get("id") or after.get("subject_id"))
    subject = db.get(Subject, subject_id)
    if subject is None or subject.book_id != row.book_id:
        raise ProposalStale("科目已不存在，已整批撤销")
    if action in ("rename_subject", "recode_subject"):
        changes = ({"name": after["name"]} if action == "rename_subject"
                   else {"code": after["code"]})
        svc_subjects.update_subject(
            db, book=book, subject_id=subject.id, changes=changes,
            user=user, commit=False)
        db.flush()
        actual = svc_subjects.subject_snapshot(subject)
        _assert_after(actual, after)
        return {"action": action, "subject": actual}
    if action == "delete_subject":
        svc_subjects.delete_subject(
            db, book=book, subject_id=subject.id, user=user, commit=False)
        db.flush()
        if db.get(Subject, subject.id) is not None:
            raise ProposalStale("删除后科目仍然存在，已整批撤销")
        return {"action": action, "subject_id": subject.id, "deleted": True}
    raise ProposalStale("未知科目动作，已整批撤销")


def _exec_status(db: Session, row: McpProposal, user: SysUser, op: dict) -> dict:
    ids = [int(i) for i in op["after"]["changed_ids"]]
    target = op["after"]["target_status"]
    if op["action"] == "post_vouchers":
        svc_vouchers.post_vouchers(db, row.book_id, ids, user, commit=False)
    else:
        svc_vouchers.unpost_vouchers(db, row.book_id, ids, user, commit=False)
    db.flush()
    rows = list(db.scalars(
        select(Voucher).where(Voucher.id.in_(ids))
        .execution_options(populate_existing=True)).all())
    if sorted(v.id for v in rows) != sorted(ids):
        raise ProposalStale("凭证清单已变化，已整批撤销")
    for voucher in rows:
        if voucher.status != target:
            raise ProposalStale(
                f"凭证 {voucher.voucher_no} 未达到目标状态 {target}，已整批撤销")
    return {
        "action": op["action"],
        "target_status": target,
        "changed_ids": ids,
        "vouchers": [
            {
                "voucher_id": v.id,
                "voucher_no": v.voucher_no,
                "status": v.status,
                "version": svc_vouchers.version_token(v.updated_at),
            }
            for v in sorted(rows, key=lambda item: item.id)
        ],
    }


def _exec_organize(db: Session, row: McpProposal, user: SysUser, op: dict) -> dict:
    after = op["after"]
    result = svc_organize.apply_organize(
        db, book_id=row.book_id, user=user, period_id=int(after["period_id"]),
        strategy=after["strategy"], commit=False)
    actual = (result.get("periods") or [{}])[0].get("changes") or []
    actual_map = [
        {"voucher_id": c["voucher_id"], "old_no": c["old_no"],
         "new_no": c["new_no"], "changed": c["changed"]}
        for c in actual
    ]
    if actual_map != after["changes"]:
        raise ProposalStale("整理方案与已确认的预览不一致，已整批撤销")
    return {"action": "organize_vouchers", "period": after["period"],
            "changed_count": result.get("total_changed", 0)}


def _exec_carry_forward(db: Session, row: McpProposal,
                        user: SysUser, op: dict) -> dict:
    after = op["after"]
    period = db.get(Period, int(after["period_id"]))
    if period is None or period.book_id != row.book_id:
        raise ProposalStale("会计期间已不存在，已整批撤销")
    existing_ids = [int(i) for i in op["before"]["existing_ids"]]
    result = svc_periods.carry_forward_profit(
        db, row.book_id, period, user, commit=False)
    db.flush()
    if result.get("removed") != op["before"]["removed"]:
        raise ProposalStale("原结转凭证已变化，已整批撤销")
    created_stmt = select(Voucher).where(
        Voucher.period_id == period.id, Voucher.source == "CARRY_FORWARD")
    # **只数本月的月末结转凭证。** 12 月里还躺着一张年度结转的
    # 「2026年 结转本年利润」—— 它的 source 同样是 CARRY_FORWARD，
    # 却不是这次结转生成的。算进来就多一张，年底结转必被判 STALE。
    month_end = f"{period.code} "
    created = [
        v for v in db.scalars(created_stmt.order_by(Voucher.id)).all()
        if (v.remark or "").startswith(month_end)
        and (not existing_ids or v.id not in existing_ids)
    ]
    actual = [_voucher_public(v) for v in created]
    expected = _expected_carry_vouchers(after["vouchers"])
    if len(actual) != len(expected):
        raise ProposalStale("结转凭证张数与已确认的预览不一致，已整批撤销")
    for real, want in zip(actual, expected):
        # remark 末尾会由系统补一段不可猜测的签名尾巴（``_sign_carry_forward``），
        # 那是生成型技术字段；比对前缀即可，不能因此判「预览不一致」。
        real_remark = real.pop("remark")
        want_remark = want.pop("remark")
        if real != want or not real_remark.startswith(want_remark):
            raise ProposalStale(
                "结转凭证与新分录和已确认的预览不一致，已整批撤销")
    return {"action": "carry_forward_profit", "period": after["period"],
            "vouchers": result.get("vouchers", []),
            "removed": result.get("removed", []),
            # 压紧号段时被改掉号的那几张（老号 → 新号）：重做结转会把
            # 旧结转凭证之后的那几张往前挪一格，好让结转凭证落在最后 ——
            # 别人的凭证号变了，得让人看见，不能只说一句「已重新结转」。
            "renumbered": result.get("renumbered", [])}


def _exec_close(db: Session, row: McpProposal, user: SysUser, op: dict) -> dict:
    after = op["after"]
    period = db.get(Period, int(after["period_id"]))
    if period is None or period.book_id != row.book_id:
        raise ProposalStale("会计期间已不存在，已整批撤销")
    result = svc_periods.close_period(
        db, period, user, auto_post=bool(after["auto_post"]), commit=False,
        expected_version=int(after["expected_version"]))
    db.flush()
    expected_auto_closed = [
        code for code in after["will_lock_periods"] if code != after["period"]]
    if sorted(result.get("auto_closed_periods", [])) != sorted(expected_auto_closed):
        raise ProposalStale("结账连带期间与已确认的预览不一致，已整批撤销")
    if int(result.get("auto_posted", 0)) != int(after["auto_posted_count"]):
        raise ProposalStale("自动记账张数与已确认的预览不一致，已整批撤销")
    auto_ids = [int(i) for i in after["auto_post_ids"]]
    if auto_ids:
        rows = list(db.scalars(
            select(Voucher).where(Voucher.id.in_(auto_ids))
            .execution_options(populate_existing=True)).all())
        if any(v.status != "POSTED" for v in rows):
            raise ProposalStale("自动记账未达到预览状态，已整批撤销")
    return {"action": "close_period", "period": after["period"],
            "locked_periods": after["will_lock_periods"],
            "auto_posted": int(result.get("auto_posted", 0))}


def _exec_unclose(db: Session, row: McpProposal, user: SysUser, op: dict) -> dict:
    after = op["after"]
    period = db.get(Period, int(after["period_id"]))
    if period is None or period.book_id != row.book_id:
        raise ProposalStale("会计期间已不存在，已整批撤销")
    result = svc_periods.batch_unclose(
        db, row.book_id, period, user, commit=False,
        expected_version=int(after["expected_version"]))
    db.flush()
    if result.get("periods") != after["will_unlock_periods"]:
        raise ProposalStale("反结账期间链与已确认的预览不一致，已整批撤销")
    if int(result.get("unposted_vouchers", 0)) != int(after["will_unpost_vouchers"]):
        raise ProposalStale("退回未记账张数与已确认的预览不一致，已整批撤销")
    return {"action": "unclose_period", "period": after["period"],
            "unlocked_periods": after["will_unlock_periods"],
            "unposted_vouchers": int(result.get("unposted_vouchers", 0))}


# --------------------------------------------------------------------- 出参


def serialize_operations(row: McpProposal) -> list[dict]:
    return operation_views_of(row.operations)


__all__ = [
    "ACTION_FAMILY", "AccountingProposalIn", "FAMILY_LABELS", "FORMAT_VERSION",
    "Frozen", "create_accounting_proposal", "current_month_index",
    "execute_frozen", "freshness_problem", "lock_dependencies",
    "organize_password_distance", "request_digest", "serialize_operations",
]
