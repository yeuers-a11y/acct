#!/usr/bin/env python
"""启动前的 schema / 数据库预检：**在进程起来之前**回答「能不能起」。

**为什么要有这个脚本（它是 2026-10-17 那次「端口在监听但完全不响应」的解药）。**

那天后端「又」没了响应。查下来的链路是：

  1. 开发环境用 ``uvicorn --reload`` 起的。uvicorn 的 **reloader 父进程**自己
     bind 住 :8000 的 LISTEN 套接字，再把它 pickle 给 worker 子进程。
  2. worker 子进程的 ``startup()`` 里调 :func:`assert_schema_ready`。数据库停在
     旧 revision（迁移 head 前进过、``alembic upgrade`` 没跟着跑），于是子进程
     抛 ``SchemaVersionError`` 然后退出。
  3. **父进程还活着，还握着那个 LISTEN 套接字。** 它此刻阻塞在
     ``os_waitpid`` 等那个已经死掉的子进程，所以永远不会有人调 ``accept()``。

结果就是 TCP 三次握手成功（客户端看到 ESTABLISHED）、事件循环健康空闲、
但**一个请求都得不到应答** —— 从外面看跟「服务器彻底卡死」一模一样。
更糟的是 ``SIGTERM`` 也杀不掉它：reloader 的 signal handler 只
``self.should_exit.set()``，而那个 Event 只在 ``pause()`` / ``should_restart()``
里被观察；父进程正卡在 waitpid，事件永远轮不到被看一眼。实测连发两次
SIGTERM 进程纹丝不动，``kill -9`` 之后端口才释放。

**所以闸门必须长在「进程起来之前」。** 这不是洁癖：闸门长在 uvicorn 的
startup 里，意味着每次闸门拦人，生产出来的都是「一个端口在监听、没人应答、
杀不掉」的状态，而不是一条看得懂的报错。

用法（``dev.sh`` 与 systemd 的 ``ExecStartPre=`` 调的是同一个入口）::

    .venv/bin/python scripts/preflight.py

**退出码**（systemd 只关心非零，但分开是为了让人一眼看出是哪一类）::

    0  schema、数据库与编码器都没问题，可以起
    3  schema 版本对不上 —— 要跑 alembic upgrade head（或 stamp，见报错文案）
    4  数据库连不上 —— 查数据库进程/网络/连接串，不是代码的问题
    5  发票页编码器（avifenc）不可用 —— 装 libavif-bin
    1  其它（预检本身坏了，比如 migrations 目录没跟着代码走）

**它不执行任何 DDL。** 理由与 ``schema_version.py`` 的模块注释一致：建表改表
只由 Alembic 负责，启动路径只做版本检查。预检自己偷偷 upgrade，等于把
「迁移要评审」这条纪律又漏掉一次。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# 退出码。写死在这里而不是散在 return 语句旁边：systemd 与 dev.sh 都要读它们。
EXIT_OK = 0
EXIT_SCHEMA = 3
EXIT_DB = 4
EXIT_ENCODER = 5
EXIT_OTHER = 1


def _safe_url(raw: str) -> str:
    """连接串脱敏后打印。

    报错里带连接串是排障最有用的一行，但连接串里带口令。``hide_password=True``
    只挡口令，host/port/库名还得留着 —— 「连不上」和「连错库」是两回事。
    """
    try:
        from sqlalchemy.engine import make_url

        return make_url(raw).render_as_string(hide_password=True)
    except Exception:
        return "（连接串无法解析）"


def check_encoder() -> str | None:
    """发票页编码器可用吗？可以返回 None，否则返回一行给运维看的原因。

    **为什么也要在启动前拦**：缺 avifenc 时服务照常起来，图片端点把
    ``EncoderUnavailable`` 记成 500，预热每小时只留一条 warning ——
    用户看到的是「发票原件加载不出来」。闸门放在这里（systemd 的
    ``ExecStartPre`` 与 ``deploy.sh`` 调的是同一个入口），缺包就是一条
    看得懂的启动失败，现网那份旧代码一秒都不用停。

    顺带做一次 2×2 的冒烟编码：``--stdin``、Cmono y4m、aom 编码器这三样
    缺任何一个，Debian 包装对了但功能不对的情况也能在这里就露出来。
    """
    exe = shutil.which("avifenc")
    if exe is None:
        return "找不到 avifenc —— 装 libavif-bin（apt-get install -y libavif-bin）"
    try:
        version = subprocess.run([exe, "--version"], capture_output=True,
                                 text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"avifenc 跑不起来：{exc}"
    if version.returncode != 0:
        return f"avifenc --version 退出码 {version.returncode}"
    probe = (b"YUV4MPEG2 W2 H2 F25:1 Ip A1:1 Cmono XCOLORRANGE=FULL\nFRAME\n"
             + bytes([0, 128, 255, 64]))
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "probe.avif")
        try:
            proc = subprocess.run(
                # ``--stdin`` 只收 y4m，**不加 ``--input-format``**：Debian
                # libavif 1.2.1 没有那个选项（见 print_pages._avif_bytes）。
                [exe, "--stdin", "-c", "aom", "-q", "70", "-s", "10", out],
                input=probe, capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"avifenc 冒烟编码失败：{exc}"
        if proc.returncode != 0:
            return ("avifenc 冒烟编码失败（退出码 "
                    f"{proc.returncode}）：{proc.stderr.decode('utf-8', 'replace')[:200]}")
        with open(out, "rb") as handle:
            head = handle.read(12)
    if head[4:12] != b"ftypavif":
        return "avifenc 的输出不是 AVIF —— 这个 libavif 可能没编进 aom"
    return None


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    quiet = "--quiet" in argv

    encoder_error = check_encoder()
    if encoder_error is not None:
        print("✗ 发票页编码器不可用，服务**不能起**：", file=sys.stderr)
        print(f"  {encoder_error}", file=sys.stderr)
        print("  发票页要靠它编 AVIF；缺了它，打印与原件预览都会是一张裂图。",
              file=sys.stderr)
        return EXIT_ENCODER
    if not quiet:
        print("  ✓ avifenc 就绪")

    from app.core.config import settings
    from app.core.schema_version import SchemaVersionError, assert_schema_ready

    try:
        revision = assert_schema_ready()
    except SchemaVersionError as exc:
        print("✗ schema 版本对不上，服务**不能起**（这一步在起进程之前拦的）：",
              file=sys.stderr)
        print(str(exc), file=sys.stderr)
        return EXIT_SCHEMA
    except Exception as exc:
        # 走到这里说明连「版本对不对」这一步都没做完 —— 绝大多数是数据库连不上。
        # 必须和 SchemaVersionError 分开报：前者的动作是「跑 alembic」，
        # 后者的动作是「先看数据库活着没」，混成一句话就会把人引到错误的路上。
        name = type(exc).__name__
        if name.startswith(("OperationalError", "InterfaceError", "DBAPIError")) or \
                "OperationalError" in name:
            print("✗ 连不上数据库，服务**不能起**：", file=sys.stderr)
            print(f"  {name}: {exc}", file=sys.stderr)
            print(f"  连接串（已隐去口令）：{_safe_url(settings.database_url)}",
                  file=sys.stderr)
            print("  先确认：数据库容器/进程活着吗？端口通吗？.env 里的连接串对吗？",
                  file=sys.stderr)
            return EXIT_DB
        print(f"✗ schema 预检本身失败了（不是版本对不上）：{name}: {exc}",
              file=sys.stderr)
        print("  这通常意味着部署不完整 —— migrations/ 目录没跟着代码走。",
              file=sys.stderr)
        return EXIT_OTHER

    if not quiet:
        print(f"  ✓ schema 就绪（数据库 revision {revision}）")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
