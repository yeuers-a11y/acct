"""资金源、资金线与跨账套共享卡出参模型。"""
from __future__ import annotations
from typing import Any, Optional, Union
from pydantic import Field, model_serializer, model_validator
from app.mcp.schemas.common import CURRENCY, Coverage, McpResult, Paging, _Row


class FundLineSource(_Row):
    """资金线里一笔银行交易的原始来源。"""

    statement_id: int = Field(description="来源对账单 id")
    statement_filename: str = Field(description="来源文件名")
    period_start: str = Field(description="来源对账单起始日期")
    period_end: str = Field(description="来源对账单结束日期")
    row_id: int = Field(description="来源流水行 id")
    seq: int = Field(description="来源文件里的原行号")
    account_no: str = Field(description="来源文件里的银行账号")
    bank_name: str = Field(description="来源文件里的银行名")
    parse_status: str = Field(description="来源文件解析状态")
    status: str = Field(description="该来源行当时的对账状态")

class FundLineRow(_Row):
    """连续资金线里的一笔银行交易。"""

    id: str = Field(default="", description="稳定交易标识（普通账户为流水行 id，共享卡为宿主交易 id，形如 tx-2258）")
    tx_date: str = Field(default="", description="交易日期 YYYY-MM-DD；无法识别时为空串")
    date: str = Field(default="",
        description="与 tx_date 同一个值（别名：流水行的日期字段就叫 date 的地方，按 tx_date / date 任取都行）")
    tx_time: str = Field(default="", description="交易时间；原文件没有时为空串")
    direction: str = Field(default="", description="IN 收入 / OUT 支出 / UNKNOWN 未知")
    amount: Optional[str] = Field(default=None, description="交易金额，两位小数正数字符串")
    balance: Optional[str] = Field(default=None, description="交易后余额，两位小数字符串")
    summary: str = Field(default="", description="银行摘要")
    purpose: str = Field(default="", description="银行用途/附言")
    counterparty_name: str = Field(default="", description="对方户名")
    counterparty_account: str = Field(default="", description="对方账号")
    status: str = Field(
        default="",
        description="银行流水处理状态：OPEN 待处理 / POSTED 已关联凭证 / "
                    "IGNORED 已忽略 / REVIEW 待复核。**共享卡路径恒为空串**"
                    "（共享卡银行侧不给这个状态）—— 空串不是「待处理」")
    before_balance: Optional[str] = Field(
        default=None,
        description="交易前余额（**单位元**；共享卡可用，普通账户恒为 null）")
    ownership: str = Field(default="", description="共享卡归属状态：MANUAL/PRESCREENED/UNASSIGNED/CONFLICT")
    owner_book_id: Optional[int] = Field(default=None, description="共享卡归属账套 id")
    owner_name: str = Field(default="", description="共享卡归属账套名")
    reconciled: Optional[bool] = Field(
        default=None,
        description="共享卡专用：这一笔**是否在有效的人工核对组里**（按组里的"
                    "银行交易 id 判定；撤销过的组不算有效）。与两侧余额是否相等无关；"
                    "false 只说明此刻不在任何有效组里，不等于从未核对过。普通账户不输出这个字段。")
    matched_voucher_id: Optional[int] = Field(
        default=None,
        description="已经关联的凭证 id；未关联为 null。**共享卡不输出这组字段** —— "
                    "共用一张卡的多本账各自关联凭证，单值装不下，"
                    "关联关系用 get_shared_card_voucher_links 查")
    source_row_ids: list[int] = Field(default_factory=list, description="合并前的全部流水行 id")
    source_statement_ids: list[int] = Field(default_factory=list, description="来源对账单 id")
    source_count: int = Field(default=0, description="这笔交易由多少份来源构成")
    sources: list[FundLineSource] = Field(default_factory=list, description="可追溯来源")


    @model_serializer(mode="wrap")
    def _omit_empty_ownership(self, handler):
        data = handler(self)
        for key in ("ownership", "owner_book_id", "owner_name", "reconciled"):
            if data.get(key) is None or data.get(key) == "":
                data.pop(key, None)
        return data

class FundStatementCoverage(_Row):
    """一份对账单在本次窗口里的覆盖。"""

    statement_id: int = Field(description="对账单 id")
    filename: str = Field(default="", description="对账单文件名")
    from_date: str = Field(default="", description="这份对账单覆盖的起始日期 YYYY-MM-DD")
    to_date: str = Field(default="", description="这份对账单覆盖的结束日期 YYYY-MM-DD")
    transaction_count: int = Field(default=0, description="这份对账单贡献的流水笔数")

class FundLineSummary(_Row):
    """资金线全范围汇总；即使 rows 分页，这个块仍覆盖全范围。"""

    statements: list[FundStatementCoverage] = Field(
        default_factory=list,
        description="本次窗口覆盖了**哪几份对账单**（各自起止日期与贡献笔数）。"
                    "**银行侧数据止于哪天，看这里** —— 某个月份没有对账单，"
                    "那一段就是没有银行侧数据，不是「没有收支」。"
                    "共享卡分支不逐份列出（为空），银行侧范围看顶层 from_date / to_date")

    transaction_count: int = Field(default=0, description="完整日期范围内去重后的交易数，不随 row_status 筛选或分页变化")
    raw_row_count: int = Field(default=0, description="去重前的原始流水行数")
    merged_source_count: int = Field(default=0, description="被合并掉的重复来源数")
    statement_count: int = Field(default=0, description="覆盖的对账单份数")
    income_total: str = Field(default="0.00", description="收入合计")
    expense_total: str = Field(default="0.00", description="支出合计")
    net_change: str = Field(default="0.00", description="收入减支出")
    opening_balance: Optional[str] = Field(default=None, description="首笔前余额（推断）")
    closing_balance: Optional[str] = Field(default=None, description="末笔后余额（观察）")
    chain_status: str = Field(default="UNVERIFIABLE", description="OK / BROKEN / UNVERIFIABLE")
    issue_count: int = Field(default=0, description="异常总数")
    broken_count: int = Field(default=0, description="明确的错误数")
    unverifiable_count: int = Field(default=0, description="无法校验的提示数")

class FundLineIssue(_Row):
    """资金线异常，带文件、行号和差额定位。"""

    kind: str = Field(default="", description="异常类型，如 BALANCE_GAP / BOUNDARY_GAP / MISSING_BALANCE")
    severity: str = Field(default="warning", description="error / warning")
    message: str = Field(default="", description="可直接展示的中文说明")
    tx_date: str = Field(default="", description="相关交易日期")
    tx_time: str = Field(default="", description="相关交易时间")
    statement_id: Optional[int] = Field(default=None, description="相关对账单 id")
    statement_filename: str = Field(default="", description="相关文件名")
    row_id: Optional[int] = Field(default=None, description="相关流水行 id")
    seq: Optional[int] = Field(default=None, description="相关原行号")
    previous_balance: Optional[str] = Field(default=None, description="上笔余额")
    expected_balance: Optional[str] = Field(default=None, description="按资金线应有的余额")
    actual_balance: Optional[str] = Field(default=None, description="实际观察到的余额")
    difference: Optional[str] = Field(default=None, description="实际减应有")
    direction: str = Field(default="", description="相关流水方向")
    amount: Optional[str] = Field(default=None, description="相关流水金额")
    source_row_ids: list[int] = Field(default_factory=list, description="相关流水行 id")
    source_statement_ids: list[int] = Field(default_factory=list, description="相关对账单 id")

class FundLineResult(McpResult):
    """``get_fund_line`` 的出参：统一资金卡的银行侧连续资金线。"""

    source_kind: str = Field(default="", description="资金卡类型：ACCOUNT=单账套账户 / SHARED_CARD=共享卡")
    source_id: str = Field(default="", description="资金卡稳定标识，来自 list_fund_sources")
    source_name: str = Field(default="", description="资金卡名称")
    member_book_count: int = Field(default=0, description="组成这张资金卡的**启用**成员账套数（停用成员不计）；单账套资金卡恒为 1")
    book_id: Optional[int] = Field(default=None, description="单账套资金卡所属账套 id")
    account_subject_id: Optional[int] = Field(default=None, description="单账套资金卡对应的科目 id")
    account_code: str = Field(default="", description="单账套资金卡对应的银行账户科目编码")
    account_name: str = Field(default="", description="单账套资金卡对应的银行账户科目名")
    account_subject_year: Optional[int] = Field(default=None, description="查询使用的科目所属年度")
    bank_name: str = Field(default="", description="银行名称")
    bank_account_no: str = Field(default="", description="银行账号；同一科目有多个账号时用顿号连接")
    bank_account_nos: list[str] = Field(default_factory=list, description="识别到的全部银行账号")
    from_date: str = Field(description="实际查询起始日期；未限定为空串")
    to_date: str = Field(description="实际查询结束日期；未限定为空串")
    total: int = Field(description="**筛选后**的交易数（受 row_status / keyword / direction / 金额筛选影响，不受分页影响）；一项筛选都没传时就是全范围交易数")
    table: Optional[str] = Field(
        default=None,
        description="format=tsv 时的紧凑表（制表符分隔，首行是列名）；"
                    "json 模式不输出这个字段")
    page: int = Field(description="当前页")
    page_size: int = Field(description="每页条数")
    paging: Optional[Paging] = Field(
        default=None,
        description="分页自描述：请求的页长、实际页长、**本次内联行数**、还有没有下一页。"
                    "翻页按 page_size_effective 算，不要按 returned")
    ignored_params: list[str] = Field(
        default_factory=list,
        description="本次**没有生效**的参数名。只有自动改道到共享卡时会出现："
                    "共享卡按 month 取数，from_date / to_date 不生效（names 会列在这里）")
    order: str = Field(default="asc", description="rows 的交易顺序：asc 正序 / desc 倒序；不改变全范围余额链")
    rows: list[FundLineRow] = Field(default_factory=list, description="当前页银行流水")
    summary: FundLineSummary = Field(description="全范围资金线汇总")
    issues: list[FundLineIssue] = Field(default_factory=list, description="资金线异常与无法校验项")

    @model_serializer(mode="wrap")
    def _omit_empty_ignored(self, handler):
        """没有参数被忽略时**不输出这个键** —— 每次调用白带一个空数组是噪音。"""
        data = handler(self)
        if not data.get("ignored_params"):
            data.pop("ignored_params", None)
        return data

class FundSource(_Row):
    """可供资金线查询的资金卡。"""

    id: str = Field(description="资金卡 id：account:账套 id:科目 id 或 shared_card:卡 id")
    kind: str = Field(description="ACCOUNT=单账套资金卡，SHARED_CARD=跨账套共享资金卡")
    name: str = Field(default="", description="资金卡名称")
    bank_name: str = Field(default="", description="银行")
    account_no: str = Field(default="", description="银行账号或尾号")
    book_id: Optional[int] = Field(default=None, description="单账套资金卡所属账套 id")
    book_name: str = Field(default="", description="单账套资金卡所属账套名")
    subject_id: Optional[int] = Field(default=None, description="单账套资金卡对应的科目 id")
    subject_code: str = Field(default="", description="单账套资金卡对应的科目编码")
    subject_name: str = Field(default="", description="单账套资金卡对应的科目名")
    subject_year: Optional[int] = Field(default=None, description="单账套资金卡代表科目所属年度")
    has_statement: Optional[bool] = Field(default=None, description="普通账户是否导入过对账单；共享卡未统计时为 null")
    statement_count: Optional[int] = Field(default=None, description="已导入对账单份数")
    statement_note: str = Field(default="", description="普通账户：已导入对账单 / 未导入对账单")
    member_book_count: int = Field(default=0, description="组成这张资金卡的**启用**成员账套数（停用成员不计）；单账套资金卡恒为 1")
    members: list[dict[str, Any]] = Field(default_factory=list, description="共享卡的**全部启用**成员账套与登记科目（停用成员不出现，也不按当前账套裁剪）")

class FundSourceCoverage(_Row):
    """资金卡里有多少张导入过对账单。"""

    total: int = Field(default=0, description="资金卡总数（普通账户 + 共享卡）")
    ordinary_accounts: int = Field(default=0, description="普通账户（单成员卡）个数")
    shared_cards: int = Field(default=0, description="共享卡个数")
    with_statement: int = Field(default=0, description="导入过对账单的卡片数")
    without_statement: int = Field(
        default=0,
        description="没有对账单的卡片数 —— 这些卡片银行侧查不到流水，"
                    "**不代表它们没有收支**")

class FundSourceListResult(McpResult):
    """``list_fund_sources`` 的出参。"""

    sources: list[FundSource] = Field(default_factory=list, description="指定账套可查询的资金卡（普通账户 + 这本账是其启用成员的共享卡）")
    count: int = Field(default=0, description="资金卡数量")
    statement_coverage: Optional[FundSourceCoverage] = Field(
        default=None,
        description="**银行侧的可查范围**：多少张卡导入过对账单。"
                    "没导入对账单的卡不是「没有收支」，只是银行侧没有数据")

class SharedCardBrief(_Row):
    """资金卡本身。"""

    id: Optional[int] = Field(default=None, description="共享卡 id")
    name: str = Field(default="", description="卡名")
    bank_name: str = Field(default="", description="银行")
    account_no: str = Field(default="", description="账号尾号")
    currency: str = Field(default=CURRENCY, description="币种")

class SharedCardMember(_Row):
    """这张卡登记的成员账套。"""

    book_id: Optional[int] = Field(default=None, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    subject_code: str = Field(default="", description="该账套里承载这张卡的现金科目编码")
    subject_name: str = Field(default="", description="科目名")

class SharedCardLedgerRow(_Row):
    """账面侧的一笔分录。"""

    id: Optional[int] = Field(default=None, description="分录 id")
    voucher_id: Optional[int] = Field(default=None, description="凭证 id（便于联查凭证与核对组）")
    book_id: Optional[int] = Field(default=None, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    period: str = Field(default="", description="会计期间 YYYY-MM")
    voucher_date: str = Field(default="", description="凭证日期")
    voucher_no: str = Field(default="", description="凭证号")
    subject_code: str = Field(default="", description="科目编码")
    subject_name: str = Field(default="", description="科目名")
    summary: str = Field(default="", description="摘要")
    direction: str = Field(default="", description="会计方向：DEBIT=借方 / CREDIT=贷方")
    amount: Optional[str] = Field(default=None, description="金额（元）")
    book_balance: Optional[str] = Field(default=None, description="该笔之后本账该科目的余额（元）")
    aggregate_balance: Optional[str] = Field(default=None, description="该笔之后各账套加总的余额（元）")
    reconciled: bool = Field(
        default=False,
        description="这一笔**是否在有效的人工核对组里**（按组里的分录 id 判定；"
                    "撤销过的组不算有效）。与两侧余额是否相等无关；"
                    "false 只说明此刻不在任何有效组里，不等于从未核对过。")
    filtered_balance: Optional[str] = Field(
        default=None,
        description="传 keyword 按摘要筛选时提供：本区间内命中分录按正序滚动后的净额"
                    "（元，带符号：借正贷负）；区别于全科目余额 book_balance")
    counterparty_cash: Optional[bool] = Field(
        default=None,
        description="include_counterparty=true 时提供：该分录所在凭证的对侧是否含现金类科目（1001/1002/1012）")
    counterparty_subjects: Optional[list[str]] = Field(
        default=None,
        description="include_counterparty=true 时提供：对侧科目（编码+完整路径）预览")
    counterparty_cash_ambiguous: Optional[bool] = Field(
        default=None,
        description="include_counterparty=true 时提供：是否多借多贷复合凭证且对侧同时含现金与非现金科目"
                    "（为 true 时 counterparty_cash 按整张凭证判定，请结合分录摘要核实实际收付款）")

    @model_serializer(mode="wrap")
    def _omit_optional_fields(self, handler):
        data = handler(self)
        for key in (
            "filtered_balance",
            "counterparty_cash",
            "counterparty_subjects",
            "counterparty_cash_ambiguous",
        ):
            if data.get(key) is None:
                data.pop(key, None)
        return data

class SharedCardPeriodRow(_Row):
    """共享卡账面侧的逐期汇总行（模型化，使大结果截断时也能正常裁剪 ``periods``）。"""

    month: str = Field(default="", description="会计期间 YYYY-MM")
    opening: Optional[str] = Field(default=None, description="期初余额（元）")
    debit: Optional[str] = Field(default=None, description="本期借方发生额（元）")
    credit: Optional[str] = Field(default=None, description="本期贷方发生额（元）")
    closing: Optional[str] = Field(default=None, description="期末余额（元）")
    count: int = Field(default=0, description="本期分录笔数")
    complete: bool = Field(default=True, description="本期各成员账套数据是否完整")
    coverage: Optional[int] = Field(default=None, description="实际覆盖成员数")
    expected: Optional[int] = Field(default=None, description="预期成员数")
    missing_book_ids: list[int] = Field(default_factory=list, description="缺失数据的成员账套 id")
    unopened_book_ids: list[int] = Field(default_factory=list, description="尚未启用期间的成员账套 id")

class SharedCardLedgerLineResult(McpResult):
    """``get_shared_card_ledger_line`` 的出参：账面侧资金线。"""

    card: SharedCardBrief = Field(default_factory=SharedCardBrief, description="这张卡")
    members: list[SharedCardMember] = Field(default_factory=list, description="成员账套与登记科目")
    #: 默认 True 是给**旧版共享卡对账端**的：2.4.x / 2.5.0 不回这个字段，缺键
    #: 不能当成「银行侧是空的」—— 那会对有对账单的卡说假话。
    bank_available: bool = Field(
        default=True,
        description="银行侧有没有可读的流水；false = 这张卡没有对账单，"
                    "或上传的对账单没有解析出流水行")
    periods_mode: str = Field(
        default="nonempty",
        description="periods 实际生效的输出模式：nonempty（仅含发生额或分录的期间）/ full（全量逐月）/ none（不输出）")
    periods_total: Optional[int] = Field(
        default=None,
        description="全范围原有期间总数（仅当 periods 被精简或省略时输出）")
    periods: list[SharedCardPeriodRow] = Field(default_factory=list, description="逐期的期初/借方/贷方/期末与覆盖情况")
    bridges: list[dict[str, Any]] = Field(default_factory=list, description="账套期初接入（不是银行收支）")
    summary: dict[str, Any] = Field(default_factory=dict, description="全范围合计与余额链状态")
    issues: list[dict[str, Any]] = Field(default_factory=list, description="余额链断点与缺锚点")
    read_errors: list[dict[str, Any]] = Field(default_factory=list, description="读取成员账套账面明细时的报错（若有）")
    rows: list[SharedCardLedgerRow] = Field(default_factory=list, description="当前页账面分录")
    page: int = Field(default=1, description="当前页")
    page_size: int = Field(default=0, description="每页条数")
    paging: Optional[Paging] = Field(
        default=None,
        description="分页自描述：请求的页长、实际页长（由服务端决定）、**本次内联行数**、"
                    "还有没有下一页。翻页按 page_size_effective 算，不要按 returned")
    total: int = Field(default=0, description="范围内总笔数")

    @model_serializer(mode="wrap")
    def _omit_optional_meta(self, handler):
        data = handler(self)
        if data.get("periods_total") is None:
            data.pop("periods_total", None)
        return data

class SharedCardVoucherLinkBank(_Row):
    """一条流水↔凭证关联里的一笔**银行流水**。"""

    id: str = Field(default="", description="流水 id，与 get_fund_line 的 rows[].id 是同一个")
    tx_date: str = Field(default="", description="银行日期 YYYY-MM-DD")
    tx_time: str = Field(default="", description="银行时间")
    direction: str = Field(default="", description="银行方向：IN=收钱 / OUT=付钱")
    amount: Optional[str] = Field(default=None, description="金额（元）")
    balance: Optional[str] = Field(default=None, description="交易后余额（元）")
    counterparty: str = Field(default="", description="对方户名")
    summary: str = Field(default="", description="摘要")
    purpose: str = Field(default="", description="用途")
    ownership: str = Field(default="", description="归属方式：MANUAL 人工指定 / PRESCREENED 按账上同额分录初筛 / UNASSIGNED 未归属 / CONFLICT 归属冲突")
    owner_book_id: Optional[int] = Field(default=None, description="归属账套 id")
    owner_name: str = Field(default="", description="归属账套名")

class SharedCardVoucherLinkVoucher(_Row):
    """一条关联里的一笔**凭证分录**。"""

    entry_id: Optional[int] = Field(default=None, description="分录 id，与 get_shared_card_ledger_line 的 rows[].id 是同一个")
    book_id: Optional[int] = Field(default=None, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    voucher_id: Optional[int] = Field(default=None, description="凭证 id，与 search_vouchers 的 items[].voucher_id 是同一个")
    voucher_no: str = Field(default="", description="凭证号")
    voucher_date: str = Field(default="", description="凭证日期")
    period: str = Field(default="", description="会计期间 YYYY-MM")
    subject_code: str = Field(default="", description="科目编码")
    summary: str = Field(default="", description="摘要")
    direction: str = Field(default="", description="会计方向：DEBIT=借方 / CREDIT=贷方（与银行方向相反）")
    amount: Optional[str] = Field(default=None, description="金额（元）")

class SharedCardVoucherLinkBook(_Row):
    """这条关联在一本成员账套里认领了多少。"""

    book_id: Optional[int] = Field(default=None, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    amount: Optional[str] = Field(default=None, description="这本账认领的金额（元）")

class SharedCardVoucherLink(_Row):
    """**一条关联**：一次人工核对确认下来的「这几笔流水 ↔ 这几张凭证」。

    一条关联可以连着好几笔流水与好几张凭证 —— 一对多、多对多都是常态，
    它不是一笔配一张。
    """

    id: Optional[int] = Field(default=None, description="关联（核对组）id")
    stale: bool = Field(
        default=False,
        description="这条关联的**来源**在建立之后变了（对账单重新解析或凭证改动过）。"
                    "关联本身仍然记着，要重新判断得回工作台核实")
    direction: str = Field(default="", description="流水方向：IN / OUT / MIXED=收支净额抵平（含收入与支出同组或银行收支自平）；OFFSET=账面互抵（两侧都是账面分录，没有银行流水）")
    amount: Optional[str] = Field(default=None, description="流水侧净额（元）")
    voucher_amount: Optional[str] = Field(default=None, description="凭证侧净额（元）——同组里的反向调账分录按净额抵掉")
    difference: Optional[str] = Field(default=None, description="容缺差额（元）：流水侧净额 − 凭证侧净额")
    note: str = Field(default="", description="容缺原因（差额非零时由人写明）")
    created_at: str = Field(default="", description="这条关联建立的时间")
    books: list[SharedCardVoucherLinkBook] = Field(default_factory=list, description="各成员账套分别认领多少")
    bank: list[SharedCardVoucherLinkBank] = Field(default_factory=list, description="这条关联连着的银行流水（可能为空：账面互抵或账面侧容缺核对）")
    vouchers: list[SharedCardVoucherLinkVoucher] = Field(default_factory=list, description="这条关联连着的凭证分录（银行收支自平时可能为空）")

class SharedCardVoucherLinksResult(McpResult):
    """``get_shared_card_voucher_links`` 的出参：流水 ↔ 凭证的关联。"""

    card: SharedCardBrief = Field(default_factory=SharedCardBrief, description="这张卡")
    members: list[SharedCardMember] = Field(default_factory=list, description="成员账套与登记科目")
    bank_available: bool = Field(
        default=False,
        description="银行侧有没有可读的流水；false = 这张卡没有对账单（或没解析出流水行），"
                    "没有流水可关联")
    counts: dict[str, Any] = Field(
        default_factory=dict,
        description="**全范围**计数（不受分页影响）：{links 关联条数, bank_rows 流水笔数, "
                    "vouchers 凭证张数, stale_links 来源已变化的条数, offset_links 账面互抵的条数}")
    links: list[SharedCardVoucherLink] = Field(default_factory=list, description="当前页关联")
    page: int = Field(default=1, description="当前页")
    page_size: int = Field(default=0, description="每页条数")
    paging: Optional[Paging] = Field(
        default=None,
        description="分页自描述：请求的页长、实际页长（由服务端决定）、**本次内联条数**、"
                    "还有没有下一页。翻页按 page_size_effective 算，不要按 returned")
    total: int = Field(default=0, description="范围内关联总条数（不受分页影响）")

class SharedCardVoucherLinkCreatedResult(McpResult):
    """``link_shared_card_vouchers`` 的出参：新建的那条关联的回执。

    回执把刚建好的整组事实（方向、两侧金额、差额、备注、流水 id、分录 id）
    一并带回，调用方不必再补查一次 ``get_shared_card_voucher_links``。
    """

    ok: bool = Field(default=False, description="已经写入（不是提案，也不需要二次确认）")
    card_id: int = Field(default=0, description="共享卡 id")
    group_id: int = Field(default=0, description="新建的核对组 id（撤销或后续核对时用）")
    direction: str = Field(default="", description="这组的流水方向：IN / OUT / MIXED=收支净额抵平 / OFFSET=账面互抵")
    amount: Optional[str] = Field(default=None, description="这组的流水侧净额（元）")
    voucher_amount: Optional[str] = Field(default=None, description="这组的凭证侧净额（元）")
    difference: Optional[str] = Field(default=None, description="这组的容缺差额（元）")
    note: str = Field(default="", description="这组的备注（含容缺原因、账面互抵或银行收支互抵自动备注）")
    bank_ids: list[str] = Field(default_factory=list,
                                description="这组连着的银行流水 id")
    entry_ids: list[int] = Field(default_factory=list,
                                 description="这组连着的账面分录 id（银行收支自平时可为空）")

class SharedCardVoucherLinkRevokedResult(McpResult):
    """``unlink_shared_card_vouchers`` 的出参：撤销掉的那条关联的回执。

    回执把**撤销掉的整组内容**带回来 —— 组已经没了，之后回查不到它；
    不复述一遍，用户就没法确认「撤掉的正是那一组」。
    """

    ok: bool = Field(default=False, description="已经撤销（当场生效，不需要二次确认）")
    card_id: int = Field(default=0, description="共享卡 id")
    group_id: int = Field(default=0, description="被撤销的核对组 id")
    direction: str = Field(default="", description="这组原来的流水方向：IN / OUT / MIXED=收支净额抵平 / OFFSET=账面互抵")
    amount: Optional[str] = Field(default=None, description="这组原来的流水侧合计（元）")
    voucher_amount: Optional[str] = Field(default=None, description="这组原来的凭证侧净额（元）")
    difference: Optional[str] = Field(default=None, description="这组原来的容缺差额（元）")
    note: str = Field(default="", description="这组原来的备注（容缺原因）")
    bank_ids: list[str] = Field(default_factory=list,
                                description="这组原来连着的银行流水 id（已回到待核对）")
    entry_ids: list[int] = Field(default_factory=list,
                                 description="这组原来连着的账面分录 id（已回到待核对）")
