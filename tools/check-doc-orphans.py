#!/usr/bin/env python3
"""孤儿文档闸门：`docs/` 下的每份文档都必须被别的文件按文件名引用。

**为什么要有它。** 这个仓库的说明性文档曾经涨到 64 份 / 3.2 MB，其中 12 份
在 4100 多份会话记录里一次都没被打开过；关闭的整改台账、一次性审查报告、
被取代的性能方案各自成岛，最后没人知道哪些还活着。文档不会自己消失 ——
它只会越积越多。
「被引用」是这个仓库里唯一不靠人记性的「还活着」的信号：README、ARCHITECTURE、
发布流水或代码注释指向它，它才有人读。

**例外要显式登记**（`ALLOW`）：交给下一次会话接着做的手稿，天然还没被引用。

用法（仓库根）::

    python3 tools/check-doc-orphans.py

退出码 0 = 没有孤儿，1 = 有孤儿。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 只检查这两处：`docs/` 下的人类文档，和仓库根目录下的说明文件。
# 注意是「根目录下的文件」（不含子目录），否则 backend/requirements.txt
# 这种依赖清单也会被当成文档，白白要求它被别处引用。
SCOPES = ("docs/", "")
SUFFIXES = (".md", ".txt")
SKIP_PREFIX = ("backend/tests/fixtures/", "backend/app/assets/", "tools/desktop-shell/")


def is_doc(f: str) -> bool:
    if f.startswith(SKIP_PREFIX):
        return False
    if f.startswith("docs/"):
        return True
    return "/" not in f

# 显式例外：还没有被别处引用的活跃手稿
ALLOW = {
    "docs/插件平台废弃_阶段0取证与施工图_20261122.md",
}


def tracked() -> list[str]:
    out = subprocess.run(["git", "-c", "core.quotepath=false", "ls-files", "-z"],
                         cwd=ROOT, capture_output=True, text=True).stdout
    return [f for f in out.split("\0") if f]


def main() -> int:
    files = tracked()
    docs = [f for f in files if f.endswith(SUFFIXES) and is_doc(f)]
    texts = {}
    for f in files:
        p = ROOT / f
        if p.exists() and p.stat().st_size < 2_000_000:
            try:
                texts[f] = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass
    orphans = []
    for d in docs:
        name = Path(d).name
        if d in ALLOW:
            continue
        if not any(name in t for f, t in texts.items() if f != d):
            orphans.append(d)
    if orphans:
        print(f"❌ 有 {len(orphans)} 份孤儿文档（没被任何文件按文件名引用）：")
        for o in orphans:
            print(f"   - {o}  ({(ROOT / o).stat().st_size if (ROOT / o).exists() else 0} B)")
        print("   要么在 README / ARCHITECTURE / 代码注释里指向它，要么删掉；"
              "仍在进行中的手稿登记进本脚本的 ALLOW。")
        return 1
    print(f"✅ {len(docs)} 份文档都有引用（例外 {len(ALLOW)} 份）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
