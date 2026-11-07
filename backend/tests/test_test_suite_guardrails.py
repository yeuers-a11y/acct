"""测试文件自己也是护栏：同名用例不许互相覆盖、年份夹具必须复制科目表。

对应审查 F69 / F71。这两条都是「测试看起来在跑、其实没钉住」：

* F69：同一个模块里两个 ``def test_改之前先留一份底``，Python 后者静默覆盖
  前者 —— ``pytest --collect-only`` 少一条，而 CI 全绿。
* F71：``_current_year_period`` 在跨年后用 ``ensure_periods`` 补期间，
  但不复制科目表 —— 2027-01-01 起那 6 条用例会以「测试科目不存在」
  集体失败，报错看起来像产品科目表坏了。

这里用 AST / 源码做**静态**检查，不连数据库，本阶段可以随时跑。
真正的 DB 行为仍由收口阶段执行。
"""
from __future__ import annotations

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent
BASELINE = TESTS / "test_voucher_baseline_sync.py"
YEAR_SUBTREE = TESTS / "test_subject_year_code_subtree.py"


def _top_level_tests(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")]


def test_同名用例不再互相覆盖_两条都还在():
    names = _top_level_tests(BASELINE)
    duplicates = {n for n in names if names.count(n) > 1}
    assert not duplicates, f"还有同名用例（后者会覆盖前者）：{sorted(duplicates)}"
    assert "test_改之前先留一份底" in names, \
        "「sync_content 改之前留底」那条用例不见了 —— 它是唯一断言备份里是改前内容的用例"
    assert "test_改默认之前先留一份底" in names, \
        "「set_default 改之前留底」那条用例被改名改丢了"


def test_留底用例的失败信息不再引用不存在的_fixture():
    text = BASELINE.read_text(encoding="utf-8")
    assert "list(tmp_path.iterdir())" not in text, \
        "那条用例的形参里没有 tmp_path —— 走到失败分支会是 NameError 而不是有用的断言"


def test_当前年份夹具补期间时也复制科目表():
    tree = ast.parse(YEAR_SUBTREE.read_text(encoding="utf-8"))
    fn = next((n for n in tree.body
               if isinstance(n, ast.FunctionDef) and n.name == "_current_year_period"),
              None)
    assert fn is not None, "找不到 _current_year_period 夹具"

    calls = [node for node in ast.walk(fn)
             if isinstance(node, ast.Call)
             and ((isinstance(node.func, ast.Name) and node.func.id == "copy_chart")
                  or (isinstance(node.func, ast.Attribute)
                      and node.func.attr == "copy_chart"))]
    assert calls, (
        "_current_year_period 补目标年度期间时没有 copy_chart："
        "2027-01-01 起这组用例会以「测试科目不存在」集体失败（F71）")
    assert len(calls[0].args) == 4, \
        "copy_chart 必须传 (db, book_id, from_year, to_year) 四个参数"
    years = [getattr(a, "attr", getattr(a, "id", None)) for a in calls[0].args]
    assert "start_year" in years, "复制源的年度应当取 book.start_year（夹具装过科目表的那年）"
