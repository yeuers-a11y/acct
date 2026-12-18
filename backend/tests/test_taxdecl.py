"""税务申报比对：解析口径、比对口径、接口。

**这一组钉的是「钱怎么算」，不是「页面长什么样」**：
账面数全部来自 ``LedgerEngine``，申报数来自 PDF 文字层，两边对不上时要
差多少就是多少 —— 差一分也是差（用户明确要求「差额 ≠ 0 就算差异」）。
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.accounting.vouchers import create_voucher
from app.models import (Book, Subject, TaxDeclaration, TaxdeclAccountSetting,
                         Voucher)
from app.taxdecl import forms as F
from app.taxdecl import service
from app.taxdecl.compare import (
    CompareResult, DiffRow, Filing, _missing_filings, compare,
)
from app.taxdecl.parser import (
    FiledValue, _find_anchor, _parse_period, _segment_key, _split_cells,
)
from app.taxdecl.pdftext import Line, Token, is_money


# --------------------------------------------------------------------- 纯函数

@pytest.mark.parametrize("text", ["9,356.44", "0.00", "-1,234.56", "(1,234.56)"])
def test_金额词元的判据(text):
    assert is_money(text)


@pytest.mark.parametrize("text", ["20=15-16", "25.00%", "1", "9,356.4", "", "——"])
def test_不是金额的都挡在外面(text):
    """栏次是纯整数、税率带 %、空栏是「——」—— 只有两位小数的才是钱。"""
    assert not is_money(text)


def _tok(text: str, x0: float = 0.0) -> Token:
    return Token(text=text, x0=x0, x1=x0 + 10, y0=0.0, y1=10.0)


def test_增值税四格切片_前半本期后半累计():
    from app.taxdecl.parser import _cells_after

    line = Line((_tok("销售额"), _tok("1", 40), _tok("0.00", 50),
                 _tok("9,356.44", 60), _tok("0.00", 70), _tok("9,356.44", 80)))
    cells = _cells_after(line, line.tokens[1])
    # 四格 = 本期（货物 + 服务）、累计（货物 + 服务）。**每一半各自求和** ——
    # 本期合计 0.00 + 9,356.44，而不是只取第一格。
    assert _split_cells(cells, "current_ytd") == (Decimal("9356.44"), Decimal("9356.44"))


def test_附加税两格切片():
    from app.taxdecl.parser import _cells_after

    line = Line((_tok("城建税本期应补（退）税额"), _tok("3.27", 50), _tok("13.08", 60)))
    cells = _cells_after(line, line.tokens[0])
    assert _split_cells(cells, "current_ytd") == (Decimal("3.27"), Decimal("13.08"))


def test_空栏不当成零():
    """整行都是「——」＝本栏不适用，不是 0。报成 0 会造出一行假的差异。"""
    from app.taxdecl.parser import _cells_after

    line = Line((_tok("本期预缴税额"), _tok("——", 50), _tok("——", 60)))
    cells = _cells_after(line, line.tokens[0])
    assert _split_cells(cells, "current_ytd") == (None, None)


def test_锚点先找完全相等再找开头():
    """「本期应纳税额」不能挑中「本期应纳税额减征额」—— 完全相等必须先试。"""
    hit = _find_anchor([
        Line((_tok("本期应纳税额减征额"), _tok("0.00", 50))),
        Line((_tok("本期应纳税额"), _tok("93.56", 50))),
    ], "本期应纳税额")
    assert hit is not None
    assert hit[1].text == "本期应纳税额"


def test_属期两种写法都认():
    assert _parse_period("税款所属期间：2024年01月01日至2024年03月31日") == \
        (date(2024, 1, 1), date(2024, 3, 31))
    assert _parse_period("2024-01-01 至 2024-03-31") == (date(2024, 1, 1), date(2024, 3, 31))


# --------------------------------------------------------------------- 比对

def _v(code: str, name: str, current: str | None = None, ytd: str | None = None,
       annual: str | None = None) -> FiledValue:
    return FiledValue(
        code=code, name=name,
        current=None if current is None else Decimal(current),
        ytd=None if ytd is None else Decimal(ytd),
        annual=None if annual is None else Decimal(annual),
    )


def _subject(db, book, code) -> Subject:
    row = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.code == code))
    assert row is not None, f"科目 {code} 不存在"
    return row


def _post(db, book, user, day: date, entries: list[dict]) -> None:
    voucher = create_voucher(db, book_id=book.id, user=user, voucher_date=day,
                             entries=entries, source="MANUAL", commit=False)
    db.execute(update(Voucher).where(Voucher.id == voucher.id)
               .values(status="POSTED", posted_by=user.username))
    db.commit()


def _book_with_q1(db, book, user) -> None:
    """2026 年一季度的真实记账形态（与生产那本账同形）：

    1. 收入 100,000，销项税额 6,000 挂在 22210106；
    2. 季末把销项转到未交增值税 6,000（**全是应交税费科目**）；
    3. 附加税费 720 计入 5403 并挂 222108；
    4. 缴上一笔税 6,000。
    """
    cash = _subject(db, book, "1002")
    revenue = _subject(db, book, "5001")
    output_vat = _subject(db, book, "22210106")
    unpaid = _subject(db, book, "222102")
    surcharge = _subject(db, book, "5403")
    city = _subject(db, book, "222108")

    _post(db, book, user, date(2026, 2, 10), [
        {"subject_id": cash.id, "direction": "DEBIT", "amount": "106000.00", "summary": "物业费"},
        {"subject_id": revenue.id, "direction": "CREDIT", "amount": "100000.00", "summary": "物业费"},
        {"subject_id": output_vat.id, "direction": "CREDIT", "amount": "6000.00", "summary": "物业费"},
    ])
    _post(db, book, user, date(2026, 3, 31), [
        {"subject_id": output_vat.id, "direction": "DEBIT", "amount": "6000.00", "summary": "转出未交增值税"},
        {"subject_id": unpaid.id, "direction": "CREDIT", "amount": "6000.00", "summary": "转出未交增值税"},
    ])
    _post(db, book, user, date(2026, 3, 31), [
        {"subject_id": surcharge.id, "direction": "DEBIT", "amount": "720.00", "summary": "计提城建税"},
        {"subject_id": city.id, "direction": "CREDIT", "amount": "720.00", "summary": "计提城建税"},
    ])
    _post(db, book, user, date(2026, 3, 20), [
        {"subject_id": unpaid.id, "direction": "DEBIT", "amount": "6000.00", "summary": "缴纳增值税"},
        {"subject_id": cash.id, "direction": "CREDIT", "amount": "6000.00", "summary": "缴纳增值税"},
    ])


def _vat_q1(sales="100000.00", tax="6000.00", city="720.00", due="6000.00") -> Filing:
    return Filing(
        form=F.VAT_SME, filename="增值税2026Q1.pdf", year=2026, quarter=1,
        values={
            "vat.sales.3pct": _v("vat.sales.3pct", "3%", sales),
            "vat.tax.due": _v("vat.tax.due", "本期应纳税额", due),
            "vat.tax.reduction": _v("vat.tax.reduction", "减征额", "0.00"),
            "vat.tax.total": _v("vat.tax.total", "应纳税额合计", tax),
            "vat.surcharge.city": _v("vat.surcharge.city", "城建税", city),
        },
    )


def _row(result, item_startswith: str) -> DiffRow:
    for row in result.rows:
        if row.item.startswith(item_startswith):
            return row
    raise AssertionError(f"没有「{item_startswith}」这一行："
                         + "、".join(r.item for r in result.rows))


def test_申报销售额与账面收入对得上(db, book, admin_user):
    _book_with_q1(db, book, admin_user)
    result = compare(db, book, [_vat_q1()])
    row = _row(result, "增值税申报销售额")
    assert row.left == Decimal("100000.00")
    assert row.right == Decimal("100000.00")
    assert row.diff == 0 and not row.is_diff


def test_税额两项口径(db, book, admin_user):
    """增值税按余额比，附加税仍按计提比，两项分开。"""
    _book_with_q1(db, book, admin_user)
    result = compare(db, book, [_vat_q1()])

    vat = _row(result, "申报增值税应纳")
    assert vat.left == Decimal("6000.00")    # 申报应纳税额合计
    # 销项税额贷 6000、转出借 6000，期末余额为 0。
    assert vat.right == Decimal("0.00")
    assert vat.is_diff

    surcharge = _row(result, "申报附加税")
    assert surcharge.left == Decimal("720.00")    # 城建税
    assert surcharge.right == Decimal("720.00")   # 账上税金及附加的本期借方发生额
    assert not surcharge.is_diff

    # 只比申报额与计提额：不产出「实缴 / 期末未交」这类净额行
    assert not [r for r in result.rows if r.item.startswith("账上实缴")]
    assert not [r for r in result.rows if r.item.startswith("期末未交")]


def test_增值税取科目余额_借贷都参与且带上期余额(db, book, admin_user):
    """不是只看本期贷方，也不是只看本期发生净额，而是季度末科目余额。"""
    _book_with_q1(db, book, admin_user)
    output_vat = _subject(db, book, "22210106")
    cash = _subject(db, book, "1002")
    _post(db, book, admin_user, date(2026, 3, 15), [
        {"subject_id": cash.id, "direction": "DEBIT", "amount": "10000.00",
         "summary": "本期销项"},
        {"subject_id": output_vat.id, "direction": "CREDIT",
         "amount": "10000.00", "summary": "本期销项"},
    ])
    _post(db, book, admin_user, date(2026, 3, 20), [
        {"subject_id": output_vat.id, "direction": "DEBIT",
         "amount": "2000.00", "summary": "冲减销项"},
        {"subject_id": cash.id, "direction": "CREDIT", "amount": "2000.00",
         "summary": "冲减销项"},
    ])

    # Q1 期末余额 = 原 0 + 贷 10000 − 借 2000 = 贷方 8000。
    result = compare(db, book, [_vat_q1()])
    assert _row(result, "申报增值税应纳").right == Decimal("8000.00")

    # Q2 没有发生额，但余额应承接 Q1 的 8000，而不是归零。
    q2 = replace(_vat_q1(), quarter=2, filename="增值税2026Q2.pdf")
    result = compare(db, book, [_vat_q1(), q2])
    rows = [r for r in result.rows
            if r.item == "申报增值税应纳 vs 账上增值税余额"]
    q2_row = next(r for r in rows if r.quarter == 2)
    assert q2_row.right == Decimal("8000.00")


def test_差额一分也算差异(db, book, admin_user):
    _book_with_q1(db, book, admin_user)
    result = compare(db, book, [_vat_q1(sales="100000.01")])
    assert _row(result, "增值税申报销售额").is_diff


def test_申报表之间同期不一致会被列出来(db, book, admin_user):
    _book_with_q1(db, book, admin_user)
    cit = Filing(
        form=F.CIT_PREPAY, filename="所得税2026Q1.pdf", year=2026, quarter=1,
        values={"cit.revenue": _v("cit.revenue", "营业收入", ytd="90000.00")},
    )
    result = compare(db, book, [_vat_q1(), cit])
    row = _row(result, "同期：增值税销售额")
    assert row.left == Decimal("100000.00")
    assert row.right == Decimal("90000.00")
    assert row.is_diff


def test_年报逐项与账面全年比(db, book, admin_user):
    _book_with_q1(db, book, admin_user)
    annual = Filing(
        form=F.CIT_ANNUAL, filename="2026年度所得税.pdf", year=2026, quarter=None,
        values={"cit.revenue": _v("cit.revenue", "营业收入", annual="100000.00"),
                "cit.tax_surcharge": _v("cit.tax_surcharge", "税金及附加", annual="720.00")},
    )
    result = compare(db, book, [annual])
    assert not _row(result, "年报营业收入").is_diff
    assert not _row(result, "年报税金及附加").is_diff


def test_有年报时四季度所得税不再与账面收入重复比(db, book, admin_user):
    q4 = Filing(
        form=F.CIT_PREPAY, filename="所得税2026Q4.pdf", year=2026, quarter=4,
        values={
            "cit.revenue": _v("cit.revenue", "营业收入", ytd="100000.00"),
            "cit.cost": _v("cit.cost", "营业成本", ytd="40000.00"),
        },
    )
    annual = Filing(
        form=F.CIT_ANNUAL, filename="2026年度所得税.pdf", year=2026,
        quarter=None,
        values={"cit.revenue": _v("cit.revenue", "营业收入",
                                  annual="100000.00")},
    )

    without_annual = compare(db, book, [q4])
    assert _row(without_annual, "所得税申报营业收入").quarter == 4

    with_annual = compare(db, book, [q4, annual])
    assert not any(
        r.item.startswith("所得税申报营业收入") and r.quarter == 4
        for r in with_annual.rows
    )
    # 只跳过收入；四季度成本行和年报收入行仍在。
    assert _row(with_annual, "所得税申报营业成本").quarter == 4
    assert _row(with_annual, "年报营业收入").quarter is None

    # 只有同一年有年报才跳过；别年的年报不能替代本年。
    other_year = replace(
        annual, year=2025, filename="2025年度所得税.pdf")
    with_other_annual = compare(db, book, [q4, other_year])
    assert _row(with_other_annual, "所得税申报营业收入").quarter == 4


def test_账上没有这一段期间就说清楚而不是比出零(db, book, admin_user):
    """账套 2026 年才有期间；2024 年那份申报表不该比出一堆「账面 0」。"""
    result = compare(db, book, [replace(_vat_q1(), year=2024)])
    assert any("账面没有这一段会计期间" in n for n in result.notices)


def test_表内勾稽(db, book, admin_user):
    result = compare(db, book, [_vat_q1()])
    row = _row(result, "应纳税额合计")
    assert row.left == Decimal("6000.00")
    assert row.right == Decimal("6000.00")
    assert not row.is_diff


def _draft(db, book, user, day: date, entries: list[dict],
           source: str = "MANUAL") -> None:
    """一张**未记账**凭证（``create_voucher`` 默认就是 UNPOSTED）。"""
    create_voucher(db, book_id=book.id, user=user, voucher_date=day,
                   entries=entries, source=source, commit=False)
    db.commit()


def test_账面含未记账凭证(db, book, admin_user):
    """已制证、未记账的收入也算进账面 —— 差出来的每一分都是口径，不是差异。"""
    _book_with_q1(db, book, admin_user)
    cash = _subject(db, book, "1002")
    revenue = _subject(db, book, "5001")
    _draft(db, book, admin_user, date(2026, 3, 15), [
        {"subject_id": cash.id, "direction": "DEBIT",
         "amount": "5000.00", "summary": "物业费"},
        {"subject_id": revenue.id, "direction": "CREDIT",
         "amount": "5000.00", "summary": "物业费"},
    ])
    result = compare(db, book, [_vat_q1(sales="105000.00")])
    row = _row(result, "增值税申报销售额")
    assert row.right == Decimal("105000.00")   # 100000 已记账 + 5000 未记账
    assert row.diff == 0 and not row.is_diff
    # 页面不加口径提示（用户 2026-12-05 定的）：提示栏只放真出问题的。
    assert not any("未记账" in n for n in result.notices)


def test_结转损益凭证不计入(db, book, admin_user):
    """结转是内部结转：计进损益等于把当季收入清零，一比就是个假的巨额差异。"""
    _book_with_q1(db, book, admin_user)
    revenue = _subject(db, book, "5001")
    profit = _subject(db, book, "3103")
    _draft(db, book, admin_user, date(2026, 3, 31), [
        {"subject_id": revenue.id, "direction": "DEBIT",
         "amount": "100000.00", "summary": "结转损益（收入类）"},
        {"subject_id": profit.id, "direction": "CREDIT",
         "amount": "100000.00", "summary": "结转损益（收入类）"},
    ], source="CARRY_FORWARD")
    result = compare(db, book, [_vat_q1()])
    row = _row(result, "增值税申报销售额")
    assert row.right == Decimal("100000.00")
    assert not row.is_diff


# --------------------------------------------------------------------- 科目设置

def test_科目设置_默认就是内置的那一套(db, book):
    payload = service.account_settings(db, book, 2026)
    items = {item["key"]: item for item in payload["items"]}
    assert items["vat"]["codes"] == ["22210106"]
    assert items["vat"]["caliber"] == "balance"
    assert items["surcharge"]["codes"] == ["5403"]
    assert items["vat"]["source"] == "default"
    assert payload["years"] == [2026]


def test_科目设置_改了之后账面数按新科目算(db, book, admin_user):
    """把增值税指到别的科目，账面余额就按那个科目取 —— 这是设置存在的意义。"""
    _book_with_q1(db, book, admin_user)
    other_tax = _subject(db, book, "222103")
    cash = _subject(db, book, "1002")
    _post(db, book, admin_user, date(2026, 3, 25), [
        {"subject_id": cash.id, "direction": "DEBIT", "amount": "2500.00",
         "summary": "其他应交税"},
        {"subject_id": other_tax.id, "direction": "CREDIT",
         "amount": "2500.00", "summary": "其他应交税"},
    ])
    service.save_account_settings(db, book, 2026, {"vat": ["222103"]})

    result = compare(db, book, [_vat_q1()])
    assert _row(result, "申报增值税应纳").right == Decimal("2500.00")

    service.save_account_settings(db, book, 2026, {"vat": ["22210101"]})
    result = compare(db, book, [_vat_q1()])
    # 22210101 进项税额：期末没有余额 → 与申报差 6000
    row = _row(result, "申报增值税应纳")
    assert row.right == Decimal("0.00")
    assert row.is_diff


def test_科目设置_父子科目同时选到只算一次(db, book, admin_user):
    _book_with_q1(db, book, admin_user)
    vat_parent = _subject(db, book, "222101")
    vat_child = Subject(
        book_id=book.id, year=vat_parent.year, code="22210199",
        name="待认证进项税额", parent_id=vat_parent.id,
        level=vat_parent.level + 1, category="LIABILITY", direction="CREDIT",
        is_leaf=True, carry_forward=False, sort_no=99, active=True,
    )
    db.add(vat_child)
    db.commit()
    cash = _subject(db, book, "1002")
    _post(db, book, admin_user, date(2026, 3, 28), [
        {"subject_id": cash.id, "direction": "DEBIT", "amount": "600.00",
         "summary": "补记销项税"},
        {"subject_id": vat_child.id, "direction": "CREDIT", "amount": "600.00",
         "summary": "补记销项税"},
    ])
    service.save_account_settings(
        db, book, 2026, {"vat": [vat_parent.code, vat_child.code]}
    )

    result = compare(db, book, [_vat_q1()])

    assert _row(result, "申报增值税应纳").right == Decimal("600.00")


def test_科目设置_通用设置与本年度设置谁说了算(db, book):
    service.save_account_settings(db, book, 0, {"vat": ["222102"]})       # 通用
    payload = service.account_settings(db, book, 2026)
    items = {item["key"]: item for item in payload["items"]}
    assert items["vat"]["codes"] == ["222102"]
    assert items["vat"]["source"] == "generic"

    service.save_account_settings(db, book, 2026, {"vat": ["22210106"]})  # 本年
    payload = service.account_settings(db, book, 2026)
    items = {item["key"]: item for item in payload["items"]}
    assert items["vat"]["codes"] == ["22210106"]
    assert items["vat"]["source"] == "year"


def test_科目设置_清空一项就是回默认(db, book):
    service.save_account_settings(db, book, 2026, {"vat": ["222102"]})
    service.save_account_settings(db, book, 2026, {"vat": []})
    payload = service.account_settings(db, book, 2026)
    items = {item["key"]: item for item in payload["items"]}
    assert items["vat"]["codes"] == ["22210106"]
    assert items["vat"]["source"] == "default"


def test_科目设置_配了这年没有的科目要说明白(db, book, admin_user):
    """「账面这一项按 0」与「账上真的是 0」在清单里长得一模一样 —— 要说清楚。"""
    _book_with_q1(db, book, admin_user)
    db.add(TaxdeclAccountSetting(book_id=book.id, year=2026,
                                  item="surcharge", subject_code="999999"))
    db.commit()
    result = compare(db, book, [_vat_q1()])
    assert any("999999" in n for n in result.notices)


def test_科目设置_接口能存能取(client, auth, book, db):
    got = client.get("/api/taxdecl/settings",
                      params={"book_id": book.id, "year": 2026}, headers=auth)
    assert got.status_code == 200
    assert got.json()["year"] == 2026

    put = client.put("/api/taxdecl/settings",
                      params={"book_id": book.id, "year": 2026},
                      json={"items": {"vat": ["222102"]}}, headers=auth)
    assert put.status_code == 200
    items = {item["key"]: item for item in put.json()["items"]}
    assert items["vat"]["codes"] == ["222102"]


def test_科目设置_接口拒掉不存在的科目(client, auth, book):
    resp = client.put("/api/taxdecl/settings",
                       params={"book_id": book.id, "year": 2026},
                       json={"items": {"vat": ["999999"]}}, headers=auth)
    assert resp.status_code == 400
    assert "999999" in resp.json()["detail"]


# --------------------------------------------------------------------- 服务层

def _store_fake(db, book, admin_user, **kwargs) -> TaxDeclaration:
    """直接落一行解析结果 —— 这里测的是比对与接口，不重复带二进制样本。"""
    row = TaxDeclaration(
        book_id=book.id, year=kwargs.get("year", 2026), quarter=kwargs.get("quarter", 1),
        form=kwargs.get("form", F.VAT_SME), filename=kwargs.get("filename", "x.pdf"),
        stored_name=f"{book.id}/aa/x.pdf", sha256=kwargs.get("sha", "a" * 64),
        payload=kwargs.get("payload", {}), warnings=kwargs.get("warnings", []),
    )
    db.add(row)
    db.commit()
    return row


def test_同一期有多份时用最近入库的那份(db, book, admin_user):
    _store_fake(db, book, admin_user, sha="b" * 64,
                payload={"vat.sales.3pct": {"name": "3%", "current": "100000.00"}})
    _store_fake(db, book, admin_user, sha="c" * 64,
                payload={"vat.sales.3pct": {"name": "3%", "current": "999.00"}})
    filings = service.build_filings(db, book.id)
    assert len(filings) == 1
    assert filings[0].value("vat.sales.3pct") == Decimal("999.00")


@pytest.mark.parametrize(("warnings", "expected"), [
    ("单条警告", ["单条警告"]),
    (["可读", 3, None, {"坏": True}], ["可读"]),
    (123, []),
    ({"detail": "坏"}, []),
])
def test_存档列表容错脏警告(client, auth, book, admin_user, db,
                         warnings, expected):
    _store_fake(db, book, admin_user, warnings=warnings)

    response = client.get(
        "/api/taxdecl/declarations", params={"book_id": book.id}, headers=auth)

    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["warnings"] == expected


@pytest.mark.parametrize("payload", [123, "坏", ["坏"]])
def test_比对接口容错非对象载荷(client, auth, book, admin_user, db, payload):
    _store_fake(db, book, admin_user, payload=payload)

    response = client.get(
        "/api/taxdecl/compare", params={"book_id": book.id}, headers=auth)

    assert response.status_code == 200, response.text
    assert response.json()["book_id"] == book.id


def test_导出接口容错非对象载荷(client, auth, book, admin_user, db):
    _store_fake(db, book, admin_user, payload=["坏"])

    response = client.get(
        "/api/taxdecl/export", params={"book_id": book.id}, headers=auth)

    assert response.status_code == 200, response.text
    assert response.content.startswith(b"PK")


def test_比对容错脏载荷条目(db, book, admin_user):
    _store_fake(db, book, admin_user, payload={
        "vat.sales.3pct": {"name": "3%", "current": "100000.00"},
        "vat.tax.due": "不是对象",
        "vat.tax.total": ["坏"],
        "vat.surcharge.city": {"name": 123, "current": "720.00"},
    })

    filings = service.build_filings(db, book.id)

    assert len(filings) == 1
    values = filings[0].values
    assert set(values) == {"vat.sales.3pct", "vat.surcharge.city"}
    assert values["vat.surcharge.city"].name == "vat.surcharge.city"
    assert filings[0].value("vat.surcharge.city") == Decimal("720.00")


@pytest.mark.parametrize(("warnings", "expected"), [
    ("单条警告", ("单条警告",)),
    (123, ()),
    (["可读", 3, None, {"坏": True}], ("可读",)),
])
def test_比对容错脏警告(db, book, admin_user, warnings, expected):
    _store_fake(db, book, admin_user, warnings=warnings)

    filing = service.build_filings(db, book.id)[0]
    result = service.diff_rows(db, book)

    assert filing.warnings == expected
    notices = [n for n in result.notices if n.startswith("x.pdf：")]
    assert notices == [f"x.pdf：{warning}" for warning in expected]


def test_属期不明的存档不进比对(db, book, admin_user):
    _store_fake(db, book, admin_user, year=0, quarter=None)
    assert service.build_filings(db, book.id) == []


def test_缺数行算需核对_单边行不算():
    """缺的一侧有标签 ⇒ 没读到；空的那侧没标签 ⇒ 本来就不参与差额。"""
    gap = DiffRow(group="申报与账面", year=2026, quarter=1, item="x",
                  left_label="申报销售额", right_label="账面营业收入",
                  right=Decimal("100.00"))
    single = DiffRow(group="税额", year=2026, quarter=1, item="只有一边有数",
                     right=Decimal("100.00"))
    assert gap.is_gap and not gap.is_diff
    assert not single.is_gap and not single.is_diff
    assert [row for row in (gap, single) if row.is_diff or row.is_gap] == [gap]


def _filing(form, year, quarter):
    return Filing(form=form, filename="x.pdf", year=year, quarter=quarter, values={})


class _FakeView:
    """假的账套视图：只回答「这一年这一季有没有会计期间」。"""

    def __init__(self, covers=None):
        self._covers = covers or (lambda year, quarter: True)

    def covers_quarter(self, year, quarter):
        return self._covers(year, quarter)


#: 固定的「今天」：2026-12-05 时，2026 年第 4 季度还没到申报期（次年 1 月），
#: 所以 2026 年只期待第 1~3 季度；2025 及更早的年份期待满四季。
TODAY = date(2026, 12, 5)


def _notices(vat, cit_q, cit_y, years, today=TODAY, covers=None, start_year=None):
    result = CompareResult(book_id=1, book_name="x",
                            book_start_year=years[0] if start_year is None
                            else start_year)
    filings = [*vat.values(), *cit_q.values(), *cit_y.values()]
    _missing_filings(filings, vat, cit_q, cit_y, result, _FakeView(covers), today)
    return result.notices


def test_每季度两张表_缺哪张报哪张():
    vat = {(2026, 1): _filing(F.VAT_SME, 2026, 1),
           (2026, 2): _filing(F.VAT_SME, 2026, 2)}
    cit_q = {(2026, 1): _filing(F.CIT_PREPAY, 2026, 1),
             (2026, 2): _filing(F.CIT_PREPAY, 2026, 2)}
    # 2026 年第 4 季度在 2027 年 1 月才到申报期，12 月还不该催。
    assert _notices(vat, cit_q, {}, [2026]) == [
        "2026 年缺季度申报表：增值税第 3 季度；所得税第 3 季度",
    ]


def test_四季都有上传才要求整年度所得税年报():
    # 2025 年已过完四季，是「四季都该有表」的年份。
    vat = {(2025, q): _filing(F.VAT_SME, 2025, q) for q in range(1, 5)}
    # 四个季度都只传了增值税：季度齐了，就该有一份年报
    notices = _notices(vat, {}, {}, [2025])
    assert "2025 年四个季度都有申报，但缺整年度所得税年报" in notices
    # 年报在，就不催了
    cit_y = {2025: _filing(F.CIT_ANNUAL, 2025, None)}
    assert "2025 年缺季度申报表：所得税第 1、2、3、4 季度" in \
        _notices(vat, {}, cit_y, [2025])
    # 只传到第 3 季度：先报缺表，不催年报
    vat3 = {(2025, q): _filing(F.VAT_SME, 2025, q) for q in range(1, 4)}
    assert not any("整年度所得税年报" in n for n in _notices(vat3, {}, {}, [2025]))


def test_只有年报的年份不猜季度也不催年报():
    cit_y = {2025: _filing(F.CIT_ANNUAL, 2025, None)}
    notices = _notices({}, {}, cit_y, [2025])
    assert "2025 年缺季度申报表：增值税第 1、2、3、4 季度；" \
           "所得税第 1、2、3、4 季度" in notices


def test_中间整年一份文件都没有也要报():
    vat = {(2022, 1): _filing(F.VAT_SME, 2022, 1),
           (2024, 1): _filing(F.VAT_SME, 2024, 1)}
    notices = _notices(vat, {}, {}, [2022])
    assert ("2023 年缺季度申报表：增值税第 1、2、3、4 季度；"
            "所得税第 1、2、3、4 季度") in notices


def test_账套没有期间的季度不算缺表():
    """2025 年 7 月才开业的账，1、2 季度没有会计期间 —— 不该被催着补表。"""
    vat = {(2025, 3): _filing(F.VAT_SME, 2025, 3),
           (2025, 4): _filing(F.VAT_SME, 2025, 4)}
    notices = _notices(vat, {}, {}, [2025],
                       covers=lambda year, quarter: quarter >= 3)
    # 只期待第 3、4 季度，增值税这两张都在；缺的是所得税预缴。
    assert "2025 年缺季度申报表：所得税第 3、4 季度" in notices
    assert not any("增值税第 1、2" in n for n in notices), notices


def test_本年没过申报期的季度不算缺表():
    """2026-12-05 时，2026 年第 4 季度的申报期还没到（次年 1 月）。"""
    vat = {(2026, q): _filing(F.VAT_SME, 2026, q) for q in range(1, 4)}
    notices = _notices(vat, {}, {}, [2026])
    assert not any("第 4 季度" in n for n in notices), notices
    # 过了申报期（2027-02-01）就变成该催了
    assert _notices(vat, {}, {}, [2026], today=date(2027, 2, 1)) == [
        "2026 年缺季度申报表：增值税第 4 季度；所得税第 1、2、3、4 季度",
    ]


def test_次年一月不催上一年的第四季度():
    """2027-01-05 打开页面，上一年的 Q4 申报期（1 月 15 日）还没到。"""
    vat = {(2026, q): _filing(F.VAT_SME, 2026, q) for q in range(1, 4)}
    notices = _notices(vat, {}, {}, [2026], today=date(2027, 1, 5))
    assert not any("第 4 季度" in n for n in notices), notices


def test_今年一份都没传也要报():
    """档案里只有 2025 年的表，2026 年 Q1~Q3 早已过申报期 —— 不能不查。"""
    cit_y = {2025: _filing(F.CIT_ANNUAL, 2025, None)}
    notices = _notices({}, {}, cit_y, [2025])
    assert "2026 年缺季度申报表：增值税第 1、2、3 季度；" \
           "所得税第 1、2、3 季度" in notices


def test_账套启用年之前的年份照样要查():
    """账套 2026 年才建，档案里却有一份 2025 年度年报。

    那年的季度表是历史账的事，账套没有 2025 年的会计期间才是常态 ——
    照「没期间就不查」办，那一年会被整年跳过，缺什么都不知道。
    """
    cit_y = {2025: _filing(F.CIT_ANNUAL, 2025, None)}
    notices = _notices({}, {}, cit_y, [2026], start_year=2026,
                       covers=lambda year, quarter: False)
    assert "2025 年缺季度申报表：增值税第 1、2、3、4 季度；" \
           "所得税第 1、2、3、4 季度" in notices


def test_比对结果里带上缺季度申报表提示(db, book, admin_user):
    _store_fake(db, book, admin_user, year=2026, quarter=1)
    result = service.diff_rows(db, book)
    assert any(n.startswith("2026 年缺季度申报表：") for n in result.notices)


def test_导出里金额是数字不是文本(db, book, admin_user):
    from io import BytesIO

    from openpyxl import load_workbook

    _book_with_q1(db, book, admin_user)
    result = service.diff_rows(db, book)
    data = service.export_xlsx(result.rows, book.name)
    sheet = load_workbook(BytesIO(data)).active
    header = [c.value for c in sheet[1]]
    assert header[4] == "左边金额"
    amounts = [row[4].value for row in sheet.iter_rows(min_row=2) if row[4].value is not None]
    assert all(isinstance(v, (int, float, Decimal)) for v in amounts)


def test_导出的底稿写明账面口径(db, book, admin_user):
    """这张表要拿出去传给人看，口径不能只留在页面上。"""
    from io import BytesIO

    from openpyxl import load_workbook

    _book_with_q1(db, book, admin_user)
    cash = _subject(db, book, "1002")
    revenue = _subject(db, book, "5001")
    _draft(db, book, admin_user, date(2026, 3, 15), [
        {"subject_id": cash.id, "direction": "DEBIT",
         "amount": "5000.00", "summary": "物业费"},
        {"subject_id": revenue.id, "direction": "CREDIT",
         "amount": "5000.00", "summary": "物业费"},
    ])
    result = service.diff_rows(db, book)
    assert result.unposted_vouchers == 1
    data = service.export_xlsx(result.rows, book.name,
                                unposted=result.unposted_vouchers)
    sheet = load_workbook(BytesIO(data)).active
    tail = [row[0].value for row in sheet.iter_rows() if row[0].value]
    assert any("含未记账凭证 1 张" in str(v) for v in tail)
    assert any("不含结转损益凭证" in str(v) for v in tail)


def test_导出文本不会变成公式():
    from io import BytesIO

    from openpyxl import load_workbook

    row = DiffRow(
        group="=1+1",
        year=2026,
        quarter=1,
        item="+SUM(A1:A2)",
        left_label="@HYPERLINK(\"https://example.invalid\")",
        right_label="-1-1",
        note="来自 =cmd|' /C calc'!A0",
    )
    data = service.export_xlsx([row], "=BOOK")
    sheet = load_workbook(BytesIO(data)).active
    formulas = [
        (cell.coordinate, cell.value)
        for line in sheet.iter_rows()
        for cell in line
        if cell.data_type == "f"
    ]
    assert not formulas, f"用户文本被写成公式：{formulas}"


# --------------------------------------------------------------------- 接口

def test_接口_列出存档与比对(client, auth, book, admin_user, db):
    _book_with_q1(db, book, admin_user)
    _store_fake(db, book, admin_user,
                payload={"vat.sales.3pct": {"name": "3%", "current": "100000.00"}})

    listed = client.get("/api/taxdecl/declarations", params={"book_id": book.id},
                        headers=auth)
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 1

    compared = client.get("/api/taxdecl/compare", params={"book_id": book.id},
                          headers=auth)
    assert compared.status_code == 200
    body = compared.json()
    assert body["book_id"] == book.id
    assert any(r["item"].startswith("增值税申报销售额") for r in body["rows"])


def test_接口_删除存档(client, auth, book, admin_user, db):
    row = _store_fake(db, book, admin_user)
    resp = client.delete(f"/api/taxdecl/declarations/{row.id}",
                         params={"book_id": book.id}, headers=auth)
    assert resp.status_code == 200
    # 接口用的是另一个会话：按**列**查才不会命中本会话身份映射里的旧对象。
    assert db.scalar(select(TaxDeclaration.id)
                     .where(TaxDeclaration.id == row.id)) is None


def test_接口_越界存档编号在请求层拒绝(client, auth, book):
    resp = client.delete("/api/taxdecl/declarations/2147483648",
                         params={"book_id": book.id}, headers=auth)
    assert resp.status_code == 422


@pytest.mark.parametrize("method", ["get", "put"])
def test_接口_越界设置年度在请求层拒绝(client, auth, book, method):
    kwargs = {"json": {"items": {"vat": ["222102"]}}} if method == "put" else {}
    resp = getattr(client, method)(
        "/api/taxdecl/settings",
        params={"book_id": book.id, "year": 2147483648},
        headers=auth, **kwargs)
    assert resp.status_code == 422


def test_接口_不是申报表的文件被明确拒掉(client, auth, book):
    resp = client.post("/api/taxdecl/declarations", params={"book_id": book.id},
                       headers=auth,
                       files={"file": ("不是申报表.pdf", b"not a pdf", "application/pdf")})
    assert resp.status_code == 400
    assert "没有可参与比对的申报表" in resp.json()["detail"] or \
        "解析失败" in resp.json()["detail"]


def test_接口_只读账号不能上传(client, plain_user, plain_auth, book, db):
    """VIEWER 挂在写接口上会被拦下 —— 与其它写接口同一条判据。"""
    from app.models import UserBook

    db.add(UserBook(user_id=plain_user.id, book_id=book.id, role="VIEWER"))
    db.commit()
    resp = client.post("/api/taxdecl/declarations", params={"book_id": book.id},
                       headers=plain_auth,
                       files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")})
    assert resp.status_code == 403


def test_预缴表勾稽查的是实际利润额不是收入减成本(db, book, admin_user):
    """A200000 主表上没有费用行 —— 拿「利润总额 = 收入 − 成本」去查，
    每个发生过费用的季度都会误报一次（真实样本上实测 4 个季度全中）。"""
    cit = Filing(
        form=F.CIT_PREPAY, filename="所得税2026Q1.pdf", year=2026, quarter=1,
        values={
            "cit.revenue": _v("cit.revenue", "营业收入", ytd="100000.00"),
            "cit.cost": _v("cit.cost", "营业成本", ytd="40000.00"),
            "cit.profit": _v("cit.profit", "利润总额", ytd="30000.00"),
            "cit.actual_profit": _v("cit.actual_profit", "实际利润额", ytd="30000.00"),
        },
    )
    result = compare(db, book, [cit])
    checks = [r for r in result.rows if r.group == "表内勾稽"]
    assert len(checks) == 1
    assert not checks[0].is_diff


def test_同期对比用的是当季数不是累计(db, book, admin_user):
    """一季度累计 100,000、二季度累计 250,000 ⇒ 二季度当季 150,000。"""
    q1 = Filing(form=F.CIT_PREPAY, filename="所得税2026Q1.pdf", year=2026, quarter=1,
                values={"cit.revenue": _v("cit.revenue", "营业收入", ytd="100000.00")})
    q2 = Filing(form=F.CIT_PREPAY, filename="所得税2026Q2.pdf", year=2026, quarter=2,
                values={"cit.revenue": _v("cit.revenue", "营业收入", ytd="250000.00")})
    result = compare(db, book, [q1, q2, replace(_vat_q1(), quarter=2, filename="增值税2026Q2.pdf")])
    row = _row(result, "同期：增值税销售额")
    assert row.right == Decimal("150000.00")
    assert row.diff == Decimal("-50000.00")


def _vat_q2_with_ytd(current="100000.00", ytd="300000.00"):
    """第二季度的增值税表：本期 10 万，本年累计 30 万。"""
    base = _vat_q1()
    return replace(base, quarter=2, filename="增值税2026Q2.pdf", values={
        **base.values,
        "vat.sales.3pct": _v("vat.sales.3pct", "3%", current, ytd),
    })


def test_同期也直接比本年累计_不靠上一季度的表(db, book, admin_user):
    """增值税表的本年累计列 vs 所得税预缴表的本年累计。

    上一季度的所得税表不在时，当季数推不出来，累计这条线还在 ——
    「增值税申报 20 万、所得税申报 30 万」这种不一致不能因为缺一张表就看不见。
    """
    cit = Filing(form=F.CIT_PREPAY, filename="所得税2026Q2.pdf", year=2026, quarter=2,
                 values={"cit.revenue": _v("cit.revenue", "营业收入", ytd="400000.00")})
    result = compare(db, book, [_vat_q2_with_ytd(), cit])
    row = _row(result, "同期累计：增值税本年累计")
    assert row.left == Decimal("300000.00")
    assert row.right == Decimal("400000.00")
    assert row.is_diff
    # 缺上一季度的所得税表：当季数推不出来，那条线不出行
    assert not any(r.item.startswith("同期：增值税销售额") for r in result.rows)


def test_累计比上一季度还小要说明而不是比出一个负数(db, book, admin_user):
    """本季累计 < 上季累计 ⇒ 申报表本身填错了，当季收入不可信。"""
    q1 = Filing(form=F.CIT_PREPAY, filename="所得税2026Q1.pdf", year=2026, quarter=1,
                values={"cit.revenue": _v("cit.revenue", "营业收入", ytd="100000.00")})
    q2 = Filing(form=F.CIT_PREPAY, filename="所得税2026Q2.pdf", year=2026, quarter=2,
                values={"cit.revenue": _v("cit.revenue", "营业收入", ytd="50000.00")})
    result = compare(db, book, [q1, q2, _vat_q2_with_ytd()])
    assert any("比上一季度还小" in n for n in result.notices)
    assert not any(r.item.startswith("同期：增值税销售额") for r in result.rows)


def test_跨年的申报表不被后一年覆盖(db, book, admin_user):
    """键只有季度时后一年会顶掉前一年 —— 多年账套的跨表比对会整片消失。"""
    vat24 = replace(_vat_q1(), year=2024, filename="增值税2024Q1.pdf")
    cit24 = Filing(form=F.CIT_PREPAY, filename="所得税2024Q1.pdf", year=2024, quarter=1,
                   values={"cit.revenue": _v("cit.revenue", "营业收入", ytd="90000.00")})
    vat25 = replace(_vat_q1(), year=2025, filename="增值税2025Q1.pdf")
    cit25 = replace(cit24, year=2025, filename="所得税2025Q1.pdf")
    result = compare(db, book, [vat24, cit24, vat25, cit25])
    cross = [r for r in result.rows if r.item.startswith("同期：增值税销售额")]
    assert {r.year for r in cross} == {2024, 2025}, \
        "跨表比对只出了一年的行：" + "、".join(f"{r.year}" for r in cross)


# --------------------------------------------------------------------- 真实样本

#: 真实申报表 PDF **不入库**：它们带着纳税人名称与识别号，把它推进 git 就等于
#: 把一家公司的申报底稿一起推出去。要跑这一条，指一个本地样本目录：
#:
#:     TAXDECL_SAMPLES=~/Downloads/星悦荟税务申报表 pytest -k 真实样本
import os as _os
from pathlib import Path as _Path

_SAMPLES = _os.environ.get("TAXDECL_SAMPLES")

#: 文件名里带这些字样的，**一定**是支持比对的三种表之一；认不出来就是解析
#: 出了毛病（整份认不出时，原来那条「认出的表完整」的断言照样通过）。
_SUPPORTED_NAME_HINTS = ("A200000", "A100000", "增值税及附加税费申报表")

#: 增值税的**附列资料**（附列资料一、附列资料二）是主表的附页，不是独立的
#: 申报表 —— 文件名里也带「增值税及附加税费申报表」，但它本来就不该被
#: 认成一张表。拿它当「认不出来」的例子，是把正常的当成故障。
_NOT_A_FORM_HINT = ("附列资料",)


@pytest.mark.skipif(not _SAMPLES, reason="未设置 TAXDECL_SAMPLES，跳过真实样本")
def test_真实样本整目录都能解析():
    from app.taxdecl.parser import parse_declaration

    pdfs = sorted(_Path(_SAMPLES).expanduser().rglob("*.pdf"))
    assert pdfs, "样本目录里没有 PDF"

    supported = 0
    missed = []
    for pdf in pdfs:
        parsed = parse_declaration(str(pdf), pdf.name)
        for form in parsed.forms:
            assert form.form in F.SUPPORTED_FORMS
            assert form.period_end is not None, f"{pdf.name} 的属期没认出来"
            assert form.values, f"{pdf.name} 一行数都没读到"
            supported += 1
        if not parsed.forms and any(h in pdf.name for h in _SUPPORTED_NAME_HINTS) \
                and not any(h in pdf.name for h in _NOT_A_FORM_HINT):
            missed.append(pdf.name)
    assert not missed, "这些文件认不出支持表：" + "、".join(missed[:5])
    # 样本里增值税季度表 + 所得税预缴/年报，至少几十张
    assert supported >= 30


@pytest.mark.skipif(not _SAMPLES, reason="未设置 TAXDECL_SAMPLES，跳过真实样本")
def test_真实样本里两家的收入差异会被列出来():
    """星悦荟样本：2025 年第 3 季度增值税本年累计 1,621,562.99、所得税本年累计
    673,942.98 ⇒ 差 947,620.01。这一行必须出现在跨表比对里。

    **这是真数据上的回归**：口径一改（当季 vs 累计、倒推 vs 直接取），差额就会变，
    测试当场炸。换样本目录要改这个期望值 —— 那是数据变了，不是代码坏了。
    """
    from app.taxdecl.compare import _cross_form
    from app.taxdecl.parser import parse_declaration

    sales = ("vat.sales.3pct", "vat.sales.5pct", "vat.sales.fixed",
             "vat.sales.exempt", "vat.sales.export")
    vat: dict = {}
    cit_q: dict = {}
    for pdf in sorted(_Path(_SAMPLES).expanduser().rglob("*.pdf")):
        parsed = parse_declaration(str(pdf), pdf.name)
        for form in parsed.forms:
            if form.period_end is None:
                continue
            key = (form.period_end.year, (form.period_end.month - 1) // 3 + 1)
            if form.form == F.VAT_SME:
                vat[key] = Filing(form=F.VAT_SME, filename=pdf.name, year=key[0],
                                  quarter=key[1],
                                  values={c: form.values[c] for c in sales
                                          if c in form.values})
            elif form.form == F.CIT_PREPAY and "cit.revenue" in form.values:
                cit_q[key] = Filing(form=F.CIT_PREPAY, filename=pdf.name, year=key[0],
                                    quarter=key[1],
                                    values={"cit.revenue": form.values["cit.revenue"]})
    result = CompareResult(book_id=1, book_name="样本", book_start_year=2021)
    _cross_form(vat, cit_q, result)
    rows = {(r.year, r.quarter): r for r in result.rows
            if r.item.startswith("同期累计：")}
    assert (2025, 3) in rows, "2025 年第 3 季度的累计对比行不见了"
    assert rows[(2025, 3)].diff == Decimal("947620.01"), \
        "2025 年第 3 季度的累计差额变了：" + str(rows[(2025, 3)].diff)


def test_一般纳税人的增值税表不被当成小规模季度表():
    """一般纳税人**按月**申报，行次也与小规模表不同。

    当成小规模季度表入库，缺表核对就会按「每季一张」去催那种账 ——
    催出来的全是假的。认不出来，好过认成一张算错的表。
    """
    assert _segment_key("增值税及附加税费申报表（小规模纳税人适用）") == F.VAT_SME
    assert _segment_key("增值税及附加税费申报表（一般纳税人适用）") is None


def test_名称像支持表的文件必须至少认出一张表():
    """整份认不出来时也要失败 —— 「认出的表都完整」在零表文件上是空断言。

    提示词只认表单编号与增值税表标题，不认「城建税…申报表」那种不参与
    比对的表 —— 认宽了会把 300 多份不参与比对的税种文件当成解析失败。
    """
    def hinted(name: str) -> bool:
        return any(h in name for h in _SUPPORTED_NAME_HINTS)

    assert hinted("《A200000…预缴纳税申报表（A类）》")
    assert hinted("《中华人民共和国企业所得税年度纳税申报表（A类）》（A100000）")
    assert hinted("《增值税及附加税费申报表（小规模纳税人适用）》")
    assert not hinted("《城建税、教育费附加、地方教育附加税（费）申报表》")
    assert not hinted("《印花税纳税申报（报告）表》")


def test_小企业版年报缺的行不报警报():
    """年报有两种版本：一般企业版有「研发费用」「其他收益」，小企业版没有。

    缺了不是「没读出来」，报出来就成了每次都有的假警报 —— 真出事时反而看不见。
    但**该有的行**没有，还是得报。
    """
    from app.taxdecl.parser import _extract_rows

    lines = [
        Line((_tok("一、营业收入"), _tok("522675.04", 50))),
        Line((_tok("本年累计实际已缴纳的所得税额"), _tok("0.00", 50))),
    ]
    values, warnings = _extract_rows(lines, F.CIT_ANNUAL)

    # 同一行、两种叫法：小企业版叫「本年累计实际已缴纳的所得税额」
    assert values["cit.prepaid"].annual == Decimal("0.00")
    assert not [w for w in warnings if "研发费用" in w or "其他收益" in w]
    # 真的缺了要报
    assert any("营业利润" in w for w in warnings)


def test_年报的预缴所得税额两种叫法都能认():
    from app.taxdecl.parser import _extract_rows

    lines = [Line((_tok("减：本年累计预缴所得税额"), _tok("477.58", 50)))]
    values, _ = _extract_rows(lines, F.CIT_ANNUAL)
    assert values["cit.prepaid"].annual == Decimal("477.58")


def test_纳税人在封面页也不漏读():
    """年报的纳税人字段可能排在第 2/4/6 页，不在开头几十行里。"""
    from app.taxdecl.parser import _parse_header

    lines = [Line((_tok(f"第 {i} 行"),)) for i in range(80)]
    lines.append(Line((_tok("纳税人识别号（统一社会信用代码）："), _tok("91440101MA5XXXXX1A"))))
    lines.append(Line((_tok("纳税人名称：某某公司"),)))
    name, tax_no = _parse_header(lines)
    assert name == "某某公司"
    assert tax_no == "91440101MA5XXXXX1A"


def test_格子数不对就不取值():
    """四格的行只读到三格 —— 按顺序切会静默错位（本期丢、累计取到本期）。"""
    from app.taxdecl.parser import _extract_rows

    # 三格：本期一格 + 累计两格，凑不成 2 格或 4 格
    lines = [Line((_tok("应征增值税不含税销售额（3%征收率）"),
                   _tok("100.00", 50), _tok("200.00", 60), _tok("300.00", 70)))]
    values, warnings = _extract_rows(lines, F.VAT_SME)
    assert "vat.sales.3pct" not in values
    assert any("格数异常" in w for w in warnings)


def test_金额格按横坐标排不按绘制顺序():
    """PDF 文字层可能先画右列；按 x 排才对得上「前半本期、后半累计」。"""
    from app.taxdecl.parser import _cells_after

    line = Line((_tok("销售额"), _tok("9,356.44", 60), _tok("0.00", 50)))
    cells = _cells_after(line, line.tokens[0])
    assert [c.text for c in cells] == ["0.00", "9,356.44"]


def test_同一张表在文件里出现两次只取一份():
    """年报封面清单页也会出现 A100000，落两份会造出一行假的重复差异。"""
    from app.taxdecl.parser import parse_lines

    lines = [
        Line((_tok("封面"),)),
        Line((_tok("A100000 中华人民共和国企业所得税年度纳税申报表"),)),
        Line((_tok("一、营业收入"), _tok("100.00", 50))),
        Line((_tok("附页"),)),
        Line((_tok("A100000 中华人民共和国企业所得税年度纳税申报表"),)),
        Line((_tok("一、营业收入"), _tok("999.00", 50))),
    ]
    parsed = parse_lines(lines, "年报.pdf")
    annual = [f for f in parsed.forms if f.form == F.CIT_ANNUAL]
    assert len(annual) == 1
    # 取的是**第一段**（封面清单页排在前面）
    assert annual[0].values["cit.revenue"].annual == Decimal("100.00")
