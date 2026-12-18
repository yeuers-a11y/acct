"""MCP 提案的**金额入参**：字符串与数字都要能用，而且**待遇一样**。

**为什么有这一组。** 客户端会把「能解析成数字的字符串」自动转成 JSON
数字 —— 调用方写 ``"12.78"``，到服务端就是 float ``12.78``。而提案的
金额校验原来只认两位小数的字符串，于是**任何金额都会被先一步拒掉**：
写成纯数字串会被转走，写成非数字串（逗号、货币符号）过不了格式校验，
两条路互相封死。这条通道对金额而言是死的。

所以入参两种形态都收，并且都归一成两位小数的字符串。**关键不是「都收」，
而是「收得一样」**：写哪种写法根本不由调用方决定（是客户端改写的），
若两种写法待遇不同，同一笔业务就可能因客户端的一次转换而从通过变成被拒。
因此：

* 字符串与数字**走同一份归一**（``util.amount_text``）；
* 金额**最多两位小数**（``"1200"`` → ``"1200.00"``），超出的写法一律拒
  （``12.678``）—— 悄悄四舍五入就是悄悄改账，报错比改数好；
* 空串、空值、布尔、NaN、无穷大、千分位与货币符号、超量级 ⇒ 拒。

**这组用例是纯函数的**，不碰库：金额归一这一步不该需要一条数据库连接才
验得了。端到端那一条（数字型金额真的能提提案）放在
``test_mcp_proposal_tools.py`` 里。
"""
from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.accounting.mcp_proposals import ProposalEntryIn


def _entry(amount) -> ProposalEntryIn:
    return ProposalEntryIn(subject_id=1, direction="DEBIT", amount=amount,
                           summary="测试")


@pytest.mark.parametrize("raw, expected", [
    ("12.78", "12.78"),      # 原来就认的那一种
    (12.78, "12.78"),        # 客户端把上面那个字符串转成了 float
    (1200, "1200.00"),       # 转成了 int —— 整数也一样要能用
    ("1200.00", "1200.00"),
    ("1200", "1200.00"),     # 字符串这条路也认整数写法：两种写法同待遇
    (12.7, "12.70"),         # 少一位的小数补齐，不改数
    ("12.7", "12.70"),
    (-12.78, "-12.78"),      # 红字
    ("-12.78", "-12.78"),
    (0, "0.00"),
    ("0", "0.00"),
    (Decimal("88.80"), "88.80"),
    ("9999999999999.99", "9999999999999.99"),   # 单笔上限
])
def test_数字与字符串都归一成两位小数的字符串(raw, expected):
    assert _entry(raw).amount == expected


@pytest.mark.parametrize("raw", [
    12.678,                  # 超过两位小数：拒，不四舍五入
    "12.678",
    0.1 + 0.2,               # 浮点残留
    Decimal("1e999999999999999999"),
    99999999999999.99,       # 16 位有效数字：float 装不下分，会丢分
    "99999999999999.99",     # 字符串同理：超过线就拆单，两种写法同待遇
    float("nan"),
    float("inf"),
    True,                    # bool 是 int 的子类 —— 不是金额
    None,
    "",
    "1,150.92",              # 千分位：不是合法 JSON 数字，原样传到服务端
    "12.78元",
])
def test_落不到两位小数的写法一律拒(raw):
    with pytest.raises(ValidationError):
        _entry(raw)


@pytest.mark.parametrize("raw", ["12.78", "1200", "0.5", "-3.20", "999.99"])
def test_同一种金额写成字符串或数字待遇完全一样(raw):
    """**这是这一组最要紧的一条**：写法只影响传输，不影响结果。

    写哪种写法不由调用方决定（客户端会转）。若字符串被拒、数字通过，
    这条通道就还是半死的 —— agent 拿到一个与服务端契约无关的失败。
    """
    as_text = _entry(raw).amount
    as_number = _entry(Decimal(raw)).amount      # 数字形态（不经浮点）
    assert as_text == as_number
    assert as_text == format(Decimal(raw).quantize(Decimal("0.01")), "f")


def test_同一个金额写成字符串或数字得到同一个提案载荷():
    """两种写法必须归一成**同一个**值 —— 否则幂等键会算出两个摘要。

    同一批业务用同一把幂等键重试时，如果客户端这次传数字、上次传字符串，
    就不该被判成「同键不同载荷」的冲突。
    """
    assert _entry("12.78").model_dump() == _entry(12.78).model_dump()
    assert _entry("1200.00").model_dump() == _entry(1200).model_dump()
    assert _entry("1200").model_dump() == _entry(1200).model_dump()
