"""账簿聚合引擎。

全系统只有这一套数字计算逻辑，总账 / 明细账 / 科目余额表 / 利润表 /
资产负债表全部由它派生。

三个原语：
    期初期初期初期初(科目, 期间)
    借方累计(科目, 期间)     该期间**本年 1 月** .. 期间的已记账借方合计
    贷方累计(科目, 期间)

派生：
    期末 = 期初 + 借方累计 - 贷方累计
    当期借方 = 借方累计(P) - 借方累计(P-1)

期初的来源有两条：
    - 该期间有期初快照（账套初始化录入 / 年度结转承接）→ 直接取快照
    - 否则 → 由上一期期末实时推导
这样未结账期间不需要物化任何数据，反结账只要删掉快照即可自动恢复可写。

（**结账不写快照**：``period_opening`` 只在账套初始化录入期初与年度结转
承接上一年期末余额这两处落数据。结账只锁期间、记账凭证，不动期初 ——
所以「结账会冻结期初」这种说法是不成立的，别按它写代码。）

「账套首期之前」也是一个**必须显式成立**的语义（2026-10-13 审计 P0-03）：
账套启用月是第一个会计期间，启用月**之前没有期间**，但启用月的期初是一个
真实存在的数（账套启用时录入的那张期初快照）。区间查询要的是
「起始期的期初 = 起始期上一期的期末」，起始期就是首期时这个「上一期」
不存在 —— 以前总账在这种情况下退回用**结束期的期初**，区间发生额被计入两次。
现在 ``compute()`` 对 ``up_to_ord < 账套首期`` 返回「账套首期之前」那一张零发生额的
Figures，closing 即账套首期的期初，区间查询不再需要分叉。

------------------------- 口径契约（账簿 vs 报表）-------------------------
同一个引擎有两个**刻意不同**的口径，构造入口固定用下面两个工厂方法，
别再到处手写关键字参数（手写迟早会出现「三个地方三种口径」）：

    LedgerEngine.for_ledger(db, book_id, include_unposted)
        账簿口径：总账 / 明细账 / 科目余额表 / 试算平衡 / 打印导出。
        **含结转凭证**（source=CARRY_FORWARD），因为账上确实有这几张凭证。

    LedgerEngine.for_report(db, book_id, include_unposted)
        报表口径：利润表等损益类取数，**排除结转凭证**，
        否则月度结转之后损益类科目本期净额恒为 0（ARCHITECTURE §结转损益）。

两者对损益类科目的差额**恰好是结转凭证的金额**，这不是 bug 而是口径不同：
做过结转的当期，利润表「本期金额」与总账「本期贷方/借方」必然差一个结转全额。
任何一端要展示这个差额，都必须由报表/前端负责标注（引擎只保证两个口径可区分）。

------------------------- 记忆化边界 -------------------------
本引擎实例是**单次请求内**的只读计算器（审计 P2-03 / P2-15）：期初汇总、
发生额聚合、上卷树都在实例内记忆化，因此总账一页只跑一次全量聚合，
报表求值也不再「每个科目一次全账聚合」。
失效边界很硬也很简单：**实例只读**。任何写入（建/删凭证、记账、结账、
年度结转、改科目树）之后必须换一个实例，否则拿到的是写入前的数。
写路径现有用法都符合这一点（``accounting/periods.py`` 在写之前就把要用的
数字全部取出来，写完另起一个引擎），不要为了「省一个对象」把实例跨写复用。

------------------------- 跨请求缓存（2026-10 改）-------------------------
**以前这里是「刻意不做跨请求缓存：正确性优先」。现在做了，但用版本号换回
了正确性** —— 那句结论没有被推翻，只是被实现得比「不做」更好。

压测（``压测基线报告_2026-10-15.md``）量出来多人同时看同一账套时，
每次请求都把同一份聚合重算一遍，77.7ms 就在这里。判据是数据库里的
版本号：科目/期间的写顶 ``book.data_version``，期初的写顶
``book.openings_version``，凭证/分录的写只顶**它自己那一期**的
``period_data_version.data_version``（迁移 0015 + 0051，PostgreSQL 语句级触发器做的）。
引擎构造时**第一批 SQL** 就是读它们。

为什么按期间拆（2026-11）：整本一个版本号时，改一张 2026-01 的凭证会让
60 个期间的聚合一起白算，而那些期间的发生额一行都没变。拆开之后一次写
只废掉它自己那一期。

保证的是：写提交之后，**任何在此之后开始的请求**一定读到新数；
多 worker 之间天然一致（版本号在库里，缓存只是各自一份副本）。

**为什么不用 TTL**：TTL 会让「用户刚记完账、刷新总账看到旧数」成为可能，
而 README 的核心承诺就是不存在「某个报表和总账对不上」。完整论证见
``app/ledger/cache.py`` 的模块 docstring。

**「先读版本号」是硬顺序**，不要为了省一次主键查询把它换到后面 ——
反序会把旧数据缓存进新版本的键，那是最难查的一类 bug。

**记忆化留了什么、没留什么（2026-10-14 审计：峰值内存 O(科目数 × 期间数)）。**
``_figures`` 每个科目只留**推算到的最后一期**，中间各期算完即弃 —— 期间游标
（期初 / 本年累计）只活在 ``compute()`` 那个循环的局部变量里。对外行为一个字
没变：``compute()`` 本来就只返回 ``top`` 那一期（``before_book`` 那一期除外），
``figures(sid, ord)`` 传中间某期时会重推一次到那一期。**重推不发 SQL** ——
期初快照、发生额聚合、科目树都已经在实例内了，走的是纯算术。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Sequence

from sqlalchemy import Select, and_, any_, func, literal, not_, select, tuple_
from sqlalchemy.orm import Session

from app.accounting.organize import carry_forward_clause
from app.core.voucher_no import seq_expr
from app.ledger.cache import cache_for
from app.models import (Book, Entry, Period, PeriodDataVersion, PeriodOpening,
                        Subject, Voucher)
from app.models.book import book_first_ord

ZERO = Decimal("0")


def _period_copy(p: Period) -> Period:
    """复制一行期间：**脱离会话**的副本。

    跨请求缓存里存的是副本，不是会话里那一份 —— 会话里那一份会被调用方
    改（结账要写 ``locked``），也会在只读会话回滚时被**过期**（属性一读
    就 ``DetachedInstanceError``）。副本两样都不沾：改它不落库，回滚也
    不会让它失效。

    期间行没有懒加载关系被用到（``Period.book`` 全项目无人访问），所以
    只带列属性就够。
    """
    return Period(id=p.id, book_id=p.book_id, year=p.year, month=p.month,
                  ord=p.ord, locked=p.locked, version=p.version,
                  closed_at=p.closed_at, closed_by=p.closed_by,
                  created_at=p.created_at, updated_at=p.updated_at)


def shared(kind: str, key: Any):
    """取某个跨请求缓存。

    「某种东西缓存多大、留多久」在 config.py 里，不是每个调用点各写一遍 ——
    写在调用点的话，改一次要翻半个目录。

    **不同种类的缓存用不同的上界**（2026-10-24 性能审计）：``moves`` 的一条
    是一**期**的发生额聚合（2026-11 按期分键之后，原来一条是整本账），其余三种
    （periods / ancestors / openings）一条只有几十 KB。共用一个上界的话，
    moves 会挤掉另外三种 —— 而在 1.6 GB 的生产机上它自己也不能无界。
    详见 config.py 里 ``ledger_cache_moves_maxsize`` 的注释。
    """
    from app.core.config import settings

    maxsize = (settings.ledger_cache_moves_maxsize if kind == "moves"
               else settings.ledger_cache_maxsize)
    return cache_for(
        kind,
        maxsize=maxsize,
        ttl_seconds=settings.ledger_cache_ttl_seconds,
    )


@dataclass
class Figures:
    """单个科目在单个期间上的全部派生量。signed 表示借正贷负。"""

    subject_id: int
    ord: int
    opening: Decimal = ZERO      # signed
    dr_cum: Decimal = ZERO       # **本年**累计借方发生额（每年 1 月归零）
    cr_cum: Decimal = ZERO       # **本年**累计贷方发生额（每年 1 月归零）
    period_dr: Decimal = ZERO    # 当期借方发生额
    period_cr: Decimal = ZERO    # 当期贷方发生额

    @property
    def closing(self) -> Decimal:
        """期末余额 = 该期期初 + 该期发生额。

        注意 dr_cum / cr_cum 是「本年累计」，而 opening 已经是该期的期初，
        两者相加会把年内发生额重复计入。期末只能用本期发生额。
        """
        return self.opening + self.period_dr - self.period_cr

    @property
    def signed(self) -> Decimal:
        return self.closing


@dataclass(frozen=True)
class MergedFigures:
    """同一个**编码**在多个年度的科目表上合并出来的派生量。

    科目表每个年度各有一份（迁移 0032），所以「一个科目」在这套模型里
    不是一行、而是一个**编码在各年度的若干行**。跨年区间要把它们合成
    一行来报，合成后的口径写在这里（见 :meth:`LedgerEngine.merge_by_code`）。
    """

    #: 代表科目：**区间最后一年**的那一行（报告的「当前年」视角）
    subject: Subject
    #: 期初（signed，借正贷负）
    opening: Decimal
    #: 区间（或当期）借方发生额
    period_dr: Decimal
    #: 区间（或当期）贷方发生额
    period_cr: Decimal
    #: 本年累计借方（**区间最后一年**那一行的口径）
    ytd_dr: Decimal
    #: 本年累计贷方（**区间最后一年**那一行的口径）
    ytd_cr: Decimal
    #: 期末（signed）
    closing: Decimal


@dataclass
class LedgerEngine:
    db: Session
    book_id: int
    include_unposted: bool = False
    # 结转损益是内部结转：排除后统计的是「真实的经营损益」，
    # 利润表必须用它，否则月度结转之后损益类科目本期净额恒为 0。
    exclude_carry_forward: bool = False
    # 排除某一张凭证。凭证录入页要看「除这张以外」的余额：那张凭证自己正在被编辑，
    # 边填边自动保存，它要是算进去，余额会跟着手上这张一起动 —— 看的是自己写进去的数。
    exclude_voucher_id: int | None = None
    versions_from: "LedgerEngine | None" = field(default=None, repr=False)
    _figures: dict[tuple[int, int], Figures] = field(default_factory=dict)
    # 上面这个字典**每个科目只留推到的最后一期**（外加「账套首期之前」那一张，
    # 见 compute() 的 before_book 分支），不是每期一张 —— 内存是 O(科目数)
    # 而不是 O(科目数 × 期间数)。失效边界与读法见模块 docstring。
    # ---- 单次请求内的记忆化（2026-10-13 审计 P2-03 / P2-15）----
    # 全部是实例级缓存，失效边界见模块 docstring：实例只读，写后换实例。
    _book_cache: Book | None = None
    _period_map_cache: dict[int, Period] | None = None
    _ancestor_cache: dict[int, list[int]] | None = None
    _subject_years_cache: dict[int, int] | None = None
    _children_cache: dict[int, list[int]] | None = None
    _inst_full_slices: dict[int, dict[tuple[int, int], tuple[Decimal, Decimal]]] = field(default_factory=dict)
    _inst_scoped_slices: dict[Any, dict[int, dict[tuple[int, int], tuple[Decimal, Decimal]]]] = field(default_factory=dict)
    _moves_views: dict[tuple[Any, int | None, int], dict[tuple[int, int], tuple[Decimal, Decimal]]] = field(default_factory=dict)
    _moves_by_sid_cache: dict[int, dict[int, list[tuple[int, Decimal, Decimal]]]] = field(default_factory=dict)
    _openings_cache: dict[tuple[int, int], Decimal] | None = None
    _openings_by_sid_cache: dict[int, list[tuple[int, Decimal]]] | None = None
    # 每个科目已经算到哪一期：重复请求同一科目不再重推一遍
    _computed_through: dict[int, int] = field(default_factory=dict)

    # ---- 跨请求缓存（2026-10 性能收尾 P0）----
    # 下面是实例级字典的**对面**：那些只活一次请求，这两个跨请求活到被 LRU 挤掉。
    # 键里必须带 data_version —— 正确性全靠它，理由与「为什么不用 TTL」见
    # app/ledger/cache.py 的模块 docstring。
    _shared_periods: dict[Any, Any] | None = None
    _shared_ancestors: dict[Any, dict[int, list[int]]] | None = None
    _shared_openings: dict[Any, dict[tuple[int, int], Decimal]] | None = None
    _shared_moves: dict[Any, dict[tuple[int, int], tuple[Decimal, Decimal]]] | None = None
    # 本实例读到的三个版本号。**在 __post_init__ 里读，且必须是第一批 SQL** ——
    # 顺序是硬约束，反序会把旧数据缓存进新版本的键（见 cache.py 的说明）。
    _data_version: int | None = field(default=None, init=False, repr=False)
    _openings_version: int | None = field(default=None, init=False, repr=False)
    _period_versions: dict[int, int] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        src = self.versions_from
        if src is not None and src.book_id == self.book_id:
            self._data_version = src._data_version
            self._openings_version = src._openings_version
            self._period_versions = src._period_versions
            if self._book_cache is None:
                self._book_cache = src._book_cache
            if self._period_map_cache is None:
                self._period_map_cache = src._period_map_cache
            if self._ancestor_cache is None:
                self._ancestor_cache = src._ancestor_cache
            if self._subject_years_cache is None:
                self._subject_years_cache = src._subject_years_cache
            if self._children_cache is None:
                self._children_cache = src._children_cache
            if self._openings_cache is None:
                self._openings_cache = src._openings_cache
            if self._openings_by_sid_cache is None:
                self._openings_by_sid_cache = src._openings_by_sid_cache
            return

        # 单条 SQL 一次读出 book 双版本 + 全部按期版本号（严格先读版本号再读业务数据）。
        rows = self.db.execute(
            select(
                Book.data_version,
                Book.openings_version,
                Period.ord,
                PeriodDataVersion.data_version,
            )
            .outerjoin(Period, Period.book_id == Book.id)
            .outerjoin(PeriodDataVersion, PeriodDataVersion.period_id == Period.id)
            .where(Book.id == self.book_id)
        ).all()
        if rows:
            self._data_version = int(rows[0][0] or 0)
            self._openings_version = int(rows[0][1] or 0)
            self._period_versions = {
                int(o): int(v or 0) for _dv, _ov, o, v in rows if o is not None
            }
        else:
            self._data_version = 0
            self._openings_version = 0
            self._period_versions = {}

    def _versions_of(self, ords: list[int] | None) -> dict[int, int]:
        """读若干期（``None`` = 全部）的版本号。**一条语句、一个快照。**

        取数前后各读一次、要求两次完全相同，是 :meth:`_query_movements`
        判断「这段时间里有没有写落地」的办法 —— 版本号只增不减，
        两次相同就说明中间没有任何写提交过，那条 SQL 看到的必然是同一个
        状态（回滚的写不留痕迹，所以不会把「写到一半又退了」误判成没写）。
        """
        stmt = (
            select(Period.ord, PeriodDataVersion.data_version)
            .outerjoin(PeriodDataVersion,
                       PeriodDataVersion.period_id == Period.id)
            .where(Period.book_id == self.book_id)
        )
        if ords is not None:
            stmt = stmt.where(Period.ord.in_(ords))
        return {int(o): int(v or 0) for o, v in self.db.execute(stmt).all()}

    # 口径相关的键片段。两个口径必须分开 —— 它们的差额恰好是结转凭证金额，
    # 混在一起会让利润表在月度结转之后显示「本期净额恒为 0」。
    @property
    def _caliber(self) -> str:
        return "REPORT" if self.exclude_carry_forward else "LEDGER"

    @property
    def _key_salt(self) -> tuple:
        """凡是会改变结果的过滤条件，都必须进这个盐里。

        漏一个的后果不是「慢」，是**算错**：比如漏了 include_unposted，
        未记账凭证的余额就不会出现在账簿上，而缓存照样命中。

        这里的 ``_data_version`` 是**账套级**的（科目树、期间表的写才顶它），
        **不包括**凭证/分录的写 —— 那些只在 :meth:`_moves_key` 里按期间进键。
        """
        return (self.book_id, self._data_version, self._caliber,
                self.include_unposted, self.exclude_voucher_id)

    def _moves_key(self, scope: Any, ord_: int, version: int | None = None) -> tuple:
        """**一期一条**的发生额缓存键。

        期间版本号在这里、而不是 :attr:`_key_salt` 里：写一张 2026-01 的凭证
        只该废掉 2026-01 那一条。口径维度必须一起带 —— 报表口径排除了结转
        凭证，两个口径混用会让利润表在结转后显示「本期净额恒为 0」。

        **但账套级版本（`_data_version`）也必须在键里。** 存进去的是
        **已经上卷到祖先链**的金额；科目树一改（把一棵子树改挂到新父级），
        每一期的父子分配都变了，而那只顶 `book.data_version`、不顶期间版本。
        少了它，旧父级会继续含着那笔钱、新父级为 0，直到 TTL —— 全程不报错。
        `_data_version` 只随科目/期间的写变，凭证写不会顶它，所以带上它
        不会让按期分键白做。
        """
        return ("moves", self.book_id, self._data_version, self._caliber,
                self.include_unposted, self.exclude_voucher_id, scope, ord_,
                self._period_versions.get(ord_, 0) if version is None else version)

    # ---------------- 构造入口（口径契约） ----------------

    @classmethod
    def for_ledger(cls, db: Session, book_id: int, include_unposted: bool = False,
                   *, exclude_voucher_id: int | None = None,
                   versions_from: "LedgerEngine | None" = None) -> "LedgerEngine":
        """账簿口径：总账 / 明细账 / 科目余额表 / 打印。**含结转凭证**。"""
        return cls(db, book_id, include_unposted, exclude_voucher_id=exclude_voucher_id,
                   versions_from=versions_from)

    @classmethod
    def for_report(cls, db: Session, book_id: int,
                   include_unposted: bool = False,
                   *, versions_from: "LedgerEngine | None" = None) -> "LedgerEngine":
        """报表口径：损益取数**排除结转凭证**（ARCHITECTURE §结转损益）。

        与 ``for_ledger`` 的差额恰好是结转凭证金额 —— 报表页要标注这个差额，
        不能靠「两边数字不一样」让用户自己猜。
        """
        return cls(db, book_id, include_unposted, exclude_carry_forward=True,
                   versions_from=versions_from)

    # ---------------- 基础查询 ----------------

    def _status_filter(self) -> Select:
        stmt = select()
        if not self.include_unposted:
            stmt = stmt.where(Voucher.status == "POSTED")
        return stmt

    def periods(self) -> list[Period]:
        pmap = self._period_map()
        return [pmap[o] for o in sorted(pmap)]

    def _period_map(self) -> dict[int, Period]:
        if self._period_map_cache is None:
            key = ("periods", self.book_id, self._data_version)

            def produce() -> dict[int, Period]:
                rows = self.db.scalars(
                    select(Period).where(Period.book_id == self.book_id)
                    .order_by(Period.ord)
                ).all()
                # **进缓存的是副本，不是会话里那一份。**
                #
                # 这份缓存要活过请求，而只读会话（MCP）结束时会**回滚** ——
                # 回滚把会话里的实例**过期**，属性一读就
                # ``DetachedInstanceError``：同一个账套第二次查区间余额
                # 直接 500。会话里那一份还得留给调用方改（结账要写
                # ``locked``），所以复制一份：副本与会话无关，回滚不会让它
                # 失效，调用方改动也不会把缓存里的值带偏。
                return {p.ord: _period_copy(p) for p in rows}

            self._period_map_cache = shared("periods", key).get_or_set(key, produce)
        return self._period_map_cache

    def _year_of(self, ord_: int) -> int | None:
        """某个连续期间序号属于哪个会计年度。

        科目表现在每个年度各有一份，所以「全科目集」必须先定下**是哪一年**。
        ord 是跨年度连续的，年度只能查表拿 —— 算术反推要拿 ``start_month``
        修正（启用月不是 1 月时），写错一处余额就整体漂移。
        """
        period = self._period_map().get(ord_)
        return period.year if period is not None else None

    def _book(self) -> Book:
        if self._book_cache is None:
            self._book_cache = self.db.get(Book, self.book_id)
        return self._book_cache

    # ---------------- 原语 ----------------

    def _ancestor_and_years(self) -> tuple[dict[int, list[int]], dict[int, int]]:
        if self._ancestor_cache is not None and self._subject_years_cache is not None:
            return self._ancestor_cache, self._subject_years_cache

        key = ("ancestors_years", self.book_id, self._data_version)

        def produce() -> tuple[dict[int, list[int]], dict[int, int]]:
            rows = list(
                self.db.execute(
                    select(Subject.id, Subject.parent_id, Subject.year)
                    .where(Subject.book_id == self.book_id)
                ).all()
            )
            parent = {sid: pid for sid, pid, _yr in rows}
            years = {int(sid): int(yr) for sid, _pid, yr in rows}
            cache: dict[int, list[int]] = {}

            def chain(sid: int) -> list[int]:
                if sid in cache:
                    return cache[sid]
                out, cur = [sid], parent.get(sid)
                while cur and cur not in out:
                    out.append(cur)
                    cur = parent.get(cur)
                cache[sid] = out
                return out

            return {sid: chain(sid) for sid in parent}, years

        ancestors, years = shared("ancestors", key).get_or_set(key, produce)
        self._ancestor_cache = ancestors
        self._subject_years_cache = years
        return ancestors, years

    def _ancestor_map(self) -> dict[int, list[int]]:
        """科目 -> [自己, 上级, 上上级...]，用于把发生额上卷到各级父科目。"""
        return self._ancestor_and_years()[0]

    def _subject_years(self) -> dict[int, int]:
        return self._ancestor_and_years()[1]

    def _min_ord_for_subjects(self, subject_ids: Sequence[int]) -> int | None:
        """这批科目所属最早年度的首期 ord。数据库触发器保证更早期间零发生额/零期初。"""
        if not subject_ids:
            return None
        pmap = self._period_map()
        if not pmap:
            return None
        syears = self._subject_years()
        min_year: int | None = None
        for sid in subject_ids:
            y = syears.get(sid)
            if y is None:
                return None
            if min_year is None or y < min_year:
                min_year = y
        if min_year is None:
            return None
        return min((o for o, p in pmap.items() if p.year == min_year), default=None)

    def _cum_movements(self, up_to_ord: int,
                       subject_ids: list[int] | None = None, *,
                       widen_on_miss: bool = False,
                       from_ord: int | None = None,
                       exact_ancestors: bool = True,
                       ) -> dict[tuple[int, int], tuple[Decimal, Decimal]]:
        """(subject_id, period_ord) -> (当期借方, 当期贷方)。

        结果已经上卷到所有父科目：凭证只挂在明细级科目上，
        但账簿/报表需要每一级父科目的发生额，所以在这里一次算完。

        使用按期切片缓存（``_inst_full_slices`` / ``_inst_scoped_slices``），
        保证任意 ``[from_ord, up_to_ord]`` 子窗口查询既可按期复用，
        又不会在「先查近一年、再查更早一年」时误判覆盖范围。
        """
        scope: Any = None
        eff_ids: list[int] | None = None
        if subject_ids:
            if len(subject_ids) < 100:
                expanded = self._expand_scope(subject_ids)
                if len(expanded) < 100:
                    scope = tuple(expanded)
                    eff_ids = expanded

        view_key = (scope if exact_ancestors else (None if scope is None else ("raw", scope)),
                    from_ord, up_to_ord, exact_ancestors)
        cached_view = self._moves_views.get(view_key)
        if cached_view is not None:
            return cached_view

        if not exact_ancestors:
            # 调用方只读取已完整展开子树的 subject_ids，全账套字典已包含精确值，
            # 无需调用 _narrow_from_full 重算上卷。
            full_view = self._moves_views.get((None, from_ord, up_to_ord, True))
            if full_view is not None:
                return full_view
            # 若全账套按期切片已涵盖全部目标期，直接合并复用
            pmap = self._period_map()
            wanted = [o for o in pmap if o <= up_to_ord and (from_ord is None or o >= from_ord)]
            if wanted and all(o in self._inst_full_slices for o in wanted):
                merged_full: dict[tuple[int, int], tuple[Decimal, Decimal]] = {}
                for o in sorted(wanted):
                    merged_full.update(self._inst_full_slices[o])
                self._moves_views[(None, from_ord, up_to_ord, True)] = merged_full
                self._moves_views[view_key] = merged_full
                return merged_full

        merged = self._query_movements(
            up_to_ord,
            eff_ids,
            from_ord=from_ord,
            widen_on_miss=widen_on_miss,
            exact_ancestors=exact_ancestors,
        )
        self._moves_views[view_key] = merged
        return merged

    def _narrow_from_full(self, full: dict[tuple[int, int], tuple[Decimal, Decimal]],
                          scope: Any, *, up_to_ord: int | None = None
                          ) -> dict[tuple[int, int], tuple[Decimal, Decimal]]:
        """把全账套的视图收窄成某个科目范围的视图。

        **为什么要重算，而不是直接过滤。** 视图里的键是**上卷到父科目之后**
        的：父科目 P 的值 = P 整棵子树之和。而「按范围查库」得到的视图里，
        P 的值只是**范围内**落在 P 子树里的那几个科目之和 —— 直接过滤全量
        视图，等于把范围外的钱算进了父科目，余额偏大，而且**不报错**
        （账只是不平，不会崩）。

        所以这里走的是与 :meth:`_query_movements_uncached` 同一套上卷：
        只取范围内的**末级**科目（父科目身上没有分录），再沿祖先链上卷。
        得到的数值与真的按范围查一次库**完全一致**。

        **代价与收益。** 代价是一次纯 Python 的上卷（范围小、期间有限）；
        收益是不必为了一个窄范围再查一次全账聚合 —— 那正是
        「总账一页只跑一次全账聚合」那条护栏要守的东西。

        ``up_to_ord`` 给了就把更晚期间的键剔掉（借来的全量切片可能比本次
        要的上界更高）。
        """
        scope_set = set(scope)
        children = self._children_map()
        leaves = {s for s in scope_set if not children.get(s)}
        if not leaves:
            return {}
        ancestors = self._ancestor_map() or {}
        rolled: dict[tuple[int, int], list[Decimal]] = {}
        for (sid, o), (dr, cr) in full.items():
            if sid not in leaves:
                continue
            if up_to_ord is not None and o > up_to_ord:
                continue
            for node in ancestors.get(sid, [sid]):
                cell = rolled.setdefault((node, o), [ZERO, ZERO])
                cell[0] += dr
                cell[1] += cr
        return {k: (v[0], v[1]) for k, v in rolled.items()}

    def _children_map(self) -> dict[int, list[int]]:
        """科目 id -> 直接下级 id 列表，从 :meth:`_ancestor_map` 的链一次构建。

        ``_expand_scope`` 以前对每个请求科目遍历**全部**科目的祖先链；一张
        报表要展开 90~150 次，每次都是 O(科目数)。这里把「父 -> 子」建一次
        （实例级，与 ``_ancestor_cache`` 同一边界），展开就只走子树。
        """
        if self._children_cache is None:
            children: dict[int, list[int]] = {}
            for sid, chain in (self._ancestor_map() or {}).items():
                if len(chain) > 1:
                    children.setdefault(chain[1], []).append(sid)
            self._children_cache = children
        return self._children_cache

    def _expand_scope(self, subject_ids: list[int]) -> list[int]:
        """把请求的科目集合展开成「它自己和它的所有后代」。

        **为什么必须展开。** 凭证分录只挂在**末级**科目上，父科目身上一条
        直接分录都没有 —— 这是整套账的硬约束（写入侧 ``fn_subject_leaf_guard``）。
        所以把父科目 id 直接塞进 ``IN`` 会一条都匹配不到：实测
        ``_moves_full={(2,): {}}``，父科目的发生额直接变成 0，
        而这种错误**不报错**，只是算出一个偏小的余额。

        展开成后代之后，SQL 过滤的是叶子，上卷仍然交给
        :meth:`_query_movements` 的 Python 那一步 —— 那里本来就要算祖先链。
        """
        want = set(subject_ids)
        out = set(want)
        children = self._children_map()
        stack = list(want)
        while stack:
            for child in children.get(stack.pop(), ()):
                if child not in out:
                    out.add(child)
                    stack.append(child)
        return sorted(out)

    def _query_movements(self, up_to_ord: int, subject_ids: list[int] | None = None,
                         *, from_ord: int | None = None,
                         widen_on_miss: bool = False,
                         exact_ancestors: bool = True,
                         ) -> dict[tuple[int, int], tuple[Decimal, Decimal]]:
        """账簿最热的聚合查询（按期切片缓存 + 实例内按期复用）。

        ``from_ord`` 不为空时仅查询 ``from_ord <= o <= up_to_ord`` 的期间窗口，
        避免趋势/同比/当年报表扫描历年全部期间并把大量空字典灌进全局 LRU 缓存。
        """
        scope = tuple(subject_ids) if subject_ids else None
        full_cache = shared("moves", None)
        scope_cache = shared("moves_scoped", scope) if scope is not None else None
        wanted = sorted(
            o for o in self._period_map()
            if o <= up_to_ord and (from_ord is None or o >= from_ord)
        )
        if not wanted:
            return {}

        got: dict[int, Any] = {}
        missing: list[int] = []
        donor_scoped: list[tuple[Any, dict[int, dict[tuple[int, int], tuple[Decimal, Decimal]]]]] = []
        if scope is not None:
            want_set = set(scope)
            for sc, sc_slices in self._inst_scoped_slices.items():
                if sc == scope or want_set <= set(sc):
                    donor_scoped.append((sc, sc_slices))
        for o in wanted:
            # 1) 优先命中实例内全账套切片
            full_hit = self._inst_full_slices.get(o)
            if full_hit is None:
                # 2) 再查跨请求全账套切片
                full_hit = full_cache.get(self._moves_key(None, o))
                if full_hit is not None:
                    self._inst_full_slices[o] = full_hit
            if full_hit is not None:
                if scope is None or not exact_ancestors:
                    got[o] = full_hit
                else:
                    got[o] = self._narrow_from_full(full_hit, scope)
                continue

            # 3) 窄 scope 查实例内缓存（含更宽 scope 覆盖）/ 跨请求缓存
            if scope is not None:
                hit = None
                for sc, sc_slices in donor_scoped:
                    if o in sc_slices:
                        raw_hit = sc_slices[o]
                        if sc == scope or not exact_ancestors:
                            hit = raw_hit
                        else:
                            hit = self._narrow_from_full(raw_hit, scope)
                        break
                if hit is None:
                    hit = scope_cache.get(self._moves_key(scope, o))
                if hit is not None:
                    got[o] = hit
                    continue
            missing.append(o)

        if missing:
            # 若调用方是逐科目取数（widen_on_miss=True），一旦发生 miss 直接扩为
            # 全账套 scope=None 拉取全部缺失期，后续科目全部 0 SQL 命中。
            fetch_scope = None if (scope is not None and widen_on_miss) else scope
            fetch_subject_ids = None if fetch_scope is None else subject_ids
            fetch_cache = full_cache if fetch_scope is None else scope_cache
            batch_key = (
                "moves_batch",
                exact_ancestors,
                tuple(self._moves_key(fetch_scope, o) for o in missing),
            )

            def produce_missing() -> dict[int, Any]:
                # 排在同一把单飞锁后面的请求可能已经被前一个生产者填好缓存，
                # leader 先把现有条目收起来，只查真正还缺的期间。
                fetched: dict[int, Any] = {}
                still_missing: list[int] = []
                for o in missing:
                    hit_slice = fetch_cache.get(self._moves_key(fetch_scope, o))
                    if hit_slice is not None:
                        fetched[o] = hit_slice
                    else:
                        still_missing.append(o)
                if not still_missing:
                    return fetched

                slices, versions = self._fetch_slices(
                    still_missing, fetch_subject_ids, use_initial=True)
                drifted = versions is None or any(
                    versions.get(o, 0) != self._period_versions.get(o, 0)
                    for o in still_missing)
                if drifted:
                    slices, versions = self._fetch_slices(
                        wanted, fetch_subject_ids, use_initial=False)
                fresh = dict(slices)
                fetched.update(slices)

                if versions:
                    for o, slice_ in fresh.items():
                        version = versions.get(o)
                        if version is not None:
                            fetch_cache.set(
                                self._moves_key(fetch_scope, o, version),
                                slice_,
                            )
                return fetched

            fetched = fetch_cache.coalesce(batch_key, produce_missing)
            got.update(fetched)
            if fetch_scope is None:
                self._inst_full_slices.update(fetched)
            else:
                self._inst_scoped_slices.setdefault(fetch_scope, {}).update(fetched)

        merged: dict[tuple[int, int], tuple[Decimal, Decimal]] = {}
        for o in wanted:
            merged.update(got[o])
        return merged

    def _fetch_slices(self, ords: list[int], subject_ids: list[int] | None,
                      *, use_initial: bool = True
                      ) -> tuple[dict[int, dict[tuple[int, int], tuple[Decimal, Decimal]]],
                                 dict[int, int] | None]:
        """取数，并把这个切片**属于哪个版本**一起确定下来（括号法）。

        正常路径复用 ``__post_init__`` 已读过的 ``self._period_versions`` 作为
        ``before``（版本号单调不减，省 1 次 SQL）；仅在发生并发写漂移重取时
        显式做前后括号查库。
        """
        if use_initial:
            before = {o: self._period_versions.get(o, 0) for o in ords}
        else:
            before = self._versions_of(ords)
        slices = self._query_movements_uncached(ords, subject_ids)
        after = self._versions_of(ords)
        return slices, (before if before == after else None)

    def _query_movements_uncached(self, ords: list[int], subject_ids: list[int] | None
                                  ) -> dict[int, dict[tuple[int, int], tuple[Decimal, Decimal]]]:
        """真正发 SQL 的那一半：一次查回**多个期间**，按期间分好再返回。"""
        need_voucher = (
            not self.include_unposted
            or self.exclude_carry_forward
            or bool(self.exclude_voucher_id)
        )
        stmt = select(
            Entry.subject_id,
            Entry.period_ord,
            func.coalesce(
                func.sum(Entry.amount).filter(Entry.direction == "DEBIT"), ZERO
            ).label("dr"),
            func.coalesce(
                func.sum(Entry.amount).filter(Entry.direction == "CREDIT"), ZERO
            ).label("cr"),
        )
        if need_voucher:
            stmt = stmt.join(Voucher, Voucher.id == Entry.voucher_id)
        stmt = stmt.where(Entry.book_id == self.book_id)
        if len(ords) > 1 and ords[-1] - ords[0] + 1 == len(ords):
            stmt = stmt.where(Entry.period_ord >= ords[0], Entry.period_ord <= ords[-1])
        else:
            stmt = stmt.where(Entry.period_ord == any_(ords))
        stmt = stmt.group_by(Entry.subject_id, Entry.period_ord)
        if subject_ids:
            # 空列表**不**过滤（那等于「什么都不要」，不是「全都要」）。
            # 使用 = ANY(:ids) 单数组参数，避免巨型 IN 列表触发 psycopg._split_query 开销。
            stmt = stmt.where(Entry.subject_id == any_(subject_ids))
        if need_voucher:
            stmt = stmt.where(Voucher.book_id == self.book_id)
            pmap = self._period_map()
            pids = [pmap[o].id for o in ords if o in pmap]
            if pids and len(pids) == len(ords):
                stmt = stmt.where(Voucher.period_id == any_(pids))
        if not self.include_unposted:
            stmt = stmt.where(Voucher.status == "POSTED")
        if self.exclude_carry_forward:
            stmt = stmt.where(not_(carry_forward_clause(
                self.book_id,
                from_ord=min(ords) if ords else None,
                to_ord=max(ords) if ords else None)))
        if self.exclude_voucher_id:
            stmt = stmt.where(Voucher.id != self.exclude_voucher_id)

        acc: dict[int, dict[tuple[int, int], list[Decimal]]] = {o: {} for o in ords}
        ancestors = self._ancestor_map()
        for sid, o, dr, cr in self.db.execute(stmt).all():
            bucket = acc.setdefault(o, {})
            for node in ancestors.get(sid, [sid]):
                cell = bucket.setdefault((node, o), [ZERO, ZERO])
                cell[0] += Decimal(dr)
                cell[1] += Decimal(cr)
        return {o: {k: (v[0], v[1]) for k, v in b.items()} for o, b in acc.items()}

    def period_net_from_voucher(self, period_ord: int, seq: int,
                                voucher_id: int) -> dict[int, Decimal]:
        """本期里**从这张凭证起（含）往后**的那些凭证，给各科目带来的净变动（借正贷负）。

        凭证录入页要的是**时点余额** —— 正在录的这一张**之前**，账上已经有多少。
        两头都得掐准：

          * 这张**自己**的分录不能算进基数：它由前端按行补回去
            （见 ``queries.voucher_subject_balances``）—— 两边分开算，
            这张被算两遍的账就长在「基数 + 增量」上。
          * 这张**后面**的那些凭证更不能算进来：算进来就成了「月底的余额」，
            翻到月中的凭证上看到的也是月底的数（用户 2026-10-25：
            「目前是固定显示期末余额」）。一张凭证 100、一张 300、一张 500，
            月中那张该看到 100，不是 900。

        顺序键取 ``(号段数字, id)`` —— 与列表「凭证号顺序」同一套
        （``accounting.vouchers.order_key``）。同一期间内期间 ord 是常数，
        比后两段就够。

        ``voucher_id`` 传 0 表示「一张还没落库的凭证」：它将来占的号由调用方
        算好（``seq``），库里没有比 0 更小的 id，于是同号段的老凭证都排在它**后面** ——
        「插在谁前面」正是这个意思（插在谁后面就往后挪一号）。

        **不套 ``exclude_voucher_id``**：那个闸门是「把这张从发生额里剔掉」，
        这里要的恰恰是「把这张**连同它后面**的一起挑出来」好减掉。
        """
        stmt = (
            select(
                Entry.subject_id,
                func.coalesce(func.sum(Entry.amount).filter(Entry.direction == "DEBIT"), ZERO),
                func.coalesce(func.sum(Entry.amount).filter(Entry.direction == "CREDIT"), ZERO),
            )
            .join(Voucher, Voucher.id == Entry.voucher_id)
            .where(Entry.book_id == self.book_id, Entry.period_ord == period_ord)
        )
        # 口径与 ``_query_movements`` 对齐：含不含未记账、含不含结转凭证，
        # 两边必须一样 —— 基数少算一笔，差出来的数就是错的那个数。
        if not self.include_unposted:
            stmt = stmt.where(Voucher.status == "POSTED")
        if self.exclude_carry_forward:
            stmt = stmt.where(not_(carry_forward_clause(
                self.book_id, from_ord=period_ord, to_ord=period_ord)))
        stmt = stmt.where(
            tuple_(seq_expr(Voucher.voucher_no), Voucher.id)
            >= tuple_(literal(seq), literal(voucher_id))
        ).group_by(Entry.subject_id)

        # 上卷到父科目：凭证只挂在末级上，但排凭证时上级也可能被临时选上去看一眼余额
        # （与 ``_query_movements`` 同一套祖先链）。
        rolled: dict[int, list[Decimal]] = {}
        ancestors = self._ancestor_map()
        for sid, dr, cr in self.db.execute(stmt).all():
            for node in ancestors.get(sid, [sid]):
                cell = rolled.setdefault(node, [ZERO, ZERO])
                cell[0] += Decimal(dr)
                cell[1] += Decimal(cr)
        return {sid: cell[0] - cell[1] for sid, cell in rolled.items()}

    def _openings(self) -> dict[tuple[int, int], Decimal]:
        """期初快照上卷后的结果。跨请求复用（键里带版本号）。"""
        if self._openings_cache is None:
            # 除了 openings_version 还要带 _data_version：上卷要过科目树
            # （``_roll_up_openings`` 里的 ``_ancestor_map``），科目改了就得重算。
            key = ("openings", self.book_id, self._data_version, self._openings_version)
            self._openings_cache = shared("openings", key).get_or_set(
                key, self._roll_up_openings)
        return self._openings_cache

    def _roll_up_openings(self) -> dict[tuple[int, int], Decimal]:
        """把「末级科目才写的期初快照」上卷成每一级父科目的期初。

        写入侧的硬约束（``accounting/periods._refresh_opening``、
        ``api/books.set_openings``）：**period_opening 只对末级科目写**，
        父级的期初天然由子树汇总而来。

        但科目树是活的：科目表里「先做末级、后来又加下级」是常规操作
        （原来 100202 是末级、录入过期初，之后在它下面挂了 10020201）。
        这时它身上会**同时**留下一条自己的快照和下级的快照 ——
        以前这里是「自身 + 整棵子树」相加，同一笔余额被计入两次，
        父级期初与明细行对不上，而且列与列之间自洽（期初 + 本期 = 期末），
        只有与上期期末交叉核对才看得出来。

        现在的规则是「**自身快照是基准，下级只补增量**」：

            自身有快照：期初 = 自身快照 + Σ下级(子树期初 - 下级自身快照)
            自身无快照：期初 = Σ下级子树期初

        **自身快照是 0 且有下级时按「无快照」算**（审查 F18）：父级上的 0
        快照不是「它自己确实是 0」的证据（写入口已经不许给非末级写快照，
        这类行只可能是历史数据），拿它当基准会把父级期初压成 0，而下级明细
        里是真实余额 —— 上下级对不上，试算平衡却仍然过。

        自身快照写于「它还是末级」的时候，那一刻它已经包含了全部下级的余额，
        所以它是总数、不是增量；把下级再整棵加上去就是重复计入。
        减掉下级自身快照、只加上级多出来的部分，两种情况都对：
        纯净的末级快照集（平时）行为完全不变，父级照样是子树之和。
        注意这里**不看 Subject.is_leaf**：那是服务端派生的状态，不是账实。

        另外只为「真的有信息」的 (科目, 期) 返回条目 —— 没有自身快照、
        下级也没有快照时返回 0，会让 ``compute()`` 在这一期把期初清零，
        而这个科目的余额其实应该从上一期滚过来（用户在月中给某期补录期初时，
        只录了一部分科目，其余科目的余额会凭空归零）。
        """
        stmt = (
            select(PeriodOpening.subject_id, Period.ord, PeriodOpening.amount)
            .join(Period, Period.id == PeriodOpening.period_id)
            .where(PeriodOpening.book_id == self.book_id)
        )
        own = {(sid, o): Decimal(amt) for sid, o, amt in self.db.execute(stmt).all()}
        ancestors = self._ancestor_map()
        # 反向：找出每个科目的所有下级
        children: dict[int, list[int]] = {}
        for sid, chain in ancestors.items():
            if len(chain) > 1:
                children.setdefault(chain[1], []).append(sid)

        resolved: dict[tuple[int, int], Decimal] = {}

        def subtree_total(sid: int, o: int) -> Decimal:
            root_key = (sid, o)
            if root_key in resolved:
                return resolved[root_key]
            # 显式后序栈，不依赖 Python 递归深度，也不设隐藏的层数上限。
            # 合法科目树没有环；万一存量库被绕过触发器改成环，这里宁可明确
            # 报错，也不能截断后给出一个少算的余额。
            stack: list[tuple[int, bool]] = [(sid, False)]
            active: set[tuple[int, int]] = set()
            while stack:
                node, expanded = stack.pop()
                key = (node, o)
                if key in resolved:
                    continue
                subs = children.get(node, [])
                if not subs:
                    own_row = own.get(key)
                    resolved[key] = own_row if own_row is not None else ZERO
                    continue
                if not expanded:
                    active.add(key)
                    stack.append((node, True))
                    for child in reversed(subs):
                        child_key = (child, o)
                        if child_key in active:
                            raise RuntimeError("科目父子关系成环，无法汇总期初")
                        if child_key not in resolved:
                            stack.append((child, False))
                    continue
                active.discard(key)
                child_totals = {
                    child: resolved.get((child, o), ZERO) for child in subs
                }
                own_row = own.get(key)
                # 「自身快照是 0」与「没有自身快照」必须分开（审查 F18）：
                # 父级身上留了一条 0 快照时，它下面的明细仍各有余额，把 0 当基准
                # 会把父级期初上卷成 0，与明细合计对不上。0 快照只对**没有下级**
                # 的科目才作数（那才是「它自己确实是 0」）。
                base = own_row if (
                    own_row is not None
                    and (own_row != ZERO or not subs)
                ) else None
                if base is not None:
                    total = base + sum(
                        (child_totals[c] - own.get((c, o), ZERO) for c in subs),
                        ZERO,
                    )
                else:
                    total = sum(child_totals.values(), ZERO)
                resolved[key] = total
            return resolved[root_key]

        out: dict[tuple[int, int], Decimal] = {}
        # 「这一格有信息吗」= 自己有快照，或者子树里任意一级有快照。
        # 只从实际存在的快照出发沿祖先链**向上**标记；过去这里是「每个科目 ×
        # 每个有快照的期间」，科目多、期初行稀时会白跑大量空组合。
        # 不能只看直接下级 —— 孙级才录了期初时，中间那层和顶层同样有信息。
        informed: set[tuple[int, int]] = set()
        ords_by_sid: dict[int, set[int]] = {}
        for sid, o in own:
            ords_by_sid.setdefault(sid, set()).add(o)
        for sid, ords in ords_by_sid.items():
            chain = ancestors.get(sid, [sid])
            for o in ords:
                informed.update((node, o) for node in chain)
        for sid, o in informed:
            out[(sid, o)] = subtree_total(sid, o)
        for key, amount in own.items():
            out.setdefault(key, amount)
        return out

    def range_movements_by_period(
        self, subject_ids: list[int], from_ord: int, to_ord: int
    ) -> dict[int, dict[int, tuple[Decimal, Decimal]]]:
        """按期间分组的区间发生额：period_ord -> {subject_id: (借方, 贷方)}。"""
        if not subject_ids or from_ord > to_ord:
            return {}
        moves = self._cum_movements(
            to_ord, subject_ids, from_ord=from_ord, exact_ancestors=False
        )
        want = set(subject_ids)
        by_period: dict[int, dict[int, tuple[Decimal, Decimal]]] = {}
        for (sid, o), (dr, cr) in moves.items():
            if sid in want and from_ord <= o <= to_ord:
                by_period.setdefault(o, {})[sid] = (dr, cr)
        return by_period

    def range_movements(self, subject_ids: list[int], from_ord: int,
                        to_ord: int) -> dict[int, tuple[Decimal, Decimal]]:
        """区间发生额合计：subject_id -> (借方, 贷方)。

        不能用「累计相减」求区间发生额 —— dr_cum/cr_cum 是**本年**累计，
        区间跨过年界（比如 2026-12 到 2027-02）时相减会得到乱七八糟的数。
        这里直接把区间内各期的发生额加起来，跨多少年都对。
        """
        by_period = self.range_movements_by_period(subject_ids, from_ord, to_ord)
        acc = {sid: [ZERO, ZERO] for sid in subject_ids}
        for bucket in by_period.values():
            for sid, (dr, cr) in bucket.items():
                cell = acc.get(sid)
                if cell is not None:
                    cell[0] += dr
                    cell[1] += cr
        return {sid: (cell[0], cell[1]) for sid, cell in acc.items()}

    # ---------------- 批量计算 ----------------

    def compute(self, subject_ids: list[int] | None = None, up_to_ord: int | None = None,
                *, widen_on_miss: bool = False) -> dict[int, Figures]:
        """批量计算一批科目在 up_to_ord 期间的派生量。

        报表模板会同时引用几十个科目，批量接口保证每个科目只扫一次索引；
        单次请求内的重复调用直接命中记忆化（见模块 docstring）。

        **up_to_ord 小于账套首期时**（2026-10-13 审计 P0-03）返回的是
        「账套首期之前」那一张图：期初 = 账套首期的期初快照，零发生额、零累计。
        这样 ``compute(ids, ord - 1).closing`` 恒等于「ord 的期初」，
        包括 ord 恰好是账套首期的情况 —— 区间查询不再需要判断
        「起始期是不是首期」再走另一条分支。
        """
        pmap = self._period_map()
        start = book_first_ord(self._book())
        top = up_to_ord if up_to_ord is not None else max(pmap) if pmap else start
        # 账套启用月之前没有会计期间，但「首期之前」这个时点上的余额是有的
        # （就是首期的期初）。先把推导钳到首期算出期初，最后折成零发生额那一张。
        before_book = up_to_ord is not None and up_to_ord < start
        if top < start:
            top = start

        # **科目范围要在聚合之前定下来**（下面的 subject_ids is None 分支
        # 会把它补成全科目集）。顺序反了就只能按全账套聚合 —— 那正是这次
        # 优化要消掉的那笔开销。
        narrowed = subject_ids
        if subject_ids is None:
            year = self._year_of(top)
            if year is not None:
                syears = self._subject_years()
                subject_ids = [sid for sid, sy in syears.items() if sy == year]
            else:
                subject_ids = list(self._subject_years().keys())
            narrowed = None

        min_ord = None if before_book else self._min_ord_for_subjects(subject_ids)
        if not before_book and min_ord is not None and top < min_ord:
            result_empty: dict[int, Figures] = {}
            for sid in subject_ids:
                f = Figures(subject_id=sid, ord=top)
                self._figures[(sid, top)] = f
                self._computed_through[sid] = top
                result_empty[sid] = f
            return result_empty

        moves = self._cum_movements(
            top,
            narrowed,
            widen_on_miss=widen_on_miss,
            from_ord=min_ord,
            exact_ancestors=False,
        )
        moves_by_sid = self._index_moves_by_sid(moves)
        snaps_by_sid = self._openings_by_sid()

        # 稀疏推导（与逐期稠密推进数学完全等价）：
        # - 无发生额且无期初快照的科目 O(1) 返回零 Figures；
        # - 期初(top) = 最近一条 <= top 的快照值 + Σ[snap_ord <= o < top](dr - cr)；
        # - 本年累计(top) = Σ[max(start, 本年1月ord) <= o <= top](dr, cr)。
        jan_ord = ((top - 1) // 12) * 12 + 1
        cum_start = start if start > jan_ord else jan_ord

        result: dict[int, Figures] = {}
        for sid in subject_ids:
            # 这个科目已经推算过、且推到了 top：直接取缓存（实例只读，不会过期）
            if self._computed_through.get(sid, -1) >= top and (sid, top) in self._figures:
                f = self._figures[(sid, top)]
            else:
                s_snaps = snaps_by_sid.get(sid)
                s_moves = moves_by_sid.get(sid)
                if not s_snaps and not s_moves:
                    f = Figures(subject_id=sid, ord=top)
                else:
                    snap_ord = start
                    opening = ZERO
                    if s_snaps:
                        for so, sval in s_snaps:
                            if so < start:
                                continue
                            if so > top:
                                break
                            snap_ord = so
                            opening = sval
                    dr_cum = ZERO
                    cr_cum = ZERO
                    period_dr = ZERO
                    period_cr = ZERO
                    if s_moves:
                        for o, dr, cr in s_moves:
                            if o < start:
                                continue
                            if o > top:
                                break
                            if snap_ord <= o < top:
                                opening += dr - cr
                            if o >= cum_start:
                                dr_cum += dr
                                cr_cum += cr
                            if o == top:
                                period_dr = dr
                                period_cr = cr
                    f = Figures(
                        subject_id=sid, ord=top, opening=opening,
                        dr_cum=dr_cum, cr_cum=cr_cum,
                        period_dr=period_dr, period_cr=period_cr,
                    )

                self._figures[(sid, top)] = f
                self._computed_through[sid] = top

            if before_book:
                # 首期之前：没有发生额、没有累计，只把首期的期初摆在那里。
                # 区间查询取「起始期上一期的期末」时，首期起始就靠这一张。
                f = Figures(subject_id=sid, ord=up_to_ord, opening=f.opening,
                            dr_cum=ZERO, cr_cum=ZERO, period_dr=ZERO, period_cr=ZERO)
                self._figures[(sid, up_to_ord)] = f
            result[sid] = f
        return result

    def _openings_by_sid(self) -> dict[int, list[tuple[int, Decimal]]]:
        if self._openings_by_sid_cache is None:
            by_sid: dict[int, list[tuple[int, Decimal]]] = {}
            for (sid, o), amt in self._openings().items():
                by_sid.setdefault(sid, []).append((o, amt))
            for items in by_sid.values():
                if len(items) > 1:
                    items.sort(key=lambda x: x[0])
            self._openings_by_sid_cache = by_sid
        return self._openings_by_sid_cache

    def _index_moves_by_sid(
        self, moves: dict[tuple[int, int], tuple[Decimal, Decimal]]
    ) -> dict[int, list[tuple[int, Decimal, Decimal]]]:
        key = id(moves)
        cached = self._moves_by_sid_cache.get(key)
        if cached is not None:
            return cached
        by_sid: dict[int, list[tuple[int, Decimal, Decimal]]] = {}
        for (sid, o), (dr, cr) in moves.items():
            by_sid.setdefault(sid, []).append((o, dr, cr))
        for items in by_sid.values():
            if len(items) > 1:
                items.sort(key=lambda x: x[0])
        self._moves_by_sid_cache[key] = by_sid
        return by_sid

    def batch_figures(self, subject_ids: list[int] | None = None,
                      up_to_ord: int | None = None) -> dict[int, Figures]:
        """报表取数的批量入口：subject_id -> Figures（等价于 ``compute``）。

        给 ``reports/evaluate.py`` 这类「一张模板要几十个科目」的调用方用：
        先 ``batch_figures(ids, ord)`` 预热一次，公式里再逐个
        ``eng.figures(sid, ord)`` 就全部命中记忆化 —— 整份报表只跑**一次**
        全账聚合，不是每引用一个科目跑一次（审计 P2-15 的 N+1）。

        不预热也能拿到同样的查询次数（``figures()`` 自己会算），
        预热的好处是结果可控、不依赖求值顺序。
        """
        return self.compute(subject_ids, up_to_ord)

    # ---------------- 跨年归并 ----------------

    def merge_by_code(self, subjects: list[Subject], to_ord: int,
                      from_ord: int | None = None) -> list[MergedFigures]:
        """把**多个年度**的同一批编码合并成一行（跨年区间用）。

        科目表每个年度各有一份（迁移 0032），于是同一个编码在 2026 与 2027
        是**两行不同的记录、两个 id**。跨年区间（2026-12 → 2027-02）要回答的
        是「这个编码在这段区间里怎么动的」，而两边的分录挂在**不同 id** 上
        —— 拿 2027 的科目 id 去查 2026 的分录，一条都匹配不到，
        区间发生额会凭空少掉 2026 那半截。

        所以跨年区间按**编码**归并：

        * **期初**取区间**第一年**那一行在 ``from_ord - 1`` 的期末
          （与旧模型「一张科目表跨年连着算」的口径一致）；
        * **发生额**是各年度该编码发生额的**和**；
        * **期末** = 期初 + 借 − 贷；
        * **本年累计**取区间**最后一年**那一行 ——「本年」= 报告结束所在的年，
          与旧模型一致（旧模型里 dr_cum 也是每年 1 月归零的）；
        * 行上的科目属性（名称、级次、方向、是否末级）取**最后一年**那一行，
          即报告的「当前年」视角。

        **只有一个年度时，这个方法与逐科目算完全等价**（归并组里只有一行），
        所以单年查询也走它 —— 口径只有一份实现，不会出现「单年一种算法、
        跨年另一种算法」的两套数。

        **结构不一致时拒绝合并。** 同一个编码在一年是上级、一年是末级时，
        把两边的数相加既不是这个编码的总额，也不是它的发生额，
        而且试算平衡会**重复计数**（上级那年的数含它的下级，
        下级又单独计一次）。这种情况宁可报错，让用户按年度分别查 ——
        报一个说不清的数，比报一个错数更糟。

        **年度没取全时拒绝合并（fail closed）。** 区间跨了 N 个年度、
        而传进来的科目表只覆盖 M 个年度（M<N）时，中间那一年的分录
        挂在第三套科目行上，压根匹配不到这些 id —— 区间发生额会**静默少掉**
        整整一年，而行内仍然自洽（期初 + 发生额 = 期末），没有任何地方会报错。
        与其给一张缺了中间年度的余额表，不如当场报错：取表漏了一年这件事
        只有开发者看得见，用户看不见。
        """
        if not subjects:
            return []

        if from_ord is not None:
            self._assert_range_years_covered(subjects, from_ord, to_ord)

        groups: dict[str, list[Subject]] = {}
        for s in subjects:
            groups.setdefault(s.code, []).append(s)
        for members in groups.values():
            members.sort(key=lambda s: s.year)

        # ---- 结构一致性：同一编码的层次、类别和自然方向必须一致 ----
        for code, members in groups.items():
            if len(members) < 2:
                continue
            leaves = {m.is_leaf for m in members}
            if len(leaves) > 1:
                detail = "、".join(
                    f"{m.year} 年是{'末级' if m.is_leaf else '上级'}科目" for m in members)
                raise ValueError(
                    f"科目 {code} 在各年度的级次不一致（{detail}）—— "
                    "跨年区间要求各年度的科目表结构一致，请按年度分别查询")
            meanings = {(m.category, m.direction) for m in members}
            if len(meanings) > 1:
                detail = "、".join(
                    f"{m.year} 年是 {m.category}/{m.direction}" for m in members)
                raise ValueError(
                    f"科目 {code} 在各年度的类别或余额方向不一致（{detail}）—— "
                    "编码已经换了会计含义，不能把两个年度的金额合并；"
                    "请按年度分别查询并建立显式科目对应关系")

        ids = [s.id for s in subjects]
        if from_ord is None:
            fmap = self.compute(ids, to_ord)
            out: list[MergedFigures] = []
            for _code, members in groups.items():
                first, last = members[0], members[-1]
                opening = fmap[first.id].opening
                dr = sum((fmap[m.id].period_dr for m in members), ZERO)
                cr = sum((fmap[m.id].period_cr for m in members), ZERO)
                out.append(MergedFigures(
                    subject=last,
                    opening=opening,
                    period_dr=dr,
                    period_cr=cr,
                    ytd_dr=fmap[last.id].dr_cum,
                    ytd_cr=fmap[last.id].cr_cum,
                    closing=opening + dr - cr,
                ))
            return out

        # 区间模式：一次拉取发生额，只对首年科目算期初、对末年科目算本年累计，
        # 区间发生额直接从已索引的 moves_by_sid 单趟汇总（省去重复 compute 与 range_movements）。
        min_ord = self._min_ord_for_subjects(ids)
        moves_dict = self._cum_movements(
            to_ord,
            None if len(ids) >= 100 else ids,
            from_ord=min_ord,
            exact_ancestors=False,
        )
        moves_by_sid = self._index_moves_by_sid(moves_dict)
        first_ids = list({members[0].id for members in groups.values()})
        last_ids = list({members[-1].id for members in groups.values()})
        fmap = self.compute(last_ids, to_ord)
        open_map = self.compute(first_ids, from_ord)

        out = []
        for _code, members in groups.items():
            first, last = members[0], members[-1]
            opening = open_map[first.id].opening
            dr = ZERO
            cr = ZERO
            for m in members:
                s_moves = moves_by_sid.get(m.id)
                if s_moves:
                    for o, mdr, mcr in s_moves:
                        if o < from_ord:
                            continue
                        if o > to_ord:
                            break
                        dr += mdr
                        cr += mcr
            out.append(MergedFigures(
                subject=last,
                opening=opening,
                period_dr=dr,
                period_cr=cr,
                ytd_dr=fmap[last.id].dr_cum,
                ytd_cr=fmap[last.id].cr_cum,
                closing=opening + dr - cr,
            ))
        return out

    def _assert_range_years_covered(self, subjects: list[Subject], from_ord: int,
                                    to_ord: int) -> None:
        """区间跨了 N 个年度、但科目表只覆盖 M 个年度（M<N）时**报错**。

        只对「**那一年确实有科目表**」的年份报错：区间里有一年压根没建过
        科目表（空年度），那一年既没有分录也没有期初快照，本来就没有数
        可丢 —— 那种情况报错只会挡住一次本来正常的查询。

        区间跨哪些年度由**期间表**说了算（``ord`` 连续、跨年连续），
        所以「区间涉及哪几年」这件事只有一处答案：期间表。
        """
        lo, hi = min(int(from_ord), int(to_ord)), max(int(from_ord), int(to_ord))
        pmap = self._period_map()
        range_years = sorted({pmap[o].year for o in pmap if lo <= o <= hi})
        if len(range_years) < 2:
            return
        covered = {int(s.year) for s in subjects}
        missing = [y for y in range_years if y not in covered]
        if not missing:
            return
        materialized = set(
            self.db.scalars(
                select(Subject.year)
                .where(Subject.book_id == self.book_id, Subject.year.in_(missing))
                .distinct()
            ).all()
        )
        if not materialized:
            return
        lost = sorted(int(y) for y in materialized)
        raise ValueError(
            f"这段区间跨了 {len(range_years)} 个年度（"
            f"{'、'.join(str(y) for y in range_years)}），"
            f"但 {'、'.join(str(y) for y in lost)} 年的科目表没被取到 —— "
            f"那几年的分录挂在各自的科目行上，不取就**整段丢掉**，"
            f"而且余额表仍然是自洽的、不会报错。"
            f"请把区间内所有年度的科目表一起取出来"
            f"（``queries.subjects_for_range``），或按年度分别查询。"
        )

    def figures(self, subject_id: int, ord_: int) -> Figures:
        key = (subject_id, ord_)
        if key not in self._figures:
            # widen_on_miss=True：这是「逐个来」的形状，缓存盖不住时退化为
            # 全账套聚合 —— 见 _cum_movements 的 docstring why。
            self.compute([subject_id], ord_, widen_on_miss=True)
        return self._figures[key]

    def one(self, subject_id: int, ord_: int | None = None) -> Figures:
        return self.figures(subject_id, ord_ or max(self._period_map()))

    # ---------------- 报表公式原语 ----------------

    def opening(self, subject_id: int, ord_: int) -> Decimal:
        return self.figures(subject_id, ord_).opening

    def debit_cum(self, subject_id: int, ord_: int) -> Decimal:
        return self.figures(subject_id, ord_).dr_cum

    def credit_cum(self, subject_id: int, ord_: int) -> Decimal:
        return self.figures(subject_id, ord_).cr_cum

    def closing(self, subject_id: int, ord_: int) -> Decimal:
        return self.figures(subject_id, ord_).closing


# ---------------------------------------------------------------------
# 展示层辅助
# ---------------------------------------------------------------------


def orient(signed: Decimal, *, credit_natural: bool) -> Decimal:
    """按科目的**自然方向**取正数：收入类（自然方向贷）取正，费用类取正。

    **这条规则原来有三份实现**（报表求值器的私有方法、MCP 口径模块的
    公开函数，以及看板自己会写的第三份）。三份里只要有一份判错，
    收入和费用就**互换**了 —— 而数字看着仍然合理，会拿着一个
    「收入是费用」的结论去回答老板。

    所以它住在这里：``app/ledger`` 是「取数口径」的中立地，报表侧、
    MCP 侧与界面侧都从这里取，不再各写一份。

    **注意这与「借/贷展示」是两件事**：展示方向由 :func:`display_side`
    按**符号**判定（早期版本按科目自然方向判，导致「短期借款 −1000
    显示成借 1000」）。这里只管「这个科目的发生额算收入还是算费用」。
    """
    return -signed if credit_natural else signed


def display_side(subject: Subject, signed: Decimal) -> tuple[str, Decimal]:
    """把借正贷负的 signed 金额转成「方向 + 绝对金额」。

    **方向只看符号，不看科目属性。**
    signed 的定义就是「借方合计 - 贷方合计」，符号本身已经说明净额落在哪一边：
        signed > 0 -> 借方        signed < 0 -> 贷方

    科目属性（Subject.direction）只用于资产负债表「资产列 / 负债列」这类取数，
    不能拿来判断余额在哪一方。早期版本按自然方向判断，导致 2001 短期借款
    期末 -1000 被显示成「借 1000」，与试算平衡自相矛盾 ——
    balance_sheet_of_accounts 是按符号正负累计借贷方的，同一行会一边算进贷方、
    一边标成借方。

    subject 保留在签名里：调用点遍布账簿各查询，保持位置参数调用不变。
    """
    if signed == 0:
        return "平", ZERO
    return ("借" if signed > 0 else "贷"), abs(signed)
