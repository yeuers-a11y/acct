"""发票原件跟着凭证一起打印。

**为什么要有这一页。** 发票导入生成的凭证，原件就是它的附件（生成时
``attachments=1``），但纸面上只有一张记账凭证 —— 装订时还要一张一张翻
原始 PDF 找。打印时把原件接在凭证后面，一次印完，剪下来就能订在一起。

**为什么渲染成图片，而不是把 PDF 贴进打印页。** 打印页是一份 HTML，
浏览器只肯把它认得的图片印出来；``<embed>``/``<iframe>`` 里那份 PDF
在 Chrome 的打印预览里是**空的**（PDF 插件不参与页面打印）。所以那一页
只能是图片。

**为什么调 ``avifenc`` 子进程，而不是引 Pillow。** 运行环境里没有 Pillow、
没有 numpy（``requirements.lock`` 里就没有这两个）；``avifenc`` 是 Debian
``libavif-bin`` 包里那个命令行（591 KB，连带 aom），直接把灰度像素编成
AVIF —— 不引 Python 依赖链，也不装 PHP/Imagick。

**为什么图片走独立 URL，而不是 base64 内联进打印页。** 2026-11-01 之前
那张图是 ``data:image/png;base64,…`` 内联在打印页的 HTML 里 —— 17 张票
就是 3.6 MB 的 HTML 字符串，源站只有 5 Mbps 出网，切一次「顺序优化 /
倒序打印 / 发票打印」开关就要重拉整份（实测约 5.8 秒）。
现在发票页渲染成**内容寻址的独立 URL**（``/api/print/invoices/…``），
图片流量交给浏览器缓存与 CDN 边缘缓存（配了 ``PRINT_ASSET_BASE`` 时）接管，
源站只在**第一次**回源。
详见 :func:`page_url` 与 ``app/api/print_invoice_assets.py``。
"""
from __future__ import annotations

import fcntl
import hashlib
import logging
import math
import os
import shutil
import subprocess
import tempfile
from collections import OrderedDict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from threading import RLock
from typing import Iterable

import pypdfium2 as pdfium
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.invoice import storage
from app.models import InvoiceBatch, InvoiceRecord

log = logging.getLogger("cwq.invoice.print")

#: 一次打印最多带多少张发票页。
#:
#: **为什么要有这道闸**：一张发票页就是一次 300 DPI 渲染 + 一次 AVIF 编码
#: （约 0.3 秒），一次几百张就是一两分钟的 CPU，那台机器还要同时记账。与 Excel 通道那道行数闸是同一件事：一次打印的量
#: 必须有上限，超了就明说，不静默截断（见 ``api/printing.py`` 里用它的地方）。
MAX_INVOICE_PAGES = 200

#: 发票页的分辨率（DPI）。72 是 PDF 的单位，scale = dpi / 72。
#:
#: **300 DPI 是 2026-11-01 从 150 提上来的**（用户：「150 DPI 我感觉还差点意思」），
#: 同一天还改成灰度渲染（用户：「打印发票不需要颜色」）。
#:
#: **2026-11-22 起编码换成 AVIF（q70 / speed 6）**。真实生产发票页实测：
#:
#: ======  =============  ============  ========  =============
#:  页面      PNG           AVIF q70 s6   相对 PNG   编码耗时(本机)
#: ======  =============  ============  ========  =============
#:  半页票   152–173 KB     92–105 KB     55–62%    约 0.3 秒
#:  整页票   122–159 KB     75–96 KB        61%    约 0.3 秒
#: ======  =============  ============  ========  =============
#:
#: 省的是约 39% 的字节，换来的是**编码从 23 ms 变成约 0.3 秒**（本机；
#: 生产 CPU 约慢 2 倍）。所以这些图必须**在导入时预编码并进 OSS**
#: （见 ``app/cdn/warm.py::preencode_batch``），请求路径的按需编码只当兜底 ——
#: 一页 0.3 秒乘以上百页，会撞上 OSS 镜像回源那个固定 10 秒超时。
#:
#: **清晰度不参与这个取舍**：分辨率仍是 300 DPI、仍是单通道灰度；AVIF 是有损的，
#: 但 q70 下笔画、印章、二维码与原件肉眼无差（二维码解出来的字符串逐字相同）。
PAGE_DPI = 300
_PAGE_SCALE = PAGE_DPI / 72
_CACHE_LIMIT = 32 * 1024 * 1024
_cache: OrderedDict[tuple, tuple[bytes, int, int]] = OrderedDict()
_cache_bytes = 0
# 本打印路径串行调用 PDFium，同时保护有容量上限的缓存。
_render_lock = RLock()

#: AVIF 编码参数。**改动任何一项都必须让 URL 变**（见 ``_RENDER_SEED``）：
#: 同一页换 ``-j`` 或 ``-s`` 编出来的字节都不一样。
AVIF_QUALITY = 70
AVIF_SPEED = 6
#: 编码线程数固定 1。avifenc 的峰值内存按**页像素**线性涨（半页票约
#: 100 MB，A4 整页约 190 MB），多线程只省十几毫秒，不值得为它多占内存。
AVIF_JOBS = 1
#: 单页编码硬超时（秒）。正常 0.3–0.6 秒；卡住不能把进程级渲染锁永久占住。
ENCODE_TIMEOUT = 60

_AVIFENC = shutil.which("avifenc") or "avifenc"
#: 跨 worker 的编码槽。``PrivateTmp=true`` 的 /tmp 是这个 unit 共享的，
#: 4 个 worker 看到同一个文件。
_ENCODE_SLOT = Path(tempfile.gettempdir()) / "cwq-avif-encode.lock"


class EncoderUnavailable(RuntimeError):
    """avifenc 不可用（没装 / 调用失败 / 输出不是 AVIF）。

    **不能并进 ``ValueError``**：端点把 ``ValueError`` 当「这页渲染不出来」
    回 404，而编码器坏掉是服务端故障 —— 必须走 500 + ``no-store`` 并在日志里喊。
    """


@lru_cache(maxsize=1)
def encoder_version() -> str:
    """``avifenc --version`` 的第一行（含 aom 的版本）。取不到返回 ``"missing"``。

    **aom 的版本也决定输出字节**，只拌 libavif 的版本不够。升级
    libavif/libaom 之后要重启服务：种子是进程启动时算的，新二进制会往
    旧 URL 下编出新字节，而 URL 带着 immutable 缓存一年。
    """
    try:
        proc = subprocess.run([_AVIFENC, "--version"], capture_output=True,
                              text=True, timeout=10)
    except OSError:
        return "missing"
    lines = (proc.stdout or "").strip().splitlines()
    return lines[0] if lines else "unknown"


@contextmanager
def _encode_slot():
    """全程同一时刻只编一页（跨进程）。

    **``_render_lock`` 只管得住本进程**：4 个 worker 各编一页就是 4 个
    avifenc 子进程，叠加在 920 MB 的基线上会越过 cgroup 的 ``MemoryHigh``，
    再往上是 ``MemoryMax`` 的整单元 OOM —— 记账接口会一起被杀。

    flock 跟着文件描述符走：进程被杀内核自动放锁，不会留死锁。
    """
    fd = os.open(_ENCODE_SLOT, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

#: 原件 PDF 的内容摘要（进图片 URL）。按「路径 + mtime + size」记忆 ——
#: 同一份原件在一次打印里要被问上百次（每页一次），不记忆就是反复读 10 MB。
_digests: OrderedDict[tuple, str] = OrderedDict()
_DIGEST_CACHE_LIMIT = 256
_digest_lock = RLock()


#: 渲染口径的版本号。**换渲染参数（DPI、灰度、编码）时必须 +1。**
#:
#: 图片 URL 的摘要从「图片字节」改成「原件 PDF 字节 + 本版本号」（2026-11-22）：
#: 打印页不再为了算摘要把每一页都栅格化，URL 却仍要满足「内容变则 URL 变」。
#: 把渲染参数拌进摘要，是为了让「改了 DPI 或编码方式」也能换掉 URL ——
#: 否则边缘会把旧参数渲染的图按 immutable 缓存一年，**而且不报错**。
#:
#: 2 = 2026-11-22 从手写 PNG 换成 avifenc（AVIF）。
RENDER_VERSION = 2

#: 摘要里拌进去的「渲染口径」：DPI、版本号、渲染库版本，以及**编码器的完整版本
#: 与全部编码参数**。后两项不能省：升级 PDFium / libavif / aom，或者改
#: ``-q``/``-s``/``-j``，都会改变输出字节而编码「看起来没动」——
#: 没人会想起来去 +1，URL 不变，边缘就把旧图按 immutable 钉一年。
_RENDER_SEED = (
    f"{PAGE_DPI}:{RENDER_VERSION}:{pdfium.PDFIUM_INFO.version}:"
    f"{encoder_version()}:{AVIF_QUALITY}:{AVIF_SPEED}:{AVIF_JOBS}")

#: 发票页图片的 URL 前缀。
#:
#: **为什么前缀与字体那条一样挂在 ``/api/print`` 下面**：nginx 给它单开一条
#: ``location ^~ /api/print/invoices/``（可缓存），而 ``/api/`` 那条是
#: ``no-store``（防「按登录用户区分的接口响应被缓存住、串给别的用户」）。
#: 发票页图片不是那种响应 —— 它是**内容寻址**的，同一个 URL 的字节永远不变。
#:
#: 前面还可以挂 :attr:`settings.print_asset_base`（生产 = ``https://cdn.xins.live``），
#: 让这上百张图走 CDN 边缘缓存而不是每个新浏览器都回源站那 5 Mbps 出网。
INVOICE_IMAGE_URL_PREFIX = "/api/print/invoices"

#: URL 里那个内容摘要的十六进制长度。
#:
#: 16 个十六进制字符 = 64 位。够用来区分「不同的渲染结果」，又短到 URL 不难看。
#: 碰撞的后果只是「两张不同的票碰巧同一个 URL」—— 概率是 2⁻⁶⁴，
#: 而且真撞上了也只是取到另一张的图，不会串数据。
DIGEST_LEN = 16


@dataclass(frozen=True)
class InvoicePage:
    """一张发票在批次原件里的位置。"""

    voucher_id: int
    batch_id: int
    file_path: str      # 批次合并 PDF 的相对路径
    page_index: int     # 这张发票在合并 PDF 里的起始页（0 起）
    page_span: int      # 分页票占几页（1 = 整张票一页）


@dataclass(frozen=True)
class InvoicePrintPage:
    html: str
    full_page: bool


def _avif_bytes(width: int, height: int, rows: list[bytes]) -> bytes:
    """把**灰度**行编成 AVIF（``Cmono`` y4m 从标准输入喂给 avifenc）。

    **为什么走 y4m 而不是先编 PNG**：灰度位图本来就在手里，y4m 只是
    一行文本头 + 原始像素；先编 PNG 等于多压一遍 zlib、再让 avifenc 解回来。

    **``XCOLORRANGE=FULL`` 不能省**：源像素是 0–255 全范围，不带它
    avifenc 会写成 Limited range（16–235），解码端可能按 Limited 拉伸对比度 ——
    白底和细笔画会一起变。

    **输出落临时文件而不是 ``/dev/stdout``**：AVIF 容器的 mdat 偏移要回填，
    输出路径必须是可写的真实文件。临时文件在 /tmp（unit 的 ``PrivateTmp``
    可写，代码目录在 ``ProtectSystem=strict`` 下是只读的），每次用唯一名字，
    用完就删 —— 固定的临时路径会让 4 个 worker 互相踩。
    """
    y4m = (f"YUV4MPEG2 W{width} H{height} F25:1 Ip A1:1 Cmono XCOLORRANGE=FULL\n"
           f"FRAME\n").encode() + b"".join(rows)
    handle, out_path = tempfile.mkstemp(suffix=".avif")
    os.close(handle)
    try:
        with _encode_slot():
            try:
                proc = subprocess.run(
                    # **不写 ``--input-format y4m``**：Debian trixie 的
                    # libavif 1.2.1（aom 3.12）没有这个选项，写了直接
                    # ``unrecognized option`` 退出 1；``--stdin`` 本身就只收
                    # y4m，两版都认。
                    [_AVIFENC, "--stdin", "-c", "aom",
                     "-q", str(AVIF_QUALITY), "-s", str(AVIF_SPEED),
                     "-j", str(AVIF_JOBS), out_path],
                    input=y4m, capture_output=True, timeout=ENCODE_TIMEOUT)
            except OSError as exc:
                raise EncoderUnavailable(f"avifenc 调不起来：{exc}") from exc
            except subprocess.TimeoutExpired as exc:
                raise EncoderUnavailable(
                    f"avifenc 超过 {ENCODE_TIMEOUT} 秒没有结束") from exc
        if proc.returncode != 0:
            raise EncoderUnavailable(
                f"avifenc 退出码 {proc.returncode}："
                f"{proc.stderr.decode('utf-8', 'replace')[:300]}")
        data = Path(out_path).read_bytes()
    finally:
        Path(out_path).unlink(missing_ok=True)
    # **返回码 0 不等于写了新文件**：avifenc 失败时可能把上一次的输出留在原地。
    if len(data) < 12 or data[4:12] != b"ftypavif":
        raise EncoderUnavailable(f"avifenc 输出不是 AVIF（{len(data)} 字节）")
    return data


def _render_page_avif(document: pdfium.PdfDocument, page_index: int) -> tuple[bytes, int, int]:
    """把 PDF 的第 ``page_index`` 页（0 起）渲染成 AVIF 字节，返回 (数据, 宽, 高)。

    **灰度渲染**（``grayscale=True``，2026-11-01）：PDFium 直接输出 8 位灰度位图，
    缓冲区只有 RGB 的 1/3，要编码的字节也少 2/3。

    让 PDFium 直接输出像素，避免再在 Python 层复制、交换每行通道；
    y4m 的每一行必须是**紧凑**的（PDFium 的 stride 会补齐到 4 字节）。
    """
    page = document[page_index]
    try:
        bitmap = page.render(scale=_PAGE_SCALE, grayscale=True)
        try:
            width, height = bitmap.width, bitmap.height
            stride, channels = bitmap.stride, bitmap.n_channels
            raw = bytes(bitmap.buffer)
        finally:
            bitmap.close()
    finally:
        page.close()
    if channels != 1:
        # 灰度位图必须只有 1 个通道 —— 通道数变了，下面的切行就切错了，
        # 而 y4m 头会写成「单通道」但数据是彩色的（浏览器会显示成错颜色）。
        raise ValueError(f"发票页渲染不是灰度（通道数 {channels}）")
    rows = [raw[y * stride:y * stride + width * channels] for y in range(height)]
    return _avif_bytes(width, height, rows), width, height


def _store_page(key: tuple, rendered: tuple[bytes, int, int]) -> None:
    """把一页 AVIF 记进 LRU（单页超过上限就不缓存）。调用方持 ``_render_lock``。"""
    global _cache_bytes
    size = len(rendered[0])
    if size > _CACHE_LIMIT:
        return
    while _cache and _cache_bytes + size > _CACHE_LIMIT:
        _cache_bytes -= len(_cache.popitem(last=False)[1][0])
    _cache[key] = rendered
    _cache_bytes += size


def file_digest(path: Path) -> str:
    """原件 PDF 的内容摘要（URL 里那 16 位十六进制）。

    **2026-11-22：摘要从「图片字节」改成「PDF 字节 + 渲染口径」。**
    打印页原本为了算摘要，把每一页都按 300 DPI 栅格化一遍 —— 实测
    星悦荟 2026-06 的 193 张凭证带 162 张发票页，光这一件事就 **7.1 秒**，
    而那 162 张图浏览器随后还会各自再请求一次。现在打印页只开原件读页大小，
    渲染推迟到 ``/api/print/invoices/…`` 那张图被真正请求时。

    代价是 PDF 里与图像无关的改动（时间戳、元数据）也会换 URL ——
    同一份原件只有一份缓存，分裂几乎不会发生；而「内容变则 URL 变」这条
    不能丢：原件被换掉时若 URL 不变，边缘会一直发旧图，**而且不报错**。

    ``PAGE_DPI`` 与 :data:`RENDER_VERSION`（连同渲染库版本，见 ``_RENDER_SEED``）
    拌进摘要：渲染口径变了（改 DPI、改编码、PDFium 升级），URL 必须跟着变，
    否则 immutable 会把旧图钉在边缘。
    """
    stat = path.stat()
    key = (str(path.resolve()), stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)
    with _digest_lock:
        hit = _digests.get(key)
        if hit is not None:
            _digests.move_to_end(key)
            return hit
    digest = hashlib.sha256(_RENDER_SEED.encode())
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    value = digest.hexdigest()[:DIGEST_LEN]
    with _digest_lock:
        _digests[key] = value
        while len(_digests) > _DIGEST_CACHE_LIMIT:
            _digests.popitem(last=False)
    return value


def page_url(batch_id: int, page_index: int, digest: str) -> str:
    """这一页发票的图片 URL（**内容寻址**）。

    ``digest`` 是 :func:`file_digest` 的结果（原件 PDF 的摘要）。生成与核对
    都走那一个函数 —— 两处各写一套口径，症状是图片 404，日志里什么都查不到。

    **前缀来自 :attr:`settings.print_asset_base`**：留空是根相对路径（与页面
    同源）；生产配成 ``https://cdn.xins.live`` 则直接指向 CDN，让这上百张图
    从边缘取、不进源站那 5 Mbps 的出网。打印页是塞进 ``iframe.srcdoc`` /
    ``document.write`` 的（token 在 localStorage，``iframe.src`` 带不上
    Authorization），绝对 URL 在这两种文档里同样能用 —— 不依赖 base URL。

    改成绝对 URL 时 CSP 必须跟着松（``template.print_csp_meta`` 的
    ``img-src``）：打印页的 CSP 是 ``default-src 'none'``，漏了就是一片裂图。
    """
    return (f"{settings.print_asset_base}"
            f"{INVOICE_IMAGE_URL_PREFIX}/{int(batch_id)}/{int(page_index)}.{digest}.avif")


def _cache_key(path: Path, page_index: int) -> tuple:
    stat = path.stat()
    return (str(path.resolve()), stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, page_index)


def page_bytes(path: Path, page_index: int) -> tuple[bytes, int, int]:
    """一页发票的 AVIF 字节与它的像素尺寸。

    走的是与打印那条**同一套**渲染与缓存（``PAGE_DPI``、灰度、进程内 LRU）——
    两处各渲染一遍，同一张票在屏幕上和在纸上就不是同一副样子了。

    **先查缓存再开 PDF**：一次多页打印会让上百个图片请求几乎同时进来，
    每次都给缓存命中的一页新开一个 ``PdfDocument``，那是白扔几十毫秒。
    """
    key = _cache_key(path, page_index)
    with _render_lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return hit
        with pdfium.PdfDocument(str(path)) as document:
            rendered = _render_page_avif(document, page_index)
        # **缓存键一律用打开之前那次 stat，渲染完再看一眼原件。**
        # 批次原件是原地换的（重新导入 / 重新解析都写同一个 ``batch_{id}.pdf``）：
        # 打开了一个被换掉的旧文件、再按新文件的 stat 记账，就会把**旧票**记到
        # **新内容的键**下 —— 那张图随后带着 immutable 缓存一年，还发错票。
        # 前后不一致就干脆不缓存，下次请求重渲。
        if _cache_key(path, page_index) == key:
            _store_page(key, rendered)
        return rendered


def page_pixels(document: pdfium.PdfDocument, page_index: int) -> tuple[int, int]:
    """这一页在 ``PAGE_DPI`` 下的像素尺寸（PDFium 是向上取整的）。

    与 ``page.render(scale=…)`` 出来的位图宽高逐页核对过（2026-11-22，生产上
    28 个批次的首页），差的只是要不要栅格化。
    """
    width, height = document.get_page_size(page_index)
    return math.ceil(width * _PAGE_SCALE), math.ceil(height * _PAGE_SCALE)


def page_image(batch_id: int, path: Path, page_index: int) -> tuple[str, int, int]:
    """一页发票的**图片 URL**与它的像素尺寸（不栅格化）。"""
    with _render_lock, pdfium.PdfDocument(str(path)) as document:
        width, height = page_pixels(document, page_index)
    return page_url(batch_id, page_index, file_digest(path)), width, height


def batch_pdf_info(file_path: str) -> tuple[str, int] | None:
    """返回原件 PDF 的 ``(内容摘要, 总页数)``；原件缺失或不可读返回 ``None``。

    供 MCP 全局检索等只读列表接口按批次一次获取摘要与页数上限，不触发栅格化。
    """
    if not file_path:
        return None
    try:
        path = storage.path_for(file_path)
        if not path.is_file():
            return None
        digest = file_digest(path)
        with _render_lock, pdfium.PdfDocument(str(path)) as document:
            total_pages = len(document)
        return digest, total_pages
    except (OSError, ValueError, IndexError, pdfium.PdfiumError) as exc:
        log.warning("读取发票原件元信息失败（%s）：%s", file_path, exc)
        return None


def original_pages(db: Session, book_id: int, record_id: int) -> list[dict]:
    """这张发票的**原件**页（图片 URL 与尺寸）。

    发票在批次原件里占哪几页是**已知**的：``page_index`` 是它在合并 PDF 里的
    起始页，``payload.page_span`` 是它占几页（分页票 >1）。

    渲染这条路与打印那条是同一套（``PAGE_DPI``、AVIF）—— 两处各渲染一遍，
    同一张票在屏幕上和在纸上就不是同一副样子了。

    **2026-11-01：返回的不再是 data URI，而是独立 URL。**
    检索页要「看到这张票长什么样」，那张图以前是几十 KB 的 base64 塞进
    JSON 响应里；现在是一个 URL，图片流量走浏览器与边缘缓存。
    """
    record = db.scalar(select(InvoiceRecord).where(
        InvoiceRecord.id == record_id, InvoiceRecord.book_id == book_id))
    if record is None:
        return []
    batch = db.get(InvoiceBatch, record.batch_id)
    if batch is None or not batch.file_path:
        return []
    payload = record.payload or {}
    start = max(0, int(record.page_index or 0))
    span = max(1, int(payload.get("page_span") or 1))
    path = storage.path_for(batch.file_path)
    out: list[dict] = []
    for index in range(start, start + span):
        url, width, height = page_image(batch.id, path, index)
        out.append({"url": url, "width": width, "height": height})
    return out


def pages_by_voucher(db: Session, book_id: int,
                     voucher_ids: Iterable[int]) -> dict[int, list[InvoicePage]]:
    """这些凭证各自带着哪些发票。

    **认的是「哪张凭证带着哪张票」这条关系**：``invoice_record.voucher_id``
    指到哪张凭证，哪张凭证就带着这张发票 —— 生成凭证时它就是那张凭证的
    附件（``attachments=1``）。
    """
    ids = [int(value) for value in voucher_ids if value]
    if not ids:
        return {}
    rows = db.execute(
        select(InvoiceRecord, InvoiceBatch)
        .join(InvoiceBatch, InvoiceBatch.id == InvoiceRecord.batch_id)
        .where(InvoiceRecord.voucher_id.in_(ids), InvoiceRecord.book_id == book_id)
        .order_by(InvoiceRecord.id)
    ).all()
    out: dict[int, list[InvoicePage]] = {}
    for record, batch in rows:
        payload = record.payload or {}
        # 与 ``/periods`` 里那条聚合同一个口径：不是数字、0、负数都按 1 页算。
        # 这里不这么写，一行脏数据就能让整个打印接口 500。
        try:
            span = int(payload.get("page_span") or 1)
        except (TypeError, ValueError):
            span = 1
        out.setdefault(record.voucher_id, []).append(InvoicePage(
            voucher_id=record.voucher_id,
            batch_id=batch.id,
            file_path=batch.file_path,
            page_index=max(0, int(record.page_index or 0)),
            page_span=max(1, span),
        ))
    return out


def invoice_pages_html(refs: dict[int, list[InvoicePage]],
                       ) -> dict[int, list[InvoicePrintPage]]:
    """读取原票；标准 210×140 mm 票占半页，其余票整张前置。

    打开发票打印后，原件缺失或页码错误必须报错，不能静默漏印附件。

    ``refs`` 是 :func:`pages_by_voucher` 的结果 —— 查与拼分开，接口层好先
    量一量这次要印多少张（张数闸在那儿）。

    **这里只读原件、读页大小，不栅格化**（2026-11-22）：URL 的摘要取自
    原件 PDF（:func:`file_digest`），渲染推迟到图片被真正请求时。实测
    星悦荟 2026-06 的 162 张发票页，这一步从 **7.1 秒** 降到 **0.09 秒**。

    原件缺失 / 页码越界仍在这里报错：如果只等图片请求才失败，用户会先看到
    一份缺图的预览，直到打印前才发现漏印附件。

    **2026-11-01：HTML 里放的是图片 URL，不是 base64 内联。**
    打印页因此恒定只有几 KB；图片走浏览器与边缘缓存（见 :func:`page_url`）。
    """
    out: dict[int, list[InvoicePrintPage]] = {}
    # 每个批次只打开一次，读完页大小就关。
    with _render_lock, ExitStack() as stack:
        documents = {}
        for voucher_id, items in refs.items():
            pages: list[InvoicePrintPage] = []
            for item in items:
                page_index = item.page_index
                try:
                    path = storage.path_for(item.file_path)
                    if path not in documents:
                        documents[path] = stack.enter_context(pdfium.PdfDocument(str(path)))
                    document = documents[path]
                    digest = file_digest(path)
                    indices = range(item.page_index, item.page_index + item.page_span)
                    sizes = [document.get_page_size(index) for index in indices]
                    # 多页原票中任何一页为长票，整张票都放在前面，续页不拆散。
                    full_page = any(abs(w * 25.4 / 72 - 210) > 2 or
                                    abs(h * 25.4 / 72 - 140) > 2 for w, h in sizes)
                    for index in indices:
                        width, height = page_pixels(document, index)
                        url = page_url(item.batch_id, index, digest)
                        snippet = (
                            f'<img src="{url}" width="{width}" height="{height}" alt="发票原件">')
                        pages.append(InvoicePrintPage(snippet, full_page))
                except (OSError, ValueError, IndexError, pdfium.PdfiumError) as exc:
                    log.warning("发票页读取失败（批次 %s 第 %s 页）：%s",
                                item.batch_id, page_index, exc)
                    raise ValueError(
                        f"发票原件无法打印（批次 {item.batch_id}，第 {page_index + 1} 页），"
                        "请检查原件；如只打印凭证，请关闭“发票打印”"
                    ) from exc
            if pages:
                out[voucher_id] = pages
    return out
