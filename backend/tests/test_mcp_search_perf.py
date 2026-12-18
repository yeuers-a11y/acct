"""MCP 全局搜索与科目目录性能优化测试（迁移 0072 + data_version 缓存 + 单次投影 + sargable 日期）。

覆盖：
1. ``subject.full_path`` 触发器：新增、祖先改名级联、换父级级联、手工篡改自愈；
2. ``pg_trgm`` GIN 索引存在性及规划器可用性验证；
3. ``get_subject_catalogs`` 按 ``book.data_version`` 强一致缓存（热命中零 subject SQL、写后立即可见）；
4. ``build_subject_paths`` 直读 ``full_path`` 零 SQL；
5. ``global_search`` 科目搜索「最新年优先 + 历史年 0 命中回退」；
6. ``global_search`` 凭证单次投影与 ``_VOUCHER_IN_MEMORY_CAP`` 溢出回退等价性；
7. 银行流水 / 共享卡 / 发票按 ``year`` 筛选不再出现 ``EXTRACT(year ...)``（改为可走索引区间）。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine, event, select, text

from app.accounting.periods import create_periods, ensure_periods
from app.accounting.years import copy_chart, ensure_book_year
from app.core.db import engine as app_engine
from app.ledger.cache import cache_for, clear_all
from app.mcp.caliber import build_subject_paths
from app.models import Book, Subject, UserBook
from app.seed.chart_of_accounts import install_chart
from tests.conftest import TEST_DB_URL, build_voucher_factory
from tests.mcp_helpers import call_tool, call_tool_expect_error, make_principal


@pytest.fixture
def principal(db, admin_user):
    return make_principal(user_id=admin_user.id, username=admin_user.username)


def _add_child(db, *, book_id: int, year: int, parent: Subject, code: str, name: str, is_leaf: bool = True) -> Subject:
    if parent.is_leaf:
        parent.is_leaf = False
        db.flush()
    s = Subject(
        book_id=book_id,
        year=year,
        code=code,
        name=name,
        parent_id=parent.id,
        level=parent.level + 1,
        category=parent.category,
        direction=parent.direction,
        is_leaf=is_leaf,
        active=True,
    )
    db.add(s)
    db.flush()
    return s


def _make_book(db, admin_user, *, start_year: int = 2025) -> Book:
    tag = uuid.uuid4().hex[:6]
    b = Book(
        company_name=f"性能优化测试公司{tag}",
        name=f"性能账{tag}",
        start_year=start_year,
        start_month=1,
    )
    db.add(b)
    db.flush()
    create_periods(db, b)
    install_chart(db, b.id)
    by = ensure_book_year(db, b, start_year)
    by.init_subjects_at = datetime.now(timezone.utc)
    by.init_subjects_source = "CHART"
    db.add(UserBook(user_id=admin_user.id, book_id=b.id, role="OWNER"))
    db.flush()
    return b


def test_subject_full_path_触发器全链路维护(db, admin_user):
    """新增、改名级联、改父级级联、手工篡改自愈均由触发器自动保持 full_path 一致。"""
    b = _make_book(db, admin_user, start_year=2026)
    s_2202 = db.scalar(
        select(Subject).where(Subject.book_id == b.id, Subject.year == 2026, Subject.code == "2202")
    )
    s_2202.name = "应付账款押金"
    db.flush()

    b1 = _add_child(db, book_id=b.id, year=2026, parent=s_2202, code="220201", name="云座1号", is_leaf=False)
    b2 = _add_child(db, book_id=b.id, year=2026, parent=s_2202, code="220204", name="云座2号", is_leaf=False)
    f7 = _add_child(db, book_id=b.id, year=2026, parent=b2, code="22020408", name="7层", is_leaf=False)
    r712 = _add_child(db, book_id=b.id, year=2026, parent=f7, code="220204080012", name="712", is_leaf=True)
    db.commit()

    db.refresh(r712)
    db.refresh(f7)
    assert f7.full_path == "应付账款押金 › 云座2号 › 7层"
    assert r712.full_path == "应付账款押金 › 云座2号 › 7层 › 712"

    # 1) 祖先改名：级联刷新所有子孙 full_path
    b2.name = "云座二期"
    db.commit()
    db.expire_all()
    assert db.get(Subject, b2.id).full_path == "应付账款押金 › 云座二期"
    assert db.get(Subject, f7.id).full_path == "应付账款押金 › 云座二期 › 7层"
    assert db.get(Subject, r712.id).full_path == "应付账款押金 › 云座二期 › 7层 › 712"

    # 2) 子树换父级：级联刷新该子树及全部后代
    f7_row = db.get(Subject, f7.id)
    f7_row.parent_id = b1.id
    db.commit()
    db.expire_all()
    assert db.get(Subject, f7.id).full_path == "应付账款押金 › 云座1号 › 7层"
    assert db.get(Subject, r712.id).full_path == "应付账款押金 › 云座1号 › 7层 › 712"

    # 3) 绕过 ORM 直接篡改 full_path：触发器当场自愈
    db.execute(text("UPDATE subject SET full_path = '伪造路径' WHERE id = :id"), {"id": r712.id})
    db.commit()
    db.expire_all()
    assert db.get(Subject, r712.id).full_path == "应付账款押金 › 云座1号 › 7层 › 712"


def test_any_keyword不按词元重复扫描科目表(db, book, principal):
    """跨词元展开科目应复用本次请求已加载的科目表，而不是每个词元重查一次。"""
    def subject_queries(any_keyword: str) -> list[str]:
        captured: list[str] = []

        def on_sql(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
            if "FROM subject" in statement:
                captured.append(statement)

        event.listen(app_engine, "before_cursor_execute", on_sql)
        try:
            call_tool(
                "search_vouchers", principal, book_id=book.id,
                year=book.start_year, any_keyword=any_keyword,
            )
        finally:
            event.remove(app_engine, "before_cursor_execute", on_sql)
        return captured

    two_tokens = subject_queries("水电 租赁")
    four_tokens = subject_queries("水电 租赁 交通 通讯")

    assert len(four_tokens) == len(two_tokens), (two_tokens, four_tokens)
    assert len(four_tokens) <= 2, four_tokens


def test_pg_trgm_GIN索引已就位且规划器可命中(db):
    """0072 创建的 7 条 pg_trgm GIN 索引全部到位，且 ILIKE '%...%' 规划器可走索引。"""
    expected = {
        "ix_subject_full_path_trgm",
        "ix_subject_code_trgm",
        "ix_entry_summary_trgm",
        "ix_bank_stmt_row_summary_trgm",
        "ix_bank_stmt_row_cp_name_trgm",
        "ix_sharedcard_row_summary_trgm",
        "ix_sharedcard_row_cp_name_trgm",
    }
    existing = set(
        db.scalars(
            text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
        ).all()
    )
    assert expected.issubset(existing), f"缺少 GIN 索引：{expected - existing}"

    # 关闭 seqscan 验证规划器能对中文三元组 ILIKE 选用 GIN 索引
    db.execute(text("SET LOCAL enable_seqscan = off"))
    plan_subj = "\n".join(
        db.scalars(text("EXPLAIN SELECT id FROM subject WHERE full_path ILIKE '%黄晓楠%'")).all()
    )
    plan_entry = "\n".join(
        db.scalars(text("EXPLAIN SELECT id FROM entry WHERE summary ILIKE '%黄晓楠%'")).all()
    )
    assert "ix_subject_full_path_trgm" in plan_subj, plan_subj
    assert "ix_entry_summary_trgm" in plan_entry, plan_entry


def test_subject_catalog_按data_version强一致缓存与零SQL命中(db, admin_user, principal):
    """热缓存下 find_subjects 不再查 subject 表；科目改名顶起 data_version 后下一次调用立即可见。"""
    clear_all()
    b = _make_book(db, admin_user, start_year=2026)
    s_2202 = db.scalar(
        select(Subject).where(Subject.book_id == b.id, Subject.year == 2026, Subject.code == "2202")
    )
    child = _add_child(db, book_id=b.id, year=2026, parent=s_2202, code="220299", name="缓存探针旧名", is_leaf=True)
    db.commit()
    # SessionLocal 关闭了 expire_on_commit，这里先 expire 模拟真实查询会话从库加载的行
    db.expire_all()

    # build_subject_paths 直读 full_path，零 SQL
    sqls: list[str] = []

    def _on_sql(_conn, _cursor, statement, *_args):
        sqls.append(statement)

    event.listen(app_engine, "before_cursor_execute", _on_sql)
    try:
        loaded = db.get(Subject, child.id)
        sqls.clear()
        pmap = build_subject_paths(db, [loaded])
        assert pmap[child.id].endswith(" › 缓存探针旧名")
        assert sqls == [], f"full_path 已持久化，build_subject_paths 不应发 SQL：{sqls}"

        # 第一次 find_subjects：冷加载填充缓存
        r1 = call_tool("find_subjects", principal, book_id=b.id, year=2026, keyword="缓存探针旧名")
        assert r1["total"] == 1
        assert r1["items"][0]["path"].endswith(" › 缓存探针旧名")

        cat_cache = cache_for("mcp_subject_catalog")
        hits_before = cat_cache.stats()["hits"]

        # 第二次 find_subjects：命中缓存，期间不应再发任何 FROM subject 查询
        sqls.clear()
        r2 = call_tool("find_subjects", principal, book_id=b.id, year=2026, keyword="缓存探针旧名")
        assert r2["total"] == 1
        assert cat_cache.stats()["hits"] > hits_before
        subj_sqls = [q for q in sqls if "FROM subject" in q or "from subject" in q.lower()]
        assert not subj_sqls, f"热缓存命中不应再扫 subject 表：{subj_sqls}"
    finally:
        event.remove(app_engine, "before_cursor_execute", _on_sql)

    # 改名触发 book.data_version +1 → 下一次调用立即失效重装并看到新名
    child_row = db.get(Subject, child.id)
    child_row.name = "缓存探针新名"
    db.commit()

    r3_old = call_tool("find_subjects", principal, book_id=b.id, year=2026, keyword="缓存探针旧名")
    assert r3_old["total"] == 0
    r3_new = call_tool("find_subjects", principal, book_id=b.id, year=2026, keyword="缓存探针新名")
    assert r3_new["total"] == 1
    assert r3_new["items"][0]["path"].endswith(" › 缓存探针新名")


def test_global_search_科目最新年优先与历史年回退_及凭证溢出回退等价(db, admin_user, principal, monkeypatch):
    """验证最新年优先去重、历史独有科目自动回退、凭证溢出分支等价、以及无 EXTRACT(year)。"""
    from app.mcp.tools import search as search_mod

    clear_all()
    b = _make_book(db, admin_user, start_year=2025)
    s_2202_25 = db.scalar(
        select(Subject).where(Subject.book_id == b.id, Subject.year == 2025, Subject.code == "2202")
    )
    _add_child(db, book_id=b.id, year=2025, parent=s_2202_25, code="220288", name="跨年共用押金户", is_leaf=True)
    hist_only = _add_child(db, book_id=b.id, year=2025, parent=s_2202_25, code="220297", name="二零二五独有老科目", is_leaf=True)
    db.commit()

    # 复制到 2026，并在 2026 删掉「二零二五独有老科目」
    ensure_periods(db, b, 2026)
    copy_chart(db, b.id, 2025, 2026)
    db.flush()
    s_del = db.scalar(
        select(Subject).where(Subject.book_id == b.id, Subject.year == 2026, Subject.code == hist_only.code)
    )
    if s_del is not None:
        db.delete(s_del)
    db.commit()

    # 1) 两年度都有「跨年共用押金户」时，不传 year 只返回最新年度（2026），不重复塞历史副本
    gs_cur = call_tool("global_search", principal, query="跨年共用押金户", book_id=b.id, scopes=["subjects"])
    assert gs_cur["subject_total"] == 1
    assert gs_cur["subjects"][0]["year"] == 2026

    # 2) 仅 2025 存在的老科目：依然能搜到
    gs_hist = call_tool("global_search", principal, query="二零二五独有老科目", book_id=b.id, scopes=["subjects"])
    assert gs_hist["subject_total"] == 1
    assert gs_hist["subjects"][0]["year"] == 2025
    assert gs_hist["subjects"][0]["code"] == "220297"

    # 2.5) 多账套跨年度回归：A 账 2026 有同名科目、B 账仅 2025 有（2026 已删）时，
    #      不传 book_id 与 year 必须同时返回 A(2026) 与 B(2025)，绝不因 A 命中而静默丢弃 B！
    b2 = _make_book(db, admin_user, start_year=2025)
    s_b2_25 = db.scalar(
        select(Subject).where(Subject.book_id == b2.id, Subject.year == 2025, Subject.code == "2202")
    )
    _add_child(db, book_id=b2.id, year=2025, parent=s_b2_25, code="220288", name="跨年共用押金户", is_leaf=True)
    db.commit()
    ensure_periods(db, b2, 2026)
    copy_chart(db, b2.id, 2025, 2026)
    db.flush()
    s_b2_del = db.scalar(
        select(Subject).where(Subject.book_id == b2.id, Subject.year == 2026, Subject.code == "220288")
    )
    if s_b2_del is not None:
        db.delete(s_b2_del)
    db.commit()

    gs_multi = call_tool("global_search", principal, query="跨年共用押金户", scopes=["subjects"])
    multi_pairs = {(s["book_id"], s["year"]) for s in gs_multi["subjects"]}
    assert (b.id, 2026) in multi_pairs
    assert (b2.id, 2025) in multi_pairs
    assert (b.id, 2025) not in multi_pairs  # A 账 2025 副本已被 (book_id, code) 去重

    # 3) 凭证单次投影 vs 溢出采样分支：voucher_total / book_hits / vouchers 逐字一致，
    #    且溢出采样时在 notes 与 next_steps 显式标注采样口径（绝不把采样数伪装成精确值）
    make_v = build_voucher_factory(db, b, admin_user)
    make_v("2025-06-01", dr=[("1001", "100.00", "溢出校验单A")], cr=[("220288", "100.00", "溢出校验单A")], posted=True)
    make_v("2026-03-01", dr=[("1001", "200.00", "溢出校验单B")], cr=[("220288", "200.00", "溢出校验单B")], posted=True)

    normal = call_tool("global_search", principal, query="溢出校验单", book_id=b.id, scopes=["vouchers"])
    assert normal["voucher_total"] == 2
    assert len(normal["book_hits"]) == 2
    assert not any("采样统计" in n for n in normal["notes"])

    monkeypatch.setattr(search_mod, "_VOUCHER_IN_MEMORY_CAP", 1)
    overflow = call_tool("global_search", principal, query="溢出校验单", book_id=b.id, scopes=["vouchers"])
    assert overflow["voucher_total"] == normal["voucher_total"]
    assert overflow["book_hits"] == normal["book_hits"]
    assert [v["voucher_id"] for v in overflow["vouchers"]] == [v["voucher_id"] for v in normal["vouchers"]]
    assert any("采样统计" in n for n in overflow["notes"])
    assert any("采样凭证中命中" in s for s in overflow["next_steps"])
    monkeypatch.undo()

    # 3.5) 宽科目子句超过 _CLAUSE_SUBJECT_ENUM_CAP 时，走主键关联 Subject.full_path 路径与常规路径完全等价
    normal_by_subj = call_tool("global_search", principal, query="跨年共用押金户 溢出校验单", book_id=b.id, scopes=["vouchers"])
    assert normal_by_subj["voucher_total"] == 2
    monkeypatch.setattr(search_mod, "_CLAUSE_SUBJECT_ENUM_CAP", 0)
    wide_by_subj = call_tool("global_search", principal, query="跨年共用押金户 溢出校验单", book_id=b.id, scopes=["vouchers"])
    assert wide_by_subj["voucher_total"] == normal_by_subj["voucher_total"]
    assert wide_by_subj["touched_subjects"] == normal_by_subj["touched_subjects"]
    monkeypatch.undo()

    # 4) bank / invoices 按 year 筛选必须使用可走索引的日期区间，不得出现 EXTRACT(year
    sqls: list[str] = []

    def _on_sql(_conn, _cursor, statement, *_args):
        sqls.append(statement)

    event.listen(app_engine, "before_cursor_execute", _on_sql)
    try:
        call_tool(
            "global_search", principal,
            query="不存在的测试串XYZ", book_id=b.id, year=2026, scopes=["bank", "invoices"],
        )
    finally:
        event.remove(app_engine, "before_cursor_execute", _on_sql)
    assert not any("extract(year" in q.lower() for q in sqls), (
        f"按 year 过滤仍在使用破坏索引的 EXTRACT(year)：{[q for q in sqls if 'extract(year' in q.lower()]}"
    )

    # 5) 越界 year（如 20261 或 0）必须返回结构化 bad_request，不能漏到 date() 抛 ValueError
    for bad_year in (20261, 0):
        err = call_tool_expect_error(
            "global_search", principal,
            query="溢出校验单", book_id=b.id, year=bad_year,
        )
        assert err.code == "bad_request"
        assert "会计年度" in err.message
        assert "1900" in err.message and "9999" in err.message


def test_migration_0072_降级并重升回填完整():
    """验证 0072 downgrade 干净卸载列/触发器/索引，重新 upgrade 能正确回填存量科目 full_path。"""
    from alembic import command
    from app.core.schema_version import _config

    name = "scratch_m0072"
    with app_engine.begin() as conn:
        conn.exec_driver_sql(f"DROP SCHEMA IF EXISTS {name} CASCADE")
        conn.exec_driver_sql(f"CREATE SCHEMA {name}")
    eng = create_engine(TEST_DB_URL, connect_args={"options": f"-c search_path={name}"})
    try:
        cfg = _config()
        with eng.connect() as conn:
            cfg.attributes["connection"] = conn
            with conn.begin():
                command.upgrade(cfg, "0071_book_accounting_notes")
        # 在 0071 状态下写入两级科目
        with eng.begin() as conn:
            conn.execute(text("""
                INSERT INTO book (id, company_name, name, aliases, accounting_notes,
                                  start_year, start_month, subject_code_rule, status,
                                  data_version, openings_version, created_at, updated_at)
                VALUES (1, '测试公司', '测试账', '', '', 2026, 1, '4-2-2-2', 'ACTIVE', 0, 0, now(), now())
            """))
            conn.execute(text("""
                INSERT INTO book_year (book_id, year, subject_code_rule, created_at, updated_at)
                VALUES (1, 2026, '4-2-2-2', now(), now())
            """))
            conn.execute(text("""
                INSERT INTO subject (id, book_id, year, code, name, parent_id, level,
                                     category, direction, is_leaf, carry_forward,
                                     qty_calc, aux_calc, fx_calc, sort_no, active,
                                     ext_attrs, created_at, updated_at)
                VALUES
                    (10, 1, 2026, '2202', '应付账款押金', NULL, 1, 'LIABILITY', 'CREDIT', false,
                     false, false, false, false, 0, true, '{}'::jsonb, now(), now()),
                    (11, 1, 2026, '220201', '云座2号', 10, 2, 'LIABILITY', 'CREDIT', true,
                     false, false, false, false, 0, true, '{}'::jsonb, now(), now())
            """))

        # 升到 0072 → 回填 full_path 并装触发器
        with eng.connect() as conn:
            cfg.attributes["connection"] = conn
            with conn.begin():
                command.upgrade(cfg, "0072_subject_full_path_trgm")
        with eng.connect() as conn:
            p11 = conn.scalar(text("SELECT full_path FROM subject WHERE id = 11"))
            assert p11 == "应付账款押金 › 云座2号"

        # 降回 0071 → full_path 列消失
        with eng.connect() as conn:
            cfg.attributes["connection"] = conn
            with conn.begin():
                command.downgrade(cfg, "0071_book_accounting_notes")
        with eng.connect() as conn:
            has_col = conn.scalar(text("""
                SELECT 1 FROM pg_attribute
                WHERE attrelid = to_regclass('subject')
                  AND attname = 'full_path'
                  AND NOT attisdropped
            """))
            assert has_col is None

        # 再次升回 0072 → 幂等恢复
        with eng.connect() as conn:
            cfg.attributes["connection"] = conn
            with conn.begin():
                command.upgrade(cfg, "0072_subject_full_path_trgm")
        with eng.connect() as conn:
            assert conn.scalar(text("SELECT full_path FROM subject WHERE id = 11")) == "应付账款押金 › 云座2号"
    finally:
        eng.dispose()
        with app_engine.begin() as conn:
            conn.exec_driver_sql(f"DROP SCHEMA IF EXISTS {name} CASCADE")
