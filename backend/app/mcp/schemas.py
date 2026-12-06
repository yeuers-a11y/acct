"""工具出参模型（Pydantic）。

**为什么要有这一层。**
MCP 客户端拿到工具清单时，会按 ``outputSchema`` 决定「这个工具会返回什么」。
没有 schema，客户端看到的只是一个**没有形状的 dict** —— 它不知道 ``total``
是分页总数还是别的什么，也不知道 ``paid`` 和 ``accrued_only`` 为什么会同时
出现。于是每个 agent 都要自己猜字段的含义，猜错一次答案就错。

所以出参**一律用 Pydantic 模型定义**（计划 §3.7）：模型同时给三样东西 ——

1. **发布出去的 JSON Schema**（agent 看得见的契约）；
2. **返回时的校验**（工具说「我返回了 ``amount`` 是字符串」，那它就得真的是
   字符串；字段名拼错、类型漂了，在这里就现形，而不是等到 agent 那边）；
3. **结构化输出** ``structuredContent``（没有出参模型时，SDK 不会把它一起
   回给客户端，agent 只能去解析那段文本）。

**字段名英文、描述中文。** 字段名是要写进 agent 代码的标识符，跟着现有
``/api/*`` 的命名走；描述是给人（和模型）看的，用中文说清「这个数是什么
口径下的」。

**``extra="allow"``：为什么允许有未声明的字段。**
出参会随实现演进（加一个诊断字段不该是破坏性的变更）。而工具返回的
``dict`` 里若出现模型没声明的键，严格模式会**直接抛校验错**——那会让一次
正常的查询因为「多带了一个字段」而失败。允许额外字段，就多了一层向前兼容；
代价是 schema 里这些字段没有说明（模型里补一个字段声明即可）。
"""
from __future__ import annotations

from typing import Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

#: 金额单位。全服务只有一种货币，标记写在出参里是为了让 agent 不用猜
#: 「12800.00 是元还是分」。
CURRENCY = "CNY"


class ArtifactCut(BaseModel):
    """哪一组被截成了预览。"""

    model_config = ConfigDict(extra="allow")

    field: str = Field(description="被截断的字段名，如 items")
    returned: int = Field(
        description="内联给了几条；**0 = 一条都没内联**（服务端设成只给链接）")
    total: int = Field(description="实际共有几条（其余的只在文件里）")


class ArtifactFile(BaseModel):
    """完整结果的文件链接。

    **只在返回体过大时出现**（见 ``app/mcp/artifacts.py``）：此时若干列表被
    截成预览，完整 JSON 在这条链接里。链接是短期有效的临时凭据。
    """

    model_config = ConfigDict(extra="allow")

    url: str = Field(description="完整结果的下载链接（JSON，短期有效）")
    expires_at: str = Field(description="链接失效时间（UTC，ISO 8601）")
    bytes: int = Field(description="完整结果的大小（字节）")
    format: str = Field(default="json", description="文件格式")
    truncated: list[ArtifactCut] = Field(
        default_factory=list,
        description="被截掉的字段：内联只有前 N 条（returned=0 表示一条都没内联），"
                    "其余全在文件里")


class Paging(BaseModel):
    """一次分页调用的**自描述**：这一页本来装多少、实际内联了多少、后面还有没有。

    **为什么要有它。** ``page_size`` 是「本页本来能装多少」，不是「这次给了
    几条」：返回体过大时内联列表会被截成前 N 条预览（见 ``artifact``）。
    只给一个页长时，调用方会把「内联 20 条」当成「页长 20」，按它算翻页
    次数就会多算好几倍，甚至以为还有十几页没取。
    """

    model_config = ConfigDict(extra="allow")

    page: int = Field(description="当前页号（从 1 起）")
    page_size_requested: int = Field(
        description="调用方请求的每页条数（没传时为服务端默认，通常是 50）")
    page_size_effective: int = Field(
        description="服务端**实际采用**的页长（超过上限会被夹住，见 capped_by）。"
                    "**翻页请按它算**，不要按 returned")
    returned: int = Field(
        description="**本次内联返回了几条**。返回体过大被截成预览时会小于页长 —— "
                    "那说明完整数据在 artifact 里，不说明后面没有数据")
    total: int = Field(description="过滤后的总条数（不是本页条数）")
    has_more: bool = Field(
        description="按 page_size_effective 翻页，后面还有没有下一页")
    truncated: bool = Field(
        default=False,
        description="**本页的明细被截了**：完整数据在 artifact.url 里（可能一条"
                    "都没内联，returned 就是 0）。为 false 表示这一页是全量。"
                    "**has_more=false 不代表这一页拿全了** —— 那是说没有下一页")
    capped_by: Optional[str] = Field(
        default=None,
        description="页长被夹住的原因；null = 没被夹。max_page_size = 超过服务端上限"
                    "（page_size_effective 就是上限）")


class McpResult(BaseModel):
    """所有工具出参的公共外壳。

    ``caliber`` 与 ``notes`` 是**每个工具都有**的两项 —— 前者说「这份数在
    哪个口径下」，后者用人话解释「这个口径意味着什么」。agent 靠这两项
    判断手里的数能不能直接念给用户听。
    """

    model_config = ConfigDict(extra="allow")

    caliber: str = Field(description="口径标识：这个数是在哪套口径下取出来的")
    notes: list[str] = Field(
        default_factory=list,
        description="口径说明（人话）：agent 要靠它判断这个数能怎么用",
    )
    currency: str = Field(
        default=CURRENCY,
        description="金额单位：人民币元（两位小数，以字符串承载，避免浮点误差）",
    )
    #: 出错的结构化回执。**成功时恒为 null**。
    #:
    #: 为什么要把它**声明**在出参模型里（而不是只在出错时才塞进字典）：
    #: 出参模型是运行时校验与 ``structuredContent`` 的唯一契约（outputSchema
    #: 自 2026-11-18 起不再随 ``tools/list`` 发布，见 ``server.py`` 的
    #: ``AcctMCPServer``）；出错时回的那个结构体也必须符合本模型 —— 必填
    #: 字段补上类型对得上的占位值，错误本身放在 ``error`` 里。退回
    #: ``{code, message}`` 会让按模型对账的客户端与测试直接判不合规。
    error: Optional[dict[str, Any]] = Field(
        default=None,
        description=("出错的结构化回执：{code, message, detail}；成功时为 null。"
                     "detail 放原始异常的摘要，让「为什么出错」在回执里就看得见。"),
    )
    #: 完整结果的文件链接。**只在返回体过大时非 null** —— 那时列表字段只给了
    #: 前若干条预览（见 ``truncated``），其余可以打开链接下载。
    artifact: Optional["ArtifactFile"] = Field(
        default=None,
        description=("完整结果的文件链接：**只在返回体过大时出现**。出现时说明"
                     "列表字段被截（见 truncated：前 N 条，或一条都不内联），"
                     "完整数据在 url 里，链接短期有效。为 null 表示这次就是全量。"),
    )


class _Row(BaseModel):
    """行级模型的公共配置。"""

    model_config = ConfigDict(extra="allow")


class Coverage(_Row):
    """本次统计实际覆盖了多少数据。

    **这个块存在是为了让「0」不再是 ambiguously 的 0。**

    一个工具返回「本期收入 0.00」时，调用方分不清三种情况：
    「真的没有这笔业务」/「有业务但没记账」/「口径把它排除了」。
    以前只能靠另一个工具去猜；现在看 ``coverage`` 就能知道：

    * ``posting == "POSTED_AND_UNPOSTED"`` 且 ``unposted_vouchers`` > 0
      ⇒ **这个区间里有未记账草稿**，数是「按当前记账进度」的，不是已入账的正式数
      （张数按期间统计，查询被科目 / 关键字收窄时不一定都算在结果里）；
    * ``excluded_unposted_vouchers`` > 0 ⇒ **你显式要求了单边口径**，零值不可当业务事实；
    * ``completeness == "NONE"`` ⇒ 这个区间确实一张凭证都没有；
    * ``completeness == "FULL"`` ⇒ 没有因记账状态排除任何一边 ——
      **默认口径下这不等于这些凭证都已入账**。
    """

    posting: str = Field(
        description="记账状态口径：POSTED_ONLY 只含已记账 / "
                    "POSTED_AND_UNPOSTED 两者都含（**默认口径**） / "
                    "UNPOSTED_ONLY 只含未记账")
    posted_vouchers: int = Field(default=0, description="纳入统计的已记账凭证张数")
    unposted_vouchers: int = Field(
        default=0,
        description="纳入统计的未记账凭证张数。**按期间统计**（不随科目 / 关键字"
                    "过滤收窄）：>0 说明这个区间里有草稿，但不一定都在本次的结果里")
    excluded_unposted_vouchers: int = Field(
        default=0,
        description="**因口径被排除**的未记账凭证张数（默认口径下恒为 0；>0 说明你显式"
                    "要求了只看已记账，零值不可当业务事实）")
    excluded_posted_vouchers: int = Field(
        default=0, description="**因口径被排除**的已记账凭证张数（只看未记账时 >0）")
    periods_with_data: int = Field(default=0, description="有凭证的期间数")
    periods_total: int = Field(default=0, description="期间总数")
    completeness: str = Field(
        default="FULL",
        description="覆盖度：FULL 没有因记账状态排除任何一边（**默认口径下不等于都已入账**）"
                    " / PARTIAL 有东西没算进来 / NONE 一张都没有")


# --------------------------------------------------------------------- 导航类


class SubjectRef(_Row):
    """科目的紧凑引用（付款类工具里出现）。"""

    id: int = Field(description="科目 id（**年度专属**，跨年不通用）")
    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    category: str = Field(description="科目类别英文码：ASSET / LIABILITY / EQUITY / COST / PROFIT")
    direction: str = Field(description="科目自然方向：DEBIT 借 / CREDIT 贷")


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
    posted_vouchers: int = Field(
        default=0, description="该年的**已记账**凭证数（vouchers − 这个数 = 未记账）")
    unposted_vouchers: int = Field(
        default=0,
        description="该年的**未记账**凭证数。>0 ⇒ 这一年的账还没记完；"
                    "取数默认**已含**这些凭证，只有显式只看已记账时"
                    "余额/报表才缺这一部分")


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
        description="**当前在记那一年的结账/记账进度**（brief 模式也带着这一条 —— "
                    "摘要模式省掉的是逐年明细，不是「记到哪一步」这件事本身）")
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
    posted: int = Field(description="其中已记账的")
    unposted: int = Field(description="其中未记账的")
    has_carry_forward: bool = Field(
        default=False, description="该期有没有损益结转凭证（结转凭证会影响多个工具的取数口径，见 notes）")
    carry_forward_vouchers: int = Field(
        default=0,
        description="该期**损益结转凭证的张数**（从 vouchers 里单列出来的）。"
                    "结转凭证不是业务单据 —— 「还差多少张要过账」用它扣掉，"
                    "才是真正要人工复核的业务工作量")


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


class SubjectBookCount(_Row):
    """跨账套查科目时，某个账套各命中多少个。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    count: int = Field(default=0, description="该账套命中的科目个数")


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
    """这个账套「记到哪一步」的进度视图。

    **为什么要单列一块。** 「这本的账记到哪一步了」这个问题横跨三个工具：
    ``list_books`` 有年度级张数但没有结账水位，``accounting_context`` 有
    结账水位但没有逐期张数，``list_periods`` 有逐期明细但没有汇总 ——
    调用方只能三处拼。实测「优雅」那本账连续 18 期没结账，这个事实从
    **任何一个字段都读不出来**，只能自己一期期数。
    """

    unposted_vouchers: int = Field(
        default=0, description="**全部年度**未记账凭证张数（含往年欠账）")
    unposted_by_year: list[ContextYear] = Field(
        default_factory=list,
        description="按年度的进度（每年一行，字段与 years[] 相同）")
    periods_total: int = Field(
        default=0, description="**全部年度**的会计期间总数（不只是当前年度）")
    periods_closed: int = Field(
        default=0, description="**全部年度**已结账的期间数")
    periods_open: int = Field(
        default=0, description="**全部年度未结账**的期间数（含往年欠账）")
    unclosed_streak: int = Field(
        default=0,
        description="**连续未结账的期间数**（从最近一期已结账期间之后一路数到现在）。"
                    "结账水位与「欠了多少张」是两个维度：只看得张数会漏掉"
                    "「一张没记、但 18 期没封账」这种情形")
    unclosed_since: Optional[str] = Field(
        default=None, description="连续未结账的第一期（YYYY-MM）；一都没结过时为 null")
    last_posted_date: Optional[str] = Field(
        default=None,
        description="**最后一张已记账凭证的日期**（YYYY-MM-DD）。"
                    "「今年每个月卖了多少」答到哪个月，看它比看日历准 —— "
                    "日历是 12 月，账可能只记到 10 月")
    last_posted_period: Optional[str] = Field(
        default=None, description="最后一张已记账凭证所在的期间（YYYY-MM）")
    last_voucher_date: Optional[str] = Field(
        default=None,
        description="**最后一张凭证的日期**（含未记账，YYYY-MM-DD）。"
                    "与 last_posted_date 一起看：两个日期一样 = 单据都过了账；"
                    "last_voucher_date 更晚 = 单据进了但还没过账")
    last_voucher_period: Optional[str] = Field(
        default=None, description="最后一张凭证（含未记账）所在的期间（YYYY-MM）")


class AccountingContextResult(McpResult):
    """``accounting_context`` 的出参：这个账套现在是什么情况。"""

    book: BookBrief = Field(description="账套信息")
    posting_progress: Optional[PostingProgress] = Field(
        default=None,
        description="**记账进度视图**：还欠多少张凭证、多少期没结账、"
                    "连续未结账多久、账记到哪天了。问「记到哪一步了」"
                    "看这一块就够，不必再去 list_periods 逐期数")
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


# --------------------------------------------------------------------- 明细类


class CounterpartyTotal(_Row):
    subject_id: int = Field(description="同凭证对侧科目 id，不代表与命中行一一配对")
    subject_code: str = Field(description="对侧科目编码")
    subject_path: str = Field(description="对侧科目完整路径")
    direction: str = Field(description="对侧方向：DEBIT / CREDIT")
    amount: str = Field(description="同凭证该方向该科目的金额合计，红字保留负号")
    entries: int = Field(description="参与汇总的对侧分录数")
    is_cash: bool = Field(description="该对侧科目是否现金类；不是实际付款结论")


class VoucherEntryRow(_Row):
    """凭证里的一条分录。"""

    subject_id: int = Field(description="科目 id（提案的 entries 用它）")
    subject_code: str = Field(description="科目编码")
    subject_name: str = Field(description="科目名")
    subject_path: Optional[str] = Field(
        default=None, description="完整科目路径（如「应付账款押金 › 云座2号 › 7层 › 712」），多级同名科目靠它消歧")
    direction: str = Field(description="方向：DEBIT 借 / CREDIT 贷")
    amount: str = Field(description="金额（两位小数的字符串；红字带负号）")
    summary: str = Field(description="摘要")
    matched_tokens: list[str] = Field(
        default_factory=list,
        description="这条分录**实际命中了哪几个关键词词元**（entries_filter=match_only 时尤其要看："
                    "match_only 是「任一条件命中」，同一张合并凭证里别的租户的分录也会被带进来）")
    counterparty_cash: bool = Field(
        description="对方是不是现金类科目（编码前缀 1001/1002/1012）：true＝碰到钱；"
                    "false 只说明对方不是现金类 —— 可能是负债类（只计提）、"
                    "损益类（内部抵消，**不是付款依据**）或权益类（结转），"
                    "不能读成「没付」，也不能读成「计提了还没付」")
    counterparty_cash_ambiguous: Optional[bool] = Field(
        default=None,
        description="仅当该凭证为多借多贷复合凭证且对侧同时含现金类与非现金类科目时为 true："
                    "提示 counterparty_cash 按整张凭证判定，请结合分录摘要确认该笔是否实际收付款")
    aux_ref: Optional[dict[str, Any]] = Field(
        default=None,
        description="辅助核算引用（无辅助核算时不输出）；修改带辅助核算的凭证时可原样带回")

    @model_serializer(mode="wrap")
    def _omit_empty_aux(self, handler):
        data = handler(self)
        if not data.get("aux_ref"):
            data.pop("aux_ref", None)
        if not data.get("subject_path"):
            data.pop("subject_path", None)
        if not data.get("counterparty_cash_ambiguous"):
            data.pop("counterparty_cash_ambiguous", None)
        return data


class VoucherRow(_Row):
    """一张凭证。"""

    voucher_id: int = Field(description="凭证 id")
    voucher_no: str = Field(description="凭证号")
    voucher_date: str = Field(description="凭证日期（YYYY-MM-DD）")
    status: str = Field(description="状态：POSTED 已记账 / UNPOSTED 未记账")
    source: str = Field(description="来源：MANUAL 手工 / CARRY_FORWARD 结转 / …")
    remark: str = Field(description="备注")
    summary_preview: str = Field(
        default="", description="首条非空分录摘要预览（include_entries=false 时便于快速识别凭证内容）")
    entry_count: int = Field(default=0, description="该张凭证的分录总条数")
    attachments: int = Field(default=0, description="附单据张数")
    version: str = Field(
        default="",
        description="乐观锁令牌（**修改这张凭证时必须原样带回**；"
                    "令牌由 accounting.vouchers.version_token 独家生成，"
                    "不要自己拼）")
    period_code: str = Field(description="所属期间（YYYY-MM）")
    total_debit: str = Field(description="借方合计")
    total_credit: str = Field(description="贷方合计")
    entries: list[VoucherEntryRow] = Field(default_factory=list, description="分录明细")
    entries_returned: int = Field(default=0, description="本次实际内联的分录条数")
    entries_complete: bool = Field(default=False, description="是否给齐整张凭证的分录；false 时不得用于整张凭证替换")
    counterparty_totals: Optional[list[CounterpartyTotal]] = Field(
        default=None, description="include_counterparty=true 时提供：输出分录的同凭证反方向科目汇总，非一一核销或付款证明")
    is_carry_forward: bool = Field(
        default=False, description="这是不是损益结转凭证（结转凭证会把损益余额搬到本年利润，聚合时通常要排除）")

    @model_serializer(mode="wrap")
    def _omit_counterparty_totals(self, handler):
        data = handler(self)
        if data.get("counterparty_totals") is None:
            data.pop("counterparty_totals", None)
        return data


class VoucherGroupRow(_Row):
    """按 ``group_by`` 聚合出来的一组。"""

    key: str = Field(description="分组键（摘要 / 科目编码 / 期间 / 借贷方向）")
    label: str = Field(default="", description="分组键的中文名")
    vouchers: int = Field(default=0, description="该组涉及的凭证张数")
    entries: int = Field(default=0, description="该组的分录条数")
    debit: str = Field(default="0.00", description="借方合计（按列求和，负数照减）")
    credit: str = Field(default="0.00", description="贷方合计（按列求和，负数照减）")
    net: str = Field(default="0.00", description="净额（借方 − 贷方）")


class VoucherGroupTotals(_Row):
    """整组的合计（``group_by`` 的透视结果里附带的）。"""

    vouchers: int = Field(default=0, description="涉及的凭证张数")
    entries: int = Field(default=0, description="分录条数")
    debit: str = Field(default="0.00", description="借方合计")
    credit: str = Field(default="0.00", description="贷方合计")
    net: str = Field(default="0.00", description="净额（借方 − 贷方）")


class SearchVouchersResult(McpResult):
    """``search_vouchers`` 的出参：凭证检索。"""

    coverage: Optional[Coverage] = Field(
        default=None, description="本次统计实际覆盖了多少凭证（解决「静默零值」）")
    carry_forward_excluded: bool = Field(
        default=False,
        description="本次是否剔除了损益结转凭证（= 参数 exclude_carry_forward）；"
                    "false 表示结果**含结转**")

    book_id: int = Field(description="账套 id")
    year: int = Field(description="本次查的是哪一年度")
    items: list[VoucherRow] = Field(default_factory=list, description="命中的凭证")
    total: int = Field(description="命中的**凭证张数**（不是本页条数；分录条数看 matched_entries）")
    page: int = Field(description="当前页号")
    page_size: int = Field(description="每页条数（超限会被夹住）")
    paging: Optional[Paging] = Field(
        default=None,
        description="分页自描述：请求的页长、实际页长、**本次内联条数**、还有没有下一页。"
                    "翻页按 page_size_effective 算，不要按 returned（返回体过大时"
                    "内联只给前 N 条预览）")
    groups: list[VoucherGroupRow] = Field(
        default_factory=list, description="按 group_by 聚合出来的透视结果（未传 group_by 时为空）")
    group_totals: Optional[VoucherGroupTotals] = Field(
        default=None, description="聚合结果的合计（**覆盖全部分组**，不是本次返回的那几组）")
    group_total: int = Field(
        default=0, description="分组总数（**截断前**的组数；groups 最多返回 group_limit 组）")
    group_page: int = Field(default=1, description="分组当前页号")
    group_limit: int = Field(default=50, description="本次最多返回多少组（上限由服务端夹住）")
    group_scope: str = Field(default="voucher", description="聚合范围：voucher 命中凭证全部分录 / match_only 仅命中分录；不受 entries_filter 影响")
    requested_range: Optional[str] = Field(
        default=None,
        description="调用方**请求**的日期区间（YYYY-MM-DD ~ YYYY-MM-DD）；没传日期时为 null")
    actual_range: Optional[str] = Field(
        default=None,
        description="本次**实际查询**的日期区间。与 requested_range 不一致说明区间被夹过，"
                    "别把两者的差别当成「没有数据」")
    matched_entries: int = Field(
        default=0,
        description="**命中过滤条件的分录条数**（凭证张数看 total —— 两个数不是一回事）。"
                    "凭证是按分录筛的（金额区间、关键字），所以一张凭证里可能有多条分录命中；"
                    "凭证号/备注命中时整张凭证的分录都计入，摘要命中只计命中行")
    years_searched: list[int] = Field(
        default_factory=list,
        description="跨年查询（years / all_years=true）实际覆盖的会计年度列表；单年查询时不输出")
    hints: list[str] = Field(
        default_factory=list,
        description="0 命中时的智能指路建议（如其他年度/其他账套/科目表/银行流水/红字命中线索）；有命中时不输出")

    @model_serializer(mode="wrap")
    def _omit_empty_groups(self, handler):
        """没传 ``group_by`` 时不输出分组那一组键；单年与有命中时不输出多余字段。"""
        data = handler(self)
        # 有合计就说明确实聚合过（只是这一页分组为空），不能连合计一起藏掉。
        if not data.get("groups") and data.get("group_totals") is None:
            for key in ("groups", "group_totals", "group_total",
                        "group_page", "group_limit", "group_scope"):
                data.pop(key, None)
        if not data.get("years_searched"):
            data.pop("years_searched", None)
        if not data.get("hints"):
            data.pop("hints", None)
        return data


class BalanceRow(_Row):
    """科目余额表的一行。

    金额字段默认是两位小数字符串；``ledger_balance(numeric=true)`` 时是
    JSON 数字（要自己把几十行加总时用，注意浮点误差）。
    """

    subject_id: int = Field(
        description="科目 id（search_vouchers / get_account_ledger_line 要的就是它；"
                    "余额行的 code 不能直接传进那两个工具）")
    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    subject_code: str = Field(default="", description="与 code 同一个值（别名：分录与科目表里的主键字段名是 subject_code）")
    subject_name: str = Field(default="", description="与 name 同一个值（别名）")
    path: str = Field(default="", description="完整科目路径（如「应付账款押金 › 云座2号 › 7层 › 712」）")
    category: str = Field(description="科目类别")
    category_name: str = Field(description="类别的中文名")
    direction: Optional[str] = Field(default=None, description="科目的自然方向")
    opening_side: Optional[str] = Field(
        default=None, description="期初余额所在的借贷方：借/贷/平（按符号判定）")
    opening: Union[str, float] = Field(
        description="**本次查询区间第一期的期初余额**（**绝对值**；方向看 opening_side）。"
                    "**这不是年初余额** —— 查 2026-12 拿到的是 2026-11 月末的数；"
                    "要年初到现在的发生额看 ytd_debit / ytd_credit")
    period_debit: Union[str, float] = Field(description="本期借方发生额")
    period_credit: Union[str, float] = Field(description="本期贷方发生额")
    ytd_debit: Union[str, float] = Field(description="本年累计借方")
    ytd_credit: Union[str, float] = Field(description="本年累计贷方")
    closing: Union[str, float] = Field(
        description="期末余额（**绝对值**；方向看 side）")
    side: str = Field(description="期末余额所在的借贷方：借/贷/平（**按符号**判定）")
    included_in_totals: bool = Field(
        default=True,
        description="这一行**计入** check 合计吗（合计恒按末级科目算，父科目行不计入 —— 所以「显示行之和 ≠ 合计」）")
    contains_carry_forward: bool = Field(
        default=False,
        description="这一行（损益类）的本期发生额里**含结转损益分录**。已结账月份的"
                    "收入/费用借贷方会被结转冲平，不能直接当「本月收入/费用」；"
                    "要剔除请传 exclude_carry_forward=true")


class BalanceTotals(_Row):
    """**本次过滤后**的末级科目行合计。

    ``BalanceCheck`` 里的合计是**全账簿**口径（恒按全部末级科目算，
    不受本次过滤影响），而调用方要的往往是「我这次查到的这些科目
    一共多少」。这块给的就是后者：按本次过滤后的**全部**末级行算
    （不是当前页），与逐行手加一致 —— 手加最容易把父科目行
    （``included_in_totals=false``）也算进去。
    """

    scope: str = Field(
        default="本次过滤后的末级科目行（全部页合计，不是当前页）",
        description="这块合计的口径")
    row_count: int = Field(default=0, description="参与合计的末级行数")
    opening_debit: Union[str, float] = Field(default="0.00", description="期初借方合计")
    opening_credit: Union[str, float] = Field(default="0.00", description="期初贷方合计")
    period_debit: Union[str, float] = Field(default="0.00", description="本期借方合计")
    period_credit: Union[str, float] = Field(default="0.00", description="本期贷方合计")
    ytd_debit: Union[str, float] = Field(default="0.00", description="本年累计借方合计")
    ytd_credit: Union[str, float] = Field(default="0.00", description="本年累计贷方合计")
    closing_debit: Union[str, float] = Field(default="0.00", description="期末借方合计")
    closing_credit: Union[str, float] = Field(default="0.00", description="期末贷方合计")


class BalanceCheck(_Row):
    """试算平衡结果。"""

    scope: str = Field(
        default="全部末级科目（不受本次任何过滤影响：category / code_prefixes / "
                "subject_ids / keyword / include_zero）",
        description="**合计的口径**：合计恒按**全部末级科目**算，不受本次任何过滤影响 —— "
                    "所以它不是「本次查到的这些科目的合计」")


    opening_balanced: bool = Field(description="期初是否平衡")
    period_balanced: bool = Field(description="本期发生额是否平衡")
    closing_balanced: bool = Field(description="期末是否平衡")
    total_opening_debit: Union[str, float] = Field(description="期初借方合计")
    total_opening_credit: Union[str, float] = Field(description="期初贷方合计")
    total_debit: Union[str, float] = Field(description="本期借方合计")
    total_credit: Union[str, float] = Field(description="本期贷方合计")
    total_ytd_debit: Union[str, float] = Field(description="本年累计借方合计")
    total_ytd_credit: Union[str, float] = Field(description="本年累计贷方合计")
    total_closing_debit: Union[str, float] = Field(description="期末借方合计")
    total_closing_credit: Union[str, float] = Field(description="期末贷方合计")


class PeriodBalanceRow(_Row):
    """**逐期**的科目余额行（``group_by_period=true`` 时给出）。

    一个科目在窗口内的每一期一行：期初、本期借方、本期贷方、期末。
    数字与**单期查询**同一口径（同一份余额引擎算的），所以「逐期行相加」
    与「区间查询」对得上。

    **余额带符号（借正贷负）** —— 逐期看下来，方向会变：一个账户 3 月还是
    借方余额、4 月就变成贷方了，只给绝对值就看不出这个转折。
    """

    period_code: str = Field(description="所属期间（YYYY-MM）")
    subject_id: int = Field(description="科目 id")
    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    path: str = Field(default="", description="完整科目路径")
    category: str = Field(description="科目类别")
    category_name: str = Field(description="类别的中文名")
    opening: Union[str, float] = Field(description="该期期初余额（带符号：借正贷负）")
    debit: Union[str, float] = Field(description="该期借方发生额")
    credit: Union[str, float] = Field(description="该期贷方发生额")
    closing: Union[str, float] = Field(description="该期期末余额（带符号：借正贷负）")
    side: str = Field(
        default="平",
        description="该期期末余额所在的借贷方：借/贷/平（**按符号**判定，与 closing 的符号一致）")
    contains_carry_forward: bool = Field(
        default=False,
        description="这一期的发生额里含结转损益分录（损益类科目才会出现）")
    entries: int = Field(
        default=0,
        description="**这一期该科目的分录条数**（真实条数，不是净发生额 —— "
                    "红字冲销可能净额为零但有分录）。0 = 这期该科目没有分录")
    zero_activity: bool = Field(
        default=False,
        description="**这一期该科目一条分录都没有**（entries==0）。"
                    "注意：**余额表逐期行里没有分录的期也会出现**"
                    "（余额与上期相同，因为该期没有业务）—— "
                    "别把它读成「数据缺失」，也别读成「这期没记账」")


class BalanceBook(_Row):
    """跨账套科目余额查询里的**单本附加账套**（逐本独立给数，不做跨账套合计）。"""

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    company_name: str = Field(default="", description="公司名")
    status: str = Field(description="OK 正常 / NO_PERIOD 缺该期间 / NO_CHART 缺科目表 / ERROR 失败")
    period: Optional[str] = Field(default=None, description="期末期间（YYYY-MM）")
    from_period: Optional[str] = Field(default=None, description="区间起始期间（YYYY-MM）")
    total: int = Field(default=0, description="过滤后的余额行总数")
    rows: list[BalanceRow] = Field(default_factory=list, description="余额行")
    check: Optional[BalanceCheck] = Field(default=None, description="试算平衡结果")
    filtered: Optional[BalanceTotals] = Field(
        default=None,
        description="**该账套本次过滤后的末级行合计** —— 要「我这次查到的这些科目"
                    "一共多少」看这里（check 里的合计是全账簿口径，不是这个数）")
    coverage: Optional[Coverage] = Field(default=None, description="覆盖度")
    caliber_label: str = Field(
        default="", description="**这本账的余额是什么口径**（草稿／已记账）")
    notes: list[str] = Field(default_factory=list, description="该账套的口径说明")
    error: Optional[dict[str, Any]] = Field(default=None, description="非 OK 时的原因（{code, message}）")


class LedgerBalanceResult(McpResult):
    """``ledger_balance`` 的出参：科目余额表。"""

    coverage: Optional[Coverage] = Field(
        default=None, description="本次统计实际覆盖了多少凭证（解决「静默零值」）")
    carry_forward_excluded: bool = Field(
        default=False,
        description="本次是否剔除了损益类科目的结转分录（= 参数 exclude_carry_forward）；"
                    "false 表示是**含结转**的账簿口径")
    caliber_label: str = Field(
        default="",
        description="**这份余额是什么口径**（直接读它，不要自己推）：草稿口径（含"
                    "未记账凭证，余额会随那些凭证变化）／已记账口径。"
                    "含未记账时余额不能当定稿 —— 要定稿传 include_unposted=false")

    book_id: int = Field(description="账套 id")
    year: int = Field(description="该期间所属年度")
    from_period: Optional[str] = Field(
        default=None, description="区间查询的起始期间（YYYY-MM）；单期查询时不输出")
    period: str = Field(description="期末所在期间（YYYY-MM）")
    total: int = Field(default=0, description="过滤后的余额行总数（不是本页条数）")
    filtered: Optional[BalanceTotals] = Field(
        default=None,
        description="**本次过滤后的末级行合计** —— 要「我这次查到的这些科目一共多少」"
                    "看这里（check 里的合计是全账簿口径，不是这个数）")
    page: int = Field(default=1, description="当前页号")
    page_size: int = Field(
        default=200,
        description="每页行数；不传时尽量一次给完（最多 200 行），超限会被夹住")
    paging: Optional[Paging] = Field(
        default=None,
        description="分页自描述：请求的页长、实际页长、**本次内联行数**、还有没有下一页。"
                    "翻页按 page_size_effective 算，不要按 returned")
    rows: list[BalanceRow] = Field(default_factory=list, description="余额行")
    check: BalanceCheck = Field(description="试算平衡结果")
    totals_scope: str = Field(
        default="leaf",
        description="check 里的合计按哪个口径算的：leaf 只算末级科目（恒定，不随 subject_scope 变）/ all 含父科目")
    group_by_period: bool = Field(
        default=False,
        description="有没有按期间展开（group_by_period=true 时 period_rows 才有内容）")
    period_rows: list[PeriodBalanceRow] = Field(
        default_factory=list,
        description="**逐期**余额行（每个科目每一期一行）。"
                    "回答「这个科目每个月进出多少」不用再按 12 次单期查询拼")
    period_total: int = Field(
        default=0, description="逐期行的总数（period_rows 的条数上限由服务端把住）")
    table: Optional[str] = Field(
        default=None,
        description="紧凑表（format=tsv 时才有）：制表符分隔，首行是列名，"
                    "列由 fields 指定；这时 rows 为空，total 仍是全部行数")
    period_table: Optional[str] = Field(
        default=None,
        description="**逐期行的紧凑表**（format=tsv 且 group_by_period=true 时才有，"
                    "这时 period_rows 为空）：制表符分隔，首行是列名。"
                    "逐期行是余额表里最占体积的一块，只把余额行进 table 等于没省")
    rows_compressed: Optional[dict[str, Any]] = Field(
        default=None,
        description="**压缩后的余额行**（compress 参数生效时才有，这时 rows 为空）。"
                    "形状：{rows: {列名: 标量|等长数组}} —— 每一列要么是标量"
                    "（该列所有行相同），要么是长度=行数的数组；"
                    "**行数不变、字段不少**，读第 i 行就是 rows.opening[i]")
    period_rows_compressed: Optional[dict[str, Any]] = Field(
        default=None,
        description="**压缩后的逐期行**（compress=full 且 group_by_period=true 时才有，"
                    "这时 period_rows 为空）。形状：{rows: 列式, subject_meta: "
                    "{subject_id: {科目级恒定属性}}, zero_period_runs: "
                    "[{subject_id, from, to, months, zero_activity}], counts: "
                    "{total_rows, row_count, zero_months, subjects, check}}。"
                    "**counts.check 是行数守恒核对**（row_count + zero_months "
                    "== total_rows）；科目级属性从 subject_meta 取，"
                    "余额方向 side 会随期变、不在科目表里")
    books: Optional[list[BalanceBook]] = Field(
        default=None,
        description="传 book_ids 时的附加账套结果（逐本独立，不做跨账套合计）；单账套调用时不输出")

    @model_serializer(mode="wrap")
    def _omit_empty_period_rows(self, handler):
        """没按期间展开时不输出逐期那一组键；单账套时不输出 books 键。"""
        data = handler(self)
        if not data.get("period_rows") and not data.get("period_rows_compressed"):
            data.pop("period_rows", None)
            data.pop("period_total", None)
            if not data.get("group_by_period"):
                data.pop("group_by_period", None)
        if data.get("table") is None:
            data.pop("table", None)
        # **压缩块与紧凑表块**：没有就整个键省掉，别留一堆 null。
        for key in ("period_table", "rows_compressed", "period_rows_compressed"):
            if data.get(key) is None:
                data.pop(key, None)
        if data.get("from_period") is None:
            data.pop("from_period", None)
        if data.get("books") is None:
            data.pop("books", None)
        return data


class MonthlyDetailRow(_Row):
    """月度明细表的一行：某月某张凭证在某个末级科目上的那一条分录。"""

    voucher_id: Optional[int] = Field(default=None, description="凭证 id（便于直接联查凭证或核对关联）")
    subject_id: int = Field(description="科目 id")
    subject_code: str = Field(description="科目编码")
    subject_name: str = Field(description="科目名")
    date: str = Field(description="凭证日期（YYYY-MM-DD）")
    voucher_no: str = Field(description="凭证号")
    status: str = Field(description="状态：POSTED 已记账 / UNPOSTED 未记账")
    summary: str = Field(description="分录摘要")
    debit: Union[str, float] = Field(
        description="借方金额（贷方分录为 0；红字为负数）")
    credit: Union[str, float] = Field(
        description="贷方金额（借方分录为 0；红字为负数）")


class MonthlySubjectTotal(_Row):
    """一个末级科目在这个期间里的合计。

    **覆盖全部命中分录，不受分页影响** —— 明细表自带合计行，调用方不用
    翻页自己加总（122 条分录翻 3 页手加，错没人兜底）。
    """

    subject_id: int = Field(description="科目 id（小计行的 subject_id 为 0）")
    subject_code: str = Field(description="科目编码（小计行是父级编码）")
    subject_name: str = Field(description="科目名")
    entries: int = Field(default=0, description="该科目的命中分录条数")
    debit: Union[str, float] = Field(
        description="借方合计（贷方分录为 0；红字为负数）")
    credit: Union[str, float] = Field(
        description="贷方合计（借方分录为 0；红字为负数）")
    is_subtotal: bool = Field(
        default=False,
        description="True 表示这是**父级科目的小计**（本期末级科目按父级归拢后的合计），"
                    "False 表示这是一个末级科目自己的合计")
    level: int = Field(
        default=1,
        description="科目级次：末级科目按它在科目表里的层级填；小计行填父级的层级")


class MonthlyDetailResult(McpResult):
    """``monthly_detail`` 的出参：按科目分组的当月凭证明细。"""

    coverage: Optional[Coverage] = Field(
        default=None, description="本次统计实际覆盖了多少凭证")
    carry_forward_excluded: bool = Field(
        default=True,
        description="**本工具默认剔除损益结转分录**（与 ledger_balance / search_vouchers / render_report 默认**含**结转相反 —— 它们要显式传 exclude_carry_forward=true 才是同一口径）。看这个字段就知道这次的数是结转前还是结转后")

    book_id: int = Field(description="账套 id")
    year: int = Field(description="该期间所属年度")
    period: str = Field(description="期间（YYYY-MM）")
    code_prefix: Optional[str] = Field(
        default=None, description="本次按编码前缀取的科目；用 subject_ids 时为 null")
    subject_count: int = Field(default=0, description="本次覆盖的末级科目个数")
    subject_totals: list[MonthlySubjectTotal] = Field(
        default_factory=list,
        description="**逐科目合计**（覆盖全部命中分录，不受分页影响）。"
                    "明细表自带合计行，不用自己翻页加总；"
                    "**含父级科目的小计行**（is_subtotal=true）—— "
                    "「主营业务收入这个月多少」直接读小计行，"
                    "别把末级行与小计行再一起加（同一笔钱会数两遍）")
    total: int = Field(default=0, description="命中分录条数（不是本页条数）")
    page: int = Field(default=1, description="当前页号")
    page_size: int = Field(
        default=50, description="每页条数（不传时 50）；超限会被夹住")
    paging: Optional[Paging] = Field(
        default=None,
        description="分页自描述：请求的页长、实际页长、**本次内联行数**、还有没有下一页。"
                    "翻页按 page_size_effective 算，不要按 returned")
    rows: list[MonthlyDetailRow] = Field(default_factory=list, description="明细行")


# --------------------------------------------------------------------- 提案类


class ProposalOperationRow(_Row):
    """提案里的**一个动作**。

    ``before`` 是修改前的原值（新增时为 null —— 「尚不存在」不能画成空白），
    ``after`` 是拟保存的值。**两者都由服务端从库里读出来生成**，agent 不能
    自报「修改前」。
    """

    action: str = Field(default="", description="动作：create_voucher 新增 / update_voucher 修改 / "
                                                "delete_voucher / create_subject / rename_subject / "
                                                "recode_subject / delete_subject / post_vouchers / "
                                                "unpost_vouchers / organize_vouchers / "
                                                "carry_forward_profit / close_period / unclose_period")
    voucher_id: Optional[int] = Field(default=None, description="修改/删除凭证时是原凭证 id；其余为 null")
    before: Optional[dict[str, Any]] = Field(
        default=None, description="动作前的完整业务快照（新增时为 null）")
    after: Optional[dict[str, Any]] = Field(
        default=None, description="拟执行的完整业务快照（**尚未保存**）")
    impact: Optional[dict[str, Any]] = Field(
        default=None, description="该动作的完整影响范围（释放的占用、号段变化、期间链等）")


class ProposalView(_Row):
    """一张提案。

    **这不是一张凭证。** 它是「想改什么」的冻结快照 —— 要身份验证的动作，
    业务数据在用户本人于网页上确认之前**一个数都不会变**。
    **例外是 AI 直接执行的动作**（``executed_directly=true``）：那些动作
    免身份验证，调用即落库，**没有等任何人确认**。
    """

    id: str = Field(default="", description="提案号（高熵随机串，只用于定位，不是授权凭证）")
    book_id: int = Field(default=0, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    company_name: str = Field(
        default="", description="公司主体名（与账套名不同：一本账挂在某个公司名下）")
    period_code: str = Field(
        default="", description="提案范围：单月为 YYYY-MM；年度提案为 YYYY；纯科目提案为空")
    periods: list[str] = Field(
        default_factory=list,
        description="实际覆盖的期间（YYYY-MM，按先后排）。年度提案只列真正有动作的月份")
    format_version: int = Field(
        default=1, description="提案格式：1 = 首期凭证提案（确认后保存的是未记账凭证）；"
                                "2 = 第二阶段账务变更（记账/结转/结账等，可能已直接执行）")
    action_family: Optional[str] = Field(
        default=None, description="动作族：VOUCHER_EDIT / VOUCHER_DELETE / SUBJECT / "
                                  "VOUCHER_STATUS / ORGANIZE / CARRY_FORWARD / PERIOD_STATUS")
    requires_password: bool = Field(
        default=True, description="本次确认是否需要复核当前密码（由服务端计算，调用方不能指定）")
    password_reason: str = Field(
        default="", description="为什么需要/不需要复核密码（简短原因，绑定预览摘要）")
    token_name: str = Field(default="", description="来源 MCP 密钥名")
    status: str = Field(default="", description="提案状态：PENDING 待审核 / APPLIED 已执行 / "
                                                 "REJECTED 已驳回 / STALE 已失效 / EXPIRED 已过期 / "
                                                 "REVOKED 已撤销")
    can_confirm: bool = Field(default=False, description="此刻是否可以确认执行")
    blocked_reason: Optional[str] = Field(
        default=None, description="不能确认的原因（可确认时为 null）")
    preview_digest: str = Field(default="", description="预览摘要（确认时必须原样回传）")
    review_url: Optional[str] = Field(
        default=None, description="审核链接（**只定位，不授权**；要本人登录后复核密码才能执行）。"
                                  "AI 直接执行的动作没有链接（null）")
    executed_directly: bool = Field(
        default=False, description="这一份是否由 AI 直接执行（服务端判定免身份验证，"
                                   "没有等人确认就落库了）")
    created_at: Optional[str] = Field(default=None, description="创建时刻")
    expires_at: Optional[str] = Field(default=None, description="过期时刻（到期后不可执行）")
    reason: str = Field(default="", description="AI 提供的变更依据（**非系统校验结论**）")
    operations: list[ProposalOperationRow] = Field(
        default_factory=list, description="这张提案包含的动作")
    operations_truncated: int = Field(
        default=0, description="动作列表被省略的条数（大提案只内联前若干条，"
                               "完整对照请打开 review_url）")
    result: list[dict[str, Any]] = Field(
        default_factory=list, description="执行回执里的凭证快照（未执行时为空）")
    result_truncated: int = Field(
        default=0, description="执行回执被省略的条数（大提案只内联前若干条）")
    error: Optional[dict[str, Any]] = Field(
        default=None, description="提案自身的结构化错误（未出错时为 null）")
    similar_proposals: list[dict[str, Any]] = Field(
        default_factory=list, description="同账套内容相近的其它提案摘要（供用户分辨，不自动合并）")
    order_warnings: list[str] = Field(
        default_factory=list,
        description="日期倒序提醒（存在补录更早日期凭证时出现，提示确认后记账/结账前执行整理）")

    @model_serializer(mode="wrap")
    def _omit_optional_meta(self, handler):
        data = handler(self)
        if not data.get("order_warnings"):
            data.pop("order_warnings", None)
        return data


class ProposalSummary(_Row):
    """列表里的一张提案：**够定位、够看清状态**，不含动作与回执明细。

    摘要与详情分工：摘要回答「我提的那几张现在怎么样了」—— 定位（id、账套、
    期间）、状态（status / can_confirm / blocked_reason）、规模
    （operation_count）与出处（reason / 时间）；要看某一行的前后对照、执行
    回执与相近提案提示，带 id 查详情。

    ``can_confirm`` 在这里是**粗判**：只看状态、功能开关、令牌与账套权限。
    「冻结依赖是否已过期」（余额、引用、期间被别的操作动过）要按当前库把
    整份预览重演一遍，几十行逐张做就是几十次预演 —— 那件事交给详情与确认接口，
    也正是它俩存在的意义。
    """

    id: str = Field(default="", description="提案号（高熵随机串，只用于定位，不是授权凭证）")
    book_id: int = Field(default=0, description="账套 id")
    book_name: str = Field(default="", description="账套名")
    company_name: str = Field(default="", description="公司主体名")
    period_code: str = Field(
        default="", description="提案范围：单月为 YYYY-MM；年度提案为 YYYY；纯科目提案为空")
    periods: list[str] = Field(
        default_factory=list, description="实际覆盖的期间（YYYY-MM，按先后排）")
    action_family: Optional[str] = Field(
        default=None, description="动作族：VOUCHER_EDIT / VOUCHER_DELETE / SUBJECT / "
                                  "VOUCHER_STATUS / ORGANIZE / CARRY_FORWARD / PERIOD_STATUS")
    status: str = Field(default="", description="提案状态：PENDING / APPLIED / REJECTED / "
                                                "STALE / EXPIRED / REVOKED")
    can_confirm: bool = Field(
        default=False, description="此刻是否可以确认（**粗判**：只含状态、开关、令牌与权限，"
                                   "依赖是否过期以详情为准）")
    blocked_reason: Optional[str] = Field(
        default=None, description="不能确认的原因（可确认时省略）")
    executed_directly: bool = Field(
        default=False, description="是否由 AI 直接执行（免身份验证，没有等人确认就落库）")
    review_url: Optional[str] = Field(
        default=None, description="审核链接（只定位，不授权；直接执行的动作没有，省略）")
    created_at: Optional[str] = Field(default=None, description="创建时刻")
    expires_at: Optional[str] = Field(default=None, description="过期时刻")
    reason: str = Field(default="", description="AI 提供的变更依据（**非系统校验结论**）")
    operation_count: int = Field(default=0, description="动作总数")
    error: Optional[dict[str, Any]] = Field(
        default=None, description="提案自身的结构化错误（没出错时省略）")

    @model_serializer(mode="wrap")
    def _omit_absent(self, handler):
        data = handler(self)
        for key in ("blocked_reason", "review_url", "error"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class ProposalResult(McpResult):
    """提案工具的出参。

    **单张提案放在 ``proposal`` 里**，列表查询（不传 ``proposal_id``）放在 ``items`` 里，
    均不铺到顶层 —— 顶层 ``error`` 是**工具自己的**结构化错误回执，提案自己的失败原因在
    ``proposal.error``，两件事不能抢同一个键。
    """

    proposal: Optional[ProposalView] = Field(default=None, description="单张提案快照（列表查询时为空）")
    items: list[ProposalSummary] = Field(
        default_factory=list, description="提案列表摘要（单张查询时省略）")

    @model_serializer(mode="wrap")
    def _omit_unused_branch(self, handler):
        data = handler(self)
        if data.get("proposal") is not None and not data.get("items"):
            data.pop("items", None)
        elif data.get("proposal") is None and "items" in data:
            data.pop("proposal", None)
        return data


# --------------------------------------------------------------------- 分析类


class TrendPoint(_Row):
    """收支趋势上的一个点（一期）。"""

    period: str = Field(description="期间（YYYY-MM）")
    income: str = Field(description="本期收入（两位小数的字符串）")
    expense: str = Field(description="本期费用（两位小数的字符串）")
    net: str = Field(description="本期净额 = 收入 − 费用")
    has_vouchers: Optional[bool] = Field(
        default=None,
        description="该桶内是否存在凭证（区分「真零发生」与「尚未录账的未来/空白期」）")

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler):
        data = handler(self)
        if data.get("has_vouchers") is None:
            data.pop("has_vouchers", None)
        return data


class TrendSubjectBucket(_Row):
    """一次收支汇总里，某个**一级科目**的贡献。"""

    code: str = Field(description="一级科目编码")
    name: str = Field(description="一级科目名")
    category: str = Field(description="科目类别")
    income: str = Field(default="0.00", description="这个一级科目下的**收入**合计")
    expense: str = Field(default="0.00", description="这个一级科目下的**费用**合计")
    subject_count: int = Field(default=0, description="这个一级科目下参与汇总的末级科目个数")


class TrendTotals(_Row):
    """趋势查询整段窗口的汇总（省去调用方手工累加 12 个月）。"""

    income: str = Field(default="0.00", description="窗口收入合计")
    expense: str = Field(default="0.00", description="窗口费用合计")
    net: str = Field(default="0.00", description="窗口净额合计 = 收入 − 费用")
    subjects_included: list[TrendSubjectBucket] = Field(
        default_factory=list,
        description="**这次把哪些科目算成了收入/费用**（按一级科目拆开，含各自金额与"
                    "参与的末级科目个数）。收入/费用的判据是**末级科目的自然方向**"
                    "（贷方自然方向=收入），不是科目类别 —— 账套自定义科目表上"
                    "「电费净收益」这类名字也在这里，看得见才不会被说反")


class TrendYoy(_Row):
    """同比。

    **百分比连着基数一起给**：只有百分比，agent 无法判断 -14.57% 是从 100
    掉到 85 还是从 10000 掉到 8543 —— 转述给会计时这句话本身就有歧义。
    """

    income_change_pct: Optional[str] = Field(default=None, description="收入同比百分比（基数 <= 0 时为 null）")
    expense_change_pct: Optional[str] = Field(default=None, description="费用同比百分比（基数 <= 0 时为 null）")
    income_current: Optional[str] = Field(
        default=None, description="本年收入基数（两位小数字符串）")
    income_previous: Optional[str] = Field(
        default=None, description="上年收入基数（两位小数字符串）")
    income_delta: Optional[str] = Field(
        default=None, description="收入同比绝对差额（本年 − 上年）")
    expense_current: Optional[str] = Field(
        default=None, description="本年费用基数（两位小数字符串）")
    expense_previous: Optional[str] = Field(
        default=None, description="上年费用基数（两位小数字符串）")
    expense_delta: Optional[str] = Field(
        default=None, description="费用同比绝对差额（本年 − 上年）")
    net_current: Optional[str] = Field(
        default=None, description="本年净额（同比区间）")
    net_previous: Optional[str] = Field(
        default=None, description="上年净额（同比区间）")
    net_delta: Optional[str] = Field(
        default=None, description="净额同比绝对差额（本年 − 上年）")
    comparable_period: Optional[str] = Field(
        default=None,
        description="**可比区间建议**：本年最后一个「账已记满」的期间（YYYY-MM）。"
                    "期末还有未记账凭证时，同比区间往往含没记完的月份，"
                    "照它报会把「还没记」说成「经营下滑」")

    @model_serializer(mode="wrap")
    def _omit_unset_deltas(self, handler):
        data = handler(self)
        for key in ("income_delta", "expense_delta", "net_current", "net_previous",
                    "net_delta", "comparable_period"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class TrendBook(_Row):
    """跨账套查询里**一个附加账套**的收支趋势。

    **为什么放在 ``books[]`` 而不是把各账套的数合起来**：各账套的期间覆盖、
    科目表年度、未记账进度都可能不同，合起来要么是「未抵消汇总」（需要另一套
    口径定义），要么是一个凭空的数。这里只给逐账套的原结果，和为 null 的
    错误定位 —— 合计由调用方自己决定要不要做，本工具不给。
    """

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    status: str = Field(
        default="OK",
        description="OK 取到了 / NO_PERIOD 该账套没有这个会计年度 / "
                    "NO_CHART 有期间但该年没有可参与损益汇总的科目（**未知，不是 0**） / "
                    "ERROR 取数失败")
    year: int = Field(description="会计年度（所有账套同一个）")
    coverage: Optional[Coverage] = Field(
        default=None, description="**这本账**的记账覆盖度")
    series: list[TrendPoint] = Field(
        default_factory=list, description="这本账自己的逐期收支；status 不是 OK 时为空")
    yoy: Optional[TrendYoy] = Field(
        default=None, description="这本账自己的同比（判据与锚点账套完全一样）")
    yoy_basis: Optional[str] = Field(
        default=None, description="这本账同比比较的两段区间")
    incomplete_periods: list[TrendIncompletePeriod] = Field(
        default_factory=list,
        description="**这本账里账还没记完的期间**（还压着未记账凭证的期）")
    notes: list[str] = Field(
        default_factory=list, description="**只对这本账有效**的口径说明")
    error: Optional[dict[str, Any]] = Field(
        default=None, description="status 不是 OK 时的 {code, message}")


class TrendIncompletePeriod(_Row):
    """一个**还没记完**的期间。"""

    period: str = Field(description="期间（YYYY-MM）")
    vouchers: int = Field(default=0, description="该期凭证总数")
    posted: int = Field(default=0, description="其中已记账的")
    unposted: int = Field(default=0, description="其中未记账的（>0 即没记完）")
    locked: bool = Field(default=False, description="是否已结账")


class IncomeExpenseTrendResult(McpResult):
    """``income_expense_trend`` 的出参：收支趋势（报表口径）。"""

    coverage: Optional[Coverage] = Field(
        default=None, description="本次统计实际覆盖了多少凭证（解决「静默零值」）")

    book_id: Optional[int] = Field(default=None, description="锚点账套 id")
    book_name: Optional[str] = Field(default=None, description="锚点账套名")
    year: int = Field(description="会计年度")
    totals: Optional[TrendTotals] = Field(
        default=None, description="该年度查询窗口的收支与净额汇总")
    series: list[TrendPoint] = Field(default_factory=list, description="逐期收支")
    yoy: Optional[TrendYoy] = Field(
        default=None,
        description="与上一年的同比。为 null 表示这次**有意不给数字**"
                    "（基期没有损益、或本年还没记完账会让同比变成假的 -100%），"
                    "原因写在 notes 里 —— 不要把 null 读成「没有变化」")
    yoy_basis: Optional[str] = Field(
        default=None,
        description="同比比较的两段区间，如「2026-01~2026-09 vs 2025-01~2025-09」。"
                    "**同比只比同月区间**（本年有数的那几个月 vs 上一年同样的几个月），"
                    "不是拿 9 个月比 12 个月；连区间都算不出来时为 null"
                    "（此时 yoy 一定也是 null）；区间算得出来但本次没给数字时仍然给出，"
                    "那是「本应比较」的区间")
    carry_forward_excluded: bool = Field(
        description="是否已排除结转凭证（报表口径恒为真）")
    incomplete_periods: list[TrendIncompletePeriod] = Field(
        default_factory=list,
        description="**本期里账还没记完的期间**（还压着未记账凭证的期）。"
                    "这些月份的数会随记账变化 —— 「今年每个月多少」"
                    "答到最后一个记满的月为止，别把未记满的月当成 0")
    books: list[TrendBook] = Field(
        default_factory=list,
        description="传了 book_ids 时的**附加账套**逐本结果（锚点账套就是上面这些"
                    "顶层字段，不在这个数组里）。每本的口径说明只对那一本有效；"
                    "本工具**不给跨账套合计**，不要自行相加当集团数。"
                    "没传 book_ids（或去重后只剩锚点）时这个键不出现")

    @model_serializer(mode="wrap")
    def _omit_cross_book(self, handler):
        """没传 ``book_ids`` 时省略 books；未设的可选汇总字段不输出 null。"""
        data = handler(self)
        if not data.get("books"):
            data.pop("books", None)
        for key in ("book_id", "book_name", "totals"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class ReportTemplateRef(_Row):
    """报表模板。"""

    id: int = Field(description="模板 id")
    code: str = Field(description="模板编码，如 INCOME_SHEET")
    name: str = Field(description="模板名")
    type: str = Field(description="报表类型")
    builtin: bool = Field(description="是否内置基线")


class ReportPeriod(_Row):
    """报表所属期间。"""

    id: int = Field(description="期间 id")
    code: str = Field(description="期间（YYYY-MM）")
    year: int = Field(description="会计年度")
    month: int = Field(description="月份")
    locked: bool = Field(description="是否已结账")


class ReportColumn(_Row):
    """报表的一列。**列信息在顶层声明一次**，行里的单元格不再重复它。"""

    col_no: int = Field(description="列号")
    label: str = Field(description="列名")
    kind: str = Field(description="取数口径，如 YTD_AMOUNT 本年累计")
    hidden: bool = Field(default=False, description="该列是否隐藏")
    side: Optional[str] = Field(
        default=None,
        description="双栏表（资产负债表）里这一列属于哪一栏：LEFT 资产侧 / "
                    "RIGHT 负债和所有者权益侧；单栏表为 null")


class ReportCell(_Row):
    """报表的一个单元格。

    **列名与列口径不在这里重复** —— 它们在顶层 ``columns[]`` 里声明一次，
    单元格只带列号与值。资产负债表是 33 行 × 8 列，逐格重复一遍列名与口径
    会让一次返回胖上好几倍，而那些字对 agent 没有任何新信息。
    """

    col_no: int = Field(description="列号（对着顶层 columns[] 查列名与口径）")
    formula: Optional[str] = Field(
        default=None, description="该格的公式；只有 include_formula=true 时返回")
    value: Optional[str] = Field(default=None, description="算出来的值（两位小数的字符串）")
    error: Optional[str] = Field(default=None, description="该格的报错（若有）")

    @model_serializer(mode="wrap")
    def _omit_empty_formula(self, handler):
        """没有公式或正常无报错时**不输出空键**，减少单元格 JSON 冗余。"""
        data = handler(self)
        if data.get("formula") is None:
            data.pop("formula", None)
        if data.get("error") is None and data.get("value") is not None:
            data.pop("error", None)
        return data


class ReportRow(_Row):
    """报表的一行。"""

    row_no: int = Field(description="行号")
    label: str = Field(description="行标题（双栏表里是左栏那一侧的行名）")
    right_label: str = Field(
        default="",
        description="右半侧的行名（资产负债表「负债和所有者权益」那一栏的项目名）；"
                    "单栏表为空串")
    indent: int = Field(description="缩进层级")
    bold: bool = Field(description="是否加粗")
    hidden: bool = Field(description="是否隐藏")
    cells: list[ReportCell] = Field(default_factory=list, description="各列的取值")


class ReportNotice(_Row):
    """报表求值器给出的**一条提示**。

    **必须是一个模型，不能是 ``str``。** 求值器给的是结构化的提示
    （``code`` / ``level`` / ``text``；结转口径的提示还带 ``cols`` 与
    ``amount``），出参模型却写成 ``list[str]`` —— 于是**只要被渲染的期间
    自己含有已记账的结转凭证**，提示列表就非空，出参校验当场失败
    （``Input should be a valid string``），整张报表渲染不出来。

    这条坑的代价特别大：失败发生在**最后一步**（拼出参），
    报表本身已经算完了，而错误又被 MCP 的协议层翻成 ``-32602`` ——
    调用方看到的只是「结构不匹配」，看不到「提示不是字符串」。
    """

    code: str = Field(description="提示的机器可读标识，如 CARRY_FORWARD_EXCLUDED")
    level: str = Field(description="级别：info / warning")
    text: str = Field(description="提示正文（人话，可直接展示）")
    cols: list[int] = Field(
        default_factory=list, description="这条提示涉及的列号（1 基）")
    codes: list[str] = Field(
        default_factory=list, description="这条提示涉及的科目编码（模板缺科目时列出）")
    amount: Optional[str] = Field(
        default=None, description="涉及的金额（两位小数的字符串）")


class ReportChecks(_Row):
    """报表的**质量校验**结果。

    **为什么要单独一块。** 报表最大的风险不是「报错」，是**算出一张看起来
    完全正常、结论却是错的表**：模板引用的科目在这本账里不存在（公式按 0
    计算）、资产总计与负债和所有者权益总计对不上、利润表净利润与同口径的
    收支趋势对不上。这三件事以前只以一条 warning 的形式混在 ``notices[]``
    里，而 ``errors`` 是空的 —— 不看 notices 的人会把错数当结论用。

    所以校验结果**提到顶层**：每条都带机器可读的判据与差额数字，
    agent 不用去翻公式就能判断这张表能不能用。
    """

    balanced: Optional[bool] = Field(
        default=None,
        description="资产负债表是否平（资产总计 = 负债和所有者权益总计）；"
                    "模板没有平衡校验行时为 null")
    difference: Optional[str] = Field(
        default=None,
        description="资产总计 − 负债和所有者权益总计（两位小数的字符串）")
    difference_reason: Optional[str] = Field(
        default=None,
        description="差额的成因（如「未结转损益」）；无成因或未校验时为 null")
    missing_subject_codes: list[str] = Field(
        default_factory=list,
        description="模板引用了、但本科目表里没有的科目编码（引用它们的公式按 0 计算）")
    incompatible_subject_codes: list[str] = Field(
        default_factory=list,
        description="模板引用了、但科目类别与模板用法矛盾的编码"
                    "（同码不同义：报表会静默取到另一个科目的数）")
    profit_difference: Optional[str] = Field(
        default=None,
        description="利润表净利润 − 同口径收支趋势净额（两位小数的字符串）；"
                    "**0.00 表示两个工具互验一致**（不是「利润是 0」）；"
                    "不相等说明这份利润表没有覆盖本账的全部损益科目")
    profit_vs_trend_difference: Optional[str] = Field(
        default=None,
        description="与 profit_difference 同一个值（别名：名字里点明是「与趋势的差」，"
                    "免得被读成「利润差额」或「未勾稽差异」）")
    profit_vs_trend_ok: Optional[bool] = Field(
        default=None,
        description="利润表与同口径收支趋势是否一致（差额为 0 即一致）")
    uncovered_subject_codes: list[str] = Field(
        default_factory=list,
        description="**本科目表里有、但这张模板没画到的损益科目编码**"
                    "（本年累计有发生额的那些）。模板没画到的科目不进这张表，"
                    "利润表的净利润就会少一块 —— 光看差额不知道少在哪")
    uncovered_net_effect: Optional[str] = Field(
        default=None,
        description="上面这些未覆盖科目对净利润的**合计影响**（收入为正、费用为负）。"
                    "它与 profit_vs_trend_difference 一致时，差额已被完全解释清楚")


class ReportBook(_Row):
    """跨账套查询里**一个附加账套**的报表（**独立渲染，不与别的账套合并**）。

    **为什么不合并金额**：报表行不是可以按行名安全相加的东西 —— 各账套的
    模板、科目映射、隐藏行、公式与 ``quality`` 都可能不同，同名行未必同义。
    这里只给每本账自己那张表，质量校验也逐本做、逐本报。
    """

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    status: str = Field(
        default="OK",
        description="OK 通过全部校验 / DEGRADED 质量校验没过（数字可能不对，"
                    "仅在 allow_degraded=true 时才会有行）/ "
                    "NO_PERIOD 该账套没有这个期间 / NO_TEMPLATE 该账套没有这个内置模板 / "
                    "ERROR 渲染失败")
    template: Optional[ReportTemplateRef] = Field(
        default=None, description="这本账实际使用的模板（跨账套时是**内置基线**）")
    period: Optional[ReportPeriod] = Field(default=None, description="这本账的期间")
    quality: Optional[str] = Field(
        default=None, description="这条报表自己的质量：OK / DEGRADED")
    checks: Optional[ReportChecks] = Field(
        default=None, description="这条报表自己的质量校验明细")
    columns: list[ReportColumn] = Field(
        default_factory=list, description="列定义（每本账自己声明一次）")
    rows: list[ReportRow] = Field(default_factory=list, description="报表行")
    coverage: Optional[Coverage] = Field(
        default=None, description="这本账自己的记账覆盖度")
    carry_forward_excluded: bool = Field(
        default=True, description="是否已排除结转凭证")
    carry_forward_period_amount: Optional[str] = Field(
        default=None, description="本期结转凭证金额")
    notices: list[ReportNotice] = Field(default_factory=list, description="求值器提示")
    errors: list[str] = Field(default_factory=list, description="报表级报错")
    uncovered_subjects: list[UncoveredSubject] = Field(
        default_factory=list,
        description="**这本账有、这张模板没画到的损益科目**（本年累计有发生额的）。"
                    "为空表示模板覆盖了全部有数的损益科目")
    notes: list[str] = Field(
        default_factory=list, description="**只对这本账有效**的口径说明")
    error: Optional[dict[str, Any]] = Field(
        default=None, description="status 不是 OK 时的 {code, message}")


class UncoveredSubject(_Row):
    """**这本账有、但这张报表模板没画到**的损益科目。

    **为什么要点名。** 内置利润表按固定科目编码取数；本账科目表里多出一对
    「台购」科目时，模板照样算得出一张完整的表，只是净利润少了一块 ——
    差额从哪来，调用方自己查要翻三轮（实测老街珠宝那本账就差在
    「主营业务收入台购 9,820.00 / 主营业务成本台购 8,872.82」上）。
    这里直接把科目与金额给出来，差额当场就能解释掉。
    """

    code: str = Field(description="科目编码")
    name: str = Field(description="科目名")
    category: str = Field(
        description="科目类别英文码：ASSET / LIABILITY / EQUITY / COST / PROFIT")
    ytd_amount: str = Field(
        default="0.00",
        description="该科目（或其子树）**本年累计**发生额（两位小数字符串；"
                    "收入类取贷方净额、费用类取借方净额，都是正数）")
    net_effect: str = Field(
        default="0.00",
        description="它对**净利润**的影响（收入为正、费用为负）。"
                    "把它加到报表净利润上，应当与收支趋势的净额对得上")
    children: int = Field(default=0, description="该科目下面有多少个末级科目")


class RenderReportResult(McpResult):
    """``render_report`` 的出参：渲染一张报表。"""

    coverage: Optional[Coverage] = Field(
        default=None, description="本次统计实际覆盖了多少凭证（解决「静默零值」）")

    book_id: Optional[int] = Field(default=None, description="锚点账套 id")
    book_name: Optional[str] = Field(default=None, description="锚点账套名")
    template: ReportTemplateRef = Field(description="模板信息")
    period: ReportPeriod = Field(description="报表所属期间")
    quality: Optional[str] = Field(
        default=None,
        description="报表质量：OK 通过全部校验 / DEGRADED 有校验没过，"
                    "**数字可能不完整或不对**（默认不返回行数据）。"
                    "质量闸拦下（constraint_violation）时顶层也是 DEGRADED、"
                    "checks 里是原因，与 error.detail 一致；其他错误为 null —— "
                    "那张表压根没渲染出来")
    checks: ReportChecks = Field(
        default_factory=ReportChecks, description="质量校验明细")
    columns: list[ReportColumn] = Field(
        default_factory=list,
        description="列定义（**声明一次**）；行里的单元格只带列号与值")
    rows: list[ReportRow] = Field(default_factory=list, description="报表行")
    carry_forward_excluded: bool = Field(description="是否已排除结转凭证")
    carry_forward_period_amount: Optional[str] = Field(
        default=None, description="本期结转凭证金额")
    notices: list[ReportNotice] = Field(default_factory=list, description="提示")
    errors: list[str] = Field(default_factory=list, description="报表级报错")
    include_unposted: bool = Field(
        default=True,
        description="本次取数是否包含**未记账**凭证（默认含 —— 当期通常还没"
                    "结账；false＝只含已记账）")
    caliber_label: str = Field(
        default="",
        description="**这张表是什么口径**（直接读它，不要自己推）：草稿口径（含"
                    "未记账凭证，不能当定稿）／已记账口径。含未记账时表里的数会"
                    "随未记账凭证变化 —— 要对外报送请先传 include_unposted=false"
                    "或等这些凭证记账后重取")
    uncovered_subjects: list[UncoveredSubject] = Field(
        default_factory=list,
        description="**这本账有、这张模板没画到的损益科目**（本年累计有发生额的）。"
                    "为空表示模板覆盖了全部有数的损益科目；不为空时，"
                    "这些科目的金额**没有进这张表**，净利润会少掉一块")
    books: list[ReportBook] = Field(
        default_factory=list,
        description="传了 book_ids 时**附加账套**逐本渲染的独立报表（锚点账套就是"
                    "上面这些顶层字段，不在这个数组里）。各账套的表**没有合并**，"
                    "行不能相加；每本的口径说明只对那一本有效。"
                    "没传 book_ids（或去重后只剩锚点）时这个键不出现")

    @model_serializer(mode="wrap")
    def _omit_cross_book(self, handler):
        """没传 ``book_ids`` 时省略 books；未设的可选汇总字段不输出 null。"""
        data = handler(self)
        if not data.get("books"):
            data.pop("books", None)
        for key in ("book_id", "book_name", "totals"):
            if data.get(key) is None:
                data.pop(key, None)
        return data


# --------------------------------------------------------------------- 资金线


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
        description="银行流水处理状态：OPEN 待处理 / POSTED 已关联凭证（不代表凭证已记账）/ "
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
                    "银行交易 id 判定；撤销过的组不算有效）。与两侧余额是否相等、"
                    "关联凭证是否记账都无关；false 只说明此刻不在任何有效组里，"
                    "不等于从未核对过。普通账户不输出这个字段。")
    matched_voucher_id: Optional[int] = Field(
        default=None,
        description="已经关联的凭证 id；未关联为 null。**共享卡不输出这组字段** —— "
                    "共用一张卡的多本账各自关联凭证，单值装不下，"
                    "关联关系用 get_shared_card_voucher_links 查")
    matched_voucher_status: Optional[str] = Field(
        default=None,
        description="**关联凭证的记账状态**（POSTED 已记账 / UNPOSTED 未记账）。"
                    "本行的 status=POSTED 只说明「已关联凭证」，那张凭证记没记账"
                    "是另一件事 —— 两个字段同名异义，别读反")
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
    posted: bool = Field(default=False, description="是否已记账")
    voucher_status: str = Field(default="", description="凭证状态")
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
                    "撤销过的组不算有效）。与两侧余额是否相等、凭证是否记账都无关；"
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
    voucher_status: str = Field(default="", description="凭证状态：POSTED=已记账 / UNPOSTED=未记账")
    posted: bool = Field(default=False, description="凭证是否已记账；与这条关联成不成立无关")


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


class LedgerPeriodRow(_Row):
    """普通账户/末级科目明细账的逐期汇总行（模型化，使大结果截断时也能裁剪 ``periods``）。"""

    month: str = Field(description="会计期间 YYYY-MM")
    opening: str = Field(description="期初余额（元，带符号：借正贷负）")
    debit: str = Field(description="本期借方发生额（元）")
    credit: str = Field(description="本期贷方发生额（元）")
    closing: str = Field(description="期末余额（元，带符号：借正贷负）")
    count: int = Field(default=0, description="本期分录笔数")
    zero_activity: bool = Field(
        default=False,
        description="**这一期该科目一条分录都没有**（判据是真实分录条数 count==0，"
                    "不是净发生额 —— 红字冲销可能净额为零但有分录）。"
                    "true 说明「这期没有业务」，**不等于**「这期没记账」—— "
                    "期数够不够要看 list_periods")


class AccountLedgerRow(SharedCardLedgerRow):
    """普通账户账面侧的一笔分录。**字段与共享卡账面侧同一套**。

    同一个字段在两种资金卡上是同一个口径 —— 只有两处不同，而且都是「这个词
    在普通账户上不适用」，不是另立一份：

    * ``id``：宿主的明细账不暴露分录主键，恒为 ``null``（默认序列化时省略，避免每行空占位）；
    * ``reconciled``：普通账户没有人工核对组（那是共享卡对账的模型），
      恒为 ``false``。
    """

    id: Optional[int] = Field(
        default=None,
        description="分录 id；普通账户的账面线来自宿主明细账，那里不暴露分录主键，恒为 null（序列化时省略）")
    book_balance: Optional[str] = Field(
        default=None,
        description="该笔之后本账该科目的余额（元，**带符号**：借正贷负）")
    aggregate_balance: Optional[str] = Field(
        default=None,
        description="该笔之后各账套加总的余额；普通账户只有一个账套，与 book_balance 相同")
    reconciled: bool = Field(
        default=False,
        description="这一笔**是否在有效的人工核对组里**。普通账户没有人工核对组"
                    "（那是共享卡对账的模型），所以恒为 false —— 它只说明"
                    "此刻不在任何有效组里，与两侧余额是否相等、凭证是否记账都无关，"
                    "也不等于从未核对过。")

    @model_serializer(mode="wrap")
    def _omit_optional_fields(self, handler):
        data = handler(self)
        for key in (
            "id",
            "filtered_balance",
            "counterparty_cash",
            "counterparty_subjects",
            "counterparty_cash_ambiguous",
        ):
            if data.get(key) is None:
                data.pop(key, None)
        return data


class AccountLedgerLineResult(McpResult):
    """``get_account_ledger_line`` 的出参：普通账户/任意末级科目的账面侧明细账。"""

    coverage: Optional[Coverage] = Field(
        default=None,
        description="本次统计实际覆盖了多少凭证。**有它才分得清「没有账面分录」"
                    "与「有草稿但被口径排除」**（传 include_unposted=false 时看它）")

    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    subject: SubjectRow = Field(description="这个账户对应的科目")
    bank_available: bool = Field(
        default=False,
        description="银行侧有没有可读的流水（这个账户导入过、并解析出流水行的"
                    "对账单）；false = 银行侧是空的，只有账面这一本")
    from_period: str = Field(description="实际查询起始期间 YYYY-MM")
    to_period: str = Field(description="实际查询结束期间 YYYY-MM")
    periods_mode: str = Field(
        default="nonempty",
        description="periods 实际生效的输出模式：nonempty（仅含发生额或分录的期间）/ full（全量逐月）/ none（不输出）")
    periods_total: Optional[int] = Field(
        default=None,
        description="查询区间内原有的总期间数（仅当 periods 被精简或省略时输出）")
    periods: list[LedgerPeriodRow] = Field(
        default_factory=list,
        description="逐期的 {month, opening, debit, credit, closing, count, "
                    "zero_activity}；金额**带符号**（借正贷负）；"
                    "按 periods_mode 精简或省略")
    rows_compressed: Optional[dict[str, Any]] = Field(
        default=None,
        description="**压缩后的分录行**（compress 参数生效时才有，这时 rows 为空）。"
                    "形状：{rows: {列名: 标量|等长数组}} —— 行数不变、字段不少")
    periods_compressed: Optional[dict[str, Any]] = Field(
        default=None,
        description="**压缩后的逐期行**（compress=full 且 periods_mode 生效时才有，"
                    "这时 periods 为空）。形状同 rows_compressed，另带 counts "
                    "（行数守恒核对数）")
    summary: dict[str, Any] = Field(
        default_factory=dict,
        description="全范围合计 {opening, debit, credit, closing, closing_abs, entry_count, side}（始终为该科目全口径，不随 keyword 缩窄；closing 带符号借正贷负，closing_abs 为非负绝对值）")
    filtered_summary: Optional[dict[str, Any]] = Field(
        default=None,
        description="传入 keyword 按分录摘要筛选时，命中分录的借/贷/净额小计"
                    "（{keyword, tokens, entry_count, debit, credit, net, abs_net, side}）")
    rows: list[AccountLedgerRow] = Field(default_factory=list, description="当前页账面分录")
    table: Optional[str] = Field(
        default=None,
        description="紧凑表（format=tsv 时才有）：制表符分隔，首行是列名，列由 fields 指定；"
                    "这时 rows 为空，total 仍是全部笔数")
    page: int = Field(default=1, description="当前页")
    page_size: int = Field(default=0, description="每页条数")
    paging: Optional[Paging] = Field(
        default=None,
        description="分页自描述：请求的页长、实际页长、**本次内联行数**、还有没有下一页。"
                    "翻页按 page_size_effective 算，不要按 returned")
    total: int = Field(default=0, description="范围内账面分录总笔数（传 keyword 时为命中笔数，不受分页影响）")
    selected_fields: Optional[list[str]] = Field(
        default=None, exclude=True,
        description="内部裁剪列清单（仅在 format=json 且传入 fields 时用于投影 rows 键）")

    @model_serializer(mode="wrap")
    def _omit_empty_and_project_rows(self, handler):
        data = handler(self)
        for key in ("filtered_summary", "table", "periods_total",
                     "rows_compressed", "periods_compressed"):
            if data.get(key) is None:
                data.pop(key, None)
        if self.selected_fields and isinstance(data.get("rows"), list):
            cols = self.selected_fields
            data["rows"] = [
                {k: row.get(k) for k in cols}
                for row in data["rows"]
            ]
        return data


# --------------------------------------------------------------------- 报表设计
#
# 「渲染态」（上面那批 ReportXxx）与「**设计态**」（下面这批 DesignXxx）是两回事：
# 渲染态给的是**算出来的数**（报表页看到的），设计态给的是**这张表怎么算**
# （行、列、公式）。MCP 要改的是后者。


class DesignTemplate(_Row):
    """报表模板（设计态）。"""

    id: int = Field(description="模板 id（**账套内**编号，跨账套无意义）")
    code: str = Field(description="模板编码（稳定标识：内置表是 BALANCE_SHEET / "
                                   "INCOME_SHEET，自建表是 CUSTOM_xxxxxxxxxx）")
    name: str = Field(description="模板名（报表清单、打印抬头、导出文件名都用它）")
    type: str = Field(description="模板类型：BALANCE_SHEET / INCOME_SHEET / CUSTOM"
                                   "（是不是内置原版看 is_builtin，不看这里）")
    remark: str = Field(default="", description="备注")
    is_builtin: bool = Field(description="是不是系统内置的**原版**"
                                    "（所有账套共看的那一份）")
    book_id: Optional[int] = Field(default=None, description="归属账套；"
                                                     "内置原版为 null")


class DesignRow(_Row):
    """设计态的一行。"""

    row_no: int = Field(description="行号（公式里引用的就是这个号）")
    label: str = Field(description="项目名（**印在报表上给人看的**）")
    indent: int = Field(default=0, description="缩进层级")
    bold: bool = Field(default=False, description="是否加粗")
    hidden: bool = Field(default=False, description="是否隐藏（不打印）")
    style: dict[str, Any] = Field(
        default_factory=dict,
        description="行的样式。**双栏表（资产负债表）的右栏项目名、行次、缩进"
                    "就存在这里**（label_right / kind_left / kind_right / "
                    "indent_right / bold_right / line_left / line_right / "
                    "source_row_no）—— 只看 label 会以为右栏是空的")

    @model_serializer(mode="wrap")
    def _omit_default_flags(self, handler):
        """``bold`` / ``hidden`` 为默认的 ``False`` 时不印出来。

        **为什么省。** 实测内置资产负债表 33 行里 ``bold`` 全部是 ``false``、
        ``hidden`` 32/33 是 ``false`` —— 这两个键逐行重复 33 遍，是这张
        返回体里最没信息量的一部分。默认就是「不加粗、不隐藏」，不印等于
        同一个意思。

        **为什么省掉不改变语义。** 写路径是**逐键合并**（``style_merge=True``，
        见 ``reports/design.py::update_row``）：回传时没给的键保持原值，只有
        显式给 ``null`` 才是删键。所以 agent 读到一份省掉默认键的结构、再原样
        回传，库里一个字节都不会变。真为 ``true`` 的行照旧印出来。

        **``structure_digest`` 不受影响** —— 指纹按完整结构算（见
        ``reports.py::_design_payload``），``expected_digests`` 的判据没变。
        """
        data = handler(self)
        for key in ("bold", "hidden"):
            if data.get(key) is False:
                data.pop(key, None)
        return data


class DesignCol(_Row):
    """设计态的一列。"""

    col_no: int = Field(description="列号（从 1 起；第 1 列通常为固定「项目」列，数值列从 2 起）")
    letter: str = Field(description="列字母（B、C…），公式里用它引用")
    label: str = Field(description="列标题")
    kind: str = Field(description="这一列算的是什么数：FORMULA（按单元格公式）/ "
                                  "BALANCE_CLOSING（期末余额）/ BALANCE_OPENING（期初余额）/ "
                                  "PERIOD_AMOUNT（本期发生额）/ YTD_AMOUNT（本年累计）/ "
                                  "PERIOD_DEBIT（本期借方）/ PERIOD_CREDIT（本期贷方）")
    hidden: bool = Field(default=False, description="是否隐藏")
    width: Optional[int] = Field(default=None, description="列宽")


class DesignCell(_Row):
    """设计态的一个单元格（只有公式，没有数）。"""

    row_no: int = Field(description="行号")
    col_no: int = Field(description="列号")
    formula: str = Field(description="公式；空串表示这一格不取数")


class ReportDesignResult(McpResult):
    """``get_report_design`` 的出参：一张报表模板的**结构**。"""

    template: DesignTemplate = Field(description="模板信息")
    rows: list[DesignRow] = Field(default_factory=list, description="行（按行号排）")
    cols: list[DesignCol] = Field(default_factory=list, description="列（按列号排）")
    cells: list[DesignCell] = Field(
        default_factory=list, description="单元格公式（按行号、列号排）")
    structure_digest: str = Field(
        description="结构指纹（sha256）。**改表时带上它**：服务端会比对，"
                    "对不上说明你读完之后有人改过这张表，整批拒绝，不会盖掉人家的改动")
    writable: bool = Field(description="当前身份能不能改这张表（账套 OWNER 或管理员）")


class ReportModifyResult(McpResult):
    """``modify_report`` 的出参：一批改动**已经落库**。"""

    applied: list[dict[str, Any]] = Field(
        default_factory=list,
        description="逐个动作的回执：{action, ok, ...}。action 是动作名；"
                    "create_template / copy_template 的回执里带新模板的 code 与 id；"
                    "插删行列的回执里带 formulas_shifted（公式引用被改写的条数）")
    structure_digests: dict[str, str] = Field(
        default_factory=dict,
        description="本次修改后各模板的最新结构指纹（template_code -> sha256），"
                    "后续连续改表可直接带入 expected_digests，无需再调一次 get_report_design")

    @model_serializer(mode="wrap")
    def _omit_empty_digests(self, handler):
        data = handler(self)
        if not data.get("structure_digests"):
            data.pop("structure_digests", None)
        return data


# --------------------------------------------------------------------- 全局定位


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
    status: str = Field(description="状态：POSTED / UNPOSTED")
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
    """全局定位命中的发票台账记录。"""

    invoice_id: int = Field(description="发票记录 id")
    book_id: int = Field(description="账套 id")
    book_name: str = Field(default="", description="账套名")
    invoice_no: str = Field(default="", description="发票号码")
    issue_date: str = Field(default="", description="开票日期")
    invoice_type: str = Field(default="UNKNOWN", description="INPUT 进项 / OUTPUT 销项 / UNKNOWN")
    status: str = Field(default="", description="状态：PENDING/READY/COMMITTED/REJECTED/DISCARDED")
    counterparty: str = Field(default="", description="对方单位（进项为销方，销项为购方）")
    total_incl_tax: str = Field(default="", description="价税合计")
    voucher_id: Optional[int] = Field(default=None, description="已生成凭证 id（null 表示未生成凭证）")
    voucher_no: str = Field(default="", description="已生成凭证号")
    item_preview: str = Field(default="", description="首条发票项目名预览")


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
                    "即使关键词只写在摘要里，也可直接据此下钻 get_account_ledger_line）")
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


__all__ = [
    "ArtifactCut", "ArtifactFile",
    "CURRENCY", "AccountingContextResult", "AccountLedgerLineResult",
    "AccountLedgerRow", "BalanceBook", "BalanceCheck", "BalanceRow",
    "BookBrief", "BookInit", "BookSummary", "CashSubject", "ClosedPeriod",
    "ContextPeriod", "ContextYear", "FindSubjectsResult",
    "DesignCell", "DesignCol", "DesignRow", "DesignTemplate",
    "FundLineIssue", "FundLineResult", "FundLineRow", "FundLineSource",
    "FundLineSummary",
    "FundSource", "FundSourceListResult",
    "GlobalBankHit", "GlobalBookHit", "GlobalFundSourceHit", "GlobalInvoiceHit",
    "GlobalSearchResult", "GlobalSubjectHit", "GlobalTouchedSubject",
    "GlobalVoucherBookSummary",
    "GlobalVoucherHit",
    "CounterpartyTotal", "ToolAction",
    "IncomeExpenseTrendResult",
    "LedgerBalanceResult", "LedgerPeriodRow", "ListBooksResult",
    "ListPeriodsResult", "McpResult", "MonthlyDetailResult", "MonthlyDetailRow",
    "MonthlySubjectTotal", "Paging", "PeriodBalanceRow",
    "PeriodRow",
    "ProposalOperationRow", "ProposalResult", "ProposalView",
    "RenderReportResult", "ReportCell", "ReportChecks", "ReportColumn",
    "ReportDesignResult", "ReportModifyResult",
    "ReportPeriod", "ReportRow",
    "ReportTemplateRef", "SearchVouchersResult", "SharedCardBrief",
    "SharedCardLedgerLineResult", "SharedCardLedgerRow", "SharedCardMember",
    "SharedCardPeriodRow",
    "SharedCardVoucherLink", "SharedCardVoucherLinkBank",
    "SharedCardVoucherLinkBook", "SharedCardVoucherLinkVoucher",
    "SharedCardVoucherLinksResult", "SharedCardVoucherLinkCreatedResult",
    "SharedCardVoucherLinkRevokedResult",
    "SubjectRef", "SubjectRow",
    "TrendBook", "TrendPoint", "TrendTotals", "TrendYoy", "UpdateBookNotesResult",
    "VoucherEntryRow", "VoucherGroupRow",
    "VoucherGroupTotals", "VoucherRow", "YearProgress", "ReportBook",
]
