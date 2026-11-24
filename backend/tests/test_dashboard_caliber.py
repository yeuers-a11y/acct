"""工作台的取数口径。

前面这些测的是**纯函数**；最后一节连库，测资产负债那块取数。

这两处算反了都不会报错，只会让看板把「收入」说成「费用」、
把「涨了 8 万」说成「跌了 100%」。所以用最小代价把它们钉住。
"""
from decimal import Decimal
from types import SimpleNamespace

from app.accounting.dashboard import _split_totals
from app.api.dashboard import _net_change, _pct

D = Decimal


def subj(id_, direction):
    """_split_totals 只用到 id 与 direction，不需要真的 ORM 实例。"""
    return SimpleNamespace(id=id_, direction=direction)


def test_credit_subject_counts_as_income():
    income, expense = _split_totals(
        [subj(1, "CREDIT")],
        {1: (D("0"), D("1000.00"))},
    )
    assert (income, expense) == (D("1000.00"), D("0"))


def test_debit_subject_counts_as_expense():
    income, expense = _split_totals(
        [subj(1, "DEBIT")],
        {1: (D("400.00"), D("0"))},
    )
    assert (income, expense) == (D("0"), D("400.00"))


def test_red_letter_reduces_both_sides():
    """红字冲销（负数）：收入科目的借方发生额是真金白银的**减收**，
    费用的贷方发生额是**减费**。两者都不能被当成 0 抹掉。"""
    subjects = [subj(1, "CREDIT"), subj(2, "DEBIT")]
    moves = {
        1: (D("300.00"), D("1000.00")),   # 贷记 1000、借记 300 → 净收入 700
        2: (D("500.00"), D("200.00")),    # 借记 500、贷记 200 → 净费用 300
    }
    income, expense = _split_totals(subjects, moves)
    assert income == D("700.00")
    assert expense == D("300.00")


def test_missing_subject_is_zero_not_error():
    """没有发生额的科目不出现在 moves 里 —— 当 0，不能 KeyError。"""
    income, expense = _split_totals([subj(9, "CREDIT")], {})
    assert (income, expense) == (D("0"), D("0"))


def test_pct_basis_zero_is_none():
    """基数为 0 时「涨了多少 %」没有定义。给 0 或 100 都是把
    「不可比」说成「没变」/「翻倍」。"""
    assert _pct(D("80000"), D("0")) is None


def test_pct_normal_cases():
    assert _pct(D("110"), D("100")) == "10.00"
    assert _pct(D("90"), D("100")) == "-10.00"
    assert _pct(D("100"), D("100")) == "0.00"


def test_pct_is_decimal_not_float():
    """0.1 + 0.2 那一类浮点尾巴不能出现在百分比上。"""
    assert _pct(D("100.10"), D("100.00")) == "0.10"


# ---- 净额：负数基期不能给百分比 ----

def test_net_turnaround_from_loss():
    """亏 1 万转盈 1 万 —— 百分比算出来是 -200%，方向是反的。"""
    assert _net_change(D("10000"), D("-10000")) == {"text": "由亏转盈", "dir": 1}


def test_net_loss_widens():
    assert _net_change(D("-20000"), D("-10000")) == {"text": "亏损扩大", "dir": -1}


def test_net_loss_narrows():
    assert _net_change(D("-5000"), D("-10000")) == {"text": "亏损收窄", "dir": 1}


def test_net_swings_to_loss():
    """盈转亏：正基期下百分比本身也反（-200%），同样改说方向词。"""
    assert _net_change(D("-10000"), D("10000")) == {"text": "由盈转亏", "dir": -1}


def test_net_positive_both_sides_uses_pct():
    assert _net_change(D("110"), D("100")) == {"text": "10.00%", "dir": 1}
    assert _net_change(D("90"), D("100")) == {"text": "-10.00%", "dir": -1}
    assert _net_change(D("100"), D("100")) == {"text": "0.00%", "dir": 0}


def test_net_zero_base_is_none():
    assert _net_change(D("80000"), D("0")) is None


# ---- 资产负债：连库测（取正负号那一步错了不会报错）----
#
# 纯函数测不到这一块：资产取借方余额、负债与权益取贷方余额，
# 哪一步反了都不报错 —— 恒等式照样成立（两边一起反），
# 只有拿**具体数字**去比才看得出来。

def test_资产负债三项与科目余额表同源(db, book, periods, make_voucher):
    """收 1000、付 300 之后：资产 700、负债 0、权益合计 700。

    权益分两段：已结转 0 + 未结转损益 700 —— 末期没结账时
    损益还挂在损益科目上，资产那边已经含了这笔钱，权益那边没含。
    """
    from app.accounting.dashboard import balance_summary

    make_voucher("2026-05-10", dr=[("1001", 1000, "收租")],
                 cr=[("5001", 1000, "收租")], posted=True)
    make_voucher("2026-06-10", dr=[("560206", 300, "物业费")],
                 cr=[("1001", 300, "物业费")], posted=True)

    b = balance_summary(db, book, 2026, periods[12])
    assert b["assets"] == D("700.00")
    assert b["liabilities"] == D("0.00")
    assert b["equity"] == D("0.00")
    assert b["unposted_pl"] == D("700.00")
    assert b["equity_total"] == D("700.00")
    assert b["balanced"] is True


def test_累计亏损时权益是负数不是绝对值(db, book, periods, make_voucher):
    """欠着 1000 的货款、亏了 300 —— 权益是 **-300**。

    取绝对值会把「亏了 300」显示成「权益 300」，一个亏损的公司
    看起来像个有钱的。
    """
    from app.accounting.dashboard import balance_summary

    make_voucher("2026-05-10", dr=[("1001", 1000, "垫付")],
                 cr=[("2202", 1000, "赊账")], posted=True)
    make_voucher("2026-06-10", dr=[("560206", 300, "物业费")],
                 cr=[("1001", 300, "物业费")], posted=True)

    b = balance_summary(db, book, 2026, periods[12])
    assert b["assets"] == D("700.00")
    assert b["liabilities"] == D("1000.00")
    assert b["unposted_pl"] == D("-300.00")
    assert b["equity_total"] == D("-300.00")
    assert b["balanced"] is True
