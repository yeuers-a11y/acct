"""大结果的短期文件：返回体只留预览，完整 JSON 放到一条短期链接里。

**为什么要有这一层。**
一页 ``search_vouchers``（200 张凭证、每张带分录）就有几百 KB JSON。这条
响应得在一条 HTTP 流里完整走完 —— 客户端超时、网关掐连接、agent 解析到一半
崩，**agent 手里什么都不剩**。把内联响应压到几十 KB，整条链路才稳；完整数据
放在一个短期有效的链接里，需要时再取。

**链接即凭据。**
文件名是 32 字符随机串（``secrets.token_urlsafe(24)``）。它**不绑定登录**
—— 要能被用户直接在浏览器里打开。所以它等同一次性口令：过期即删，下载口
回 ``no-store`` 与 ``Referrer-Policy: no-referrer``，不让它经缓存或 Referer
扩散。

**为什么链接基址优先取配置、而不是请求的 Host。**
Host 头是客户端给的。拿它拼给用户点的链接，等于让调用方决定链接指向哪。
生产与 ``MCP_REVIEW_BASE_URL`` 同一套：先看配置；留空时才退回请求的
base_url 并告警一次（本机直连与内网部署靠这条兜底）。
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from pydantic import BaseModel

from app.core.config import settings

from app.mcp.schemas import ArtifactCut, ArtifactFile

log = logging.getLogger("cwq")

#: 下载口路径。**必须在 /api/ 下**（见 ``app/main.py::_mount_mcp`` 的说明）。
ARTIFACT_URL_PATH = "/api/mcp/artifacts"

#: 文件名（= 链接里的那段）的形状。校验它，路径参数就进不了目录遍历。
ID_RE = re.compile(r"^[A-Za-z0-9_-]{32}$")

_cfg_warned = False
_CREATED_DIRS: set[str] = set()
_LAST_PURGE_AT: dict[str, float] = {}
_PURGE_INTERVAL_SECONDS = 60.0
_MAX_ARTIFACT_FILES = 500


def _dir() -> Path:
    raw = str(settings.mcp_artifact_dir)
    path = Path(raw)
    if raw not in _CREATED_DIRS or not path.exists():
        path.mkdir(parents=True, exist_ok=True)
        _CREATED_DIRS.add(raw)
    return path


def _ttl() -> int:
    return max(0, int(settings.mcp_artifact_ttl_seconds or 0))


def is_trusted_base(base: str) -> bool:
    """只认 HTTPS，或本机明文 HTTP（与审核链接同一条判据）。

    **公开出来**，是因为「站点根地址」这件事有三处要用：审核链接、
    MCP 大结果链接、以及管理面拼给手机的 MCP 接入地址。第三处最要紧 ——
    那段地址里带着**永不过期的明文令牌**，基址不可信等于把令牌发到
    别人家的地址上。

    判主机用 ``urlsplit`` 而不是前缀匹配 —— 前缀匹配会把
    ``http://localhost.evil.com`` 当成本机放过去。

    **它只验协议与「是不是本机」，不验主机名是不是本站** ——
    ``https://任意主机/`` 都算过。所以它只配用来校验**运维自己写的配置值**；
    拿它去校验**请求里来的**地址等于没设防（伪造 ``Host`` 头就绕过了）。
    管理面拼手机接入地址那处因此**只认配置**，不拿请求的 base_url 兜底。
    """
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    return bool(host) and (parts.scheme == "https"
                           or (parts.scheme == "http"
                               and host in ("localhost", "127.0.0.1")))


def _link_base(ctx) -> str:
    global _cfg_warned
    base = (settings.mcp_review_base_url or "").strip().rstrip("/")
    if base:
        return base if is_trusted_base(base) else ""
    request = None
    try:
        request = ctx.request_context.request if ctx is not None else None
        base = str(request.base_url).rstrip("/") if request is not None else ""
    except Exception:  # pragma: no cover - 测试里的 scope 未必带 server
        return ""
    if not is_trusted_base(base):
        return ""
    if not _cfg_warned:
        _cfg_warned = True
        log.warning("MCP 大结果链接的基址取自请求的 Host（%s）："
                    "生产请配置 MCP_REVIEW_BASE_URL", base)
    return base


def _purge_expired(directory: Path, *, force: bool = False) -> None:
    """按节流间隔清理过期文件，并在文件总数超出上限时淘汰最旧的文件。"""
    now = time.time()
    key = str(directory)
    if not force and (now - _LAST_PURGE_AT.get(key, 0.0)) < _PURGE_INTERVAL_SECONDS:
        return
    _LAST_PURGE_AT[key] = now
    deadline = now - _ttl()
    live: list[tuple[float, Path]] = []
    for path in directory.glob("*.json"):
        try:
            mtime = path.stat().st_mtime
            if mtime < deadline:
                path.unlink()
            else:
                live.append((mtime, path))
        except OSError:  # pragma: no cover - 并发删/权限问题不该拖着调用失败
            continue
    if len(live) > _MAX_ARTIFACT_FILES:
        live.sort(key=lambda item: item[0])
        for _mtime, old_path in live[:len(live) - _MAX_ARTIFACT_FILES]:
            try:
                old_path.unlink()
            except OSError:  # pragma: no cover
                continue


#: 属于结构表头/成员元数据/跨账套定位概览的模型列表字段 —— 截断预览时必须保留完整，
#: 否则预览行里的 col_no / 成员归属 / 跨账套分布会失去对照表。
_NON_CUTTABLE_FIELDS = frozenset({"columns", "cols", "members", "book_hits", "touched_subjects"})


def _cuttable(model: BaseModel, keep: int) -> list[str]:
    """可以截成预览的顶层字段：**模型行组成的列表**且长了。

    只认模型行（``list[str]`` 的 notes、``list[int]`` 的 id 列表不动）——
    截断一行数据是「少了行」，截断一句说明是「说错话」；同时保留表头与
    成员元数据字段（``columns`` / ``cols`` / ``members``）。
    """
    names = []
    for name in type(model).model_fields:
        if name in _NON_CUTTABLE_FIELDS:
            continue
        value = getattr(model, name, None)
        if (isinstance(value, list) and len(value) > keep
                and isinstance(value[0], BaseModel)):
            names.append(name)
    return names


def maybe_spill(result, *, ctx=None):
    """返回体过大时落文件、留预览。**拿不准就原样返回**（数据优先）。

    ``settings.mcp_artifact_threshold_bytes`` <= 0 时整个功能关闭。
    """
    threshold = int(settings.mcp_artifact_threshold_bytes or 0)
    if threshold <= 0 or not isinstance(result, BaseModel):
        return result
    if "artifact" not in type(result).model_fields:
        return result

    # 快路径：先检查是否存在超过 keep 的可裁剪列表；没有时直接跳过整树 JSON 序列化。
    keep = max(0, int(settings.mcp_artifact_preview_rows or 0))
    names = _cuttable(result, keep)
    if not names:
        return result

    payload = result.model_dump_json()
    size = len(payload.encode("utf-8"))
    if size <= threshold:
        return result

    base = _link_base(ctx)
    if not base:
        log.warning("MCP 返回体 %d 字节且没有可信的站点基址，"
                    "本次不生成文件链接（保持内联返回）", size)
        return result

    directory = _dir()
    _purge_expired(directory)
    artifact_id = secrets.token_urlsafe(24)
    path = directory / f"{artifact_id}.json"
    tmp_path = directory / f".{artifact_id}.{os.getpid()}.tmp"
    try:
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, path)
        mtime = path.stat().st_mtime
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:  # pragma: no cover
            pass
        raise

    # 确认文件原子落盘且 mtime 读取成功后，再修改内存里的预览列表，避免异常留半截对象。
    expires_at = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(mtime + _ttl()))

    cuts = []
    for name in names:
        rows = getattr(result, name)
        cuts.append(ArtifactCut(field=name, returned=keep, total=len(rows)))
        setattr(result, name, rows[:keep])

    # **``paging.returned`` 要说「这次内联了几条」**，不是页长：截成预览之后
    # 两者不再相等，按页长念会让 agent 以为后面还有好几页没取（见 schemas.Paging）。
    paging = getattr(result, "paging", None)
    if paging is not None and cuts:
        # **本页被截了** —— 与「有没有下一页」是两件事：`has_more=false` 只说
        # 没有下一页，这一页本身仍可能少了行。agent 只看 has_more 会把「截过」
        # 读成「拿全了」。截了哪个字段都算（不只 items/rows/links）。
        paging.truncated = True
        if any(c.field in ("items", "rows", "links") for c in cuts):
            paging.returned = keep

    result.artifact = ArtifactFile(
        url=f"{base}{ARTIFACT_URL_PATH}/{artifact_id}",
        expires_at=expires_at, bytes=size, truncated=cuts)
    cut_text = "、".join(
        (f"{c.field} 共 {c.total} 条、没有内联" if c.returned == 0
         else f"{c.field} 共 {c.total} 条、只内联了前 {c.returned} 条")
        for c in cuts)
    result.notes.append(
        "返回体较大：" + cut_text
        + f"。完整结果在 artifact.url（{max(1, _ttl() // 60)} 分钟内有效的临时"
          "链接，JSON）。"
        + ("**本次没有内联任何明细** —— 要看数据就打开链接；"
           "别把链接转发到公开地方。"
           if keep == 0 else
           "**不要把预览当全量**；需要全部数据时请让用户打开该链接下载，"
           "别把链接转发到公开地方。"))
    log.info("MCP 返回体 %d 字节超阈值，已落文件：%s", size, artifact_id)
    return result


def resolve(artifact_id: str) -> Optional[Path]:
    """链接 → 文件。不存在、形状不对、过期都返回 ``None``。"""
    if not ID_RE.match(artifact_id or ""):
        return None
    path = _dir() / f"{artifact_id}.json"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    if time.time() - mtime > _ttl():
        try:
            path.unlink()
        except OSError:  # pragma: no cover
            pass
        return None
    return path


__all__ = ["ARTIFACT_URL_PATH", "ID_RE", "is_trusted_base", "maybe_spill",
           "resolve"]
