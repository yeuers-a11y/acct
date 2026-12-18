"""存疑凭证：账上有、对账单里找不到对应流水的那些凭证。

**这一页是流水对账的另一半。**

流水明细页那条路是「对账单上有、账上没有」→ 生成凭证。
这一页是反过来的：「账上有、对账单上没有」→ 那是**错账** ——
钱记在了不该记的地方，或者根本不该记。

判据（用户定的，2026-10-28）：

    该账户**在这份对账单覆盖期间内**的现金分录，在这份对账单的流水行里
    找不到「金额相等 + 方向对应 + 日期在窗口内」的那一行。

**为什么限定在期间内。** 期间外（上一期/下一期）的分录不在这份对账单的
覆盖范围里 —— 用户没传那个月的对账单，说明不了什么。把它们算成「疑问」
只会把清单淹掉。生产实测：账套只传了 2026-09 的对账单，若不限定期间，
十七张「疑问凭证」里有十二张是八月的账 —— 那些不是错账，是**没传对账单**。

**为什么只查绑了对账单的账户。** 没有对账单就没有「对不对得上」这件事。
1001 库存现金如果没绑对账单，它上面的分录无从判定 —— 那不叫疑问，
那叫「没资料」。

**为什么内部转账不算疑问。** 钱在自家账户之间挪（1001 现金 ↔ 1002 银行）：
银行流水里本来就没有这一行 —— 它不是错账，只是没走银行。

**只查现金科目。** 记在费用科目上的分录跟银行流水没有「同一笔钱」这层
关系 —— 那个方向是**对方科目**的事，流水这一侧判不了（与
:mod:`app.bankstatement.matching` 里 ``_cash_entries`` 同一个口径）。

**配对用的是流水明细页那同一把尺子**（:mod:`app.bankstatement.allocate`，
经由 :func:`app.bankstatement.service._pair_rows`）：**两页必须用同一把
尺子**，否则会出现「流水页说没入账、存疑页说对得上」这种两边都看不懂
的局面（2026-10-29 用户报的问题）。而且配对是**一对一**的 —— 账上四笔
同额而流水只有一行时，只有那一行对得上，另外三笔是**错账**，必须报出来
（旧算法让四笔都「对上了」，一笔错账都没报）。
"""
from __future__ import annotations

from decimal import Decimal
from datetime import date
from typing import Any, NamedTuple, Optional

from sqlalchemy import and_, any_, or_, select
from sqlalchemy.orm import Session

from app.bankstatement import allocate, service
from app.bankstatement.caliber import OWN_MONEY_SUBJECT_PREFIXES, shift_date_clamped
from app.models import BankStatement, BankStatementRow, Entry, Subject, Voucher

#: **邻期窗口**：期间之外这么多天以内的分录，本页**不判定**、但要报个数 ——
#: 用户看得见「那几个月还有 N 笔没说法」，而不是以为它们不存在。
NEAR_PERIOD_DAYS = 30

#: 凭证状态：已记账与未记账的凭证都算数（用户往往先录凭证再对账）。
VOUCHER_STATUSES = ("POSTED", "UNPOSTED")


class _EntryRow(NamedTuple):
    id: int
    voucher_id: int
    subject_id: int
    amount: Decimal
    direction: str
    line_no: int
    summary: str | None


class _VoucherRow(NamedTuple):
    id: int
    voucher_no: str | None
    voucher_date: date
    status: str


class _StatementRow(NamedTuple):
    id: int
    statement_id: int
    seq: int
    tx_date: date | None
    direction: str
    amount: Decimal | None
    summary: str | None
    counterparty_name: str | None
    status: str
    matched_voucher_id: int | None
    matched_invoice_record_id: int | None
    rejected_voucher_ids: list[int]
    review_voucher_id: int | None


_ENTRY_COLUMNS = (
    Entry.id,
    Entry.voucher_id,
    Entry.subject_id,
    Entry.amount,
    Entry.direction,
    Entry.line_no,
    Entry.summary,
)
_VOUCHER_COLUMNS = (
    Voucher.id,
    Voucher.voucher_no,
    Voucher.voucher_date,
    Voucher.status,
)
_STATEMENT_ROW_COLUMNS = (
    BankStatementRow.id,
    BankStatementRow.statement_id,
    BankStatementRow.seq,
    BankStatementRow.tx_date,
    BankStatementRow.direction,
    BankStatementRow.amount,
    BankStatementRow.summary,
    BankStatementRow.counterparty_name,
    BankStatementRow.status,
    BankStatementRow.matched_voucher_id,
    BankStatementRow.matched_invoice_record_id,
    BankStatementRow.rejected_voucher_ids,
    BankStatementRow.review_voucher_id,
)


def _pair_from_row(row: Any) -> tuple[_EntryRow, _VoucherRow]:
    split = len(_ENTRY_COLUMNS)
    return _EntryRow(*row[:split]), _VoucherRow(*row[split:split + len(_VOUCHER_COLUMNS)])


def _amount_key(value: Any) -> str:
    """金额的匹配键 —— **直接用 allocate.amount_key**（唯一权威实现）。

    同一笔钱在流水行与分录两处的字符串化结果可能不一样（"3984.0" 与
    "3984.00"），直接比字符串会漏配 —— 漏配的代价是凭空多出一张
    「存疑凭证」。可空金额（解析不出）也由它兜底成空串，不会抛异常（F68）。
    """
    return allocate.amount_key(value)


def _cash_direction(row_direction: str) -> Optional[str]:
    """流水方向 → 现金侧方向 —— **直接用 allocate.cash_direction**。

    认不出的方向返回 ``None``（不猜）：以前这里把 UNKNOWN 当成贷方，
    会把无关的一行报成「同额同向」，排查时指错方向（F33）。
    """
    return allocate.cash_direction(row_direction)


def _rows_of(db: Session, statement_id: int) -> list[_StatementRow]:
    rows = db.execute(
        select(*_STATEMENT_ROW_COLUMNS)
        .where(BankStatementRow.statement_id == statement_id)
        .order_by(BankStatementRow.seq)
    )
    return [_StatementRow(*row) for row in rows]


def _entries_on_account(db: Session, book_id: int, account_code: str,
                        lo: date, hi: date) -> list[tuple[_EntryRow, _VoucherRow]]:
    """某个现金科目上、凭证日期落在 [lo, hi] 里的分录（连同凭证）。

    **按科目编码取，不按 id。** 科目表每个年度各有一份（2026 的 1002 与
    2027 的 1002 是两行不同的记录），跨年搬科目时 id 会变（见
    :func:`app.bankstatement.service._remap_subjects`）。按 id 比，跨年
    那一笔就**看不见** —— 明明是同一个银行账户上的钱，却压根没进这一页
    的视野。
    """
    if not account_code:
        return []
    rows = db.execute(
        select(*_ENTRY_COLUMNS, *_VOUCHER_COLUMNS)
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(
            Voucher.book_id == book_id,
            Subject.book_id == book_id,
            Subject.code == account_code,
            Voucher.voucher_date >= lo,
            Voucher.voucher_date <= hi,
            Voucher.status.in_(VOUCHER_STATUSES),
        )
    )
    return [_pair_from_row(row) for row in rows]


def _internal_transfer_vouchers(db: Session, voucher_ids: set[int]) -> set[int]:
    """哪些凭证是**内部转账**（自家账户之间挪钱）。

    钱在自家账户之间挪（1001 抽屉里的现金 ↔ 1002 银行 ↔ 1012 支付宝）：
    银行流水里本来就没有这一行 —— 它不是错账，只是没走银行。

    **这里用的是「全系统的货币资金口径」（1001/1002/1012），不是这一条线
    那个窄口径**（``caliber`` 里只认 1002）—— 两个问题问的不是一回事：

    * 「这份对账单能绑在哪个账户上、拿哪边的分录去跟银行流水对」→
      只能是银行账户（1002）；
    * 「这笔钱是不是在自家账户之间挪」→ 抽屉里的现金、支付宝里的钱
      **都是自家的钱**，一样算内部转账。

    口径混了会出**假存疑**：取现（借 1001 / 贷 1002）如果按窄口径判，
    1001 侧不算「自家账户」，那张凭证就只剩 1002 一个现金侧 → 不算内部
    转账 → 1002 那一侧被判成「对账单里找不到对应流水」。取现存现每天
    都发生，这么判会凭空多出一堆「错账」。

    **一次查完，不一条一条查** —— 候选可能有几十张，逐条查就是 N+1。
    """
    if not voucher_ids:
        return set()
    rows = db.execute(
        select(Entry.voucher_id, Subject.code)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(Entry.voucher_id == any_(sorted(voucher_ids)))
    ).all()
    cash_by_voucher: dict[int, set[int]] = {}
    for voucher_id, code in rows:
        if code.startswith(OWN_MONEY_SUBJECT_PREFIXES):
            cash_by_voucher.setdefault(voucher_id, set()).add(code)
    return {vid for vid, codes_set in cash_by_voucher.items()
            if len(codes_set) >= 2}


class _ClueIndex:
    """流水线索的只读索引，避免每条存疑分录都重扫并重算整份流水。"""

    def __init__(self, rows: list[_StatementRow]) -> None:
        self._by_key: dict[
            tuple[str, str | None], list[tuple[int, _StatementRow]]
        ] = {}
        self._by_date: dict[date, list[tuple[int, _StatementRow, str]]] = {}
        for position, row in enumerate(rows):
            if row.tx_date is None:
                continue
            key = (_amount_key(row.amount), _cash_direction(row.direction))
            self._by_key.setdefault(key, []).append((position, row))
            self._by_date.setdefault(row.tx_date, []).append(
                (position, row, key[0])
            )

    @staticmethod
    def _clue(kind: str, best: _StatementRow) -> dict[str, Any]:
        return {
            "kind": kind,
            "seq": best.seq,
            "tx_date": best.tx_date.isoformat(),
            "amount": str(best.amount),
            "direction": best.direction,
            "days_diff": 0,
            "summary": best.summary or "",
            "counterparty_name": best.counterparty_name or "",
        }

    def clues(self, entry: Entry | _EntryRow,
              voucher_date: date) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        amount_key = _amount_key(entry.amount)
        same_amount = self._by_key.get((amount_key, entry.direction))
        if same_amount:
            position, best = min(
                same_amount,
                key=lambda item: (
                    abs((item[1].tx_date - voucher_date).days), item[0]
                ),
            )
            clue = self._clue("AMOUNT", best)
            clue["days_diff"] = abs((best.tx_date - voucher_date).days)
            out.append(clue)

        near: list[tuple[int, _StatementRow]] = []
        for offset in range(-3, 4):
            ordinal = voucher_date.toordinal() + offset
            if not date.min.toordinal() <= ordinal <= date.max.toordinal():
                continue
            day = date.fromordinal(ordinal)
            for position, row, row_amount_key in self._by_date.get(day, ()):
                if row_amount_key != amount_key:
                    near.append((position, row))
        if near:
            _position, best = min(
                near,
                key=lambda item: (
                    abs((item[1].tx_date - voucher_date).days), item[0]
                ),
            )
            clue = self._clue("DATE", best)
            clue["days_diff"] = abs((best.tx_date - voucher_date).days)
            out.append(clue)
        return out


def _clues(rows: list[_StatementRow], entry: Entry | _EntryRow,
           voucher_date: date, *, index: _ClueIndex | None = None) -> list[dict[str, Any]]:
    """给这条存疑分录找**线索** —— 它最可能错在哪。

    **只进 API，不上界面**（2026-10-28 用户定的口径：页面上只说
    「对账单里没找到对应这笔的流水」，不要拿线索去编一个近似解释）。
    线索留着是为了**排查时能一眼看出**是金额错了还是日期错了。

    两种线索：

    * ``AMOUNT`` —— **金额对得上、日期对不上**（最常见：记账晚了）；
    * ``DATE`` —— **日期附近有流水、金额对不上**（金额记错了）。
    """
    return (index or _ClueIndex(rows)).clues(entry, voucher_date)


def _reason() -> str:
    """一句话说清「为什么可疑」—— 页面上直接显示这句。

    **只说结论，不编故事**（2026-10-28 用户定的口径）。

    判据就一条：**按金额没匹配到**。这一条就是存疑的**全部**理由。

    以前这里写的是「2026-09-15 前后有一笔流水，金额是 8588.00，对不上」
    （或者「金额对得上，但流水那笔在 X 月 X 日，差 40 天」）—— 那是拿
    「日期附近有个流水」去**近似解释**一笔根本对不上的账。读起来像
    「差一点就匹配上了」，反而让人以为没匹配上只是日期差了几天，
    于是去改日期而不是改金额 —— 改错地方了。

    所以统一一句话：**对账单里没有找到对应这笔的流水**。

    线索（``clues``）仍然算、仍然进 API：它是给排查用的诊断信息，
    **但不上界面**（页面上只显示这句话 + 账户与期间）。
    """
    return "对账单里没有找到对应这笔的流水"


def _one_statement(
    db: Session,
    book_id: int,
    statement: BankStatement,
    *,
    rows: list[_StatementRow] | None = None,
    account: Subject | None = None,
    has_preloaded_account: bool = False,
    preloaded_invoice_claims: dict[int, int] | None = None,
    code_entries: list[tuple[_EntryRow, _VoucherRow]] | None = None,
    internal_ids_map: set[int] | None = None,
) -> dict[str, Any]:
    """一份对账单 → 它那个账户上的存疑凭证。"""
    if rows is None:
        rows = _rows_of(db, statement.id)
    if not has_preloaded_account:
        account = db.get(Subject, statement.account_subject_id)

    # **没有期间就没有判定的那把尺子** —— 期间可空（理论上），这时候
    # 一律判「不判定」，而不是拿一个空区间去比（那会把整本账都算成疑问）。
    if statement.period_start is None or statement.period_end is None:
        return {
            "statement_id": statement.id,
            "account_subject_id": statement.account_subject_id,
            "account_code": (account.code if account else ""),
            "account_name": (account.name if account else ""),
            "period_start": "",
            "period_end": "",
            "period_text": "",
            "row_count": len(rows),
            "entry_count": 0,
            "matched_count": 0,
            "suspicious_count": 0,
            "internal_transfer_count": 0,
            "near_period_uncounted": 0,
            "vouchers": [],
        }

    if code_entries is not None:
        blocked = {
            int(row.id) for row in rows
            if row.matched_invoice_record_id
            and (preloaded_invoice_claims is None or int(row.id) not in preloaded_invoice_claims)
        }
        claim_vids: set[int] = set()
        for row in rows:
            rid = int(row.id)
            if rid in blocked:
                continue
            if not row.matched_invoice_record_id and row.matched_voucher_id:
                claim_vids.add(int(row.matched_voucher_id))
            if preloaded_invoice_claims and rid in preloaded_invoice_claims:
                claim_vids.add(int(preloaded_invoice_claims[rid]))
        lo_pair, hi_pair = service._entry_scope(statement, service._row_sides(rows))
        acc_sides = [
            allocate.EntrySide(
                id=int(e.id),
                voucher_id=int(v.id),
                voucher_no=v.voucher_no or "",
                voucher_date=v.voucher_date,
                amount=Decimal(str(e.amount)),
                direction=e.direction,
            )
            for e, v in code_entries
            if lo_pair is not None and hi_pair is not None and lo_pair <= v.voucher_date <= hi_pair
        ] if account is not None else []
        extra_sides = [
            allocate.EntrySide(
                id=int(e.id),
                voucher_id=int(v.id),
                voucher_no=v.voucher_no or "",
                voucher_date=v.voucher_date,
                amount=Decimal(str(e.amount)),
                direction=e.direction,
            )
            for e, v in code_entries
            if v.id in claim_vids
        ] if (account is not None and claim_vids) else []
        allocation, _invoice_claims = service._pair_rows(
            db, book_id, statement, rows,
            preloaded_invoice_claims=preloaded_invoice_claims,
            preloaded_entries_for_account=acc_sides,
            preloaded_extra_voucher_entries=extra_sides,
        )
        entries = [
            (e, v) for e, v in code_entries
            if statement.period_start <= v.voucher_date <= statement.period_end
        ] if account is not None else []
    else:
        allocation, _invoice_claims = service._pair_rows(db, book_id, statement, rows)
        entries = [entry for entry in _entries_on_account(
            db, book_id, account.code if account else "",
            statement.period_start, statement.period_end)]

    matched_entry_ids = {pair.entry_id for pair in allocation.pairs.values()}
    candidates: list[tuple[_EntryRow, _VoucherRow]] = []
    matched = 0
    for entry, voucher in entries:
        if entry.id in matched_entry_ids:
            matched += 1
        else:
            candidates.append((entry, voucher))

    if internal_ids_map is not None:
        internal_ids = {vid for vid in ({voucher.id for _, voucher in candidates}) if vid in internal_ids_map}
    else:
        internal_ids = _internal_transfer_vouchers(
            db, {voucher.id for _, voucher in candidates})
    internal = [pair for pair in candidates if pair[1].id in internal_ids]
    real = [pair for pair in candidates if pair[1].id not in internal_ids]

    near_uncounted = 0
    lo = shift_date_clamped(statement.period_start, -NEAR_PERIOD_DAYS)
    hi = shift_date_clamped(statement.period_end, NEAR_PERIOD_DAYS)
    if code_entries is not None:
        near = [
            (e, v) for e, v in code_entries
            if lo <= v.voucher_date <= hi
        ] if account is not None else []
    else:
        near = _entries_on_account(db, book_id, account.code if account else "", lo, hi)
    for entry, voucher in near:
        if statement.period_start <= voucher.voucher_date <= statement.period_end:
            continue
        if entry.id in matched_entry_ids:
            continue
        near_uncounted += 1

    vouchers: list[dict[str, Any]] = []
    clue_index = _ClueIndex(rows)
    for entry, voucher in sorted(real, key=lambda p: (p[1].voucher_date,
                                                       p[1].voucher_no)):
        clues = _clues(rows, entry, voucher.voucher_date, index=clue_index)
        vouchers.append({
            "voucher_id": voucher.id,
            "voucher_no": voucher.voucher_no,
            "voucher_date": voucher.voucher_date.isoformat(),
            "voucher_status": voucher.status,
            "entry_id": entry.id,
            "line_no": entry.line_no,
            "subject_id": entry.subject_id,
            "amount": str(entry.amount),
            "direction": entry.direction,
            "summary": entry.summary or "",
            "reason": _reason(),
            # 线索只进 API、不上界面（见 ``_reason`` 的说明）。
            "clues": clues,
        })

    return {
        "statement_id": statement.id,
        "account_subject_id": statement.account_subject_id,
        "account_code": (account.code if account else ""),
        "account_name": (account.name if account else ""),
        "period_start": statement.period_start.isoformat() if statement.period_start else "",
        "period_end": statement.period_end.isoformat() if statement.period_end else "",
        "period_text": (f"{statement.period_start} ~ {statement.period_end}"
                        if statement.period_start and statement.period_end else ""),
        "row_count": len(rows),
        "entry_count": len(entries),
        "matched_count": matched,
        "suspicious_count": len(vouchers),
        "internal_transfer_count": len(internal),
        "near_period_uncounted": near_uncounted,
        "vouchers": vouchers,
    }


def suspicious_vouchers(db: Session, book_id: int) -> dict[str, Any]:
    """账套里所有「存疑凭证」。

    返回按**对账单**分组的结构 —— 一份对账单 = 一个账户 + 一段期间，
    期间就是判定的那把尺子，所以按它分组才说得清「这一笔凭什么可疑」。
    """
    statements = list(db.scalars(
        select(BankStatement)
        .where(BankStatement.book_id == book_id)
        .order_by(BankStatement.id)).all())
    if not statements:
        return {
            "groups": [],
            "total_suspicious": 0,
            "total_internal_transfer": 0,
            "total_near_period_uncounted": 0,
        }

    stmt_ids = [int(st.id) for st in statements]
    all_rows = [
        _StatementRow(*row) for row in db.execute(
            select(*_STATEMENT_ROW_COLUMNS)
        .where(BankStatementRow.statement_id == any_(stmt_ids))
        .order_by(BankStatementRow.statement_id, BankStatementRow.seq)
        )
    ]
    rows_by_stmt: dict[int, list[_StatementRow]] = {sid: [] for sid in stmt_ids}
    for row in all_rows:
        rows_by_stmt.setdefault(int(row.statement_id), []).append(row)

    subj_ids = sorted({int(st.account_subject_id) for st in statements if st.account_subject_id})
    accounts_by_id = (
        {int(s.id): s for s in db.scalars(select(Subject).where(Subject.id == any_(subj_ids))).all()}
        if subj_ids else {}
    )
    all_invoice_claims = service._invoice_claim_vouchers(db, all_rows)

    dated_stmts = [st for st in statements if st.period_start is not None and st.period_end is not None]
    account_codes: set[str] = set()
    min_date: date | None = None
    max_date: date | None = None
    all_claim_vids: set[int] = set()
    for st in dated_stmts:
        acc = accounts_by_id.get(st.account_subject_id)
        if acc is not None and acc.code:
            account_codes.add(acc.code)
        s_rows = rows_by_stmt.get(int(st.id), [])
        lo_pair, hi_pair = service._entry_scope(st, service._row_sides(s_rows))
        for d in (
            lo_pair,
            hi_pair,
            shift_date_clamped(st.period_start, -NEAR_PERIOD_DAYS),
            shift_date_clamped(st.period_end, NEAR_PERIOD_DAYS),
        ):
            if d is not None:
                if min_date is None or d < min_date:
                    min_date = d
                if max_date is None or d > max_date:
                    max_date = d
        for row in s_rows:
            rid = int(row.id)
            if row.matched_invoice_record_id:
                vid = all_invoice_claims.get(rid)
                if vid is not None:
                    all_claim_vids.add(int(vid))
            elif row.matched_voucher_id:
                all_claim_vids.add(int(row.matched_voucher_id))

    entries_by_code: dict[str, list[tuple[_EntryRow, _VoucherRow]]] = {}
    if account_codes:
        date_filters = []
        if min_date is not None and max_date is not None:
            date_filters.append(and_(Voucher.voucher_date >= min_date, Voucher.voucher_date <= max_date))
        if all_claim_vids:
            date_filters.append(Entry.voucher_id == any_(sorted(all_claim_vids)))
        if date_filters:
            stmt = (
                select(*_ENTRY_COLUMNS, *_VOUCHER_COLUMNS, Subject.code)
                .join(Voucher, Voucher.id == Entry.voucher_id)
                .join(Subject, Subject.id == Entry.subject_id)
                .where(
                    Voucher.book_id == book_id,
                    Subject.book_id == book_id,
                    Subject.code == any_(sorted(account_codes)),
                    Voucher.status.in_(VOUCHER_STATUSES),
                    or_(*date_filters),
                )
            )
            for row in db.execute(stmt):
                entry, voucher = _pair_from_row(row)
                scode = row[len(_ENTRY_COLUMNS) + len(_VOUCHER_COLUMNS)]
                entries_by_code.setdefault(scode, []).append((entry, voucher))

    # 预先跑完各对账单的配对，汇总全部未匹配候选凭证后只查 1 次 _internal_transfer_vouchers。
    all_cand_vids: set[int] = set()
    # 先只计算不依赖 internal_ids 的第一遍；为了零 SQL 复用同一组 code_entries，
    # 若先把全部 statement 的 candidates 汇总，再统一判一次内部转账，最后填回即可。
    st_prepared: list[tuple[
        BankStatement,
        list[_StatementRow],
        Subject | None,
        list[tuple[_EntryRow, _VoucherRow]],
        list[tuple[_EntryRow, _VoucherRow]],
        int,
        int,
    ]] = []
    groups_map: dict[int, dict[str, Any]] = {}
    for st in statements:
        s_rows = rows_by_stmt.get(int(st.id), [])
        acc = accounts_by_id.get(st.account_subject_id)
        if st.period_start is None or st.period_end is None:
            groups_map[int(st.id)] = _one_statement(
                db, book_id, st,
                rows=s_rows, account=acc, has_preloaded_account=True,
            )
            continue
        code_ents = entries_by_code.get(acc.code, []) if acc is not None else []
        blocked = {
            int(row.id) for row in s_rows
            if row.matched_invoice_record_id and int(row.id) not in all_invoice_claims
        }
        claim_vids: set[int] = set()
        for row in s_rows:
            rid = int(row.id)
            if rid in blocked:
                continue
            if not row.matched_invoice_record_id and row.matched_voucher_id:
                claim_vids.add(int(row.matched_voucher_id))
            if rid in all_invoice_claims:
                claim_vids.add(int(all_invoice_claims[rid]))
        lo_pair, hi_pair = service._entry_scope(st, service._row_sides(s_rows))
        acc_sides = [
            allocate.EntrySide(
                id=int(e.id),
                voucher_id=int(v.id),
                voucher_no=v.voucher_no or "",
                voucher_date=v.voucher_date,
                amount=Decimal(str(e.amount)),
                direction=e.direction,
            )
            for e, v in code_ents
            if lo_pair is not None and hi_pair is not None and lo_pair <= v.voucher_date <= hi_pair
        ] if acc is not None else []
        extra_sides = [
            allocate.EntrySide(
                id=int(e.id),
                voucher_id=int(v.id),
                voucher_no=v.voucher_no or "",
                voucher_date=v.voucher_date,
                amount=Decimal(str(e.amount)),
                direction=e.direction,
            )
            for e, v in code_ents
            if v.id in claim_vids
        ] if (acc is not None and claim_vids) else []
        allocation, _ = service._pair_rows(
            db, book_id, st, s_rows,
            preloaded_invoice_claims=all_invoice_claims,
            preloaded_entries_for_account=acc_sides,
            preloaded_extra_voucher_entries=extra_sides,
        )
        matched_entry_ids = {pair.entry_id for pair in allocation.pairs.values()}
        entries = [
            (e, v) for e, v in code_ents
            if st.period_start <= v.voucher_date <= st.period_end
        ] if acc is not None else []
        candidates: list[tuple[_EntryRow, _VoucherRow]] = []
        matched = 0
        for entry, voucher in entries:
            if entry.id in matched_entry_ids:
                matched += 1
            else:
                candidates.append((entry, voucher))
                all_cand_vids.add(int(voucher.id))
        lo_near = shift_date_clamped(st.period_start, -NEAR_PERIOD_DAYS)
        hi_near = shift_date_clamped(st.period_end, NEAR_PERIOD_DAYS)
        near_uncounted = 0
        if acc is not None:
            for entry, voucher in code_ents:
                if not (lo_near <= voucher.voucher_date <= hi_near):
                    continue
                if st.period_start <= voucher.voucher_date <= st.period_end:
                    continue
                if entry.id in matched_entry_ids:
                    continue
                near_uncounted += 1
        st_prepared.append((st, s_rows, acc, entries, candidates, matched, near_uncounted))

    all_internal_ids = _internal_transfer_vouchers(db, all_cand_vids)
    for st, s_rows, acc, entries, candidates, matched, near_uncounted in st_prepared:
        internal = [pair for pair in candidates if pair[1].id in all_internal_ids]
        real = [pair for pair in candidates if pair[1].id not in all_internal_ids]
        vouchers: list[dict[str, Any]] = []
        clue_index = _ClueIndex(s_rows)
        for entry, voucher in sorted(real, key=lambda p: (p[1].voucher_date, p[1].voucher_no)):
            clues = _clues(s_rows, entry, voucher.voucher_date, index=clue_index)
            vouchers.append({
                "voucher_id": voucher.id,
                "voucher_no": voucher.voucher_no,
                "voucher_date": voucher.voucher_date.isoformat(),
                "voucher_status": voucher.status,
                "entry_id": entry.id,
                "line_no": entry.line_no,
                "subject_id": entry.subject_id,
                "amount": str(entry.amount),
                "direction": entry.direction,
                "summary": entry.summary or "",
                "reason": _reason(),
                "clues": clues,
            })
        groups_map[int(st.id)] = {
            "statement_id": st.id,
            "account_subject_id": st.account_subject_id,
            "account_code": (acc.code if acc else ""),
            "account_name": (acc.name if acc else ""),
            "period_start": st.period_start.isoformat() if st.period_start else "",
            "period_end": st.period_end.isoformat() if st.period_end else "",
            "period_text": (f"{st.period_start} ~ {st.period_end}"
                            if st.period_start and st.period_end else ""),
            "row_count": len(s_rows),
            "entry_count": len(entries),
            "matched_count": matched,
            "suspicious_count": len(vouchers),
            "internal_transfer_count": len(internal),
            "near_period_uncounted": near_uncounted,
            "vouchers": vouchers,
        }

    groups = [groups_map[int(st.id)] for st in statements]
    return {
        "groups": groups,
        "total_suspicious": sum(g["suspicious_count"] for g in groups),
        "total_internal_transfer": sum(g["internal_transfer_count"] for g in groups),
        "total_near_period_uncounted": sum(g["near_period_uncounted"] for g in groups),
    }
