"""2026-11-07 审查整改 · accounting 组（F01/F02/F03/F04/F05/F13/F17/F18/F19/F66/F67/F77）。

**本阶段只跑「不连数据库」的那几条。** 分工要求：本阶段禁止运行任何连库的
测试、也禁止测试库初始化/清理，所以下面凡是连库的用例都**写好了但没有执行**，
由收口阶段在安全隔离之后串行跑。纯函数那几条（不带 ``db``/``client`` 夹具的）
本阶段已经跑过，结果见整改结果文档。

每条用例的 docstring 写明它守的是哪一条缺陷、坏掉时会表现成什么。
"""
from __future__ import annotations

import io
import types
from datetime import date
from decimal import Decimal

import pytest
from openpyxl import Workbook
from sqlalchemy import select

from app.accounting.periods import (SubjectChangeConfirmRequired, batch_unclose,
                                    carry_forward_profit, carry_forward_status,
                                    close_period, year_end_carry)
from app.models import (BankStatement, BankStatementRow, BankStatementRowSubject,
                        BankStatementRule, InvoiceRule, Period, PeriodOpening,
                        Subject, Voucher)
from tests.accounting_helpers import close_any


# ===================================================================== 夹具与助手


def _close_year(db, book, periods, admin_user):
    """把 2026 全年结完（结转损益 + 结账），让年度结转的前置条件成立。"""
    for m in range(1, 13):
        p = db.get(Period, periods[m].id)
        if p.locked:
            continue
        try:
            carry_forward_profit(db, book.id, p, admin_user)
        except ValueError:
            pass          # 该月没损益，跳过
        close_any(db, book, p, admin_user)


def _year_end_vouchers(db, book, year: int = 2026) -> list[Voucher]:
    """年度结转写下的那张「结转本年利润」。"""
    return list(db.scalars(
        select(Voucher).where(
            Voucher.book_id == book.id, Voucher.source == "CARRY_FORWARD",
            Voucher.remark.like(f"{year}年 结转本年利润%"),
        ).order_by(Voucher.id)).all())


def _closing(db, book, code: str, year: int = 2026, month: int = 12) -> Decimal:
    """某个科目在期末的余额（内部口径：借正贷负）。"""
    from app.ledger.engine import LedgerEngine

    subject_id = db.scalar(select(Subject.id).where(
        Subject.book_id == book.id, Subject.year == year, Subject.code == code))
    ord_ = db.scalar(select(Period.ord).where(
        Period.book_id == book.id, Period.year == year, Period.month == month))
    return LedgerEngine.for_ledger(db, book.id).figures(subject_id, ord_).closing


def _subject(sid: int, code: str, name: str, direction: str = "DEBIT",
             is_leaf: bool = True) -> types.SimpleNamespace:
    return types.SimpleNamespace(id=sid, code=code, name=name,
                                  direction=direction, is_leaf=is_leaf)


def _index(*subjects):
    return ({s.code: s for s in subjects}, {s.name: s for s in subjects})


def _xlsx(rows: list[list]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    for row in rows:
        sheet.append(row)
    output = io.BytesIO()
    workbook.save(output)
    return output.getvalue()


YONYOU_HEADER = ["会计年度", "会计期间", "科目编码", "科目名称", "外币名称",
                 "期初借方", "期初贷方", "本期发生借方", "本期发生贷方",
                 "期末借方", "期末贷方"]


def _yonyou(rows, header=YONYOU_HEADER):
    return [list(header)] + [list(r) for r in rows]


def _yonyou_row(code, name, od=0.0, oc=0.0, ed=0.0, ec=0.0, year="2026",
                period="月份：2026.10-2026.10"):
    return [year, period, code, name, "", od, oc, 0.0, 0.0, ed, ec]


# ===================================================================== F13（纯函数）


def test_F13_整段1xxx被标成损益类时报错():
    """F13：编码首位（大类码）与「类型」对不上，必须报错。

    以前这道校验有个盲区：**整段 1xxx 都被标成「损益类」**时，这个首位在
    本表里只用过一种类别，判据以为「这是另一套编号体系」就整体跳过了。
    而损益类科目会被自动置上 ``carry_forward``，月末结转会把资产科目的
    余额整体搬进本年利润 —— 钱凭空消失，借贷仍然平衡，系统自检查不出来。

    这条用例不连库（纯解析），本阶段已跑。
    """
    from app.accounting.subject_importer import parse_subject_workbook

    body = _xlsx([
        ["类型", "级次", "科目编码", "科目名称", "余额方向"],
        ["损益", 1, "1001", "现金", "借"],
    ])
    result = parse_subject_workbook(body, "会计科目.xlsx")

    assert result["ok"] is False, "整段 1xxx 标成损益类却通过了校验"
    assert any("编码首位" in e["message"] for e in result["errors"]), result["errors"]


def test_F13_旧准则的6xxx损益类不误伤():
    """反向用例：首位不在本账套体系里的（旧准则 6xxx 损益类）不判。

    另一套编号体系无从比较 —— 拿本账套的规则去判它就是误伤。
    """
    from app.accounting.subject_importer import parse_subject_workbook

    body = _xlsx([
        ["类型", "级次", "科目编码", "科目名称", "余额方向"],
        ["损益", 1, "6001", "主营业务收入", "贷"],
    ])
    result = parse_subject_workbook(body, "会计科目.xlsx")

    assert result["ok"] is True, result["errors"]


# ===================================================================== F19（纯函数）


def test_F19_负数余额行不再被当成空行丢掉():
    """F19：用友余额表里的**红字**（负数）余额以前被静默跳过。

    判据原来是 ``> 0``，负数一律当空行 → 预览里少一行 → 整份表借贷不平 →
    保存被拒，而用户只看到一句「期初试算不平」，指不出是哪一行。

    这条用例不连库（纯解析），本阶段已跑。
    """
    from app.accounting.opening_importer import parse_opening_rows

    by_code, by_name = _index(
        _subject(1, "1121", "银行存款-工商"),
        _subject(2, "112201", "应收账款-甲", "DEBIT"),
    )
    out = parse_opening_rows(_yonyou([
        _yonyou_row("1121", "  银行存款-工商", od=-100.0),      # 借方栏负数 = 贷方红字
        _yonyou_row("112201", "  应收账款-甲", oc=-100.0),     # 贷方栏负数 = 借方红字
    ]), subjects_by_code=by_code, subjects_by_name=by_name)

    rows = {r["code"]: r for r in out["rows"]}
    assert "1121" in rows, "借方栏的负数行被当成空行丢掉了"
    assert rows["1121"]["signed"] == "-100.00"
    assert rows["1121"]["display_side"] == "贷"
    assert rows["112201"]["signed"] == "100.00"
    assert rows["112201"]["display_side"] == "借"
    # 方向定下来了，合计才算得出来（一红一黑，各 100 → 平）
    assert out["balanced"] is True, out


def test_F19_被跳过的行要带上行号与科目():
    """F19 的一半：跳过的行要能对上源文件里的哪一行。

    以前只给一个「跳过 N 行」，而用友表里几百行全是 0 —— 用户对不上是哪一行。
    """
    from app.accounting.opening_importer import parse_opening_rows

    by_code, by_name = _index(
        _subject(1, "1121", "银行存款-工商"),
        _subject(2, "112201", "应收账款-甲", "DEBIT"),
    )
    out = parse_opening_rows(_yonyou([
        _yonyou_row("1121", "  银行存款-工商", od=100.0),
        _yonyou_row("112201", "  应收账款-甲", od=0.0, oc=0.0),   # 全零行
        ["2026", "月份：2026.10-2026.10", "1122", "  合计", "", 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    ]), subjects_by_code=by_code, subjects_by_name=by_name)

    skipped = {s["code"]: s["line"] for s in out["skipped_rows"]}
    assert skipped.get("112201") == 3, out["skipped_rows"]
    assert "1122" in skipped, out["skipped_rows"]
    # 全零行不进预览
    assert "112201" not in {r["code"] for r in out["rows"]}


# ===================================================================== F66（纯函数）


def test_F66_小写与export前缀的键名一样算逃生口(tmp_path):
    """F66：``.env`` 里的键名要**归一**之后再比对。

    pydantic-settings 认小写键，也认 dotenv 的 ``export KEY=value`` 写法 ——
    只认全大写裸键时，这两种写法会让逃生口「打开了但闸门看不见」：
    既不阻断，也不列入 problems。

    这条用例不连库，本阶段已跑。
    """
    from app.core.config import persistent_escape_hatches

    env = tmp_path / ".env"
    env.write_text(
        "trusted_proxies_warn_only=true\n"
        "export MCP_ALLOWED_HOSTS_WARN_ONLY=1\n",
        encoding="utf-8")

    found = dict(persistent_escape_hatches(env))
    assert found.get("TRUSTED_PROXIES_WARN_ONLY") == "true", found
    assert found.get("MCP_ALLOWED_HOSTS_WARN_ONLY") == "1", found


# ===================================================================== F67（纯函数）


def test_F67_科目编码去掉首尾空白但拒绝内部空白():
    """F67：编码的归一口径只有一份。

    以前三处不一致：新建原样入库、修改 strip、导入直接拒空白 ——
    库里能同时存在 "1001" 与 "1001 "，而凭证导入按 strip 后的编码建索引，
    两行塌成一个键，命中哪一行看查询顺序。

    这条用例不连库（纯函数），本阶段已跑。
    """
    from fastapi import HTTPException

    from app.api.subjects import _normalize_code

    assert _normalize_code(" 1001 ") == "1001"
    with pytest.raises(HTTPException) as e:
        _normalize_code("10 01")
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        _normalize_code("   ")


# ===================================================================== F04（纯函数）


def test_F04_专用密钥与旧JWT密钥同时被接受(monkeypatch):
    """F04：结转签名与 JWT 密钥**解耦**，但旧签名不许立刻失效。

    轮换 JWT_SECRET 之前先把它的当前值填进 ``CARRY_FORWARD_SIGNATURE_SECRET``，
    派生算法逐字相同 → 存量签名继续有效；此后 JWT_SECRET 怎么换都不影响结转。

    这条用例不连库（纯函数），本阶段已跑。
    """
    from app.accounting.periods import _accepted_signature_keys, _derive_signature_key
    from app.core import config

    monkeypatch.setattr(config.settings, "carry_forward_signature_secret", "")
    monkeypatch.setattr(config.settings, "jwt_secret", "JWT-OLD")
    monkeypatch.setattr(config.settings, "carry_forward_signature_previous_secret", "")
    assert _accepted_signature_keys() == [_derive_signature_key("JWT-OLD")], \
        "没配专用密钥时必须与旧版逐字相同（升级不需要任何动作）"

    # 轮换：JWT_SECRET 换成新的，专用密钥放旧值 → 旧签名仍被接受
    monkeypatch.setattr(config.settings, "jwt_secret", "JWT-NEW")
    monkeypatch.setattr(config.settings, "carry_forward_signature_secret", "JWT-OLD")
    keys = _accepted_signature_keys()
    assert _derive_signature_key("JWT-OLD") in keys, keys
    assert _derive_signature_key("JWT-NEW") in keys, keys

    # 轮换专用密钥本身：旧值放 PREVIOUS，新旧两把都认
    monkeypatch.setattr(config.settings, "carry_forward_signature_secret", "NEW-DEDICATED")
    monkeypatch.setattr(config.settings, "carry_forward_signature_previous_secret", "JWT-OLD")
    keys = _accepted_signature_keys()
    assert _derive_signature_key("NEW-DEDICATED") in keys, keys
    assert _derive_signature_key("JWT-OLD") in keys, keys


# ===================================================================== F01（连库 · 本阶段未执行）


def test_F01_重新结转12月不删年度结转凭证(
    db, book, periods, subjects, admin_user, make_voucher
):
    """F01：「重新结转损益」不许把年度结转那张「结转本年利润」一起删掉。

    被删掉又没重建 → 12 月末的资产负债表上「本年利润」重新挂上全年利润、
    「未分配利润」变成 0 —— 借贷仍然平衡、试算平衡与结账校验全部通过，
    **全程无报错**。

    修法：``carry_forward_profit`` 只处理「月末结转损益」那两张，
    年度结转那张归 ``year_end_carry`` 自己删/重做。
    """
    make_voucher("2026-01-10", dr=[("1002", 1000, "x")], cr=[("5001", 1000, "x")],
                 posted=True)
    make_voucher("2026-12-10", dr=[("1002", 500, "x")], cr=[("5001", 500, "x")],
                 posted=True)
    _close_year(db, book, periods, admin_user)
    year_end_carry(db, book, admin_user, 2026, 2027)
    assert len(_year_end_vouchers(db, book)) == 1, "前置不成立：年度结转没有生成凭证"

    dec = db.get(Period, periods[12].id)
    # 「改了 12 月的数 → 反结账 → 重新结转」是标准动作
    batch_unclose(db, book.id, dec, admin_user, revert_posting=True, commit=False)
    db.flush()
    make_voucher("2026-12-20", dr=[("1002", 300, "x")], cr=[("5001", 300, "x")])
    carry_forward_profit(db, book.id, dec, admin_user)

    assert len(_year_end_vouchers(db, book)) == 1, \
        "重新结转损益把年度结转的「结转本年利润」凭证删掉了"


def test_F01_重新结转后年度结转凭证仍然认得出来(
    db, book, periods, subjects, admin_user, make_voucher
):
    """F01 的另一半：那张凭证不但要留着，还要**仍然验签通过**。

    签名链把同一期间的结转凭证串起来（签名算的是「前一张系统结转凭证 id」）。
    月末那两张被删掉重建之后，年度结转那张的链就断了 —— 验签不过 →
    它会被当成「来源不明的结转凭证」，下一次年度结转直接报错停下。
    所以删完之后要把**删之前验过是系统生成的**那些重新签一遍。
    """
    make_voucher("2026-01-10", dr=[("1002", 1000, "x")], cr=[("5001", 1000, "x")],
                 posted=True)
    make_voucher("2026-12-10", dr=[("1002", 500, "x")], cr=[("5001", 500, "x")],
                 posted=True)
    _close_year(db, book, periods, admin_user)
    year_end_carry(db, book, admin_user, 2026, 2027)

    dec = db.get(Period, periods[12].id)
    batch_unclose(db, book.id, dec, admin_user, revert_posting=True, commit=False)
    db.flush()
    make_voucher("2026-12-31", dr=[("1002", 300, "x")], cr=[("5001", 300, "x")])
    carry_forward_profit(db, book.id, dec, admin_user)
    # 重新结转会删掉旧结转凭证、留下断号；真实用户点「整理凭证」再结账。
    from app.accounting.organize import apply_organize
    apply_organize(db, book_id=book.id, user=admin_user, period_id=dec.id)

    status = carry_forward_status(db, db.get(Period, periods[12].id))
    assert status["system_vouchers"], \
        "年度结转那张被降级成「非系统生成」了（签名链断了）"

    # **按真实用户步骤重新结账 12 月**：year_end_carry 要求本年度全部结账，
    # 反结账后不结回去会直接命中「年度结转前必须全部结账」。
    # 会话是 autoflush=False，commit=False 之后必须 flush，否则 year_end_carry
    # 的列查询看不到「已结账」。
    close_period(db, db.get(Period, periods[12].id), admin_user, commit=False)
    db.flush()

    # 再跑一次年度结转：不能报「来源不明的结转凭证」
    year_end_carry(db, book, admin_user, 2026, 2027)
    assert len(_year_end_vouchers(db, book)) == 1, "年度结转重跑没有重做那张凭证"


# ===================================================================== F03（连库 · 本阶段未执行）


def test_F03_年度结转第二次执行按删除后的余额重算(
    db, book, periods, subjects, admin_user, make_voucher
):
    """F03：冲平金额必须在**删掉旧凭证之后**、并按「含未记账」口径重算。

    以前 ``bal`` 用的是删除之前构造的引擎（实例内记忆化），算的是「含上一次
    结转本年利润凭证」的余额；旧凭证删了，金额却还是旧的那个 ——
    本年利润冲不平、未分配利润错位，并被写进次年 1 月的期初快照。

    更隐蔽的一层（收口核验 D1）：生产路径上 ``year_end_carry`` 进入时 12 月
    **必然已结账**（前置要求），于是 ``batch_unclose(revert_posting=True)``
    必然执行，把 12 月所有凭证退回 UNPOSTED。若重算仍用默认「只看 POSTED」
    的引擎，刚补的调整分录会被排除，算出的仍是旧数。

    场景（按真实用户步骤）：2026 年利润 1000，第一次年度结转后本年利润=0、
    未分配利润=-1000；用户反结账 12 月、补一张 ``借 3103 20 / 贷 1002 20``
    （已记账）、重新结账 12 月、再点年度结转。第二次年度结转的正确结果是
    **本年利润=0、未分配利润=-980**（调整让利润少了 20）。
    """
    make_voucher("2026-01-10", dr=[("1002", 1000, "x")], cr=[("5001", 1000, "x")],
                 posted=True)
    _close_year(db, book, periods, admin_user)
    year_end_carry(db, book, admin_user, 2026, 2027)
    assert _closing(db, book, "3103") == Decimal("0"), "前置不成立：本年利润没有冲平"
    assert _closing(db, book, "310415") == Decimal("-1000"), "前置不成立：未分配利润不对"

    # **真实用户步骤**：反结账 12 月（凭证退回未记账）→ 改数 → 重新结账 →
    # 再点年度结转。不能走 revert_posting=False，那条路绕开了生产必经分支。
    dec = db.get(Period, periods[12].id)
    batch_unclose(db, book.id, dec, admin_user, revert_posting=True, commit=False)
    db.flush()
    make_voucher(date(2026, 12, 31), dr=[("3103", 20, "手工调整")],
                 cr=[("1002", 20, "手工调整")], posted=True)
    close_period(db, db.get(Period, periods[12].id), admin_user, commit=False)
    # 会话 autoflush=False（app/core/db.py）：commit=False 的结账必须先 flush，
    # 否则 year_end_carry 的列查询仍看到「未结账」。
    db.flush()

    year_end_carry(db, book, admin_user, 2026, 2027)

    assert _closing(db, book, "3103") == Decimal("0"), \
        "第二次年度结转没有把本年利润冲平（用的是删除前的旧余额/漏算未记账调整）"
    assert _closing(db, book, "310415") == Decimal("-980"), \
        "未分配利润错位：按删除后的余额算应当是 -980"


# ===================================================================== F05（连库 · 本阶段未执行）


def test_F05_导入的结转凭证单列出来(db, book, periods, subjects, admin_user, make_voucher):
    """F05：结转状态用全仓唯一那份判据，并把「系统生成 / 导入」分开。

    以前这里只认 ``source == "CARRY_FORWARD"``，而 ``organize.is_carry_forward``
    是另一份判据（来源标记 + remark/分录摘要）—— 导入的结转凭证
    ``source`` 是 ``IMPORT``、摘要写着「期间损益结转」，于是结账页说
    「没结转」、MCP 说有，两个界面给出相反答案。

    而「重新结转损益」只删系统生成的那几张 —— 导入的那几张要人工处理，
    所以必须单独列出来。
    """
    make_voucher("2026-03-10", dr=[("1002", 100, "期间损益结转")],
                 cr=[("5001", 100, "期间损益结转")], source="IMPORT")

    status = carry_forward_status(db, periods[3])
    assert status["has"] is True, "导入的结转凭证没有被认出来"
    assert status["imported_vouchers"], "导入的结转凭证没有单列出来"
    assert status["vouchers"] == [], \
        "导入的凭证不该被当成「重新结转会删掉的系统凭证」"


# ===================================================================== F02（连库 · 本阶段未执行）


def test_F02_有流水对账单的账套也删得掉(client, auth, db, book, subjects):
    """F02：删账套时银行对账单那三张表也要清。

    ``bank_statement`` / ``bank_statement_rule`` / ``bank_statement_row_subject``
    对 ``subject.id`` 都是 RESTRICT —— 以前只清了发票那几张，
    于是「上传过对账单」的账套删不掉：管理员收不回授权、也删不掉这个用户。
    """
    from sqlalchemy import func

    def _count(model, **where) -> int:
        stmt = select(func.count()).select_from(model)
        for col, val in where.items():
            stmt = stmt.where(getattr(model, col) == val)
        return int(db.scalar(stmt) or 0)

    subject = subjects["1002"]
    statement = BankStatement(book_id=book.id, account_subject_id=subject.id,
                              account_subject_code=subject.code, filename="对账单.xlsx",
                              file_path="/tmp/x.xlsx", period_start=date(2026, 1, 1),
                              period_end=date(2026, 1, 31), row_count=1)
    db.add(statement)
    db.flush()
    row = BankStatementRow(statement_id=statement.id, book_id=book.id, seq=1,
                           tx_date=date(2026, 1, 5), direction="IN", amount=Decimal("100"),
                           balance=Decimal("100"))
    db.add(row)
    db.flush()
    db.add(BankStatementRowSubject(row_id=row.id, subject_id=subject.id,
                                    amount=Decimal("100")))
    db.add(BankStatementRule(book_id=book.id, match_field="SUMMARY",
                             keyword="测试供应商", subject_id=subject.id))
    db.commit()

    r = client.put(f"/api/books/{book.id}", json={"name": "删除"}, headers=auth)
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] is True

    assert _count(BankStatement, book_id=book.id) == 0
    assert _count(BankStatementRow, book_id=book.id) == 0
    assert _count(BankStatementRowSubject) == 0
    assert _count(BankStatementRule, book_id=book.id) == 0


# ===================================================================== F17（连库 · 本阶段未执行）


def test_F17_发票规则引用着科目时不能覆盖导入(client, auth, db, book, subjects):
    """F17：发票/资金线配置对科目的引用也要算进「挡路」。

    以前 ``can_overwrite`` 只数凭证与分录，不数 ``invoice_config`` /
    ``invoice_rule`` / ``bank_statement*`` 对 ``subject.id`` 的 RESTRICT ——
    预览说「可以导入」，真正执行时撞 23503，全局处理器回一句
    「引用了不存在的关联数据」，既不点名是哪张表，用户也查不出原因。
    """
    db.add(InvoiceRule(book_id=book.id, match_type="SELLER", invoice_type="BOTH",
                       keyword="测试供应商", subject_id=subjects["1002"].id))
    db.commit()

    body = _xlsx([
        ["类型", "级次", "科目编码", "科目名称", "余额方向"],
        ["资产", 1, "1001", "现金", "借"],
    ])
    upload = {"file": ("会计科目.xlsx", body,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}

    preview = client.post(f"/api/books/{book.id}/subjects/import/preview",
                          files=upload, headers=auth)
    assert preview.status_code == 200, preview.text
    assert preview.json()["current"]["can_overwrite"] is False, \
        "发票科目规则引用着这些科目，却说可以覆盖导入"
    assert "发票" in preview.json()["blocked_reason"], preview.json()["blocked_reason"]

    upload = {"file": ("会计科目.xlsx", body,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}
    committed = client.post(f"/api/books/{book.id}/subjects/import",
                             files=upload, headers=auth)
    assert committed.status_code == 409, committed.text
    assert "发票" in committed.json()["detail"], committed.text


# ===================================================================== F18（连库 · 本阶段未执行）


def test_F18_非末级科目一律拒绝写期初(client, auth, db, book, periods, subjects):
    """F18：写入口不许给非末级科目写期初快照（**金额是不是 0 都要拒**）。

    以前只在「金额非 0 且非末级」时报错 —— 金额为 0 的非末级科目照写一条
    快照，破坏引擎侧「period_opening 只对末级科目写」的不变量。
    """
    parent = subjects["1101"]
    assert parent.is_leaf is False, "前置不成立：1101 不是非末级科目"

    r = client.post(f"/api/books/{book.id}/periods?year=2026", headers=auth,
                    json=[{"subject_id": parent.id, "amount": "0"}])
    assert r.status_code == 400, r.text
    assert "不是明细科目" in r.json()["detail"], r.text

    assert db.scalar(select(PeriodOpening).where(
        PeriodOpening.book_id == book.id, PeriodOpening.subject_id == parent.id)) is None


def test_F18_父级自身的零快照不再把期初压成零(db, book, periods, subjects):
    """F18 的另一半：引擎要分清「自身快照是 0」与「没有自身快照」。

    父级身上留了一条 0 快照时，它下面的明细仍各有余额；拿 0 当基准会把
    父级期初上卷成 0，而明细合计是真实金额 —— 上下级对不上，
    试算平衡却仍然过（它是按末级金额算的）。
    """
    db.add(PeriodOpening(book_id=book.id, period_id=periods[1].id,
                         subject_id=subjects["1101"].id, amount=Decimal("0")))
    db.add(PeriodOpening(book_id=book.id, period_id=periods[1].id,
                         subject_id=subjects["110101"].id, amount=Decimal("700")))
    db.add(PeriodOpening(book_id=book.id, period_id=periods[1].id,
                         subject_id=subjects["110102"].id, amount=Decimal("300")))
    db.commit()

    from app.ledger.engine import LedgerEngine

    eng = LedgerEngine.for_ledger(db, book.id)
    assert eng.opening(subjects["1101"].id, periods[1].ord) == Decimal("1000"), \
        "父级身上的零快照把它的期初压成了 0"


# ===================================================================== F67（连库 · 本阶段未执行）


def test_F67_接口层拒绝带空白的科目编码(client, auth, db, book, subjects):
    """F67：接口层按同一份口径归一/拒绝。

    「1001 」与「1001」在库里能并存，是这条缺陷的全部来源 ——
    凭证导入按 strip 后的编码建索引，两行塌成一个键。
    """
    r = client.post(f"/api/books/{book.id}/subjects",
                    json={"code": "9999 ", "name": "备用科目（带尾随空格）",
                          "category": "ASSET", "direction": "DEBIT"},
                    headers=auth)
    assert r.status_code == 201, r.text
    assert r.json()["code"] == "9999", r.text

    r = client.post(f"/api/books/{book.id}/subjects",
                    json={"code": "99 99", "name": "内部带空白",
                          "category": "ASSET", "direction": "DEBIT"},
                    headers=auth)
    assert r.status_code == 400, r.text
    assert "空白" in r.json()["detail"], r.text


# ===================================================================== F50（连库 · 本阶段未执行）


def test_F50_删除账套的审计快照记着是哪条路径(client, auth, db, book):
    """F50：审计要能分清「改名成删除」与「收回最后一份授权」两条路径。

    界面上不提示这条机制（产品决定，机制不外露），所以**管理员文档**
    （ARCHITECTURE.md §11.7.13）与审计就是仅有的两处落点。
    """
    from app.models import AuditLog

    r = client.put(f"/api/books/{book.id}", json={"name": "删除"}, headers=auth)
    assert r.status_code == 200, r.text

    row = db.scalar(select(AuditLog).where(
        AuditLog.action == "DELETE_BOOK").order_by(AuditLog.id.desc()))
    assert row is not None, "删账套没有留审计"
    assert row.before.get("trigger") == "RENAME_TO_DELETION", row.before


# ===================================================================== F77（连库 · 本阶段未执行）


def test_F77_确认必须绑定新名字(db, book, periods, subjects, admin_user, make_voucher):
    """F77：确认键是 **(编码, 新名字)**，不是只有编码。

    只比编码时，同一编码在两次点击之间被再改成第三个名字，旧确认照样有效 ——
    钱会搬到用户没看过的科目上，而借贷仍然平、系统自检不报错。

    协议：每个元素是 ``"<code>\\t<new_name>"``。
    """
    from app.accounting.years import copy_chart

    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("5001", 1000, "存钱")], posted=True)
    _close_year(db, book, periods, admin_user)
    copy_chart(db, book.id, 2026, 2027)
    s27 = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == 2027, Subject.code == "1002"))
    s27.name = "其他货币资金"
    db.commit()

    # 只带编码（旧协议）→ 不放行
    with pytest.raises(SubjectChangeConfirmRequired):
        year_end_carry(db, book, admin_user, 2026, 2027,
                       confirmed_subject_codes=["1002"])

    # 名字对不上 → 不放行
    with pytest.raises(SubjectChangeConfirmRequired):
        year_end_carry(db, book, admin_user, 2026, 2027,
                       confirmed_subject_codes=["1002\t银行存款"])

    # 编码 + 名字都对 → 放行
    r = year_end_carry(db, book, admin_user, 2026, 2027,
                        confirmed_subject_codes=["1002\t其他货币资金"])
    assert r["new_year"] == 2027


def test_F77_改了第三个名字之后旧确认失效(db, book, periods, subjects, admin_user,
                                         make_voucher):
    """F77 的核心：同一编码被再改一次名，**上一次**的确认就作废了。"""
    from app.accounting.years import copy_chart

    make_voucher("2026-03-10", dr=[("1002", 1000, "存钱")],
                 cr=[("5001", 1000, "存钱")], posted=True)
    _close_year(db, book, periods, admin_user)
    copy_chart(db, book.id, 2026, 2027)
    s27 = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == 2027, Subject.code == "1002"))
    s27.name = "其他货币资金"
    db.commit()

    # 用户看过的是「其他货币资金」这个版本
    ack = ["1002\t其他货币资金"]

    # 另一个标签页里又改成了第三个名字
    s27.name = "货币资金"
    db.commit()

    with pytest.raises(SubjectChangeConfirmRequired):
        year_end_carry(db, book, admin_user, 2026, 2027, confirmed_subject_codes=ack)
