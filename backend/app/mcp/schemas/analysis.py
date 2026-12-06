"""收支趋势与报表渲染出参模型。"""
from __future__ import annotations
from typing import Any, Optional, Union
from pydantic import Field, model_serializer
from app.mcp.schemas.common import Coverage, McpResult, ReportTemplateRef, _Row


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

    @model_serializer(mode="wrap")
    def _omit_unset_deltas(self, handler):
        data = handler(self)
        for key in ("income_delta", "expense_delta", "net_current", "net_previous",
                    "net_delta"):
            if data.get(key) is None:
                data.pop(key, None)
        return data

class TrendBook(_Row):
    """跨账套查询里**一个附加账套**的收支趋势。

    **为什么放在 ``books[]`` 而不是把各账套的数合起来**：各账套的期间覆盖、
    科目表年度都可能不同，合起来要么是「未抵消汇总」（需要另一套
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
        default=None, description="**这本账**的凭证覆盖度")
    series: list[TrendPoint] = Field(
        default_factory=list, description="这本账自己的逐期收支；status 不是 OK 时为空")
    yoy: Optional[TrendYoy] = Field(
        default=None, description="这本账自己的同比（判据与锚点账套完全一样）")
    yoy_basis: Optional[str] = Field(
        default=None, description="这本账同比比较的两段区间")
    notes: list[str] = Field(
        default_factory=list, description="**只对这本账有效**的口径说明")
    error: Optional[dict[str, Any]] = Field(
        default=None, description="status 不是 OK 时的 {code, message}")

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
                    "（基期没有损益或本年暂无凭证），"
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
        default=None, description="这本账自己的凭证覆盖度")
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
