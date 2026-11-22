"""把总账 / 明细账 / 科目余额表的**内置默认基线**写进库里（2026-10-22）。

用户自己在模板设计器里调出了几份「默认模板」（总账、明细账、科目余额表各一份），
要求把它们**设定成内置默认基线**（余额表是 2026-11-22 补上的一份）。

基线是模板三层归属里最外面那一层（``book_id IS NULL AND user_id IS NULL``），
与凭证范围那两份（「凭证纸专用」「基础模板」）同一层 —— 口径见
``app/models/printing.py``。

为什么是**基线**而不是「账套模板」
--------------------------------
默认模板的取用顺序是「我的私有副本 → 本账套模板 → 全局基线」
（``api/printing.py::_template`` 的 ORDER BY）。要让它对**所有账套**都生效，
就得落在最外面那一层；留在账套层只是这一本账的事。

为什么**直接改库、不写迁移**
--------------------------
基线是**这台部署上的内容**，不是数据结构的变化。凭证那一对基线当初就是
这么落的（不加迁移）。加一条迁移等于把「某人调出来的版式」硬编进每一次
部署：换个环境、换个人就得改迁移；用户改一次版式，又与迁移对不上。

内容取自代码里的 ``DEFAULT_TEMPLATES`` —— **代码默认值与库里的基线行是
同一份内容**，两边不会各说各话（改版式只改一处，另一处由这个脚本同步）。

**装基线**与**重新同步**是两件事（2026-11-22 复核后修正）
--------------------------------------------------------
``plan()`` 有三种落法，副作用范围**不一样**：

* 「新建基线行」/「账套模板提为基线」—— **装基线**。这时才清掉其它账套模板
  的默认标记：取用顺序是 私有副本 → 账套模板 → 基线，账套层那个标记会
  永远盖过刚装好的基线，基线就白装了。
* 「更新基线行」—— **重新同步**（基线行已经在，这次只是改名 / 同步内容）。
  这时**不动任何别的行的标记**：那是用户在某本账里合法设过的默认版式，
  不该因为运维同步一次就被静默抹掉 —— 抹掉之后那本账的默认版式会从
  「账套自己那份」变回「全局基线」，没人收到通知。

覆盖内容之前**留底 + 写审计**
----------------------------
改基线名与内容要能事后追溯（2026-11-22 复核时，生产审计流水里与模板相关的
记录是 0 条）。所以 ``--apply`` 真正写任何一行之前，先把三个范围的模板整份
导出成 JSON，再逐行写 ``UPDATE_PRINT_TEMPLATE`` / ``CREATE_PRINT_TEMPLATE``
审计 —— 与 ``set_voucher_baseline.py`` 同一套写法。备份写不进去就**不改**。

用法
----
    python scripts/set_ledger_baseline.py            # 只看会做什么（默认）
    python scripts/set_ledger_baseline.py --apply    # 真的执行
    python scripts/set_ledger_baseline.py --apply BALANCE   # 只动指定范围
    python scripts/set_ledger_baseline.py --rename-only BALANCE            # 只改名（dry-run）
    python scripts/set_ledger_baseline.py --rename-only BALANCE --apply    # 只改名

``--rename-only`` 只写 ``name``（一条只改这一列的 UPDATE），``content`` /
``paper`` / ``is_default`` 与别的行的标记一概不碰 ——「只想改个名字」不该顺手
把内容盖一遍。它只改**已有的基线行**，不新建、不提升。

**不带范围名 = 三个范围全动，而且会覆盖**
--------------------------------------------------
``--apply`` 不带范围名时会把总账 / 明细账 / 科目余额表**都**刷成
``DEFAULT_TEMPLATES`` 的内容 —— 基线行里用户后来调过的版式会被**覆盖**，
且没有提示。只想动一个范围时务必带上范围名（``--apply BALANCE``）。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select, update  # noqa: E402

from app.accounting.audit_helper import log  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.core.schema_version import assert_schema_ready  # noqa: E402
from app.models.printing import PrintTemplate  # noqa: E402
from app.models.system import SysUser  # noqa: E402
from app.printing.template import DEFAULT_TEMPLATES, validate_template  # noqa: E402

#: scope -> 基线行的名字。
#:
#: 名字是给人看的：模板下拉里那一句「{name}（默认）」。原来那两份叫
#: 「新默认模板」—— 那是在「我新建了一份模板」这个语境下起的名，提到
#: 全局基线上就不对了（两个范围同名，列在一起分不出谁是谁）。
#:
#: **三个范围现在都叫「默认模板」**（用户 2026-11-22：「这个模版名不要叫用友，
#: 就叫默认模版就可以」，随后「总账、明细账那两份基线也改掉名字」——界面里
#: 统一写「模板」，与用户自己那份、以及报表范围那份同名）：版式像谁的样张是
#: 实现细节，下拉里摆给用户看的是「这一范围的默认那一份」。
#: 几份基线同名不碍事 —— 各在自己的 scope 里取，列表也各按 scope 过滤，
#: 不会并排出现。
BASELINE_NAMES = {
    "LEDGER": "默认模板",
    "DETAIL_LEDGER": "默认模板",
    "BALANCE": "默认模板",
}

#: 审计流水里字段名怎么写给人看。
_FIELD_NAMES = {"name": "名字", "paper": "纸型", "content": "内容",
                "book_id": "归属账套", "user_id": "归属用户",
                "is_default": "默认标记"}


def _safe_url(raw: str) -> str:
    """连接串脱敏后打印（同 ``preflight.py`` / ``data_health_check.py``）。

    ``.env`` 是**按 cwd 找**的（``app/core/config.py`` 的 ``env_file=".env"``
    相对 cwd 解析）。跑错目录就可能连到别的库，而输出里「已写入：基线行 #13」
    分不出是哪个库 —— 所以先把连的是哪儿打出来。
    """
    try:
        from sqlalchemy.engine import make_url

        return make_url(raw).render_as_string(hide_password=True)
    except Exception:
        return "（连接串无法解析）"


def _baseline_of(db, scope: str) -> PrintTemplate | None:
    """这一范围**已经是基线**的那一行（两个归属都空）。"""
    return db.scalar(
        select(PrintTemplate).where(
            PrintTemplate.scope == scope,
            PrintTemplate.book_id.is_(None),
            PrintTemplate.user_id.is_(None),
        )
    )


def _book_rows_of(db, scope: str) -> list[PrintTemplate]:
    """这一范围里属于某个账套的模板（``book_id`` 有值、不是私有副本）。"""
    return list(db.scalars(
        select(PrintTemplate).where(
            PrintTemplate.scope == scope,
            PrintTemplate.user_id.is_(None),
            PrintTemplate.book_id.is_not(None),
        ).order_by(PrintTemplate.id)
    ).all())


def plan(db, scope: str) -> tuple[str, PrintTemplate | None, dict]:
    """算出这一范围该怎么落，返回（动作, 行, 新内容）。"""
    content = validate_template(scope, DEFAULT_TEMPLATES[scope])
    baseline = _baseline_of(db, scope)
    if baseline is not None:
        return ("更新基线行", baseline, content)
    rows = _book_rows_of(db, scope)
    if len(rows) == 1:
        # **只有一个账套层模板** → 那就是用户自己调出来的那一份，
        # 直接把它提为基线（保留这一行，不另起一行）。
        return ("账套模板提为基线", rows[0], content)
    return ("新建基线行", None, content)


def backup_dir() -> Path:
    """改基线之前，备份落在哪（与 ``set_voucher_baseline.py`` 同一套惯例）。

    * 仓库里（本地开发）：``<仓库>/.run/``（gitignore，不进版本库）；
    * 生产机上：``/root/cwq-baseline-backups/``。

    判据是「有 .git」而不是「.run 已存在」—— CI 的干净检出里 ``.run/``
    不存在，按「存在才用」会落到 root 专属目录写不进去。可以用环境变量
    ``CWQ_BASELINE_BACKUP_DIR`` 显式指定（测试就靠它转到临时目录）。
    """
    override = os.environ.get("CWQ_BASELINE_BACKUP_DIR")
    if override:
        return Path(override)
    repo_root = Path(__file__).resolve().parents[2]
    if (repo_root / ".git").exists() or (repo_root / ".run").is_dir():
        return repo_root / ".run"
    return Path("/root/cwq-baseline-backups")


def write_backup(db) -> Path:
    """把总账 / 明细账 / 余额表三个范围的模板导出一份 JSON —— 改坏了照着还原。"""
    rows = db.scalars(
        select(PrintTemplate).where(PrintTemplate.scope.in_(BASELINE_NAMES))
        .order_by(PrintTemplate.id)
    ).all()
    # 带微秒：一次 ``--apply`` 会连跑多个范围，秒级时间戳会互相覆盖 ——
    # 被盖掉的那份恰好是改动最少、最能还原的「跑之前」。
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    target = backup_dir() / f"print_template_ledger_{stamp}.json"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps([
            {
                "id": t.id, "name": t.name, "scope": t.scope, "book_id": t.book_id,
                "user_id": t.user_id, "forked_from_id": t.forked_from_id,
                "paper": t.paper, "is_default": t.is_default, "remark": t.remark,
                "content": t.content,
            }
            for t in rows
        ], ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        # **写不进去就不改。** 留不下底就动版式，改错了连还原的东西都没有。
        raise SystemExit(
            f"备份写不进去（{target.parent}）：{exc}\n"
            f"改基线之前必须留底 —— 写不进去就不改。"
            f"用 CWQ_BASELINE_BACKUP_DIR 指一个写得进去的目录再来。"
        ) from exc
    return target


def _snapshot(t: PrintTemplate) -> dict:
    """审计快照：这一行的版式与归属。"""
    return {"name": t.name, "scope": t.scope, "paper": t.paper,
            "book_id": t.book_id, "user_id": t.user_id,
            "is_default": t.is_default, "content": t.content}


def _actor(db):
    """审计落款人：这台库的第一个用户（运维脚本没有登录用户）。"""
    return db.scalars(select(SysUser).order_by(SysUser.id)).first()


def _rename(db, row: PrintTemplate, name: str, apply: bool) -> bool:
    """``--rename-only``：只改名字，别的列与别的行的标记一概不碰。"""
    if row.name == name:
        print(f"  已经是《{name}》—— 无需改动（幂等）。")
        return True
    old = row.name
    print(f"  只改名字：《{old}》→《{name}》"
          "（content / paper / is_default 与别的行的标记都不动）")
    if not apply:
        print("  （dry-run：没有写库）")
        return True

    backup = write_backup(db)
    print(f"  改前已备份：{backup}")
    # 显式只改 name 这一列 —— 不碰 content/paper/is_default 才是这个模式的意义。
    db.execute(update(PrintTemplate).where(PrintTemplate.id == row.id).values(name=name))
    log(db, action="UPDATE_PRINT_TEMPLATE", entity="print_template", entity_id=row.id,
        user=_actor(db), detail=f"基线改名：《{old}》→《{name}》（只改名字）",
        before={"name": old}, after={"name": name})
    # session 是 autoflush=False（``app/core/db.py``），不 flush 审计只挂在会话里。
    db.flush()
    print(f"  已写入：基线行 #{row.id}《{name}》（只改了 name）")
    return True


def apply_scope(db, scope: str, apply: bool, rename_only: bool = False) -> bool:
    """把这一范围落成基线；返回「是否按预期处理完」。"""
    name = BASELINE_NAMES[scope]
    action, row, content = plan(db, scope)
    print(f"\n[{scope}] {action}")
    if row is not None:
        print(f"  现有行 #{row.id}《{row.name}》"
              f"（book_id={row.book_id}, user_id={row.user_id}）")

    if rename_only:
        if action != "更新基线行":
            # 不新建、不提升：那两个动作会顺带写内容与默认标记，不是「只改名」。
            print(f"  没有基线行可改名（现在的动作是「{action}」）—— "
                  "--rename-only 只改已有基线行的名字，不新建、不提升。")
            return False
        return _rename(db, row, name, apply)

    print(f"  目标：基线行（book_id=NULL, user_id=NULL, is_default=True）《{name}》")
    print(f"  内容：代码默认 DEFAULT_TEMPLATES[{scope!r}]（已归一化，"
          f"{len(content.get('columns') or [])} 列 / "
          f"方向 {content.get('orientation')}）")

    # **只有装基线时才清别人的默认标记**。取用顺序是 私有副本 → 账套模板 →
    # 基线：装完基线若不清，那份账套模板的标记会永远盖过基线。
    # 「重新同步」（基线行已存在）时**不清** —— 那个标记是用户在某本账里
    # 合法设过的选择，同步一次名字 / 内容不该把它静默抹掉。
    installing = action in ("新建基线行", "账套模板提为基线")
    others = ([r for r in _book_rows_of(db, scope)
               if r.id != (row.id if row is not None else -1) and r.is_default]
              if installing else [])
    for other in others:
        print(f"  清掉账套模板 #{other.id}《{other.name}》的默认标记"
              f"（否则它会盖过基线）")
    if not installing:
        print("  基线行已存在：只改这一行的 name / content / paper / is_default，"
              "不动别的行的默认标记。")

    target = {"name": name, "paper": "A4", "content": content,
              "book_id": None, "user_id": None, "is_default": True}
    changes = [k for k, v in target.items() if row is None or getattr(row, k) != v]
    if not changes and not others:
        print("  已是目标状态 —— 无需改动（幂等）。")
        return True
    print("  将改动：" + "、".join(_FIELD_NAMES[k] for k in changes))

    if not apply:
        print("  （dry-run：没有写库）")
        return True

    backup = write_backup(db)
    print(f"  改前已备份：{backup}")

    actor = _actor(db)
    if row is None:
        row = PrintTemplate(book_id=None, user_id=None, scope=scope,
                            name=name, paper="A4", content=content,
                            is_default=True, remark="")
        db.add(row)
        db.flush()
        log(db, action="CREATE_PRINT_TEMPLATE", entity="print_template",
            entity_id=row.id, user=actor,
            detail=f"新建打印模板基线《{name}》（{scope}）",
            after=_snapshot(row))
    else:
        before = _snapshot(row)
        row.book_id = None
        row.user_id = None
        row.name = name
        row.paper = "A4"
        row.content = content
        row.is_default = True
        db.flush()
        log(db, action="UPDATE_PRINT_TEMPLATE", entity="print_template",
            entity_id=row.id, user=actor,
            detail=f"同步打印模板基线《{name}》（{scope}）",
            before=before, after=_snapshot(row))
    for other in others:
        other.is_default = False
        db.flush()
        log(db, action="UPDATE_PRINT_TEMPLATE", entity="print_template",
            entity_id=other.id, user=actor,
            detail=f"取消《{other.name}》的默认标记（装基线《{name}》时，"
                   "账套层那份会盖过基线）",
            before={"is_default": True}, after={"is_default": False})
    # 审计日志必须跟着改动**一起落库**：autoflush=False，不 flush 就只挂在会话里。
    db.flush()
    print(f"  已写入：基线行 #{row.id}《{row.name}》")
    return True


def main() -> int:
    apply = "--apply" in sys.argv
    rename_only = "--rename-only" in sys.argv
    # 不带范围名时三个范围都同步；带名字时只动那一个（其余范围不碰，
    # 免得「只想提余额表」却顺手给总账建出一条从没有过的基线行）。
    scopes = [a for a in sys.argv[1:] if not a.startswith("-")] or list(BASELINE_NAMES)
    print("=== 总账 / 明细账 / 科目余额表：内置默认基线 ===")
    if rename_only:
        print("模式：", "执行（--rename-only：只改名字）" if apply
              else "dry-run（加 --apply 才写库）")
    else:
        print("模式：", "执行" if apply else "dry-run（加 --apply 才写库）")
    print("库：", _safe_url(settings.database_url))
    assert_schema_ready()
    db = SessionLocal()
    try:
        ok = True
        for scope in scopes:
            ok = apply_scope(db, scope, apply, rename_only) and ok
        if apply:
            db.commit()
            print("\n已提交。")
        else:
            db.rollback()
            print("\n（dry-run：已回滚，库未改动）")
        return 0 if ok else 1
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
