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
from app.models import Book, Subject, TaxDeclaration, Voucher
from app.taxdecl import forms as F
from app.taxdecl import service
from app.taxdecl.compare import DiffRow, Filing, compare
from app.taxdecl.parser import FiledValue, _find_anchor, _parse_period, _split_cells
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


def test_税额三项口径(db, book, admin_user):
    """计提 = 未交增值税 6000 + 城建税 720；销项税额**不算**计提。"""
    _book_with_q1(db, book, admin_user)
    result = compare(db, book, [_vat_q1()])
    declared = _row(result, "申报应纳")
    assert declared.left == Decimal("6720.00")   # 增值税 6000 + 城建税 720
    assert declared.right == Decimal("6720.00")  # 账上计提
    assert not declared.is_diff

    assert _row(result, "账上实缴").left == Decimal("6000.00")
    assert _row(result, "期末未交").left == Decimal("720.00")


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


def test_属期不明的存档不进比对(db, book, admin_user):
    _store_fake(db, book, admin_user, year=0, quarter=None)
    assert service.build_filings(db, book.id) == []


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


def test_目录导入只允许白名单内(monkeypatch, tmp_path):
    from fastapi import HTTPException

    from app.core.config import settings
    from app.taxdecl import storage

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (allowed / "发票.pdf").write_bytes(b"x")
    outside = tmp_path / "outside"
    outside.mkdir()

    monkeypatch.setattr(settings, "tax_import_roots", str(allowed))
    assert storage.resolve_import_dir(str(allowed)) == allowed.resolve()
    with pytest.raises(HTTPException) as exc:
        storage.resolve_import_dir(str(outside))
    assert exc.value.status_code == 403
    # 共同前缀不算子路径：/allowed_evil 不能因为以 /allowed 开头就放行
    evil = tmp_path / "allowed_evil"
    evil.mkdir()
    with pytest.raises(HTTPException):
        storage.resolve_import_dir(str(evil))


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


# --------------------------------------------------------------------- 真实样本

#: 真实申报表 PDF **不入库**：它们带着纳税人名称与识别号，把它推进 git 就等于
#: 把一家公司的申报底稿一起推出去。要跑这一条，指一个本地样本目录：
#:
#:     TAXDECL_SAMPLES=~/Downloads/星悦荟税务申报表 pytest -k 真实样本
import os as _os
from pathlib import Path as _Path

_SAMPLES = _os.environ.get("TAXDECL_SAMPLES")


@pytest.mark.skipif(not _SAMPLES, reason="未设置 TAXDECL_SAMPLES，跳过真实样本")
def test_真实样本整目录都能解析():
    from app.taxdecl.parser import parse_declaration

    pdfs = sorted(_Path(_SAMPLES).expanduser().rglob("*.pdf"))
    assert pdfs, "样本目录里没有 PDF"

    supported = 0
    for pdf in pdfs:
        parsed = parse_declaration(str(pdf), pdf.name)
        for form in parsed.forms:
            assert form.form in F.SUPPORTED_FORMS
            assert form.period_end is not None, f"{pdf.name} 的属期没认出来"
            assert form.values, f"{pdf.name} 一行数都没读到"
            supported += 1
    # 样本里增值税季度表 + 所得税预缴/年报，至少几十张
    assert supported >= 30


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
