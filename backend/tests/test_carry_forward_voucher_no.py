"""结转损益重做时的**凭证号**：结转凭证必须在本月最后，号段还不能留洞。

用户 2026-11-25 定的流程（用户原话）：「结转凭证应该在每个月的最后」，
所以「重新结转损益」改成三步：

1. 删掉旧的月末结转凭证；
2. 按「当前顺序」把本期凭证号**压紧**（整理凭证号）；
3. 生成新的结转凭证，发在**本期末尾**。

第 2 步是第 1 步的必然结果：旧结转凭证占的号若不在号段末尾，删掉它之后
那个号就空在中间 —— 新凭证从末尾接着发，结转凭证又不在最后；而那个洞还让
这个月既不能记账也不能结账（``organize.assert_tidy`` 是这两道闸门）。

代价是**别的凭证号会往前挪一格**（旧结转凭证之后的那几张）——
这是用户明确要的口径，与「整理凭证」按钮同源；改号清单在返回值里给用户看。
"""
from __future__ import annotations

from sqlalchemy import select

from app.accounting import organize as svc_organize
from app.accounting.periods import carry_forward_profit, preview_carry_forward
from app.accounting.vouchers import post_vouchers
from app.models import Voucher


def _nos(db, period) -> list[str]:
    return sorted(v.voucher_no for v in db.scalars(
        select(Voucher).where(Voucher.period_id == period.id)).all())


def _seq_of(no: str) -> int:
    return svc_organize.split_no(no)[1]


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
        f"{_nos(db, p)} —— 压紧号段之后号段应当是连续的")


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


def test_重做结转后结转凭证排在本月最后(db, book, periods, subjects, admin_user,
                                     make_voucher):
    """**用户 2026-11-25 提的核心要求**：结转凭证必须在本月的最后。

    旧的做法是「新凭证沿用旧结转凭证的号」—— 旧结转凭证不在末尾时
    （后面还录了手工凭证），新结转凭证就跟着待在中间，不在最后。
    现在的流程是「删旧 → 按当前顺序整理凭证号 → 生成新的」，
    新结转凭证发在**本期的最大号**上。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    carry_forward_profit(db, book.id, p, admin_user)
    # 结转之后又录了一张手工凭证 —— 它排在结转凭证**后面**。
    # 日期取月末：号大的那张日期不能更早，否则「时序不对」体检会先把这个月
    # 判死，测的就不是号段这件事了。
    make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")])

    out = carry_forward_profit(db, book.id, p, admin_user)

    nos = _nos(db, p)
    assert nos[-1] in out["vouchers"], (
        f"结转凭证不在本月的最后：{nos}（结转凭证 {out['vouchers']}）")
    assert _seq_of(nos[-1]) == max(_seq_of(no) for no in nos), nos


def test_重做结转会压紧号段_手工凭证的号往前挪一格(db, book, periods, subjects,
                                             admin_user, make_voucher):
    """压紧号段**会动到别的凭证号**（旧结转凭证之后的那几张往前挪）。

    这是用户明确要的口径（「按当前顺序整理凭证号」）——
    不挪的话，旧结转凭证占的那个号就空在中间：号段有洞的月份既不能记账
    也不能结账，而结转凭证也回不到最后。

    改号清单要**报给用户**（返回值的 ``renumbered``），不能悄悄改。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    carry_forward_profit(db, book.id, p, admin_user)
    v = make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")])
    manual_no = v.voucher_no

    out = carry_forward_profit(db, book.id, p, admin_user)

    db.expire_all()
    still = db.get(Voucher, v.id)
    assert still.voucher_no != manual_no, (
        f"手工凭证的号没有往前挪（旧结转凭证留下的洞补不上）：{manual_no}")
    assert still.voucher_no == "记0002", still.voucher_no
    assert {"old_no": manual_no, "new_no": "记0002"} in [
        {"old_no": x["old_no"], "new_no": x["new_no"]} for x in out["renumbered"]
    ], f"改号清单没有报出来：{out['renumbered']}"


def test_压紧号段只动本期_别期一个号都不改(db, book, periods, subjects, admin_user,
                                     make_voucher):
    """整理凭证号只碰**本期**的号段 —— 别期的凭证号一个都不许动。"""
    p = periods[1]
    other = periods[2]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    other_voucher = make_voucher("2026-02-10", dr=[("5001", 1000, "收入")],
                                  cr=[("1002", 1000, "收款")])
    other_no = other_voucher.voucher_no
    carry_forward_profit(db, book.id, p, admin_user)
    make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")])

    carry_forward_profit(db, book.id, p, admin_user)

    db.expire_all()
    assert db.get(Voucher, other_voucher.id).voucher_no == other_no, (
        "别期的凭证号被改了")
    assert other.id != p.id


def test_预览里能看到要改号的凭证和新凭证的号(db, book, periods, subjects,
                                          admin_user, make_voucher):
    """预览要与执行**同一套算法**：要改哪几张号、新凭证拿到哪个号，提前说清。

    预览是给人（和 agent）看的「将要发生什么」。别的手工凭证要改号、
    新结转凭证落在哪个号，都得在动手之前看得见。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("5001", 1000, "收入")], cr=[("1002", 1000, "收款")])
    carry_forward_profit(db, book.id, p, admin_user)
    v = make_voucher("2026-01-31", dr=[("1002", 300, "收款")], cr=[("3001", 300, "来款")])

    preview = preview_carry_forward(db, book.id, p)

    assert preview["blocked_reason"] is None, preview["blocked_reason"]
    assert preview["renumbered"] == [
        {"voucher_id": v.id, "old_no": "记0003", "new_no": "记0002"}], (
        f"预览没有报出要改号的凭证：{preview['renumbered']}")
    assert [x["voucher_no"] for x in preview["vouchers"]] == ["记0003"], preview["vouchers"]

    # 预览说的号，执行之后要一模一样（同一套算法，不是两套）。
    out = carry_forward_profit(db, book.id, p, admin_user)
    assert out["vouchers"] == [x["voucher_no"] for x in preview["vouchers"]], (
        f"预览与执行给出的号对不上：{preview['vouchers']} vs {out['vouchers']}")


def test_重做结转少一张时号段仍然连续(db, book, periods, subjects, admin_user,
                                   make_voucher):
    """结转凭证**变少**时（原来两张、现在一张）：号段照样连续，没有洞。

    压紧号段把腾出来的高位号收掉了 —— 新结转凭证发在本期的最大号上，
    号段仍然是 1..N。这个月照常能记账、能结账。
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
    assert _nos(db, p) == ["记0001", "记0002", "记0003", "记0004"], _nos(db, p)
    assert out["vouchers"] == ["记0004"], out["vouchers"]
    db.expire_all()
    rep = svc_organize.check_period(db, p)
    assert not rep["blocking"], f"重做之后这个月判死：{rep['blocking']}"


def test_重做结转多一张时号段仍然连续(db, book, periods, subjects, admin_user,
                                   make_voucher):
    """以前只有收入类、现在成本费用类也有了 —— 两张连着排在末尾。

    两张都用**同一个凭证字**（结转凭证里混进第二个字，体检直接判死），
    序号连着 —— 不撞号、不留洞。
    """
    p = periods[1]
    make_voucher("2026-01-10", dr=[("1002", 1000, "收款")], cr=[("5001", 1000, "收入")])
    first = carry_forward_profit(db, book.id, p, admin_user)
    assert len(first["vouchers"]) == 1, first["vouchers"]
    # 结转之后又录了一张成本费用 —— 重做时结转要出两张
    make_voucher("2026-01-31", dr=[("560101", 1000, "费用")], cr=[("1002", 1000, "付款")])

    out = carry_forward_profit(db, book.id, p, admin_user)

    assert len(out["vouchers"]) == 2, out["vouchers"]
    assert _nos(db, p) == ["记0001", "记0002", "记0003", "记0004"], (
        f"号段断了：{_nos(db, p)}")


def test_重做结转会把期内的洞一起补上(db, book, periods, subjects, admin_user,
                                     make_voucher):
    """压紧号段把**期内所有的洞**都补上 —— 这个月重新变得「整理就绪」。

    洞的来源不止结转凭证：用户删掉过一张手工凭证，那个月就判死了
    （既不能记账也不能结账）。重做结转顺带把它补上，是「整理凭证号」
    的应有之义 —— 补不上的话，用户重做完还是被闸门拦在门外。
    """
    p = periods[1]
    keep = make_voucher("2026-01-10", dr=[("1002", 1000, "收款")],
                         cr=[("5001", 1000, "收入")])
    gone = make_voucher("2026-01-11", dr=[("1002", 100, "收款")],
                         cr=[("3001", 100, "来款")])
    first = carry_forward_profit(db, book.id, p, admin_user)
    assert first["vouchers"], "前置：第一次结转应当生成凭证"

    # 删掉中间那张手工凭证 —— 它的号 记0002 空在中间。
    db.delete(db.get(Voucher, gone.id))
    db.flush()
    db.expire_all()
    assert svc_organize.check_period(db, p)["gaps"], (
        "前置：删掉一张凭证之后，这个月应当是有洞的")

    carry_forward_profit(db, book.id, p, admin_user)

    db.expire_all()
    rep = svc_organize.check_period(db, p)
    assert rep["gaps"] == [], f"重做之后洞还在：{rep['gaps']}"
    assert not rep["blocking"], rep["blocking"]
    assert db.get(Voucher, keep.id).voucher_no == "记0001"


def test_旧结转凭证的号不规范时也能重做(db, book, periods, subjects, admin_user,
                                     make_voucher):
    """旧号是 ``记2`` 这种非规范形态（导入的账套常带）时，重做照样做得成。

    压紧号段按**归一后的序号**排序、并统一写成规范形态（``记0002``），
    所以非规范旧号不再需要「回收」那套特例 —— 压紧之后号段本来就是干净的。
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

    assert out["vouchers"] == ["记0003"], out["vouchers"]
    assert _nos(db, p) == ["记0001", "记0002", "记0003"], _nos(db, p)
    db.expire_all()
    rep = svc_organize.check_period(db, p)
    assert not rep["blocking"], f"重做之后这个月判死：{rep['blocking']}"


def test_重做结转多一张时两张连号排在末尾(db, book, periods, subjects, admin_user,
                                      make_voucher):
    """旧结转只有成本费用类、重做时要多出一张收入类 —— 两张连号、排在末尾。

    新凭证一律从本期的最大号往后发：不存在「等着沿用的旧号还没落库、
    被先发出去的那张撞上」的老问题。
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
    assert _nos(db, p) == ["记0001", "记0002", "记0003", "记0004"], (
        f"重做撞号或号段乱了：{_nos(db, p)}（压紧之后号段应当是连续的）")
    assert out["vouchers"] == ["记0003", "记0004"], out["vouchers"]
