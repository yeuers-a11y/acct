"""``set_ledger_baseline.py`` 的两条边界（2026-11-22 对抗式复核的两处地雷）。

复核结论是「这一版没有功能缺陷」，挖出来的是脚本自身的两处问题：

1. **清别人的默认标记**原来是无条件的 —— 基线行已存在（只是重新同步 / 改名）
   时也照清，于是某本账里用户合法设过的默认版式会**静默**变回全局基线。
   现在只有「新建基线行」「账套模板提为基线」这两支才清。
2. **覆盖内容不留底、不写审计** —— 现在 ``--apply`` 写任何一行之前先导出一份
   JSON，再逐行写 ``UPDATE_PRINT_TEMPLATE`` / ``CREATE_PRINT_TEMPLATE`` 审计。

外加一个小口子：``--rename-only`` 只改名字，content / paper / is_default 与
别的行的标记都不碰。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import AuditLog
from app.models.printing import PrintTemplate
from app.printing.template import DEFAULT_TEMPLATES, validate_template

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "set_ledger_baseline.py"


@pytest.fixture(scope="module")
def script():
    """按文件路径加载（``scripts/`` 没有 ``__init__.py``，它不是个包）。"""
    spec = importlib.util.spec_from_file_location("cwq_set_ledger_baseline", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def backup_dir(tmp_path, monkeypatch):
    """备份落到临时目录 —— 不许往仓库的 ``.run/`` 或生产 root 目录里写。"""
    target = tmp_path / "baseline-backups"
    monkeypatch.setenv("CWQ_BASELINE_BACKUP_DIR", str(target))
    return target


def _logs_of(db, *ids: int) -> list[AuditLog]:
    return list(db.scalars(
        select(AuditLog).where(
            AuditLog.entity == "print_template",
            AuditLog.entity_id.in_([str(i) for i in ids]),
        )
    ).all())


def _baseline(db, scope: str) -> PrintTemplate | None:
    return db.scalar(select(PrintTemplate).where(
        PrintTemplate.scope == scope,
        PrintTemplate.book_id.is_(None),
        PrintTemplate.user_id.is_(None),
    ))


def _template(db, **kw) -> PrintTemplate:
    row = PrintTemplate(**{"user_id": None, "paper": "A4", "content": {},
                           "is_default": False, "remark": "", **kw})
    db.add(row)
    db.flush()
    return row


# --------------------------------------------------------------- 地雷一：别清别人的默认


def test_重新同步不清账套层选过的默认(db, book, script, backup_dir):
    """基线行已存在 → 只改这一行，**不动**账套层那份的默认标记。

    账套层那个标记是用户在某本账里合法设的选择；重新同步只为了改名 / 同步
    内容，凭据不是它。清掉之后那本账的默认版式会悄悄变回全局基线。
    """
    base = _template(db, scope="BALANCE", name="科目余额表用友式", is_default=True)
    book_tpl = _template(db, scope="BALANCE", book_id=book.id,
                         name="这本账自己的余额表", is_default=True)

    assert script.apply_scope(db, "BALANCE", apply=True) is True
    db.refresh(base)
    db.refresh(book_tpl)

    assert base.name == script.BASELINE_NAMES["BALANCE"]
    assert base.content == validate_template("BALANCE", DEFAULT_TEMPLATES["BALANCE"])
    assert book_tpl.is_default is True, "重新同步把账套自己设的默认抹掉了"

    ids = {log.entity_id for log in _logs_of(db, base.id, book_tpl.id)}
    assert str(base.id) in ids, "改基线没有写审计"
    assert str(book_tpl.id) not in ids, "不该动的那一行也写了审计"


def test_装基线时才清掉会盖过基线的默认标记(db, book, script):
    """基线行尚不存在（新建基线行的那一支）→ 清掉账套层的标记。

    取用顺序是 私有副本 → 账套模板 → 基线：不清的话账套那份永远盖过新装的
    基线，基线就白装了。
    """
    # 两个账套模板 → plan() 走「新建基线行」（只有一个时会提为基线）。
    loud = _template(db, scope="BALANCE", book_id=book.id, name="默认那份", is_default=True)
    _template(db, scope="BALANCE", book_id=book.id, name="另一份")

    assert script.apply_scope(db, "BALANCE", apply=True) is True
    created = _baseline(db, "BALANCE")
    db.refresh(loud)

    assert created is not None and created.is_default is True
    assert loud.is_default is False
    ids = {log.entity_id for log in _logs_of(db, created.id, loud.id)}
    assert str(loud.id) in ids, "清掉默认标记也要留审计"


def test_已是目标状态时不留底也不写审计(db, book, script, backup_dir):
    """幂等：重复跑不产生备份文件、不刷审计流水。"""
    base = _template(db, scope="BALANCE", name=script.BASELINE_NAMES["BALANCE"],
                     content=validate_template("BALANCE", DEFAULT_TEMPLATES["BALANCE"]),
                     is_default=True)

    assert script.apply_scope(db, "BALANCE", apply=True) is True
    db.flush()

    assert _logs_of(db, base.id) == []
    assert list(backup_dir.glob("print_template_ledger_*.json")) == []


def test_覆盖前先留底(db, book, script, backup_dir):
    """真要改内容时，改之前把这一范围的模板整份导出成 JSON。"""
    base = _template(db, scope="BALANCE", name="旧名字", is_default=True)
    book_tpl = _template(db, scope="BALANCE", book_id=book.id, name="账套那份")

    assert script.apply_scope(db, "BALANCE", apply=True) is True

    files = list(backup_dir.glob("print_template_ledger_*.json"))
    assert len(files) == 1, "改基线之前没有留底"
    dumped = {row["id"]: row for row in json.loads(files[0].read_text(encoding="utf-8"))}
    assert dumped[base.id]["name"] == "旧名字", "备份里应该是改之前的样子"
    assert book_tpl.id in dumped, "备份要覆盖这一范围的模板，不只是基线行"


# --------------------------------------------------------------- 地雷二：--rename-only


def test_rename_only_只改名字(db, book, script):
    """只写 name：content / paper / is_default 与别人的标记一个字都不动。"""
    base = _template(db, scope="BALANCE", name="科目余额表用友式",
                     paper="A5", content={"marker": "原样"}, is_default=False)
    book_tpl = _template(db, scope="BALANCE", book_id=book.id,
                         name="账套那份", is_default=True)

    assert script.apply_scope(db, "BALANCE", apply=True, rename_only=True) is True
    db.refresh(base)
    db.refresh(book_tpl)

    assert base.name == script.BASELINE_NAMES["BALANCE"]
    assert base.content == {"marker": "原样"}, "只改名却把内容盖掉了"
    assert base.paper == "A5", "只改名却把纸型重置了"
    assert base.is_default is False, "只改名却动了默认标记"
    assert book_tpl.is_default is True, "只改名却清了账套层的默认标记"

    logs = _logs_of(db, base.id, book_tpl.id)
    assert [log.entity_id for log in logs] == [str(base.id)]
    assert logs[0].before == {"name": "科目余额表用友式"}


def test_rename_only_没有基线行时不新建(db, book, script):
    """它只改已有行：没有基线行就报出来，不新建、不提升。"""
    _template(db, scope="BALANCE", book_id=book.id, name="用户调出来的那一份")

    assert script.apply_scope(db, "BALANCE", apply=True, rename_only=True) is False
    assert _baseline(db, "BALANCE") is None, "--rename-only 不该新建基线行"


def test_rename_only_dry_run不写库(db, book, script, backup_dir):
    base = _template(db, scope="BALANCE", name="旧名字")

    assert script.apply_scope(db, "BALANCE", apply=False, rename_only=True) is True
    db.refresh(base)

    assert base.name == "旧名字"
    assert list(backup_dir.glob("*.json")) == []


# --------------------------------------------------------------- 自报家门


def test_连接串脱敏(script):
    """打印「连的是哪个库」时口令必须脱掉，库名要留着。"""
    shown = script._safe_url("postgresql+psycopg://cwq:topsecret@localhost:15432/cwq")
    assert "topsecret" not in shown
    assert "localhost" in shown and "cwq" in shown
