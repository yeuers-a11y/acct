"""MCP v2 基础设施与统一聚合出参模型（账套总览、统一明细、资金双向对比、产物切片、批量查询）。"""
from __future__ import annotations

from typing import Any, Optional, Union

from pydantic import Field, model_serializer

from app.mcp.schemas.common import Coverage, McpResult, Paging, ReportTemplateRef, _Row
from app.mcp.schemas.fund import (
    FundLineIssue,
    FundLineRow,
    FundLineSummary,
    FundSource,
    FundSourceCoverage,
    SharedCardBrief,
    SharedCardLedgerRow,
    SharedCardMember,
    SharedCardPeriodRow,
    SharedCardVoucherLink,
)
from app.mcp.schemas.ledger import (
    AccountLedgerRow,
    LedgerPeriodRow,
    MonthlyDetailRow,
    MonthlySubjectTotal,
)
from app.mcp.schemas.navigation import (
    BookBrief,
    CashSubject,
    ClosedPeriod,
    ContextPeriod,
    ContextYear,
    PeriodRow,
    PostingProgress,
    SubjectRow,
)


class BookOverviewResult(McpResult):
    """``get_book_overview`` 出参：一站式账套上下文、会计期间清单与资金源总览。"""

    book: BookBrief = Field(description="账套基本信息（含口径备忘 accounting_notes）")
    included: list[str] = Field(
        default_factory=list,
        description="本次包含的视图板块：context / periods / fund_sources",
    )
    # context 板块
    years: list[ContextYear] = Field(default_factory=list, description="各会计年度与进度")
    current_year: Optional[int] = Field(default=None, description="当前在记会计年度")
    current_period: Optional[ContextPeriod] = Field(default=None, description="当前在记期间")
    latest_closed_period: Optional[ClosedPeriod] = Field(default=None, description="最近已结账期间")
    posting_progress: Optional[PostingProgress] = Field(default=None, description="跨年度结账进度汇总")
    cash_subjects: list[CashSubject] = Field(default_factory=list, description="当前年度现金类科目（1001/1002/1012，含 is_leaf 标记）")
    templates: list[ReportTemplateRef] = Field(default_factory=list, description="可用报表模板")
    # periods 板块
    period_year_filter: Optional[int] = Field(default=None, description="periods 板块的年度筛选（null=全部年度）")
    periods: list[PeriodRow] = Field(default_factory=list, description="会计期间清单（含待转发票与未关联流水数）")
    statement_coverage: Optional[str] = Field(default=None, description="银行对账单覆盖截止日 YYYY-MM-DD")
    # fund_sources 板块
    fund_sources: list[FundSource] = Field(default_factory=list, description="本账套可用资金源（1002 普通账户 + 所属共享卡）")
    fund_coverage: Optional[FundSourceCoverage] = Field(default=None, description="银行对账单覆盖率统计")


class LedgerDetailResult(McpResult):
    """``query_ledger_detail`` 统一出参：单科目滚动明细账（mode=account）或科目前缀/多科目汇总明细（mode=prefix）。"""

    mode: str = Field(description="执行模式：account（单末级科目滚动余额线）或 prefix（科目前缀/多科目明细与父级小计）")
    book_id: int = Field(description="账套 id")
    year: Optional[int] = Field(default=None, description="会计年度")
    period: Optional[str] = Field(default=None, description="截止期间 YYYY-MM")
    from_period: Optional[str] = Field(default=None, description="起始期间 YYYY-MM")
    to_period: Optional[str] = Field(default=None, description="结束期间 YYYY-MM")
    # mode=account 字段
    subject: Optional[SubjectRow] = Field(default=None, description="mode=account 时的目标末级科目")
    bank_available: bool = Field(default=False, description="银行侧是否有可读对账单流水（非现金科目恒 false）")
    periods_mode: str = Field(default="nonempty", description="periods 实际生效的输出模式：nonempty/full/none")
    periods_total: Optional[int] = Field(default=None, description="查询区间内总期间数（periods 被精简或省略时输出）")
    summary: dict[str, Any] = Field(default_factory=dict, description="全科目期初/借方/贷方/期末余额与方向汇总")
    filtered_summary: Optional[dict[str, Any]] = Field(default=None, description="按摘要拆户时的命中发生额与净额汇总")
    periods: list[LedgerPeriodRow] = Field(default_factory=list, description="逐期期初/发生/期末汇总")
    periods_compressed: Optional[dict[str, Any]] = Field(default=None, description="JSON 模式下逐期列式压缩块")
    rows: list[Union[AccountLedgerRow, MonthlyDetailRow]] = Field(
        default_factory=list, description="逐笔分录明细行"
    )
    rows_compressed: Optional[dict[str, Any]] = Field(default=None, description="JSON 模式下明细行列式压缩块")
    zero_period_runs: list[dict[str, Any]] = Field(default_factory=list, description="连续零发生期折叠摘要")
    # mode=prefix 字段
    code_prefix: Optional[str] = Field(default=None, description="mode=prefix 时的科目编码前缀")
    carry_forward_excluded: Optional[bool] = Field(default=None, description="mode=prefix 时是否剔除了损益结转凭证")
    subject_totals: list[MonthlySubjectTotal] = Field(
        default_factory=list, description="mode=prefix 时的逐科目及父级小计汇总（is_subtotal=true 为父级小计）"
    )
    # 通用分页、格式与覆盖度
    table: Optional[str] = Field(default=None, description="format=tsv 时的原始制表符表格")
    total: int = Field(default=0, description="命中明细总条数")
    page: int = Field(default=1, description="当前页码")
    page_size: int = Field(default=50, description="实际页长")
    paging: Optional[Paging] = Field(default=None, description="分页自描述")
    coverage: Optional[Coverage] = Field(default=None, description="数据覆盖度")
    selected_fields: Optional[list[str]] = Field(default=None, exclude=True, description="内部裁剪列清单")

    @model_serializer(mode="wrap")
    def _omit_empty_and_project_rows(self, handler):
        data = handler(self)
        for key in ("filtered_summary", "table", "periods_total", "rows_compressed", "periods_compressed"):
            if data.get(key) is None:
                data.pop(key, None)
        if not data.get("zero_period_runs"):
            data.pop("zero_period_runs", None)
        if self.selected_fields and isinstance(data.get("rows"), list):
            cols = self.selected_fields
            data["rows"] = [{k: row.get(k) for k in cols} for row in data["rows"]]
        return data


class FundLineComparison(_Row):
    """``get_fund_line(side='both')`` 两侧原始汇总并排对照（仅列事实差，不作错账结论）。"""

    bank_available: bool = Field(default=False, description="银行侧是否有可读对账单")
    bank_closing: Optional[str] = Field(default=None, description="银行侧期末观察余额")
    book_closing: Optional[str] = Field(default=None, description="账面侧期末余额（带符号，借正贷负）")
    book_closing_abs: Optional[str] = Field(default=None, description="账面侧期末余额绝对值")
    book_side: Optional[str] = Field(default=None, description="账面侧余额方向（借/贷/平）")
    closing_diff_book_minus_bank: Optional[str] = Field(
        default=None, description="账面期末 − 银行期末（仅为待查线索，不等于错账结论）"
    )
    bank_inflow: Optional[str] = Field(default=None, description="银行侧本期流入合计")
    bank_outflow: Optional[str] = Field(default=None, description="银行侧本期流出合计")
    book_debit: Optional[str] = Field(default=None, description="账面侧本期借方合计")
    book_credit: Optional[str] = Field(default=None, description="账面侧本期贷方合计")
    bank_tx_count: int = Field(default=0, description="银行侧流水笔数")
    book_entry_count: int = Field(default=0, description="账面侧分录笔数")


class UnifiedFundLineResult(McpResult):
    """``get_fund_line`` 统一出参：支持普通账户与跨账套共享卡，支持 ``side=bank|book|both``。"""

    side: str = Field(default="bank", description="查询侧：bank（银行流水）/ book（账面明细）/ both（双侧对照）")
    source_id: str = Field(description="资金源标识：account:<book_id>:<subject_id> 或 shared_card:<card_id>")
    kind: str = Field(description="资金源类型：ACCOUNT 或 SHARED_CARD")
    name: str = Field(default="", description="资金源名称")
    bank_name: str = Field(default="", description="开户行名称（若有对账单或共享卡登记）")
    bank_account_no: str = Field(default="", description="银行账号/卡号（若有对账单或共享卡登记）")
    period: Optional[str] = Field(default=None, description="查询月份 YYYY-MM")
    from_date: Optional[str] = Field(default=None, description="起始日期 YYYY-MM-DD")
    to_date: Optional[str] = Field(default=None, description="截止日期 YYYY-MM-DD")
    bank_available: bool = Field(default=False, description="银行侧是否有可读对账单")
    # 银行侧（side=bank 或 side=both）
    summary: Optional[FundLineSummary] = Field(default=None, description="银行侧汇总")
    rows: list[FundLineRow] = Field(default_factory=list, description="银行侧逐笔流水行")
    issues: list[FundLineIssue] = Field(default_factory=list, description="余额链/对账单异常线索")
    ignored_params: list[str] = Field(default_factory=list, description="自动改道时被忽略的参数")
    # 账面侧（side=book 或 side=both）
    card: Optional[SharedCardBrief] = Field(default=None, description="共享卡元信息（共享卡时）")
    members: list[SharedCardMember] = Field(default_factory=list, description="共享卡成员（共享卡时）")
    subject: Optional[SubjectRow] = Field(default=None, description="普通账户对应科目（普通账户时）")
    book_summary: Optional[dict[str, Any]] = Field(default=None, description="账面侧汇总（期初/借方/贷方/期末）")
    book_periods: list[Union[LedgerPeriodRow, SharedCardPeriodRow]] = Field(
        default_factory=list, description="账面侧逐期汇总"
    )
    book_rows: list[Union[AccountLedgerRow, SharedCardLedgerRow]] = Field(
        default_factory=list, description="账面侧逐笔分录行"
    )
    book_issues: list[dict[str, Any]] = Field(default_factory=list, description="账面侧余额链异常")
    book_total: Optional[int] = Field(default=None, description="side=both 时的账面侧总条数")
    book_paging: Optional[Paging] = Field(default=None, description="side=both 时的账面侧分页自描述")
    # 双侧对照（side=both）
    comparison: Optional[FundLineComparison] = Field(default=None, description="side=both 时的双侧原始汇总对照")
    # 通用格式与分页
    table: Optional[str] = Field(default=None, description="紧凑表原文（预留字段，默认省略）")
    total: int = Field(
        default=0,
        description="**筛选后**的交易/记录总条数（受 row_status / keyword / direction / 金额筛选影响，不受分页影响）",
    )
    page: int = Field(default=1, description="当前页码")
    page_size: int = Field(default=50, description="实际页长")
    paging: Optional[Paging] = Field(default=None, description="分页自描述")
    coverage: Optional[Coverage] = Field(default=None, description="账面侧数据覆盖度")

    @model_serializer(mode="wrap")
    def _omit_empty_optional(self, handler):
        data = handler(self)
        if not data.get("ignored_params"):
            data.pop("ignored_params", None)
        for key in ("table", "book_total", "book_paging"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class ManageSharedCardLinksResult(McpResult):
    """``manage_shared_card_links`` 统一出参（action=link|unlink）。"""

    ok: bool = Field(default=True, description="操作是否成功写入（当场生效，无需二次确认）")
    action: str = Field(description="执行的动作：link（新建/补充/合并）或 unlink（撤销整组）")
    card_id: int = Field(description="共享卡 id")
    group_id: Optional[int] = Field(default=None, description="核对组 id")
    direction: str = Field(default="", description="流水方向：IN / OUT / MIXED / OFFSET")
    amount: Optional[str] = Field(default=None, description="流水侧净额（元）")
    voucher_amount: Optional[str] = Field(default=None, description="凭证侧净额（元）")
    difference: Optional[str] = Field(default=None, description="容缺差额（元）")
    revoked_group_id: Optional[int] = Field(default=None, description="action=unlink 时被撤销的组 id")
    bank_ids: list[str] = Field(default_factory=list, description="关联或释放的银行流水 id（如 tx-2258）")
    entry_ids: list[int] = Field(default_factory=list, description="关联或释放的账面分录 id")
    note: str = Field(default="", description="容缺或撤销备注")

    @model_serializer(mode="wrap")
    def _omit_unused_branch_fields(self, handler):
        data = handler(self)
        if data.get("revoked_group_id") is None:
            data.pop("revoked_group_id", None)
        return data


class InvoiceVoucherLinkResult(McpResult):
    """``manage_invoice_voucher_links`` 统一出参（action=link|unlink）。"""

    ok: bool = Field(default=True, description="操作是否成功写入（当场生效，无需二次确认）")
    action: str = Field(description="执行的动作：link（关联已有凭证）或 unlink（取消关联）")
    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    invoice_id: int = Field(description="发票记录 id")
    invoice_no: str = Field(default="", description="发票号码")
    invoice_status: str = Field(
        description="操作后的发票状态：COMMITTED（已入账）或 READY（可生成）")
    linked: bool = Field(description="操作后这张发票是否关联着凭证")
    voucher_id: Optional[int] = Field(
        default=None, description="涉及的凭证 id（link=关联到的凭证；unlink=被取消关联的凭证）")
    voucher_no: str = Field(
        default="", description="涉及的凭证号（link=关联到的凭证；unlink=被取消关联的凭证）")
    voucher_date: str = Field(default="", description="涉及的凭证日期 YYYY-MM-DD")
    voucher_source: str = Field(
        default="", description="涉及的凭证来源：MANUAL / IMPORT / INVOICE / CARRY_FORWARD")


class ArtifactSliceResult(McpResult):
    """``read_artifact`` 出参：让 AI Agent 直接分页、过滤、投影已落盘的大结果文件。"""

    artifact_id: str = Field(description="大结果文件 id（来自 artifact.url 末段）")
    available_fields: dict[str, int] = Field(
        default_factory=dict, description="该文件内可切片的列表字段及总行数（如 items: 200）"
    )
    field: str = Field(description="本次读取的列表字段名")
    keyword: Optional[str] = Field(default=None, description="本次关键字筛选条件")
    offset: int = Field(default=0, description="起始下标（从 0 起）")
    limit: int = Field(default=50, description="本次请求条数")
    matched_total: int = Field(default=0, description="筛选后命中的总行数")
    returned: int = Field(default=0, description="本次实际返回行数")
    has_more: bool = Field(default=False, description="是否还有更多行（下一批传 offset=offset+returned）")
    rows: list[dict[str, Any]] = Field(default_factory=list, description="本批切片行数据")
    subject_paths: Optional[dict[str, str]] = Field(
        default=None,
        description="本批行里用到、但首次出现在别的批次的科目全路径（sc → sp）")


class BatchQueryItemResult(_Row):
    """``batch_query`` 单条子调用的独立执行结果。"""

    id: str = Field(description="调用序号或自定义标识")
    tool: str = Field(description="调用的只读工具名")
    ok: bool = Field(description="该子调用是否成功")
    error_code: Optional[str] = Field(default=None, description="失败时的错误码")
    error_message: Optional[str] = Field(default=None, description="失败时的中文错误说明")
    error_detail: Optional[dict[str, Any]] = Field(default=None, description="失败时的结构化线索（候选账套、合法取值等）")
    arguments: Optional[dict[str, Any]] = Field(default=None, description="失败时回显归一后的入参，便于改参重试")
    summary: Optional[str] = Field(default=None, description="紧凑可读结果或错误摘要")
    data: Optional[dict[str, Any]] = Field(default=None, description="结构化出参（仅在 include_raw=true 或 JSON 模式下附带）")


class BatchQueryResult(McpResult):
    """``batch_query`` 出参：单轮并发/串行执行多条只读查询并隔离单条错误。"""

    total: int = Field(description="请求执行的子调用总数")
    succeeded: int = Field(description="成功条数")
    failed: int = Field(description="失败条数")
    results: list[BatchQueryItemResult] = Field(default_factory=list, description="按请求顺序排列的各子调用回执")
