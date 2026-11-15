"""结转损益重做时的**凭证号**：不能留空号。

用户报的现象：期末结账 → 结转损益，结转之后凭证号出现断号
（用户自己不确定复现条件）。

根因在 ``carry_forward_profit`` 的「先删旧、再重算」：删掉的结转凭证把号
释放了，而新凭证走 ``next_voucher_no``（本期**最大**号 + 1）。**当被删掉的
号不是期末那几张时**（后面还录了手工凭证），新凭证从末尾接着发，被删掉的
号就永远空在那里 —— 而号段有洞的月份「整理就绪」体检判 blocking：
既不能记账也不能结账（``organize.assert_tidy``）。

修法：新结转凭证**沿用被删掉的那几个号**。号段不动，别人的凭证号也不动
（整理凭证会重排号，纸质凭证按号装订就对不上了）。
"""
from __future__ import annotations

from sqlalchemy import select

from app.accounting import organize as svc_organize
from app.accounting.periods import carry_forward_profit
from app.accounting.vouchers import post_vouchers
from app.models import Voucher


def _nos(db, period) -> list[str]:
    return sorted(v.voucher_no for v in db.scalars(
        select(Voucher).where(Voucher.period_id == period.id)).all())


def test_重做结转损益不留空号(db, book, periods, subjects, admin_user, make_voucher):
    """结转 → 又录了手工凭证 → 重做结转：号段必须仍然连续。

    这是用户报的那条路：重做结转时旧的两张结转凭证被删掉，而手工凭证已经
    占住了后面的号 —— 新凭证若从末尾接着发，被删掉的号就成了永久的洞。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    first = carry_forward_profit(db, book.id, p, admin_user)
    assert first["vouchers"], "前置：第一次结转应当生成凭证"

    # 结转之后又录了一张手工凭证 —— 号排在结转凭证**后面**。
    # 日期取月末：凭证号要比日期大（期中的号），否则「时序不对」体检
    # 会先把这个月判死，测的就不是号段这件事了。
    make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")])

    carry_forward_profit(db, book.id, p, admin_user)

    assert _nos(db, p) == ["记0001", "记0002", "记0003"], (
        "重做结转之后号段断了："
        f"{_nos(db, p)} —— 删掉的结转凭证的号应当被新凭证接着用")


def test_重做结转之后体检不报断号(db, book, periods, subjects, admin_user, make_voucher):
    """断号不只是「看着别扭」—— 号段有洞的月份**既不能记账也不能结账**。

    所以判据用系统自己那份体检（``organize.check_period``），不是自己数一遍号。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    carry_forward_profit(db, book.id, p, admin_user)
    make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")])

    carry_forward_profit(db, book.id, p, admin_user)

    db.expire_all()
    rep = svc_organize.check_period(db, p)
    assert rep["gaps"] == [], f"重做结转之后体检报断号：{rep['gaps']}"
    assert not rep["blocking"], f"重做结转之后体检判死：{rep['blocking']}"


def test_重做已记账的结转凭证做得到(db, book, periods, subjects, admin_user,
                                 make_voucher):
    """旧结转凭证**已记账**时，重做也得做得成。

    记账之后重做结转是常事（金额算错了，改完再结一次）。
    留洞的那版会在这里被「整理就绪」体检拦下、整段回滚 ——
    用户反复点「重新结转」都做不成，提示里让人去点「整理凭证」也没用
    （库里根本没有洞可补），是一条死路。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    carry_forward_profit(db, book.id, p, admin_user)
    # 把结转凭证记上账（重做时要保持「已记账」这个状态）
    # 走真实的记账服务：记账前有「整理就绪」体检，正是它把留洞的那版
    # 拦下来 —— 直接改库里的 status 会绕过这道闸，测的就不是真实路径了。
    ids = [v.id for v in db.scalars(select(Voucher).where(
        Voucher.period_id == p.id, Voucher.source == "CARRY_FORWARD")).all()]
    post_vouchers(db, book.id, ids, admin_user)
    make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")],
                 posted=True)

    out = carry_forward_profit(db, book.id, p, admin_user)

    assert out["vouchers"], "重做结转没有生成凭证"
    assert _nos(db, p) == ["记0001", "记0002", "记0003"], _nos(db, p)


def test_重做结转损益不动手工凭证的号(db, book, periods, subjects, admin_user,
                                    make_voucher):
    """新结转凭证沿用被删掉的号，**别的手工凭证号一个都不许动**。

    整理凭证会把号重排 —— 纸质凭证按号装订，那样就对不上了。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    carry_forward_profit(db, book.id, p, admin_user)
    v = make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")])
    manual_no = v.voucher_no

    carry_forward_profit(db, book.id, p, admin_user)

    db.expire_all()
    still = db.get(Voucher, v.id)
    assert still.voucher_no == manual_no, (
        f"手工凭证的号被改了：{manual_no} → {still.voucher_no}")


def test_重做结转少一张时多出来的号要报出来(db, book, periods, subjects, admin_user,
                                          make_voucher):
    """结转凭证**变少**时，多出来的那个号补不回来 —— 但要**报出来**。

    这条是「消不掉的洞」：原来有成本费用类（两张结转），重做时那一侧被
    冲成 0（只剩一张），腾出来的高位号后面还站着手工凭证，没人接。
    重排手工凭证的号比留个洞更糟（纸质凭证按号装订），所以洞留着 ——
    但**不能静悄悄地留**：号段有洞的月份既不能记账也不能结账，
    用户不能以为「重做完了就干净了」。
    """
    p = periods[1]
    # 收入侧：贷 主营业务收入
    make_voucher("2026-01-10", dr=[("1002", 1000, "收款")], cr=[("5001", 1000, "收入")])
    # 成本费用侧：借 销售费用
    make_voucher("2026-01-10", dr=[("560101", 1000, "费用")], cr=[("1002", 1000, "付款")])
    first = carry_forward_profit(db, book.id, p, admin_user)
    assert len(first["vouchers"]) == 2, f"前置：应当生成两张结转凭证：{first['vouchers']}"

    # 把成本费用侧冲成 0（贷回去同额）—— 重做时那一侧就没有可结转的了
    make_voucher("2026-01-31", dr=[("1002", 1000, "收回")], cr=[("560101", 1000, "冲回")])

    out = carry_forward_profit(db, book.id, p, admin_user)

    assert len(out["vouchers"]) == 1, out["vouchers"]
    assert out["leftover"] == ["记0004"], (
        f"多出来的那个号要报出来（补不回来，但不能不吭声）：{out['leftover']}")


def test_重做结转多一张时号段仍然连续(db, book, periods, subjects, admin_user,
                                   make_voucher):
    """以前只有收入类、现在成本费用类也有了 —— 多出来的那张从末尾接。

    收入类那张**沿用旧号**，成本费用类那张没有旧号可接：从末尾发，
    但要用**同一个凭证字**（结转凭证里混进第二个字，体检直接判死）。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("1002", 1000, "收款")], cr=[("5001", 1000, "收入")])
    first = carry_forward_profit(db, book.id, p, admin_user)
    assert len(first["vouchers"]) == 1, first["vouchers"]
    # 结转之后又录了一张成本费用 —— 重做时结转要出两张
    make_voucher("2026-01-31", dr=[("560101", 1000, "费用")], cr=[("1002", 1000, "付款")])

    out = carry_forward_profit(db, book.id, p, admin_user)

    assert len(out["vouchers"]) == 2, out["vouchers"]
    assert out["leftover"] == [], out["leftover"]
    assert _nos(db, p) == ["记0001", "记0002", "记0003", "记0004"], (
        f"号段断了：{_nos(db, p)}")


def test_重做结转变少时空号在顶端之上就不算洞(db, book, periods, subjects, admin_user,
                                        make_voucher):
    """空出来的号落在号段**顶端之上**时，它根本不是洞 —— 不许报成「空出了 记0004」。

    断号的定义是「号段 1..最大序号里缺的那些号」。结转从 2 张变 1 张、空出来那个号
    本来就是最大的，压完之后最大值跟着降到它下面 —— 号段是连续的。报成洞会让界面
    说一句不成立的话（「这个月的号段有洞」）。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("1002", 1000, "收款")], cr=[("5001", 1000, "收入")])
    exp = make_voucher("2026-01-10", dr=[("560101", 1000, "费用")], cr=[("1002", 1000, "付款")])
    first = carry_forward_profit(db, book.id, p, admin_user)
    assert len(first["vouchers"]) == 2, first["vouchers"]

    # 把成本费用侧清成 0：删掉那张费用凭证（只造状态，走界面的删除入口也一样）。
    # 这样重做时只剩收入类一张，空出来的是记0004 —— 号段顶端那个。
    db.delete(db.get(Voucher, exp.id))
    db.flush()

    out = carry_forward_profit(db, book.id, p, admin_user)

    assert len(out["vouchers"]) == 1, out["vouchers"]
    assert out["leftover"] == [], (
        f"空出来的号在号段顶端之上、不是洞，不该报出来：{out['leftover']}")
    # 顺带钉住：这个期间前面那个洞（删掉的手工凭证）不关重做的事，也不该算在它头上
    db.expire_all()
    rep = svc_organize.check_period(db, p)
    assert "记0004" not in rep["gaps"], rep["gaps"]


def test_旧结转凭证的号不规范时也要报出空号(db, book, periods, subjects, admin_user,
                                        make_voucher):
    """旧号是 ``记2`` 这种非规范形态（导入的账套常带）时，空出来的号仍要报出来。

    这种号**不回收**（归一成 记0002 之后可能撞上库里已有的另一个号，重做会当场
    报错）。但它空出来的**序号**照样是个洞 —— 断号清单里写的是 记0002，
    拿旧号的原始串去比永远对不上，得按归一形式报。
    """
    from sqlalchemy import update
    from app.models import Voucher as V

    p = periods[1]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    first = carry_forward_profit(db, book.id, p, admin_user)
    cf_id = [v.id for v in db.scalars(select(Voucher).where(
        Voucher.period_id == p.id, Voucher.source == "CARRY_FORWARD")).all()][0]
    assert first["vouchers"] == ["记0002"]
    # 把那张结转凭证的号改成导入账套常见的三位形态（只改号，库里允许）
    db.execute(update(V).where(V.id == cf_id).values(voucher_no="记2"))
    db.flush()
    make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")])

    out = carry_forward_profit(db, book.id, p, admin_user)

    assert out["vouchers"] == ["记0004"], out["vouchers"]
    assert out["leftover"] == ["记0002"], (
        f"非规范旧号空出来的序号也要报出来（按归一形式）：{out['leftover']}")


def test_重做结转多一张时不会把要沿用的旧号发出去(db, book, periods, subjects, admin_user,
                                            make_voucher):
    """旧结转只有成本费用类、重做时要多出一张收入类 —— 先发号的那张别撞上旧号。

    没旧号可接的那张走「本期最大号 + 1」，而等着沿用的旧号这时**还没落库**、
    不算进「最大号」：先建它就可能正好发到旧号上，``create_voucher`` 当场报
    「号已经有一张了」，整次重做被打回。所以有旧号可接的那几张要先建。
    """
    p = periods[1]
    make_voucher("2026-01-05", dr=[("1002", 1000, "收款")], cr=[("5001", 1000, "收入")])
    contra = make_voucher("2026-01-06", dr=[("5001", 1000, "冲回")], cr=[("1002", 1000, "付款")])
    make_voucher("2026-01-07", dr=[("560101", 1000, "费用")], cr=[("1002", 1000, "付款")])

    first = carry_forward_profit(db, book.id, p, admin_user)
    assert first["vouchers"] == ["记0004"], (
        f"前置：收入侧被冲成 0，第一次只该出一张成本费用类的：{first['vouchers']}")

    # 删掉冲回那张 → 收入侧又有余额，重做时多出一张收入类（而且它排在草稿最前）
    db.delete(db.get(Voucher, contra.id))
    db.flush()

    out = carry_forward_profit(db, book.id, p, admin_user)

    assert len(out["vouchers"]) == 2, out["vouchers"]
    assert _nos(db, p) == ["记0001", "记0003", "记0004", "记0005"], (
        f"重做撞号或号段乱了：{_nos(db, p)}（记0002 是删掉冲回凭证留下的洞，与本次无关）")
    assert out["leftover"] == [], out["leftover"]
