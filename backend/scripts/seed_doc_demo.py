#!/usr/bin/env python
"""给「功能文档」造一套虚拟会计数据。

    .venv/bin/python scripts/seed_doc_demo.py            # 生成（已存在则先删旧的）
    .venv/bin/python scripts/seed_doc_demo.py --clean    # 只清理

这套数据是**虚拟的**：公司名、科目、金额都是编出来的，不含任何真实账套的
内容。它的唯一用途是给文档截图当素材 —— 文档里的每一张图都从这里取，
所以图上出现的数字与文档正文里写的数字是同一套。

场景：明远商贸有限公司 2026 年度（一家做批发的贸易公司）。
    1~11 月  —— 已结转损益、已结账
    12 月    —— 已录业务凭证，**未结转未结账**（留着手动试结转/结账）

只碰自己造的那本账（按名字匹配），别的账套一概不动。
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import func, select, text, update  # noqa: E402

from app.accounting.periods import (  # noqa: E402
    carry_forward_profit, close_period, ensure_periods,
)
from app.accounting.vouchers import create_voucher, post_vouchers  # noqa: E402
from app.accounting.years import ensure_book_year  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.models import (  # noqa: E402
    Book, Entry, PeriodicAccess, Period, PeriodOpening, SharedCardAccess,
    PeriodicRule, SharedCardAlloc, SharedCardCard, SharedCardMember, SharedCardRecon,
    SharedCardRow, SharedCardStmt, Subject, SysUser, UserBook, Voucher,
)
from app.seed.chart_of_accounts import install_chart  # noqa: E402

D = Decimal

BOOK_NAME = "示例账套·明远商贸"
COMPANY = "明远商贸有限公司"
YEAR = 2026
LAST_OPEN = 12          # 这一月留着不结账
CARD_NAME = "明远商贸 · 基本户共用卡"

#: 一份 12 月的银行对账单（虚拟）。格式照网银导出的 CSV 来：表头一行，
#: 后面每笔一行。
#:
#: **共享卡那一份**（工商银行）：它挂在 100201 基本户上 —— 共享卡账户的
#: 对账单由卡自己收着，流水对账页只读引用，所以这一份**不进**本账的台账。
STATEMENT_CSV = """交易日期,交易时间,收入,支出,余额,对方户名,摘要
2026-12-03,09:12:00,287472.00,,1965472.00,北京华联商贸有限公司,收到货款
2026-12-08,14:05:00,186224.00,,2151696.00,天津百货大楼,收回应收货款
2026-12-12,10:31:00,,275875.20,1875820.80,上海云仓供应链,支付采购货款
2026-12-18,16:20:00,,4800.00,1871020.80,北京市自来水公司,支付水电费
2026-12-25,11:02:00,,53560.00,1817460.80,国家税务总局,缴纳增值税
"""

#: **本账那一份**（招商银行）：挂在 100202 招商银行对公户上，进了本账的
#: 对账单台账。最后一笔「支付水电费」是**账上还没有**的流水 —— 台账上那
#: 个「差额 1,200.00」就是它，用来演示「差额 = 还有流水没入账」。
BOOK_STATEMENT_CSV = """交易日期,交易时间,收入,支出,余额,对方户名,摘要
2026-12-05,10:00:00,300000.00,,1600000.00,北京华联商贸有限公司,收到货款
2026-12-18,16:20:00,,45.00,1599955.00,招商银行,银行手续费
2026-12-22,14:05:00,200000.00,,1799955.00,天津百货大楼,销售收款
2026-12-28,11:20:00,,1200.00,1798755.00,北京市自来水公司,支付水电费
"""


def money(v) -> Decimal:
    return D(str(v))


def q(v: Decimal, exp: str = "0.01") -> Decimal:
    """两位小数四舍五入 —— 金额一律走它，避免出现 0.1+0.2 那类尾巴。"""
    return v.quantize(D(exp))


def wipe(db, book_id: int) -> None:
    """删掉一本账的全部数据（走业务允许的状态迁移，不关触发器硬删）。"""
    db.execute(Period.__table__.update()
               .where(Period.book_id == book_id).values(locked=False))
    db.execute(Voucher.__table__.update()
               .where(Voucher.book_id == book_id, Voucher.status == "POSTED")
               .values(status="UNPOSTED"))
    db.execute(Voucher.__table__.delete().where(Voucher.book_id == book_id))
    # 下面这几张表都挂着 book_id 外键（**没有** ON DELETE CASCADE）——
    # 不先删干净，删账套时数据库会直接拒绝。顺序按依赖从下往上。
    db.execute(SharedCardAlloc.__table__.delete().where(SharedCardAlloc.book_id == book_id))
    db.execute(SharedCardRecon.__table__.delete().where(SharedCardRecon.book_id == book_id))
    db.execute(SharedCardRow.__table__.delete().where(SharedCardRow.book_id == book_id))
    db.execute(SharedCardStmt.__table__.delete().where(SharedCardStmt.book_id == book_id))
    db.execute(SharedCardMember.__table__.delete().where(SharedCardMember.book_id == book_id))
    db.execute(PeriodicRule.__table__.delete().where(PeriodicRule.book_id == book_id))
    db.execute(text("DELETE FROM periodic_amort_plan WHERE book_id = :b"), {"b": book_id})
    # 对账单的外键指向**科目**（RESTRICT），所以要在删科目之前清掉。
    db.execute(text("DELETE FROM bank_statement WHERE book_id = :b"), {"b": book_id})
    db.execute(PeriodOpening.__table__.delete().where(PeriodOpening.book_id == book_id))
    db.execute(Period.__table__.delete().where(Period.book_id == book_id))
    db.execute(Subject.__table__.delete().where(Subject.book_id == book_id))
    db.execute(UserBook.__table__.delete().where(UserBook.book_id == book_id))
    db.execute(Book.__table__.delete().where(Book.id == book_id))
    db.commit()


# 文档截图用的专用账号。不复用 admin —— 那个账号的密码只有机主知道，
# 为了截图去改它会打断机主自己的活儿。这个账号是本脚本造的，可以随时重建。
#
# **这个账号是普通会计，不是管理员**：文档给使用者看，截图里不该出现
# 「系统管理」那一整块，也不该把管理员的权限摊在说明书上。所以它没有
# is_admin，只靠账套授权（OWNER）与两项拓展功能的逐人授权截图。
DOC_USER = "docdemo"
DOC_PASSWORD = "doc-demo-2026"
DOC_NAME = "陈会计"


def ensure_doc_user(db, book_id: int) -> SysUser:
    """造（或重建）文档截图专用账号，并把两项拓展功能的授权给它。

    共享卡 / 周期记账在宿主里是**逐人显式授权**的（表 sharedcard_access /
    periodic_access），没授权的人侧栏里连菜单项都看不见 —— 所以要截图这两页，
    这个账号必须拿着授权。
    """
    user = db.scalar(select(SysUser).where(SysUser.username == DOC_USER))
    if user is None:
        user = SysUser(username=DOC_USER, password_hash=hash_password(DOC_PASSWORD),
                       real_name=DOC_NAME, active=True, is_admin=False)
        db.add(user)
        db.flush()
    else:
        user.password_hash = hash_password(DOC_PASSWORD)
        user.active = True
        user.is_admin = False
        user.real_name = DOC_NAME
    db.execute(UserBook.__table__.delete().where(UserBook.user_id == user.id))
    db.add(UserBook(user_id=user.id, book_id=book_id, role="OWNER"))
    db.execute(SharedCardAccess.__table__.delete().where(SharedCardAccess.user_id == user.id))
    db.execute(PeriodicAccess.__table__.delete().where(PeriodicAccess.user_id == user.id))
    # 授权人是管理员；找不到就退回自己（本机开发库总有 admin）。
    admin_id = db.scalar(select(SysUser.id).where(SysUser.is_admin.is_(True))) or user.id
    db.add(SharedCardAccess(user_id=user.id, granted_by=admin_id))
    db.add(PeriodicAccess(user_id=user.id, granted_by=admin_id))
    db.commit()
    return user


def drop_demo(db) -> None:
    for b in db.scalars(select(Book).where(Book.name == BOOK_NAME)).all():
        wipe(db, b.id)


# ---------------------------------------------------------------- 业务参数
# 每月的收入与成本（虚拟，固定写死 —— 每次生成的数据完全一致，便于对着核）。
REVENUE = {m: 280000 + 12000 * m for m in range(1, 13)}   # 28.0 万 → 42.4 万
COST = {m: q(money(REVENUE[m]) * D("0.62")) for m in range(1, 13)}
PURCHASE = {m: q(COST[m] * D("1.08")) for m in range(1, 13)}
SALARY = 28000
UTILITY_BANK = 4800
UTILITY_CASH = 2000
TRAVEL = 1500
FEE = 45
VAT_RATE = D("0.13")
# 销售拆成两笔：一笔现款收、一笔挂应收。**两笔合起来才是当月的收入** ——
# 早先的版本把它们当成两笔独立销售，收入凭空记了两遍，账面从此不平。
CASH_SHARE = D("0.6")          # 现款占六成
WHOLESALE_SHARE = D("0.85")    # 批发占八成半，其余是零售

# 期初余额：借方合计 = 贷方合计 = 730000
#
# **符号按「借正贷负」写**：期初余额表里贷方科目（应付账款、实收资本、
# 未分配利润）存的是**负数**。存成正数的话，账簿引擎算出来的期末余额
# 会把这一侧算反 —— 表面上每张凭证都平，整本账却对不上。
OPENINGS = [
    ("1001", "30000"),      # 库存现金（借）
    ("100201", "500000"),   # 银行存款 · 基本户（借）
    ("100202", "1300000"),  # 银行存款 · 招商银行对公户（借）
    ("1122", "120000"),     # 应收账款（借）
    ("1405", "80000"),      # 库存商品（借）
    ("2001", "-1300000"),   # 短期借款（贷）—— 招商银行那笔期初的对应方
    ("2202", "-80000"),     # 应付账款（贷）
    ("3001", "-300000"),    # 实收资本（贷）
    ("310415", "-350000"),  # 未分配利润（贷）
]


def build(db, user: SysUser) -> Book:
    book = Book(company_name=COMPANY, name=BOOK_NAME,
                start_year=YEAR, start_month=1)
    db.add(book)
    db.flush()
    ensure_periods(db, book, YEAR)
    install_chart(db, book.id, YEAR)

    book_year = ensure_book_year(db, book, YEAR)
    book_year.init_subjects_at = datetime.now(timezone.utc)
    book_year.init_subjects_source = "CHART"
    book_year.init_openings_at = datetime.now(timezone.utc)
    db.add(UserBook(user_id=user.id, book_id=book.id, role="OWNER"))
    db.commit()

    S = {s.code: s.id for s in db.scalars(select(Subject).where(
        Subject.book_id == book.id, Subject.year == YEAR)).all()}
    periods = {p.month: p for p in db.scalars(
        select(Period).where(Period.book_id == book.id, Period.year == YEAR)).all()}

    # **二级科目**：看板的「收入构成 / 费用构成」是按**二级科目**摆的 ——
    # 一级往往只有一项占九成，看不出构成。内置科目表里 5001 / 5401 底下是空的，
    # 这里自己拆一层（批发 / 零售、商品销售成本）。
    #
    # 拆了不影响内置报表：利润表按 5001 / 5401 取数，父科目的余额本来就是
    # 下级合计出来的。
    for parent_code, children in (
        ("5001", (("500101", "批发收入"), ("500102", "零售收入"))),
        ("5401", (("540101", "商品销售成本"),)),
    ):
        parent = db.get(Subject, S[parent_code])
        db.execute(update(Subject).where(Subject.id == S[parent_code])
                   .values(is_leaf=False))
        for code, name in children:
            db.add(Subject(book_id=book.id, year=YEAR, code=code, name=name,
                           category="PROFIT", level=2,
                           direction="CREDIT" if parent_code == "5001" else "DEBIT",
                           carry_forward=True, parent_id=parent.id, is_leaf=True,
                           sort_no=1, active=True))
    db.commit()

    # 银行存款要拆一个末级账户，否则「流水对账」没有账户可绑
    # （对账单绑的是**末级**现金科目）。
    #
    # **父节点必须先改成非末级**：库里有一条护栏触发器（trg_subject_leaf_parent_guard）
    # 盯着这件事 —— 插子科目时父节点还挂着「末级」标记就拒绝，因为那样会造成
    # 「汇总科目被当成末级」，汇总科目上的分录在明细账里会凭空消失且不报错。
    # 应用层（api/subjects.py）走的是同一条路：先改父，再插子。
    bank = db.get(Subject, S["1002"])
    db.execute(update(Subject).where(Subject.id == S["1002"]).values(is_leaf=False))
    db.add(Subject(book_id=book.id, year=YEAR, code="100201", name="基本户",
                   category="ASSET", level=2, direction="DEBIT", carry_forward=False,
                   parent_id=bank.id, is_leaf=True, sort_no=1, active=True))
    # 第二个银行账户：招商银行对公户。它是「流水对账」那页的演示账户 ——
    # 100201 挂在共享卡上（对账单由卡收着），本账自己的台账需要一个
    # 独立的账户，才看得到「上传 → 台账 → 差额」这一路。
    db.add(Subject(book_id=book.id, year=YEAR, code="100202", name="招商银行对公户",
                   category="ASSET", level=2, direction="DEBIT", carry_forward=False,
                   parent_id=bank.id, is_leaf=True, sort_no=2, active=True))
    db.commit()
    S = {s.code: s.id for s in db.scalars(select(Subject).where(
        Subject.book_id == book.id, Subject.year == YEAR)).all()}

    for code, amt in OPENINGS:
        db.add(PeriodOpening(book_id=book.id, period_id=periods[1].id,
                             subject_id=S[code], amount=money(amt)))
    db.commit()

    def voucher(d: date, entries, remark: str):
        payload = [
            {"subject_id": S[c], "direction": dirn, "amount": amt, "summary": s}
            for c, dirn, amt, s in entries
        ]
        v = create_voucher(db, book_id=book.id, user=user, voucher_date=d,
                           entries=payload, remark=remark)
        post_vouchers(db, book.id, [v.id], user)
        return v

    for m in range(1, 13):
        rev = money(REVENUE[m])
        vat = q(rev * VAT_RATE)
        cost = COST[m]
        buy = PURCHASE[m]
        day = lambda dd: date(YEAR, m, dd)

        # 当月销售拆两笔：现款收一部分，其余挂应收。
        cash_rev = q(rev * CASH_SHARE)
        credit_rev = q(rev - cash_rev)
        cash_vat = q(cash_rev * VAT_RATE)
        credit_vat = q(credit_rev * VAT_RATE)

        def split_income(amount):
            """一笔销售在「批发 / 零售」两个二级科目上怎么分。"""
            wholesale = q(amount * WHOLESALE_SHARE)
            return wholesale, q(amount - wholesale)

        # 1) 现款销售：钱当场进银行
        w, r = split_income(cash_rev)
        voucher(day(3), [
            ("100201", "DEBIT", str(q(cash_rev + cash_vat)), "收到货款（银行）"),
            ("500101", "CREDIT", str(w), "批发收入"),
            ("500102", "CREDIT", str(r), "零售收入"),
            ("22210106", "CREDIT", str(cash_vat), "销项税额"),
        ], "现款销售")

        # 2) 赊销：货款挂应收，下月收
        w, r = split_income(credit_rev)
        voucher(day(5), [
            ("1122", "DEBIT", str(q(credit_rev + credit_vat)), "赊销货款挂应收"),
            ("500101", "CREDIT", str(w), "批发收入"),
            ("500102", "CREDIT", str(r), "零售收入"),
            ("22210106", "CREDIT", str(credit_vat), "销项税额"),
        ], "赊销挂应收")

        # 招商银行对公户上的几笔（只在 12 月有 —— 这个账户专门用来演示
        # 「流水对账」那一页）。金额与对账单 CSV 一一对得上：账上合计
        # 1,799,955.00，银行对账单期末 1,798,755.00，差的 1,200.00
        # 就是银行那边记了、账上还没记的那笔水电费。
        #
        # **必须按日期插在对应位置**：凭证号按录入顺序连号，而结账要求
        # 「号序与日期同向」—— 12 月 5 号的凭证排在 12 月 25 号后面，
        # 记账时会被挡住（报「时序不对」）。
        if m == LAST_OPEN:
            voucher(day(5), [
                ("100202", "DEBIT", "300000.00", "收到货款（招商银行）"),
                ("500102", "CREDIT", "265486.73", "零售收入"),
                ("22210106", "CREDIT", "34513.27", "销项税额"),
            ], "现款销售")

        # 3) 收回上月挂账的应收
        if m >= 2:
            prev_rev = q(money(REVENUE[m - 1]) * (D(1) - CASH_SHARE))
            recv = q(prev_rev + prev_rev * VAT_RATE)
            voucher(day(8), [
                ("100201", "DEBIT", str(recv), "收回应收货款"),
                ("1122", "CREDIT", str(recv), "收回应收货款"),
            ], "收回应收账款")

        # 4) 采购商品（未付款，先挂应付）
        voucher(day(10), [
            ("1405", "DEBIT", str(buy), "采购商品入库"),
            ("2202", "CREDIT", str(buy), "采购商品挂应付"),
        ], "采购商品")

        # 5) 结转本期销售成本
        voucher(day(11), [
            ("540101", "DEBIT", str(cost), "结转销售成本"),
            ("1405", "CREDIT", str(cost), "结转销售成本"),
        ], "结转销售成本")

        # 6) 支付上月货款
        if m >= 2:
            pay = PURCHASE[m - 1]
            voucher(day(12), [
                ("2202", "DEBIT", str(pay), "支付上月货款"),
                ("100201", "CREDIT", str(pay), "支付上月货款"),
            ], "支付货款")

        # 7) 计提工资
        voucher(day(15), [
            ("560209", "DEBIT", str(SALARY), "计提本月职工薪酬"),
            ("221101", "CREDIT", str(SALARY), "计提本月职工薪酬"),
        ], "计提工资")

        # 8) 支付水电费：一部分走银行，一部分付现
        voucher(day(18), [
            ("560206", "DEBIT", str(UTILITY_BANK), "支付本月水电费"),
            ("100201", "CREDIT", str(UTILITY_BANK), "支付本月水电费"),
        ], "支付水电费（银行）")
        voucher(day(18), [
            ("560206", "DEBIT", str(UTILITY_CASH), "报销本月水电费"),
            ("1001", "CREDIT", str(UTILITY_CASH), "报销本月水电费"),
        ], "报销水电费（现金）")
        if m == LAST_OPEN:
            voucher(day(18), [
                ("560302", "DEBIT", "45.00", "银行手续费"),
                ("100202", "CREDIT", "45.00", "银行手续费"),
            ], "银行手续费")

        # 9) 支付差旅费
        voucher(day(19), [
            ("560204", "DEBIT", str(TRAVEL), "支付本月差旅费"),
            ("100201", "CREDIT", str(TRAVEL), "支付本月差旅费"),
        ], "支付差旅费")

        # 10) 发放工资
        voucher(day(20), [
            ("221101", "DEBIT", str(SALARY), "发放本月工资"),
            ("100201", "CREDIT", str(SALARY), "发放本月工资"),
        ], "发放工资")

        # 11) 银行手续费
        voucher(day(21), [
            ("560302", "DEBIT", str(FEE), "银行手续费"),
            ("100201", "CREDIT", str(FEE), "银行手续费"),
        ], "银行手续费")
        if m == LAST_OPEN:
            voucher(day(22), [
                ("100202", "DEBIT", "200000.00", "销售收款（招商银行）"),
                ("500101", "CREDIT", "176991.15", "批发收入"),
                ("22210106", "CREDIT", "23008.85", "销项税额"),
            ], "现款销售")

        # 12) 缴纳上月增值税
        if m >= 2:
            prev_vat = q(money(REVENUE[m - 1]) * VAT_RATE)
            voucher(day(25), [
                ("22210106", "DEBIT", str(prev_vat), "缴纳上月增值税"),
                ("100201", "CREDIT", str(prev_vat), "缴纳上月增值税"),
            ], "缴纳增值税")

        print("  %d-%02d 业务凭证录入完成" % (YEAR, m))

        # 月末：结转损益 + 结账（12 月故意留着）
        if m != LAST_OPEN:
            r = carry_forward_profit(db, book.id, periods[m], user)
            post_vouchers(db, book.id, [
                v.id for v in db.scalars(
                    select(Voucher).where(Voucher.book_id == book.id,
                                          Voucher.source == "CARRY_FORWARD",
                                          Voucher.period_id == periods[m].id)).all()
            ], user)
            close_period(db, periods[m], user)
            print("  %d-%02d 结转损益 %d 张 → 已结账" % (YEAR, m, len(r["vouchers"])))

    # 下一年也铺好 12 个空期间：真在用的账跨年前就会把新年准备好。
    ensure_periods(db, book, YEAR + 1)
    db.commit()
    db.refresh(book)
    return book


def verify(db, book: Book) -> bool:
    """用**账簿引擎**自查：借贷平衡 + 资产 = 负债 + 所有者权益 + 未结转损益。

    口径与界面上的「科目余额表」完全一致（同一个引擎），所以这里过了，
    界面上「试算平衡」那一栏也是绿的。
    """
    from app.ledger import queries
    from app.ledger.engine import LedgerEngine

    n_v = len(db.scalars(select(Voucher).where(Voucher.book_id == book.id)).all())
    n_cf = len(db.scalars(select(Voucher).where(
        Voucher.book_id == book.id, Voucher.source == "CARRY_FORWARD")).all())
    n_lock = len(db.scalars(select(Period).where(
        Period.book_id == book.id, Period.locked.is_(True))).all())
    print("\n=== 自检 ===")
    print("  凭证 %d 张（其中结转 %d 张），已结账 %d / 12 期" % (n_v, n_cf, n_lock))

    periods = {p.month: p for p in db.scalars(
        select(Period).where(Period.book_id == book.id, Period.year == YEAR)).all()}
    tree = queries.subject_tree(db, book.id, YEAR)
    ok = True
    for m in (1, 6, 12):
        rows, check = queries.balance_sheet_of_accounts(db, book.id, tree, periods[m], False)
        good = check["period_balanced"] and check["closing_balanced"] and check["opening_balanced"]
        ok &= good
        print("  %d-%02d 试算平衡 %s  借=%s 贷=%s" % (
            YEAR, m, "✓" if good else "✗",
            format(check["total_debit"], ","), format(check["total_credit"], ",")))

    # 勾稽：资产 = 负债 + 权益 + 期末未结转损益
    eng = LedgerEngine(db, book.id)
    dec = periods[12]
    subs = db.scalars(select(Subject).where(
        Subject.book_id == book.id, Subject.year == YEAR)).all()
    cl = eng.compute([s.id for s in subs], dec.ord)
    leaves = [s for s in subs if s.is_leaf]

    def total(cat):
        # 引擎口径是「借正贷负」，直接按类别相加即可。
        return sum((cl[s.id].closing for s in leaves if s.category == cat), D(0))

    assets, liab, equity, pl = (total("ASSET"), total("LIABILITY"),
                                total("EQUITY"), total("PROFIT"))
    tie = assets + liab + equity + pl == 0
    ok &= tie
    print("  资产 %s | 负债 %s | 权益 %s | 未结转损益 %s → 勾稽 %s" % (
        format(assets, ","), format(-liab, ","), format(-equity, ","),
        format(-pl, ","), "✓" if tie else "✗ 差 " + format(assets + liab + equity + pl, ",")))
    return ok


def build_extras(db, book: Book, user: SysUser) -> None:
    """把「拓展功能」和「流水对账」要用的示例数据一并造好。

    这三样东西跟账本本身没关系（共享卡是配置、周期规则是模板、对账单是
    银行给的文件），但文档里有三页要拿它们截图 —— 与其让截图脚本现造，
    不如在这儿一次造齐，重建示例账套后文档照样有图。
    """
    from app.bankstatement.semantics import parse_statement
    from app.bankstatement.service import upload_statement
    from app.mcp import auth as mcp_auth
    from app.models import McpToken

    # 1) 共享卡：一张卡挂一个成员账套，承载科目是 100201 基本户
    old_cards = db.scalars(select(SharedCardCard).where(
        SharedCardCard.name == CARD_NAME)).all()
    for old in old_cards:
        db.execute(SharedCardAlloc.__table__.delete().where(
            SharedCardAlloc.card_id == old.id))
        db.execute(SharedCardRecon.__table__.delete().where(
            SharedCardRecon.card_id == old.id))
        old_stmt_ids = select(SharedCardStmt.id).where(SharedCardStmt.card_id == old.id)
        db.execute(SharedCardRow.__table__.delete().where(
            SharedCardRow.stmt_id.in_(old_stmt_ids)))
        db.execute(SharedCardStmt.__table__.delete().where(
            SharedCardStmt.card_id == old.id))
        db.execute(SharedCardMember.__table__.delete().where(
            SharedCardMember.card_id == old.id))
        db.execute(SharedCardCard.__table__.delete().where(
            SharedCardCard.id == old.id))
    db.commit()

    card = SharedCardCard(name=CARD_NAME, bank_name="工商银行", account_no="6225",
                          currency="CNY", cash_prefixes="1001,1002",
                          note="示例：总部与门店共用的对公卡", status="ACTIVE",
                          owner_user_id=user.id)
    db.add(card)
    db.flush()
    db.add(SharedCardMember(book_id=book.id, card_id=card.id, subject_code="100201",
                             subject_name="基本户", counterparty_code="",
                             enabled=True))
    db.commit()

    # 共享卡的银行流水：同一份 CSV 再存一份到共享卡名下，
    # 这样「对账工作台」那页截图里两边都有内容，不是空表。
    parsed = parse_statement(STATEMENT_CSV.encode("utf-8"))
    stmt = SharedCardStmt(
        book_id=book.id, card_id=card.id,
        period_start=date(YEAR, 12, 1), period_end=date(YEAR, 12, 31),
        filename="工商银行_12月对账单.csv", container=parsed.container,
        sha256="", file_path="", fingerprint=parsed.fingerprint,
        column_mapping=parsed.column_mapping, meta={}, diagnosis=[],
        opening_balance=None, closing_balance=parsed.meta.closing_balance,
        income_total=parsed.income_total, expense_total=parsed.expense_total,
        row_count=len(parsed.rows), via_ocr=False, via_merge=False,
        status="PARSED", parse_message="", match_months="")
    db.add(stmt)
    db.flush()
    for row in parsed.rows:
        db.add(SharedCardRow(
            book_id=book.id, stmt_id=stmt.id, seq=row.seq, tx_date=row.tx_date,
            tx_time=row.tx_time, direction=row.direction, amount=row.amount,
            balance=row.balance, summary=row.summary, purpose=row.purpose,
            cp_name=row.counterparty_name, cp_account=row.counterparty_account,
            extra=row.extra or {}, problems=row.problems or []))
    db.commit()

    # 2) 周期记账：一条每月固定支出的规则（办公室房租）
    for old_rule in db.scalars(select(PeriodicRule).where(
            PeriodicRule.book_id == book.id)).all():
        db.execute(PeriodicRule.__table__.delete().where(
            PeriodicRule.id == old_rule.id))
    db.commit()
    db.add(PeriodicRule(
        book_id=book.id, name="办公室租金", day_of_month=25, amount="12000.00",
        entries=[
            {"code": "560207", "direction": "DEBIT", "amount": "12000.00",
             "summary": "办公室租金"},
            {"code": "100201", "direction": "CREDIT", "amount": "12000.00",
             "summary": "办公室租金"},
        ],
        remark="每月 25 号付房租", attachments=1, enabled=True,
        start_label="%d-01" % YEAR, end_label="", note="文档示例规则",
        sort_no=1))
    db.commit()

    # 3) 流水对账：把**本账那一份** CSV 传成 12 月的对账单台账
    #    （挂 100202 招商银行对公户）。共享卡账户（100201）的对账单由卡
    #    自己收着，流水对账页只读引用它 —— 所以本账的台账里不出现那一份。
    bank_subject = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == YEAR, Subject.code == "100202"))
    upload_statement(db, book.id, user, "招商银行_12月对账单.csv",
                     BOOK_STATEMENT_CSV.encode("utf-8"), bank_subject.id)
    # **自己提交**：service 只写库，不提交（API 那层才提交）——
    # 这里不提交，脚本结束时连接一关，数据就跟着回滚了。
    db.commit()
    print("  对账单已上传（%d 条流水）"
          % (len(BOOK_STATEMENT_CSV.strip().splitlines()) - 1))

    # 4) 外部拓展：给截图账号发一枚 MCP 密钥，「外部拓展」那页就不是空表了
    db.execute(McpToken.__table__.delete().where(McpToken.user_id == user.id))
    db.commit()
    mcp_auth.issue_token(db, user=user, name="我的 AI 助手", created_by=user.username)
    db.commit()
    print("  MCP 密钥已签发（外部拓展页有东西可截了）")


def main() -> int:
    db = SessionLocal()
    try:
        user = db.scalar(select(SysUser).where(SysUser.username == "admin"))
        if user is None:
            print("找不到 admin 用户，先跑一次 init_db.py")
            return 1
        if "--clean" in sys.argv:
            drop_demo(db)
            print("已清理示例账套《%s》" % BOOK_NAME)
            return 0
        drop_demo(db)
        print("生成示例账套《%s》…" % BOOK_NAME)
        book = build(db, user)
        doc_user = ensure_doc_user(db, book.id)
        build_extras(db, book, doc_user)
        print("完成：账套 id=%d，截图账号 %s / %s" % (book.id, DOC_USER, DOC_PASSWORD))
        return 0 if verify(db, book) else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
