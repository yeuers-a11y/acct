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


def _cut_candidates(model, path=""):
    """模型树里可以截成预览的列表：顶层与嵌套都收。

    只认模型行（``list[str]`` 的 notes 不动），保留表头与成员元数据。
    路径用于说明「凭证没删，是它的 entries 被截了」。
    """
    found = []
    for name in type(model).model_fields:
        if name in _NON_CUTTABLE_FIELDS or name == "artifact":
            continue
        value = getattr(model, name, None)
        field_path = f"{path}.{name}" if path else name
        if isinstance(value, BaseModel):
            found.extend(_cut_candidates(value, field_path))
        elif isinstance(value, list) and value and isinstance(value[0], BaseModel):
            found.append((model, name, field_path))
            for index, item in enumerate(value):
                found.extend(_cut_candidates(item, f"{field_path}[{index}]"))
    return found


def _size(payload: str) -> int:
    return len(payload.encode("utf-8"))


def _set_returned_fields(row: BaseModel) -> None:
    fields = type(row).model_fields
    if "entries_returned" in fields:
        row.entries_returned = len(row.entries)
    if "entries_complete" in fields:
        row.entries_complete = row.entries_returned >= row.entry_count


def maybe_spill(result, *, ctx=None):
    """返回体过大时落文件、留预览。**拿不准就原样返回**（数据优先）。

    ``settings.mcp_artifact_threshold_bytes`` <= 0 时整个功能关闭。
    """
    threshold = int(settings.mcp_artifact_threshold_bytes or 0)
    if threshold <= 0 or not isinstance(result, BaseModel):
        return result
    if "artifact" not in type(result).model_fields:
        return result

    keep = max(0, int(settings.mcp_artifact_preview_rows or 0))
    candidates = _cut_candidates(result)
    if not candidates:
        return result

    payload = result.model_dump_json()
    size = _size(payload)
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

    totals = {field_path: (len(getattr(owner, name)), owner, name)
              for owner, name, field_path in candidates}
    kept = {field_path: min(total, keep) for field_path, (total, _o, _n) in totals.items()}

    def apply() -> None:
        """按 ``kept`` 把每组列表截成预览，并同步行上的完整性字段。"""
        for field_path, (_total, owner, name) in totals.items():
            rows = getattr(owner, name)[:kept[field_path]]
            setattr(owner, name, rows)
            for row in rows:
                _set_returned_fields(row)
            _set_returned_fields(owner)

    def cuts():
        # **只报仍然存在的行的嵌套截断。** 收敛会先砍嵌套再砍顶层：顶层
        # ``items`` 从 8 砍到 2 之后，``items[2].entries`` 这些行已经**不在
        # 返回体里**了，再报「items[2].entries 共 3 条、没有内联」是在描述
        # 一个调用方看不到的东西 —— 报 7 条嵌套截断而实际只有 2 行可见，
        # 会让 agent 以为有 7 行数据没拿到。
        live_paths: set[str] = set()
        for path, (_total, owner, name) in totals.items():
            if "[" in path:
                continue
            rows = getattr(owner, name)
            for index in range(len(rows)):
                live_paths.add(f"{path}[{index}]")
        return [
            ArtifactCut(field=field_path, returned=kept[field_path],
                        total=totals[field_path][0])
            for field_path in totals
            if kept[field_path] < totals[field_path][0]
            and ("[" not in field_path
                 or field_path.rsplit(".", 1)[0] in live_paths)
        ]

    #: **顶层列表**（``items`` / ``rows`` / ``links`` 这类没有 ``[`` 的路径）
    #: 是「这份结果里有哪些行」；嵌套列表（``items[0].entries``）是「这一行
    #: 里有哪些明细」。收敛时**先砍嵌套、最后才动顶层**。
    def _is_nested(field_path: str) -> bool:
        return "[" in field_path

    #: 顶层至少保留几行。0 行预览等于「有数据但一条都不给」，agent 只能去
    #: 开链接 —— 而它往往正是靠这几行判断「要不要去开链接」。
    min_top = min(keep, max(1, min(
        total for path, (total, _o, _n) in totals.items() if not _is_nested(path)
    ) or 0))

    def trim_largest() -> bool:
        """把当前**行数最多**的那组减半；没有可再砍的就返回 False。

        **顺序有讲究：先砍嵌套的明细组，顶层组留到最后。**
        原实现不看层级，谁行数多砍谁 —— 于是一页 8 张凭证 × 3 条分录、
        预算 2500 字节时，``items`` 会被一路砍到 0 条，只剩一句「完整结果在
        链接里」。而调用方要的往往就是「有哪几笔」这个概览：给它 8 行凭证头
        （分录另取）比给它 0 行有用得多。

        **顶层也不砍到 0**：留 ``min_top`` 行（下限 1），除非它本来就只有 0 行。
        """
        nested = [(kept[path], path) for path in totals
                  if _is_nested(path) and kept[path]]
        if nested:
            _count, path = max(nested)
            kept[path] = kept[path] // 2
            return True
        top = [(kept[path], path) for path in totals
               if not _is_nested(path) and kept[path] > min_top]
        if not top:
            return False
        _count, path = max(top)
        kept[path] = max(min_top, kept[path] // 2)
        return True

    result.artifact = ArtifactFile(
        url=f"{base}{ARTIFACT_URL_PATH}/{artifact_id}",
        expires_at=expires_at, bytes=size, truncated=[])

    def note_text() -> str:
        current = cuts()
        cut_text = "、".join(
            (f"{c.field} 共 {c.total} 条、没有内联" if c.returned == 0
             else f"{c.field} 共 {c.total} 条、只内联了前 {c.returned} 条")
            for c in current)
        prefix = ("返回体较大：" + cut_text + "。") if cut_text else "返回体较大："
        return (
            prefix
            + f"完整结果在 artifact.url（{max(1, _ttl() // 60)} 分钟内有效的临时"
              "链接，JSON）。"
            + ("**本次没有内联任何明细** —— 要看数据就打开链接；"
               "别把链接转发到公开地方。"
               if not any(kept.values()) else
               "**不要把预览当全量**；需要全部数据时请让用户打开该链接下载，"
               "别把链接转发到公开地方。")
        )

    # **按实际序列化字节收敛**：preview_rows 只管「行数」，一行里塞几千条
    # 分录时 20 行仍可能超过阈值；预算连 artifact 与说明一起算。
    result.notes.append("")
    note_index = len(result.notes) - 1
    for _ in range(64):
        apply()
        result.artifact.truncated = cuts()
        result.notes[note_index] = note_text()
        size = _size(result.model_dump_json())
        if size <= threshold or not trim_largest():
            break

    # **``paging.returned`` 要说「这次内联了几条」**，不是页长：截成预览之后
    # 两者不再相等，按页长念会让 agent 以为后面还有好几页没取（见 schemas.Paging）。
    paging = getattr(result, "paging", None)
    final_cuts = cuts()
    if paging is not None and final_cuts:
        # **本页被截了** —— 与「有没有下一页」是两件事：`has_more=false` 只说
        # 没有下一页，这一页本身仍可能少了行。agent 只看 has_more 会把「截过」
        # 读成「拿全了」。截了哪个字段都算（不只 items/rows/links）。
        paging.truncated = True
        for cut in final_cuts:
            if cut.field in ("items", "rows", "links"):
                paging.returned = cut.returned
                break

    result.artifact.truncated = final_cuts
    size = _size(result.model_dump_json())
    if size > threshold:
        result.notes.append(
            f"内联体仍为 {size} 字节，超过预算 {threshold} 字节："
            "固定字段本身已放不下，数据仍以 artifact 为准。")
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
