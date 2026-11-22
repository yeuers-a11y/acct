"""把「参与打印」的资源预热进 OSS（CDN 的源站）。

**为什么要有这个任务。** 打一次印要上百张发票页同时从 CDN 取（实测一个月份
162 张）。第一次取的那批**每个都是冷回源**：CDN → OSS → 镜像回源到源站 →
源站现渲染。OSS 的镜像回源**超时固定 10 秒**（控制台与 API 都改不了），
而上百个请求一起涌进来时源站出网喂不动（实测单张 125 KB，162 张约 20 MB）——
排在后面的请求超过 10 秒就被判成回源失败，前端于是卡在「发票原件还没加载完」，
**整张打印出不来**。

**为什么是「预热」而不是「让用户等」。** 预热把冷回源挪到没人用的时间，
而且**一个一个来**：每个请求都有完整的 10 秒预算，不会超时。预热完之后，
真实打印那一下全部命中 OSS 与边缘缓存。

**增量靠 OSS 自己说话，不存本地状态表。** 对象键里带着内容摘要（图片）
与版本号（字体），**键在 = 内容对** —— 于是「列一遍已有的键，减去这次该有的」
就是全部的增量判断。状态放在 OSS 里，进程重启、多台 worker 都不会失忆。

**对象键 = 站点上的 URL 路径**（去掉开头的 /）。CDN 的源站就是那个桶，
ESA 拿 URL 路径当对象键取；两边对不上就是一次 404 加一次回源。
"""
from __future__ import annotations

import logging
import mimetypes
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.backup import oss_client
from app.backup.config import oss_config
from app.invoice import storage
from app.invoice.print_pages import (
    INVOICE_IMAGE_URL_PREFIX,
    file_digest,
    page_bytes,
)
from app.models import InvoiceBatch, InvoiceRecord
from app.printing import fonts

log = logging.getLogger("cwq.cdn.warm")

#: 发票页对象键的前缀。
INVOICE_PREFIX = INVOICE_IMAGE_URL_PREFIX.strip("/")

#: 字体对象键的前缀。
FONT_PREFIX = fonts.FONT_URL_PREFIX.strip("/")

#: 静态资源的缓存头。跟 nginx 那边的口径一致（内容寻址 ⇒ 真不可变）。
IMMUTABLE_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable"}

#: 字体分片名从样式表里取。**清单以样式表为准** —— 浏览器只会要
#: @font-face 里引用的那些，目录里多出来的（OFL.txt、manifest.json）不是资源。
_SHARD_RE = re.compile(
    re.escape(fonts.FONT_URL_PREFIX) + r"/v/[0-9a-f]{12}/([^)\"'\s]+)")


def _stamp(path: Path) -> tuple[str, int, int, int] | None:
    """原件的身份（路径 + 修改/变更时间 + 大小）。不存在 → None。

    与 ``print_pages._cache_key`` 取同样的四项 —— 原地换文件（重新导入 /
    重新解析都写同一个 ``batch_{id}.pdf``）必然换掉其中一项。
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path.resolve()), stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


@dataclass(frozen=True)
class PrintAsset:
    """一个要预热进 OSS 的对象。

    ``path`` 是「直接读这个文件」；``page`` 是「现渲染这一页」。
    两者只有一个非空。``stamp`` 是算摘要那一刻的原件身份，渲染完要核对。
    """

    key: str
    path: Path | None = None
    page: tuple[Path, int] | None = None
    stamp: tuple[str, int, int, int] | None = None

    def content_type(self) -> str:
        name = self.path.name if self.path is not None else f"{self.key}.png"
        guess, _ = mimetypes.guess_type(name)
        return guess or "application/octet-stream"

    def read(self) -> bytes | None:
        """取字节；取不到返回 None（**不抛** —— 一张图坏了不该让整轮预热废掉）。"""
        if self.page is not None:
            path, index = self.page
            try:
                data, _width, _height = page_bytes(path, index)
            except Exception as exc:  # noqa: BLE001 —— 单页失败只记日志
                log.warning("预热渲染失败（%s 第 %s 页）：%s", path, index, exc)
                return None
            # **摘要与字节必须来自同一份原件。** 算完摘要再渲染，两步之间原件
            # 被整体换掉时，这里会拿「旧摘要的键」装「新内容的图」；对象带
            # immutable 缓存一年，而且键已存在 ⇒ 后续预热永远跳过它、不纠正。
            # 接口层有同样的核对（``print_invoice_assets._stamp``）。
            if self.stamp is not None and _stamp(path) != self.stamp:
                log.info("预热跳过：原件在摘要与渲染之间被替换（%s 第 %s 页）",
                         path, index)
                return None
            return data
        if self.path is not None:
            try:
                return self.path.read_bytes()
            except OSError as exc:
                log.warning("预热读文件失败（%s）：%s", self.path, exc)
                return None
        return None


def image_assets(db: Session) -> list[PrintAsset]:
    """参与打印的发票页。

    **口径是「谁带着哪张票」**（``invoice_record.voucher_id IS NOT NULL``），
    不是扫目录 —— 目录里可能有没配凭证的票，扫进来只是白传。

    同一份原件只算一次摘要；一张票跨页时按 ``page_span`` 展开成多页。
    """
    rows = db.execute(
        select(InvoiceRecord.batch_id, InvoiceRecord.page_index,
               InvoiceRecord.payload, InvoiceBatch.file_path)
        .join(InvoiceBatch, InvoiceBatch.id == InvoiceRecord.batch_id)
        .where(InvoiceRecord.voucher_id.isnot(None))
    ).all()

    pages: dict[int, tuple[Path, set[int]]] = {}
    for batch_id, page_index, payload, file_path in rows:
        if not file_path:
            continue
        try:
            span = int((payload or {}).get("page_span") or 1)
        except (TypeError, ValueError):
            span = 1
        try:
            path = storage.path_for(file_path)
        except ValueError:
            continue
        _path, wanted = pages.setdefault(batch_id, (path, set()))
        wanted.update(range(max(0, int(page_index or 0)),
                           max(0, int(page_index or 0)) + max(1, span)))

    assets: list[PrintAsset] = []
    for batch_id, (path, wanted) in sorted(pages.items()):
        if not path.is_file():
            continue
        stamp = _stamp(path)
        if stamp is None:
            continue
        try:
            digest = file_digest(path)
        except OSError as exc:
            log.warning("算原件摘要失败（批次 %s）：%s", batch_id, exc)
            continue
        for index in sorted(wanted):
            assets.append(PrintAsset(
                key=f"{INVOICE_PREFIX}/{batch_id}/{index}.{digest}.png",
                page=(path, index),
                stamp=stamp,
            ))
    return assets


def font_assets() -> list[PrintAsset]:
    """打印用的字体：样式表 + 它引用的分片。

    样式表本身也是资源（``<link>`` 指向 CDN）—— 它缺了，101 条 @font-face
    规则一条都发不出去，页面**静默**退回系统字体（印出来的票字不是那款）。
    """
    assets: list[PrintAsset] = []
    for key, spec in fonts.EMBEDDED_FONTS.items():
        version = fonts.font_version(key)
        css = fonts.FONT_DIR / spec["css"]
        if not version or not css.is_file():
            continue
        base = f"{FONT_PREFIX}/{fonts.FONT_VERSION_DIR}/{version}"
        assets.append(PrintAsset(key=f"{base}/{spec['css']}", path=css))
        try:
            text = css.read_text(encoding="utf-8")
        except OSError:
            continue
        for name in sorted(set(_SHARD_RE.findall(text))):
            shard = fonts.FONT_DIR / name
            if shard.is_file():
                assets.append(PrintAsset(key=f"{base}/{name}", path=shard))
    return assets


def existing_keys(bucket) -> set[str]:
    """桶里已有的键（只列打印资源那两棵子树）。

    **不列全桶**：备份的快照也在同一个桶里（``backup/``），全列一次是几百个
    用不上的键，而且会让「打印资源有多少」这个数失真。
    """
    keys: set[str] = set()
    for prefix in (INVOICE_PREFIX, FONT_PREFIX):
        keys.update(obj.key for obj in oss_client.iter_objects(bucket, prefix=prefix))
    return keys


def warm(db: Session, *, dry_run: bool = False) -> dict:
    """把缺的那些打印资源传进 OSS，返回统计。

    **只有缺的那些才渲染** —— 已经在桶里的键直接跳过（键带摘要 ⇒ 内容对）。

    **本函数只读。** 枚举完就 ``rollback`` 放掉连接：后面那一分多钟是渲染
    与上传，**不该占着连接池不放**（每进程只有 7 条，见
    ``app/core/db.py``）。调度器那边本来就是新会话，只读语义成立。
    """
    cfg = oss_config(db)
    assets = image_assets(db) + font_assets()
    db.rollback()
    with oss_client.oss_bucket(cfg) as bucket:
        present = existing_keys(bucket)
        missing = [asset for asset in assets if asset.key not in present]
        uploaded = 0
        failed = 0
        if not dry_run:
            for asset in missing:
                data = asset.read()
                if data is None:
                    failed += 1
                    continue
                headers = dict(IMMUTABLE_HEADERS)
                headers["Content-Type"] = asset.content_type()
                oss_client.put_bytes(bucket, asset.key, data, headers=headers)
                uploaded += 1
    stats = {"total": len(assets), "present": len(present), "missing": len(missing),
             "uploaded": uploaded, "failed": failed}
    log.info("打印资源预热：%s", stats)
    return stats
