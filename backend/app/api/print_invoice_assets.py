"""发票原件图片（打印页与原件预览共用同一个端点）。

**为什么图片要有自己的 URL，而不是内联进打印页。** 2026-11-01 之前，
发票页是 ``data:image/png;base64,…`` 内联在打印页的 HTML 里 ——
17 张票就是 3.6 MB 的 HTML 字符串，源站只有 5 Mbps 出网，
切一次「顺序优化 / 倒序打印 / 发票打印」开关就要重拉整份（实测约 5.8 秒）。
现在打印页里放的是一个**内容寻址的独立 URL**，图片流量交给浏览器缓存与
CDN 边缘缓存（配了 ``PRINT_ASSET_BASE`` 时）接管，源站只在**第一次**回源。

**为什么这个端点不鉴权。** 与打印字体那条完全同一个理由
（见 ``app/api/print_assets.py``）：打印页是塞进 ``iframe.srcdoc`` /
``document.write`` 的（token 在 localStorage，``iframe.src`` 带不上
Authorization），那张 ``<img>`` 是**裸请求**，不带 Authorization ——
所以鉴权了就一定显示不出来。

**这是一个已知且被明确接受的风险**（用户 2026-11-01：「不用考虑授权」）：
知道 URL 的人就能拿到那张发票原件图。URL 形如
``/api/print/invoices/{批次}/{页码}.{摘要}.webp``。
将来若要收口，成本很低：给每批次的 URL 加一段随机 salt（存 ``invoice_batch``
或由它派生）即可 —— **边缘命中率不变**（同一张票所有用户共享同一个 URL），
只是 URL 不可枚举，而且**不需要动 CDN 规则**。

**缓存语义由这一层定**（200 可缓存 / 错误不可缓存），nginx 那层只做透传：
``location ^~ /api/print/invoices/`` **不写** ``add_header Cache-Control``
也不 ``proxy_hide_header`` —— 写了就会把上游这一条盖掉或藏掉。
（``/api/`` 那条 location 是 ``no-store``，发票图必须从它旁边分出来，
否则边缘不会缓存 —— 而那只是「没收益」，**不报错**。）
"""
from __future__ import annotations

import logging
import re
from threading import Lock

import pypdfium2 as pdfium
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.invoice import storage
from app.invoice.print_pages import DIGEST_LEN, file_digest, page_bytes
from app.models import InvoiceBatch

log = logging.getLogger("cwq.print.invoice_assets")

router = APIRouter(prefix="/api/print", tags=["打印资源"])

_DB_ID_MAX = 2_147_483_647

#: 批次主键 → 原件相对路径。**一次打印会上百个图片请求同时打进来**
#: （2026-11-22 实测星悦荟一个月 162 个），每个都查一次库就把每进程
#: 7 条连接池占满 —— 生产上真的撞出过「remaining connection slots are
#: reserved…」，别的接口跟着排队。
#:
#: 记错的风险有上限：这里只在批次**创建后**被读到，而 ``file_path`` 即使
#: 后来被清空或换掉，拿旧路径去开文件也会被摘要校验拦下（URL 里的摘要来自
#: 当时的原件），最坏是 404，不会把别的批次的图发出去 —— 图片 URL 本来就
#: 按批次 immutable。
_BATCH_PATHS: dict[int, str] = {}
_batch_paths_lock = Lock()
_BATCH_PATHS_LIMIT = 4096


def _batch_file_path(db: Session, batch_id: int) -> str:
    """这一批的原件相对路径（空串 = 没有原件）。**命中缓存就不碰数据库。**

    空串**不记**：解析失败时后端会把 ``file_path`` 清成空串，原件补上之后
    这一批就又是好的 —— 把空串当命中，那个 worker 会一直 404 到重启。
    """
    with _batch_paths_lock:
        hit = _BATCH_PATHS.get(batch_id)
    if hit:
        return hit
    batch = db.get(InvoiceBatch, batch_id)
    value = batch.file_path if batch is not None and batch.file_path else ""
    if value:
        with _batch_paths_lock:
            if len(_BATCH_PATHS) >= _BATCH_PATHS_LIMIT:
                _BATCH_PATHS.clear()
            _BATCH_PATHS[batch_id] = value
    return value


def _stamp(path):
    """原件的身份四元组（路径 + 修改/变更时间 + 大小）。不存在 → None。

    **拿它括住「核摘要 → 渲染」这一段**：原地换文件（重新导入 / 重新解析）
    必然换掉其中一项，前后不一致时那张图就不该发出去。
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    return (str(path.resolve()), stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)

#: 文件名段的唯一合法形状：``{页码}.{内容摘要}.webp``。
#:
#: **白名单而不是「过滤非法字符」** —— 与打印字体那条同一个做法
#: （见 ``app/api/print_assets.py``）：形状不对的根本进不来，
#: 页码与摘要都不会被拿去拼路径。
_INVOICE_PAGE_RE = re.compile(rf"^(\d+)\.([0-9a-f]{{{DIGEST_LEN}}})\.webp$")

#: 图片的缓存头。
#:
#: **可以 immutable 缓存一年** —— URL 里带着内容的 sha256 摘要，
#: 内容变则 URL 变，所以「同一个 URL 的字节永远不变」成立。
_CACHE = {"Cache-Control": "public, max-age=31536000, immutable"}

#: 错误响应的缓存头。
#:
#: **必须 no-store**：404 被边缘缓存住 = 那张图补上来之前一直取不到，
#: 而且**不报错**（页面只是少张图）。边缘缓存 404 与缓存 200 一样安静。
_NO_STORE = {"Cache-Control": "no-store"}


def _not_found():
    """404，且**不可缓存**。

    **不用 ``HTTPException``**：FastAPI 生成的错误响应不带 Cache-Control，
    边缘就会按状态码的默认规则把它缓存住（默认 404 缓存 3 分钟，
    换个 CDN 配置可能更久）。这里自己构造响应，把「错误不可缓存」
    这条语义钉在**唯一一处** —— 应用层。
    """
    return JSONResponse(status_code=404, content={"detail": "发票页不存在"},
                        headers=dict(_NO_STORE))


@router.get("/invoices/{batch_id}/{name:path}")
def print_invoice_page(batch_id: int, name: str, db: Session = Depends(get_db)):
    """取一页发票原件的 WebP。

    **URL 里的摘要要核对**：请求里的摘要与原件 PDF 现在的内容对不上 → 404。
    照抄打印字体那条的思路（``_version_ok``）：不发「摘要随便给、
    内容永远是当前这份」的响应 —— 那会让「同一个 URL 的字节永远不变」
    这个前提失效，而混起来的图比取不到图更难查。

    **摘要取原件 PDF，不取渲染出来的图片字节**（2026-11-22）：打印页不再为了
    拼 URL 把每一页都栅格化，图片在本函数里**按需**渲染。

    **错误一律 ``no-store``**（见 :func:`_not_found`）。

    **``{name:path}`` 而不是 ``{name}``**：``:path`` 连斜杠一起吞 ——
    于是**这一前缀下的每一个 404 都由本函数发出**（都带 ``no-store``），
    而不会掉到「路由层 404」那种不带任何缓存头的默认响应上。
    形状对不对由下面的白名单正则判（``:path`` 什么都能吞进来，
    所以正则必须是白名单而不是「过滤非法字符」）。
    """
    matched = _INVOICE_PAGE_RE.fullmatch(name or "")
    if not matched:
        return _not_found()
    page_index = int(matched.group(1))
    digest = matched.group(2)

    if batch_id < 1 or batch_id > _DB_ID_MAX:
        return _not_found()
    file_path = _batch_file_path(db, batch_id)
    # **渲染之前就把连接还回去**（2026-11-12）。
    #
    # 渲染是 300 DPI 栅格化 + WebP 编码，**百毫秒起步**（跨进程还限 1 路），而且
    # ``print_pages._render_lock`` 是**进程级**的 —— 一个进程同时只渲染一页，
    # 排队的请求攥着连接干等。
    #
    # 一次多页打印会让几十上百个图片请求同时在飞（实测同一秒最多 26 个，
    # 那一分钟 74 个）。连接被渲染期攥着的话，它们会把这个进程的连接池
    # （4 + 3 = 7 条）占满，**别的正常接口**（记账、查账）就排队超时。
    #
    # 现在连查批次都走进程内缓存（:func:`_batch_file_path`）：同一批的上百张图
    # 只有第一张会碰数据库。``db.close()`` 仍留在渲染之前 —— 缓存未命中时
    # 这一条就是唯一的连接。
    db.close()
    if not file_path:
        return _not_found()
    try:
        path = storage.path_for(file_path)
        stamp = _stamp(path)
        if stamp is None or file_digest(path) != digest:
            # 内容与 URL 对不上：要么原件在这期间被换了（那是好事 ——
            # 新内容会有新 URL），要么 URL 写错了。一律 404。
            return _not_found()
        data, _width, _height = page_bytes(path, page_index)
        # **渲染期间原件被整体换掉，这一份就作废**：它是旧内容的图，配上
        # 旧摘要的 URL 会被浏览器/边缘按 immutable 缓存一年，而且不报错。
        # 此刻 404（no-store）最安全 —— 下一次请求自然取到新图、新 URL。
        if _stamp(path) != stamp:
            log.info("发票页渲染期间原件被替换（批次 %s 第 %s 页）", batch_id, page_index)
            return _not_found()
    except (OSError, ValueError, IndexError, pdfium.PdfiumError) as exc:
        log.warning("发票页图片读取失败（批次 %s 第 %s 页）：%s", batch_id, page_index, exc)
        return _not_found()
    except Exception as exc:  # noqa: BLE001 —— 兜底：任何异常都不能带上可缓存的头
        log.exception("发票页图片读取异常（批次 %s 第 %s 页）：%s", batch_id, page_index, exc)
        return JSONResponse(status_code=500, content={"detail": "发票页无法读取"},
                            headers=dict(_NO_STORE))

    return Response(content=data, media_type="image/webp", headers=dict(_CACHE))
