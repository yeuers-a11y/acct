"""跨账套全局搜索出参模型。"""
from __future__ import annotations
from typing import Any, Optional
from pydantic import Field
from app.mcp.schemas.common import McpResult, _Row


class GlobalBookHit(_Row):
    """全局定位命中的账套。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(description="账套名")
    company_name: str = Field(description="公司名")
    aliases: str = Field(default="", description="账套别名/口语标签")
    accounting_notes: str = Field(
        default="", description="账套专属口径与业务备忘（如铺位编号对应关系、共户按摘要拆户规则等）")
    role: str = Field(default="", description="当前用户角色")
    archived: bool = Field(default=False, description="是否已收起归档")
    start_year: int = Field(description="起始会计年度")

class GlobalSubjectHit(_Row):
    """全局定位命中的科目。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    subject_id: int = Field(description="科目 id（年度专属）")
    year: int = Field(description="所属会计年度")
    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    path: str = Field(default="", description="完整科目路径（如「应付账款押金 › 云座2号 › 7层 › 712」）")
    category: str = Field(description="科目类别英文码")
    category_name: str = Field(description="科目类别中文名")
    direction: str = Field(description="自然方向：DEBIT / CREDIT")
    is_leaf: bool = Field(description="是否末级")
    active: bool = Field(description="是否启用")

class GlobalTouchedSubject(_Row):
    """全局定位中，命中凭证/摘要的分录最常落脚的末级科目（便于直接下钻明细账）。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    year: int = Field(description="所属会计年度")
    subject_id: int = Field(description="科目 id（年度专属）")
    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    path: str = Field(default="", description="完整科目路径（如「应付账款押金 › 云座2号 › 7层 › 712」）")
    category: str = Field(default="", description="科目类别英文码")
    category_name: str = Field(default="", description="科目类别中文名")
    hit_entries: int = Field(
        default=0,
        description="命中分录条数（命中凭证超上限时为最新采样窗口内的计数，详见 notes）")
    hit_vouchers: int = Field(
        default=0,
        description="命中凭证张数（命中凭证超上限时为最新采样窗口内的计数，详见 notes）")
    sampled: bool = Field(
        default=False,
        description="hit_entries / hit_vouchers 是否只基于采样窗口（true 时不是全量精确计数）")
    sample_vouchers: Optional[int] = Field(
        default=None,
        description="采样窗口内的凭证张数；sampled=false 时为 null（全量精确）")

class GlobalVoucherBookSummary(_Row):
    """跨账套凭证命中概览（逐账套×年度，不做跨账套金额合计）。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    company_name: str = Field(default="", description="公司名")
    year: int = Field(description="命中的会计年度")
    vouchers: int = Field(description="该账套该年度命中的凭证张数")
    earliest_date: Optional[str] = Field(default=None, description="最早命中凭证日期")
    latest_date: Optional[str] = Field(default=None, description="最新命中凭证日期")

class GlobalVoucherHit(_Row):
    """全局定位命中的凭证预览（带定位所需的 book_id / year / voucher_id）。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    year: int = Field(description="所属会计年度")
    period_code: str = Field(description="所属会计期间（YYYY-MM）")
    voucher_id: int = Field(description="凭证 id")
    voucher_no: str = Field(description="凭证号")
    voucher_date: str = Field(description="凭证日期（YYYY-MM-DD）")
    remark: str = Field(default="", description="备注")
    summary_preview: str = Field(default="", description="命中的分录摘要预览")
    matched_subjects: list[str] = Field(
        default_factory=list, description="命中的科目（编码+完整路径；含摘要命中分录所挂科目）预览")
    total_debit: str = Field(
        description="**整张凭证**的借方合计 —— 一张凭证里合并了几十个租户时它会到几十万，"
                    "**不是命中金额**；命中条目自己的金额看 matched_debit / matched_credit")
    matched_debit: str = Field(
        default="0.00", description="**命中分录**的借方合计（这张凭证里与查询条件对上的那些分录）")
    matched_credit: str = Field(
        default="0.00", description="**命中分录**的贷方合计（这张凭证里与查询条件对上的那些分录）")
    entry_count: int = Field(default=0, description="分录条数")

class GlobalFundSourceHit(_Row):
    """全局定位命中的资金卡/银行账户（可直接拿 source_id 调 get_fund_line）。"""

    source_id: str = Field(description="资金卡标识：account:<book_id>:<subject_id> 或 shared_card:<card_id>")
    kind: str = Field(description="ACCOUNT 普通账户 / SHARED_CARD 跨账套共享卡")
    name: str = Field(default="", description="账户/共享卡名称")
    bank_name: str = Field(default="", description="银行名")
    account_no: str = Field(default="", description="账号/尾号")
    book_id: Optional[int] = Field(default=None, description="普通账户所属账套 id；共享卡为 null")
    book_name: str = Field(default="", description="普通账户所属账套名")
    card_id: Optional[int] = Field(default=None, description="共享卡 id；普通账户为 null")
    subject_code: str = Field(default="", description="普通账户科目编码")
    member_book_ids: list[int] = Field(
        default_factory=list, description="共享卡启用成员账套 id 列表")

class GlobalBankHit(_Row):
    """全局定位命中的银行对账单 / 共享卡流水行。"""

    source_id: str = Field(description="所属资金卡标识（可直接传给 get_fund_line）")
    source_kind: str = Field(description="ACCOUNT / SHARED_CARD")
    source_name: str = Field(default="", description="账户/共享卡名")
    book_id: Optional[int] = Field(default=None, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    card_id: Optional[int] = Field(default=None, description="共享卡 id（仅共享卡流水）")
    tx_date: Optional[str] = Field(default=None, description="交易日期（YYYY-MM-DD）")
    direction: str = Field(default="UNKNOWN", description="银行方向：IN 收钱 / OUT 付钱 / UNKNOWN")
    amount: Optional[str] = Field(default=None, description="交易金额（元）")
    counterparty_name: str = Field(default="", description="对方户名")
    summary: str = Field(default="", description="摘要/用途")
    status: str = Field(default="", description="普通账户流水状态（OPEN/POSTED/IGNORED/REVIEW）；共享卡留空")
    matched_voucher_id: Optional[int] = Field(default=None, description="已关联凭证 id（如有）")

class GlobalInvoiceHit(_Row):
    """全局定位命中的发票台账记录（含记账状态、关联凭证与原件图片链接）。"""

    invoice_id: int = Field(description="发票记录 id")
    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    invoice_no: str = Field(default="", description="发票号码")
    issue_date: str = Field(default="", description="开票日期（YYYY-MM-DD）")
    invoice_type: str = Field(default="UNKNOWN", description="INPUT 进项 / OUTPUT 销项 / UNKNOWN")
    status: str = Field(
        default="",
        description="有效状态：COMMITTED(已生成凭证)/READY(可生成凭证)/PENDING(待处理)/REJECTED(已忽略)/DISCARDED(已作废)",
    )
    recorded: bool = Field(
        default=False,
        description="是否已记账（true=已生成凭证；false=尚未生成凭证）",
    )
    recording_status: str = Field(
        default="",
        description="中文记账状态说明（如「已记账」「未记账（可生成凭证，待确认）」「未记账（待处理/存在异常）」等）",
    )
    counterparty: str = Field(default="", description="对方单位（进项为销方，销项为购方）")
    buyer_name: str = Field(default="", description="购方名称")
    seller_name: str = Field(default="", description="销方名称")
    total_excl_tax: str = Field(default="", description="不含税金额（两位小数字符串）")
    total_tax: str = Field(default="", description="税额（两位小数字符串）")
    total_incl_tax: str = Field(default="", description="价税合计（两位小数字符串）")
    voucher_id: Optional[int] = Field(default=None, description="已生成凭证 id（null 表示未生成凭证）")
    voucher_no: str = Field(default="", description="已生成凭证号")
    voucher_date: str = Field(default="", description="已生成凭证日期（YYYY-MM-DD）")
    period_code: str = Field(default="", description="已生成凭证所属期间（YYYY-MM）")
    item_preview: str = Field(default="", description="首条发票项目名预览")
    items: list[str] = Field(default_factory=list, description="发票明细项目名列表")
    remark: str = Field(default="", description="发票票面备注")
    page_span: int = Field(default=1, description="原件页数（分页票 >1）")
    image_urls: list[str] = Field(
        default_factory=list,
        description="发票原件图片完整 URL 列表（WebP 原图，分页票按页顺序返回；原件缺失时为空数组；请直接原样发送，严禁转码为 PNG/JPG）",
    )

class ToolAction(_Row):
    tool: str = Field(description="下一步工具名")
    arguments: dict[str, Any] = Field(description="可直接调用的参数；精查预览与全范围收敛分别列出")
    description: str = Field(description="动作范围与用途，预览不等于全部命中")

class GlobalSearchResult(McpResult):
    """``global_search`` 的出参：跨账套、跨年度、跨实体的一站式定位结果。"""

    query: Optional[str] = Field(default=None, description="本次自由搜索关键词")
    tokens: list[str] = Field(default_factory=list, description="空格分词后的 AND 词元")
    searched_book_count: int = Field(default=0, description="本次扫描的授权账套数")
    skipped_archived_count: int = Field(
        default=0, description="因 include_archived=false 跳过的归档账套数")
    scopes: list[str] = Field(default_factory=list, description="本次扫描的维度列表")
    auto_amount_matched: Optional[str] = Field(
        default=None, description="从纯数字 query 自动识别并同步按绝对值反查的金额（无则为 null）")
    books: list[GlobalBookHit] = Field(default_factory=list, description="命中的账套")
    book_hits: list[GlobalVoucherBookSummary] = Field(
        default_factory=list,
        description="凭证命中按「账套×年度」的分布概览（不做跨账套金额合计；用于快速锁定哪本账哪一年）")
    subject_total: int = Field(default=0, description="跨账套命中的科目总数")
    subjects: list[GlobalSubjectHit] = Field(default_factory=list, description="命中的科目预览（含完整 path）")
    touched_subjects: list[GlobalTouchedSubject] = Field(
        default_factory=list,
        description="命中凭证/摘要的分录最常落脚的科目汇总（含 subject_id 与完整 path；"
                    "即使关键词只写在摘要里，也可直接据此下钻 query_ledger_detail）")
    voucher_total: int = Field(default=0, description="跨账套命中的凭证总张数")
    vouchers: list[GlobalVoucherHit] = Field(default_factory=list, description="命中的凭证预览（按日期倒序）")
    fund_sources: list[GlobalFundSourceHit] = Field(
        default_factory=list, description="命中的资金卡/银行账户（含 source_id）")
    bank_total: int = Field(default=0, description="跨账套命中的银行/共享卡流水总条数")
    bank_hits: list[GlobalBankHit] = Field(default_factory=list, description="命中的银行/共享卡流水预览")
    invoice_total: int = Field(default=0, description="跨账套命中的发票总张数")
    invoices: list[GlobalInvoiceHit] = Field(default_factory=list, description="命中的发票预览")
    next_steps: list[str] = Field(
        default_factory=list, description="推荐下一步精查动作（可直接照着调对应工具）")
    actions: list[ToolAction] = Field(default_factory=list, description="结构化下钻动作：保留原查询的收敛动作，以及精确 id 的预览精查")
