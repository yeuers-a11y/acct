#!/usr/bin/env python3
"""生产机环境自动更新：每天查一次，安全类更新直接装，其余只报不改。

为什么要有这个
--------------
生产机上的补丁更新原先全靠人想起来才做。漏洞的窗口是**按天**算的，
而人记得起来的频率是按月算的 —— 于是「这台机器今天有没有该修的东西」
这件事没有任何机制在回答。这个脚本就是那个机制。

它**只做一件事**：把「哪些包该升」这件事变成一个每天自动回答的问题。

判定策略（这是全部的判断依据，见 README.md）
--------------------------------------------
候选版本分成三类：

* **自动装**（``auto``）
  - 候选来自**安全源**（``trixie-security``）；
  - 候选是 Debian 的**点版本**（版本号里带 ``+deb13uN`` / ``~deb13uN``）；
  - 上游版本没变、只是打包修订号变了；
  - 同 ``major.minor`` 的**补丁级**升级（如 nginx 1.31.9 → 1.31.10）；
  - PostgreSQL **同大版本**的小版本更新（16.15 → 16.16）；
  - 内核相关包（安全修复要拿到；生效要重启，凌晨窗口内会自动排定）。
* **只报不改**（``report``）：其余的功能升级（nginx 1.31.9 → 1.32.0、
  uv 0.13 → 0.14）。这些不是「安全修复」，而是「换了一台软件」——
  自动换的风险大于收益。
  **例外**：它要是修了**重大漏洞**（Debian 标 ``urgency=high|critical|emergency``，
  或 CVE 的 CVSS ≥ 7.0），就直接装 —— 用户明确授权。
* **跳过**（``skip``）：显式禁装名单里的包。

**重启**：内核更新装上了但不生效。有待重启的东西、健康检查全过、本地时间
在 0–4 点、且带了 ``--allow-reboot`` 时，脚本会排定 240 秒后重启（先发信，
发信成功才排；发不出去就不重启）。手动跑不带这个参数，永远不会重启。

**为什么不能只按「安全源」判定**：Debian 的安全修复有两条路。
一条是 ``trixie-security`` 源里的独立版本；另一条是**点版本** ——
``libc6 2.41-12+deb13u4``、``systemd 257.13-1~deb13u1``、``openssh 1:10.0p1-7+deb13u4``
这种带 ``deb13uN`` 后缀的版本，**落在主源里**（因为它们改了 ABI，得跟着整条
发行版一起发）。2026-11-19 那次实测：111 个包里只有 29 个来自 security 源，
**glibc / systemd / openssh 这些最要紧的全在主源那条路上**。
只按 security 源判定，等于每天放走最关键的一批修复过去。

失败处理
--------
任何一步失败就**停**，不切换、不继续重启别的东西（这是本仓库的既定纪律）。
服务重启后有健康检查；检查不过就**回滚**该包（安装前先把它当前版本的
deb 存下来），回滚不了就把失败原样报出来，不粉饰。

用法
----
    cwq_env_upgrade.py --dry-run      # 只查不装（出报告，不发信）
    cwq_env_upgrade.py                # 查 + 装 + 校验 + 出报告 + 按需发信
    cwq_env_upgrade.py --report-only  # 只查、只报，一个包都不装
    cwq_env_upgrade.py --allow-reboot # 定时任务用：凌晨窗口内允许自动重启
    cwq_env_upgrade.py --verify-only  # 重启之后：只核验服务是否都回来了
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# 路径与常量
# ---------------------------------------------------------------------------

STATE_DIR = Path(os.environ.get("CWQ_ENV_UPGRADE_DIR", "/var/lib/cwq-env-upgrade"))
LOG_PATH = Path(os.environ.get("CWQ_ENV_UPGRADE_LOG", "/var/log/cwq-env-upgrade.log"))
REPORT_JSON = STATE_DIR / "last-run.json"
REPORT_TXT = STATE_DIR / "last-run.txt"
DEB_DIR = STATE_DIR / "debs"

APP_DIR = Path(os.environ.get("CWQ_APP_DIR", "/www/wwwroot/acct.xins.live/backend"))
APP_USER = os.environ.get("CWQ_APP_USER", "cwq")

#: 永不自动安装的包。``nginx-common`` 在换到 nginx.org 的包之后是
#: ``deinstall ok config-files``（rc）状态 —— 装它会把 Debian 那套文件
#: 重新摆回 /etc/nginx，与 nginx.org 的包打架。
NEVER_AUTO = {"nginx-common"}

#: 内核相关包：自动装。装上不生效，要等重启 —— 凌晨窗口内脚本自己排定。
KERNEL_PREFIXES = ("linux-image-", "linux-headers-")

#: Debian 点版本：版本号里带 ``+deb13uN`` / ``~deb13uN`` 这种后缀。
#: 安全修复走这条路（见模块文档）。
POINT_RELEASE = re.compile(r"[-+~]deb\d+u\d")

#: CVE 编号。
CVE_ID = re.compile(r"CVE-\d{4}-\d{4,}")

#: CVE 官方接口（公开、无需 key）。返回 CVSS 评分与严重度。
CVE_API = "https://cveawg.mitre.org/api/cve/"

#: **重大漏洞**的门槛：CVSS ≥ 7.0（HIGH / CRITICAL）。
#: 低于这个的算「小漏洞」，仍然只报不改 —— 用户的授权是「修复重大漏洞的
#: 更新可以直接更新」，小漏洞不值得自动换版本。
MAJOR_CVSS = 7.0

#: Debian 自己在 changelog 里写的紧急度。high/critical/emergency 直接算数，
#: 不必再查 CVSS —— 那是发行版自己的判断，比我们猜得准。
MAJOR_URGENCY = {"high", "critical", "emergency"}

#: 为了查一条 changelog 而下载的 deb 超过这个大小就不查了 ——
#: 有些包（浏览器、办公套件）一个 deb 几百 MB，不值得为了核实
#: 而把它拉到生产机上。
MAX_DEB_BYTES = 80 * 1024 * 1024

#: 每次最多核实几个「功能升级」候选的漏洞。核实要下 deb、问 CVE 接口，
#: 慢且费流量；轮流核实，排在后面的下回再来。
CVE_CHECK_MAX = 8

#: 允许重启的时间窗（本地小时，左闭右开）。用户说「可以重启，因为时间段在
#: 凌晨」—— 凌晨没人用，重启的一两分钟不痛；白天一律不重启，留给人工。
#: 到 5 点为止（不含 5 点）：5 点多决策再排 180 秒，实际重启就滑到早上六点了，
#: 那已经不算「凌晨」。
REBOOT_WINDOW = range(0, 5)

#: 排定重启的缓冲秒数。必须大于发邮件那条通道的超时（120 秒）——
#: 邮件是唯一通知渠道，得让它先出去，机器再断；发不出去还要来得及取消。
REBOOT_DELAY = 240

#: 重启后核验的重试：SSH 一回来应用可能还在启动，一次采样会把
#: 「还没起完」误判成「起不来」。
VERIFY_RETRIES = 6
VERIFY_INTERVAL = 30

#: 会提供服务、需要重启的包 → 服务名。
SERVICE_OF_PACKAGE = {
    "nginx": "nginx",
    "postgresql-16": "postgresql",
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------


def log(msg: str) -> None:
    """写一行到 stdout（脚本的输出会被 journal / 调用方收走）。"""
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run(cmd: list[str], timeout: int = 300, **kwargs) -> subprocess.CompletedProcess:
    """跑一条命令，**不**因为非零退出码或超时抛异常（调用方自己看返回码）。

    超时按退出码 124 返回 —— 这个脚本最怕的不是某条命令失败，而是
    **卡在某条命令上**：定时任务在凌晨跑，卡住了没人看得见。
    """
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, **kwargs
        )
    except subprocess.TimeoutExpired:
        log(f"⚠️  命令超时（{timeout}s）：{' '.join(cmd[:3])}…")
        return subprocess.CompletedProcess(cmd, 124, "", f"timeout after {timeout}s")


def split_version(version: str) -> tuple[str, str]:
    """把 Debian 版本拆成 ``(上游版本, 打包修订号)``。

    ``2.41-12+deb13u4`` → ``("2.41", "12+deb13u4")``；
    ``1:10.0p1-7+deb13u4`` → ``("10.0p1", "7+deb13u4")``（epoch 去掉）。

    修订号取**最后一个** ``-`` 之后的部分 —— Debian 的版本语法就是这么分的
    （上游版本里可以带 ``-``，修订号不行）。
    """
    v = version.strip()
    if ":" in v:  # epoch
        v = v.split(":", 1)[1]
    if "-" in v:
        upstream, _, revision = v.rpartition("-")
        return upstream, revision
    return v, ""


def numeric_prefix(version: str) -> list[int]:
    """取版本号开头的前两个数字段：``1.31.9`` → ``[1, 31]``，``10.0p1`` → ``[10, 0]``。"""
    return [int(x) for x in re.findall(r"\d+", version)[:2]]


def same_major_minor(a: str, b: str) -> bool:
    pa, pb = numeric_prefix(a), numeric_prefix(b)
    return len(pa) >= 2 and len(pb) >= 2 and pa[0] == pb[0] and pa[1] == pb[1]


def same_major(a: str, b: str) -> bool:
    pa, pb = numeric_prefix(a), numeric_prefix(b)
    return bool(pa) and bool(pb) and pa[0] == pb[0]


# ---------------------------------------------------------------------------
# apt 侧：列候选、查来源
# ---------------------------------------------------------------------------


@dataclass
class Candidate:
    """一个待升级的包。"""

    name: str
    installed: str
    candidate: str
    suite: str = ""
    verdict: str = "report"  # auto | report | skip
    reason: str = ""
    applied: bool = False
    failed: str = ""
    #: 本来是「只报不改」的功能升级，因为修了重大漏洞被升成自动装。
    #: 这类包不在 SERVICE_OF_PACKAGE 里，装前照样要存一份旧 deb 当退路。
    promoted: bool = False

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "from": self.installed,
            "to": self.candidate,
            "suite": self.suite,
            "verdict": self.verdict,
            "reason": self.reason,
            "applied": self.applied,
            "failed": self.failed,
        }


def apt_update() -> tuple[bool, str]:
    """刷新包列表。

    失败**不致命**：列表旧了就旧了，apt 只会按现有列表里的最优版本装，
    不会装出比列表更旧的包。这次跑不到的新版本，下一次跑会补上。
    """
    proc = run(["apt-get", "update", "-qq"], timeout=180)
    if proc.returncode == 0:
        return True, "ok"
    err = (proc.stderr or proc.stdout or "").strip().splitlines()
    return False, (err[-1] if err else f"apt-get update 退出码 {proc.returncode}")


_UPGRADE_LINE = re.compile(r"^Inst\s+(\S+)\s+\[(\S+)\]\s+\((\S+)")


def upgradable() -> list[Candidate]:
    """列出所有可升级的包（``apt-get -s upgrade`` 不会安装新包，也不会删包）。"""
    proc = run(["apt-get", "-s", "upgrade"], timeout=180)
    out: list[Candidate] = []
    for line in proc.stdout.splitlines():
        m = _UPGRADE_LINE.match(line.strip())
        if m:
            name, installed, candidate = m.group(1), m.group(2), m.group(3)
            out.append(Candidate(name=name, installed=installed, candidate=candidate))
    return out


def parse_candidate_suite(policy_output: str) -> str:
    """从 ``apt-cache policy`` 的输出里取候选版本的来源 suite。

    输出长这样（候选版本那行带 ``***``，**下一行**是它的来源）::

        nginx:
          Installed: 1.31.9-1~trixie
          Candidate: 1.31.9-1~trixie
          Version table:
         *** 1.31.9-1~trixie 500
                500 https://nginx.org/... trixie/nginx amd64 Packages

    那个来源行第三个字段就是 ``suite/component``（``trixie/nginx``、
    ``trixie-security/main``、``trixie-pgdg/main``）。
    """
    lines = policy_output.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith("***"):
            if i + 1 < len(lines):
                fields = lines[i + 1].split()
                if len(fields) >= 3:
                    return fields[2]
            return ""
    return ""


def candidate_suite(name: str) -> str:
    """候选版本来自哪个 suite，例如 ``trixie-security/main``、``trixie/nginx``。"""
    proc = run(["apt-cache", "policy", name], timeout=60)
    return parse_candidate_suite(proc.stdout)


def kernel_metapackage_candidates() -> list[Candidate]:
    """内核元包：``apt-get -s upgrade`` 永远不会列出它们。

    原因是：新内核到来时元包版本也跟着变，而 ``upgrade`` 只升已装的包，
    不装新包 —— 于是 apt 把元包「hold back」，内核**永远不会被自动升级**
    （2026-11-19 那次实测就是 ``2 not upgraded``，元包被留着没动）。

    这里单独查一次：元包本身在装（版本已存在），所以它该被升。
    """
    out: list[Candidate] = []
    for name in ("linux-image-amd64", "linux-headers-amd64"):
        proc = run(["apt-cache", "policy", name], timeout=60)
        installed = candidate = ""
        for line in proc.stdout.splitlines():
            s = line.strip()
            if s.startswith("Installed:"):
                installed = s.split(":", 1)[1].strip()
            elif s.startswith("Candidate:"):
                candidate = s.split(":", 1)[1].strip()
        if installed and candidate and installed != candidate:
            out.append(
                Candidate(
                    name=name,
                    installed=installed,
                    candidate=candidate,
                    suite=candidate_suite(name),
                )
            )
    return out


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------


def classify(c: Candidate) -> Candidate:
    """给一个候选包定性：``auto`` / ``report`` / ``skip``，并写明理由。

    这段是纯函数（除了读候选版本号），**单元测试钉的就是它**。
    """
    if c.name in NEVER_AUTO:
        c.verdict, c.reason = "skip", "在禁装名单里"
        return c

    if c.name.startswith(KERNEL_PREFIXES):
        c.verdict, c.reason = "auto", "内核安全更新（装上待重启，凌晨窗口内自动重启）"
        return c

    if "security" in c.suite:
        c.verdict, c.reason = "auto", f"候选来自安全源（{c.suite}）"
        return c

    if POINT_RELEASE.search(c.candidate):
        c.verdict, c.reason = "auto", "Debian 点版本（安全修复常走这条路径）"
        return c

    up_old, _ = split_version(c.installed)
    up_new, _ = split_version(c.candidate)

    if up_old == up_new:
        c.verdict, c.reason = "auto", "上游版本未变，只是打包修订号更新"
        return c

    if same_major_minor(up_old, up_new):
        c.verdict, c.reason = "auto", "同 major.minor 的补丁级升级"
        return c

    if "pgdg" in c.suite and same_major(up_old, up_new):
        c.verdict, c.reason = "auto", "PostgreSQL 同大版本的小版本更新"
        return c

    c.verdict, c.reason = "report", "跨 minor/major 的功能升级 —— 只报不改"
    return c


# ---------------------------------------------------------------------------
# 快照与回滚
# ---------------------------------------------------------------------------


def snapshot(candidates: list[Candidate]) -> None:
    """装之前把退路存好。

    三样东西：**这些包的当前版本**、**这些包当前版本的 deb**（回滚要靠它）、
    以及 nginx 的配置（手改过的，装包可能动它）。
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    DEB_DIR.mkdir(parents=True, exist_ok=True)

    (STATE_DIR / "versions-before.txt").write_text(
        "\n".join(f"{c.name}\t{c.installed}" for c in candidates) + "\n",
        encoding="utf-8",
    )
    sel = run(["dpkg", "--get-selections"], timeout=60)
    (STATE_DIR / "dpkg-selections.txt").write_text(sel.stdout, encoding="utf-8")

    # 当前版本的 deb —— 回滚靠它装回去。没有它就只能「装坏了先别动」，
    # 而生产机上一个坏掉的 nginx 是真的会影响流量。
    # 服务包必存；被 promote 的功能升级也存（它不在服务表里，但一旦装坏，
    # 没有旧 deb 就没法退回去）。
    for c in candidates:
        if c.name not in SERVICE_OF_PACKAGE and not c.promoted:
            continue
        deb = download_installed_deb(c.name, c.installed)
        if not deb:
            log(f"⚠️  {c.name} 当前版本的 deb 没下下来（回滚会少一条退路）")

    # nginx 的配置（手改过的那份）
    conf_dir = Path("/etc/nginx")
    if conf_dir.is_dir():
        tar = run(["tar", "-czf", str(STATE_DIR / "etc-nginx.tgz"), "-C", "/etc", "nginx"])
        if tar.returncode != 0:
            log("⚠️  nginx 配置打包失败")


def download_installed_deb(name: str, version: str) -> str:
    """把**当前装着的**那个版本的 deb 下下来存着（回滚用）。

    ``apt-get download`` 会写到当前目录，所以先切到目标目录再跑。
    """
    if not shutil.which("apt-get"):
        return ""
    proc = run(
        ["apt-get", "download", f"{name}={version}"],
        timeout=300,
        cwd=str(DEB_DIR),
    )
    if proc.returncode != 0:
        # 仓库里已经找不到这个旧版本了（上游撤了）—— 回滚这条路就没了，
        # 记下来，别装作有退路。
        log(f"⚠️  下不到 {name}={version} 的 deb（上游可能已撤下该版本）")
        return ""
    for deb in sorted(DEB_DIR.glob(f"{name}_*.deb"), key=lambda p: p.stat().st_mtime):
        if version in deb.name:
            return str(deb)
    return ""


def rollback(pkg: str, version: str) -> tuple[bool, str]:
    """把某个包回滚到指定版本。

    只在**健康检查不过**时调用；回滚完还要再验一遍。
    """
    deb = ""
    for path in sorted(DEB_DIR.glob(f"{pkg}_*.deb"), key=lambda p: p.stat().st_mtime):
        if deb_version_in_filename(pkg, version, path.name):
            deb = str(path)
            break
    if not deb:
        return False, f"没有 {pkg}={version} 的 deb 可用"
    proc = run(
        [
            "dpkg", "-i", "--force-confdef", "--force-confold", "--force-downgrade",
            deb,
        ],
        timeout=300,
    )
    if proc.returncode != 0:
        # `dpkg -i` 不解析依赖：功能升级带进来的新依赖会让包停在
        # half-configured，而 dpkg 停在 half-configured 时**之后每天的 apt 都会
        # 拒绝工作** —— 整条自动化就停摆了。所以失败后立刻修一遍。
        repair = run(["dpkg", "--configure", "-a"], timeout=600)
        if repair.returncode == 0:
            run(["apt-get", "-f", "install", "-y", "-qq"], timeout=600)
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, tail[-1] if tail else f"dpkg -i 退出码 {proc.returncode}"
    return True, f"已回滚 {pkg} → {version}"


# ---------------------------------------------------------------------------
# 应用
# ---------------------------------------------------------------------------


def apply_packages(candidates: list[Candidate]) -> list[Candidate]:
    """只装判为 ``auto`` 的那些。

    用 ``--only-upgrade`` 而不是 ``apt-get upgrade``：后者会把**所有**可升级
    的包都装上，包括我们判为「只报不改」的功能升级 —— 那就把判定绕过去了。
    ``--force-confold`` 让 dpkg 保留改过的配置文件（这台机的 nginx.conf 是
    手改的，不能被包覆盖）。
    """
    auto = [c for c in candidates if c.verdict == "auto"]
    if not auto:
        return []
    names = [c.name for c in auto]
    log(f"准备安装 {len(names)} 个安全类更新：{' '.join(names)}")
    proc = run(
        [
            "apt-get", "install", "-y", "--only-upgrade",
            "-o", "Dpkg::Options::=--force-confdef",
            "-o", "Dpkg::Options::=--force-confold",
            "-o", "Dpkg::Use-Pty=0",
            *names,
        ],
        timeout=1800,
    )
    for c in auto:
        # 判据用**装完之后的实际版本**，不靠 apt 的输出里有没有这个名字 ——
        # apt 失败时也会打印包名（错误信息里就有），拿输出判断会把
        # 「装失败」当成「装成功」。
        now = package_installed_version(c.name)
        if now == c.candidate:
            c.applied = True
        else:
            c.failed = f"安装后版本是 {now or '（未装上）'}，期望 {c.candidate}"
    tail = (proc.stdout or "").strip().splitlines()
    if proc.returncode != 0:
        log(f"❌ apt-get install 退出码 {proc.returncode}：{tail[-1] if tail else '(无输出)'}")
    return auto


# ---------------------------------------------------------------------------
# 重启与健康检查
# ---------------------------------------------------------------------------


def package_installed_version(name: str) -> str:
    proc = run(["dpkg-query", "-W", "-f=${Version}", name], timeout=30)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def postgres_running_version() -> str:
    """正在跑的 PG 是哪个版本。

    **包升了不等于进程升了** —— Debian 的 ``postgresql-16`` 的 postinst
    **不一定**重启集群（2026-11-19 实测：装完 16.16 之后，服务还是从
    11-12 跑着的那个进程）。所以「运行版本」与「安装版本」必须分开看，
    不一致才是需要重启的信号。
    """
    proc = run(
        ["su", "postgres", "-s", "/bin/bash", "-c",
         "psql -Atc \"select current_setting('server_version')\" 2>/dev/null"],
        timeout=30,
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def restart_services(changed: list[str]) -> list[str]:
    """重启这次升级真正影响到的服务。

    **重启顺序有讲究**：先 nginx（对外的），再 PG，最后应用。
    PG 重启的那一两秒里 nginx 会拿到连接错误 —— 应用侧有 pool_pre_ping，
    会自动重连，不需要额外处理。

    重启应用（cwq-api）只在 **libc6 变了**时做：新 glibc 对已经跑着的进程
    是无效的（老进程还挂着老 glibc 的映射），不重启就等于这次升级对它没生效。
    """
    done: list[str] = []
    upgraded = set(changed)

    if "nginx" in upgraded:
        proc = run(["nginx", "-t"], timeout=60)
        if proc.returncode != 0:
            log("❌ nginx -t 不过，不重启 nginx（配置坏了就别动它）")
            return done
        run(["systemctl", "restart", "nginx"], timeout=120)
        done.append("nginx")

    pg_pkg = "postgresql-16" in upgraded
    if pg_pkg:
        running = postgres_running_version()
        installed = package_installed_version("postgresql-16")
        # dpkg 版本是 "16.16-1.pgdg13+1"，PG 自己报的是 "16.16" ——
        # 要拿上游版本号比，不能拿整个 dpkg 版本串比（永远不相等，
        # 于是每次都重启，PG 白白断两次连接）。
        installed_upstream = split_version(installed)[0] if installed else ""
        if running and installed_upstream and running != installed_upstream:
            # 运行中的集群还挂着老版本 —— 补丁没生效，重启才生效
            run(["systemctl", "restart", "postgresql"], timeout=180)
            done.append("postgresql")
        elif not running:
            run(["systemctl", "start", "postgresql"], timeout=180)
            done.append("postgresql")
        # running == installed → postinst 已经把集群带起来了，不多重启一次
        # （PG 重启会让应用侧连接断一下，没必要断两遍）

    if "libc6" in upgraded:
        run(["systemctl", "restart", "cwq-api"], timeout=180)
        done.append("cwq-api")

    return done


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""


def health_checks() -> list[Check]:
    """服务重启后的健康检查。

    判据是**对外真的能用**，不是「进程还在」：
    nginx 进程活着但配置加载失败、或 nginx 活着但上游 502，都不算健康。
    """
    checks: list[Check] = []

    proc = run(["nginx", "-t"], timeout=60)
    checks.append(
        Check("nginx 配置", proc.returncode == 0,
              "ok" if proc.returncode == 0 else (proc.stderr or "").strip()[-200:])
    )

    proc = run(
        ["curl", "-sS", "-o", "/dev/null", "--max-time", "15",
         "--resolve", "acct.xins.live:443:127.0.0.1",
         "-w", "%{http_code}", "https://acct.xins.live/api/health"],
        timeout=60,
    )
    code = (proc.stdout or "").strip()
    checks.append(Check("健康接口", code == "200", f"HTTP {code or (proc.stderr or '').strip()[:120]}"))

    # `/api/health` 是**存活**探针，故意不碰数据库 —— 它 200 只说明进程还在。
    # 「应用现在能不能接活」要看 `/api/ready`（真的开库 + 核对 schema 版本）。
    # PG 起来了但应用连不上库时，只有这一条会红。
    proc = run(
        ["curl", "-sS", "-o", "/dev/null", "--max-time", "20",
         "--resolve", "acct.xins.live:443:127.0.0.1",
         "-w", "%{http_code}", "https://acct.xins.live/api/ready"],
        timeout=60,
    )
    code = (proc.stdout or "").strip()
    checks.append(Check("就绪接口", code == "200", f"HTTP {code or (proc.stderr or '').strip()[:120]}"))

    proc = run(["pg_isready"], timeout=30)
    checks.append(Check("PostgreSQL", proc.returncode == 0, (proc.stdout or "").strip()))

    for unit in ("nginx", "postgresql", "cwq-api"):
        proc = run(["systemctl", "is-active", unit], timeout=30)
        active = proc.stdout.strip() == "active"
        checks.append(Check(f"服务 {unit}", active, proc.stdout.strip()))

    return checks


def newest_kernel() -> str:
    """``/boot`` 里最新的内核版本号（没有就返回空串）。"""
    kernels = sorted(
        (p.name.replace("vmlinuz-", "") for p in Path("/boot").glob("vmlinuz-*")),
        key=lambda k: [int(x) for x in re.findall(r"\d+", k)[:3]],
    )
    return kernels[-1] if kernels else ""


def reboot_required() -> list[str]:
    """这台机是否「攒着一个待重启」。

    两个信号：

    1. Debian 的 ``/var/run/reboot-required`` 标记（装了 libc6 之类会写）。
       **这台机上没有这个标记**（没装 needrestart，标记也没人写），
       所以光靠它会一直报「无」—— 不可靠。
    2. **已装内核 ≠ 运行中内核** —— 这条是硬的，也是本机当前的实际状态：
       6.12.117 已经装上去了，但 `uname -r` 还是 6.12.107。
       内核安全更新**装上了但没生效**，不说清楚就等于「已修复」——
       而实际上漏洞还开着，直到下次重启。
    """
    pending: list[str] = []

    marker = Path("/var/run/reboot-required")
    if marker.exists():
        pkgs_file = Path("/var/run/reboot-required.pkgs")
        if pkgs_file.exists():
            pending.extend(
                line.strip()
                for line in pkgs_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        else:
            pending.append("(系统标记：需要重启)")

    running = os.uname().release
    newest = newest_kernel()
    if newest and newest != running:
        pending.append(f"内核 {newest}（当前运行 {running}）")

    return pending


def in_reboot_window(hour: int) -> bool:
    """这个整点是否在允许重启的窗口里。

    纯函数 —— 窗口边界有单元测试钉住。用户授权的是「凌晨可以重启」，
    所以白天（哪怕手动跑、哪怕带了 ``--allow-reboot``）也不重启。
    """
    return hour in REBOOT_WINDOW


def schedule_reboot(delay: int = REBOOT_DELAY) -> tuple[bool, str]:
    """约 ``delay`` 秒后重启机器，返回 ``(是否排定, 说明)``。

    用 ``systemd-run`` 起一个**独立的定时器**，不是当场 ``reboot``：
    脚本要先把报告写完、邮件发出去，然后干净退出 —— 别在持锁、写到一半的
    时候被重启打断。定时器脱离 SSH 会话，连接断了它也照样会触发。
    """
    unit = f"cwq-reboot-{time.strftime('%Y%m%d%H%M%S')}"
    proc = run(
        ["systemd-run", f"--on-active={delay}", f"--unit={unit}", "/bin/systemctl", "reboot"],
        timeout=60,
    )
    if proc.returncode != 0:
        note = (proc.stderr or proc.stdout or "").strip().splitlines()
        return False, f"重启没排上：{note[-1] if note else proc.returncode}"
    return True, f"已排定 {delay} 秒后重启（让内核更新生效）"


def verify_after_reboot() -> int:
    """重启之后跑一次：服务都回来了吗、新内核真的换上了吗。

    重启会把 SSH 会话掐断，所以这件事**必须**在重启后单独跑一次
    （定时任务在机器回来后调用 ``--verify-only``）。核验不过要发邮件 ——
    那说明机器起来了但业务没起来，比没重启更糟。

    **要等一等再下结论**：SSH 一回来就查，应用很可能还在 ``activating``，
    一次采样会把「还没起完」误判成「起不来」，天天发假告警。
    所以最多重试 ``VERIFY_RETRIES`` 次、每两次隔 ``VERIFY_INTERVAL`` 秒。
    """
    checks: list[Check] = []
    for attempt in range(VERIFY_RETRIES):
        checks = health_checks()

        running = os.uname().release
        newest = newest_kernel()
        checks.append(
            Check("内核版本", not newest or running == newest, f"运行 {running} / 已装 {newest or '?'}")
        )

        # 只有这三个服务的失败算核验失败。别的单元（这台机上就有历史遗留的
        # socket 单元会撞启动限额）列出来给人看，但不据此报警 ——
        # 否则每天一封「核验未通过」，真异常会被当成又一次假红。
        proc = run(["systemctl", "--failed", "--no-legend", "--plain"], timeout=30)
        failed_units = [line.split()[0] for line in proc.stdout.splitlines() if line.strip()]
        ours = [u for u in failed_units if u.split(".")[0] in ("nginx", "postgresql", "cwq-api")]
        checks.append(
            Check(
                "失败的服务",
                not ours,
                ("、".join(failed_units) if failed_units else "无"),
            )
        )

        if not [c for c in checks if not c.ok]:
            break
        if attempt + 1 < VERIFY_RETRIES:
            log(f"第 {attempt + 1} 次核验未过，{VERIFY_INTERVAL} 秒后再试…")
            time.sleep(VERIFY_INTERVAL)

    boot = run(["uptime", "-s"], timeout=30).stdout.strip()
    bad = [c for c in checks if not c.ok]
    report = {
        "host": os.uname().nodename,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "booted_at": boot,
        "checks": [vars(c) for c in checks],
        "ok": not bad,
    }
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    verified = STATE_DIR / "last-verify.json"
    lines = [
        f"重启后核验（{report['host']}）",
        "",
        f"时间：{report['checked_at']}",
        f"本次开机：{boot or '（读不到）'}",
        "",
        "检查项：",
        *[f"  {'✓' if c.ok else '✗'} {c.name}：{c.detail}" for c in checks],
        "",
    ]
    text = "\n".join(lines)
    (STATE_DIR / "last-verify.txt").write_text(text, encoding="utf-8")
    if not bad:
        # 核验过了才清掉「排过重启、等核验」的标记 —— 下次常规跑据此判断
        # 上一次排的重启有没有人看过。
        try:
            (STATE_DIR / "reboot-pending.json").unlink()
        except OSError:
            pass
    print(text)

    if bad:
        state = {
            "email_subject": f"【环境更新】⚠️ 生产机 {report['host']} 重启后核验未通过",
            "email_body": text + "\n需要人工介入：以上服务没有正常起来。",
        }
        verified.write_text(
            json.dumps({**report, **state}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        notify_to(verified)
    else:
        verified.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 1 if bad else 0


# ---------------------------------------------------------------------------
# 「这个更新修的是什么漏洞、有多严重」
# ---------------------------------------------------------------------------
#
# 功能类升级（nginx 1.31 → 1.32 那种）默认只报不改 —— 但**如果它修的是
# 重大漏洞，就该直接装**（用户明确授权：「修复重大漏洞的更新，可以直接更新，
# 不要询问我的意见」）。
#
# 判据用两个来源，都是机器可读的：
#
# 1. **候选版本自己的 changelog**（在 deb 里，``/usr/share/doc/<pkg>/changelog.Debian.gz``）
#    —— Debian 的 changelog 首行带 ``urgency=high|critical|medium|low``，
#    条目里写明 ``CVE-xxxx-xxxx``。这是发行版自己的判断。
# 2. **CVE 官方接口**（cveawg.mitre.org，公开无 key）—— 给出 CVSS 评分与严重度。
#
# 两边都拿不到时**只报不改**：核实不了就保守，这是装生产包的前提。


def deb_version_in_filename(name: str, version: str, filename: str) -> bool:
    """deb 文件名里是否是要找的那个版本。

    apt 存文件名时会把 epoch 的冒号写成 ``%3a``（``openssh_1%3a10.0p1-…``），
    所以两种写法都要认。
    """
    if not filename.startswith(f"{name}_"):
        return False
    return version in filename or version.replace(":", "%3a") in filename


def download_deb(name: str, version: str, target_dir: Path) -> str:
    """下载指定版本的 deb 到 ``target_dir``，返回文件路径（失败返回空串）。

    先用 ``--print-uris`` 问大小再下 —— 有些包一个 deb 几百 MB，
    为了核实一条 changelog 把它拉到生产机上不划算。
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    probe = run(
        ["apt-get", "download", "--print-uris", f"{name}={version}"], timeout=120
    )
    if probe.returncode != 0:
        return ""
    size = 0
    for line in probe.stdout.splitlines():
        for token in line.split():
            if token.isdigit():
                size = max(size, int(token))
    if size > MAX_DEB_BYTES:
        log(f"⚠️  {name}={version} 的 deb 有 {size // 1024 // 1024}MB，太大，不查 changelog")
        return ""

    proc = run(
        ["apt-get", "download", f"{name}={version}"],
        timeout=600,
        cwd=str(target_dir),
    )
    if proc.returncode != 0:
        return ""
    for deb in sorted(target_dir.glob(f"{name}_*.deb"), key=lambda p: p.stat().st_mtime):
        if deb_version_in_filename(name, version, deb.name):
            return str(deb)
    return ""


def read_deb_changelog(deb_path: str) -> str:
    """从 deb 里取出 ``changelog.Debian.gz`` 的文本。

    **优先精确的那一份**：有些包会带 ``changelog.Debian.2.gz``（旧版本的
    changelog），而它按字母序排在 ``changelog.Debian.gz`` **前面** ——
    读到旧的那份就找不到当前版本的条目了。
    """
    try:
        proc = subprocess.Popen(
            ["dpkg-deb", "--fsys-tarfile", deb_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return ""
    text = ""
    fallback = ""
    try:
        with proc.stdout:
            with tarfile.open(fileobj=proc.stdout, mode="r|*") as tar:
                for member in tar:
                    base = member.name.rsplit("/", 1)[-1]
                    exact = base == "changelog.Debian.gz"
                    rotated = bool(re.fullmatch(r"changelog\.Debian\.\d+\.gz", base))
                    if not (exact or rotated):
                        continue
                    fh = tar.extractfile(member)
                    if fh is None:
                        continue
                    raw = fh.read()
                    try:
                        content = gzip.decompress(raw).decode("utf-8", "replace")
                    except (OSError, EOFError, zlib.error):
                        content = raw.decode("utf-8", "replace")
                    if exact:
                        text = content
                        break
                    if not fallback:
                        fallback = content
    except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        # 坏 deb / 截断的 tar / 符号链接成员 —— 解析不了就当「读不到」，
        # **不能把整趟更新带崩**：这只是核实漏洞的一步，不是装包本身。
        log(f"⚠️  读 changelog 失败（{deb_path.rsplit('/', 1)[-1]}）：{exc}")
    proc.wait(timeout=60)
    return text or fallback


def parse_changelog_entry(text: str, version: str) -> tuple[str, list[str]]:
    """从 changelog 全文里挑出**候选版本**那一条，返回 ``(urgency, CVE 列表)``。

    changelog 的结构是「一条条记录，每条以 `` -- 维护者`` 开头」::

        openssl (3.5.7-1~deb13u3) trixie-security; urgency=medium
          * CVE-2026-84782 ("...")
          * CVE-2026-35189 ("...")
         -- Debian OpenSSL Maintainers <x@y>  Wed, 11 Nov 2026 10:56:30 +0000

    要找的是候选版本那一条 —— 不是已装版本那条（那是旧版本的信息）。

    注意：按 `` -- `` 切开后，每一段的**开头是上一条的维护者行**，
    版本头在段中间 —— 所以要在整段里找版本头，CVE 只取版本头**之后**的。
    """
    head_re = re.compile(rf"^\S+\s+\({re.escape(version)}\)\s.*$", re.M)
    for chunk in re.split(r"(?m)^ -- ", text):
        m = head_re.search(chunk)
        if not m:
            continue
        head = m.group(0)
        urgency = ""
        u = re.search(r"urgency=([a-z]+)", head)
        if u:
            urgency = u.group(1)
        cves = sorted(set(CVE_ID.findall(chunk[m.end():])))
        return urgency, cves
    return "", []


def changelog_entry(pkg: str, version: str, work_dir: Path) -> tuple[str, list[str]]:
    """取候选版本那一条 changelog，返回 ``(urgency, CVE 列表)``。

    拿不到就返回空 —— 调用方据此认定「核实不了」，保守起见不改。
    **任何异常都吞掉**：这一步只是核实漏洞，读不动就当没读到，
    不能把当天的整趟更新带崩。
    """
    deb = ""
    try:
        deb = download_deb(pkg, version, work_dir)
        if not deb:
            return "", []
        text = read_deb_changelog(deb)
        if not text:
            return "", []
        return parse_changelog_entry(text, version)
    except Exception as exc:  # noqa: BLE001 —— 见 docstring：核实失败不该中断更新
        log(f"⚠️  核实 {pkg} 的 changelog 出错：{exc}")
        return "", []
    finally:
        if deb:
            try:
                os.unlink(deb)
            except OSError:
                pass


def _cve_cache() -> dict:
    path = STATE_DIR / "cve-cache.json"
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            # 缓存文件被手工改坏成列表/标量时别把整趟跑崩。
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}
    return {}


def cve_max_cvss(cve_id: str) -> float | None:
    """查一个 CVE 的最高 CVSS 评分（查不到返回 ``None``）。

    结果缓存在 ``/var/lib/cwq-env-upgrade/cve-cache.json`` ——
    同一个 CVE 不会反复去问接口。
    """
    cache = _cve_cache()
    if cve_id in cache:
        value = cache[cve_id].get("score")
        return float(value) if value is not None else None

    proc = run(["curl", "-sS", "--max-time", "20", f"{CVE_API}{cve_id}"], timeout=40)
    score: float | None = None
    if proc.returncode == 0 and proc.stdout.strip().startswith("{"):
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            data = {}
        containers = data.get("containers", {})
        for holder in [containers.get("cna", {})] + list(containers.get("adp", [])):
            for metric in holder.get("metrics", []) or []:
                if not isinstance(metric, dict):
                    continue
                for value in metric.values():
                    if not isinstance(value, dict):
                        continue
                    raw = value.get("baseScore")
                    if isinstance(raw, (int, float)):
                        score = max(score or 0.0, float(raw))
    # **查不到就不缓存**：接口超时、网络断一次，不能变成「这个 CVE 永远没评分」——
    # 那会让一个重大漏洞永远进不了自动安装。下次再问一遍。
    if score is None:
        return None
    cache[cve_id] = {"score": score, "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "cve-cache.json").write_text(
            json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass
    return score


def judge_cve_fix(
    urgency: str, cves: list[str], scores: dict[str, float | None]
) -> tuple[bool, str]:
    """给定 urgency / CVE 列表 / 各 CVE 的 CVSS，判定是不是「重大漏洞」。

    纯函数 —— 判定规则钉在这里，单元测试也钉在这里。

    判定顺序：
    1. changelog 里写了 ``urgency=high|critical|emergency`` → 重大
       （发行版自己的判断，比我们猜得准）；
    2. 提到了 CVE，且某个 CVE 的 CVSS ≥ 7.0 → 重大；
    3. 提到了 CVE 但严重度不明或偏低 → **不是**重大（只报不改）；
    4. 没提到 CVE → 不是（这就是一次功能升级）。
    """
    if not cves:
        if urgency in MAJOR_URGENCY:
            return True, f"changelog 标了 urgency={urgency}"
        return False, ""
    if urgency in MAJOR_URGENCY:
        return True, f"修复重大漏洞（urgency={urgency}）：{'、'.join(cves)}"
    known = [(c, scores[c]) for c in cves if scores.get(c) is not None]
    high = [(c, s) for c, s in known if s >= MAJOR_CVSS]
    if high:
        detail = "、".join(f"{c}（CVSS {s}）" for c, s in high)
        return True, f"修复重大漏洞：{detail}"
    if known:
        detail = "、".join(f"{c}（CVSS {s}）" for c, s in known)
        return False, f"只修了非重大漏洞：{detail}"
    return False, f"changelog 提到 {len(cves)} 个 CVE，严重度没查到"


def major_cve_fix(pkg: str, version: str, work_dir: Path) -> tuple[bool, str]:
    """这个候选版本是不是在修**重大漏洞**。

    返回 ``(是否重大, 说明)``。说明在「不是重大」时也要给 ——
    报告里要写清楚「核实过，确实只是小漏洞」，和「没核实成」是两回事。
    """
    urgency, cves = changelog_entry(pkg, version, work_dir)
    scores = {cve: cve_max_cvss(cve) for cve in cves}
    return judge_cve_fix(urgency, cves, scores)


def promote_major_cve_fixes(candidates: list[Candidate]) -> None:
    """功能升级候选里，修了重大漏洞的直接升级成「自动装」。

    用户明确授权：「修复重大漏洞的更新，可以直接更新，不要询问我的意见」。

    核实要下 deb、问 CVE 接口 —— 慢且费流量，所以每次只核实一部分，
    但**轮流**核实（游标存在状态目录里），否则排在后面的候选永远轮不到。
    """
    held = [c for c in candidates if c.verdict == "report"]
    if not held:
        return
    held.sort(key=lambda c: c.name)
    cursor_file = STATE_DIR / "cve-cursor.json"
    offset = 0
    if cursor_file.exists():
        try:
            offset = int(json.loads(cursor_file.read_text(encoding="utf-8")).get("offset", 0))
        except (OSError, ValueError, TypeError):
            offset = 0
    total = len(held)
    offset %= total
    picked = [held[(offset + i) % total] for i in range(min(CVE_CHECK_MAX, total))]
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        cursor_file.write_text(
            json.dumps({"offset": (offset + len(picked)) % total}), encoding="utf-8"
        )
    except OSError:
        pass
    if total > len(picked):
        log(f"这次核实 {len(picked)}/{total} 个功能升级候选（轮流核实，剩下几个下回再说）")

    work_dir = STATE_DIR / "cvework"
    for c in picked:
        try:
            is_major, note = major_cve_fix(c.name, c.candidate, work_dir)
        except Exception as exc:  # noqa: BLE001 —— 核实失败只该影响这一个包
            log(f"⚠️  核实 {c.name} 的漏洞时出错：{exc}")
            continue
        if is_major:
            c.verdict = "auto"
            c.promoted = True
            c.reason = f"功能升级，但修了重大漏洞 → {note}（用户授权直接装）"
            log(f"⚡ {c.name} {c.installed} → {c.candidate}：{c.reason}")
        elif note:
            c.reason = f"{c.reason}；核实过：{note}"


# ---------------------------------------------------------------------------
# 报告与通知
# ---------------------------------------------------------------------------


def build_email(report: dict) -> tuple[str, str]:
    """拼一封邮件（主题 + 正文）。**只有有事发生时才发**。"""
    applied = report.get("applied", [])
    held = report.get("report_only", [])
    failed = report.get("failed", [])
    checks = report.get("checks", [])

    lines = [f"生产机环境自动更新报告（{report.get('host', '')}）", ""]
    lines.append(f"时间：{report.get('finished_at', '')}")

    if applied:
        lines.append("")
        lines.append(f"已自动安装 {len(applied)} 个安全类更新：")
        for item in applied:
            lines.append(f"  · {item['name']}  {item['from']} → {item['to']}（{item['reason']}）")
    else:
        lines.append("")
        lines.append("没有需要自动安装的安全更新。")

    would = report.get("would_apply") or []
    if would:
        lines.append("")
        lines.append(f"只读模式：以下 {len(would)} 个判定为「可自动安装」，本次**没有装**：")
        for item in would:
            lines.append(f"  · {item['name']}  {item['from']} → {item['to']}（{item['reason']}）")

    if held:
        lines.append("")
        lines.append(f"以下 {len(held)} 个是功能类升级，**只报不改**，需要人工判断：")
        for item in held:
            lines.append(f"  · {item['name']}  {item['from']} → {item['to']}（{item['reason']}）")

    bad = [c for c in checks if not c["ok"]]
    if bad:
        lines.append("")
        lines.append("健康检查未通过：")
        for c in bad:
            lines.append(f"  ✗ {c['name']}：{c['detail']}")

    if failed:
        lines.append("")
        lines.append(f"失败的包 {len(failed)} 个：" + "、".join(f["name"] for f in failed))

    pending = report.get("reboot_required") or []
    if pending:
        lines.append("")
        lines.append("⚠️ 这台机**攒着一个待重启**，以下改动要重启后才生效：")
        for name in pending:
            lines.append(f"  · {name}")
        if report.get("reboot"):
            lines.append(f"  → {report['reboot']}")
        else:
            lines.append("  （本次没重启：手动跑、只读模式，或不是定时任务那次）")

    if report.get("verify_pending_since"):
        lines.append("")
        lines.append(
            f"⚠️ 上次（{report['verify_pending_since']}）排定过重启，但**没有核验记录** ——"
            " 这次的健康检查就是在补那一次。"
        )

    if report.get("rollback"):
        lines.append("")
        lines.append(f"回滚：{report['rollback']}")

    lines.append("")
    lines.append(f"详情：{REPORT_TXT}")
    if applied:
        subject = f"【环境更新】生产机 {report.get('host', '')}：{len(applied)} 个安全更新已装"
    else:
        subject = f"【环境更新】生产机 {report.get('host', '')}：无安全更新"
        if held:
            subject += f"，{len(held)} 个待人工判断"
    if report.get("reboot_planned"):
        subject += "，稍后重启"
    return subject, "\n".join(lines)


def write_report(report: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT_TXT.write_text(
        "\n".join(
            [
                f"生成时间：{report.get('finished_at', '')}",
                f"主机：{report.get('host', '')}",
                f"包列表刷新：{report.get('apt_update', {}).get('note', '')}",
                "",
                f"自动安装 {len(report.get('applied', []))} 个：",
                *[
                    f"  · {c['name']}  {c['from']} → {c['to']}  （{c['reason']}）"
                    for c in report.get("applied", [])
                ],
                "",
                f"只读模式下判定为可装 {len(report.get('would_apply', []))} 个（本次未装）：",
                *[
                    f"  · {c['name']}  {c['from']} → {c['to']}  （{c['reason']}）"
                    for c in report.get("would_apply", [])
                ],
                "",
                f"只报不改 {len(report.get('report_only', []))} 个：",
                *[
                    f"  · {c['name']}  {c['from']} → {c['to']}  （{c['reason']}）"
                    for c in report.get("report_only", [])
                ],
                "",
                f"失败 {len(report.get('failed', []))} 个："
                + ("、".join(c["name"] for c in report.get("failed", [])) or "无"),
                "",
                "健康检查：",
                *(
                    [
                        f"  {'✓' if c['ok'] else '✗'} {c['name']}：{c['detail']}"
                        for c in report.get("checks", [])
                    ]
                    or ["  （本次没跑 —— 没有装包，也没到要重启的那一步）"]
                ),
                f"回滚：{report.get('rollback') or '（未触发）'}",
                "",
                "待重启（重启后才生效的改动）："
                + ("、".join(report.get("reboot_required", [])) or "无"),
                f"重启：{report.get('reboot') or '（本次没重启）'}",
                "",
            ]
        ),
        encoding="utf-8",
    )
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(
                f"{report.get('finished_at', '')} 自动安装 {len(report.get('applied', []))} 个 / "
                f"只报 {len(report.get('report_only', []))} 个 / "
                f"失败 {len(report.get('failed', []))} 个\n"
            )
    except OSError as exc:
        print(f"⚠️  日志写不进去：{exc}", file=sys.stderr)


NOTIFY_CODE = """
import json, sys
from app.notify.events import dispatch
with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
sys.exit(0 if dispatch("ENV_UPGRADE", data["email_subject"], data["email_body"]) else 2)
"""


def notify(report: dict) -> bool:
    """用应用自己的 SMTP 通道把报告发出去。"""
    return notify_to(REPORT_JSON)


def notify_to(path: Path) -> bool:
    """把 ``path`` 这份 JSON 的 ``email_subject`` / ``email_body`` 发出去。

    - **以应用用户（cwq）身份跑**，别以 root 跑：应用的日志文件是 cwq 的，
      root 建出来的新日志文件会让应用之后写不进去。
    - 发不出去**不算失败**：邮件通道坏了不该把整个更新流程判成失败。
    """
    python = APP_DIR / ".venv" / "bin" / "python"
    if not python.exists():
        log("⚠️  找不到应用 venv，跳过邮件通知")
        return False
    try:
        pw = pwd.getpwnam(APP_USER)
    except KeyError:
        log(f"⚠️  找不到用户 {APP_USER}，跳过邮件通知")
        return False

    def drop_privs() -> None:
        os.setgid(pw.pw_gid)
        os.setuid(pw.pw_uid)

    try:
        proc = subprocess.run(
            [str(python), "-c", NOTIFY_CODE, str(path)],
            cwd=str(APP_DIR),
            capture_output=True,
            text=True,
            timeout=120,
            preexec_fn=drop_privs,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"⚠️  邮件没发出去（不影响本次更新）：{exc}")
        return False
    if proc.returncode == 0:
        log("邮件已发出")
        return True
    log(f"⚠️  邮件没发出去（不影响本次更新）：{(proc.stderr or '').strip()[-200:]}")
    return False


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------


def main() -> int:
    parser = argparse.ArgumentParser(description="生产机环境自动更新")
    parser.add_argument("--dry-run", action="store_true", help="只判定不安装")
    parser.add_argument("--report-only", action="store_true", help="只报不改（不安装任何包）")
    parser.add_argument("--no-notify", action="store_true", help="不发邮件")
    parser.add_argument(
        "--allow-reboot",
        action="store_true",
        help="内核更新需要重启时，在凌晨窗口（0–4 点）自动重启",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="只看重启后服务是否都回来了（不装包、不查更新）",
    )
    args = parser.parse_args()

    if os.geteuid() != 0:
        print("必须以 root 运行（要装包、要重启服务）", file=sys.stderr)
        return 2

    if args.verify_only:
        return verify_after_reboot()

    # 同一时刻只许跑一个（两个同时 apt 会互锁）
    lock = STATE_DIR / ".lock"
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        import fcntl

        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("已经有另一个实例在跑，跳过", file=sys.stderr)
        return 0

    report: dict = {
        "host": os.uname().nodename,
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }

    # 上一次排了重启，但没有人跑过 --verify-only（那台 Mac 睡眠、任务没回来）。
    # 不能让它悄悄消失：机器可能带着挂掉的服务起来，谁都不知道。
    marker = STATE_DIR / "reboot-pending.json"
    if marker.exists():
        try:
            report["verify_pending_since"] = json.loads(
                marker.read_text(encoding="utf-8")
            ).get("at", "")
        except (OSError, ValueError, AttributeError):
            report["verify_pending_since"] = "（时间读不到）"
        log("⚠️  上次排了重启，但没看到核验记录 —— 这次的健康检查就是在补那一次")

    log("刷新包列表…")
    ok, note = apt_update()
    report["apt_update"] = {"ok": ok, "note": note}
    if not ok:
        log(f"⚠️  apt-get update 失败（{note}），按现有列表继续")

    candidates = upgradable() + kernel_metapackage_candidates()
    for c in candidates:
        if not c.suite:
            c.suite = candidate_suite(c.name)
        classify(c)

    # 例外：功能升级默认只报不改，但它要是修了**重大漏洞**，就升级成
    # 「自动装」—— 用户明确授权（「可以直接更新，不要询问我的意见」）。
    promote_major_cve_fixes(candidates)

    auto = [c for c in candidates if c.verdict == "auto"]
    held = [c for c in candidates if c.verdict == "report"]
    skipped = [c for c in candidates if c.verdict == "skip"]
    log(f"可升级 {len(candidates)} 个：自动装 {len(auto)}、只报不改 {len(held)}、跳过 {len(skipped)}")

    applied: list[Candidate] = []
    failed: list[Candidate] = []
    rollback_note = ""

    if args.report_only or args.dry_run:
        log("--report-only/--dry-run：不安装任何包")
        # 只读模式下「本来会装哪些」是**这次跑出来的主要信息** ——
        # 不写进报告，这趟跑就等于白跑（报告里一片「无更新」，
        # 实际有 6 个安全更新在等着）。
        report["would_apply"] = [c.as_dict() for c in auto]
    elif auto:
        snapshot(auto)
        applied = apply_packages(auto)
        failed = [c for c in auto if c.failed]
        changed = [c.name for c in applied if c.applied]
        if changed:
            restarted = restart_services(changed)
            log(f"已重启：{' '.join(restarted) if restarted else '（无）'}")
            report["restarts"] = restarted
        checks = health_checks()
        report["checks"] = [vars(c) for c in checks]
        bad = [c for c in checks if not c.ok]
        if bad:
            # 检查不过 → 停，不继续做任何切换；**所有**服务包都回滚
            # （nginx 和 PG 一起升级时只回滚一个，等于留了一半新版本在机器上）。
            log(f"❌ 健康检查未通过：{'、'.join(c.name for c in bad)}")
            notes = []
            for c in applied:
                if c.name not in SERVICE_OF_PACKAGE:
                    continue
                ok_rb, note = rollback(c.name, c.installed)
                notes.append(note)
                log(f"回滚 {c.name}：{note}")
            if notes:
                # 回滚之后再查一眼 —— 别让「已回滚」和「检查还是红的」并排放着，
                # 让人以为问题已经解决了。
                after = health_checks()
                still_bad = [c.name for c in after if not c.ok]
                report["checks_after_rollback"] = [vars(c) for c in after]
                notes.append(
                    "回滚后再查："
                    + ("仍有问题 —— " + "、".join(still_bad) if still_bad else "全部恢复")
                )
            else:
                notes.append("没有可回滚的服务包（失败的包不提供服务）")
            rollback_note = "；".join(notes)
            report["rollback"] = rollback_note
            failed.extend(c for c in applied if c.applied)
    else:
        report["checks"] = []

    report["applied"] = [c.as_dict() for c in applied if c.applied]
    report["report_only"] = [c.as_dict() for c in held]
    report["skipped"] = [c.as_dict() for c in skipped]
    report["failed"] = [c.as_dict() for c in failed]
    report["reboot_required"] = reboot_required()

    # 重启决策。三个必要条件：有东西等着重启、这次是「自动」跑（带了
    # --allow-reboot）、而且在凌晨窗口里。健康检查有失败项就绝不重启 ——
    # 机器都还没健康，重启只会把问题放大。
    reboot_planned = False
    if report["reboot_required"] and args.allow_reboot and not (args.report_only or args.dry_run):
        # **空列表不等于全过**：没装包的那些晚上根本没跑过健康检查。
        # 要重启就得先真的查一遍 —— 别拿「没检查」当「检查通过」。
        if not report.get("checks"):
            report["checks"] = [vars(c) for c in health_checks()]
        hour = time.localtime().tm_hour
        if report["failed"] or any(not c["ok"] for c in report.get("checks", [])):
            report["reboot"] = "有失败项，不重启"
        elif not in_reboot_window(hour):
            report["reboot"] = f"现在 {hour} 点，不在允许重启的窗口（0–4 点）—— 留给人"
        else:
            reboot_planned = True
            report["reboot"] = f"约 {REBOOT_DELAY} 秒后重启（发信成功后才排定）"
    report["reboot_planned"] = reboot_planned

    report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S %Z")

    subject, body = build_email(report)
    report["email_subject"] = subject
    report["email_body"] = body
    write_report(report)

    # 要重启也算「有事发生」—— 否则机器悄无声息地重启了，用户还不知道。
    # 重启没排上同样要发：「机器不会重启了」是需要人知道的事实。
    need_mail = bool(
        report["applied"]
        or report["failed"]
        or report["report_only"]
        or reboot_planned
    )
    mailed = None
    if need_mail and not args.no_notify and not args.dry_run and not args.report_only:
        mailed = notify(report)
    report["notify"] = "off" if mailed is None else ("ok" if mailed else "failed")

    exit_code = 1 if report["failed"] else 0
    if reboot_planned:
        if mailed is not True:
            # **重启前必须有通知**：唯一的通知渠道没发出去（或这次被 --no-notify
            # 关掉了），就不重启。机器继续带着待生效的内核跑一晚，明晚的跑批会再报一次。
            why = "本次用了 --no-notify" if mailed is None else "邮件发不出去"
            report["reboot"] = f"{why} —— 不重启（重启前必须先通知到人）"
            exit_code = 3
        else:
            # 发信这一行在上面，重启排在这一行 —— 顺序不能反。
            ok_rb, note_rb = schedule_reboot()
            report["reboot"] = note_rb
            if ok_rb:
                (STATE_DIR / "reboot-pending.json").write_text(
                    json.dumps(
                        {"at": report["finished_at"], "from_run": report.get("started_at", "")},
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            else:
                # 「该重启却没排上」不是一次成功的运行。
                exit_code = 3
            log(note_rb)
        write_report(report)

    print()
    print(subject)
    print(body)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
