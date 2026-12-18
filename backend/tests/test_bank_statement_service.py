"""流水对账的服务层：对账单台账、流水行、规则、画像、去重与制证。

这些用例跑的是真的脱敏样例（``tests/fixtures/statements/``）+ 真的账套，
不是打桩后的假绿 —— 流水制证这一段最容易出错的地方是**借贷方向**与
**重复入账**，而这两件事只有对着真的凭证表才验得出来。
"""
from __future__ import annotations

import pathlib
import threading
from decimal import Decimal

import pytest
from sqlalchemy import event, select

from app.bankstatement import service
from app.core.config import settings
from app.core.db import SessionLocal
from app.models import (BankStatement, BankStatementRow, BankStatementRule,
                         BankStatementSource, InvoiceBatch,
                         InvoiceRecord, Subject, SysUser, Voucher)
from app.models.bankstatement import (
    DIRECTION_IN,
    DIRECTION_OUT,
    PLAN_MANUAL,
    PLAN_PENDING,
    PLAN_RULE,
    STATUS_IGNORED,
    STATUS_OPEN,
    STATUS_POSTED,
)
from app.models.bankstatement import BankStatementRowSubject

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "statements"


def plan_subject_ids(row) -> list[int]:
    """这一行的对方科目 id 列表（可能不止一个）。

    **对方科目是子表了**（一行流水可以拆到好几个科目上），所以断言不再看
    单个 id，而是看这个列表。
    """
    return [item["subject_id"] for item in row["plan_subjects"]]


@pytest.fixture
def store(tmp_path, monkeypatch):
    """对账单原件落到临时目录 —— 绝不写进仓库的 data/statements。"""
    monkeypatch.setattr(settings, "statement_storage_dir", str(tmp_path / "statements"))
    return tmp_path / "statements"


def add_sub_subject(db, book, parent_code: str, code: str, name: str,
                    sort_no: int = 1):
    """在某个科目下挂一个明细科目。

    **必须先把父科目的 ``is_leaf`` 改成 False**：库层有
    ``fn_subject_leaf_parent_guard``，父科目还是末级时挂下级会被拒
    （``is_leaf`` 由服务端按子级关系维护，见 db_init.sql §5b）。
    """
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == parent_code))
    assert parent is not None, f"账套里没有 {parent_code} 科目"
    parent.is_leaf = False
    db.flush()
    sub = Subject(
        book_id=book.id, year=book.start_year, code=code, name=name,
        parent_id=parent.id, level=parent.level + 1, category="ASSET",
        direction="DEBIT", is_leaf=True, carry_forward=False, sort_no=sort_no,
        active=True,
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    return sub


@pytest.fixture
def cash(db, book):
    """一个 1002 的**明细**科目（真实用户就是这么用的：1002 下面挂好几个
    子科目，一账户一份对账单）。"""
    return add_sub_subject(db, book, "1002", "100201", "基本户", 1)


@pytest.fixture
def uploaded(db, book, admin_user, cash, store):
    """上传一份招商 CSV（5 行）后的对账单。"""
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    return service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                    data, cash.id)


# ----------------------------------------------------------------------
# 上传与台账
# ----------------------------------------------------------------------

def test_上传后对账单与流水行都落库(uploaded, db):
    assert uploaded["row_count"] == 5
    assert uploaded["container_format"] == "CSV", (
        "扩展名是 .xlsx 但内容是 CSV —— 必须按文件头认容器")
    statement = db.get(BankStatement, uploaded["id"])
    assert statement is not None
    rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == statement.id)).all()
    assert len(rows) == 5


def test_原件留存在磁盘上(uploaded, store):
    assert (store / str(uploaded["id"])).exists() or list(store.rglob("*.csv")), (
        "原件没落盘 —— 解析器改了之后就没有重来的余地了")


def test_同一账户同一期间重复上传只忽略重复流水(db, book, admin_user, cash, store, uploaded):
    """同一份流水传两遍会生成两遍凭证 —— 所以第二遍**不报错，只收新的**。"""
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    again = service.upload_statement(db, book.id, admin_user, "招商9月(2).xlsx",
                                     data, cash.id)
    assert again["id"] == uploaded["id"], "第二次上传不该建第二份对账单"
    assert again["duplicates_ignored"] == 5
    assert again["rows_received"] == 5
    assert again["row_count"] == 5, "重复的行没有再入库"
    assert db.scalars(select(BankStatement)).all() == [db.get(
        BankStatement, uploaded["id"])]


def test_重复上传只查询身份键候选列(db, book, admin_user, cash, store, uploaded):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    statements: list[str] = []
    bind = db.get_bind()

    def capture(_conn, _cursor, statement, _params, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT") \
                and "FROM bank_statement_row" in statement:
            statements.append(statement)

    event.listen(bind, "before_cursor_execute", capture)
    try:
        again = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                         data, cash.id)
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    assert again["duplicates_ignored"] == 5
    identity_queries = [
        sql for sql in statements
        if "bank_statement_row.tx_date IN" in sql
        and "bank_statement_row.amount IN" in sql
    ]
    assert identity_queries, statements
    sql = identity_queries[0]
    assert "bank_statement_row.extra ->>" in sql
    assert "bank_statement_row.extra," not in sql
    assert "bank_statement_row.rejected_voucher_ids" not in sql
    assert "bank_statement_row.problems" not in sql


def test_同一期补传只接进库里没有的新行(db, book, admin_user, cash, store, uploaded):
    """同一份对账单多了一行再传：重复的忽略，新的接在后面。"""
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    marker = "交易日期,交易时间,收入,支出,余额,交易类型,交易备注".encode()
    data = data.replace(
        marker,
        marker + "\r\n20260920,09:00:00,500.00,,37000000.00,汇入汇款,新增一笔".encode())

    again = service.upload_statement(db, book.id, admin_user, "招商9月-补.xlsx",
                                     data, cash.id)

    assert again["id"] == uploaded["id"]
    assert again["duplicates_ignored"] == 5
    assert again["rows_received"] == 6
    assert again["row_count"] == 6
    rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == uploaded["id"])).all()
    assert len(rows) == 6


def test_补传后保留全部原件且重解析不丢先前流水(
        db, book, admin_user, cash, store, uploaded):
    """同一份对账单收过多份文件时，重解析必须按上传顺序重演全部原件。"""
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    marker = "交易日期,交易时间,收入,支出,余额,交易类型,交易备注".encode()
    data = data.replace(
        marker,
        marker + "\r\n20260920,09:00:00,500.00,,37000000.00,汇入汇款,新增一笔".encode())
    service.upload_statement(db, book.id, admin_user, "招商9月-补.xlsx",
                             data, cash.id)

    sources = db.scalars(select(BankStatementSource).where(
        BankStatementSource.statement_id == uploaded["id"]
    ).order_by(BankStatementSource.id)).all()
    assert len(sources) == 2
    assert {source.filename for source in sources} == {"招商9月.xlsx", "招商9月-补.xlsx"}
    assert all((store / source.file_path).exists() for source in sources)

    again = service.reparse_statement(db, book.id, uploaded["id"])
    assert again["row_count"] == 6


def _backdate_statement(db, statement_id):
    """模拟迁移 0088 之前建的对账单：补登的来源晚于对账单本身。"""
    from datetime import timedelta
    statement = db.get(BankStatement, statement_id)
    statement.created_at = statement.created_at - timedelta(days=30)
    db.flush()


def test_历史对账单原件清单不全时重解析拒绝丢行(
        db, book, admin_user, cash, store, uploaded):
    """迁移前合并过的对账单只补登了一份原件；重解析找不到的流水不能悄悄消失。"""
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    marker = "交易日期,交易时间,收入,支出,余额,交易类型,交易备注".encode()
    data = data.replace(
        marker,
        marker + "\r\n20260920,09:00:00,500.00,,37000000.00,汇入汇款,新增一笔".encode())
    service.upload_statement(db, book.id, admin_user, "招商9月-补.xlsx",
                             data, cash.id)
    # 迁移只登记了一份原件（这里留下不含补传那一行的那份）。
    sources = db.scalars(select(BankStatementSource).where(
        BankStatementSource.statement_id == uploaded["id"]
    ).order_by(BankStatementSource.id)).all()
    db.delete(sources[1])
    _backdate_statement(db, uploaded["id"])
    db.commit()

    with pytest.raises(ValueError, match="1 行"):
        service.reparse_statement(db, book.id, uploaded["id"])
    db.rollback()
    rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == uploaded["id"])).all()
    assert len(rows) == 6


def test_历史对账单原件齐全时照常重解析(db, book, uploaded):
    _backdate_statement(db, uploaded["id"])
    db.commit()
    again = service.reparse_statement(db, book.id, uploaded["id"])
    assert again["row_count"] == 5


def test_删除对账单会清理它收过的全部原件(
        db, book, admin_user, cash, store, uploaded):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    marker = "交易日期,交易时间,收入,支出,余额,交易类型,交易备注".encode()
    data = data.replace(
        marker,
        marker + "\r\n20260920,09:00:00,500.00,,37000000.00,汇入汇款,新增一笔".encode())
    service.upload_statement(db, book.id, admin_user, "招商9月-补.xlsx",
                             data, cash.id)
    paths = [source.file_path for source in db.scalars(select(BankStatementSource).where(
        BankStatementSource.statement_id == uploaded["id"]))]
    assert len(paths) == 2

    service.delete_statement(db, book.id, uploaded["id"])
    db.commit()
    assert all(not (store / path).exists() for path in paths)


def test_流水行加锁只取主键并按固定顺序(db, uploaded):
    statements: list[str] = []
    bind = db.get_bind()

    def capture(_conn, _cursor, sql, _params, _context, _executemany):
        if sql.lstrip().upper().startswith("SELECT") \
                and "FROM bank_statement_row" in sql:
            statements.append(" ".join(sql.split()))

    event.listen(bind, "before_cursor_execute", capture)
    try:
        service._lock_statement_rows(db, uploaded["id"])
    finally:
        event.remove(bind, "before_cursor_execute", capture)
        db.rollback()

    lock_queries = [sql for sql in statements if "FOR UPDATE" in sql]
    assert len(lock_queries) == 1, lock_queries
    sql = lock_queries[0]
    assert sql.startswith("SELECT bank_statement_row.id FROM bank_statement_row")
    assert "ORDER BY bank_statement_row.id" in sql
    assert "bank_statement_row.extra" not in sql
    assert "bank_statement_row.problems" not in sql


def test_期间不同但流水全都重复时不建第二份(db, book, admin_user, cash, store, uploaded):
    """期间对不上、但每一笔都在账上了 —— 不再建一张空台账。"""
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes().replace(
        b"20260901]", b"20260801]")

    again = service.upload_statement(db, book.id, admin_user, "招商8-9月.xlsx",
                                     data, cash.id)

    assert again["id"] == uploaded["id"]
    assert again["duplicates_ignored"] == 5
    assert len(db.scalars(select(BankStatement)).all()) == 1


def test_不同账户同一期间可以各传一份(db, book, admin_user, cash, store):
    """守卫是「同账户 + 同期间」，不是「同期间」。"""
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    service.upload_statement(db, book.id, admin_user, "招商9月.xlsx", data, cash.id)

    other = add_sub_subject(db, book, "1002", "100202", "一般户", 2)
    service.upload_statement(db, book.id, admin_user, "招商9月-一般户.xlsx",
                             data, other.id)


def test_改了科目编码后台账显示新码(db, book, admin_user, uploaded):
    """**科目编码是可以改的**（``SubjectEditIn.code``）—— 改完台账不能还摆着旧码。

    快照列（``account_subject_code``）是上传那一刻的副本，用户改码它不会跟着变。
    直接拿快照显示的话，台账上就是「旧码 + 新名」：1001 库存现金 与
    100201 银行存款只差一位，肉眼扫过去根本看不出哪里不对
    （实测：dev 库里一份绑在 100201 上的对账单，界面上摆的是「1001」）。

    **名称一直取活科目，码也该从同一个地方来** —— 两边不一致比哪边旧更糟。
    """
    subject = db.get(Subject, uploaded["account_subject_id"])
    statement = db.get(BankStatement, uploaded["id"])
    assert subject.code == "100201"
    subject.code = "100203"
    db.commit()

    data = service.serialize_statement(db, statement)
    assert data["account_subject_code"] == "100203"
    assert data["account_subject_name"] == subject.name
    # 快照**不动**（它是「当年绑的是哪个账户」的记录），但显示时不用它。
    assert statement.account_subject_code == "100201"


def test_科目行不在了才回落快照里的码(uploaded):
    """科目行真的没了（老数据、或绕过了外键的手工操作），
    快照是「这份对账单当年绑的是哪个账户」的唯一线索，不能丢。"""
    from app.bankstatement.caliber import account_subject_code

    class _NoSubject:
        code = "不该被用到"

    class _Gone:
        account_subject_code = "100201"

    assert account_subject_code(_NoSubject(), _Gone()) == "不该被用到"
    assert account_subject_code(None, _Gone()) == "100201"


def test_非末级科目不能绑(db, book, admin_user, store):
    """「1002 银行存款」下面挂了几个明细科目，它自己不是末级。

    绑到它上面的话，凭证会被库层守卫拦下（分录只能挂末级科目）。

    **用的必须是银行账户**（2026-10-28 口径变了：这一条线只认 1002）——
    拿 1101 短期投资来测，会先撞上「不是银行账户」那道闸，压根走不到
    「末级科目」这一关，验的就不是想验的东西了。

    「非末级」这个状态得自己造：科目表补齐之后，1002 下面没有明细时它
    自己就是末级（真实用户则是挂了几个子账户）。
    """
    parent = db.scalar(select(Subject).where(
        Subject.book_id == book.id, Subject.year == book.start_year,
        Subject.code == "1002"))
    assert parent is not None
    parent.is_leaf = False
    db.flush()
    db.add(Subject(
        book_id=book.id, year=book.start_year, code="100201", name="基本户",
        parent_id=parent.id, level=parent.level + 1, category="ASSET",
        direction="DEBIT", is_leaf=True, carry_forward=False, sort_no=1,
        active=True,
    ))
    db.commit()
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    with pytest.raises(ValueError) as excinfo:
        service.upload_statement(db, book.id, admin_user, "招商9月.xlsx", data, parent.id)
    assert "末级科目" in str(excinfo.value)


def test_不是银行账户的科目不能绑(db, book, admin_user, store):
    """1001 库存现金、1012 第三方支付备付金、1101 短期投资 —— 都不是银行账户。

    **网银导出的对账单对不上它们**（2026-10-28 用户定的口径：这一条线只认
    1002 银行存款）。前端的下拉也不给选，这里是**同一道闸** —— 两边各判
    一次的话，迟早出现「界面选不了、接口却收下」。
    """
    for code in ("1001", "1012", "1101"):
        subject = db.scalar(select(Subject).where(
            Subject.book_id == book.id, Subject.year == book.start_year,
            Subject.code == code))
        if subject is None:
            continue
        data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
        with pytest.raises(ValueError) as excinfo:
            service.upload_statement(
                db, book.id, admin_user, "招商9月.xlsx", data, subject.id)
        assert "不是银行账户" in str(excinfo.value), (
            f"{code} 应该被「不是银行账户」挡下，实际：{excinfo.value}")


def test_跨账套看不到别人的对账单(db, book, uploaded, admin_user):
    """另一个账套查这份对账单 —— 404，不是「查不到就当没有」。"""
    from app.models import Book, UserBook

    other = Book(company_name="别家", name="别家账套", start_year=2026,
                 start_month=1, subject_code_rule="4-2-2-2", status="ACTIVE")
    db.add(other)
    db.commit()
    db.refresh(other)
    db.add(UserBook(user_id=admin_user.id, book_id=other.id, role="OWNER"))
    db.commit()
    with pytest.raises(ValueError):
        service._statement(db, other.id, uploaded["id"])
    assert service.list_statements(db, other.id) == []


# ----------------------------------------------------------------------
# 逐行操作
# ----------------------------------------------------------------------

def test_人工指定方向(uploaded, db, book):
    rows = service.list_rows(db, book.id, uploaded["id"])
    target = rows[0]
    result = service.set_row_direction(db, book.id, target["id"], DIRECTION_IN)
    assert result["direction"] == DIRECTION_IN
    assert "方向未知" not in " ".join(result["problems"])


def test_方向只能是收或付(uploaded, db, book):
    rows = service.list_rows(db, book.id, uploaded["id"])
    with pytest.raises(ValueError):
        service.set_row_direction(db, book.id, rows[0]["id"], "MAYBE")


def test_人工指定对方科目后状态变成MANUAL(uploaded, db, book, subjects):
    rows = service.list_rows(db, book.id, uploaded["id"])
    target = rows[0]
    result = service.update_row(db, book.id, target["id"], {
        "plan_subject_id": subjects["560202"].id})
    assert result["plan_status"] == PLAN_MANUAL
    assert plan_subject_ids(result) == [subjects["560202"].id]


def test_忽略一行(uploaded, db, book):
    rows = service.list_rows(db, book.id, uploaded["id"])
    result = service.update_row(db, book.id, rows[0]["id"], {"status": STATUS_IGNORED})
    assert result["status"] == STATUS_IGNORED
    assert result["voucher_state"] == "IGNORED"


# ----------------------------------------------------------------------
# 流水科目规则
# ----------------------------------------------------------------------

def test_规则命中则填对方科目_没命中标待确认(db, book, admin_user, cash, store, subjects):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    statement = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                         data, cash.id)
    rows = service.list_rows(db, book.id, statement["id"])
    # 拿第一行的摘要配一条规则
    keyword = rows[0]["summary"][:4]
    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY", "keyword": keyword,
        "subject_id": subjects["560202"].id, "priority": 0, "active": True})
    rows = service.list_rows(db, book.id, statement["id"])
    hit = [r for r in rows if r["summary"].startswith(keyword)]
    assert hit, "找不到摘要以关键词开头的行"
    assert hit[0]["plan_status"] == PLAN_RULE
    assert plan_subject_ids(hit[0]) == [subjects["560202"].id]
    others = [r for r in rows if not r["summary"].startswith(keyword)]
    assert all(r["plan_status"] == PLAN_PENDING for r in others)


def test_同级规则取更长关键词(db, book, admin_user, cash, store, subjects):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    statement = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                         data, cash.id)
    rows = service.list_rows(db, book.id, statement["id"])
    summary = rows[0]["summary"]
    if len(summary) < 6:
        pytest.skip("这份样例的摘要太短，凑不出长短两个关键词")
    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY", "keyword": summary[:3],
        "subject_id": subjects["560202"].id, "priority": 0, "active": True})
    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY", "keyword": summary[:6],
        "subject_id": subjects["560301"].id, "priority": 0, "active": True})
    rows = service.list_rows(db, book.id, statement["id"])
    target = [r for r in rows if r["summary"].startswith(summary[:6])]
    assert target and plan_subject_ids(target[0]) == [subjects["560301"].id], (
        "同优先级时该取更长的那个关键词")


def test_优先级大的赢(db, book, admin_user, cash, store, subjects):
    """两条规则都命中时，**优先级**说了算 —— 哪怕它的关键词更短。

    「同优先级取更长关键词」只是同优先级时的兜底；优先级是用户
    明确表达过的意图，它更大。
    """
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    statement = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                         data, cash.id)
    rows = service.list_rows(db, book.id, statement["id"])
    summary = rows[0]["summary"]
    if len(summary) < 4:
        pytest.skip("这份样例的摘要太短，凑不出长短两个关键词")
    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY", "keyword": summary[:4],
        "subject_id": subjects["560202"].id, "priority": 0, "active": True})
    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY", "keyword": summary[:2],
        "subject_id": subjects["560301"].id, "priority": 10, "active": True})
    rows = service.list_rows(db, book.id, statement["id"])
    target = [r for r in rows if r["summary"].startswith(summary[:4])]
    assert target and plan_subject_ids(target[0]) == [subjects["560301"].id], (
        "优先级高的规则没赢")


def test_删规则之后重回待确认(db, book, admin_user, cash, store, subjects):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    statement = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                         data, cash.id)
    rows = service.list_rows(db, book.id, statement["id"])
    keyword = rows[0]["summary"][:4]
    rule = service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY", "keyword": keyword,
        "subject_id": subjects["560202"].id, "priority": 0, "active": True})
    service.delete_rule(db, book.id, rule["id"])
    rows = service.list_rows(db, book.id, statement["id"])
    hit = [r for r in rows if r["summary"].startswith(keyword)]
    assert hit[0]["plan_status"] == PLAN_PENDING


# ----------------------------------------------------------------------
# 格式画像
# ----------------------------------------------------------------------

def test_记住格式之后同格式再传一次自动套用(db, book, admin_user, cash, store):
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    first = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                     data, cash.id)
    fingerprint = first["diagnosis"]["fingerprint"]
    # 手工指定一份（故意只给一半字段，模拟「自动没认出来」）
    service.save_profile(db, book.id, {
        "fingerprint": fingerprint,
        "column_mapping": {"DATE": 0, "TIME": 1, "IN": 2, "OUT": 3, "BALANCE": 4},
    })
    # 换个账户再传一次（守卫拦的是同账户同期间）
    other = add_sub_subject(db, book, "1002", "100203", "第三户", 3)
    second = service.upload_statement(db, book.id, admin_user, "招商9月-2.xlsx",
                                      data, other.id)
    assert second["diagnosis"]["column_mapping"]["DATE"] == 0
    assert second["row_count"] == first["row_count"]
    profiles = service.list_profiles(db, book.id)
    assert profiles and profiles[0]["hit_count"] >= 1


def test_画像按账套隔离(db, book, admin_user, cash, store):
    from app.models import Book, UserBook

    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    first = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                     data, cash.id)
    fingerprint = first["diagnosis"]["fingerprint"]
    service.save_profile(db, book.id, {"fingerprint": fingerprint,
                                        "column_mapping": {"DATE": 0}})
    other = Book(company_name="别家", name="别家账套", start_year=2026,
                 start_month=1, subject_code_rule="4-2-2-2", status="ACTIVE")
    db.add(other)
    db.commit()
    db.refresh(other)
    db.add(UserBook(user_id=admin_user.id, book_id=other.id, role="OWNER"))
    db.commit()
    assert service.list_profiles(db, other.id) == []


def test_格式画像拒绝负列号(db, book):
    with pytest.raises(ValueError, match="非负"):
        service.save_profile(db, book.id, {
            "fingerprint": "bad-mapping",
            "column_mapping": {"DATE": -1},
        })
    assert service.list_profiles(db, book.id) == []


# ----------------------------------------------------------------------
# 去重与制证
# ----------------------------------------------------------------------

def _prepare_row(db, book, statement, subjects, *, direction=DIRECTION_IN):
    """把一行弄成「可以制证」的状态：定方向 + 定对方科目。"""
    rows = service.list_rows(db, book.id, statement["id"])
    target = rows[0]
    service.set_row_direction(db, book.id, target["id"], direction)
    service.update_row(db, book.id, target["id"], {
        "plan_subject_id": subjects["560202"].id})
    return service.list_rows(db, book.id, statement["id"])[0]


def test_制证_一张流水一张凭证_借贷方向正确(db, book, admin_user, uploaded, subjects):
    row = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_IN)
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert result["created_count"] == 1, result
    voucher = db.get(Voucher, result["created"][0]["voucher_id"])
    assert voucher is not None
    entries = voucher.entries
    assert len(entries) == 2
    debit = next(e for e in entries if e.direction == "DEBIT")
    credit = next(e for e in entries if e.direction == "CREDIT")
    # **收钱：借 现金科目 / 贷 对方科目**
    assert debit.subject_id == uploaded["account_subject_id"]
    assert credit.subject_id == subjects["560202"].id
    assert debit.amount == credit.amount == Decimal(row["amount"])


def test_批量制证共享已锁期间与科目映射缓存(
        db, book, admin_user, uploaded, subjects):
    for row in service.list_rows(db, book.id, uploaded["id"]):
        service.set_row_direction(
            db, book.id, row["id"], DIRECTION_IN)
        service.update_row(db, book.id, row["id"], {
            "plan_subject_id": subjects["560202"].id})
    subjects_seen: list[str] = []
    periods_seen: list[str] = []
    number_scans: list[str] = []
    row_reads: list[str] = []

    def _watch(conn, cursor, statement, parameters, context, executemany):
        if "FROM subject" in statement:
            subjects_seen.append(statement)
        if "FROM period" in statement:
            periods_seen.append(statement)
        if "substring" in statement:
            number_scans.append(statement)
        if "FROM bank_statement_row" in statement:
            row_reads.append(" ".join(statement.split()))

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", _watch)
    try:
        result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    finally:
        event.remove(engine, "before_cursor_execute", _watch)

    assert result["created_count"] == 5
    # 一次是计划接口批量取展示科目，一次是制证前批量取待映射科目；都固定
    # 与流水行数无关，逐行映射和逐张校验不再各自发查询。
    assert len(subjects_seen) == 2, subjects_seen
    assert len(periods_seen) == 1, periods_seen
    assert len(number_scans) == 2, number_scans
    assert not [
        sql for sql in row_reads if "bank_statement_row.id =" in sql
    ], row_reads
    assert len([
        sql for sql in row_reads if "bank_statement_row.id IN" in sql
    ]) == 1, row_reads


def test_流水单行回滚后发号器不留下空号(
        db, book, admin_user, uploaded, subjects, monkeypatch):
    from app.accounting import vouchers as voucher_service

    for row in service.list_rows(db, book.id, uploaded["id"])[:3]:
        service.set_row_direction(db, book.id, row["id"], DIRECTION_IN)
        service.update_row(db, book.id, row["id"], {
            "plan_subject_id": subjects["560202"].id})
    original_log = voucher_service.log
    created_calls = 0

    def _fail_second(db_session, **kwargs):
        nonlocal created_calls
        if kwargs.get("action") == "CREATE":
            created_calls += 1
            if created_calls == 2:
                raise RuntimeError("模拟第二张凭证写入失败")
        return original_log(db_session, **kwargs)

    monkeypatch.setattr(voucher_service, "log", _fail_second)
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)

    assert result["created_count"] == 2
    assert len(result["failures"]) == 1
    numbers = db.scalars(
        select(Voucher.voucher_no)
        .where(Voucher.book_id == book.id)
        .order_by(Voucher.id)
    ).all()
    assert numbers == ["记0001", "记0002"]


def test_制证_支出方向反过来(db, book, admin_user, uploaded, subjects):
    row = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_OUT)
    service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    voucher = db.scalars(select(Voucher).order_by(Voucher.id.desc())).first()
    entries = voucher.entries
    debit = next(e for e in entries if e.direction == "DEBIT")
    credit = next(e for e in entries if e.direction == "CREDIT")
    # **付钱：借 对方科目 / 贷 现金科目**
    assert credit.subject_id == uploaded["account_subject_id"]
    assert debit.subject_id == subjects["560202"].id


def test_删除流水生成的凭证会把流水放回待制证(
        db, book, admin_user, uploaded, subjects):
    from app.accounting.vouchers import delete_voucher

    design = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_IN)
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    voucher = db.get(Voucher, result["created"][0]["voucher_id"])
    assert db.get(BankStatementRow, design["id"]).status == STATUS_POSTED

    delete_voucher(db, voucher, admin_user)
    db.expire_all()
    row = db.get(BankStatementRow, design["id"])
    assert row.status == STATUS_OPEN
    assert row.matched_voucher_id is None


def test_改掉凭证金额后不再覆盖流水会解除已入账关联(
        db, book, admin_user, uploaded, subjects):
    from app.accounting.vouchers import update_voucher

    design = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_IN)
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    voucher = db.get(Voucher, result["created"][0]["voucher_id"])
    entries = [
        {"subject_id": entry.subject_id, "direction": entry.direction,
         "amount": "999.00", "summary": entry.summary}
        for entry in voucher.entries
    ]

    update_voucher(db, voucher, admin_user, {"entries": entries})
    db.expire_all()
    row = db.get(BankStatementRow, design["id"])
    assert row.status == STATUS_OPEN
    assert row.matched_voucher_id is None


def test_解除复核候选不会把另一张凭证已入账的流水打回待处理(
        db, book, admin_user, uploaded, subjects):
    from datetime import date as _date

    from app.accounting.vouchers import create_voucher, update_voucher

    design = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_IN)
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    posted_id = result["created"][0]["voucher_id"]
    other_id = subjects["560202"].id
    candidate = create_voucher(
        db, book_id=book.id, user=admin_user,
        voucher_date=_date(2026, 9, 15),
        entries=[
            {"subject_id": other_id, "direction": "DEBIT",
             "amount": "10.00", "summary": "候选"},
            {"subject_id": other_id, "direction": "CREDIT",
             "amount": "10.00", "summary": "候选"},
        ],
    )
    row = db.get(BankStatementRow, design["id"])
    row.review_voucher_id = candidate.id
    db.commit()

    entries = [
        {"subject_id": entry.subject_id, "direction": entry.direction,
         "amount": "20.00", "summary": entry.summary}
        for entry in candidate.entries
    ]
    update_voucher(db, candidate, admin_user, {"entries": entries})
    db.expire_all()
    row = db.get(BankStatementRow, design["id"])
    assert row.review_voucher_id is None
    assert row.matched_voucher_id == posted_id
    assert row.status == STATUS_POSTED


def test_拆分凭证后流水改挂到实际覆盖它的新凭证(
        db, book, admin_user, uploaded, subjects):
    from datetime import date as _date

    from app.accounting.vouchers import create_voucher, split_voucher

    row = service.list_rows(db, book.id, uploaded["id"])[0]
    service.set_row_direction(db, book.id, row["id"], DIRECTION_IN)
    amount = row["amount"]
    other_id = subjects["560202"].id
    voucher = create_voucher(
        db, book_id=book.id, user=admin_user,
        voucher_date=_date(2026, 9, 15),
        entries=[
            {"subject_id": other_id, "direction": "DEBIT",
             "amount": amount, "summary": "配对一"},
            {"subject_id": other_id, "direction": "CREDIT",
             "amount": amount, "summary": "配对一"},
            {"subject_id": uploaded["account_subject_id"],
             "direction": "DEBIT", "amount": amount, "summary": "银行"},
            {"subject_id": other_id, "direction": "CREDIT",
             "amount": amount, "summary": "银行"},
        ],
        commit=False,
    )
    db.flush()
    statement_row = db.get(BankStatementRow, row["id"])
    statement_row.status = STATUS_POSTED
    statement_row.matched_voucher_id = voucher.id
    db.commit()

    result = split_voucher(db, voucher, admin_user, at_line=2)
    db.expire_all()
    fresh = db.get(BankStatementRow, row["id"])
    assert fresh.matched_voucher_id == result["created"].id
    assert fresh.status == STATUS_POSTED


def test_凭证联动批量判断覆盖关系不随流水行数逐行查分录(
        db, book, admin_user, uploaded, subjects):
    from datetime import date as _date

    from sqlalchemy import event

    from app.accounting.vouchers import _release_invalid_bank_links, create_voucher

    design = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_IN)
    amount = design["amount"]
    voucher = create_voucher(
        db, book_id=book.id, user=admin_user,
        voucher_date=_date(2026, 9, 15),
        entries=[
            {"subject_id": uploaded["account_subject_id"],
             "direction": "DEBIT",
             "amount": amount, "summary": "覆盖流水"},
            {"subject_id": subjects["560202"].id, "direction": "CREDIT",
             "amount": amount, "summary": "覆盖流水"},
        ],
        commit=False,
    )
    db.flush()
    all_rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == uploaded["id"])).all()
    for item in all_rows:
        item.matched_voucher_id = voucher.id
        item.status = STATUS_POSTED
    db.commit()

    entry_selects: list[str] = []
    engine = db.get_bind()

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if "FROM entry" in statement and statement.lstrip().upper().startswith("SELECT"):
            entry_selects.append(statement)

    try:
        _release_invalid_bank_links(db, voucher)
        db.flush()
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert len(entry_selects) == 1
    fresh = db.get(BankStatementRow, design["id"])
    assert fresh.matched_voucher_id == voucher.id
    assert fresh.status == STATUS_POSTED
    assert all(
        item.matched_voucher_id is None
        for item in all_rows
        if item.id != design["id"]
    )


def test_删除凭证释放流水容错脏拒绝编号(
        db, book, admin_user, uploaded, make_voucher):
    from app.accounting.vouchers import _release_bank_rows

    row = db.scalar(select(BankStatementRow).where(
        BankStatementRow.statement_id == uploaded["id"]).limit(1))
    voucher = make_voucher("2026-09-15",
                           dr=[("560202", "1.00", "占位")],
                           cr=[("1001", "1.00", "占位")])
    row.matched_voucher_id = voucher.id
    row.status = STATUS_POSTED
    row.rejected_voucher_ids = ["坏编号", voucher.id, None]
    db.flush()

    _release_bank_rows(db, [voucher.id])
    db.flush()

    fresh = db.get(BankStatementRow, row.id)
    assert fresh.matched_voucher_id is None
    assert fresh.status == STATUS_OPEN
    assert fresh.rejected_voucher_ids == []


def test_批量解除失效流水关联只查一次并保留仍覆盖的关联(
        db, book, admin_user, uploaded, subjects):
    from sqlalchemy import event

    from app.accounting.vouchers import (release_invalid_bank_links,
                                         update_voucher)

    rows = service.list_rows(db, book.id, uploaded["id"])
    for row in rows[:2]:
        service.set_row_direction(db, book.id, row["id"], DIRECTION_IN)
        service.update_row(db, book.id, row["id"], {
            "plan_subject_id": subjects["560202"].id})
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert result["created_count"] == 2
    first_id, second_id = (
        item["voucher_id"] for item in result["created"][:2])
    first = db.get(Voucher, first_id)
    second = db.get(Voucher, second_id)

    other_id = subjects["560202"].id
    update_voucher(
        db, first, admin_user,
        {"entries": [
            {"subject_id": other_id, "direction": "DEBIT",
             "amount": "999.00", "summary": "不再覆盖"},
            {"subject_id": other_id, "direction": "CREDIT",
             "amount": "999.00", "summary": "不再覆盖"},
        ]},
        commit=False, release_bank_links=False)

    statements: list[str] = []
    engine = db.get_bind()

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    try:
        release_invalid_bank_links(db, [first, second])
        db.flush()
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    bank_queries = [s for s in statements if "FROM bank_statement_row" in s]
    entry_queries = [s for s in statements if "FROM entry" in s]
    assert len(bank_queries) == 1, bank_queries
    assert len(entry_queries) == 1, entry_queries

    db.expire_all()
    fresh_rows = {
        row.id: row for row in db.scalars(
            select(BankStatementRow).where(
                BankStatementRow.statement_id == uploaded["id"])).all()
    }
    assert fresh_rows[rows[0]["id"]].matched_voucher_id is None
    assert fresh_rows[rows[1]["id"]].matched_voucher_id == second.id
    assert fresh_rows[rows[1]["id"]].status == STATUS_POSTED


def test_批量删除凭证只查一次发票和银行流水(
        db, book, admin_user, uploaded, subjects):
    from datetime import date as _date

    from sqlalchemy import event

    from app.accounting.vouchers import create_voucher, delete_vouchers

    rows = db.scalars(select(BankStatementRow).where(
        BankStatementRow.statement_id == uploaded["id"]
    ).order_by(BankStatementRow.seq)).all()
    vouchers = [
        create_voucher(
            db, book_id=book.id, user=admin_user,
            voucher_date=_date(2026, 9, 10 + index),
            entries=[
                {"subject_id": subjects["560202"].id, "direction": "DEBIT",
                 "amount": "10.00", "summary": "待删除"},
                {"subject_id": subjects["1001"].id, "direction": "CREDIT",
                 "amount": "10.00", "summary": "待删除"},
            ],
        )
        for index in range(len(rows))
    ]
    for row, voucher in zip(rows, vouchers):
        row.status = STATUS_POSTED
        row.matched_voucher_id = voucher.id
    db.commit()

    statements: list[str] = []
    engine = db.get_bind()

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    try:
        delete_vouchers(
            db, book.id, [voucher.id for voucher in vouchers], admin_user,
            commit=False)
        db.flush()
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    invoice_queries = [s for s in statements if "FROM invoice_record" in s]
    bank_queries = [s for s in statements if "FROM bank_statement_row" in s]
    # 删除前校验会统一读一次发票引用，释放阶段再读一次；两者都不随凭证张数增长。
    assert len(invoice_queries) <= 2, "\n".join(invoice_queries)
    assert len(bank_queries) == 1, "\n".join(bank_queries)
    assert all(row.matched_voucher_id is None for row in rows)
    assert all(row.status == STATUS_OPEN for row in rows)


def test_制证_source是IMPORT_备注点明来源(db, book, admin_user, uploaded, subjects):
    _prepare_row(db, book, uploaded, subjects)
    service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    voucher = db.scalars(select(Voucher).order_by(Voucher.id.desc())).first()
    assert voucher.source == "IMPORT"
    assert "流水对账" in voucher.remark
    assert voucher.attachments == 1, "对账单凭证要标「有一张附件」（那张对账单）"


def test_制证_凭证摘要用用途_没有用途才用摘要(db, book, admin_user, uploaded, subjects):
    """**用途优先，摘要兜底**（用户定的口径，2026-10-27）。

    对账单上「摘要」与「用途」装的不是一回事：**摘要是「怎么走的」，
    用途是「为什么」**。农商行那份就是「转入 / 办公室租金」——
    凭证摘要是给人看的，「办公室租金」比「转入」有用得多；而「转入」
    这种话在同一个月的几十张凭证里全都一样，翻凭证时认不出是哪笔。
    """
    rows = service.list_rows(db, book.id, uploaded["id"])
    first, second = rows[0], rows[1]
    # 第一行两列都有，第二行只有摘要
    for row, purpose in ((first, "办公室租金"), (second, "")):
        db_row = db.get(BankStatementRow, row["id"])
        db_row.summary = "转入"
        db_row.purpose = purpose
        db.flush()
        service.set_row_direction(db, book.id, row["id"], DIRECTION_IN)
        service.update_row(db, book.id, row["id"], {
            "plan_subject_id": subjects["560202"].id})

    service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    by_remark = {voucher.remark: voucher
                 for voucher in db.scalars(select(Voucher).order_by(Voucher.id)).all()}
    with_purpose = by_remark[f"流水对账 {uploaded['filename']}#{first['seq']}"]
    without_purpose = by_remark[f"流水对账 {uploaded['filename']}#{second['seq']}"]
    assert {entry.summary for entry in with_purpose.entries} == {"办公室租金"}, \
        [entry.summary for entry in with_purpose.entries]
    assert {entry.summary for entry in without_purpose.entries} == {"转入"}, \
        [entry.summary for entry in without_purpose.entries]


def test_制证_重复提交幂等(db, book, admin_user, uploaded, subjects):
    _prepare_row(db, book, uploaded, subjects)
    first = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    second = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert first["created_count"] == 1
    assert second["created_count"] == 0, "第二次又生成了一张凭证 —— 同一笔钱记了两次"


def test_制证_待确认的行不生成(db, book, admin_user, uploaded, subjects):
    """没定对方科目的行**不许**制证。

    它被跳过（而不是失败）—— 「待确认」是用户还没做完的事，
    不是错误。
    """
    rows = service.list_rows(db, book.id, uploaded["id"])
    service.set_row_direction(db, book.id, rows[0]["id"], DIRECTION_IN)
    plan = service.plan_vouchers(db, book.id, uploaded["id"])
    assert any(s["reason"] == "对方科目待确认" for s in plan["skipped"]), plan
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert result["created_count"] == 0


def test_制证_已入账的流水不再制证(db, book, admin_user, uploaded, subjects, make_voucher):
    """±7 天内、同一科目、同方向、同金额 → 判为已入账。"""
    row = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_IN)
    amount = Decimal(row["amount"])
    tx_date = row["tx_date"]
    make_voucher(tx_date,
                 dr=[(uploaded["account_subject_id"], amount, "已有凭证")],
                 cr=[(subjects["560301"].id, amount, "已有凭证")])
    plan = service.plan_vouchers(db, book.id, uploaded["id"])
    skipped = [s for s in plan["skipped"] if "已入账" in s["reason"]]
    assert skipped, f"没有把已入账的行标出来：{plan['skipped']}"
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert result["created_count"] == 0, "已入账的流水又生成了一张凭证"


def test_去重窗口外的同额凭证不算重复(db, book, admin_user, uploaded, subjects, make_voucher):
    """窗口是 ±7 天。超出窗口的同额凭证是**另一笔钱**，不能当成重复。

    **口径变了（2026-10-29）**：这条原来断言「超出窗口的同额凭证 → 这一行
    仍然是可以制证的候选」。现在超出的那一段被拆成两档：

    * **7~30 天** → **待复核**：金额对得上、日期对不上 —— 报出来让人判，
      但**不自动制证**（账上明明有那一笔，再制一张就是同一笔钱记两遍）；
    * **超过 30 天** → 就是普通的候选（真的是另一笔钱，不该打扰用户）。

    **这条用例原来的用意一个字没变**：窗口外的同额凭证**不许**被当成
    「已入账」。变的是「那它是什么」—— 从「静默地当候选」变成
    「报出来让人判」，而**保护其实更强了**（以前点一下「生成流水凭证」
    就会把同一笔钱记两遍，现在不会）。
    """
    from datetime import date, timedelta

    row = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_IN)
    amount = Decimal(row["amount"])
    tx_date = date.fromisoformat(row["tx_date"])
    far = tx_date + timedelta(days=10)
    make_voucher(far,
                 dr=[(uploaded["account_subject_id"], amount, "另一笔")],
                 cr=[(subjects["560301"].id, amount, "另一笔")])
    plan = service.plan_vouchers(db, book.id, uploaded["id"])
    assert not any("已入账" in s.get("reason", "") for s in plan["skipped"]), (
        "窗口外的同额凭证被误判成重复了 —— 那会让真正该记的第二笔永远进不了账")
    assert plan["review_count"] == 1, (
        "金额对得上、日期对不上 —— 应当报出来让人复核，而不是当成没这回事")
    # **待复核的行不在可制证清单里**：点一下「生成流水凭证」就会把
    # 同一笔钱记两遍。
    assert all(c["id"] != row["id"] for c in plan["candidates"]), plan["candidates"]


def test_差得太远的同额凭证_就是普通候选(db, book, admin_user, uploaded, subjects, make_voucher):
    """差 45 天 —— 真的是**另一笔钱**，不该报出来让人复核。"""
    from datetime import date, timedelta

    row = _prepare_row(db, book, uploaded, subjects, direction=DIRECTION_IN)
    amount = Decimal(row["amount"])
    tx_date = date.fromisoformat(row["tx_date"])
    far = tx_date + timedelta(days=45)
    make_voucher(far,
                 dr=[(uploaded["account_subject_id"], amount, "另一笔")],
                 cr=[(subjects["560301"].id, amount, "另一笔")])
    plan = service.plan_vouchers(db, book.id, uploaded["id"])
    assert plan["review_count"] == 0, plan
    assert plan["candidate_count"] >= 1, (
        "差 45 天的同额凭证被当成了同一笔 —— 那会让真正该记的第二笔永远进不了账")


def test_单行失败只回滚那一行(db, book, admin_user, uploaded, subjects, monkeypatch):
    """一行失败不许把整批都赔进去。"""
    rows = service.list_rows(db, book.id, uploaded["id"])
    # 两行都准备好
    for row in rows[:2]:
        service.set_row_direction(db, book.id, row["id"], DIRECTION_IN)
        service.update_row(db, book.id, row["id"], {
            "plan_subject_id": subjects["560202"].id})
    real = service.voucher_service.create_voucher
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("这一行故意失败")
        return real(*args, **kwargs)

    monkeypatch.setattr(service.voucher_service, "create_voucher", flaky)
    result = service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    assert result["created_count"] == 1, result
    assert len(result["failures"]) == 1
    assert "故意失败" in result["failures"][0]["reason"]


# ----------------------------------------------------------------------
# 期末余额对账
# ----------------------------------------------------------------------

def test_余额核对_差额为零(db, book, admin_user, uploaded, subjects, make_voucher):
    """对账单期末余额与账面一致时差额为 0。"""
    statement = db.get(BankStatement, uploaded["id"])
    statement.closing_balance = Decimal("1000.00")
    db.commit()
    rows = service.list_rows(db, book.id, uploaded["id"])
    make_voucher(rows[0]["tx_date"],
                 dr=[(statement.account_subject_id, Decimal("1000.00"), "期初")],
                 cr=[(subjects["560301"].id, Decimal("1000.00"), "期初")])
    result = service.reconcile_balance(db, book.id, uploaded["id"])
    assert result["available"] is True
    assert Decimal(result["difference"]) == Decimal("0")
    assert result["verdict"] == "MATCH"


def test_余额核对_差额被未入账流水解释(db, book, admin_user, uploaded, subjects, make_voucher):
    """账面比银行少一笔 —— 那笔就是还没入账的流水。

    差额的解释就是「本账户还没入账的流水净额」：银行那边已经变了、
    账上还没变的那部分。
    """
    statement = db.get(BankStatement, uploaded["id"])
    rows = service.list_rows(db, book.id, uploaded["id"])
    inflow = [r for r in rows if r["direction"] == "IN" and r["amount"]]
    if not inflow:
        pytest.skip("这份样例没有收入行")
    row = inflow[0]
    # 未入账流水的净额 = 收入 − 支出（与服务层的算法同口径）
    net = Decimal("0")
    for r in rows:
        if r["direction"] == "IN":
            net += Decimal(r["amount"])
        elif r["direction"] == "OUT":
            net -= Decimal(r["amount"])
    # 对账单期末余额比账面多 net —— 那多出来的正是还没入账的那些流水
    statement.closing_balance = net + Decimal("1000.00")
    db.commit()
    book_balance = Decimal("1000.00")
    make_voucher(row["tx_date"],
                 dr=[(statement.account_subject_id, book_balance, "调平")],
                 cr=[(subjects["560301"].id, book_balance, "调平")])
    result = service.reconcile_balance(db, book.id, uploaded["id"])
    assert result["available"] is True
    assert Decimal(result["difference"]) == net
    assert result["verdict"] == "EXPLAINED", result
    assert "未入账流水" in result["explanation"]


def test_余额核对与对账单列表只投影未入账流水所需列(db, book, uploaded):
    statement = db.get(BankStatement, uploaded["id"])
    if statement.closing_balance is None:
        statement.closing_balance = Decimal("0.00")
        db.flush()
    statements: list[str] = []
    bind = db.get_bind()

    def capture(_conn, _cursor, sql, _params, _context, _executemany):
        if sql.lstrip().upper().startswith("SELECT") \
                and "FROM bank_statement_row" in sql:
            statements.append(sql)

    event.listen(bind, "before_cursor_execute", capture)
    try:
        result = service.reconcile_balance(db, book.id, uploaded["id"])
        listed = service.list_statements(db, book.id)
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    assert result["available"] is True
    assert listed[0]["reconcile"]["available"] is True
    open_queries = [
        sql for sql in statements if "bank_statement_row.amount" in sql
    ]
    assert len(open_queries) >= 2, statements
    for sql in open_queries:
        assert "bank_statement_row.direction" in sql
        assert "bank_statement_row.matched_invoice_record_id" in sql
        assert "bank_statement_row.extra" not in sql
        assert "bank_statement_row.summary" not in sql
        assert "bank_statement_row.rejected_voucher_ids" not in sql


def test_余额核对_已提交发票覆盖的流水不算未入账(db, book, admin_user, uploaded,
                                             subjects, make_voucher):
    """发票已生成凭证后，流水上的发票认领不应继续制造未入账差额。"""
    statement = db.get(BankStatement, uploaded["id"])
    rows = service.list_rows(db, book.id, uploaded["id"])
    inflow = next(r for r in rows if r["direction"] == DIRECTION_IN and r["amount"])
    target = db.get(BankStatementRow, inflow["id"])
    for row in db.scalars(select(BankStatementRow).where(
            BankStatementRow.statement_id == statement.id,
            BankStatementRow.id != target.id)).all():
        row.status = STATUS_IGNORED

    statement.closing_balance = Decimal("1000.00")
    voucher = make_voucher(inflow["tx_date"],
                           dr=[(statement.account_subject_id, Decimal("1000.00"), "调平")],
                           cr=[(subjects["560301"].id, Decimal("1000.00"), "调平")])
    batch = InvoiceBatch(book_id=book.id, filename="已提交.pdf", file_path="",
                         status="COMMITTED", total=1, created_by="tester")
    db.add(batch)
    db.flush()
    record = InvoiceRecord(
        batch_id=batch.id, book_id=book.id, page_index=0,
        invoice_type="OUTPUT", status="COMMITTED", payload={},
        # **要指到那张凭证上。** 「已生成」的判据是「有凭证」——
        # 凭证被删掉之后，发票记录还停在「已生成」的状态上，可它其实
        # 已经不在账上了，那这笔钱就仍然没被账面覆盖。
        voucher_id=voucher.id)
    db.add(record)
    db.flush()
    target.matched_invoice_record_id = record.id
    db.commit()

    result = service.reconcile_balance(db, book.id, uploaded["id"])
    assert result["difference"] == "0.00"
    assert Decimal(result["unposted_net"]) == Decimal("0")
    assert result["unposted_count"] == 0
    assert result["verdict"] == "MATCH"


def test_余额核对_没有余额列时不报红(db, book, admin_user, cash, store):
    """对账单没给余额列 —— 这是**事实陈述**，不是错误。"""
    data = (FIXTURES / "pingan.xls").read_bytes()
    statement = service.upload_statement(db, book.id, admin_user, "平安9月.xls",
                                         data, cash.id)
    result = service.reconcile_balance(db, book.id, statement["id"])
    if statement["closing_balance"]:
        assert result["available"] is True
    else:
        assert result["available"] is False
        assert "余额" in result["reason"]


# ----------------------------------------------------------------------
# 删除守卫
# ----------------------------------------------------------------------

def test_已生成凭证的对账单不许删(db, book, admin_user, uploaded, subjects):
    _prepare_row(db, book, uploaded, subjects)
    service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    with pytest.raises(ValueError) as excinfo:
        service.delete_statement(db, book.id, uploaded["id"])
    assert "凭证" in str(excinfo.value)


# ----------------------------------------------------------------------
# 重新解析
# ----------------------------------------------------------------------

def test_重新解析_不会被自己挡住(db, book, admin_user, cash, store):
    """重解析的那一份当然「已经有一份」—— 守卫必须把它自己排掉。

    不排掉的话，重新解析永远报「已经有一份对账单了」，
    而那条提示指向的还是它自己 —— 用户完全看不懂。
    """
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    statement = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                         data, cash.id)
    again = service.reparse_statement(db, book.id, statement["id"])
    assert again["row_count"] == statement["row_count"]
    assert again["id"] == statement["id"]


def test_重新解析_按人工指定的列(db, book, admin_user, cash, store):
    """自动映射认不出来时，用户手工指定一次，这里照着重跑。"""
    data = (FIXTURES / "cmb_csv.xlsx").read_bytes()
    statement = service.upload_statement(db, book.id, admin_user, "招商9月.xlsx",
                                         data, cash.id)
    header = statement["diagnosis"]["header_cells"]
    mapping = {"DATE": header.index("交易日期"), "IN": header.index("收入"),
               "OUT": header.index("支出"), "BALANCE": header.index("余额")}
    again = service.reparse_statement(db, book.id, statement["id"],
                                      column_mapping=mapping)
    assert again["diagnosis"]["column_mapping"] == mapping
    assert again["row_count"] == statement["row_count"]


def test_重新解析_已生成凭证的行把关联对回去(db, book, admin_user, uploaded, subjects):
    """重建行会丢掉与凭证的关联 —— 所以那些行要**对回去**。

    对不回去就整次拒绝（不能硬挂：挂错了等于把甲流水的金额记到乙头上）。
    """
    _prepare_row(db, book, uploaded, subjects)
    service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    before = db.scalars(
        select(BankStatementRow).where(
            BankStatementRow.statement_id == uploaded["id"],
            BankStatementRow.matched_voucher_id.is_not(None))).all()
    assert before, "前置条件：有行已经生成过凭证"

    result = service.reparse_statement(db, book.id, uploaded["id"])
    after = db.scalars(
        select(BankStatementRow).where(
            BankStatementRow.statement_id == uploaded["id"],
            BankStatementRow.matched_voucher_id.is_not(None))).all()
    assert len(after) == len(before), "凭证的关联丢了 —— 那张凭证就成了「来路不明」"
    assert ({row.matched_voucher_id for row in after}
            == {row.matched_voucher_id for row in before})
    assert result["row_count"] == uploaded["row_count"]


def test_重新解析_对不回去就整次拒绝(db, book, admin_user, uploaded, subjects):
    """**宁可不做，也不能把凭证挂到别的行上。**

    那一行被人改过（金额与文件里对不上），于是按「日期 + 金额 + 方向」
    对不回去 —— 这时候要**整次拒绝**，并说清为什么。
    """
    _prepare_row(db, book, uploaded, subjects)
    service.commit_vouchers(db, book.id, uploaded["id"], admin_user)
    vouchered = db.scalars(
        select(BankStatementRow).where(
            BankStatementRow.statement_id == uploaded["id"],
            BankStatementRow.matched_voucher_id.is_not(None))).first()
    assert vouchered is not None
    vouchered.amount = Decimal("999999.99")      # 改坏它，让它对不回去
    db.flush()

    with pytest.raises(ValueError) as excinfo:
        service.reparse_statement(db, book.id, uploaded["id"])
    message = str(excinfo.value)
    assert "凭证" in message, message
    assert "对不回去" in message, message
    # 拒绝之后**什么都没变**：原来的关联还在
    still = db.scalars(
        select(BankStatementRow).where(
            BankStatementRow.statement_id == uploaded["id"],
            BankStatementRow.matched_voucher_id.is_not(None))).all()
    assert len(still) == 1


def test_行数超限报错(db, book, admin_user, cash, store):
    """超行数**报错**，不截断 —— 截断出来的对账单余额对不上，而用户看不出少了尾巴。"""
    lines = ["交易日期,交易时间,收入,支出,余额,交易类型,交易备注"]
    for day in range(1, 20100):
        lines.append(f"2026-09-01,10:00:00,1.00,0.0,1.00,行内转账,第{day}笔")
    data = ("\n".join(lines) + "\n").encode("utf-8")
    with pytest.raises(ValueError) as excinfo:
        service.upload_statement(db, book.id, admin_user, "超大.csv", data, cash.id)
    assert "行" in str(excinfo.value)


# ----------------------------------------------------------------------
# 扫描件（没有文本层的 PDF）
# ----------------------------------------------------------------------

def _blank_pdf() -> bytes:
    """一份**没有文本层**的 PDF（只有一页空白）。"""
    import io

    import pypdfium2 as pdfium

    document = pdfium.PdfDocument.new()
    try:
        document.new_page(595, 842)
        buffer = io.BytesIO()
        document.save(buffer)
        return buffer.getvalue()
    finally:
        document.close()


def test_扫描件PDF_没配OCR时明确报错且保留原件(db, book, admin_user, cash, store):
    """扫描件对账单没有文本层。没配 OCR 就**明确说清楚**，而不是「解析失败」。

    **原件必须留下**：用户至少能把它下载下来手工处理 ——
    「原件没了」是最没用的报错。
    """
    with pytest.raises(ValueError) as excinfo:
        service.upload_statement(db, book.id, admin_user, "扫描件.pdf",
                                 _blank_pdf(), cash.id)
    message = str(excinfo.value)
    assert "没有文本层" in message, message
    assert "OCR" in message, message
    assert "原件已保留" in message, message

    statements = service.list_statements(db, book.id)
    assert len(statements) == 1
    assert statements[0]["parse_status"] == "FAILED"
    assert "没有文本层" in statements[0]["parse_message"]
    # 原件确实在磁盘上
    from app.bankstatement import storage
    assert storage.exists(
        db.query(BankStatement).filter(BankStatement.id == statements[0]["id"]).one().file_path)


def test_文本流兜底层能切出表格(db, book, admin_user, cash, store):
    """第二层（纯文本流 + 锚点）至少要能切出表头。

    它比坐标那层弱，是兜底 —— 但「兜底完全不能用」等于没有兜底。
    """
    from app.bankstatement import pdf_table

    data = (FIXTURES / "cib_pdf.pdf").read_bytes()
    grid = pdf_table.extract_grid_from_text(data)
    assert grid is not None
    assert grid.rows, "纯文本流那一层切不出任何行"
    assert any(grid.rows[0]), grid.rows[0]


def test_有文本层的PDF_不走OCR(db, book, admin_user, cash, store):
    """有文本层却解析不出来是版面认错，OCR 同样认不对 —— 别白花一次钱。"""
    from app.bankstatement import pdf_table

    assert pdf_table.has_text_layer((FIXTURES / "cib_pdf.pdf").read_bytes())
    assert not pdf_table.has_text_layer(_blank_pdf())


def test_规则重算不会覆盖并发提交的人工科目(
        db, book, admin_user, cash, store, uploaded, subjects, monkeypatch):
    """重算先锁候选行，人工指定必须等它提交后再明确覆盖。"""
    row = db.scalar(
        select(BankStatementRow)
        .where(BankStatementRow.statement_id == uploaded["id"])
        .order_by(BankStatementRow.seq)
    )
    match_field, keyword = next(
        (key, value) for key, value in (
            ("SUMMARY", row.summary),
            ("PURPOSE", row.purpose),
            ("CP_NAME", row.counterparty_name),
        ) if value
    )
    service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": match_field,
        "keyword": keyword,
        "subject_id": subjects["560201"].id,
        "priority": 0,
        "active": True,
    })
    db.commit()
    child = db.scalar(select(BankStatementRowSubject).where(
        BankStatementRowSubject.row_id == row.id))
    assert child is not None
    child.subject_id = subjects["560202"].id
    db.commit()

    original_write = service._write_plan_subjects
    replan_at_write = threading.Event()
    release_replan = threading.Event()
    replan_done = threading.Event()
    manual_done = threading.Event()
    errors: dict[str, list[BaseException]] = {"replan": [], "manual": []}

    def pause_replan(db_session, target, items, source, existing=None, **kwargs):
        if threading.current_thread().name == "replan" and target.id == row.id:
            replan_at_write.set()
            if not release_replan.wait(10):
                raise TimeoutError("规则重算没有被放行")
        return original_write(
            db_session, target, items, source, existing=existing, **kwargs)

    def replan():
        try:
            with SessionLocal() as session:
                service._replan_rules(session, book.id)
                session.commit()
        except BaseException as exc:  # noqa: BLE001
            errors["replan"].append(exc)
        finally:
            replan_done.set()

    def choose_manual_subject():
        try:
            with SessionLocal() as session:
                service.update_row(
                    session, book.id, row.id,
                    {"plan_subject_id": subjects["560202"].id})
                session.commit()
        except BaseException as exc:  # noqa: BLE001
            errors["manual"].append(exc)
        finally:
            manual_done.set()

    monkeypatch.setattr(service, "_write_plan_subjects", pause_replan)
    replan_thread = threading.Thread(target=replan, name="replan", daemon=True)
    replan_thread.start()
    assert replan_at_write.wait(10), "规则重算没有走到写科目"
    manual_thread = threading.Thread(
        target=choose_manual_subject, name="manual", daemon=True)
    manual_thread.start()
    try:
        assert not manual_done.wait(0.5), (
            "人工指定没有等待规则重算持有的行锁")
    finally:
        release_replan.set()
        replan_thread.join(timeout=20)
        manual_thread.join(timeout=20)
    assert not replan_thread.is_alive() and not manual_thread.is_alive()
    assert not errors["replan"], errors
    assert not errors["manual"], errors

    db.expire_all()
    saved = db.get(BankStatementRow, row.id)
    children = list(db.scalars(
        select(BankStatementRowSubject)
        .where(BankStatementRowSubject.row_id == row.id)
        .order_by(BankStatementRowSubject.sort_no)
    ).all())
    assert saved.plan_status == PLAN_MANUAL
    assert [item.subject_id for item in children] == [subjects["560202"].id]


def test_两条规则并发修改时后到重算读取锁后的规则(
        db, book, admin_user, cash, store, uploaded, subjects, monkeypatch):
    """后到者若在等行锁前缓存规则表，会把先到者刚禁用的规则算回来。"""
    rows = list(db.scalars(
        select(BankStatementRow)
        .where(BankStatementRow.statement_id == uploaded["id"])
        .order_by(BankStatementRow.seq)
        .limit(2)
    ).all())
    rows[0].summary = "甲类独有摘要"
    rows[1].summary = "乙类独有摘要"
    db.flush()
    first_rule = service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY",
        "keyword": "甲类独有摘要",
        "subject_id": subjects["560201"].id,
        "priority": 0,
        "active": True,
    })
    second_rule = service.create_rule(db, book.id, admin_user, {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY",
        "keyword": "乙类独有摘要",
        "subject_id": subjects["560202"].id,
        "priority": 0,
        "active": True,
    })
    db.commit()

    original_write = service._write_plan_subjects
    first_at_write = threading.Event()
    release_first = threading.Event()
    done = {"first": threading.Event(), "second": threading.Event()}
    errors: dict[str, list[BaseException]] = {"first": [], "second": []}

    def pause_first(db_session, target, items, source, existing=None,
                    **kwargs):
        if (threading.current_thread().name == "first-rule"
                and not first_at_write.is_set()):
            first_at_write.set()
            if not release_first.wait(10):
                raise TimeoutError("第一条规则重算没有被放行")
        return original_write(
            db_session, target, items, source, existing=existing, **kwargs)

    def disable(name, rule_id):
        try:
            with SessionLocal() as session:
                service.update_rule(
                    session, book.id, rule_id, {"active": False})
                session.commit()
        except BaseException as exc:  # noqa: BLE001
            errors[name].append(exc)
        finally:
            done[name].set()

    monkeypatch.setattr(service, "_write_plan_subjects", pause_first)
    first = threading.Thread(
        target=disable, args=("first", first_rule["id"]),
        name="first-rule", daemon=True)
    second = threading.Thread(
        target=disable, args=("second", second_rule["id"]),
        name="second-rule", daemon=True)
    first.start()
    assert first_at_write.wait(10), (
        f"第一条规则没有走到写科目：errors={errors!r}，"
        f"done={{{', '.join(f'{name}: {done[name].is_set()}' for name in done)}}}")
    second.start()
    assert not done["second"].wait(0.5), "第二条规则没有等待行锁"
    release_first.set()
    first.join(timeout=20)
    second.join(timeout=20)
    assert not first.is_alive() and not second.is_alive()
    assert not errors["first"] and not errors["second"], errors

    db.expire_all()
    saved = [db.get(BankStatementRow, item.id) for item in rows]
    children = list(db.scalars(
        select(BankStatementRowSubject).where(
            BankStatementRowSubject.row_id.in_([item.id for item in rows]))
    ).all())
    assert [item.plan_status for item in saved] == [PLAN_PENDING, PLAN_PENDING]
    assert children == []


def test_流水制证与删除旧凭证并发不会形成锁序环(
        db, book, admin_user, cash, store, uploaded, subjects, monkeypatch):
    """制证必须先锁期间再锁流水，与凭证删除和分录触发器的锁序一致。"""
    from app.accounting import vouchers as voucher_service

    rows = list(db.scalars(
        select(BankStatementRow)
        .where(
            BankStatementRow.statement_id == uploaded["id"],
            BankStatementRow.tx_date.is_not(None),
        )
        .order_by(BankStatementRow.seq)
        .limit(2)
    ).all())
    old_voucher = voucher_service.create_voucher(
        db,
        book_id=book.id,
        user=admin_user,
        voucher_date=rows[0].tx_date,
        entries=[
            {"subject_id": subjects["1001"].id, "direction": "DEBIT",
             "amount": "10.00", "summary": "并发删除"},
            {"subject_id": subjects["560201"].id, "direction": "CREDIT",
             "amount": "10.00", "summary": "并发删除"},
        ],
        remark="待并发删除的旧凭证",
    )
    old_voucher_id = old_voucher.id
    rows[0].matched_voucher_id = old_voucher.id
    rows[0].status = STATUS_POSTED
    service.update_row(
        db, book.id, rows[1].id,
        {"plan_subject_id": subjects["560202"].id})
    db.commit()

    original_make = service._make_voucher_for_row
    original_release = voucher_service._release_bank_rows
    commit_at_voucher = threading.Event()
    release_commit = threading.Event()
    delete_reached_release = threading.Event()
    errors: dict[str, list[BaseException]] = {"commit": [], "delete": []}
    committed: dict[str, object] = {}
    deleted: list[int] = []

    def pause_make(db_session, *args, **kwargs):
        commit_at_voucher.set()
        if not release_commit.wait(10):
            raise TimeoutError("流水制证没有被放行")
        return original_make(db_session, *args, **kwargs)

    def mark_delete_release(db_session, voucher_ids):
        delete_reached_release.set()
        return original_release(db_session, voucher_ids)

    def commit_statement():
        try:
            with SessionLocal() as session:
                committed.update(service.commit_vouchers(
                    session, book.id, uploaded["id"],
                    session.get(SysUser, admin_user.id)))
                session.commit()
        except BaseException as exc:  # noqa: BLE001
            errors["commit"].append(exc)

    def delete_old():
        try:
            with SessionLocal() as session:
                deleted.append(voucher_service.delete_vouchers(
                    session, book.id, [old_voucher_id],
                    session.get(SysUser, admin_user.id)))
        except BaseException as exc:  # noqa: BLE001
            errors["delete"].append(exc)

    monkeypatch.setattr(service, "_make_voucher_for_row", pause_make)
    monkeypatch.setattr(
        voucher_service, "_release_bank_rows", mark_delete_release)
    first = threading.Thread(target=commit_statement, daemon=True)
    second = threading.Thread(target=delete_old, daemon=True)
    first.start()
    assert commit_at_voucher.wait(10), "流水制证没有走到建凭证"
    second.start()
    delete_reached_release.wait(timeout=2)
    release_commit.set()
    first.join(timeout=20)
    second.join(timeout=20)
    assert not first.is_alive() and not second.is_alive()
    assert not errors["commit"], errors
    assert not errors["delete"], errors
    assert committed["created_count"] == 1, committed
    assert committed["failures"] == [], committed
    assert deleted == [1]

    db.expire_all()
    assert db.get(Voucher, old_voucher_id) is None
    assert len(list(db.scalars(
        select(Voucher).where(Voucher.book_id == book.id)
    ).all())) == 1


def test_并发创建同一条流水规则得到重复提示而不是数据库错误(
        db, book, admin_user, cash, store, uploaded, subjects, monkeypatch):
    payload = {
        "account_subject_code": cash.code,
        "match_field": "SUMMARY",
        "keyword": "并发唯一关键词",
        "subject_id": subjects["560201"].id,
        "priority": 0,
        "active": True,
    }
    original_replan = service._replan_rules
    first_inserted = threading.Event()
    release_first = threading.Event()
    errors: dict[str, list[BaseException]] = {"first": [], "second": []}

    def pause_first_replan(session, book_id, account_subject_codes=None):
        if (threading.current_thread().name == "first-rule-create"
                and not first_inserted.is_set()):
            first_inserted.set()
            if not release_first.wait(10):
                raise TimeoutError("第一条规则创建没有被放行")
        return original_replan(
            session, book_id, account_subject_codes=account_subject_codes)

    def create_rule(name):
        try:
            with SessionLocal() as session:
                service.create_rule(
                    session, book.id, session.get(SysUser, admin_user.id),
                    payload)
                session.commit()
        except BaseException as exc:  # noqa: BLE001
            errors[name].append(exc)

    monkeypatch.setattr(service, "_replan_rules", pause_first_replan)
    first = threading.Thread(
        target=create_rule, args=("first",),
        name="first-rule-create", daemon=True)
    second = threading.Thread(
        target=create_rule, args=("second",),
        name="second-rule-create", daemon=True)
    first.start()
    assert first_inserted.wait(10), (
        f"第一条规则没有完成预占：errors={errors!r}")
    second.start()
    release_first.set()
    first.join(timeout=20)
    second.join(timeout=20)
    assert not first.is_alive() and not second.is_alive()
    assert not errors["first"], errors
    assert len(errors["second"]) == 1, errors
    assert isinstance(errors["second"][0], ValueError)
    assert "已经有" in str(errors["second"][0])

    db.expire_all()
    rules = list(db.scalars(
        select(BankStatementRule).where(
            BankStatementRule.book_id == book.id)
    ).all())
    assert len(rules) == 1
