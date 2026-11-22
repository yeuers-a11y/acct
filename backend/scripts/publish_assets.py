#!/usr/bin/env python
"""把前端静态资源发布到 OSS（CDN 的源站）。

    # 试跑：只看会传什么，不写一个字节
    cd /www/wwwroot/acct.xins.live/backend
    .venv/bin/python scripts/publish_assets.py --dist ../frontend/dist --dry-run

    # 真传
    .venv/bin/python scripts/publish_assets.py --dist ../frontend/dist

--------------------------------------------------------------------------------
它解决的是什么
--------------------------------------------------------------------------------
CDN 的源站是 OSS 桶时，静态资源要**先在桶里**。有两种到桶里的办法：

* **镜像回源**（懒）：源站有就回源抓一次，抓到的东西存进桶。**第一次访问
  仍然是冷的** —— 那一刻源站要现出这份字节，而源站的出网很窄。
* **发布时上传**（勤）：发布就把产物推上去，第一次访问直接命中。

本脚本做第二种。它是第一种之外的**加速**，不是替代 —— 镜像回源仍然兜底，
所以上传失败不必让发布停下来（``deploy.sh`` 目前是失败即停的，见那边的说明）。

--------------------------------------------------------------------------------
**对象键 = 站点上的 URL 路径**（``assets/index-xxx.js``）
--------------------------------------------------------------------------------
CDN 拿请求的 URL 路径当对象键去桶里取。两边对不上就是一次 404 加一次回源
—— 上传白做了。**所以不加任何前缀**（早先的默认值 ``acct-web`` 是按
「桶里只放站点资源」想的，与实际布局不符）。

--------------------------------------------------------------------------------
配置从哪儿来
--------------------------------------------------------------------------------
**库里那份才是真的。** 生产上那套 OSS 凭据在「系统管理 → 数据安全」里，
部署机上**没有** ``OSS_*`` 环境变量 —— 只认环境变量的话，这个脚本在生产上
永远报「参数不全」。

取值顺序：**命令行 > 环境变量 > 数据库**。数据库读不到（没配库、库连不上）
不算错，退回环境变量继续。

--------------------------------------------------------------------------------
增量
--------------------------------------------------------------------------------
桶里已有的键**跳过**。这只对带内容哈希的资源成立：``index-abc123.js`` 的
键里带内容摘要，**键在 = 内容对**，跳过不会传错。

``index.html`` / ``runtime-config.js`` **不带哈希**，每次发布都要重传
（``--include-html`` 才会带上它们）。

--------------------------------------------------------------------------------
不传 ``br/`` 那棵树
--------------------------------------------------------------------------------
构建期会压一份 brotli（``frontend/scripts/precompress.mjs``），放在
``dist/br/`` 平行目录里，**站点不引用它** —— 那是给 nginx 用的。而 CDN
自己在边缘压（实测同一个对象，浏览器带 ``Accept-Encoding: gzip`` 时边缘
压好再发）。传上去只是多几百个没人要的键。
"""
from __future__ import annotations

import argparse
import mimetypes
import os
import sys
from pathlib import Path

#: 构建期预压缩目录（不传，见文件头）。
BR_DIR = "br"


def _db_config() -> dict[str, str]:
    """读库里那套 OSS 配置（生产上它才是真的）。

    **读不到不算错** —— 退回命令行与环境变量继续。刚装好的机器、没配库的
    开发环境都属正常情况。
    """
    try:
        root = str(Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)
        from app.backup.config import oss_config
        from app.core.db import SessionLocal

        with SessionLocal() as db:
            return oss_config(db)
    except Exception as exc:  # noqa: BLE001 — 读不到就当没有
        print(f"⚠️ 读不到库里的 OSS 配置（{type(exc).__name__}: {exc}）", file=sys.stderr)
        return {}


def oss_settings(args: argparse.Namespace) -> dict[str, str]:
    """取 OSS 参数：**命令行 > 环境变量 > 数据库**。

    环境变量名与 ``backend/app/core/config.py`` 里的 Settings 字段同名
    （``OSS_ENDPOINT`` / ``OSS_ACCESS_KEY_ID`` / ...）。

    **没有「前缀」这一项。** 对象键就是 URL 路径（见 :func:`site_key`）；
    库里那个 ``oss_prefix`` 是**备份的命名空间**（生产是 ``backup``），
    拿它当前缀会把站点资源写进备份目录 —— 上传看着成功、CDN 上却没有。

    **「显式给了就用」用 ``None`` 判断，不能用 ``or`` 链**：空串是假值，
    ``or`` 链会让「明确给了空」落回下一级。
    """
    stored = {} if args.no_db else _db_config()

    def pick(flag: str, env: str, key: str) -> str:
        explicit = getattr(args, flag, None)
        if explicit is not None:
            return explicit.strip()
        return (os.environ.get(env, "") or stored.get(key, "")).strip()

    return {
        "endpoint": pick("endpoint", "OSS_ENDPOINT", "endpoint"),
        "access_key_id": pick("access_key_id", "OSS_ACCESS_KEY_ID", "access_key_id"),
        "access_key_secret": pick("access_key_secret", "OSS_ACCESS_KEY_SECRET",
                                   "access_key_secret"),
        "bucket": pick("bucket", "OSS_BUCKET", "bucket"),
    }


def missing(cfg: dict[str, str]) -> list[str]:
    labels = (("endpoint", "Endpoint"), ("access_key_id", "AccessKey ID"),
              ("access_key_secret", "AccessKey Secret"), ("bucket", "Bucket"))
    return [label for key, label in labels if not cfg.get(key)]


def collect(dist: Path, include_html: bool) -> list[tuple[Path, str]]:
    """列出要传的文件与对象键。返回 [(本地路径, 对象键)]。

    **只传 assets/ 目录下的东西**（加上可选的入口 HTML）：
    dist 里别的文件（favicon、robots.txt 之类）由运维按需自行处理 ——
    猜哪些该传、哪些不该传，比不猜更危险。
    """
    files: list[tuple[Path, str]] = []
    assets = dist / "assets"
    if assets.is_dir():
        for path in sorted(assets.rglob("*")):
            if path.is_file():
                files.append((path, str(path.relative_to(dist)).replace(os.sep, "/")))
    if include_html:
        for name in ("index.html", "runtime-config.js"):
            path = dist / name
            if path.is_file():
                files.append((path, name))
    return files


def site_key(key: str) -> str:
    """对象键就是 URL 路径 —— 唯一合法的形状由这里把关。

    **没有「前缀」这个旋钮**：CDN 拿请求路径当对象键取，加前缀就必须在边缘
    配一条改写规则才自洽；没有那条规则，加前缀的后果是**上传成功、CDN 上
    却没有**（一次 404 加一次镜像回源），而且**不报错**。同一个桶里还放着
    备份快照（``backup/``），前缀配错还会把站点资源写进备份命名空间。

    所以只放行 ``collect()`` 会产出的那三种形状。
    """
    if key.startswith("assets/") or key in ("index.html", "runtime-config.js"):
        return key
    raise ValueError(f"对象键不像站点资源：{key}")


def content_type(path: Path) -> str:
    guess, _ = mimetypes.guess_type(path.name)
    return guess or "application/octet-stream"


def cache_control(path: Path, volatile: bool) -> str:
    """入口 HTML 与静态资源的缓存策略**必须不同**。

    HTML 缓存住了 = 新版本上不来（用户拿到旧 HTML → 旧资源 → 界面没变）。
    所以 HTML 走短缓存，静态资源走一年不可变。

    ``runtime-config.js`` 也算 ``volatile`` —— 它不带内容哈希、每套部署都不同
    （API 基址/资源基址），给它一年 immutable 就是「改了不生效」。
    """
    if volatile:
        return "no-cache, must-revalidate"
    return "public, max-age=31536000, immutable"


def _top_prefixes(keys: list[str]) -> list[str]:
    """键集合涉及的一级前缀（``assets/``、``api/print/``…）。

    **不列全桶**：同一个桶里还放着备份快照（``backup/``），全列一次是几百个
    用不上的键，还会让「要传多少」这个数失真。
    """
    out = set()
    for key in keys:
        head = key.split("/", 1)[0]
        if head != key:
            out.add(head + "/")
    return sorted(out)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="把前端静态资源发布到 OSS（CDN 源站）")
    p.add_argument("--dist", required=True, help="前端产物目录")
    # **默认 None**：None = 「没给」，才轮到环境变量与库；空串是「明确给了空」。
    p.add_argument("--endpoint", default=None)
    p.add_argument("--access-key-id", default=None)
    p.add_argument("--access-key-secret", default=None)
    p.add_argument("--bucket", default=None)
    p.add_argument("--include-html", action="store_true",
                   help="连入口 HTML 一起传（页面也托管在 CDN 上时才需要）")
    p.add_argument("--no-db", action="store_true",
                   help="不读数据库（只认命令行与环境变量）")
    p.add_argument("--dry-run", action="store_true", help="只打印，不上传")
    args = p.parse_args(argv)

    dist = Path(args.dist)
    if not (dist / "index.html").is_file():
        print(f"❌ {dist}/index.html 不存在 —— 这不是一个前端产物目录", file=sys.stderr)
        return 2

    files = collect(dist, args.include_html)
    if not files:
        print(f"❌ {dist} 里没有可发布的静态资源（assets/ 是空的？）", file=sys.stderr)
        return 2

    cfg = oss_settings(args)
    absent = missing(cfg)
    if absent:
        print(f"❌ OSS 参数不全，缺：{'、'.join(absent)}", file=sys.stderr)
        print("   可以在命令行给，也可以写进「系统管理 → 数据安全」（库里那份优先），"
              "或部署机的 .env 里写 OSS_ENDPOINT / OSS_ACCESS_KEY_ID / "
              "OSS_ACCESS_KEY_SECRET / OSS_BUCKET。", file=sys.stderr)
        return 2

    total = sum(path.stat().st_size for path, _ in files)
    print(f"  目标：oss://{cfg['bucket']}/")
    print(f"  文件 {len(files)} 个，合计 {total / 1024:.1f} KiB")
    if args.dry_run:
        for path, key in files[:10]:
            print(f"    · {key}  ({path.stat().st_size} B)")
        if len(files) > 10:
            print(f"    · …… 另有 {len(files) - 10} 个")
        print("（试运行，没有上传任何东西）")
        return 0

    try:
        keys = [(path, site_key(key)) for path, key in files]
    except ValueError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2

    try:
        from app.backup import oss_client
    except ImportError:
        print("❌ 读不到 app.backup.oss_client —— 要在 backend 根目录下跑"
              "（.env 是相对当前目录读的）", file=sys.stderr)
        return 2

    try:
        with oss_client.oss_bucket(cfg) as bucket:
            # 增量：桶里已有的键跳过（带内容哈希的资源，键在 = 内容对）。
            present: set[str] = set()
            for prefix in _top_prefixes([key for _, key in keys]):
                present.update(obj.key for obj in
                              oss_client.iter_objects(bucket, prefix=prefix))

            ok = 0
            skipped = 0
            for path, obj_key in keys:
                # 入口 HTML 与 runtime-config.js **不带哈希**，每次都要重传；
                # 其余的键里带内容摘要，**键在 = 内容对**，已在桶里就跳过。
                volatile = obj_key.endswith(".html") or obj_key.endswith("runtime-config.js")
                if not volatile and obj_key in present:
                    skipped += 1
                    continue
                headers = {
                    "Content-Type": content_type(path),
                    "Cache-Control": cache_control(path, volatile),
                }
                oss_client.put_bytes(bucket, obj_key, path.read_bytes(), headers=headers)
                ok += 1
    except Exception as exc:  # noqa: BLE001 — 失败要说清楚是哪一步
        print(f"❌ 上传到 OSS 失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 4

    print(f"  已上传 {ok} 个对象到 oss://{cfg['bucket']}/（跳过 {skipped} 个已存在的）")
    print("  提醒：跨域加载 ES module 必须过 CORS，请确认 OSS bucket 配了")
    print("        允许 GET/HEAD、来源 * 的 CORS 规则；CDN 侧也要能加响应头。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
