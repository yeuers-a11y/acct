"""独立事务迁移与存量库 metadata 核对；启动只使用 read_head/read_version。"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path
from sqlalchemy import inspect, text
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.script import ScriptDirectory
from app.plugins.errors import PluginError
from app.plugins.manifest import table_prefix, version_table
from app.plugins.sandbox import sandboxed_module_loader


def read_head(directory: Path) -> str:
    """读取 revision 常量，不 import/执行迁移文件。首版只支持线性单 head。"""
    revisions, parents = {}, set()
    for path in sorted((directory / "migrations" / "versions").glob("*.py")):
        values = {}
        try:
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                            values[target.id] = ast.literal_eval(node.value)
            rev, parent = values["revision"], values.get("down_revision")
            if not isinstance(rev, str) or not 1 <= len(rev) <= 64 or rev in revisions or (parent is not None and not isinstance(parent, str)):
                raise ValueError
            revisions[rev] = parent
            if parent:
                parents.add(parent)
        except (KeyError, TypeError, ValueError, SyntaxError) as exc:
            raise PluginError("INVALID_MIGRATION", "插件迁移必须使用唯一、线性的 revision 常量") from exc
    if not revisions:
        return ""
    heads = set(revisions) - parents
    if len(heads) != 1 or not parents <= set(revisions) or sum(p is None for p in revisions.values()) != 1:
        raise PluginError("INVALID_MIGRATION", "插件迁移必须具有单一完整 revision 链")
    head = next(iter(heads))
    visited, current = set(), head
    while current is not None:
        if current in visited:
            raise PluginError("INVALID_MIGRATION", "插件迁移存在循环")
        visited.add(current)
        current = revisions[current]
    if visited != set(revisions):
        raise PluginError("INVALID_MIGRATION", "插件迁移存在不可达 revision")
    return head


def read_version(conn, plugin_id: str) -> str:
    name = version_table(plugin_id)
    if not inspect(conn).has_table(name, schema="public"):
        return ""
    rows = conn.execute(text(f'SELECT version_num FROM public."{name}"')).scalars().all()
    if len(rows) != 1:
        raise PluginError("MIGRATION_PENDING", "插件迁移版本未就绪", 503)
    return rows[0]


def _json(value):
    return json.loads(json.dumps(value, default=str))


def describe_table(conn, name: str, scope: str) -> dict:
    i = inspect(conn)
    columns = [{"name": c["name"], "type": str(c["type"].compile(dialect=conn.dialect)),
                "nullable": c["nullable"], "default": c.get("default"),
                "identity": c.get("identity"), "computed": c.get("computed")}
               for c in i.get_columns(name, schema="public")]
    fks = [{"name": f["name"], "columns": f["constrained_columns"],
            "schema": f.get("referred_schema") or "public", "table": f["referred_table"],
            "target_columns": f["referred_columns"], "options": f.get("options", {})}
           for f in i.get_foreign_keys(name, schema="public")]
    triggers = conn.execute(text("""SELECT t.tgname AS name, pg_get_triggerdef(t.oid) AS definition,
        pg_get_functiondef(t.tgfoid) AS function, pn.nspname AS function_schema,
        p.proname AS function_name, p.prosecdef AS security_definer, p.prosrc AS source FROM pg_trigger t
        JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_namespace pn ON pn.oid=p.pronamespace
        JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='public' AND c.relname=:name AND NOT t.tgisinternal ORDER BY t.tgname"""), {"name": name}).mappings().all()
    return _json({"schema": "public", "name": name, "scope": scope, "columns": columns,
                  "primary_key": i.get_pk_constraint(name, schema="public"),
                  "foreign_keys": sorted(fks, key=lambda f: f["name"] or ""),
                  "checks": sorted(i.get_check_constraints(name, schema="public"), key=lambda c: c["name"] or ""),
                  "unique": sorted(i.get_unique_constraints(name, schema="public"), key=lambda c: c["name"] or ""),
                  "indexes": sorted(i.get_indexes(name, schema="public"), key=lambda c: c["name"] or ""),
                  "triggers": [dict(t) for t in triggers]})


def validate_tables(conn, manifest: dict, *, expected=None) -> list[dict]:
    pid = manifest["id"]
    declarations = {t["name"]: t for t in manifest.get("tables", [])}
    names = set(inspect(conn).get_table_names(schema="public"))
    actual = {n for n in names if n.startswith(table_prefix(pid))}
    if actual != set(declarations):
        raise PluginError("TABLE_METADATA_MISMATCH", "插件实际表集合与声明不一致")
    result = []
    for name, decl in sorted(declarations.items()):
        meta = describe_table(conn, name, decl["scope"])
        if not meta["primary_key"]["constrained_columns"]:
            raise PluginError("INVALID_TABLE_SCOPE", "插件表必须具有主键")
        for trigger in meta["triggers"]:
            if trigger["function_schema"] != "public" or not trigger["function_name"].startswith(table_prefix(pid)) or trigger["security_definer"]:
                raise PluginError("INVALID_PLUGIN_TRIGGER", "触发器函数必须为 public 下的插件私有 SECURITY INVOKER 函数")
            if re.search(r"\b(?:insert|update|delete|select|execute|perform|create|alter|drop|truncate|copy|call)\b", trigger["source"], re.I):
                raise PluginError("INVALID_PLUGIN_TRIGGER", "首版触发器仅允许修改 NEW 行，不能执行 SQL 或调用其他过程")
        cols = {c["name"]: c for c in meta["columns"]}
        # 插件自有表**不许有二进制列**（BYTEA，含 BYTEA[] 这类数组形态）。
        #
        # 为什么在这里挡：插件表的值会原样经 ``ctx.data.read`` / ``data.insert``
        # 回到插件手里，而插件后端将来要搬到独立进程（§7 第 6 步第 48 项）——
        # 那条路上**返回值必须能序列化**。表的结构是**插件自己定的**，宿主在
        # 编译期无从知道哪张表有这类列，于是「返回值能不能序列化」这件事
        # 只能靠一条结构性保证，不能靠登记表的自觉。
        #
        # 实测过（2026-10-25）：没有这道闸时，声明 ``sa.LargeBinary`` 列的
        # 插件表会被照常接受，``validate_tables`` 登记到的列类型里就有 BYTEA，
        # 而 ``ctx.data.read`` 随后就能把 bytes 交给插件。
        #
        # 插件要存文件，宿主已经给了正规通道：``ctx.imports``（带容量闸、
        # 内容去重、留存期、备份）。往自有表里塞字节是绕过那条通道，而且
        # 不受它的容量闸管 —— 插件表可以一直长，宿主管不着。
        for column in meta["columns"]:
            if "BYTEA" in column["type"]:
                raise PluginError("INVALID_TABLE_COLUMN",
                                  "插件表不得声明二进制列（%s），文件请走导入批次通道" % column["name"])
        if decl["scope"] == "book" and ("book_id" not in cols or cols["book_id"]["nullable"] or cols["book_id"]["type"] not in {"INTEGER", "BIGINT"}):
            raise PluginError("INVALID_TABLE_SCOPE", "账套插件表必须包含非空整数 book_id")
        # **用户作用域表**（scope=user）：一行属于**某个用户**，不属于任何账套。
        #
        # 为什么要有这一档：全局表（scope=global）是「公司层面的配置」，写入
        # 要管理员；账套表（scope=book）跟着账套走。但有一类东西两头都不是 ——
        # 比如「共享卡」：它横跨好几本账，却是**某个用户自己建的**，别的用户
        # 不该看见也不该改。塞进全局表就得由插件自己在每次读写时过滤（插件
        # 里的过滤不是安全边界）；塞进账套表就得硬绑到某一本账上。
        #
        # 所以第三档的规矩与账套表对称：**归属列由宿主钉死**（写入时盖上
        # 当前用户、读取时按当前用户过滤），插件既不能指定集合，也不能改写它。
        #
        # **为什么这一列允许为空**：它是**迁移后、宿主认领前**的合法中间状态
        # —— 插件迁移那一档没有执行 SQL 的能力，回填由宿主在同一个事务里做
        # （见 :func:`_backfill_user_scope`）。空着的行对**谁**都不可见（读的时候
        # 按 ``owner_user_id == 当前用户`` 过滤，NULL 匹配不上任何人），所以它
        # 是「没有主人」，不是「人人可见」。
        if decl["scope"] == "user" and ("owner_user_id" not in cols or cols["owner_user_id"]["type"] not in {"INTEGER", "BIGINT"}):
            raise PluginError("INVALID_TABLE_SCOPE", "用户作用域插件表必须包含整数 owner_user_id")
        if decl["scope"] in ("global", "user") and "book_id" in cols:
            raise PluginError("INVALID_TABLE_SCOPE", "全局与用户作用域表不得含账套业务数据")
        has_book_fk = False
        for fk in meta["foreign_keys"]:
            if fk["schema"] != "public":
                raise PluginError("INVALID_TABLE_FK", "插件外键不得跨 schema")
            if fk["table"] == "book" and decl["scope"] == "book" and fk["columns"] == ["book_id"] and fk["target_columns"] == ["id"]:
                has_book_fk = True
            elif fk["table"] in declarations:
                target_scope = declarations[fk["table"]]["scope"]
                if decl["scope"] == "global" and target_scope != "global":
                    raise PluginError("INVALID_TABLE_FK", "全局表不得引用账套表")
                if decl["scope"] == "user" and target_scope != "user":
                    raise PluginError("INVALID_TABLE_FK", "用户作用域表不得引用非用户作用域表")
                if decl["scope"] == target_scope == "book" and ("book_id" not in fk["columns"] or "book_id" not in fk["target_columns"] or fk["columns"].index("book_id") != fk["target_columns"].index("book_id")):
                    raise PluginError("INVALID_TABLE_FK", "账套表之间外键必须包含相同 book_id")
            else:
                raise PluginError("INVALID_TABLE_FK", "插件不得引用其他插件或宿主业务表")
        if decl["scope"] == "book" and not has_book_fk:
            raise PluginError("INVALID_TABLE_FK", "book_id 必须引用宿主 book.id")
        result.append(meta)
    function_names = set(conn.execute(text("""SELECT p.proname FROM pg_proc p
        JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND starts_with(p.proname, :prefix)"""), {"prefix": table_prefix(pid)}).scalars())
    if function_names != {t["function_name"] for meta in result for t in meta["triggers"]}:
        raise PluginError("INVALID_PLUGIN_TRIGGER", "插件函数必须绑定到声明表的触发器")
    if expected is not None and result != expected:
        raise PluginError("TABLE_METADATA_MISMATCH", "插件存量库结构与登记 metadata 漂移")
    return result


def _non_table_objects(conn, plugin_id):
    """DDL 范围检查的补充：不开放自定义函数/类型/schema/view；序列须为本插件。"""
    prefix = table_prefix(plugin_id)
    schemas = tuple(conn.execute(text("SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg_%' ORDER BY nspname")).scalars())
    relations = tuple(conn.execute(text("""SELECT n.nspname,c.relname,c.relkind FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema'
        AND (n.nspname <> 'public' OR c.relkind IN ('v','m','f','S')) ORDER BY 1,2""")).all())
    relations = tuple(tuple(row) for row in relations if not (row[0] == 'public' and row[2] == 'S' and row[1].startswith(prefix)))
    functions = tuple(tuple(row) for row in conn.execute(text("""SELECT n.nspname,p.proname,pg_get_functiondef(p.oid)
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema' AND p.prokind IN ('f','p','w') ORDER BY p.oid""")))
    types = tuple(tuple(row) for row in conn.execute(text("""SELECT n.nspname,t.typname,t.typtype,t.typbasetype
        FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
        WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname <> 'information_schema' AND t.typtype IN ('e','d','r') ORDER BY t.oid""")))
    functions = tuple(row for row in functions if not (row[0] == "public" and row[1].startswith(prefix)))
    return schemas, relations, functions, types


def _backfill_user_scope(conn, manifest: dict) -> list[str]:
    """把**用户作用域**表里「没有归属」的行认领掉。

    **为什么宿主做这件事**：插件迁移那一档**没有执行 SQL 的能力** ——
    扫描器拒掉 ``op.execute`` / ``op.get_bind`` / ``sa.text``（见
    :mod:`app.plugins.scan_policy`）。插件的迁移只能改结构，不能搬数据。

    **为什么要有「没有归属的行」这种状态**：一张表从「全局表」改成
    「用户作用域表」时，老行是没有主人的（那一列是迁移新加的）。宿主在
    同一个事务里把它们认领掉，插件自始至终碰不到它们。

    **归给谁**：**系统里最早的管理员**。

    * 这些行是旧版本留下的 —— 那时它们在全局表里，而全局表只有管理员能写，
      它们本来就属于管理员。
    * **不归「谁点的安装」**：换个管理员升级一次，数据就换个人了 —— 那不是
      「确定的归属」，是「碰巧谁在场」。这条规则不随操作者变。

    一个管理员都没有时（理论上不可能：插件是管理员装的）：退到**最早启用的
    账号**；一个用户都没有时**不动**那些行（它们继续「没有主人」，对谁都
    不可见 —— 宁可没人看得见，也不要乱挂给一个人）。

    **在同一个事务里**：认领与结构变更要么一起成，要么一起不成。半途失败
    留下的「有的行有主人、有的没有」是最难查的一种状态。
    """
    owner = conn.execute(text(
        "SELECT id FROM sys_user WHERE is_admin IS TRUE AND active IS TRUE ORDER BY id LIMIT 1"
    )).scalar()
    if owner is None:
        owner = conn.execute(text(
            "SELECT id FROM sys_user WHERE active IS TRUE ORDER BY id LIMIT 1")).scalar()
    if owner is None:
        return []
    claimed = []
    for table in manifest.get("tables", []):
        if table.get("scope") != "user":
            continue
        name = table["name"]
        # 表名来自 manifest，已经被 :func:`app.plugins.manifest.validate_manifest`
        # 按「插件前缀 + 小写字母数字下划线」校验过 —— 拼进 SQL 是安全的。
        #
        # **为什么用 information_schema 而不是 ``inspect(conn)``**：这个函数
        # 会被两种连接形态调用 —— 迁移路径上传进来的是 **Connection**，测试
        # 里直接调用时是 **Session**；``inspect()`` 只认 Connection（给 Session
        # 会抛 NoInspectionAvailable）。查 information_schema 两种都能用，
        # 也不必在函数里判断「我拿到的是哪种连接」。
        columns = set(conn.execute(text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=:name"),
            {"name": name}).scalars().all())
        if "owner_user_id" not in columns:
            continue
        result = conn.execute(text(
            "UPDATE " + name + " SET owner_user_id = :owner WHERE owner_user_id IS NULL"),
            {"owner": int(owner)})
        if result.rowcount:
            claimed.append(name)
    return claimed


def migrate(engine, directory: Path, manifest: dict, *, on_commit=None) -> tuple[str, list]:
    pid, head = manifest["id"], read_head(directory)
    if manifest.get("tables") and not head:
        raise PluginError("INVALID_MIGRATION", "声明数据表的插件必须提供迁移")
    # Alembic 的脚本 import 不能向 immutable 包写入 __pycache__。
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        with engine.begin() as conn:
            objects_before = _non_table_objects(conn, pid)
            main_before = conn.execute(text("SELECT version_num FROM alembic_version ORDER BY version_num")).scalars().all()
            before_names = set(inspect(conn).get_table_names(schema="public"))
            protected = {n: describe_table(conn, n, "host") for n in before_names
                         if not n.startswith(table_prefix(pid)) and n != version_table(pid)}
            if head:
                script = ScriptDirectory(str(directory / "migrations"))
                config = Config()
                # EnvironmentContext 使用宿主连接与 version table，不运行包内 env.py。
                #
                # **alembic 自己的脚本加载器用解释器的真内建**（``__import__`` /
                # ``exec`` / ``open`` 全在）—— 插件迁移于是是同一个逃逸链的
                # **另一个入口**：静态扫描同样看不见 ``operator.attrgetter("__globals__")``
                # 这种字符串形态（审计 §3.1）。所以在执行插件迁移的这一小段时间里，
                # 把 alembic 的加载器换成**裁剪过的**那一份（见 app.plugins.sandbox）。
                with sandboxed_module_loader():
                    with EnvironmentContext(config, script, fn=lambda rev, ctx: script._upgrade_revs("head", rev)) as env:
                        env.configure(connection=conn, version_table=version_table(pid), version_table_schema="public", transactional_ddl=True)
                        env.run_migrations()
            # **存量行的归属回填**（宿主做 —— 插件迁移那一档没有执行 SQL 的
            # 能力，见 :func:`_backfill_user_scope`）。与结构变更在**同一个
            # 事务**里：要么一起成，要么一起不成。
            _backfill_user_scope(conn, manifest)
            if _non_table_objects(conn, pid) != objects_before:
                raise PluginError("MIGRATION_SCOPE_VIOLATION", "迁移修改了未开放的 schema/函数/类型/view/外部序列")
            result = validate_tables(conn, manifest)
            after_names = set(inspect(conn).get_table_names(schema="public"))
            allowed_new = {t["name"] for t in manifest.get("tables", [])} | {version_table(pid)}
            if after_names - before_names - allowed_new or before_names - after_names:
                raise PluginError("MIGRATION_SCOPE_VIOLATION", "迁移修改了声明范围外的表")
            if any(describe_table(conn, n, "host") != meta for n, meta in protected.items()):
                raise PluginError("MIGRATION_SCOPE_VIOLATION", "迁移修改了宿主或其他插件结构")
            if conn.execute(text("SELECT version_num FROM alembic_version ORDER BY version_num")).scalars().all() != main_before:
                raise PluginError("MAIN_SCHEMA_CHANGED", "插件不得修改主迁移版本")
            if read_version(conn, pid) != head:
                raise PluginError("MIGRATION_PENDING", "插件迁移未到 head")
            if on_commit:
                # 与 DDL 一起提交，消除迁移已提交但 journal 仍 PREPARED 的窗口。
                on_commit(conn, head, result)
        return head, result
    finally:
        sys.dont_write_bytecode = previous
