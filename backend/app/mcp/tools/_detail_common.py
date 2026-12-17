"""凭证/余额/明细工具共享的轻量辅助函数（无工具注册）。"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Iterable, Optional

from sqlalchemy import func, select

from app.accounting.organize import carry_forward_clause
from app.accounting.years import subjects_of
from app.core.config import settings
from app.core.deps import DB_INT_MAX
from app.ledger.engine import display_side
from app.mcp.caliber import find_period_by_code, money_str, money_value
from app.mcp.errors import McpBadRequest, McpNotFoundError
from app.models import Entry, Period, Subject, Voucher

MAX_SUBJECTS = 60
MERGE_FETCH_LIMIT = 2000
MAX_PERIOD_EXPAND = 24
_ZERO = Decimal("0")


def _max_subjects() -> int:
    return max(1, int(getattr(settings, "mcp_max_subjects", MAX_SUBJECTS)))


def _max_merge_vouchers() -> int:
    return max(1, int(getattr(settings, "mcp_max_merge_vouchers", MERGE_FETCH_LIMIT)))


def _money_param(value, name: str) -> Optional[Decimal]:
    if value in (None, ""):
        return None
    try:
        amount = money_value(value)
    except (InvalidOperation, ArithmeticError, ValueError):
        raise McpBadRequest(f"{name} 不是合法金额：{value!r}") from None
    if not amount.is_finite():
        raise McpBadRequest(f"{name} 必须是有限金额：{value!r}")
    return amount


def _subject_map(db, subject_ids) -> dict[int, Subject]:
    ids = {int(s) for s in subject_ids if s is not None}
    if not ids:
        return {}
    for subject_id in ids:
        if not 1 <= subject_id <= DB_INT_MAX:
            raise McpBadRequest("科目编号超出数据库整数范围")
    rows = db.scalars(select(Subject).where(Subject.id.in_(ids))).all()
    return {s.id: s for s in rows}


def _period_map(db, period_ids) -> dict[int, Period]:
    ids = {int(p) for p in period_ids if p is not None}
    if not ids:
        return {}
    rows = db.scalars(select(Period).where(Period.id.in_(ids))).all()
    return {p.id: p for p in rows}


def _cross_year_subject_error(subject: Subject, expected: Iterable[int]) -> McpBadRequest:
    years = sorted({int(y) for y in expected})
    scope = "、".join(str(y) for y in years)
    if len(years) == 1:
        fix_hint = f"find_subjects 的 year={years[0]}"
    else:
        fix_hint = f"按单个年度分别调用 find_subjects，例如 year={years[0]}（目标年度：{scope}）"
    return McpBadRequest(
        f"科目 {subject.id}（{subject.code} {subject.name}）属于 {subject.year} "
        f"年度科目表，与本次查询的 {scope} 年度不是同一份 —— 每个会计年度各有一份"
        f"科目表，同一编码在两个年度是两个 id。请按本次查询的年度重新取科目（{fix_hint}），"
        "或改传跨年稳定的科目编码（subject_code / code_prefix）。",
        detail={
            "subject_id": subject.id,
            "subject_code": subject.code,
            "subject_year": subject.year,
            "expected_years": years,
        },
    )


def _subject_ref(subject: Optional[Subject]) -> Optional[dict]:
    if subject is None:
        return None
    return {
        "id": subject.id,
        "code": subject.code,
        "name": subject.name,
        "category": subject.category,
        "direction": subject.direction,
    }


def _resolve_period(
    db, book_id: int, period_code: Optional[str], period_id: Optional[int]
) -> Optional[Period]:
    if period_id is not None:
        period_id = int(period_id)
        if not 1 <= period_id <= DB_INT_MAX:
            raise McpBadRequest("会计期间编号超出数据库整数范围")
        period = db.get(Period, period_id)
        if period is None or period.book_id != book_id:
            raise McpNotFoundError("会计期间不存在")
        return period
    if period_code:
        return find_period_by_code(db, book_id, period_code)
    return None


def _leaf_ids(db, book_id: int, year: int, subject_ids: Iterable[int],
              *, rows: Optional[list[Subject]] = None) -> list[int]:
    subject_rows = list(rows) if rows is not None else subjects_of(db, book_id, year)
    children: dict[int, list[int]] = {}
    for subject in subject_rows:
        if subject.parent_id is not None:
            children.setdefault(subject.parent_id, []).append(subject.id)
    out: set[int] = {int(s) for s in subject_ids}
    for sid in subject_ids:
        stack = [int(sid)]
        seen: set[int] = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            kids = children.get(current)
            if kids:
                stack.extend(kids)
            else:
                out.add(current)
    return sorted(out)


def _codes_with_descendants(
    subjects: Iterable[Subject], roots: Iterable[Subject]
) -> set[str]:
    all_subs = list(subjects)
    by_parent_id: dict[int, list[Subject]] = {}
    by_id: dict[int, Subject] = {int(s.id): s for s in all_subs}
    by_parent_code: dict[str, list[str]] = {}
    for subject in all_subs:
        if subject.parent_id is not None:
            by_parent_id.setdefault(int(subject.parent_id), []).append(subject)
            parent = by_id.get(int(subject.parent_id))
            if parent is not None and parent.code:
                by_parent_code.setdefault(parent.code, []).append(subject.code)
    out: set[str] = set()
    for root in roots:
        stack = [root]
        seen: set[int] = set()
        while stack:
            current = stack.pop()
            if current.id in seen:
                continue
            seen.add(current.id)
            out.add(current.code)
            stack.extend(by_parent_id.get(int(current.id), []))
    code_stack = list(out)
    while code_stack:
        code = code_stack.pop()
        for child_code in by_parent_code.get(code, ()):
            if child_code not in out:
                out.add(child_code)
                code_stack.append(child_code)
    return out


def _money_view(value: Decimal, numeric: bool):
    # 金额协议只有一种：两位小数的字符串。``numeric`` 是旧调用形状留下的参数，
    # 不再允许把金额换成 JSON 数字，否则同样一笔数会随入口不同而改变精度类型。
    return money_str(value)


def _filtered_totals(rows: list[dict], numeric: bool) -> dict:
    leaf_rows = [row for row in rows if row.get("is_leaf")]

    def _sum(key: str) -> Decimal:
        return sum((Decimal(str(row.get(key) or 0)) for row in leaf_rows), _ZERO)

    def _sum_side(key: str, side_key: str, side: str) -> Decimal:
        return sum(
            (Decimal(str(row.get(key) or 0)) for row in leaf_rows if row.get(side_key) == side),
            _ZERO,
        )

    return {
        "scope": "本次过滤后的末级科目行（全部页合计，不是当前页）",
        "row_count": len(leaf_rows),
        "opening_debit": _money_view(_sum_side("opening", "opening_direction", "借"), numeric),
        "opening_credit": _money_view(_sum_side("opening", "opening_direction", "贷"), numeric),
        "period_debit": _money_view(_sum("period_debit"), numeric),
        "period_credit": _money_view(_sum("period_credit"), numeric),
        "ytd_debit": _money_view(_sum("ytd_debit"), numeric),
        "ytd_credit": _money_view(_sum("ytd_credit"), numeric),
        "closing_debit": _money_view(_sum_side("closing", "direction", "借"), numeric),
        "closing_credit": _money_view(_sum_side("closing", "direction", "贷"), numeric),
    }


def _signed_balance(amount, side: Optional[str]) -> Decimal:
    if side == "借":
        return amount
    if side == "贷":
        return -amount
    return _ZERO


def _carry_forward_amounts(
    db, book_id: int, first_ord: int, last_ord: int, subjects: Iterable[Subject]
) -> dict[tuple[str, int], list[Decimal]]:
    stmt = (
        select(Subject.code, Entry.direction, Entry.period_ord, func.sum(Entry.amount))
        .join(Subject, Subject.id == Entry.subject_id)
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .where(
            Entry.book_id == book_id,
            Entry.period_ord >= first_ord,
            Entry.period_ord <= last_ord,
            Voucher.book_id == book_id,
            Subject.category == "PROFIT",
            carry_forward_clause(book_id, from_ord=first_ord, to_ord=last_ord),
        )
        .group_by(Subject.code, Entry.direction, Entry.period_ord)
    )
    rows = db.execute(stmt).all()
    raw: dict[tuple[str, int], list[Decimal]] = {}
    for code, direction, ord_, amount in rows:
        slot = raw.setdefault((str(code), int(ord_)), [_ZERO, _ZERO])
        slot[0 if direction == "DEBIT" else 1] += amount or _ZERO

    by_id = {s.id: s for s in subjects}
    parent_code = {
        s.code: (by_id[s.parent_id].code if s.parent_id in by_id else None)
        for s in subjects
    }
    out: dict[tuple[str, int], list[Decimal]] = {}
    for (code, ord_), (debit, credit) in raw.items():
        current: Optional[str] = code
        seen: set[str] = set()
        while current is not None and current not in seen:
            seen.add(current)
            slot = out.setdefault((current, ord_), [_ZERO, _ZERO])
            slot[0] += debit
            slot[1] += credit
            current = parent_code.get(current)
    return out


def _fold_amounts(
    amounts: dict[tuple[str, int], list[Decimal]], first_ord: int, last_ord: int
) -> dict[str, list[Decimal]]:
    out: dict[str, list[Decimal]] = {}
    for (code, ord_), (debit, credit) in amounts.items():
        if first_ord <= ord_ <= last_ord:
            slot = out.setdefault(code, [_ZERO, _ZERO])
            slot[0] += debit
            slot[1] += credit
    return out


def _without_carry_forward(
    row: dict, debit: Decimal, credit: Decimal, ytd_debit: Decimal, ytd_credit: Decimal
) -> dict:
    signed = _signed_balance(row["closing"], row.get("direction")) - ytd_debit + ytd_credit
    side, amount = display_side(None, signed)
    out = dict(row)
    out["period_debit"] = row["period_debit"] - debit
    out["period_credit"] = row["period_credit"] - credit
    out["ytd_debit"] = row["ytd_debit"] - ytd_debit
    out["ytd_credit"] = row["ytd_credit"] - ytd_credit
    out["closing"] = amount
    out["direction"] = side
    return out


def _has_amount(row: dict, keys: Iterable[str]) -> bool:
    return any(row.get(key) for key in keys)
