"""申报表的**行次口径表**：哪张表、哪一行、这个数是什么意思。

**为什么口径要单列一个模块。** 抽数是机械活（把 PDF 文字层里的数字找出来），
难的是「这个数字是什么」：

* 增值税表一行里有四格 ``0.00 9,356.44 0.00 9,356.44`` —— 前两格是本期数、
  后两格是本年累计，每格内部又按「货物及劳务 / 服务不动产无形」分了两列；
* 所得税预缴表只有一列（**本年累计**），当季数得靠「本季累计 − 上季累计」倒推；
* 年报（A100000）也是一列，但那是**全年**。

这些规则一变，抽数那层就得跟着改。所以口径全部写在这里，
:mod:`app.taxdecl.parser` 只负责按这里的规则去取数。

**取数规则（所有表通用）**：先在行里找到**标签词元**（下表 ``label`` 指定的
子串），再取它**右边**的「金额格 / 空栏格」。

* 金额格：可选负号 + 千分位 + **两位小数**（``9,356.44``）。栏次是纯整数、
  税率带 ``%``，两者都被这一条挡在外面。
* 空栏格：申报表用 ``——`` 表示「本栏不适用」（如「本期预缴税额」的累计栏）。

**列的切分**：一行的格子数是偶数就**前半段=本期、后半段=累计**。
增值税表的行有四格（本期两列 + 累计两列）或两格（附加税费只有本期与累计各一格），
两种都落在这个规则上；所得税表只有一格，单独按「累计」处理。
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable

from app.taxdecl.pdftext import Line, Token, is_money

ZERO = Decimal("0")


# --------------------------------------------------------------------------
# 表型
# --------------------------------------------------------------------------

VAT_SME = "VAT_SME"
CIT_PREPAY = "CIT_PREPAY"
CIT_ANNUAL = "CIT_ANNUAL"
DISABILITY_FUND = "DISABILITY_FUND"
NON_TAX_REVENUE = "NON_TAX_REVENUE"

#: 表型 → 展示名
FORM_NAMES = {
    VAT_SME: "增值税及附加税费申报表（小规模纳税人适用）",
    CIT_PREPAY: "企业所得税月（季）度预缴纳税申报表（A类）",
    CIT_ANNUAL: "企业所得税年度纳税申报表（A类）",
    DISABILITY_FUND: "残疾人就业保障金缴费申报表",
    NON_TAX_REVENUE: "非税收入通用申报表",
}

#: 这次只比这三种；残保金、非税收入报了也无处可比，直接标记为「不参与比对」。
SUPPORTED_FORMS = (VAT_SME, CIT_PREPAY, CIT_ANNUAL)


@dataclass(frozen=True)
class RowSpec:
    """一行申报数据的口径。"""

    code: str
    #: 行内锚点。可以是多个候选 —— 同一张表不同年份的版本会改项目名
    #: （例如「减：本年实际已缴纳所得税额」→「减：本年累计已预缴所得税额」）。
    label: str | tuple[str, ...]
    name: str           # 展示名
    #: 'current_ytd'：格子数偶数 → 前半本期、后半累计
    #: 'ytd'：只有一列，累计口径
    #: 'annual'：只有一列，全年口径
    kind: str = "current_ytd"
    #: **这张表上本来就没有这一行**（不是读失败）。
    #: 企业所得税年报有两种版本：一般企业版有「研发费用」「其他收益」，
    #: 小企业版没有 —— 后者缺了不算「没读出来」，报出来就成了假警报。
    optional: bool = False


#: 增值税小规模表：**申报的销售额都是不含税**（表头「金额单位：元（列至角分）」）。
#:
#: 栏次 1/4/7/9/13 是申报口径下的销售额分类：
#: 3% 应征、5% 应征、销售使用过的固定资产、免税、出口免税。
#: **当期申报的销售额合计 = 这五个数之和**，账上对应的是不含税收入。
VAT_ROWS = (
    RowSpec("vat.sales.3pct", "应征增值税不含税销售额（3%征收率）", "应征增值税不含税销售额（3%）"),
    RowSpec("vat.sales.5pct", "应征增值税不含税销售额（5%征收率）", "应征增值税不含税销售额（5%）"),
    RowSpec("vat.sales.fixed", "销售使用过的固定资产不含税销售额", "销售使用过的固定资产不含税销售额"),
    RowSpec("vat.sales.exempt", "（四）免税销售额", "免税销售额"),
    RowSpec("vat.sales.export", "（五）出口免税销售额", "出口免税销售额"),
    RowSpec("vat.tax.due", "本期应纳税额", "本期应纳税额"),
    RowSpec("vat.tax.reduction", "本期应纳税额减征额", "本期应纳税额减征额"),
    RowSpec("vat.tax.exempt", "本期免税额", "本期免税额"),
    RowSpec("vat.tax.total", "应纳税额合计", "应纳税额合计"),
    RowSpec("vat.tax.prepaid", "本期预缴税额", "本期预缴税额"),
    RowSpec("vat.tax.balance", "本期应补（退）税额", "本期应补（退）税额"),
    RowSpec("vat.surcharge.city", "城市维护建设税本期应补（退）税额", "城市维护建设税本期应补（退）税额"),
    RowSpec("vat.surcharge.education", "教育费附加本期应补（退）费额", "教育费附加本期应补（退）费额"),
    RowSpec("vat.surcharge.local", "地方教育附加本期应补（退）费额", "地方教育附加本期应补（退）费额"),
)

#: 所得税预缴表（A200000）：**只有「本年累计」一列**。
#:
#: 当季数靠「本季累计 − 上季累计」倒推，这个倒推本身就是一项一致性检查
#: （累计接不上就是申报表填错了）。
CIT_PREPAY_ROWS = (
    RowSpec("cit.revenue", "营业收入", "营业收入", "ytd"),
    RowSpec("cit.cost", "营业成本", "营业成本", "ytd"),
    RowSpec("cit.profit", "利润总额", "利润总额", "ytd"),
    RowSpec("cit.adjust.special", "加：特定业务计算的应纳税所得额", "特定业务计算的应纳税所得额", "ytd"),
    RowSpec("cit.adjust.non_taxable", "减：不征税收入", "不征税收入", "ytd"),
    RowSpec("cit.adjust.depreciation", "减：资产加速折旧、摊销（扣除）调减额", "资产加速折旧摊销调减额", "ytd"),
    RowSpec("cit.adjust.exempt_income", "减：免税收入、减计收入、加计扣除", "免税收入、减计收入、加计扣除", "ytd"),
    RowSpec("cit.adjust.income_reduction", "减：所得减免", "所得减免", "ytd"),
    RowSpec("cit.adjust.loss_offset", "减：弥补以前年度亏损", "弥补以前年度亏损", "ytd"),
    RowSpec("cit.actual_profit", "实际利润额", "实际利润额", "ytd"),
    RowSpec("cit.tax_due", ("应纳所得税额（10×11）", "应纳所得税额"), "应纳所得税额", "ytd"),
    RowSpec("cit.tax_exempt", "减：减免所得税额", "减免所得税额", "ytd"),
    RowSpec("cit.tax_paid",
            ("减：本年实际已缴纳所得税额", "减：本年累计已预缴所得税额"),
            "本年实际已缴纳所得税额", "ytd"),
    RowSpec("cit.tax_balance", "本期应补（退）所得税额", "本期应补（退）所得税额", "ytd"),
)

#: 所得税年度主表（A100000）：**只有一列，是全年数**。
CIT_ANNUAL_ROWS = (
    RowSpec("cit.revenue", "一、营业收入", "营业收入", "annual"),
    RowSpec("cit.cost", "减：营业成本", "营业成本", "annual"),
    RowSpec("cit.tax_surcharge", "减：税金及附加", "税金及附加", "annual"),
    RowSpec("cit.expense.selling", "减：销售费用", "销售费用", "annual"),
    RowSpec("cit.expense.admin", "减：管理费用", "管理费用", "annual"),
    RowSpec("cit.expense.rd", "减：研发费用", "研发费用", "annual", optional=True),
    RowSpec("cit.expense.finance", "减：财务费用", "财务费用", "annual"),
    RowSpec("cit.other_income", "加：其他收益", "其他收益", "annual", optional=True),
    RowSpec("cit.invest_income", "加：投资收益", "投资收益", "annual"),
    RowSpec("cit.operating_profit", "二、营业利润", "营业利润", "annual"),
    RowSpec("cit.non_operating_income", "加：营业外收入", "营业外收入", "annual"),
    RowSpec("cit.non_operating_expense", "减：营业外支出", "营业外支出", "annual"),
    RowSpec("cit.profit", "三、利润总额", "利润总额", "annual"),
    RowSpec("cit.adjust.increase", "加：纳税调整增加额", "纳税调整增加额", "annual"),
    RowSpec("cit.adjust.decrease", "减：纳税调整减少额", "纳税调整减少额", "annual"),
    RowSpec("cit.adjust.exempt_income", "减：免税、减计收入及加计扣除", "免税、减计收入及加计扣除", "annual"),
    RowSpec("cit.taxable_income", "四、纳税调整后所得", "纳税调整后所得", "annual"),
    RowSpec("cit.income_reduction", "减：所得减免", "所得减免", "annual"),
    RowSpec("cit.loss_offset", "减：弥补以前年度亏损", "弥补以前年度亏损", "annual"),
    RowSpec("cit.credit_offset", "减：抵扣应纳税所得额", "抵扣应纳税所得额", "annual"),
    RowSpec("cit.taxable_after", "五、应纳税所得额", "应纳税所得额", "annual"),
    RowSpec("cit.tax_due", "六、应纳所得税额", "应纳所得税额", "annual"),
    RowSpec("cit.tax_exempt", "减：减免所得税额", "减免所得税额", "annual"),
    RowSpec("cit.tax_credit", "减：抵免所得税额", "抵免所得税额", "annual"),
    RowSpec("cit.tax_total", "七、应纳税额", "应纳税额", "annual"),
    # 「本年累计预缴所得税额」在一般企业版年报上叫这个，小企业版年报上叫
    # 「本年累计实际已缴纳的所得税额」—— 同一行，两种叫法（实测 2021–2023
    # 的样本是小企业版，2024–2025 才换成前一种）。
    RowSpec("cit.prepaid",
            ("减：本年累计预缴所得税额", "减：本年累计实际已预缴的所得税额",
             "减：本年累计实际已缴纳的所得税额", "本年累计实际已缴纳的所得税额"),
            "本年累计预缴所得税额", "annual"),
    RowSpec("cit.tax_balance", "九、本年应补（退）所得税额", "本年应补（退）所得税额", "annual"),
)

#: 每个表型用哪些行
FORM_ROWS = {
    VAT_SME: VAT_ROWS,
    CIT_PREPAY: CIT_PREPAY_ROWS,
    CIT_ANNUAL: CIT_ANNUAL_ROWS,
}


# --------------------------------------------------------------------------
# 表格内部的自洽关系（用来查「申报表自己跟自己对不上」）
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SelfCheck:
    """一张表内部的勾稽关系。"""

    form: str
    left: tuple[str, ...]      # 参与相加的项（code）
    right: str                 # 等于左边合计的项（code）
    label: str
    #: 'plus'：right = Σleft；'minus'：right = Σleft − item（见 spec.note）
    op: str = "plus"
    #: op='minus' 时要减掉的那一项
    subtract: str | None = None


#: 增值税主表：应纳税额合计 = 本期应纳税额 − 减征额。
VAT_SELF_CHECKS = (
    SelfCheck(VAT_SME, ("vat.tax.due",), "vat.tax.total",
              "应纳税额合计 = 本期应纳税额 − 减征额", op="minus", subtract="vat.tax.reduction"),
)

#: 所得税预缴表：**实际利润额 = 利润总额 + 特定业务 − 五项调减**（表上第 10 行）。
#:
#: **不能拿「利润总额 = 营业收入 − 营业成本」来查。** A200000 主表只有
#: 营业收入 / 营业成本 / 利润总额 三行，税金及附加、三项费用都不在这张表上
#: —— 那条式子只在不发生任何费用时成立，实测每个季度都会误报一次。
CIT_PREPAY_SELF_CHECKS = (
    SelfCheck(CIT_PREPAY,
              ("cit.profit", "cit.adjust.special"),
              "cit.actual_profit",
              "实际利润额 = 利润总额 + 特定业务 − 五项调减",
              op="minus",
              subtract=("cit.adjust.non_taxable", "cit.adjust.depreciation",
                        "cit.adjust.exempt_income", "cit.adjust.income_reduction",
                        "cit.adjust.loss_offset")),
)

#: 所得税年报：营业利润 = 营业收入 − 营业成本 − 税金及附加 − 三费 + 收益类。
CIT_ANNUAL_SELF_CHECKS = (
    SelfCheck(CIT_ANNUAL,
              ("cit.revenue", "cit.other_income", "cit.invest_income"),
              "cit.operating_profit",
              "营业利润 = 营业收入 + 其他收益 + 投资收益 − 营业成本 − 税金及附加 − 三项费用",
              op="minus",
              subtract=("cit.cost", "cit.tax_surcharge", "cit.expense.selling",
                        "cit.expense.admin", "cit.expense.rd", "cit.expense.finance")),
)

#: 自洽关系表
SELF_CHECKS = {
    VAT_SME: VAT_SELF_CHECKS,
    CIT_PREPAY: CIT_PREPAY_SELF_CHECKS,
    CIT_ANNUAL: CIT_ANNUAL_SELF_CHECKS,
}
