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

用法
----
    python scripts/set_ledger_baseline.py            # 只看会做什么（默认）
    python scripts/set_ledger_baseline.py --apply    # 真的执行
    python scripts/set_ledger_baseline.py --apply BALANCE   # 只动指定范围

**不带范围名 = 三个范围全动，而且会覆盖**
--------------------------------------------------
``--apply`` 不带范围名时会把总账 / 明细账 / 科目余额表**都**刷成
``DEFAULT_TEMPLATES`` 的内容 —— 基线行里用户后来调过的版式会被**覆盖**，
且没有提示。只想动一个范围时务必带上范围名（``--apply BALANCE``）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.core.schema_version import assert_schema_ready  # noqa: E402
from app.models.printing import PrintTemplate  # noqa: E402
from app.printing.template import DEFAULT_TEMPLATES, validate_template  # noqa: E402

#: scope -> 基线行的名字。
#:
#: 名字是给人看的：模板下拉里那一句「{name}（默认）」。原来那两份叫
#: 「新默认模板」—— 那是在「我新建了一份模板」这个语境下起的名，提到
#: 全局基线上就不对了（两个范围同名，列在一起分不出谁是谁）。
#:
#: **余额表就叫「默认模板」**（用户 2026-11-22：「这个模版名不要叫用友，就叫默认模版
#: 就可以」——界面里统一写「模板」，与用户自己那份、以及报表范围那份同名）：
#: 版式像谁的样张是实现细节，下拉里摆给用户看的是「这一范围的默认那一份」。
#: 与报表范围那份基线同名不碍事 —— 两边各在自己的 scope 里取，列表也各按
#: scope 过滤，不会并排出现。
BASELINE_NAMES = {
    "LEDGER": "总账用友式",
    "DETAIL_LEDGER": "明细账用友式",
    "BALANCE": "默认模板",
}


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


def apply_scope(db, scope: str, apply: bool) -> None:
    name = BASELINE_NAMES[scope]
    action, row, content = plan(db, scope)
    print(f"\n[{scope}] {action}")
    if row is not None:
        print(f"  现有行 #{row.id}《{row.name}》"
              f"（book_id={row.book_id}, user_id={row.user_id}）")
    print(f"  目标：基线行（book_id=NULL, user_id=NULL, is_default=True）《{name}》")
    print(f"  内容：代码默认 DEFAULT_TEMPLATES[{scope!r}]（已归一化，"
          f"{len(content.get('columns') or [])} 列 / "
          f"方向 {content.get('orientation')}）")

    # 账套层里别的模板带着默认标记的话，**会盖过基线**（取用顺序是
    # 私有副本 → 账套模板 → 基线）。基线要当默认，这些标记就得清掉。
    others = [r for r in _book_rows_of(db, scope)
              if r.id != (row.id if row is not None else -1) and r.is_default]
    for other in others:
        print(f"  清掉账套模板 #{other.id}《{other.name}》的默认标记"
              f"（否则它会盖过基线）")
    if not apply:
        print("  （dry-run：没有写库）")
        return

    if row is None:
        row = PrintTemplate(book_id=None, user_id=None, scope=scope,
                            name=name, paper="A4", content=content,
                            is_default=True, remark="")
        db.add(row)
    else:
        row.book_id = None
        row.user_id = None
        row.name = name
        row.paper = "A4"
        row.content = content
        row.is_default = True
    for other in others:
        other.is_default = False
    db.flush()
    print(f"  已写入：基线行 #{row.id}《{row.name}》")


def main() -> int:
    apply = "--apply" in sys.argv
    # 不带范围名时三个范围都同步；带名字时只动那一个（其余范围不碰，
    # 免得「只想提余额表」却顺手给总账建出一条从没有过的基线行）。
    scopes = [a for a in sys.argv[1:] if not a.startswith("-")] or list(BASELINE_NAMES)
    print("=== 总账 / 明细账 / 科目余额表：内置默认基线 ===")
    print("模式：", "执行" if apply else "dry-run（加 --apply 才写库）")
    assert_schema_ready()
    db = SessionLocal()
    try:
        for scope in scopes:
            apply_scope(db, scope, apply)
        if apply:
            db.commit()
            print("\n已提交。")
        else:
            db.rollback()
            print("\n（dry-run：已回滚，库未改动）")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
