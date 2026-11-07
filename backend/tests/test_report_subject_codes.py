"""报表科目编码提取：**全仓唯一一份**，完整与简写两种写法都认（审计 F06）。

原症状：缺科目提示只认 ``科目("编码",…)``，而报表设计器主路径产出的是
简写 ``("编码","口径")`` —— 指向不存在科目的报表按 0 计算、合计静默少一块，
``notices`` 里却一句话都没有。同一套「从公式里找科目」的判据以前在
evaluate / importer / 导入映射三处各写一条正则，互不认识。

本文件是**纯函数用例**，不碰数据库；需要数据库的端到端用例在
``test_audit_fix_report_fixes.py``。
"""
from __future__ import annotations

from app.reports.evaluate import KIND_MEASURES, ReportContext, caliber_conflicts
from app.reports.formula import replace_subject_codes, subject_calls, subject_codes


# ---------------------------------------------------------------- 提取


def test_完整写法与简写写法提出同一个编码():
    assert subject_codes('科目("1001","期末余额")') == ["1001"]
    assert subject_codes('("1001","期末余额")') == ["1001"]
    assert subject_codes('科目("1001","期末余额",{{本期}})') == ["1001"]
    assert subject_codes('("1001","期末余额",{{上期}})') == ["1001"]


def test_一条公式里的多个科目去重且保持顺序():
    src = '科目("1001","期末")+("1002","期初")-科目("1001","本期借方")'
    assert subject_codes(src) == ["1001", "1002"]
    assert subject_calls(src) == [("1001", "期末"), ("1002", "期初"),
                                  ("1001", "本期借方")]


def test_字符串字面量里的科目字样不算取数():
    # 正则会在这条里误抓 9999；token 化成字符串记号后就不会。
    assert subject_codes("IF(A1=1,'科目(\"9999\")',0)") == []
    assert subject_codes('IF(A1=1,"科目(""9999"")",0)') == []


def test_没有科目调用的算式不产生编码():
    assert subject_codes("合计(B2:B8)") == []
    assert subject_codes("C1-C2+四舍五入(C3/3,2)") == []
    assert subject_codes("1+2") == []


def test_括号分组里的字符串不算简写取数():
    # ``("1001")`` 没有顶层逗号，按分组处理、结果报「公式是文本」；
    # 它不是一次科目取数，不能悄悄报一个「缺科目 1001」。
    assert subject_codes('("1001")') == []


def test_语法错的公式不抛异常():
    # 词法能过、括号没闭合：编码照样提得出来（缺科目提示仍有意义）；
    # 词法都过不了（字符串未闭合 / 非法字符）时安静返回空，不升级成 500。
    assert subject_codes('科目("1001"') == ["1001"]
    assert subject_codes('科目("1001') == []
    assert subject_codes("1@2") == []


def test_编码两侧空格按去空格后的编码识别():
    assert subject_codes('科目(" 1001 ","期末余额")') == ["1001"]


# ---------------------------------------------------------------- 映射替换


def test_导入映射同时替换完整与简写两种写法():
    src = '科目("1001","期末余额")+("1002","期初余额")'
    got = replace_subject_codes(src, {"1001": "100101", "1002": "100201"})
    assert got == '科目("100101","期末余额")+("100201","期初余额")'


def test_导入映射不碰字符串字面量里的科目字样():
    src = "IF(A1=1,'科目(\"9999\")',0)"
    assert replace_subject_codes(src, {"9999": "8888"}) == src


def test_没有映射时不改公式():
    src = '科目("1001","期末余额")'
    assert replace_subject_codes(src, {}) is src


# ---------------------------------------------------------------- 缺科目提示


def _bare_ctx(formulas, subjects):
    """``missing_subject_codes`` 只读这两个属性；不建 DB 也能验它的判据。"""
    ctx = object.__new__(ReportContext)
    ctx.formulas = formulas
    ctx.subjects = subjects
    return ctx


def test_缺科目提示认简写形式():
    """审计 F06 的原触发路径：设计器主路径产出的简写。"""
    ctx = _bare_ctx({(1, 1): '("9999","期末余额")'}, {})
    assert ctx.missing_subject_codes() == ["9999"]
    # 存在的不报
    ctx = _bare_ctx({(1, 1): '("1001","期末余额")'}, {"1001": object()})
    assert ctx.missing_subject_codes() == []


# ---------------------------------------------------------------- 列口径一致性


def test_列口径与公式取数口径不一致时报出来():
    assert caliber_conflicts('("1001","期初余额")', "BALANCE_CLOSING") == ["期初余额"]
    assert caliber_conflicts('("1001","期末余额")', "BALANCE_CLOSING") == []
    assert caliber_conflicts('("1001","本期金额")', "PERIOD_AMOUNT") == []
    assert caliber_conflicts('("1001","本期金额")', "YTD_AMOUNT") == ["本期金额"]
    assert caliber_conflicts('("1001","本期借方")', "PERIOD_DEBIT") == []
    assert caliber_conflicts('("1001","本期贷方")', "PERIOD_DEBIT") == ["本期贷方"]


def test_单元格引用与合计不参与列口径判断():
    # 合计行的公式引用别的格子，本身没有取数口径；不能因此拒绝整列。
    assert caliber_conflicts("C1-C2-C3", "PERIOD_AMOUNT") == []
    assert caliber_conflicts("合计(B2:B8)", "YTD_AMOUNT") == []
    # FORMULA 列什么口径都允许
    assert caliber_conflicts('("1001","期末余额")', "FORMULA") == []


def test_口径不是字面量时保存期不拦():
    # 第二参数引用单元格：保存期看不出会取成哪个口径，交给求值期。
    assert caliber_conflicts('科目("1001",A1)', "BALANCE_CLOSING") == []


def test_列口径词表表达不了的口径不判冲突():
    """收口核验 D2：求值器支持、但没有任何列口径对应的取数项必须放行。

    设计器「读取一个科目的金额」下拉里有「借方累计 / 贷方累计」，求值器
    12 种口径也支持；列口径词表没有它们。以前保存时按「不在允许集合里」
    一律 400，于是设计器自己给的选项永远存不进去，且错误提示让用户去改
    一个做不到的列口径。
    """
    for measure in ("借方累计", "贷方累计"):
        assert caliber_conflicts(f'科目("1002","{measure}")', "BALANCE_CLOSING") == []
        assert caliber_conflicts(f'("1002","{measure}")', "PERIOD_AMOUNT") == []
    # 词表内的冲突照旧要抓
    assert caliber_conflicts('("1002","期初余额")', "BALANCE_CLOSING") == ["期初余额"]


def test_函数调用的字符串实参不算科目简写():
    """收口核验 D7：``IF("a","b","c")`` 的第一个实参不是科目编码。

    简写 ``("编码","口径")`` 只适用于**裸括号分组**；函数调用后面紧跟的
    字符串是普通实参。以前第二分支不判标识符，于是 ``IF("x",…)`` 会把
    ``x`` 报成「缺科目」，该格按 0 算，第二个实参像口径时还会 400。
    """
    assert subject_calls('IF("a","b","c")') == []
    assert subject_codes('IF("a","b","c")') == []
    assert subject_codes('IF(名称="甲",1,0)') == []
    # 函数实参里真正的科目调用仍要认出来
    assert subject_codes('四舍五入(科目("1002","期末余额"),2)') == ["1002"]
    # 裸括号简写不受影响
    assert subject_codes('1+("1002","期末余额")') == ["1002"]


def test_每个受管列口径都有允许值():
    assert set(KIND_MEASURES) == {
        "BALANCE_CLOSING", "BALANCE_OPENING", "PERIOD_AMOUNT",
        "YTD_AMOUNT", "PERIOD_DEBIT", "PERIOD_CREDIT",
    }
