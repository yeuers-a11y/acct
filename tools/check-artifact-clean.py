#!/usr/bin/env python3
"""产物洁净性检查：出产物之后、投放之前跑一遍。

**为什么要有这个工具（2026-11-01）**

「产物在本地出」之后，本地打包就成了生产的**唯一**产物来源。
第一次本地出产物就栽在这里：macOS 的 bsdtar 会给带 xattr 的文件
**自动生成 AppleDouble 伴随文件**（`._xxx`）并写进归档，Linux 上的
GNU tar 不认识这个约定，会把它们**当普通文件原样解出来** ——
于是 `migrations/versions/` 下多出 259 个 `._*.py`，
alembic 遍历迁移脚本时把它们当脚本加载，撞上 AppleDouble 里的
NUL 字节，报：

    SyntaxError: source code string cannot contain null bytes

发布死在第 4 步（迁移），现网代码与服务都没改动。

**为什么 `tar -tzf` 查不出来**：本地的 bsdtar 读回归档时会**自动剥离**
AppleDouble，自己打自己看不到问题 —— `tar -tzf` 列出来是干净的。
只有 GNU tar（生产机）才会把它们解出来。所以校验必须用**不做这层剥离**
的工具：Python 的 `tarfile` 忠实列出归档里的每一个成员。

用法：

    python3 tools/check-artifact-clean.py [产物目录]

默认查 `dist-artifacts/`。全过退出码 0，有问题退出码 1。
"""

from __future__ import annotations

import hashlib
import re
import sys
import tarfile
from pathlib import Path

# 归档里不该出现的成员：AppleDouble 伴随文件、macOS 目录元数据
JUNK_EXACT = {".DS_Store"}
# 编译缓存 / 测试：产物里不需要
JUNK_SUFFIX = (".pyc",)
JUNK_DIR = "__pycache__"


def _is_junk_member(name: str) -> str | None:
    """返回「为什么这个成员不该在产物里」，没问题则返回 None。"""
    parts = Path(name).parts
    base = parts[-1] if parts else ""
    if base in JUNK_EXACT:
        return "macOS 目录元数据"
    if base.startswith("._"):
        return "AppleDouble 伴随文件（GNU tar 会当普通文件解出来）"
    if base.endswith(JUNK_SUFFIX):
        return "编译缓存"
    if JUNK_DIR in parts:
        return "编译缓存目录"
    return None


def check_archive(path: Path, problems: dict[str, list[str]]) -> int:
    """逐个成员检查一个 tar.gz。返回成员数。

    **问题按类别聚合计数**：一个脏产物能报出几百条同一个毛病，逐条列没有意义。
    但例子要留 —— 看到「AppleDouble 393 个」时，得能点一个出来看。
    """
    count = 0
    with tarfile.open(path, "r:gz") as tf:
        for member in tf.getmembers():
            count += 1
            reason = _is_junk_member(member.name)
            if reason:
                problems.setdefault(f"{path.name}：{reason}", []).append(member.name)
            # xattr 的 pax 扩展头：GNU tar 会忽略，但会在解包时刷几百行警告
            for key in (member.pax_headers or {}):
                if "xattr" in key.lower():
                    problems.setdefault(
                        f"{path.name}：带 xattr 扩展头 {key!r}"
                        f"（GNU tar 解包时会刷 'Ignoring unknown extended header keyword'）",
                        [],
                    ).append(member.name)
                    break
    return count


def main(argv: list[str]) -> int:
    # 空参数落回文档里写明的默认目录。
    #
    # **不要**让 ``Path("")`` 变成 ``Path(".")``：那样会去查仓库根目录，
    # 报出来的「❌ . 里没有 .tar.gz」把排查方向指到别处去了
    # （2026-11-03 踩过 —— CI 那个 step 传的就是空字符串）。
    out = Path(argv[1]) if len(argv) > 1 and argv[1].strip() else Path("dist-artifacts")
    if not out.is_dir():
        print(f"❌ 产物目录不存在：{out}")
        return 1

    problems: dict[str, list[str]] = {}

    def add(msg: str) -> None:
        problems.setdefault(msg, [])

    # ---- 1) 五个文件都在吗 ----
    tarballs = sorted(p.name for p in out.glob("*.tar.gz"))
    if not tarballs:
        print(f"❌ {out} 里没有 .tar.gz")
        return 1
    manifest = out / "manifest.txt"
    sums = out / "SHA256SUMS"
    for f in (manifest, sums):
        if not f.is_file():
            add(f"缺 {f.name}")
    if problems:
        print("❌ 产物文件不全：")
        for p in problems:
            print(f"   • {p}")
        return 1

    # ---- 2) manifest 自洽 ----
    fields: dict[str, str] = {}
    for line in manifest.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            fields[k.strip()] = v.strip()
    sha = fields.get("sha", "")
    if not re.fullmatch(r"[0-9a-f]{12}", sha):
        add(f"manifest 的 sha={sha!r} 不是 12 位小写十六进制")
    for key in ("backend", "frontend", "deploy"):
        name = fields.get(key, "")
        if name not in tarballs:
            add(f"manifest 里的 {key}={name!r} 不在产物目录里")
        elif sha and sha not in name:
            add(f"manifest 的 {key}={name!r} 里没有 sha {sha}")

    # ---- 3) SHA256SUMS 覆盖全部 tarball，且校验通过 ----
    listed = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 2:
            listed[Path(parts[1]).name] = parts[0]
    for name in tarballs:
        if name not in listed:
            add(f"SHA256SUMS 没覆盖 {name}")
            continue
        digest = hashlib.sha256((out / name).read_bytes()).hexdigest()
        if digest != listed[name]:
            add(f"{name} 的实际 sha256 与 SHA256SUMS 不符")

    # ---- 4) 归档里不许有 macOS 的垃圾 ----
    print("检查产物洁净性：")
    for name in tarballs:
        n = check_archive(out / name, problems)
        print(f"  {name}：{n} 个成员")

    if problems:
        print("\n❌ 发现问题：")
        for p, examples in problems.items():
            if examples:
                shown = "、".join(repr(e) for e in examples[:3])
                more = f" 等 {len(examples)} 处" if len(examples) > 3 else ""
                print(f"   • {p}\n       例如：{shown}{more}")
            else:
                print(f"   • {p}")
        return 1

    print("\n✅ 产物洁净：没有 AppleDouble / .DS_Store / 编译缓存，manifest 与校验和自洽")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
