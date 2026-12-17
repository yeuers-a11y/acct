"""科目维护的共享领域服务。

MCP 受控写入必须调用**同一套**校验（父级、末级、余额、引用、审计），只是
``commit=False`` 把提交留给外层事务；因此写路径从 ``api/subjects.py`` 搬到
这里，API 只剩薄包装。本模块不 import ``app.api``，依赖方向仍是
``api → accounting → ledger → models``。

**编码守卫：** 余额、期初与 POSTED 凭证由数据库 ``fn_subject_guard``
守住；应用层还检查下级、跨年同码以及所有把编码本身当身份的配置
（年结科目、税务映射、流水规则、共享卡和报表公式）。凭证仍按
``subject.id`` 引用，因此未记账凭证不单独锁编码。两边汇总后的权威
结论统一由 :func:`subject_facts` 给出。
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Optional

from sqlalchemy import and_, any_, func, or_, select
from sqlalchemy.orm import Session

from app.accounting.audit_helper import log
from app.accounting.subject_code_locks import lock_subject_code_configuration
from app.ledger.engine import LedgerEngine
from app.models import (
    BankStatement, BankStatementRowSubject, BankStatementRule, Book, BookYear,
    Entry, InvoiceConfig, InvoiceRule, Period, PeriodicAmortPlan, PeriodicRule,
    PeriodOpening, ReportCell, ReportTemplate, SharedCardMember, Subject,
    TaxdeclAccountSetting, Voucher,
)

_CATEGORY_LABELS = {
    "ASSET": "资产类",
    "LIABILITY": "负债类",
    "EQUITY": "所有者权益类",
    "COST": "成本类",
    "PROFIT": "损益类",
}

#: 余额与已记账判据的统一文案。API 与 MCP 预览都从这里取，避免两处措辞漂移。
CODE_LOCKED_HINT = "本年度已有余额或已记账凭证，不能修改编码"


class SubjectWriteError(Exception):
    """科目写操作的业务拒绝；``status_code`` 由 HTTP 薄包装原样映射。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


# --------------------------------------------------------------------- 基础


def normalize_code(code: str) -> str:
    """去掉首尾空白；内部有空白就拒。与科目表导入同一口径。"""
    normalized = (code or "").strip()
    if not normalized:
        raise SubjectWriteError("科目编码不能为空")
    if re.search(r"\s", normalized):
        raise SubjectWriteError("科目编码不能包含空白")
    return normalized


#: 编码规则写坏时的兜底：4 位一级、2 位二级、2 位三级、2 位四级。
DEFAULT_CODE_RULE = [4, 2, 2, 2]


def parse_code_rule(rule: Optional[str]) -> list[int]:
    """``'4-2-2-4'`` → ``[4, 2, 2, 4]``；写坏了退回默认规则。

    规则只是**新增科目怎么接号**的模板，段长必须是正整数；
    实在不成样子就按默认的来 —— 守卫生效的前提是规则本身可读。
    """
    parts: list[int] = []
    for chunk in str(rule or "").split("-"):
        chunk = chunk.strip()
        if not chunk.isdigit():
            return list(DEFAULT_CODE_RULE)
        width = int(chunk)
        if not 1 <= width <= 8:
            return list(DEFAULT_CODE_RULE)
        parts.append(width)
    return parts


def code_rule_of(db: Session, book: Book, year: int) -> list[int]:
    """这一张**年度**科目表的编码规则。

    年度上的优先，账套上的兜底：账套级的是默认值，年度账套才有自己的
    （见 ``BookYear.subject_code_rule`` —— 2027 年可以换一张结构完全不同的表）。
    """
    row = db.scalar(
        select(BookYear).where(BookYear.book_id == book.id, BookYear.year == year)
    )
    return parse_code_rule(row.subject_code_rule if row is not None else book.subject_code_rule)


def level_of_code_length(length: int, rule: list[int]) -> Optional[int]:
    """按**编码长度**推它是第几级（1 起）；长度跟规则对不上就返回 ``None``。

    **不看库里那个 ``level`` 字段**：那字段是写的时候顺手记下的，
    改挂父级后要等重算才准（用户 2026-11-23 报的那条错挂，
    ``220205010012`` 的 level 就记成了 3，而它的编码是 12 位、第 4 级）。
    编码长度是**编码自己的形状**，不会骗人 —— 父级的编码该怎么排，
    子级的编码就该怎么排在它后面。
    """
    total = 0
    for index, segment in enumerate(rule, start=1):
        total += segment
        if length == total:
            return index
    return None


def implied_parent_code(code: str, rule: list[int]) -> Optional[str]:
    """按规则猜「这个编码说它该挂在谁下面」：父级编码 = 子编码去掉最后一段。

    ``220205010012`` 在 4-2-2-4 的规则下是第 4 级，去掉最后 4 位 → ``22020501``：
    编码自己就说明了「我是 1 层底下的第 12 号」。这句话是给人看的 ——
    挂错了父级时，用户要知道自己本该挂在谁下面。
    """
    level = level_of_code_length(len(code), rule)
    if not level or level < 2:
        return None
    segment = rule[level - 1]
    if len(code) <= segment:
        return None
    return code[:-segment]


def assert_code_matches_parent(code: str, parent: Optional[Subject],
                               rule: list[int]) -> None:
    """子科目编码必须与**父级的编码、层级**对得上。

    **为什么要有这条**：编码里带着层级（4-2-2-4 的规则下，``22020501`` 的
    第 9、10 位说的是「它挂在 220205 下面」）。父级选错、编码照抄别的分支，
    账面上看不出来 —— 科目表页显示的就是一棵正常的树，可它的编码在说另一件事：
    母子公司汇总按 ``parent_id`` 走，编码却按前缀走，两边对不上，
    「下级合计 = 上级余额」这条等式当场不成立。

    用户 2026-11-23 报的就是这个：线上「租金」账套的 ``220205010012``
    （商铺216-17）挂在 ``220205`` 底下，而不是 ``22020501``（1层）底下 ——
    编码说的是「1层的第 12 号」，父子关系说的是「紫欣研发楼的第 12 号」。

    **只拦一种形状**：父级编码是子科目编码的**祖先** ——
    把 ``220205010012`` 挂到 ``220205`` 底下（它明明是 ``22020501``
    的第 12 号）。这是「父级选成了祖父」的典型症状，人一眼能看出不对。

    **为什么不拦得更宽**：老账里编码与父级本来就不是一一对应的
    （把一个科目挪到别的分支、编码不动，是正当的业务动作）。
    全库体检（16 个账套、全部年度）也只有线上那一处是这个形状 ——
    所以这一条拦得住真实世界里的那一类错挂，又不挡正当事。
    """
    rule_text = "-".join(str(n) for n in rule)
    if parent is None:
        # 一级科目：没有父级可对。老账里一级编码的长度未必等于规则的第一段
        # （改过号、导入过别的表），这里不拦 —— 拦了只会挡住正当事。
        return
    if code.startswith(parent.code):
        # 前缀关系成立 —— 这是绝大多数科目表的样子。往下核一层长度：
        # 父级那一级下面只该挂**再深一级**的号，编码比那还长，
        # 说明父级选浅了（选成了祖父）。
        parent_level = level_of_code_length(len(parent.code), rule)
        if parent_level is None or parent_level >= len(rule):
            # 父级编码的长度跟规则对不上（老账、规则改过）：核不了，放行。
            return
        want_len = len(parent.code) + rule[parent_level]
        if len(code) <= want_len:
            return
        # 编码比「父级下面那一级」还长 —— 父级选浅了，选成了祖父。
        # 编码自己说了它该挂在谁下面（``220205010012`` → ``22020501``），
        # 把这句话原样说给用户，比只说「对不上」有用得多。
        should = implied_parent_code(code, rule)
        hint = (
            f"按这个编码，它应当挂在 {should} 下面"
            if should and should != parent.code
            else "请把它挂到与它对应的那一级下面"
        )
        raise SubjectWriteError(
            f"子科目编码 {code} 与上级科目 {parent.code} {parent.name} 对不上："
            f"{code} 是 {parent.code} 下面更深一级的号（编码是这么说的），"
            f"按本账套的编码规则（{rule_text}），挂在 {parent.code} 下面的子科目编码"
            f"应当是 {want_len} 位 —— {hint}。"
        )
    if parent.code.startswith(code):
        # 编码比父级还浅 —— 这不是「挂错了一层」，是编码与父级根本不是一路。
        # 老账里确实有（改过号的），不拦。
        return


def subject_snapshot(s: Subject) -> dict:
    """科目快照。改名、换父、停用、删除都靠它还原「改之前长什么样」。"""
    return {
        "id": s.id, "code": s.code, "name": s.name, "category": s.category,
        "direction": s.direction, "parent_id": s.parent_id, "level": s.level,
        "is_leaf": s.is_leaf, "carry_forward": s.carry_forward,
        "active": s.active, "sort_no": s.sort_no, "year": s.year,
    }


def descendant_ids(db: Session, subject_id: int) -> set[int]:
    """某科目下所有后代（含各级子孙），单条递归查询取完。

    以前按层做 BFS：每深一层就多一次往返，二十层科目树要发二十条 SQL。
    ``UNION`` 而不是 ``UNION ALL`` 顺便兜住重复节点，不会因脏数据成环而
    无限递归；正常的树（库层已有成环守卫）结果完全一致。
    """
    children = (
        select(Subject.id.label("id"))
        .where(Subject.parent_id == subject_id)
        .cte(name="subject_descendants", recursive=True)
    )
    child = select(Subject.id.label("id")).where(
        Subject.parent_id == children.c.id)
    tree = children.union(child)
    return set(db.scalars(select(tree.c.id)).all())


def subject_scope_ids(db: Session, subject_id: int) -> set[int]:
    """「这个科目当前管着的钱」= 自身 ∪ 全部后代。"""
    return {subject_id} | descendant_ids(db, subject_id)


def lock_subject_years(db: Session, book_id: int, years) -> list[Subject]:
    """锁住若干年度的整张科目表，作为余额/引用检查的共享锁协议。

    **先期间、后科目**，与全项目锁序一致：

    * 期间取 ``FOR SHARE``：与记账/反记账/结账的 ``FOR UPDATE`` 互斥，
      于是「查有没有 POSTED 凭证 → 改编码」期间不会有人把一张未记账凭证
      记上账；检查完提交后记账再继续，它看到的是已经改过的编码（合法）。
      凭证新增只对期间取 ``FOR SHARE``，与这里兼容 —— 未记账分录不进余额，
      但它仍是真实引用，由下面的科目行锁兜住。
    * 科目取 ``FOR UPDATE``：分录、期初与发票/流水配置插入时都会对
      ``subject.id`` 取 FK 的 ``FOR KEY SHARE``，与 ``FOR UPDATE`` 互斥。
      所以检查期间不会有新的引用悄悄写进来；按 id 排序避免反向加锁。

    锁整年而不是只锁一棵子树：``subject`` 表一年最多几百行，换来的确定性
    比逐节点加锁高得多。
    """
    wanted = sorted({int(year) for year in years})
    if not wanted:
        return []
    db.execute(
        select(Period.id)
        .where(Period.book_id == book_id, Period.year.in_(wanted))
        .order_by(Period.ord)
        .with_for_update(read=True)
    ).all()
    return list(db.execute(
        select(Subject)
        .where(Subject.book_id == book_id, Subject.year.in_(wanted))
        .order_by(Subject.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars().all())


def lock_subject_year(db: Session, book_id: int, year: int) -> list[Subject]:
    return lock_subject_years(db, book_id, [year])


def check_parent(db: Session, book: Book, parent_id: Optional[int],
                 self_id: Optional[int], year: int) -> Optional[Subject]:
    """要挂的父节点必须属于本账套、同一张年度科目表，且不能构成环。"""
    if not parent_id:
        return None
    if self_id is not None and parent_id == self_id:
        raise SubjectWriteError("上级科目不能是它自己")
    parent = db.get(Subject, parent_id)
    if parent is None:
        raise SubjectWriteError("上级科目不存在")
    if parent.book_id != book.id:
        raise SubjectWriteError("上级科目不存在（它不属于当前账套）")
    if parent.year != year:
        raise SubjectWriteError(
            f"上级科目不存在（它属于 {parent.year} 年科目表，当前操作的是 {year} 年，"
            f"两张表不是同一份）。请把年度切到 {parent.year} 年再新建。")
    if self_id is not None and parent_id in descendant_ids(db, self_id):
        raise SubjectWriteError("上级科目不能是它自己的下级（会形成循环）")
    return parent


def _reject_carry_forward(code: str, name: str, category: str) -> None:
    """「结转科目」标记只许落在损益类科目上（审计 P1-1）。"""
    raise SubjectWriteError(
        f"只有损益类科目可以参与月末结转：{code} {name} 是"
        f"{_CATEGORY_LABELS.get(category, category)}，不能标成「结转科目」。"
        f"标错了的话，月末结转会把它的余额整体搬进「本年利润」——"
        f"钱凭空消失，而借贷仍然平衡，系统自检查不出来。"
        f"如果它确实是损益类科目，请先把科目类别改成「损益类」再勾选。",
        422,
    )


# --------------------------------------------------------------------- 余额


def _own_entries_count(db: Session, subject_id: int) -> int:
    return db.scalar(
        select(func.count()).select_from(Entry).where(Entry.subject_id == subject_id)
    ) or 0


def _unexplained_openings(
    db: Session, subject: Subject
) -> list[tuple[str, Decimal, Decimal]]:
    """该科目自己那份、下级没有替它解释掉的期初余额。

    父科目身上的期初快照通常是**子树汇总快照**，不是它自己的一笔余额；
    真正要拦的是 ``自身快照 − Σ下级自身快照`` 不为 0 的期间。
    """
    own_rows = db.execute(
        select(PeriodOpening.period_id, PeriodOpening.amount, Period.year, Period.month)
        .join(Period, Period.id == PeriodOpening.period_id)
        .where(PeriodOpening.subject_id == subject.id)
    ).all()
    if not own_rows:
        return []

    child_ids = list(db.scalars(
        select(Subject.id).where(Subject.parent_id == subject.id)
    ).all())
    child_sum: dict[int, Decimal] = {}
    if child_ids:
        for period_id, total in db.execute(
            select(PeriodOpening.period_id, func.sum(PeriodOpening.amount))
            .where(PeriodOpening.subject_id.in_(child_ids))
            .group_by(PeriodOpening.period_id)
        ).all():
            child_sum[period_id] = Decimal(total)

    out: list[tuple[str, Decimal, Decimal]] = []
    for period_id, amount, year, month in own_rows:
        own = Decimal(amount)
        kids = child_sum.get(period_id, Decimal("0"))
        if own - kids != 0:
            out.append((f"{year}-{month:02d}", own, kids))
    return out


def assert_no_own_balance(db: Session, subject: Subject, action: str) -> None:
    """没有自带余额的科目才允许被升格为汇总级（审计 P1-1）。"""
    n_entries = _own_entries_count(db, subject.id)
    gaps = _unexplained_openings(db, subject)
    if not (n_entries or gaps):
        return

    what = []
    if n_entries:
        what.append(f"{n_entries} 条分录")
    if gaps:
        code, own, kids = gaps[0]
        detail = f"{code}：自身 {own}，下级合计 {kids}"
        more = f"（另有 {len(gaps) - 1} 期同样对不上）" if len(gaps) > 1 else ""
        what.append(f"{len(gaps)} 期期初余额与下级对不上（{detail}{more}）")

    raise SubjectWriteError(
        f"{subject.code} {subject.name} 上已经有{'、'.join(what)}，不能{action}。"
        f"它一旦有了下级就不再是末级科目，自己那份余额就会脱离明细口径 —— "
        f"明细账只按末级出账，这笔钱在明细里看不到。"
        f"\n处理办法：先新建一个末级科目（先不要挂在它下面），把这些分录逐条改挂到"
        f"新科目上、期初余额也重新录到新科目上；余额下沉之后再{action}。"
        f"如果只是想停用这个科目，那用「停用」即可 —— 停用不影响历史统计与年度结转。"
    )


def _recompute_subtree(db: Session, book_id: int, root_id: int, year: int,
                       subjects: Optional[list[Subject]] = None) -> None:
    """从 root_id 起递归重算整棵子树的 level 与 is_leaf（审计 P3-01 / P1-01）。

    **整年科目一次取齐，不在 BFS 里逐个 ``db.get``。** 一棵三百节点的子树
    就是三百次主键往返，而父子关系本来就要把这一年的科目表整份读一遍才算得
    出来。

    等价性：调用点传进来的 ``root_id`` 正好是刚改过父级的那个科目，
    遍历的又是**它自己的下级** —— 它自己挂在谁下面不参与这一趟计算，
    所以「父子表按会话里的新值建还是按库里的旧值建」结果相同
    （``db.scalars`` 返回的是 identity map 里的同一个对象，读到的是新值）。
    """
    rows = subjects if subjects is not None else db.scalars(select(Subject).where(
        Subject.book_id == book_id, Subject.year == year)).all()
    by_id = {subject.id: subject for subject in rows}
    children: dict[int, list[int]] = {}
    for subject in rows:
        if subject.parent_id is not None:
            children.setdefault(subject.parent_id, []).append(subject.id)

    root = by_id.get(root_id)
    if root is None:
        return
    queue: list[tuple[int, int]] = [(root_id, root.level)]
    while queue:
        subject_id, level = queue.pop(0)
        kids = children.get(subject_id, [])
        subject = by_id.get(subject_id)
        if subject is None:
            continue
        if subject.level != level:
            subject.level = level
        is_leaf = not kids
        if subject.is_leaf != is_leaf:
            subject.is_leaf = is_leaf
        queue.extend((kid, level + 1) for kid in kids)


def _sync_leaf_flags(db: Session, old_parent_id: Optional[int],
                     new_parent_id: Optional[int]) -> None:
    """改父 / 删子之后，把新旧两个父节点的 is_leaf 重新算一遍。"""
    parent_ids = sorted({pid for pid in (old_parent_id, new_parent_id)
                         if pid is not None})
    if not parent_ids:
        return
    # 会话是 autoflush=False：刚改的 parent_id 还没落库，先 flush 再判。
    db.flush()
    parents_with_children = set(db.scalars(
        select(Subject.parent_id)
        .where(Subject.parent_id.in_(parent_ids))
        .distinct()
    ).all())
    for pid in parent_ids:
        parent = db.get(Subject, pid)
        is_leaf = pid not in parents_with_children
        if parent is not None and parent.is_leaf != is_leaf:
            parent.is_leaf = is_leaf


def _recompute_root_leaf_flags(db: Session, book_id: int, year: int) -> None:
    """重算树根的 is_leaf（删掉根的直接下级时用）。"""
    db.flush()
    roots = db.scalars(select(Subject).where(
        Subject.book_id == book_id, Subject.year == year,
        Subject.parent_id.is_(None))).all()
    if not roots:
        return
    parent_with_children = set(db.scalars(
        select(Subject.parent_id)
        .where(Subject.parent_id == any_([int(root.id) for root in roots]))
        .distinct()
    ).all())
    for root in roots:
        is_leaf = root.id not in parent_with_children
        if root.is_leaf != is_leaf:
            root.is_leaf = is_leaf


# --------------------------------------------------------------------- 判据


def _subject_reference_counts(
    db: Session, subject: Subject, *, include_delete: bool, include_code: bool,
) -> dict:
    """删除 / 改码判据所需的标量引用统计，一次查询算齐。

    两个判据在 ``subject_facts`` 里总是同时需要；拆成两组查询只是多一次
    往返。单独调用某个判据时仍只选它自己的列，不额外扫描另一组表。
    """
    def count(model, *conditions):
        return select(func.count()).select_from(model).where(*conditions).scalar_subquery()

    subject_id = subject.id
    columns = []
    if include_delete:
        columns.extend((
            count(Subject, Subject.parent_id == subject_id).label("child_count"),
            count(Entry, Entry.subject_id == subject_id).label("entry_count"),
            count(PeriodOpening, PeriodOpening.subject_id == subject_id).label(
                "opening_count"),
            count(InvoiceConfig, or_(
                InvoiceConfig.output_tax_subject_id == subject_id,
                InvoiceConfig.input_credit_subject_id == subject_id,
                InvoiceConfig.output_debit_subject_id == subject_id,
                InvoiceConfig.input_fallback_subject_id == subject_id,
                InvoiceConfig.output_fallback_subject_id == subject_id,
            )).label("invoice_config_count"),
            count(InvoiceRule, InvoiceRule.subject_id == subject_id).label(
                "invoice_rule_count"),
            count(BankStatement,
                  BankStatement.account_subject_id == subject_id).label(
                "bank_statement_count"),
            count(BankStatementRule,
                  BankStatementRule.subject_id == subject_id).label(
                "bank_statement_rule_count"),
            count(BankStatementRowSubject,
                  BankStatementRowSubject.subject_id == subject_id).label(
                "bank_statement_row_subject_count"),
        ))
    if include_code:
        code = subject.code
        if not include_delete:
            columns.append(
                count(Subject, Subject.parent_id == subject_id).label("child_count"))
        columns.extend((
            count(Subject,
                  Subject.book_id == subject.book_id,
                  Subject.code == code,
                  Subject.year != subject.year).label("peer_count"),
            count(TaxdeclAccountSetting,
                  TaxdeclAccountSetting.book_id == subject.book_id,
                  TaxdeclAccountSetting.subject_code == code,
                  TaxdeclAccountSetting.year.in_((0, subject.year))).label(
                "tax_count"),
            count(BankStatementRule,
                  BankStatementRule.book_id == subject.book_id,
                  BankStatementRule.account_subject_code == code).label(
                "bank_rule_count"),
            count(SharedCardMember,
                  SharedCardMember.book_id == subject.book_id,
                  or_(SharedCardMember.subject_code == code,
                      SharedCardMember.counterparty_code == code)).label(
                "member_count"),
            count(PeriodicAmortPlan,
                  PeriodicAmortPlan.book_id == subject.book_id,
                  or_(PeriodicAmortPlan.debit_code == code,
                      PeriodicAmortPlan.credit_code == code)).label("plan_count"),
            select(BookYear.profit_subject_code)
            .where(BookYear.book_id == subject.book_id,
                   BookYear.year == subject.year)
            .limit(1)
            .scalar_subquery()
            .label("profit_subject_code"),
            select(BookYear.retained_subject_code)
            .where(BookYear.book_id == subject.book_id,
                   BookYear.year == subject.year)
            .limit(1)
            .scalar_subquery()
            .label("retained_subject_code"),
        ))
    if not columns:
        return {}
    row = db.execute(select(*columns)).mappings().one()
    return {
        key: value if key.endswith("_code") else int(value or 0)
        for key, value in row.items()
    }


def _scope_posted_voucher_exists(db: Session, subject: Subject,
                                 scope_ids: set[int]) -> bool:
    """本科目年度、整棵子树内是否存在 POSTED 凭证。

    **存在性，不按净额**：冲销后净额为 0、零金额分录都仍然算「有已记账凭证」。
    这里刻意不加 ``entry.amount <> 0``，与 ``fn_subject_guard`` 同口径。
    """
    return db.scalar(
        select(Entry.id)
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Period, and_(Period.book_id == Entry.book_id,
                           Period.ord == Entry.period_ord))
        .where(Entry.book_id == subject.book_id,
               Entry.subject_id.in_(scope_ids),
               Period.year == subject.year,
               Voucher.status == "POSTED")
        .limit(1)
    ) is not None


def _scope_balances(db: Session, subject: Subject,
                    scope_ids: set[int]) -> dict[int, Decimal]:
    """目标科目及各级下级的已记账余额（含期初，不含未记账凭证）。

    复用账簿引擎，口径与总账/科目余额表一致；逐科目检查，不能把不同下级
    正负相抵后的 0 当成「整棵子树无余额」。
    """
    last_ord = db.scalar(
        select(func.max(Period.ord)).where(
            Period.book_id == subject.book_id, Period.year == subject.year)
    )
    if last_ord is None:
        return {sid: Decimal("0") for sid in scope_ids}
    engine = LedgerEngine.for_ledger(db, subject.book_id)
    figures = engine.compute(sorted(scope_ids), last_ord)
    return {sid: figures[sid].closing for sid in scope_ids if sid in figures}


def subject_facts(db: Session, subject: Subject) -> dict:
    """MCP 策略与预览要用的权威判据（不写库）。

    返回的是服务端从当前数据算出来的事实，不接受调用方自报。执行前应在
    :func:`lock_subject_year` 之后重算一次，余额/引用变了就由提案层判 STALE。

    传入的科目必须已持久化；「尚不存在」的创建预览由调用方自己展示拟建值
    （这里返回一份空判据，不假装它已有余额或引用）。
    """
    if subject.id is None:
        return {
            "snapshot": subject_snapshot(subject),
            "scope_subject_ids": [],
            "balances": {},
            "nonzero_balance_subject_ids": [],
            "has_balance": False,
            "has_nonzero_opening": False,
            "has_posted_entries": False,
            "can_change_code": True,
            "code_blockers": [],
            "code_lock_reasons": [],
            "code_locked_hint": CODE_LOCKED_HINT,
            "delete_blockers": [],
            "can_delete": False,
        }
    scope_ids = subject_scope_ids(db, subject.id)
    balances = _scope_balances(db, subject, scope_ids)
    nonzero_ids = sorted(sid for sid, amount in balances.items() if amount != 0)
    has_posted = _scope_posted_voucher_exists(db, subject, scope_ids)
    # DB 触发器在「没有 POSTED」时用非零期初判余额；这里也带上，
    # 保证两层不会因为期初的极端历史形态给出相反结论。
    has_nonzero_opening = db.scalar(
        select(PeriodOpening.id)
        .join(Period, Period.id == PeriodOpening.period_id)
        .where(PeriodOpening.book_id == subject.book_id,
               PeriodOpening.subject_id.in_(scope_ids),
               Period.year == subject.year,
               PeriodOpening.amount != 0)
        .limit(1)
    ) is not None
    has_balance = bool(nonzero_ids)
    reference_counts = _subject_reference_counts(
        db, subject, include_delete=True, include_code=True)
    delete_blockers = subject_delete_blockers(
        db, subject, counts=reference_counts)
    code_blockers = subject_code_reference_blockers(
        db, subject, counts=reference_counts)
    code_lock_reasons = []
    if has_balance or has_posted or has_nonzero_opening:
        code_lock_reasons.append(CODE_LOCKED_HINT)
    code_lock_reasons.extend(code_blockers)
    return {
        "snapshot": subject_snapshot(subject),
        "scope_subject_ids": sorted(scope_ids),
        "balances": {str(sid): str(amount) for sid, amount in balances.items()},
        "nonzero_balance_subject_ids": nonzero_ids,
        "has_balance": has_balance,
        "has_nonzero_opening": has_nonzero_opening,
        "has_posted_entries": has_posted,
        # 编码守卫还要带上「非零期初」：没有 POSTED 时余额就等于期初，
        # 但极端历史数据里多条期初可能互相抵消；DB 触发器按存在性判，
        # 应用层跟着一起严，两层才不会给出相反结论。
        "can_change_code": not code_lock_reasons,
        "code_blockers": code_blockers,
        "code_lock_reasons": code_lock_reasons,
        "code_locked_hint": CODE_LOCKED_HINT,
        "delete_blockers": delete_blockers,
        "can_delete": not delete_blockers,
    }


def subject_code_reference_blockers(
    db: Session, subject: Subject, *, counts: Optional[dict] = None,
) -> list[str]:
    """改码前要保住的按编码引用。

    凭证、分录、期初等按 ``subject.id`` 保存，改码后自然跟随。这里只列
    「把编码本身当成身份」的配置：它们不会随 ``Subject.code`` 改变，放行
    改码就会在年结、税务比对、报表公式或跨年流水线上留下旧码。

    历史结果与快照（已出报表、流水上传时的账户码、共享卡分配记录）不在此列：
    它们记录的是当时事实，不应被一次改码改写。
    """
    from app.reports.formula import FormulaError, subject_codes

    code = subject.code
    blockers: list[str] = []
    row = counts if counts is not None else _subject_reference_counts(
        db, subject, include_delete=False, include_code=True)

    child_count = int(row["child_count"] or 0)
    if child_count:
        blockers.append(f"{child_count} 个下级科目")

    peer_count = int(row["peer_count"] or 0)
    if peer_count:
        blockers.append(f"{peer_count} 个其他年度的同编码科目")

    if (row["profit_subject_code"] or "").strip() == code:
        blockers.append("本年利润科目设置")
    if (row["retained_subject_code"] or "").strip() == code:
        blockers.append("未分配利润科目设置")

    tax_count = int(row["tax_count"] or 0)
    if tax_count:
        blockers.append(f"{tax_count} 项税务比对科目设置")

    bank_rule_count = int(row["bank_rule_count"] or 0)
    if bank_rule_count:
        blockers.append(f"{bank_rule_count} 条流水科目规则")

    member_count = int(row["member_count"] or 0)
    if member_count:
        blockers.append(f"{member_count} 条共享卡科目配置")

    # 周期记账规则与摊销计划不分年度，按编码在每期执行时现查科目：改码后
    # 旧码要么查不到（执行失败），要么日后被别的科目复用（悄悄记错科目）。
    # 停用的规则同样算 —— 重新启用时就会按旧码执行。
    rule_count = 0
    for entries in db.scalars(
        select(PeriodicRule.entries).where(PeriodicRule.book_id == subject.book_id)
    ).all():
        if any(isinstance(entry, dict) and str(entry.get("code") or "").strip() == code
               for entry in (entries or [])):
            rule_count += 1
    if rule_count:
        blockers.append(f"{rule_count} 条周期记账规则")

    plan_count = int(row["plan_count"] or 0)
    if plan_count:
        blockers.append(f"{plan_count} 条摊销计划")

    report_cells = db.scalars(
        select(ReportCell.formula)
        .join(ReportTemplate, ReportTemplate.id == ReportCell.template_id)
        .where(or_(ReportTemplate.book_id.is_(None),
                   ReportTemplate.book_id == subject.book_id))
    ).all()
    report_count = 0
    for src in report_cells:
        try:
            hit = code in subject_codes(src)
        except FormulaError:
            hit = code in (src or "")
        if hit:
            report_count += 1
    if report_count:
        blockers.append(f"{report_count} 个报表公式")

    return blockers


def subject_delete_blockers(
    db: Session, subject: Subject, *, counts: Optional[dict] = None,
) -> list[str]:
    """物理删除的阻塞对象。不级联删、不清空、不替换引用来凑删除条件。"""
    blockers: list[str] = []
    counts = counts if counts is not None else _subject_reference_counts(
        db, subject, include_delete=True, include_code=False)
    child_count = counts["child_count"]
    if child_count:
        blockers.append(f"{child_count} 个下级科目")
    entry_count = counts["entry_count"]
    if entry_count:
        blockers.append(f"{entry_count} 条凭证分录（含未记账）")
    opening_count = counts["opening_count"]
    if opening_count:
        blockers.append(f"{opening_count} 期期初余额")

    labels = {
        "invoice_config_count": "份发票配置",
        "invoice_rule_count": "条发票科目规则",
        "bank_statement_count": "份资金线对账单",
        "bank_statement_rule_count": "条流水科目规则",
        "bank_statement_row_subject_count": "条流水对方科目",
    }
    for key, suffix in labels.items():
        if counts[key]:
            blockers.append(f"{counts[key]} {suffix}")
    return blockers


# --------------------------------------------------------------------- 写路径


def create_subject(
    db: Session, *, book: Book, year: int, code: str, name: str, category: str,
    direction: str = "DEBIT", parent_id: Optional[int] = None,
    carry_forward: bool = False, sort_no: int = 0, qty_calc: bool = False,
    aux_calc: bool = False, fx_calc: bool = False, user=None,
    commit: bool = True,
) -> Subject:
    """在某个年度的科目表里新建科目。``commit=False`` 供 MCP 外层事务使用。"""
    lock_subject_year(db, book.id, year)
    code = normalize_code(code)

    exists = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == year, Subject.code == code))
    if exists:
        raise SubjectWriteError(f"科目编码已存在: {code}")

    parent = check_parent(db, book, parent_id, self_id=None, year=year)
    if parent is not None:
        assert_no_own_balance(db, parent, action=f"在它下面新建子科目 {code}")
    # 编码必须与父级/层级对得上（用户 2026-11-23 报的错挂就是从这儿漏过去的）
    assert_code_matches_parent(code, parent, code_rule_of(db, book, year))

    if carry_forward and category != "PROFIT":
        _reject_carry_forward(code, name, category)

    s = Subject(
        book_id=book.id, year=year, code=code, name=name,
        category=category, direction=direction, parent_id=parent_id,
        level=(parent.level + 1) if parent else 1,
        # is_leaf 是服务端派生值；carry_forward 由 category 派生（2026-11-10 事故）。
        is_leaf=True, carry_forward=category == "PROFIT",
        qty_calc=qty_calc, aux_calc=aux_calc, fx_calc=fx_calc,
        sort_no=sort_no, active=True, ext_attrs={},
    )
    db.add(s)
    if parent is not None and parent.is_leaf:
        parent.is_leaf = False
    db.flush()
    log(db, action="CREATE_SUBJECT", entity="subject", entity_id=s.id, user=user,
        book_id=book.id,
        detail=f"新增 {year} 年科目 {s.code} {s.name}",
        after=subject_snapshot(s))
    if commit:
        db.commit()
        db.refresh(s)
    else:
        db.flush()
    return s


def update_subject(
    db: Session, *, book: Book, subject_id: int, changes: dict, user=None,
    commit: bool = True,
) -> Subject:
    """修改科目。编码、类别/方向、父级的业务禁令与 Web 老行为一致。"""
    if "code" in (changes or {}):
        lock_subject_code_configuration(db, int(book.id))
    s = db.get(Subject, subject_id)
    if s is None or s.book_id != book.id:
        raise SubjectWriteError("科目不存在", 404)
    year_subjects = lock_subject_year(db, book.id, s.year)
    db.refresh(s)
    before = subject_snapshot(s)
    was_active = s.active

    changes = {
        field: value for field, value in (changes or {}).items()
        if value is not None or field == "parent_id"
    }
    if "code" in changes:
        changes["code"] = normalize_code(changes["code"])
    if "name" in changes:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            raise SubjectWriteError("科目名称不能为空")
    changed = {
        field: value for field, value in changes.items()
        if field != "is_leaf" and getattr(s, field) != value
    }
    if not changed:
        return s

    new_category = changes.get("category", s.category)
    new_carry = changes.get("carry_forward", s.carry_forward)
    if "carry_forward" in changes and changes["carry_forward"] and new_category != "PROFIT":
        _reject_carry_forward(s.code, s.name, new_category)
    if "category" in changes and new_category != "PROFIT" and new_carry:
        _reject_carry_forward(s.code, s.name, new_category)

    if "code" in changed:
        # 余额与 POSTED 判据由数据库触发器同库守住；按编码保存的配置只在
        # 服务层能识别，统一由 subject_facts 汇总，API 与 MCP 不能各判一套。
        facts = subject_facts(db, s)
        if not facts["can_change_code"]:
            raise SubjectWriteError(
                f"科目 {s.code} 不能修改编码：" +
                "；".join(facts["code_lock_reasons"]))

    if any(field in changed for field in ("direction", "category")):
        scope_ids = subject_scope_ids(db, subject_id)
        used = db.scalar(
            select(Entry.id).where(Entry.subject_id.in_(scope_ids)).limit(1)
        ) is not None
        has_opening = db.scalar(
            select(PeriodOpening.id)
            .where(
                PeriodOpening.subject_id.in_(scope_ids),
                PeriodOpening.amount != 0,
            )
            .limit(1)
        ) is not None
        if used or has_opening:
            raise SubjectWriteError(
                "科目或其下级已被凭证使用、已有非零期初，不能修改类别 / 余额方向"
            )

    if "code" in changed:
        duplicate = db.scalar(select(Subject.id).where(
            Subject.book_id == book.id, Subject.year == s.year,
            Subject.code == changes["code"],
            Subject.id != subject_id).limit(1))
        if duplicate is not None:
            raise SubjectWriteError(f"科目编码已存在: {changes['code']}")

    # 编码与父级必须对得上。**「改编码」与「改父级」是同一件事的两面**：
    # 改父级不改编码，编码说的就是另一个父级；改编码不改父级，编码就跟父级
    # 对不上；两者一起改，也得彼此对得上。
    #
    # 放在改父级那段**之前**：校验不过就整笔拒绝，账上不留改了一半的样子。
    final_code = changes.get("code", s.code)
    final_parent_id = changes.get("parent_id", s.parent_id)
    if final_code != s.code or final_parent_id != s.parent_id:
        final_parent = check_parent(db, book, final_parent_id, self_id=subject_id,
                                    year=s.year)
        assert_code_matches_parent(final_code, final_parent,
                                   code_rule_of(db, book, s.year))

    if "parent_id" in changed:
        parent = check_parent(db, book, changes["parent_id"], self_id=subject_id,
                              year=s.year)
        if parent is not None:
            assert_no_own_balance(db, parent, action=f"在它下面挂子科目 {s.code}")
        if changes["parent_id"] is not None and s.is_leaf:
            assert_no_own_balance(
                db, s, action=f"改挂到上级科目 {parent.code}" if parent else "改挂到上级科目")
        old_parent_id = s.parent_id
        s.parent_id = changes["parent_id"]
        s.level = (parent.level + 1) if parent else 1
        _recompute_subtree(db, book.id, subject_id, s.year,
                           subjects=year_subjects)
        _sync_leaf_flags(db, old_parent_id, changes["parent_id"])

    for field in ("code", "name", "category", "direction", "carry_forward", "sort_no",
                  "qty_calc", "aux_calc", "fx_calc"):
        if field in changed:
            setattr(s, field, changes[field])
    if "active" in changed:
        s.active = changes["active"]
    db.flush()

    verb = "停用" if (was_active and not s.active) else (
        "启用" if (not was_active and s.active) else "修改")
    log(db, action="UPDATE_SUBJECT", entity="subject", entity_id=s.id, user=user,
        book_id=book.id,
        detail=f"{verb}科目 {s.code} {s.name}"
               + (f"（active {was_active} → {s.active}）" if was_active != s.active else ""),
        before=before, after=subject_snapshot(s))
    if commit:
        db.commit()
        db.refresh(s)
    else:
        db.flush()
    return s


def delete_subject(
    db: Session, *, book: Book, subject_id: int, user=None, commit: bool = True,
) -> None:
    """物理删除科目。无余额、无本年 POSTED 凭证、无任何真实引用才放行。"""
    s = db.get(Subject, subject_id)
    if s is None or s.book_id != book.id:
        raise SubjectWriteError("科目不存在", 404)
    lock_subject_year(db, book.id, s.year)
    db.refresh(s)

    blockers = subject_delete_blockers(db, s)
    if blockers:
        raise SubjectWriteError(
            f"科目 {s.code} {s.name} 仍被引用，不能删除：{'、'.join(blockers)}。"
            f"可改为停用（停用不影响历史统计与年度结转）")

    before = subject_snapshot(s)
    log(db, action="DELETE_SUBJECT", entity="subject", entity_id=subject_id,
        user=user, book_id=book.id,
        detail=f"删除科目 {s.code} {s.name}", before=before)
    old_parent_id = s.parent_id
    year = s.year
    db.delete(s)
    db.flush()
    if old_parent_id is None:
        _recompute_root_leaf_flags(db, book.id, year)
    else:
        _sync_leaf_flags(db, old_parent_id, None)
    if commit:
        db.commit()
    else:
        db.flush()
