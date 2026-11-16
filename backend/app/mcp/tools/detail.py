"""MCP 明细类工具：凭证检索、最近付款、期间支付核对、科目余额。

**这一块为什么存在。**
外部 agent 要回答的是「最近一笔租金是什么时候付出去的」「这个月电费付了
没有」这类问题，而这三个答案都落在这四个工具上：

* ``search_vouchers`` —— 兜底的凭证明细检索（「这个账套里发生了什么」）；
* ``latest_payment`` —— 「最近一次**真的**付出去」是什么时候；
* ``check_period_payments`` —— 「这个月付了没有」；
* ``ledger_balance`` —— 科目余额（与界面同一份实现）。

**最容易答错的一件事：「钱到底付出去没有」。**
系统里**没有银行流水表、没有收付款单据表**（见计划 §2.2），所以「付出去」
是**推导**出来的。推导的依据必须是**对方科目的编码前缀**，不是「这条分录
落在借方还是贷方」—— 于是有四种状态必须分得开：

======================  ====================================================
状态                    判据
======================  ====================================================
已付                    费用科目借方 + **现金类**对方（1001/1002/1012）
仅计提未付              费用科目借方 + **负债类**对方（2202 应付账款等）
有凭证但未记账          ``voucher.status == "UNPOSTED"``
本期无记录              该期间该科目一条相关凭证都没有
======================  ====================================================

现金类科目的判据是**编码前缀**（``accounting/organize.CASH_SUBJECT_PREFIXES``），
不是科目类别、也不是分录方向；「收入方」则按**顶层科目名白名单**
（收入/收益/补偿）判定。这两套判据都在 ``app/mcp/caliber.py`` 里，本模块
只调用、不重写。

**口径不重写。**
余额委托 ``ledger/queries.balance_sheet_of_accounts``（与界面同一份实现），
凭证检索委托 ``accounting/vouchers.query_vouchers``，收付判定委托
``accounting/organize.cash_flow_kind``，金额与红字处理委托
``accounting.vouchers.side_totals``（按列求和、负数照减）。本模块**不写第二套聚合** —— 本仓审计
第 7.3 节记过的「导出与页面显示对不上」，根子就是同一个口径有了两份实现。

**为什么本模块不写 ``from __future__ import annotations``。**
MCP SDK 解析工具注解时用的是装饰器所在模块（``tools/base.py``）的全局命名
空间；注解一旦变成字符串，那个命名空间里就没有本模块的类型，工具注册不上。
"""
from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Iterable, Optional, Union

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import and_, func, not_, or_, select

from app.accounting.organize import carry_forward_clause, is_carry_forward
from app.accounting.vouchers import query_vouchers, side_totals, version_token
from app.accounting.years import subjects_of
from app.bankstatement import fundline
from app.bankstatement.caliber import CASH_SUBJECT_PREFIXES
from app.core.config import settings
from app.core.voucher_no import seq_of
from app.ledger.queries import (
    balance_sheet_of_accounts,
    filter_balance_rows,
    subjects_for_periods,
)
from app.models import BankStatement, Entry, Period, Subject, Voucher

from app.mcp.caliber import (
    CATEGORY_CN,
    all_periods,
    build_income_lookup,
    cash_flow_kind_of,
    check_enum,
    check_range,
    clamp_page,
    clamp_page_size,
    current_period,
    find_period_by_code,
    is_cash_code,
    iso,
    match_keyword,
    money_str,
    money_value,
    parse_date,
    resolve_year,
)
from app.mcp.coverage import coverage_note, voucher_coverage
from app.mcp.auth import accessible_books
from app.mcp.errors import McpBadRequest, McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError
from app.mcp.schemas import (
    CheckPeriodPaymentsResult,
    FundLineResult,
    FundSourceListResult,
    LatestPaymentResult,
    LedgerBalanceResult,
    SearchVouchersResult,
)
from app.mcp.tools.base import (
    BookId,
    IncludeUnposted,
    LooseText,
    Page,
    PageSize,
    PeriodCode,
    SubjectId,
    SubjectKeyword,
    Year,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    require_book,
)

# --------------------------------------------------------------------- 常量

#: 多科目合并时一次最多取多少张凭证。
#:
#: 合并的实现是「按科目分别调 query_vouchers，再在 Python 里并起来」，所以
#: 一次要把某个科目在区间内的**全部**凭证拉进来才能算准去重后的总数。这个
#: 上限是那道闸：超过它就要求 agent 缩小日期范围，而不是让它把整本账拉走。
#:
#: **实际生效值是 ``settings.mcp_max_merge_vouchers``**（默认 2000，与这里
#: 一致）。这个常量只作为兜底默认值 —— 配置才是唯一的口径来源。
MERGE_FETCH_LIMIT = 2000

#: 一个关键词最多允许命中多少个科目（含跨年度）。
#:
#: 命中的科目越多，要跑的查询越多（每个科目一次 ``query_vouchers``）。
#: 真要一次看几十个科目，agent 应该改用 ``subject_id`` 精确指定 —— 这条闸
#: 逼它把话说清楚，而不是让它悄悄截断。
#:
#: **实际生效值是 ``settings.mcp_max_subjects``**（默认 60）。这条闸**同时**
#: 约束显式传入的 ``subject_ids`` —— 以前它只管关键词路径，显式传 id 是条
#: 没有闸的路（审查 H-03）。
MAX_SUBJECTS = 60

#: ``ledger_balance(group_by_period=true)`` 一次最多展开多少期。
#:
#: 逐期展开是**逐期重算**的（每期都过一次余额引擎），期数一多就慢；
#: 而且「我要这个科目每月多少」通常一年就够。两年（24 期）是上限，
#: 再长请用 ``from_period_code`` 分段。
MAX_PERIOD_EXPAND = 24


def _max_subjects() -> int:
    """单次调用允许的科目个数上限（配置为准）。"""
    return max(1, int(getattr(settings, "mcp_max_subjects", MAX_SUBJECTS)))


def _max_merge_vouchers() -> int:
    """多科目合并集的总张数上限（配置为准）。"""
    return max(1, int(getattr(settings, "mcp_max_merge_vouchers", MERGE_FETCH_LIMIT)))

#: ``alternatives[]`` 最多回多少条候选。
MAX_ALTERNATIVES = 10

#: 「计提未付」的对方科目类别：**负债类**（2202 应付账款、2203 预收账款…）。
#:
#: **按类别判，不按编码判。** 真实账套的编码可以是用友那套（完全不同的
#: 编号体系），硬编码「2202」换个账套就失效（计划 §2.2 的结论）。负债类
#: 才是「钱还欠着」这件事的本质。
ACCRUAL_CATEGORY = "LIABILITY"

#: 一条候选记录的状态。**这四个就是「钱到底付出去没有」的答案空间。**
KIND_PAID = "PAID"            # 已付：费用借方 + 现金类对方
KIND_ACCRUED = "ACCRUED"      # 仅计提未付：对方是负债类科目
KIND_RECEIVED = "RECEIVED"    # 收到钱：收入贷方 + 现金类对方
KIND_OTHER = "OTHER"          # 其它往来（对方既不碰现金也不是负债类）

_KIND_CN = {
    KIND_PAID: "已付",
    KIND_ACCRUED: "仅计提未付",
    KIND_RECEIVED: "已收款",
    KIND_OTHER: "其它往来",
}


# --------------------------------------------------------------------- 描述

_DESC_SEARCH = (
    "检索账套里的凭证。可按年度、科目、关键字、日期区间、金额区间筛选，"
    "结果分页返回（带过滤后的总条数）。"
    "**默认已记账与未记账凭证都读**（当期通常还没结账，未记账凭证是常态；"
    "每张凭证都带 status 标明记账状态）；要只看已记账请传 include_unposted=false。"
    "status 不传时按 include_unposted 决定，显式传了以你传的为准。"
    "默认只返回凭证头和合计；要逐条分录请传 include_entries=true。"
    "注意：keyword 只搜凭证号、备注与分录摘要，**不搜科目名**（找科目请用 "
    "find_subjects）；min_amount/max_amount 筛的是**单条分录**金额，不是整张"
    "凭证合计。"
    "**一次只查一个会计年度**：显式的 date_from/date_to 超出该年度窗口会直接"
    "报错（不会被悄悄夹窄），跨年请按 year 分段查。"
    "group_by 的分组**默认按 |净额| 降序取前 group_limit 组（默认 50）**，"
    "group_total 与 group_totals 仍是全部分组的数，翻页用 group_page。"
    "每一张凭证都带 `version`（乐观锁令牌）与 `attachments`（附单据张数）："
    "要**修改**一张未记账凭证时，先用 status=UNPOSTED 配 include_entries=true "
    "把它查全，再把 `version` 原样带进提案的 expected_version。"
)

_DESC_LATEST_PAYMENT = (
    "查「最近一次**真的**付出去」是什么时候：按科目（名称关键字或科目 id）"
    "找最近的一笔与现金类科目对上的凭证，并区分「已付 / 仅计提未付 / 有凭证"
    "但未记账 / 没有记录」四种状态。现金类科目按编码前缀判定（1001 库存现金、"
    "1002 银行存款、1012 其他货币资金）。命中多个科目时借方与贷方两侧都会给出"
    "候选，便于区分「付出去的租金」与「收到的租金」。"
    "matched_summaries 给出命中分录**实际记的摘要**（复合科目里混了什么一目"
    "了然，服务端不替你拆分）；关键字没命中任何科目时 nearby_subjects 给出"
    "名字接近的科目。"
    "默认未记账的付款候选也会列出来（带 status 标记），但「已付」的结论仍只按"
    "**已记账**凭证算；只看已记账请传 include_unposted=false。"
)

_DESC_CHECK_PERIOD = (
    "核对某个会计期间某个科目**付了没有**。返回 paid（已付）、"
    "accrued_only（仅计提未付）、unposted_only（有凭证但未记账）三个互斥的"
    "结论标志，并给出已付金额与已付日期。对方是现金类科目（1001/1002/1012）"
    "才算真付出去；对方是应付账款等负债类科目只是计提，钱还没出去。"
    "matched_summaries 给出命中分录**实际记的摘要**（服务端不替你拆分复合"
    "科目）；关键字没命中任何科目时 nearby_subjects 给出名字接近的科目。"
    "未记账的凭证默认也会列在 records[] 里（带 status 标记），但「已付」的"
    "结论只按**已记账**凭证算；只看已记账请传 include_unposted=false。"
)

_DESC_BALANCE = (
    "科目余额表。与界面上的「科目余额表」是**同一份实现**（"
    "ledger/queries.balance_sheet_of_accounts），所以同一期间的同一行数字"
    "必然一致。side 是期末余额所在的借贷方（借/贷/平），按**符号**判定，"
    "不是按科目自然方向反推。"
    "group_by_period=true 时 period_rows 给出窗口内**每一期**的期初/借方/"
    "贷方/期末（余额带符号），回答「这个科目每个月进出多少」不用再按 12 次"
    "单期查询拼。"
    "默认**含未记账凭证**（与界面上余额表的默认开关一致）；只看已记账请传 "
    "include_unposted=false。"
)


# --------------------------------------------------------------------- 小工具


def _money_param(value, name: str) -> Optional[Decimal]:
    """入参里的金额 → ``Decimal``。

    ``Decimal("abc")`` 抛的是 ``InvalidOperation``（不是 ``ValueError``），
    不接住的话会一路走到 500，agent 只看到「内部错误」。
    """
    if value in (None, ""):
        return None
    try:
        return money_value(value)
    except (InvalidOperation, ArithmeticError, ValueError):
        raise McpBadRequest(f"{name} 不是合法金额：{value!r}") from None


def _status_filter(status: Optional[str], include_unposted: bool) -> Optional[str]:
    """把 ``status`` 与 ``include_unposted`` 合成一个查询过滤。

    **显式传了 ``status`` 就以它为准；不传才由 ``include_unposted`` 决定。**
    ``include_unposted`` 默认 true，所以不传 status 的默认查询是「已记账 +
    未记账」——当期还没结账，未记账凭证是常态，一次调用就该拿全；只看已记账
    传 ``include_unposted=false`` 或 ``status=POSTED``。

    ``query_vouchers`` 自己**不带**状态过滤（传 ``None`` 就是全都要），
    所以工具层必须显式给 —— 否则「只看已记账」这条口径（``include_unposted``
    为 false 时）在第一层就漏了，agent 会把未记账的凭证当成已入账的事实。
    """
    if status is None or not str(status).strip():
        return None if include_unposted else "POSTED"
    value = str(status).strip().upper()
    if value == "ALL":
        return None
    if value not in ("POSTED", "UNPOSTED"):
        raise McpBadRequest(
            "status 只能是 POSTED（已记账）/ UNPOSTED（未记账）/ ALL")
    return value


def _status_given(status: Optional[str]) -> bool:
    """调用方有没有**显式**传 ``status``（空串算没传，与 ``_status_filter`` 同判据）。"""
    return status is not None and bool(str(status).strip())


def _subject_map(db, subject_ids) -> dict[int, Subject]:
    """科目 id → 科目。

    **一次查完，不逐条懒加载。** 分录的 ``subject`` 关系是 lazy 的，逐条读
    会变成「每条分录一次查询」—— 一页 200 张凭证就是上千次往返。这里先把
    需要的科目捞进 identity map，后面的 ``entry.subject`` 就都是内存命中。
    """
    ids = {int(s) for s in subject_ids if s is not None}
    if not ids:
        return {}
    rows = db.scalars(select(Subject).where(Subject.id.in_(ids))).all()
    return {s.id: s for s in rows}


def _period_map(db, period_ids) -> dict[int, Period]:
    """期间 id → 期间（同样是一次查完，不逐条懒加载）。"""
    ids = {int(p) for p in period_ids if p is not None}
    if not ids:
        return {}
    rows = db.scalars(select(Period).where(Period.id.in_(ids))).all()
    return {p.id: p for p in rows}


def _cross_year_subject_error(subject: Subject, expected: Iterable[int]) -> McpBadRequest:
    """「科目 id 属于别的年度科目表」⇒ 一条**结构化 400**。

    **为什么是报错，不是空结果。** 科目表每个会计年度各有一份（迁移 0032），
    同一个编码在两个年度是两个 id、两个行。拿错年度的 id 去查，**匹配不到
    任何分录** —— 不报错，只是返回空。

    而「空」是最坏的一种答法：agent 会把它读成「那一年没有这笔业务」，
    然后把这个结论告诉老板。计划 §5.3 要求这里回 400 并说明「两份科目表，
    请指定 year」—— 让 agent 知道是**自己传错了 id**，它才能换个年度重取。

    所以：**凡是工具已经确定了「本次查的是哪一年/哪一期」，而调用方给的
    科目 id 来自别的年度，就是调用方的错**，直接指出来。
    """
    years = sorted({int(y) for y in expected})
    scope = "、".join(str(y) for y in years)
    return McpBadRequest(
        f"科目 {subject.id}（{subject.code} {subject.name}）属于 {subject.year} "
        f"年度科目表，与本次查询的 {scope} 年度不是同一份 —— 每个会计年度各有一份"
        "科目表，同一编码在两个年度是两个 id。请按本次查询的年度重新取科目"
        f"（find_subjects 的 year={scope}）。")


def _subject_ref(subject: Optional[Subject]) -> Optional[dict]:
    """科目的出参形状（紧凑版）。"""
    if subject is None:
        return None
    return {
        "id": subject.id,
        "code": subject.code,
        "name": subject.name,
        "category": subject.category,
        "direction": subject.direction,
    }


def _no_seq(voucher_no: str) -> int:
    """凭证号里的序号，按整数排序用。

    与 ``accounting/vouchers._no_seq`` 同一套判据：抠出**尾部**数字，抠不出
    给 -1（排最前）。按字符串比会踩 ``"记100" < "记099"`` 的坑（字典序），
    而凭证号恰恰是补零的。

    判据本身在 ``app.core.voucher_no``（全系统唯一出处）——
    这里原来自己写了一份 ``re.search``，两处各抠一次早晚分道扬镳。
    """
    return seq_of(voucher_no)


def _sort_key(voucher: Voucher, period_ord: int, sort: str):
    """合并多科目结果时的排序键。

    **与 ``accounting/vouchers._apply_sort`` 同一套键。** 凭证号排序先按
    期间（``记001`` 与 ``记012`` 分属不同月，跨月比大小没意义），再按号段
    数字，最后按 id 兜底；日期排序则直接比日期。
    """
    seq = _no_seq(voucher.voucher_no)
    if sort == "no_asc":
        return (period_ord, seq, voucher.id)
    if sort == "no_desc":
        return (-period_ord, -seq, -voucher.id)
    if sort == "date_asc":
        return (voucher.voucher_date.toordinal(), seq, voucher.id)
    return (-voucher.voucher_date.toordinal(), -seq, -voucher.id)


def _query_by_subjects(db, book_id, subject_ids, *, from_period, to_period,
                       date_from, date_to, status, keyword, min_amount,
                       max_amount, sort, exclude_carry_forward=False):
    """取「含这些科目中任意一个」的凭证（去重后的并集）。

    **为什么不自己写一条 ``Entry.subject_id IN (...)`` 的查询。**
    ``query_vouchers`` 的过滤语义（状态 / 关键字 / 日期 / 金额 / 排序）是
    全仓的既有口径；照着它再写一遍 SQL 等于给同一个口径造第二份实现 ——
    那正是本仓审计第 7.3 节记过的病根。所以这里改成**按科目分别调它，
    再在 Python 里并起来**：过滤口径 100% 来自既有实现，合并只是集合并集，
    不涉及任何会计口径。

    代价是要把每个科目的结果整份取回来（去重后的总数才算得准），所以有
    ``settings.mcp_max_merge_vouchers`` 那道闸。

    **那道闸现在是「总量闸」，不是「每个科目各一份」。** 以前每个科目都能
    单独取满 2000 张，全部驻留进同一个 ``merged`` 字典 —— 传 60 个科目就是
    12 万张凭证（还带着全部分录的对象图）一次性进内存，一次调用就能把进程
    拖垮。现在：**合并集累计超过上限就报错**，并且错误信息会分清是
    「单个科目就超了」还是「合并起来超了」—— 两者的处置不一样。

    ``exclude_carry_forward`` **原样传给 ``query_vouchers``**：剔除要发生
    在每一条子查询的计数与分页之前，合并之后再剔就晚了（合并的基数是
    未剔除的）。
    """
    limit = _max_merge_vouchers()
    merged: dict[int, Voucher] = {}
    for subject_id in subject_ids:
        rows, total = query_vouchers(
            db, book_id,
            from_period=from_period, to_period=to_period,
            date_from=date_from, date_to=date_to,
            status=status, keyword=keyword,
            min_amount=min_amount, max_amount=max_amount,
            subject_id=subject_id,
            exclude_carry_forward=exclude_carry_forward,
            page=1, page_size=limit, sort=sort,
        )
        if total > len(rows):
            # **单个科目就超了**：与合并无关，缩小这个科目的区间才行。
            raise McpBadRequest(
                f"科目 {subject_id} 在该区间内就有 {total} 张凭证，超过单次上限 "
                f"{limit} 张；请缩小日期范围，或改用更精确的科目/关键字过滤后重试")
        for voucher in rows:
            merged[voucher.id] = voucher
            if len(merged) > limit:
                # **合并起来超了**：每个科目单独看都没超，是并集太大。
                raise McpBadRequest(
                    f"这些科目合并后共有 {len(merged)} 张凭证，超过单次上限 "
                    f"{limit} 张；请减少科目数量或缩小日期范围后重试")
    return list(merged.values())


# --------------------------------------------------------------------- 分录判定


def _counterparty_cash(entry: Entry, entries, subjects) -> bool:
    """这条分录的**对方**（另一侧）里有没有现金类科目。

    对方＝同一张凭证里方向相反的那些分录。这张凭证里只要有一笔现金类科目
    落在对面，这笔分录就「碰到了钱」。
    """
    for other in entries:
        if other.direction == entry.direction:
            continue
        subject = subjects.get(other.subject_id)
        if subject is not None and is_cash_code(subject.code):
            return True
    return False


def _classify_entry(entry: Entry, entries, subjects):
    """这条分录与对方科目合起来算什么 → ``(kind, 对方科目)``。

    **判据看对方的科目，不看分录落在哪一边。** 一张「借 560207 房屋租赁费
    / 贷 1002 银行存款」的凭证里，费用那条分录的对方是现金 ⇒ **钱出去了**；
    对方换成 2202 应付账款 ⇒ 费用确认了、**钱没出去**。两条分录各自的方向
    跟这件事没关系。
    """
    cash_partner: Optional[Subject] = None
    liability_partner: Optional[Subject] = None
    for other in entries:
        if other.direction == entry.direction:
            continue
        subject = subjects.get(other.subject_id)
        if subject is None:
            continue
        if cash_partner is None and is_cash_code(subject.code):
            cash_partner = subject
        if liability_partner is None and subject.category == ACCRUAL_CATEGORY:
            liability_partner = subject

    if entry.direction == "DEBIT":
        if cash_partner is not None:
            return KIND_PAID, cash_partner
        if liability_partner is not None:
            return KIND_ACCRUED, liability_partner
        return KIND_OTHER, None
    # 贷方：对方是现金类 ⇒ 钱进来了。
    if cash_partner is not None:
        return KIND_RECEIVED, cash_partner
    return KIND_OTHER, None


def _candidate_records(db, vouchers, subject_ids, periods):
    """把凭证拆成「一条条与目标科目相关的记录」，并逐条判定状态。

    返回的每条记录都带 ``kind``（已付 / 仅计提未付 / 已收款 / 其它往来）、
    对方科目与凭证号 —— agent 靠它区分「付出去的租金」与「收到的租金」。
    """
    # 科目表**一次**查完 —— 逐张凭证查就是「每张凭证一次查询」。
    subjects = _subject_map(
        db, [e.subject_id for v in vouchers for e in v.entries])
    records = []
    for voucher in vouchers:
        entries = list(voucher.entries)
        period = periods.get(voucher.period_id)
        for entry in entries:
            if entry.subject_id not in subject_ids:
                continue
            kind, partner = _classify_entry(entry, entries, subjects)
            records.append({
                "voucher_no": voucher.voucher_no,
                "voucher_id": voucher.id,
                "date": iso(voucher.voucher_date),
                "amount": money_str(entry.amount),
                "subject": _subject_ref(subjects.get(entry.subject_id)),
                "counterparty": _subject_ref(partner),
                "kind": kind,
                "kind_name": _KIND_CN.get(kind, kind),
                "status": voucher.status,
                "period_code": period.code if period is not None else None,
                "summary": entry.summary or "",
                # **结转凭证的标记**（单一事实源：``accounting.organize``）。
                # 结转凭证会把损益余额搬到「本年利润」，把它当成一笔
                # 业务分录参与聚合就会**重复计数** —— 这是本次评估里
                # 「2025 年水电费」算错 48 万的同一个坑。
                "is_carry_forward": is_carry_forward(voucher),
            })
    return records


def _paid_amount_by_voucher(records: list[dict]) -> dict[int, Decimal]:
    """按凭证归集「已付」金额。

    **为什么按凭证而不是按分录。** 一张付款凭证上可能有**好几条**同科目的
    分录（电费 3 笔 + 水费 2 笔），对方的现金类分录只有一条。把「最近一条
    命中分录的金额」当付款金额报出去，会差一个数量级 —— 实测 记0041 的真实
    付款是 146,324.31，而「最近一条分录」只有 3,950.80。

    **与 ``check_period_payments`` 的 ``paid_amount`` 同一个口径**：
    命中科目那几条分录的带符号合计（红字冲销自然抵掉）。
    """
    out: dict[int, Decimal] = {}
    for r in records:
        if r["kind"] != KIND_PAID:
            continue
        sid = r["voucher_id"]
        out[sid] = out.get(sid, Decimal("0")) + money_value(r["amount"])
    return out


def _voucher_cash_amount(voucher, subjects) -> Decimal:
    """这张凭证**现金侧**的带符号合计（现金类科目那几条分录）。

    付款时它在贷方、收款时它在借方；金额取原值（红字是负数，照原样保留）。
    """
    total = Decimal("0")
    for e in voucher.entries:
        subject = subjects.get(e.subject_id)
        if subject is not None and is_cash_code(subject.code):
            total += e.amount
    return total


def _fetch_all_matching(db, book_id, subject_ids, *, from_period, to_period,
                        date_from, date_to, status, keyword, min_amount,
                        max_amount, sort,
                        exclude_carry_forward=False) -> list[Voucher]:
    """取**全部**命中的凭证（透视用），带上限闸门。

    **为什么不能只聚合当前这一页。** ``group_by`` 要回答的是
    「2025 年电费一共多少」——那是**整批**命中凭证的合计。拿当前页（默认
    50 张）去汇总，报出来的数就是错的，而且看着还挺正常。

    上限用 ``settings.mcp_max_merge_vouchers``（默认 2000 张），超了直接报错
    并说清怎么缩小范围 —— 宁可让调用方缩小区间，也不要给一份只算了前 2000 张
    的「合计」。
    """
    limit = _max_merge_vouchers()
    if subject_ids:
        return _query_by_subjects(
            db, book_id, subject_ids, from_period=from_period, to_period=to_period,
            date_from=date_from, date_to=date_to, status=status,
            keyword=keyword, min_amount=min_amount, max_amount=max_amount,
            sort=sort, exclude_carry_forward=exclude_carry_forward)
    rows, total = query_vouchers(
        db, book_id, from_period=from_period, to_period=to_period,
        date_from=date_from, date_to=date_to, status=status,
        keyword=keyword, min_amount=min_amount, max_amount=max_amount,
        subject_id=None, exclude_carry_forward=exclude_carry_forward,
        page=1, page_size=limit, sort=sort)
    if total > len(rows):
        raise McpBadRequest(
            f"这个区间里命中的凭证有 {total} 张，超过透视上限 "
            f"{limit} 张；请缩小日期范围或加上科目过滤后重试")
    return rows


def _group_vouchers(vouchers, group_by: str, db) -> tuple[list[dict], dict]:
    """按 ``group_by`` 把凭证的分录分桶汇总。

    **分桶的单位是「分录」，不是「凭证」。** 「2025 年电费一共多少」问的
    是那些摘要写着「电费」的**分录**的合计；一张凭证里可能还有水费、
    还有现金那一头。把凭证整张塞进一个桶，报出来的数就不是问的那个数。

    借方贷方合计与凭证合计**同一口径**（按列求和、负数照减，见
    ``accounting.vouchers.side_totals``）。
    """
    subject_of = _subject_map(
        db, [e.subject_id for v in vouchers for e in v.entries])
    period_of = _period_map(db, [v.period_id for v in vouchers])
    buckets: dict[str, dict[str, Any]] = {}
    for voucher in vouchers:
        period = period_of.get(voucher.period_id)
        for entry in voucher.entries:
            subject = subject_of.get(entry.subject_id)
            if group_by == "summary":
                key = (entry.summary or "").strip()
                label = key or "（空摘要）"
            elif group_by == "subject":
                key = subject.code if subject else ""
                label = f"{key} {subject.name}" if subject else key
            elif group_by == "period":
                key = period.code if period else ""
                label = key
            elif group_by == "counterparty":
                key, label = _counterparty_bucket(entry, voucher, subject_of)
            else:   # direction
                key = entry.direction
                label = "借方" if entry.direction == "DEBIT" else "贷方"
            bucket = buckets.setdefault(key, {
                "key": key, "label": label, "vouchers": set(), "entries": [],
            })
            bucket["vouchers"].add(voucher.id)
            bucket["entries"].append(
                {"amount": entry.amount, "direction": entry.direction})

    groups: list[dict[str, Any]] = []
    total_vouchers: set[int] = set()
    total_entries: list[dict] = []
    for key in sorted(buckets):
        bucket = buckets[key]
        debit, credit = side_totals(bucket["entries"])
        groups.append({
            "key": bucket["key"],
            "label": bucket["label"],
            "vouchers": len(bucket["vouchers"]),
            "entries": len(bucket["entries"]),
            "debit": money_str(debit),
            "credit": money_str(credit),
            "net": money_str(debit - credit),
        })
        total_vouchers |= bucket["vouchers"]
        total_entries.extend(bucket["entries"])
    t_debit, t_credit = side_totals(total_entries)
    totals = {
        "vouchers": len(total_vouchers),
        "entries": len(total_entries),
        "debit": money_str(t_debit),
        "credit": money_str(t_credit),
        "net": money_str(t_debit - t_credit),
    }
    return groups, totals


def _counterparty_bucket(entry, voucher, subject_of) -> tuple[str, str]:
    """这条分录的**对方科目** → ``(分桶键, 显示名)``。

    **对方是谁**：同一张凭证里**方向相反**的那些分录所涉及的科目。
    「借 560207 房屋租赁费 / 贷 1002 银行存款」这一张里，房屋租赁费那条的
    对方是银行存款，银行存款那条的对方是房屋租赁费 —— 所以
    ``group_by=counterparty`` 给出的是**对方视角**的分布：读「1002 银行存款」
    那个桶，就知道银行存款这一头对着的是哪些科目、各多少钱。

    **对方有多个时取金额最大的那一条。** 一张凭证里对方方向可能有好几条
    （借 A 100 / 借 B 50 / 贷 C 80 / 贷 D 70）：A 与 B 的对方都落在
    {C, D} 里，取金额最大的 C。**取「第一条」是不行的** —— 那取决于数据库
    返回分录的顺序，同一份数据换个次序答案就变了。「全列出来」也不行：
    分桶键必须是单个值。

    **并列时按科目编码取小的那个**，保证同一个键在任何一次调用里都稳定
    （金额并列的两条分录不该让结果随排序抖动）。

    对方方向一条分录都没有（单边凭证）⇒ 桶键为空，显示名写「（无对方分录）」
    —— 不静默地把这条分录算进某个桶里。
    """
    others = [e for e in voucher.entries if e.direction != entry.direction]
    if not others:
        return "", "（无对方分录）"
    # 按「金额从大到小、科目编码从小到大」取第一条。未知科目排在最后 ——
    # 一个查不到科目的分录不该抢走「对方是谁」的位置。
    others.sort(key=lambda e: (-abs(e.amount),
                               _subject_code(e, subject_of) == "",
                               _subject_code(e, subject_of)))
    best = others[0]
    code = _subject_code(best, subject_of)
    if not code:
        return "", "（对方科目未知）"
    subject = subject_of.get(best.subject_id)
    return code, f"{code} {subject.name}" if subject else code


def _subject_code(entry, subject_of) -> str:
    subject = subject_of.get(entry.subject_id)
    return subject.code if subject else ""


def _window_periods(db, book_id, from_period, to_period) -> list[Period]:
    """窗口内**真实存在**的期间（按 ord 升序）。"""
    return [p for p in all_periods(db, book_id)
            if from_period.ord <= p.ord <= to_period.ord]


def _matched_entry_count(
    db, book_id: int, subject_ids: list[int], *, from_period: Period,
    to_period: Period, date_from, date_to, status: Optional[str],
    keyword: Optional[str], min_amount: Optional[Decimal],
    max_amount: Optional[Decimal], exclude_carry_forward: bool,
) -> int:
    """与 ``search_vouchers`` 同一套过滤条件的分录总数（跨全部分页）。

    ``query_vouchers`` 先按凭证选一批，再返回整张凭证；科目与金额各自是
    「凭证里至少有一条分录满足」的凭证级条件，不是同一条分录同时满足。
    这里先复刻那套凭证级筛选，再数命中凭证里满足任一 entry 级条件的分录；
    只有日期/状态/凭证号等纯凭证条件时，命中凭证的全部分录都计入。
    """
    selected = (
        select(Voucher.id)
        .join(Period, Period.id == Voucher.period_id)
        .where(
            Voucher.book_id == book_id,
            Period.book_id == book_id,
            Period.ord >= from_period.ord,
            Period.ord <= to_period.ord,
        )
    )
    if date_from is not None:
        selected = selected.where(Voucher.voucher_date >= date_from)
    if date_to is not None:
        selected = selected.where(Voucher.voucher_date <= date_to)
    if status:
        selected = selected.where(Voucher.status == status)
    if subject_ids:
        selected = selected.where(Voucher.id.in_(
            select(Entry.voucher_id).where(Entry.subject_id.in_(subject_ids))))
    amount_clauses = []
    if min_amount is not None:
        amount_clauses.append(Entry.amount >= min_amount)
    if max_amount is not None:
        amount_clauses.append(Entry.amount <= max_amount)
    if amount_clauses:
        selected = selected.where(Voucher.id.in_(
            select(Entry.voucher_id).where(*amount_clauses)))
    if keyword:
        like = f"%{keyword}%"
        selected = selected.where(or_(
            Voucher.voucher_no.ilike(like),
            Voucher.remark.ilike(like),
            Voucher.id.in_(select(Entry.voucher_id).where(
                Entry.summary.ilike(like))),
        ))
    if exclude_carry_forward:
        selected = selected.where(not_(carry_forward_clause()))

    entry_filters = []
    if subject_ids:
        entry_filters.append(Entry.subject_id.in_(subject_ids))
    if amount_clauses:
        entry_filters.append(and_(*amount_clauses))
    if keyword:
        # 凭证号/备注命中时整张凭证的分录都算；只有摘要命中才逐条算。
        entry_filters.append(or_(
            Voucher.voucher_no.ilike(like),
            Voucher.remark.ilike(like),
            Entry.summary.ilike(like),
        ))
    stmt = (
        select(func.count(Entry.id))
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .where(Entry.book_id == book_id, Entry.voucher_id.in_(selected))
    )
    if entry_filters:
        stmt = stmt.where(or_(*entry_filters))
    return int(db.scalar(stmt) or 0)


def _record_sort_key(record):
    """候选记录的新旧排序（日期倒序，同日按凭证 id 倒序）。"""
    return (record["date"] or "", record["voucher_id"])


def _voucher_count(records) -> int:
    """候选记录覆盖的凭证张数（同一张凭证可以有多条命中分录）。"""
    return len({r["voucher_id"] for r in records})


def _signed_balance(amount, side: Optional[str]) -> Decimal:
    """余额表的「方向 + 绝对金额」→ 带符号金额（借正贷负）。

    余额表按**符号**判定方向（``ledger.engine.display_side``），展示的是
    绝对值。逐期展开要的是**一串能连起来的数**（期初 + 借 − 贷 = 期末），
    所以这里把方向还原成符号 —— 方向信息本来就在行里，不另算一遍。
    """
    if side == "借":
        return amount
    if side == "贷":
        return -amount
    return Decimal("0")


def _summary_totals(records, limit: int = 20) -> list[dict]:
    """命中分录**按摘要**归并（摘要 + 条数 + 金额合计）。

    **它报的是「事实」，不是「拆分」。** 摘要写着「水电费」的一笔
    11,233.60 元，这里就写着「水电费 / 1 条 / 11233.60」—— 服务端**不**
    把它拆成「电费多少、水费多少」：凭证上根本没这么记，拆出来的数是
    编的。调用方要按电费/水费分口径，只能让记账的人把摘要写清楚。
    """
    buckets: dict[str, dict[str, Any]] = {}
    for record in records:
        key = (record.get("summary") or "").strip() or "（空摘要）"
        cell = buckets.setdefault(
            key, {"summary": key, "entries": 0, "amount": Decimal("0")})
        cell["entries"] += 1
        cell["amount"] += money_value(record["amount"])
    ordered = sorted(buckets.values(),
                     key=lambda c: (-abs(c["amount"]), c["summary"]))
    return [{"summary": c["summary"], "entries": c["entries"],
             "amount": money_str(c["amount"])} for c in ordered[:limit]]


def _nearby_subjects(subjects, keyword: Optional[str], limit: int = 5) -> list[dict]:
    """关键词**没命中任何科目**时，给几个「差一点就命中」的科目。

    **为什么不能只回一句「没有匹配的科目」。** 用户问「房租」而科目叫
    「房屋租金」，只回「没有匹配的科目」就只能让人自己猜 —— 而库里明明
    有一个几乎一样的科目在。

    打分只看**名字像不像**：共同字越多越像，名字里出现关键词的连续两字
    再加分。**不给「编辑距离」那种说不清的分数** —— 一个能讲出来的理由
    （这几个字是共有的）比一个神秘分数有用。
    """
    kw = (keyword or "").strip()
    if not kw:
        return []
    scored = []
    for subject in subjects:
        name = (subject.name or "").strip()
        if not name:
            continue
        common = len(set(kw) & set(name))
        if not common:
            continue
        bigram = any(kw[i:i + 2] in name for i in range(len(kw) - 1))
        scored.append((common + (2 if bigram else 0), subject.code, subject))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [_subject_ref(s) for _score, _code, s in scored[:limit]]


def _keyword_subject_note(keyword: Optional[str], subjects) -> Optional[str]:
    """按关键字命中了「名字比关键字更长」的科目时，提醒一句。

    「电费」命中「水电费」—— 金额里混着水费，而这**不是**服务端能拆的
    （凭证上只写了「水电费」）。不提醒，人就会把 146,324.31 全当成电费
    说出去。
    """
    kw = (keyword or "").strip()
    if not kw:
        return None
    names = []
    for subject in subjects:
        name = (subject.name or "").strip()
        if name and name != kw and kw in name:
            names.append(f"{subject.code} {name}")
    if not names:
        return None
    return (f"按关键字「{kw}」匹配到的科目是 {'、'.join(names)} —— "
            "名字比关键字更长，这些科目的金额里可能混着别的费用；"
            "matched_summaries 里是**实际记的摘要**，不要自行拆分。")


def _sort_groups(groups: list[dict], mode: str) -> list[dict]:
    """分组排序。

    **默认按 |净额| 降序**：分组是要被**截断**的（group_limit），按分组键
    截等于「随机丢掉几组」—— 而「金额最大的那几组」正是要看的那几组。
    并列时按分组键升序，保证同一份数据每次调用的顺序都一样（不稳定的
    排序会让 agent 两次看到不同的前 N 组）。
    """
    ordered = sorted(groups, key=lambda g: g["key"])
    if mode != "key":
        # **默认降序**（amount_desc）：截断要留下的是「金额最大的那几组」。
        # Python 的排序是稳定的，reverse=True 也**不会**把并列项的相对
        # 顺序倒过来 —— 所以并列时仍然是分组键升序。
        ordered.sort(key=lambda g: abs(money_value(g["net"])),
                     reverse=(mode != "amount_asc"))
    return ordered


# --------------------------------------------------------------------- 工具 4


@mcp_tool(name="search_vouchers", description=_DESC_SEARCH)
def search_vouchers(
    ctx: Context,
    book_id: BookId,
    year: Year = None,
    subject_ids: Annotated[Optional[list[int]], Field(
        max_length=settings.mcp_max_subjects,
        description=(
            f"要按科目过滤时传科目 id 列表，**最多 {settings.mcp_max_subjects} 个**。"
            "上限同时写在 JSON Schema 的 maxItems 上（给 agent 看），"
            "服务端还会再判一次 —— schema 是给人看的，不是护栏。"
        ),
    )] = None,
    keyword: Annotated[LooseText, Field(
        description="搜凭证号、备注与分录摘要；不搜科目名")] = None,
    status: Annotated[Optional[str], Field(
        description="凭证状态：POSTED 已记账 / UNPOSTED 未记账 / ALL 全部。"
                    "**不传＝按 include_unposted 决定**（默认两者都读）；"
                    "显式传了以你传的为准",
        json_schema_extra={"enum": ["POSTED", "UNPOSTED", "ALL", None]})] = None,
    include_unposted: IncludeUnposted = True,
    date_from: Annotated[Optional[str], Field(
        description="凭证日期下界，含当天，格式 YYYY-MM-DD")] = None,
    date_to: Annotated[Optional[str], Field(
        description="凭证日期上界，含当天，格式 YYYY-MM-DD")] = None,
    min_amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="单条分录金额下界（元，字符串十进制或数字都行）；"
                    "不是整张凭证合计")] = None,
    max_amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="单条分录金额上界（元，字符串十进制或数字都行）；"
                    "不是整张凭证合计")] = None,
    sort: Annotated[str, Field(
        description="排序：date_desc 日期倒序 / date_asc 日期正序 / no_asc 凭证号正序 / no_desc 凭证号倒序",
        json_schema_extra={"enum": [
            "date_desc", "date_asc", "no_asc", "no_desc"]})] = "date_desc",
    group_by: Annotated[Optional[str], Field(
        description="透视维度：summary 摘要 / subject 科目 / period 期间 / counterparty 对方科目 / direction 方向",
        json_schema_extra={"enum": [
            "summary", "subject", "period", "counterparty", "direction"]})] = None,
    group_limit: Annotated[int, Field(
        description="group_by 时最多返回多少组；默认 50，最多 200（服务端上限）。"
                    "group_totals 仍是**全部**分组的合计，不受这个上限影响")] = 50,
    group_page: Annotated[int, Field(
        description="group_by 的分页页号；默认 1")] = 1,
    group_sort: Annotated[str, Field(
        description="分组排序：amount_desc 按 |净额| 降序（默认）/ amount_asc 按 |净额| 升序 / key 按分组键",
        json_schema_extra={"enum": ["amount_desc", "amount_asc", "key"]})] = "amount_desc",
    exclude_carry_forward: Annotated[bool, Field(
        description="是否剔除损益结转凭证；统计收入/费用时通常应为 true")] = False,
    include_entries: Annotated[bool, Field(
        description="是否返回每张凭证的完整分录；默认 false，只返回凭证头和合计")] = False,
    page: Page = 1,
    page_size: Annotated[int, Field(
        description="每页凭证数；默认 50，超过服务端上限会被夹住")] = 50,
) -> SearchVouchersResult:
    """检索凭证（强制分页）。

    入参：

    * ``book_id`` —— 账套 id（**必填**）。
    * ``year`` —— 会计年度。默认取账套当前在记的年度（不是服务器日历年）。
    * ``subject_ids`` —— 限定科目（可多选，取并集）。
    * ``keyword`` —— 搜凭证号、备注与分录摘要（**不搜科目名**）。
    * ``status`` —— ``POSTED`` / ``UNPOSTED`` / ``ALL``。**不传**＝按
      ``include_unposted`` 决定（默认两者都读）；显式传了以你传的为准。
    * ``include_unposted`` —— 是否把未记账凭证也算进来。默认 ``true`` ——
      当期通常还没结账，未记账凭证是常态，一次调用就该拿全；只看已记账
      传 ``false``。
    * ``group_by`` —— 透视维度：``summary`` / ``subject`` / ``period`` /
      ``counterparty`` / ``direction``。给值则返回 ``groups[]`` 与
      ``group_totals``，聚合范围是**全部命中的凭证**（不是当前这一页）。
    * ``group_limit`` / ``group_page`` / ``group_sort`` —— 分组**有上限**：
      默认按 ``|净额|`` 降序取前 50 组（``group_sort=key`` 改成按分组键），
      ``group_total`` 与 ``group_totals`` 仍是**全部分组**的数。
    * ``date_from`` / ``date_to`` —— 显式日期区间。**超出本次年度窗口直接
      报错**（不会被悄悄夹窄成「0 条」）；跨年请按 ``year`` 分段查。
    * ``exclude_carry_forward`` —— **是否剔除损益结转凭证**。
      结转凭证把损益余额搬到「本年利润」，统计费用/收入时算进去会**重复
      计入**（本次评估里「2025 年水电费」多算 48 万就是没剔它）。

      **剔除作用在返回的凭证本身**（``items`` 与 ``total`` 都不含它们），
      不是只作用在透视聚合上 —— 剔除在 SQL 层完成，落在计数与分页之前，
      所以 ``total`` 与页内张数永远对得上。
    * ``include_entries`` —— 是否返回完整分录；只查凭证数量/合计时保持
      ``false``（默认），避免把整页分录塞进 agent 上下文。
    """
    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)
    db = tc.db

    notes: list[str] = []
    resolved_year = resolve_year(db, book, year)
    if year is None:
        notes.append(
            f"未指定年度，按账套当前在记的年度 {resolved_year} 取数"
            "（不是服务器日历年）。")
    # **口径说明按「真正生效的那个过滤」写**，不是按 include_unposted 写。
    # 显式传了 status 时它优先（见 ``_status_filter``），照 include_unposted
    # 写就会出现同一份返回体里两句话打架 —— 甚至撒谎
    # （include_unposted=false + status=UNPOSTED 时，实际查的是未记账）。
    status_filter = _status_filter(status, include_unposted)
    # 话要说全：**是谁让它变成这个口径的**。只传 include_unposted=false 时说
    # 「你传了 status=POSTED」就是编造，而「去掉 status」也就成了空操作。
    if status_filter is None:
        if _status_given(status):
            notes.append(
                "本次**已记账与未记账凭证都读了**（你传了 status=ALL，它优先于 "
                "include_unposted；未记账的带 status=UNPOSTED 标记）。")
        else:
            notes.append(
                "本次**已记账与未记账凭证都读了**（未记账的带 status=UNPOSTED 标记）；"
                "只看已记账请传 include_unposted=false。")
    elif status_filter == "POSTED":
        how = ("你传了 status=POSTED，它优先于 include_unposted"
               if _status_given(status) else "include_unposted=false")
        back = ("要把未记账的也读进来：传 status=ALL 或去掉 status。"
                if _status_given(status) else "要看全量请去掉 include_unposted=false。")
        notes.append(
            f"本次**只读已记账凭证**（{how}）；未记账凭证未纳入，coverage 里会写明"
            f"还有多少张没算进来。{back}")
    else:
        notes.append(
            "本次**只读未记账凭证**（你传了 status=UNPOSTED，它优先于 "
            "include_unposted）；这些凭证还没过账，金额是「记账后的预计数」，"
            "不是「已入账数」。要把已记账的也读进来：传 status=ALL 或去掉 status。")
    # **把「按年查询」这件事说清楚**（审查 L-27）：``mcp_max_range_months``
    # 那条闸只约束跨期查询；本工具的窗口已经被年度夹住（最多 12 个月），
    # 天然比那条闸更严。不说清楚，agent 会以为那条闸没生效。
    notes.append(
        f"本次查询按年度取数（窗口已夹在 {resolved_year} 年内，最多 12 个月）；"
        "跨期查询的区间上限（mcp_max_range_months）只约束可跨年的工具，"
        "按年查询天然比它更严。")
    notes.append(
        "keyword 只搜凭证号、备注与分录摘要，不搜科目名 —— 找科目请用 "
        "find_subjects。")
    notes.append(
        "min_amount/max_amount 筛的是单条分录的金额，不是整张凭证的合计；"
        "matched_entries 给出**命中过滤条件的分录条数**（与返回的凭证张数"
        "不是一回事：一张凭证里可能只有一条分录命中）。")
    notes.append(
        "本次返回了完整分录。" if include_entries else
        "本次只返回凭证头和合计；需要逐条分录请传 include_entries=true。")
    notes.append(
        "金额单位是元（两位小数字符串）；负数是红字，凭证合计按「红字算到"
        "对面」的口径。")

    sort = check_enum(sort, ("date_desc", "date_asc", "no_asc", "no_desc"), "sort")
    group_key = None
    if group_by is not None and str(group_by).strip():
        group_key = check_enum(
            group_by, ("summary", "subject", "period", "counterparty", "direction"),
            "group_by")
        notes.append(
            "本次按 group_by 聚合了**全部命中的凭证**（不是当前这一页），"
            "groups[] 给出透视结果，group_totals 是它的合计。")
        if subject_ids:
            notes.append(
                "subject_ids 只用于选凭证；group_by 的聚合范围是命中凭证的"
                "**全部分录**（包括对方现金/银行分录），不会只聚合指定科目的分录。")
        if group_key == "counterparty":
            notes.append(
                "对方口径：对方＝同一张凭证里方向相反的分录；对方有多个时取"
                "**金额最大的那一条**（并列按科目编码取小的），单边凭证归入"
                "「（无对方分录）」。所以这个维度给的是**对方视角**的分布。")

    page = clamp_page(page)
    page_size = clamp_page_size(page_size)
    group_page = clamp_page(group_page)
    group_limit = clamp_page_size(group_limit)
    d_from = parse_date(date_from)
    d_to = parse_date(date_to)
    min_amt = _money_param(min_amount, "min_amount")
    max_amt = _money_param(max_amount, "max_amount")

    # **显式日期区间不许被年度窗口悄悄夹窄**（2026-11-07 评估 P0-2）。
    #
    # 以前 date_from/date_to 只是**叠在**年度窗口上的一个过滤条件：请求
    # 「2020-01-01 ~ 2026-11-07」而账套当前在记 2026 年，SQL 只查 2026，
    # 于是返回 total=0 —— 看上去是一次**成功**的查询，用户会把它读成
    # 「系统里没有数据」。这比报错危险得多。
    #
    # 所以：**跨出本次年度窗口的区间直接报错**，并说清请求区间、本次年度
    # 窗口与该怎么改（按 year 分段）。区间被夹这件事只写在 notes 里是不够
    # 的 —— notes 会被忽略，而返回体看着完全正常。
    year_first = date(resolved_year, 1, 1)
    year_last = date(resolved_year, 12, 31)
    if d_from is not None and d_to is not None and d_from > d_to:
        raise McpBadRequest(
            f"date_from（{d_from.isoformat()}）晚于 date_to"
            f"（{d_to.isoformat()}）")
    if (d_from is not None and d_from < year_first) or \
            (d_to is not None and d_to > year_last):
        req_from = d_from.isoformat() if d_from else "不限"
        req_to = d_to.isoformat() if d_to else "不限"
        raise McpBadRequest(
            f"请求区间 {req_from} ~ {req_to} 超出了本次查询的年度窗口 "
            f"{year_first.isoformat()} ~ {year_last.isoformat()}"
            f"（{resolved_year} 年）：search_vouchers 一次只查一个会计年度，"
            "跨年区间会被悄悄夹窄，返回的 0 条会被读成「系统里没有数据」。"
            "请按 year 分段查询（例如 year=2020、2021… 逐次调用）。")

    # 年度显式化：把查询圈在**该年度的期间**里。
    #
    # 科目表每个会计年度各有一份（迁移 0032），2026 的 1002 与 2027 的 1002
    # 是两行、两个 id。这里把「年度」变成硬边界：查询只落在这一年的期间上。
    #
    # **跨年 id 混用不是「静默返回空」，而是被挡下。** 下面调
    # ``_cross_year_subject_error`` 回结构化 400，并指出该 id 属于哪一年 ——
    # 「空」是最坏的一种答法，agent 会把它读成「今年没有这笔业务」。
    periods = all_periods(db, book_id)
    year_periods = [p for p in periods if p.year == resolved_year]
    if not year_periods:
        notes.append(
            f"该账套在 {resolved_year} 年没有会计期间，返回空结果。")
        return envelope(SearchVouchersResult,
            caliber="voucher", notes=notes, book_id=book_id,
            year=resolved_year, total=0, page=page, page_size=page_size,
            items=[], groups=[], group_totals=None, matched_entries=0,
            group_total=0, group_page=group_page, group_limit=group_limit)
    from_period = year_periods[0]
    to_period = year_periods[-1]
    check_range(from_period, to_period)

    # **请求区间 / 实际区间**：两个都放在**顶层**，不只写在 notes 里。
    #
    # 「实际查询区间 ≠ 请求区间」这件事只写在 notes 里会被忽略 —— 返回体
    # 看着完全正常，0 条会被读成「没有数据」。顶层这两个字段是给调用方
    # **程序化**判断用的。
    win_start = date(from_period.year, from_period.month, 1)
    win_end = date(to_period.year, to_period.month,
                   monthrange(to_period.year, to_period.month)[1])
    requested_range = None
    if d_from is not None or d_to is not None:
        requested_range = (f"{(d_from or year_first).isoformat()} ~ "
                           f"{(d_to or year_last).isoformat()}")
    actual_range = (f"{max(d_from or win_start, win_start).isoformat()} ~ "
                    f"{min(d_to or win_end, win_end).isoformat()}")
    if win_start != year_first or win_end != year_last:
        notes.append(
            f"本次实际查询区间 {actual_range}：该账套 {resolved_year} 年"
            f"只有 {from_period.code} ~ {to_period.code} 这些期间，"
            "更早/更晚的日期不在账里。")

    ids = [int(s) for s in (subject_ids or []) if s is not None]
    # **科目个数闸（审查 H-03）。**
    #
    # 以前这条闸只管关键词路径（``MAX_SUBJECTS``），**显式传 subject_ids 是
    # 一条没有闸的路**：调用方可以一次传整个账套的科目（真实账套常有
    # 100~500 个），每个科目各自取满合并上限张凭证，全部驻留进同一个字典 ——
    # 一次调用就能把内存放大成一次拒绝服务。
    #
    # 现在两条路径**同一个口径**（``settings.mcp_max_subjects``）。
    max_subjects = _max_subjects()
    if len(ids) > max_subjects:
        raise McpBadRequest(
            f"这次传了 {len(ids)} 个科目，超过单次上限 {max_subjects} 个；"
            "请改用关键字缩小科目范围，或分几次查询")
    known = _subject_map(db, ids)
    for subject_id in ids:
        subject = known.get(subject_id)
        if subject is None or subject.book_id != book_id:
            raise McpBadRequest(
                f"科目 {subject_id} 不存在或不属于该账套")
        if subject.year != resolved_year:
            raise _cross_year_subject_error(subject, [resolved_year])

    if not ids:
        rows, total = query_vouchers(
            db, book_id, from_period=from_period, to_period=to_period,
            date_from=d_from, date_to=d_to, status=status_filter,
            keyword=keyword, min_amount=min_amt, max_amount=max_amt,
            subject_id=None, exclude_carry_forward=exclude_carry_forward,
            page=page, page_size=page_size, sort=sort)
    elif len(ids) == 1:
        rows, total = query_vouchers(
            db, book_id, from_period=from_period, to_period=to_period,
            date_from=d_from, date_to=d_to, status=status_filter,
            keyword=keyword, min_amount=min_amt, max_amount=max_amt,
            subject_id=ids[0], exclude_carry_forward=exclude_carry_forward,
            page=page, page_size=page_size, sort=sort)
    else:
        # 多科目：分别查再合并（见 _query_by_subjects 的说明）。
        merged = _query_by_subjects(
            db, book_id, ids, from_period=from_period, to_period=to_period,
            date_from=d_from, date_to=d_to, status=status_filter,
            keyword=keyword, min_amount=min_amt, max_amount=max_amt, sort=sort,
            exclude_carry_forward=exclude_carry_forward)
        total = len(merged)
        period_ords = {p.id: p.ord for p in year_periods}
        merged.sort(key=lambda v: _sort_key(v, period_ords.get(v.period_id, 0),
                                             sort))
        start = (page - 1) * page_size
        rows = merged[start:start + page_size]

    period_of = _period_map(db, [v.period_id for v in rows])
    subject_of = _subject_map(
        db, [e.subject_id for v in rows for e in v.entries])

    # **透视用的全量集合**。group_by 要的是「这一整批命中凭证」的汇总，
    # 不是当前这一页 —— 否则「2025 年电费一共多少」会被分页切成前 50 张。
    #
    # **结转凭证的剔除已经在 SQL 层做过了**（``exclude_carry_forward`` 传给了
    # ``query_vouchers``），所以这里拿到的集合已经不含结转凭证，不再二次过滤。
    group_vouchers = rows
    if group_key is not None:
        group_vouchers = _fetch_all_matching(
            db, book_id, ids, from_period=from_period, to_period=to_period,
            date_from=d_from, date_to=d_to, status=status_filter,
            keyword=keyword, min_amount=min_amt, max_amount=max_amt, sort=sort,
            exclude_carry_forward=exclude_carry_forward)

    # **命中过滤条件的分录条数**：跨全部分页统计，并复用与查询相同的
    # 凭证级/分录级过滤。以前只数当前页、且只按金额过滤，会把关键字或科目
    # 命中说成一个偏大的数。
    matched_entries = _matched_entry_count(
        db, book_id, ids, from_period=from_period, to_period=to_period,
        date_from=d_from, date_to=d_to, status=status_filter,
        keyword=keyword, min_amount=min_amt, max_amount=max_amt,
        exclude_carry_forward=exclude_carry_forward)

    items = []
    for voucher in rows:
        entries = list(voucher.entries)
        debit, credit = side_totals([
            {"amount": e.amount, "direction": e.direction} for e in entries])
        period = period_of.get(voucher.period_id)
        entry_items = []
        if include_entries:
            for entry in entries:
                subject = subject_of.get(entry.subject_id)
                entry_items.append({
                    # 提案的 entries 要的是 **subject_id**（科目编码还要另查
                    # find_subjects 才能换到 id）—— 一并给出去，改一张凭证
                    # 才不用来回查两遍。
                    "subject_id": entry.subject_id,
                    "subject_code": subject.code if subject else None,
                    "subject_name": subject.name if subject else None,
                    "direction": entry.direction,
                    "amount": money_str(entry.amount),
                    "summary": entry.summary or "",
                    # 对方（同一张凭证里方向相反的那些分录）里有没有现金类科目。
                    "counterparty_cash": _counterparty_cash(entry, entries, subject_of),
                })
        items.append({
            "voucher_id": voucher.id,
            "voucher_no": voucher.voucher_no,
            "voucher_date": iso(voucher.voucher_date),
            "status": voucher.status,
            "source": voucher.source,
            "remark": voucher.remark or "",
            # **附单据张数**与**乐观锁令牌**：修改一张凭证要先把这两样看全 ——
            # 附单据张数是凭证本身的一个业务字段（漏了它，改完就少了一栏），
            # version 是「改的是哪一版」的凭据（令牌格式由
            # ``accounting.vouchers.version_token`` 独家生成，不要自己拼）。
            "attachments": voucher.attachments or 0,
            "version": version_token(voucher.updated_at),
            "period_code": period.code if period is not None else None,
            "total_debit": money_str(debit),
            "total_credit": money_str(credit),
            "entries": entry_items,
            # **结转凭证的标记**（单一事实源）。聚合收入/费用时通常要
            # 排除它 —— 它把损益余额搬到「本年利润」，算进去就重复了。
            "is_carry_forward": is_carry_forward(voucher),
        })

    groups: list[dict[str, Any]] = []
    group_totals = None
    group_total = 0
    if group_key is not None:
        group_vouchers.sort(key=lambda v: _sort_key(
            v, {p.id: p.ord for p in year_periods}.get(v.period_id, 0), sort))
        groups, group_totals = _group_vouchers(
            group_vouchers, group_key, db)
        notes.append(
            "聚合口径：按每条分录的「摘要 / 科目 / 期间 / 方向」分桶，"
            "借方贷方合计与凭证合计同口径（按列求和、负数照减）。")
        # 分组行本身**没有** status 字段：不说清楚，agent 会把「1000 已记账
        # + 3260 草稿」的 4260 当成已入账的数。汇总范围是**全部命中凭证**
        # （不止当前页），所以别叫它去看 items[].status —— 页外的看不到。
        if status_filter is None:
            notes.append(
                "本口径下 groups[] / group_totals 的合计**含未记账凭证**的金额"
                "（汇总范围是全部命中凭证，不止当前页）；只看已记账请传 "
                "include_unposted=false。")
        elif status_filter == "UNPOSTED":
            notes.append(
                "本口径下 groups[] / group_totals 只含**未记账**凭证的金额 —— "
                "那是「记账后的预计数」，不是已入账数。")
        # **分组要截断**：一次 250+ 组能把真正要看的那几组淹掉，而
        # 「这次到底有多少组」必须仍然看得见 —— 所以 group_total 给全量
        # 组数、group_totals 给全量合计，**只有 groups[] 被截断**。
        group_total = len(groups)
        ordered = _sort_groups(groups, group_sort)
        start = (group_page - 1) * group_limit
        groups = ordered[start:start + group_limit]
        if group_total > len(groups):
            notes.append(
                f"共 {group_total} 组，本次按 group_sort（{group_sort}）"
                f"返回第 {group_page} 页的 {len(groups)} 组"
                f"（上限 group_limit={group_limit}）；"
                f"group_totals 与 group_total 覆盖全部 {group_total} 组，"
                "翻页用 group_page。")
    # **结转凭证的口径说明放在「有没有 group_by」之外** ——
    # 剔除与否影响的是**返回的凭证本身**（items / total），不只是聚合。
    # 以前这句话只挂在 group_by 的分支里，于是「不聚合时结转凭证到底剔没剔」
    # 没人说得清 —— 而那正是最容易算错数的地方。
    notes.append(
        "已剔除损益结转凭证（items 与 total 都不含它们）。"
        if exclude_carry_forward else
        "**未剔除**损益结转凭证 —— 结转凭证把损益余额搬到本年利润，"
        "统计费用/收入时通常要加 exclude_carry_forward=true，否则会重复计入。")

    coverage = voucher_coverage(
        db, book_id, year_periods,
        # **标签要与真正用的状态过滤一致** —— ``status`` 可以是
        # ``POSTED`` / ``UNPOSTED`` / ``ALL``（``status_filter`` 为
        # ``None`` 表示不限），标签说错等于告诉 agent 「我按已记账口径
        # 取的数」，而实际取的是未记账。
        include_unposted=(status_filter in (None, "UNPOSTED")),
        include_posted=(status_filter in (None, "POSTED")),
        # **日期要跟着收窄**：期间是天生的整年，传了 date_from/date_to 却按
        # 整年数，就会把「4 月一张草稿都没有」说成「4 月可能还没记账」。
        date_from=d_from, date_to=d_to)
    cov_note = coverage_note(
        coverage,
        # **只有「调用方自己要只看已记账」时**才给「去掉 include_unposted=false
        # 就是全量」这句 —— 显式传了 status 的路径上它什么都不会变，是坏建议。
        revert_hint=("include_unposted=false"
                     if status_filter == "POSTED" and not _status_given(status)
                     else None))
    if cov_note:
        notes.insert(0, cov_note)

    return envelope(SearchVouchersResult,
        caliber="voucher", notes=notes, book_id=book_id, year=resolved_year,
        total=total, page=page, page_size=page_size, items=items,
        groups=groups, group_totals=group_totals,
        group_total=group_total, group_page=group_page, group_limit=group_limit,
        requested_range=requested_range, actual_range=actual_range,
        matched_entries=matched_entries, coverage=coverage)


# --------------------------------------------------------------------- 工具 5


def _resolve_window(db, book_id, *, year, as_of, lookback_months):
    """算出「往回看」的期间区间 → ``(from_period, to_period, 年度列表, 是否空, date_to)``。

    ``year`` 给了就整年看；没给就从 ``as_of`` 往回看 ``lookback_months`` 个
    月。区间里涉及哪几个年度，取决于它跨没跨年界 —— 而**跨年时科目表要按
    年度分别取**（同一编码在两个年度是两个 id）。

    ``date_to`` 是 ``as_of`` 的**日**。期间只能圈到月，而 ``as_of`` 是
    「不晚于这一天」——取凭证时必须再按这个日期收一道，否则截止日之后
    同月的凭证会被当成「截至那天已经发生」报出去。
    """
    periods = all_periods(db, book_id)
    if not periods:
        raise McpBadRequest("该账套还没有任何会计期间")

    if year is not None:
        year = int(year)
        picked = [p for p in periods if p.year == year]
        if not picked:
            raise McpBadRequest(f"该账套在 {year} 年没有会计期间")
        from_period, to_period = picked[0], picked[-1]
        date_to = parse_date(as_of) if as_of else None
        if date_to is not None:
            anchor = date_to.year * 100 + date_to.month
            bounded = [p for p in picked if p.year * 100 + p.month <= anchor]
            if not bounded:
                # as_of 在这一年的第一期之前 —— 区间是空的。
                return from_period, from_period, [year], True, date_to
            to_period = bounded[-1]
        return from_period, to_period, [year], False, date_to

    lookback = max(1, int(lookback_months or 1))
    date_to = parse_date(as_of) if as_of else None
    if date_to is not None:
        anchor = date_to
    else:
        current = current_period(db, book_id)
        if current is None:
            raise McpBadRequest("该账套还没有会计期间，无法定位「最近」")
        anchor = date(current.year, current.month,
                      monthrange(current.year, current.month)[1])
    anchor_key = anchor.year * 100 + anchor.month
    bounded = [p for p in periods
               if p.year * 100 + p.month <= anchor_key]
    if not bounded:
        return periods[0], periods[0], [periods[0].year], True, None
    # ``as_of`` 是「不晚于这一天」，不是要求当月恰好有会计期间。
    # 月末之后（例如账套最后期间是 10 月，今天已是 11 月）应钳到最近一期。
    to_period = bounded[-1]
    target_ord = to_period.ord - lookback + 1
    first_ord = periods[0].ord
    from_period = next(
        (p for p in periods if p.ord == max(target_ord, first_ord)), periods[0])
    window = [p for p in periods if from_period.ord <= p.ord <= to_period.ord]
    years = sorted({p.year for p in window})
    return from_period, to_period, years, False, date_to


@mcp_tool(name="latest_payment", description=_DESC_LATEST_PAYMENT)
def latest_payment(
    ctx: Context,
    book_id: BookId,
    subject_keyword: SubjectKeyword = None,
    subject_id: SubjectId = None,
    as_of: Annotated[Optional[str], Field(
        description="回看截止日期，格式 YYYY-MM-DD；不传时取账套当前期间")] = None,
    lookback_months: Annotated[int, Field(
        description="从 as_of 往前回看多少个月；默认 12，过大区间会被服务端拒绝")] = 12,
    year: Year = None,
    include_unposted: IncludeUnposted = True,
) -> LatestPaymentResult:
    """查最近一次真付出去的记录，并区分四种状态。"""
    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)
    db = tc.db

    if subject_keyword is None and subject_id is None:
        raise McpBadRequest(
            "请指定 subject_keyword（科目名关键字）或 subject_id（科目 id）")

    notes: list[str] = []
    resolved_year = resolve_year(db, book, year)
    if year is None:
        notes.append(
            f"未指定年度，按账套当前在记的年度 {resolved_year} 取数"
            "（不是服务器日历年）。")
    notes.append(
        "「真付出去」= 对方是现金类科目（1001/1002/1012，判据是编码前缀）；"
        "对方是应付账款等负债类科目只算「仅计提未付」。")
    notes.append(
        "结论（已付 / 仅计提未付）只按已记账凭证算；未记账凭证仍会被检查，"
        "用来报出「有凭证但未记账」。")
    if include_unposted:
        notes.append(
            "未记账的凭证默认也进候选列表（alternatives[]，带 status 标记）—— "
            "「已付 / 仅计提未付」的结论仍只按已记账凭证算；"
            "只看已记账请传 include_unposted=false。")
    else:
        notes.append(
            "未记账的付款候选没有列出（本次只看已记账）；"
            "要看全量请传 include_unposted=true。")

    from_period, to_period, years, empty, date_to = _resolve_window(
        db, book_id, year=year, as_of=as_of, lookback_months=lookback_months)
    if date_to is not None:
        notes.append(
            f"as_of 截止到 {date_to.isoformat()}（含当日）；"
            f"该日之后的凭证不计入本次查询与覆盖度统计。")
    if empty:
        return envelope(LatestPaymentResult, 
            caliber="payment", notes=notes, book_id=book_id,
            year=resolved_year, found=False, payment_date=None, amount=None,
            amount_basis="none", entry_amount=None, voucher_cash_amount=None,
            voucher_no=None, voucher_id=None, subject=None, counterparty=None,
            cash_flow_kind=None, status=None, period_code=None, alternatives=[],
            note=f"查询区间为空（as_of 在 {to_period.code} 之前），没有记录。")
    check_range(from_period, to_period)
    coverage = voucher_coverage(
        db, book_id, _window_periods(db, book_id, from_period, to_period),
        include_unposted=include_unposted, date_to=date_to)
    cov_note = coverage_note(coverage, posted_only_conclusions=True)
    if cov_note:
        notes.insert(0, cov_note)
    if len(years) > 1:
        notes.append(
            "查询区间跨了 " + "、".join(str(y) for y in years)
            + " 几个年度；科目表每个年度各有一份，跨年按编码分别匹配，"
            "所以区间里两个年度的同名科目都会作为候选。")

    # 科目定位：**按窗口涉及的每一张年度科目表**分别匹配。
    #
    # 跨年时同一编码在两个年度是两个 id，只取一张表就会漏掉另一年的那一半。
    target_ids: list[int] = []
    matched_subjects: list[Subject] = []
    table_subjects: list[Subject] = []
    for table_year in years:
        table_subjects.extend(subjects_of(db, book_id, table_year))
    if subject_id is not None:
        subject = _subject_map(db, [int(subject_id)]).get(int(subject_id))
        if subject is None or subject.book_id != book_id:
            raise McpBadRequest(
                f"科目 {subject_id} 不存在或不属于该账套")
        if subject.year not in years:
            raise _cross_year_subject_error(subject, years)
        # 科目 id 年度专属，但默认窗口可能跨年。按**同一科目编码**映射到
        # 窗口涉及的每一张年度科目表；否则 2026 年的 id 会静默漏掉 2025 年末
        # 的付款，把“有”答成“没有”。
        target_ids = [
            row.id for row in table_subjects if row.code == subject.code
        ]
        if len(years) > 1:
            notes.append(
                f"本次窗口跨 {'、'.join(str(y) for y in years)} 年；"
                f"subject_id 已按科目编码 {subject.code} 映射到各年度科目表。")
    else:
        for subject in table_subjects:
            if match_keyword(subject, subject_keyword):
                matched_subjects.append(subject)
        target_ids = [s.id for s in matched_subjects]
        if len(target_ids) > _max_subjects():
            raise McpBadRequest(
                f"关键字命中了 {len(target_ids)} 个科目，超过单次上限 "
                f"{_max_subjects()} 个；请换一个更具体的关键字，或改用 subject_id。")
        if not target_ids:
            # **没命中时给几个「差一点就命中」的科目**：只回「没有找到」
            # 等于让人自己猜，而库里可能有「房屋租金」这种几乎一样的名字。
            nearby = _nearby_subjects(table_subjects, subject_keyword)
            note = (f"没有找到名称里带「{subject_keyword}」的科目"
                    f"（查的是 " + "、".join(str(y) for y in years)
                    + " 年度的科目表）。")
            if nearby:
                note += ("nearby_subjects 里是名字接近的科目："
                         + "、".join(f"{s['code']} {s['name']}" for s in nearby))
            return envelope(LatestPaymentResult,
                caliber="payment", notes=notes, book_id=book_id,
                year=resolved_year, found=False, payment_date=None, amount=None,
                voucher_no=None, voucher_id=None, subject=None,
                counterparty=None, cash_flow_kind=None, status=None,
                period_code=None, alternatives=[], nearby_subjects=nearby,
                note=note)

    keyword_note = _keyword_subject_note(subject_keyword, matched_subjects)
    if keyword_note:
        notes.append(keyword_note)

    # 已记账与未记账的凭证**都要看**。
    #
    # 「有凭证但未记账」是四种状态里的一种，要报出它就必须看未记账的凭证；
    # 但结论（found / 已付）只按**已记账**的算，未记账的只在
    # ``include_unposted=true`` 时才进 alternatives。
    vouchers = _query_by_subjects(
        db, book_id, target_ids, from_period=from_period, to_period=to_period,
        date_from=None, date_to=date_to, status=None, keyword=None,
        min_amount=None, max_amount=None, sort="date_desc")
    periods = _period_map(db, [v.period_id for v in vouchers])
    records = _candidate_records(db, vouchers, set(target_ids), periods)
    records.sort(key=_record_sort_key, reverse=True)

    posted = [r for r in records if r["status"] == "POSTED"]
    unposted = [r for r in records if r["status"] != "POSTED"]
    # **可见的未记账记录**：默认口径下它们既进 alternatives[]，也进
    # matched_summaries —— 少进一边，同一份返回体就会给出两个不同的数。
    visible_unposted = [r for r in unposted if include_unposted]
    # **结转凭证一律不算「付款」。** 结转凭证把损益余额搬到「本年利润」，
    # 它不是一笔业务付款；把它当成付款会把金额算大（本次评估里
    # 「头号金额取的是结转凭证里的单条分录」就是这一条）。
    carry = [r for r in posted if r.get("is_carry_forward")]
    business = [r for r in posted if not r.get("is_carry_forward")]
    paid = [r for r in business if r["kind"] == KIND_PAID]
    accrued = [r for r in business if r["kind"] == KIND_ACCRUED]
    received = [r for r in business if r["kind"] == KIND_RECEIVED]
    if carry:
        notes.append(
            f"这个区间里有 {len({r['voucher_id'] for r in carry})} 张损益结转凭证，"
            f"它们不是业务付款，已排除在「已付 / 仅计提未付」的结论之外。")

    def _visible(record):
        return include_unposted or record["status"] == "POSTED"

    if paid:
        primary = paid[0]
        voucher = db.get(Voucher, primary["voucher_id"])
        income_of = build_income_lookup(db, book_id)
        kind = cash_flow_kind_of(list(voucher.entries), income_of)
        alternatives = [r for r in records
                        if r is not primary and _visible(r)][:MAX_ALTERNATIVES]
        subject_name = (primary["subject"] or {}).get("name") or ""
        partner_name = (primary["counterparty"] or {}).get("name") or "现金类科目"
        # **金额按整张凭证算，不是那一条分录。** 一张付款凭证上常常有
        # 好几条同科目的分录（电费 3 笔 + 水费 2 笔），对方只有一条现金分录 ——
        # 只报「最近那条分录」会把 146,324.31 说成 3,950.80（差 37 倍）。
        # 口径与 ``check_period_payments`` 的 ``paid_amount`` 完全一致。
        paid_by_voucher = _paid_amount_by_voucher(paid)
        amount = paid_by_voucher.get(voucher.id, Decimal("0"))
        entry_amount = money_value(primary["amount"])
        voucher_subjects = _subject_map(db, [e.subject_id for e in voucher.entries])
        cash_amount = _voucher_cash_amount(voucher, voucher_subjects)
        note = (f"已付：{subject_name} 的对方是 {partner_name}，"
                f"{money_str(amount)} 元（凭证 {primary['voucher_no']} 里该科目的"
                f"合计，不是单条分录的 {money_str(entry_amount)}），"
                f"{primary['date']}。")
        if accrued:
            note += f" 另有 {len(accrued)} 条仅计提未付的记录（钱还没出去）。"
        if received:
            note += f" 另有 {len(received)} 条收款记录（收到钱，与付出去是两回事）。"
        if unposted:
            note += f" 另有 {_voucher_count(unposted)} 张未记账凭证，未计入上述结论。"
        visible_rest = len([r for r in records if r is not primary and _visible(r)])
        if visible_rest > len(alternatives):
            note += (f" 候选共 {visible_rest} 条，这里只列出最近的 "
                     f"{len(alternatives)} 条。")
        return envelope(LatestPaymentResult,
            caliber="payment", notes=notes, book_id=book_id, year=resolved_year,
            found=True, payment_date=primary["date"],
            amount=money_str(amount),
            amount_basis="voucher_focus_side",
            entry_amount=money_str(entry_amount),
            voucher_cash_amount=money_str(cash_amount),
            voucher_no=primary["voucher_no"], voucher_id=primary["voucher_id"],
            subject=primary["subject"], counterparty=primary["counterparty"],
            cash_flow_kind=kind, status=primary["status"],
            period_code=primary["period_code"], alternatives=alternatives,
            note=note, coverage=coverage,
            # **命中分录按摘要的分布**：复合科目（「电费」命中「水电费」）
            # 里那笔钱到底记的什么，这里一眼看得见 —— 服务端**不替你拆分**。
            matched_summaries=_summary_totals(paid))

    # 没有「已付」。把四种状态里实际命中的那一种讲清楚。
    if accrued:
        note = (f"仅计提未付：找到 {len(accrued)} 条费用已确认、但对方是应付"
                f"账款等负债类科目的记录（最近一条 {accrued[0]['date']}，"
                f"{accrued[0]['amount']} 元），钱还没有付出去。")
        if received:
            note += f" 另有 {len(received)} 条收款记录（收到钱，不是付出去）。"
    elif received:
        note = (f"只找到收款记录：{len(received)} 条相关凭证是「收到钱」"
                f"（收入方 + 现金类对方，最近一条 {received[0]['date']}，"
                f"{received[0]['amount']} 元），没有付出去的记录。")
    elif unposted:
        # **用 unposted 而不是 visible_unposted**：「有凭证但未记账」是四种状态
        # 之一，只看已记账的口径下也得报出来（只是不列进 alternatives）。
        note = (f"有凭证但未记账：找到 {_voucher_count(unposted)} 张未记账凭证"
                f"（最近一条 {unposted[0]['date']}，"
                f"{unposted[0]['amount']} 元，状态 "
                f"{unposted[0]['status']}），尚未记账，不能算已付。")
        if not include_unposted:
            note += "（本次只看已记账，没有把它们列进 alternatives。）"
    elif business:
        # 有已记账凭证，但对方既不碰现金、也不是负债类（比如挂应收）。
        # 落进下面那句「没有任何相关凭证」会把「判断不了」说成「没有」。
        note = (f"有 {len(business)} 条已记账记录，但对方科目既不显示钱付出去、"
                f"也不是计提（对方既不是现金类，也不是应付账款这类负债科目）—— "
                f"判断不了这笔钱付没付。")
    else:
        note = (f"没有付款记录：{from_period.code} 至 {to_period.code} 之间，"
                f"该科目没有任何相关凭证。")
    # **未记账的候选必须真的列出来，而且不能被已记账候选挤掉。** 上面那句
    # 「未记账的凭证默认也进候选列表」是给 agent 的承诺 —— 少列一张，它就会
    # 把「有凭证、只是还没记账的那笔付款」说成「钱没付出去」，而钱付没付
    # 正是这个工具唯一要回答的问题。所以未记账的**先占位**，已记账的补空位。
    alternatives = (visible_unposted
                    + (accrued or received or business))[:MAX_ALTERNATIVES]
    if visible_unposted and (accrued or received or business):
        paid_drafts = [r for r in visible_unposted if r["kind"] == KIND_PAID]
        if paid_drafts:
            note = (f"**另有 {_voucher_count(paid_drafts)} 张未记账凭证显示钱"
                    "已经付出去**（对方是现金类科目，但还没记账，不能算已付）。"
                    + note)
        shown = len([r for r in alternatives if r["status"] != "POSTED"])
        how = ("已列在 alternatives 里" if shown == len(visible_unposted)
               else f"其中最近的 {shown} 条列在 alternatives 里"
                    f"（上限 {MAX_ALTERNATIVES}）")
        note += (f" 另有 {_voucher_count(visible_unposted)} 张未记账凭证未计入"
                 f"上述结论（带 status 标记，{how}）。")

    return envelope(LatestPaymentResult,
        caliber="payment", notes=notes, book_id=book_id, year=resolved_year,
        found=False, payment_date=None, amount=None, amount_basis="none",
        entry_amount=None, voucher_cash_amount=None, voucher_no=None,
        voucher_id=None, subject=None, counterparty=None, cash_flow_kind=None,
        status=None, period_code=None, alternatives=alternatives, note=note,
        coverage=coverage,
        matched_summaries=_summary_totals(business + visible_unposted))


# --------------------------------------------------------------------- 工具 6


@mcp_tool(name="check_period_payments", description=_DESC_CHECK_PERIOD)
def check_period_payments(
    ctx: Context,
    book_id: BookId,
    period_code: PeriodCode = None,
    year: Year = None,
    month: Annotated[Optional[int], Field(
        description="月份 1-12；与 year 一起用于定位期间")] = None,
    subject_keyword: SubjectKeyword = None,
    subject_id: SubjectId = None,
    include_unposted: IncludeUnposted = True,
) -> CheckPeriodPaymentsResult:
    """核对某个期间某个科目付了没有。"""
    tc = current_tool_context(ctx)
    # 这一行**本身就是闸门**：require_book 先查账套授权（没有 ⇒ 403），
    # 再查账套存在（没有 ⇒ 404）。它不返回需要用的东西，所以不接返回值。
    require_book(tc, book_id)
    db = tc.db

    if subject_keyword is None and subject_id is None:
        raise McpBadRequest(
            "请指定 subject_keyword（科目名关键字）或 subject_id（科目 id）")

    notes: list[str] = []
    # 期间解析：period_code 与 year+month 两种写法给一种就行。
    if period_code:
        period = find_period_by_code(db, book_id, period_code)
    elif year is not None and month is not None:
        period = find_period_by_code(
            db, book_id, f"{int(year)}-{int(month):02d}")
    else:
        period = current_period(db, book_id)
        if period is None:
            raise McpBadRequest("该账套还没有会计期间")
        notes.append(
            f"未指定期间，取账套当前在记的那一期 {period.code}。")

    notes.append(
        f"结论基于 {period.code} 的已记账凭证；「真付出去」= 对方是现金类科目"
        "（1001/1002/1012），对方是应付账款等负债类科目只算「仅计提未付」。")
    if include_unposted:
        notes.append(
            "未记账凭证已一并列进 records[]（每条带 status 标记），"
            "但「已付 / 仅计提未付」的结论仍只按已记账凭证算。")
    else:
        notes.append(
            "未记账凭证没有列进 records[]（本次只看已记账），"
            "但仍会检查其存在并用 unposted_only 标出。")

    # 科目定位：**该期间所在年度**那张科目表。
    #
    # 科目表每个会计年度各有一份；用别的年度的科目 id 查这一期，
    # 结果是空（而不是串数据）。
    table_year = period.year
    target_ids: list[int] = []
    matched_subjects: list[Subject] = []
    table_subjects = subjects_of(db, book_id, table_year)
    if subject_id is not None:
        subject = _subject_map(db, [int(subject_id)]).get(int(subject_id))
        if subject is None or subject.book_id != book_id:
            raise McpBadRequest(
                f"科目 {subject_id} 不存在或不属于该账套")
        if subject.year != table_year:
            raise _cross_year_subject_error(subject, [table_year])
        target_ids = [subject.id]
    else:
        for subject in table_subjects:
            if match_keyword(subject, subject_keyword):
                matched_subjects.append(subject)
        target_ids = [s.id for s in matched_subjects]
        if len(target_ids) > _max_subjects():
            raise McpBadRequest(
                f"关键字命中了 {len(target_ids)} 个科目，超过单次上限 "
                f"{_max_subjects()} 个；请换一个更具体的关键字，或改用 subject_id。")

    if not target_ids:
        note = (f"没有找到匹配的科目（查的是 {table_year} 年度的科目表）。"
                if subject_id is None else
                f"该科目不属于 {table_year} 年度科目表，本期没有它的记录。")
        # **没命中时给几个「差一点就命中」的科目** —— 只回一句「没有匹配
        # 的科目」等于让人自己猜，而库里可能有「房屋租金」这种几乎一样
        # 的名字在。
        nearby = [] if subject_id is not None else _nearby_subjects(
            table_subjects, subject_keyword)
        if nearby:
            note += ("nearby_subjects 里是名字接近的科目："
                     + "、".join(f"{s['code']} {s['name']}" for s in nearby))
        return envelope(CheckPeriodPaymentsResult,
            caliber="payment", notes=notes, book_id=book_id,
            year=table_year, period=period.code, locked=bool(period.locked),
            paid=False, paid_amount="0.00", paid_dates=[],
            accrued_only=False, unposted_only=False, records=[], note=note,
            nearby_subjects=nearby,
            coverage=voucher_coverage(db, book_id, [period],
                                      include_unposted=include_unposted))

    keyword_note = _keyword_subject_note(subject_keyword, matched_subjects)
    if keyword_note:
        notes.append(keyword_note)

    # 状态过滤：**已记账与未记账都要看**。
    #
    # 「有凭证但未记账」是四种状态里的一种，要报出它就必须看未记账的凭证；
    # 但结论（已付 / 仅计提未付）与 records[] 仍然只按已记账的算，
    # 未记账的只在 include_unposted=true 时才进 records[]。
    vouchers = _query_by_subjects(
        db, book_id, target_ids, from_period=period, to_period=period,
        date_from=None, date_to=None, status=None, keyword=None,
        min_amount=None, max_amount=None, sort="date_desc")
    periods = _period_map(db, [v.period_id for v in vouchers])
    records = _candidate_records(db, vouchers, set(target_ids), periods)

    posted = [r for r in records if r["status"] == "POSTED"]
    unposted = [r for r in records if r["status"] != "POSTED"]
    # 默认口径下未记账分录也进 records[]，摘要分布必须跟着进 —— 否则同一个
    # 返回体里 records 合计 4260、matched_summaries 合计 1000。
    visible_unposted = [r for r in unposted if include_unposted]
    # **结转凭证不是业务付款。** 它的对方是「本年利润」（权益类），
    # 天然不会被判成「已付」；这里再显式排除一道，免得哪天判据变了
    # 把它算进来（本次评估的「2025 年水电费」就差点这么错）。
    carry = [r for r in posted if r.get("is_carry_forward")]
    business = [r for r in posted if not r.get("is_carry_forward")]

    paid_records = [r for r in business if r["kind"] == KIND_PAID]
    accrued_records = [r for r in business if r["kind"] == KIND_ACCRUED]
    if carry:
        notes.append(
            f"本期有 {len({r['voucher_id'] for r in carry})} 张损益结转凭证，"
            f"它们不是业务付款，未计入已付金额。")

    # 三个标志**互斥**：先看已付，再看仅计提，最后看有没有未记账的。
    paid = bool(paid_records)
    accrued_only = (not paid) and bool(accrued_records)
    unposted_only = (not paid) and (not accrued_only) and bool(unposted)

    # 已付金额：各条**带符号**相加。
    #
    # 这里**不能用 side_totals** —— 它算的是「一张凭证两栏的合计」，而这里
    # 要的是「多张凭证里支付金额的净额」。红字冲销的那笔是负数，相加自然
    # 把之前的付款抵掉，这正是净额该有的行为。
    paid_amount = money_str(sum(
        (money_value(r["amount"]) for r in paid_records), Decimal("0")))
    paid_dates = sorted({r["date"] for r in paid_records if r["date"]})

    listed = posted + (unposted if include_unposted else [])
    listed.sort(key=_record_sort_key, reverse=True)

    coverage = voucher_coverage(db, book_id, [period],
                                include_unposted=include_unposted)
    cov_note = coverage_note(coverage, posted_only_conclusions=True)
    if cov_note:
        notes.insert(0, cov_note)

    if paid:
        note = (f"本期已付：共 {len(paid_records)} 笔，合计 {paid_amount} 元，"
                f"支付日期 {'、'.join(paid_dates)}。")
    elif accrued_only:
        note = (f"本期仅计提未付：{len(accrued_records)} 笔费用已确认，"
                f"对方是应付账款等负债类科目，钱还没有付出去。")
    elif unposted_only:
        note = (f"本期有凭证但未记账：{_voucher_count(unposted)} 张未记账凭证"
                f"（最近一张 {unposted[0]['voucher_no']}，"
                f"{unposted[0]['date']}），尚未记账，不能算已付。")
    elif business:
        # 与 latest_payment 同一支：有已记账记录，但对方既不碰现金也不是负债类
        # （比如挂应收）—— 「本期没有该科目的相关记录」是假话。
        note = (f"本期有 {len(business)} 条已记账记录，但对方科目既不显示钱付出去、"
                f"也不是计提（对方既不是现金类，也不是应付账款这类负债科目）—— "
                f"判断不了这笔钱付没付。")
    else:
        note = "本期没有该科目的相关记录。"
    if unposted and not unposted_only:
        note += f" 另有 {_voucher_count(unposted)} 张未记账凭证未计入上述结论。"
        # **把「钱其实已经付出去、只是没记账」那张点出来。** 只数张数不够：
        # 结论句写着「钱还没有付出去」，而 records[] 里那张草稿的 kind 就是
        # 「已付」—— agent 两边都会看到，得有一句话把它接起来。
        draft_paid = [r for r in visible_unposted if r["kind"] == KIND_PAID]
        if draft_paid:
            note += (f" 其中 {_voucher_count(draft_paid)} 张显示钱已经付出去"
                     f"（对方是现金类科目，但还没记账，不能算已付）。")
    if accrued_records and paid:
        note += f" 另有 {len(accrued_records)} 笔仅计提未付的记录。"

    return envelope(CheckPeriodPaymentsResult,
        caliber="payment", notes=notes, book_id=book_id, year=table_year,
        period=period.code, locked=bool(period.locked), paid=paid,
        paid_amount=paid_amount, paid_dates=paid_dates,
        accrued_only=accrued_only, unposted_only=unposted_only,
        records=listed, note=note, coverage=coverage,
        # **命中分录按摘要的分布**：已付时是构成已付金额的那些分录，
        # 没有已付时是本期命中的分录（口径与 records[] 一致，含未记账）。
        # 复合科目（「电费」命中「水电费」）里的钱到底记的什么，这里一眼
        # 看得见 —— 而服务端**不替你拆分**。
        matched_summaries=_summary_totals(
            paid_records or (business + visible_unposted)))


# --------------------------------------------------------------------- 工具 7


@mcp_tool(name="ledger_balance", description=_DESC_BALANCE)
def ledger_balance(
    ctx: Context,
    book_id: BookId,
    period_code: PeriodCode = None,
    period_id: Annotated[Optional[int], Field(
        description="期间 id；与 period_code 二选一，id 优先")] = None,
    from_period_code: Annotated[Optional[str], Field(
        description="区间起始期间，格式 YYYY-MM；不传时只查 period_code 一期")] = None,
    subject_scope: Annotated[str, Field(
        description="余额行范围：all 全部 / top 一级 / leaf 末级；合计恒按末级计算",
        json_schema_extra={"enum": ["all", "top", "leaf"]})] = "all",
    subject_ids: Annotated[Optional[list[int]], Field(
        max_length=settings.mcp_max_subjects,
        description=f"只返回这些科目；最多 {settings.mcp_max_subjects} 个，可跨年传同一编码的多个 id")] = None,
    keyword: Annotated[LooseText, Field(
        description="按科目编码或名称过滤余额行，大小写不敏感")] = None,
    include_unposted: IncludeUnposted = True,
    group_by_period: Annotated[bool, Field(
        description="要不要按期间展开：true 时 period_rows 给出窗口内每一期的"
                    "期初/借方/贷方/期末（回答「这个科目每个月进出多少」"
                    "不用再按 12 次单期查询拼）")] = False,
    page: Page = 1,
    page_size: PageSize = None,
) -> LedgerBalanceResult:
    """科目余额表（与界面同一份实现）。

    ``group_by_period=true`` 时额外给出 ``period_rows[]``：窗口内**每一期**
    的期初/借方/贷方/期末（余额带符号），回答「这个科目每个月进出多少」
    不用再按 12 次单期查询拼。没给 ``from_period_code`` 时逐期覆盖该年度
    首期至本期。
    """
    tc = current_tool_context(ctx)
    # 这一行**本身就是闸门**：require_book 先查账套授权（没有 ⇒ 403），
    # 再查账套存在（没有 ⇒ 404）。它不返回需要用的东西，所以不接返回值。
    require_book(tc, book_id)
    db = tc.db

    notes: list[str] = []
    if period_code:
        period = find_period_by_code(db, book_id, period_code)
    elif period_id is not None:
        period = db.get(Period, int(period_id))
        if period is None or period.book_id != book_id:
            raise McpNotFoundError("会计期间不存在")
    else:
        period = current_period(db, book_id)
        if period is None:
            raise McpBadRequest("该账套还没有会计期间")
        notes.append(f"未指定期间，取账套当前在记的那一期 {period.code}。")

    from_period = None
    if from_period_code:
        from_period = find_period_by_code(db, book_id, from_period_code)
        check_range(from_period, period)

    # **枚举参数要校验，不能让它落到「值错了就当 all」。**
    # 以前非法值被悄悄当成 all，调用方拿到一份多行的表还以为是自己要的。
    subject_scope = check_enum(subject_scope, ("all", "top", "leaf"), "subject_scope")

    notes.append(
        "余额表走的是界面同一份实现（ledger/queries.balance_sheet_of_accounts），"
        "同一口径下同一期间的同一行数字与界面必然一致。本次默认含未记账凭证 "
        "—— 与界面余额表的默认开关一致；传 include_unposted=false 就是界面"
        "切到「只看已记账」。")
    notes.append(
        "side 是期末余额所在的借贷方（借/贷/平），按符号判定，不是按科目自然"
        "方向反推；direction 才是科目的自然方向。")
    notes.append(
        "试算合计（check）按明细级科目算，不随 subject_scope 档位变化。")
    notes.append(
        "check 里的合计**恒按末级科目（leaf）算**，与 subject_scope 无关 —— "
        "subject_scope 只决定 rows 里列不列父科目行。所以「all」档位下"
        "**显示行之和 ≠ 合计**（父科目行不计入合计）；每一行的 "
        "included_in_totals 标明它计不计入。")
    if from_period is not None:
        notes.append(
            f"本次是**区间查询**（{from_period.code} ~ {period.code}）："
            f"期初取 {from_period.code} 那一期的期初余额，与单期查询同一口径；"
            f"本期借/贷列装的是**区间**发生额。")

    # 科目表：区间涉及哪几个年度就取哪几个年度的并集 —— 与接口
    # ``GET /api/books/{id}/ledger/balance`` 完全同一句取法。
    subjects = subjects_for_periods(
        db, book_id, [from_period, period] if from_period else [period])
    rows, check = balance_sheet_of_accounts(
        db, book_id, subjects, period, include_unposted,
        from_period=from_period)
    rows = filter_balance_rows(rows, subject_scope)

    requested_codes: Optional[set[str]] = None
    requested_ids = [int(value) for value in (subject_ids or []) if value is not None]
    scope_years = sorted({p.year for p in _window_periods(
        db, book_id, from_period or period, period)})
    if len(requested_ids) > _max_subjects():
        raise McpBadRequest(
            f"这次传了 {len(requested_ids)} 个科目，超过单次上限 "
            f"{_max_subjects()} 个")
    if requested_ids:
        chosen = _subject_map(db, requested_ids)
        for subject_id in requested_ids:
            subject = chosen.get(subject_id)
            if subject is None or subject.book_id != book_id:
                raise McpBadRequest(f"科目 {subject_id} 不存在或不属于该账套")
            if subject.year not in scope_years:
                raise _cross_year_subject_error(subject, scope_years)
        requested_codes = {subject.code for subject in chosen.values()}
    needle = keyword.strip().casefold() if keyword else ""

    def _keep_row(row: dict) -> bool:
        """这一行要不要留（科目过滤 + 关键字过滤）。

        **逐期展开与主表共用这一个判据** —— 两处各写一份，过滤口径就会
        漂移（主表 3 行、逐期 5 行，而调用方看不出为什么）。
        """
        if requested_codes and row["code"] not in requested_codes:
            return False
        if needle:
            if not (needle in str(row.get("code") or "").casefold()
                    or needle in str(row.get("name") or "").casefold()):
                return False
        return True

    rows = [row for row in rows if _keep_row(row)]

    total = len(rows)
    current_page = clamp_page(page)
    # 不传页长时尽量一次返回完整余额表（仍受全局 200 行上限保护）；
    # 传了页长才显式分页。这样小表不改变原有形状，大表也不会无限膨胀。
    max_rows = max(1, int(settings.mcp_max_page_size))
    size = ((min(total, max_rows) if total else max_rows)
            if page_size is None else clamp_page_size(page_size))
    start = (current_page - 1) * size
    rows = rows[start:start + size]
    if requested_codes or keyword or total > size:
        notes.append(
            f"余额行共命中 {total} 行，本次返回第 {current_page} 页"
            f"（每页最多 {size} 行）；试算合计仍覆盖全部科目。")

    natural = {s.id: s for s in subjects}
    out_rows = []
    for row in rows:
        subject = natural.get(row["subject_id"])
        out_rows.append({
            "code": row["code"],
            "name": row["name"],
            "category": row["category"],
            "category_name": CATEGORY_CN.get(row["category"] or "",
                                            row["category"]),
            "direction": (subject.direction if subject is not None else None),
            "opening": money_str(row["opening"]),
            "period_debit": money_str(row["period_debit"]),
            "period_credit": money_str(row["period_credit"]),
            "ytd_debit": money_str(row["ytd_debit"]),
            "ytd_credit": money_str(row["ytd_credit"]),
            "closing": money_str(row["closing"]),
            # 这一列就是 ``display_side`` 的结果（引擎按符号判定），
            # **不是** subject.direction 的反推 —— 早期版本按自然方向判，
            # 会把「短期借款 −1000」显示成「借 1000」。
            "side": row["direction"],
            # **这一行计不计入 check 合计**。合计恒按末级科目算（否则
            # 父级汇总行会重复计数），所以父科目行是 false ——
            # 「显示行之和 ≠ 合计」这件事必须显式可见，否则调用方
            # 手动加总会得到一个偏大的数，还以为账不平。
            "included_in_totals": bool(row.get("is_leaf")),
        })

    out_check = {}
    for key, value in check.items():
        out_check[key] = money_str(value) if isinstance(value, Decimal) else value

    # ----------------------------------------------------------------- 逐期
    #
    # **「这个科目每个月进出多少」不该要人按 12 次单期查询拼。**
    #
    # 数字**逐期**用同一份余额引擎算（``balance_sheet_of_accounts``），
    # 所以每一期都与「单独查那一期」逐字一致 —— 这里不另写一套聚合
    # （同一个口径有两份实现，就是「导出和页面显示对不上」的根子）。
    #
    # **区间要有界**：期数与行数都受闸门管住，否则一次展开几千行，
    # 返回体就把 agent 的上下文吃光了。
    period_rows: list[dict] = []
    period_total = 0
    if group_by_period:
        if from_period is not None:
            window_periods = _window_periods(db, book_id, from_period, period)
        else:
            # 没给 from_period_code：覆盖**该年度首期至本期**（一年 12 期）。
            window_periods = [p for p in all_periods(db, book_id)
                              if p.year == period.year and p.ord <= period.ord]
        if len(window_periods) > MAX_PERIOD_EXPAND:
            raise McpBadRequest(
                f"group_by_period=true 要展开 {len(window_periods)} 期，"
                f"超过单次上限 {MAX_PERIOD_EXPAND} 期；"
                "请用 from_period_code 缩小区间后重试。")
        expected = total * len(window_periods)
        if expected > max_rows:
            raise McpBadRequest(
                f"group_by_period=true 会展开 {expected} 行"
                f"（{len(window_periods)} 期 × {total} 个科目），"
                f"超过单次上限 {max_rows} 行；"
                "请用 subject_ids 或 keyword 缩小到具体科目。")
        for p in window_periods:
            prows, _ = balance_sheet_of_accounts(
                db, book_id, subjects, p, include_unposted)
            for row in filter_balance_rows(prows, subject_scope):
                if not _keep_row(row):
                    continue
                period_rows.append({
                    "period_code": p.code,
                    "code": row["code"],
                    "name": row["name"],
                    "category": row["category"],
                    "category_name": CATEGORY_CN.get(row["category"] or "",
                                                    row["category"]),
                    # **余额带符号（借正贷负）**：逐期看下来方向会变，
                    # 只给绝对值就看不出「3 月还是借方、4 月变贷方」。
                    "opening": money_str(_signed_balance(
                        row["opening"], row.get("opening_direction"))),
                    "debit": money_str(row["period_debit"]),
                    "credit": money_str(row["period_credit"]),
                    "closing": money_str(_signed_balance(
                        row["closing"], row.get("direction"))),
                })
        period_total = len(period_rows)
        notes.append(
            f"group_by_period=true：period_rows 给出 {window_periods[0].code} ~ "
            f"{window_periods[-1].code} 每一期的期初/借方/贷方/期末"
            "（余额带符号：借正贷负），每一期都与单独查那一期一致。")
        if from_period is None:
            notes.append(
                f"未指定 from_period_code，本次逐期覆盖该年度首期至 "
                f"{period.code}。")

    # 期末余额依赖账套首期以来的全部发生额；coverage 只看本期会把早期
    # 未记账凭证藏掉，报出一个错误的 FULL。
    window = [p for p in all_periods(db, book_id) if p.ord <= period.ord]
    coverage = voucher_coverage(
        db, book_id, window, include_unposted=include_unposted)
    if window:
        notes.append(
            f"coverage 覆盖 {window[0].code} ~ {window[-1].code}："
            "期末余额依赖自账套首期至本期的全部发生额，不只是本期。")
    cov_note = coverage_note(coverage)
    if cov_note:
        notes.insert(0, cov_note)
    if include_unposted and (coverage.get("unposted_vouchers") or 0) > 0:
        # **余额含未记账 ⇒ 它是「预计余额」，不是「已入账余额」。**
        # 未记账凭证还能被改、被删，账一记上这个数就会变 —— 不说清楚，
        # agent 会把它当正式账上余额报给用户。
        # 这里**只留定性**：张数由 coverage_note 统一给，而且是**期间级**的
        # （账套自首期至本期、不按科目过滤），写成「本次余额含 N 张」会把别的
        # 科目的未记账凭证算到这几行余额头上。
        notes.append(
            "本次余额是**记账后的预计余额**，不是「已入账余额」—— "
            "未记账凭证记上账（或被改、被删）后这个数会变；"
            "只看已记账请传 include_unposted=false。")

    return envelope(LedgerBalanceResult,
        caliber="ledger", notes=notes, book_id=book_id, year=period.year,
        period=period.code, total=total, page=current_page, page_size=size,
        rows=out_rows, check=out_check,
        totals_scope="leaf", coverage=coverage,
        group_by_period=group_by_period, period_rows=period_rows,
        period_total=period_total)


def _shared_issue_kind(issue: dict) -> str:
    return str(issue.get("kind") or "SHARED_CARD_ISSUE").upper()


def _shared_issue_message(issue: dict, kind: str,
                          row: Optional[dict]) -> str:
    """把插件的链异常拼成一句可定位的中文。

    插件契约补齐 ``message``/``tx_date`` 等字段之前，至少不能把 Python
    dict 的 repr 原样丢给 agent。所有已知定位字段都尽量带上：哪一笔、哪个月、
    哪个账套、余额差多少。
    """
    message = str(issue.get("message") or "").strip()
    if message:
        return message
    parts: list[str] = []
    if row and row.get("tx_date"):
        parts.append("交易 " + " ".join(
            str(row.get(key) or "") for key in ("tx_date", "tx_time")).strip())
    tx_id = issue.get("transaction")
    if tx_id:
        parts.append(f"交易 {tx_id}")
    for key, label in (("transactions", "相关交易"), ("rows", "相关行"),
                       ("month", "月份"), ("book_id", "账套"),
                       ("previous_balance", "上笔余额"),
                       ("next_before_balance", "本笔发生前余额"),
                       ("difference", "差额")):
        value = issue.get(key)
        if value in (None, ""):
            continue
        if isinstance(value, (list, tuple)):
            value = "、".join(str(item) for item in list(value)[:5])
        parts.append(f"{label} {value}")
    return f"共享卡资金线异常 {kind}" + ("：" + "，".join(parts) if parts else "")


def _shared_issue_view(issue: dict, row: Optional[dict]) -> dict:
    """共享卡异常 → 与普通账户分支**同一个** ``FundLineIssue`` 形状。"""
    kind = _shared_issue_kind(issue)

    def text(value) -> str:
        return "" if value is None else str(value)

    def opt_text(value) -> Optional[str]:
        return None if value is None else str(value)

    amount = (row or {}).get("amount")
    if amount is None:
        amount = issue.get("amount")
    return {
        "kind": kind,
        "severity": "error" if kind in fundline._CHAIN_BREAK_KINDS else "warning",
        "message": _shared_issue_message(issue, kind, row),
        # 插件暂时只给 transaction id；能在本页 rows 里找到就带上日期/方向/
        # 金额，找不到也至少把 transaction id 写进 message。
        "tx_date": text((row or {}).get("tx_date") or issue.get("tx_date")),
        "tx_time": text((row or {}).get("tx_time") or issue.get("tx_time")),
        "statement_filename": text(issue.get("statement_filename")),
        "direction": text((row or {}).get("direction") or issue.get("direction")),
        "amount": opt_text(amount),
        "previous_balance": opt_text(issue.get("previous_balance")),
        "expected_balance": opt_text(issue.get("expected_balance")),
        "actual_balance": opt_text(issue.get("actual_balance")
                                   or issue.get("next_before_balance")),
        "difference": opt_text(issue.get("difference")),
    }


def _shared_chain_issues(chain_issues, rows) -> tuple[list[dict], int, int]:
    """→ ``(issues, broken_count, unverifiable_count)``。

    ``kind`` 的判据**复用 fundline 的权威集合**（共享卡插件回传小写，
    这里只做一次 ``upper()``），不在 MCP 里另建一份会漂移的清单。
    """
    rows_by_id = {str(row.get("id")): row for row in rows}
    views: list[dict] = []
    broken = unverifiable = 0
    for raw in chain_issues:
        issue = raw if isinstance(raw, dict) else {"kind": str(raw)}
        tx_id = issue.get("transaction")
        if tx_id is None:
            tx_ids = issue.get("transactions") or []
            if isinstance(tx_ids, (list, tuple)) and tx_ids:
                tx_id = tx_ids[0]
        row = rows_by_id.get(str(tx_id)) if tx_id is not None else None
        view = _shared_issue_view(issue, row)
        views.append(view)
        if view["kind"] in fundline._CHAIN_BREAK_KINDS:
            broken += 1
        if view["kind"] in fundline._UNVERIFIABLE_KINDS:
            unverifiable += 1
    return views, broken, unverifiable


def _shared_card_of_subject(tc, book_id: int, subject_id: int):
    """这个科目登记在哪张共享卡上（没登记 / 插件不可用 → ``None``）。

    **为什么等着一次查询**：同一个银行账户在两本账里常记成两个科目
    （A 账 100201、B 账 100203），它其实是同一张卡。只按科目查资金线，
    agent 拿到的是「只有这一本账、只有宿主那一份对账单」的口径 —— 而
    共用一张卡的其余账套和卡上那份对账单全都看不见。所以查资金线之前
    先问一次：这个科目属于哪张卡。

    ``/cards`` 已经把每张卡的成员（``book_id`` + ``subject_code``）一起
    回来了，不需要再加一条插件路由。
    """
    subject = tc.db.get(Subject, int(subject_id))
    if subject is None or subject.book_id != int(book_id):
        return None
    code = (subject.code or "").strip()
    if not code:
        return None
    try:
        from app.mcp.tools.sharedcard import _call

        cards = _call("/cards").get("cards") or []
    except (McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError):
        return None
    for card in cards:
        for member in card.get("members") or []:
            if int(member.get("book_id") or 0) == int(book_id) \
                    and (member.get("subject_code") or "").strip() == code:
                return card
    return None


def _redirect_to_shared_card(ctx, card, *, month, page, page_size, order,
                             dropped_dates: bool):
    """把「查这个科目的资金线」翻成「查这张卡的资金线」，并把原因说清楚。

    返回体仍是 ``FundLineResult``，只是 ``source_kind`` 变成 ``SHARED_CARD``、
    ``source_id`` 变成 ``shared_card:<id>`` —— agent 后续要用卡的口径继续
    核对（``reconcile_shared_card``）时，手上已经有那个 id 了。
    """
    card_id = int(card["id"])
    # 走裸函数：装饰过的版本会把结果封成 CallToolResult 并再开一次 db 会话。
    inner = getattr(get_fund_line, "__wrapped__", get_fund_line)
    result = inner(ctx, source_id=f"shared_card:{card_id}", month=month,
                   page=page, page_size=page_size, order=order)
    note = (f"这个科目属于共享卡「{card.get('name') or card_id}」，下面给的是"
            "**整张卡**的银行资金线（共用这张卡的各账套看到的是同一份对账单），"
            "不是单账套单科目的口径。账面侧请用 get_shared_card_ledger_line，"
            "两侧一起看用 reconcile_shared_card。")
    if dropped_dates:
        note += "共享卡按月份查询：你传的日期范围没有用上。"
    result.notes.insert(0, note)
    return result


_DESC_FUND_SOURCES = (
    "列出当前账号可查的完整银行账户清单：普通账套的启用中 1002 末级科目按单成员卡列出，"
    "has_statement=false 表示未导入对账单，不表示没有账户或没有收支。"
    "共享卡按跨账套资金卡列出，登记在共享卡上的科目只在卡条目的 members 里出现，"
    "不再单独列成普通账户。将返回的 id 传给 get_fund_line。"
)

_DESC_FUND_LINE = (
    "读取一个资金账户的连续银行资金线。普通账套里的 1002 末级银行科目是单成员资金卡；"
    "跨账套共享卡也是资金卡。先用 list_fund_sources 获取 source_id。"
    "**传的是 account: 但那个科目登记在共享卡上时，本工具会自动改走整张卡的口径**"
    "（返回的 source_kind 为 SHARED_CARD），因为卡只有一份对账单、流水要跨账套看。"
    "资金线跨对账单、跨期间，"
    "按日/时间/余额链排序，可传 order=desc 从最近一笔开始，重复来源可合并但保留全部来源。返回链状态与具体断点；"
    "BROKEN 表示余额接不上，UNVERIFIABLE 表示缺余额或来源歧义。"
    "共享卡的账面线、候选匹配与两侧汇总请使用共享卡对账工具。"
    "本工具不修改任何数据。"
)


@mcp_tool(name="get_fund_line", description=_DESC_FUND_LINE)
def get_fund_line(
    ctx: Context,
    source_id: Annotated[str, Field(
        description="资金卡 id，从 list_fund_sources 获取；ACCOUNT 与 SHARED_CARD 使用同一参数")],
    from_date: Annotated[Optional[str], Field(
        description="起始日期 YYYY-MM-DD（含）；不传表示全部已上传流水")] = None,
    to_date: Annotated[Optional[str], Field(
        description="结束日期 YYYY-MM-DD（含）；不传表示全部已上传流水")] = None,
    month: Annotated[Optional[str], Field(
        description="共享卡可选月份 YYYY-MM；普通账户不要传，与日期参数互斥")] = None,
    page: Page = 1,
    page_size: PageSize = None,
    order: Annotated[str, Field(description="交易顺序：asc 正序（默认）/ desc 倒序；余额始终按完整正序资金线计算")] = "asc",
) -> FundLineResult:
    """读取单成员或跨账套资金卡的连续银行资金线。"""
    order = check_enum(order, ("asc", "desc"), "order")
    tc = current_tool_context(ctx)
    if source_id.startswith("shared_card:"):
        try:
            card_id = int(source_id.removeprefix("shared_card:"))
        except ValueError as exc:
            raise McpBadRequest("资金卡 id 无效；请从 list_fund_sources 获取") from exc
        if from_date or to_date:
            raise McpBadRequest("共享卡查询请使用 month；from_date / to_date 仅用于普通账套账户")
        from app.mcp.tools.sharedcard import _call

        current_page, size = clamp_page(page), clamp_page_size(page_size)
        route = f"/cards/{int(card_id)}/fund-line"
        payload = _call(route, {"month": month, "page": current_page, "page_size": size})
        size = int(payload.get("page_size") or size)
        if order == "desc":
            # 插件按正序分页；取倒序页对应的至多两页，再反转，不重算余额。
            total = int(payload.get("total") or 0)
            start, stop = max(0, total - current_page * size), max(0, total - (current_page - 1) * size)
            descending_rows = []
            if stop > start:
                first_page, last_page = start // size + 1, (stop - 1) // size + 1
                for ascending_page in range(first_page, last_page + 1):
                    segment = payload if ascending_page == current_page else _call(
                        route, {"month": month, "page": ascending_page, "page_size": size})
                    descending_rows.extend(segment.get("rows") or [])
                descending_rows = descending_rows[start % size:start % size + stop - start][::-1]
            payload = dict(payload, rows=descending_rows, page=current_page, page_size=size)
        card = payload.get("card") or {}
        totals = payload.get("totals") or {}
        chain = payload.get("chain") or {}
        rows = [{
            "id": row.get("id"), "tx_date": row.get("tx_date"),
            "tx_time": row.get("tx_time"), "direction": row.get("direction"),
            "amount": row.get("amount"), "balance": row.get("balance"),
            "summary": row.get("summary"), "purpose": row.get("purpose"),
            "counterparty_name": row.get("counterparty"),
            "counterparty_account": "", "source_count": row.get("source_count") or 0,
            "ownership": row.get("ownership"), "owner_book_id": row.get("owner_book_id"),
            "owner_name": row.get("owner_name"), "reconciled": row.get("reconciled"),
            "before_balance": row.get("before_balance"),
        } for row in payload.get("rows") or []]
        total = int(payload.get("total") or 0)
        tc.count(total)
        chain_issues = list(chain.get("issues") or [])
        issue_views, broken_count, unverifiable_count = _shared_chain_issues(
            chain_issues, rows)
        # 插件可能把 issues 截断成前 50 条；**完整条数**以它给的
        # issue_count 为准，不能用截断后的长度冒充。
        issue_total = int(chain.get("issue_count") or len(chain_issues))
        chain_status = "BROKEN" if broken_count else ("OK" if chain.get("ok") else "UNVERIFIABLE")
        members = payload.get("members") or []
        notes = [
            "这是跨账套共享资金卡的银行侧资金线；账面线、候选和整体汇总请使用共享卡对账工具。",
            "余额与去重在整条资金线上计算，分页只影响 rows；共享卡按 month 过滤。",
            "共享卡归创建者所有，插件授权和卡归属均由共享卡服务校验。",
        ]
        if issue_total > len(chain_issues):
            notes.append(
                f"插件只回传前 {len(chain_issues)} 条链异常，"
                f"issue_count={issue_total} 是完整条数；"
                f"broken_count / unverifiable_count 只按已回传的异常统计。")
        return envelope(
            FundLineResult, caliber="bank_statement_line",
            notes=notes, order=order,
            source_kind="SHARED_CARD", source_id=source_id,
            source_name=card.get("name") or "",
            member_book_count=len({member.get("book_id") for member in members
                                   if member.get("book_id") is not None}),
            bank_name=card.get("bank_name") or "", bank_account_no=card.get("account_no") or "",
            from_date=(payload.get("scope") or {}).get("from_date") or "",
            to_date=(payload.get("scope") or {}).get("to_date") or "",
            total=total, page=int(payload.get("page") or 1),
            page_size=int(payload.get("page_size") or 0), rows=rows,
            summary={
                "transaction_count": int(totals.get("count") or total),
                "raw_row_count": int(totals.get("raw_row_count") or total),
                "merged_source_count": int(totals.get("merged_source_count") or 0),
                "statement_count": int(totals.get("statement_count") or 0),
                "income_total": totals.get("income") or "0.00",
                "expense_total": totals.get("expense") or "0.00",
                "net_change": money_str(
                    money_value(totals.get("income")) - money_value(totals.get("expense"))),
                "opening_balance": totals.get("opening"),
                "closing_balance": totals.get("closing"),
                "chain_status": chain_status,
                "issue_count": issue_total, "broken_count": broken_count,
                "unverifiable_count": unverifiable_count,
            },
            issues=issue_views,
        )
    if not source_id.startswith("account:"):
        raise McpBadRequest("资金卡 id 无效；请从 list_fund_sources 获取")
    try:
        _kind, raw_book_id, raw_subject_id = source_id.split(":", 2)
        book_id, subject_id = int(raw_book_id), int(raw_subject_id)
    except ValueError as exc:
        raise McpBadRequest("资金卡 id 无效；请从 list_fund_sources 获取") from exc
    require_book(tc, book_id)
    # **这个科目登记在共享卡上，就按整张卡的口径回答**（用户 2026-11-16）：
    # 只查一本账的那一份对账单，会把共用这张卡的其余账套和「卡只有一份
    # 对账单」这件事整个漏掉，AI 于是照着半本账下结论。
    card = _shared_card_of_subject(tc, book_id, subject_id)
    if card is not None:
        return _redirect_to_shared_card(
            ctx, card, month=month, page=page, page_size=page_size, order=order,
            dropped_dates=bool(from_date or to_date))
    if month is not None:
        raise McpBadRequest("普通账套账户请使用 from_date / to_date，不要传 month")
    try:
        start, end = fundline.parse_date_range(from_date, to_date)
        line = fundline.account_line(tc.db, book_id, subject_id, start, end)
    except ValueError as exc:
        raise McpBadRequest(str(exc)) from exc
    total = len(line["transactions"])
    current_page = clamp_page(page)
    size = clamp_page_size(page_size)
    begin = (current_page - 1) * size
    transactions = line["transactions"] if order == "asc" else list(reversed(line["transactions"]))
    rows = [dict(row, id=str(row.get("id")))
            for row in transactions[begin:begin + size]]
    tc.count(total)
    notes = [
        "这是资金卡的银行侧资金线；普通账套账户可看作只有一个成员的资金卡。"
        "它不含账面分录；共享卡的账面侧请使用共享卡对账工具。",
        "金额是正数，方向 IN=账户余额增加（收入）/ OUT=账户余额减少（支出）。",
        "summary 与 issues 覆盖完整查询范围；rows 只返回当前页。",
        "status 是银行流水处理状态：OPEN 待处理、POSTED 已关联凭证、IGNORED 已忽略、REVIEW 待复核；"
        "POSTED 不代表关联凭证已经记账。银行账号为空表示对账单未提供，不能据此推断账号。",
        "chain_status=BROKEN 表示有明确余额断点；UNVERIFIABLE 表示缺少余额、"
        "来源歧义或解析不完整，不能据此断言连续。",
    ]
    if total:
        notes.append(
            f"共 {total} 笔，本次返回第 {current_page} 页（每页最多 {size} 笔）。")
    else:
        notes.append("该账户在所选范围内没有已解析的银行流水。")
    return envelope(
        FundLineResult,
        caliber="bank_statement_line",
        notes=notes,
        order=order,
        source_kind="ACCOUNT",
        source_id=f"account:{book_id}:{line['account_subject_id']}",
        source_name=line["account_name"],
        member_book_count=1,
        book_id=book_id,
        account_subject_id=line["account_subject_id"],
        account_code=line["account_code"],
        account_name=line["account_name"],
        account_subject_year=line["account_subject_year"],
        bank_account_no=line["bank_account_no"],
        bank_account_nos=line["bank_account_nos"],
        from_date=line["from_date"],
        to_date=line["to_date"],
        total=total,
        page=current_page,
        page_size=size,
        rows=rows,
        summary=line["summary"],
        issues=line["issues"],
    )


@mcp_tool(
    name="list_fund_sources",
    description=_DESC_FUND_SOURCES,
)
def list_fund_sources(ctx: Context) -> FundSourceListResult:
    """列出普通银行账户与跨账套共享卡组成的统一资金卡清单。"""
    tc = current_tool_context(ctx)
    books = accessible_books(tc.db, tc.principal)
    book_ids = [book.id for book, _role in books]
    subjects = []
    statements = []
    if book_ids:
        subjects = list(tc.db.scalars(
            select(Subject).where(
                Subject.book_id.in_(book_ids),
                or_(*[Subject.code.startswith(prefix) for prefix in CASH_SUBJECT_PREFIXES]),
            ).order_by(Subject.book_id, Subject.code, Subject.year.desc(), Subject.id.desc())
        ).all())
        statements = tc.db.scalars(select(BankStatement).where(
            BankStatement.book_id.in_(book_ids))).all()

    latest: dict[tuple[int, str], Subject] = {}
    for subject in subjects:
        latest.setdefault((subject.book_id, subject.code), subject)
    sources = []
    handled: set[int] = set()
    book_names = {book.id: book.name for book, _role in books}
    # **先问一次插件：哪些科目登记在共享卡上。**
    #
    # 这些科目不再单独列成 ACCOUNT —— 同一条流水会以两条 source 出现，
    # 而 ACCOUNT 那条排在前面，agent 十有八九就拿着它去查单账套口径了。
    # 卡那条里的 ``members`` 已经把这几个科目说全了。
    cards = []
    cards_unavailable = False
    try:
        from app.mcp.tools.sharedcard import _call

        cards = _call("/cards").get("cards") or []
    except (McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError):
        cards_unavailable = True
    member_of: dict[tuple[int, str], dict] = {}
    for card in cards:
        for member in card.get("members") or []:
            if not member.get("enabled", True):
                continue
            key = (int(member.get("book_id") or 0),
                   (member.get("subject_code") or "").strip())
            if key[1]:
                member_of.setdefault(key, card)
    for subject in sorted(latest.values(), key=lambda row: (row.book_id, -row.year, row.code)):
        book_id = subject.book_id
        if not subject.is_leaf:
            continue
        aliases = {row.id for row in fundline._account_aliases(tc.db, book_id, subject)}
        if aliases & handled:
            continue
        handled.update(aliases)
        if not subject.active:
            continue
        if (book_id, (subject.code or "").strip()) in member_of:
            continue
        account_statements = [row for row in statements
                              if row.book_id == book_id and row.account_subject_id in aliases]
        bank_names = sorted({row.bank_name.strip() for row in account_statements if row.bank_name.strip()})
        account_nos = sorted({row.account_no.strip() for row in account_statements if row.account_no.strip()})
        sources.append({
            "id": f"account:{book_id}:{subject.id}", "kind": "ACCOUNT",
            "name": subject.name, "bank_name": "、".join(bank_names),
            "account_no": "、".join(account_nos), "book_id": book_id,
            "book_name": book_names.get(book_id, ""), "subject_id": subject.id,
            "subject_code": subject.code, "subject_name": subject.name,
            "subject_year": subject.year, "member_book_count": 1,
            "has_statement": bool(account_statements),
            "statement_note": "已导入对账单" if account_statements else "未导入对账单",
        })

    notes = [
        "普通账套里的银行账户按单成员资金卡列出；共享卡可以由多个账套组成。",
        "普通账户覆盖启用中的 1002 末级科目，同一账户跨年度只列一次；has_statement=false 表示未导入对账单。"
        "subject_name 是科目名，银行或账号为空表示没有可用的对账单字段，不猜测补全。",
        "普通账户 id 格式为 account:账套 id:科目 id；共享卡 id 格式为 shared_card:卡 id。",
        "**登记在共享卡上的科目不再单独列出**：它们由那张卡的 members 表达。"
        "查这类科目的资金线等于查整张卡（get_fund_line 会自动改走卡的口径）。",
    ]
    for card in cards:
        members = card.get("members") or []
        sources.append({
            "id": f"shared_card:{card.get('id')}", "kind": "SHARED_CARD",
            "name": card.get("name") or "", "bank_name": card.get("bank_name") or "",
            "account_no": card.get("account_no") or "",
            "member_book_count": len({member.get("book_id") for member in members
                                       if member.get("book_id") is not None}),
            "members": members,
        })
    if cards_unavailable:
        # **不是「名下没有卡」**：插件没启用/没授权时也走这条 —— 说成
        # 「没有卡」会让 agent 以为这个账套的银行账户就这么多。
        notes.append("共享卡对账功能未启用或当前账号不可用；本次只列出了普通账套银行账户。")

    sources.sort(key=lambda item: (item["kind"], item["name"], item["id"]))
    tc.count(len(sources))
    return envelope(FundSourceListResult, caliber="fund_sources", notes=notes,
                    sources=sources, count=len(sources))


# --------------------------------------------------------------------- 注册


def register(server) -> None:
    """把本模块的工具注册到 MCP 服务上。

    **说明文字一律取函数 docstring**（``fn.__doc__``）—— 也就是装饰器上的
    那个常量。不在这里另写一份：写一份就会被 SDK 的「显式参数优先」规则
    静默覆盖，而覆盖掉的那份说明模型再也看不到。
    """
    for fn, title in (
        (search_vouchers, "检索凭证"),
        (latest_payment, "查最近付款"),
        (check_period_payments, "核对期间付款"),
        (ledger_balance, "查科目余额表"),
        (list_fund_sources, "列资金卡"),
        (get_fund_line, "查资金卡银行线"),
    ):
        add_readonly_tool(
            server, fn, name=fn.__name__, title=title)
