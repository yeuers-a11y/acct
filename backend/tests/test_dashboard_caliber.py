"""工作台的取数口径。

前面这些测的是**纯函数**；最后一节连库，测资产负债那块取数。

这两处算反了都不会报错，只会让看板把「收入」说成「费用」、
把「涨了 8 万」说成「跌了 100%」。所以用最小代价把它们钉住。
"""
from decimal import Decimal
from types import SimpleNamespace

from app.accounting.dashboard import _split_totals
from app.api.dashboard import _mom_base, _months_through, _net_change, _parse_period, _pct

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


# ---- 顶栏的月份（``period``）----
#
# 用户 2026-11-24：「kpi这里应该受右上角月份的控制。不然我就只能看到最后
# 一个结账月份的同比和环比了。」所以整屏的「本期」要跟着顶栏走，**趋势图、
# 利润柱与数据表除外** —— 那三块是整年的形状。

def test_parse_period_ok():
    assert _parse_period("2026-03") == (2026, 3)
    assert _parse_period("2026-12") == (2026, 12)


def test_parse_period_bad_input_falls_back_to_none():
    """给不出来就当没选 —— 退回「最后一个有凭证的期间」，不报 400。

    工作台只是看数：顶栏传了个认不出的值，给一屏数比给一个红框有用。
    """
    for bad in (
        None, "", "2026", "2026-3x", "2026-13", "2026-00", "-2026-03",
        "0-01", "26-03", "1899-12", "10000-01",
        "999999999999999999999-01",
    ):
        assert _parse_period(bad) is None, bad


def _m(month, posted=True):
    return {"period": f"2026-{month:02d}", "month": month, "has_vouchers": posted}


def test_累计同比截到选中月():
    """选 3 月时，累计同比只该用 1~3 月的行。

    不截的话，累计是「1~3 月」、同比是「1~10 月」—— 两个百分比比的是
    两段长短不同的时间，却会被当成同一件事写进汇报。
    """
    rows = [_m(1), _m(2), _m(3), _m(5), _m(10)]
    assert [r["month"] for r in _months_through(rows, 3)] == [1, 2, 3]
    # 截到年末不丢任何一行（含中间跳号的那种）
    assert [r["month"] for r in _months_through(rows, 12)] == [1, 2, 3, 5, 10]
    assert _months_through(rows, 0) == []


def test_环比基期跳过没凭证的月份():
    """上个月一张凭证都没有时，基期退到再上一个月 —— 不是拿 0 去比。

    0 当基数算出来的是「-100%」，那个百分比比的不是同一件事。
    """
    months = [_m(1), _m(2, posted=False), _m(3)]
    assert _mom_base(months, 2)["month"] == 1
    assert _mom_base(months, 1)["month"] == 1


def test_一月的环比基期是上一年十二月():
    """只看本年的话，每年 1 月的环比永远是空的 —— 而日历上它明明有上一期。"""
    months = [_m(1), _m(2)]
    prior = [{**_m(11), "period": "2025-11"}, {**_m(12), "period": "2025-12"}]
    assert _mom_base(months, 0, prior)["period"] == "2025-12"
    # 上一年 12 月没凭证时，退到 11 月
    prior_blank = [{**_m(11), "period": "2025-11"},
                   {**_m(12, posted=False), "period": "2025-12"}]
    assert _mom_base(months, 0, prior_blank)["period"] == "2025-11"
    # 上一年根本没有期间：给不出环比，而不是给一个错的
    assert _mom_base(months, 0, []) is None
    assert _mom_base(months, 0) is None


def test_不是一月就不许跑到上一年去取基期():
    """跨年只在「本年第一个期间」发生。3 月没有基期，就该是 None。"""
    months = [_m(1, posted=False), _m(3)]
    prior = [{**_m(12), "period": "2025-12"}]
    assert _mom_base(months, 1, prior) is None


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


# ---- 选中月份之后，整屏跟着走 ----
#
# 一条用例把「累计 / 本期 / 构成 / 期末 / 五年柱」一起钉住：它们必须落在
# **同一段区间**上。只测其中一块的话，剩下几块悄悄停在「最后有凭证的月份」
# 也照样绿 —— 而顶栏写着 2 月、卡片写着 5 月，正是用户报的那个问题。

def _seed(book, make_voucher):
    """1 月 1000、2 月 2000 收入 + 300 费用、4 月无凭证、5 月 4000 收入。"""
    make_voucher("2026-01-05", dr=[("1001", 1000, "收租")],
                 cr=[("5001", 1000, "收租")], posted=True)
    make_voucher("2026-02-05", dr=[("1001", 2000, "收租")],
                 cr=[("5001", 2000, "收租")], posted=True)
    make_voucher("2026-02-06", dr=[("560206", 300, "物业费")],
                 cr=[("1001", 300, "物业费")], posted=True)
    make_voucher("2026-05-05", dr=[("1001", 4000, "收租")],
                 cr=[("5001", 4000, "收租")], posted=True)


def _get(client, auth, book, **params):
    r = client.get(f"/api/books/{book.id}/dashboard", headers=auth,
                   params={"level": 1, **params})
    assert r.status_code == 200, r.text
    return r.json()


def test_工作台接口越界年度在请求层拒绝(client, auth, book):
    r = client.get(f"/api/books/{book.id}/dashboard", headers=auth,
                   params={"year": 2147483648})
    assert r.status_code == 422


def test_工作台整屏固定同一数据库快照(db, book, monkeypatch):
    from sqlalchemy import select, update

    from app.api import dashboard as dashboard_api
    from app.core.db import SessionLocal
    from app.ledger import cache as ledger_cache
    from app.models import Book

    ledger_cache.clear_all()
    seen = {}

    def probe(_book, db, _picked, _year, _level):
        seen["before"] = db.scalar(
            select(Book.data_version).where(Book.id == book.id))
        with SessionLocal() as other:
            other.execute(
                update(Book)
                .where(Book.id == book.id)
                .values(data_version=Book.data_version + 1)
            )
            other.commit()
        seen["after"] = db.scalar(
            select(Book.data_version).where(Book.id == book.id))
        return {"ok": True}

    monkeypatch.setattr(dashboard_api, "_compute_overview", probe)
    try:
        result = dashboard_api.overview(
            book.id, book=book, db=db, year=None, period=None, level=2)
    finally:
        ledger_cache.clear_all()

    assert result == {"ok": True}
    assert seen["after"] == seen["before"]


def test_选中月份决定本期与累计(db, client, auth, book, make_voucher):
    _seed(book, make_voucher)
    d = _get(client, auth, book, period="2026-02")

    kpi = d["kpi"]
    assert kpi["period"] == "2026-02"
    assert kpi["income"] == "2000.00"
    assert kpi["expense"] == "300.00"
    # 累计是 1~2 月，不是 1~5 月
    assert kpi["ytd"]["income"] == "3000.00"
    assert kpi["ytd"]["expense"] == "300.00"
    assert kpi["ytd"]["net"] == "2700.00"
    # 环比比的是 1 月（上一个有凭证的月份）
    assert kpi["mom"]["basis"] == "2026-02 对 2026-01"
    assert kpi["mom"]["income"] == "100.00"
    # 期末也是 2 月末
    assert d["balance"]["period"] == "2026-02"
    # 构成截到 2 月
    assert d["income_breakdown"]["total"] == "3000.00"
    # 五年柱里的本年也截到 2 月：3000 − 300
    assert [r for r in d["years_net"] if r["year"] == 2026][0]["net"] == "2700.00"
    # **趋势图不截**：整年一直到最后一个有凭证的月份。
    assert [m["period"] for m in d["months"]][-1] == "2026-05"
    assert len(d["months"]) == 5


def test_不传月份时退回最后一个有凭证的期间(db, client, auth, book, make_voucher):
    _seed(book, make_voucher)
    d = _get(client, auth, book)
    assert d["kpi"]["period"] == "2026-05"
    assert d["kpi"]["ytd"]["income"] == "7000.00"
    assert d["balance"]["period"] == "2026-05"


def test_越界期间的年度也退回最后一个有凭证的期间(
    db, client, auth, book, make_voucher,
):
    _seed(book, make_voucher)
    d = _get(client, auth, book, period="10000-01")
    assert d["year"] == 2026
    assert d["kpi"]["period"] == "2026-05"


def test_选中没有凭证的月份_显示这个月而不是偷偷换回上个月(
        db, client, auth, book, make_voucher):
    """顶栏写着 4 月，卡片就得是 4 月。

    4 月一笔都没有：金额照实是 0，但**不给环比/同比** —— 0 对上一个有
    凭证的月份算出来是 -100%，那不是「掉了」，是「这个月还没录」。
    前端靠 ``has_vouchers`` 把这个月显示成「—」。
    """
    _seed(book, make_voucher)
    d = _get(client, auth, book, period="2026-04")

    kpi = d["kpi"]
    assert kpi["period"] == "2026-04"
    assert kpi["has_vouchers"] is False
    assert kpi["income"] == "0.00" and kpi["expense"] == "0.00"
    assert kpi["mom"] is None
    assert kpi["yoy"] is None
    # 累计仍然是有意义的：截至 4 月末就是前三个月的累计
    assert kpi["ytd"]["income"] == "3000.00"
    # **「截至」要写实际覆盖到的那个月**：4 月没参与计算，写「截至 2026-04」
    # 就是替它把话说满了。
    assert kpi["ytd"]["through"] == "2026-02"
    assert d["years_net_through"] == 2
    # 期末也必须是**实际记到的那个月**：4 月没记账，余额一分没动，
    # 写「2026-04 期末」等于说这个月结过账了。
    assert d["balance"]["period"] == "2026-02"
    assert any("还没有凭证" in n for n in d["notes"])


def test_选中月不在这一年时退回并说明(db, client, auth, book, make_voucher):
    _seed(book, make_voucher)
    d = _get(client, auth, book, period="2026-13")   # 认不出来
    assert d["kpi"]["period"] == "2026-05"   # 退回最后一个有凭证的期间
    # 这一年根本没有期间：给空态，而不是拿别的年份顶上 —— 顶上来的数
    # 挂着一个不相干的年份，比空更糟。
    d2 = _get(client, auth, book, period="2031-03")
    assert d2["kpi"] is None and d2["months"] == []
    assert any("2031" in n for n in d2["notes"])


def test_上一年没数据时累计同比给空而不是拿本年自己比(
        db, client, auth, book, make_voucher):
    """账套只有 2026 年：累计同比必须是 None，并且说明原因。

    退而求其次拿本年自己跟自己比、或者拿一个 0 当分母，都会造出一个
    「看着有、其实没意义」的百分比 —— 那正是这一节要拦的东西。
    """
    _seed(book, make_voucher)
    d = _get(client, auth, book, period="2026-02")
    assert d["kpi"]["ytd"]["yoy"] is None
    assert any("没有可比的同期数据" in n for n in d["notes"])


# ---- 同比的月份集合必须与累计金额一致 ----

def test_区间跳号时逐个月列出来():
    """同期的月份可能中间缺一个月：不能把它写成「1-5 月」——
    那样读者会以为 5 个月都比了，实际只比了 3 个。"""
    from app.accounting.dashboard import span_label

    assert span_label(2026, [1, 2, 3]) == "2026年1-3月"
    assert span_label(2026, [5]) == "2026年5月"
    assert span_label(2026, [3, 5]) == "2026年3月、5月"


def _book_since(db, admin_user, year=2025, month=1, until=None):
    """从某个年月起的账套，**下一年也备好**（``until`` 指定就一直备到那年）。

    ``book`` 夹具只有 2026 一年、且 1 月起，测不了跨年同比与「首年从启用月
    开始」这两件事。
    """
    import uuid
    from datetime import datetime, timezone

    from app.accounting.periods import create_periods, ensure_periods
    from app.accounting.years import copy_chart, ensure_book_year
    from app.models import Book, UserBook
    from app.seed.chart_of_accounts import install_chart

    tag = uuid.uuid4().hex[:8]
    b = Book(company_name=f"测试公司{tag}", name=f"账套{tag}",
             start_year=year, start_month=month)
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, year)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=b.id, role="OWNER"))
    for y in range(year + 1, (until or year + 1) + 1):
        ensure_book_year(db, b, y)
        ensure_periods(db, b, y)
        copy_chart(db, b.id, year, y)
    db.commit()
    db.refresh(b)
    return b


def test_上年缺一个月时累计同比不给(db, client, auth, admin_user):
    """累计 5,000（本年 5 个月）而同比只能凑出 4 个月时，**不给这个百分比**。

    4,000 对 4,000 的同比挂在 5,000 旁边，读者只会当成 5,000 的同比 ——
    两段不同月份的百分比，比一个不给更糟。缺的是哪个月要说出来。
    """
    from tests.conftest import build_voucher_factory

    book = _book_since(db, admin_user)
    mk = build_voucher_factory(db, book, admin_user)

    def inc(day):
        mk(day, dr=[("1001", 1000, "收租")], cr=[("5001", 1000, "收租")], posted=True)

    # 2025 缺 5 月；2026 年 3-7 月都有
    for day in ("2025-03-05", "2025-04-05", "2025-06-05", "2025-07-05"):
        inc(day)
    for day in ("2026-03-05", "2026-04-05", "2026-05-05", "2026-06-05", "2026-07-05"):
        inc(day)

    d = _get(client, auth, book, period="2026-07")
    assert d["kpi"]["ytd"]["income"] == "5000.00"
    assert d["kpi"]["ytd"]["yoy"] is None
    assert any("2025年5月" in n for n in d["notes"]), d["notes"]
    # 原因也要有一份**给卡片用**的短句：页面不渲染 notes。
    assert d["kpi"]["ytd"]["yoy_gap"] == "同比缺 2025年5月"
    # 顶层那份同期序列也截到当月：同一个响应里不能有两个同比区间。
    assert [m["period"] for m in d["yoy"]["months"]] == [
        "2026-03", "2026-04", "2026-06", "2026-07"]
    assert d["yoy"]["basis"] == "2026年3月、4月、6月、7月 对 2025年同期"


def test_两年月份齐时累计同比照常给(db, client, auth, admin_user):
    """同样两本账，上年一个不缺时同比要给出来 —— 别把「不给」变成常态。"""
    from tests.conftest import build_voucher_factory

    book = _book_since(db, admin_user)
    mk = build_voucher_factory(db, book, admin_user)

    def inc(year, month, amount):
        mk(f"{year}-{month:02d}-05", dr=[("1001", amount, "收租")],
           cr=[("5001", amount, "收租")], posted=True)

    inc(2025, 3, 800)
    inc(2025, 4, 800)
    inc(2026, 3, 1000)
    inc(2026, 4, 1000)

    d = _get(client, auth, book, period="2026-04")
    ytd_yoy = d["kpi"]["ytd"]["yoy"]
    assert ytd_yoy["basis"] == "2026年3-4月 对 2025年同期"
    assert ytd_yoy["months"] == 2
    assert ytd_yoy["income"] == "25.00"    # 2000 对 1600


def test_迷你柱各年从自己的一月起算(db, admin_user):
    """账套 2025-03 起账：2025 年只有 3–12 月，2026 年有 1–12 月。

    开头不能跨年对齐到共同的启用月 —— 那样 2026 年的 1、2 月会被**永久**剔掉，
    越往后每年都比人家少两个月。首年缺的月份利润按 0 计就好，图注一律说 1 月起。
    """
    from tests.conftest import build_voucher_factory
    from app.accounting.dashboard import yearly_net

    book = _book_since(db, admin_user, 2025, 3)
    mk = build_voucher_factory(db, book, admin_user)

    def inc(day, amount):
        mk(day, dr=[("1001", amount, "收租")], cr=[("5001", amount, "收租")], posted=True)

    inc("2025-03-05", 1000)
    inc("2026-01-05", 500)     # 首年没有 1 月，但这一年有，得算进来
    inc("2026-04-05", 200)

    rows = {x["year"]: x for x in yearly_net(db, book, [2025, 2026], through_month=10)}
    assert rows[2025]["income"] == D("1000.00")
    assert rows[2026]["income"] == D("700.00")


def test_迷你柱最多六年(db, client, auth, admin_user):
    """账套 2020 年起账、顶栏停在 2026 年：柱子只取最近六年（2021–2026）。

    六年是这个图能看清楚的宽度上限，再往前堆只会把柱子压细。
    """
    book = _book_since(db, admin_user, 2020, 1, until=2026)
    d = _get(client, auth, book, period="2026-01")
    assert [r["year"] for r in d["years_net"]] == [2021, 2022, 2023, 2024, 2025, 2026]
