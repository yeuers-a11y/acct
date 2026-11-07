import copy
import gzip
import json
import uuid
from pathlib import Path
import pytest
from sqlalchemy import text, select, tuple_
from app.models.base import Base
from app.backup.export import export_scope, read_snapshot, restore, ExportRefused, SCOPE_BOOK
from app.core.db import SessionLocal, engine
from app.plugins.installer import install
from app.plugins.manifest import table_prefix
from app.plugins.models import PluginRegistry
from tests.plugin_fixtures import plugin_env


def snapshot(plugin_env, admin_user, book, tmp_path):
    build, _ = plugin_env
    raw, manifest, _, _ = build(tables=True)
    install(raw, admin_user)
    name = table_prefix(manifest['id']) + 'items'
    with engine.begin() as conn:
        conn.execute(text(f'INSERT INTO "{name}" (book_id,label) VALUES (:book,:label)'), {'book': book.id, 'label': '保留的插件账套数据'})
    path = tmp_path / 'book.json.gz'
    with SessionLocal() as db:
        export_scope(db, scope=SCOPE_BOOK, book_id=book.id, book_label=book.name, out_path=path)
    return path, manifest, name


def test_v2_real_roundtrip_and_live_metadata_drift(plugin_env, admin_user, book, tmp_path):
    path, manifest, name = snapshot(plugin_env, admin_user, book, tmp_path)
    data = read_snapshot(path)
    assert data['header']['version'] == 2
    assert data['header']['plugins'][0]['id'] == manifest['id']
    assert data['tables'][name]['rows'][0]['label'] == '保留的插件账套数据'
    # 删除本账套归档中的全部行，再从完整 v2 快照恢复（其他账套保持不变）。
    with SessionLocal.begin() as db:
        db.execute(text(f'DELETE FROM "{name}"'))
        for table in reversed(Base.metadata.sorted_tables):
            payload = data["tables"].get(table.name)
            if not payload or not payload["rows"]:
                continue
            pk = list(table.primary_key.columns)
            values = [tuple(r[c.name] for c in pk) for r in payload["rows"]]
            db.execute(table.delete().where(tuple_(*pk).in_(values)))
    with SessionLocal.begin() as db:
        counts = restore(db, path)
        assert counts[name] == 1
    with engine.connect() as conn:
        assert conn.scalar(text(f'SELECT label FROM "{name}"')) == '保留的插件账套数据'
    with engine.begin() as conn:
        conn.execute(text(f'ALTER TABLE "{name}" ADD COLUMN drift TEXT'))
    # 一个插件的表漂移**不再让整轮备份失败**（分域隔离）：导出降级继续，
    # 归档头里留下这条漂移记录 —— 数据没有被静默省略，运维看得见少了谁。
    with SessionLocal() as db:
        export_scope(db, scope=SCOPE_BOOK, book_id=book.id, book_label=book.name, out_path=tmp_path / 'drift.gz')
    drift = read_snapshot(tmp_path / 'drift.gz')
    assert drift['header']['version'] == 2
    assert drift['header']['plugins'][0]['drifted'] is True
    assert drift['header']['plugins'][0]['error_code'] == 'TABLE_METADATA_MISMATCH'
    assert drift['header']['plugins'][0]['tables'] == []
    assert name not in drift['tables']
    # 但这份归档**不能恢复**：它缺了漂移插件的数据，写入前必须拒绝。
    with SessionLocal() as db, pytest.raises(ExportRefused, match="插件结构核验失败"):
        restore(db, tmp_path / 'drift.gz')


@pytest.mark.parametrize('mutation', ['digest', 'version', 'migration_head', 'unknown', 'metadata', 'scope', 'missing_table', 'v1'])
def test_restore_rejects_incompatible_plugins_before_any_write(plugin_env, admin_user, book, tmp_path, mutation):
    path, manifest, name = snapshot(plugin_env, admin_user, book, tmp_path)
    data = read_snapshot(path)
    if mutation in {'digest', 'version', 'migration_head'}:
        data['header']['plugins'][0][mutation] = 'wrong'
    elif mutation == 'unknown':
        data['header']['plugins'][0]['id'] = 'com.unknown.plugin'
    elif mutation == 'metadata':
        data['header']['plugins'][0]['tables'][0]['columns'][0]['nullable'] = True
    elif mutation == 'scope':
        data['tables'][name]['rows'][0]['book_id'] += 1
    elif mutation == 'missing_table':
        del data['tables'][name]
    else:
        data['header']['version'] = 1
    broken = tmp_path / 'broken.gz'
    with gzip.open(broken, 'wt', encoding='utf-8') as out:
        json.dump(data, out)
    with SessionLocal() as db, pytest.raises(ExportRefused):
        restore(db, broken)
    with engine.connect() as conn:
        assert conn.scalar(text(f'SELECT count(*) FROM "{name}"')) == 1


@pytest.mark.parametrize("missing", ["code", "installation"])
def test_restore_requires_matching_installed_code(plugin_env, admin_user, book, tmp_path, missing):
    from app.core.config import settings
    path, manifest, name = snapshot(plugin_env, admin_user, book, tmp_path)
    with SessionLocal.begin() as db:
        p = db.get(PluginRegistry, manifest["id"])
        if missing == "installation":
            from datetime import datetime, timezone
            p.deleted_at = datetime.now(timezone.utc)
        else:
            (Path(settings.plugin_root) / p.plugin_id / p.plugin_digest / "backend/main.py").unlink()
    with SessionLocal() as db, pytest.raises(ExportRefused, match="插件"):
        restore(db, path)
    with engine.connect() as conn:
        assert conn.scalar(text(f'SELECT count(*) FROM "{name}"')) == 1


def test_retained_backup_validation_never_allows_writes(plugin_env, admin_user, book, tmp_path):
    path, _, _ = snapshot(plugin_env, admin_user, book, tmp_path)
    with SessionLocal() as db, pytest.raises(ValueError, match="不能用于写入"):
        restore(db, path, _retained_backup_validation=True)


def test_global_reference_and_composite_book_fk_closure(plugin_env, admin_user, book, tmp_path):
    from app.plugins.security import verify_archive
    build, _ = plugin_env
    raw, manifest, _, _ = build(tables=True)
    pid, prefix = manifest['id'], table_prefix(manifest['id'])
    files = dict(verify_archive(raw).files)
    category, parent, child = [prefix + name for name in ['category', 'items', 'child']]
    files['migrations/versions/0001_items.py'] = f'''from alembic import op
import sqlalchemy as sa
revision = "0001_items"
down_revision = None
def upgrade():
    op.create_table("{category}", sa.Column("id", sa.Integer, primary_key=True), sa.Column("label", sa.String(32), nullable=False))
    op.create_table("{parent}", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("book_id", sa.Integer, sa.ForeignKey("book.id"), nullable=False),
        sa.Column("category_id", sa.Integer, sa.ForeignKey("{category}.id"), nullable=False),
        sa.UniqueConstraint("book_id", "id"))
    op.create_table("{child}", sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("book_id", sa.Integer, sa.ForeignKey("book.id"), nullable=False),
        sa.Column("parent_id", sa.Integer, nullable=False),
        sa.ForeignKeyConstraint(["book_id", "parent_id"], ["{parent}.book_id", "{parent}.id"]))
'''.encode()
    def metadata(doc):
        doc['permissions'] = ['plugin_data:rw']
        doc['tables'] = [{'name': category, 'scope': 'global', 'purpose': 'reference'},
                         {'name': parent, 'scope': 'book'}, {'name': child, 'scope': 'book'}]
    signed, _, _, _ = build(plugin_id=pid, files=files, edit=metadata)
    install(signed, admin_user)
    with engine.begin() as conn:
        conn.execute(text(f'INSERT INTO "{category}" VALUES (1, :label)'), {'label': '参考配置'})
        conn.execute(text(f'INSERT INTO "{parent}" VALUES (1, :id, 1)'), {'id': book.id})
        conn.execute(text(f'INSERT INTO "{child}" VALUES (1, :id, 1)'), {'id': book.id})
    out = tmp_path / 'closure.gz'
    with SessionLocal() as db:
        export_scope(db, scope=SCOPE_BOOK, book_id=book.id, book_label=book.name, out_path=out)
        assert restore(db, out, dry_run=True)[category] == 1
    original = read_snapshot(out)
    for missing in [category, parent]:
        broken = copy.deepcopy(original)
        broken['tables'][missing]['rows'] = []
        bad = tmp_path / f'missing-{missing}.gz'
        with gzip.open(bad, 'wt', encoding='utf-8') as handle:
            json.dump(broken, handle)
        with SessionLocal() as db, pytest.raises(ExportRefused, match='外键缺少父行'):
            restore(db, bad)
    with engine.connect() as conn:
        assert conn.scalar(text(f'SELECT count(*) FROM "{child}"')) == 1


# ------------------------------------------------------------ F58：插件 user / book 作用域隔离


def _install_user_scope_plugin(plugin_env, admin_user):
    """装一个同时有 user 作用域与 book 作用域表的插件。

    用 ``user`` 表（owner_user_id）模拟共享卡：它跨账套、归某个用户所有；
    ``book`` 表则是这本账自己的数据。两者的隔离正是 F58 要钉的东西。
    """
    build, _ = plugin_env
    pid = "com.test.userscope"
    prefix = table_prefix(pid)
    cards, members = prefix + "cards", prefix + "members"
    migration = f'''from alembic import op
import sqlalchemy as sa
revision = "0001_items"
down_revision = None

def upgrade():
    op.create_table("{cards}",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("owner_user_id", sa.Integer, nullable=True),
        sa.Column("label", sa.String(64), nullable=False, server_default=""))
    op.create_table("{members}",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("book_id", sa.Integer, sa.ForeignKey("book.id"), nullable=False),
        sa.Column("card_id", sa.Integer, nullable=False),
        sa.Column("label", sa.String(64), nullable=False, server_default=""))

def downgrade():
    op.drop_table("{members}")
    op.drop_table("{cards}")
'''.encode()
    files = {
        "backend/main.py": b'def register(registrar, ctx):\n    pass\n',
        "frontend/index.js": b'export default (host) => ({render: () => null});\n',
        "migrations/versions/0001_items.py": migration,
    }

    def metadata(doc):
        doc["permissions"] = ["plugin_data:rw"]
        doc["tables"] = [
            {"name": cards, "scope": "user", "purpose": "user_data"},
            {"name": members, "scope": "book"},
        ]

    raw, manifest, _, _ = build(plugin_id=pid, files=files, edit=metadata)
    install(raw, admin_user)
    return manifest, cards, members


def _two_users_two_books():
    """第二个用户 + 第二本账 —— 越界数据的来源。"""
    from app.models import Book, SysUser

    tag = uuid.uuid4().hex[:8]
    other_user = SysUser(username=f"other_{tag}", password_hash="",
                         real_name="其他用户", active=True, is_admin=False)
    other_book = Book(company_name=f"第二公司{tag}", name=f"第二账套{tag}",
                      start_year=2026, start_month=1)
    with SessionLocal() as db:
        db.add_all([other_user, other_book])
        db.commit()
        db.refresh(other_user)
        db.refresh(other_book)
        return other_user, other_book


def test_book_archive_excludes_user_scope_tables(plugin_env, admin_user, book, tmp_path):
    """F58：账套归档不得带 user 作用域表，系统归档才收。

    共享卡这类「某个用户跨账套的私有数据」整表塞进每本账的归档，就是
    把所有用户、所有账套的卡记录越界带走。账套归档只留 book 作用域表；
    系统级归档才包含全部 user 行。恢复账套归档时也不能缺 book 表。
    """
    from app.backup.export import export_system

    _, cards, members = _install_user_scope_plugin(plugin_env, admin_user)
    other_user, other_book = _two_users_two_books()
    with engine.begin() as conn:
        conn.execute(text(
            f'INSERT INTO "{cards}" (id, owner_user_id, label) VALUES '
            '(1, :u1, :l1), (2, :u2, :l2)'),
            {"u1": admin_user.id, "l1": "本用户卡", "u2": other_user.id, "l2": "他人卡"})
        conn.execute(text(
            f'INSERT INTO "{members}" (id, book_id, card_id, label) VALUES '
            '(1, :b1, 1, :l1), (2, :b2, 1, :l2)'),
            {"b1": book.id, "l1": "本账成员", "b2": other_book.id, "l2": "他账成员"})

    path = tmp_path / "book.gz"
    with SessionLocal() as db:
        export_scope(db, scope=SCOPE_BOOK, book_id=book.id,
                     book_label=book.name, out_path=path)
    data = read_snapshot(path)
    assert cards not in data["tables"], "用户作用域表被带进了账套归档"
    assert {row["book_id"] for row in data["tables"][members]["rows"]} == {book.id}

    sys_path = tmp_path / "system.gz"
    with SessionLocal() as db:
        export_system(db, sys_path)
    sysdata = read_snapshot(sys_path)
    assert {row["owner_user_id"] for row in sysdata["tables"][cards]["rows"]} == {
        admin_user.id, other_user.id}
    assert sysdata["tables"][members]["rows"] == [], "系统归档不该带账套插件行"

    # 删掉本账套后，账套归档仍然能恢复 book 作用域数据（cards 本来就不该在这里）。
    with engine.begin() as conn:
        conn.execute(text(f'DELETE FROM "{members}" WHERE book_id = :b'),
                     {"b": book.id})
        conn.execute(text("DELETE FROM audit_log WHERE book_id = :i"), {"i": book.id})
        conn.execute(text("DELETE FROM book WHERE id = :i"), {"i": book.id})
    with SessionLocal() as db:
        counts = restore(db, path)
        db.commit()
    assert counts[members] == 1
    with engine.connect() as conn:
        assert conn.scalar(text(
            f'SELECT label FROM "{members}" WHERE book_id = :b'),
            {"b": book.id}) == "本账成员"
        assert conn.scalar(text(f'SELECT count(*) FROM "{cards}"')) == 2


def test_restore_rejects_user_scope_rows_injected_into_a_book_archive(
        plugin_env, admin_user, book, tmp_path):
    """F58：恶意账套归档塞进 user 作用域行 → 整份拒绝，一行都不写。

    「跳过这几行让恢复成功」不行：无法确认归属的数据不该被灌进任何库。
    """
    _, cards, members = _install_user_scope_plugin(plugin_env, admin_user)
    other_user, _ = _two_users_two_books()
    with engine.begin() as conn:
        conn.execute(text(
            f'INSERT INTO "{cards}" (id, owner_user_id, label) VALUES (1, :u, :l)'),
            {"u": admin_user.id, "l": "本用户卡"})
        conn.execute(text(
            f'INSERT INTO "{members}" (id, book_id, card_id, label) VALUES (1, :b, 1, :l)'),
            {"b": book.id, "l": "本账成员"})

    path = tmp_path / "book.gz"
    with SessionLocal() as db:
        export_scope(db, scope=SCOPE_BOOK, book_id=book.id,
                     book_label=book.name, out_path=path)
    data = read_snapshot(path)
    meta = next(t for t in data["header"]["plugins"][0]["tables"] if t["name"] == cards)
    row = {c["name"]: None for c in meta["columns"]}
    row.update({"id": 99, "owner_user_id": other_user.id, "label": "越界卡"})
    data["tables"][cards] = {"columns": [c["name"] for c in meta["columns"]],
                             "rows": [row]}
    bad = tmp_path / "bad.gz"
    with gzip.open(bad, "wt", encoding="utf-8") as handle:
        json.dump(data, handle)

    with SessionLocal() as db, pytest.raises(ExportRefused, match="用户作用域"):
        restore(db, bad)
    with engine.connect() as conn:
        assert conn.scalar(text(f'SELECT count(*) FROM "{cards}"')) == 1
        assert conn.scalar(text(f'SELECT count(*) FROM "{members}"')) == 1
