#!/usr/bin/env python3
"""禁用写法闸门：几条「写下来也管不住人」的硬约束。

每一条都曾经只存在于文档或注释里，而它们都是**加一行代码就会静默失效**的类型。
Python 用 AST 只看真正的调用（注释和字符串里提到 `eval(` 不算），其余用正则。
规则少而具体，不做通用 lint。

用法（仓库根）::

    python3 tools/check-forbidden.py

退出码 0 = 没有违规，1 = 有。
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_CALLS = {"eval", "exec"}

# (说明, 搜索根, 文件后缀, 禁止的正则)  —— 只用于非 .py 文件
REGEX_RULES = [
    (
        "改 nginx 先 `nginx -t` 再 reload，不许 restart —— restart 会连累同机其他站点",
        "deploy", (".sh",), r"\brestart\s+nginx\b|\bsystemctl\s+restart\s+nginx\b",
    ),
    (
        "MCP SDK 定版安装（==），不写 >= —— 协议面变动会静默改工具行为",
        "backend", (".txt", ".lock"), r"^\s*mcp\s*[><~!]=",
    ),
]


def py_eval_hits(path: Path):
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return []
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "id", None) or getattr(fn, "attr", None)
            if name in FORBIDDEN_CALLS:
                out.append((node.lineno, f"{name}("))
    return out


def main() -> int:
    bad = []
    checked = 0

    reports = ROOT / "backend" / "app" / "reports"
    if reports.exists():
        for p in sorted(reports.rglob("*.py")):
            checked += 1
            for line, hit in py_eval_hits(p):
                bad.append((p.relative_to(ROOT), line, hit,
                            "报表公式引擎刻意不用 eval/exec —— 公式是用户输入，eval 就是可执行注入面"))

    for why, sub, suffixes, pattern in REGEX_RULES:
        base = ROOT / sub
        if not base.exists():
            continue
        rx = re.compile(pattern, re.M)
        for p in sorted(base.rglob("*")):
            if not p.is_file() or p.suffix not in suffixes:
                continue
            if "/node_modules/" in str(p) or "/.venv/" in str(p):
                continue
            checked += 1
            text = p.read_text(encoding="utf-8", errors="replace")
            for m in rx.finditer(text):
                line = text.count("\n", 0, m.start()) + 1
                bad.append((p.relative_to(ROOT), line, m.group(0).strip(), why))

    if bad:
        print(f"❌ {len(bad)} 处禁用写法：")
        for f, line, hit, why in bad:
            print(f"   - {f}:{line}  `{hit}`\n     {why}")
        return 1
    print(f"✅ 禁用写法检查通过（{checked} 个文件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
