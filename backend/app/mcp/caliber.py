"""MCP 层的**口径集中地**。

这一整个模块存在的理由只有一条：**MCP 侧不自己写第二套聚合**。

余额、发生额、损益、现金类判定、方向判定、年度与期间解析 —— 全部委托给
既有的引擎与报表求值器（``app/ledger/*``、``app/reports/evaluate.py``、
``app/accounting/*``）。本仓的历史审计第 7.3 节记过一次「导出与页面显示
对不上」，根因是同一个口径有了两份实现。MCP 若再写一份，它就是第三份。

所以这里的函数**只做三件事**：

1. 把 agent 传来的字符串（``"2026-10"`` / ``"560207"`` / ``"租金"``）
   翻译成既有服务能吃的对象；
2. 把既有服务抛的 ``HTTPException`` 翻译成 MCP 错误；
3. 把「取数口径」的**差异**显式写进出参（``caliber`` / ``notes``），
   让 agent 知道自己手里的数是哪个口径下的。

**年度一律显式化。** 科目表每个会计年度各有一份（迁移 0032），2026 的 1002
与 2027 的 1002 是两行、两个 id。拿错年度的 id **会被挡下**（结构化 400，
并指出该 id 属于哪一年），不会静默返回空 —— 「空」才是最坏的一种错。所以
「不传年度」时用 ``current_accounting_year``
（**不是**服务器日历年：连接池把会话时区钉死成 UTC），并在出参里标注用的是
哪一年。
"""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Iterable, NamedTuple, Optional

from sqlalchemy import Text, cast, func, literal, or_, select, tuple_
from sqlalchemy.orm import Session, aliased

from app.accounting.organize import CASH_SUBJECT_PREFIXES, cash_flow_kind
from app.core.config import settings
from app.core.deps import DB_INT_MAX
from app.core.money import money_str as _money_str
from app.ledger.cache import cache_for
from app.ledger.engine import orient as _orient
from app.mcp.memo import SESSION_MEMO_KEY, session_memo
from app.mcp.years import checked_year
from app.models import Book, Period, Subject, Voucher

#: 科目类别的中文映射。**以 ``api/subjects.py`` 为准** —— 那是界面上显示的
#: 那一版。``printing/preview.py`` 与 ``accounting/subject_importer.py`` 里
#: 各有一份不一致的副本；MCP 用界面的口径，agent 看到的词与用户看到的词
#: 才是一致的。
CATEGORY_CN = {
    "ASSET": "资产",
    "LIABILITY": "负债",
    "EQUITY": "权益",
    "COST": "成本",
    "PROFIT": "损益",
}

#: 现金类科目编码前缀。与 ``accounting/organize.py`` 是**同一份常量**，
#: 不是复制 —— 「真付出去」这个判据全仓只能有一处。
CASH_PREFIXES = CASH_SUBJECT_PREFIXES

ZERO = Decimal("0")


# --------------------------------------------------------------------- 金额

def money_str(value) -> str:
    """金额 → 字符串（两位小数，单位元）。

    **为什么用字符串而不是数字**：JSON 里的浮点数是二进制近似，
    ``Decimal("12800.00")`` 转成 float 再转回字符串会得到 ``12800.0`` 甚至
    ``12800.000000000002``。agent 拿到的数要能和系统界面**逐字**对上，
    所以这里出参一律用字符串承载金额，并带 ``currency: "CNY"``。

    负数是**红字**（冲销），照原样保留符号 —— 把它改成正数就丢了信息。

    **实现不在这里**：舍入规则与「两位小数」这个形态只有一份，在
    ``app/core/money.py``。报表通道（``app/reports/evaluate.py``）用的是同一份
    —— 否则「同一个量有了两份实现」，界面与导出就又会对不上
    （审计 §4.5 / §3.26）。这里只保留这个名字，MCP 的调用方不用改。
    """
    return _money_str(value)


def money_value(value) -> Decimal:
    """把出参里的金额字符串变回 Decimal（给内部计算用）。"""
    if value is None:
        return ZERO
    return Decimal(str(value))


def is_cash_code(code: str | None) -> bool:
    """这个科目是不是现金类（库存现金 / 银行存款 / 其他货币资金）。"""
    return (code or "").startswith(CASH_PREFIXES)


def cash_flow_kind_of(entries, income_of=None) -> str:
    """收/付/转账判定 → 英文标识。

    委托 ``accounting/organize.cash_flow_kind``（官方口径，按现金类科目
    **净额**判方向），这里只做一层命名映射。MCP 不自己判「钱往哪边走」。
    """
    kind = cash_flow_kind(entries, income_of)
    return {0: "RECEIPT", 1: "PAYMENT", 2: "TRANSFER"}.get(kind, "TRANSFER")


# --------------------------------------------------------------------- 年度

def resolve_year(db: Session, book: Book, year: Optional[int]) -> int:
    """把「用户指的年度」解析成一个具体的年度。

    没指定时用**这个账套当前在记的那一年**（最近一期有凭证的期间所在的
    年度，一张都没有时退回账套启用年度）—— 与
    ``accounting.periods.current_accounting_year`` 同一个口径。

    **不用服务器日历年**：本项目把数据库连接的会话时区钉死成 UTC，于是
    每年 1 月 1 日的 8 小时窗口里北京时间已经跨年、UTC 还没跨年；而一本
    2026 年建的账补录 2025 年的分录时，「本年」算的也应该是 2026。
    """
    if year is not None:
        return checked_year(year)
    # 「最近一期有凭证的期间」的年度 —— 与 ``current_accounting_year`` 的
    # ``max(period.year) JOIN voucher`` 同一个答案（``ord`` 与年月同序），
    # 但与 :func:`current_period` 共用同一次查询（会话内只查一次）。
    latest = latest_voucher_period(db, book.id)
    return int(latest.year) if latest is not None else int(book.start_year)


def known_years(db: Session, book_id: int) -> list[int]:
    """这个账套**有科目表**的年度（倒序）。

    「有年度」的口径是**有科目表行**，不是有期间行 —— 期间是账套启用后
    自动铺的，而科目表可能还没有（初始化没做完）。agent 问「有哪些年」时
    拿到的是「哪些年的账能查」。
    """
    return sorted(subject_counts_by_year(db, book_id), reverse=True)


def subject_counts_by_year(db: Session, book_id: int) -> dict[int, int]:
    """各年度科目表的科目数（``{year: n}``）。**同一次请求内只查一次。**

    「有哪些年度」（:func:`known_years`）与「每年多少科目」本是同一次分组，
    账套总览两样都要。
    """
    rows = session_memo(db, ("subject_counts_by_year", int(book_id)), lambda: db.execute(
        select(Subject.year, func.count(Subject.id))
        .where(Subject.book_id == book_id)
        .group_by(Subject.year)
    ).all())
    return {int(y): int(n) for y, n in rows}


# --------------------------------------------------------------------- 期间

def all_periods(db: Session, book_id: int) -> list[Period]:
    """这个账套的全部期间，按 ``ord`` 升序。**同一次请求内只查一次库。**

    **为什么要记。** 一次工具调用里「这个账套有哪些期间」会被问好几遍：
    ``ledger_balance`` 先拿年度范围、算结转窗口时又要一次；``accounting_context``
    同样两遍。实测 ``ledger_balance`` 一次调用发 19 条 SQL，其中 3 条是
    ``SELECT period.*``。

    **只记一个会话、不跨请求**（``app/mcp/memo.py``）：期间表会被加年度、结账、
    反结账改，跨请求缓存会让 agent 拿到一份「上个月还存在」的期间清单。

    **为什么返回副本。** 调用方拿到的是 list，记住的那一份不能被谁原地改掉
    （``periods.sort()`` / ``periods.pop()`` 会让后面每一次调用看到被改过的
    顺序）。复制 12~60 个对象引用的代价远小于重查一遍库。
    """
    return list(_period_index(db, book_id)[0])


def _period_index(db: Session, book_id: int) -> tuple[tuple[Period, ...], frozenset[int]]:
    """``(全部期间按 ord 升序, 有凭证的期间 id)``。**同一次请求内只查一次。**

    「有没有凭证」用一条按期 ``EXISTS``（走 ``uq_voucher_period_no`` 的前缀，每期
    一次索引探测）随期间清单一起带回：「最近一期有凭证的期间」
    （:func:`latest_voucher_period`）从前单独一条 ``period JOIN voucher ORDER BY
    ord DESC LIMIT 1``，要扫这本账的凭证再排序，实测比这条合并查询还慢一倍。
    """
    def load():
        has_voucher = (
            select(Voucher.id).where(Voucher.period_id == Period.id).exists()
        )
        rows = db.execute(
            select(Period, has_voucher)
            .where(Period.book_id == book_id)
            .order_by(Period.ord)
        ).all()
        return (
            tuple(p for p, _ in rows),
            frozenset(int(p.id) for p, flag in rows if flag),
        )

    return session_memo(db, ("period_index", int(book_id)), load)


def find_period_by_code(db: Session, book_id: int, code: str) -> Period:
    """按 ``YYYY-MM`` 取期间。

    取不到时**说清楚原因**：「这个账套从 X 月起启用」比「期间不存在」
    有用得多 —— agent 问 2026-01 而账套 2026-03 才启用，它需要知道是
    「没这个期间」还是「问错了年份」。

    **走 :func:`all_periods` 的会话缓存，不再单独查库。**
    调用方几乎总是先拿过期间清单（算年度范围、结转窗口、期间列表），
    再定位具体某期；同一事务快照里期间表不会变，重查一遍纯属浪费。
    实测 ``ledger_balance`` / ``search_vouchers`` / ``monthly_detail`` /
    ``get_account_ledger_line`` / ``get_fund_line`` 各因此少发一条 SQL。

    **按 year/month 查，不按 ``code`` 查。**
    ``Period.code`` 是模型上的一个 **Python property**（``f"{year}-{month:02d}"``），
    **不是数据库列** —— 拿它拼 where 子句不会报错，只会永远查不到
    （class 级取到的是 property 对象，与字符串比较恒为假）。
    """
    code = (code or "").strip()
    year, month = _split_period_code(code)
    norm = f"{year:04d}-{month:02d}"
    rows = all_periods(db, book_id)
    for period in rows:
        if period.year == year and period.month == month:
            return period
    if not rows:
        raise McpPeriodError(
            f"账套还没有任何会计期间，无法定位 {norm}")
    first, last = rows[0], rows[-1]
    if norm < first.code:
        raise McpPeriodError(
            f"该账套从 {first.code} 起才有会计期间，{norm} 在启用之前",
            detail={"valid": f"{first.code} ~ {last.code}", "example": {"period": first.code}},
        )
    if norm > last.code:
        raise McpPeriodError(
            f"该账套的最后一个会计期间是 {last.code}，{norm} 还没有到",
            detail={"valid": f"{first.code} ~ {last.code}", "example": {"period": last.code}},
        )
    raise McpPeriodError(
        f"期间 {norm} 不在该账套的会计期间范围内",
        detail={"valid": f"{first.code} ~ {last.code}", "example": {"period": last.code}},
    )


def _split_period_code(code: str) -> tuple[int, int]:
    """``YYYY-MM`` → ``(year, month)``。格式不对就报 400。"""
    parts = (code or "").split("-")
    if len(parts) != 2:
        raise McpPeriodError(
            f"期间格式应为 YYYY-MM，收到的是 {code!r}")
    try:
        year = int(parts[0])
        month = int(parts[1])
    except (TypeError, ValueError):
        raise McpPeriodError(
            f"期间格式应为 YYYY-MM，收到的是 {code!r}")
    if not 1 <= month <= 12:
        raise McpPeriodError(f"月份 {month} 不合法（期间格式为 YYYY-MM）")
    return year, month


def current_period(db: Session, book_id: int) -> Optional[Period]:
    """「当前在记的那一期」。

    口径：**最近一期有凭证的期间**；一张凭证都没有时退回**最后一个期间**
    （账套刚建好、还没记第一张凭证时，agent 问「现在到哪个月了」，
    答「最后一个月」比答「没有」有用）。
    """
    period = latest_voucher_period(db, book_id)
    if period is not None:
        return period
    rows = all_periods(db, book_id)
    return rows[-1] if rows else None


def latest_voucher_period(db: Session, book_id: int) -> Optional[Period]:
    """最近一期**有凭证**的期间；一张凭证都没有时为 ``None``。**同一次请求内只查一次。**

    「当前期间」（:func:`current_period`）与「当前年度」（:func:`resolve_year`）
    问的都是它：一次工具调用里两者常常都要。与期间清单同出一条查询
    （:func:`_period_index`），不再单独查库。
    """
    periods, with_voucher = _period_index(db, book_id)
    for period in reversed(periods):
        if period.id in with_voucher:
            return period
    return None


def latest_closed_period(db: Session, book_id: int) -> Optional[Period]:
    """最近一期**已结账**（locked）的期间。"""
    return db.scalar(
        select(Period).where(Period.book_id == book_id, Period.locked.is_(True))
        .order_by(Period.ord.desc()).limit(1)
    )


def months_between(from_period: Period, to_period: Period) -> int:
    """两个期间之间跨多少个月（含首尾）。"""
    return abs(to_period.ord - from_period.ord) + 1


def check_range(from_period: Period, to_period: Period) -> None:
    """区间上限闸。

    区间上限是 ``mcp_max_range_months``。它的作用是**防止 agent 一次把整本
    账拉走** —— 不是性能问题（分页已经限住了），是「一个令牌被拿去批量
    导出数据」这件事本身。

    **这一项只约束「跨期查询」，不约束「按年查询」（审查 L-27）。**
    ``search_vouchers`` 先用 ``year`` 把窗口夹成该年度（最多 12 个月），
    再调这里 —— 所以在那个工具上这条闸**永远不会触发**。这是**有意的**，
    不是漏洞：按年查询的窗口本来就比 60 个月更窄（12 < 60），也就是说
    它**比这条闸更严**。要把它「变成会触发」而靠放宽上限，是把一条保护
    拆了。

    所以各工具的口径是：

    * **跨期查询**（``ledger_balance`` 那种带 ``from_period_code`` 的区间）→
      这条闸真的会触发，超过 ``mcp_max_range_months`` 就报错；
    * **按年查询**（``search_vouchers``）→ 窗口已被年度夹住，比这条闸更严；
      工具的 ``notes`` 里会说明这一点（免得 agent 以为这条闸没生效）。
    """
    limit = settings.mcp_max_range_months
    span = months_between(from_period, to_period)
    if span > limit:
        raise McpPeriodError(
            f"查询区间跨 {span} 个月，超过单次上限 {limit} 个月；"
            "请拆成多次查询")
    if from_period.ord > to_period.ord:
        raise McpPeriodError("起始期间不能晚于结束期间")


def check_enum(value: Optional[str], allowed: tuple[str, ...], param: str) -> str:
    """枚举参数校验：非法值直接回**列出合法取值**的参数错误。

    **为什么不能让它落到服务端异常。** 非法枚举值以前是抛异常，异常又被
    MCP 的协议层翻成 ``-32602``（"结构不匹配"）—— 调用方看到的是一句跟
    「你传错了粒度」毫无关系的话，只能猜。**枚举参数传错是调用方的错，
    而调用方的错必须用一句「这里只支持 A / B / C」回给他**，他才能改。

    大小写与空白一律归一化（``" Month "`` 也算 ``month``）—— agent 传参
    不会特意对齐大小写，而大小写不敏感比报错更友好。
    """
    from app.mcp.errors import McpBadRequest

    text = (value or "").strip().lower()
    canonical = {item.lower(): item for item in allowed}
    if text not in canonical:
        raise McpBadRequest(
            f"{param} 只支持 {'、'.join(allowed)}；收到的是 {value!r}。",
            detail={"valid": list(allowed), "example": {param: allowed[0]}},
        )
    return canonical[text]


def clamp_page_size(page_size: Optional[int]) -> int:
    """把页长夹到 ``[1, mcp_max_page_size]``。

    **夹而不是报错**：agent 传一个大于上限的页长，是在说「我要更多」，
    而不是说「我做错了什么」。回一个夹过的页长 + 明确的 ``total``，
    它能自己继续翻页；回一个错误，它多半会直接把整个调用当失败。
    """
    limit = max(1, int(settings.mcp_max_page_size))
    if page_size is None:
        return min(50, limit)
    try:
        value = int(page_size)
    except (TypeError, ValueError, OverflowError):
        return min(50, limit)
    return max(1, min(value, limit))


def clamp_page(page: Optional[int]) -> int:
    """把页码夹到 ``[1, DB_INT_MAX]``，避免 OFFSET 超出数据库 bigint 范围。"""
    try:
        value = int(page or 1)
    except (TypeError, ValueError, OverflowError):
        return 1
    return min(max(1, value), DB_INT_MAX)


# --------------------------------------------------------------------- 科目

SUBJECT_PATH_SEP = " › "

_PATH_SEP_RE = re.compile(r"\s*(?:›|>|/|—|→|->|\s+-\s+)\s*")
_BUILDING_HASH_RE = re.compile(r"^([A-Za-z0-9]{1,4})#(.*)$")
_LEADING_ROOM_CODE_RE = re.compile(r"^([A-Za-z0-9]{2,10})(.*)$")
_DATE_SLASH_RE = re.compile(r"^\d{4}/\d{1,2}(?:/\d{1,2})?$")
_ROOM_CJK_RE = re.compile(r"^(\d{3,4})([\u4e00-\u9fff]{2,})$")
_UNIT_PREFIXES = frozenset("元块万千百十亿年月日号层楼栋座室期折套间个次天人笔张份项度")


class SearchClause(NamedTuple):
    """单个检索子句：``variants`` 之间为 OR，多个 ``SearchClause`` 之间为 AND。"""

    raw: str
    variants: tuple[str, ...]
    label: str


def normalize_subject_path(raw: Optional[str]) -> str:
    """把用户传入的路径分隔符（/ > › — -> 等）统一归一为 `` › ``。"""
    if not raw:
        return ""
    cleaned = str(raw).replace("\u3000", " ").strip()
    if not cleaned:
        return ""
    parts = [p.strip() for p in _PATH_SEP_RE.split(cleaned) if p.strip()]
    return SUBJECT_PATH_SEP.join(parts)


def alt_path_prefix(raw: Optional[str]) -> str:
    """路径前缀的**备用形态**：按空格分段。

    **为什么要有它。** 用户口语写「应付账款押金 云座2号」时，路径里真正的
    分隔符是「 › 」—— 只按显式分隔符切，空格就留在一段里，于是查不到任何
    东西（实测 0 条，而同一棵树用 keyword / code_prefix 一击即中）。

    **但不能无脑按空格切**：路径**某一段内部**也可能带空格（实测 28,463 条
    科目路径里有 44 条这种，例如「215-216 青潮鲜」是一个段）。所以这个备用
    形态只在**按显式分隔符切完一条都没命中**时才启用（见
    ``find_subjects`` 里的两遍查询）。
    """
    if not raw:
        return ""
    cleaned = str(raw).replace("\u3000", " ").strip()
    if not cleaned or _PATH_SEP_RE.search(cleaned):
        # 已经带了显式分隔符 → 主形态就是对的，不做备用形态。
        return ""
    parts = [p for p in cleaned.split() if p]
    if len(parts) < 2:
        return ""
    return SUBJECT_PATH_SEP.join(parts)


class SubjectCatalogEntry(NamedTuple):
    """科目目录的紧凑只读投影（进程内按 ``(book_id, year, data_version)`` 缓存）。"""

    id: int
    book_id: int
    year: int
    code: str
    name: str
    path: str
    parent_id: Optional[int]
    parent_code: Optional[str]
    level: int
    category: str
    direction: str
    is_leaf: bool
    active: bool
    code_cf: str
    path_cf: str
    name_cf: str


class SubjectCatalog(NamedTuple):
    """单本账单个年度的只读科目目录快照。"""

    entries: tuple[SubjectCatalogEntry, ...]
    by_id: dict[int, SubjectCatalogEntry]
    children_by_parent: dict[int, tuple[int, ...]]
    id_by_code: dict[str, int]


_EMPTY_CATALOG = SubjectCatalog(entries=(), by_id={}, children_by_parent={}, id_by_code={})


def _subject_catalog_cache():
    return cache_for(
        "mcp_subject_catalog",
        maxsize=max(64, int(settings.ledger_cache_maxsize) * 4),
        ttl_seconds=settings.ledger_cache_ttl_seconds,
    )


#: 会话内记忆里「这本账不存在」的标记（与「版本号是 0」区分开）。
_NO_BOOK = object()


def _book_data_versions(db: Session, book_ids: set[int]) -> dict[int, int]:
    """各账套的 ``data_version``（不存在的账套不出现）。**同一次请求内每本账只读一次。**

    一次工具调用里科目目录会被取好几回（``income_expense_trend`` 先取损益科目、
    再取科目分组，各读一遍版本号）。同一次请求内沿用第一次读到的版本号，前后
    几次取到的就是**同一版**科目树 —— 比每次重读更一致；跨请求照旧每次现读，
    科目增删改之后的下一次调用立即可见。
    """
    memo: dict[int, object] = (
        db.info.setdefault(SESSION_MEMO_KEY, {}).setdefault(("book_data_version",), {})
        if isinstance(db, Session) else {})
    missing = sorted(int(b) for b in book_ids if int(b) not in memo)
    if missing:
        found = {int(bid): int(dv or 0) for bid, dv in db.execute(
            select(Book.id, Book.data_version).where(Book.id.in_(missing))).all()}
        for bid in missing:
            memo[bid] = found.get(bid, _NO_BOOK)
    return {int(b): memo[int(b)] for b in book_ids if memo.get(int(b), _NO_BOOK) is not _NO_BOOK}


def get_subject_catalogs(
    db: Session, pairs: Iterable[tuple[int, int]]
) -> dict[tuple[int, int], SubjectCatalog]:
    """批量获取 ``(book_id, year)`` 对应的科目目录快照（按 ``book.data_version`` 强一致缓存）。

    **顺序硬约束**（与 ``app/ledger/cache.py`` 同一纪律）：先查 ``book.data_version``，
    再按版本号取缓存或回源查库，确保任何科目增删改后下一次查询立即可见最新科目树。
    """
    unique_pairs: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for bid, yr in pairs:
        key_pair = (int(bid), int(yr))
        if key_pair not in seen:
            seen.add(key_pair)
            unique_pairs.append(key_pair)
    if not unique_pairs:
        return {}

    dv_map = _book_data_versions(db, {bid for bid, _yr in unique_pairs})

    cache = _subject_catalog_cache()
    result: dict[tuple[int, int], SubjectCatalog] = {}
    missing: list[tuple[int, int]] = []
    for bid, yr in unique_pairs:
        dv = dv_map.get(bid)
        if dv is None:
            result[(bid, yr)] = _EMPTY_CATALOG
            continue
        hit = cache.get(("subj_cat", bid, yr, dv))
        if hit is not None:
            result[(bid, yr)] = hit
        else:
            missing.append((bid, yr))

    if missing:
        rows = db.execute(
            select(
                Subject.id,
                Subject.book_id,
                Subject.year,
                Subject.code,
                Subject.name,
                Subject.full_path,
                Subject.parent_id,
                Subject.level,
                Subject.category,
                Subject.direction,
                Subject.is_leaf,
                Subject.active,
            )
            .where(tuple_(Subject.book_id, Subject.year).in_(missing))
            .order_by(Subject.book_id.asc(), Subject.year.asc(), Subject.code.asc())
        ).all()

        grouped: dict[tuple[int, int], list[tuple]] = {pair: [] for pair in missing}
        for row in rows:
            grouped[(int(row[1]), int(row[2]))].append(row)

        for bid, yr in missing:
            grp = grouped.get((bid, yr)) or []
            if not grp:
                cat = _EMPTY_CATALOG
            else:
                code_by_id: dict[int, str] = {}
                parent_by_id: dict[int, Optional[int]] = {}
                name_by_id: dict[int, str] = {}
                raw_path_by_id: dict[int, str] = {}
                children_tmp: dict[int, list[int]] = {}
                for r in grp:
                    sid = int(r[0])
                    pid = int(r[6]) if r[6] is not None else None
                    code_by_id[sid] = str(r[3] or "")
                    parent_by_id[sid] = pid
                    name_by_id[sid] = str(r[4] or "")
                    raw_path_by_id[sid] = str(r[5] or "")
                    if pid is not None:
                        children_tmp.setdefault(pid, []).append(sid)

                memo_path: dict[int, str] = {}

                def _resolve_path(sid: int) -> str:
                    if sid in memo_path:
                        return memo_path[sid]
                    rp = raw_path_by_id.get(sid)
                    if rp:
                        memo_path[sid] = rp
                        return rp
                    chain: list[str] = []
                    visited: set[int] = set()
                    cur: Optional[int] = sid
                    while cur is not None and cur not in visited and len(chain) < 16:
                        visited.add(cur)
                        nm = name_by_id.get(cur, "")
                        if nm:
                            chain.append(nm)
                        cur = parent_by_id.get(cur)
                    p = SUBJECT_PATH_SEP.join(reversed(chain))
                    memo_path[sid] = p
                    return p

                entries_list: list[SubjectCatalogEntry] = []
                by_id: dict[int, SubjectCatalogEntry] = {}
                id_by_code: dict[str, int] = {}
                for r in grp:
                    sid = int(r[0])
                    pid = int(r[6]) if r[6] is not None else None
                    code = str(r[3] or "")
                    name = str(r[4] or "")
                    path = _resolve_path(sid) or name
                    entry = SubjectCatalogEntry(
                        id=sid,
                        book_id=bid,
                        year=yr,
                        code=code,
                        name=name,
                        path=path,
                        parent_id=pid,
                        parent_code=code_by_id.get(pid) if pid is not None else None,
                        level=int(r[7] or 1),
                        category=str(r[8] or ""),
                        direction=str(r[9] or ""),
                        is_leaf=bool(r[10]),
                        active=bool(r[11]),
                        code_cf=code.casefold(),
                        path_cf=path.casefold(),
                        name_cf=name.casefold(),
                    )
                    entries_list.append(entry)
                    by_id[sid] = entry
                    id_by_code[code] = sid

                cat = SubjectCatalog(
                    entries=tuple(entries_list),
                    by_id=by_id,
                    children_by_parent={k: tuple(v) for k, v in children_tmp.items()},
                    id_by_code=id_by_code,
                )

            dv = dv_map.get(bid)
            if dv is not None:
                cache.set(("subj_cat", bid, yr, dv), cat)
            result[(bid, yr)] = cat

    return result


def expand_catalog_subtree(catalog: SubjectCatalog, root_ids: Iterable[int]) -> list[int]:
    """在内存科目目录里展开给定节点及全部子孙科目 id（O(子树大小)，零 SQL）。"""
    out: set[int] = set()
    stack = [int(x) for x in root_ids]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.add(cur)
        for child_id in catalog.children_by_parent.get(cur, ()):
            if child_id not in out:
                stack.append(child_id)
    return sorted(out)


def path_prefix_matches(path_cf: str, prefix_cf: str) -> bool:
    """内存侧按路径段边界判断 ``path_cf`` 是否包含分支前缀 ``prefix_cf``。"""
    if not prefix_cf:
        return True
    sep = SUBJECT_PATH_SEP
    if path_cf == prefix_cf:
        return True
    if path_cf.startswith(prefix_cf + sep):
        return True
    if path_cf.endswith(sep + prefix_cf):
        return True
    return (sep + prefix_cf + sep) in path_cf


def path_prefix_sql_clause(column, clean_path_prefix: str):
    """SQL 侧按路径段边界匹配 ``clean_path_prefix``。"""
    return or_(
        column.ilike(clean_path_prefix),
        column.ilike(f"{clean_path_prefix}{SUBJECT_PATH_SEP}%"),
        column.ilike(f"%{SUBJECT_PATH_SEP}{clean_path_prefix}"),
        column.ilike(f"%{SUBJECT_PATH_SEP}{clean_path_prefix}{SUBJECT_PATH_SEP}%"),
    )


def build_subject_paths_from_loaded(subjects: Iterable[Subject]) -> dict[int, str]:
    """在内存里基于已加载的科目集合拼出 ``{subject_id: 完整路径}``（零额外 SQL）。

    优先直读持久化列 ``Subject.full_path``，仅对尚未落库/空值行回退父链拼接。
    """
    by_id: dict[int, Subject] = {int(s.id): s for s in subjects}
    memo: dict[int, str] = {}
    for sid, node in by_id.items():
        fp = getattr(node, "full_path", None)
        if fp:
            memo[sid] = str(fp)

    def _resolve(sid: int) -> str:
        if sid in memo:
            return memo[sid]
        chain: list[str] = []
        seen: set[int] = set()
        cur_id: Optional[int] = sid
        while cur_id is not None and cur_id not in seen:
            seen.add(cur_id)
            node = by_id.get(cur_id)
            if node is None:
                break
            fp = getattr(node, "full_path", None)
            if fp and not chain:
                memo[sid] = str(fp)
                return memo[sid]
            if node.name:
                chain.append(node.name)
            cur_id = int(node.parent_id) if node.parent_id is not None else None
        path = SUBJECT_PATH_SEP.join(reversed(chain))
        memo[sid] = path
        return path

    for sid in by_id:
        _resolve(sid)
    return memo


def build_subject_paths(db: Session, subjects: Iterable[Subject]) -> dict[int, str]:
    """批量取得科目完整路径：直读持久化列 ``full_path``（零 SQL），仅对空值行回退父链查库。"""
    seed_list = list(subjects)
    if not seed_list:
        return {}
    out: dict[int, str] = {}
    missing: list[Subject] = []
    for s in seed_list:
        sid = int(s.id)
        fp = getattr(s, "full_path", None)
        if fp:
            out[sid] = str(fp)
        else:
            missing.append(s)
    if not missing:
        return out

    nodes: dict[int, tuple[Optional[int], str]] = {
        int(s.id): (int(s.parent_id) if s.parent_id is not None else None, s.name or "")
        for s in missing
    }
    frontier = {pid for pid, _name in nodes.values() if pid is not None and pid not in nodes}
    while frontier:
        rows = db.execute(
            select(Subject.id, Subject.parent_id, Subject.name, Subject.full_path)
            .where(Subject.id.in_(frontier))
        ).all()
        next_frontier: set[int] = set()
        for sid, pid, name, fp in rows:
            sid_i = int(sid)
            if fp:
                out[sid_i] = str(fp)
                continue
            pid_i = int(pid) if pid is not None else None
            nodes[sid_i] = (pid_i, name or "")
            if pid_i is not None and pid_i not in nodes and pid_i not in out:
                next_frontier.add(pid_i)
        frontier = next_frontier

    def _resolve(sid: int) -> str:
        if sid in out:
            return out[sid]
        chain: list[str] = []
        seen: set[int] = set()
        cur: Optional[int] = sid
        prefix = ""
        while cur is not None and cur not in seen:
            seen.add(cur)
            if cur in out:
                prefix = out[cur]
                break
            entry = nodes.get(cur)
            if entry is None:
                break
            pid, name = entry
            if name:
                chain.append(name)
            cur = pid
        tail = SUBJECT_PATH_SEP.join(reversed(chain))
        path = f"{prefix}{SUBJECT_PATH_SEP}{tail}" if (prefix and tail) else (prefix or tail)
        out[sid] = path
        return path

    return {int(s.id): _resolve(int(s.id)) for s in seed_list}


def subject_path_cte(scope_clause=None, *, name: str = "subj_path"):
    """构造 PostgreSQL 递归 CTE，输出 ``(id, path)``，支持全路径过滤与排序。"""
    anchor = select(
        Subject.id.label("id"),
        cast(Subject.name, Text).label("path"),
        literal(1).label("depth"),
    ).where(Subject.parent_id.is_(None))
    if scope_clause is not None:
        anchor = anchor.where(scope_clause)
    base = anchor.cte(name=name, recursive=True)
    child = aliased(Subject)
    rec = select(
        child.id.label("id"),
        (base.c.path + literal(SUBJECT_PATH_SEP) + child.name).label("path"),
        (base.c.depth + 1).label("depth"),
    ).where(child.parent_id == base.c.id)
    return base.union_all(rec)


def _building_clause(tag: str) -> SearchClause:
    """把 ``2#`` / ``A#`` 展开为楼栋等价变体，绝不退化成单字符裸数字 ``2``。"""
    variants = (f"{tag}#", f"{tag}号", f"{tag}栋", f"{tag}座")
    return SearchClause(raw=f"{tag}#", variants=variants, label=f"{tag}#(含{tag}号/{tag}栋/{tag}座)")


def decompose_search_clauses(
    tokens: list[str], *, max_clauses: int = 10
) -> tuple[list[SearchClause], bool]:
    """把空格分词后的词元进一步识别混合标识（如 ``2#712``、``2#712黄晓楠``、``云座2号/712``）。

    返回 ``(clauses, was_decomposed)``：
    * 普通关键词保持 1:1 原样（零回归）；
    * ``2#712`` 拆成 ``[2#(含2号/2栋/2座), 712]``，既能命中「云座2号 › 7层 › 712」，
      又能命中摘要里字面写的「2#712」，且不产生单数字 ``2`` 的全表噪音；
    * ``2#712黄晓楠`` 拆成 ``[2#(含2号/2栋/2座), 712, 黄晓楠]``；
    * 刻意保护日期（``2026/03/01``）、凭证号（``记0019``）、尾号（``尾号3756``）、
      带单位数字（``3260元`` / ``2026年度``）不被误拆。
    """
    clauses: list[SearchClause] = []
    seen_keys: set[tuple[str, ...]] = set()
    decomposed = False

    def _add(clause: SearchClause) -> None:
        key = tuple(v.casefold() for v in clause.variants)
        if key in seen_keys or len(clauses) >= max_clauses:
            return
        seen_keys.add(key)
        clauses.append(clause)

    for tok in tokens:
        if not tok:
            continue
        # 1) 按常见复合分隔符 / › 、 切分（保护日期 YYYY/MM/DD）
        sub_parts = [tok]
        if not _DATE_SLASH_RE.match(tok) and any(sep in tok for sep in ("/", "›", "、")):
            split_parts = [p.strip() for p in re.split(r"[/›、]+", tok) if p.strip()]
            if len(split_parts) >= 2:
                sub_parts = split_parts
                decomposed = True

        for part in sub_parts:
            # 2) 楼栋#号组合：2# / 2#712 / 2#712黄晓楠 / A#301张三
            m_hash = _BUILDING_HASH_RE.match(part)
            if m_hash:
                b_tag, rest = m_hash.group(1), (m_hash.group(2) or "").strip("-_ ")
                _add(_building_clause(b_tag))
                decomposed = True
                if rest:
                    m_room = _LEADING_ROOM_CODE_RE.match(rest)
                    if m_room:
                        room, tail = m_room.group(1), (m_room.group(2) or "").strip("-_ ")
                        _add(SearchClause(raw=room, variants=(room,), label=room))
                        if tail:
                            _add(SearchClause(raw=tail, variants=(tail,), label=tail))
                    else:
                        _add(SearchClause(raw=rest, variants=(rest,), label=rest))
                continue

            # 3) 3~4 位铺位/房号紧贴中文姓名（如 712黄晓楠），排除 2026年度 / 3260元 等单位词
            m_rc = _ROOM_CJK_RE.match(part)
            if m_rc and m_rc.group(2)[0] not in _UNIT_PREFIXES:
                room, tail = m_rc.group(1), m_rc.group(2)
                _add(SearchClause(raw=room, variants=(room,), label=room))
                _add(SearchClause(raw=tail, variants=(tail,), label=tail))
                decomposed = True
                continue

            _add(SearchClause(raw=part, variants=(part,), label=part))

    return clauses, decomposed


def _ilike_literal(value: str) -> str:
    """ILIKE 的**字面**模式：``%`` / ``_`` / ``\\`` 都是普通字符，不是通配符。

    不转义时 ``query="%"`` 会退化成全表匹配，绕过「拒绝无条件扫全库」的闸门。
    """
    return (value.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_"))


def clause_ilike_expr(column, clause: SearchClause):
    """把单个 ``SearchClause`` 编译成 SQLAlchemy ``ILIKE`` 表达式。"""
    if len(clause.variants) == 1:
        return column.ilike(f"%{_ilike_literal(clause.variants[0])}%", escape="\\")
    return or_(*[column.ilike(f"%{_ilike_literal(v)}%", escape="\\")
                 for v in clause.variants])


def clause_matches_text(text: str, clause: SearchClause) -> bool:
    """内存侧判断文本是否命中 ``SearchClause``。"""
    low = (text or "").casefold()
    return any(v.casefold() in low for v in clause.variants)


def subject_dict(
    subject: Subject,
    *,
    parent_code: Optional[str] = None,
    path: Optional[str] = None,
) -> dict:
    """一个科目的出参形状。**字段名英文、描述中文**（与出参规范一致）。"""
    resolved_path = (
        path
        if path
        else (getattr(subject, "full_path", None) or getattr(subject, "path", None) or subject.name or "")
    )
    resolved_parent = (
        parent_code if parent_code is not None else getattr(subject, "parent_code", None)
    )
    return {
        "id": subject.id,
        # 同一个值的别名：别的工具（ledger_balance / monthly_detail / get_account_ledger_line）
        # 的行上叫 subject_id，取 id 的人会以为科目没有 id。
        "subject_id": subject.id,
        "code": subject.code,
        "name": subject.name,
        "path": resolved_path,
        "category": subject.category,
        "category_name": CATEGORY_CN.get(subject.category or "", subject.category),
        "direction": subject.direction,
        "level": subject.level,
        "is_leaf": bool(subject.is_leaf),
        "active": bool(subject.active),
        "year": subject.year,
        "parent_code": resolved_parent,
        "is_cash": is_cash_code(subject.code),
    }


#: 自动识别「像金额」的自由文本：允许可选正负号、可选千分位逗号、最多两位小数、
#: 可选末尾「元/块」。刻意排除前导零编号（如 037569）与超长数字串（如 16 位卡号/发票号）。
_LOOSE_AMOUNT_RE = re.compile(
    r"^[+-]?(?:0|[1-9]\d{0,10}|[1-9]\d{0,2}(?:,\d{3}){1,3})(?:\.\d{1,2})?(?:元|块)?$"
)


def split_keywords_with_overflow(
    keyword: Optional[str], *, max_tokens: int = 8
) -> tuple[list[str], list[str]]:
    """把自由关键词按空白拆成 ``(生效词元, 超出上限被忽略的词元)``。

    防止输入超过 ``max_tokens`` 个词元时静默丢词而不告知调用方。
    """
    if not keyword:
        return [], []
    cleaned = str(keyword).replace("\u3000", " ").strip()
    if not cleaned:
        return [], []
    tokens: list[str] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for part in cleaned.split():
        folded = part.casefold()
        if folded in seen:
            continue
        seen.add(folded)
        if len(tokens) < max_tokens:
            tokens.append(part)
        else:
            dropped.append(part)
    return tokens, dropped


def split_keywords(keyword: Optional[str], *, max_tokens: int = 8) -> list[str]:
    """把自由关键词按空白拆成多个 AND 词元（兼容全角空格，去重保序）。

    单个词返回 ``[词]``，与旧行为逐字一致；多词（如 ``"张三 租金"``）拆成
    ``["张三", "租金"]``，避免用户顺手敲空格导致 ``ILIKE '%张三 租金%'`` 查出 0 条。
    """
    tokens, _ = split_keywords_with_overflow(keyword, max_tokens=max_tokens)
    return tokens


def parse_loose_amount(value: Optional[str]) -> Optional[Decimal]:
    """判断一段自由文本是否像金额（如 ``"12800"`` / ``"12,800.50"`` / ``"3260元"``）。

    用于 ``global_search``：用户只丢一个数字时，自动同时按金额反查；
    刻意排除前导零串（``037569``）与 12 位以上整数（银行卡号/发票号），
    避免把编号误当金额。
    """
    if value is None:
        return None
    raw = str(value).replace("\u3000", " ").strip()
    if not raw or not _LOOSE_AMOUNT_RE.match(raw):
        return None
    stripped = raw.rstrip("元块").replace(",", "")
    try:
        dec = Decimal(stripped)
    except InvalidOperation:
        return None
    if dec == 0:
        return None
    return dec


def match_keyword(subject: Subject, keyword: str) -> bool:
    """科目名的模糊匹配（支持空格分隔的多词 AND 匹配）。

    匹配 **编码 + 名称**，大小写不敏感。真实账套的科目名可能是
    「房屋租赁费」「租金」「租赁费」；用户也可能输入 ``"管理 租金"``，
    多词拆成 AND，每个词命中编码或名称任一即可。
    """
    tokens = split_keywords(keyword)
    if not tokens:
        return True
    name_cf = (subject.name or "").casefold()
    code_cf = (subject.code or "").casefold()
    return all((t.casefold() in name_cf or t.casefold() in code_cf) for t in tokens)


def build_income_lookup(db: Session, book_id: int):
    """「这个科目是不是收入方」的判定函数。

    直接复用 ``accounting/organize.build_income_lookup``（按**顶层科目名**
    白名单 ``收入/收益/补偿`` 判定）—— 不自己写一份。
    """
    from app.accounting.organize import build_income_lookup as _build

    return _build(db, book_id)


# --------------------------------------------------------------------- 方向

def orient(signed: Decimal, *, credit_natural: bool) -> Decimal:
    """按科目自然方向取正数：收入类（自然方向贷）取正。

    **规则本身住在 ``app/ledger/engine.py::orient``** —— 报表求值器、
    MCP 与界面侧共用同一份。判错一次，收入和费用就**互换**了，
    而数字看着仍然合理，所以这一条不能各写一份。

    与 ``reports/evaluate.py`` 的 ``_orient`` **同一个规则**：
    ``subject.direction == "CREDIT"`` ⇒ ``-signed``。

    注意这与「借/贷展示」是两件事：展示方向由 ``ledger.engine.display_side``
    按**符号**判定（早期版本按科目自然方向判，导致「短期借款 −1000 显示成
    借 1000」）。本模块不复刻那个缺陷。
    """
    return _orient(signed, credit_natural=credit_natural)


# --------------------------------------------------------------------- 日期

def iso(value) -> Optional[str]:
    """日期 → ``YYYY-MM-DD``。"""
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return str(value)


def parse_date(value: Optional[str]) -> Optional[date]:
    """``YYYY-MM-DD``（或合法 ISO 日期时间）→ date。解析不了或含脏后缀就抛 400。"""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raw = str(value).strip()
    try:
        if len(raw) == 10:
            return date.fromisoformat(raw)
        if "T" in raw or " " in raw:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
        raise ValueError("unexpected trailing characters")
    except (TypeError, ValueError):
        raise McpPeriodError(f"日期 {value!r} 不是 YYYY-MM-DD 格式")


def parse_year(value) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        raise McpPeriodError(f"年度 {value!r} 不是整数")


# --------------------------------------------------------------------- 错误

class McpPeriodError(Exception):
    """期间/年度层面的输入问题。

    单独一个异常类型而不是直接用 ``McpBadRequest``：这样工具层可以
    把它**统一**映射成 400 + 可读文案，而不必在每个工具里各写一遍
    try/except。
    """

    def __init__(self, message: str, *, detail: Optional[dict] = None):
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def to_error(self):
        from app.mcp.errors import McpBadRequest

        return McpBadRequest(self.message, detail=self.detail or None)


def period_dict(period: Period, *, vouchers: int = 0) -> dict:
    """一个期间的出参形状。带 ``locked`` / ``closed_at`` —— agent 需要能说
    「该月已封账」。"""
    return {
        "id": period.id,
        "code": period.code,
        "year": period.year,
        "month": period.month,
        "ord": period.ord,
        "locked": bool(period.locked),
        "closed_at": iso(period.closed_at),
        "closed_by": period.closed_by,
        "vouchers": vouchers,
    }


__all__ = [
    "CASH_PREFIXES", "CATEGORY_CN", "McpPeriodError", "SUBJECT_PATH_SEP",
    "SearchClause", "SubjectCatalog", "SubjectCatalogEntry",
    "build_income_lookup", "build_subject_paths",
    "build_subject_paths_from_loaded", "cash_flow_kind_of", "check_range",
    "clamp_page", "clamp_page_size", "clause_ilike_expr", "clause_matches_text",
    "current_period", "decompose_search_clauses", "expand_catalog_subtree",
    "find_period_by_code", "get_subject_catalogs",
    "is_cash_code", "iso", "known_years", "latest_closed_period",
    "latest_voucher_period", "subject_counts_by_year",
    "match_keyword", "money_str", "money_value", "months_between",
    "normalize_subject_path", "orient", "parse_date", "parse_loose_amount",
    "parse_year", "path_prefix_matches", "path_prefix_sql_clause",
    "period_dict", "resolve_year", "split_keywords",
    "split_keywords_with_overflow", "subject_dict", "subject_path_cte",
]
