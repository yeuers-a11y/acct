#!/usr/bin/env python3
"""发布流水格式闸门：**最新的一条**必须写清三件事。

`docs/release-log.md` 的开头用散文立了个契约（原文：「每条记录至少写清三件事：
上了什么（版本 + commit）、跑了哪些闸门（**没跑的也要写**）、留下了什么已知问题」）。
散文立约等于没人验 —— 这条流水是全仓唯一的发布记录，缺一项就失真。

所以把它变成检查：**只看最新一条**（正在写的那条），历史条目不动 ——
否则一上来就有 139 条历史不达标，闸门当天就得被关掉。

用法（仓库根）::

    python3 tools/check-release-log.py

退出码 0 = 通过，1 = 最新一条缺项。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "docs" / "release-log.md"

ENTRY = re.compile(r"^## (\d{4}-\d{2}-\d{2}.*)$", re.M)
HASH = re.compile(r"\b[0-9a-f]{7,40}\b")


def newest_entry(text: str) -> str:
    m = ENTRY.search(text)
    if not m:
        return ""
    start = m.start()
    nxt = ENTRY.search(text, m.end())
    return text[start: nxt.start() if nxt else len(text)]


def main() -> int:
    if not LOG.exists():
        print("❌ 找不到 docs/release-log.md")
        return 1
    text = LOG.read_text(encoding="utf-8")
    entry = newest_entry(text)
    if not entry:
        print("❌ 流水里没有任何「## 日期 …」条目")
        return 1
    head = entry.splitlines()[0]
    problems = []
    if not HASH.search(entry):
        problems.append("没有 commit（7~40 位十六进制）")
    if "闸门" not in entry:
        problems.append("没有「闸门」一节（跑了哪些 / 没跑哪些）")
    if "已知问题" not in entry and "待办" not in entry:
        problems.append("没有「已知问题 / 待办」一节")
    if problems:
        print(f"❌ 最新一条发布流水缺项：{head}")
        for p in problems:
            print(f"   - {p}")
        print("   契约见 docs/release-log.md 开头：「上了什么、跑了哪些闸门、留下了什么已知问题」。")
        return 1
    print(f"✅ 最新一条发布流水格式合规：{head}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
