"""报表打印模板的**系统基线**：库里的那一行与代码里的出厂默认必须是同一份。

**为什么钉这一条。** 报表版式现在有两个出处：

* **代码里的出厂默认**（``DEFAULT_TEMPLATES["REPORT"]``）—— 库里没有基线行时
  （全新库、基线被删）打印用的就是它；
* **库里的基线行**（迁移 0064，``book_id IS NULL AND user_id IS NULL``）——
  所有账套默认用它。

两处各写一份，迟早会飘：改了设计器里那一行、忘了代码里那份，同一张报表在
「有基线行」和「没有基线行」的两个环境里就是两个样子，而且**不报错**。

用户 2026-11-22 的要求：「把我改好的模板内置为基线」，顺手把纸上的
「会小企01表」去掉 —— 后者是渲染器不再读 ``header.form_no``，所以两份内容里
都不该再出现这个键。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from app.printing.template import DEFAULT_TEMPLATES

ROOT = Path(__file__).resolve().parents[1]


def _migration():
    """按文件路径加载迁移（迁移不是包，不能 import）。"""
    spec = importlib.util.spec_from_file_location(
        "cwq_0064_report_baseline",
        ROOT / "migrations" / "versions" / "0064_report_baseline_template.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_基线与出厂默认是同一份内容():
    assert json.loads(_migration().CONTENT) == DEFAULT_TEMPLATES["REPORT"]


def test_基线名就是设计器里那一条():
    assert _migration().NAME == "默认模板"


def test_报表默认不印表号也不重复表头():
    tpl = DEFAULT_TEMPLATES["REPORT"]
    assert "form_no" not in tpl["header"]
    assert tpl["body"]["repeat_header"] is False
