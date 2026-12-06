"""账套导航、概览、期间、科目与口径备忘出参模型。"""
from __future__ import annotations
from typing import Any, Optional, Union
from pydantic import Field, model_serializer, model_validator
from app.mcp.schemas.common import McpResult, Paging, ReportTemplateRef, _Row


class YearProgress(_Row):
    """一个会计年度的结账进度。"""

    year: int = Field(description="会计年度")
    total: int = Field(description="该年的会计期间总数")
    closed: int = Field(description="已结账的期间数")
    vouchers: int = Field(description="该年的凭证数")
    carried: bool = Field(
        description="该年是否已全部结完（**每一期都已结账**）。"
                    "与期间级的 has_carry_forward「这一期有没有损益结转凭证」"
                    "**不是一回事** —— 名字像、意思相反，别互相套用")
    year_fully_closed: bool = Field(
        default=False,
        description="与 carried 同一个值（别名：名字里点明是「全年都结账了」，"
                    "免得被读成「做没做结转」）")

class BookInit(_Row):
    """账套的初始化进度（两步：定科目、录期初）。

    **只留 MCP 要用的五项**（2026-11-18 瘦身）：向导 UI 状态（两个时刻
    时间戳、科目来源码、can_import_subjects / can_keep_chart）与「初始化
    完没完」这个问题无关 —— 那四个字段 × 16 本账 ≈ 4,000 字，而
    list_books 是几乎每次会话都要调的工具。
    """

    year: int = Field(description="当前在记的那一年度")
    subjects_ready: bool = Field(description="科目是否已确定")
    openings_ready: bool = Field(description="期初是否已录完")
    opening_count: int = Field(default=0, description="已录期初的科目数")
    subject_count: int = Field(default=0, description="该年度的科目表科目数")

class BookSummary(_Row):
    """一个账套的摘要。"""

    id: int = Field(description="账套 id")
    name: str = Field(description="账套名")
    company_name: str = Field(description="公司名")
    aliases: str = Field(default="", description="账套别名/口语标签（供口语定位与筛选）")
    accounting_notes: str = Field(
        default="", description="账套专属口径与业务备忘（如铺位编号对应关系、共户按摘要拆户规则等）")
    role: str = Field(description="当前用户在这个账套的角色：OWNER/ACCOUNTANT/VIEWER")
    archived: bool = Field(default=False, description="是否已收起归档（归档账套可读不可写）")
    start_year: int = Field(description="账套启用年度")
    latest_year: int = Field(description="账套最近一个有会计期间的年度")
    current_year: Optional[int] = Field(
        default=None, description="当前在记的那一年度（**不是**服务器日历年）")
    year_count: int = Field(default=0, description="有会计期间的年度数")
    years: list[YearProgress] = Field(default_factory=list, description="各年度的结账进度；list_books(brief=true) 时为空数组，改看 current_year / year_count")
    current_year_progress: Optional[YearProgress] = Field(
        default=None,
        description="**当前在记那一年的结账进度**（brief 模式也带着这一条 —— "
                    "摘要模式省掉的是逐年明细，不是「结账到哪一步」这件事本身）")
    init: Optional[BookInit] = Field(default=None, description="初始化进度")

class ListBooksResult(McpResult):
    """``list_books`` 的出参：当前令牌用户**有授权**的账套。"""

    items: list[BookSummary] = Field(default_factory=list, description="账套清单")
    total: int = Field(description="账套总数")

class PeriodRow(_Row):
    """一个会计期间。"""
    pending_invoices: int = Field(
        default=0,
        description="**该期还有多少张发票没转凭证**（按开票月归期，status=READY）。「这一期记完了吗」不能只看凭证数 —— 发票没转，账上就是没记")
    unmatched_transactions: int = Field(
        default=0,
        description="**该期银行流水里还有多少笔没关联凭证**（按交易日归期）。银行侧有流水、账面没分录，就是这一笔没入账")

    id: int = Field(description="期间 id")
    code: str = Field(description="期间编码，形如 2026-01")
    year: int = Field(description="会计年度")
    month: int = Field(description="月份")
    ord: int = Field(description="账套内连续序号（跨年度连续）")
    locked: bool = Field(description="是否已结账（封账后不能再写凭证，但账照读不误）")
    closed_at: Optional[str] = Field(default=None, description="结账时刻")
    closed_by: Optional[str] = Field(default=None, description="结账人")
    vouchers: int = Field(description="该期凭证总数")
    has_carry_forward: bool = Field(
        default=False, description="该期有没有损益结转凭证（结转凭证会影响多个工具的取数口径，见 notes）")
    carry_forward_vouchers: int = Field(
        default=0,
        description="该期**损益结转凭证的张数**（从 vouchers 里单列出来的）")

class ListPeriodsResult(McpResult):
    """``list_periods`` 的出参：账套的全部会计期间。"""

    book_id: int = Field(description="账套 id")
    items: list[PeriodRow] = Field(default_factory=list, description="期间清单")
    total: int = Field(description="期间总数")
    statement_coverage: Optional[str] = Field(
        default=None,
        description="**银行侧对账单覆盖到哪一天**（最近一份的结束日）。没有导入过对账单时为 null —— 银行侧没有数据，**不代表那些月份没有收支**")

class SubjectRow(_Row):
    """一个科目。"""

    id: int = Field(description="科目 id（**年度专属**：同一编码在不同年度是两个 id）")
    subject_id: int = Field(
        default=0, description="与 id 同一个值（别名：别的工具里科目主键叫 subject_id）")
    book_id: Optional[int] = Field(default=None, description="跨账套查科目时的所属账套 id")
    book_name: Optional[str] = Field(default=None, description="跨账套查科目时的所属账套名")
    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    path: str = Field(
        default="", description="完整科目路径（如「应付账款押金 › 云座2号 › 7层 › 712」），用于区分同名末级科目")
    category: str = Field(description="科目类别英文码：ASSET / LIABILITY / EQUITY / COST / PROFIT")
    category_name: str = Field(description="类别的中文名")
    direction: str = Field(description="自然方向：DEBIT 借 / CREDIT 贷")
    level: int = Field(description="级次")
    is_leaf: bool = Field(description="是否末级（凭证只能挂末级科目）")
    is_cash: bool = Field(description="是否现金类科目（1001/1002/1012）")
    active: bool = Field(description="是否启用")
    year: int = Field(description="所属会计年度（科目表每个年度各一份）")
    parent_code: Optional[str] = Field(default=None, description="上级科目编码")
    balance_period: Optional[str] = Field(
        default=None, description="include_balance=true 时余额对应的期间（YYYY-MM）")
    closing: Optional[str] = Field(
        default=None, description="include_balance=true 时的期末余额绝对值（元）")
    side: Optional[str] = Field(
        default=None, description="include_balance=true 时的期末方向（借/贷/平，按符号判定）")

    @model_validator(mode="after")
    def _fill_subject_id(self):
        """subject_id 是 id 的别名 —— 没显式给就从 id 补上。"""
        if not self.subject_id:
            self.subject_id = self.id
        return self

    @model_serializer(mode="wrap")
    def _omit_optional_cross_fields(self, handler):
        data = handler(self)
        for key in ("book_id", "book_name", "balance_period", "closing", "side"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

class SubjectBookCount(_Row):
    """跨账套查科目时，某个账套各命中多少个。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    count: int = Field(default=0, description="该账套命中的科目个数")

class FindSubjectsResult(McpResult):
    """``find_subjects`` 的出参：按年度查科目表（支持单账套或跨全授权账套）。"""

    book_id: Optional[int] = Field(
        default=None, description="账套 id（跨账套查科目时为 null，见 items[].book_id）")
    year: Optional[int] = Field(
        default=None, description="本次查的是哪一年的科目表（跨账套按各账套当前年度查时为 null，见 items[].year）")
    items: list[SubjectRow] = Field(default_factory=list, description="命中的科目")
    total: int = Field(description="命中总数（不是本页条数）")
    page: int = Field(description="当前页号")
    page_size: int = Field(description="每页条数（超限会被夹住）")
    paging: Optional[Paging] = Field(
        default=None, description="分页自描述：请求的页长、实际页长、内联条数、还有没有下一页")
    hint: Optional[str] = Field(
        default=None, description="查空时的提示（例如「该编码在 2025 年也存在，请显式指定 year」）")
    by_book: list["SubjectBookCount"] = Field(
        default_factory=list,
        description="**命中科目的账套分布**（跨账套查询时给出）：每个账套各命中多少个。"
                    "同名科目在不同账套可能是**不同性质**的科目（同名同码不同义），"
                    "先看分布再挑账套，别只看总数")

class BookBrief(_Row):
    """账套的简要信息。"""

    id: int = Field(description="账套 id")
    name: str = Field(description="账套名")
    company_name: str = Field(description="公司名")
    aliases: str = Field(default="", description="账套别名/口语标签")
    accounting_notes: str = Field(
        default="", description="账套专属口径与业务备忘（如铺位编号对应关系、共户按摘要拆户规则等）")
    role: str = Field(default="", description="当前用户在这个账套的角色：OWNER/ACCOUNTANT/VIEWER")
    archived: bool = Field(default=False, description="是否已收起归档（归档账套可读不可写）")
    start_year: int = Field(description="启用年度")
    start_month: int = Field(description="启用月份")
    subject_code_rule: str = Field(description="科目编码规则")

class ContextYear(YearProgress):
    """``accounting_context`` 的年度行：在结账进度之外再加科目数。"""

    subject_count: int = Field(description="该年度科目表里的科目数")

class ContextPeriod(_Row):
    """``accounting_context`` 里的「当前那一期」。

    **它与 ``list_periods`` 的期间行形状不同**：这里只回答「现在在记哪一期」，
    不带凭证计数（那是 ``list_periods`` 的事）。两种形状各用一个模型 ——
    用同一个模型硬套，多出来的字段只能填 0，而 0 会被读成「这一期没有凭证」。
    """

    id: int = Field(description="期间 id")
    code: str = Field(description="期间编码，形如 2026-12")
    year: int = Field(description="会计年度")
    month: int = Field(description="月份")
    locked: bool = Field(description="是否已结账")

class ClosedPeriod(_Row):
    """已结账的期间。"""

    id: int = Field(description="期间 id")
    code: str = Field(description="期间编码，形如 2026-11")
    locked: bool = Field(description="是否已结账")
    closed_at: Optional[str] = Field(default=None, description="结账时刻")

class CashSubject(_Row):
    """现金类科目。"""

    id: int = Field(description="科目 id")
    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    year: int = Field(description="所属会计年度")
    is_leaf: bool = Field(default=True, description="是否末级科目（凭证与资金线仅支持末级科目）")
    active: bool = Field(default=True, description="是否启用")

class PostingProgress(_Row):
    """这个账套「结账与录单到哪一步」的进度视图。"""

    periods_total: int = Field(
        default=0, description="**全部年度**的会计期间总数（不只是当前年度）")
    periods_closed: int = Field(
        default=0, description="**全部年度**已结账的期间数")
    periods_open: int = Field(
        default=0, description="**全部年度未结账**的期间数（含往年欠账）")
    unclosed_streak: int = Field(
        default=0,
        description="**连续未结账的期间数**（从最近一期已结账期间之后一路数到现在）")
    unclosed_since: Optional[str] = Field(
        default=None, description="连续未结账的第一期（YYYY-MM）；一期都没结过时为 null")
    last_voucher_date: Optional[str] = Field(
        default=None,
        description="**最后一张凭证的日期**（YYYY-MM-DD）。"
                    "「今年每个月卖了多少」答到哪个月，看它比看日历准 —— "
                    "日历是 12 月，账可能只录到 10 月")
    last_voucher_period: Optional[str] = Field(
        default=None, description="最后一张凭证所在的期间（YYYY-MM）")

class AccountingContextResult(McpResult):
    """``accounting_context`` 的出参：这个账套现在是什么情况。"""

    book: BookBrief = Field(description="账套信息")
    posting_progress: Optional[PostingProgress] = Field(
        default=None,
        description="**结账与录单进度视图**：多少期已结账/未结账、连续未结账多久、"
                    "最后一张凭证日期到哪天。问「结账/录单到哪一步了」看这一块就够")
    years: list[ContextYear] = Field(default_factory=list, description="有科目表的年度")
    current_accounting_year: int = Field(description="当前在记的那一年度（**不是**服务器日历年）")
    current_period: Optional[ContextPeriod] = Field(
        default=None, description="当前在记的那一期")
    latest_closed_period: Optional[ClosedPeriod] = Field(
        default=None, description="最近一期已结账的期间；还没结过账时为 null")
    subject_count: int = Field(description="当前年度的科目数")
    voucher_count: int = Field(description="当前年度的凭证数")
    cash_subjects: list[CashSubject] = Field(
        default_factory=list, description="现金类科目清单（1001/1002/1012）")
    templates: list["ReportTemplateRef"] = Field(
        default_factory=list, description="账套实际可用的报表模板；账套副本优先于内置基线")

class UpdateBookNotesResult(McpResult):
    """``update_book_notes`` 的出参：AI 维护的账套口径备忘已落库。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    previous_notes: str = Field(
        default="", description="更新前的旧口径备忘（内容没变时省略 —— 那时它与现值逐字相同）")
    accounting_notes: str = Field(default="", description="当前已落库的最新口径备忘")
    updated: bool = Field(description="内容是否发生实际变化（相同文本重复写入时为 false）")

    @model_serializer(mode="wrap")
    def _omit_same_previous(self, handler):
        data = handler(self)
        # 没改动时「旧值」就是现值：同一段最长 1000 字的文本回两遍，纯属占上下文。
        if not data.get("updated"):
            data.pop("previous_notes", None)
        return data
