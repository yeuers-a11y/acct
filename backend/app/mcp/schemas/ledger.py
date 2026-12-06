"""科目余额表、月度明细与账面明细账出参模型。"""
from __future__ import annotations
from typing import Any, Optional, Union
from pydantic import Field, model_serializer, model_validator
from app.mcp.schemas.common import Coverage, McpResult, Paging, _Row
from app.mcp.schemas.fund import SharedCardLedgerRow
from app.mcp.schemas.navigation import SubjectRow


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
                    "此刻不在任何有效组里，与两侧余额是否相等无关，"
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
        description="本次统计实际覆盖了多少凭证（区分区间内无业务与按条件未命中）")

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
