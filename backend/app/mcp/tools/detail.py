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
凭证检索委托 ``accounting/vouchers.voucher_selection``（界面列表用的同一份
WHERE 构造），收付判定委托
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
from sqlalchemy import String, and_, case, cast, func, not_, or_, select, true

from app.accounting.organize import carry_forward_clause, is_carry_forward
from app.accounting.vouchers import (
    keyword_entry_exists,
    side_totals,
    split_keyword_tokens,
    version_token,
    voucher_selection,
)
from app.accounting.years import subjects_of
from app.bankstatement import fundline
from app.bankstatement.caliber import BANK_ACCOUNT_PREFIXES
from app.core.config import settings
from app.core.voucher_no import seq_expr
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
    posting_caliber_label,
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
from app.mcp.compress import columnar, compress_rows
from app.mcp.coverage import coverage_note, voucher_coverage
from app.mcp.errors import (
    McpBadRequest,
    McpForbiddenError,
    McpInternalError,
    McpNotFoundError,
    McpNotSupportedError,
    no_periods_error,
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
    "**subject_keyword / any_keyword 解析出的科目数不受 mcp_max_subjects 限制**"
    "（它是内部一条 IN 查询，只有显式 subject_ids 受上限约束）；"
    "拿不准词在科目还是摘要里时，可直接传 any_keyword（同时搜凭证文字与科目名/编码，空格多词 AND）。"
    "min_amount/max_amount 筛的是**单条分录**金额，不是整张凭证合计；要按整张凭证合计反查请用 "
    "voucher_total_min/voucher_total_max；需要同时命中红字负数时传 match_abs_amount=true。"
    "**默认一次只查一个会计年度**：显式的 date_from/date_to 超出该年度窗口会直接"
    "报错（不会被悄悄夹窄）；需要跨年检索时请传 years=[2025,2026] 或 all_years=true"
    "（仍受单次跨月上限约束），或改用 global_search。"
    "当查询返回 0 条时，服务端会自动探测并在 hints[] 里给出其他年度/其他账套/科目表/银行流水/红字线索。"
    "group_by 的分组**默认按 |净额| 降序取前 group_limit 组（默认 50）**，"
    "group_total 与 group_totals 仍是全部分组的数，翻页用 group_page。"
    "group_scope 决定汇总范围：默认 voucher（命中凭证的全部分录，含对侧）；"
    "match_only 只汇总命中分录，适合同一张凭证里只要费用/收入一侧的金额。"
    "group_by=counterparty 时，「对方」取同一张凭证里方向相反、金额最大的那条"
    "分录（并列取科目编码小的），单边凭证归入「（无对方分录）」。"
    "分组按每条分录的摘要 / 科目 / 期间 / 方向分桶，借贷合计按列求和、负数照减，"
    "与凭证合计同口径；groups[] 行上**没有 status**，默认口径下它的合计含未记账金额。"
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
    "此时用 items[].entries_returned / entries_complete 判断分录是否完整；"
    "include_counterparty=true 另给同凭证反方向科目的 counterparty_totals 汇总，"
    "它是汇总证据，不是逐条配对或付款证明。"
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
    "**total 是命中的凭证张数，matched_entries 是命中的分录条数** —— 一张凭证里可能有多条"
    "分录命中，两个数不相等是常事，别把分录条数当凭证张数报出去。"
    "分页看 paging：page_size_effective 是**实际页长**（超上限会被夹住，"
    "capped_by=max_page_size），returned 是**本次内联了几张** —— 带 "
    "include_entries 的页超过返回体阈值时会被截成前若干张预览（完整数据在 "
    "artifact），此时 returned < page_size_effective，**那不是页长变小了**，"
    "翻页仍按 page_size_effective 算。**match_only 的分录是「任一条件命中」**：凭证级筛选是空格多词 AND（词元都得在凭证里出现），但 entries_filter=match_only 给出的分录只要**命中其中一条**（任一词元、任一科目、任一金额）就算 —— 同一张合并凭证里别的租户的分录可能被带进来。每条分录上的 `matched_tokens` 给出它**实际命中了哪几个词元**，据此判断该不该算进答案。"
)

_DESC_BALANCE = (
    "科目余额表。与界面上的「科目余额表」是**同一份实现**（"
    "ledger/queries.balance_sheet_of_accounts），所以同一期间的同一行数字"
    "必然一致。side 是期末余额所在的借贷方（借/贷/平），按**符号**判定，"
    "不是按科目自然方向反推。"
    "每一行都带 subject_id 与完整科目路径 path —— search_vouchers / get_account_ledger_line 要的是"
    "id，不用再拿 code 去 find_subjects 换一遍；keyword 也支持按完整路径与混合标识（如 '押金 2#712'）匹配。"
    "**默认只返回有余额或发生额的行**（全 0 的科目不返回，免得 200 行里 80% 是 "
    "0.00）；看全表请传 include_zero=true。total 是**本次过滤后**的行数。"
    "**check 里的合计恒按「全部末级科目」算，不受本次任何过滤影响**"
    "（category / code_prefixes / subject_ids / keyword / include_zero 都一样）"
    "—— 所以它**不是**「本次查到的这些科目的合计」，别拿它当答案；"
    "rows 逐行相加也不等于合计（父科目行不计入，每行 included_in_totals 标明）。"
    "**要「本次查到的这些末级科目合计」，看顶层 `filtered`**"
    "（按本次过滤后的全部末级行算，与手加行之和一致，不是当前页）；"
    "check 里的合计是**全账簿**口径，两个数不是一回事。"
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
    "结果逐本放在 books[] 里，顶层仍属于锚点 book_id，**不提供跨账套合计**。**返回体形状（键名以这里为准）**：余额行在 `rows[]`，每行主键 `subject_id` 是科目 id；行上的字段是 subject_id / code / name（别名 subject_code / subject_name）/ path / category / direction / opening_side / opening / **period_debit** / **period_credit** / ytd_debit / ytd_credit / closing / side / included_in_totals / contains_carry_forward —— **没有 debit / credit 这两个字段**（本期发生额叫 period_debit / period_credit）；`check` 里的合计**恒按全部末级科目算**，不受本次过滤影响（check.scope 写着这一点）—— 别把合计读成「本次查到的合计」，那个数在顶层 `filtered` 里；`group_by_period=true` 时逐期行在 `period_rows[]`（每行带 `entries` 该期该科目的**分录条数**与 `zero_activity` 该期有没有分录 —— **挂着余额的科目零发生期照样出现**（余额与上期相同，因为该期没有业务）；`entries=0` 才是「这期没业务」，且**不等于**「这期没记账」）。**余额表是「科目级」口径**：同一个末级科目里混着多个租户时（换租户共用科目），余额是**全体**的 —— 问「某个人还欠多少」要用 get_account_ledger_line 传 keyword 按摘要拆户，直接读余额表会把别人的钱算进去。"
    "**opening 不是年初余额**：它是**本次查询区间第一期的期初**（= 上一期期末）—— "
    "查 2026-12 拿到的是 2026-11 月末的数；要年初到现在的发生额看 ytd_debit / ytd_credit。"
    "**父科目行（included_in_totals=false）是它下面末级科目的和** —— "
    "别把父级行与末级行再加一遍（同一笔钱数两遍）。"
    "**要与利润表勾稽**：传 from_period_code=年初、period_code=期末、exclude_carry_forward=true，"
    "include_unposted 与 render_report 取同一个值 —— 这时余额表的 ytd_credit/ytd_debit 与利润表的「本年累计」是**同一口径**，可以直接比。"
    "返回体形状：rows[] 是余额行（顶层），试算合计在 check，逐期行在 period_rows"
    "（group_by_period=true 时）；分页看 paging.page_size_effective / returned。"
    "**压缩（compress 参数，默认 full）**："
    "默认紧凑文本传输层下，三档均会统一展开为标准 Markdown 管道表（`[rows]` / `[period_rows]`），"
    "无需手工做列式还原；`compress` 在紧凑文本下主要控制是否附带顶层行数守恒核对（`*_counts`）、"
    "科目恒定属性表（`*_subjects`）与连续零发生段（`*_zero_runs`）。"
    "仅当服务端切到 JSON 传输模式（`MCP_RESPONSE_FORMAT=json`）或下载 artifact JSON 文件时，"
    "`rows` / `period_rows` 为空、数据以列式放在 `rows_compressed` / `period_rows_compressed`"
    "（每列为标量或等长数组，行数看 `counts.row_count`；要行数组原样传 `compress=\"none\"`，"
    "只要列式传 `compress=\"columns\"`）。"
    "**format=tsv 时逐期行在 period_table**（保留两位小数与 `DEBIT`/`CREDIT` 全称，与紧凑表的去尾零与 `D`/`C` 区分） —— 逐期行是最占体积的一块，别只把余额行进表。"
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
        amount = money_value(value)
    except (InvalidOperation, ArithmeticError, ValueError):
        raise McpBadRequest(f"{name} 不是合法金额：{value!r}") from None
    if not amount.is_finite():
        raise McpBadRequest(f"{name} 必须是有限金额：{value!r}")
    return amount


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


def _filtered_totals(rows: list[dict], numeric: bool) -> dict:
    """**本次过滤后**的末级行合计（与 ``check`` 的全账簿合计不是一回事）。

    ``check`` 恒按**全部末级科目**算（试算平衡是全账簿的事，不随返回档位
    变），而调用方要的往往是「我这次查到的这些科目一共多少」。手加行既
    容易把父科目行（``included_in_totals=false``）算进去，又会随翻页变数
    —— 这里按过滤后的**全部**末级行给一份。

    **不算父科目行**：否则同一个数会被上下级重复计入。
    """
    leaf_rows = [row for row in rows if row.get("is_leaf")]

    def _sum(key: str) -> Decimal:
        return sum((Decimal(str(row.get(key) or 0)) for row in leaf_rows),
                   Decimal("0"))

    def _sum_side(key: str, side_key: str, side: str) -> Decimal:
        return sum((Decimal(str(row.get(key) or 0)) for row in leaf_rows
                    if row.get(side_key) == side), Decimal("0"))

    return {
        "scope": "本次过滤后的末级科目行（全部页合计，不是当前页）",
        "row_count": len(leaf_rows),
        "opening_debit": _money_view(
            _sum_side("opening", "opening_direction", "借"), numeric),
        "opening_credit": _money_view(
            _sum_side("opening", "opening_direction", "贷"), numeric),
        "period_debit": _money_view(_sum("period_debit"), numeric),
        "period_credit": _money_view(_sum("period_credit"), numeric),
        "ytd_debit": _money_view(_sum("ytd_debit"), numeric),
        "ytd_credit": _money_view(_sum("ytd_credit"), numeric),
        "closing_debit": _money_view(
            _sum_side("closing", "direction", "借"), numeric),
        "closing_credit": _money_view(
            _sum_side("closing", "direction", "贷"), numeric),
    }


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


def _fetch_all_matching(db, selection, *, sort, limit_hint="透视") -> list[Voucher]:
    """取**全部**命中的凭证（透视与方向过滤用），带上限闸门。

    **为什么不能只聚合当前这一页。** ``group_by`` 要回答的是
    「2025 年电费一共多少」——那是**整批**命中凭证的合计。拿当前页（默认
    50 张）去汇总，报出来的数就是错的，而且看着还挺正常。

    上限用 ``settings.mcp_max_merge_vouchers``（默认 2000 张），超了直接报错
    并说清怎么缩小范围 —— 宁可让调用方缩小区间，也不要给一份只算了前 2000 张
    的「合计」。
    """
    from app.accounting.vouchers import _apply_sort
    limit = _max_merge_vouchers()
    total = int(db.scalar(
        select(func.count()).select_from(selection.subquery())) or 0)
    if total > limit:
        raise McpBadRequest(
            f"这个区间里命中的凭证有 {total} 张，超过{limit_hint}上限 "
            f"{limit} 张；请缩小日期范围或加上科目过滤后重试")
    from sqlalchemy.orm import selectinload
    return list(db.scalars(
        _apply_sort(selection.join(Period, Voucher.period_id == Period.id), sort)
        .options(selectinload(Voucher.entries))
    ).unique().all())


def _group_vouchers(vouchers, group_by: str, db, entry_matches=None) -> tuple[list[dict], dict]:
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
            if entry_matches is not None and not entry_matches(entry, voucher):
                continue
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


def _matching_entry_clause(subject_ids, keyword, any_keyword_tokens,
                           min_amount, max_amount, match_abs_amount, direction=None):
    filters = []
    if subject_ids:
        filters.append(Entry.subject_id.in_(subject_ids))
    amount = func.abs(Entry.amount) if match_abs_amount else Entry.amount
    bounds = []
    if min_amount is not None:
        bounds.append(amount >= min_amount)
    if max_amount is not None:
        bounds.append(amount <= max_amount)
    if bounds:
        filters.append(and_(*bounds))
    for token in split_keyword_tokens(keyword or ""):
        filters.append(or_(
            Voucher.voucher_no.ilike(f"%{token}%"),
            Voucher.remark.ilike(f"%{token}%"),
            Entry.summary.ilike(f"%{token}%"),
        ))
    for token, ids in any_keyword_tokens or []:
        filters.append(or_(
            Voucher.voucher_no.ilike(f"%{token}%"),
            Voucher.remark.ilike(f"%{token}%"),
            Entry.summary.ilike(f"%{token}%"),
            Entry.subject_id.in_(ids),
        ))
    match = or_(*filters) if filters else true()
    return and_(Entry.direction == direction, match) if direction else match


def _group_entries_sql(db, book_id, selected, group_by, entry_filter):
    """简单维度（摘要/科目/期间/方向）的分组汇总，整段在数据库里算完。

    ``entry_filter`` 决定范围：``true()`` 是命中凭证的**全部**分录（默认
    ``group_scope="voucher"``），命中分录那条判据则是 ``match_only``。
    """
    period_key = cast(Period.year, String) + "-" + func.lpad(
        cast(Period.month, String), 2, "0")
    key = {
        "summary": func.btrim(func.coalesce(Entry.summary, ""), " \t\r\n\v\f"),
        "subject": Subject.code,
        "period": period_key,
        "direction": Entry.direction,
    }[group_by]
    debit = func.coalesce(func.sum(case((Entry.direction == "DEBIT", Entry.amount), else_=0)), 0)
    credit = func.coalesce(func.sum(case((Entry.direction == "CREDIT", Entry.amount), else_=0)), 0)
    selected = selected.with_only_columns(Voucher.id).subquery()
    base = (
        select(Entry.id)
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Period, Period.id == Voucher.period_id)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(
            Entry.book_id == book_id,
            Voucher.id.in_(select(selected.c.id)),
            entry_filter,
        )
    )
    aggregate = [func.count(func.distinct(Voucher.id)), func.count(Entry.id), debit, credit]
    grouped = db.execute(base.with_only_columns(key, *aggregate).group_by(key)).all()
    names = {}
    if group_by == "subject" and grouped:
        name_rows = db.execute(
            base.with_only_columns(Subject.code, Subject.name)
            .distinct(Subject.code)
            .order_by(Subject.code, Subject.year.desc(), Subject.id.desc())
        ).all()
        names = dict(name_rows)

    def row_dict(vouchers, entries, dr, cr):
        return {"vouchers": int(vouchers), "entries": int(entries),
                "debit": money_str(dr), "credit": money_str(cr), "net": money_str(dr - cr)}

    groups = []
    for group_key, vouchers, entries, dr, cr in grouped:
        key = str(group_key or "")
        label = key
        if group_by == "subject":
            label = f"{key} {names.get(group_key, '')}".strip()
        elif group_by == "summary":
            label = key or "（空摘要）"
        elif group_by == "direction":
            label = "借方" if group_key == "DEBIT" else "贷方"
        groups.append({"key": key, "label": label,
                       **row_dict(vouchers, entries, dr, cr)})
    totals = db.execute(base.with_only_columns(*aggregate)).one()
    return groups, row_dict(*totals)


def _counterparty_totals(entries, returned_directions, subjects, paths):
    buckets = {}
    for entry in entries:
        if not any(entry.direction != direction for direction in returned_directions):
            continue
        key = (entry.subject_id, entry.direction)
        bucket = buckets.setdefault(key, {"amount": _ZERO, "entries": 0})
        bucket["amount"] += entry.amount
        bucket["entries"] += 1
    result = []
    for (subject_id, direction), bucket in sorted(buckets.items()):
        subject = subjects.get(subject_id)
        result.append({
            "subject_id": subject_id,
            "subject_code": subject.code if subject else "",
            "subject_path": paths.get(subject_id, subject.name if subject else ""),
            "direction": direction, "amount": money_str(bucket["amount"]),
            "entries": bucket["entries"],
            "is_cash": bool(subject and is_cash_code(subject.code)),
        })
    return result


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


def _matched_entry_count(db, book_id: int, selection, entry_filter) -> int:
    """命中过滤条件的分录条数（跨全部分页，SQL 一次数完）。

    凭证由 ``selection`` 选出（凭证级条件），分录再按 ``entry_filter``
    （科目/金额/摘要任一命中，方向是硬条件）过滤 —— 与 ``_entry_matches``
    同一套判据，所以不会出现「凭证命中了但一条分录都没给」。
    """
    selected = selection.with_only_columns(Voucher.id).subquery()
    stmt = (
        select(func.count(Entry.id))
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .where(
            Entry.book_id == book_id,
            Voucher.id.in_(select(selected.c.id)),
            entry_filter,
        )
    )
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
    period_label: str,
    time_budget_seconds: float = 2.0,
) -> list[str]:
    """0 命中冷路径的智能指路探测（正常有结果时完全不执行，并受时间预算保护）。"""
    import time

    db = tc.db
    hints: list[str] = []
    deadline = time.perf_counter() + max(0.0, float(time_budget_seconds))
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
    if (time.perf_counter() < deadline and not multi_year
            and (probe_tokens or min_amt is not None or max_amt is not None)):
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
                f"本账套在 {period_label} 没有命中，但在 {years_txt} 年有匹配凭证；"
                + cross_tip)

    # 3) 金额查空（未开绝对值）→ 看红字负数或整张凭证合计是否命中
    if (time.perf_counter() < deadline
            and (min_amt is not None or max_amt is not None) and not match_abs_amount):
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
    if time.perf_counter() < deadline and (probe_tokens or min_amt is not None or max_amt is not None):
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

    # 5) 查其他有权限的活跃账套是否有命中 → 引导 global_search（最重，超预算直接跳过）
    if time.perf_counter() < deadline and (probe_tokens or min_amt is not None or max_amt is not None):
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
                    "一起作为科目过滤；与 keyword（只搜凭证文字）不是一回事。"
                    "**这是子串匹配，不是编码前缀匹配** —— 传 5001 会把 112204050010 "
                    "这种编码里恰好含 5001 的科目一起捞进来；"
                    "要按编码前缀精确圈定，用 find_subjects(code_prefix=...) 取 subject_ids 再传进来")] = None,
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
        description=f"group_by 时最多返回多少组；默认 50，最多 "
                    f"{settings.mcp_max_page_size}（服务端 mcp_max_page_size）。"
                    "group_totals 仍是**全部**分组的合计，不受这个上限影响")] = 50,
    group_page: Annotated[int, Field(
        description="group_by 的分页页号；默认 1")] = 1,
    group_sort: Annotated[str, Field(
        description="分组排序：amount_desc 按 |净额| 降序（默认）/ amount_asc 按 |净额| 升序 / key 按分组键",
        json_schema_extra={"enum": ["amount_desc", "amount_asc", "key"]})] = "amount_desc",
    group_scope: Annotated[str, Field(
        description="聚合范围：voucher 命中凭证全部分录（默认）/ match_only 仅命中分录；与 entries_filter 独立",
        json_schema_extra={"enum": ["voucher", "match_only"]})] = "voucher",
    exclude_carry_forward: Annotated[bool, Field(
        description="是否剔除损益结转凭证；统计收入/费用时通常应为 true")] = False,
    include_entries: Annotated[bool, Field(
        description="是否返回每张凭证的完整分录；默认 false，只返回凭证头和合计")] = False,
    entries_filter: Annotated[str, Field(
        description="include_entries=true 时给哪些分录：all 整张凭证的全部分录（默认）/ "
                    "match_only 只给命中科目、金额、摘要过滤的那几条（同一张凭证的"
                    "合计仍按整张算）",
        json_schema_extra={"enum": ["all", "match_only"]})] = "all",
    include_counterparty: Annotated[bool, Field(
        description="include_entries=true 时额外提供同凭证对侧科目汇总 counterparty_totals；不是逐条配对或付款证明")] = False,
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
            # 「不传 year 时取账套当前在记的那一年」写在工具说明里，年度本身
            # 也在返回体的 ``year`` 字段里 —— 不再每次复述一句。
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
        # **默认口径下这里一个字都不说。**
        #
        # 原来每次调用都补一句「已记账与未记账都读了；只看已记账请传
        # include_unposted=false」。后半句是**参数文档**，不是本次结果的口径
        # 提醒 —— 调用方真要只看已记账时，工具描述与入参 schema 本来就在它
        # 眼前；而「这次含了未记账」这件事本身，``coverage_note`` 已经在
        # 真正有未记账凭证时说过一遍（带张数），没有时说了就是假话。
        # 所以这句话在默认路径上要么重复、要么无中生有，两种都是噪音。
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
    # **字段含义只在「两个数真的不一样」时才解释。**
    #
    # ``matched_entries`` 是命中分录条数、``total`` 是命中凭证张数 —— 两者
    # 相等时那句「不是一回事」说的是一件本次没发生的事，纯噪音；而一旦
    # 一张凭证里有多条分录命中（复合凭证、共户拆户），这句话就是防止
    # agent 把分录条数当凭证张数报出去的唯一提示。所以它跟着实际数字走。
    # `entries_filter=match_only` 只在真正返回分录时说一句（下面那处），
    # 这里不再重复 —— 同一个回包里同一件事说两遍，agent 会读成「很重要」。
    sort = check_enum(sort, ("date_desc", "date_asc", "no_asc", "no_desc"), "sort")
    group_key = None
    group_scope = check_enum(group_scope, ("voucher", "match_only"), "group_scope")
    if include_counterparty and not include_entries:
        raise McpBadRequest("include_counterparty=true 需要同时传 include_entries=true")
    if group_by is not None and str(group_by).strip():
        group_key = check_enum(
            group_by, ("summary", "subject", "period", "counterparty", "direction"),
            "group_by")
        if group_scope != "match_only" and (
                subject_ids or (subject_keyword and str(subject_keyword).strip())):
            notes.append(
                "subject_ids / subject_keyword 只用于选凭证；group_by 的聚合范围是命中凭证的"
                "**全部分录**（包括对方现金/银行分录），不会只聚合指定科目的分录。")
        if group_key is not None and (
                (keyword and str(keyword).strip())
                or (any_keyword and str(any_keyword).strip())):
            # **关键词会命中一张凭证的借贷两腿。** 按「房屋租金」聚合时，
            # 收入腿与收款腿都在合计里 —— 那个数是「涉及这些科目的总额」，
            # 不是收入。实测子代理差点把 1,681 万当成收入报出去。
            notes.append(
                "keyword 搜的是凭证文字（摘要/备注），**一张凭证的借贷两腿都会命中** —— "
                "group_by 的合计里既有收入腿、也有资金腿，"
                "那是「这些凭证涉及这些科目」的总额，不是收入。"
                "要看收入金额：传 direction=CREDIT 按贷方取，或按科目过滤。")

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
    # **按目标年度集合判，不按首末年兜住的区间判**：years=[2024, 2026] 时
    # 2025 落在首末之间，但根本没查 —— 放行会把「没查」当成「没有数据」。
    target_year_set = set(target_years)
    out_of_window = (
        (d_from is not None and d_from.year not in target_year_set)
        or (d_to is not None and d_to.year not in target_year_set)
    )
    if out_of_window:
        req_from = d_from.isoformat() if d_from else "不限"
        req_to = d_to.isoformat() if d_to else "不限"
        scope_label = (
            f"{target_years[0]}~{target_years[-1]} 年"
            if multi_year else f"{resolved_year} 年"
        )
        raise McpBadRequest(
            f"请求区间 {req_from} ~ {req_to} 超出了本次查询的年度窗口 "
            f"{'、'.join(str(y) for y in target_years)} 年"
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
    if multi_year:
        # **两条分支用同一把尺**：有缺口的期间条数比 ord 跨度小，
        # 只数期间条数会让「2020 + 2026」这种跨 84 个月的查询溜过 60 个月上限。
        max_months = max(1, int(settings.mcp_max_range_months))
        span = to_period.ord - from_period.ord + 1
        if span > max_months or len(effective_periods) > max_months:
            raise McpBadRequest(
                f"本次跨年查询覆盖 {span} 个月、{len(effective_periods)} 个期间，"
                f"超过单次上限 {max_months} 个月；"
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

    def _entry_matched_tokens(entry: Entry, voucher: Voucher) -> list[str]:
        """这条分录实际命中了哪几个关键词词元。

        **为什么要有它。** 凭证级筛选是空格多词 AND，但 ``match_only``
        给出的分录是「任一条件命中」—— 同一张合并凭证里别的租户的分录
        会被一起带进来。只说「命中了筛选条件」不够，调用方要能分辨
        「这条只命中了『装修』，不是命中『黄文力』」。
        """
        if not (kw_tokens or any_tokens_resolved):
            return []
        vno_cf = (voucher.voucher_no or "").casefold()
        rem_cf = (voucher.remark or "").casefold()
        summ_cf = (entry.summary or "").casefold()
        hits: list[str] = []
        for t in kw_tokens:
            tc = t.casefold()
            if tc in vno_cf or tc in rem_cf or tc in summ_cf:
                hits.append(t)
        for t, sids in any_tokens_resolved or []:
            tc = t.casefold()
            if (tc in vno_cf or tc in rem_cf or tc in summ_cf
                    or (sids and entry.subject_id in sids)):
                hits.append(t)
        return hits

    hit_set: Optional[list[Voucher]] = None
    entry_filter = _matching_entry_clause(
        ids or None, keyword, any_tokens_resolved or None,
        min_amt, max_amt, match_abs_amount, direction)
    selection = voucher_selection(
        book_id, from_period=from_period, to_period=to_period,
        years=(target_years if multi_year else None),
        date_from=d_from, date_to=d_to, status=status_filter,
        keyword=keyword, any_keyword_tokens=any_tokens_resolved or None,
        min_amount=min_amt, max_amount=max_amt,
        match_abs_amount=match_abs_amount, subject_ids=ids or None,
        voucher_total_min=total_min, voucher_total_max=total_max,
        exclude_carry_forward=exclude_carry_forward,
        voucher_ids=wanted_vids,
        entry_predicate=entry_filter if direction is not None else None,
    )
    from app.accounting.vouchers import _apply_sort
    from sqlalchemy.orm import selectinload
    total = int(db.scalar(select(func.count()).select_from(selection.subquery())) or 0)
    start = (page - 1) * page_size
    rows = list(db.scalars(
        _apply_sort(selection.join(Period, Voucher.period_id == Period.id), sort)
        .offset(start).limit(page_size)
        .options(selectinload(Voucher.entries))
    ).unique().all())
    sql_group = group_key in ("summary", "subject", "period", "direction")
    if group_key is not None and not sql_group:
        hit_set = _fetch_all_matching(db, selection, sort=sort, limit_hint="透视")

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
                period_label=(target_period.code if target_period is not None
                              else str(target_years[0])),
            )
        else:
            # **按 id 反查时最危险的 0：id 属于别的年度。**
            # 这个工具默认只查一个会计年度；从别处拿来的 voucher_id 若是上一年
            # 的，静默返回 0 会被读成「这张凭证不存在」。这里只在真的 0 命中时
            # 多查一次（走 voucher 主键），直接告诉调用方该传哪一年。
            found = db.execute(
                select(Voucher.id, Period.year)
                .join(Period, Period.id == Voucher.period_id)
                .where(Voucher.book_id == book_id,
                       Voucher.id.in_(wanted_vids))
            ).all()
            found_ids = {int(vid) for vid, _year in found}
            window_set = set(target_years)
            by_year: dict[int, set[int]] = {}
            for vid, year in found:
                by_year.setdefault(int(year), set()).add(int(vid))
            # **两件事可以同时成立**：一部分 id 在别的年度、另一部分在本年度
            # 但被筛掉了。只报一件会让另一半继续静默。
            outside = sorted(y for y in by_year if y not in window_set)
            in_window = sorted(y for y in by_year if y in window_set)
            if outside:
                span = "、".join(str(y) for y in outside)
                count = sum(len(by_year[y]) for y in outside)
                window = ("、".join(str(y) for y in target_years)
                          if multi_year else str(resolved_year))
                zero_hints.append(
                    f"传的 voucher_id 里有 {count} 张在 {span} 年，"
                    f"不在本次年度窗口（{window}）：请传 year={outside[-1]}"
                    " 或对应的 years=[...] 再查。")
            if in_window:
                zero_hints.append(
                    "这些 voucher_id 在本年度存在，但没通过本次筛选"
                    "（status / 科目 / 金额 / 结转剔除等）—— 去掉多余筛选项再查。")
            missing = [vid for vid in wanted_vids if vid not in found_ids]
            if missing:
                zero_hints.append(
                    f"另有 {len(missing)} 个 voucher_id 在这本账的任何年度都"
                    "查不到 —— 可能属于别的账套，或已被删除。")
        if zero_hints:
            notes.append("0 命中排查线索：" + "；".join(zero_hints))

    period_of = _period_map(db, [v.period_id for v in rows])
    subject_of = _subject_map(
        db, [e.subject_id for v in rows for e in v.entries])
    subject_path_of = (
        build_subject_paths(db, subject_of.values())
        if ((include_entries or include_counterparty) and subject_of) else {}
    )

    matched_entries = (
        _matched_entry_count(db, book_id, selection, entry_filter)
        if total else 0)

    # **``matched_entries`` 与 ``total`` 不等时才解释这两个数的区别。**
    # 相等说明本次每张凭证恰好只有一条分录命中 —— 那句「两者不是一回事」
    # 讲的是没发生的事，只会占 token；一旦不等（复合凭证、共户拆户），
    # 这句就是防止 agent 把分录条数当凭证张数报出去的唯一提示。
    if total and matched_entries != total:
        notes.append(
            f"matched_entries（{matched_entries}）是**命中过滤条件的分录条数**，"
            f"与命中凭证张数 total（{total}）不是一回事：一张凭证里可能有多条分录命中。")

    items = []
    match_only = include_entries and entries_filter == "match_only"
    if match_only:
        notes.append(
            "entries_filter=match_only：每张凭证只列出命中科目/金额/摘要过滤的"
            "分录；total_debit/total_credit 与 counterparty_cash 仍按**整张凭证**算。")
    if include_counterparty:
        notes.append(
            "counterparty_totals 是本次输出分录在**同一张凭证内**按反方向科目汇总的金额，"
            "不是与某条命中分录一一核销，也不是付款证明；完整性看 items[].entries_complete。")

    has_ambiguous_compound = False
    for voucher in rows:
        entries = list(voucher.entries)
        debit, credit = side_totals([
            {"amount": e.amount, "direction": e.direction} for e in entries])
        period = period_of.get(voucher.period_id)
        entry_items = []
        entry_matches = []
        if include_entries:
            for entry in entries:
                # **方向过滤只留方向匹配的分录**：调用方问的是「借方有哪些 /
                # 贷方有哪些」，把对面那一侧也摆上来只会让人自己再滤一遍。
                # 凭证合计仍按整张算（与 entries_filter=match_only 同一套）。
                if direction is not None and entry.direction != direction:
                    continue
                if match_only and not _entry_matches(entry, voucher):
                    continue
                entry_matches.append(entry)
                entry_tokens = _entry_matched_tokens(entry, voucher)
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
                    # 这条分录实际命中了哪几个关键词词元（match_only 的关键判据）。
                    "matched_tokens": entry_tokens,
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
            "entries_returned": len(entry_items),
            "entries_complete": bool(include_entries and len(entry_items) == len(entries)),
            "counterparty_totals": (
                _counterparty_totals(
                    entries, {entry.direction for entry in entry_matches},
                    subject_of, subject_path_of)
                if include_counterparty else None),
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
        if sql_group:
            groups, group_totals = _group_entries_sql(
                db, book_id, selection, group_key,
                entry_filter if group_scope == "match_only" else true())
        else:
            groups, group_totals = _group_vouchers(
                hit_set or [], group_key, db,
                entry_matches=_entry_matches if group_scope == "match_only" else None)
        # 分组行本身**没有** status 字段：不说清楚，agent 会把「1000 已记账
        # + 3260 草稿」的 4260 当成已入账的数。汇总范围是**全部命中凭证**
        # （不止当前页），所以别叫它去看 items[].status —— 页外的看不到。
        if status_filter is None:
            notes.append(
                "groups[] 行上没有 status：本口径的合计**含未记账凭证**的金额"
                "（范围是全部命中凭证，不止当前页）。")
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
    # 结转口径（默认含、传 true 剔除、影响 items 与 total）写在工具说明里；
    # 调用方传了什么自己知道，回包不再确认一遍。

    # **被分页省掉多少张，要说成人话。** 只写「第 1 页」时，调用方容易把
    # 这一页当成全部；而客户端自己加的「…N tokens truncated…」更像只丢了
    # 几个 token。这里明确指出「已省略 N 张」。
    if page * page_size < total:
        notes.append(
            f"本次返回第 {page} 页的 {len(items)} 张，**后面还有未返回凭证**"
            f"（total={total}，本页已省略 {total - len(items)} 张）；翻页用 page。")
        if group_key is not None:
            # **分组是对全部命中凭证算的**，不是本页这几张 —— 不说清楚，
            # 调用方会把「本页 50 张的分组」当成全量分组。
            notes.append(
                f"**分组是对全部 {total} 张命中凭证算的**（不是本页这 {len(items)} 张）—— "
                "group_total / group_totals 覆盖全部分组；"
                "items[] 里的凭证清单本身按页截断，要逐张看请翻页。")

    coverage = voucher_coverage(
        # **按真正查询的期间统计**：传了 period_code 时只查那一期，
        # 用整年统计会把「6 月空、同年别处有凭证」说成 FULL。
        db, book_id, effective_periods,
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
        group_scope=group_scope,
        requested_range=requested_range, actual_range=actual_range,
        matched_entries=matched_entries, coverage=coverage)


# --------------------------------------------------------------------- 科目余额表


def _period_entry_counts(db, book_id: int, window_periods, include_unposted: bool,
                          subjects_by_year: dict) -> dict[tuple[str, str], int]:
    """窗口内每个 (期间, 科目) 的**真实分录条数**。

    **为什么不用净发生额判「零发生」。** 红字冲销可能让某期的借贷净额为零，
    但那期**是有分录的** —— 用 ``debit == 0 and credit == 0`` 判，会把它
    错标成「这期没有业务」。所以判据取真实条数。

    键是 **(期间编码, 科目编码)**：科目 id 是**年度专属**的（同一编码跨年是
    两个 id），用编码才跨年稳定。
    """
    if not window_periods:
        return {}
    id_to_code: dict[int, str] = {}
    for subs in subjects_by_year.values():
        for s in subs:
            id_to_code[int(s.id)] = s.code
    conds = [Voucher.period_id.in_([int(p.id) for p in window_periods])]
    if not include_unposted:
        conds.append(Voucher.status == "POSTED")
    stmt = (
        select(Voucher.period_id, Entry.subject_id, func.count(Entry.id))
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .where(*conds)
        .group_by(Voucher.period_id, Entry.subject_id)
    )
    period_by_id = {int(p.id): p.code for p in window_periods}
    out: dict[tuple[str, str], int] = {}
    for pid, sid, n in db.execute(stmt).all():
        code = id_to_code.get(int(sid))
        if code is None:
            continue
        out[(period_by_id.get(int(pid), ""), code)] = int(n)
    return out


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
        description=f"只返回这些科目；最多 {settings.mcp_max_subjects} 个。"
                    "**必须都是本次查询年度的科目 id** —— 科目表每个会计年度各有一份，"
                    "同一编码跨年是两个 id，混传会被拒（要跨年查就按年分别查）")] = None,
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
                    "过滤只影响 rows/period_rows；total 是行数，check 里的合计"
                    "恒按全部末级科目算（不受过滤影响），本次过滤后的末级行合计"
                    "看顶层 filtered")] = False,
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
    compress: Annotated[Literal["none", "columns", "full"], Field(
        description="返回体压缩档位（默认 **full**）。"
                    "默认紧凑文本传输层下，三档均会统一展开为 `[rows]` / `[period_rows]` Markdown 管道表，"
                    "无需手工还原列式；该参数在紧凑文本下仅影响是否附带顶层行数核对（`*_counts`）与"
                    "附属表（`*_subjects` / `*_zero_runs`）。"
                    "仅在 JSON 模式（`MCP_RESPONSE_FORMAT=json`）或下载 artifact JSON 时，"
                    "压缩后 `rows` / `period_rows` 为空、数据以列式放在 `rows_compressed` / "
                    "`period_rows_compressed`（标量整列广播、数组取第 i 项，行数见 `counts.row_count`；"
                    "`none`=行数组原样，`columns`=纯列式，`full`=列式+subject_meta+zero_period_runs）。"
                    "本表有行数上限（≤mcp_max_page_size 行 / ≤24 期），始终内联返回")] = "full",
    page: Page = 1,
    # **本工具不传 page_size 时是一次返回整张表**（仍受 mcp_max_page_size
    # 行上限保护）—— 与其它分页工具的「不传按 50」不同。用共用的 PageSize
    # 注解会在这里说一句假话，所以单独写。
    page_size: Annotated[Optional[int], Field(
        description=f"每页行数；**不传时一次返回整张表**（仍受 "
                    f"{settings.mcp_max_page_size} 行上限保护），传了才按页返回。"
                    "实际页长看 paging.page_size_effective")] = None,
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
            raise no_periods_error()
        notes.append(f"未指定期间，取账套当前在记的那一期 {period.code}。")

    from_period = None
    if from_period_code:
        from_period = find_period_by_code(db, book_id, from_period_code)
        check_range(from_period, period)

    # **枚举参数要校验，不能让它落到「值错了就当 all」。**
    # 以前非法值被悄悄当成 all，调用方拿到一份多行的表还以为是自己要的。
    subject_scope = check_enum(subject_scope, ("all", "top", "leaf"), "subject_scope")
    fmt = check_enum(format, ("json", "tsv"), "format")

    # **默认口径下不重复「含未记账」。** ``coverage_note`` 在这个区间真有未记账
    # 凭证时已经说过一遍（并带张数），没有时说了就是假话；而「怎么改成只看
    # 已记账」是参数文档，入参 schema 里写着。
    #
    # **非默认口径（调用方自己要求只看已记账）必须说** —— 这时候 agent 手里
    # 的数是缺一边的，一句不提就会把「还没记账」读成「没有这笔业务」。
    if not include_unposted:
        notes.append(
            "本次**只读已记账凭证**（include_unposted=false）：未记账凭证未纳入，"
            "coverage 里会写明这个区间里还有多少张没算进来。")
    # 「父科目行不计入合计、行之和 ≠ 合计」是静态口径，写在工具说明与
    # subject_scope 的入参说明里；默认档位（all）也要说的事不放进每次回包。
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
            "已剔除结转：这些行不含结转，期末是**结转前**余额；"
            "check 合计仍是账簿口径（含结转），与行之和不再相等。")

    # **全 0 的科目行默认不返回。** 一个科目下 219 个末级、真正有数的一百来行
    # 里只有几十行非 0 —— 全给出来就是 9 页 0.00，把要看的那几行淹掉。
    # 过滤只作用在行上；total 与 check 合计按过滤后的全部科目算（合计不变）。
    zero_keys = ("opening", "period_debit", "period_credit",
                 "ytd_debit", "ytd_credit", "closing")
    matched_before_zero = len(rows)
    hidden_zero_rows: list[dict] = []
    if not include_zero:
        kept_rows: list[dict] = []
        for row in rows:
            if _has_amount(row, zero_keys):
                kept_rows.append(row)
            else:
                hidden_zero_rows.append(row)
        rows = kept_rows
    hidden_zero = matched_before_zero - len(rows)

    total = len(rows)
    # **过滤后的全部行（未分页）**：filtered_totals 要按这一份算，
    # 而不是当前页 —— 否则「本次查到的这些科目合计」会随翻页变数。
    filtered_rows = list(rows)
    current_page = clamp_page(page)
    # 不传页长时尽量一次返回完整余额表（仍受全局 200 行上限保护）；
    # 传了页长才显式分页。这样小表不改变原有形状，大表也不会无限膨胀。
    max_rows = max(1, int(settings.mcp_max_page_size))
    size = ((min(total, max_rows) if total else max_rows)
            if page_size is None else clamp_page_size(page_size))
    start = (current_page - 1) * size
    rows = rows[start:start + size]
    if hidden_zero:
        # 被省略的行要**点名**：只说「省略了 2 行」时，调用方分不清
        # 「这两个科目余额是 0」和「这两个科目根本没查到」。
        shown = "、".join(
            f"{r.get('code')} {r.get('name')}" for r in hidden_zero_rows[:10])
        more = f" 等 {hidden_zero} 行" if hidden_zero > 10 else ""
        notes.append(
            f"省略了 {hidden_zero} 行全为 0 的科目（合计仍覆盖全部末级科目）：{shown}{more}；"
            "要看它们请传 include_zero=true。")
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
            # subject_code / subject_name 是 code / name 的别名：
            # 其它工具（分录、科目表）的主键字段名是 subject_code / subject_name，
            # 按那边命名取余额行会拿到 undefined。
            "subject_code": row["code"],
            "subject_name": row["name"],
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
    # **合计的口径必须写在合计自己身上。** 只在 notes 里说一句，调用方
    # 照样会把「全账簿末级科目合计」读成「本次查到的这些科目的合计」。
    out_check["scope"] = ("全部末级科目（不受本次任何过滤影响：category / "
                          "code_prefixes / subject_ids / keyword / include_zero）")
    # **「本次查到的这些科目合计」单独一块**：check 是全账簿口径（试算平衡
    # 恒按全部末级科目算，不随返回档位变），两件事不能混在一块里。
    filtered_block = _filtered_totals(filtered_rows, numeric_out)

    # 浮点误差与四舍五入写在 numeric 的入参说明里，回包不再复述。

    # **紧凑表**：只要 code+name+closing 时，一行 350 字符的 JSON 是浪费。
    # tsv 模式下 rows 为空（数据在 table 里），total 仍是全部行数。
    table = None
    if fmt == "tsv":
        columns = list(fields or ["code", "name", "closing"])
        allowed = {"subject_id", "code", "name", "subject_code", "subject_name",
                   "path", "category", "category_name",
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

        # 按年度缓存「满足本次过滤条件的科目子集」，避免逐期把整张 1,500+ 科目表传进
        # balance_sheet_of_accounts 反复拼行再丢弃（eng 已预热至止期，check 不会被使用）。
        filtered_subs_by_year: dict[int, list[Subject]] = {}

        def _keep_subject(s: Subject, path_map: dict[int, str]) -> bool:
            if subject_scope == "top" and s.level != 1:
                return False
            if subject_scope == "leaf" and not s.is_leaf:
                return False
            if requested_codes and s.code not in requested_codes:
                return False
            if clean_prefixes and not any((s.code or "").startswith(pref) for pref in clean_prefixes):
                return False
            if want_category and s.category != want_category:
                return False
            if kw_clauses:
                hay = f"{s.code or ''} {path_map.get(int(s.id), s.name or '')}"
                if not all(clause_matches_text(hay, c) for c in kw_clauses):
                    return False
            return True

        for p in window_periods:
            year_subs = subjects_by_year.get(p.year)
            if year_subs is None:
                year_subs = subjects_of(db, book_id, p.year)
                subjects_by_year[p.year] = year_subs
            year_path_map = path_map_by_year.get(p.year)
            if year_path_map is None:
                year_path_map = build_subject_paths_from_loaded(year_subs)
                path_map_by_year[p.year] = year_path_map
            target_subs = filtered_subs_by_year.get(p.year)
            if target_subs is None:
                target_subs = [s for s in year_subs if _keep_subject(s, year_path_map)]
                filtered_subs_by_year[p.year] = target_subs
            if not target_subs:
                continue
            prows, _ = balance_sheet_of_accounts(
                db, book_id, target_subs, p, include_unposted, eng=eng)
            for row in prows:
                debit, credit = cf_amounts.get(
                    (row["code"], p.ord), (_ZERO, _ZERO))
                ytd_debit, ytd_credit = _cf_ytd_upto(row["code"], p)
                is_profit = row.get("category") == "PROFIT"
                # 与主行同一判据：本期窗口或本年累计里有结转都算 ——
                # 逐期行的 closing 是累计值，会被更早月份的结转污染。
                contains_cf = bool(
                    is_profit and (debit or credit or ytd_debit or ytd_credit))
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
                    "side": display_side(
                        None, _signed_balance(
                            row["closing"], row.get("direction")))[0],
                    "closing": _money_view(_signed_balance(
                        row["closing"], row.get("direction")), numeric_out),
                    "contains_carry_forward": contains_cf,
                })
        period_total = len(period_rows)
        # **每期每科目的真实分录条数**：零发生期要能分辨「没有分录」和
        # 「有发生额但净额为零」—— 红字冲销可能净额为零但有分录，
        # 所以判据是**真实条数**，不是净发生额。
        entry_counts = _period_entry_counts(
            db, book_id, window_periods, include_unposted, subjects_by_year)
        for row in period_rows:
            n = entry_counts.get((row["period_code"], row["code"]), 0)
            row["entries"] = n
            row["zero_activity"] = (n == 0)
        notes.append(
            f"group_by_period=true：period_rows 给出 {window_periods[0].code} ~ "
            f"{window_periods[-1].code} 里**每一期**的期初/借方/贷方/期末"
            "（余额带符号：借正贷负），每一期都与单独查那一期一致。"
            "**period_rows 里出现的每一期都是该期有数的**（include_zero=false 时，"
            "期初/借方/贷方/期末全为 0 的期不出现）；"
            "**挂着余额的科目（押金、应收应付等）零发生期照样出现** —— "
            "余额与上期相同，因为该期没有业务；用行上的 `entries`"
            "（该期该科目的分录条数，0 = 这期没分录）与 `zero_activity` 分辨；"
            "那不是「数据缺失」，也**不等于**「这期没记账」"
            "（期数够不够看 list_periods）。")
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
            f"coverage 覆盖 {window[0].code} ~ {window[-1].code}"
            "（期末余额依赖首期以来的全部发生额，不只是本期）。")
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
        # **同一个回包里一条口径只说一次。** 张数与「记上账后这个数会变」由
        # ``coverage_note`` 给（它是期间级的那份，最准确）；这里只留它没有的
        # 那一定性：这是「预计余额」，不是「已入账余额」。
        notes.append(
            "本次余额是**记账后的预计余额**，不是「已入账余额」。")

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
                    "subject_code": r["code"],
                    "subject_name": r["name"],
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
            m_out_check["scope"] = ("全部末级科目（不受本次任何过滤影响："
                                  "category / code_prefixes / subject_ids / keyword / "
                                  "include_zero）")
            if m_total > len(m_out_rows):
                m_notes.append(
                    f"books[] 里这本账的余额行只内联前 {len(m_out_rows)} 行"
                    f"（共 {m_total} 行；books[] 没有分页字段）。"
                    "要逐页取请按 book_id 单独查。")
            m_filtered = _filtered_totals(m_adj, numeric_out)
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
                "filtered": m_filtered,
                "coverage": m_cov, "notes": m_notes, "error": None,
                "caliber_label": posting_caliber_label(include_unposted, m_cov),
            })

    # **口径标签**：草稿／已记账 —— 与报表共用同一份文案（caliber.posting_caliber_label）。
    cal_label = posting_caliber_label(include_unposted, coverage)
    # **含结转时，损益科目的期末余额是被冲平的。** 实测子代理差点把
    # 「收入科目 closing=0.00」读成「没有收入」—— 那是结转凭证把它冲掉了。
    cf_rows = [r for r in out_rows if r.get("contains_carry_forward")]
    if cf_rows and not exclude_carry_forward:
        notes.append(
            f"本次是**含结转**的账簿口径：有 {len(cf_rows)} 个损益科目的期末余额已被"
            "「期间损益结转」冲平（收入科目的 closing 常是 0.00）—— 那不是「没有收入」。"
            "看当月数用 period_debit / period_credit，看本年累计用 ytd_debit / ytd_credit；"
            "要剔除结转请传 exclude_carry_forward=true。")

    # ----------------------------------------------------------------- 压缩
    #
    # **返回体压缩**（compress 参数）：把「同形数组」压成列式 ——
    # 为什么不做 zip 式压缩，实测数据见 app/mcp/compress.py 的模块说明。
    #
    # **压缩后 rows / period_rows 为空**，数据在 *_compressed 里 ——
    # 与 format=tsv 的范式一致（数据在 table、rows 为空）。
    rows_compressed = None
    period_rows_compressed = None
    if compress != "none":
        if fmt == "tsv":
            notes.append(
                "format=tsv 时压缩不生效（表已经是列式文本）—— compress 已忽略。")
        else:
            # **行数要带出来**：单行时所有列都折叠成标量，
            # 光看 columns 不知道「原来有几行」。
            rows_compressed = {"rows": columnar(out_rows),
                              "counts": {"total_rows": len(out_rows),
                                         "row_count": len(out_rows),
                                         "check": True}}
            if period_rows:
                # **按档位分层**：columns = 只列式（没有还原步骤）；
                # full = 再加科目表与零发生段。
                period_rows_compressed = compress_rows(
                    period_rows,
                    mode=compress,
                    subject_key="subject_id",
                    period_key="period_code",
                    amount_keys=("debit", "credit"))
            notes.append(
                f"compress={compress}：数据在 rows_compressed / "
                "period_rows_compressed，rows / period_rows 为空。"
                "**形状是列式** —— 每一列要么是标量（该列所有行相同）、"
                "要么是长度=行数的数组；**行数不变、字段不少**。还原时先看"
                "列是标量还是数组：标量整列广播到每一行，数组取第 i 个元素"
                "（rows_compressed.counts.row_count 是行数）。period_rows_compressed 另带 subject_meta"
                "（科目级恒定属性，**余额方向 side 会随期变、不在里面**）、"
                "zero_period_runs（连续零发生期）与 counts（行数守恒核对数："
                "row_count + zero_months == total_rows）。")
            out_rows = []
            period_rows = []

    # **TSV 的逐期表**：逐期行是余额表里最占体积的一块（12 期 × N 科目），
    # 只把余额行进 table、逐期行留在 JSON 里等于没省 —— 单独给一张表。
    period_table = None
    if fmt == "tsv" and period_rows:
        pcols = ["period_code", "code", "name", "opening", "debit", "credit",
                 "closing", "side", "entries"]
        plines = ["\t".join(pcols)]
        for row in period_rows:
            plines.append("\t".join(
                str(row.get(name) if row.get(name) is not None else "")
                .replace("\t", " ").replace("\n", " ") for name in pcols))
        period_table = "\n".join(plines)
        notes.append(
            f"format=tsv：逐期行在 period_table（列 {','.join(pcols)}）—— "
            "period_rows 为空。")
        period_rows = []

    return envelope(LedgerBalanceResult,
        caliber="ledger", notes=notes, book_id=book_id, year=period.year,
        carry_forward_excluded=exclude_carry_forward,
        caliber_label=cal_label,
        period=period.code,
        from_period=(from_period.code if from_period is not None else None),
        total=total, page=current_page, page_size=size,
        paging=paging_block(
            page=current_page,
            requested=(page_size if page_size is not None else size),
            effective=size, returned=returned_count, total=total),
        rows=out_rows, check=out_check, filtered=filtered_block,
        totals_scope="leaf", coverage=coverage,
        group_by_period=group_by_period, period_rows=period_rows,
        period_total=period_total, table=table, books=extra_results,
        rows_compressed=rows_compressed,
        period_rows_compressed=period_rows_compressed,
        period_table=period_table)


# --------------------------------------------------------------------- 月度明细


_DESC_MONTHLY = (
    "月度明细表：某一个月里按科目分组的逐笔凭证明细（科目、日期、凭证号、摘要、"
    "借/贷**发生额**），并给出**逐科目合计**。用 code_prefix（如 5602）或 "
    "subject_ids 圈定科目，父科目会自动展开到末级；一次调用就能拼出「其他业务"
    "收入明细」「管理费用明细」「折旧表」这类账表，不必再按科目逐个查明细账、"
    "也不用拿金额去猜凭证。"
    "**code_prefix 与 subject_ids 至少要给一个**（都不给是参数错误）：本工具"
    "不按整本账铺开。"
    "**这里给的是本期发生额，不是余额**（行里没有余额列）—— 要期末余额用 "
    "ledger_balance(period_code)。"
    "**默认剔除损益结转凭证**（结转会把损益科目的发生额冲平，统计收入/费用时"
    "算进去就重复了）；要含结转请传 exclude_carry_forward=false。"
    "**注意本工具默认 true，与 search_vouchers / ledger_balance 默认 false（含结转）"
    "相反** —— 同一笔收入在两边数不一样时，先看是不是这个默认值之差。"
    "金额默认是两位小数字符串，numeric=true 给 JSON 数字。"
    "返回体形状：rows[] 是明细行（顶层），逐科目合计在 subject_totals[]，"
    "分页看 paging.page_size_effective / returned；**subject_totals 覆盖全部"
    "命中分录，不受分页影响**（翻页只截 rows）。"
    "**subject_totals[] 的字段**：subject_code / subject_name（科目）、"
    "entries（分录条数）、debit / credit（借方 / 贷方合计 —— "
    "**红字冲销记在负数上**，收入类科目的 debit 恒为 0、credit 为负是冲减，"
    "不是「负收入」）、is_subtotal（true = 这一行是**父级科目的小计**，"
    "subject_id 为 0）、level（科目级次）。"
    "**「主营业务收入这个月多少」直接读小计行**，别自己把末级再加一遍 —— "
    "小计行与末级行一起加会把同一笔钱数两遍。"
)


def _finalize_subject_total(row: dict, numeric: bool) -> dict:
    """把一条科目合计（末级或小计）整理成出参形状。"""
    return {
        "subject_id": row["subject_id"],
        "subject_code": row["subject_code"],
        "subject_name": row["subject_name"],
        "entries": row["entries"],
        "debit": _money_view(row["_debit"], numeric),
        "credit": _money_view(row["_credit"], numeric),
        "is_subtotal": bool(row.get("is_subtotal", False)),
        "level": int(row.get("level") or 1),
    }


def _with_parent_subtotals(db, leaf_totals: list[dict], numeric: bool) -> list[dict]:
    """把末级科目的合计再按父级归拢出小计行。

    **为什么要有。** 「这个月主营业务收入多少」要的是**父级**那个数，而明细表
    只给末级 —— 调用方自己把小计加一遍，加错了没人兜底（实测子代理就是这么
    加的，还差点把红字冲销当成「负收入」）。

    小计行带 ``is_subtotal=true``、``subject_id`` 为 0 —— 别把它当末级科目用，
    也别把末级行与小计行再一起加（同一笔钱会数两遍）。
    """
    if not leaf_totals:
        return []
    # 祖先链：只查命中科目的上级，不扫整张科目表。
    ancestors: dict[int, dict] = {}
    frontier = {row["parent_id"] for row in leaf_totals if row.get("parent_id")}
    while frontier:
        rows = db.execute(
            select(Subject.id, Subject.code, Subject.name,
                   Subject.parent_id, Subject.level)
            .where(Subject.id.in_(frontier))
        ).all()
        nxt: set[int] = set()
        for sid, code, name, parent_id, level in rows:
            ancestors[int(sid)] = {
                "subject_id": int(sid), "subject_code": code, "subject_name": name,
                "parent_id": int(parent_id) if parent_id else None,
                "level": int(level or 1),
            }
            if parent_id and int(parent_id) not in ancestors:
                nxt.add(int(parent_id))
        frontier = nxt - set(ancestors.keys())

    subtotals: dict[int, dict] = {}
    for row in leaf_totals:
        pid = row.get("parent_id")
        seen: set[int] = set()
        while pid and pid not in seen:
            seen.add(pid)
            anc = ancestors.get(pid)
            if anc is None:
                break
            bucket = subtotals.setdefault(anc["subject_id"], {
                "subject_id": 0,
                "subject_code": anc["subject_code"],
                "subject_name": anc["subject_name"],
                "level": anc["level"],
                "entries": 0,
                "_debit": _ZERO,
                "_credit": _ZERO,
                "is_subtotal": True,
            })
            bucket["entries"] += row["entries"]
            bucket["_debit"] += row["_debit"]
            bucket["_credit"] += row["_credit"]
            pid = anc["parent_id"]

    out = [_finalize_subject_total(row, numeric) for row in leaf_totals]
    out += [_finalize_subject_total(bucket, numeric) for bucket in subtotals.values()]
    # 父级编码是子级编码的前缀 ⇒ 按编码排就是「父在前、子在后」的树序。
    out.sort(key=lambda r: (r["subject_code"], not r["is_subtotal"]))
    return out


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
            raise no_periods_error()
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
               Subject.parent_id, Subject.level,
               func.count(Entry.id),
               func.sum(Entry.amount).filter(Entry.direction == "DEBIT"),
               func.sum(Entry.amount).filter(Entry.direction == "CREDIT"))
        .join(Voucher, Voucher.id == Entry.voucher_id)
        .join(Subject, Subject.id == Entry.subject_id)
        .where(*conditions)
        .group_by(Subject.id, Subject.code, Subject.name,
                  Subject.parent_id, Subject.level)
    )
    leaf_totals = [{
        "subject_id": int(subject_id),
        "subject_code": code,
        "subject_name": name,
        "parent_id": int(parent_id) if parent_id else None,
        "level": int(level or 1),
        "entries": int(entries),
        "_debit": debit or _ZERO,
        "_credit": credit or _ZERO,
    } for subject_id, code, name, parent_id, level, entries, debit, credit in db.execute(
        totals_stmt.order_by(Subject.code)).all()]
    # **分录条数只数末级** —— 小计行是末级的再归拢，加进去会翻倍。
    total = sum(row["entries"] for row in leaf_totals)
    subject_totals = _with_parent_subtotals(db, leaf_totals, numeric)

    notes.append(
        f"本次覆盖 {len(leaf_ids)} 个末级科目"
        + (f"（编码前缀 {str(code_prefix).strip()}）" if not ids else
           "（subject_ids）")
        + "。")
    # 默认（true）已在工具说明里写清，不再每次复述；只有调用方**显式**
    # 要求含结转时才提醒一句 —— 那是与默认不同、且会让损益科目重复计数的一步。
    if not exclude_carry_forward:
        notes.append(
            "本次含损益结转凭证 —— 损益类科目的发生额会被结转冲平，"
            "统计收入/费用时可能重复计入。")
    # 含未记账是默认口径，工具说明与 coverage 已经说过；只有调用方
    # **显式**要求只看已记账时才需要提醒「你这次少了一半」。
    if not include_unposted:
        notes.append("本次只读已记账凭证。")
    if current_page * size < total:
        notes.append(
            f"本次返回第 {current_page} 页的 {len(out_rows)} 条，**后面还有未返回分录**"
            f"（total={total}，本页已省略 {total - len(out_rows)} 条）；翻页用 page。")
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
        page_size=size, rows=out_rows, coverage=coverage,
        carry_forward_excluded=bool(exclude_carry_forward))


def _shared_issue_kind(issue: dict) -> str:
    return str(issue.get("kind") or "SHARED_CARD_ISSUE").upper()


def _shared_issue_message(issue: dict, kind: str,
                          row: Optional[dict]) -> str:
    """把共享卡的链异常拼成一句可定位的中文。

    服务层补齐 ``message``/``tx_date`` 等字段之前，至少不能把 Python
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
        # 服务层目前只给 transaction id；能在本页 rows 里找到就带上日期/方向/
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

    ``kind`` 的判据**复用 fundline 的权威集合**（共享卡服务回传小写，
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
                             include_sources: bool = False,
                             format: str = "json", fields=None):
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
                   include_sources=include_sources,
                   format=format, fields=fields)
    note = (f"这个科目属于共享卡「{card.get('name') or card_id}」，下面这条就是"
            "**整张卡**的银行侧（共用这张卡的各账套看到的是同一份对账单），"
            "不是单账套单科目的口径；账面侧另调 get_shared_card_ledger_line，"
            "两侧逐笔比。")
    if ignored_params:
        scope = (f"本次返回的是这张卡 **{month}** 这个月的流水"
                 if month else "本次返回的是整张卡已导入的月份")
        note += (f"共享卡按月份查询：你传的 {'、'.join(ignored_params)} 没有用上"
                 f"（已列在 ignored_params 里），{scope}。")
    result.notes.insert(0, note)
    result.ignored_params = list(ignored_params)
    return result


_DESC_FUND_SOURCES = (
    "列出**指定账套**（book_id 必填）可用的完整银行账户清单：这本账启用中的 1002 末级科目"
    "按单成员卡列出，has_statement=false 表示未导入对账单，不表示没有账户或没有收支。"
    "共享卡条目的 has_statement 是同一个意思（卡上有没有导入过对账单）。"
    "共享卡只列出「这本账是它的**启用**成员」的卡；卡条目的 members 列出**本账号有"
    "账套权限的**启用成员（看不到的成员账套不列，member_book_count 也按它计）；"
    "停用成员既不参与命中也不展示。"
    "登记在共享卡上的科目只在卡条目的 members 里出现，不再单独列成普通账户。"
    "book_id 没有访问权限时直接报错，不会返回空列表（空列表会被读成「这本账没有资金卡」）。"
    "id 形如 account:账套 id:科目 id（普通账户）或 shared_card:卡 id；"
    "普通账户同一科目跨年度只列一次。将返回的 id 传给 get_fund_line。"
    "**返回体形状（键名以这里为准）**：资金卡清单在 `sources[]`（**不是 items[]**），"
    "每项主键 `id` 直接传给 get_fund_line；总数在 `count`。"
    "`statement_coverage` 给「多少账户导入过对账单」—— **银行侧能查到的范围就这么多**，"
    "其余账户（微信/支付宝/现金等）没有对账单，**不能据此说它们没有收支**。"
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
    "对账单没提供账号时 bank_account_no 为空串 —— 不能据此推断账号。"
    "共享卡**连一条可读流水都没有**时（还没上传对账单，或文件没解析出流水行）"
    "回的是空线而不是报错：total=0、chain_status=UNVERIFIABLE、notes 里说明"
    "「银行侧是空的，不是没有收支」—— 与普通账户路径同一个形状。"
    "**month 对普通账户也可用**（等价于那一个月的 from_date/to_date；与日期区间互斥）。"
    "**summary.statements 给出本次窗口覆盖了哪几份对账单**（各自起止日期与贡献笔数）—— "
    "**银行侧数据止于哪天看这里**；某个月份没有对账单，那一段就是没有银行侧数据，"
    "不是「那个月没有收支」。"
    "本工具不修改任何数据。**返回体形状（键名以这里为准）**：流水行在 `rows[]`，每行主键 `id` 是流水 id；日期字段是 `tx_date` 与 `tx_time`（**不是 `date`**），收支方向是 `direction`（IN/OUT），处理状态是 `status`（OPEN/POSTED/IGNORED/REVIEW），对侧户名是 `counterparty_name`，已关联的凭证是 `matched_voucher_id`（**共享卡不输出这组字段**），**那张凭证记没记账**是 `matched_voucher_status`"
    "（行上的 status=POSTED 只说明「已关联」，不等于已记账 —— 两个字段同名异义）。"
    "**format=\"tsv\" 给一张制表符分隔的紧凑表**（数据在 table，rows 为空），"
    "配 fields 裁剪列 —— 明细多时用它，别去点 15 分钟就失效的 artifact 临时链接。"
)


FundRowStatus = Literal["OPEN", "POSTED", "IGNORED", "REVIEW"]

#: ``get_fund_line`` 的 TSV 默认列：流水最常被问的是「日期、方向、金额、
#: 余额、摘要、对方、状态」，其余列按需取。
_FUND_LINE_TSV_DEFAULT = ("tx_date", "direction", "amount", "balance",
                          "summary", "counterparty_name", "status")

#: TSV 可选列（与 ``FundLineRow`` 的字段同名；共享卡路径没有的列给空串）。
_FUND_LINE_TSV_COLUMNS = frozenset({
    "id", "tx_date", "date", "tx_time", "direction", "amount", "balance", "summary",
    "purpose", "counterparty_name", "counterparty_account", "status",
    "before_balance", "matched_voucher_id", "matched_voucher_status",
    "source_count",
})


def _fund_line_columns(fields: Optional[list[str]]) -> list[str]:
    """TSV 的列：调用方指定的，或默认列。"""
    columns = list(fields or _FUND_LINE_TSV_DEFAULT)
    unknown = [name for name in columns if name not in _FUND_LINE_TSV_COLUMNS]
    if unknown:
        raise McpBadRequest(
            f"fields 里有不认识的列：{'、'.join(unknown)}；"
            f"可用：{'、'.join(sorted(_FUND_LINE_TSV_COLUMNS))}")
    return columns


def _fund_line_tsv(rows: list[dict], fields: Optional[list[str]]) -> str:
    """把流水行拼成制表符分隔的紧凑表。

    **为什么要有它。** 明细一多，返回体就被截成前 N 行预览、完整数据推给
    一条 15 分钟就失效的临时链接 —— 那条链接给人点可以，给下游程序消费不行。
    紧凑表让「全量明细」能被程序直接读走。
    """
    columns = _fund_line_columns(fields)
    lines = ["\t".join(columns)]
    for row in rows:
        cells = []
        for name in columns:
            value = row.get(name)
            if isinstance(value, bool):
                value = "true" if value else "false"
            cells.append("" if value is None
                         else str(value).replace("\t", " ").replace("\n", " "))
        lines.append("\t".join(cells))
    return "\n".join(lines)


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
    format: Annotated[str, Field(
        description="输出形状：json（默认）/ tsv（紧凑表，数据在 table，rows 为空）",
        json_schema_extra={"enum": ["json", "tsv"]})] = "json",
    fields: Annotated[Optional[list[str]], Field(
        description="format=tsv 时的列；不传时默认 tx_date,direction,amount,balance,"
                    "summary,counterparty_name,status。可用列：id,tx_date,tx_time,"
                    "direction,amount,balance,summary,purpose,counterparty_name,"
                    "counterparty_account,status,before_balance,matched_voucher_id,"
                    "matched_voucher_status,source_count")] = None,
) -> FundLineResult:
    """读取单成员或跨账套资金卡的连续银行资金线。"""
    order = check_enum(order, ("asc", "desc"), "order")
    fmt = check_enum(format, ("json", "tsv"), "format")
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
        # 顺序与过滤条件直接下推到 sharedcard.service.fund_line，单次构建工作区不再重跑数遍。
        payload = fund_line_of(tc, int(card_id), month=month,
                               page=current_page, page_size=size, order=order,
                               keyword=kw or None, direction=want_dir,
                               min_amount=min_amt, max_amount=max_amt)
        size = int(payload.get("page_size") or size)
        raw_rows = list(payload.get("rows") or [])
        card = payload.get("card") or {}
        totals = payload.get("totals") or {}
        chain = payload.get("chain") or {}
        rows = [{
            "id": row.get("id"), "tx_date": row.get("tx_date"),
            "date": row.get("tx_date"),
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
            # 只留「这次读的是哪一侧」这一句：它是防止把银行侧当账面侧回答的
            # 关键信号；其余字段口径已在工具说明里，不再逐次复述。
            f"这是跨账套共享资金卡的银行侧；账面侧在 "
            f"get_shared_card_ledger_line(card_id={card_id})，两条线要自己逐笔比。",
        ]
        # **「没有流水」是事实，不是失败。** 与普通账户路径同一句话：没导入过
        # 对账单时银行侧没有任何数据 —— 不是「这张卡没有收支」。
        if payload.get("bank_available") is False:
            notes.insert(0, "这张卡**没有可读的对账单流水**（还没上传，或上传的"
                            "文件没有解析出流水行）：银行侧是空的，这不是「没有"
                            "收支」，也没有可核对的银行对象。")
        if issue_total > len(chain_issues):
            notes.append(
                f"只回传了前 {len(chain_issues)} 条链异常，"
                f"issue_count={issue_total} 是完整条数；"
                f"broken_count / unverifiable_count 只按已回传的异常统计。")
        table = None
        returned_rows = len(rows)
        if fmt == "tsv":
            table = _fund_line_tsv(rows, fields)
            notes.append(
                f"format=tsv：数据在 table（制表符分隔，首行是列名 "
                f"{','.join(_fund_line_columns(fields))}）；rows 为空，"
                "total 仍是流水总笔数。")
            rows = []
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
                                returned=returned_rows, total=total),
            rows=rows, table=table,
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
    # **互斥校验放在改道之前**：改道路径同样按月取数，矛盾参数不能在那里被静默接受。
    if month is not None and (from_date or to_date):
        raise McpBadRequest(
            "month 与 from_date / to_date 互斥：传 month 就是取那一个月，别再传日期区间")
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
            include_sources=include_sources,
            format=fmt, fields=fields)
    if month is not None:
        # month 对普通账户就是「那一个月的日期区间」的糖 —— 与共享卡同名同义。
        # 之前直接报错：同一个参数在两种卡上语义不同，调用方只能先撞一次错才知道。
        m = str(month).strip()
        if len(m) != 7 or m[4] != "-" or not m[:4].isdigit() or not m[5:].isdigit():
            raise McpBadRequest(f"month 要写成 YYYY-MM，收到的是 {month!r}")
        y, mo = int(m[:4]), int(m[5:])
        if not (1 <= mo <= 12) or y < 1900:
            raise McpBadRequest(f"month 要写成 YYYY-MM，收到的是 {month!r}")
        from_date = f"{y:04d}-{mo:02d}-01"
        to_date = f"{y:04d}-{mo:02d}-{monthrange(y, mo)[1]:02d}"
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
        # date 是 tx_date 的别名：调用方按「日期字段叫 date」的直觉取，
        # 在流水行上拿到的是同一个值（别处叫 tx_date / tx_time）。
        item["date"] = row.get("tx_date")
        if not include_sources:
            item["sources"] = []
        rows.append(item)
    # **关联凭证的记账状态**。流水行的 status=POSTED 只说明「已关联凭证」，
    # 那张凭证**记没记账**是另一件事 —— 而两处字段都叫 POSTED，agent 很容易读反。
    voucher_ids = {int(r["matched_voucher_id"]) for r in rows
                   if r.get("matched_voucher_id")}
    voucher_status: dict[int, str] = {}
    if voucher_ids:
        for vid, vstat in tc.db.execute(
                select(Voucher.id, Voucher.status).where(Voucher.id.in_(voucher_ids))
        ).all():
            voucher_status[int(vid)] = vstat
    for item in rows:
        if item.get("matched_voucher_id"):
            item["matched_voucher_status"] = voucher_status.get(int(item["matched_voucher_id"]))
    tc.count(total)
    notes = []
    broken = int(line["summary"].get("broken_count") or 0)
    unverifiable = int(line["summary"].get("unverifiable_count") or 0)
    if broken or unverifiable:
        notes.append(
            f"这条资金线有 {broken} 处余额断点、{unverifiable} 处无法校验的提示"
            "（issues 里是具体位置）。")
    # 账号为空的口径写在工具说明里（不能据此推断账号）。
    # 有交易时「共 N 笔、第几页」由 paging 块给，不再复述一句。
    if not total and not line["transactions"]:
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
    elif not total:
        if statuses is not None:
            notes.append("完整日期范围内有银行流水，但没有符合所选状态或筛选条件的交易。")
        else:
            notes.append("完整日期范围内有银行流水，但没有符合筛选条件的交易。")
    table = None
    returned_rows = len(rows)
    if fmt == "tsv":
        table = _fund_line_tsv(rows, fields)
        notes.append(
            f"format=tsv：数据在 table（制表符分隔，首行是列名 "
            f"{','.join(_fund_line_columns(fields))}）；rows 为空，"
            "total 仍是流水总笔数。")
        rows = []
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
                            effective=size, returned=returned_rows, total=total),
        rows=rows, table=table,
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
    "支持 format=\"tsv\" 与 fields 裁剪返回列（与 ledger_balance 一致；tsv 原始块保留两位小数与 `DEBIT`/`CREDIT` 全称，紧凑管道表则去小数尾零并使用 `D`/`C`），大幅压缩大明细响应体积。"
    "**compress 参数（默认 full）**：默认紧凑文本传输层下，三档均会统一展开为标准 Markdown 管道表"
    "（`[rows]` / `[periods]`），无需手工还原列式；该参数在紧凑文本下主要控制是否附带顶层行数守恒核对"
    "（`*_counts`）与连续零发生段（`*_zero_runs`）。仅在 JSON 传输模式（`MCP_RESPONSE_FORMAT=json`）或下载 artifact JSON 文件时，"
    "`rows` / `periods` 为空、数据以列式放在 `rows_compressed` / `periods_compressed`"
    "（标量整列广播、数组取第 i 项，行数看 `counts.row_count`；`none`=行数组原样，`columns`=纯列式，`full`=列式+连续零发生段）。"
    "行上的 `posted` 与 `voucher_status` 说的是**同一件事**（那张凭证记没记账）："
    "posted=false ⇔ voucher_status=UNPOSTED（未记账），它们不是两个维度，别当成两回事。"
    "传 include_counterparty=true 时，每行附带对侧科目与 counterparty_cash，一步确认是否实际收付款。"
    "book_balance / aggregate_balance 与 summary.closing 带符号（借正贷负）；"
    "summary 同时提供非负绝对值 `closing_abs` 与方向 `side`（与 find_subjects / ledger_balance 的 `closing`+`side` 口径一一对应）。行上的 reconciled 表示这一笔**是否在有效的"
    "人工核对组里** —— 普通账户没有人工核对组，所以恒为 false，不能读成「从未核对」，"
    "也与两侧余额是否相等、凭证是否记账无关。只读。**返回体形状（键名以这里为准）**：账面分录在 `rows[]`，每行主键 `id` 是分录 id；逐期汇总在 `periods[]`（每行带 `count` 该期分录条数与 `zero_activity` 该期有没有分录 —— 判据是**真实条数**，红字冲销可能净额为零但有分录）。**损益科目的 periods[] 含结转**：收入科目每期有一条收入分录和一条「期间损益结转」分录，所以 debit 与 credit 都是同一个数（如 1,667 / 1,667）—— 那是**结转前后各记一次**，不是两笔收入。要「当月收入」请用 monthly_detail（默认剔除结转）。"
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
        description="科目 id（**年度专属、不可跨年混用**：同一编码在不同年度是不同 id，跨年查账请改传 subject_code，否则会报 bad_request）；"
                    "与 subject_code 二选一，必须是末级科目")] = None,
    subject_code: Annotated[LooseText, Field(
        description="科目编码（**跨年查询首选**，与 subject_id 二选一；按目标期间年度自动解析，跨年免手工换年度 id）")] = None,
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
    compress: Annotated[Literal["none", "columns", "full"], Field(
        description="返回体压缩档位（默认 **full**）。"
                    "默认紧凑文本传输层下，三档均会统一展开为 `[rows]` / `[periods]` Markdown 管道表，"
                    "无需手工还原列式；该参数在紧凑文本下仅影响是否附带顶层行数核对（`*_counts`）与"
                    "连续零发生段（`*_zero_runs`）。"
                    "仅在 JSON 模式（`MCP_RESPONSE_FORMAT=json`）或下载 artifact JSON 时，"
                    "压缩后 `rows` / `periods` 为空、数据以列式放在 `rows_compressed` / `periods_compressed`"
                    "（`none`=行数组原样，`columns`=纯列式，`full`=列式+连续零发生段）")] = "full",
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
            raise no_periods_error()
        # 取了哪一期已经在返回体的 ``period`` 字段里，不另起一句。
    from_period = period
    if from_period_code:
        raw_from = str(from_period_code).strip()
        if raw_from.lower() == "earliest":
            if not book_periods:
                raise no_periods_error()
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
            # **这一期该科目有没有分录**（判据是真实条数，不是净发生额 ——
            # 红字冲销可能净额为零但有分录）。zero_activity=true 说明
            # 「这期没有业务」，**不等于**「这期没记账」。
            "zero_activity": counts.get(month, 0) == 0,
        })
        month_opening = closing
    closing_val = money_value(
        all_periods_out[-1]["closing"] if all_periods_out else opening
    )
    summary = {
        "opening": money_str(opening),
        "debit": money_str(sum((money_value(p["debit"]) for p in all_periods_out),
                               Decimal("0"))),
        "credit": money_str(sum((money_value(p["credit"]) for p in all_periods_out),
                                Decimal("0"))),
        "closing": all_periods_out[-1]["closing"] if all_periods_out else money_str(opening),
        # 期末余额绝对值（非负）：与 find_subjects / ledger_balance 的 closing+side 口径直接对齐，
        # 避免跨接口比对时把带符号 closing=-20000 与正数 20000+side=贷 误判为两个数。
        "closing_abs": money_str(abs(closing_val)),
        "entry_count": len(entries),
        # **期末余额在借方还是贷方**：明细账的余额带符号（借正贷负），
        # 余额表那边给的是「绝对值 + side」。两边口径不同，只看带符号的
        # 数容易把方向读反 —— 这里把方向也说出来。
        "side": display_side(subject, closing_val)[0],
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
            f"已按摘要「{str(keyword).strip()}」筛选：命中 {len(entries)}/"
            f"{full_entry_count} 笔；summary{extra_periods} 与 book_balance 仍是"
            "全科目口径，命中分录的小计与滚动净额看 filtered_summary / filtered_balance。")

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
            batch_rows = 0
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
                if len(cp_labels) >= 5:
                    batch_rows += 1
            if batch_rows:
                # **批量凭证**：实测租金账的月租凭证一张就是几十个租户、
                # 几十条分录 —— 对侧科目是**整张凭证**的，不是这一行专属的。
                notes.append(
                    f"有 {batch_rows} 行来自**批量凭证**（一张凭证几十条分录、几十个租户）—— "
                    "counterparty_subjects 是**整张凭证**的对侧科目（最多列 5 条），"
                    "不是这一行专属的对手方。")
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
            f"format=tsv 的列：{','.join(columns)}（数据在 table，rows 为空）。")

    # ----------------------------------------------------------------- 压缩
    #
    # **返回体压缩**（compress 参数）：把「同形数组」压成列式 ——
    # 为什么不做 zip 式压缩，实测数据见 app/mcp/compress.py 的模块说明。
    #
    # **压缩后 rows / periods 为空**，数据在 *_compressed 里 ——
    # 与 format=tsv 的范式一致（数据在 table、rows 为空）。
    rows_compressed = None
    periods_compressed = None
    if compress != "none":
        if fmt == "tsv":
            notes.append(
                "format=tsv 时压缩不生效（表已经是列式文本）—— compress 已忽略。")
        else:
            # **fields 投影要在压缩之前做** —— 压缩后 rows 不是数组了，
            # 出参里的投影逻辑不会生效，列得在这里先裁掉。
            src_rows = rows
            if selected_fields is not None:
                src_rows = [{k: r.get(k) for k in selected_fields} for r in rows]
            rows_compressed = {"rows": columnar(src_rows),
                              "counts": {"total_rows": len(src_rows),
                                         "row_count": len(src_rows),
                                         "check": True}}
            if periods_out:
                periods_compressed = compress_rows(
                    periods_out,
                    mode=compress,
                    subject_key="subject_id",
                    period_key="month",
                    amount_keys=("debit", "credit"))
            notes.append(
                f"compress={compress}：数据在 rows_compressed / periods_compressed，"
                "rows / periods 为空。**形状是列式** —— 每一列要么是标量"
                "（该列所有行相同）、要么是长度=行数的数组；**行数不变、字段不少**。"
                "还原时先看列是标量还是数组：标量整列广播到每一行，数组取第 i 个元素"
                "（rows_compressed.counts.row_count 是行数）。periods_compressed 另带 "
                "zero_period_runs（连续零发生期）与 counts（行数守恒核对数："
                "row_count + zero_months == total_rows）。")
            rows = []
            periods_out = []

    tc.count(total)
    if total == 0:
        notes.append("这个范围内没有匹配的账面分录。" if kw_tokens else "这个范围内没有账面分录。")
    # 有数据时「共 N 笔、第几页」由 paging 块给。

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
        rows_compressed=rows_compressed,
        periods_compressed=periods_compressed,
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
            or_(*[Subject.code.startswith(prefix) for prefix in BANK_ACCOUNT_PREFIXES]),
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

    # 范围（book_id）、id 格式、同科目跨年只列一次都在工具说明或条目字段里；
    # notes 只在共享卡这条路不可用时说明一句「为什么少了共享卡」。
    notes: list[str] = []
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
    # **对账单覆盖率**：银行侧能查到的范围就这么大 —— 剩下的账户没有对账单，
    # 不是「没有收支」。不给这个数，调用方只能逐个 has_statement 自己去数。
    ordinary_count = sum(1 for item in sources if item.get("kind") == "ACCOUNT")
    shared_count = sum(1 for item in sources if item.get("kind") == "SHARED_CARD")
    with_statement = sum(1 for item in sources if item.get("has_statement"))
    statement_coverage = {
        "total": len(sources),
        "ordinary_accounts": ordinary_count,
        "shared_cards": shared_count,
        "with_statement": with_statement,
        "without_statement": len(sources) - with_statement,
    }
    tc.count(len(sources))
    return envelope(FundSourceListResult, caliber="fund_sources", notes=notes,
                    sources=sources, count=len(sources),
                    statement_coverage=statement_coverage)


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
