"""发票的第五种版式：表格格子被折行，税率与金额分家。

这一版式来自**一张真实票**（2026-11-10 线上票 26352000002384360776，
物业公司的电费 + 水费）。票上「单位」那格是「千瓦时（度）」，太长被折成
两行；「税率/征收率」那格的「1%」就跟着跑到第一行末尾去了：

    *供电*电费 千瓦时 1%
    （度）
    26240 0.7425742574257 19485.15 194.85

原来那条「金额 税率 [税额]」的正则整行匹配不上 —— **这一行明细被整条
丢掉**：票上两行明细只认出「水费」那一行，明细合计与票面合计对不上，
凭证借贷不平（线上当时的报错：借 19860.60 / 贷 375.45）。

这里盯四件事：

1. **明细提得出来**（原来整行没有）。
2. **金额、税率、税额、数量、单价都对**。
3. **合计对得上**（明细金额合计 = 票面「合计」，税额合计 = 票面税额）。
4. **别乱猜**：算术对不上时**不认**这一行 —— 宁可像原来那样丢掉，
   也不给出一行胡来的金额。
"""
from __future__ import annotations

from decimal import Decimal

from app.invoice.text_parser import _extract_unit, _parse_item, parse_page

#: 物业公司的电费 + 水费票。**购销方、税号、账号、姓名已脱敏**；
#: 版式、列序、金额原样（金额改不了 —— 算术自检就是靠它成立的）。
WRAPPED_RATE_PAGE_TEXT = """电子发票（增值税专用发票） 发票号码：
开票日期：
购
买
方
信
息
统一社会信用代码/纳税人识别号：
销
售
方
信
息
统一社会信用代码/纳税人识别号：
名称： 名称：
项目名称 规格型号 单 位 数 量 单 价 金 额 税率/征收率 税 额
合 计
价税合计（大写） （小写）
备
注
开票人：
26352000002384360776
2026年10月16日
测试购方有限公司
91350500X0000000XP
测试物业管理有限公司
91350503MA0000000C
¥19663.96 ¥196.64
壹万玖仟捌佰陆拾圆陆角整 ¥19860.60
测试甲
测试乙
*供电*电费 千瓦时 1%
（度）
26240 0.7425742574257 19485.15 194.85
*水冰雪*水费 吨 42 4.2574257425743 178.81 1% 1.79
购方开户银行:测试银行某支行; 银行账号:1408010319009000000;
销方开户银行:测试银行某支行; 银行账号:6222020000000000;
起止期间：2026年09月01日-2026年09月30日
"""


def _lines(text: str = WRAPPED_RATE_PAGE_TEXT):
    invoice = parse_page(5, text)
    return invoice, invoice.lines


def test_折行的那一行明细提得出来():
    """原来整行匹配不上 —— 票上两行明细只认出「水费」那一行。"""
    _invoice, lines = _lines()
    assert len(lines) == 2, f"明细只有 {len(lines)} 行，电费那一行被整条丢掉了"
    assert lines[0].name == "*供电*电费"


def test_金额税率税额都对():
    _invoice, lines = _lines()
    line = lines[0]
    assert line.amount == Decimal("19485.15")
    assert line.tax_rate == "1%"
    assert line.tax == Decimal("194.85")
    # 票面自己的一条恒等式：税额 = 金额 × 税率（四舍五入到分）
    assert abs(line.amount * Decimal("0.01") - line.tax) <= Decimal("0.01")


def test_数量与单价别丢():
    """数量是 26240（整数），单价是 0.7425742574257 —— 原来整行丢掉，什么都没有。"""
    _invoice, lines = _lines()
    line = lines[0]
    assert line.quantity == Decimal("26240")
    assert line.unit_price == Decimal("0.7425742574257")


def test_单位带括注别名():
    """「单位」那格是「千瓦时（度）」，折行后拼在名字后面。

    括注是**单位的别名**，不是规格型号 —— 归错地方，规格里就多出半截单位。
    """
    _invoice, lines = _lines()
    line = lines[0]
    assert line.unit == "千瓦时（度）"
    assert line.spec == "电费"


def test_明细合计与票面合计对得上():
    """原来对不上：明细只有 178.81，票面「合计」是 19663.96。"""
    invoice, lines = _lines()
    assert sum(line.amount for line in lines) == Decimal("19663.96")
    assert sum(line.tax for line in lines) == Decimal("196.64")
    assert invoice.meta.total_excl_tax == Decimal("19663.96")
    assert invoice.meta.total_incl_tax == Decimal("19860.60")


def test_算术对不上就不认这一行():
    """把税率那一格改成 3% —— 金额 × 税率 与税额就对不上了。

    这时候**不许**硬凑出一行：宁可像原来那样丢掉整行，
    也不给出一行胡来的金额（那比丢行更坏 —— 它会进凭证）。
    """
    text = WRAPPED_RATE_PAGE_TEXT.replace("*供电*电费 千瓦时 1%", "*供电*电费 千瓦时 3%")
    _invoice, lines = _lines(text)
    assert [line.name for line in lines] == ["*水冰雪*水费"], \
        "算术对不上还认了一行 —— 那行金额是猜的"


def test_标准列序那一行照旧():
    """没折行的普通版式不受影响（税率紧跟金额）。"""
    text = WRAPPED_RATE_PAGE_TEXT.replace(
        "*供电*电费 千瓦时 1%\n（度）\n26240 0.7425742574257 19485.15 194.85",
        "*供电*电费 19485.15 1% 194.85",
    )
    _invoice, lines = _lines(text)
    assert len(lines) == 2
    assert lines[0].amount == Decimal("19485.15")
    assert lines[0].tax_rate == "1%"
    assert lines[0].tax == Decimal("194.85")
    # 没有数量与单价那两列，就别凭空造出来
    assert lines[0].quantity is None
    assert lines[0].unit_price is None


def test_折行行是最后一条明细也提得出来():
    """折行的那一行排在最后 —— 它后面还跟着开户银行、起止期间那几行。

    ``_split_items`` 把这些行并进同一个 item，所以「折行行在最后」时
    数字段后面还有一大截字（那几行自己还夹着日期数字）。
    """
    text = WRAPPED_RATE_PAGE_TEXT.replace(
        "*供电*电费 千瓦时 1%\n（度）\n26240 0.7425742574257 19485.15 194.85\n"
        "*水冰雪*水费 吨 42 4.2574257425743 178.81 1% 1.79\n",
        "*水冰雪*水费 吨 42 4.2574257425743 178.81 1% 1.79\n"
        "*供电*电费 千瓦时 1%\n（度）\n26240 0.7425742574257 19485.15 194.85\n",
    )
    invoice, lines = _lines(text)
    assert [line.name for line in lines] == ["*水冰雪*水费", "*供电*电费"]
    assert sum(line.amount for line in lines) == Decimal("19663.96")
    assert invoice.meta.total_excl_tax == Decimal("19663.96")


def test_税率排在数字行末尾也不把税额当成金额():
    """「1%」被甩到数字那一行末尾时，标准正则会把「税额 税率」当成「金额 税率」。

    那样金额会变成 194.85（真实金额的 1%）、税额变成 0 —— 一条金额只有真值
    百分之一的明细就这样进了凭证，比丢行更坏。算术自检必须兜住它。
    """
    text = WRAPPED_RATE_PAGE_TEXT.replace(
        "*供电*电费 千瓦时 1%\n（度）\n26240 0.7425742574257 19485.15 194.85",
        "*供电*电费 千瓦时\n（度）\n26240 0.7425742574257 19485.15 194.85 1%",
    )
    _invoice, lines = _lines(text)
    assert [line.name for line in lines] == ["*供电*电费", "*水冰雪*水费"]
    line = lines[0]
    assert line.amount == Decimal("19485.15")
    assert line.tax == Decimal("194.85")
    assert line.tax_rate == "1%"


def test_折行的免税行不猜_宁可丢掉():
    """免税 / 不征税 / 0% 没有算式可核 —— 兜底**不许**硬凑这一行。

    金额乘 0 恒等于税额 0，数量、单价随便哪个数字都能当金额，自检对「金额
    这一列」一点鉴别力都没有。所以这一版式下的免税行照旧整行丢掉 ——
    票面合计对不上，界面会报红，比写进去一行胡来的金额轻。
    """
    text = WRAPPED_RATE_PAGE_TEXT.replace(
        "*供电*电费 千瓦时 1%\n（度）\n26240 0.7425742574257 19485.15 194.85",
        "*供电*电费 千瓦时 免税\n（度）\n26240 0.7425742574257 19485.15 0",
    )
    invoice, lines = _lines(text)
    assert [line.name for line in lines] == ["*水冰雪*水费"]
    assert "金额校验未通过" in invoice.parse_warning


def test_零税率也不猜():
    """0% 同理：数量 10、单价 5.00、金额 0.00 会被认成金额 5.00。"""
    assert _parse_item("*A*B 0% 10 5.00 0.00") is None


def test_零元行不靠名字里的百分数猜():
    """0 元的行没有算式可核（0 × 任何税率都是 0），名字里的「90%」不能当税率。"""
    assert _parse_item("*熟肉制品*优赐90%HPP烤肠 0 0.00 0.00") is None


def test_单位括注前面必须是独立的单位词():
    """「塑料米（甲级）」里的「米」是产品名的一部分，不是单位。"""
    assert _extract_unit("塑料米（甲级）") == ("", "塑料米（甲级）")
    assert _extract_unit("电费 千瓦时 （度）") == ("千瓦时（度）", "电费")
    # 括注里不是单位词的（规格型号那一段），整段都留给规格
    assert _extract_unit("钢筋 米（2.5）") == ("", "钢筋 米（2.5）")
    assert _extract_unit("塑料米（袋）") == ("", "塑料米（袋）")


def test_真税率档仍排在星号档前面():
    """星号既可能是免税的记号，也是项目名的分隔符 —— 真税率候选优先。"""
    line = _parse_item("*A*B 100.00 13% 200.00 13.00 *")
    assert line is not None
    assert line.tax_rate == "13%"
    assert line.name == "*A*B"


def test_合计行不会被当成这一行的金额():
    """有的版式把「合 计」印在明细后面，那几行会被并进最后一条明细。

    兜底若一路扫到合计，这一行的金额就成了 500.00（放大五倍），
    折扣行还会被翻成正数。
    """
    line = _parse_item("*服务*A 10 100.00 13% 5.00\n合 计 500.00 65.00")
    assert line is not None
    assert line.amount == Decimal("100.00")
    assert line.tax == Decimal("5.00")

    discount = _parse_item("*油料*粮油米面 -100.00 13% -5.00\n合 计 1000.00 130.00")
    assert discount is not None
    assert discount.amount == Decimal("-100.00")
    assert discount.is_discount is True


def test_兜底不把规格里的数字当数量剥掉():
    """兜底那条路里，rest 中剩下的数字是规格里的（「4.2米」）。"""
    line = _parse_item("*运输服务*厢式车 4.2米 1% （台） 10 200.00 2000.00 20.00")
    assert line is not None
    assert line.amount == Decimal("2000.00")
    assert line.tax == Decimal("20.00")
    assert line.quantity == Decimal("10")
    assert line.unit_price == Decimal("200.00")
    assert "4.2米" in line.spec

