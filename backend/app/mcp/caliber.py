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

from sqlalchemy import Text, cast, literal, or_, select
from sqlalchemy.orm import Session, aliased

from app.accounting.organize import CASH_SUBJECT_PREFIXES, cash_flow_kind
from app.core.config import settings
from app.core.money import money_str as _money_str
from app.ledger.engine import orient as _orient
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
    from app.accounting.periods import current_accounting_year

    if year is not None:
        return int(year)
    return int(current_accounting_year(db, book))


def known_years(db: Session, book_id: int) -> list[int]:
    """这个账套**有科目表**的年度（倒序）。

    「有年度」的口径是**有科目表行**，不是有期间行 —— 期间是账套启用后
    自动铺的，而科目表可能还没有（初始化没做完）。agent 问「有哪些年」时
    拿到的是「哪些年的账能查」。
    """
    rows = db.scalars(
        select(Subject.year).where(Subject.book_id == book_id).distinct()
    ).all()
    return sorted({int(y) for y in rows}, reverse=True)


# --------------------------------------------------------------------- 期间

def all_periods(db: Session, book_id: int) -> list[Period]:
    return list(
        db.scalars(
            select(Period).where(Period.book_id == book_id).order_by(Period.ord)
        ).all()
    )


def find_period_by_code(db: Session, book_id: int, code: str) -> Period:
    """按 ``YYYY-MM`` 取期间。

    取不到时**说清楚原因**：「这个账套从 X 月起启用」比「期间不存在」
    有用得多 —— agent 问 2026-01 而账套 2026-03 才启用，它需要知道是
    「没这个期间」还是「问错了年份」。

    **按 year/month 查，不按 ``code`` 查。**
    ``Period.code`` 是模型上的一个 **Python property**（``f"{year}-{month:02d}"``），
    **不是数据库列** —— 拿它拼 where 子句不会报错，只会永远查不到
    （class 级取到的是 property 对象，与字符串比较恒为假）。
    """
    code = (code or "").strip()
    year, month = _split_period_code(code)
    norm = f"{year:04d}-{month:02d}"
    period = db.scalar(
        select(Period).where(
            Period.book_id == book_id,
            Period.year == year,
            Period.month == month,
        )
    )
    if period is not None:
        return period
    first = db.scalar(
        select(Period).where(Period.book_id == book_id)
        .order_by(Period.ord.asc()).limit(1)
    )
    if first is None:
        raise McpPeriodError(
            f"账套还没有任何会计期间，无法定位 {norm}")
    last = db.scalar(
        select(Period).where(Period.book_id == book_id)
        .order_by(Period.ord.desc()).limit(1)
    ) or first
    if norm < first.code:
        raise McpPeriodError(
            f"该账套从 {first.code} 起才有会计期间，{norm} 在启用之前")
    if norm > last.code:
        raise McpPeriodError(
            f"该账套的最后一个会计期间是 {last.code}，{norm} 还没有到")
    raise McpPeriodError(f"期间 {norm} 不在该账套的会计期间范围内")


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
    period = db.scalar(
        select(Period)
        .join(Voucher, Period.id == Voucher.period_id)
        .where(Voucher.book_id == book_id)
        .order_by(Period.ord.desc())
        .limit(1)
    )
    if period is not None:
        return period
    return db.scalar(
        select(Period).where(Period.book_id == book_id)
        .order_by(Period.ord.desc()).limit(1)
    )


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
            f"{param} 只支持 {'、'.join(allowed)}；收到的是 {value!r}。")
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
    except (TypeError, ValueError):
        return min(50, limit)
    return max(1, min(value, limit))


def clamp_page(page: Optional[int]) -> int:
    try:
        value = int(page or 1)
    except (TypeError, ValueError):
        return 1
    return max(1, value)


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


def build_subject_paths_from_loaded(subjects: Iterable[Subject]) -> dict[int, str]:
    """在内存里基于已加载的科目集合拼出 ``{subject_id: 完整路径}``（零额外 SQL）。"""
    by_id: dict[int, Subject] = {int(s.id): s for s in subjects}
    memo: dict[int, str] = {}

    def _resolve(sid: int) -> str:
        if sid in memo:
            return memo[sid]
        chain: list[str] = []
        seen: set[int] = set()
        cur_id: Optional[int] = sid
        while cur_id is not None and cur_id not in seen and len(chain) < 16:
            seen.add(cur_id)
            node = by_id.get(cur_id)
            if node is None:
                break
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
    """批量向上回溯 ``parent_id`` 拼出完整科目路径（按主键 IN 分层查，不拉全表）。"""
    seed_list = list(subjects)
    if not seed_list:
        return {}
    nodes: dict[int, tuple[Optional[int], str]] = {
        int(s.id): (int(s.parent_id) if s.parent_id is not None else None, s.name or "")
        for s in seed_list
    }
    frontier = {pid for pid, _name in nodes.values() if pid is not None and pid not in nodes}
    depth = 0
    while frontier and depth < 16:
        depth += 1
        rows = db.execute(
            select(Subject.id, Subject.parent_id, Subject.name).where(Subject.id.in_(frontier))
        ).all()
        next_frontier: set[int] = set()
        for sid, pid, name in rows:
            sid_i = int(sid)
            pid_i = int(pid) if pid is not None else None
            nodes[sid_i] = (pid_i, name or "")
            if pid_i is not None and pid_i not in nodes:
                next_frontier.add(pid_i)
        frontier = next_frontier

    memo: dict[int, str] = {}

    def _resolve(sid: int) -> str:
        if sid in memo:
            return memo[sid]
        chain: list[str] = []
        seen: set[int] = set()
        cur: Optional[int] = sid
        while cur is not None and cur not in seen and len(chain) < 16:
            seen.add(cur)
            entry = nodes.get(cur)
            if entry is None:
                break
            pid, name = entry
            if name:
                chain.append(name)
            cur = pid
        path = SUBJECT_PATH_SEP.join(reversed(chain))
        memo[sid] = path
        return path

    return {int(s.id): _resolve(int(s.id)) for s in seed_list}


def subject_path_cte(scope_clause=None, *, name: str = "subj_path"):
    """构造 PostgreSQL 递归 CTE，输出 ``(id, path)``，支持全路径过滤与排序。"""
    anchor = select(
        Subject.id.label("id"),
        cast(Subject.name, Text).label("path"),
    ).where(Subject.parent_id.is_(None))
    if scope_clause is not None:
        anchor = anchor.where(scope_clause)
    base = anchor.cte(name=name, recursive=True)
    child = aliased(Subject)
    rec = select(
        child.id.label("id"),
        (base.c.path + literal(SUBJECT_PATH_SEP) + child.name).label("path"),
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


def clause_ilike_expr(column, clause: SearchClause):
    """把单个 ``SearchClause`` 编译成 SQLAlchemy ``ILIKE`` 表达式。"""
    if len(clause.variants) == 1:
        return column.ilike(f"%{clause.variants[0]}%")
    return or_(*[column.ilike(f"%{v}%") for v in clause.variants])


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
    return {
        "id": subject.id,
        "code": subject.code,
        "name": subject.name,
        "path": path if path else (subject.name or ""),
        "category": subject.category,
        "category_name": CATEGORY_CN.get(subject.category or "", subject.category),
        "direction": subject.direction,
        "level": subject.level,
        "is_leaf": bool(subject.is_leaf),
        "active": bool(subject.active),
        "year": subject.year,
        "parent_code": parent_code,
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
    except (TypeError, ValueError):
        raise McpPeriodError(f"年度 {value!r} 不是整数")


# --------------------------------------------------------------------- 错误

class McpPeriodError(Exception):
    """期间/年度层面的输入问题。

    单独一个异常类型而不是直接用 ``McpBadRequest``：这样工具层可以
    把它**统一**映射成 400 + 可读文案，而不必在每个工具里各写一遍
    try/except。
    """

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message

    def to_error(self):
        from app.mcp.errors import McpBadRequest

        return McpBadRequest(self.message)


def period_dict(period: Period, *, vouchers: int = 0, posted: int = 0) -> dict:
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
        "posted": posted,
        "unposted": max(0, vouchers - posted),
    }


__all__ = [
    "CASH_PREFIXES", "CATEGORY_CN", "McpPeriodError", "SUBJECT_PATH_SEP",
    "SearchClause", "build_income_lookup", "build_subject_paths",
    "build_subject_paths_from_loaded", "cash_flow_kind_of", "check_range",
    "clamp_page", "clamp_page_size", "clause_ilike_expr", "clause_matches_text",
    "current_period", "decompose_search_clauses", "find_period_by_code",
    "is_cash_code", "iso", "known_years", "latest_closed_period",
    "match_keyword", "money_str", "money_value", "months_between",
    "normalize_subject_path", "orient", "parse_date", "parse_loose_amount",
    "parse_year", "period_dict", "resolve_year", "split_keywords",
    "split_keywords_with_overflow", "subject_dict", "subject_path_cte",
]
