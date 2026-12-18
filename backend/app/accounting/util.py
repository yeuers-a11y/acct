"""业务层通用工具。"""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, DecimalException

from app.core.money import MONEY_ROUNDING

TWO = Decimal("0.01")
ZERO = Decimal("0")

# 金额量级上限：与 ``Numeric(20, 2)`` 的上界对齐（20 位里 2 位给小数）。
#
# 这道闸不是洁癖。超出这个值的金额有**两条**撞墙路径，而且都不是我们想看到的：
#   · 1e30 这类超大值在 ``quantize`` 就抛 InvalidOperation（Decimal 默认上下文
#     只有 28 位有效数字）—— 而 InvalidOperation 的祖先是 ArithmeticError，
#     **不是 ValueError**，于是全链路那些 ``except ValueError`` 一律接不住，
#     一张凭证直接 500（审计 P1-21）。
#   · 1e20 这类「quantize 能过、但列存不下」的值会一路走到 INSERT，
#     PostgreSQL 抛 NumericValueOutOfRange（sqlstate 22003），
#     而全局 DBAPIError 处理器只把 235xx 翻成 400，22003 一样落成 500。
# 量化之前先按上界拒掉，两条路都不会走到。
MONEY_LIMIT = Decimal("999999999999999999.99")


def money(value) -> Decimal:
    """统一金额精度：两位小数，四舍五入。**超量级、非法值一律抛 ValueError。**

    异常类型是这里最要紧的约定：调用链上有十几处 ``except ValueError`` 把
    金额问题翻成 400，而 Decimal 抛的 ``InvalidOperation`` 走的是
    ``DecimalException → ArithmeticError`` 这条线，不进 ValueError。
    所以这里**把 Decimal 异常翻译成 ValueError 再抛**（而不是让它逃出去），
    让「金额非法」在全系统只有一种表现。
    """
    if value is None:
        return ZERO
    try:
        d = Decimal(str(value))
    except (DecimalException, ArithmeticError, TypeError) as exc:
        raise ValueError(f"{value!r} 不是合法金额") from exc
    # NaN / Infinity 必须单独挡：``Decimal('NaN').quantize(TWO)`` 不抛异常，
    # 返回的还是 NaN。它会一路进 sum()，而 NaN 的比较恒为 False ——
    # 借贷平衡那道 ``dr != cr`` 将永远为假，一张「NaN 凭证」就这么存进去了。
    if not d.is_finite():
        raise ValueError(f"{value!r} 不是合法金额（NaN / 无穷大）")
    if d > MONEY_LIMIT or d < -MONEY_LIMIT:
        raise ValueError(
            f"金额 {value} 超出可表示范围（最大 ±{MONEY_LIMIT}，"
            "与库里 Numeric(20,2) 的上界一致）")
    try:
        return d.quantize(TWO, rounding=MONEY_ROUNDING)
    except (DecimalException, ArithmeticError) as exc:
        # 到这里只剩「位数太多量化不动」这一种可能（上面已经挡掉量级）。
        raise ValueError(f"金额 {value} 无法按两位小数量化") from exc


#: 金额**入参**的量级上限（单笔绝对值）。
#:
#: 比 ``MONEY_LIMIT``（库里 ``Numeric(20,2)`` 的上界）小得多，是有意的：
#: 客户端把金额传成 JSON 数字时，中间那个 float 只有 15 位有效数字是**必然**
#: 精确的 —— 16 位就可能差一分（实测 ``99999999999999.99`` 会被读成
#: ``99999999999999.98``）。所以线画在「float 装得下分」的那条界上，
#: 字符串与数字**同生共死**：调用方不必猜自己会被不会被客户端改写。
# shortcut: 上限附近 1 ulp 以内（|金额| ≥ 8.8 万亿时，≤0.002 元）客户端把
# 「三位小数」转成 float 会先抹掉第三位，于是数字形态带着被抹过的值过关，字符串
# 形态则被拒；服务端拿到的已经不是调用方写的那串，无法恢复。要收得更严就把上限
# 压到 2^43 以下（如 1e12），别在这一层加别的判断。
MONEY_INPUT_LIMIT = Decimal("9999999999999.99")

#: 金额入参的形状：十进制数（可带正负号），**不带**千分位、货币符号与单位。
_AMOUNT_INPUT = re.compile(r"^[+-]?\d+(\.\d+)?$")


def amount_text(value) -> str:
    """把一个金额入参归一成**两位小数的字符串**。字符串与数字走同一份。

    **为什么必须只有一份。** 客户端会把「能解析成数字的字符串」自动转成
    JSON 数字：调用方写 ``"12.78"``，到服务端就是 float ``12.78``。若数字
    与字符串走两套校验，同一笔钱会因写法不同而待遇不同 —— 而写哪种写法
    根本不由调用方决定。**客户端转不转都不改变结果**，才是一条能说清的契约。

    **规矩**（报错一律中文，agent 才改得对）：落不到两位小数一律拒
    （12.678、``0.1 + 0.2``）—— 悄悄四舍五入就是悄悄改账；空值、空串、
    布尔、NaN / 无穷大、千分位与货币符号一律拒；绝对值超过
    ``MONEY_INPUT_LIMIT`` 拒，请拆成多笔。

    归一后恒为两位小数的字符串 —— 幂等摘要因此与写法无关（``"12.78"`` 与
    ``12.78`` 是同一张提案），出参口径也不变。
    """
    if isinstance(value, bool):
        raise ValueError("金额不能是布尔值（true / false 不是金额）")
    if value is None:
        raise ValueError("金额不能是空值：这一格必须给金额，例如 1200.00")
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("金额不能是空值：这一格必须给金额，例如 1200.00")
        if not _AMOUNT_INPUT.match(text):
            raise ValueError(
                f"金额写法不对：{value!r}；请写成 1200.00 这样的十进制数字"
                "（不收千分位、货币符号与单位）")
        amount = Decimal(text)
    elif isinstance(value, (int, float, Decimal)):
        # 取 float 的**最短十进制表示**（``str``），不碰二进制尾巴。
        try:
            amount = Decimal(str(value))
        except (DecimalException, ArithmeticError, TypeError):
            raise ValueError(f"{value!r} 不是合法金额") from None
    else:
        raise ValueError(
            f"金额写法不对：{value!r}；请写成 1200.00 这样的十进制数字"
            "（字符串或数字都行）")
    if not amount.is_finite():
        raise ValueError(f"{value!r} 不是合法金额（NaN / 无穷大）")
    if amount > MONEY_INPUT_LIMIT or amount < -MONEY_INPUT_LIMIT:
        raise ValueError(
            f"金额超出上限（最大 ±{MONEY_INPUT_LIMIT} 元）：再大请拆成多笔")
    # 两位小数交给全系统唯一那份量化口径（``money``）—— 不在这里再写一份
    # 舍入逻辑，免得两处慢慢漂开。
    canonical = money(amount)
    # 量化把值改过了 ⇒ 它本来就不止两位小数（12.678、0.1+0.2 的浮点残留）。
    # **不四舍五入**：悄悄改一分钱比报错糟得多。
    if canonical != amount:
        raise ValueError("金额最多两位小数，例如 1200.00（服务端不替你四舍五入）")
    if canonical.is_zero():
        canonical = canonical.copy_abs()
    return format(canonical, "f")


def input_text(value):
    """数字形态的文本入参 → 字符串；其余原样返回。

    **为什么需要它。** MCP 客户端会把「能解析成数字的字符串」自动转成 JSON
    数字 —— ``"1002"``（科目编码）``"12.78"``（金额）到了服务端就是 int/float。
    纯 ``str`` 的公参因此拒掉一条 agent 本来写对了的调用（``string_type``），
    而 agent 改不掉：它写的本来就是字符串。

    **整值去掉小数点**：``1002.0`` 与 ``"1002"`` 是同一个编码，留着 ``".0"``
    会让子串匹配静默查不到（0 条比报错糟）。非有限值、布尔与其它类型**原样
    返回**，交给类型校验照旧拒掉 —— 这里只做形状转换，不做取舍。

    **静默丢失**：前导零在数字形态里已经没了（``"0101"`` → ``101``），
    这是客户端那一步转的，服务端补不回来。
    """
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, float, Decimal)):
        try:
            d = Decimal(str(value))
        except (DecimalException, ArithmeticError, TypeError):
            return value
        if not d.is_finite():
            return value
        if d == d.to_integral_value():
            return format(d.to_integral_value(), "f")
        return format(d, "f")
    return value


def period_label(year: int, month: int) -> str:
    return f"{year}-{month:02d}"


#: 汇总行标签（审计 P2-13）。
#:
#: 放在 util 而不是各自留在导入器里，是因为**两个导入器都需要它**：
#: 期初余额导入早就做了标签过滤，凭证导入却只有结构性判据，于是同一份
#: 用友表，期初能剔干净、凭证会漏 —— 漏掉的那一行会把
#: 「找不到科目「合计」」挂到**前一张真实凭证**头上，而那张凭证因此被判
#: 不通过、静默地不进库。各写一份迟早会再次对不上。
SUMMARY_LABELS = frozenset({
    "资产小计", "负债小计", "权益小计", "损益小计",
    "合计", "总计", "本页合计", "累计", "本年累计",
})


def is_summary_label(*texts: str | None) -> bool:
    """这一行是不是「资产小计 / 合计 / 本年累计」这类汇总行。

    两列都判一遍：真实文件里标签常写在「科目编码」列、名称列留空，
    但别的版本会写进名称列。

    **必须整行剔除、不能当普通数据行**：这些行是**已经加总过的数**
    （合计行的借贷 = 明细行加总），当成科目会重复计入，合计直接翻倍。
    **也不能报成错误**：它不是用户的错，报错等于让人去改一张没错的表。

    匹配前先去空白 —— 表里写「本页 合计」也是同一行。
    """
    for text in texts:
        compact = re.sub(r"\s+", "", text or "")
        if compact and compact in SUMMARY_LABELS:
            return True
    return False


def constraint_name(exc: Exception) -> str:
    """从数据库异常里取出**被违反的约束名**。

    撞号要翻成人话，但翻之前必须先认得出是哪一条约束：
    别的唯一约束（外键指向不存在、字段非空）撞上时报「凭证号重复」是**假话**，
    用户会照着去改一个根本没问题的字段。所以「凡 IntegrityError 都当撞号」
    这种写法在这里是错的。
    """
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    return str(getattr(diag, "constraint_name", "") or "")


def find_period(db, book_id: int, d: date):
    """按凭证日期定位所属会计期间。"""
    from app.models import Period
    from sqlalchemy import select

    period = db.scalar(
        select(Period).where(
            Period.book_id == book_id,
            Period.year == d.year,
            Period.month == d.month,
        )
    )
    if period is None:
        raise ValueError(f"{d.year}-{d.month:02d} 不在本账套的会计期间范围内")
    return period


# 审计 P3-3：``previous_period`` 曾在这里定义，**全仓没有任何调用点** ——
# 它是一份死代码。留着它的问题不是「多几行」，而是**同一语义有三份实现**：
# 死代码一份、``accounting/periods.py`` 里内联一份、
# ``accounting/vouchers.py`` 里再内联一份。将来改口径只改一处是必然的。
#
# 所以它被删掉了，而不是反过来让两处内联都改调它 —— 那要把
# ``vouchers.py`` 一起动，而 ``vouchers.py`` 的两处内联口径本就与它一致
# （同账套 ord-1），删掉死代码已经消掉了「三份」里的第三份。
# 剩下的两处内联各自在各自的服务层里，是有意保持的（它们查的是
# 「上一期结没结账」这个局部判据，不是通用工具）。

