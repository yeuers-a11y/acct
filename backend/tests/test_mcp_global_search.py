"""P0 测试：``global_search`` 跨账套全局定位与 ``list_books`` 过滤增强。"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.accounting.periods import create_periods, ensure_periods
from app.accounting.years import copy_chart, ensure_book_year
from app.mcp.tools import sharedcard
from app.models import (
    BankStatement,
    BankStatementRow,
    Book,
    InvoiceBatch,
    InvoiceRecord,
    Subject,
    UserBook,
)
from app.models.sharedcard import SharedCardCard, SharedCardMember, SharedCardRow, SharedCardStmt
from app.seed.chart_of_accounts import install_chart
from app.sharedcard.access import grant_sharedcard_access
from tests.conftest import build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _new_book(db, user, *, name: str, company: str = "", with_access: bool = True, archived: bool = False):
    tag = uuid.uuid4().hex[:6]
    b = Book(
        company_name=company or f"{name}公司{tag}",
        name=f"{name}{tag}",
        start_year=2026,
        start_month=1,
    )
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, 2026)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    if with_access:
        db.add(UserBook(user_id=user.id, book_id=b.id, role="OWNER"))
    # **归档落在账套上**（全局），不再是授权行上的一个标记。
    if archived:
        b.internal_group = True
    db.commit()
    db.refresh(b)
    return b


def test_global_search_cross_book_and_permission_isolation(db, book, admin_user, make_voucher, principal):
    """不传 book_id 跨全授权账套定位：按账套×年度汇总，绝不泄露无权账套。"""
    book_b = _new_book(db, admin_user, name="民宿运营账", company="启明民宿")
    hidden = _new_book(db, admin_user, name="隐藏账套", company="私密公司", with_access=False)

    make_b = build_voucher_factory(db, book_b, admin_user)
    make_hidden = build_voucher_factory(db, hidden, admin_user)

    make_voucher(
        "2026-03-10",
        dr=[("560207", "8800.00", "付张三3月房租")],
        cr=[("1002", "8800.00", "银行付款")],
        posted=True,
    )
    make_b(
        "2026-04-15",
        dr=[("560207", "9200.00", "付张三4月民宿租金")],
        cr=[("1002", "9200.00", "银行付款")],
        posted=True,
    )
    make_hidden(
        "2026-05-01",
        dr=[("560207", "9999.00", "付张三私密租金")],
        cr=[("1002", "9999.00", "银行付款")],
        posted=True,
    )

    out = call_tool("global_search", principal, query="张三")
    assert out["caliber"] == "global_search"
    assert out["voucher_total"] == 2
    hit_book_ids = {h["book_id"] for h in out["book_hits"]}
    assert hit_book_ids == {book.id, book_b.id}
    assert hidden.id not in hit_book_ids
    assert all(v["book_id"] != hidden.id for v in out["vouchers"])
    assert out["next_steps"]

    # 显式传无权账套 → 整次 403
    err = call_tool_expect_error("global_search", principal, query="张三", book_ids=[book.id, hidden.id])
    assert err.code == "forbidden"


def test_global_search_multi_token_and_subject_plus_summary(db, book, make_voucher, principal):
    """空格多词 AND：一个词命中科目名（房屋租赁费）、另一个词命中摘要（张三），也能一次找到。"""
    v1 = make_voucher(
        "2026-05-08",
        dr=[("560207", "6000.00", "付张三五月费用")],
        cr=[("1002", "6000.00", "付款")],
        posted=True,
    )
    make_voucher(
        "2026-05-09",
        dr=[("560206", "500.00", "付张三水电")],
        cr=[("1002", "500.00", "付款")],
        posted=True,
    )

    out = call_tool("global_search", principal, query="张三 租赁", book_id=book.id)
    assert out["tokens"] == ["张三", "租赁"]
    assert out["voucher_total"] == 1
    assert out["vouchers"][0]["voucher_id"] == v1.id
    assert any("560207" in s for s in out["vouchers"][0]["matched_subjects"])


def test_global_search_amount_red_ink_bank_and_invoice(db, book, subjects, make_voucher, principal):
    """金额反查（及纯数字 query 自动反查）：兼容红字负数、银行流水与发票价税合计。"""
    # 红字凭证 -12800.00
    v_red = make_voucher(
        "2026-06-02",
        dr=[("560207", "-12800.00", "红字冲销租金")],
        cr=[("1002", "-12800.00", "冲销付款")],
        posted=True,
    )
    # 普通账户银行流水 12800.00
    acct = subjects["1002"]
    stmt = BankStatement(
        book_id=book.id,
        account_subject_id=acct.id,
        account_subject_code=acct.code,
        bank_name="招商银行",
        account_no="6225****3756",
        filename="cmb.xlsx",
        file_path="cmb.xlsx",
        period_start=date(2026, 6, 1),
        period_end=date(2026, 6, 30),
        row_count=1,
    )
    db.add(stmt)
    db.flush()
    db.add(BankStatementRow(
        statement_id=stmt.id,
        book_id=book.id,
        seq=1,
        tx_date=date(2026, 6, 3),
        direction="OUT",
        amount=Decimal("12800.00"),
        counterparty_name="恒大物业有限公司",
        summary="6月房租转账",
        status="OPEN",
    ))
    # 发票 12800.00（未生成凭证）
    batch = InvoiceBatch(book_id=book.id, filename="inv.pdf", file_path="inv.pdf", status="PENDING")
    db.add(batch)
    db.flush()
    db.add(InvoiceRecord(
        batch_id=batch.id,
        book_id=book.id,
        page_index=1,
        invoice_no="88001234",
        issue_date=date(2026, 6, 4),
        invoice_type="INPUT",
        status="READY",
        payload={
            "meta": {
                "invoice_no": "88001234",
                "issue_date": "2026-06-04",
                "seller_name": "恒大物业有限公司",
                "total_incl_tax": "12800.00",
            },
            "lines": [{"name": "*经营租赁*房屋租赁费", "display_name": "房屋租赁费", "amount": "12190.48"}],
        },
    ))
    db.commit()

    # 1) 纯数字 query="12800" 自动同步触发金额绝对值反查
    by_num = call_tool("global_search", principal, query="12800", book_id=book.id)
    assert by_num["auto_amount_matched"] == "12800.00"
    assert any(v["voucher_id"] == v_red.id for v in by_num["vouchers"])
    assert by_num["bank_total"] == 1
    assert by_num["bank_hits"][0]["counterparty_name"] == "恒大物业有限公司"
    assert by_num["invoice_total"] == 1
    assert by_num["invoices"][0]["invoice_no"] == "88001234"
    assert by_num["invoices"][0]["voucher_id"] is None

    # 2) 按银行尾号找资金卡
    by_tail = call_tool("global_search", principal, query="3756", book_id=book.id)
    assert any(fs["source_id"] == f"account:{book.id}:{acct.id}" for fs in by_tail["fund_sources"])

    # 3) 前导零编号（037569）不误当成金额
    by_zero = call_tool("global_search", principal, query="037569", book_id=book.id)
    assert by_zero["auto_amount_matched"] is None


def test_global_search_超长数字发票金额不溢出(db, book, principal):
    """发票快照里的超长纯数字金额不能让跨账套金额反查落到数据库 22003。"""
    batch = InvoiceBatch(
        book_id=book.id, filename="超长金额.pdf", file_path="", status="PENDING",
        total=0, created_by="tester",
    )
    db.add(batch)
    db.flush()
    db.add(InvoiceRecord(
        batch_id=batch.id, book_id=book.id, page_index=0,
        invoice_no="2441700000003333333001", issue_date=date(2026, 6, 4),
        invoice_type="INPUT", status="READY",
        payload={"meta": {"invoice_no": "2441700000003333333001",
                          "total_incl_tax": "9" * 140_000}},
    ))
    db.commit()

    result = call_tool(
        "global_search", principal, query="12800",
        book_id=book.id, scopes=["invoices"],
    )
    assert result["invoice_total"] == 0


def test_global_search_shared_card_hits_and_cross_year(db, book, admin_user, make_voucher, principal):
    """共享卡流水与跨年日期范围均可一次定位。"""
    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    card = SharedCardCard(
        name="公用民生卡",
        bank_name="民生银行",
        account_no="9988",
        owner_user_id=admin_user.id,
    )
    db.add(card)
    db.flush()
    db.add(SharedCardMember(book_id=book.id, card_id=card.id, subject_code="1002", enabled=True))
    sc_stmt = SharedCardStmt(
        book_id=book.id,
        card_id=card.id,
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        column_mapping={},
        meta={},
        diagnosis=[],
        row_count=1,
    )
    db.add(sc_stmt)
    db.flush()
    db.add(SharedCardRow(
        book_id=book.id,
        stmt_id=sc_stmt.id,
        seq=1,
        tx_date=date(2026, 7, 5),
        direction="IN",
        amount=Decimal("4321.00"),
        cp_name="美团点评结算",
        summary="民宿房费结算",
        extra={},
        problems=[],
    ))

    # 跨年凭证：2026-12 与 2027-01
    make_voucher("2026-12-20", dr=[("1002", "1000.00", "美团年底结算")], cr=[("5001", "1000.00", "收入")], posted=True)
    ensure_periods(db, book, 2027)
    copy_chart(db, book.id, 2026, 2027)
    db.commit()
    make_voucher("2027-01-10", dr=[("1002", "1500.00", "美团新年结算")], cr=[("5001", "1500.00", "收入")], posted=True)

    out = call_tool(
        "global_search",
        principal,
        query="美团",
        date_from="2026-07-01",
        date_to="2027-02-01",
    )
    assert out["voucher_total"] == 2
    assert {h["year"] for h in out["book_hits"]} == {2026, 2027}
    assert out["bank_total"] == 1
    assert out["bank_hits"][0]["source_id"] == f"shared_card:{card.id}"


def test_global_search_流水检索不加载大JSON列(
    db, book, subjects, admin_user, principal,
):
    from sqlalchemy import event

    from app.core.db import engine

    account = subjects["1002"]
    statement = BankStatement(
        book_id=book.id,
        account_subject_id=account.id,
        account_subject_code=account.code,
        bank_name="招商银行",
        account_no="6225****7711",
        filename="projection.xlsx",
        file_path="projection.xlsx",
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        row_count=1,
    )
    db.add(statement)
    db.flush()
    db.add(BankStatementRow(
        statement_id=statement.id,
        book_id=book.id,
        seq=1,
        tx_date=date(2026, 7, 5),
        direction="IN",
        amount=Decimal("321.00"),
        summary="投影探针银行流水",
        extra={"不应读取": "银行大字段"},
        problems=["不应读取"],
    ))

    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    card = SharedCardCard(
        name="投影探针卡",
        bank_name="民生银行",
        account_no="7788",
        owner_user_id=admin_user.id,
    )
    db.add(card)
    db.flush()
    db.add(SharedCardMember(
        book_id=book.id, card_id=card.id, subject_code="1002", enabled=True,
    ))
    card_statement = SharedCardStmt(
        book_id=book.id,
        card_id=card.id,
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        column_mapping={},
        meta={},
        diagnosis=[],
        row_count=1,
    )
    db.add(card_statement)
    db.flush()
    db.add(SharedCardRow(
        book_id=book.id,
        stmt_id=card_statement.id,
        seq=1,
        tx_date=date(2026, 7, 6),
        direction="OUT",
        amount=Decimal("123.00"),
        summary="投影探针共享卡流水",
        extra={"不应读取": "共享卡大字段"},
        problems=["不应读取"],
    ))
    db.commit()

    statements: list[str] = []

    def on_sql(conn, cursor, sql, params, context, executemany):  # noqa: ANN001
        statements.append(sql)

    event.listen(engine, "before_cursor_execute", on_sql)
    try:
        result = call_tool(
            "global_search", principal, query="投影探针",
            book_id=book.id, scopes=["bank"],
        )
    finally:
        event.remove(engine, "before_cursor_execute", on_sql)

    assert result["bank_total"] == 2
    bank_scan = next(
        sql for sql in statements
        if "FROM bank_statement_row" in sql
        and "bank_statement_row.summary" in sql
    )
    assert "bank_statement_row.extra" not in bank_scan
    assert "bank_statement_row.problems" not in bank_scan
    assert "bank_statement_row.balance" not in bank_scan
    shared_scan = next(
        sql for sql in statements
        if "FROM sharedcard_row" in sql
        and "sharedcard_row.summary" in sql
    )
    assert "sharedcard_row.extra" not in shared_scan
    assert "sharedcard_row.problems" not in shared_scan
    assert "sharedcard_row.balance" not in shared_scan


def test_global_search_发票检索不加载无关大字段(db, book, principal):
    from sqlalchemy import event

    from app.core.db import engine

    batch = InvoiceBatch(
        book_id=book.id,
        filename="invoice-projection.pdf",
        file_path="invoice-projection.pdf",
        status="PENDING",
    )
    db.add(batch)
    db.flush()
    db.add(InvoiceRecord(
        batch_id=batch.id,
        book_id=book.id,
        page_index=0,
        invoice_no="FJ-PROJECTION-1",
        issue_date=date(2026, 7, 8),
        invoice_type="INPUT",
        status="READY",
        parse_warning="不应读取的解析告警",
        errors=["不应读取的错误大字段"],
        payload={
            "meta": {
                "seller_name": "发票投影探针",
                "total_incl_tax": "456.00",
            },
            "lines": [{"display_name": "投影项目"}],
            "page_span": 1,
            "overrides": {"不应读取": "无关的大覆盖数据"},
        },
    ))
    db.commit()

    statements: list[str] = []

    def on_sql(conn, cursor, sql, params, context, executemany):  # noqa: ANN001
        statements.append(sql)

    event.listen(engine, "before_cursor_execute", on_sql)
    try:
        result = call_tool(
            "global_search", principal, query="发票投影探针",
            book_id=book.id, scopes=["invoices"],
        )
    finally:
        event.remove(engine, "before_cursor_execute", on_sql)

    assert result["invoice_total"] == 1
    assert result["invoices"][0]["item_preview"] == "投影项目"
    invoice_scan = next(
        sql for sql in statements
        if "FROM invoice_record" in sql and "_total" in sql
    )
    assert "invoice_record.errors" not in invoice_scan
    assert "invoice_record.parse_warning" not in invoice_scan
    assert "invoice_record.updated_at" not in invoice_scan


def test_global_search_archived_book_is_searched_like_a_normal_one(db, admin_user, principal):
    """**归档不再造成范围差异**（领导要求）；无条件扫全库直接报 bad_request。"""
    arch = _new_book(db, admin_user, name="老历史归档账", archived=True)
    make_arch = build_voucher_factory(db, arch, admin_user)
    make_arch("2026-02-10", dr=[("560207", "777.00", "独家归档词XYZ")], cr=[("1002", "777.00", "付")], posted=True)

    # 归档账套照常被搜到，与普通账套一模一样
    hit = call_tool("global_search", principal, query="独家归档词XYZ")
    assert hit["voucher_total"] == 1
    assert hit["book_hits"][0]["book_id"] == arch.id
    # 输出里连「归档」这个维度都不存在了
    assert "skipped_archived_count" not in hit

    # include_archived 这个参数整套废弃了：传它会得到明确的纠偏报错
    err_removed = call_tool_expect_error(
        "global_search", principal, query="独家归档词XYZ", include_archived=True)
    assert err_removed.code == "bad_request"

    # 无任何过滤条件 → 拒绝裸扫
    err = call_tool_expect_error("global_search", principal)
    assert err.code == "bad_request"


def test_list_books_keyword_and_no_archive_filter(db, book, admin_user, principal):
    """list_books 支持 keyword 过滤；**归档不再是一个筛选维度**。"""
    arch = _new_book(db, admin_user, name="旧民宿归档", archived=True)
    active = _new_book(db, admin_user, name="新民宿活跃", archived=False)

    all_res = call_tool("list_books", principal)
    ids = [row["id"] for row in all_res["items"]]
    assert active.id in ids and arch.id in ids
    # 归档账套在清单里与普通账套一样，输出里连标记都没有
    row = next(r for r in all_res["items"] if r["id"] == arch.id)
    assert "archived" not in row

    # include_archived 已废弃：传它会得到明确的纠偏报错
    err_removed = call_tool_expect_error("list_books", principal, include_archived=False)
    assert err_removed.code == "bad_request"

    by_kw = call_tool("list_books", principal, keyword="民宿 活跃")
    assert [row["id"] for row in by_kw["items"]] == [active.id]


def test_global_search_sharedcard_respects_book_scope_archive_and_visibility(db, admin_user, principal):
    """审查 #1 回归：共享卡流水必须严格受 book_ids / 用户账套授权收窄。"""
    from app.core.security import hash_password
    from app.models import (
        SharedCardCard,
        SharedCardMember,
        SharedCardRow,
        SharedCardStmt,
        SysUser,
    )

    book_a = _new_book(db, admin_user, name="共享成员A")
    book_b = _new_book(db, admin_user, name="共享成员B")
    book_arch = _new_book(db, admin_user, name="共享归档C", archived=True)
    book_private = _new_book(db, admin_user, name="主人私有X")

    grant_sharedcard_access(db, admin_user.id, granted_by=admin_user.id)
    card = SharedCardCard(
        name="跨账套共享卡",
        bank_name="招商银行",
        account_no="6225000011112222",
        owner_user_id=admin_user.id,
        visible_to_all=True,
    )
    db.add(card)
    db.flush()
    for b in (book_a, book_b, book_arch, book_private):
        db.add(SharedCardMember(
            book_id=b.id, card_id=card.id, subject_code="1002", enabled=True,
        ))
    db.flush()

    def _add_sc_row(target_book, summary_text: str):
        st = SharedCardStmt(
            book_id=target_book.id,
            card_id=card.id,
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 30),
            column_mapping={},
            meta={},
            diagnosis=[],
            row_count=1,
        )
        db.add(st)
        db.flush()
        db.add(SharedCardRow(
            book_id=target_book.id,
            stmt_id=st.id,
            seq=1,
            tx_date=date(2026, 4, 10),
            direction="OUT",
            amount=Decimal("666.00"),
            cp_name="测试供应商",
            summary=summary_text,
            extra={},
            problems=[],
        ))

    _add_sc_row(book_a, "隔离探针SC_A")
    _add_sc_row(book_b, "隔离探针SC_B")
    _add_sc_row(book_arch, "隔离探针SC_ARCH")
    _add_sc_row(book_private, "隔离探针SC_PRIV")
    db.commit()

    # 场景 1：显式限定 book_id=book_a，只能看到 book_a 里的流水，不能混入 book_b，且 book_name 非空
    only_a = call_tool(
        "global_search", principal, query="隔离探针SC", book_id=book_a.id, scopes=["bank"],
    )
    assert only_a["bank_total"] == 1
    assert only_a["bank_hits"][0]["book_id"] == book_a.id
    assert only_a["bank_hits"][0]["book_name"] == book_a.name

    # 场景 2：归档账套的共享卡流水照常可见（归档不是数据边界）
    arch_rows = call_tool(
        "global_search", principal, query="隔离探针SC_ARCH", scopes=["bank"],
    )
    assert arch_rows["bank_total"] == 1
    assert arch_rows["bank_hits"][0]["book_id"] == book_arch.id

    # 场景 3：visible_to_all 卡（仅 book_a 为启用成员，因此 viewer 可见该卡），
    # 但其中一份对账单落在主人私有账套 book_private 里 → 仅授权 book_a 的普通用户绝不能读到 book_private 的流水
    card_v = SharedCardCard(
        name="全员可见共享卡",
        bank_name="招商银行",
        account_no="6225000099998888",
        owner_user_id=admin_user.id,
        visible_to_all=True,
    )
    db.add(card_v)
    db.flush()
    db.add(SharedCardMember(book_id=book_a.id, card_id=card_v.id, subject_code="1002", enabled=True))
    for target_book, summary_text in (
        (book_a, "隔离探针VIS_A"),
        (book_private, "隔离探针VIS_PRIV"),
    ):
        st_v = SharedCardStmt(
            book_id=target_book.id,
            card_id=card_v.id,
            period_start=date(2026, 4, 1),
            period_end=date(2026, 4, 30),
            column_mapping={},
            meta={},
            diagnosis=[],
            row_count=1,
        )
        db.add(st_v)
        db.flush()
        db.add(SharedCardRow(
            book_id=target_book.id,
            stmt_id=st_v.id,
            seq=1,
            tx_date=date(2026, 4, 11),
            direction="OUT",
            amount=Decimal("777.00"),
            cp_name="测试供应商",
            summary=summary_text,
            extra={},
            problems=[],
        ))

    tag = uuid.uuid4().hex[:6]
    viewer = SysUser(
        username=f"sc_viewer_{tag}",
        password_hash=hash_password("Pass1234!"),
        real_name="共享卡只读用户",
        is_admin=False,
        active=True,
    )
    db.add(viewer)
    db.flush()
    db.add(UserBook(user_id=viewer.id, book_id=book_a.id, role="VIEWER"))
    grant_sharedcard_access(db, viewer.id, granted_by=admin_user.id)
    db.commit()
    viewer_p = make_principal(user_id=viewer.id, username=viewer.username)

    scoped_viewer = call_tool(
        "global_search", viewer_p, query="隔离探针VIS", scopes=["bank"],
    )
    assert scoped_viewer["bank_total"] == 1
    assert {h["book_id"] for h in scoped_viewer["bank_hits"]} == {book_a.id}
    assert all(h["book_id"] != book_private.id for h in scoped_viewer["bank_hits"])
    assert all(h["book_name"] for h in scoped_viewer["bank_hits"])


def test_global_search_overflow_tokens_and_year_caliber_note(db, book, principal):
    """审查 #8 / #9 回归：超过 8 词显式提示被忽略词；带 year 查发票/流水说明自然年口径差异。"""
    nine_words = "词1 词2 词3 词4 词5 词6 词7 词8 第九被忽略词"
    out = call_tool("global_search", principal, query=nine_words, year=2026)
    assert len(out["tokens"]) == 8
    assert any("第九被忽略词" in n for n in out["notes"])
    assert any("开票日期自然年" in n for n in out["notes"])


def test_global_search_invoice_recording_status_and_rich_matching(
    db, book, admin_user, make_voucher, principal,
):
    """发票查询：支持按发票号/购销方/税号/项目/规格/备注/开票人/文件名/金额/日期检索，并准确反馈记账状态。"""
    v1 = make_voucher(
        "2026-06-15",
        dr=[("560207", "12800.00", "恒大物业6月房租")],
        cr=[("1002", "12800.00", "银行付款")],
        posted=True,
    )
    hidden = _new_book(db, admin_user, name="无权发票账套", with_access=False)

    batch = InvoiceBatch(
        book_id=book.id,
        filename="六月物业费合集.pdf",
        file_path="",
        status="COMMITTED",
        total=4,
    )
    hidden_batch = InvoiceBatch(
        book_id=hidden.id,
        filename="私密发票.pdf",
        file_path="",
        status="PENDING",
        total=1,
    )
    db.add_all([batch, hidden_batch])
    db.flush()

    # 1) 已记账发票（关联凭证 v1）
    rec_recorded = InvoiceRecord(
        batch_id=batch.id,
        book_id=book.id,
        page_index=0,
        invoice_no="2441700000001111111001",
        issue_date=date(2026, 6, 4),
        invoice_type="INPUT",
        status="COMMITTED",
        voucher_id=v1.id,
        payload={
            "source_file": "恒大六月房租票.pdf",
            "meta": {
                "invoice_no": "2441700000001111111001",
                "issue_date": "2026-06-04",
                "seller_name": "恒大物业服务有限公司",
                "seller_tax_id": "91440300MA5D11111X",
                "buyer_name": "星悦商业管理有限公司",
                "buyer_tax_id": "91350500MA3422222Y",
                "total_excl_tax": "12190.48",
                "total_tax": "609.52",
                "total_incl_tax": "12800.00",
                "remark": "2号楼712室六月物业租金",
                "issuer": "陈开票",
            },
            "lines": [
                {"name": "*经营租赁*房屋租赁费", "display_name": "房屋租赁费", "spec": "2#712-A型", "amount": "10000.00"},
                {"name": "*物业服务*物业管理费", "display_name": "物业管理费", "spec": "标准档", "amount": "2190.48"},
            ],
        },
    )
    # 2) 未记账发票（READY）
    rec_ready = InvoiceRecord(
        batch_id=batch.id,
        book_id=book.id,
        page_index=1,
        invoice_no="2441700000001111111002",
        issue_date=date(2026, 6, 8),
        invoice_type="OUTPUT",
        status="READY",
        voucher_id=None,
        payload={
            "meta": {
                "invoice_no": "2441700000001111111002",
                "issue_date": "2026-06-08",
                "seller_name": "星悦商业管理有限公司",
                "buyer_name": "泉州蓝海贸易有限公司",
                "total_excl_tax": "1000.00",
                "total_tax": "60.00",
                "total_incl_tax": "1060.00",
            },
            "lines": [{"name": "*咨询服务*运营顾问费", "display_name": "运营顾问费", "amount": "1000.00"}],
        },
    )
    # 3) 孤儿记录（status=COMMITTED 但 voucher_id=None，模拟关联凭证已被删除）
    rec_orphan = InvoiceRecord(
        batch_id=batch.id,
        book_id=book.id,
        page_index=2,
        invoice_no="2441700000001111111003",
        issue_date=date(2026, 6, 9),
        invoice_type="INPUT",
        status="COMMITTED",
        voucher_id=None,
        payload={
            "meta": {
                "invoice_no": "2441700000001111111003",
                "issue_date": "2026-06-09",
                "seller_name": "孤儿测试供应商",
                "total_incl_tax": "500.00",
            },
            "lines": [{"name": "办公耗材", "display_name": "办公耗材"}],
        },
    )
    # 4) 待处理 + 已忽略 + 脏 payload
    rec_pending = InvoiceRecord(
        batch_id=batch.id,
        book_id=book.id,
        page_index=3,
        invoice_no="2441700000001111111004",
        issue_date=date(2026, 6, 10),
        invoice_type="INPUT",
        status="PENDING",
        voucher_id=None,
        payload={"meta": "不是对象", "lines": "不是数组"},
    )
    # 5) 无权账套的同税号发票（绝不能泄露）
    rec_hidden = InvoiceRecord(
        batch_id=hidden_batch.id,
        book_id=hidden.id,
        page_index=0,
        invoice_no="2441700000009999999001",
        issue_date=date(2026, 6, 4),
        invoice_type="INPUT",
        status="READY",
        voucher_id=None,
        payload={
            "meta": {
                "seller_name": "恒大物业服务有限公司",
                "seller_tax_id": "91440300MA5D11111X",
                "total_incl_tax": "12800.00",
            },
        },
    )
    db.add_all([rec_recorded, rec_ready, rec_orphan, rec_pending, rec_hidden])
    db.commit()

    # 1) 按 20 位发票号查已记账发票：返回完整记账信息与关联凭证 + 精查动作
    res_rec = call_tool("global_search", principal, query="2441700000001111111001", scopes=["invoices"])
    assert res_rec["invoice_total"] == 1
    inv = res_rec["invoices"][0]
    assert inv["recorded"] is True
    assert inv["status"] == "COMMITTED"
    assert inv["recording_status"] == "已记账"
    assert inv["voucher_id"] == v1.id
    assert inv["voucher_no"] == v1.voucher_no
    assert inv["voucher_date"] == "2026-06-15"
    assert inv["period_code"] == "2026-06"
    assert inv["buyer_name"] == "星悦商业管理有限公司"
    assert inv["seller_name"] == "恒大物业服务有限公司"
    assert inv["total_excl_tax"] == "12190.48"
    assert inv["total_tax"] == "609.52"
    assert inv["total_incl_tax"] == "12800.00"
    assert inv["items"] == ["房屋租赁费", "物业管理费"]
    assert inv["remark"] == "2号楼712室六月物业租金"
    assert inv["image_urls"] == []
    assert not any("image_urls" in n for n in res_rec["notes"])
    assert any(
        a["tool"] == "search_vouchers" and a["arguments"].get("voucher_ids") == [v1.id]
        for a in res_rec["actions"]
    )

    # 2) 按购方名 / 销方税号 / 规格 / 备注 / 开票人 / 来源文件名 / 批次文件名+关键词 / 金额 / 日期均能命中，且绝不泄露无权账套
    for probe in (
        "星悦商业管理 房屋租赁费",
        "91440300MA5D11111X",
        "91350500MA3422222Y",
        "2#712-A型",
        "六月物业租金",
        "陈开票",
        "恒大六月房租票",
        "六月物业费合集 恒大物业",
        "恒大物业 12800",
        "恒大物业 2026-06-04",
    ):
        hit = call_tool("global_search", principal, query=probe, scopes=["invoices"])
        assert [i["invoice_no"] for i in hit["invoices"]] == ["2441700000001111111001"], (probe, hit)

    # 单独按批次文件名检索命中该批次全部 4 张票，绝不带出无权账套的票
    hit_batch = call_tool("global_search", principal, query="六月物业费合集", scopes=["invoices"])
    assert hit_batch["invoice_total"] == 4
    assert all(i["book_id"] == book.id for i in hit_batch["invoices"])

    # 多词金额匹配保持数值精确：1280 绝不前缀命中 12800.00
    miss_prefix = call_tool("global_search", principal, query="恒大物业 1280", scopes=["invoices"])
    assert miss_prefix["invoice_total"] == 0

    # 3) 未记账发票（READY）明确反馈未记账
    res_ready = call_tool("global_search", principal, query="蓝海贸易", scopes=["invoices"])
    assert res_ready["invoice_total"] == 1
    inv_ready = res_ready["invoices"][0]
    assert inv_ready["recorded"] is False
    assert inv_ready["status"] == "READY"
    assert "未记账" in inv_ready["recording_status"]
    assert inv_ready["voucher_id"] is None
    assert inv_ready["voucher_no"] == ""
    assert inv_ready["voucher_date"] == ""
    assert inv_ready["period_code"] == ""

    # 4) 孤儿记录（status=COMMITTED 但 voucher_id=None）按 effective_status 反馈为未记账 READY
    res_orphan = call_tool("global_search", principal, query="孤儿测试供应商", scopes=["invoices"])
    assert res_orphan["invoice_total"] == 1
    inv_orphan = res_orphan["invoices"][0]
    assert inv_orphan["recorded"] is False
    assert inv_orphan["status"] == "READY"
    assert "未记账" in inv_orphan["recording_status"]

    # 5) 脏 payload 不炸查询，且按号码仍能定位并反馈 PENDING 未记账
    res_dirty = call_tool("global_search", principal, query="1111111004", scopes=["invoices"])
    assert res_dirty["invoice_total"] == 1
    inv_dirty = res_dirty["invoices"][0]
    assert inv_dirty["recorded"] is False
    assert inv_dirty["status"] == "PENDING"
    assert "未记账" in inv_dirty["recording_status"]


def test_global_search_invoice_image_urls_single_multipage_and_base(
    client, db, book, principal, tmp_path, monkeypatch,
):
    """发票原件图片链接：单页/分页票返回可真实访问的 AVIF URL，并正确应用 CDN / 站点根地址。"""
    import pathlib
    import shutil
    import pypdfium2 as pdfium
    from app.core.config import settings

    inv_dir = tmp_path / "invoices"
    inv_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "invoice_storage_dir", str(inv_dir))
    monkeypatch.setattr(settings, "print_asset_base", "")
    monkeypatch.setattr(settings, "mcp_review_base_url", "")

    fixture_a = pathlib.Path(__file__).resolve().parent / "fixtures" / "invoices" / "inv_a.pdf"
    fixture_b = pathlib.Path(__file__).resolve().parent / "fixtures" / "invoices" / "inv_b.pdf"
    shutil.copy(fixture_a, inv_dir / "batch_single.pdf")

    merged = pdfium.PdfDocument.new()
    src_b = pdfium.PdfDocument(str(fixture_b))
    try:
        merged.import_pages(src_b)
        merged.import_pages(src_b)
        merged.save(str(inv_dir / "batch_multi.pdf"))
    finally:
        merged.close()
        src_b.close()

    b_single = InvoiceBatch(
        book_id=book.id, filename="单页票.pdf", file_path="batch_single.pdf", status="PENDING", total=1,
    )
    b_multi = InvoiceBatch(
        book_id=book.id, filename="分页票.pdf", file_path="batch_multi.pdf", status="PENDING", total=1,
    )
    db.add_all([b_single, b_multi])
    db.flush()

    db.add_all([
        InvoiceRecord(
            batch_id=b_single.id,
            book_id=book.id,
            page_index=0,
            invoice_no="24417000000055550001",
            issue_date=date(2026, 7, 1),
            invoice_type="INPUT",
            status="READY",
            payload={
                "page_span": 1,
                "meta": {"seller_name": "单页图片供应商", "total_incl_tax": "320.00"},
                "lines": [{"display_name": "快递费"}],
            },
        ),
        InvoiceRecord(
            batch_id=b_multi.id,
            book_id=book.id,
            page_index=0,
            invoice_no="24417000000055550002",
            issue_date=date(2026, 7, 2),
            invoice_type="INPUT",
            status="READY",
            payload={
                "page_span": 2,
                "meta": {"seller_name": "分页图片供应商", "total_incl_tax": "980.00"},
                "lines": [{"display_name": "装修材料"}],
            },
        ),
    ])
    db.commit()

    # 1) 无前缀时返回相对路径，且该路径在应用内真实可取到 image/webp
    res_single = call_tool("global_search", principal, query="单页图片供应商", scopes=["invoices"])
    urls_single = res_single["invoices"][0]["image_urls"]
    assert len(urls_single) == 1
    assert urls_single[0].startswith(f"/api/print/invoices/{b_single.id}/0.")
    assert urls_single[0].endswith(".webp")
    # 不再对图片格式/发图方式做任何叮嘱：给了链接，agent 自己知道怎么用
    assert not any("image_urls" in n for n in res_single["notes"]), res_single["notes"]
    img_resp = client.get(urls_single[0])
    assert img_resp.status_code == 200, img_resp.text
    assert img_resp.headers["content-type"] == "image/webp"

    # 2) 分页票按页顺序返回 2 条 URL，且两页都能取到 200 WebP
    res_multi = call_tool("global_search", principal, query="分页图片供应商", scopes=["invoices"])
    inv_multi = res_multi["invoices"][0]
    assert inv_multi["page_span"] == 2
    assert len(inv_multi["image_urls"]) == 2
    assert f"/{b_multi.id}/0." in inv_multi["image_urls"][0]
    assert f"/{b_multi.id}/1." in inv_multi["image_urls"][1]
    for page_u in inv_multi["image_urls"]:
        r = client.get(page_u)
        assert r.status_code == 200, r.text
        assert r.headers["content-type"] == "image/webp"

    # 3) 配置 MCP_REVIEW_BASE_URL（未配 PRINT_ASSET_BASE）时自动拼出完整 HTTPS URL
    monkeypatch.setattr(settings, "mcp_review_base_url", "https://acct.xins.live")
    res_site = call_tool("global_search", principal, query="单页图片供应商", scopes=["invoices"])
    assert res_site["invoices"][0]["image_urls"][0].startswith(
        f"https://acct.xins.live/api/print/invoices/{b_single.id}/0."
    )

    # 4) 配置 PRINT_ASSET_BASE（CDN）时优先走 CDN 完整 URL
    monkeypatch.setattr(settings, "print_asset_base", "https://cdn.xins.live")
    res_cdn = call_tool("global_search", principal, query="单页图片供应商", scopes=["invoices"])
    assert res_cdn["invoices"][0]["image_urls"][0].startswith(
        f"https://cdn.xins.live/api/print/invoices/{b_single.id}/0."
    )


def test_mcp_output_has_no_archive_dimension(db, admin_user, principal):
    """**MCP 输出里不该再有「归档」这个维度**（领导要求：数据侧不做区分）。

    旧机制残留过三处：账套解析失败时的候选清单、list_books 的每一行、
    压缩后的汇总。三处现在都必须查不到归档标记 —— 归档只管界面显示。
    """
    from app.mcp.compact import _render_list_books
    from app.mcp.params import _book_label_row

    b = _new_book(db, admin_user, name="口径一致", archived=True)

    # 1) 候选清单（账套关键词多本匹配时的回执）
    label = _book_label_row(b)
    assert "archived" not in label
    assert label["id"] == b.id

    # 2) list_books 的每一行
    res = call_tool("list_books", principal)
    item = next(r for r in res["items"] if r["id"] == b.id)
    assert "archived" not in item
    assert "internal_group" not in item

    # 3) 压缩视图的汇总
    body, *_ = _render_list_books(res)
    assert "archived" not in body["summary"]
