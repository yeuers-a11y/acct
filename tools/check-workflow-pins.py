#!/usr/bin/env python3
"""CI 工作流里的 action 必须 pin 到完整 commit SHA。

**这条规则原来只写在 `ci.yml` 的注释里**（「标签（@v4 / @v5）指向的是可变引用：
仓库可以把 v4 重新指向另一个 commit… 而流水线里跑的是有 token 权限的代码」）。
注释管不住人：加一条 `uses: actions/foo@v4` 不会有任何东西变红。

所以把它变成检查。`uses:` 的引用必须写成 `owner/repo@<40 位十六进制>`；
本地复用 `./…` 与 `docker://…`（必须带 digest）按下述规则单独判。

用法（仓库根）::

    python3 tools/check-workflow-pins.py

退出码 0 = 全部 pin 住，1 = 有可变引用。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USES = re.compile(r"^\s*(?:-\s*)?uses:\s*(\S+)\s*(?:#.*)?$", re.M)
SHA = re.compile(r"^[0-9a-f]{40}$")


def workflows() -> list[Path]:
    return sorted((ROOT / ".github" / "workflows").glob("*.yml"))


def main() -> int:
    bad = []
    total = 0
    for wf in workflows():
        for m in USES.finditer(wf.read_text(encoding="utf-8")):
            ref = m.group(1)
            total += 1
            if ref.startswith("./"):
                continue
            if ref.startswith("docker://"):
                if "@sha256:" not in ref:
                    bad.append((wf.name, ref, "docker 镜像必须带 sha256 digest"))
                continue
            if "@" not in ref:
                bad.append((wf.name, ref, "没有 @ 版本引用"))
                continue
            _, ver = ref.rsplit("@", 1)
            if not SHA.match(ver):
                bad.append((wf.name, ref, f"版本 {ver!r} 不是 40 位 commit SHA"))
    if bad:
        print(f"❌ {len(bad)} 处 action 没有 pin 到 commit SHA：")
        for f, ref, why in bad:
            print(f"   - {f}: {ref}  —— {why}")
        print("   标签是可变的：v4 可以被重新指向另一个 commit，而流水线跑的是有 token 的代码。")
        return 1
    print(f"✅ {total} 处 action 引用全部 pin 到 commit SHA")
    return 0


if __name__ == "__main__":
    sys.exit(main())
