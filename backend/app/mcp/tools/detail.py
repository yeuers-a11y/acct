"""MCP 明细类工具：凭证检索、科目余额、资金卡。

**这一块为什么存在。**
外部 agent 要回答的是「这个账套里发生了什么」「这笔钱是什么时候付出去的」
这类问题，答案落在两个查询工具上：

* ``search_vouchers`` —— 兜底的凭证明细检索（「这个账套里发生了什么」）；
* ``ledger_balance`` —— 科目余额（与界面同一份实现）；
* ``monthly_detail`` —— 某个月的逐笔科目明细（拼「XX 明细表」用）。

**「钱到底付出去没有」要靠调用方自己推导。**
系统里**没有银行流水表、没有收付款单据表**（见计划 §2.2），所以「付出去」
不是任何一张表上的事实。推导的依据必须是**对方科目的编码前缀**，不是「这条
分录落在借方还是贷方」。

``search_vouchers`` 的每条分录都带 ``counterparty_cash``（对方是不是现金类
科目），配上对方分录的科目编码，就能分出这几种状态：

======================  ====================================================
状态                    判据
======================  ====================================================
已付                    费用科目借方 + **现金类**对方（1001/1002/1012）
仅计提未付              费用科目借方 + **负债类**对方（2202 应付账款等）
不是付款                费用科目借方 + **损益类 / 权益类**对方（内部管理费、
                        本年利润等）—— 内部抵消与结转，只动账面不动钱
有凭证但未记账          ``voucher.status == "UNPOSTED"``
本期无记录              该期间该科目一条相关凭证都没有
======================  ====================================================

**内部抵消不是付款依据。** 损益类科目之间的内部抵消（内部管理费、内部租赁
一类）在两本账上同时记一笔收入与一笔费用，两边合起来归零 —— 它证明的是
「账上对冲过」，不是「钱付出去了」；同样，对方是权益类「本年利润」的是
结转损益凭证，也跟付款无关。``counterparty_cash=false`` 只说明**对方不是
现金类**，到底是计提、内部抵消还是结转，要看对方科目的类别 —— 不能把
false 一律读成「没付」。

现金类科目的判据是**编码前缀**（``accounting/organize.CASH_SUBJECT_PREFIXES``，
经 ``app/mcp/caliber.py`` 转出），不是科目类别、也不是分录方向；「收入方」
按**顶层科目名白名单**（收入/收益/补偿）判定。``_counterparty_cash`` 的
实现就在本模块（它只回答「对方是不是现金类」），现金前缀不在这里另写一份。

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
from typing import Annotated, Any, Iterable, Literal, Optional, Union, get_args

from mcp.server.mcpserver import Context
from pydantic import Field
from sqlalchemy import and_, func, not_, or_, select

from app.accounting.organize import carry_forward_clause, is_carry_forward
from app.accounting.vouchers import (
    keyword_entry_exists,
    query_vouchers,
    side_totals,
    split_keyword_tokens,
    version_token,
)
from app.accounting.years import subjects_of
from app.bankstatement import fundline
from app.bankstatement.caliber import CASH_SUBJECT_PREFIXES
from app.core.config import settings
from app.core.voucher_no import seq_expr, seq_of
from app.ledger.engine import display_side
from app.ledger.queries import (
    balance_sheet_of_accounts,
    detail_ledger,
    filter_balance_rows,
    subjects_for_periods,
)
from app.models import BankStatement, BankStatementRow, Entry, Period, Subject, UserBook, Voucher

from app.mcp.auth import accessible_books
from app.mcp.caliber import (
    CATEGORY_CN,
    McpPeriodError,
    all_periods,
    build_subject_paths,
    build_subject_paths_from_loaded,
    check_enum,
    check_range,
    clamp_page,
    clamp_page_size,
    clause_matches_text,
    current_period,
    decompose_search_clauses,
    find_period_by_code,
    is_cash_code,
    iso,
    match_keyword,
    money_str,
    money_value,
    months_between,
    parse_date,
    resolve_year,
    split_keywords,
    split_keywords_with_overflow,
    subject_dict,
)
from app.mcp.coverage import coverage_note, voucher_coverage
from app.mcp.errors import (
    McpBadRequest,
    McpForbiddenError,
    McpInternalError,
    McpNotFoundError,
    McpNotSupportedError,
)
from app.mcp.schemas import (
    AccountLedgerLineResult,
    FundLineResult,
    FundSourceListResult,
    LedgerBalanceResult,
    MonthlyDetailResult,
    SearchVouchersResult,
)
from app.mcp.tools.base import (
    BookId,
    IncludeUnposted,
    LooseText,
    Page,
    PageSize,
    PeriodCode,
    Year,
    add_readonly_tool,
    current_tool_context,
    envelope,
    mcp_tool,
    paging_block,
    require_book,
)

# --------------------------------------------------------------------- 常量

#: 透视（``group_by``）一次最多取回多少张凭证。
#:
#: 普通检索是分页查询，翻一页只取一页；**透视**要的是「整批命中凭证」的
#: 合计，必须把命中集合整份取回来，所以仍然需要这道闸：超过它就要求 agent
#: 缩小日期范围，而不是给它一份只算了前 N 张的「合计」。
#:
#: **实际生效值是 ``settings.mcp_max_merge_vouchers``**（默认 2000，与这里
#: 一致）。这个常量只作为兜底默认值 —— 配置才是唯一的口径来源。
MERGE_FETCH_LIMIT = 2000

#: 一次最多允许传多少个科目。
#:
#: 这条闸只约束**显式传入**的 ``subject_ids``（说不清意图的形状）；``subject_keyword``
#: 的命中和父科目展开都是**一条 IN 查询**，不受它管 —— 结果仍受分页与透视上限约束。
#:
#: **实际生效值是 ``settings.mcp_max_subjects``**（默认 60）。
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
    """透视（``group_by``）一次最多取回多少张凭证（配置为准）。"""
    return max(1, int(getattr(settings, "mcp_max_merge_vouchers", MERGE_FETCH_LIMIT)))


# --------------------------------------------------------------------- 描述

_DESC_SEARCH = (
    "检索账套里的凭证。可按年度、科目、关键字、日期区间、金额区间筛选，"
    "结果分页返回（带过滤后的总条数）。"
    "**默认已记账与未记账凭证都读**（当期通常还没结账，未记账凭证是常态；"
    "每张凭证都带 status 标明记账状态）；要只看已记账请传 include_unposted=false。"
    "status 不传时按 include_unposted 决定，显式传了以你传的为准。"
    "默认只返回凭证头和合计；要逐条分录请传 include_entries=true。"
    "科目可以传父科目：会自动展开到它的末级科目再查（凭证只挂末级），"
    "不会静默返回 0 条。"
    "注意：keyword 只搜凭证号、备注与分录摘要（支持空格多词 AND），**不搜科目名** —— "
    "按科目名找请用 subject_keyword（先按编码/名称解析成科目）；"
    "拿不准词在科目还是摘要里时，可直接传 any_keyword（同时搜凭证文字与科目名/编码，空格多词 AND）。"
    "min_amount/max_amount 筛的是**单条分录**金额，不是整张凭证合计；要按整张凭证合计反查请用 "
    "voucher_total_min/voucher_total_max；需要同时命中红字负数时传 match_abs_amount=true。"
    "**默认一次只查一个会计年度**：显式的 date_from/date_to 超出该年度窗口会直接"
    "报错（不会被悄悄夹窄）；需要跨年检索时请传 years=[2025,2026] 或 all_years=true"
    "（仍受单次跨月上限约束），或改用 global_search。"
    "当查询返回 0 条时，服务端会自动探测并在 hints[] 里给出其他年度/其他账套/科目表/银行流水/红字线索。"
    "group_by 的分组**默认按 |净额| 降序取前 group_limit 组（默认 50）**，"
    "group_total 与 group_totals 仍是全部分组的数，翻页用 group_page。"
    "每条分录带 `counterparty_cash`（对方是不是现金类科目）：对方是现金类"
    "（1001/1002/1012）⇒ 钱付了；对方是负债类 ⇒ 只计提没付。"
    "**对方是损益类或权益类 ⇒ 这条不是付款依据**：损益类对方多半是内部抵消"
    "（内部管理费、内部租赁一类：两边账上同时记收入与费用），权益类对方是"
    "结转本年利润 —— 都只动账面、不动钱，既不能当成钱付出去了，也不能当成"
    "计提了还没付。`counterparty_cash=false` **不等于没付**，看对方科目类别再判。"
    "付款金额按**整张凭证**里该科目的分录合计，不要只取其中一条。"
    "每一张凭证都带 `version`（乐观锁令牌）与 `attachments`（附单据张数）："
    "要**修改**一张未记账凭证时，先用 status=UNPOSTED 配 include_entries=true "
    "把它查全，再把 `version` 原样带进提案的 expected_version。"
    "传 entries_filter=match_only 时，分录只给命中过滤条件的那几条（同一张"
    "凭证的合计仍按整张算）—— 查多租户/多笔合并的复合凭证时强烈建议传它，避免无关分录撑大返回体触发 artifact。"
    "若分录来自多借多贷复合凭证且对侧同时含现金与非现金科目，分录会标 counterparty_cash_ambiguous=true，提示结合摘要核实收付款。"
    "**exclude_carry_forward 在本工具默认「含」结转**，与 monthly_detail 默认"
    "「剔除」相反 —— 统计收入/费用要显式传 exclude_carry_forward=true。"
    "**返回体形状（键名以这里为准，别再自己探）**：凭证数组在顶层的 `items[]`；"
    "每张凭证的键是 voucher_id / voucher_no / voucher_date / status / source / "
    "remark / attachments / version / period_code / total_debit / total_credit / "
    "is_carry_forward，传 include_entries 时另有 entries[]（每条 subject_id / "
    "subject_code / subject_name / subject_path / direction / amount / summary / "
    "counterparty_cash）。顶层另有 total / page / page_size / paging / "
    "matched_entries / coverage / requested_range / actual_range。"
    "分页看 paging：page_size_effective 是**实际页长**（超上限会被夹住，"
    "capped_by=max_page_size），returned 是**本次内联了几张** —— 带 "
    "include_entries 的页超过返回体阈值时会被截成前若干张预览（完整数据在 "
    "artifact），此时 returned < page_size_effective，**那不是页长变小了**，"
    "翻页仍按 page_size_effective 算。"
)

_DESC_BALANCE = (
    "科目余额表。与界面上的「科目余额表」是**同一份实现**（"
    "ledger/queries.balance_sheet_of_accounts），所以同一期间的同一行数字"
    "必然一致。side 是期末余额所在的借贷方（借/贷/平），按**符号**判定，"
    "不是按科目自然方向反推。"
    "每一行都带 subject_id 与完整科目路径 path —— search_vouchers / get_account_ledger_line 要的是"
    "id，不用再拿 code 去 find_subjects 换一遍；keyword 也支持按完整路径与混合标识（如 '押金 2#712'）匹配。"
    "**默认只返回有余额或发生额的行**（全 0 的科目不返回，免得 200 行里 80% 是 "
    "0.00）；看全表请传 include_zero=true。total 是**本次过滤后**的行数，"
    "check 合计恒按末级科目算（父科目行不计入）。"
    "损益类行的本期借贷方**含结转**（已结账月份的贷方与借方会被结转冲平）："
    "contains_carry_forward 标出含结转的行（本期窗口或本年累计里含结转都算），"
    "要剔除请传 exclude_carry_forward=true"
    "（只影响损益类科目的本期/本年发生额与期末）。"
    "group_by_period=true 时 period_rows 给出窗口内**每一期**的期初/借方/"
    "贷方/期末（余额带符号），回答「这个科目每个月进出多少」不用再按 12 次"
    "单期查询拼。"
    "默认**含未记账凭证**（与界面上余额表的默认开关一致）；只看已记账请传 "
    "include_unposted=false。"
    "输出体积：numeric=true 让金额变成 JSON 数字（便于加总）；format=tsv 配 "
    "fields=code,name,closing 给一张制表符分隔的紧凑表（这时 rows 为空）。"
    "**exclude_carry_forward 在本工具默认 false（含结转）**，与 monthly_detail "
    "默认 true（剔除）相反 —— 统计收入/费用要显式传 true。"
    "支持 code_prefixes 一次查多个编码前缀（如 ['1001','1002','1012'] 一次查全货币资金，"
    "或 ['1122','1221','2202','2241'] 一次查往来余额）；"
    "传 book_ids 可一次看**多本账**（需传共同 period_code，拒收账套内 period_id / subject_ids），"
    "结果逐本放在 books[] 里，顶层仍属于锚点 book_id，**不提供跨账套合计**。"
    "返回体形状：rows[] 是余额行（顶层），试算合计在 check，逐期行在 period_rows"
    "（group_by_period=true 时）；分页看 paging.page_size_effective / returned。"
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
    if len(years) == 1:
        fix_hint = f"find_subjects 的 year={years[0]}"
    else:
        fix_hint = f"按单个年度分别调用 find_subjects，例如 year={years[0]}（目标年度：{scope}）"
    return McpBadRequest(
        f"科目 {subject.id}（{subject.code} {subject.name}）属于 {subject.year} "
        f"年度科目表，与本次查询的 {scope} 年度不是同一份 —— 每个会计年度各有一份"
        "科目表，同一编码在两个年度是两个 id。请按本次查询的年度重新取科目"
        f"（{fix_hint}）。")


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
    """透视前对整批命中凭证排序的键。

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


def _resolve_period(db, book_id: int, period_code: Optional[str],
                    period_id: Optional[int]) -> Optional[Period]:
    """找本次要查的期间（两个都没给时返回 None，由调用方取「当前那一期」）。

    **两个都给了以 id 为准**（id 更精确，不会歧义）—— 与 ``analysis.py`` 的
    ``_find_period`` 同一句规矩。以前这里是「先判 period_code」，而参数说明
    写着「id 优先」：说明与实现各说各话，调用方按说明传两个参数会拿到
    另一个期间。
    """
    if period_id is not None:
        period = db.get(Period, int(period_id))
        if period is None or period.book_id != book_id:
            raise McpNotFoundError("会计期间不存在")
        return period
    if period_code:
        return find_period_by_code(db, book_id, period_code)
    return None


def _leaf_ids(db, book_id: int, year: int,
              subject_ids: Iterable[int]) -> list[int]:
    """把传入的科目换成**末级科目** id 集合（父科目自动展开到它的叶子）。

    凭证只挂末级科目（见 ``accounting/vouchers.py`` 的录入校验），拿父科目 id
    查分录必然是 0 条 —— 而 ``total: 0`` 看起来与「这个月没有发生额」一模一样。
    所以父科目不报错、也不返回空，直接展开：这是调用方本来想问的那批分录。

    **但父科目自己也要留着。** 库里可以存在**挂在非末级科目上的历史分录**
    （``accounting/vouchers.py`` 的 ``legacy_non_leaf`` 豁免就是为它们留的：
    「会计早于末级校验就在凭证上挂了非末级科目，后来那个科目被加了子节点」）。
    只留叶子的话，那条历史分录一条都匹配不到 —— 与「这个月没有发生额」长得
    一模一样的 0，而且还会附一句「凭证只挂末级科目」替它背书。

    **遍历带 seen 集合**：导入数据里真的出现过父指针成环的科目
    （``organize.py`` 的 ``_ROOT_WALK_GUARD`` 就是为它准备的），环了不死循环。
    """
    rows = subjects_of(db, book_id, year)
    children: dict[int, list[int]] = {}
    for subject in rows:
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


def _codes_with_descendants(subjects: Iterable[Subject],
                            roots: Iterable[Subject]) -> set[str]:
    """这些科目**连同它们的下级**的编码集合。

    余额表按科目行返回：只认父科目自己的那一行时，``subject_scope=leaf``
    会把父科目行滤掉，于是「传了父科目却一行都没有」—— 与凭证查询里拿父
    科目 id 得到 0 条是同一个坑。这里把下级一并收进来。

    **遍历带 seen 集合**：父指针成环的导入数据不会把这里变成死循环。
    """
    by_parent: dict[int, list[Subject]] = {}
    for subject in subjects:
        if subject.parent_id is not None:
            by_parent.setdefault(subject.parent_id, []).append(subject)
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
            stack.extend(by_parent.get(current.id, []))
    return out


def _money_view(value: Decimal, numeric: bool):
    """金额出参：默认两位小数字符串，``numeric=true`` 时给 JSON 数字。"""
    return float(value) if numeric else money_str(value)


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


def _is_compound_cash_ambiguous(entry: Entry, entries, subjects) -> bool:
    """多借多贷复合凭证且对侧同时含现金类与非现金类科目时，按凭证判定的 counterparty_cash 存在歧义。"""
    same_side = 0
    opp_cash = False
    opp_non_cash = False
    for other in entries:
        if other.direction == entry.direction:
            same_side += 1
        else:
            subject = subjects.get(other.subject_id)
            if subject is not None and is_cash_code(subject.code):
                opp_cash = True
            else:
                opp_non_cash = True
    return same_side > 1 and opp_cash and opp_non_cash


def _fetch_all_matching(db, book_id, subject_ids, *, from_period, to_period,
                        years=None,
                        date_from, date_to, status, keyword, min_amount,
                        max_amount, sort,
                        any_keyword_tokens=None,
                        match_abs_amount=False,
                        exclude_carry_forward=False,
                        voucher_total_min=None, voucher_total_max=None,
                        limit_hint="透视") -> list[Voucher]:
    """取**全部**命中的凭证（透视与方向过滤用），带上限闸门。

    **为什么不能只聚合当前这一页。** ``group_by`` 要回答的是
    「2025 年电费一共多少」——那是**整批**命中凭证的合计。拿当前页（默认
    50 张）去汇总，报出来的数就是错的，而且看着还挺正常。

    上限用 ``settings.mcp_max_merge_vouchers``（默认 2000 张），超了直接报错
    并说清怎么缩小范围 —— 宁可让调用方缩小区间，也不要给一份只算了前 2000 张
    的「合计」。
    """
    limit = _max_merge_vouchers()
    rows, total = query_vouchers(
        db, book_id, from_period=from_period, to_period=to_period,
        years=years,
        date_from=date_from, date_to=date_to, status=status,
        keyword=keyword, any_keyword_tokens=any_keyword_tokens,
        min_amount=min_amount, max_amount=max_amount,
        match_abs_amount=match_abs_amount,
        subject_ids=subject_ids or None,
        voucher_total_min=voucher_total_min,
        voucher_total_max=voucher_total_max,
        subject_id=None, exclude_carry_forward=exclude_carry_forward,
        page=1, page_size=limit, sort=sort)
    if total > len(rows):
        raise McpBadRequest(
            f"这个区间里命中的凭证有 {total} 张，超过{limit_hint}上限 "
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
    to_period: Period, years: Optional[list[int]] = None,
    date_from, date_to, status: Optional[str],
    keyword: Optional[str], min_amount: Optional[Decimal],
    max_amount: Optional[Decimal], exclude_carry_forward: bool,
    any_keyword_tokens: Optional[list[tuple[str, list[int]]]] = None,
    match_abs_amount: bool = False,
    voucher_total_min: Optional[Decimal] = None,
    voucher_total_max: Optional[Decimal] = None,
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
    if years is not None:
        selected = selected.where(Period.year.in_(list(years)))
    if date_from is not None:
        selected = selected.where(Voucher.voucher_date >= date_from)
    if date_to is not None:
        selected = selected.where(Voucher.voucher_date <= date_to)
    if status:
        selected = selected.where(Voucher.status == status)
    allowed_ords: Optional[list[int]] = None
    if years is not None:
        allowed_ords = list(db.scalars(
            select(Period.ord).where(
                Period.book_id == book_id,
                Period.ord >= from_period.ord,
                Period.ord <= to_period.ord,
                Period.year.in_(list(years)),
            )
        ).all())
        if not allowed_ords:
            return 0
    ord_conds = (
        [Entry.period_ord.in_(allowed_ords)]
        if allowed_ords is not None
        else [Entry.period_ord >= from_period.ord, Entry.period_ord <= to_period.ord]
    )
    if subject_ids:
        selected = selected.where(Voucher.id.in_(
            select(Entry.voucher_id).where(
                Entry.book_id == book_id,
                *ord_conds,
                Entry.subject_id.in_(subject_ids),
            )))
    amount_clauses = []
    amt_expr = func.abs(Entry.amount) if match_abs_amount else Entry.amount
    if min_amount is not None:
        amount_clauses.append(amt_expr >= (abs(min_amount) if match_abs_amount else min_amount))
    if max_amount is not None:
        amount_clauses.append(amt_expr <= (abs(max_amount) if match_abs_amount else max_amount))
    if amount_clauses:
        selected = selected.where(Voucher.id.in_(
            select(Entry.voucher_id).where(
                Entry.book_id == book_id,
                *ord_conds,
                *amount_clauses,
            )))
    if voucher_total_min is not None or voucher_total_max is not None:
        total_q = (select(Entry.voucher_id)
                   .where(
                       Entry.book_id == book_id,
                       *ord_conds,
                       Entry.direction == "DEBIT",
                   )
                   .group_by(Entry.voucher_id))
        sum_expr = func.abs(func.sum(Entry.amount)) if match_abs_amount else func.sum(Entry.amount)
        if voucher_total_min is not None:
            total_q = total_q.having(
                sum_expr >= (abs(voucher_total_min) if match_abs_amount else voucher_total_min))
        if voucher_total_max is not None:
            total_q = total_q.having(
                sum_expr <= (abs(voucher_total_max) if match_abs_amount else voucher_total_max))
        selected = selected.where(Voucher.id.in_(total_q))
    kw_tokens = split_keyword_tokens(keyword) if keyword else []
    for tok in kw_tokens:
        like = f"%{tok}%"
        selected = selected.where(or_(
            Voucher.voucher_no.ilike(like),
            Voucher.remark.ilike(like),
            keyword_entry_exists(book_id, tok),
        ))
    if any_keyword_tokens:
        for tok, sids in any_keyword_tokens:
            like = f"%{tok}%"
            selected = selected.where(or_(
                Voucher.voucher_no.ilike(like),
                Voucher.remark.ilike(like),
                keyword_entry_exists(book_id, tok, extra_subject_ids=sids or None),
            ))
    if exclude_carry_forward:
        # 子查询按外层同一段期间收窄（外层凭证集合本来就在这段期间里）。
        selected = selected.where(not_(carry_forward_clause(
            book_id, from_ord=from_period.ord, to_ord=to_period.ord)))

    entry_filters = []
    if subject_ids:
        entry_filters.append(Entry.subject_id.in_(subject_ids))
    if amount_clauses:
        entry_filters.append(and_(*amount_clauses))
    if kw_tokens:
        entry_filters.append(or_(*[
            or_(
                Voucher.voucher_no.ilike(f"%{tok}%"),
                Voucher.remark.ilike(f"%{tok}%"),
                Entry.summary.ilike(f"%{tok}%"),
            )
            for tok in kw_tokens
        ]))
    if any_keyword_tokens:
        any_entry_preds = []
        for tok, sids in any_keyword_tokens:
            like = f"%{tok}%"
            parts = [
                Voucher.voucher_no.ilike(like),
                Voucher.remark.ilike(like),
                Entry.summary.ilike(like),
            ]
            if sids:
                parts.append(Entry.subject_id.in_(sids))
            any_entry_preds.append(or_(*parts))
        entry_filters.append(or_(*any_entry_preds))
    stmt = (
        select(func.count(Entry.id))
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .where(Entry.book_id == book_id, Entry.voucher_id.in_(selected))
    )
    if entry_filters:
        stmt = stmt.where(or_(*entry_filters))
    return int(db.scalar(stmt) or 0)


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


_ZERO = Decimal("0")


def _carry_forward_amounts(db, book_id: int, first_ord: int, last_ord: int,
                           subjects: Iterable[Subject],
                           include_unposted: bool = True
                           ) -> dict[tuple[str, int], list[Decimal]]:
    """结转凭证在窗口内的发生额：``{(科目编码, 期间 ord): [借, 贷]}``。

    **按编码而不是科目 id，并且向上卷到所有上级科目。** 余额表可能同时列
    父科目行与子科目行，父行的数字就是下级的汇总；只按叶子 id 记，父行会
    留着结转没剔、``contains_carry_forward`` 也是 false —— 同一张表里两种
    口径。按编码还顺带解决了跨年区间（同一编码在两年是两个 id）。

    **一次聚合查询**，调用方按区间自己折。判据与 ``search_vouchers`` 的
    ``exclude_carry_forward`` 同一条（``organize.carry_forward_clause``），
    不在这里另写一份「什么是结转凭证」。

    **记账状态跟余额引擎一致（``include_unposted``）。** 余额行来自
    ``balance_sheet_of_accounts``，它按 ``include_unposted`` 决定要不要
    未记账凭证；这里若不看状态，就会把「引擎根本没算进来的那张未记账结转」
    再减一次 —— 期末凭空翻倍、贷方出现负数，而行内仍然自洽（期初+借−贷=期末），
    看不出来。首次结转生成的结转凭证**恒为未记账**（``periods.py`` 的
    ``keep_posted``），所以这不是假想形态。
    """
    stmt = (
        select(Subject.code, Entry.direction, Period.ord,
               func.sum(Entry.amount))
        .join(Subject, Subject.id == Entry.subject_id)
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Period, Period.id == Voucher.period_id)
        .where(Voucher.book_id == book_id,
               and_(carry_forward_clause(book_id, from_ord=first_ord,
                                         to_ord=last_ord),
                    Period.ord >= first_ord, Period.ord <= last_ord))
        .group_by(Subject.code, Entry.direction, Period.ord))
    if not include_unposted:
        stmt = stmt.where(Voucher.status == "POSTED")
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


def _fold_amounts(amounts: dict[tuple[str, int], list[Decimal]],
                  first_ord: int, last_ord: int) -> dict[str, list[Decimal]]:
    """逐期金额 → 按科目编码折合计数（区间 ``first_ord``~``last_ord``）。"""
    out: dict[str, list[Decimal]] = {}
    for (code, ord_), (debit, credit) in amounts.items():
        if first_ord <= ord_ <= last_ord:
            slot = out.setdefault(code, [_ZERO, _ZERO])
            slot[0] += debit
            slot[1] += credit
    return out


def _without_carry_forward(row: dict, debit: Decimal, credit: Decimal,
                           ytd_debit: Decimal, ytd_credit: Decimal) -> dict:
    """损益类行剔除结转后的样子（期末与 side 一起重算）。

    结转分录把损益余额搬到「本年利润」：一张收入科目上「贷 11,247.58 +
    借 11,247.58（结转）」，期末为 0。剔掉结转后，本期发生额与期末都回到
    结转前的账（贷方 11,247.58、期末 −11,247.58）—— 那才是「本月收入」。

    **本期减窗口内的结转，本年累计与期末减本年度的结转。** 期末余额装的是
    「到本期为止的一切」，所以减结转时必须减**本年度全部**结转 —— 只减窗口
    里的那些，9 月结转过的科目在 11 月查出来仍是一张「被结转冲平的账」，
    而返回的说明写着「期末不含结转」。
    """
    # 期末回到「假如本年度没有结转」的余额：带符号余额减去本年度结转的
    # 借方、加上结转的贷方。
    signed = (_signed_balance(row["closing"], row.get("direction"))
              - ytd_debit + ytd_credit)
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
    """这些列里有没有一个不是 0（用来隐藏「全 0」的科目行）。"""
    return any(row.get(key) for key in keys)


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


# --------------------------------------------------------------------- 凭证检索


def _leaf_ids_for_years(
    db,
    book_id: int,
    target_years: list[int],
    subject_ids: Iterable[int],
    *,
    map_by_code: bool = False,
) -> list[int]:
    """把传入科目展开到末级（支持跨多个年度科目表，按年度各自展开）。

    ``map_by_code=True`` 时会把传入科目 id 对应的编码自动映射到 ``target_years``
    所有目标年度的同编码科目，再按各年度各自展开末级 —— 避免跨年查同一科目时
    只传一个年度 id 而静默漏掉其他年度。
    """
    rows = list(db.scalars(
        select(Subject).where(
            Subject.book_id == book_id,
            Subject.year.in_(target_years),
        )
    ).all())
    children: dict[int, list[int]] = {}
    for subject in rows:
        if subject.parent_id is not None:
            children.setdefault(subject.parent_id, []).append(subject.id)
    seed_ids: set[int] = {int(s) for s in subject_ids}
    if map_by_code and seed_ids:
        seed_codes = {s.code for s in rows if s.id in seed_ids}
        if seed_codes:
            seed_ids |= {s.id for s in rows if s.code in seed_codes}
    out: set[int] = set(seed_ids)
    for sid in seed_ids:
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


def _search_vouchers_zero_hints(
    tc,
    *,
    book_id: int,
    target_years: list[int],
    multi_year: bool,
    keyword: Optional[str],
    any_keyword: Optional[str],
    subject_keyword: Optional[str],
    min_amt: Optional[Decimal],
    max_amt: Optional[Decimal],
    match_abs_amount: bool,
    status_filter: Optional[str],
) -> list[str]:
    """0 命中冷路径的智能指路探测（正常有结果时完全不执行）。"""
    db = tc.db
    hints: list[str] = []
    kw_tokens = split_keywords(keyword)
    any_tokens = split_keywords(any_keyword)
    probe_tokens = any_tokens or kw_tokens

    # 1) 传了 keyword（且没传 any_keyword）→ 看是不是命中了本年科目名/编码
    if kw_tokens and not any_tokens:
        sub_conds = [
            Subject.book_id == book_id,
            Subject.year.in_(target_years),
        ]
        for tok in kw_tokens:
            like = f"%{tok}%"
            sub_conds.append(or_(Subject.code.ilike(like), Subject.name.ilike(like)))
        sub_hits = list(db.scalars(
            select(Subject).where(*sub_conds).order_by(Subject.code).limit(4)
        ).all())
        if sub_hits:
            preview = "、".join(f"{s.code} {s.name}" for s in sub_hits[:3])
            hints.append(
                f"关键词「{keyword}」在科目表里命中了科目（如 {preview}），但 keyword 不搜科目名；"
                "请改用 subject_keyword 或 any_keyword。")

    # 2) 单年查询 0 命中 → 查本账套其他年度是否有命中
    if not multi_year and (probe_tokens or min_amt is not None or max_amt is not None):
        other_stmt = (
            select(Period.year)
            .join(Voucher, Voucher.period_id == Period.id)
            .where(
                Voucher.book_id == book_id,
                Period.book_id == book_id,
                Period.year.notin_(target_years),
            )
            .distinct()
        )
        if status_filter:
            other_stmt = other_stmt.where(Voucher.status == status_filter)
        for tok in probe_tokens:
            like = f"%{tok}%"
            other_stmt = other_stmt.where(or_(
                Voucher.voucher_no.ilike(like),
                Voucher.remark.ilike(like),
                keyword_entry_exists(book_id, tok),
            ))
        if min_amt is not None or max_amt is not None:
            amt_expr = func.abs(Entry.amount) if match_abs_amount else Entry.amount
            ac = [Entry.book_id == book_id]
            if min_amt is not None:
                ac.append(amt_expr >= (abs(min_amt) if match_abs_amount else min_amt))
            if max_amt is not None:
                ac.append(amt_expr <= (abs(max_amt) if match_abs_amount else max_amt))
            other_stmt = other_stmt.where(Voucher.id.in_(select(Entry.voucher_id).where(*ac)))
        other_years = sorted(int(y) for y in db.scalars(other_stmt.limit(6)).all())
        if other_years:
            years_txt = "、".join(str(y) for y in other_years)
            total_book_periods = len(all_periods(db, book_id))
            max_months = max(1, int(settings.mcp_max_range_months))
            if total_book_periods <= max_months:
                cross_tip = f"可指定 year={other_years[-1]} 或传 all_years=true 跨年检索。"
            else:
                sample_years = other_years[-max(1, max_months // 12):]
                cross_tip = (
                    f"可指定 year={other_years[-1]} 或传 years={sample_years}"
                    f"（该账套共 {total_book_periods} 期，超过单次 {max_months} 个月上限，不建议直接 all_years=true）。"
                )
            hints.append(
                f"本账套在 {target_years[0]} 年没有命中，但在 {years_txt} 年有匹配凭证；"
                + cross_tip)

    # 3) 金额查空（未开绝对值）→ 看红字负数或整张凭证合计是否命中
    if (min_amt is not None or max_amt is not None) and not match_abs_amount:
        lo_abs = abs(min_amt) if min_amt is not None else None
        hi_abs = abs(max_amt) if max_amt is not None else None
        if lo_abs is not None and hi_abs is not None and lo_abs > hi_abs:
            lo_abs, hi_abs = hi_abs, lo_abs
        neg_conds = [
            Entry.book_id == book_id,
            Entry.amount < 0,
            Period.year.in_(target_years),
        ]
        if lo_abs is not None:
            neg_conds.append(func.abs(Entry.amount) >= lo_abs)
        if hi_abs is not None:
            neg_conds.append(func.abs(Entry.amount) <= hi_abs)
        has_red = db.scalar(
            select(Entry.id)
            .join(Period, and_(Period.book_id == Entry.book_id, Period.ord == Entry.period_ord))
            .where(*neg_conds)
            .limit(1)
        ) is not None
        if has_red:
            hints.append("本账套存在对应金额的**红字（负数）分录**，请加传 match_abs_amount=true 检索。")

        tot_q = (
            select(Entry.voucher_id)
            .join(Period, and_(Period.book_id == Entry.book_id, Period.ord == Entry.period_ord))
            .where(
                Entry.book_id == book_id,
                Period.year.in_(target_years),
                Entry.direction == "DEBIT",
            )
            .group_by(Entry.voucher_id)
        )
        if min_amt is not None:
            tot_q = tot_q.having(func.sum(Entry.amount) >= min_amt)
        if max_amt is not None:
            tot_q = tot_q.having(func.sum(Entry.amount) <= max_amt)
        if db.scalar(tot_q.limit(1)) is not None:
            hints.append(
                "单条分录未命中该金额，但存在**整张凭证借方合计**符合该金额的凭证；"
                "请改用 voucher_total_min / voucher_total_max 反查。")

    # 4) 查本账套银行对账单里是否有对应流水（说明钱动了但账上未入凭证）
    if probe_tokens or min_amt is not None or max_amt is not None:
        b_conds = [BankStatementRow.book_id == book_id]
        for tok in probe_tokens:
            like = f"%{tok}%"
            b_conds.append(or_(
                BankStatementRow.summary.ilike(like),
                BankStatementRow.purpose.ilike(like),
                BankStatementRow.counterparty_name.ilike(like),
            ))
        if min_amt is not None:
            b_conds.append(func.abs(BankStatementRow.amount) >= abs(min_amt))
        if max_amt is not None:
            b_conds.append(func.abs(BankStatementRow.amount) <= abs(max_amt))
        bank_hit_cnt = int(db.scalar(
            select(func.count(BankStatementRow.id)).where(*b_conds)
        ) or 0)
        if bank_hit_cnt > 0:
            hints.append(
                f"账上未查到凭证，但本账套银行对账单里有 {bank_hit_cnt} 条匹配流水（可能尚未入账）；"
                "可调用 list_fund_sources 与 get_fund_line 核对银行侧。")

    # 5) 查其他有权限的活跃账套是否有命中 → 引导 global_search
    if probe_tokens or min_amt is not None or max_amt is not None:
        auth_rows = accessible_books(db, tc.principal)
        other_books = {b.id: b for b, _role in auth_rows if b.id != book_id}
        if other_books:
            arch_ids = set(db.scalars(
                select(UserBook.book_id).where(
                    UserBook.user_id == tc.principal.user_id,
                    UserBook.book_id.in_(list(other_books.keys())),
                    UserBook.archived.is_(True),
                )
            ).all())
            candidate_ids = [bid for bid in other_books if bid not in arch_ids]
            if candidate_ids:
                from sqlalchemy.orm import aliased as _aliased
                ob_stmt = select(Voucher.book_id).where(Voucher.book_id.in_(candidate_ids)).distinct()
                for tok in probe_tokens:
                    like = f"%{tok}%"
                    ea = _aliased(Entry)
                    ob_stmt = ob_stmt.where(or_(
                        Voucher.voucher_no.ilike(like),
                        Voucher.remark.ilike(like),
                        select(ea.id).where(
                            ea.book_id == Voucher.book_id,
                            ea.voucher_id == Voucher.id,
                            ea.summary.ilike(like),
                        ).exists(),
                    ))
                if min_amt is not None or max_amt is not None:
                    ea2 = _aliased(Entry)
                    ac2 = [ea2.book_id == Voucher.book_id, ea2.voucher_id == Voucher.id]
                    if min_amt is not None:
                        ac2.append(func.abs(ea2.amount) >= abs(min_amt))
                    if max_amt is not None:
                        ac2.append(func.abs(ea2.amount) <= abs(max_amt))
                    ob_stmt = ob_stmt.where(select(ea2.id).where(*ac2).exists())
                hit_bids = list(db.scalars(ob_stmt.limit(4)).all())
                if hit_bids:
                    names = "、".join(
                        f"{other_books[bid].name}(book_id={bid})" for bid in hit_bids[:3]
                    )
                    hints.append(
                        f"当前账套无命中，但其他有权限账套（如 {names}）有匹配凭证；"
                        "可调用 global_search 跨账套一次定位。")

    return hints


@mcp_tool(name="search_vouchers", description=_DESC_SEARCH)
def search_vouchers(
    ctx: Context,
    book_id: BookId,
    year: Year = None,
    years: Annotated[Optional[list[int]], Field(
        description="可选：显式指定多个会计年度做跨年检索（如 [2025, 2026]），"
                    "与 year / period_code 互斥；仍受单次跨月上限约束")] = None,
    all_years: Annotated[bool, Field(
        description="可选：true 时跨该账套全部可用年度检索（受单次跨月上限约束），"
                    "与 year / period_code 互斥")] = False,
    subject_ids: Annotated[Optional[list[int]], Field(
        max_length=settings.mcp_max_subjects,
        description=(
            f"要按科目过滤时传科目 id 列表，**最多 {settings.mcp_max_subjects} 个**。"
            "跨年检索（years / all_years）时会自动按科目编码映射到所有目标年度的同编码科目并展开末级。"
            "上限同时写在 JSON Schema 的 maxItems 上（给 agent 看），"
            "服务端还会再判一次 —— schema 是给人看的，不是护栏。"
        ),
    )] = None,
    subject_keyword: Annotated[LooseText, Field(
        description="按科目编码或名称模糊匹配（支持空格多词 AND），命中的科目（含父科目自动展开的末级）"
                    "一起作为科目过滤；与 keyword（只搜凭证文字）不是一回事")] = None,
    keyword: Annotated[LooseText, Field(
        description="搜凭证号、备注与分录摘要（支持空格多词 AND）；不搜科目名")] = None,
    any_keyword: Annotated[LooseText, Field(
        description="懒人全字段搜：同时匹配凭证号、备注、分录摘要与科目编码/名称"
                    "（支持空格多词 AND，自动展开父科目）；拿不准词在科目还是摘要时直接用它")] = None,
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
    period_code: PeriodCode = None,
    voucher_ids: Annotated[Optional[list[int]], Field(
        max_length=200,
        description="按凭证 id 批量精确反查（如从 get_fund_line 的 matched_voucher_id 批量取凭证，最多 200 个）")] = None,
    min_amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="单条分录金额下界（元，字符串十进制或数字都行）；"
                    "不是整张凭证合计")] = None,
    max_amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="单条分录金额上界（元，字符串十进制或数字都行）；"
                    "不是整张凭证合计")] = None,
    match_abs_amount: Annotated[bool, Field(
        description="金额过滤是否按绝对值匹配；默认 false（严格带符号），"
                    "传 true 时可同时命中红字负数冲销分录/凭证")] = False,
    voucher_total_min: Annotated[Optional[Union[str, Decimal]], Field(
        description="**整张凭证**借方合计的下界（元）；用来反查「金额对得上的那张凭证」"
                    "——同一金额常在多张凭证里重复，这是与单条分录金额不同的口径")] = None,
    voucher_total_max: Annotated[Optional[Union[str, Decimal]], Field(
        description="**整张凭证**借方合计的上界（元）")] = None,
    direction: Annotated[Optional[str], Field(
        description="只看**命中分录**的方向：DEBIT 借方 / CREDIT 贷方；不传＝不限方向。"
                    "命中分录＝方向匹配**且**命中其它过滤（科目 / 金额 / 摘要）的"
                    "分录；凭证按「有没有命中分录」来命中。与科目、金额过滤自由组合。"
                    "传了它，include_entries 返回的分录**只给方向匹配的那些**"
                    "（凭证合计仍按整张算）。",
        json_schema_extra={"enum": ["DEBIT", "CREDIT", None]})] = None,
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
    entries_filter: Annotated[str, Field(
        description="include_entries=true 时给哪些分录：all 整张凭证的全部分录（默认）/ "
                    "match_only 只给命中科目、金额、摘要过滤的那几条（同一张凭证的"
                    "合计仍按整张算）",
        json_schema_extra={"enum": ["all", "match_only"]})] = "all",
    page: Page = 1,
    page_size: Annotated[int, Field(
        description=f"每页凭证数；默认 50，最多 {settings.mcp_max_page_size}"
                    "（超了静默夹住，不报错）。实际页长与本次内联张数看返回体的 "
                    "paging.page_size_effective / paging.returned")] = 50,
) -> SearchVouchersResult:
    """检索凭证（强制分页）。"""
    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)
    db = tc.db

    notes: list[str] = []
    d_from = parse_date(date_from)
    d_to = parse_date(date_to)
    target_period = find_period_by_code(db, book_id, period_code) if period_code else None
    periods = all_periods(db, book_id)

    multi_year = bool(all_years or years is not None)
    if multi_year and (year is not None or target_period is not None):
        raise McpBadRequest(
            "years / all_years 与单年参数 year / period_code 不能同时传入；"
            "查单年请只传 year 或 period_code，查跨年请只传 years 或 all_years=true。")
    if years is not None and all_years:
        raise McpBadRequest("years 与 all_years=true 二选一即可，不要同时传。")

    if multi_year:
        if all_years:
            avail_years = sorted({p.year for p in periods})
            target_years = avail_years if avail_years else [int(book.start_year)]
        else:
            if not years:
                raise McpBadRequest("years 不要传空数组；查单年请省略，查全部年度请传 all_years=true")
            parsed_years: list[int] = []
            for raw_y in years:
                try:
                    yv = int(raw_y)
                except (TypeError, ValueError):
                    raise McpBadRequest(f"years 里只能是整数年度，收到 {raw_y!r}") from None
                if yv < 1900 or yv > 2200:
                    raise McpBadRequest(f"years 包含不合法年度：{yv}")
                if yv not in parsed_years:
                    parsed_years.append(yv)
            target_years = sorted(parsed_years)
        resolved_year = target_years[-1]
        notes.append(
            f"本次为**跨年检索**，覆盖年度：{'、'.join(str(y) for y in target_years)}。")
    else:
        if year is None and target_period is not None:
            resolved_year = target_period.year
        elif year is None and d_from is not None and d_to is not None and d_from.year == d_to.year:
            resolved_year = d_from.year
            notes.append(f"未指定年度，按日期范围自动定位到 {resolved_year} 年度。")
        else:
            resolved_year = resolve_year(db, book, year)
            if year is None:
                notes.append(
                    f"未指定年度，按账套当前在记的年度 {resolved_year} 取数"
                    "（不是服务器日历年）。")
        if target_period is not None and year is not None and target_period.year != int(year):
            raise McpBadRequest(
                f"period_code（{target_period.code}）与 year（{year}）不一致，请保持同一年度。")
        target_years = [resolved_year]

    status_filter = _status_filter(status, include_unposted)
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
    notes.append(
        "matched_entries 是**命中过滤条件的分录条数**（与返回的凭证张数不是"
        "一回事：一张凭证里可能只有一条分录命中）。")
    if include_entries and entries_filter == "match_only":
        notes.append(
            "本次返回的是**命中过滤条件的分录**（entries_filter=match_only），"
            "不是整张凭证的全部分录。")
    else:
        notes.append(
            "本次返回了完整分录。" if include_entries else
            "本次只返回凭证头和合计；需要逐条分录请传 include_entries=true。")

    sort = check_enum(sort, ("date_desc", "date_asc", "no_asc", "no_desc"), "sort")
    group_key = None
    if group_by is not None and str(group_by).strip():
        group_key = check_enum(
            group_by, ("summary", "subject", "period", "counterparty", "direction"),
            "group_by")
        notes.append(
            "本次按 group_by 聚合了**全部命中的凭证**（不是当前这一页），"
            "groups[] 给出透视结果，group_totals 是它的合计。")
        if subject_ids or (subject_keyword and str(subject_keyword).strip()):
            notes.append(
                "subject_ids / subject_keyword 只用于选凭证；group_by 的聚合范围是命中凭证的"
                "**全部分录**（包括对方现金/银行分录），不会只聚合指定科目的分录。")
        if group_key == "counterparty":
            notes.append(
                "对方口径：对方＝同一张凭证里方向相反的分录；对方有多个时取"
                "**金额最大的那一条**（并列按科目编码取小的），单边凭证归入"
                "「（无对方分录）」。所以这个维度给的是**对方视角**的分布。")

    page = clamp_page(page)
    requested_size = page_size
    page_size = clamp_page_size(page_size)
    group_page = clamp_page(group_page)
    group_limit = clamp_page_size(group_limit)
    min_amt = _money_param(min_amount, "min_amount")
    max_amt = _money_param(max_amount, "max_amount")
    if min_amt is not None and max_amt is not None and min_amt > max_amt:
        raise McpBadRequest("min_amount 不能大于 max_amount")
    total_min = _money_param(voucher_total_min, "voucher_total_min")
    total_max = _money_param(voucher_total_max, "voucher_total_max")
    if total_min is not None and total_max is not None and total_min > total_max:
        raise McpBadRequest("voucher_total_min 不能大于 voucher_total_max")
    if match_abs_amount:
        neg_params = [
            name for name, val in (
                ("min_amount", min_amt),
                ("max_amount", max_amt),
                ("voucher_total_min", total_min),
                ("voucher_total_max", total_max),
            )
            if val is not None and val < 0
        ]
        if neg_params:
            raise McpBadRequest(
                f"match_abs_amount=true 时按绝对值比较，{', '.join(neg_params)} 请传非负数"
                "（例如 min_amount=500, max_amount=1000）；"
                "如需按带符号负数区间精确筛选，请保持 match_abs_amount=false。")
    if match_abs_amount and (
        min_amt is not None or max_amt is not None or total_min is not None or total_max is not None
    ):
        notes.append("match_abs_amount=true：金额筛选按**绝对值**匹配，红字负数分录/凭证一并命中。")
    entries_filter = check_enum(
        entries_filter, ("all", "match_only"), "entries_filter")
    if direction is not None:
        direction = str(direction).strip().upper()
        if direction not in ("DEBIT", "CREDIT"):
            raise McpBadRequest(
                "direction 只能是 DEBIT（借方）/ CREDIT（贷方）；不传＝不限方向。")
        notes.append(
            f"direction={direction}：本次只保留方向匹配"
            f"（{'借方' if direction == 'DEBIT' else '贷方'}）的**命中分录** —— "
            "凭证按「有没有这样的命中分录」来命中；include_entries 时也只列方向"
            "匹配的分录，凭证合计仍按整张算。")

    year_first = date(target_years[0], 1, 1)
    year_last = date(target_years[-1], 12, 31)
    if d_from is not None and d_to is not None and d_from > d_to:
        raise McpBadRequest(
            f"date_from（{d_from.isoformat()}）晚于 date_to"
            f"（{d_to.isoformat()}）")
    if (d_from is not None and d_from < year_first) or \
            (d_to is not None and d_to > year_last):
        req_from = d_from.isoformat() if d_from else "不限"
        req_to = d_to.isoformat() if d_to else "不限"
        scope_label = (
            f"{target_years[0]}~{target_years[-1]} 年"
            if multi_year else f"{resolved_year} 年"
        )
        raise McpBadRequest(
            f"请求区间 {req_from} ~ {req_to} 超出了本次查询的年度窗口 "
            f"{year_first.isoformat()} ~ {year_last.isoformat()}"
            f"（{scope_label}）：search_vouchers 默认一次只查一个会计年度，"
            "跨年区间会被悄悄夹窄，返回的 0 条会被读成「系统里没有数据」。"
            "请按 year 分段查询（例如 year=2020、2021…），或显式传 years=[...] / all_years=true，"
            "也可改用 global_search 跨年检索。")

    year_set = set(target_years)
    year_periods = [p for p in periods if p.year in year_set]
    if not year_periods:
        notes.append(
            f"该账套在 {'、'.join(str(y) for y in target_years)} 年没有会计期间，返回空结果。")
        return envelope(SearchVouchersResult,
            caliber="voucher", notes=notes, book_id=book_id,
            carry_forward_excluded=exclude_carry_forward,
            year=resolved_year,
            years_searched=(target_years if multi_year else []),
            total=0, page=page, page_size=page_size,
            paging=paging_block(page=page, requested=requested_size,
                                effective=page_size, returned=0, total=0,
                                capped_by=("max_page_size"
                                           if (requested_size or 0) > page_size else None)),
            items=[], groups=[], group_totals=None, matched_entries=0,
            group_total=0, group_page=group_page, group_limit=group_limit)
    if target_period is not None:
        effective_periods = [target_period]
        from_period = target_period
        to_period = target_period
    else:
        if d_from is not None or d_to is not None:
            effective_periods = []
            for p in year_periods:
                p_start = date(p.year, p.month, 1)
                p_end = date(p.year, p.month, monthrange(p.year, p.month)[1])
                if d_from is not None and p_end < d_from:
                    continue
                if d_to is not None and p_start > d_to:
                    continue
                effective_periods.append(p)
        else:
            effective_periods = list(year_periods)
        if not effective_periods:
            notes.append(
                f"请求日期不在 {'、'.join(str(y) for y in target_years)} 年的会计期间内，返回空结果。")
            return envelope(SearchVouchersResult,
                caliber="voucher", notes=notes, book_id=book_id,
                carry_forward_excluded=exclude_carry_forward,
                year=resolved_year,
                years_searched=(target_years if multi_year else []),
                total=0, page=page, page_size=page_size,
                paging=paging_block(page=page, requested=requested_size,
                                    effective=page_size, returned=0, total=0,
                                    capped_by=("max_page_size"
                                               if (requested_size or 0) > page_size else None)),
                items=[], groups=[], group_totals=None, matched_entries=0,
                group_total=0, group_page=group_page, group_limit=group_limit)
        from_period = effective_periods[0]
        to_period = effective_periods[-1]
    if multi_year and len(effective_periods) < (to_period.ord - from_period.ord + 1):
        max_months = max(1, int(settings.mcp_max_range_months))
        if len(effective_periods) > max_months:
            raise McpBadRequest(
                f"本次跨年查询覆盖 {len(effective_periods)} 个期间，超过单次上限 {max_months} 个月；"
                "请减少 years 数量或配合 date_from/date_to 缩小查询区间。")
    else:
        check_range(from_period, to_period)

    wanted_vids: Optional[list[int]] = None
    if voucher_ids is not None:
        wanted_vids = list(dict.fromkeys(int(v) for v in voucher_ids if v is not None))
        if len(wanted_vids) > 200:
            raise McpBadRequest("voucher_ids 单次最多传 200 个凭证 id")

    avail_first = target_period if target_period is not None else year_periods[0]
    avail_last = target_period if target_period is not None else year_periods[-1]
    win_start = date(avail_first.year, avail_first.month, 1)
    win_end = date(avail_last.year, avail_last.month,
                   monthrange(avail_last.year, avail_last.month)[1])
    requested_range = None
    if d_from is not None or d_to is not None:
        requested_range = (f"{(d_from or year_first).isoformat()} ~ "
                           f"{(d_to or year_last).isoformat()}")
    actual_range = (f"{max(d_from or win_start, win_start).isoformat()} ~ "
                    f"{min(d_to or win_end, win_end).isoformat()}")
    if win_start != year_first or win_end != year_last:
        scope_label = (
            f"{target_years[0]}~{target_years[-1]} 年"
            if multi_year else f"{resolved_year} 年"
        )
        notes.append(
            f"本次实际查询区间 {actual_range}：该账套 {scope_label}"
            f"只有 {avail_first.code} ~ {avail_last.code} 这些期间，"
            "更早/更晚的日期不在账里。")

    ids = [int(s) for s in (subject_ids or []) if s is not None]
    max_subjects = _max_subjects()
    if len(ids) > max_subjects:
        raise McpBadRequest(
            f"这次传了 {len(ids)} 个科目，超过单次上限 {max_subjects} 个；"
            "请改用 subject_keyword 缩小科目范围，或分几次查询")
    known = _subject_map(db, ids)
    for subject_id in ids:
        subject = known.get(subject_id)
        if subject is None or subject.book_id != book_id:
            raise McpBadRequest(
                f"科目 {subject_id} 不存在或不属于该账套")
        if subject.year not in year_set:
            raise _cross_year_subject_error(subject, target_years)

    scope_subjects: Optional[list[Subject]] = None
    if (subject_keyword and str(subject_keyword).strip()) or (any_keyword and str(any_keyword).strip()):
        if multi_year:
            scope_subjects = list(db.scalars(
                select(Subject).where(
                    Subject.book_id == book_id,
                    Subject.year.in_(target_years),
                ).order_by(Subject.year, Subject.code)
            ).all())
        else:
            scope_subjects = subjects_of(db, book_id, resolved_year)

    if subject_keyword and str(subject_keyword).strip():
        kw = str(subject_keyword).strip()
        _skw_tokens, dropped_skw = split_keywords_with_overflow(kw)
        if dropped_skw:
            notes.append(
                f"subject_keyword 超过单次上限 8 个词元，以下 {len(dropped_skw)} 个词未参与筛选："
                f"{'、'.join(dropped_skw)}。")
        matched = [s for s in (scope_subjects or []) if match_keyword(s, kw)]
        if not matched:
            if not ids:
                yr_desc = "、".join(str(y) for y in target_years)
                raise McpBadRequest(
                    f"subject_keyword「{kw}」在 {yr_desc} 年科目表里"
                    "没有命中任何科目；请先 find_subjects 确认科目名或编码")
            notes.append(
                f"subject_keyword「{kw}」在目标年度科目表里没有"
                "命中任何科目，本次只按 subject_ids 过滤。")
        else:
            ids = sorted(set(ids) | {s.id for s in matched})
            listed = ("" if len(matched) > 10 else
                      "：" + "、".join(f"{s.code} {s.name}" for s in matched))
            notes.append(
                f"subject_keyword「{kw}」命中 {len(matched)} 个科目，"
                f"已并入科目过滤{listed}。")

    if ids:
        leaves = (
            _leaf_ids_for_years(db, book_id, target_years, ids, map_by_code=True)
            if multi_year else _leaf_ids(db, book_id, resolved_year, ids)
        )
        if multi_year and set(leaves) != set(ids):
            notes.append(
                f"跨年科目筛选：已按科目编码自动映射至 {'、'.join(str(y) for y in target_years)} 年同编码科目"
                f"并展开非末级科目，共覆盖 {len(leaves)} 个末级科目。")
        elif len(leaves) != len(ids):
            notes.append(
                f"传入的 {len(ids)} 个科目里有非末级科目，已自动展开为 "
                f"{len(leaves)} 个末级科目（凭证只挂末级科目）。")
        ids = leaves

    any_tokens_resolved: list[tuple[str, list[int]]] = []
    if any_keyword and str(any_keyword).strip():
        raw_any_tokens, dropped_any = split_keywords_with_overflow(any_keyword)
        if dropped_any:
            notes.append(
                f"any_keyword 超过单次上限 8 个词元，以下 {len(dropped_any)} 个词未参与筛选："
                f"{'、'.join(dropped_any)}。")
        for tok in raw_any_tokens:
            seed_ids = [s.id for s in (scope_subjects or []) if match_keyword(s, tok)]
            expanded = (
                (_leaf_ids_for_years(db, book_id, target_years, seed_ids)
                 if multi_year else _leaf_ids(db, book_id, resolved_year, seed_ids))
                if seed_ids else []
            )
            any_tokens_resolved.append((tok, expanded))
        notes.append(
            f"any_keyword「{str(any_keyword).strip()}」同时检索凭证文字与科目编码/名称"
            + (f"（已按空格拆为 {len(raw_any_tokens)} 个 AND 词元）。"
               if len(raw_any_tokens) > 1 else "。"))

    id_set = set(ids)
    kw_tokens, dropped_kw = split_keywords_with_overflow(keyword) if keyword else ([], [])
    if dropped_kw:
        notes.append(
            f"keyword 超过单次上限 8 个词元，以下 {len(dropped_kw)} 个词未参与筛选："
            f"{'、'.join(dropped_kw)}。")

    def _entry_matches(entry: Entry, voucher: Voucher) -> bool:
        """这条分录要不要在 match_only 下输出。

        与 ``_matched_entry_count`` 同一套判据：科目、金额、摘要**任一**命中
        就算（凭证级筛选也是「至少一条分录满足」的口径，两处用「全部满足」
        会出现「凭证命中了但一条分录都没给」）。

        **关键字按大小写不敏感匹配**，与 SQL 侧的 ``ilike`` 一致 —— 否则
        「凭证命中了、entries 却空着」。

        凭证号/备注命中时整张凭证的分录都算（那是凭证级命中，不是分录级）。

        **方向是硬条件**：传了 direction 就只留方向匹配的分录 —— 凭证按
        「有没有这样的分录」命中，返回的分录也只给这些，两处用同一个判据。
        """
        if direction is not None and entry.direction != direction:
            return False
        vno_cf = (voucher.voucher_no or "").casefold()
        rem_cf = (voucher.remark or "").casefold()
        summ_cf = (entry.summary or "").casefold()
        if kw_tokens:
            if any(t.casefold() in vno_cf or t.casefold() in rem_cf for t in kw_tokens):
                return True
        if any_tokens_resolved:
            if any(t.casefold() in vno_cf or t.casefold() in rem_cf for t, _sids in any_tokens_resolved):
                return True
        hit = False
        if ids and entry.subject_id in id_set:
            hit = True
        if min_amt is not None or max_amt is not None:
            val = abs(entry.amount) if match_abs_amount else entry.amount
            lo = (abs(min_amt) if match_abs_amount else min_amt) if min_amt is not None else None
            hi = (abs(max_amt) if match_abs_amount else max_amt) if max_amt is not None else None
            if (lo is None or val >= lo) and (hi is None or val <= hi):
                hit = True
        if kw_tokens and any(t.casefold() in summ_cf for t in kw_tokens):
            hit = True
        if any_tokens_resolved and any(
            (t.casefold() in summ_cf or (sids and entry.subject_id in sids))
            for t, sids in any_tokens_resolved
        ):
            hit = True
        if not (ids or min_amt is not None or max_amt is not None or kw_tokens or any_tokens_resolved):
            return True
        return hit

    # **整批命中凭证**：透视与方向过滤都要它（透视要的是全部命中的合计，
    # 方向过滤要按方向数出准确的总张数）。
    #
    # **只查一次库**：需要整批命中集合时直接走 ``_fetch_all_matching``，再按页
    # 切片（不再先跑一遍分页的 ``query_vouchers`` 再全量重跑一遍）。
    # **结转凭证的剔除已经在 SQL 层做过了**（``exclude_carry_forward`` 传给了
    # ``query_vouchers``），所以这里拿到的集合已经不含结转凭证，不再二次过滤。
    full_set: Optional[list[Voucher]] = None
    hit_set: Optional[list[Voucher]] = None
    if wanted_vids is not None:
        if not wanted_vids:
            hit_set = []
        else:
            from sqlalchemy.orm import selectinload
            v_stmt = (
                select(Voucher)
                .options(selectinload(Voucher.entries))
                .where(
                    Voucher.book_id == book_id,
                    Voucher.id.in_(wanted_vids),
                )
            )
            if status_filter:
                v_stmt = v_stmt.where(Voucher.status == status_filter)
            if d_from is not None:
                v_stmt = v_stmt.where(Voucher.voucher_date >= d_from)
            if d_to is not None:
                v_stmt = v_stmt.where(Voucher.voucher_date <= d_to)
            found = list(db.scalars(v_stmt).all())
            ord_by_pid = {p.id: p.ord for p in periods}
            if target_period is not None:
                found = [v for v in found if v.period_id == target_period.id]
            if exclude_carry_forward:
                found = [v for v in found if not is_carry_forward(v)]
            if direction is not None:
                found = [v for v in found if any(_entry_matches(e, v) for e in v.entries)]
            found.sort(key=lambda v: _sort_key(v, ord_by_pid.get(v.period_id, 0), sort))
            hit_set = found
        total = len(hit_set)
        start = (page - 1) * page_size
        rows = hit_set[start:start + page_size]
    elif direction is not None or group_key is not None:
        full_set = _fetch_all_matching(
            db, book_id, ids, from_period=from_period, to_period=to_period,
            years=(target_years if multi_year else None),
            date_from=d_from, date_to=d_to, status=status_filter,
            keyword=keyword, any_keyword_tokens=any_tokens_resolved or None,
            min_amount=min_amt, max_amount=max_amt,
            match_abs_amount=match_abs_amount, sort=sort,
            exclude_carry_forward=exclude_carry_forward,
            voucher_total_min=total_min, voucher_total_max=total_max,
            limit_hint="方向过滤" if direction is not None else "透视")
        if direction is not None:
            # **方向过滤**：只留方向匹配的命中分录所在的凭证，凭证按这些分录命中
            # （与 ``_entry_matches`` 同一判据 —— 两处用不同判据会出现「凭证命中了
            # 但一条分录都没给」）。
            hit_set = [voucher for voucher in full_set
                       if any(_entry_matches(entry, voucher)
                              for entry in voucher.entries)]
        else:
            hit_set = full_set
        total = len(hit_set)
        start = (page - 1) * page_size
        rows = hit_set[start:start + page_size]
    else:
        rows, total = query_vouchers(
            db, book_id, from_period=from_period, to_period=to_period,
            years=(target_years if multi_year else None),
            date_from=d_from, date_to=d_to, status=status_filter,
            keyword=keyword, any_keyword_tokens=any_tokens_resolved or None,
            min_amount=min_amt, max_amount=max_amt,
            match_abs_amount=match_abs_amount,
            subject_ids=ids or None,
            voucher_total_min=total_min, voucher_total_max=total_max,
            subject_id=None, exclude_carry_forward=exclude_carry_forward,
            page=page, page_size=page_size, sort=sort)

    zero_hints: list[str] = []
    if total == 0:
        if ids:
            notes.append(
                "这些科目上在当前筛选条件下没有任何凭证；要按凭证摘要里的业务找，"
                "请改用 keyword 或 any_keyword 搜凭证文字。")
        if wanted_vids is None:
            zero_hints = _search_vouchers_zero_hints(
                tc,
                book_id=book_id,
                target_years=target_years,
                multi_year=multi_year,
                keyword=keyword,
                any_keyword=any_keyword,
                subject_keyword=subject_keyword,
                min_amt=min_amt,
                max_amt=max_amt,
                match_abs_amount=match_abs_amount,
                status_filter=status_filter,
            )
            if zero_hints:
                notes.append("0 命中排查线索：" + "；".join(zero_hints))

    period_of = _period_map(db, [v.period_id for v in rows])
    subject_of = _subject_map(
        db, [e.subject_id for v in rows for e in v.entries])
    subject_path_of = (
        build_subject_paths(db, subject_of.values())
        if (include_entries and subject_of) else {}
    )

    group_vouchers = rows
    if group_key is not None:
        group_vouchers = hit_set

    # **命中过滤条件的分录条数**：跨全部分页统计，并复用与查询相同的
    # 凭证级/分录级过滤。以前只数当前页、且只按金额过滤，会把关键字或科目
    # 命中说成一个偏大的数。
    if total == 0:
        matched_entries = 0
    elif direction is not None or wanted_vids is not None:
        matched_entries = sum(
            1 for voucher in (hit_set or []) for entry in voucher.entries
            if _entry_matches(entry, voucher))
    else:
        matched_entries = _matched_entry_count(
            db, book_id, ids, from_period=from_period, to_period=to_period,
            years=(target_years if multi_year else None),
            date_from=d_from, date_to=d_to, status=status_filter,
            keyword=keyword, any_keyword_tokens=any_tokens_resolved or None,
            min_amount=min_amt, max_amount=max_amt,
            match_abs_amount=match_abs_amount,
            exclude_carry_forward=exclude_carry_forward,
            voucher_total_min=total_min, voucher_total_max=total_max)

    items = []
    match_only = include_entries and entries_filter == "match_only"
    if match_only:
        notes.append(
            "entries_filter=match_only：每张凭证只列出命中科目/金额/摘要过滤的"
            "分录；total_debit/total_credit 与 counterparty_cash 仍按**整张凭证**算。")

    has_ambiguous_compound = False
    for voucher in rows:
        entries = list(voucher.entries)
        debit, credit = side_totals([
            {"amount": e.amount, "direction": e.direction} for e in entries])
        period = period_of.get(voucher.period_id)
        entry_items = []
        if include_entries:
            for entry in entries:
                # **方向过滤只留方向匹配的分录**：调用方问的是「借方有哪些 /
                # 贷方有哪些」，把对面那一侧也摆上来只会让人自己再滤一遍。
                # 凭证合计仍按整张算（与 entries_filter=match_only 同一套）。
                if direction is not None and entry.direction != direction:
                    continue
                if match_only and not _entry_matches(entry, voucher):
                    continue
                subject = subject_of.get(entry.subject_id)
                ambiguous = _is_compound_cash_ambiguous(entry, entries, subject_of)
                if ambiguous:
                    has_ambiguous_compound = True
                entry_row = {
                    # 提案的 entries 要的是 **subject_id**（科目编码还要另查
                    # find_subjects 才能换到 id）—— 一并给出去，改一张凭证
                    # 才不用来回查两遍。
                    "subject_id": entry.subject_id,
                    "subject_code": subject.code if subject else None,
                    "subject_name": subject.name if subject else None,
                    "subject_path": (
                        subject_path_of.get(int(subject.id), subject.name)
                        if subject is not None else None
                    ),
                    "direction": entry.direction,
                    "amount": money_str(entry.amount),
                    "summary": entry.summary or "",
                    # 对方（同一张凭证里方向相反的那些分录）里有没有现金类科目。
                    "counterparty_cash": _counterparty_cash(entry, entries, subject_of),
                }
                if ambiguous:
                    entry_row["counterparty_cash_ambiguous"] = True
                if entry.aux_ref:
                    entry_row["aux_ref"] = dict(entry.aux_ref)
                entry_items.append(entry_row)
        summary_preview = ""
        if not include_entries:
            for e in entries:
                if (e.summary or "").strip():
                    summary_preview = e.summary.strip()
                    break
        items.append({
            "voucher_id": voucher.id,
            "voucher_no": voucher.voucher_no,
            "voucher_date": iso(voucher.voucher_date),
            "status": voucher.status,
            "source": voucher.source,
            "remark": voucher.remark or "",
            "summary_preview": summary_preview,
            "entry_count": len(entries),
            "attachments": voucher.attachments or 0,
            "version": version_token(voucher.updated_at),
            "period_code": period.code if period is not None else None,
            "total_debit": money_str(debit),
            "total_credit": money_str(credit),
            "entries": entry_items,
            "is_carry_forward": is_carry_forward(voucher),
        })
    if has_ambiguous_compound:
        notes.append(
            "部分分录来自多借多贷复合凭证且对侧同时含现金类与非现金类科目"
            "（已标 counterparty_cash_ambiguous=true）：counterparty_cash 按整张凭证判定，"
            "请结合同凭证分录摘要核实该笔是否实际收付款。")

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

    # **被分页省掉多少张，要说成人话。** 只写「第 1 页」时，调用方容易把
    # 这一页当成全部；而客户端自己加的「…N tokens truncated…」更像只丢了
    # 几个 token。这里明确指出「已省略 N 张」。
    if page * page_size < total:
        notes.append(
            f"本次返回第 {page} 页的 {len(items)} 张，**后面还有未返回凭证**"
            f"（total={total}，本页已省略 {total - len(items)} 张）；翻页用 page。")

    # **counterparty_cash 是「对方是不是现金类」，不是「付没付」。**
    # 只有带了分录（include_entries）的时候这句话才有用 —— 没有分录时
    # 这个字段根本不在返回体里，说它只是噪音。
    if include_entries and items:
        notes.append(
            "counterparty_cash 只回答「对方是不是现金类」：false 可能是负债类"
            "（只计提没付）、损益类（内部抵消 —— **不是付款依据**）或权益类"
            "（结转本年利润），不等于没付；按对方科目的类别判。"
            "**多腿凭证里 counterparty_cash=true 只说明这张凭证碰到了钱，"
            "金额不一定是本条的** —— 付款结论要看对面现金类分录的合计是否"
            "覆盖本条金额。")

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
        years_searched=(target_years if multi_year else []),
        hints=zero_hints,
        carry_forward_excluded=exclude_carry_forward,
        total=total, page=page, page_size=page_size, items=items,
        paging=paging_block(page=page, requested=requested_size,
                            effective=page_size, returned=len(items),
                            total=total,
                            capped_by=("max_page_size"
                                       if (requested_size or 0) > page_size else None)),
        groups=groups, group_totals=group_totals,
        group_total=group_total, group_page=group_page, group_limit=group_limit,
        requested_range=requested_range, actual_range=actual_range,
        matched_entries=matched_entries, coverage=coverage)


# --------------------------------------------------------------------- 科目余额表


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
    code_prefix: Annotated[LooseText, Field(
        description="按科目编码前缀过滤余额行（如 '1002' 只含 1002 及其下级）")] = None,
    code_prefixes: Annotated[Optional[list[Union[str, int]]], Field(
        description="按多个科目编码前缀过滤（取并集，如 ['1001','1002','1012'] 查货币资金，"
                    "或 ['1122','1221','2202','2241'] 查往来；与 code_prefix 合并生效）")] = None,
    book_ids: Annotated[Optional[list[int]], Field(
        description="可选：附加账套 id 列表（跨账套逐本查余额，结果放在 books[]，"
                    "顶层仍只属于锚点 book_id，不给跨账套合计；跨账套时必须传共同 period_code，"
                    "不接受账套内 period_id / subject_ids）")] = None,
    category: Annotated[Optional[str], Field(
        description="按科目类别过滤余额行：ASSET/LIABILITY/EQUITY/COST/PROFIT（也收中文名）")] = None,
    include_zero: Annotated[bool, Field(
        description="要不要返回余额与发生额**全为 0** 的科目行；默认 false。"
                    "过滤只影响 rows/period_rows，total 与 check 合计按过滤后的"
                    "全部科目算")] = False,
    exclude_carry_forward: Annotated[bool, Field(
        description="损益类科目的本期/本年发生额与期末是否**剔除结转损益分录**；"
                    "默认 false（账簿口径，含结转）。已结账月份里收入的贷方发生额"
                    "会被结转冲平，统计收入/费用时通常要传 true")] = False,
    numeric: Annotated[bool, Field(
        description="金额返回 JSON 数字而不是两位小数字符串（要自己把几十行加总时用；"
                    "注意浮点误差，最终展示请四舍五入到分）")] = False,
    format: Annotated[str, Field(
        description="输出形状：json（默认）/ tsv（制表符分隔的紧凑表，列由 fields 选，"
                    "这时 rows 为空）",
        json_schema_extra={"enum": ["json", "tsv"]})] = "json",
    fields: Annotated[Optional[list[str]], Field(
        description="format=tsv 时的列，默认 code,name,closing；可选字段与 rows 的"
                    "键相同，另外还认 side、category、included_in_totals、"
                    "contains_carry_forward")] = None,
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

    默认只返回有余额或发生额的行（``include_zero=true`` 看全表）；每行带
    ``subject_id``；损益类行的 ``contains_carry_forward`` 标出含结转的行，
    ``exclude_carry_forward=true`` 时把结转从发生额与期末里剔掉。
    ``numeric=true`` 给 JSON 数字，``format="tsv"`` 配 ``fields`` 给紧凑表。
    """
    tc = current_tool_context(ctx)
    # 这一行**本身就是闸门**：require_book 先查账套授权（没有 ⇒ 403），
    # 再查账套存在（没有 ⇒ 404）。它不返回需要用的东西，所以不接返回值。
    require_book(tc, book_id)
    db = tc.db

    notes: list[str] = []
    period = _resolve_period(db, book_id, period_code, period_id)
    if period is None:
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
    fmt = check_enum(format, ("json", "tsv"), "format")

    # **口径说明按真正生效的那个开关写** —— 照「默认含未记账」写死，会在
    # include_unposted=false 时对本次调用说假话。
    if include_unposted:
        notes.append(
            "本次**含未记账凭证**（与界面余额表的默认开关一致）；"
            "只看已记账请传 include_unposted=false。")
    else:
        notes.append(
            "本次**只读已记账凭证**（include_unposted=false）：未记账凭证未纳入，"
            "coverage 里会写明这个区间里还有多少张没算进来。")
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

    # 先校验入参（subject_ids / category），再执行余额引擎计算，避免无效请求白跑全表。
    book_periods = all_periods(db, book_id)
    requested_codes: Optional[set[str]] = None
    requested_ids = [int(value) for value in (subject_ids or []) if value is not None]
    win_start_ord = (from_period or period).ord
    scope_years = sorted({
        p.year for p in book_periods
        if win_start_ord <= p.ord <= period.ord
    })
    if len(requested_ids) > _max_subjects():
        raise McpBadRequest(
            f"这次传了 {len(requested_ids)} 个科目，超过单次上限 "
            f"{_max_subjects()} 个")
    want_category: Optional[str] = None
    if category is not None and str(category).strip():
        raw_cat = str(category).strip()
        cat_map = {
            "ASSET": "ASSET", "资产": "ASSET", "资产类": "ASSET",
            "LIABILITY": "LIABILITY", "负债": "LIABILITY", "负债类": "LIABILITY",
            "EQUITY": "EQUITY", "权益": "EQUITY", "权益类": "EQUITY", "所有者权益": "EQUITY",
            "COST": "COST", "成本": "COST", "成本类": "COST",
            "PROFIT": "PROFIT", "损益": "PROFIT", "损益类": "PROFIT",
        }
        want_category = cat_map.get(raw_cat.upper()) or cat_map.get(raw_cat)
        if not want_category:
            raise McpBadRequest(
                f"不支持的科目类别「{category}」；可用：ASSET/LIABILITY/EQUITY/COST/PROFIT 或中文名")
    clean_prefixes: list[str] = []
    if code_prefix and str(code_prefix).strip():
        clean_prefixes.append(str(code_prefix).strip())
    if code_prefixes is not None:
        if not code_prefixes:
            raise McpBadRequest("code_prefixes 不要传空数组；不按前缀过滤请省略该参数")
        for raw_p in code_prefixes:
            p_str = str(raw_p).strip()
            if p_str and p_str not in clean_prefixes:
                clean_prefixes.append(p_str)

    # 跨账套附加成员校验与预鉴权（与 analysis._cross_book_members 同口径：任一无权整次 403）
    extra_books: list[tuple[int, Any]] = []
    if book_ids is not None:
        if not book_ids:
            raise McpBadRequest("book_ids 不要传空数组；查单账套请省略这个参数")
        ordered_extra: list[int] = []
        for raw_bid in book_ids:
            try:
                bid_val = int(raw_bid)
            except (TypeError, ValueError):
                raise McpBadRequest(f"book_ids 里只能是账套 id（整数），收到的是 {raw_bid!r}") from None
            if bid_val <= 0:
                raise McpBadRequest(f"book_ids 里的账套 id 必须为正整数，收到的是 {bid_val}")
            if bid_val != book_id and bid_val not in ordered_extra:
                ordered_extra.append(bid_val)
        max_cross = max(1, int(getattr(settings, "mcp_max_cross_books", 20)))
        if len(ordered_extra) > max_cross:
            raise McpBadRequest(
                f"book_ids 附加账套数 {len(ordered_extra)} 超过单次上限 {max_cross}；请分批查询")
        if ordered_extra:
            if period_id is not None:
                raise McpBadRequest("跨账套查余额不能传账套内 period_id，请改用共同的 period_code")
            if requested_ids:
                raise McpBadRequest("跨账套查余额不能传账套内 subject_ids，请改用 code_prefix / code_prefixes / keyword / category")
            if not period_code:
                raise McpBadRequest("跨账套查余额必须显式传入共同的 period_code（如 2026-06）")
            for bid_val in ordered_extra:
                extra_books.append((bid_val, require_book(tc, bid_val)))

    subjects = subjects_for_periods(
        db, book_id, [from_period, period] if from_period else [period])
    if requested_ids:
        chosen = _subject_map(db, requested_ids)
        for subject_id in requested_ids:
            subject = chosen.get(subject_id)
            if subject is None or subject.book_id != book_id:
                raise McpBadRequest(
                    f"科目 {subject_id} 不存在或不属于该账套；请先用 find_subjects 确认")
            if subject.year not in scope_years:
                raise _cross_year_subject_error(subject, scope_years)
        requested_codes = _codes_with_descendants(subjects, chosen.values())
        if len(requested_codes) > len(chosen):
            notes.append(
                f"传入的科目里有非末级科目，已连同其下级一起返回"
                f"（{len(chosen)} 个 → {len(requested_codes)} 个编码）；"
                "只要某一个编码那一行，请用 keyword 精确过滤编码。")

    from app.ledger.engine import LedgerEngine
    eng = LedgerEngine.for_ledger(db, book_id, include_unposted)
    rows, check = balance_sheet_of_accounts(
        db, book_id, subjects, period, include_unposted,
        from_period=from_period, eng=eng)
    rows = filter_balance_rows(rows, subject_scope)
    path_by_sid = build_subject_paths_from_loaded(subjects)
    kw_tokens = split_keywords(keyword)
    kw_clauses, _kw_decomposed = decompose_search_clauses(kw_tokens)

    def _keep_row(row: dict, path_map: dict[int, str]) -> bool:
        """这一行要不要留（科目过滤 + 编码前缀 + 类别 + 全路径关键字过滤）。"""
        if requested_codes and row["code"] not in requested_codes:
            return False
        if clean_prefixes and not any(str(row.get("code") or "").startswith(p) for p in clean_prefixes):
            return False
        if want_category and row.get("category") != want_category:
            return False
        if kw_clauses:
            code_str = str(row.get("code") or "")
            path_str = path_map.get(int(row["subject_id"]), str(row.get("name") or ""))
            hay = f"{code_str} {path_str}"
            if not all(clause_matches_text(hay, c) for c in kw_clauses):
                return False
        return True

    rows = [row for row in rows if _keep_row(row, path_by_sid)]

    window_first_ord = (from_period or period).ord
    period_ords = {p.ord for p in book_periods
                   if p.year == period.year}
    year_first_ord = min(period_ords) if period_ords else period.ord
    # 仅在过滤结果里确实含损益类科目时才扫结转分录，查资产/负债/往来时省掉 LIKE 全扫。
    has_profit_rows = any(r.get("category") == "PROFIT" for r in rows)
    cf_amounts = (
        _carry_forward_amounts(
            db, book_id, min(window_first_ord, year_first_ord), period.ord,
            subjects, include_unposted=include_unposted)
        if has_profit_rows else {}
    )
    cf_window = _fold_amounts(cf_amounts, window_first_ord, period.ord) if cf_amounts else {}
    cf_ytd = _fold_amounts(cf_amounts, year_first_ord, period.ord) if cf_amounts else {}

    adjusted: list[dict] = []
    for row in rows:
        debit, credit = cf_window.get(row["code"], (_ZERO, _ZERO))
        ytd_debit, ytd_credit = cf_ytd.get(row["code"], (_ZERO, _ZERO))
        is_profit = row.get("category") == "PROFIT"
        # **标记看「这一行的数里有没有结转」**：本期窗口有结转、或本年累计
        # 里有更早月份的结转，都算（9 月结转、11 月查：本期是 0，但 ytd 里
        # 仍带着 9 月那笔结转）。只判窗口会让 agent 把被污染的本年累计
        # 当干净数用。
        has_cf = bool(is_profit and (debit or credit or ytd_debit or ytd_credit))
        if exclude_carry_forward and has_cf:
            row = _without_carry_forward(
                row, debit, credit, ytd_debit, ytd_credit)
            # 剔掉之后这一行的数里**已经没有结转**了 —— 标记跟着变成 false，
            # 否则「这一行含结转」与「这一行已剔除结转」同时成立。
            row["contains_carry_forward"] = False
        else:
            row["contains_carry_forward"] = has_cf
        adjusted.append(row)
    rows = adjusted

    if exclude_carry_forward:
        notes.append(
            "已按 exclude_carry_forward=true 剔除损益类科目的结转分录："
            "本期/本年发生额与期末都不含结转，期末回到**结转前**的损益余额"
            "（不是账上结转后的 0）。要拿「已结账月份的本月收入/费用」，看这组数；"
            "check 试算合计仍是**账簿口径**（含结转），与这些行不再逐行相加相等。")

    # **全 0 的科目行默认不返回。** 一个科目下 219 个末级、真正有数的一百来行
    # 里只有几十行非 0 —— 全给出来就是 9 页 0.00，把要看的那几行淹掉。
    # 过滤只作用在行上；total 与 check 合计按过滤后的全部科目算（合计不变）。
    zero_keys = ("opening", "period_debit", "period_credit",
                 "ytd_debit", "ytd_credit", "closing")
    matched_before_zero = len(rows)
    if not include_zero:
        rows = [row for row in rows if _has_amount(row, zero_keys)]
    hidden_zero = matched_before_zero - len(rows)

    total = len(rows)
    current_page = clamp_page(page)
    # 不传页长时尽量一次返回完整余额表（仍受全局 200 行上限保护）；
    # 传了页长才显式分页。这样小表不改变原有形状，大表也不会无限膨胀。
    max_rows = max(1, int(settings.mcp_max_page_size))
    size = ((min(total, max_rows) if total else max_rows)
            if page_size is None else clamp_page_size(page_size))
    start = (current_page - 1) * size
    rows = rows[start:start + size]
    if hidden_zero:
        notes.append(
            f"**已省略 {hidden_zero} 行余额与发生额全为 0 的科目**"
            "（include_zero=true 可看全表）；check 合计仍覆盖全部末级科目。")
    if requested_codes or keyword or total > size:
        notes.append(
            f"过滤后共 {total} 行余额，本次返回第 {current_page} 页的 "
            f"{len(rows)} 行（每页最多 {size} 行，"
            f"另有 {total - len(rows)} 行未返回）；试算合计仍覆盖全部末级科目。")

    numeric_out = bool(numeric) and fmt == "json"
    natural = {s.id: s for s in subjects}
    out_rows = []
    for row in rows:
        subject = natural.get(row["subject_id"])
        out_rows.append({
            "subject_id": row["subject_id"],
            "code": row["code"],
            "name": row["name"],
            "path": path_by_sid.get(int(row["subject_id"]), row["name"]),
            "category": row["category"],
            "category_name": CATEGORY_CN.get(row["category"] or "",
                                            row["category"]),
            "direction": (subject.direction if subject is not None else None),
            # 期初/期末余额都是**绝对值**（引擎给的是绝对额 + 方向），
            # 方向分别放在 opening_side / side 里 —— 只给绝对值看不出
            # 「期初借方、期末贷方」这种翻转。
            "opening_side": row.get("opening_direction"),
            "opening": _money_view(row["opening"], numeric_out),
            "period_debit": _money_view(row["period_debit"], numeric_out),
            "period_credit": _money_view(row["period_credit"], numeric_out),
            "ytd_debit": _money_view(row["ytd_debit"], numeric_out),
            "ytd_credit": _money_view(row["ytd_credit"], numeric_out),
            "closing": _money_view(row["closing"], numeric_out),
            # 这一列就是 ``display_side`` 的结果（引擎按符号判定），
            # **不是** subject.direction 的反推 —— 早期版本按自然方向判，
            # 会把「短期借款 −1000」显示成「借 1000」。
            "side": row["direction"],
            # **这一行计不计入 check 合计**。合计恒按末级科目算（否则
            # 父级汇总行会重复计数），所以父科目行是 false ——
            # 「显示行之和 ≠ 合计」这件事必须显式可见，否则调用方
            # 手动加总会得到一个偏大的数，还以为账不平。
            "included_in_totals": bool(row.get("is_leaf")),
            "contains_carry_forward": bool(
                row.get("contains_carry_forward")),
        })

    out_check = {}
    for key, value in check.items():
        out_check[key] = (_money_view(value, numeric_out)
                          if isinstance(value, Decimal) else value)
    if numeric_out:
        notes.append(
            "numeric=true：金额是 JSON 数字，便于直接加总；浮点误差请最终"
            "四舍五入到分。要留两位小数的字符串请去掉 numeric。")

    # **紧凑表**：只要 code+name+closing 时，一行 350 字符的 JSON 是浪费。
    # tsv 模式下 rows 为空（数据在 table 里），total 仍是全部行数。
    table = None
    if fmt == "tsv":
        columns = list(fields or ["code", "name", "closing"])
        allowed = {"subject_id", "code", "name", "path", "category", "category_name",
                   "direction", "opening_side", "opening", "period_debit",
                   "period_credit", "ytd_debit", "ytd_credit", "closing", "side",
                   "included_in_totals", "contains_carry_forward"}
        unknown = [name for name in columns if name not in allowed]
        if unknown:
            raise McpBadRequest(
                f"fields 里有不认识的列：{'、'.join(unknown)}；"
                f"可用：{'、'.join(sorted(allowed))}")
        lines = ["\t".join(columns)]
        for row in out_rows:
            cells = []
            for name in columns:
                value = row.get(name)
                if isinstance(value, bool):
                    value = "true" if value else "false"
                cells.append("" if value is None
                             else str(value).replace("\t", " ").replace("\n", " "))
            lines.append("\t".join(cells))
        table = "\n".join(lines)
        notes.append(
            f"format=tsv：数据在 table（制表符分隔，首行是列名 "
            f"{','.join(columns)}）；rows 为空，total 仍是全部行数。")
        returned_count = len(out_rows)
        out_rows = []
    else:
        returned_count = len(out_rows)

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
            window_periods = [p for p in book_periods
                              if from_period.ord <= p.ord <= period.ord]
        else:
            # 没给 from_period_code：覆盖**该年度首期至本期**（一年 12 期）。
            window_periods = [p for p in book_periods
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
        # **逐期行的 subject_id 必须是那一期所属年度的科目 id。**
        # 跨年区间里同一编码在两个年度是**两行、两套 id**；引擎按编码归并后
        # 给的是其中一张（通常止期那年的），拿它去查止期以前的分录会被
        # 「科目属于别的年度」挡下。逐期行按期自己的年度取。
        subject_by_year_code = {
            (s.year, s.code): s.id for s in subjects}
        # 每年首期的 ord（本年累计的起点，逐期算结转要用）
        first_ord_of_year: dict[int, int] = {}
        for p in book_periods:
            if p.year not in first_ord_of_year or p.ord < first_ord_of_year[p.year]:
                first_ord_of_year[p.year] = p.ord
        # 结转分录按科目归拢（逐期算「本年累计到这一期」的结转要用）
        cf_by_code: dict[str, list[tuple[int, Decimal, Decimal]]] = {}
        for (code, ord_), (d, c) in cf_amounts.items():
            cf_by_code.setdefault(code, []).append((ord_, d, c))
        for items in cf_by_code.values():
            items.sort()

        def _cf_ytd_upto(code: str, p: Period) -> tuple[Decimal, Decimal]:
            """本年度到这一期为止的结转发生额（借, 贷）。"""
            start = first_ord_of_year.get(p.year, p.ord)
            debit = credit = _ZERO
            for ord_, d, c in cf_by_code.get(code, ()):
                if start <= ord_ <= p.ord:
                    debit += d
                    credit += c
            return debit, credit

        # 按年度分组科目表并复用已预热的 eng：
        # 1) 修复跨年逐期时误把早一年科目传进后一年期间导致漏算期初的 Bug；
        # 2) 复用单一 LedgerEngine，避免循环最多 24 次重建引擎。
        subjects_by_year: dict[int, list[Subject]] = {}
        for s in subjects:
            subjects_by_year.setdefault(s.year, []).append(s)
        path_map_by_year: dict[int, dict[int, str]] = {}

        for p in window_periods:
            year_subs = subjects_by_year.get(p.year)
            if year_subs is None:
                year_subs = subjects_of(db, book_id, p.year)
                subjects_by_year[p.year] = year_subs
            year_path_map = path_map_by_year.get(p.year)
            if year_path_map is None:
                year_path_map = build_subject_paths_from_loaded(year_subs)
                path_map_by_year[p.year] = year_path_map
            prows, _ = balance_sheet_of_accounts(
                db, book_id, year_subs, p, include_unposted, eng=eng)
            for row in filter_balance_rows(prows, subject_scope):
                if not _keep_row(row, year_path_map):
                    continue
                debit, credit = cf_amounts.get(
                    (row["code"], p.ord), (_ZERO, _ZERO))
                ytd_debit, ytd_credit = _cf_ytd_upto(row["code"], p)
                is_profit = row.get("category") == "PROFIT"
                contains_cf = bool(is_profit and (debit or credit))
                if exclude_carry_forward and is_profit and (
                        debit or credit or ytd_debit or ytd_credit):
                    row = _without_carry_forward(
                        row, debit, credit, ytd_debit, ytd_credit)
                    contains_cf = False
                if not include_zero and not _has_amount(
                        row, ("opening", "period_debit", "period_credit",
                              "closing")):
                    continue
                p_sid = subject_by_year_code.get(
                    (p.year, row["code"]), row["subject_id"])
                period_rows.append({
                    "period_code": p.code,
                    "subject_id": p_sid,
                    "code": row["code"],
                    "name": row["name"],
                    "path": year_path_map.get(int(p_sid), row["name"]),
                    "category": row["category"],
                    "category_name": CATEGORY_CN.get(row["category"] or "",
                                                    row["category"]),
                    # **余额带符号（借正贷负）**：逐期看下来方向会变，
                    # 只给绝对值就看不出「3 月还是借方、4 月变贷方」。
                    "opening": _money_view(_signed_balance(
                        row["opening"], row.get("opening_direction")),
                        numeric_out),
                    "debit": _money_view(row["period_debit"], numeric_out),
                    "credit": _money_view(row["period_credit"], numeric_out),
                    "closing": _money_view(_signed_balance(
                        row["closing"], row.get("direction")), numeric_out),
                    "contains_carry_forward": contains_cf,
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
    window = [p for p in book_periods if p.ord <= period.ord]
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

    # ----------------------------------------------------------------- 跨账套附加成员
    extra_results: Optional[list[dict[str, Any]]] = None
    if extra_books:
        from app.mcp.caliber import McpPeriodError as _McpPeriodError

        extra_results = []
        notes.append(
            f"本次为跨账套余额查询（附加 {len(extra_books)} 本账，逐本独立放在 books[]）；"
            "**不给跨账套合计** —— 各账套科目表与覆盖度不同，不要直接相加。")
        for m_bid, m_book in extra_books:
            m_notes: list[str] = []
            try:
                m_period = find_period_by_code(db, m_bid, period_code)
                m_from = find_period_by_code(db, m_bid, from_period_code) if from_period_code else None
                if m_from is not None:
                    check_range(m_from, m_period)
            except _McpPeriodError as exc:
                extra_results.append({
                    "book_id": m_bid, "book_name": m_book.name, "company_name": m_book.company_name,
                    "status": "NO_PERIOD", "period": period_code, "from_period": from_period_code,
                    "total": 0, "rows": [], "check": None, "coverage": None,
                    "notes": ["该账套缺少目标期间，余额为未知（不是 0）。"],
                    "error": {"code": "no_period", "message": exc.message},
                })
                continue

            m_subjects = subjects_for_periods(
                db, m_bid, [m_from, m_period] if m_from else [m_period])
            if not m_subjects:
                extra_results.append({
                    "book_id": m_bid, "book_name": m_book.name, "company_name": m_book.company_name,
                    "status": "NO_CHART", "period": m_period.code,
                    "from_period": m_from.code if m_from else None,
                    "total": 0, "rows": [], "check": None, "coverage": None,
                    "notes": ["该账套该年度还没有科目表，余额为未知（不是 0）。"],
                    "error": {"code": "no_chart", "message": f"该账套 {m_period.year} 年没有科目表"},
                })
                continue

            m_eng = LedgerEngine.for_ledger(db, m_bid, include_unposted)
            m_rows, m_check = balance_sheet_of_accounts(
                db, m_bid, m_subjects, m_period, include_unposted,
                from_period=m_from, eng=m_eng)
            m_path_map = build_subject_paths_from_loaded(m_subjects)
            m_rows = [r for r in filter_balance_rows(m_rows, subject_scope) if _keep_row(r, m_path_map)]

            m_periods = all_periods(db, m_bid)
            m_win_first = (m_from or m_period).ord
            m_yr_ords = {p.ord for p in m_periods if p.year == m_period.year}
            m_yr_first = min(m_yr_ords) if m_yr_ords else m_period.ord
            m_has_profit = any(r.get("category") == "PROFIT" for r in m_rows)
            m_cf = (
                _carry_forward_amounts(
                    db, m_bid, min(m_win_first, m_yr_first), m_period.ord,
                    m_subjects, include_unposted=include_unposted)
                if m_has_profit else {}
            )
            m_cf_win = _fold_amounts(m_cf, m_win_first, m_period.ord) if m_cf else {}
            m_cf_ytd = _fold_amounts(m_cf, m_yr_first, m_period.ord) if m_cf else {}
            m_adj: list[dict] = []
            for r in m_rows:
                d_cf, c_cf = m_cf_win.get(r["code"], (_ZERO, _ZERO))
                yd_cf, yc_cf = m_cf_ytd.get(r["code"], (_ZERO, _ZERO))
                has_cf = bool(r.get("category") == "PROFIT" and (d_cf or c_cf or yd_cf or yc_cf))
                if exclude_carry_forward and has_cf:
                    r = _without_carry_forward(r, d_cf, c_cf, yd_cf, yc_cf)
                    r["contains_carry_forward"] = False
                else:
                    r["contains_carry_forward"] = has_cf
                m_adj.append(r)
            if not include_zero:
                m_adj = [r for r in m_adj if _has_amount(r, zero_keys)]
            m_total = len(m_adj)
            m_nat = {s.id: s for s in m_subjects}
            m_out_rows = []
            for r in m_adj[:max_rows]:
                subj = m_nat.get(r["subject_id"])
                m_out_rows.append({
                    "subject_id": r["subject_id"],
                    "code": r["code"],
                    "name": r["name"],
                    "path": m_path_map.get(int(r["subject_id"]), r["name"]),
                    "category": r["category"],
                    "category_name": CATEGORY_CN.get(r["category"] or "", r["category"]),
                    "direction": (subj.direction if subj is not None else None),
                    "opening_side": r.get("opening_direction"),
                    "opening": _money_view(r["opening"], numeric_out),
                    "period_debit": _money_view(r["period_debit"], numeric_out),
                    "period_credit": _money_view(r["period_credit"], numeric_out),
                    "ytd_debit": _money_view(r["ytd_debit"], numeric_out),
                    "ytd_credit": _money_view(r["ytd_credit"], numeric_out),
                    "closing": _money_view(r["closing"], numeric_out),
                    "side": r["direction"],
                    "included_in_totals": bool(r.get("is_leaf")),
                    "contains_carry_forward": bool(r.get("contains_carry_forward")),
                })
            m_out_check = {
                k: (_money_view(v, numeric_out) if isinstance(v, Decimal) else v)
                for k, v in m_check.items()
            }
            m_cov_periods = [p for p in m_periods if p.ord <= m_period.ord]
            m_cov = voucher_coverage(db, m_bid, m_cov_periods, include_unposted=include_unposted)
            m_cov_note = coverage_note(m_cov)
            if m_cov_note:
                m_notes.append(m_cov_note)
            extra_results.append({
                "book_id": m_bid, "book_name": m_book.name, "company_name": m_book.company_name,
                "status": "OK", "period": m_period.code,
                "from_period": m_from.code if m_from else None,
                "total": m_total, "rows": m_out_rows, "check": m_out_check,
                "coverage": m_cov, "notes": m_notes, "error": None,
            })

    return envelope(LedgerBalanceResult,
        caliber="ledger", notes=notes, book_id=book_id, year=period.year,
        carry_forward_excluded=exclude_carry_forward,
        period=period.code,
        from_period=(from_period.code if from_period is not None else None),
        total=total, page=current_page, page_size=size,
        paging=paging_block(
            page=current_page,
            requested=(page_size if page_size is not None else size),
            effective=size, returned=returned_count, total=total),
        rows=out_rows, check=out_check,
        totals_scope="leaf", coverage=coverage,
        group_by_period=group_by_period, period_rows=period_rows,
        period_total=period_total, table=table, books=extra_results)


# --------------------------------------------------------------------- 月度明细


_DESC_MONTHLY = (
    "月度明细表：某一个月里按科目分组的逐笔凭证明细（科目、日期、凭证号、摘要、"
    "借/贷**发生额**），并给出**逐科目合计**。用 code_prefix（如 5602）或 "
    "subject_ids 圈定科目，父科目会自动展开到末级；一次调用就能拼出「其他业务"
    "收入明细」「管理费用明细」「折旧表」这类账表，不必再按科目逐个查明细账、"
    "也不用拿金额去猜凭证。"
    "**这里给的是本期发生额，不是余额**（行里没有余额列）—— 要期末余额用 "
    "ledger_balance(period_code)。"
    "**默认剔除损益结转凭证**（结转会把损益科目的发生额冲平，统计收入/费用时"
    "算进去就重复了）；要含结转请传 exclude_carry_forward=false。"
    "**注意本工具默认 true，与 search_vouchers / ledger_balance 默认 false（含结转）"
    "相反** —— 同一笔收入在两边数不一样时，先看是不是这个默认值之差。"
    "金额默认是两位小数字符串，numeric=true 给 JSON 数字。"
    "返回体形状：rows[] 是明细行（顶层），逐科目合计在 subject_totals[]，"
    "分页看 paging.page_size_effective / returned。"
)


@mcp_tool(name="monthly_detail", description=_DESC_MONTHLY)
def monthly_detail(
    ctx: Context,
    book_id: BookId,
    period_code: PeriodCode = None,
    period_id: Annotated[Optional[int], Field(
        description="期间 id；与 period_code 二选一，id 优先")] = None,
    code_prefix: Annotated[LooseText, Field(
        description="科目编码前缀（如 5602）：圈定这个前缀下的全部末级科目")] = None,
    subject_ids: Annotated[Optional[list[int]], Field(
        max_length=settings.mcp_max_subjects,
        description=f"只查这些科目（最多 {settings.mcp_max_subjects} 个）；"
                    "非末级科目会自动展开到它的下级")] = None,
    exclude_carry_forward: Annotated[bool, Field(
        description="是否剔除损益结转凭证；默认 true —— 结转会把损益科目的"
                    "本期发生额冲平，收入/费用统计算进去就重复了")] = True,
    include_unposted: IncludeUnposted = True,
    numeric: Annotated[bool, Field(
        description="金额返回 JSON 数字而不是两位小数字符串")] = False,
    page: Page = 1,
    page_size: PageSize = None,
) -> MonthlyDetailResult:
    """某个月的逐笔科目明细（拼「XX 明细表」用）。

    入参：

    * ``code_prefix`` / ``subject_ids`` —— **至少给一个**，圈定科目；
      父科目自动展开到末级（凭证只挂末级科目）。
    * ``exclude_carry_forward`` —— 默认 ``true``：剔除损益结转凭证。
    * ``include_unposted`` —— 默认把未记账凭证也算进来（每行带 ``status``）。
    """
    tc = current_tool_context(ctx)
    require_book(tc, book_id)
    db = tc.db
    notes: list[str] = []

    period = _resolve_period(db, book_id, period_code, period_id)
    if period is None:
        period = current_period(db, book_id)
        if period is None:
            raise McpBadRequest("该账套还没有会计期间")
        notes.append(f"未指定期间，取账套当前在记的那一期 {period.code}。")

    ids = [int(value) for value in (subject_ids or []) if value is not None]
    if len(ids) > _max_subjects():
        raise McpBadRequest(
            f"这次传了 {len(ids)} 个科目，超过单次上限 {_max_subjects()} 个")
    if not ids and not (code_prefix and str(code_prefix).strip()):
        raise McpBadRequest(
            "请给 code_prefix（如 5602）或 subject_ids 圈定科目；"
            "整本账的凭证明细请用 search_vouchers 分页翻")

    subjects = subjects_of(db, book_id, period.year)
    roots: list[Subject] = []
    if ids:
        known = {s.id: s for s in subjects}
        for subject_id in ids:
            subject = known.get(subject_id)
            if subject is None:
                other = db.get(Subject, subject_id)
                if other is not None and other.book_id == book_id:
                    raise _cross_year_subject_error(other, [period.year])
                raise McpBadRequest(
                    f"科目 {subject_id} 不存在或不属于该账套 {period.year} 年度；请用 find_subjects 确认")
        roots.extend(known[subject_id] for subject_id in ids)
    if code_prefix and str(code_prefix).strip():
        prefix = str(code_prefix).strip()
        pref_roots = [s for s in subjects if s.code.startswith(prefix)]
        if not pref_roots and not roots:
            raise McpBadRequest(
                f"科目编码前缀「{prefix}」在 {period.year} 年科目表里没有命中；"
                "请用 find_subjects 确认编码")
        seen_root_ids = {s.id for s in roots}
        roots.extend(s for s in pref_roots if s.id not in seen_root_ids)
    covered_codes = _codes_with_descendants(subjects, roots)
    leaf_ids = [s.id for s in subjects if s.code in covered_codes and s.is_leaf]
    if not leaf_ids:
        leaf_ids = [s.id for s in subjects if s.code in covered_codes]

    current_page = clamp_page(page)
    size = clamp_page_size(page_size)

    # 补齐 Entry.period_ord == period.ord 走 ix_entry_subject_ord / ix_entry_book_period 索引，
    # 不再冗余 JOIN Period。
    conditions = [Entry.book_id == book_id, Voucher.book_id == book_id,
                Entry.period_ord == period.ord, Voucher.period_id == period.id,
                Entry.subject_id.in_(leaf_ids)]
    status_filter = _status_filter(None, include_unposted)
    if status_filter:
        conditions.append(Voucher.status == status_filter)
    if exclude_carry_forward:
        conditions.append(not_(carry_forward_clause(
            book_id, from_ord=period.ord, to_ord=period.ord)))
    stmt = (
        select(Entry, Voucher, Subject)
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(*conditions)
    )
    selected = db.execute(
        stmt.order_by(Subject.code, Voucher.voucher_date,
                      seq_expr(Voucher.voucher_no), Entry.id)
        .offset((current_page - 1) * size)
        .limit(size)).all()

    out_rows = []
    for entry, voucher, subject in selected:
        amount = entry.amount or _ZERO
        out_rows.append({
            "voucher_id": voucher.id,
            "subject_id": subject.id,
            "subject_code": subject.code,
            "subject_name": subject.name,
            "date": iso(voucher.voucher_date),
            "voucher_no": voucher.voucher_no,
            "status": voucher.status,
            "summary": entry.summary or "",
            "debit": _money_view(
                amount if entry.direction == "DEBIT" else _ZERO, numeric),
            "credit": _money_view(
                amount if entry.direction == "CREDIT" else _ZERO, numeric),
        })

    totals_stmt = (
        select(Subject.id, Subject.code, Subject.name,
               func.count(Entry.id),
               func.sum(Entry.amount).filter(Entry.direction == "DEBIT"),
               func.sum(Entry.amount).filter(Entry.direction == "CREDIT"))
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(*conditions)
        .group_by(Subject.id, Subject.code, Subject.name)
    )
    subject_totals = [{
        "subject_id": subject_id,
        "subject_code": code,
        "subject_name": name,
        "entries": int(entries),
        "debit": _money_view(debit or _ZERO, numeric),
        "credit": _money_view(credit or _ZERO, numeric),
    } for subject_id, code, name, entries, debit, credit in db.execute(
        totals_stmt.order_by(Subject.code)).all()]
    total = sum(row["entries"] for row in subject_totals)

    notes.append(
        f"本次覆盖 {len(leaf_ids)} 个末级科目"
        + (f"（编码前缀 {str(code_prefix).strip()}）" if not ids else
           "（subject_ids）")
        + "；父科目已自动展开到末级。")
    notes.append(
        f"subject_totals 是**逐科目合计**（覆盖本次全部 {total} 条命中分录，"
        "不受分页影响）；rows 是逐笔明细。")
    notes.append(
        "已剔除损益结转凭证。" if exclude_carry_forward else
        "**未剔除**损益结转凭证 —— 损益类科目的发生额会被结转冲平，"
        "统计收入/费用时请传 exclude_carry_forward=true。")
    notes.append(
        "本次含未记账凭证（每行带 status）；只看已记账请传 "
        "include_unposted=false。" if include_unposted else
        "本次只读已记账凭证。")
    if current_page * size < total:
        notes.append(
            f"本次返回第 {current_page} 页的 {len(out_rows)} 条，**后面还有未返回分录**"
            f"（total={total}，本页已省略 {total - len(out_rows)} 条）；翻页用 page。")
    if numeric:
        notes.append("numeric=true：金额是 JSON 数字，加总后请四舍五入到分。")

    coverage = voucher_coverage(
        db, book_id, [period], include_unposted=include_unposted)
    cov_note = coverage_note(coverage)
    if cov_note:
        notes.insert(0, cov_note)

    return envelope(MonthlyDetailResult,
        caliber="voucher", notes=notes, book_id=book_id, year=period.year,
        period=period.code,
        code_prefix=(str(code_prefix).strip() if not ids else None),
        subject_count=len(leaf_ids), subject_totals=subject_totals,
        total=total, page=current_page,
        paging=paging_block(page=current_page, requested=page_size,
                            effective=size, returned=len(out_rows), total=total),
        page_size=size, rows=out_rows, coverage=coverage)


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
    """这个科目登记在哪张共享卡上（只认启用成员；单次索引查询，不扫全卡表）。"""
    subject = tc.db.get(Subject, int(subject_id))
    if subject is None or subject.book_id != int(book_id):
        return None
    code = (subject.code or "").strip()
    if not code or not is_cash_code(code):
        return None
    try:
        from app.mcp.tools.sharedcard import card_for_subject

        return card_for_subject(tc, int(book_id), code)
    except (McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError):
        return None


def _redirect_to_shared_card(ctx, card, *, month, page, page_size, order,
                             ignored_params: list[str],
                             keyword=None, direction=None,
                             min_amount=None, max_amount=None,
                             include_sources: bool = False):
    """把「查这个科目的资金线」翻成「查这张卡的资金线」，并把原因说清楚。

    返回体仍是 ``FundLineResult``，只是 ``source_kind`` 变成 ``SHARED_CARD``、
    ``source_id`` 变成 ``shared_card:<id>`` —— agent 后续要用卡的口径继续
    核对时，手上已经有那个 id 了。

    **被丢掉的参数要能程序化看见**：共享卡按 month 取数，``from_date`` /
    ``to_date`` 到这里就失效了。只写在 ``notes`` 里人读得到、脚本读不到，
    所以同时放进 ``ignored_params``（B3：静默失效最危险 —— 拿到的是全量，
    看着还挺合理）。
    """
    card_id = int(card["id"])
    # 走裸函数：装饰过的版本会把结果封成 CallToolResult 并再开一次 db 会话。
    inner = getattr(get_fund_line, "__wrapped__", get_fund_line)
    result = inner(ctx, source_id=f"shared_card:{card_id}", month=month,
                   page=page, page_size=page_size, order=order,
                   keyword=keyword, direction=direction,
                   min_amount=min_amount, max_amount=max_amount,
                   include_sources=include_sources)
    note = (f"这个科目属于共享卡「{card.get('name') or card_id}」，下面给的是"
            "**整张卡**的银行资金线（共用这张卡的各账套看到的是同一份对账单），"
            "不是单账套单科目的口径。账面侧请用 get_shared_card_ledger_line，"
            "再拉银行侧（get_fund_line）自己逐笔比。")
    if ignored_params:
        note += (f"共享卡按月份查询：你传的 {'、'.join(ignored_params)} 没有用上"
                 "（已列在 ignored_params 里），本次返回的是整张卡已导入的月份。")
    result.notes.insert(0, note)
    result.ignored_params = list(ignored_params)
    return result


_DESC_FUND_SOURCES = (
    "列出**指定账套**（book_id 必填）可用的完整银行账户清单：这本账启用中的 1002 末级科目"
    "按单成员卡列出，has_statement=false 表示未导入对账单，不表示没有账户或没有收支。"
    "共享卡条目的 has_statement 是同一个意思（卡上有没有导入过对账单）。"
    "共享卡只列出「这本账是它的**启用**成员」的卡；卡条目的 members 完整列出**全部启用成员**"
    "（不裁剪成本账那一条），member_book_count 也按启用成员计；停用成员既不参与命中也不展示。"
    "登记在共享卡上的科目只在卡条目的 members 里出现，不再单独列成普通账户。"
    "book_id 没有访问权限时直接报错，不会返回空列表（空列表会被读成「这本账没有资金卡」）。"
    "将返回的 id 传给 get_fund_line。"
)

_DESC_FUND_LINE = (
    "读取一个资金账户的连续银行资金线。普通账套里的 1002 末级银行科目是单成员资金卡；"
    "跨账套共享卡也是资金卡。先用 list_fund_sources 获取 source_id。"
    "**传的是 account: 但那个科目登记在共享卡上时，本工具会自动改走整张卡的口径**"
    "（返回的 source_kind 为 SHARED_CARD），因为卡只有一份对账单、流水要跨账套看；"
    "**改道后按整张卡已导入的月份返回，你给的 from_date/to_date 不生效** —— "
    "没生效的参数会**逐个列在返回体的 ignored_params 里**（不是只写在 notes 里），"
    "要按区间取请在改道后用 month 逐月查。"
    "资金线跨对账单、跨期间，"
    "按日/时间/余额链排序，可传 order=desc 从最近一笔开始，重复来源可合并但保留全部来源。返回链状态与具体断点；"
    "BROKEN 表示余额接不上，UNVERIFIABLE 表示缺余额或来源歧义。"
    "普通账户账面侧请用 find_subjects + ledger_balance / search_vouchers；"
    "共享卡账面侧请用 get_shared_card_ledger_line(card_id=...)，再与银行侧逐笔核对。"
    "普通账户可传 row_status 筛选流水处理状态（单值或非空数组）；"
    "POSTED 仅表示已关联凭证，不代表凭证已记账，OPEN 或无关联不证明账上没有凭证。"
    "筛选只影响 rows 和分页 total，summary、issues 与余额仍覆盖完整日期范围。"
    "共享卡（含自动改道）不支持 row_status，指定时返回参数错误。"
    "共享卡 reconciled 仅表示进入有效人工核对组，与余额相等及凭证记账无关。"
    "本工具不修改任何数据。"
)


FundRowStatus = Literal["OPEN", "POSTED", "IGNORED", "REVIEW"]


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
    order: Annotated[str, Field(
        description="交易顺序：asc 正序（默认）/ desc 倒序；余额始终按完整正序资金线计算",
        json_schema_extra={"enum": ["asc", "desc"]})] = "asc",
    row_status: Annotated[Optional[Union[FundRowStatus,
        Annotated[list[FundRowStatus], Field(min_length=1)]]], Field(
        description="仅普通账户：OPEN 待处理 / POSTED 已关联凭证（不等于已记账）/ IGNORED 已忽略 / REVIEW 待复核；"
                    "单值或非空数组，重复值去重；不传或 null 不过滤。共享卡含自动改道不支持；"
                    "只筛选行与分页总数，不改变完整范围汇总、余额及异常")] = None,
    keyword: Annotated[LooseText, Field(
        description="按摘要、附言或对方户名模糊筛选流水（大小写不敏感；仅筛选 rows 与分页 total，不改变 summary）")] = None,
    direction: Annotated[Optional[str], Field(
        description="按银行收支方向筛选：IN 收入 / OUT 支出（仅筛选 rows 与分页 total，不改变 summary）",
        json_schema_extra={"enum": ["IN", "OUT", None]})] = None,
    min_amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="流水金额下界（元；仅筛选 rows 与分页 total）")] = None,
    max_amount: Annotated[Optional[Union[str, Decimal]], Field(
        description="流水金额上界（元；仅筛选 rows 与分页 total）")] = None,
    include_sources: Annotated[bool, Field(
        description="是否返回每笔交易的原始对账单来源明细 sources[]；默认 false 以大幅减少上下文体积，溯源时传 true")] = False,
) -> FundLineResult:
    """读取单成员或跨账套资金卡的连续银行资金线。"""
    order = check_enum(order, ("asc", "desc"), "order")
    want_dir = None
    if direction is not None and str(direction).strip():
        want_dir = check_enum(str(direction).strip().upper(), ("IN", "OUT"), "direction")
    min_amt = _money_param(min_amount, "min_amount")
    max_amt = _money_param(max_amount, "max_amount")
    if min_amt is not None and max_amt is not None and min_amt > max_amt:
        raise McpBadRequest("min_amount 不能大于 max_amount")
    kw = str(keyword).strip().casefold() if keyword and str(keyword).strip() else ""
    statuses = None
    if row_status is not None:
        values = [row_status] if isinstance(row_status, str) else row_status
        if not isinstance(values, list) or not values or any(
                not isinstance(value, str) or value not in get_args(FundRowStatus)
                for value in values):
            raise McpBadRequest("row_status 请传 OPEN / POSTED / IGNORED / REVIEW 单值或非空数组；不筛选请省略或传 null")
        statuses = set(values)
    tc = current_tool_context(ctx)
    if source_id.startswith("shared_card:"):
        if statuses is not None:
            raise McpBadRequest("共享卡不支持 row_status 流水处理状态筛选；请省略该参数后查询整张卡")
        try:
            card_id = int(source_id.removeprefix("shared_card:"))
        except ValueError as exc:
            raise McpBadRequest(
                "资金卡 id 无效（期望 shared_card:<数字>）；请先调用 list_fund_sources 获取"
            ) from exc
        if from_date or to_date:
            raise McpBadRequest("共享卡查询请使用 month；from_date / to_date 仅用于普通账套账户")
        from app.mcp.tools.sharedcard import fund_line_of

        current_page, size = clamp_page(page), clamp_page_size(page_size)
        # 顺序与过滤条件直接下推到 sharedcard.service.fund_line，单次构建工作区不再重跑 2~3 遍；
        # 若单测 monkeypatch 了旧签名 stub，回退到兼容路径。
        import inspect

        if "order" in inspect.signature(fund_line_of).parameters:
            payload = fund_line_of(tc, int(card_id), month=month,
                                   page=current_page, page_size=size, order=order,
                                   keyword=kw or None, direction=want_dir,
                                   min_amount=min_amt, max_amount=max_amt)
            size = int(payload.get("page_size") or size)
            raw_rows = list(payload.get("rows") or [])
        else:
            payload = fund_line_of(tc, int(card_id), month=month,
                                   page=current_page if order == "asc" else 1,
                                   page_size=size)
            size = int(payload.get("page_size") or size)
            raw_rows = list(payload.get("rows") or [])
            if order == "desc":
                total_hint = int(payload.get("total") or 0)
                if total_hint == 0:
                    raw_rows = []
                else:
                    # 倒序第 current_page 页在正序数组中的区间 [lo, hi)
                    hi = max(0, total_hint - (current_page - 1) * size)
                    lo = max(0, hi - size)
                    if lo >= hi:
                        raw_rows = []
                    else:
                        collected: list[dict] = []
                        start_p = lo // size + 1
                        end_p = (hi - 1) // size + 1
                        for p in range(start_p, end_p + 1):
                            chunk = payload if p == 1 else fund_line_of(
                                tc, int(card_id), month=month, page=p, page_size=size)
                            offset = (p - 1) * size
                            for idx, r in enumerate(chunk.get("rows") or []):
                                pos = offset + idx
                                if lo <= pos < hi:
                                    collected.append(r)
                        raw_rows = list(reversed(collected))
                payload = {**payload, "page": current_page, "page_size": size}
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
        } for row in raw_rows]
        total = int(payload.get("total") or 0)
        tc.count(total)
        chain_issues = list(chain.get("issues") or [])
        issue_views, preview_broken, preview_unverifiable = _shared_chain_issues(
            chain_issues, rows)
        issue_total = int(chain.get("issue_count") or len(chain_issues))
        # 优先使用服务层在 [:50] 截断前统计的全量 broken_count / unverifiable_count，防止误判 BROKEN。
        broken_count = (int(chain["broken_count"])
                        if chain.get("broken_count") is not None else preview_broken)
        unverifiable_count = (int(chain["unverifiable_count"])
                              if chain.get("unverifiable_count") is not None else preview_unverifiable)
        chain_status = "BROKEN" if broken_count else ("OK" if chain.get("ok") else "UNVERIFIABLE")
        members = payload.get("members") or []
        notes = [
            f"这是跨账套共享资金卡的银行侧资金线；账面侧请用 get_shared_card_ledger_line(card_id={card_id})，"
            "再取两条线自行逐笔核对；本工具不提供候选配对。",
            "reconciled 仅表示该笔进入有效人工核对组，不表示余额对平或凭证已记账；"
            "false 表示当前未在有效组内，不能据此推断历史上从未核对。",
            "余额与去重在整条资金线上计算，分页只影响 rows；共享卡按 month 过滤。",
            "共享卡归创建者所有，授权与卡归属均由共享卡服务校验。",
        ]
        if issue_total > len(chain_issues):
            notes.append(
                f"只回传了前 {len(chain_issues)} 条链异常，"
                f"issue_count={issue_total} 是完整条数；"
                f"broken_count / unverifiable_count 只按已回传的异常统计。")
        return envelope(
            FundLineResult, caliber="bank_statement_line",
            notes=notes, order=order,
            source_kind="SHARED_CARD", source_id=source_id,
            source_name=card.get("name") or "",
            member_book_count=len({member.get("book_id") for member in members
                                   if member.get("book_id") is not None
                                   and member.get("enabled", True)}),
            bank_name=card.get("bank_name") or "", bank_account_no=card.get("account_no") or "",
            from_date=(payload.get("scope") or {}).get("from_date") or "",
            to_date=(payload.get("scope") or {}).get("to_date") or "",
            total=total, page=int(payload.get("page") or 1),
            page_size=int(payload.get("page_size") or 0),
            paging=paging_block(page=int(payload.get("page") or 1),
                                requested=page_size, effective=size,
                                returned=len(rows), total=total),
            rows=rows,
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
        if statuses is not None:
            raise McpBadRequest("该科目属于共享卡，整张卡不支持 row_status 筛选；请省略该参数后查询")
        return _redirect_to_shared_card(
            ctx, card, month=month, page=page, page_size=page_size, order=order,
            ignored_params=[name for name, given in
                            (("from_date", from_date), ("to_date", to_date))
                            if given],
            keyword=keyword, direction=direction,
            min_amount=min_amount, max_amount=max_amount,
            include_sources=include_sources)
    if month is not None:
        raise McpBadRequest("普通账套账户请使用 from_date / to_date，不要传 month")
    try:
        start, end = fundline.parse_date_range(from_date, to_date)
        line = fundline.account_line(tc.db, book_id, subject_id, start, end)
    except ValueError as exc:
        raise McpBadRequest(str(exc)) from exc
    # 完整线已合并来源并校验余额链；筛选不得改变这些事实。
    transactions = line["transactions"]
    if statuses is not None:
        transactions = [row for row in transactions if row["status"] in statuses]
    if want_dir is not None:
        transactions = [row for row in transactions if row.get("direction") == want_dir]
    if kw:
        transactions = [
            row for row in transactions
            if kw in (row.get("summary") or "").casefold()
            or kw in (row.get("purpose") or "").casefold()
            or kw in (row.get("counterparty_name") or "").casefold()
        ]
    if min_amt is not None or max_amt is not None:
        filtered_txs = []
        for row in transactions:
            amt = money_value(row.get("amount"))
            if min_amt is not None and amt < min_amt:
                continue
            if max_amt is not None and amt > max_amt:
                continue
            filtered_txs.append(row)
        transactions = filtered_txs
    total = len(transactions)
    current_page = clamp_page(page)
    size = clamp_page_size(page_size)
    begin = (current_page - 1) * size
    if order == "desc":
        transactions = list(reversed(transactions))
    rows = []
    for row in transactions[begin:begin + size]:
        item = dict(row, id=str(row.get("id")))
        if not include_sources:
            item["sources"] = []
        rows.append(item)
    tc.count(total)
    notes = []
    broken = int(line["summary"].get("broken_count") or 0)
    unverifiable = int(line["summary"].get("unverifiable_count") or 0)
    if broken or unverifiable:
        notes.append(
            f"这条资金线有 {broken} 处余额断点、{unverifiable} 处无法校验的提示"
            "（issues 里是具体位置）。")
    if line["transactions"] and not line["bank_account_no"]:
        notes.append("银行账号为空表示对账单未提供，不能据此推断账号。")
    if total:
        notes.append(
            f"共 {total} 笔，本次返回第 {current_page} 页（每页最多 {size} 笔）。")
    elif not line["transactions"]:
        # 仅统计对账单份数（单条 COUNT），不再用 fundline._load_scope 水化全历史流水行。
        subject = tc.db.get(Subject, int(subject_id))
        ever = 0
        if subject is not None:
            aliases = [row.id for row in fundline._account_aliases(tc.db, book_id, subject)]
            code_cond = [BankStatement.account_subject_code == subject.code] if subject.code else []
            id_cond = [BankStatement.account_subject_id.in_(aliases)] if aliases else []
            if code_cond or id_cond:
                ever = int(tc.db.scalar(
                    select(func.count(BankStatement.id)).where(
                        BankStatement.book_id == book_id,
                        or_(*(id_cond + code_cond)),
                    )
                ) or 0)
        in_window = int(line["summary"].get("statement_count") or 0)
        if ever == 0:
            notes.append(
                "这个账户**从未导入过对账单**：银行侧没有任何数据 —— "
                "这不是「这个账户没有收支」，而是「没有可对的对象」。")
        elif in_window == 0:
            notes.append(
                f"这个账户导入过对账单（共 {ever} 份），但**本次日期窗口内没有"
                "对账单** —— 换个日期区间再查，或不传日期看整条资金线。")
        else:
            notes.append(
                "本次窗口内的对账单**没有解析出流水行**（导入的文件里没有可读的"
                "流水行）。")
    else:
        if statuses is not None:
            notes.append("完整日期范围内有银行流水，但没有符合所选状态或筛选条件的交易。")
        else:
            notes.append("完整日期范围内有银行流水，但没有符合筛选条件的交易。")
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
        paging=paging_block(page=current_page, requested=page_size,
                            effective=size, returned=len(rows), total=total),
        rows=rows,
        summary=line["summary"],
        issues=line["issues"],
    )


_DESC_ACCOUNT_LEDGER = (
    "读取**任意末级科目的账面明细账**（含普通银行账户的账面侧资金线、押金/应收/应付往来明细账等）："
    "本账这个科目上的逐笔分录，带每一笔之后的余额，以及按需返回的逐期期初、借方、贷方、期末。"
    "与 get_shared_card_ledger_line 的账面侧是**同一套字段、同一套口径**。"
    "现金/银行科目若要核对银行侧，用 get_fund_line(source_id=\"account:账套 id:科目 id\") 另外读一次，"
    "两侧要调用两次、自己逐笔比 —— 本工具不给候选配对，也不给两侧差额。"
    "期初来自宿主账簿引擎（与界面明细账同一份实现），不是从零滚出来的。"
    "只接受末级科目；不传期间时取账套当前在记的那一期；"
    "查历史押金/长期挂账时可传 from_period_code=\"earliest\" 一次从账套首期拉到目标期间（受单次 60 个月上限保护）。"
    "支持可选 keyword 按分录摘要筛选（空格多词 AND）：用于同一铺位/公共科目混有多名租户时按人名拆户，"
    "summary 与每行 book_balance 始终保留该科目**全口径**余额，命中分录的借/贷/净额小计放在 filtered_summary，"
    "每行命中后的滚动净额放在 filtered_balance。"
    "periods_mode 控制逐期汇总（periods）输出：默认 auto（拆户传 keyword 时自动为 none 避免全口径空月噪音，"
    "不传 keyword 时为 nonempty 只输出有发生额的期间）；要看含零发生月的完整逐月序列可显式传 periods_mode=\"full\"。"
    "支持 format=\"tsv\" 与 fields 裁剪返回列（与 ledger_balance 一致），大幅压缩大明细响应体积。"
    "传 include_counterparty=true 时，每行附带对侧科目与 counterparty_cash，一步确认是否实际收付款。"
    "book_balance 带符号（借正贷负）。行上的 reconciled 表示这一笔**是否在有效的"
    "人工核对组里** —— 普通账户没有人工核对组，所以恒为 false，不能读成「从未核对」，"
    "也与两侧余额是否相等、凭证是否记账无关。只读。"
)

_ACCOUNT_LEDGER_ROW_FIELDS = frozenset({
    "id", "voucher_id", "book_id", "book_name", "period",
    "voucher_date", "voucher_no", "posted", "voucher_status",
    "subject_code", "subject_name", "summary", "direction",
    "amount", "book_balance", "aggregate_balance", "filtered_balance",
    "reconciled", "counterparty_cash", "counterparty_subjects",
    "counterparty_cash_ambiguous",
})


def _row_signed_balance(row: Optional[dict]) -> Decimal:
    """明细账行上的余额 → **带符号**的余额（借正贷负）。

    宿主明细账给的是「绝对值 + 方向（借/贷/平）」（``display_side`` 按符号判
    出来的），共享卡账面侧的 ``book_balance`` 是带符号的。同一个字段不能有
    两种口径，这里按方向把符号还原回去 —— 不是另算一遍余额。判据复用
    ``_signed_balance``（余额表逐期展开用的也是它）。
    """
    if not row:
        return Decimal("0")
    return _signed_balance(money_value(row.get("balance")), row.get("direction"))


@mcp_tool(name="get_account_ledger_line", description=_DESC_ACCOUNT_LEDGER)
def get_account_ledger_line(
    ctx: Context,
    book_id: BookId,
    subject_id: Annotated[Optional[int], Field(
        description="科目 id（账套内 id，从 find_subjects 获取）；与 subject_code 二选一，必须是末级科目")] = None,
    subject_code: Annotated[LooseText, Field(
        description="科目编码（与 subject_id 二选一；按目标期间年度自动解析，跨年免换 id）")] = None,
    period_code: PeriodCode = None,
    from_period_code: Annotated[Optional[str], Field(
        description="区间起始期间，格式 YYYY-MM；也支持传 'earliest' 从账套首期起拉取（受单次跨月上限约束）；不传时只查 period_code 那一期")] = None,
    keyword: Annotated[LooseText, Field(
        description="可选：按分录摘要关键词过滤（空格多词 AND，如租户名 '黄晓楠'）；"
                    "summary 与行上 book_balance 仍为全科目口径，命中分录的借/贷/净额小计见 filtered_summary、滚动净额见 filtered_balance")] = None,
    include_counterparty: Annotated[bool, Field(
        description="是否给当前页每笔分录附带对侧科目列表（counterparty_subjects）与 counterparty_cash；默认 false")] = False,
    periods_mode: Annotated[str, Field(
        description="逐期汇总（periods）输出模式："
                    "auto（默认：传 keyword 拆户时为 none，否则为 nonempty 只含发生额或分录的期间）/ "
                    "nonempty（仅输出有发生额或有分录的期间）/ "
                    "full（区间内逐月全量输出，含零发生月）/ "
                    "none（不输出 periods）",
        json_schema_extra={"enum": ["auto", "nonempty", "full", "none"]})] = "auto",
    format: Annotated[str, Field(
        description="输出形态：json（默认）/ tsv（紧凑制表符表，数据在 table 字段、rows 为空）",
        json_schema_extra={"enum": ["json", "tsv"]})] = "json",
    fields: Annotated[Optional[list[str]], Field(
        description="可选：指定返回的分录列（json 与 tsv 均生效，如 ['voucher_date','voucher_no','summary','direction','amount','book_balance']）；"
                    "format=tsv 不传时默认返回核心列（拆户自动含 filtered_balance，含对侧科目时自动附带对侧列）")] = None,
    include_unposted: IncludeUnposted = True,
    order: Annotated[str, Field(
        description="分录排序：asc 正序（默认）/ desc 倒序（余额仍按正序滚动）",
        json_schema_extra={"enum": ["asc", "desc"]})] = "asc",
    page: Page = 1,
    page_size: PageSize = None,
) -> AccountLedgerLineResult:
    """读取末级科目的账面逐笔明细账/资金线。"""
    order = check_enum(order, ("asc", "desc"), "order")
    raw_periods_mode = check_enum(
        periods_mode, ("auto", "nonempty", "full", "none"), "periods_mode")
    fmt = check_enum(format, ("json", "tsv"), "format")
    selected_fields: Optional[list[str]] = None
    if fields is not None:
        cleaned_fields: list[str] = []
        seen_fields: set[str] = set()
        for col in fields:
            name = str(col).strip()
            if name and name not in seen_fields:
                seen_fields.add(name)
                cleaned_fields.append(name)
        if not cleaned_fields:
            raise McpBadRequest("fields 不能为空列表")
        unknown = [name for name in cleaned_fields if name not in _ACCOUNT_LEDGER_ROW_FIELDS]
        if unknown:
            raise McpBadRequest(
                f"fields 里有不认识的列：{'、'.join(unknown)}；"
                f"可用：{'、'.join(sorted(_ACCOUNT_LEDGER_ROW_FIELDS))}")
        selected_fields = cleaned_fields

    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)
    db = tc.db

    notes: list[str] = []
    book_periods = all_periods(db, book_id)
    if period_code:
        period = find_period_by_code(db, book_id, period_code)
    else:
        period = current_period(db, book_id)
        if period is None:
            raise McpBadRequest("该账套还没有会计期间")
        notes.append(f"未指定期间，取账套当前在记的那一期 {period.code}。")
    from_period = period
    if from_period_code:
        raw_from = str(from_period_code).strip()
        if raw_from.lower() == "earliest":
            if not book_periods:
                raise McpBadRequest("该账套还没有会计期间")
            from_period = book_periods[0]
            limit = settings.mcp_max_range_months
            span = months_between(from_period, period)
            if span > limit:
                upto = [p for p in book_periods if p.ord <= period.ord]
                split_from = upto[-limit].code if len(upto) >= limit else from_period.code
                split_end = upto[-limit - 1].code if len(upto) > limit else from_period.code
                raise McpPeriodError(
                    f"from_period_code='earliest' 覆盖 {from_period.code} ~ {period.code}（共 {span} 个月），"
                    f"超过单次上限 {limit} 个月；请分两段查询："
                    f"先查 {from_period.code} ~ {split_end}，再查 {split_from} ~ {period.code}"
                )
            notes.append(f"from_period_code='earliest'：已自动定位到账套首期 {from_period.code}。")
        else:
            from_period = find_period_by_code(db, book_id, raw_from)
        check_range(from_period, period)

    if subject_id is not None:
        subject = db.get(Subject, int(subject_id))
        if subject is None or subject.book_id != book_id:
            raise McpNotFoundError("科目不存在或不属于该账套；请先用 find_subjects 确认")
    elif subject_code and str(subject_code).strip():
        clean_code = str(subject_code).strip()
        subject = db.scalar(
            select(Subject).where(
                Subject.book_id == book_id,
                Subject.year == period.year,
                Subject.code == clean_code,
            )
        )
        if subject is None:
            raise McpNotFoundError(
                f"该账套 {period.year} 年度科目表里没有编码 {clean_code}；请用 find_subjects 确认")
    else:
        raise McpBadRequest("必须指定 subject_id 或 subject_code")

    if subject.year != period.year:
        raise McpBadRequest(
            f"科目 {subject.code} 的这个 id 属于 {subject.year} 年的科目表；"
            f"本次止于 {period.year} 年，请改用 {period.year} 年那一行的 id 或直接传 subject_code"
            "（同一编码在不同年度是两个 id）")
    if not subject.is_leaf:
        raise McpBadRequest(
            f"{subject.code} {subject.name} 不是末级科目：凭证只记在末级科目上，"
            "这个科目的账面线请按它下面的末级科目分别查，或用 monthly_detail(code_prefix=...) 查整棵子树")

    kw_tokens, dropped_kw_tokens = split_keywords_with_overflow(keyword)
    if dropped_kw_tokens:
        notes.append(
            f"keyword 超过单次上限 8 个词元，以下 {len(dropped_kw_tokens)} 个词未参与筛选："
            f"{'、'.join(dropped_kw_tokens)}。")

    effective_periods_mode = (
        ("none" if kw_tokens else "nonempty")
        if raw_periods_mode == "auto"
        else raw_periods_mode
    )

    detail = detail_ledger(db, book_id, int(subject.id), from_period, period,
                           include_unposted)

    entries: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    for row in detail["rows"]:
        if row.get("kind") != "ENTRY":
            continue
        debit = money_value(row.get("debit"))
        credit = money_value(row.get("credit"))
        signed = _row_signed_balance(row)
        month = row.get("period") or ""
        counts[month] = counts.get(month, 0) + 1
        entries.append({
            "id": None,
            "voucher_id": row.get("voucher_id"),
            "book_id": book_id,
            "book_name": book.name,
            "period": month,
            "voucher_date": row.get("voucher_date") or "",
            "voucher_no": row.get("voucher_no") or "",
            "posted": (row.get("status") == "POSTED"),
            "voucher_status": row.get("status") or "",
            "subject_code": row.get("subject_code") or subject.code,
            "subject_name": row.get("subject_name") or subject.name,
            "summary": row.get("summary") or "",
            "direction": "DEBIT" if debit != 0 else "CREDIT",
            "amount": money_str(debit if debit != 0 else credit),
            "book_balance": money_str(signed),
            "aggregate_balance": money_str(signed),
            "reconciled": False,
        })

    opening_row = next((r for r in detail["rows"] if r.get("kind") == "OPENING"), None)
    opening = _row_signed_balance(opening_row)
    month_opening = opening
    all_periods_out: list[dict[str, Any]] = []
    for row in detail["rows"]:
        if row.get("kind") != "MONTH_TOTAL":
            continue
        month = row.get("period") or ""
        closing = _row_signed_balance(row)
        all_periods_out.append({
            "month": month,
            "opening": money_str(month_opening),
            "debit": money_str(row.get("debit")),
            "credit": money_str(row.get("credit")),
            "closing": money_str(closing),
            "count": counts.get(month, 0),
        })
        month_opening = closing
    summary = {
        "opening": money_str(opening),
        "debit": money_str(sum((money_value(p["debit"]) for p in all_periods_out),
                               Decimal("0"))),
        "credit": money_str(sum((money_value(p["credit"]) for p in all_periods_out),
                                Decimal("0"))),
        "closing": all_periods_out[-1]["closing"] if all_periods_out else money_str(opening),
        "entry_count": len(entries),
    }

    if effective_periods_mode == "none":
        periods_out: list[dict[str, Any]] = []
    elif effective_periods_mode == "nonempty":
        periods_out = [
            p for p in all_periods_out
            if p["count"] > 0 or money_value(p["debit"]) != 0 or money_value(p["credit"]) != 0
        ]
    else:
        periods_out = all_periods_out
    periods_total: Optional[int] = (
        len(all_periods_out) if len(periods_out) < len(all_periods_out) else None
    )

    # 可选按摘要关键词筛选分录（用于同铺位/公共科目拆户）：保留全科目 summary，另算 filtered_summary 与每行滚动 filtered_balance。
    filtered_summary: Optional[dict[str, Any]] = None
    full_entry_count = len(entries)
    if kw_tokens:
        low_tokens = [t.casefold() for t in kw_tokens]
        entries = [
            e for e in entries
            if all(t in (e.get("summary") or "").casefold() for t in low_tokens)
        ]
        f_debit = Decimal("0")
        f_credit = Decimal("0")
        running_filtered = Decimal("0")
        for e in entries:
            amt = money_value(e["amount"])
            if e["direction"] == "DEBIT":
                f_debit += amt
                running_filtered += amt
            else:
                f_credit += amt
                running_filtered -= amt
            e["filtered_balance"] = money_str(running_filtered)
        f_net = f_debit - f_credit
        f_side, f_abs = display_side(subject, f_net)
        filtered_summary = {
            "keyword": str(keyword).strip(),
            "tokens": kw_tokens,
            "entry_count": len(entries),
            "debit": money_str(f_debit),
            "credit": money_str(f_credit),
            "net": money_str(f_net),
            "abs_net": money_str(f_abs),
            "side": f_side,
        }
        extra_periods = "、periods" if effective_periods_mode != "none" else ""
        notes.append(
            f"已按摘要「{str(keyword).strip()}」筛选（命中 {len(entries)}/{full_entry_count} 笔）："
            f"summary{extra_periods} 与行上 book_balance 仍为全科目口径，"
            "命中分录小计与滚动净额见 filtered_summary / filtered_balance"
            "（仅统计本区间内命中分录，不含区间前余额）。"
        )

    # 仅对现金/银行类科目查对账单与共享卡归属，避免非现金科目（如押金/应收/费用）做无意义探测和误报。
    is_cash_subj = is_cash_code(subject.code)
    bank_available = False
    card = None
    if is_cash_subj:
        aliases = {row.id for row in fundline._account_aliases(db, book_id, subject)}
        if aliases:
            bank_available = db.scalar(
                select(BankStatement.id).where(
                    BankStatement.book_id == book_id,
                    BankStatement.account_subject_id.in_(aliases)).limit(1)
            ) is not None
        card = _shared_card_of_subject(tc, book_id, int(subject.id))
        if card is not None:
            card_summary = card.get("summary") or {}
            if card_summary:
                bank_available = int(card_summary.get("row_count") or 0) > 0

    if is_cash_subj:
        notes.append(
            "direction 是**会计方向**（DEBIT=借方、CREDIT=贷方），与银行方向相反"
            "（收钱=借方）。")
    if not include_unposted:
        notes.append(
            "本次只含已记账凭证（include_unposted=false）：未记账的草稿不在线上，"
            "余额也会少掉它们。")
    if card is not None:
        notes.append(
            f"这个科目登记在共享卡「{card.get('name') or card.get('id')}」上："
            "**本账没有单独的对账单** —— 这张卡的银行流水与核对都在整张卡上，"
            f"用 get_fund_line(source_id=\"shared_card:{int(card['id'])}\") 读；"
            "共用这张卡的其他账套的账面线在 "
            f"get_shared_card_ledger_line(card_id={int(card['id'])}) 里。")
    elif is_cash_subj and not bank_available:
        notes.append(
            "这个账户**没有可读的对账单流水**（没导入过对账单，或导入的文件没有"
            "解析出流水行）：上面读到的是**账上那一本**，银行侧是空的 —— "
            "没有可对的对象，两侧差异无从谈起。")

    total = len(entries)
    if order == "desc":
        entries = list(reversed(entries))
    current_page, size = clamp_page(page), clamp_page_size(page_size)
    begin = (current_page - 1) * size
    rows = entries[begin:begin + size]

    # 可选给当前页每笔分录附带对侧科目与 counterparty_cash（单次批量查库）
    if include_counterparty and rows:
        page_vids = sorted({int(r["voucher_id"]) for r in rows if r.get("voucher_id") is not None})
        if page_vids:
            v_entries = list(db.scalars(
                select(Entry).where(Entry.book_id == book_id, Entry.voucher_id.in_(page_vids))
            ).all())
            entries_by_vid: dict[int, list[Entry]] = {}
            cp_sids: set[int] = set()
            for ve in v_entries:
                entries_by_vid.setdefault(int(ve.voucher_id), []).append(ve)
                cp_sids.add(int(ve.subject_id))
            cp_subj_map = _subject_map(db, cp_sids)
            cp_path_map = build_subject_paths(db, cp_subj_map.values()) if cp_subj_map else {}
            has_ambiguous_cp = False
            for r in rows:
                vid = r.get("voucher_id")
                ve_list = entries_by_vid.get(int(vid), []) if vid is not None else []
                row_dir = r.get("direction") or ""
                opp_entries = [ve for ve in ve_list if ve.direction != row_dir]
                same_entries = [ve for ve in ve_list if ve.direction == row_dir]
                opp_cash = False
                opp_non_cash = False
                cp_labels: list[str] = []
                seen_cp: set[str] = set()
                for oe in opp_entries:
                    s_obj = cp_subj_map.get(int(oe.subject_id))
                    if s_obj is not None:
                        if is_cash_code(s_obj.code):
                            opp_cash = True
                        else:
                            opp_non_cash = True
                        lbl = f"{s_obj.code} {cp_path_map.get(int(s_obj.id), s_obj.name or '')}"
                        if lbl not in seen_cp:
                            seen_cp.add(lbl)
                            cp_labels.append(lbl)
                is_comp_amb = len(same_entries) > 1 and opp_cash and opp_non_cash
                if is_comp_amb:
                    has_ambiguous_cp = True
                r["counterparty_cash"] = opp_cash
                r["counterparty_subjects"] = cp_labels[:5]
                r["counterparty_cash_ambiguous"] = is_comp_amb
            if has_ambiguous_cp:
                notes.append(
                    "部分明细行来自多借多贷复合凭证且对侧同时含现金类与非现金类科目"
                    "（counterparty_cash_ambiguous=true）：counterparty_cash 按整张凭证判定，请结合摘要核实。")

    table: Optional[str] = None
    returned_count = len(rows)
    if fmt == "tsv":
        if selected_fields is not None:
            columns = selected_fields
        else:
            columns = ["voucher_date", "voucher_no", "summary", "direction", "amount", "book_balance"]
            if kw_tokens:
                columns.append("filtered_balance")
            if include_counterparty:
                columns.extend(["counterparty_cash", "counterparty_subjects"])
        lines = ["\t".join(columns)]
        for r in rows:
            cells = []
            for name in columns:
                val = r.get(name)
                if isinstance(val, bool):
                    val = "true" if val else "false"
                elif isinstance(val, list):
                    val = "; ".join(str(item) for item in val)
                cells.append("" if val is None
                             else str(val).replace("\t", " ").replace("\n", " "))
            lines.append("\t".join(cells))
        table = "\n".join(lines)
        rows = []
        notes.append(
            f"format=tsv：数据在 table（制表符分隔，首行列名 {','.join(columns)}）；"
            "rows 为空，total 仍是全部笔数。")

    tc.count(total)
    if total == 0:
        notes.append("这个范围内没有匹配的账面分录。" if kw_tokens else "这个范围内没有账面分录。")
    elif total > size or current_page > 1:
        notes.append(f"共 {total} 笔，本次返回第 {current_page} 页（每页最多 {size} 笔）。")

    # **覆盖度**：期初/期末依赖账套首期以来的全部发生额，所以窗口取
    # 「账套首期至本期」—— 只看本期会把更早期间的草稿藏掉，报出一个错误的
    # FULL。有了它，include_unposted=false 时被排除的草稿有张数，agent 才
    # 分得清「没有账面分录」与「有草稿但被口径排除」。
    window = [p for p in book_periods if p.ord <= period.ord]
    coverage = voucher_coverage(
        db, book_id, window, include_unposted=include_unposted)
    if window and window[0].code != detail["from_period"]:
        notes.append(
            f"coverage 覆盖 {window[0].code} ~ {window[-1].code}："
            "期初/期末依赖自账套首期至本期的全部发生额，不只是本次区间。")
    cov_note = coverage_note(
        coverage,
        revert_hint=("include_unposted=false" if not include_unposted else None))
    if cov_note:
        notes.insert(0, cov_note)

    subj_parent_code = (
        db.scalar(select(Subject.code).where(Subject.id == subject.parent_id))
        if subject.parent_id is not None else None
    )
    subj_path = build_subject_paths(db, [subject]).get(int(subject.id), subject.name)

    return envelope(
        AccountLedgerLineResult,
        caliber="account_ledger_line",
        notes=notes,
        book_id=book_id,
        book_name=book.name,
        subject=subject_dict(subject, parent_code=subj_parent_code, path=subj_path),
        bank_available=bank_available,
        from_period=detail["from_period"],
        to_period=detail["to_period"],
        periods_mode=effective_periods_mode,
        periods_total=periods_total,
        periods=periods_out,
        summary=summary,
        filtered_summary=filtered_summary,
        rows=rows,
        table=table,
        selected_fields=(selected_fields if fmt == "json" else None),
        page=current_page,
        page_size=size,
        paging=paging_block(page=current_page, requested=page_size,
                            effective=size, returned=returned_count, total=total),
        total=total,
        coverage=coverage,
    )


@mcp_tool(
    name="list_fund_sources",
    description=_DESC_FUND_SOURCES,
)
def list_fund_sources(ctx: Context, book_id: BookId) -> FundSourceListResult:
    """列出指定账套可用的普通银行账户与跨账套共享卡组成的统一资金卡清单。"""
    tc = current_tool_context(ctx)
    book = require_book(tc, book_id)
    subjects = list(tc.db.scalars(
        select(Subject).where(
            Subject.book_id == book_id,
            or_(*[Subject.code.startswith(prefix) for prefix in CASH_SUBJECT_PREFIXES]),
        ).order_by(Subject.code, Subject.year.desc(), Subject.id.desc())
    ).all())
    # 只投影必要列，不水化大体积的 BankStatement.diagnosis JSONB。
    stmt_rows = tc.db.execute(
        select(
            BankStatement.account_subject_id,
            BankStatement.account_subject_code,
            BankStatement.bank_name,
            BankStatement.account_no,
        ).where(BankStatement.book_id == book_id)
    ).all()

    # 内存建索引替代逐科目 3×N fundline._account_aliases 查询。
    by_id = {s.id: s for s in subjects}
    by_code: dict[str, list[Subject]] = {}
    by_parent_code_name: dict[tuple[str, str], list[Subject]] = {}
    for s in subjects:
        by_code.setdefault(s.code, []).append(s)
        parent = by_id.get(s.parent_id) if s.parent_id else None
        p_code = parent.code if parent is not None else ""
        if s.name:
            by_parent_code_name.setdefault((p_code, s.name), []).append(s)

    latest: dict[str, Subject] = {}
    for subject in subjects:
        latest.setdefault(subject.code, subject)
    sources = []
    handled: set[int] = set()
    cards = []
    cards_unavailable = False
    try:
        from app.mcp.tools.sharedcard import cards_of

        cards = cards_of(tc)
    except (McpForbiddenError, McpInternalError, McpNotFoundError, McpNotSupportedError):
        cards_unavailable = True

    def enabled_members(card: dict) -> list[dict]:
        return [member for member in card.get("members") or []
                if member.get("enabled", True)]

    hit_cards = [card for card in cards
                 if any(int(member.get("book_id") or 0) == book_id
                        for member in enabled_members(card))]
    member_of: dict[str, dict] = {}
    for card in hit_cards:
        for member in enabled_members(card):
            if int(member.get("book_id") or 0) != book_id:
                continue
            code = (member.get("subject_code") or "").strip()
            if code:
                member_of.setdefault(code, card)

    for subject in sorted(latest.values(), key=lambda row: (-row.year, row.code)):
        if not subject.is_leaf:
            continue
        alias_objs = list(by_code.get(subject.code, []))
        parent = by_id.get(subject.parent_id) if subject.parent_id else None
        if parent is not None and subject.name:
            alias_objs.extend(by_parent_code_name.get((parent.code, subject.name), []))
        aliases = {row.id for row in alias_objs} or {subject.id}
        alias_codes = {row.code for row in alias_objs if row.code} | {subject.code}
        if aliases & handled:
            continue
        handled.update(aliases)
        if not subject.active:
            continue
        if (subject.code or "").strip() in member_of:
            continue
        account_statements = [
            row for row in stmt_rows
            if row[0] in aliases or (row[1] and row[1] in alias_codes)
        ]
        bank_names = sorted({(row[2] or "").strip() for row in account_statements if (row[2] or "").strip()})
        account_nos = sorted({(row[3] or "").strip() for row in account_statements if (row[3] or "").strip()})
        sources.append({
            "id": f"account:{book_id}:{subject.id}", "kind": "ACCOUNT",
            "name": subject.name, "bank_name": "、".join(bank_names),
            "account_no": "、".join(account_nos), "book_id": book_id,
            "book_name": book.name, "subject_id": subject.id,
            "subject_code": subject.code, "subject_name": subject.name,
            "subject_year": subject.year, "member_book_count": 1,
            "has_statement": bool(account_statements),
            "statement_count": len(account_statements),
            "statement_note": "已导入对账单" if account_statements else "未导入对账单",
        })

    notes = [
        f"本次只列**{book.name}**（book_id={book_id}）这一本账的资金卡："
        "普通账户是这本账启用中的 1002 末级科目，同一账户跨年度只列一次；"
        "has_statement=false 表示未导入对账单。"
        "subject_name 是科目名，银行或账号为空表示没有可用的对账单字段，不猜测补全。",
        "共享卡只列「这本账是它的**启用**成员」的卡；命中后 members **完整列出全部启用成员**"
        "（不裁剪成本账那一条）—— 这样才看得出这张卡还连着哪本账，查整卡资金线时不会"
        "把另一本的流水当成串账。member_book_count 也按启用成员计，停用成员不出现。",
        "**登记在共享卡上的科目不再单独列出**：它们由那张卡的 members 表达。"
        "查这类科目的资金线等于查整张卡（get_fund_line 会自动改走卡的口径）。",
        "普通账户 id 格式为 account:账套 id:科目 id；共享卡 id 格式为 shared_card:卡 id。",
        "共享卡条目的 has_statement 与普通账户同一套含义（有没有导入过对账单）"
        "—— 卡只有一份对账单，它不在本账的科目上，而是挂在整张卡上。",
    ]
    for card in hit_cards:
        members = enabled_members(card)
        # 共享卡的对账单状态宿主侧拿得到：卡列表里每张卡带 ``summary``
        # （最近一份对账单的摘要），它为空就是这张卡一份对账单都没有 ——
        # 不用让 agent 逐卡补查。
        summary = card.get("summary") or {}
        has_statement = bool(summary.get("statement_id"))
        statement_note = "已导入对账单" if has_statement else "未导入对账单"
        sources.append({
            "id": f"shared_card:{card.get('id')}", "kind": "SHARED_CARD",
            "name": card.get("name") or "", "bank_name": card.get("bank_name") or "",
            "account_no": card.get("account_no") or "",
            "member_book_count": len({member.get("book_id") for member in members
                                       if member.get("book_id") is not None}),
            "has_statement": has_statement,
            "statement_note": statement_note,
            "members": members,
        })
    if cards_unavailable:
        # **不是「名下没有卡」**：没授权或共享卡取数失败时也走这条 —— 说成
        # 「没有卡」会让 agent 以为这个账套的银行账户就这么多。
        notes.append("共享卡对账功能未启用或当前账号不可用；本次只列出了这本账的普通账户。")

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
        (ledger_balance, "查科目余额表"),
        (monthly_detail, "查月度科目明细"),
        (list_fund_sources, "列资金卡"),
        (get_fund_line, "查资金卡银行线"),
        (get_account_ledger_line, "查普通账户账面线"),
    ):
        add_readonly_tool(
            server, fn, name=fn.__name__, title=title)
