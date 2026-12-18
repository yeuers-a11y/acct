"""银行账户的连续资金线。

资金线不是第七张表：它由已落库的对账单行实时投影出来。这样上传、重解析、
删除对账单之后不会出现「台账变了、资金线还是旧的」这种第二份真相。

一个资金线只属于一个 **1002 末级账户**。科目表按年度各有一份，所以同一
账户编码在不同年度可能是不同的 ``subject.id``；本模块按编码把它们串起来。

**去重只做可证明的合并。** 有像流水号一样的附加编号时按它合并；没有时，
只有日期、时间、方向、金额、余额全部一致才合并。拿不准的一律保留，并在
``issues`` 里点名，绝不为了好看而吞掉一笔钱。
"""
from __future__ import annotations

import re
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import any_, or_, select
from sqlalchemy.orm import Session, defer

from app.bankstatement.fields import object_of
from app.bankstatement.caliber import BANK_ACCOUNT_PREFIXES
from app.models import BankStatement, BankStatementRow, Subject
from app.models.bankstatement import PARSE_FAILED, PARSE_PARTIAL

CHAIN_OK = "OK"
CHAIN_BROKEN = "BROKEN"
CHAIN_UNVERIFIABLE = "UNVERIFIABLE"

# 零值写两位小数：汇总金额一律是**两位小数字符串**，空账户的
# 「0」与「0.00」在下游不是同一个口径（``str(Decimal("0"))`` 是 "0"）。
_ZERO = Decimal("0.00")
_SERIAL_RE = re.compile(r"^[A-Za-z0-9-]{6,}$")
_CHAIN_BREAK_KINDS = {
    "BALANCE_GAP", "OPENING_MISMATCH", "CLOSING_MISMATCH", "BOUNDARY_GAP",
}
_UNVERIFIABLE_KINDS = {
    "MISSING_BALANCE", "INCOMPLETE_ROW", "AMBIGUOUS_OVERLAP",
    "AMBIGUOUS_ORDER", "ACCOUNT_CONFLICT", "PARSE_INCOMPLETE",
    "SOURCE_CONFLICT",
}


@dataclass(frozen=True)
class _FundRow:
    id: int
    statement_id: int
    seq: int
    tx_date: Optional[date]
    tx_time: str
    direction: str
    amount: Optional[Decimal]
    balance: Optional[Decimal]
    summary: str
    purpose: str
    counterparty_name: str
    counterparty_account: str
    status: str
    matched_voucher_id: Optional[int]
    extra_serial: Any

    @property
    def extra(self) -> dict[str, Any]:
        return {"extra": self.extra_serial} if self.extra_serial is not None else {}


_FUND_ROW_COLUMNS = (
    BankStatementRow.id,
    BankStatementRow.statement_id,
    BankStatementRow.seq,
    BankStatementRow.tx_date,
    BankStatementRow.tx_time,
    BankStatementRow.direction,
    BankStatementRow.amount,
    BankStatementRow.balance,
    BankStatementRow.summary,
    BankStatementRow.purpose,
    BankStatementRow.counterparty_name,
    BankStatementRow.counterparty_account,
    BankStatementRow.status,
    BankStatementRow.matched_voucher_id,
)


@dataclass
class _Source:
    row: _FundRow
    statement: BankStatement


@dataclass
class _Txn:
    tx_date: Optional[date]
    tx_time: str
    direction: str
    amount: Optional[Decimal]
    balance: Optional[Decimal]
    summary: str
    purpose: str
    counterparty_name: str
    counterparty_account: str
    status: str
    matched_voucher_id: Optional[int]
    sources: list[_Source]

    @property
    def id(self) -> int:
        return min(source.row.id for source in self.sources)

    @property
    def source_row_ids(self) -> list[int]:
        return sorted(source.row.id for source in self.sources)

    @property
    def source_statement_ids(self) -> list[int]:
        return sorted({source.statement.id for source in self.sources})


def _money(value: Optional[Decimal]) -> Optional[str]:
    return str(value) if value is not None else None


def _signed_amount(amount: Optional[Decimal], direction: str) -> Optional[Decimal]:
    if amount is None:
        return None
    if direction == "IN":
        return amount
    if direction == "OUT":
        return -amount
    return None


def _before_balance(txn: _Txn) -> Optional[Decimal]:
    change = _signed_amount(txn.amount, txn.direction)
    if txn.balance is None or change is None:
        return None
    return txn.balance - change


def _serial_of(row: BankStatementRow | _FundRow) -> str:
    """可当作流水号的附加编号。

    ``EXTRA`` 是一个笼统的保底列，里面也可能是对方开户行或币种。只收
    「至少 6 位、仅字母数字连字符、且含数字」的值，宁可少合并，不拿行名
    当流水号。
    """
    raw = str(object_of(row.extra).get("extra") or "").strip()
    if not raw or not _SERIAL_RE.fullmatch(raw) or not any(ch.isdigit() for ch in raw):
        return ""
    return raw.upper()


def _source_sort_key(source: _Source) -> tuple:
    statement = source.statement
    return (statement.period_start or date.max, statement.id, source.row.seq,
            source.row.id)


def _source_dict(source: _Source) -> dict[str, Any]:
    statement = source.statement
    return {
        "statement_id": statement.id,
        "statement_filename": statement.filename,
        "period_start": statement.period_start.isoformat() if statement.period_start else "",
        "period_end": statement.period_end.isoformat() if statement.period_end else "",
        "row_id": source.row.id,
        "seq": source.row.seq,
        "account_no": statement.account_no,
        "bank_name": statement.bank_name,
        "parse_status": statement.parse_status,
        "status": source.row.status,
    }


def _make_txn(sources: list[_Source]) -> _Txn:
    sources = sorted(sources, key=_source_sort_key)

    def first(attr: str):
        for source in sources:
            value = getattr(source.row, attr)
            if value not in (None, ""):
                return value
        return None

    return _Txn(
        tx_date=first("tx_date"),
        tx_time=str(first("tx_time") or ""),
        direction=str(first("direction") or "UNKNOWN"),
        amount=first("amount"),
        balance=first("balance"),
        summary=str(first("summary") or ""),
        purpose=str(first("purpose") or ""),
        counterparty_name=str(first("counterparty_name") or ""),
        counterparty_account=str(first("counterparty_account") or ""),
        status=str(first("status") or "OPEN"),
        matched_voucher_id=first("matched_voucher_id"),
        sources=sources,
    )


def _issue(kind: str, message: str, *, severity: str = "warning",
           txn: Optional[_Txn] = None, source: Optional[_Source] = None,
           statement: Optional[BankStatement] = None,
           previous: Optional[Decimal] = None,
           expected: Optional[Decimal] = None,
           actual: Optional[Decimal] = None,
           difference: Optional[Decimal] = None,
           **extra: Any) -> dict[str, Any]:
    src = source
    if src is None and txn is not None and txn.sources:
        src = txn.sources[0]
    st = statement or (src.statement if src is not None else None)
    row = src.row if src is not None else None
    tx_date = (txn.tx_date if txn is not None else (row.tx_date if row is not None else None))
    tx_time = txn.tx_time if txn is not None else (row.tx_time if row is not None else "")
    payload = {
        "kind": kind,
        "severity": severity,
        "message": message,
        "tx_date": tx_date.isoformat() if tx_date else "",
        "tx_time": tx_time or "",
        "statement_id": st.id if st is not None else None,
        "statement_filename": st.filename if st is not None else "",
        "row_id": row.id if row is not None else None,
        "seq": row.seq if row is not None else None,
        "previous_balance": _money(previous),
        "expected_balance": _money(expected),
        "actual_balance": _money(actual),
        "difference": _money(difference),
        "direction": txn.direction if txn is not None else "",
        "amount": _money(txn.amount) if txn is not None else None,
        "source_row_ids": txn.source_row_ids if txn is not None else (
            [row.id] if row is not None else []),
        "source_statement_ids": txn.source_statement_ids if txn is not None else (
            [st.id] if st is not None else []),
    }
    if extra:
        payload.update(extra)
    return payload


def _parent_code(db: Session, subject: Subject) -> Optional[str]:
    if not subject.parent_id:
        return None
    parent = db.get(Subject, subject.parent_id)
    return parent.code if parent is not None else None


def _account_aliases(db: Session, book_id: int, subject: Subject) -> list[Subject]:
    """同一银行账户在不同年度的科目行。

    **编码是跨年度的稳定身份** —— 除了编码本身也会被修改：某年度没有发生额
    时用户可以改码（见 ``api/subjects.py``），改完之后按新码查不到往年那行，
    旧对账单会从资金线整份消失（F38）。所以再补一条退路：对编码没覆盖到的
    年度，找「同一上级编码 + 同名」的科目行。同名多行时不并 —— 认不出是
    哪一本账就宁可不猜，也不把两个账户的流水混成一条线。
    """
    aliases = list(db.scalars(select(Subject).where(
        Subject.book_id == book_id,
        Subject.code == subject.code,
    ).order_by(Subject.year, Subject.id)).all())
    known_years = {row.year for row in aliases}
    parent_code = _parent_code(db, subject)
    if parent_code:
        parent_ids = select(Subject.id).where(
            Subject.book_id == book_id, Subject.code == parent_code)
        candidates = db.scalars(select(Subject).where(
            Subject.book_id == book_id,
            Subject.name == subject.name,
            Subject.parent_id.in_(parent_ids),
        ).order_by(Subject.year, Subject.id)).all()
        by_year: dict[int, list[Subject]] = {}
        for row in candidates:
            if row.year in known_years:
                continue
            by_year.setdefault(row.year, []).append(row)
        for rows in by_year.values():
            if len(rows) == 1:
                aliases.append(rows[0])
    return aliases


def _load_scope(db: Session, book_id: int, subject: Subject,
                from_date: Optional[date], to_date: Optional[date]
                ) -> tuple[list[_Source], list[BankStatement]]:
    aliases = _account_aliases(db, book_id, subject)
    ids = [row.id for row in aliases] or [subject.id]
    # **同时接受当前编码与历史编码**：改过码的账户，旧对账单的快照列还是
    # 旧码（见 ``caliber.account_subject_code`` 对快照的说明）—— 只看当前
    # 编码会把它们整份漏掉（F38）。
    codes = {row.code for row in aliases} or {subject.code}
    statement_filter = (
        BankStatement.book_id == book_id,
        or_(BankStatement.account_subject_id.in_(ids),
            BankStatement.account_subject_code.in_(codes)),
    )
    statement_stmt = (
        select(BankStatement)
        .options(defer(BankStatement.diagnosis))
        .where(*statement_filter)
    )
    if from_date is not None:
        statement_stmt = statement_stmt.where(or_(
            BankStatement.period_end.is_(None),
            BankStatement.period_end >= from_date))
    if to_date is not None:
        statement_stmt = statement_stmt.where(or_(
            BankStatement.period_start.is_(None),
            BankStatement.period_start <= to_date))
    statements = list(db.scalars(statement_stmt.order_by(
        BankStatement.period_start, BankStatement.id)).all())
    if not statements:
        return [], []
    stmt_by_id = {s.id: s for s in statements}
    stmt = (
        select(
            *_FUND_ROW_COLUMNS,
            BankStatementRow.extra["extra"].astext.label("extra_serial"),
        )
        .where(
            BankStatementRow.book_id == book_id,
            BankStatementRow.statement_id == any_(list(stmt_by_id.keys())),
        )
    )
    if from_date is not None:
        stmt = stmt.where(BankStatementRow.tx_date >= from_date)
    if to_date is not None:
        stmt = stmt.where(BankStatementRow.tx_date <= to_date)
    rows = [_FundRow(*row) for row in db.execute(stmt)]
    rows.sort(key=lambda r: (
        stmt_by_id[r.statement_id].period_start or date.max,
        r.statement_id, r.seq, r.id,
    ))
    sources = [_Source(row=row, statement=stmt_by_id[row.statement_id])
               for row in rows]
    return sources, statements


def _merge_sources(sources: list[_Source]) -> tuple[list[_Txn], list[dict[str, Any]], int]:
    grouped: "OrderedDict[tuple, list[_Source]]" = OrderedDict()
    for source in sources:
        row = source.row
        serial = _serial_of(row)
        if serial:
            # 流水号优先，但金额/余额等关键字段冲突时不能被它强行吞掉。
            # 日期也进键，避免跨年复用的流水号把两年后的另一笔合成一笔。
            key = ("SERIAL", serial, row.tx_date, row.direction,
                   row.amount, row.balance)
        elif (row.tx_date is not None and row.tx_time and row.balance is not None
              and row.amount is not None and row.direction in ("IN", "OUT")):
            key = ("STRONG", row.tx_date, row.tx_time, row.direction,
                   row.amount, row.balance)
        else:
            key = ("ROW", row.id)
        grouped.setdefault(key, []).append(source)

    txns: list[_Txn] = []
    issues: list[dict[str, Any]] = []
    raw_count = len(sources)
    for source_list in grouped.values():
        txn = _make_txn(source_list)
        txns.append(txn)
        if len(source_list) > 1:
            signatures = {
                (s.row.tx_date, s.row.tx_time, s.row.direction, s.row.amount, s.row.balance)
                for s in source_list
            }
            if len(signatures) > 1:
                issues.append(_issue(
                    "SOURCE_CONFLICT",
                    "同一流水号在重叠对账单里的日期、方向、金额或余额不一致；"
                    "已保留全部来源，请人工确认。",
                    txn=txn))
    return txns, issues, raw_count


def _sort_transactions(txns: list[_Txn]) -> tuple[list[_Txn], list[dict[str, Any]]]:
    """按日期、时间排序；同一时间桶用余额链决定先后。"""
    buckets: dict[tuple, list[_Txn]] = defaultdict(list)
    for txn in txns:
        buckets[(txn.tx_date or date.max, txn.tx_time or "")].append(txn)
    ordered: list[_Txn] = []
    issues: list[dict[str, Any]] = []
    previous: Optional[Decimal] = None

    def base_key(txn: _Txn):
        source = txn.sources[0]
        return (source.statement.period_start or date.max, source.statement.id,
                source.row.seq, txn.id)

    for key in sorted(buckets):
        remaining = sorted(buckets[key], key=base_key)
        ambiguous = False
        if len(remaining) > 1:
            picked: list[_Txn] = []
            before_of = {id(t): _before_balance(t) for t in remaining}
            by_before: dict[Optional[Decimal], list[_Txn]] = defaultdict(list)
            ending_counts: Counter = Counter()
            alive = {id(t) for t in remaining}
            for t in remaining:
                by_before[before_of[id(t)]].append(t)
                if t.balance is not None:
                    ending_counts[t.balance] += 1
            while alive:
                if previous is not None:
                    matches = [t for t in by_before.get(previous, ()) if id(t) in alive]
                else:
                    matches = [t for t in remaining
                               if id(t) in alive and before_of[id(t)] is not None
                               and ending_counts.get(before_of[id(t)], 0) == 0]
                if len(matches) != 1:
                    rest = [t for t in remaining if id(t) in alive]
                    if rest:
                        ambiguous = True
                        issues.append(_issue(
                            "AMBIGUOUS_ORDER",
                            "同一日期时间有多笔流水，余额链无法唯一确定先后；"
                            "已按来源顺序排列，请人工确认。",
                            txn=rest[0], severity="warning"))
                    picked.extend(rest)
                    break
                txn = matches[0]
                picked.append(txn)
                alive.remove(id(txn))
                if txn.balance is not None:
                    ending_counts[txn.balance] -= 1
                    previous = txn.balance
            ordered.extend(picked)
        else:
            ordered.extend(remaining)
        tail = ordered[-1] if ordered else None
        if not ambiguous and tail is not None and tail.balance is not None:
            previous = tail.balance
        else:
            previous = None
    return ordered, issues


def _statement_checks(statements: list[BankStatement],
                      sources: list[_Source],
                      txns: list[_Txn],
                      from_date: Optional[date], to_date: Optional[date]
                      ) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    by_statement: dict[int, list[_Source]] = defaultdict(list)
    for source in sources:
        by_statement[source.statement.id].append(source)
    ordered_by_statement: dict[int, list[_Source]] = defaultdict(list)
    for txn in txns:
        for source in txn.sources:
            ordered_by_statement[source.statement.id].append(source)

    for statement in statements:
        if statement.parse_status == PARSE_FAILED:
            issues.append(_issue(
                "PARSE_INCOMPLETE", f"对账单「{statement.filename}」解析失败，"
                "这份文件没有进入资金线。", statement=statement))
            continue
        if statement.parse_status == PARSE_PARTIAL:
            issues.append(_issue(
                "PARSE_INCOMPLETE", f"对账单「{statement.filename}」是部分解析，"
                "资金线可能缺行；请先核对原件。", statement=statement))
        own = by_statement.get(statement.id, [])
        if not own:
            continue
        full_range = ((from_date is None or (statement.period_start is not None
                                             and statement.period_start >= from_date))
                      and (to_date is None or (statement.period_end is not None
                                               and statement.period_end <= to_date)))
        if not full_range:
            continue
        # 有些银行按时间倒序导出（最新一笔在第 1 行）。对账单的“首/末笔”
        # 必须跟资金线时序一致，不能拿原文件 seq 首尾冒充时间首尾。
        ordered = ordered_by_statement.get(statement.id, [])
        if not ordered:
            continue
        first, last = ordered[0], ordered[-1]
        change = _signed_amount(first.row.amount, first.row.direction)
        if (statement.opening_balance is not None and first.row.balance is not None
                and change is not None):
            expected = statement.opening_balance + change
            if expected != first.row.balance:
                diff = first.row.balance - expected
                issues.append(_issue(
                    "OPENING_MISMATCH",
                    f"「{statement.filename}」第 {first.row.seq} 行余额接不上文件期初："
                    f"应为 {expected}，实际 {first.row.balance}，差额 {diff}。",
                    severity="error", source=first, previous=statement.opening_balance,
                    expected=expected, actual=first.row.balance, difference=diff))
        if statement.closing_balance is not None and last.row.balance is not None:
            diff = last.row.balance - statement.closing_balance
            if diff != 0:
                issues.append(_issue(
                    "CLOSING_MISMATCH",
                    f"「{statement.filename}」第 {last.row.seq} 行余额与文件期末不符："
                    f"文件为 {statement.closing_balance}，流水为 {last.row.balance}，"
                    f"差额 {diff}。",
                    severity="error", source=last,
                    expected=statement.closing_balance, actual=last.row.balance,
                    difference=diff))

    dated = [statement for statement in statements if statement.period_start]
    dated.sort(key=lambda s: (s.period_start, s.period_end or s.period_start, s.id))
    for previous, current in zip(dated, dated[1:]):
        if previous.period_end is None or current.period_start is None:
            continue
        if previous.period_end >= current.period_start:
            continue  # 重叠区间交给去重/歧义提示，不拿两个文件期初期末硬比。
        if previous.closing_balance is not None and current.opening_balance is not None:
            diff = current.opening_balance - previous.closing_balance
            if diff != 0:
                boundary = current.period_start
                if (from_date is not None and boundary < from_date) or \
                        (to_date is not None and boundary > to_date):
                    continue
                issues.append(_issue(
                    "BOUNDARY_GAP",
                    f"「{previous.filename}」期末 {previous.closing_balance} 与"
                    f"「{current.filename}」期初 {current.opening_balance} 余额不衔接，"
                    f"差额 {diff}。",
                    severity="error", statement=current,
                    previous=previous.closing_balance,
                    expected=previous.closing_balance,
                    actual=current.opening_balance, difference=diff))
    return issues


def _ambiguous_overlaps(txns: list[_Txn]) -> list[dict[str, Any]]:
    groups: dict[tuple, list[_Txn]] = defaultdict(list)
    for txn in txns:
        if txn.tx_date is None or txn.amount is None or txn.direction not in ("IN", "OUT"):
            continue
        groups[(txn.tx_date, txn.direction, txn.amount)].append(txn)
    issues: list[dict[str, Any]] = []
    for group in groups.values():
        if len(group) < 2:
            continue
        for index, left in enumerate(group):
            for right in group[index + 1:]:
                if left.tx_time and right.tx_time and left.tx_time != right.tx_time:
                    continue
                left_ids = set(left.source_statement_ids)
                right_ids = set(right.source_statement_ids)
                if not (left_ids - right_ids) or not (right_ids - left_ids):
                    continue
                overlap = False
                for left_source in left.sources:
                    for right_source in right.sources:
                        a, b = left_source.statement, right_source.statement
                        if a.period_start and a.period_end and b.period_start and b.period_end:
                            if a.period_start <= b.period_end and b.period_start <= a.period_end:
                                overlap = True
                                break
                    if overlap:
                        break
                if overlap:
                    issues.append(_issue(
                        "AMBIGUOUS_OVERLAP",
                        "两份重叠对账单里出现日期、方向、金额相同但无法证明是同一笔的流水；"
                        "两条都已保留，请人工确认。",
                        txn=right, severity="warning"))
    return issues


def _chain_checks(txns: list[_Txn]) -> tuple[str, list[dict[str, Any]],
                                            Optional[Decimal], Optional[Decimal]]:
    issues: list[dict[str, Any]] = []
    previous: Optional[Decimal] = None
    first_before: Optional[Decimal] = None
    broken = False
    unverifiable = False

    for index, txn in enumerate(txns):
        change = _signed_amount(txn.amount, txn.direction)
        if txn.balance is None or change is None:
            unverifiable = True
            if txn.balance is None:
                message = "这条流水没有余额，无法校验资金线是否连续。"
                kind = "MISSING_BALANCE"
            else:
                message = "这条流水的方向或金额不完整，无法校验资金线。"
                kind = "INCOMPLETE_ROW"
            issues.append(_issue(kind, message, txn=txn, severity="warning"))
            # 缺了一笔余额，前后两段就不能再硬接；否则下一笔会被误报为
            # BALANCE_GAP，看起来像“找到了断点”，实际只是无法校验。
            previous = None
            continue
        if index == 0:
            first_before = txn.balance - change
        if previous is not None:
            expected = previous + change
            if expected != txn.balance:
                broken = True
                diff = txn.balance - expected
                issues.append(_issue(
                    "BALANCE_GAP",
                    f"{txn.tx_date.isoformat() if txn.tx_date else '日期未知'} "
                    f"{txn.tx_time or ''} 第 {txn.sources[0].row.seq} 行："
                    f"上笔余额 {previous}，本笔{'收入' if txn.direction == 'IN' else '支出'} "
                    f"{txn.amount}，应为 {expected}，实际 {txn.balance}，差额 {diff}。",
                    txn=txn, severity="error", previous=previous,
                    expected=expected, actual=txn.balance, difference=diff))
        previous = txn.balance

    closing = txns[-1].balance if txns and txns[-1].balance is not None else None
    if broken:
        return CHAIN_BROKEN, issues, first_before, closing
    if unverifiable:
        return CHAIN_UNVERIFIABLE, issues, first_before, closing
    return CHAIN_OK, issues, first_before, closing


def _account_conflicts(statements: list[BankStatement]) -> list[dict[str, Any]]:
    numbers = sorted({s.account_no.strip() for s in statements if s.account_no.strip()})
    if len(numbers) <= 1:
        return []
    return [{
        "kind": "ACCOUNT_CONFLICT",
        "severity": "warning",
        "message": f"同一科目下出现多个银行账号：{'、'.join(numbers)}；来源未被静默合并。",
        "tx_date": "",
        "tx_time": "",
        "statement_id": None,
        "statement_filename": "",
        "row_id": None,
        "seq": None,
        "previous_balance": None,
        "expected_balance": None,
        "actual_balance": None,
        "difference": None,
        "direction": "",
        "amount": None,
        "source_row_ids": [],
        "source_statement_ids": [s.id for s in statements],
    }]


def _txn_dict(txn: _Txn) -> dict[str, Any]:
    return {
        "id": txn.id,
        "tx_date": txn.tx_date.isoformat() if txn.tx_date else "",
        "tx_time": txn.tx_time,
        "direction": txn.direction,
        "amount": _money(txn.amount),
        "balance": _money(txn.balance),
        "summary": txn.summary,
        "purpose": txn.purpose,
        "counterparty_name": txn.counterparty_name,
        "counterparty_account": txn.counterparty_account,
        "status": txn.status,
        "matched_voucher_id": txn.matched_voucher_id,
        "source_row_ids": txn.source_row_ids,
        "source_statement_ids": txn.source_statement_ids,
        "source_count": len(txn.sources),
        "sources": [_source_dict(source) for source in txn.sources],
    }


def account_line(db: Session, book_id: int, subject_id: int,
                 from_date: Optional[date] = None,
                 to_date: Optional[date] = None) -> dict[str, Any]:
    """形成一个 1002 末级账户的资金线。"""
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ValueError("起始日期不能晚于结束日期")
    subject = db.get(Subject, subject_id)
    if subject is None or subject.book_id != book_id:
        raise ValueError("选择的科目不属于本账套")
    if not subject.code.startswith(BANK_ACCOUNT_PREFIXES):
        raise ValueError("资金线只能查询 1002 银行存款账户")
    if not subject.is_leaf:
        raise ValueError("请选择 1002 下的末级银行账户；父科目不能合并成一条资金线")

    sources, statements = _load_scope(db, book_id, subject, from_date, to_date)
    return _line_from_sources(subject, sources, statements, from_date, to_date)


def _line_from_sources(subject: Subject, sources: list[_Source],
                       statements: list[BankStatement],
                       from_date: Optional[date] = None,
                       to_date: Optional[date] = None) -> dict[str, Any]:
    """用已加载的流水与对账单算出资金线（纯内存，不查库）。"""
    txns, merge_issues, raw_count = _merge_sources(sources)
    txns, order_issues = _sort_transactions(txns)
    statement_issues = _statement_checks(statements, sources, txns, from_date, to_date)
    has_stmt_overlap = False
    if len(statements) >= 2:
        dated_stmts = [s for s in statements if s.period_start and s.period_end]
        for i, a in enumerate(dated_stmts):
            for b in dated_stmts[i + 1:]:
                if a.period_start <= b.period_end and b.period_start <= a.period_end:
                    has_stmt_overlap = True
                    break
            if has_stmt_overlap:
                break
    overlap_issues = _ambiguous_overlaps(txns) if has_stmt_overlap else []
    chain_status, chain_issues, opening, closing = _chain_checks(txns)
    issues = [*statement_issues, *_account_conflicts(statements),
              *merge_issues, *order_issues, *overlap_issues, *chain_issues]
    for issue in issues:
        if issue["kind"] in _CHAIN_BREAK_KINDS:
            chain_status = CHAIN_BROKEN
        elif issue["kind"] in _UNVERIFIABLE_KINDS and chain_status == CHAIN_OK:
            chain_status = CHAIN_UNVERIFIABLE

    issues.sort(key=lambda issue: (
        0 if issue["severity"] == "error" else 1,
        issue["tx_date"] or "9999-12-31",
        issue["statement_id"] or 0,
        issue["seq"] or 0,
        issue["kind"],
    ))
    income = sum((txn.amount for txn in txns
                  if txn.direction == "IN" and txn.amount is not None), _ZERO)
    expense = sum((txn.amount for txn in txns
                   if txn.direction == "OUT" and txn.amount is not None), _ZERO)
    account_nos = sorted({s.account_no.strip() for s in statements if s.account_no.strip()})
    bank_names = sorted({s.bank_name.strip() for s in statements if s.bank_name.strip()})
    # **对账单覆盖范围**：银行侧数据止于哪天，只能从这里看。
    # 少了这份清单，调用方只能逐月调一次 get_fund_line 手工拼。
    per_statement: dict[int, int] = {}
    for txn in txns:
        for sid in txn.source_statement_ids:
            per_statement[int(sid)] = per_statement.get(int(sid), 0) + 1
    summary = {
        "statements": [
            {
                "statement_id": s.id,
                "filename": s.filename or "",
                "from_date": s.period_start.isoformat() if s.period_start else "",
                "to_date": s.period_end.isoformat() if s.period_end else "",
                "transaction_count": per_statement.get(int(s.id), 0),
            }
            for s in statements
        ],
        "transaction_count": len(txns),
        "raw_row_count": raw_count,
        "merged_source_count": raw_count - len(txns),
        "statement_count": len(statements),
        "income_total": _money(income),
        "expense_total": _money(expense),
        "net_change": _money(income - expense),
        "opening_balance": _money(opening),
        "closing_balance": _money(closing),
        "chain_status": chain_status,
        "issue_count": len(issues),
        "broken_count": sum(1 for issue in issues if issue["severity"] == "error"),
        "unverifiable_count": sum(1 for issue in issues
                                  if issue["kind"] in _UNVERIFIABLE_KINDS),
    }
    return {
        "account_subject_id": subject.id,
        "account_code": subject.code,
        "account_name": subject.name,
        "account_subject_year": subject.year,
        "bank_account_nos": account_nos,
        "bank_account_no": account_nos[0] if len(account_nos) == 1 else "、".join(account_nos),
        "bank_name": bank_names[0] if bank_names else subject.name,
        "from_date": from_date.isoformat() if from_date else "",
        "to_date": to_date.isoformat() if to_date else "",
        "summary": summary,
        "issues": issues,
        "transactions": [_txn_dict(txn) for txn in txns],
    }


def _batch_aliases(db: Session, book_id: int,
                   subjects: list[Subject]) -> dict[int, list[Subject]]:
    """一次批量解析多个账户的跨年度别名。

    与 :func:`_account_aliases` 同一口径（编码优先；编码没覆盖的年度再按
    「同一上级编码 + 同名且当年唯一」兜底），只是把 3*N 条查询压成固定几条。
    """
    if not subjects:
        return {}
    rows_by_code: dict[str, list[Subject]] = {}
    codes = {s.code for s in subjects if s.code}
    if codes:
        for row in db.scalars(
            select(Subject)
            .where(Subject.book_id == book_id, Subject.code.in_(codes))
            .order_by(Subject.year, Subject.id)
        ).all():
            rows_by_code.setdefault(row.code, []).append(row)

    parent_ids = {s.parent_id for s in subjects if s.parent_id}
    parent_code_by_id: dict[int, str] = {}
    if parent_ids:
        parent_code_by_id = {
            int(pid): code
            for pid, code in db.execute(
                select(Subject.id, Subject.code).where(Subject.id.in_(parent_ids))
            ).all()
            if pid is not None and code
        }
    parent_codes = set(parent_code_by_id.values())
    parent_ids_by_code: dict[str, list[int]] = {}
    if parent_codes:
        for pid, code in db.execute(
            select(Subject.id, Subject.code).where(
                Subject.book_id == book_id, Subject.code.in_(parent_codes)
            )
        ).all():
            parent_ids_by_code.setdefault(code, []).append(int(pid))

    names = {s.name for s in subjects if s.name}
    all_parent_ids = {pid for ids in parent_ids_by_code.values() for pid in ids}
    candidates_by_key: dict[tuple[str, int], list[Subject]] = {}
    if names and all_parent_ids:
        for row in db.scalars(
            select(Subject)
            .where(
                Subject.book_id == book_id,
                Subject.name.in_(names),
                Subject.parent_id.in_(all_parent_ids),
            )
            .order_by(Subject.year, Subject.id)
        ).all():
            if row.parent_id is not None:
                candidates_by_key.setdefault((row.name, int(row.parent_id)), []).append(row)

    result: dict[int, list[Subject]] = {}
    for subject in subjects:
        aliases = list(rows_by_code.get(subject.code, []))
        known_years = {row.year for row in aliases}
        parent_code = parent_code_by_id.get(subject.parent_id) if subject.parent_id else None
        if parent_code:
            by_year: dict[int, list[Subject]] = {}
            for pid in parent_ids_by_code.get(parent_code, []):
                for row in candidates_by_key.get((subject.name, pid), []):
                    if row.year in known_years:
                        continue
                    by_year.setdefault(row.year, []).append(row)
            for rows in by_year.values():
                if len(rows) == 1:
                    aliases.append(rows[0])
        result[int(subject.id)] = aliases
    return result


def all_issues(db: Session, book_id: int, from_date: Optional[date] = None,
               to_date: Optional[date] = None) -> dict[str, Any]:
    """全部 1002 末级账户里的资金线异常，供页面一次读回。"""
    subjects = db.scalars(select(Subject).where(
        Subject.book_id == book_id,
        Subject.is_leaf.is_(True),
        or_(*[Subject.code.startswith(prefix) for prefix in BANK_ACCOUNT_PREFIXES]),
    ).order_by(Subject.code, Subject.year.desc(), Subject.id.desc())).all()
    latest_by_code: dict[str, Subject] = {}
    for subject in subjects:
        latest_by_code.setdefault(subject.code, subject)
    candidates = [latest_by_code[code] for code in sorted(latest_by_code)]
    if not candidates:
        return {"accounts": [], "total": 0, "broken_total": 0}
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ValueError("起始日期不能晚于结束日期")

    aliases_by_id = _batch_aliases(db, book_id, candidates)
    groups: list[tuple[Subject, list[Subject]]] = []
    handled: set[int] = set()
    for subject in candidates:
        # **同一账户只报一次**：改过编码的账户会出现在两个 code 分组里
        # （新旧编码各一份），按科目身份去重，否则同一个断点报两遍（F38）。
        aliases = aliases_by_id.get(int(subject.id), [])
        identity = {int(row.id) for row in aliases}
        if identity & handled:
            continue
        handled |= identity
        groups.append((subject, aliases))

    all_ids = sorted({
        int(row.id) for _, aliases in groups for row in aliases
    } | {int(subject.id) for subject, _ in groups})
    all_codes = sorted({
        str(row.code) for _, aliases in groups for row in aliases if row.code
    } | {str(subject.code) for subject, _ in groups if subject.code})
    stmt_query = (
        select(BankStatement)
        .options(defer(BankStatement.diagnosis))
        .where(
            BankStatement.book_id == book_id,
            or_(
                BankStatement.account_subject_id.in_(all_ids),
                BankStatement.account_subject_code.in_(all_codes),
            ),
        )
        .order_by(BankStatement.period_start, BankStatement.id)
    )
    if from_date is not None:
        stmt_query = stmt_query.where(or_(
            BankStatement.period_end.is_(None),
            BankStatement.period_end >= from_date,
        ))
    if to_date is not None:
        stmt_query = stmt_query.where(or_(
            BankStatement.period_start.is_(None),
            BankStatement.period_start <= to_date,
        ))
    statements = list(db.scalars(stmt_query).all())
    stmt_by_id = {int(s.id): s for s in statements}
    rows_by_stmt: dict[int, list[_FundRow]] = {}
    if stmt_by_id:
        rows_stmt = select(
            *_FUND_ROW_COLUMNS,
            BankStatementRow.extra["extra"].astext.label("extra_serial"),
        ).where(
            BankStatementRow.book_id == book_id,
            BankStatementRow.statement_id == any_(sorted(stmt_by_id)),
        )
        if from_date is not None:
            rows_stmt = rows_stmt.where(BankStatementRow.tx_date >= from_date)
        if to_date is not None:
            rows_stmt = rows_stmt.where(BankStatementRow.tx_date <= to_date)
        for row in (_FundRow(*values) for values in db.execute(rows_stmt)):
            rows_by_stmt.setdefault(int(row.statement_id), []).append(row)

    stmt_order = {int(st.id): index for index, st in enumerate(statements)}
    stmts_by_subject: dict[int, list[BankStatement]] = {}
    stmts_by_code: dict[str, list[BankStatement]] = {}
    for statement in statements:
        if statement.account_subject_id:
            stmts_by_subject.setdefault(
                int(statement.account_subject_id), []).append(statement)
        if statement.account_subject_code:
            stmts_by_code.setdefault(
                str(statement.account_subject_code), []).append(statement)

    accounts = []
    for subject, aliases in groups:
        ids = {int(row.id) for row in aliases} or {int(subject.id)}
        codes = {str(row.code) for row in aliases if row.code} or {str(subject.code)}
        matched_stmts: dict[int, BankStatement] = {}
        for subject_id in ids:
            for statement in stmts_by_subject.get(subject_id, ()):
                matched_stmts[int(statement.id)] = statement
        for code in codes:
            for statement in stmts_by_code.get(code, ()):
                matched_stmts[int(statement.id)] = statement
        group_statements = sorted(
            matched_stmts.values(),
            key=lambda statement: stmt_order[int(statement.id)],
        )
        group_rows: list[_FundRow] = []
        for st in group_statements:
            group_rows.extend(rows_by_stmt.get(int(st.id), []))
        group_rows.sort(key=lambda r: (
            stmt_by_id[r.statement_id].period_start or date.max,
            r.statement_id, r.seq, r.id,
        ))
        sources = [
            _Source(row=row, statement=stmt_by_id[row.statement_id])
            for row in group_rows
        ]
        line = _line_from_sources(subject, sources, group_statements, from_date, to_date)
        if not line["issues"]:
            continue
        accounts.append({
            "account_subject_id": line["account_subject_id"],
            "account_code": line["account_code"],
            "account_name": line["account_name"],
            "bank_account_no": line["bank_account_no"],
            "chain_status": line["summary"]["chain_status"],
            "issues": line["issues"],
        })
    return {
        "accounts": accounts,
        "total": sum(len(account["issues"]) for account in accounts),
        "broken_total": sum(1 for account in accounts
                            for issue in account["issues"] if issue["severity"] == "error"),
    }


def parse_date_range(from_date: Optional[str], to_date: Optional[str]
                     ) -> tuple[Optional[date], Optional[date]]:
    """REST/MCP 共用的 YYYY-MM-DD 解析。"""
    parsed: list[Optional[date]] = []
    for value, label in ((from_date, "起始日期"), (to_date, "结束日期")):
        if value in (None, ""):
            parsed.append(None)
            continue
        try:
            parsed.append(date.fromisoformat(str(value)))
        except ValueError as exc:
            raise ValueError(f"{label}必须是 YYYY-MM-DD") from exc
    start, end = parsed
    if start is not None and end is not None and start > end:
        raise ValueError("起始日期不能晚于结束日期")
    return start, end


__all__ = [
    "CHAIN_BROKEN", "CHAIN_OK", "CHAIN_UNVERIFIABLE", "account_line",
    "all_issues", "parse_date_range",
]
